"""运行时优化回归测试：限流缓存、设置/Key 缓存、异步日志、脱敏与非 ASCII 密码。"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio
import contextvars
import json
import logging
import os
import queue
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.update(
    MOCK_MODE="1",
    API_KEY="runtime-test-key",
    ADMIN_USERNAME="admin",
    ADMIN_PASSWORD="runtime-admin-pass",
    DATA_DIR=_TMP.name,
    MAX_CONCURRENCY="2",
    QUEUE_TIMEOUT="0.2",
    SOLVE_TIMEOUT="1",
    MOCK_DELAY="0",
    RATE_LIMIT_RPM="0",
    AUTH_FAIL_MAX="0",
    SELF_SERVICE_ENABLED="0",
    LOG_RETENTION_DAYS="30",
    LOG_MAX_ROWS="20000",
)

import httpx  # noqa: E402
import access  # noqa: E402
import admin  # noqa: E402
import blocking  # noqa: E402
import nine_solver as gs  # noqa: E402
import main as m  # noqa: E402
import slide_browser  # noqa: E402
import storage  # noqa: E402
from blocking import BlockingPool  # noqa: E402
from rate_limit import SlidingWindowLimiter  # noqa: E402

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def client_for(ip: str, port: int = 12345) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=m.app, client=(ip, port)),
        base_url="http://test",
    )


def test_rate_limiter():
    now = [100.0]
    limiter = SlidingWindowLimiter(
        10.0, max_keys=3, sweep_interval=10.0, clock=lambda: now[0]
    )
    check("限流窗口内前两次放行", limiter.consume("a", 2) is None and limiter.consume("a", 2) is None)
    wait = limiter.consume("a", 2)
    check("超过限制返回等待秒数且不追加事件", wait == 10, str(wait))
    now[0] = 105.0
    check("等待秒数随窗口推进减少", limiter.consume("a", 2) == 5)
    now[0] = 110.1
    check("时间窗过期后重新放行", limiter.consume("a", 2) is None)

    now2 = [0.0]
    capped = SlidingWindowLimiter(
        10.0, max_keys=3, sweep_interval=10.0, clock=lambda: now2[0]
    )
    for i in range(10):
        capped.record(f"key-{i}")
    check("限流缓存 key 数量不超过上限", len(capped) == 3, str(len(capped)))
    now2[0] = 111.0
    check("限流缓存会清理过期 key", capped.sweep() == 0 and len(capped) == 0)

    old_max = m.AUTH_FAIL_MAX
    ip = "203.0.113.9"
    m.AUTH_FAIL_MAX = 2
    m._auth_fail_limiter.clear(ip)
    try:
        m.record_auth_failure(ip)
        m.record_auth_failure(ip)
        retry = m.auth_fail_retry_after(ip)
        check("无效 Key 计数接入滑动窗口缓存", isinstance(retry, int) and retry > 0, str(retry))
    finally:
        m._auth_fail_limiter.clear(ip)
        m.AUTH_FAIL_MAX = old_max


def test_settings_cache():
    access.invalidate_settings_cache()
    orig_get = storage.get_settings
    calls = {"n": 0}

    def counted(keys):
        calls["n"] += 1
        return orig_get(keys)

    storage.get_settings = counted
    try:
        s1 = access.get_settings()
        s2 = access.get_settings()
        check("设置读取命中进程内缓存", calls["n"] == 1 and s1 == s2, f"calls={calls['n']}")
        access.update_settings(public_base_url="cache.example.com")
        check(
            "更新设置后缓存立即刷新",
            calls["n"] == 2
            and access.get_settings()["public_base_url"] == "https://cache.example.com"
            and calls["n"] == 2,
            f"calls={calls['n']}",
        )
        check("默认关闭本机免鉴权", access.bypass_reason("127.0.0.1") is None)
        access.update_settings(localhost_bypass=True)
        check("开启本机免鉴权后命中缓存", access.bypass_reason("127.0.0.1") == "本机免鉴权")
        access.update_settings(localhost_bypass=False)
        check("关闭本机免鉴权后缓存立即失效", access.bypass_reason("127.0.0.1") is None)
    finally:
        storage.get_settings = orig_get
        access.update_settings(localhost_bypass=False, ip_bypass_cidrs=[], public_base_url="")
        access.invalidate_settings_cache()


def test_key_cache():
    record, full_key = storage.create_api_key("cache-test-key")
    try:
        check("创建 Key 后 has_any_keys 为真", storage.has_any_keys() is True)
        check(
            "创建 Key 后可解析",
            storage.resolve_api_key(full_key) == {"id": record["id"], "name": "cache-test-key"},
        )
        storage.set_api_key_enabled(record["id"], False)
        check("停用 Key 后立即解析失败", storage.resolve_api_key(full_key) is None)
        storage.set_api_key_enabled(record["id"], True)
        check("重新启用 Key 后可解析", storage.resolve_api_key(full_key) is not None)
    finally:
        storage.delete_api_key(record["id"])
    check(
        "删除 Key 后解析失败且 has_any_keys 为假",
        storage.resolve_api_key(full_key) is None and storage.has_any_keys() is False,
    )


def test_key_cache_concurrent_mutation():
    errors = []

    def worker(index: int):
        for seq in range(15):
            record = None
            try:
                record, full_key = storage.create_api_key(
                    f"concurrent-{index}-{seq}"
                )
                if storage.resolve_api_key(full_key) is None:
                    errors.append(f"created key missing: {index}-{seq}")
                if not storage.has_any_keys():
                    errors.append(f"has_any_keys false: {index}-{seq}")
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
            finally:
                if record is not None:
                    storage.delete_api_key(record["id"])

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    check(
        "并发创建/解析/删除 Key 时缓存不会回退为旧快照",
        not errors,
        str(errors[:5]),
    )


def test_nine_details_race():
    class StubNine(gs.NineSolver):
        def __init__(self):
            self.labels = ["item"] * 9
            self.model_name = "stub"
            self.method = "dot"
            self.temperature = 100.0
            self.threshold = 0.25
            self.threshold_mode = "relative_max"
            self.max_matches = 5

        def encode_nine(self, image):
            layout = gs.NineLayout(
                cells=tuple((0, 0, 10, 10) for _ in range(9)),
                prompt_box=(0, 0, 5, 5),
                nine_bottom=30,
            )
            return {"layout": layout}

        def scores_from_encoded(
            self,
            encoded,
            *,
            method=None,
            temperature=None,
            include_top_labels=True,
        ):
            import numpy as np

            scores = np.array([0.9, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])
            prompt_probs = np.full(9, 1 / 9)
            cell_probs = np.tile(prompt_probs, (9, 1))
            top_labels = (
                [[("item", 0.11)] for _ in range(9)]
                if include_top_labels
                else None
            )
            return scores, prompt_probs, cell_probs, top_labels

    stub = StubNine()
    res = stub.solve(b"stub-image")
    check(
        "NineSolver 默认不生成详情且不写共享 last_details",
        res.details is None and not hasattr(stub, "last_details"),
        str(getattr(res, "details", None)),
    )
    res_detail = stub.solve(b"stub-image", include_details=True)
    check(
        "NineSolver 仅在 include_details=True 时生成完整详情",
        res_detail.details is not None
        and res_detail.details.get("solver") == "nine"
        and res_detail.details.get("matched") == [0]
        and len(res_detail.details.get("prompt_top", [])) > 0
        and len(res_detail.details.get("cells", [])) == 9
        and not hasattr(stub, "last_details"),
        str(getattr(res_detail, "details", None)),
    )
    hybrid_default = gs.HybridClickSolver(nine_solver=stub, classic_solver=object())
    hybrid_default_result = hybrid_default.solve(b"stub-image")
    check(
        "HybridClickSolver 默认不开启详情",
        hybrid_default_result.details is None and hybrid_default.last_details is None,
        str(getattr(hybrid_default_result, "details", None)),
    )
    hybrid_detail = gs.HybridClickSolver(
        nine_solver=stub, classic_solver=object(), include_details=True
    )
    hybrid_detail_result = hybrid_detail.solve(b"stub-image")
    check(
        "HybridClickSolver 捕获模式开启详情并保留 last_details",
        hybrid_detail_result.details is not None
        and hybrid_detail_result.details.get("matched") == [0]
        and hybrid_detail.last_details == hybrid_detail_result.details,
        str(hybrid_detail.last_details),
    )

    class LegacyNine:
        last_details = {"solver": "nine"}

        def solve(self, image):
            return {"nine": True}

    hybrid_legacy = gs.HybridClickSolver(nine_solver=LegacyNine(), classic_solver=object())
    legacy_res = hybrid_legacy.solve(b"fake")
    check(
        "HybridClickSolver 兼容旧求解器 last_details",
        legacy_res == {"nine": True} and hybrid_legacy.last_details == {"solver": "nine"},
    )

    class ConcurrentNine:
        last_details = None

        def __init__(self):
            self.barrier = threading.Barrier(2)

        def solve(self, image):
            label = image.decode("utf-8")
            # 模拟旧实现写共享属性，验证并发下不会互相串详情
            self.last_details = {"request": label}
            self.barrier.wait(timeout=5)
            return gs.NineClickResult(
                coords=[(1.0, 2.0)],
                confidences=[0.9],
                k=1,
                m=9,
                margin=0.1,
                nine_indices=[0],
                details={"request": label},
            )

    shared = ConcurrentNine()
    results = {}

    def worker(label):
        hybrid = gs.HybridClickSolver(nine_solver=shared, classic_solver=object())
        try:
            out = hybrid.solve(label.encode("utf-8"))
            results[label] = (out.details, hybrid.last_details)
        except Exception as exc:  # pragma: no cover - 出错时用于诊断
            results[label] = exc

    threads = [
        threading.Thread(target=worker, args=(label,))
        for label in ("first", "second")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    check(
        "并发九宫格详情随结果返回不串扰",
        results.get("first") == ({"request": "first"}, {"request": "first"})
        and results.get("second") == ({"request": "second"}, {"request": "second"}),
        str(results),
    )

    class DetailResult:
        coords = [(1.0, 2.0)]
        confidences = [0.9]
        k = 1
        m = 9
        margin = 0.2
        nine_indices = [0]
        details = {"request": "capture"}

    class StaleDetailSolver:
        last_details = {"request": "stale"}

        def solve(self, image):
            return DetailResult()

    with tempfile.TemporaryDirectory() as tmp:
        cap = m._CapturingClickSolver(Path(tmp), solver=StaleDetailSolver())
        cap.solve(b"\xff\xd8\xff\xe0img")
        rec = json.loads((Path(tmp) / "click_01.json").read_text(encoding="utf-8"))
        check("样本记录优先使用结果携带的 details", rec.get("details") == {"request": "capture"}, str(rec))

    with tempfile.TemporaryDirectory() as tmp:
        cap_solver = gs.HybridClickSolver(nine_solver=stub, classic_solver=object())
        cap = m._CapturingClickSolver(Path(tmp), solver=cap_solver)
        cap.solve(b"\xff\xd8\xff\xe0img")
        rec = json.loads((Path(tmp) / "click_01.json").read_text(encoding="utf-8"))
        check(
            "_CapturingClickSolver 自动开启 Hybrid 详情",
            cap_solver.include_details is True
            and rec.get("details", {}).get("matched") == [0],
            str(rec),
        )


def test_access_200_log_filter():
    filt = m.Access200Filter()
    records = {
        "健康检查 200": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '127.0.0.1:54532 - "GET /health HTTP/1.1" 200', (), None,
        ),
        "健康检查带查询参数 200": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '127.0.0.1:54533 - "GET /health?probe=1 HTTP/1.1" 200', (), None,
        ),
        "管理后台 200": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '192.168.0.2:57722 - "GET /api/admin/settings HTTP/1.1" 200 OK', (), None,
        ),
        "识别接口 200": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '172.20.0.1:48392 - "GET /solve?version=3 HTTP/1.1" 200', (), None,
        ),
        "静态资源 200": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '192.168.0.2:51899 - "GET /admin/assets/index.js HTTP/1.1" 200', (), None,
        ),
        "未授权 401": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '192.168.0.2:65156 - "GET /api/admin/me HTTP/1.1" 401 Unauthorized', (), None,
        ),
        "服务错误 500": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '192.168.0.2:65156 - "GET /solve HTTP/1.1" 500 Internal Server Error', (), None,
        ),
        "健康检查失败 503": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '127.0.0.1:54532 - "GET /health HTTP/1.1" 503', (), None,
        ),
        "uvicorn 参数形式 200": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '%s - "%s %s HTTP/%s" %d',
            ("192.168.0.2:57722", "GET", "/api/admin/keys", "1.1", 200), None,
        ),
        "uvicorn 参数形式 400": logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '%s - "%s %s HTTP/%s" %d',
            ("192.168.0.2:57722", "POST", "/api/admin/login", "1.1", 400), None,
        ),
    }
    check(
        "所有 200 访问日志被过滤，非 200 访问日志保留",
        all(
            (filt.filter(records[name]) is False)
            if name.endswith("200") or " 200 " in name or name == "uvicorn 参数形式 200"
            else (filt.filter(records[name]) is True)
            for name in records
        ),
        {name: filt.filter(rec) for name, rec in records.items()},
    )
    access_logger = logging.getLogger("uvicorn.access")
    check(
        "200 访问日志过滤器已安装",
        any(isinstance(item, m.Access200Filter) for item in access_logger.filters),
        str(access_logger.filters),
    )


def test_clip_lazy_text():
    old_ort = sys.modules.get("onnxruntime")
    old_tok = sys.modules.get("tokenizers")
    created = []

    class FakeOptions:
        pass

    class FakeSession:
        def __init__(self, path, sess_options=None, providers=None):
            self.path = path
            created.append(path)

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = FakeOptions
    fake_ort.InferenceSession = FakeSession
    sys.modules["onnxruntime"] = fake_ort
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "vision_model.onnx").write_bytes(b"vision")
            backbone = gs.ClipBackbone("clip-vit-base-patch32", root)
            check(
                "ClipBackbone 初始化只加载视觉模型",
                backbone._text is None
                and backbone._tokenizer is None
                and len(created) == 1
                and created[0].endswith("vision_model.onnx"),
                str(created),
            )
            missing_text = False
            try:
                backbone._ensure_text()
            except FileNotFoundError as exc:
                missing_text = (
                    "text_model.onnx" in str(exc) and "tokenizer.json" in str(exc)
                )
            check(
                "文本模型懒加载缺失时给出明确错误且不提前加载",
                missing_text and backbone._text is None and len(created) == 1,
                str(created),
            )
            (root / "text_model.onnx").write_bytes(b"text")
            (root / "tokenizer.json").write_bytes(b"{}")

            class FakeTokenizer:
                @classmethod
                def from_file(cls, path):
                    return cls()

            fake_tokenizers = types.ModuleType("tokenizers")
            fake_tokenizers.Tokenizer = FakeTokenizer
            sys.modules["tokenizers"] = fake_tokenizers
            session1, tokenizer1 = backbone._ensure_text()
            session2, tokenizer2 = backbone._ensure_text()
            check(
                "文本模型仅在首次需要时加载一次",
                session1 is session2
                and tokenizer1 is tokenizer2
                and len(created) == 2
                and created[1].endswith("text_model.onnx"),
                str(created),
            )
    finally:
        if old_ort is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = old_ort
        if old_tok is None:
            sys.modules.pop("tokenizers", None)
        else:
            sys.modules["tokenizers"] = old_tok


def test_async_logging():
    record, _ = storage.create_api_key("log-test-key")
    try:
        for i in range(5):
            success = i % 2 == 0
            storage.record_request(
                request_id=f"rt-{i}",
                key_id=record["id"],
                key_name=record["name"],
                version="3",
                code=0 if success else 50001,
                http_status=200 if success else 500,
                success=success,
                latency_ms=10.0 + i,
                ip="198.51.100.7",
                error=None if success else "boom",
                attempted=True,
                captcha_type="nine",
                error_stage=None if success else "verify",
                challenge_expired=False,
                solver="nine",
            )
        check(
            "后台日志写线程已启动",
            storage._log_writer_thread is not None and storage._log_writer_thread.is_alive(),
        )
        listed = storage.list_requests(limit=100, key_id=record["id"])
        check(
            "异步日志查询前自动 flush 且立即可见",
            listed["total"] == 5 and len(listed["items"]) == 5,
            str(listed["total"]),
        )
        key_row = next(k for k in storage.list_api_keys() if k["id"] == record["id"])
        check(
            "Key 调用次数与成功次数批量汇总正确",
            key_row["use_count"] == 5 and key_row["success_count"] == 3,
            str(key_row),
        )
        overview = storage.overview()
        check(
            "仪表盘统计包含批量写入的日志",
            overview["all"]["total"] >= 5 and overview["all"]["success"] >= 3,
            str(overview["all"]),
        )
        storage.flush_pending()
        storage.flush_pending()
        check("无待写日志时 flush_pending 幂等", True)
    finally:
        storage.delete_api_key(record["id"])


def test_slide_browser_helpers():
    check(
        "浏览器超时阶段映射为 timeout",
        slide_browser.map_result_stage("timeout") == ("timeout", False),
    )
    check(
        "缺口检测在全画布范围做轮廓掩码匹配",
        "geetest_canvas_slice" in slide_browser._DETECT_JS
        and "holeMask" in slide_browser._DETECT_JS
        and "for (let dx = -pieceLeft; dx <= w - pieceLeft - pieceW; dx++)"
        in slide_browser._DETECT_JS
        and "hasPiece" in slide_browser._DETECT_JS,
    )
    check(
        "形状匹配低分时不再采用错误 matchX",
        slide_browser._shape_match_ok({"hasPiece": True, "matchX": 80, "matchScore": 0.997})
        and not slide_browser._shape_match_ok(
            {"hasPiece": True, "matchX": -5, "matchScore": 0.007}
        )
        and slide_browser._resolve_slide_distance(
            {
                "hasPiece": True,
                "matchX": 80,
                "matchScore": 0.997,
                "left": 86,
                "pieceLeft": 6,
                "scale": 1.0,
            }
        )
        == 80.0
        and slide_browser._resolve_slide_distance(
            {
                "hasPiece": False,
                "matchX": -5,
                "matchScore": 0.007,
                "left": 140,
                "pieceLeft": 6,
                "minX": 1,
                "scale": 1.0,
            }
        )
        == 134.0
        and slide_browser._resolve_slide_distance(
            {"hasPiece": False, "left": 140, "pieceLeft": -1, "scale": 0.5}
        )
        == 70.0,
        "shape fallback distance",
    )
    track = slide_browser._human_track(120.0)
    times = [p[2] for p in track]
    check(
        "拟人轨迹非空、时间递增且落点接近目标",
        bool(track)
        and len(track) <= 1600
        and all(t > 0 for t in times)
        and all(b > a for a, b in zip(times, times[1:]))
        and abs(track[-1][0] - 120.0) <= 6.0,
        f"len={len(track)} last={track[-1] if track else None}",
    )
    class FakeMouse:
        def __init__(self):
            self.moves = []
            self.clicks = []

        def move(self, x, y, steps=1):
            self.moves.append((float(x), float(y)))

        def down(self):
            self.clicks.append("down")

        def up(self):
            self.clicks.append("up")

    fake_mouse = FakeMouse()
    orig_sleep = time.sleep
    time.sleep = lambda _seconds: None
    try:
        slide_browser._human_scan(fake_mouse)
        slide_browser._click_human(fake_mouse, {"x": 500, "y": 400, "width": 40, "height": 40})
    finally:
        time.sleep = orig_sleep
    check(
        "雷达点击前有人性化扫视与多步接近",
        len(fake_mouse.moves) >= 20
        and fake_mouse.clicks == ["down", "up"]
        and all(0 <= x <= 1280 and 0 <= y <= 900 for x, y in fake_mouse.moves)
        and any(x > 200 and y > 100 for x, y in fake_mouse.moves),
        f"moves={len(fake_mouse.moves)} clicks={fake_mouse.clicks}",
    )

    old_backend = os.environ.get("PLAYWRIGHT_MOUSE_BACKEND")
    old_ensure_display = slide_browser._ensure_virtual_display
    old_subprocess_run = slide_browser.subprocess.run
    xdo_calls = []

    class FakeCompleted:
        def __init__(self, stdout="", returncode=0):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = returncode

    def fake_subprocess_run(cmd, **kwargs):
        xdo_calls.append((cmd, kwargs))
        if "getmouselocation" in cmd:
            return FakeCompleted(stdout="X=113\nY=327\nSCREEN=0\n")
        return FakeCompleted()

    try:
        slide_browser._ensure_virtual_display = lambda: ":99"
        os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = "auto"
        auto_runtime = slide_browser._resolve_mouse_runtime()
        os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = "cdp"
        cdp_runtime = slide_browser._resolve_mouse_runtime()
        slide_browser.subprocess.run = fake_subprocess_run
        xdo_mouse = slide_browser._XdotoolMouse(":99", offset_x=10, offset_y=20)
        pos = xdo_mouse.position()
        xdo_mouse.move(100.4, 200.6)
        xdo_mouse.down()
        xdo_mouse.up()
        check(
            "虚拟显示自动选择 xdotool 并可用环境变量切回 CDP",
            auto_runtime == ("xdotool", ":99") and cdp_runtime == ("cdp", None),
            f"auto={auto_runtime} cdp={cdp_runtime}",
        )
        check(
            "xdotool 鼠标按页面偏移换算屏幕坐标并发送系统事件",
            pos == (103.0, 307.0)
            and [cmd for cmd, _ in xdo_calls] == [
                ["xdotool", "getmouselocation", "--shell"],
                ["xdotool", "mousemove", "110", "221"],
                ["xdotool", "mousedown", "1"],
                ["xdotool", "mouseup", "1"],
            ]
            and all(kwargs.get("env", {}).get("DISPLAY") == ":99" for _, kwargs in xdo_calls),
            str([cmd for cmd, _ in xdo_calls]),
        )
    finally:
        slide_browser._ensure_virtual_display = old_ensure_display
        slide_browser.subprocess.run = old_subprocess_run
        if old_backend is None:
            os.environ.pop("PLAYWRIGHT_MOUSE_BACKEND", None)
        else:
            os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = old_backend
    ua = slide_browser._browser_user_agent(type("B", (), {"version": "142.0.6000.1"})())
    check(
        "无头 UA 使用实际 Chromium 主版本",
        "Chrome/142.0.0.0" in ua and "HeadlessChrome" not in ua,
        ua,
    )


def test_playwright_browser_reuse():
    old_available = slide_browser._playwright_available
    old_sync = slide_browser._sync_playwright
    old_ready = slide_browser._playwright_ready_cache
    main_thread = threading.get_ident()
    launch_threads = []
    launch_kwargs_list = []
    context_threads = []
    context_kwargs_list = []
    page_requests = []
    browsers = []
    managers = []

    class FakeRoute:
        def __init__(self):
            self.fulfilled = None

        def fulfill(self, **kwargs):
            self.fulfilled = kwargs

    class FakePage:
        def __init__(self):
            self.routes = []

        def route(self, pattern, handler):
            self.routes.append((pattern, handler))

        def goto(self, url, wait_until=None, timeout=None):
            for pattern, handler in self.routes:
                if pattern == f"{slide_browser.PAGE_ORIGIN}/**":
                    route = FakeRoute()
                    handler(route)
                    page_requests.append((url, route.fulfilled))
            return None

        def wait_for_function(self, script, timeout=None):
            return None

        def evaluate(self, script):
            return None if script == "window.__error" else False

        def locator(self, selector):
            raise AssertionError("not reached")

    class FakeContext:
        def __init__(self, browser, kwargs):
            self.browser = browser
            self.kwargs = kwargs
            self.init_scripts = []
            self.closed = False
            context_kwargs_list.append(kwargs)

        def add_init_script(self, script):
            self.init_scripts.append(script)

        def new_page(self):
            context_threads.append(threading.get_ident())
            if self.browser.fail_next_context:
                self.browser.fail_next_context = False
                raise RuntimeError("simulated browser crash")
            return FakePage()

        def close(self):
            self.closed = True

    class FakeBrowser:
        version = "131.0.0.0"

        def __init__(self):
            self.connected = True
            self.close_count = 0
            self.contexts = []
            self.fail_next_context = False

        def is_connected(self):
            return self.connected

        def new_context(self, **kwargs):
            ctx = FakeContext(self, kwargs)
            self.contexts.append(ctx)
            return ctx

        def close(self):
            self.close_count += 1
            self.connected = False

    class FakeChromium:
        def launch(self, **kwargs):
            launch_threads.append(threading.get_ident())
            launch_kwargs_list.append(kwargs)
            browser = FakeBrowser()
            browsers.append(browser)
            return browser

    class FakePlaywright:
        def __init__(self):
            self.chromium = FakeChromium()

    class FakeManager:
        def __init__(self):
            self.playwright = FakePlaywright()
            self.exited = False
            managers.append(self)

        def __enter__(self):
            return self.playwright

        def __exit__(self, exc_type, exc, tb):
            self.exited = True
            return False

    def fake_sync_playwright():
        return FakeManager()

    old_backend = os.environ.get("PLAYWRIGHT_MOUSE_BACKEND")
    os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = "cdp"
    old_resolve_runtime = slide_browser._resolve_mouse_runtime
    try:
        slide_browser.shutdown_browser_worker(wait=True)
        slide_browser._playwright_available = True
        slide_browser._sync_playwright = fake_sync_playwright
        r1 = slide_browser.solve_v3_with_playwright("gt-1", "ch-1")
        r2 = slide_browser.solve_v3_with_playwright("gt-2", "ch-2")
        check(
            "Playwright 兜底复用同一个浏览器进程",
            r1.get("stage") == "not_ready"
            and r2.get("stage") == "not_ready"
            and len(browsers) == 1
            and len(launch_threads) == 1
            and len(browsers[0].contexts) == 2
            and all(ctx.closed for ctx in browsers[0].contexts),
            f"browsers={len(browsers)} stages={r1.get('stage')},{r2.get('stage')}",
        )
        check(
            "Playwright 兜底用真实 HTTP 源加载页面",
            len(page_requests) == 2
            and all(url == f"{slide_browser.PAGE_ORIGIN}/" for url, _ in page_requests)
            and all(
                body and body.get("status") == 200 and "new_captcha: true" in body.get("body", "")
                for _, body in page_requests
            ),
            str(page_requests)[:300],
        )
        launch_kwargs = launch_kwargs_list[0]
        launched_args = launch_kwargs.get("args", [])
        check(
            "Playwright 使用新版无头并去除自动化启动标记",
            launch_kwargs.get("headless") is False
            and "--headless=new" in launched_args
            and launch_kwargs.get("ignore_default_args") == ["--enable-automation"]
            and "--disable-gpu" not in launched_args
            and "--disable-software-rasterizer" not in launched_args
            and not any(a.startswith("--js-flags") for a in launched_args),
            str(launch_kwargs),
        )
        check(
            "无头上下文 UA 与实际 Chromium 版本一致且不再注入伪造脚本",
            "Chrome/131.0.0.0" in context_kwargs_list[0].get("user_agent", "")
            and "HeadlessChrome" not in context_kwargs_list[0].get("user_agent", "")
            and all(not ctx.init_scripts for ctx in browsers[0].contexts),
            str(context_kwargs_list[0]),
        )
        check(
            "Playwright 对象始终在专用工作线程中调用",
            len(managers) == 1
            and launch_threads[0] != main_thread
            and all(tid == launch_threads[0] for tid in context_threads),
            f"launch_threads={launch_threads} main={main_thread}",
        )
        browsers[0].connected = False
        r3 = slide_browser.solve_v3_with_playwright("gt-3", "ch-3")
        check(
            "浏览器断开后自动重启并继续兜底",
            r3.get("stage") == "not_ready"
            and len(browsers) == 2
            and browsers[0].close_count == 1
            and len(browsers[1].contexts) == 1,
            f"browsers={len(browsers)} stage={r3.get('stage')}",
        )
        browsers[1].fail_next_context = True
        r4 = slide_browser.solve_v3_with_playwright("gt-4", "ch-4")
        r5 = slide_browser.solve_v3_with_playwright("gt-5", "ch-5")
        check(
            "浏览器操作异常后自动关闭并重建会话",
            r4.get("stage") == "exception"
            and "simulated browser crash" in r4.get("error", "")
            and r5.get("stage") == "not_ready"
            and len(browsers) == 3
            and browsers[1].close_count >= 1
            and browsers[2].close_count == 0,
            f"r4={r4.get('stage')} r5={r5.get('stage')} browsers={len(browsers)}",
        )
        slide_browser._resolve_mouse_runtime = lambda *args, **kwargs: ("xdotool", ":99")
        r6 = slide_browser.solve_v3_with_playwright("gt-6", "ch-6")
        xdo_launch = launch_kwargs_list[-1]
        xdo_args = xdo_launch.get("args", [])
        check(
            "xdotool 模式在 Xvfb 中有头 kiosk 启动并标记鼠标后端",
            r6.get("stage") == "not_ready"
            and r6.get("mouse_backend") == "xdotool"
            and "--kiosk" in xdo_args
            and "--headless=new" not in xdo_args
            and xdo_launch.get("headless") is False
            and xdo_launch.get("env", {}).get("DISPLAY") == ":99",
            f"r6={r6} launch={xdo_launch}",
        )
    finally:
        slide_browser._resolve_mouse_runtime = old_resolve_runtime
        slide_browser.shutdown_browser_worker(wait=True)
        slide_browser._playwright_available = old_available
        slide_browser._sync_playwright = old_sync
        slide_browser._playwright_ready_cache = old_ready
        if old_backend is None:
            os.environ.pop("PLAYWRIGHT_MOUSE_BACKEND", None)
        else:
            os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = old_backend

def test_multi_display_allocation():
    old_which = slide_browser.shutil.which
    old_popen = slide_browser.subprocess.Popen
    old_exists = slide_browser.os.path.exists
    old_usable = slide_browser._display_usable
    old_sleep = slide_browser.time.sleep
    old_reserved = set(slide_browser._reserved_displays)

    class FakeProc:
        def __init__(self, cmd):
            self.cmd = cmd
            self.terminated = False
            self.killed = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.killed = True

    procs = []

    def fake_popen(cmd, **kwargs):
        proc = FakeProc(cmd)
        procs.append(proc)
        return proc

    slide_browser._reserved_displays.clear()
    first = second = None
    try:
        slide_browser.shutil.which = lambda name: f"/usr/bin/{name}"
        slide_browser.subprocess.Popen = fake_popen
        slide_browser.os.path.exists = lambda path: False
        slide_browser._display_usable = lambda display: True
        slide_browser.time.sleep = lambda seconds: None
        first = slide_browser._spawn_private_virtual_display()
        second = slide_browser._spawn_private_virtual_display()
        check(
            "多 worker 分配互不重复的独立 Xvfb display",
            bool(first)
            and bool(second)
            and first[0] == ":99"
            and second[0] == ":100"
            and first[1] is not second[1]
            and procs[0].cmd[1] == ":99"
            and procs[1].cmd[1] == ":100",
            f"first={first[0] if first else None} second={second[0] if second else None}",
        )
    finally:
        if first:
            slide_browser._terminate_xvfb(first[1])
            slide_browser._release_virtual_display(first[0])
        if second:
            slide_browser._terminate_xvfb(second[1])
            slide_browser._release_virtual_display(second[0])
        slide_browser._reserved_displays.clear()
        slide_browser._reserved_displays.update(old_reserved)
        slide_browser.shutil.which = old_which
        slide_browser.subprocess.Popen = old_popen
        slide_browser.os.path.exists = old_exists
        slide_browser._display_usable = old_usable
        slide_browser.time.sleep = old_sleep


def test_browser_worker_pool():
    old_available = slide_browser._playwright_available
    old_sync = slide_browser._sync_playwright
    old_ready = slide_browser._playwright_ready_cache
    old_which = slide_browser.shutil.which
    old_spawn = slide_browser._spawn_private_virtual_display
    old_usable = slide_browser._display_usable
    old_backend = os.environ.get("PLAYWRIGHT_MOUSE_BACKEND")
    os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = "xdotool"

    main_thread = threading.get_ident()
    launch_records = []
    browsers = []
    managers = []
    procs = []
    spawn_lock = threading.Lock()
    pair_cond = threading.Condition()
    arrived = [0]

    class FakeProc:
        def __init__(self, display):
            self.display = display
            self.terminated = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminated = True

    def fake_spawn():
        with spawn_lock:
            display = f":{99 + len(procs)}"
            proc = FakeProc(display)
            procs.append(proc)
            return display, proc

    def wait_for_pair():
        with pair_cond:
            arrived[0] += 1
            if arrived[0] >= 2:
                pair_cond.notify_all()
            else:
                pair_cond.wait_for(lambda: arrived[0] >= 2, timeout=5)

    class FakeRoute:
        def __init__(self):
            self.fulfilled = None

        def fulfill(self, **kwargs):
            self.fulfilled = kwargs

    class FakePage:
        def __init__(self, browser):
            self.browser = browser
            self.routes = []

        def route(self, pattern, handler):
            self.routes.append((pattern, handler))

        def goto(self, url, wait_until=None, timeout=None):
            for pattern, handler in self.routes:
                if pattern == f"{slide_browser.PAGE_ORIGIN}/**":
                    route = FakeRoute()
                    handler(route)
            wait_for_pair()
            return None

        def wait_for_function(self, script, timeout=None):
            return None

        def evaluate(self, script):
            return None if script == "window.__error" else False

        def locator(self, selector):
            raise AssertionError("not reached")

    class FakeContext:
        def __init__(self, browser, kwargs):
            self.browser = browser
            self.kwargs = kwargs
            self.closed = False

        def new_page(self):
            if self.browser.fail_next_context:
                self.browser.fail_next_context = False
                raise RuntimeError("simulated browser crash")
            return FakePage(self.browser)

        def close(self):
            self.closed = True

    class FakeBrowser:
        version = "131.0.0.0"

        def __init__(self, display):
            self.display = display
            self.connected = True
            self.close_count = 0
            self.contexts = []
            self.fail_next_context = False

        def is_connected(self):
            return self.connected

        def new_context(self, **kwargs):
            ctx = FakeContext(self, kwargs)
            self.contexts.append(ctx)
            return ctx

        def close(self):
            self.close_count += 1
            self.connected = False

    class FakeChromium:
        def launch(self, **kwargs):
            display = kwargs.get("env", {}).get("DISPLAY")
            browser = FakeBrowser(display)
            browsers.append(browser)
            launch_records.append((threading.get_ident(), display, kwargs))
            return browser

    class FakePlaywright:
        def __init__(self):
            self.chromium = FakeChromium()

    class FakeManager:
        def __init__(self):
            self.playwright = FakePlaywright()
            self.exited = False
            managers.append(self)

        def __enter__(self):
            return self.playwright

        def __exit__(self, exc_type, exc, tb):
            self.exited = True
            return False

    def fake_sync_playwright():
        return FakeManager()

    def solve_args(gt):
        return (
            slide_browser._empty_result(),
            gt,
            f"ch-{gt}",
            slide_browser.script_config(),
            False,
            5000,
            None,
        )

    pool = slide_browser._BrowserWorkerPool(2)
    try:
        slide_browser._playwright_available = True
        slide_browser._sync_playwright = fake_sync_playwright
        slide_browser.shutil.which = lambda name: f"/usr/bin/{name}"
        slide_browser._spawn_private_virtual_display = fake_spawn
        slide_browser._display_usable = lambda display: True

        results = [None, None]
        errors = []

        def run_solve(idx):
            try:
                results[idx] = pool.solve(*solve_args(f"gt-{idx}"))
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [
            threading.Thread(target=run_solve, args=(idx,), name=f"test-v3-{idx}")
            for idx in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        displays = {record[1] for record in launch_records}
        launch_threads = {record[0] for record in launch_records}
        check(
            "两个 v3 worker 并行运行并各自使用独立 Xvfb display",
            not errors
            and all(r and r.get("stage") == "not_ready" for r in results)
            and len(browsers) == 2
            and len(managers) == 2
            and len(launch_records) == 2
            and len(launch_threads) == 2
            and main_thread not in launch_threads
            and displays == {":99", ":100"}
            and all(record[2].get("headless") is False for record in launch_records)
            and all("--kiosk" in record[2].get("args", []) for record in launch_records),
            f"errors={errors} results={results} displays={displays} records={len(launch_records)}",
        )

        worker0 = pool._workers[0]
        worker0_display = worker0._display._display
        target_browser = next(
            (b for b in browsers if b.display == worker0_display), None
        )
        other_browser = next(
            (b for b in browsers if b.display != worker0_display), None
        )
        assert target_browser is not None and other_browser is not None
        target_browser.fail_next_context = True
        crashed = worker0.submit(*solve_args("gt-crash")).result(timeout=5)
        recovered = worker0.submit(*solve_args("gt-recover")).result(timeout=5)
        check(
            "单个 worker 浏览器异常只重建自身，不影响其他 worker",
            crashed.get("stage") == "exception"
            and "simulated browser crash" in crashed.get("error", "")
            and recovered.get("stage") == "not_ready"
            and target_browser.close_count >= 1
            and other_browser.close_count == 0
            and len(browsers) == 3,
            f"crashed={crashed.get('stage')} recovered={recovered.get('stage')} "
            f"target_closed={target_browser.close_count} other_closed={other_browser.close_count}",
        )
    finally:
        pool.shutdown(wait=True, timeout=5)
        slide_browser.shutil.which = old_which
        slide_browser._spawn_private_virtual_display = old_spawn
        slide_browser._display_usable = old_usable
        slide_browser._playwright_available = old_available
        slide_browser._sync_playwright = old_sync
        slide_browser._playwright_ready_cache = old_ready
        if old_backend is None:
            os.environ.pop("PLAYWRIGHT_MOUSE_BACKEND", None)
        else:
            os.environ["PLAYWRIGHT_MOUSE_BACKEND"] = old_backend

    check(
        "关闭 worker 池会清理全部浏览器、Playwright 与 Xvfb 进程",
        bool(browsers)
        and all(browser.close_count >= 1 for browser in browsers)
        and bool(managers)
        and all(manager.exited for manager in managers)
        and len(procs) == 2
        and all(proc.terminated for proc in procs),
        f"browsers={[b.close_count for b in browsers]} managers={[m.exited for m in managers]} "
        f"procs={[(p.display, p.terminated) for p in procs]}",
    )


async def test_blocking_pool():
    pool = BlockingPool(max_workers=1, thread_name_prefix="test-blocking")
    first_started = threading.Event()
    release_first = threading.Event()
    second_started = threading.Event()
    active = []
    active_lock = threading.Lock()
    peak = [0]

    def enter(name):
        with active_lock:
            active.append(name)
            peak[0] = max(peak[0], len(active))

    def leave(name):
        with active_lock:
            if name in active:
                active.remove(name)

    def first():
        enter("first")
        first_started.set()
        try:
            if not release_first.wait(3):
                raise RuntimeError("first timeout")
            return "first"
        finally:
            leave("first")

    def second():
        enter("second")
        second_started.set()
        leave("second")
        return "second"

    try:
        t1 = asyncio.create_task(pool.run(first))
        started = await asyncio.to_thread(first_started.wait, 1.0)
        check("阻塞任务池启动首个任务", started)
        t1.cancel()
        cancelled = False
        try:
            await t1
        except asyncio.CancelledError:
            cancelled = True
        check("取消等待中的阻塞任务立即返回", cancelled)
        t2 = asyncio.create_task(pool.run(second))
        await asyncio.sleep(0.15)
        check(
            "取消/超时后旧线程结束前新任务不会突破并发上限",
            not second_started.is_set() and not t2.done(),
            f"second_started={second_started.is_set()} done={t2.done()}",
        )
        release_first.set()
        result = await asyncio.wait_for(t2, timeout=2.0)
        check(
            "旧线程结束后排队的阻塞任务正常执行",
            result == "second" and peak[0] == 1,
            f"result={result} peak={peak[0]}",
        )
    finally:
        release_first.set()
        pool.shutdown(wait=True)

    pool2 = BlockingPool(max_workers=1, thread_name_prefix="test-blocking-2")
    block_started = threading.Event()
    release_block = threading.Event()
    third_started = threading.Event()

    def blocker():
        block_started.set()
        if not release_block.wait(3):
            raise RuntimeError("blocker timeout")
        return "blocker"

    def third():
        third_started.set()
        return "third"

    try:
        running = asyncio.create_task(pool2.run(blocker))
        await asyncio.to_thread(block_started.wait, 1.0)
        queued = asyncio.create_task(pool2.run(third))
        await asyncio.sleep(0.05)
        queued.cancel()
        try:
            await queued
        except asyncio.CancelledError:
            pass
        release_block.set()
        result_blocker = await asyncio.wait_for(running, timeout=2.0)
        result_third = await asyncio.wait_for(pool2.run(third), timeout=2.0)
        check(
            "取消排队中的阻塞任务不影响后续任务",
            result_blocker == "blocker"
            and result_third == "third"
            and third_started.is_set(),
            f"blocker={result_blocker} third={result_third}",
        )
    finally:
        release_block.set()
        pool2.shutdown(wait=True)

    cv = contextvars.ContextVar("test_blocking_context", default="missing")
    cv.set("request-context")
    pool3 = BlockingPool(max_workers=1, thread_name_prefix="test-blocking-3")
    try:
        inherited = await asyncio.wait_for(pool3.run(cv.get), timeout=2.0)
    finally:
        pool3.shutdown(wait=True)
    check(
        "BlockingPool 将请求上下文传播到工作线程",
        inherited == "request-context",
        repr(inherited),
    )


async def test_admin_db_offload():
    orig_overview = storage.overview
    started = threading.Event()
    release = threading.Event()

    def slow_overview():
        started.set()
        if not release.wait(5.0):
            raise RuntimeError("overview release timeout")
        return orig_overview()

    storage.overview = slow_overview
    task = None
    try:
        async with client_for("203.0.113.60", 12347) as admin_client:
            r = await admin_client.post(
                "/api/admin/login", json={"password": "runtime-admin-pass"}
            )
            check(
                "后台下放线程测试登录成功",
                r.status_code == 200 and r.json().get("ok") is True,
                r.text,
            )
            task = asyncio.create_task(admin_client.get("/api/admin/stats/overview"))
            entered = await asyncio.to_thread(started.wait, 2.0)
            check("后台统计查询已进入工作线程", entered)
            async with client_for("198.51.100.41", 12348) as caller:
                try:
                    r_solve = await asyncio.wait_for(
                        caller.get(
                            "/solve",
                            params={"gt": "g", "challenge": "offload-ch"},
                            headers={"X-API-Key": "runtime-test-key"},
                        ),
                        timeout=1.0,
                    )
                    solve_ok = (
                        r_solve.status_code == 200
                        and r_solve.json().get("code") == 0
                    )
                    detail = r_solve.text
                except Exception as exc:
                    solve_ok = False
                    detail = repr(exc)
                check(
                    "管理后台同步数据库查询期间 /solve 不被阻塞",
                    solve_ok,
                    detail,
                )
            release.set()
            r_overview = await asyncio.wait_for(task, timeout=3.0)
            j = r_overview.json()
            check(
                "后台统计查询恢复后返回正常结果",
                r_overview.status_code == 200
                and j.get("ok") is True
                and "all" in j
                and j.get("auth_enabled") is True,
                r_overview.text[:200],
            )
            task = None
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except Exception:
                pass
        storage.overview = orig_overview


async def test_api_integration():
    headers = {"X-API-Key": "runtime-test-key"}
    async with client_for("198.51.100.40") as caller:
        r = await caller.get(
            "/solve",
            params={"gt": "g", "challenge": "runtime-challenge"},
            headers=headers,
        )
        j = r.json()
        check("Mock 模式 /solve 成功", r.status_code == 200 and j.get("code") == 0, r.text)
        rid = j.get("request_id")

    async with client_for("127.0.0.1", 12346) as admin_client:
        r = await admin_client.post(
            "/api/admin/login", json={"password": "runtime-admin-pass"}
        )
        check("管理员登录成功", r.status_code == 200 and r.json().get("ok") is True, r.text)
        r = await admin_client.get("/api/admin/requests", params={"limit": 50})
        items = r.json().get("items", [])
        found = next((x for x in items if x.get("request_id") == rid), None)
        check(
            "管理后台读取日志前刷新异步队列",
            r.status_code == 200
            and found is not None
            and found.get("key_name") == "环境变量密钥"
            and found.get("success") is True,
            str(found),
        )
        r = await admin_client.get("/api/admin/stats/overview")
        overview = r.json()
        check(
            "管理后台统计接口包含刚完成的请求",
            r.status_code == 200
            and overview.get("all", {}).get("total", 0) >= 1,
            str(overview.get("all")),
        )


async def test_error_sanitization():
    async with client_for("198.51.100.30") as caller:
        r = await caller.get(
            "/solve",
            params={"gt": "g", "challenge": "x"},
            headers={"X-API-Key": "runtime-test-key"},
        )
        # 先做一次正常请求确保基础链路可用，再注入内部异常
        check("脱敏测试前置请求成功", r.status_code == 200, r.text)

    orig_solve_v3 = m.solve_v3

    async def raise_internal(gt, challenge, rid="", meta_out=None):
        raise RuntimeError("hidden-solve-secret")

    m.solve_v3 = raise_internal
    try:
        async with client_for("198.51.100.31") as caller:
            r = await caller.get(
                "/solve",
                params={"gt": "g", "challenge": "c"},
                headers={"X-API-Key": "runtime-test-key"},
            )
            j = r.json()
            check(
                "识别失败 HTTP 响应不泄露内部异常文本",
                r.status_code == 500
                and j.get("code") == 50001
                and j.get("message") == "solve failed"
                and "hidden-solve-secret" not in r.text,
                r.text,
            )
            rid = j.get("request_id")
        items = storage.list_requests(limit=100)["items"]
        logged = next((x for x in items if x.get("request_id") == rid), None)
        check(
            "内部异常详情仍保留在服务端日志中",
            logged is not None and "hidden-solve-secret" in (logged.get("error") or ""),
            str(logged),
        )
    finally:
        m.solve_v3 = orig_solve_v3

    resp = await m.unhandled_exception_handler(None, RuntimeError("hidden-unhandled-secret"))
    body = json.loads(resp.body)
    check(
        "未处理异常响应返回固定 internal error",
        resp.status_code == 500
        and body.get("code") == 50000
        and body.get("message") == "internal error"
        and "hidden-unhandled-secret" not in resp.body.decode("utf-8"),
        str(body),
    )


async def test_non_ascii_admin_password():
    old_password = admin.ADMIN_PASSWORD
    ip = "203.0.113.50"
    admin.ADMIN_PASSWORD = "管理员密码-测试"
    admin._login_limiter.clear(ip)
    try:
        async with client_for(ip) as client:
            r = await client.post("/api/admin/login", json={"password": "管理员密码-测试"})
            check(
                "含非 ASCII 字符的管理员密码可正常登录",
                r.status_code == 200 and r.json().get("ok") is True,
                r.text,
            )
            r = await client.post("/api/admin/login", json={"password": "错误密码"})
            check(
                "非 ASCII 错误密码返回 401",
                r.status_code == 401 and r.json().get("ok") is False,
                r.text,
            )
    finally:
        admin.ADMIN_PASSWORD = old_password
        admin._login_limiter.clear(ip)


async def test_invalid_param_rate_limit():
    ip = "198.51.100.77"
    headers = {"X-API-Key": "runtime-test-key"}
    old_max = m.INVALID_PARAM_MAX
    m.INVALID_PARAM_MAX = 2
    m._invalid_param_limiter.clear(ip)
    try:
        async with client_for(ip) as caller:
            codes = []
            rids = []
            retry_after = None
            for idx in range(3):
                r = await caller.get(
                    "/solve",
                    params={"version": "3", "gt": "g"},
                    headers=headers,
                )
                j = r.json()
                codes.append(j.get("code"))
                rids.append(j.get("request_id"))
                if idx == 2:
                    retry_after = r.headers.get("retry-after")
        storage.flush_pending()
        items = storage.list_requests(limit=200)["items"]
        logged_ids = {x.get("request_id") for x in items}
        check(
            "已鉴权非法参数超限返回 42901 且不写日志",
            codes == [40001, 40001, 42901]
            and bool(retry_after)
            and rids[0] in logged_ids
            and rids[1] in logged_ids
            and rids[2] not in logged_ids,
            f"codes={codes} rids={rids} retry={retry_after}",
        )
    finally:
        m.INVALID_PARAM_MAX = old_max
        m._invalid_param_limiter.clear(ip)


async def test_v3_v4_independent_concurrency():
    headers = {"X-API-Key": "runtime-test-key"}
    orig_v3, orig_v4, orig_mock = m.solve_v3, m.solve_v4, m.MOCK_MODE
    v3_started = asyncio.Event()
    release_v3 = asyncio.Event()

    async def fake_v3(gt, challenge, rid="", meta_out=None):
        v3_started.set()
        await release_v3.wait()
        return {"challenge": challenge, "validate": "v3-independent-ok"}

    async def fake_v4(captcha_id, risk_type, user_info, rid="", meta_out=None):
        return {
            "captcha_id": captcha_id,
            "lot_number": "ln",
            "captcha_output": "co",
            "pass_token": "pt",
            "gen_time": "1",
        }

    m.solve_v3 = fake_v3
    m.solve_v4 = fake_v4
    m.MOCK_MODE = 1
    try:
        async with client_for("198.51.100.78") as caller:
            v3_task = asyncio.create_task(
                caller.get(
                    "/solve",
                    params={"gt": "g", "challenge": "v3-ch"},
                    headers=headers,
                )
            )
            await asyncio.wait_for(v3_started.wait(), timeout=1.0)
            r4 = await asyncio.wait_for(
                caller.get(
                    "/solve",
                    params={"version": "4", "captcha_id": "v4-cid"},
                    headers=headers,
                ),
                timeout=1.0,
            )
            v4_ok = r4.json().get("code") == 0 and not v3_task.done()
            release_v3.set()
            r3 = await asyncio.wait_for(v3_task, timeout=1.0)
            check(
                "v3 占用配额时 v4 可独立完成，不被 v3 饿死",
                v4_ok and r3.json().get("code") == 0,
                f"v4={r4.text} v3={r3.text}",
            )
    finally:
        release_v3.set()
        m.solve_v3, m.solve_v4, m.MOCK_MODE = orig_v3, orig_v4, orig_mock


async def test_v4_success_record_meta():
    headers = {"X-API-Key": "runtime-test-key"}
    orig_v4, orig_mock = m.solve_v4, m.MOCK_MODE
    orig_record = storage.record_request
    recorded = []
    seen_meta_out = []

    def capture_record(**kwargs):
        recorded.append(kwargs)

    async def fake_v4(captcha_id, risk_type, user_info, rid="", meta_out=None):
        seen_meta_out.append(meta_out)
        if meta_out is not None:
            meta_out.update(
                {
                    "captcha_type": "svg_icon",
                    "solver": "wulu",
                    "error_stage": None,
                    "challenge_expired": False,
                }
            )
        return {
            "captcha_id": captcha_id,
            "lot_number": "ln",
            "captcha_output": "out==",
            "pass_token": "pt",
            "gen_time": "1700000000",
        }

    m.solve_v4 = fake_v4
    m.MOCK_MODE = False
    storage.record_request = capture_record
    try:
        async with client_for("198.51.100.77") as caller:
            r = await caller.get(
                "/solve",
                params={"version": "4", "captcha_id": "cid-auto"},
                headers=headers,
            )
        j = r.json()
        rec = next(
            (x for x in recorded if x.get("request_id") == j.get("request_id")),
            None,
        )
        check(
            "V4 成功请求落库记录实际 captcha_type 与求解器",
            rec is not None
            and rec.get("captcha_type") == "svg_icon"
            and rec.get("solver") == "wulu"
            and rec.get("success") is True,
            str(rec),
        )
        check(
            "V4 成功响应仍仅包含原有 data 五字段",
            r.status_code == 200
            and j.get("code") == 0
            and set(j.get("data", {}))
            == {"captcha_id", "lot_number", "captcha_output", "pass_token", "gen_time"}
            and "captcha_type" not in j
            and "solver" not in j,
            r.text,
        )
        check(
            "成功路径向 solve_v4 传入独立 meta_out 字典",
            len(seen_meta_out) == 1 and isinstance(seen_meta_out[0], dict),
            repr(seen_meta_out),
        )
    finally:
        m.solve_v4, m.MOCK_MODE = orig_v4, orig_mock
        storage.record_request = orig_record


async def test_v4_failure_record_meta():
    headers = {"X-API-Key": "runtime-test-key"}
    orig_v4, orig_mock = m.solve_v4, m.MOCK_MODE
    orig_record = storage.record_request
    recorded = []

    def capture_record(**kwargs):
        recorded.append(kwargs)

    async def failing_v4(captcha_id, risk_type, user_info, rid="", meta_out=None):
        if meta_out is not None:
            meta_out.update(
                {
                    "captcha_type": "svg_icon",
                    "solver": "wulu",
                    "error_stage": "verify",
                    "challenge_expired": True,
                }
            )
        raise m.SolveFailure(
            "verify failed",
            stage="verify",
            captcha_type="v4",
            challenge_expired=True,
            solver="wulu",
        )

    m.solve_v4 = failing_v4
    m.MOCK_MODE = False
    storage.record_request = capture_record
    try:
        async with client_for("198.51.100.76") as caller:
            r = await caller.get(
                "/solve",
                params={"version": "4", "captcha_id": "cid-auto"},
                headers=headers,
            )
        j = r.json()
        rec = next(
            (x for x in recorded if x.get("request_id") == j.get("request_id")),
            None,
        )
        check(
            "V4 失败请求落库记录实际题型与失败阶段",
            rec is not None
            and rec.get("captcha_type") == "svg_icon"
            and rec.get("solver") == "wulu"
            and rec.get("error_stage") == "verify"
            and rec.get("challenge_expired") is True
            and rec.get("success") is False,
            str(rec),
        )
        check(
            "V4 失败响应仍保持通用 v4 字段兼容",
            r.status_code == 500
            and j.get("code") == 50001
            and j.get("captcha_type") == "v4"
            and j.get("solver") == "wulu"
            and j.get("error_stage") == "verify"
            and j.get("challenge_expired") is True,
            r.text,
        )
    finally:
        m.solve_v4, m.MOCK_MODE = orig_v4, orig_mock
        storage.record_request = orig_record


def test_restart_flushes_logs_and_shutdown_cleanup():
    orig_exec = admin.os.execve
    orig_flush = storage.flush_pending
    orig_sb_shutdown = slide_browser.shutdown_browser_worker
    orig_flag = admin._restart_scheduled
    events = []

    def fake_sb_shutdown(*, wait=True, timeout=5.0):
        events.append(("browser", wait, timeout))

    def fake_flush(timeout=10.0):
        events.append(("flush", timeout))

    def fake_exec(path, command, env):
        events.append(("exec", path))
        raise OSError("stop before exec")

    admin.os.execve = fake_exec
    storage.flush_pending = fake_flush
    slide_browser.shutdown_browser_worker = fake_sb_shutdown
    admin._restart_scheduled = True
    try:
        admin._perform_restart()
        check(
            "重启前关闭浏览器、刷新请求日志并按顺序执行 execve",
            events == [("browser", True, 3.0), ("flush", 3.0), ("exec", sys.executable)]
            and admin._restart_scheduled is False,
            str(events),
        )
    finally:
        admin.os.execve = orig_exec
        storage.flush_pending = orig_flush
        slide_browser.shutdown_browser_worker = orig_sb_shutdown
        admin._restart_scheduled = orig_flag

    orig_default_pool = blocking._default_pool
    orig_v4_pool = blocking._v4_pool

    class FakePool:
        def __init__(self, *, fail=False):
            self.wait_calls = []
            self.idle_calls = []
            self.fail = fail

        def shutdown(self, wait=False):
            self.wait_calls.append(wait)
            if self.fail:
                raise RuntimeError("pool shutdown failure")

        def wait_idle(self, timeout=None):
            self.idle_calls.append(timeout)
            return True

        def active_count(self):
            return 0

    fake_default = FakePool()
    fake_v4 = FakePool()
    blocking._default_pool = fake_default
    blocking._v4_pool = fake_v4
    try:
        blocking.shutdown_pools(wait=False)
        check(
            "shutdown_pools 同时关闭 v3 与 v4 阻塞任务池",
            fake_default.wait_calls == [False]
            and fake_v4.wait_calls == [False]
            and fake_default.idle_calls == []
            and fake_v4.idle_calls == [],
            f"v3={fake_default.wait_calls} v4={fake_v4.wait_calls}",
        )

        failing_default = FakePool(fail=True)
        normal_v4 = FakePool()
        blocking._default_pool = failing_default
        blocking._v4_pool = normal_v4
        blocking.shutdown_pools(wait=False)
        check(
            "一个阻塞任务池关闭异常时仍关闭另一个任务池",
            failing_default.wait_calls == [False]
            and normal_v4.wait_calls == [False],
            f"v3={failing_default.wait_calls} v4={normal_v4.wait_calls}",
        )

        timed_default = FakePool()
        timed_v4 = FakePool()
        blocking._default_pool = timed_default
        blocking._v4_pool = timed_v4
        blocking.shutdown_pools(wait=False, timeout=0.5)
        check(
            "shutdown_pools 在 timeout 给定时等待运行中任务并有界返回",
            len(timed_default.idle_calls) == 1
            and len(timed_v4.idle_calls) == 1
            and 0.0 <= timed_default.idle_calls[0] <= 0.5
            and 0.0 <= timed_v4.idle_calls[0] <= 0.5,
            f"v3={timed_default.idle_calls} v4={timed_v4.idle_calls}",
        )
    finally:
        blocking._default_pool = orig_default_pool
        blocking._v4_pool = orig_v4_pool


async def test_blocking_pool_reset_after_shutdown():
    orig_default_pool = blocking._default_pool
    orig_v4_pool = blocking._v4_pool
    temp_default = blocking.BlockingPool(1, thread_name_prefix="test-reset-v3")
    temp_v4 = blocking.BlockingPool(1, thread_name_prefix="test-reset-v4")
    blocking._default_pool = temp_default
    blocking._v4_pool = temp_v4
    try:
        blocking.shutdown_pools(wait=False)
        closed_before = temp_default.is_closed() and temp_v4.is_closed()
        rejected = False
        try:
            await blocking.run_blocking(lambda: 1)
        except RuntimeError:
            rejected = True
        blocking.reset_pools()
        reopened_same = (
            blocking._default_pool is temp_default
            and blocking._v4_pool is temp_v4
            and not temp_default.is_closed()
            and not temp_v4.is_closed()
        )
        first = await blocking.run_blocking(lambda: 7)
        second = await blocking.run_v4_blocking(lambda: 8)
        check(
            "阻塞任务池关闭后可通过 reset_pools 原地重开并恢复任务",
            closed_before and rejected and reopened_same and first == 7 and second == 8,
            f"closed={closed_before} rejected={rejected} "
            f"same={reopened_same} first={first} second={second}",
        )
    finally:
        for pool in (temp_default, temp_v4):
            try:
                pool.shutdown(wait=True)
            except Exception:
                pass
        blocking._default_pool = orig_default_pool
        blocking._v4_pool = orig_v4_pool


async def test_blocking_pool_reopen_tracks_active_task():
    pool = blocking.BlockingPool(1, thread_name_prefix="test-reopen-active")
    started = threading.Event()
    release = threading.Event()
    new_started = threading.Event()
    new_runner = None

    def slow():
        started.set()
        release.wait(2.0)
        return "done"

    def quick():
        new_started.set()
        return "new"

    runner = asyncio.create_task(pool.run(slow))
    try:
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        runner.cancel()
        try:
            await runner
        except asyncio.CancelledError:
            pass
        pool.shutdown(wait=False)
        reopened = pool.reopen()
        active_after_reopen = pool.active_count()
        drained_early = pool.wait_idle(0.05)
        new_runner = asyncio.create_task(pool.run(quick))
        await asyncio.sleep(0.05)
        new_blocked = not new_started.is_set()
        release.set()
        drained_late = pool.wait_idle(1.0)
        new_result = await asyncio.wait_for(new_runner, timeout=1.0)
        check(
            "reopen 后旧活动任务仍计入 active_count 并受同一信号量约束",
            reopened is True
            and active_after_reopen == 1
            and drained_early is False
            and new_blocked is True
            and drained_late is True
            and new_result == "new",
            f"reopened={reopened} active={active_after_reopen} "
            f"early={drained_early} blocked={new_blocked} "
            f"late={drained_late} new={new_result}",
        )
    finally:
        release.set()
        for task in (runner, new_runner):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        pool.shutdown(wait=True)


async def test_blocking_pool_shutdown_timeout_and_wait_idle():
    pool = blocking.BlockingPool(1, thread_name_prefix="test-wait-idle")
    started = threading.Event()
    release = threading.Event()

    def slow():
        started.set()
        release.wait(2.0)
        return "done"

    runner = asyncio.create_task(pool.run(slow))
    try:
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        runner.cancel()
        try:
            await runner
        except asyncio.CancelledError:
            pass
        t0 = time.monotonic()
        drained_early = pool.wait_idle(0.05)
        elapsed = time.monotonic() - t0
        active_during = pool.active_count()
        release.set()
        drained_late = pool.wait_idle(1.0)
        check(
            "运行中的阻塞任务等待有界返回，结束后可被 wait_idle 等待",
            started.is_set()
            and drained_early is False
            and elapsed < 0.5
            and active_during == 1
            and drained_late is True,
            f"started={started.is_set()} early={drained_early} "
            f"elapsed={elapsed:.3f} active={active_during} late={drained_late}",
        )
    finally:
        release.set()
        if not runner.done():
            runner.cancel()
            try:
                await runner
            except asyncio.CancelledError:
                pass
        pool.shutdown(wait=True)


async def test_lifespan_cleanup():
    orig_shutdown_pools = m.shutdown_pools
    orig_reset_pools = m.reset_pools
    orig_storage_shutdown = storage.shutdown
    orig_sb_shutdown = slide_browser.shutdown_browser_worker
    events = []
    reset_calls = []
    cancelled = asyncio.Event()

    async def pending_task():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    def fake_storage_shutdown(timeout=5.0):
        events.append(("storage", timeout))

    def fake_sb_shutdown(*, wait=True, timeout=5.0):
        events.append(("browser", wait, timeout))

    m.reset_pools = lambda: reset_calls.append(True)
    m.shutdown_pools = lambda wait=False, timeout=None: events.append(
        ("pools", wait, timeout)
    )
    storage.shutdown = fake_storage_shutdown
    slide_browser.shutdown_browser_worker = fake_sb_shutdown
    try:
        async with m._lifespan(m.app):
            task = asyncio.create_task(pending_task())
            m._track_background_task(task)
            await asyncio.sleep(0)
        check(
            "lifespan 启动时恢复任务池，退出时取消后台求解任务并清理线程池、浏览器与日志",
            reset_calls == [True]
            and cancelled.is_set()
            and task.done()
            and task not in m._background_solve_tasks
            and events
            == [("pools", False, 3.0), ("browser", True, 3.0), ("storage", 3.0)],
            f"reset={reset_calls} cancelled={cancelled.is_set()} events={events}",
        )
    finally:
        if "task" in locals() and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        m._background_solve_tasks.discard(locals().get("task"))
        m.shutdown_pools = orig_shutdown_pools
        m.reset_pools = orig_reset_pools
        storage.shutdown = orig_storage_shutdown
        slide_browser.shutdown_browser_worker = orig_sb_shutdown


async def test_v4_timeout_record_meta():
    headers = {"X-API-Key": "runtime-test-key"}
    orig_v4, orig_mock = m.solve_v4, m.MOCK_MODE
    orig_solve_timeout, orig_queue_timeout = m.SOLVE_TIMEOUT, m.QUEUE_TIMEOUT
    orig_semaphore = m._v4_semaphore
    orig_record = storage.record_request
    recorded = []
    slow_mode = {"enabled": True}

    def capture_record(**kwargs):
        recorded.append(kwargs)

    async def slow_v4(captcha_id, risk_type, user_info, rid="", meta_out=None):
        detected_type = "canvas"
        if risk_type:
            detected_type = risk_type.split("|", 1)[0].strip().lower() or "canvas"
        if meta_out is not None:
            meta_out.update(
                {
                    "captcha_type": detected_type,
                    "solver": "wulu",
                    "error_stage": None,
                    "challenge_expired": False,
                }
            )
        if slow_mode["enabled"]:
            await asyncio.sleep(0.5)
        return {
            "captcha_id": captcha_id,
            "lot_number": "ln",
            "captcha_output": "out==",
            "pass_token": "pt",
            "gen_time": "1700000000",
        }

    m.solve_v4 = slow_v4
    m.MOCK_MODE = False
    m.SOLVE_TIMEOUT = 0.05
    m.QUEUE_TIMEOUT = 0.05
    m._v4_semaphore = asyncio.Semaphore(1)
    storage.record_request = capture_record
    try:
        async with client_for("198.51.100.75") as caller:
            r = await caller.get(
                "/solve",
                params={"version": "4", "captcha_id": "cid-auto"},
                headers=headers,
            )
            j = r.json()
            rec = next(
                (x for x in recorded if x.get("request_id") == j.get("request_id")),
                None,
            )
            check(
                "V4 超时请求落库保留已探测的实际题型与超时阶段",
                rec is not None
                and rec.get("captcha_type") == "canvas"
                and rec.get("solver") == "wulu"
                and rec.get("error_stage") == "timeout"
                and rec.get("success") is False,
                str(rec),
            )
            check(
                "V4 超时响应与落库记录使用已探测的实际题型",
                r.status_code == 504
                and j.get("code") == 50001
                and j.get("captcha_type") == "canvas"
                and j.get("solver") == "wulu"
                and j.get("error_stage") == "timeout",
                r.text,
            )

            r2 = await caller.get(
                "/solve",
                params={"version": "4", "captcha_id": "cid-auto"},
                headers=headers,
            )
            j2 = r2.json()
            check(
                "V4 超时后后台任务继续占用并发名额",
                r2.status_code == 503 and j2.get("code") == 50302,
                r2.text,
            )

            await asyncio.sleep(0.65)
            slow_mode["enabled"] = False
            r3 = await caller.get(
                "/solve",
                params={"version": "4", "captcha_id": "cid-auto"},
                headers=headers,
            )
            check(
                "V4 后台任务结束后释放并发名额",
                r3.status_code == 200 and r3.json().get("code") == 0,
                r3.text,
            )

            slow_mode["enabled"] = True
            r4 = await caller.get(
                "/solve",
                params={
                    "version": "4",
                    "captcha_id": "cid-explicit",
                    "risk_type": "svg_icon|1700000000|nonce|sig",
                },
                headers=headers,
            )
            j4 = r4.json()
            rec4 = next(
                (x for x in recorded if x.get("request_id") == j4.get("request_id")),
                None,
            )
            check(
                "V4 显式 risk_type 超时响应与记录保留基础题型",
                r4.status_code == 504
                and j4.get("captcha_type") == "svg_icon"
                and j4.get("solver") == "wulu"
                and j4.get("error_stage") == "timeout"
                and rec4 is not None
                and rec4.get("captcha_type") == "svg_icon"
                and rec4.get("solver") == "wulu"
                and rec4.get("error_stage") == "timeout",
                f"response={r4.text} record={rec4}",
            )
            await asyncio.sleep(0.55)
    finally:
        slow_mode["enabled"] = False
        m.solve_v4, m.MOCK_MODE = orig_v4, orig_mock
        m.SOLVE_TIMEOUT, m.QUEUE_TIMEOUT = orig_solve_timeout, orig_queue_timeout
        m._v4_semaphore = orig_semaphore
        storage.record_request = orig_record
        await asyncio.sleep(0)


async def test_non_ascii_api_key():
    orig_key = m.API_KEY
    m.API_KEY = "运行时-密钥-é"
    try:
        ok_valid, _, required_valid = m._authenticate_api_key("运行时-密钥-é")
        ok_invalid, _, required_invalid = m._authenticate_api_key("mismatched-é")
    finally:
        m.API_KEY = orig_key
    check(
        "非 ASCII X-API-Key 比较不抛异常且仍按常量时间鉴权",
        ok_valid is True
        and required_valid is True
        and ok_invalid is False
        and required_invalid is True,
        f"valid={ok_valid} invalid={ok_invalid}",
    )
    async with client_for("198.51.100.73") as caller:
        r = await caller.get(
            "/solve",
            params={"version": "3", "gt": "g", "challenge": "c"},
            headers=[(b"X-API-Key", "错误-密钥".encode("utf-8"))],
        )
        check(
            "HTTP 请求携带非 ASCII X-API-Key 返回 40101",
            r.status_code == 401 and r.json().get("code") == 40101,
            r.text,
        )


async def test_key_stats_attempted_only():
    record, _full = storage.create_api_key("stats-test-key")
    key_id = record["id"]
    try:
        storage.record_request(
            request_id="stats-early-fail",
            key_id=key_id,
            key_name="stats-test-key",
            version="3",
            code=40001,
            http_status=400,
            success=False,
            latency_ms=1.0,
            ip="198.51.100.72",
            error="missing gt",
            attempted=False,
        )
        storage.flush_pending()
        info = next((x for x in storage.list_api_keys() if x["id"] == key_id), {})
        check(
            "未进入识别流程的请求只更新活跃时间不累计调用",
            info.get("use_count") == 0
            and info.get("success_count") == 0
            and info.get("last_used_at") is not None,
            str(info),
        )
        storage.record_request(
            request_id="stats-ok",
            key_id=key_id,
            key_name="stats-test-key",
            version="3",
            code=0,
            http_status=200,
            success=True,
            latency_ms=1.0,
            ip="198.51.100.72",
            error=None,
            attempted=True,
        )
        storage.record_request(
            request_id="stats-fail",
            key_id=key_id,
            key_name="stats-test-key",
            version="3",
            code=50001,
            http_status=500,
            success=False,
            latency_ms=1.0,
            ip="198.51.100.72",
            error="solve failed",
            attempted=True,
        )
        storage.flush_pending()
        info = next((x for x in storage.list_api_keys() if x["id"] == key_id), {})
        check(
            "只有进入识别流程的请求累计调用与成功次数",
            info.get("use_count") == 2
            and info.get("success_count") == 1
            and info.get("success_rate") == 0.5,
            str(info),
        )
    finally:
        storage.delete_api_key(key_id)


async def test_v3_success_record_meta():
    headers = {"X-API-Key": "runtime-test-key"}
    orig_v3, orig_mock = m.solve_v3, m.MOCK_MODE
    orig_record = storage.record_request
    recorded = []
    seen_meta_out = []

    def capture_record(**kwargs):
        recorded.append(kwargs)

    async def fake_v3(gt, challenge, rid="", meta_out=None):
        seen_meta_out.append(meta_out)
        if meta_out is not None:
            meta_out.update(
                {
                    "captcha_type": "slide",
                    "solver": "playwright",
                    "error_stage": None,
                    "challenge_expired": False,
                }
            )
        return {"challenge": challenge, "validate": "v3-meta-ok"}

    m.solve_v3 = fake_v3
    m.MOCK_MODE = False
    storage.record_request = capture_record
    try:
        async with client_for("198.51.100.74") as caller:
            r = await caller.get(
                "/solve",
                params={"gt": "g", "challenge": "v3-ch"},
                headers=headers,
            )
        j = r.json()
        rec = next(
            (x for x in recorded if x.get("request_id") == j.get("request_id")),
            None,
        )
        check(
            "V3 成功请求落库记录实际 captcha_type 与求解器",
            rec is not None
            and rec.get("captcha_type") == "slide"
            and rec.get("solver") == "playwright"
            and rec.get("success") is True,
            str(rec),
        )
        check(
            "V3 成功响应仍仅包含原有 data 字段",
            r.status_code == 200
            and j.get("code") == 0
            and set(j.get("data", {})) == {"challenge", "validate"}
            and "captcha_type" not in j
            and "solver" not in j,
            r.text,
        )
        check(
            "V3 成功路径向 solve_v3 传入独立 meta_out 字典",
            len(seen_meta_out) == 1 and isinstance(seen_meta_out[0], dict),
            repr(seen_meta_out),
        )
    finally:
        m.solve_v3, m.MOCK_MODE = orig_v3, orig_mock
        storage.record_request = orig_record


async def test_v3_mock_meta_out():
    orig_mock = m.MOCK_MODE
    m.MOCK_MODE = 1
    try:
        meta = {}
        result = await m.solve_v3("g", "c", "mock-rid", meta_out=meta)
        check(
            "V3 MOCK 成功路径填充 v3/mock 元数据",
            bool(result.get("validate"))
            and meta == {
                "captcha_type": "v3",
                "solver": "mock",
                "error_stage": None,
                "challenge_expired": False,
            },
            str(meta),
        )
        meta = {}
        try:
            await m.solve_v3("fail", "c", "mock-rid", meta_out=meta)
        except m.SolveFailure:
            pass
        check(
            "V3 MOCK 失败路径填充失败阶段",
            meta.get("error_stage") == "recognize"
            and meta.get("captcha_type") == "v3"
            and meta.get("solver") == "mock",
            str(meta),
        )
    finally:
        m.MOCK_MODE = orig_mock


async def test_v3_timeout_holds_slot():
    headers = {"X-API-Key": "runtime-test-key"}
    orig_v3, orig_mock = m.solve_v3, m.MOCK_MODE
    orig_solve_timeout, orig_queue_timeout = m.SOLVE_TIMEOUT, m.QUEUE_TIMEOUT

    async def slow_v3(gt, challenge, rid="", meta_out=None):
        await asyncio.sleep(0.7)
        return {"challenge": challenge, "validate": "late-ok"}

    async def fast_v3(gt, challenge, rid="", meta_out=None):
        return {"challenge": challenge, "validate": "fast-ok"}

    m.solve_v3 = slow_v3
    m.MOCK_MODE = False
    m.SOLVE_TIMEOUT = 0.15
    m.QUEUE_TIMEOUT = 0.15
    try:
        async with client_for("198.51.100.79") as caller:
            r1 = await caller.get(
                "/solve",
                params={"gt": "g", "challenge": "slow-ch"},
                headers=headers,
            )
            r2 = await caller.get(
                "/solve",
                params={"gt": "g", "challenge": "queued-ch"},
                headers=headers,
            )
            first_timeout = (
                r1.status_code == 504 and r1.json().get("code") == 50001
            )
            second_busy = (
                r2.status_code == 503 and r2.json().get("code") == 50302
            )
            await asyncio.sleep(0.8)
            m.solve_v3 = fast_v3
            r3 = await caller.get(
                "/solve",
                params={"gt": "g", "challenge": "after-release"},
                headers=headers,
            )
            check(
                "v3 超时后配额保留到后台任务结束，后续请求不会堆积",
                first_timeout
                and second_busy
                and r3.status_code == 200
                and r3.json().get("code") == 0,
                f"r1={r1.text} r2={r2.text} r3={r3.text}",
            )
    finally:
        m.solve_v3, m.MOCK_MODE = orig_v3, orig_mock
        m.SOLVE_TIMEOUT, m.QUEUE_TIMEOUT = orig_solve_timeout, orig_queue_timeout


def test_log_queue_full_drops():
    orig_queue = storage._log_queue
    orig_thread = storage._log_writer_thread
    orig_write = storage._write_records_sync
    full_queue: queue.Queue = queue.Queue(maxsize=1)
    full_queue.put_nowait({"sentinel": True})
    sync_calls = []
    before = storage.log_queue_dropped_count()
    storage._log_queue = full_queue
    storage._log_writer_thread = threading.current_thread()
    storage._write_records_sync = lambda records: sync_calls.append(records)
    try:
        storage.record_request(
            request_id="drop-queue-test",
            key_id=None,
            key_name="test",
            version="3",
            code=0,
            http_status=200,
            success=True,
            latency_ms=1.0,
            ip="198.51.100.80",
            error=None,
            attempted=True,
        )
    finally:
        storage._log_queue = orig_queue
        storage._log_writer_thread = orig_thread
        storage._write_records_sync = orig_write
    check(
        "日志队列满时丢弃并计数，不在事件循环同步写 SQLite",
        storage.log_queue_dropped_count() == before + 1 and not sync_calls,
        f"before={before} after={storage.log_queue_dropped_count()} sync={sync_calls}",
    )


async def run():
    test_rate_limiter()
    test_settings_cache()
    test_key_cache()
    test_key_cache_concurrent_mutation()
    test_nine_details_race()
    test_access_200_log_filter()
    test_clip_lazy_text()
    test_slide_browser_helpers()
    test_multi_display_allocation()
    test_playwright_browser_reuse()
    test_browser_worker_pool()
    test_async_logging()
    test_log_queue_full_drops()
    test_restart_flushes_logs_and_shutdown_cleanup()
    await test_blocking_pool_reset_after_shutdown()
    await test_blocking_pool_reopen_tracks_active_task()
    await test_blocking_pool_shutdown_timeout_and_wait_idle()
    await test_lifespan_cleanup()
    await test_blocking_pool()
    await test_admin_db_offload()
    await test_api_integration()
    await test_invalid_param_rate_limit()
    await test_v3_v4_independent_concurrency()
    await test_v4_success_record_meta()
    await test_v4_failure_record_meta()
    await test_v4_timeout_record_meta()
    await test_non_ascii_api_key()
    await test_key_stats_attempted_only()
    await test_v3_success_record_meta()
    await test_v3_mock_meta_out()
    await test_v3_timeout_holds_slot()
    await test_error_sanitization()
    await test_non_ascii_admin_password()
    storage.flush_pending()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    asyncio.run(run())