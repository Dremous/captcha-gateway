"""WebUI 运行配置回归测试：校验、热更新、回退、重启配置同步与重启接口。"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.update(
    MOCK_MODE="1",
    API_KEY="",
    ADMIN_PASSWORD="runtime-settings-pass",
    DATA_DIR=_TMP.name,
    LOG_RETENTION_DAYS="45",
    LOG_MAX_ROWS="1000",
    AUTH_FAIL_WINDOW="70",
    INVALID_PARAM_WINDOW="80",
    SELF_SERVICE_ENABLED="0",
    SELF_SERVICE_IP_DAILY_LIMIT="1",
    PLAYWRIGHT_HEADLESS="1",
    V3_WORKERS="1",
    V4_MAX_CONCURRENCY="2",
)
for _key in (
    "QUEUE_TIMEOUT",
    "SOLVE_TIMEOUT",
    "PLAYWRIGHT_TIMEOUT",
    "RATE_LIMIT_RPM",
    "PLAYWRIGHT_MOUSE_BACKEND",
    "PLAYWRIGHT_LOADER_JS",
    "CAPTURE_DIR",
    "V4_CAPTURE_DIR",
    "NINE_SCORE_THRESHOLD",
    "NINE_ORT_THREADS",
    "PLAYWRIGHT_CHROMIUM_PATH",
):
    os.environ.pop(_key, None)

import httpx  # noqa: E402
import admin  # noqa: E402
import config  # noqa: E402
import main as m  # noqa: E402
import public  # noqa: E402
import runtime_settings  # noqa: E402
import slide_browser  # noqa: E402
import storage  # noqa: E402

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def client_for(ip: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=m.app, client=(ip, 12345)),
        base_url="http://test",
    )


async def run():
    async with client_for("10.20.0.1") as anon:
        r = await anon.get("/api/admin/runtime-settings")
        check("未登录不能读取运行配置", r.status_code == 401)
        r = await anon.post("/api/admin/restart")
        check("未登录不能触发服务重启", r.status_code == 401)

    async with client_for("10.20.0.2") as admin_client:
        r = await admin_client.post(
            "/api/admin/login", json={"password": "runtime-settings-pass"}
        )
        check("管理员登录成功", r.status_code == 200 and r.json().get("ok") is True)

        r = await admin_client.get("/api/admin/runtime-settings")
        j = r.json()
        items = {item["key"]: item for item in j.get("items", [])}
        check(
            "运行配置接口返回分组和全部配置项",
            r.status_code == 200
            and j.get("ok") is True
            and len(j.get("groups", [])) == 6
            and all(
                key in items
                for key in (
                    "V3_WORKERS",
                    "QUEUE_TIMEOUT",
                    "SELF_SERVICE_ENABLED",
                    "PLAYWRIGHT_LOADER_JS",
                    "NINE_SCORE_THRESHOLD",
                    "LOG_MAX_ROWS",
                )
            ),
            str(j)[:300],
        )
        check(
            "生效值来源区分环境变量与默认值",
            items["LOG_RETENTION_DAYS"]["value"] == 45
            and items["LOG_RETENTION_DAYS"]["source"] == "env"
            and items["QUEUE_TIMEOUT"]["value"] == 10.0
            and items["QUEUE_TIMEOUT"]["source"] == "default",
            f"{items.get('LOG_RETENTION_DAYS')} {items.get('QUEUE_TIMEOUT')}",
        )
        check(
            "重启项标记正确",
            items["V3_WORKERS"]["requires_restart"] is True
            and items["V4_MAX_CONCURRENCY"]["requires_restart"] is True
            and items["PLAYWRIGHT_CHROMIUM_PATH"]["requires_restart"] is True
            and items["QUEUE_TIMEOUT"]["requires_restart"] is False,
        )

        r = await admin_client.put(
            "/api/admin/runtime-settings",
            json={"V3_WORKERS": 5, "QUEUE_TIMEOUT": 3.5},
        )
        check("非法范围保存被拒绝", r.status_code == 400 and "V3_WORKERS" in r.json().get("error", ""))

        r = await admin_client.get("/api/admin/runtime-settings")
        items_after_invalid = {item["key"]: item for item in r.json().get("items", [])}
        check(
            "校验失败时不部分保存",
            items_after_invalid["QUEUE_TIMEOUT"]["value"] == 10.0
            and items_after_invalid["QUEUE_TIMEOUT"]["source"] == "default"
            and items_after_invalid["SOLVE_TIMEOUT"]["strict_max"] is True
            and items_after_invalid["QUEUE_TIMEOUT"]["max"] == 120.0,
            f"{items_after_invalid['QUEUE_TIMEOUT']} {items_after_invalid['SOLVE_TIMEOUT']}",
        )

        boundary_cases = [
            ({"QUEUE_TIMEOUT": 120.1}, "QUEUE_TIMEOUT"),
            ({"SOLVE_TIMEOUT": 120}, "SOLVE_TIMEOUT"),
            ({"PLAYWRIGHT_TIMEOUT": 120}, "PLAYWRIGHT_TIMEOUT"),
            ({"RETRY_AFTER": 3601}, "RETRY_AFTER"),
            ({"SELF_SERVICE_IP_DAILY_LIMIT": 1001}, "SELF_SERVICE_IP_DAILY_LIMIT"),
            ({"NINE_SCORE_TEMPERATURE": 10001}, "NINE_SCORE_TEMPERATURE"),
            ({"NINE_SCORE_THRESHOLD": 1.1}, "NINE_SCORE_THRESHOLD"),
            ({"LOG_RETENTION_DAYS": 36501}, "LOG_RETENTION_DAYS"),
            ({"LOG_MAX_ROWS": 1000001}, "LOG_MAX_ROWS"),
            ({"SOLVE_TIMEOUT": 10**400}, "SOLVE_TIMEOUT"),
            ({"LOG_RETENTION_DAYS": 10**400}, "LOG_RETENTION_DAYS"),
            ({"V4_MAX_CONCURRENCY": 17}, "V4_MAX_CONCURRENCY"),
            ({"V4_MAX_CONCURRENCY": 10**400}, "V4_MAX_CONCURRENCY"),
            ({"RATE_LIMIT_RPM": 100001}, "RATE_LIMIT_RPM"),
            ({"AUTH_FAIL_MAX": 10001}, "AUTH_FAIL_MAX"),
            ({"AUTH_FAIL_WINDOW": 86401}, "AUTH_FAIL_WINDOW"),
            ({"AUTH_FAIL_WINDOW": 10**400}, "AUTH_FAIL_WINDOW"),
            ({"INVALID_PARAM_MAX": 10001}, "INVALID_PARAM_MAX"),
            ({"INVALID_PARAM_WINDOW": 86401}, "INVALID_PARAM_WINDOW"),
            ({"INVALID_PARAM_WINDOW": 10**400}, "INVALID_PARAM_WINDOW"),
        ]
        for payload, field in boundary_cases:
            r = await admin_client.put("/api/admin/runtime-settings", json=payload)
            check(
                f"超出边界或溢出的 {field} 返回 400",
                r.status_code == 400 and field in r.json().get("error", ""),
                f"{r.status_code} {r.text[:200]}",
            )

        m._NINE_SOLVER = object()
        m._auth_fail_limiter.record("198.51.100.99")
        m._invalid_param_limiter.record("198.51.100.99")
        payload = {
            "QUEUE_TIMEOUT": 3.5,
            "SOLVE_TIMEOUT": 88,
            "PLAYWRIGHT_TIMEOUT": 25.5,
            "RATE_LIMIT_RPM": 7,
            "AUTH_FAIL_WINDOW": 120,
            "INVALID_PARAM_WINDOW": 90,
            "SELF_SERVICE_ENABLED": True,
            "SELF_SERVICE_IP_DAILY_LIMIT": 3,
            "PLAYWRIGHT_MOUSE_BACKEND": "cdp",
            "PLAYWRIGHT_HEADLESS": False,
            "PLAYWRIGHT_LOADER_JS": "https://example.test/loader.js",
            "CAPTURE_DIR": "/tmp/captcha-ui-captures",
            "V4_CAPTURE_DIR": "/tmp/captcha-ui-v4",
            "NINE_SCORE_THRESHOLD": 0.012,
            "NINE_ORT_THREADS": 4,
            "LOG_RETENTION_DAYS": 15,
            "LOG_MAX_ROWS": 500,
        }
        r = await admin_client.put("/api/admin/runtime-settings", json=payload)
        j = r.json()
        check(
            "热配置批量保存成功且无需重启",
            r.status_code == 200
            and j.get("ok") is True
            and j.get("restart_required") == [],
            str(j)[:300],
        )
        check(
            "热配置立即更新主程序全局变量",
            m.QUEUE_TIMEOUT == 3.5
            and m.SOLVE_TIMEOUT == 88.0
            and config.PLAYWRIGHT_TIMEOUT == 25.5
            and m.RATE_LIMIT_RPM == 7
            and m.AUTH_FAIL_MAX == 60
            and m.CAPTURE_DIR == "/tmp/captcha-ui-captures"
            and m.NINE_SOLVER_ENABLED is True,
            f"{m.QUEUE_TIMEOUT} {m.SOLVE_TIMEOUT} {config.PLAYWRIGHT_TIMEOUT} {m.RATE_LIMIT_RPM}",
        )
        check(
            "限流窗口修改后立即生效并清空旧计数",
            m._auth_fail_limiter.window == 120
            and m._invalid_param_limiter.window == 90
            and len(m._auth_fail_limiter) == 0
            and len(m._invalid_param_limiter) == 0
            and public.SELF_SERVICE_ENABLED is True
            and public.SELF_SERVICE_IP_DAILY_LIMIT == 3,
            f"{m._auth_fail_limiter.window} {m._invalid_param_limiter.window} "
            f"len={len(m._auth_fail_limiter)}/{len(m._invalid_param_limiter)}",
        )
        check(
            "Playwright 环境配置立即生效",
            slide_browser.script_config()["loader_js"] == "https://example.test/loader.js"
            and os.environ.get("PLAYWRIGHT_MOUSE_BACKEND") == "cdp"
            and os.environ.get("PLAYWRIGHT_HEADLESS") == "0",
            str(slide_browser.script_config()),
        )
        check(
            "v4 样本目录与日志清理配置立即生效",
            os.environ.get("V4_CAPTURE_DIR") == "/tmp/captcha-ui-v4"
            and m.V4_CAPTURE_DIR == "/tmp/captcha-ui-v4"
            and storage.LOG_RETENTION_DAYS == 15
            and storage.LOG_MAX_ROWS == 500,
            f"env={os.environ.get('V4_CAPTURE_DIR')} main={m.V4_CAPTURE_DIR}",
        )
        check(
            "九宫格参数修改后清理求解器单例",
            m._NINE_SOLVER is None and os.environ.get("NINE_SCORE_THRESHOLD") == "0.012",
            str(m._NINE_SOLVER),
        )

        r = await admin_client.get("/api/admin/runtime-settings")
        items_webui = {item["key"]: item for item in r.json().get("items", [])}
        check(
            "保存后来源显示为 WebUI 覆盖",
            items_webui["QUEUE_TIMEOUT"]["source"] == "webui"
            and items_webui["QUEUE_TIMEOUT"]["value"] == 3.5,
            str(items_webui["QUEUE_TIMEOUT"]),
        )

        async with client_for("10.20.0.3") as visitor:
            r = await visitor.get("/api/public/status")
            j = r.json()
            check(
                "公开状态接口读取到 WebUI 自助申请配置",
                j.get("enabled") is True and j.get("ip_daily_limit") == 3,
                str(j),
            )

        r = await admin_client.delete("/api/admin/runtime-settings/QUEUE_TIMEOUT")
        check("恢复单个配置项成功", r.status_code == 200 and r.json().get("ok") is True)
        check(
            "恢复后回退默认值并还原环境变量",
            m.QUEUE_TIMEOUT == 10.0
            and "QUEUE_TIMEOUT" not in os.environ,
            f"value={m.QUEUE_TIMEOUT} env={os.environ.get('QUEUE_TIMEOUT')}",
        )
        r = await admin_client.delete("/api/admin/runtime-settings/NOT_A_CONFIG")
        check("恢复未知配置项返回 400", r.status_code == 400)

        # 重启后生效项：只写入数据库，不立即改变当前进程的并发与浏览器配置
        r = await admin_client.put(
            "/api/admin/runtime-settings",
            json={
                "V3_WORKERS": 2,
                "V4_MAX_CONCURRENCY": 3,
                "PLAYWRIGHT_CHROMIUM_PATH": "/opt/test/chrome",
            },
        )
        j = r.json()
        check(
            "重启项保存返回 restart_required 标记",
            r.status_code == 200
            and set(j.get("restart_required", []))
            == {"V3_WORKERS", "V4_MAX_CONCURRENCY", "PLAYWRIGHT_CHROMIUM_PATH"},
            str(j.get("restart_required")),
        )
        check(
            "重启项不影响当前进程并发数",
            m.V3_WORKERS == 1
            and m.V4_MAX_CONCURRENCY == 2
            and os.environ.get("V3_WORKERS") == "1",
            f"{m.V3_WORKERS} {m.V4_MAX_CONCURRENCY} {os.environ.get('V3_WORKERS')}",
        )
        clean_env = runtime_settings.restart_environment()
        check(
            "重启环境恢复容器原始变量，不携带 WebUI 热覆盖",
            clean_env.get("LOG_RETENTION_DAYS") == "45"
            and clean_env.get("V4_CAPTURE_DIR") is None
            and clean_env.get("SOLVE_TIMEOUT") is None,
            f"log={clean_env.get('LOG_RETENTION_DAYS')} v4cap={clean_env.get('V4_CAPTURE_DIR')} solve={clean_env.get('SOLVE_TIMEOUT')}",
        )

    # 用子进程模拟重启：使用干净环境变量 + 持久化的 SQLite 配置重新启动
    code = (
        "import json, os, runtime_settings;"
        "runtime_settings.apply_startup_overrides();"
        "import config, blocking;"
        "print(json.dumps({"
        "'v3': config.V3_WORKERS,"
        "'v4': config.V4_MAX_CONCURRENCY,"
        "'blocking': blocking._default_pool.max_workers,"
        "'chrome': os.environ.get('PLAYWRIGHT_CHROMIUM_PATH'),"
        "'solve_timeout': config.SOLVE_TIMEOUT,"
        "'log_retention': os.environ.get('LOG_RETENTION_DAYS')"
        "}))"
    )
    env = clean_env
    env["DATA_DIR"] = _TMP.name
    p = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
    check(
        "重启后启动期配置从 SQLite 覆盖加载",
        p.returncode == 0
        and data
        == {
            "v3": 2,
            "v4": 3,
            "blocking": 2,
            "chrome": "/opt/test/chrome",
            "solve_timeout": 88.0,
            "log_retention": "15",
        },
        p.stderr or p.stdout,
    )

    async with client_for("10.20.0.4") as admin_client:
        await admin_client.post(
            "/api/admin/login", json={"password": "runtime-settings-pass"}
        )
        orig_schedule = admin._schedule_restart
        try:
            admin._schedule_restart = lambda delay=0.8: True
            r = await admin_client.post("/api/admin/restart")
            check(
                "管理员可以触发服务重启",
                r.status_code == 200
                and r.json().get("ok") is True
                and r.json().get("restarting") is True,
                str(r.json()),
            )
            admin._schedule_restart = lambda delay=0.8: False
            r = await admin_client.post("/api/admin/restart")
            check("重复触发重启返回 409", r.status_code == 409 and r.json().get("ok") is False)
        finally:
            admin._schedule_restart = orig_schedule


def test_startup_invalid_overrides_and_concurrent_updates():
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["DATA_DIR"] = tmp
        env["MOCK_MODE"] = "1"
        env["API_KEY"] = ""
        for key in ("AUTH_FAIL_WINDOW", "V4_MAX_CONCURRENCY", "MAX_CONCURRENCY"):
            env.pop(key, None)
        code = (
            "import json, os, storage, runtime_settings;"
            "storage.replace_settings({"
            "'runtime:AUTH_FAIL_WINDOW': str(10**400),"
            "'runtime:V4_MAX_CONCURRENCY': str(10**400)"
            "}, []);"
            "runtime_settings.apply_startup_overrides();"
            "import config;"
            "print(json.dumps({"
            "'window': config.AUTH_FAIL_WINDOW,"
            "'v4': config.V4_MAX_CONCURRENCY,"
            "'window_env': os.environ.get('AUTH_FAIL_WINDOW'),"
            "'v4_env': os.environ.get('V4_MAX_CONCURRENCY')"
            "}))"
        )
        p = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(_REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
        check(
            "启动时忽略溢出的 WebUI 配置且回退默认值",
            p.returncode == 0
            and data == {"window": 60, "v4": 2, "window_env": None, "v4_env": None},
            p.stderr or p.stdout,
        )

        with tempfile.TemporaryDirectory() as tmp2:
            env2 = os.environ.copy()
            env2["DATA_DIR"] = tmp2
            env2["MOCK_MODE"] = "1"
            env2["API_KEY"] = ""
            code2 = (
                "import json, threading, storage, runtime_settings\n"
                "errors = []\n"
                "barrier = threading.Barrier(2)\n"
                "def worker(key, base):\n"
                "    try:\n"
                "        barrier.wait(2)\n"
                "        for i in range(10):\n"
                "            runtime_settings.update_settings({key: base + i})\n"
                "    except Exception as exc:\n"
                "        errors.append(repr(exc))\n"
                "t1 = threading.Thread(target=worker, args=('AUTH_FAIL_WINDOW', 100))\n"
                "t2 = threading.Thread(target=worker, args=('INVALID_PARAM_WINDOW', 200))\n"
                "t1.start(); t2.start(); t1.join(10); t2.join(10)\n"
                "raw = storage.get_settings(('runtime:AUTH_FAIL_WINDOW', 'runtime:INVALID_PARAM_WINDOW'))\n"
                "print(json.dumps({'errors': errors, 'keys': sorted(raw)}))"
            )
            p2 = subprocess.run(
                [sys.executable, "-c", code2],
                cwd=str(_REPO_ROOT),
                env=env2,
                capture_output=True,
                text=True,
                timeout=20,
            )
            data2 = json.loads(p2.stdout.strip()) if p2.returncode == 0 else {}
            check(
                "并发更新运行配置不会丢失字段",
                p2.returncode == 0
                and data2.get("errors") == []
                and data2.get("keys")
                == ["runtime:AUTH_FAIL_WINDOW", "runtime:INVALID_PARAM_WINDOW"],
                p2.stderr or p2.stdout,
            )


def test_env_startup_safety_and_nine_runtime_kwargs():
    for raw, expected in (
        (None, 1),
        ("", 1),
        ("abc", 1),
        ("0", 1),
        ("1001", 1),
        ("7", 7),
        (" 3 ", 3),
    ):
        check(
            f"自助申请限额解析 {raw!r} -> {expected}",
            public.parse_self_service_ip_daily_limit(raw) == expected,
            repr(raw),
        )

    for raw_value in ("", "abc"):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["DATA_DIR"] = tmp
            env["MOCK_MODE"] = "1"
            env["API_KEY"] = ""
            env["SELF_SERVICE_ENABLED"] = "0"
            env["SELF_SERVICE_IP_DAILY_LIMIT"] = raw_value
            code = (
                "import json, main, public;"
                "print(json.dumps({"
                "'limit': public.SELF_SERVICE_IP_DAILY_LIMIT,"
                "'enabled': public.SELF_SERVICE_ENABLED"
                "}))"
            )
            p = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(_REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            data = (
                json.loads(p.stdout.strip().splitlines()[-1])
                if p.returncode == 0 and p.stdout.strip()
                else {}
            )
            check(
                f"自助申请限额环境变量 {raw_value!r} 不阻塞启动并回退默认值",
                p.returncode == 0
                and data == {"limit": 1, "enabled": False},
                p.stderr or p.stdout,
            )

    with tempfile.TemporaryDirectory() as tmp:
        model_dir = Path(tmp) / "models"
        model_dir.mkdir()
        for name in ("vision_model.onnx", "text_model.onnx", "tokenizer.json"):
            (model_dir / name).write_bytes(b"x")
        (model_dir / ".nine-model-id").write_text(
            "mobileclip-s0|757d59c9c6870a76a4b0306f05f5061bca15c39f\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.pop("NINE_SOLVER_ENABLED", None)
        env.update(
            DATA_DIR=tmp,
            MOCK_MODE="1",
            API_KEY="",
            NINE_MODEL_DIR=str(model_dir),
            NINE_SCORE_METHOD="invalid-method",
            NINE_SCORE_TEMPERATURE="not-a-number",
            NINE_SCORE_THRESHOLD="not-a-number",
            NINE_SCORE_THRESHOLD_MODE="invalid-mode",
            NINE_MAX_MATCHES="not-a-number",
            NINE_ORT_THREADS="not-a-number",
        )
        code = (
            "import json, os\n"
            "import main as m\n"
            "import nine_solver\n"
            "captured = {}\n"
            "class FakeNineSolver:\n"
            "    def __init__(self, **kwargs):\n"
            "        captured.update(kwargs)\n"
            "m._NINE_SOLVER = None\n"
            "orig_cls = nine_solver.NineSolver\n"
            "nine_solver.NineSolver = FakeNineSolver\n"
            "try:\n"
            "    solver = m._get_nine_solver()\n"
            "finally:\n"
            "    nine_solver.NineSolver = orig_cls\n"
            "print(json.dumps({\n"
            "    'created': solver is not None,\n"
            "    'captured': captured,\n"
            "    'health_ready': m._nine_solver_ready(),\n"
            "    'thread_fallback': nine_solver.parse_ort_threads('abc'),\n"
            "    'thread_zero': nine_solver.parse_ort_threads('0'),\n"
            "    'thread_valid': nine_solver.parse_ort_threads('3'),\n"
            "}, default=str))\n"
        )
        p = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(_REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        data = (
            json.loads(p.stdout.strip().splitlines()[-1])
            if p.returncode == 0 and p.stdout.strip()
            else {}
        )
        captured = data.get("captured") or {}
        check(
            "非法九宫格环境变量下使用 runtime_settings 校验后的默认参数初始化求解器",
            p.returncode == 0
            and data.get("created") is True
            and captured.get("model_name") == "mobileclip-s0"
            and captured.get("method") == "direct"
            and captured.get("temperature") == 10.0
            and captured.get("threshold") == 0.493094
            and captured.get("threshold_mode") == "absolute"
            and captured.get("max_matches") == 5
            and captured.get("ort_threads") == 2
            and data.get("health_ready") is True,
            p.stderr or p.stdout,
        )
        check(
            "ONNX 线程数解析对非法值与合法值处理正确",
            data.get("thread_fallback") == 2
            and data.get("thread_zero") == 2
            and data.get("thread_valid") == 3,
            str(data),
        )


def main_entry():
    asyncio.run(run())
    test_startup_invalid_overrides_and_concurrent_updates()
    test_env_startup_safety_and_nine_runtime_kwargs()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main_entry()
