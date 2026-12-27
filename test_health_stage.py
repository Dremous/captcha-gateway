"""健康检查、失败阶段字段与 Playwright 滑块求解逻辑回归测试（Mock 模式，不联网）。"""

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
os.environ.pop("SLIDE_PLAYWRIGHT_FALLBACK", None)

import httpx  # noqa: E402
import main as m  # noqa: E402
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
            and j.get("v3_grid") is True
            and j.get("v3_slide") is True
            and j.get("v4") is True
            and isinstance(j.get("playwright_fallback"), dict),
            str(j),
        )
        check(
            "默认启用 Playwright 兜底；未安装时为 available=false/ready=false",
            j["playwright_fallback"].get("enabled") is True
            and j["playwright_fallback"].get("available") is False
            and j["playwright_fallback"].get("ready") is False,
            str(j.get("playwright_fallback")),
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
            and j.get("solver") == "gtlv",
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
            "超时记录保存 stage/timeout",
            bool(timed) and timed[0].get("solver") == "gtlv",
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


def test_space_stage_attrs():
    c = new_test_client()
    c.pic_type = "space"
    try:
        c._reject_unsupported_pic_type()
        ok = False
    except Exception as exc:
        ok = (
            c.last_stage == "unsupported"
            and c.last_captcha_type == "space"
            and c.last_solver == "none"
            and "space" in str(exc)
        )
    check("space 题型标记 unsupported/space/none", ok)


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
                solver="grid",
            )
            data = storage.list_requests(limit=10)
            new_row = next(x for x in data["items"] if x["request_id"] == "new-req")
            old_row = next(x for x in data["items"] if x["request_id"] == "old-req")
            check(
                "旧数据库自动补齐失败阶段列并可写入/读取新字段",
                new_row.get("captcha_type") == "nine"
                and new_row.get("error_stage") == "verify"
                and new_row.get("challenge_expired") is True
                and new_row.get("solver") == "grid"
                and old_row.get("error_stage") is None
                and old_row.get("challenge_expired") is False,
                str(new_row),
            )
        finally:
            storage.DB_PATH = old_path
            storage._INITIALIZED = old_init


def test_slide_fallback_helpers():
    old_env = {k: os.environ.get(k) for k in (
        "SLIDE_PLAYWRIGHT_FALLBACK",
        "PLAYWRIGHT_LOADER_JS",
        "PLAYWRIGHT_CORE_JS",
        "PLAYWRIGHT_API_SERVER",
    )}
    try:
        os.environ.pop("SLIDE_PLAYWRIGHT_FALLBACK", None)
        check("兜底默认开启", slide_browser.slide_fallback_enabled() is True)
        os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "0"
        check("SLIDE_PLAYWRIGHT_FALLBACK=0 关闭兜底", slide_browser.slide_fallback_enabled() is False)
        os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "1"
        check("SLIDE_PLAYWRIGHT_FALLBACK=1 开启兜底", slide_browser.slide_fallback_enabled() is True)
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
            "兜底结果阶段映射正确",
            slide_browser.map_result_stage("verify_failed") == ("verify", True)
            and slide_browser.map_result_stage("detect_failed") == ("recognize", False)
            and slide_browser.map_result_stage("no_widget") == ("recognize", False)
            and slide_browser.map_result_stage("recognize") == ("recognize", False)
            and slide_browser.map_result_stage("load") == ("load", False)
            and slide_browser.map_result_stage("not_ready") == ("load", False)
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


async def test_slide_fallback_flow():
    orig_enabled = slide_browser.slide_fallback_enabled
    orig_solve = slide_browser.solve_v3_with_playwright
    try:
        os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "1"

        async def fake_get_cs(gt, challenge):
            return None

        async def fake_ajax(url, params):
            return {"result": "slide"}

        async def failing_slide(gt, challenge):
            raise RuntimeError("verify failed: challenge expired")

        # 1) 开启 Playwright 时直接走浏览器，不做任何 gtlv HTTP 预检
        gtlv_calls = []
        pw_calls = []

        async def recording_gtlv(gt, challenge):
            gtlv_calls.append((gt, challenge))
            return await failing_slide(gt, challenge)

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
        c._get_cs = fake_get_cs
        c._get_jsonp = fake_ajax
        c._slide_validate = recording_gtlv
        val = await c.solve("gt-1", "ch-1")
        check(
            "v3 开启 Playwright 时浏览器统一求解并返回 validate",
            val.validate == "pw-validate"
            and val.challenge == "new-challenge"
            and val.captcha_type == "slide"
            and c.last_solver == "playwright"
            and pw_calls == [("gt-1", "ch-1", None)]
            and gtlv_calls == [],
            f"{val!r} pw={pw_calls} gtlv={gtlv_calls}",
        )

        # 2) Playwright 失败（校验阶段）保留结构化阶段，不回落 gtlv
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
        c2._get_cs = fake_get_cs
        c2._get_jsonp = fake_ajax
        c2._slide_validate = recording_gtlv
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
        gtlv_calls.clear()
        slide_browser.solve_v3_with_playwright = lambda gt, ch, solver=None: {
            "success": False,
            "stage": "detect_failed",
            "error": "canvas_not_found",
        }
        c3 = new_test_client()
        c3._get_cs = fake_get_cs
        c3._get_jsonp = fake_ajax
        c3._slide_validate = recording_gtlv
        try:
            await c3.solve("gt-3", "ch-3")
            ok = False
        except SolveFailure as exc:
            ok = (
                exc.stage == "recognize"
                and exc.challenge_expired is False
                and exc.solver == "playwright"
                and gtlv_calls == []
            )
        check("Playwright 缺口检测失败映射为 recognize 且未消耗", ok)

        # 4) 关闭 Playwright 时保留 gtlv 流程及协议异常阶段
        os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "0"
        gtlv_calls.clear()
        pw_calls.clear()
        slide_browser.solve_v3_with_playwright = lambda gt, ch, solver=None: (
            pw_calls.append((gt, ch, solver)) or {"success": True, "validate": "unexpected"}
        )
        c4 = new_test_client()
        c4._get_cs = fake_get_cs
        c4._get_jsonp = fake_ajax
        c4._slide_validate = recording_gtlv
        try:
            await c4.solve("gt-4", "ch-4")
            ok = False
        except RuntimeError as exc:
            ok = (
                "verify failed" in str(exc)
                and c4.last_stage == "verify"
                and c4.last_challenge_expired is True
                and c4.last_solver == "gtlv"
                and gtlv_calls == [("gt-4", "ch-4")]
                and pw_calls == []
            )
        check("关闭 Playwright 时走 gtlv 且保留协议失败及阶段属性", ok)
    finally:
        slide_browser.slide_fallback_enabled = orig_enabled
        slide_browser.solve_v3_with_playwright = orig_solve
        os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "0"


async def run():
    await test_health_and_api()
    test_space_stage_attrs()
    test_storage_migration()
    test_slide_fallback_helpers()
    await test_slide_fallback_flow()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    asyncio.run(run())