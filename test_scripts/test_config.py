"""启动配置解析与校验回归测试。"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = _REPO_ROOT
PASS, FAIL = 0, 0
CONFIG_ENV_KEYS = (
    "V3_WORKERS",
    "V4_MAX_CONCURRENCY",
    "MAX_CONCURRENCY",
    "QUEUE_TIMEOUT",
    "SOLVE_TIMEOUT",
    "PLAYWRIGHT_TIMEOUT",
    "RETRY_AFTER",
    "RATE_LIMIT_RPM",
    "AUTH_FAIL_MAX",
    "AUTH_FAIL_WINDOW",
    "INVALID_PARAM_MAX",
    "INVALID_PARAM_WINDOW",
    "MOCK_DELAY",
    "ADMIN_SESSION_HOURS",
    "ADMIN_LOGIN_MAX_FAILURES",
    "ADMIN_LOGIN_WINDOW",
)


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def run_python(code: str, overrides: dict[str, str] | None = None):
    env = os.environ.copy()
    for key in CONFIG_ENV_KEYS:
        env.pop(key, None)
    if overrides:
        env.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_defaults_and_compat():
    code = (
        "import json, config, blocking; print(json.dumps({"
        "'v3_workers': config.V3_WORKERS, 'v3': config.V3_CONCURRENCY, "
        "'v4': config.V4_MAX_CONCURRENCY, "
        "'source': config.V4_CONCURRENCY_SOURCE, "
        "'blocking_workers': blocking._default_pool.max_workers}))"
    )
    p = run_python(code)
    data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
    check(
        "默认 v3 worker=1、v4=2，阻塞池与 v3 worker 数一致",
        p.returncode == 0
        and data
        == {
            "v3_workers": 1,
            "v3": 1,
            "v4": 2,
            "source": "default",
            "blocking_workers": 1,
        },
        p.stderr or p.stdout,
    )

    p = run_python(code, {"V3_WORKERS": "2"})
    data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
    check(
        "V3_WORKERS=2 同步放大 v3 并发与阻塞池",
        p.returncode == 0
        and data.get("v3_workers") == 2
        and data.get("v3") == 2
        and data.get("blocking_workers") == 2,
        p.stderr or p.stdout,
    )

    p = run_python(code, {"MAX_CONCURRENCY": "3"})
    data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
    check(
        "旧 MAX_CONCURRENCY 作为 v4 并发兼容回退",
        p.returncode == 0
        and data.get("v4") == 3
        and data.get("source") == "MAX_CONCURRENCY",
        p.stderr or p.stdout,
    )

    p = run_python(code, {"MAX_CONCURRENCY": "3", "V4_MAX_CONCURRENCY": "4"})
    data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
    check(
        "V4_MAX_CONCURRENCY 优先于旧 MAX_CONCURRENCY",
        p.returncode == 0 and data.get("v4") == 4 and data.get("source") == "V4_MAX_CONCURRENCY",
        p.stderr or p.stdout,
    )


    pool_code = (
        "import json, blocking; print(json.dumps({"
        "'v3': blocking._default_pool.max_workers, "
        "'v4': blocking._v4_pool.max_workers}))"
    )
    p = run_python(pool_code, {"V3_WORKERS": "2", "V4_MAX_CONCURRENCY": "3"})
    data = json.loads(p.stdout.strip()) if p.returncode == 0 else {}
    check(
        "v3/v4 阻塞任务池大小分别跟随 v3 worker 与 v4 并发",
        p.returncode == 0 and data == {"v3": 2, "v4": 3},
        p.stderr or p.stdout,
    )


def test_invalid_values_fail_fast():
    cases = [
        ("V3_WORKERS", "0", "V3_WORKERS 必须 >= 1"),
        ("V3_WORKERS", "5", "V3_WORKERS 必须 <= 4"),
        ("V3_WORKERS", "abc", "V3_WORKERS 必须是整数"),
        ("V4_MAX_CONCURRENCY", "0", "V4_MAX_CONCURRENCY 必须 >= 1"),
        ("V4_MAX_CONCURRENCY", "17", "V4_MAX_CONCURRENCY 必须 <= 16"),
        ("MAX_CONCURRENCY", "-1", "MAX_CONCURRENCY 必须 >= 1"),
        ("MAX_CONCURRENCY", "17", "MAX_CONCURRENCY 必须 <= 16"),
        ("QUEUE_TIMEOUT", "-0.1", "QUEUE_TIMEOUT 必须 >= 0.0"),
        ("QUEUE_TIMEOUT", "120.1", "QUEUE_TIMEOUT 必须 <= 120.0"),
        ("SOLVE_TIMEOUT", "0", "SOLVE_TIMEOUT 必须 > 0.0"),
        ("SOLVE_TIMEOUT", "120", "SOLVE_TIMEOUT 必须 < 120.0"),
        ("PLAYWRIGHT_TIMEOUT", "0", "PLAYWRIGHT_TIMEOUT 必须 > 0.0"),
        ("PLAYWRIGHT_TIMEOUT", "120", "PLAYWRIGHT_TIMEOUT 必须 < 120.0"),
        ("RETRY_AFTER", "3601", "RETRY_AFTER 必须 <= 3600"),
        ("AUTH_FAIL_MAX", "-1", "AUTH_FAIL_MAX 必须 >= 0"),
        ("AUTH_FAIL_MAX", "10001", "AUTH_FAIL_MAX 必须 <= 10000"),
        ("AUTH_FAIL_WINDOW", "0", "AUTH_FAIL_WINDOW 必须 >= 1"),
        ("AUTH_FAIL_WINDOW", "86401", "AUTH_FAIL_WINDOW 必须 <= 86400"),
        ("INVALID_PARAM_MAX", "10001", "INVALID_PARAM_MAX 必须 <= 10000"),
        ("INVALID_PARAM_WINDOW", "0", "INVALID_PARAM_WINDOW 必须 >= 1"),
        ("INVALID_PARAM_WINDOW", "86401", "INVALID_PARAM_WINDOW 必须 <= 86400"),
        ("RATE_LIMIT_RPM", "-1", "RATE_LIMIT_RPM 必须 >= 0"),
        ("RATE_LIMIT_RPM", "100001", "RATE_LIMIT_RPM 必须 <= 100000"),
        ("QUEUE_TIMEOUT", "abc", "QUEUE_TIMEOUT 必须是数字"),
    ]
    for name, value, expected in cases:
        p = run_python("import config", {name: value})
        check(
            f"非法 {name}={value} 启动即失败",
            p.returncode != 0 and expected in p.stderr,
            p.stderr[-300:] if p.stderr else p.stdout[-300:],
        )


def test_admin_env_validation():
    valid = run_python(
        "import admin; print(admin.ADMIN_SESSION_HOURS, admin.LOGIN_MAX_FAILURES, admin.LOGIN_WINDOW_SECONDS)",
        {
            "ADMIN_SESSION_HOURS": "0.5",
            "ADMIN_LOGIN_MAX_FAILURES": "0",
            "ADMIN_LOGIN_WINDOW": "86400",
        },
    )
    check(
        "合法管理员环境变量可正常导入",
        valid.returncode == 0 and valid.stdout.strip().startswith("0.5 0 86400"),
        valid.stderr or valid.stdout,
    )
    cases = [
        ("ADMIN_SESSION_HOURS", "0", "ADMIN_SESSION_HOURS 必须 > 0.0"),
        ("ADMIN_SESSION_HOURS", "721", "ADMIN_SESSION_HOURS 必须 <= 720.0"),
        ("ADMIN_SESSION_HOURS", "nan", "ADMIN_SESSION_HOURS 必须是有限数字"),
        ("ADMIN_SESSION_HOURS", "inf", "ADMIN_SESSION_HOURS 必须是有限数字"),
        ("ADMIN_LOGIN_MAX_FAILURES", "-1", "ADMIN_LOGIN_MAX_FAILURES 必须 >= 0"),
        ("ADMIN_LOGIN_MAX_FAILURES", "10001", "ADMIN_LOGIN_MAX_FAILURES 必须 <= 10000"),
        ("ADMIN_LOGIN_WINDOW", "0", "ADMIN_LOGIN_WINDOW 必须 >= 1"),
        ("ADMIN_LOGIN_WINDOW", "86401", "ADMIN_LOGIN_WINDOW 必须 <= 86400"),
        ("ADMIN_LOGIN_WINDOW", "9" * 400, "ADMIN_LOGIN_WINDOW 必须 <= 86400"),
    ]
    for name, value, expected in cases:
        p = run_python("import admin", {name: value})
        check(
            f"非法 {name}={value[:12]} 启动即失败",
            p.returncode != 0 and expected in p.stderr,
            p.stderr[-300:] if p.stderr else p.stdout[-300:],
        )


def main():
    test_defaults_and_compat()
    test_invalid_values_fail_fast()
    test_admin_env_validation()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()