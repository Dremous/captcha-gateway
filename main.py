"""自定义打码接口适配服务（captcha-gateway）。

按「自定义打码接口规范」实现：
同一地址同时支持极验三代 (v3) 与四代 (v4)，通过 version 参数分流，缺省按 3 处理。

识别内核：
- v3: Playwright 浏览器统一求解（直通/滑块/图标与文字点选/九宫格）
- v4: wulu-geetest-bypass (Geetest(...).resolve() -> 五字段)

环境变量见 README.md。MOCK_MODE=1 时不加载内核、不发起外部请求，仅用于冒烟测试。
"""

import asyncio
import importlib.util
import json
import logging
import math
import os
import re
import secrets
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

import runtime_settings

# 先加载 WebUI 的启动期配置（SQLite 覆盖 -> 环境变量），再导入 config/blocking 等模块
runtime_settings.apply_startup_overrides()

from admin import router as admin_router  # noqa: E402
from blocking import run_blocking, run_v4_blocking, shutdown_pools, reset_pools  # noqa: E402
from public import router as public_router  # noqa: E402
from landing import render_landing  # noqa: E402
from errors import SolveFailure  # noqa: E402
from rate_limit import SlidingWindowLimiter  # noqa: E402
from request_utils import RequestBodyTooLargeError  # noqa: E402
import access  # noqa: E402
import config  # noqa: E402
import public  # noqa: E402
import storage  # noqa: E402

# ---------------- 配置 ----------------
API_KEY = os.getenv("API_KEY", "")                      # 为空则不校验 X-API-Key
V3_WORKERS = config.V3_WORKERS
V3_CONCURRENCY = V3_WORKERS
V4_MAX_CONCURRENCY = config.V4_MAX_CONCURRENCY
MAX_CONCURRENCY = V4_MAX_CONCURRENCY  # 兼容旧代码/文档中的名称
QUEUE_TIMEOUT = config.QUEUE_TIMEOUT                    # 排队等待秒数；0 = 不排队
SOLVE_TIMEOUT = config.SOLVE_TIMEOUT                    # 单次识别预算，需 < 客户端 120s
RETRY_AFTER = config.RETRY_AFTER
RATE_LIMIT_RPM = config.RATE_LIMIT_RPM                  # 每来源每分钟请求上限；0 = 关闭
AUTH_FAIL_MAX = config.AUTH_FAIL_MAX                    # 每来源时间窗内最多无效 Key 次数；0 = 关闭
AUTH_FAIL_WINDOW = config.AUTH_FAIL_WINDOW              # 无效 Key 统计窗口（秒）
INVALID_PARAM_MAX = config.INVALID_PARAM_MAX            # 已鉴权非法参数次数；0 = 关闭
INVALID_PARAM_WINDOW = config.INVALID_PARAM_WINDOW
MOCK_MODE = os.getenv("MOCK_MODE", "0") == "1"
MOCK_DELAY = config.MOCK_DELAY
CAPTURE_DIR = os.getenv("CAPTURE_DIR", "").strip()        # 临时调试：保存 v3 验证码样本；留空关闭
V4_CAPTURE_DIR = os.getenv("V4_CAPTURE_DIR", "").strip()  # 临时调试：保存 v4 验证码样本；留空关闭

# 九宫格图片点选求解器（v3 新题型）；未启用或模型缺失时回退 gtlv 经典点选
NINE_SOLVER_ENABLED = os.getenv("NINE_SOLVER_ENABLED", "1") != "0"
NINE_MODEL_NAME = "mobileclip-s0"
NINE_MODEL_DIR = os.getenv("NINE_MODEL_DIR", f"/app/models/{NINE_MODEL_NAME}")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("captcha-server")

_ACCESS_STATUS_RE = re.compile(r'"\s+(\d{3})(?:\s|$)')


def _access_status(record: logging.LogRecord) -> int | None:
    """从 uvicorn.access 日志记录中提取 HTTP 状态码。"""
    args = record.args
    if isinstance(args, tuple) and args:
        match = re.match(r"\s*(\d{3})", str(args[-1]))
        if match:
            return int(match.group(1))
    try:
        message = record.getMessage()
    except Exception:
        return None
    match = _ACCESS_STATUS_RE.search(message)
    return int(match.group(1)) if match else None


class Access200Filter(logging.Filter):
    """过滤 uvicorn.access 中所有 200 响应，减少管理后台轮询和健康检查刷屏。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return _access_status(record) != 200


def _install_access_200_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, Access200Filter) for item in access_logger.filters):
        access_logger.addFilter(Access200Filter())


_install_access_200_filter()


def _shutdown_runtime_resources() -> None:
    """关闭进程内资源并刷新请求日志；应用退出时在独立线程中调用。"""
    try:
        shutdown_pools(wait=False, timeout=3.0)
    except Exception:
        log.exception("关闭阻塞任务池失败")
    try:
        slide_browser = sys.modules.get("slide_browser")
        if slide_browser is not None and hasattr(slide_browser, "shutdown_browser_worker"):
            slide_browser.shutdown_browser_worker(wait=True, timeout=3.0)
    except Exception:
        log.exception("关闭浏览器 worker 失败")
    try:
        storage.shutdown(timeout=3.0)
    except Exception:
        log.exception("关闭日志写入线程失败")


async def _cleanup_runtime_resources() -> None:
    tasks = [task for task in list(_background_solve_tasks) if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=3.0,
            )
        except asyncio.TimeoutError:
            log.warning("等待后台求解任务取消超时，继续关闭服务")
        except Exception:
            log.exception("取消后台求解任务失败")
    try:
        await asyncio.to_thread(_shutdown_runtime_resources)
    except Exception:
        log.exception("关闭运行时资源失败")


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # 同一进程重新进入 lifespan 时恢复已关闭的阻塞任务池。
    reset_pools()
    # uvicorn 可能在导入应用后重新应用 logging 配置，启动时再挂一次过滤。
    _install_access_200_filter()
    try:
        yield
    finally:
        await _cleanup_runtime_resources()


app = FastAPI(title="captcha-gateway", lifespan=_lifespan)
# v3 使用 V3_WORKERS 个独立浏览器 worker；v4 使用独立配额，避免 v3 排队占满信号量饿死 v4。
_v3_semaphore = asyncio.Semaphore(V3_CONCURRENCY)
_v4_semaphore = asyncio.Semaphore(V4_MAX_CONCURRENCY)
_rate_limiter = SlidingWindowLimiter(60, max_keys=4096)
_auth_fail_limiter = SlidingWindowLimiter(AUTH_FAIL_WINDOW, max_keys=2048)
_invalid_param_limiter = SlidingWindowLimiter(INVALID_PARAM_WINDOW, max_keys=2048)
_background_solve_tasks: set[asyncio.Task] = set()
_BOOT_ID = uuid.uuid4().hex
_GEETEST_V4_CLASS = None
_NINE_SOLVER = None
_NINE_SOLVER_LOCK = threading.Lock()
# 这些 v4 题型内核未实现或明确不支持，直接在入口拒绝，避免内部异常/资源下载。
_V4_UNSUPPORTED_RISK_TYPES = frozenset({"pencil", "space"})
_NINE_CONFIG_KEYS = frozenset(
    {
        "NINE_SOLVER_ENABLED",
        "NINE_SCORE_METHOD",
        "NINE_SCORE_TEMPERATURE",
        "NINE_SCORE_THRESHOLD_MODE",
        "NINE_SCORE_THRESHOLD",
        "NINE_MAX_MATCHES",
        "NINE_ORT_THREADS",
    }
)


def _apply_runtime_settings(changed_keys: set[str] | None = None) -> None:
    """把 WebUI 运行配置同步到热更新模块全局变量；重启项由启动阶段处理。"""
    global QUEUE_TIMEOUT, SOLVE_TIMEOUT, RETRY_AFTER, RATE_LIMIT_RPM
    global AUTH_FAIL_MAX, AUTH_FAIL_WINDOW, INVALID_PARAM_MAX, INVALID_PARAM_WINDOW
    global CAPTURE_DIR, V4_CAPTURE_DIR, NINE_SOLVER_ENABLED, _NINE_SOLVER

    QUEUE_TIMEOUT = runtime_settings.get_float("QUEUE_TIMEOUT")
    SOLVE_TIMEOUT = runtime_settings.get_float("SOLVE_TIMEOUT")
    RETRY_AFTER = runtime_settings.get_int("RETRY_AFTER")
    RATE_LIMIT_RPM = runtime_settings.get_int("RATE_LIMIT_RPM")
    AUTH_FAIL_MAX = runtime_settings.get_int("AUTH_FAIL_MAX")
    AUTH_FAIL_WINDOW = runtime_settings.get_int("AUTH_FAIL_WINDOW")
    INVALID_PARAM_MAX = runtime_settings.get_int("INVALID_PARAM_MAX")
    INVALID_PARAM_WINDOW = runtime_settings.get_int("INVALID_PARAM_WINDOW")
    CAPTURE_DIR = runtime_settings.get_str("CAPTURE_DIR").strip()
    V4_CAPTURE_DIR = runtime_settings.get_str("V4_CAPTURE_DIR").strip()
    NINE_SOLVER_ENABLED = runtime_settings.get_bool("NINE_SOLVER_ENABLED")

    config.QUEUE_TIMEOUT = QUEUE_TIMEOUT
    config.SOLVE_TIMEOUT = SOLVE_TIMEOUT
    config.RETRY_AFTER = RETRY_AFTER
    config.RATE_LIMIT_RPM = RATE_LIMIT_RPM
    config.AUTH_FAIL_MAX = AUTH_FAIL_MAX
    config.AUTH_FAIL_WINDOW = AUTH_FAIL_WINDOW
    config.INVALID_PARAM_MAX = INVALID_PARAM_MAX
    config.INVALID_PARAM_WINDOW = INVALID_PARAM_WINDOW
    config.PLAYWRIGHT_TIMEOUT = runtime_settings.get_float("PLAYWRIGHT_TIMEOUT")

    storage.LOG_RETENTION_DAYS = runtime_settings.get_int("LOG_RETENTION_DAYS")
    storage.LOG_MAX_ROWS = runtime_settings.get_int("LOG_MAX_ROWS")

    if "public" in sys.modules:
        public.SELF_SERVICE_ENABLED = runtime_settings.get_bool("SELF_SERVICE_ENABLED")
        public.SELF_SERVICE_IP_DAILY_LIMIT = runtime_settings.get_int(
            "SELF_SERVICE_IP_DAILY_LIMIT"
        )

    _auth_fail_limiter.set_window(AUTH_FAIL_WINDOW)
    _invalid_param_limiter.set_window(INVALID_PARAM_WINDOW)
    if changed_keys is None or (changed_keys & _NINE_CONFIG_KEYS):
        with _NINE_SOLVER_LOCK:
            _NINE_SOLVER = None


runtime_settings.register_listener(_apply_runtime_settings)
_apply_runtime_settings()


# ---------------- 统一异常：任何失败都返回 JSON 信封 ----------------

@app.exception_handler(RequestBodyTooLargeError)
async def request_body_too_large_handler(request: Request, exc: RequestBodyTooLargeError):
    return JSONResponse({"ok": False, "error": "请求体过大"}, status_code=413)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    rid = uuid.uuid4().hex[:16]
    code = 40400 if exc.status_code == 404 else 40500 if exc.status_code == 405 else 50000
    return envelope(code, str(exc.detail), rid, http_status=exc.status_code)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    rid = uuid.uuid4().hex[:16]
    log.error("[%s] 未处理异常: %s", rid, exc, exc_info=exc)
    return envelope(50000, "internal error", rid, http_status=500)

# ---------------- 响应信封 ----------------

def envelope(code: int, message: str, request_id: str, data=None,
             http_status: int = 200, retry_after: int | None = None,
             extra: dict | None = None) -> JSONResponse:
    headers = {}
    if code in (42901, 50301, 50302):
        headers["Retry-After"] = str(RETRY_AFTER if retry_after is None else retry_after)
    content = {"code": code, "message": message, "request_id": request_id, "data": data}
    if extra:
        content.update(extra)
    return JSONResponse(
        status_code=http_status,
        content=content,
        headers=headers,
    )


# ---------------- 识别内核 ----------------

def _image_ext(image: bytes) -> str:
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if image.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        return ".webp"
    return ".bin"


def _make_capture_dir(rid: str, gt: str, challenge: str) -> Path | None:
    """为本次 v3 请求创建样本目录；失败只告警，不影响识别。"""
    if not CAPTURE_DIR:
        return None
    safe_gt = re.sub(r"[^A-Za-z0-9_.-]", "_", gt)[:32] or "gt"
    tag = rid[:8] or uuid.uuid4().hex[:8]
    target = Path(CAPTURE_DIR) / f"{time.strftime('%Y%m%d-%H%M%S')}_{tag}_{safe_gt}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / "meta.json").write_text(
            json.dumps(
                {
                    "request_id": rid,
                    "gt": gt,
                    "challenge": challenge,
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        log.warning("创建样本目录失败 dir=%s err=%s", target, exc)
        return None
    log.info("[%s] 已开启 v3 样本保存 dir=%s", rid, target)
    return target


def _make_v4_capture_dir(
    rid: str, captcha_id: str, risk_type: str | None
) -> Path | None:
    """为本次 v4 请求创建样本目录；与 v3 一样覆盖成功和失败请求。"""
    if not V4_CAPTURE_DIR:
        return None
    rid = rid or uuid.uuid4().hex[:16]
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", captcha_id)[:32] or "captcha"
    tag = rid[:8] or uuid.uuid4().hex[:8]
    target = Path(V4_CAPTURE_DIR) / f"{time.strftime('%Y%m%d-%H%M%S')}_{tag}_{safe_id}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / "meta.json").write_text(
            json.dumps(
                {
                    "request_id": rid,
                    "version": 4,
                    "captcha_id": captcha_id,
                    "risk_type": risk_type,
                    "risk_name": _v4_risk_name(risk_type),
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        log.warning("创建 v4 样本目录失败 dir=%s err=%s", target, exc)
        return None
    log.info("[%s] 已开启 v4 样本保存 dir=%s", rid, target)
    return target


def _write_outcome(capture_dir: Path | None, payload: dict) -> None:
    if capture_dir is None:
        return
    try:
        (capture_dir / "outcome.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        log.warning("写入样本结果失败 dir=%s err=%s", capture_dir, exc)


def _write_slide_capture(capture_dir: Path | None, client) -> None:
    """保存 Playwright 滑块诊断信息（距离、匹配度、鼠标后端等）。"""
    if capture_dir is None or client is None:
        return
    detail = getattr(client, "last_slide_result", None)
    if not isinstance(detail, dict):
        return
    try:
        (capture_dir / "slide.json").write_text(
            json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        log.warning("写入滑块诊断失败 dir=%s err=%s", capture_dir, exc)


class _CapturingClickSolver:
    """调试包装器：保存实际送入点选模型/求解器的验证码图片及结果。"""

    supports_pic_type = True

    def __init__(self, capture_dir: Path, solver=None):
        self._dir = capture_dir
        self._solver = solver
        self._attempt = 0

    def _save(self, path: Path, data: bytes) -> None:
        try:
            path.write_bytes(data)
        except OSError as exc:
            log.warning("保存样本图片失败 path=%s err=%s", path, exc)

    def _write_record(self, n: int, record: dict) -> None:
        try:
            (self._dir / f"click_{n:02d}.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            log.warning("保存点选结果失败 dir=%s err=%s", self._dir, exc)

    def solve(self, image: bytes, pic_type: str | None = None):
        if self._solver is None:
            from gtlv import Solver

            self._solver = Solver()
        if hasattr(self._solver, "include_details") and not self._solver.include_details:
            self._solver.include_details = True
        self._attempt += 1
        n = self._attempt
        image_name = f"click_{n:02d}{_image_ext(image)}"
        self._save(self._dir / image_name, image)
        record = {"attempt": n, "image": image_name}
        if pic_type:
            record["pic_type"] = pic_type
        try:
            if pic_type is not None and getattr(self._solver, "supports_pic_type", False):
                result = self._solver.solve(image, pic_type=pic_type)
            else:
                result = self._solver.solve(image)
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            self._write_record(n, record)
            raise
        margin = getattr(result, "margin", None)
        record.update(
            {
                "coords": [[float(x), float(y)] for x, y in result.coords],
                "confidences": [float(c) for c in result.confidences],
                "k": int(result.k),
                "m": int(result.m),
                "margin": float(margin)
                if margin is not None and math.isfinite(margin)
                else None,
            }
        )
        details = getattr(result, "details", None)
        if details is None:
            details = getattr(self._solver, "last_details", None)
        if details is not None:
            record["details"] = details
        self._write_record(n, record)
        return result



def _get_nine_solver():
    """返回进程内复用的九宫格求解器；模型缺失或加载失败返回 None。"""
    global _NINE_SOLVER
    if _NINE_SOLVER is not None:
        return _NINE_SOLVER
    with _NINE_SOLVER_LOCK:
        if _NINE_SOLVER is not None:
            return _NINE_SOLVER
        model_dir = Path(NINE_MODEL_DIR)
        if not (model_dir / "vision_model.onnx").exists():
            log.warning(
                "未找到九宫格模型，v3 将回退 gtlv 经典点选: dir=%s", model_dir
            )
            return None
        try:
            from nine_solver import NineSolver

            _NINE_SOLVER = NineSolver(
                model_name=NINE_MODEL_NAME,
                model_dir=model_dir,
                method=runtime_settings.get_str("NINE_SCORE_METHOD"),
                temperature=runtime_settings.get_float("NINE_SCORE_TEMPERATURE"),
                threshold=runtime_settings.get_float("NINE_SCORE_THRESHOLD"),
                threshold_mode=runtime_settings.get_str("NINE_SCORE_THRESHOLD_MODE"),
                max_matches=runtime_settings.get_int("NINE_MAX_MATCHES"),
                ort_threads=runtime_settings.get_int("NINE_ORT_THREADS"),
            )
            log.info(
                "九宫格求解器已加载 model=%s dir=%s", NINE_MODEL_NAME, model_dir
            )
        except Exception:
            log.exception("加载九宫格求解器失败，v3 将回退 gtlv 经典点选")
            return None
    return _NINE_SOLVER


def _build_click_solver(capture_dir: Path | None):
    """按配置构建 v3 点选求解器：九宫格优先，其余题型交给方向/经典兜底。"""
    from icon_click_solver import RoutingClickSolver

    nine_solver = _get_nine_solver() if NINE_SOLVER_ENABLED else None
    if nine_solver is not None:
        from nine_solver import HybridClickSolver

        base_solver = HybridClickSolver(
            nine_solver=nine_solver, include_details=capture_dir is not None
        )
    else:
        from gtlv import Solver

        base_solver = Solver()
    solver = RoutingClickSolver(
        base_solver, include_details=capture_dir is not None
    )
    if capture_dir is not None:
        return _CapturingClickSolver(capture_dir, solver=solver)
    return solver


async def solve_v3(
    gt: str,
    challenge: str,
    rid: str = "",
    meta_out: dict | None = None,
) -> dict:
    def fill_meta(
        captcha_type: str,
        *,
        solver: str,
        error_stage: str | None = None,
        challenge_expired: bool = False,
    ) -> None:
        if meta_out is not None:
            meta_out.update(
                {
                    "captcha_type": captcha_type,
                    "solver": solver,
                    "error_stage": error_stage,
                    "challenge_expired": bool(challenge_expired),
                }
            )

    if MOCK_MODE:
        fill_meta("v3", solver="mock")
        try:
            await asyncio.sleep(MOCK_DELAY)
            if gt == "fail":
                fill_meta("v3", solver="mock", error_stage="recognize")
                raise SolveFailure(
                    "mock 识别失败",
                    stage="recognize",
                    captcha_type="v3",
                    challenge_expired=False,
                    solver="mock",
                )
            if gt == "slow":
                await asyncio.sleep(SOLVE_TIMEOUT + 5)
        except asyncio.CancelledError:
            fill_meta("v3", solver="mock", error_stage="timeout")
            raise
        return {"challenge": challenge, "validate": "mockvalidate" + uuid.uuid4().hex[:22]}
    from gt_nine import NineAwareClient

    capture_dir = _make_capture_dir(rid, gt, challenge)
    click_solver = await run_blocking(_build_click_solver, capture_dir)
    client = None
    try:
        async with NineAwareClient(click_solver=click_solver) as client:
            result = await client.solve(gt, challenge)
    except Exception as exc:
        if isinstance(exc, SolveFailure):
            failure = exc
        else:
            failure = SolveFailure(
                str(exc),
                stage=getattr(client, "last_stage", "unknown") or "unknown",
                captcha_type=getattr(client, "last_captcha_type", None) or "v3",
                challenge_expired=bool(
                    getattr(client, "last_challenge_expired", False)
                ),
                solver=getattr(client, "last_solver", None) or "playwright",
            )
        fill_meta(
            failure.captcha_type or "v3",
            solver=failure.solver or "playwright",
            error_stage=failure.stage,
            challenge_expired=failure.challenge_expired,
        )
        _write_outcome(
            capture_dir,
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "error_stage": failure.stage,
                "captcha_type": failure.captcha_type,
                "challenge_expired": failure.challenge_expired,
                "solver": failure.solver,
            },
        )
        _write_slide_capture(capture_dir, client)
        if isinstance(exc, SolveFailure):
            raise
        raise failure from exc
    if not result.validate:
        failed_type = (
            getattr(client, "last_captcha_type", None)
            or getattr(result, "captcha_type", None)
            or "v3"
        )
        failed_solver = getattr(client, "last_solver", None) or "playwright"
        fill_meta(failed_type, solver=failed_solver, error_stage="verify")
        _write_outcome(
            capture_dir,
            {
                "ok": False,
                "error": "kernel returned empty validate",
                "error_stage": "verify",
            },
        )
        _write_slide_capture(capture_dir, client)
        raise SolveFailure(
            "kernel returned empty validate",
            stage="verify",
            captcha_type=failed_type,
            challenge_expired=False,
            solver=failed_solver,
        )
    success_type = (
        getattr(result, "captcha_type", None)
        or getattr(client, "last_captcha_type", None)
        or "v3"
    )
    success_solver = getattr(client, "last_solver", None) or "playwright"
    fill_meta(success_type, solver=success_solver)
    _write_outcome(
        capture_dir,
        {
            "ok": True,
            "captcha_type": getattr(result, "captcha_type", None),
            "pic_type": client.pic_type,
            "pic": client.pic_path,
            "answer": client.last_answer,
            "challenge": result.challenge or challenge,
            "validate": result.validate,
        },
    )
    _write_slide_capture(capture_dir, client)
    # 滑动流程会换发新 challenge，必须返回 result.challenge 而非请求原值
    return {"challenge": result.challenge or challenge, "validate": result.validate}


def _geetest_v4_class():
    """返回补齐了规范差异的 v4 内核类（惰性导入，MOCK_MODE 下不加载）。

    wulu-geetest-bypass 0.6.x 与规范的差异：
    请求未带 risk_type 时，原库默认发送 risk_type=ai；规范要求“没有时不发送”。
    0.6.x 已原生转发 user_info，并修复 wreq 0.13+ 响应 memoryview 到 bytes 的转换。
    0.6.0 起 resolve() 会以 auto_solve(data, pointer_type=...) 调用，必须透传关键字参数。
    """
    global _GEETEST_V4_CLASS
    if _GEETEST_V4_CLASS is None:
        from wulu_geetest_bypass import Geetest

        class GeetestV4Compat(Geetest):
            def __init__(self, *, captcha_id, risk_type=None, user_info=None, **kwargs):
                # 记录上游 /load 返回的真实题型，供未传 risk_type 时写入样本 outcome。
                self.last_captcha_type = None
                # risk_type=None 会覆盖原库默认值 'ai'，由 _get_jsonp 过滤掉空值
                super().__init__(
                    captcha_id=captcha_id,
                    risk_type=risk_type,
                    user_info=user_info,
                    **kwargs,
                )

            async def load(self):
                self.last_captcha_type = None
                data = await super().load()
                if isinstance(data, dict):
                    captcha_type = data.get("captcha_type")
                    if isinstance(captcha_type, str) and captcha_type.strip():
                        self.last_captcha_type = captcha_type.strip()
                listener = getattr(self, "_v4_type_listener", None)
                if callable(listener):
                    try:
                        listener(self.last_captcha_type)
                    except Exception:
                        log.warning("记录 v4 自动判型失败", exc_info=True)
                return data

            async def _get_jsonp(self, path, query, what):
                query = {k: v for k, v in query.items() if v is not None}
                return await super()._get_jsonp(path, query, what)

            @classmethod
            def auto_solve(cls, data, **kwargs):
                try:
                    from v4_solvers import (
                        save_v4_answer,
                        save_v4_answer_error,
                        save_v4_attempt,
                    )
                except Exception:
                    return super().auto_solve(data, **kwargs)
                save_v4_attempt(data)
                try:
                    answer = super().auto_solve(data, **kwargs)
                except Exception as exc:
                    save_v4_answer_error(exc)
                    raise
                save_v4_answer(answer)
                return answer

        try:
            from v4_solvers import register_v4_solvers

            register_v4_solvers(GeetestV4Compat)
        except Exception:
            log.exception("注册 v4 兜底求解器失败，沿用上游默认求解器")

        _GEETEST_V4_CLASS = GeetestV4Compat
    return _GEETEST_V4_CLASS


def _v4_client_options() -> dict | None:
    """可选：使用自定义 CA（TLS_CA_CERT，未设时回退 SSL_CERT_FILE）。

    用于公司代理 / 沙箱 HTTPS 拦截等 wreq 内置根证书不信任的场景。
    """
    ca = os.getenv("TLS_CA_CERT") or os.getenv("SSL_CERT_FILE")
    if ca and os.path.isfile(ca):
        from pathlib import Path

        return {"tls_verify": Path(ca)}
    return None


def _kernel_field(sec, key: str):
    """兼容内核返回 dict（0.6.x 实际行为）或带属性的数据对象。"""
    if isinstance(sec, dict):
        return sec.get(key)
    return getattr(sec, key, None)


def _v4_risk_name(risk_type: str | None) -> str:
    """取 risk_type 的基础题型名（去掉 | 签名串，不修改原始透传值）。"""
    if not isinstance(risk_type, str):
        return ""
    return risk_type.split("|", 1)[0].strip().lower()


def _is_v4_nine_model_unavailable(exc: BaseException) -> bool:
    """判断异常是否属于 v4 nine 模型下载/加载不可用。"""
    text = str(exc).lower()
    markers = (
        "nine.onnx",
        "wulu007/gt2",
        "hf-mirror.com/wulu007/gt2",
        "wulu-geetest-bypass-nine",
    )
    if any(marker in text for marker in markers):
        return True
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return True
    status_or_transport = (
        "401",
        "403",
        "404",
        "unauthorized",
        "not found",
        "timed out",
        "timeout",
        "connection",
    )
    context = ("huggingface", "hf-mirror", "onnx", "pooch", "model", "download", "resolve/main")
    return any(key in text for key in status_or_transport) and any(
        key in text for key in context
    )


_V4_VERIFY_RE = re.compile(
    r"(?:\bverify\b|\bverification\b|\bverify[_ ]?fail\b|验证失败|校验失败)",
    re.IGNORECASE,
)
_V4_LOAD_RE = re.compile(
    r"(?:\bload(?:ing)?\b|\bconnect(?:ion)?\b|\btimeout\b|\btimed out\b|"
    r"\bdownload\b|\bnetwork\b|\bfetch\b|加载失败|连接失败|超时|下载失败)",
    re.IGNORECASE,
)


def _classify_v4_error(exc: Exception) -> tuple[str, bool]:
    """把 v4 异常归类为 error_stage，供诊断字段使用。"""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout", False
    name = type(exc).__name__.lower()
    text = str(exc)
    if "timeout" in name or "timedout" in name:
        return "timeout", False
    if "verify" in name or "validation" in name:
        return "verify", "verify" in name
    if _V4_VERIFY_RE.search(text):
        return "verify", "verify" in text.lower()
    if "load" in name or "connect" in name or _V4_LOAD_RE.search(text):
        return "load", False
    if "fail" in name or "fail" in text.lower():
        return "verify", "verify" in text.lower()
    return "unknown", False


class _V4ResolveJob:
    """在独立线程和事件循环中运行 V4 kernel.resolve()。

    wulu-geetest-bypass 的 verify() 会在 async 函数内同步调用 auto_solve()，
    不能直接放在主事件循环里执行。每个任务在工作线程内创建自己的事件循环，
    主协程取消时通过线程安全回调取消该任务。
    """

    def __init__(
        self,
        factory,
        kwargs: dict,
        kernel_box: dict,
        type_listener=None,
    ) -> None:
        self._factory = factory
        self._kwargs = kwargs
        self._kernel_box = kernel_box
        self._type_listener = type_listener
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._cancel_requested = False

    def request_cancel(self) -> None:
        with self._lock:
            self._cancel_requested = True
            loop = self._loop
            task = self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    async def _run_kernel(self):
        kernel = self._factory(**self._kwargs)
        self._kernel_box["kernel"] = kernel
        if self._type_listener is not None:
            try:
                kernel._v4_type_listener = self._type_listener
            except Exception:
                pass
        return await kernel.resolve(retry=3)

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            with self._lock:
                if self._cancel_requested:
                    raise asyncio.CancelledError()
                self._loop = loop
            task = loop.create_task(self._run_kernel())
            with self._lock:
                self._task = task
                cancel_now = self._cancel_requested
            if cancel_now:
                loop.call_soon_threadsafe(task.cancel)
            try:
                return loop.run_until_complete(task)
            finally:
                with self._lock:
                    self._loop = None
                    self._task = None
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:
                    pass
        finally:
            asyncio.set_event_loop(None)
            loop.close()


async def _run_v4_job(job: _V4ResolveJob):
    try:
        return await run_v4_blocking(job.run)
    except asyncio.CancelledError:
        job.request_cancel()
        raise


async def solve_v4(
    captcha_id: str,
    risk_type: str | None,
    user_info: str | None,
    rid: str = "",
    meta_out: dict | None = None,
) -> dict:
    risk_name = _v4_risk_name(risk_type)

    def fill_meta(
        captcha_type: str,
        *,
        solver: str,
        error_stage: str | None = None,
        challenge_expired: bool = False,
    ) -> None:
        if meta_out is not None:
            meta_out.update(
                {
                    "captcha_type": captcha_type,
                    "solver": solver,
                    "error_stage": error_stage,
                    "challenge_expired": bool(challenge_expired),
                }
            )

    if MOCK_MODE:
        mock_type = risk_name or "v4"
        fill_meta(mock_type, solver="mock")
        try:
            await asyncio.sleep(MOCK_DELAY)
        except asyncio.CancelledError:
            fill_meta(mock_type, solver="mock", error_stage="timeout")
            raise
        if captcha_id == "fail":
            fill_meta(mock_type, solver="mock", error_stage="recognize")
            raise SolveFailure(
                "mock 识别失败",
                stage="recognize",
                captcha_type="v4",
                challenge_expired=False,
                solver="mock",
            )
        return {
            "captcha_id": captcha_id,
            "lot_number": uuid.uuid4().hex,
            "captcha_output": "mockOutput" + uuid.uuid4().hex[:16] + "==",
            "pass_token": uuid.uuid4().hex,
            "gen_time": str(int(time.time())),
        }
    if risk_name in _V4_UNSUPPORTED_RISK_TYPES:
        fill_meta(risk_name, solver="none", error_stage="unsupported")
        raise SolveFailure(
            f"unsupported risk_type: {risk_name}",
            stage="unsupported",
            captcha_type="v4",
            challenge_expired=False,
            solver="none",
        )
    rid = rid or uuid.uuid4().hex[:16]
    capture_dir = _make_v4_capture_dir(rid, captcha_id, risk_type)
    capture_token = None
    if capture_dir is not None:
        try:
            import v4_solvers

            capture_token = v4_solvers.set_capture_context(capture_dir)
        except Exception:
            log.exception("[%s] 初始化 v4 样本捕获失败", rid)
    kernel = None
    kernel_box: dict[str, object] = {}

    def outcome_type(fallback: str) -> str:
        if risk_name:
            return risk_name
        current = kernel_box.get("kernel") or kernel
        detected = getattr(current, "last_captcha_type", None)
        if isinstance(detected, str) and detected.strip():
            return detected.strip()
        return fallback

    def report_detected_type(detected) -> None:
        if meta_out is None:
            return
        resolved = risk_name
        if not resolved and isinstance(detected, str) and detected.strip():
            resolved = detected.strip()
        if resolved:
            meta_out.update(
                {
                    "captcha_type": resolved,
                    "solver": "wulu",
                    "error_stage": None,
                    "challenge_expired": False,
                }
            )

    if risk_name:
        fill_meta(risk_name, solver="wulu")

    try:
        # risk_type 可能是带签名串（icon|ts|nonce|hmac），原样透传，不截断不校验枚举
        extra = {}
        client_options = _v4_client_options()
        if client_options:
            extra["client_options"] = client_options
        try:
            kernel_cls = _geetest_v4_class()
            job = _V4ResolveJob(
                kernel_cls,
                {
                    "captcha_id": captcha_id,
                    "risk_type": risk_type,
                    "user_info": user_info,
                    **extra,
                },
                kernel_box,
                type_listener=report_detected_type if meta_out is not None else None,
            )
            sec = await _run_v4_job(job)
            kernel = kernel_box.get("kernel")
        except Exception as exc:
            kernel = kernel_box.get("kernel")
            text = str(exc).lower()
            if risk_name == "nine" and _is_v4_nine_model_unavailable(exc):
                failure = SolveFailure(
                    f"v4 nine model unavailable: {exc}; "
                    "provide WULU_NINE_MODEL_PATH or HF_TOKEN",
                    stage="load",
                    captcha_type="v4",
                    challenge_expired=False,
                    solver="wulu",
                )
            elif risk_name == "icon" and "not a known direction asset" in text:
                failure = SolveFailure(
                    f"v4 icon unavailable: upstream direction asset missing ({exc})",
                    stage="recognize",
                    captcha_type="v4",
                    challenge_expired=False,
                    solver="wulu",
                )
            else:
                stage, expired = _classify_v4_error(exc)
                failure = SolveFailure(
                    str(exc),
                    stage=stage,
                    captcha_type="v4",
                    challenge_expired=expired,
                    solver="wulu",
                )
            failure_type = outcome_type("v4")
            _write_outcome(
                capture_dir,
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "error_stage": failure.stage,
                    "captcha_type": failure_type,
                    "challenge_expired": failure.challenge_expired,
                    "solver": failure.solver,
                },
            )
            fill_meta(
                failure_type,
                solver=failure.solver,
                error_stage=failure.stage,
                challenge_expired=failure.challenge_expired,
            )
            raise failure from exc
        data = {
            "captcha_id": _kernel_field(sec, "captcha_id") or captcha_id,
            "lot_number": _kernel_field(sec, "lot_number"),
            "captcha_output": _kernel_field(sec, "captcha_output"),  # 原样返回，不做 URL 编码
            "pass_token": _kernel_field(sec, "pass_token"),
            "gen_time": _kernel_field(sec, "gen_time"),
        }
        for key in ("lot_number", "captcha_output", "pass_token", "gen_time"):
            if data[key] in (None, ""):
                failure = SolveFailure(
                    f"kernel returned empty {key}",
                    stage="verify",
                    captcha_type="v4",
                    challenge_expired=False,
                    solver="wulu",
                )
                failure_type = outcome_type("v4")
                _write_outcome(
                    capture_dir,
                    {
                        "ok": False,
                        "error": f"kernel returned empty {key}",
                        "error_stage": failure.stage,
                        "captcha_type": failure_type,
                        "challenge_expired": failure.challenge_expired,
                        "solver": failure.solver,
                    },
                )
                fill_meta(
                    failure_type,
                    solver=failure.solver,
                    error_stage=failure.stage,
                    challenge_expired=failure.challenge_expired,
                )
                raise failure
        resolved_type = outcome_type("v4")
        _write_outcome(
            capture_dir,
            {
                "ok": True,
                "captcha_type": resolved_type,
                "solver": "wulu",
                "result": data,
            },
        )
        fill_meta(resolved_type, solver="wulu")
        return data
    except asyncio.CancelledError:
        cancelled_type = outcome_type("v4")
        _write_outcome(
            capture_dir,
            {
                "ok": False,
                "error": "cancelled",
                "error_stage": "timeout",
                "captcha_type": cancelled_type,
                "challenge_expired": False,
                "solver": "wulu",
            },
        )
        fill_meta(cancelled_type, solver="wulu", error_stage="timeout")
        raise
    finally:
        if capture_token is not None:
            try:
                import v4_solvers

                v4_solvers.reset_capture_context(capture_token)
            except Exception:
                pass

# ---------------- 限流 ----------------

def rate_limited(source: str) -> int | None:
    """返回 None 表示放行；否则返回建议的 Retry-After 秒数。"""
    if RATE_LIMIT_RPM <= 0:
        return None
    return _rate_limiter.consume(source, RATE_LIMIT_RPM)


def auth_fail_retry_after(source: str) -> int | None:
    """检查来源 IP 是否因连续无效 API Key 被临时限流。"""
    if AUTH_FAIL_MAX <= 0:
        return None
    return _auth_fail_limiter.retry_after(source, AUTH_FAIL_MAX)


def record_auth_failure(source: str) -> None:
    """记录一次无效 API Key 尝试；仅用于防止暴力枚举和无效请求刷日志。"""
    if AUTH_FAIL_MAX <= 0:
        return
    _auth_fail_limiter.record(source)


def invalid_param_limited(source: str) -> int | None:
    """已鉴权但参数非法的请求限流；超限时不记录并返回 Retry-After 秒数。"""
    if INVALID_PARAM_MAX <= 0:
        return None
    return _invalid_param_limiter.consume(source, INVALID_PARAM_MAX)


def _track_background_task(task: asyncio.Task) -> None:
    """保存超时后仍在后台收尾的求解任务引用，并吞掉晚到异常避免告警。"""
    _background_solve_tasks.add(task)

    def _done(done: asyncio.Task) -> None:
        _background_solve_tasks.discard(done)
        if not done.cancelled():
            done.exception()

    task.add_done_callback(_done)


# ---------------- 管理后台路由与前端静态资源 ----------------

app.include_router(admin_router)
app.include_router(public_router)

# ---------------- 健康检查 ----------------

def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _nine_solver_ready() -> bool:
    if not NINE_SOLVER_ENABLED:
        return False
    try:
        from nine_solver import solver_ready

        return bool(solver_ready(NINE_MODEL_DIR, model_name=NINE_MODEL_NAME))
    except Exception:
        return False


@app.get("/health")
async def health():
    database_ok = True
    database_error = None
    try:
        await asyncio.to_thread(storage.ping)
    except Exception as exc:
        database_ok = False
        database_error = type(exc).__name__

    if MOCK_MODE:
        v3_client = True
        v3_nine = True
        v4_available = True
    else:
        v3_client = _module_available("gtlv")
        v3_nine = bool(await asyncio.to_thread(_nine_solver_ready))
        v4_available = _module_available("wulu_geetest_bypass")

    playwright_package = False
    playwright_ready = False
    try:
        import slide_browser

        playwright_package = slide_browser.is_playwright_available()
        if playwright_package:
            playwright_ready = bool(
                await asyncio.to_thread(slide_browser.playwright_ready)
            )
    except Exception:
        pass

    v3_browser_ready = True if MOCK_MODE else playwright_ready
    v3_click = bool(v3_client and v3_browser_ready)
    v3_slide = bool(v3_browser_ready)
    nine_degraded = bool(NINE_SOLVER_ENABLED and not v3_nine)
    if not database_ok:
        status = "unavailable"
    elif MOCK_MODE or (v3_browser_ready and v3_client and v4_available and not nine_degraded):
        status = "ok"
    else:
        status = "degraded"
    payload = {
        "ok": status in ("ok", "degraded"),
        "status": status,
        "boot_id": _BOOT_ID,
        "mode": "mock" if MOCK_MODE else "live",
        "database": {"ok": database_ok, "error": database_error},
        "v3_click": v3_click,
        "v3_nine": bool(v3_nine),
        "v3_slide": v3_slide,
        "v4": bool(v4_available),
        "playwright": {
            "available": bool(playwright_package),
            "ready": bool(playwright_ready),
        },
        "timestamp": int(time.time()),
    }
    return JSONResponse(payload, status_code=200 if database_ok else 503)


WEBUI_DIST = Path(os.getenv("WEBUI_DIST", str(Path(__file__).resolve().parent / "webui_dist")))
_index_file = WEBUI_DIST / "index.html"
if _index_file.is_file():
    _assets = WEBUI_DIST / "assets"
    if _assets.is_dir():
        app.mount("/admin/assets", StaticFiles(directory=str(_assets)), name="admin-assets")


@app.get("/admin")
@app.get("/admin/")
@app.get("/apply")
@app.get("/apply/")
async def webui_page():
    if _index_file.is_file():
        return FileResponse(_index_file)
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>captcha-gateway</title>"
        "<body style='font-family:sans-serif;padding:40px'>"
        "<h3>前端页面尚未构建</h3>"
        "<p>请进入 <code>webui/</code> 执行 <code>npm ci && npm run build</code>，"
        "或将构建产物放到 <code>webui_dist/</code>。</p></body>",
        status_code=503,
    )


# ---------------- 主入口 ----------------
# 根路径返回导航页，打码接口固定为 /solve（兼容 /solve/）。


@app.get("/")
async def landing_page():
    settings = access.get_settings()
    return HTMLResponse(
        render_landing(public.SELF_SERVICE_ENABLED, settings.get("public_base_url", ""))
    )


def auth_bypass_reason(client_ip: str | None) -> str | None:
    return access.bypass_reason(client_ip)


def _authenticate_api_key(provided: str | None) -> tuple[bool, dict | None, bool]:
    """校验调用方 Key：兼容环境变量 API_KEY 与 WebUI 下发的持久化 Key。"""
    env_key = (API_KEY or "").strip()
    auth_required = bool(env_key or storage.has_any_keys())
    if not auth_required:
        return True, {"id": None, "name": "匿名"}, False
    if not provided:
        return False, None, True
    if env_key and secrets.compare_digest(
        provided.encode("utf-8"), env_key.encode("utf-8")
    ):
        return True, {"id": None, "name": "环境变量密钥"}, True
    record = storage.resolve_api_key(provided)
    if record is not None:
        return True, record, True
    return False, None, True


@app.get("/solve")
@app.get("/solve/")
async def solve(request: Request):
    started = time.monotonic()
    rid = uuid.uuid4().hex[:16]
    q = request.query_params
    client_ip = request.client.host if request.client else "unknown"
    requested_version = q.get("version", "3")

    attempted = False
    bypass_reason = auth_bypass_reason(client_ip)
    if bypass_reason:
        auth_ok, key_info, _ = True, {"id": None, "name": bypass_reason}, False
    else:
        auth_ok, key_info, _ = _authenticate_api_key(request.headers.get("X-API-Key"))
        if not auth_ok:
            retry_auth = auth_fail_retry_after(client_ip)
            if retry_auth is not None:
                log.warning("[%s] 无效 Key 尝试过多，已临时限流 ip=%s", rid, client_ip)
                # 前置限流直接返回，不写数据库，避免无效请求刷爆错误日志
                return envelope(
                    42901,
                    "too many invalid api keys",
                    rid,
                    http_status=429,
                    retry_after=retry_auth,
                )
            record_auth_failure(client_ip)

    def finish(
        code: int,
        message: str,
        data=None,
        http_status: int = 200,
        retry_after: int | None = None,
        *,
        version: str | None = None,
        error: str | None = None,
        meta: dict | None = None,
        record_meta: dict | None = None,
    ) -> JSONResponse:
        extra = None
        if meta:
            extra = {
                "error_stage": meta.get("error_stage"),
                "captcha_type": meta.get("captcha_type"),
                "challenge_expired": bool(meta.get("challenge_expired", False)),
                "solver": meta.get("solver"),
            }
        stored_meta = record_meta if record_meta is not None else meta
        resp = envelope(
            code,
            message,
            rid,
            data,
            http_status=http_status,
            retry_after=retry_after,
            extra=extra,
        )
        try:
            storage.record_request(
                request_id=rid,
                key_id=(key_info or {}).get("id"),
                key_name=(key_info or {}).get("name"),
                version=version if version is not None else requested_version,
                code=code,
                http_status=http_status,
                success=(code == 0),
                latency_ms=(time.monotonic() - started) * 1000,
                ip=client_ip,
                error=error or (message if code else None),
                attempted=attempted,
                captcha_type=(stored_meta or {}).get("captcha_type"),
                error_stage=(stored_meta or {}).get("error_stage"),
                challenge_expired=bool((stored_meta or {}).get("challenge_expired", False)),
                solver=(stored_meta or {}).get("solver"),
            )
        except Exception:
            log.exception("[%s] 写入请求日志失败", rid)
        return resp

    if not auth_ok:
        log.warning("[%s] 鉴权失败 ip=%s", rid, client_ip)
        return finish(40101, "invalid api key", http_status=401, error="invalid api key")

    def invalid_param(
        code: int,
        message: str,
        *,
        version: str,
        error: str | None = None,
    ) -> JSONResponse:
        retry_invalid = invalid_param_limited(client_ip)
        if retry_invalid is not None:
            log.warning("[%s] 非法参数请求过多，已临时限流 ip=%s", rid, client_ip)
            # 超限后直接返回，不写数据库，避免已鉴权请求用非法参数刷日志
            return envelope(
                42901,
                "too many invalid requests",
                rid,
                http_status=429,
                retry_after=retry_invalid,
            )
        return finish(code, message, http_status=400, version=version, error=error or message)

    version = q.get("version", "3")  # 旧版客户端不发送 version，缺省按 3 处理
    if version not in ("3", "4"):
        return invalid_param(
            40002,
            f"unsupported version {version}",
            version=version,
            error=f"unsupported version {version}",
        )

    if version == "3":
        gt, challenge = q.get("gt"), q.get("challenge")
        if not gt or not challenge:
            return invalid_param(
                40001, "missing gt or challenge", version=version
            )
        request_record_meta = {}

        async def run_v3():
            return await solve_v3(
                gt, challenge, rid, meta_out=request_record_meta
            )

        task = run_v3
    else:
        captcha_id = q.get("captcha_id")
        if not captcha_id:
            return invalid_param(40001, "missing captcha_id", version=version)
        # 空字符串等同未发送；有值时原样透传，不做 any 处理（risk_type 可能是带签名的串）
        request_record_meta = {}
        task = lambda: solve_v4(
            captcha_id,
            q.get("risk_type") or None,
            q.get("user_info") or None,
            rid,
            meta_out=request_record_meta,
        )

    # 参数校验通过后才计限流，避免无效请求拿到会被客户端重试的 42901
    retry = rate_limited(client_ip)
    if retry is not None:
        log.warning("[%s] 触发限流 ip=%s", rid, client_ip)
        return finish(42901, "rate limited", http_status=429, retry_after=retry, version=version)

    # 排队 / 并发控制：v3 与 v4 使用独立配额，避免 v3 排队占满后饿死 v4
    semaphore = _v3_semaphore if version == "3" else _v4_semaphore
    if QUEUE_TIMEOUT <= 0:
        if semaphore.locked():
            return finish(50301, "service busy", http_status=503, version=version)
        await semaphore.acquire()
    else:
        try:
            await asyncio.wait_for(semaphore.acquire(), timeout=QUEUE_TIMEOUT)
        except asyncio.TimeoutError:
            return finish(50302, "queue timeout", http_status=503, version=version)

    log.info("[%s] 开始识别 version=%s ip=%s", rid, version, client_ip)
    attempted = True
    release_here = True
    try:
        if not MOCK_MODE:
            async def _run_holding_slot():
                try:
                    return await task()
                finally:
                    # 名额必须等底层浏览器/推理任务真正结束后才释放
                    semaphore.release()

            worker_task = asyncio.create_task(_run_holding_slot())
            release_here = False
            _track_background_task(worker_task)
            data = await asyncio.wait_for(
                asyncio.shield(worker_task), timeout=SOLVE_TIMEOUT
            )
        else:
            data = await asyncio.wait_for(task(), timeout=SOLVE_TIMEOUT)
    except asyncio.TimeoutError:
        log.error("[%s] 识别超时", rid)
        if version == "4":
            resolved_type = request_record_meta.get("captcha_type") or "v4"
            resolved_solver = request_record_meta.get("solver") or "wulu"
            meta = {
                "error_stage": "timeout",
                "captcha_type": resolved_type,
                "challenge_expired": False,
                "solver": resolved_solver,
            }
            record_meta = {
                "error_stage": "timeout",
                "captcha_type": resolved_type,
                "challenge_expired": bool(
                    request_record_meta.get("challenge_expired", False)
                ),
                "solver": resolved_solver,
            }
        else:
            meta = {
                "error_stage": "timeout",
                "captcha_type": "v3",
                "challenge_expired": False,
                "solver": "playwright",
            }
            record_meta = request_record_meta or None
        return finish(
            50001,
            "solve timeout",
            http_status=504,
            version=version,
            error="solve timeout",
            meta=meta,
            record_meta=record_meta,
        )
    except Exception as exc:  # 识别失败一律普通非 0 码，客户端不会原样重发
        log.error("[%s] 识别失败: %s", rid, exc)
        if isinstance(exc, SolveFailure):
            meta = exc.meta()
        else:
            meta = {
                "error_stage": "unknown",
                "captcha_type": "v4" if version == "4" else "v3",
                "challenge_expired": False,
                "solver": "wulu" if version == "4" else "playwright",
            }
        return finish(
            50001,
            "solve failed",
            http_status=500,
            version=version,
            error=str(exc),
            meta=meta,
            record_meta=request_record_meta or None,
        )
    finally:
        if release_here:
            semaphore.release()

    log.info("[%s] 识别成功 version=%s", rid, version)
    return finish(
        0, "ok", data, version=version, record_meta=request_record_meta
    )
