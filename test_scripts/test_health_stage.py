"""健康检查、失败阶段字段与 Playwright 滑块求解逻辑回归测试（Mock 模式，不联网）。"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio
import os
import sqlite3
import tempfile
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.update(
    MOCK_MODE="1",
    API_KEY="stage-test-key",
    ADMIN_USERNAME="admin",
    ADMIN_PASSWORD="stage-admin-pass",
    DATA_DIR=_TMP.name,
    MAX_CONCURRENCY="4",
    QUEUE_TIMEOUT="0.5",
    SOLVE_TIMEOUT="0.3",
    MOCK_DELAY="0",
    RATE_LIMIT_RPM="0",
    AUTH_FAIL_MAX="0",
    SELF_SERVICE_ENABLED="0",
)

import httpx  # noqa: E402
import main as m  # noqa: E402
import nine_solver  # noqa: E402
import slide_browser  # noqa: E402
import storage  # noqa: E402
from errors import SolveFailure  # noqa: E402
from gt_nine import NineAwareClient  # noqa: E402

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def client_for(ip: str = "127.0.0.1") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=m.app, client=(ip, 12345)),
        base_url="http://test",
    )


def new_test_client() -> NineAwareClient:
    client = NineAwareClient.__new__(NineAwareClient)
    client.pic_path = ""
    client.pic_type = ""
    client.last_answer = ""
    client.last_stage = "load"
    client.last_captcha_type = None
    client.last_solver = None
    client.last_challenge_expired = False
    client.visit_base_url = "https://example.test"
    client.min_margin = 0.0
    return client


async def test_health_and_api():
    async with client_for() as c:
        r = await c.get("/health")
        j = r.json()
        check(
            "GET /health 返回 200 ok 与能力字段",
            r.status_code == 200
            and j.get("ok") is True
            and j.get("status") == "ok"
            and j.get("mode") == "mock"
            and j.get("database", {}).get("ok") is True
            and j.get("v3_click") is True
            and j.get("v3_nine") is True
            and j.get("v3_slide") is True
            and j.get("v4") is True
            and isinstance(j.get("playwright"), dict),
            str(j),
        )
        check(
            "Playwright 是 v3 必需能力；未安装时如实返回 available=false/ready=false",
            "playwright_fallback" not in j
            and j["playwright"].get("available") is False
            and j["playwright"].get("ready") is False,
            str(j.get("playwright")),
        )

        headers = {"X-API-Key": "stage-test-key"}
        r = await c.get(
            "/solve",
            params={"gt": "fail", "challenge": "c1"},
            headers=headers,
        )
        j = r.json()
        check(
            "Mock 识别失败响应顶层带失败阶段字段",
            r.status_code == 500
            and j.get("code") == 50001
            and j.get("data") is None
            and j.get("error_stage") == "recognize"
            and j.get("captcha_type") == "v3"
            and j.get("challenge_expired") is False
            and j.get("solver") == "mock",
            str(j),
        )

        r = await c.get(
            "/solve",
            params={"gt": "slow", "challenge": "c2"},
            headers=headers,
        )
        j = r.json()
        check(
            "识别超时返回 504 + error_stage=timeout",
            r.status_code == 504
            and j.get("code") == 50001
            and j.get("error_stage") == "timeout"
            and j.get("captcha_type") == "v3"
            and j.get("challenge_expired") is False
            and j.get("solver") == "playwright",
            str(j),
        )

        r = await c.get(
            "/solve",
            params={"gt": "g", "challenge": "c3"},
            headers=headers,
        )
        j = r.json()
        check(
            "识别成功响应不附加失败阶段字段",
            r.status_code == 200
            and j.get("code") == 0
            and "error_stage" not in j
            and "captcha_type" not in j,
            str(j),
        )

    async with client_for() as admin:
        r = await admin.post("/api/admin/login", json={"password": "stage-admin-pass"})
        check("管理员登录成功", r.status_code == 200 and r.json().get("ok") is True, r.text)
        r = await admin.get("/api/admin/requests", params={"scope": "attempted", "limit": 50})
        j = r.json()
        items = j.get("items", [])
        failed = [x for x in items if x.get("error_stage") == "recognize"]
        timed = [x for x in items if x.get("error_stage") == "timeout"]
        check(
            "打码记录 API 返回并保存失败阶段和求解器",
            r.status_code == 200
            and bool(failed)
            and failed[0].get("captcha_type") == "v3"
            and failed[0].get("solver") == "mock"
            and failed[0].get("challenge_expired") is False,
            str(failed[:1] or items[:2]),
        )
        check(
            "超时记录保存 stage/timeout 与实际 mock 求解器",
            bool(timed)
            and timed[0].get("captcha_type") == "v3"
            and timed[0].get("solver") == "mock",
            str(timed[:1]),
        )

        # 数据库异常时 /health 返回 503 + unavailable
        orig_ping = storage.ping

        def broken_ping():
            raise RuntimeError("db down")

        storage.ping = broken_ping
        try:
            r = await admin.get("/health")
            j = r.json()
            check(
                "数据库异常时 /health 返回 503 unavailable",
                r.status_code == 503
                and j.get("ok") is False
                and j.get("status") == "unavailable"
                and j.get("database", {}).get("ok") is False,
                str(j),
            )
        finally:
            storage.ping = orig_ping



def test_storage_migration():
    old_path = storage.DB_PATH
    old_init = storage._INITIALIZED
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "old.db"
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """
            CREATE TABLE request_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT,
                key_id INTEGER,
                key_name TEXT,
                version TEXT,
                code INTEGER,
                http_status INTEGER,
                success INTEGER NOT NULL DEFAULT 0,
                attempted INTEGER NOT NULL DEFAULT 0,
                latency_ms REAL NOT NULL DEFAULT 0,
                ip TEXT,
                error TEXT,
                created_at REAL NOT NULL
            );
            CREATE TABLE api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                key_prefix TEXT NOT NULL,
                created_at REAL NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_used_at REAL,
                use_count INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            INSERT INTO request_logs (request_id, version, code, http_status, success, attempted, created_at)
            VALUES ('old-req', '3', 0, 200, 1, 1, 1700000000);
            """
        )
        conn.commit()
        conn.close()
        storage.DB_PATH = db_path
        storage._INITIALIZED = False
        try:
            storage.ping()
            storage.record_request(
                request_id="new-req",
                key_id=None,
                key_name="test",
                version="3",
                code=50001,
                http_status=500,
                success=False,
                latency_ms=12.3,
                ip="127.0.0.1",
                error="verify failed",
                attempted=True,
                captcha_type="nine",
                error_stage="verify",
                challenge_expired=True,
                solver="nine",
            )
            data = storage.list_requests(limit=10)
            new_row = next(x for x in data["items"] if x["request_id"] == "new-req")
            old_row = next(x for x in data["items"] if x["request_id"] == "old-req")
            check(
                "旧数据库自动补齐失败阶段列并可写入/读取新字段",
                new_row.get("captcha_type") == "nine"
                and new_row.get("error_stage") == "verify"
                and new_row.get("challenge_expired") is True
                and new_row.get("solver") == "nine"
                and old_row.get("error_stage") is None
                and old_row.get("challenge_expired") is False,
                str(new_row),
            )
        finally:
            storage.DB_PATH = old_path
            storage._INITIALIZED = old_init


def test_slide_browser_helpers():
    old_env = {k: os.environ.get(k) for k in (
        "PLAYWRIGHT_LOADER_JS",
        "PLAYWRIGHT_CORE_JS",
        "PLAYWRIGHT_API_SERVER",
    )}
    try:
        os.environ["PLAYWRIGHT_LOADER_JS"] = "https://example.test/loader.js"
        os.environ["PLAYWRIGHT_CORE_JS"] = "https://example.test/core.js"
        os.environ["PLAYWRIGHT_API_SERVER"] = "api.example.test"
        cfg = slide_browser.script_config()
        html = slide_browser.build_page_html('gt"</script>', "ch<allenge>", cfg)
        check(
            "Playwright JS 地址与 api_server 可配置",
            cfg["loader_js"] == "https://example.test/loader.js"
            and cfg["core_js"] == "https://example.test/core.js"
            and cfg["api_server"] == "api.example.test"
            and "https://example.test/core.js" in html
            and "https://example.test/loader.js" in html
            and "api.example.test" in html,
            html[:300],
        )
        check(
            "页面内 gt/challenge 进行 JSON + HTML 脚本转义",
            "\\u003c/script\\u003e" in html and 'gt"</script>' not in html,
            html,
        )
        check(
            "浏览器结果阶段映射正确",
            slide_browser.map_result_stage("verify_failed") == ("verify", True)
            and slide_browser.map_result_stage("detect_failed") == ("recognize", False)
            and slide_browser.map_result_stage("no_widget") == ("recognize", False)
            and slide_browser.map_result_stage("recognize") == ("recognize", False)
            and slide_browser.map_result_stage("load") == ("load", False)
            and slide_browser.map_result_stage("not_ready") == ("load", False)
            and slide_browser.map_result_stage("unavailable") == ("load", False)
            and slide_browser.map_result_stage("unexpected") == ("unknown", False),
        )
        check(
            "浏览器 JSONP 响应解析兼容 click/slide 配置",
            slide_browser._parse_jsonp_data(
                'geetest_123({"status":"success","data":{"pic_type":"nine","pic":"/p.jpg"}})'
            )
            == {"pic_type": "nine", "pic": "/p.jpg"}
            and slide_browser._parse_jsonp_data("not jsonp") is None,
        )
    finally:
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


async def test_slide_browser_flow():
    orig_solve = slide_browser.solve_v3_with_playwright
    try:
        # 1) v3 固定走浏览器，不做任何 gtlv HTTP 预检
        pw_calls = []

        def pw_ok(gt, ch, solver=None):
            pw_calls.append((gt, ch, solver))
            return {
                "success": True,
                "validate": "pw-validate",
                "challenge": "new-challenge",
                "stage": "success",
                "captcha_type": "slide",
                "solver": "playwright",
            }

        slide_browser.solve_v3_with_playwright = pw_ok
        c = new_test_client()
        val = await c.solve("gt-1", "ch-1")
        check(
            "v3 固定由 Playwright 浏览器统一求解并返回 validate",
            val.validate == "pw-validate"
            and val.challenge == "new-challenge"
            and val.captcha_type == "slide"
            and c.last_solver == "playwright"
            and pw_calls == [("gt-1", "ch-1", None)],
            f"{val!r} pw={pw_calls}",
        )

        # 2) Playwright 失败（校验阶段）保留结构化阶段，不回退旧求解流程
        slide_browser.solve_v3_with_playwright = lambda gt, ch, solver=None: {
            "success": False,
            "validate": "",
            "challenge": ch,
            "stage": "verify_failed",
            "error": "drag mismatch",
            "captcha_type": "slide",
            "solver": "playwright",
            "challenge_expired": True,
        }
        c2 = new_test_client()
        try:
            await c2.solve("gt-2", "ch-2")
            ok = False
        except SolveFailure as exc:
            ok = (
                exc.stage == "verify"
                and exc.captcha_type == "slide"
                and exc.challenge_expired is True
                and exc.solver == "playwright"
                and "drag mismatch" in str(exc)
            )
        check("Playwright 滑块失败抛 SolveFailure(verify/slide/playwright)", ok)

        # 3) Playwright 失败（缺口检测阶段）不标记 challenge 已消耗
        slide_browser.solve_v3_with_playwright = lambda gt, ch, solver=None: {
            "success": False,
            "stage": "detect_failed",
            "error": "canvas_not_found",
        }
        c3 = new_test_client()
        try:
            await c3.solve("gt-3", "ch-3")
            ok = False
        except SolveFailure as exc:
            ok = (
                exc.stage == "recognize"
                and exc.challenge_expired is False
                and exc.solver == "playwright"
                and exc.captcha_type == "v3"
                and "playwright v3 failed" in str(exc)
            )
        check("Playwright 缺口检测失败映射为 recognize 且未消耗", ok)

        # 4) 页面加载早期失败尚无题型信息，不能误报为 slide
        slide_browser.solve_v3_with_playwright = lambda gt, ch, solver=None: {
            "success": False,
            "stage": "load_page",
            "error": "browser_launch_failed",
        }
        c4 = new_test_client()
        try:
            await c4.solve("gt-4", "ch-4")
            early_ok = False
        except SolveFailure as exc:
            early_ok = (
                exc.stage == "load"
                and exc.captcha_type == "v3"
                and c4.last_captcha_type == "v3"
                and "playwright v3 failed" in str(exc)
            )
        check("V3 早期加载失败标记为通用 v3 而非 slide", early_ok)

    finally:
        slide_browser.solve_v3_with_playwright = orig_solve


async def test_health_nine_requires_all_model_files():
    orig_mock = m.MOCK_MODE
    orig_enabled = m.NINE_SOLVER_ENABLED
    orig_model_dir = m.NINE_MODEL_DIR
    try:
        m.MOCK_MODE = False
        m.NINE_SOLVER_ENABLED = True
        with tempfile.TemporaryDirectory() as tmp:
            m.NINE_MODEL_DIR = tmp
            (Path(tmp) / "vision_model.onnx").write_bytes(b"vision")
            async with client_for() as c:
                r = await c.get("/health")
                j = r.json()
            check(
                "仅有 vision_model.onnx 时 /health 不宣称 v3_nine 就绪",
                r.status_code == 200 and j.get("v3_nine") is False,
                str(j)[:400],
            )
            (Path(tmp) / "text_model.onnx").write_bytes(b"")
            (Path(tmp) / "tokenizer.json").write_text("{}", encoding="utf-8")
            async with client_for() as c:
                r = await c.get("/health")
                j = r.json()
            check(
                "模型文件存在但为空时 /health 仍不宣称 v3_nine 就绪",
                r.status_code == 200 and j.get("v3_nine") is False,
                str(j)[:400],
            )
            (Path(tmp) / "text_model.onnx").write_bytes(b"text")
            async with client_for() as c:
                r = await c.get("/health")
                j = r.json()
            check(
                "模型文件齐全但缺少模型标识时 /health 仍不宣称 v3_nine 就绪",
                r.status_code == 200 and j.get("v3_nine") is False,
                str(j)[:400],
            )
            nine_solver.write_model_id(m.NINE_MODEL_NAME, tmp)
            async with client_for() as c:
                r = await c.get("/health")
                j = r.json()
            check(
                "vision/text/tokenizer 三件套与模型标识均匹配时 /health 报告 v3_nine 就绪",
                r.status_code == 200 and j.get("v3_nine") is True,
                str(j)[:400],
            )
            check(
                "模型目录不存在时 readiness 检查返回 false",
                nine_solver.model_files_ready(str(Path(tmp) / "missing")) is False,
            )
            check(
                "模型文件完整且依赖可用时 solver_ready 返回 true",
                nine_solver.solver_ready(tmp) is True,
            )
            check(
                "模型标识与指定模型匹配时 solver_ready 返回 true",
                nine_solver.solver_ready(tmp, model_name=m.NINE_MODEL_NAME) is True,
            )
            check(
                "模型标识与指定模型不匹配时 solver_ready 返回 false",
                nine_solver.solver_ready(tmp, model_name="clip-vit-base-patch32") is False,
            )
            check(
                "标签词表缺失时 solver_ready 返回 false",
                nine_solver.solver_ready(
                    tmp, labels_path=Path(tmp) / "missing_labels.txt"
                )
                is False,
            )
            orig_find_spec = nine_solver.importlib.util.find_spec
            try:
                def fake_find_spec(name):
                    if name == "onnxruntime":
                        return None
                    return orig_find_spec(name)

                nine_solver.importlib.util.find_spec = fake_find_spec
                check(
                    "缺少 onnxruntime 依赖时 solver_ready 返回 false",
                    nine_solver.solver_ready(tmp) is False,
                )
            finally:
                nine_solver.importlib.util.find_spec = orig_find_spec
    finally:
        m.MOCK_MODE = orig_mock
        m.NINE_SOLVER_ENABLED = orig_enabled
        m.NINE_MODEL_DIR = orig_model_dir


async def run():
    await test_health_and_api()
    test_storage_migration()
    test_slide_browser_helpers()
    await test_slide_browser_flow()
    await test_health_nine_requires_all_model_files()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    asyncio.run(run())