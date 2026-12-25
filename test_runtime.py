"""运行时优化回归测试：限流缓存、设置/Key 缓存、异步日志、脱敏与非 ASCII 密码。"""

import asyncio
import json
import os
import tempfile
import threading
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
import grid_solver as gs  # noqa: E402
import main as m  # noqa: E402
import storage  # noqa: E402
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
        check("默认本机免鉴权命中缓存网络", access.bypass_reason("127.0.0.1") == "本机免鉴权")
        access.update_settings(localhost_bypass=False)
        check("关闭本机免鉴权后缓存立即失效", access.bypass_reason("127.0.0.1") is None)
    finally:
        storage.get_settings = orig_get
        access.update_settings(localhost_bypass=True, ip_bypass_cidrs=[], public_base_url="")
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


def test_grid_details_race():
    class StubGrid(gs.GridSolver):
        def __init__(self):
            self.labels = ["item"] * 9
            self.model_name = "stub"
            self.method = "dot"
            self.temperature = 100.0
            self.threshold = 0.25
            self.threshold_mode = "relative_max"
            self.max_matches = 5

        def encode_grid(self, image):
            layout = gs.GridLayout(
                cells=tuple((0, 0, 10, 10) for _ in range(9)),
                prompt_box=(0, 0, 5, 5),
                grid_bottom=30,
            )
            return {"layout": layout}

        def scores_from_encoded(self, encoded, *, method=None, temperature=None):
            import numpy as np

            scores = np.array([0.9, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])
            prompt_probs = np.full(9, 1 / 9)
            cell_probs = np.tile(prompt_probs, (9, 1))
            top_labels = [[("item", 0.11)] for _ in range(9)]
            return scores, prompt_probs, cell_probs, top_labels

    stub = StubGrid()
    res = stub.solve(b"stub-image")
    check(
        "GridSolver 将详情随结果返回且不写共享 last_details",
        res.details is not None
        and res.details.get("solver") == "grid"
        and res.details.get("matched") == [0]
        and not hasattr(stub, "last_details"),
        str(getattr(res, "details", None)),
    )

    class LegacyGrid:
        last_details = {"solver": "grid"}

        def solve(self, image):
            return {"grid": True}

    hybrid_legacy = gs.HybridClickSolver(grid_solver=LegacyGrid(), classic_solver=object())
    legacy_res = hybrid_legacy.solve(b"fake")
    check(
        "HybridClickSolver 兼容旧求解器 last_details",
        legacy_res == {"grid": True} and hybrid_legacy.last_details == {"solver": "grid"},
    )

    class ConcurrentGrid:
        last_details = None

        def __init__(self):
            self.barrier = threading.Barrier(2)

        def solve(self, image):
            label = image.decode("utf-8")
            # 模拟旧实现写共享属性，验证并发下不会互相串详情
            self.last_details = {"request": label}
            self.barrier.wait(timeout=5)
            return gs.GridClickResult(
                coords=[(1.0, 2.0)],
                confidences=[0.9],
                k=1,
                m=9,
                margin=0.1,
                grid_indices=[0],
                details={"request": label},
            )

    shared = ConcurrentGrid()
    results = {}

    def worker(label):
        hybrid = gs.HybridClickSolver(grid_solver=shared, classic_solver=object())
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
        grid_indices = [0]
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
                solver="grid",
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

    async def raise_internal(gt, challenge, rid=""):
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


async def run():
    test_rate_limiter()
    test_settings_cache()
    test_key_cache()
    test_grid_details_race()
    test_async_logging()
    await test_api_integration()
    await test_error_sanitization()
    await test_non_ascii_admin_password()
    storage.flush_pending()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    asyncio.run(run())