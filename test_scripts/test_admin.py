"""WebUI 管理后台 API 回归测试（MOCK_MODE，不发起外部请求）。

用法：python test_scripts/test_admin.py
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.update(
    MOCK_MODE="1",
    API_KEY="",
    ADMIN_PASSWORD="admin-test-pass",
    ADMIN_LOGIN_MAX_FAILURES="5",
    ADMIN_LOGIN_WINDOW="60",
    AUTH_FAIL_MAX="5",
    AUTH_FAIL_WINDOW="60",
    DATA_DIR=_TMP.name,
    MAX_CONCURRENCY="2",
    QUEUE_TIMEOUT="0.1",
    SOLVE_TIMEOUT="1",
    MOCK_DELAY="0",
    RATE_LIMIT_RPM="0",
    RETRY_AFTER="5",
)

import httpx  # noqa: E402
import admin as admin_module  # noqa: E402
import storage  # noqa: E402
from main import app  # noqa: E402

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
        transport=httpx.ASGITransport(app=app, client=(ip, 12345)),
        base_url="http://test",
    )


async def run():
    async with client_for("10.1.0.1") as admin:
        # 1. 管理员登录
        r = await admin.get("/api/admin/me")
        check("未登录访问 /me 返回 401", r.status_code == 401 and r.json()["ok"] is False)
        r = await admin.get("/api/admin/keys")
        check("未登录访问 /keys 返回 401", r.status_code == 401)

        r = await admin.post("/api/admin/login", json={"password": "wrong"})
        check("错误密码登录失败", r.status_code == 401 and r.json()["ok"] is False)

        r = await admin.post("/api/admin/login", json={"password": "admin-test-pass"})
        check("正确密码登录成功", r.status_code == 200 and r.json()["ok"] is True)
        check("登录下发 HttpOnly Cookie", "cgw_admin" in admin.cookies)

        r = await admin.get("/api/admin/me")
        j = r.json()
        check(
            "登录后 /me 返回管理员信息",
            r.status_code == 200 and j["username"] == "admin" and j["auth_enabled"] is False,
            str(j),
        )

        # 2. 下发 API Key
        r = await admin.post("/api/admin/keys", json={"name": ""})
        check("空名称不能创建 Key", r.status_code == 400)

        r = await admin.post("/api/admin/keys", json={"name": "测试 Key"})
        j = r.json()
        full_key = j.get("key", "")
        key_id = j.get("record", {}).get("id")
        check(
            "创建 Key 返回一次完整 Key",
            r.status_code == 200 and full_key.startswith("cgw_") and len(full_key) > 30,
            str(j),
        )
        check(
            "创建 Key 记录含前缀与启用状态",
            j.get("record", {}).get("key_prefix") == full_key[:12]
            and j["record"].get("enabled") is True,
        )

        r = await admin.get("/api/admin/keys")
        keys = r.json().get("keys", [])
        check("Key 列表包含新建 Key", len(keys) == 1 and keys[0]["id"] == key_id)
        check(
            "Key 列表不返回完整 Key",
            full_key not in r.text and keys[0]["key_prefix"] == full_key[:12],
        )

        r = await admin.get("/api/admin/me")
        check("/me 显示调用鉴权已启用", r.json().get("auth_enabled") is True)

        # 3. 用新 Key 调用打码接口
        async with client_for("10.1.0.2") as caller:
            r = await caller.get("/solve", params={"gt": "g", "challenge": "c"})
            check("未携带 Key 返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
            r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": "wrong"}
            )
            check("错误 Key 返回 40101", r.json()["code"] == 40101)

            r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": full_key}
            )
            check(
                "使用 WebUI 下发的 Key 识别成功",
                r.status_code == 200 and r.json()["code"] == 0,
                str(r.json()),
            )

            # 参数缺失也记入日志，便于后台排查
            r = await caller.get("/solve", params={"version": "3", "gt": "g"}, headers={"X-API-Key": full_key}
            )
            check("缺参请求返回 40001", r.json()["code"] == 40001)

        # 4. 仪表盘统计
        r = await admin.get("/api/admin/stats/overview")
        j = r.json()
        check(
            "仪表盘今日统计仅包含进入识别的请求",
            r.status_code == 200
            and j["today"]["total"] == 1
            and j["today"]["success"] == 1
            and j["today"]["failed"] == 0
            and j["today"]["success_rate"] == 1.0,
            str(j.get("today")),
        )
        check(
            "仪表盘统计版本与启用 Key 数",
            j["versions"].get("3", 0) == 1 and j["keys"]["enabled"] == 1,
            str(j.get("versions")),
        )
        check(
            "仪表盘返回最近识别记录",
            len(j["recent"]) == 1
            and j["recent"][0]["request_id"]
            and j["recent"][0]["attempted"] is True,
            str(j.get("recent")),
        )

        r = await admin.get("/api/admin/keys")
        rec = r.json()["keys"][0]
        check(
            "Key 调用次数仅统计识别请求且成功次数已累计",
            rec["use_count"] == 1 and rec["success_count"] == 1 and rec["last_used_at"],
            str(rec),
        )

        r = await admin.get("/api/admin/stats/timeseries", params={"range": "24h"})
        j = r.json()
        check(
            "24h 趋势返回 24 个桶并仅统计识别请求",
            r.status_code == 200
            and len(j["buckets"]) == 24
            and sum(bucket["total"] for bucket in j["buckets"]) == 1,
            str(j)[:200],
        )
        r = await admin.get("/api/admin/stats/timeseries", params={"range": "7d"})
        check(
            "7d 趋势返回 7 个桶",
            r.status_code == 200 and len(r.json()["buckets"]) == 7,
        )

        # 5. 请求日志筛选与分页
        r = await admin.get("/api/admin/requests", params={"limit": 2, "offset": 0})
        j = r.json()
        check(
            "请求日志分页返回",
            r.status_code == 200 and j["total"] >= 4 and len(j["items"]) == 2,
            str({k: j.get(k) for k in ("total", "limit", "offset")}),
        )
        r = await admin.get("/api/admin/requests", params={"limit": 100})
        all_items = r.json().get("items", [])
        check(
            "请求日志保留鉴权/参数错误并标记未进入识别",
            any(item["attempted"] is False for item in all_items)
            and any(item["attempted"] is True for item in all_items),
            str([(item["code"], item["attempted"]) for item in all_items]),
        )
        r = await admin.get("/api/admin/requests", params={"scope": "attempted"})
        j = r.json()
        check(
            "scope=attempted 只返回打码记录",
            r.status_code == 200
            and j["total"] == 1
            and all(item["attempted"] is True for item in j["items"]),
            str({k: j.get(k) for k in ("total", "items")}),
        )
        r = await admin.get("/api/admin/requests", params={"scope": "invalid"})
        j = r.json()
        check(
            "scope=invalid 只返回未进入识别的错误日志",
            r.status_code == 200
            and j["total"] == 3
            and all(item["attempted"] is False for item in j["items"])
            and {item["code"] for item in j["items"]} == {40001, 40101},
            str({k: j.get(k) for k in ("total", "items")}),
        )
        r = await admin.get(
            "/api/admin/requests", params={"scope": "invalid", "version": "4"}
        )
        check("错误日志支持叠加版本筛选", r.status_code == 200 and r.json()["total"] == 0)
        r = await admin.get("/api/admin/requests", params={"scope": "bad"})
        check("非法 scope 返回 400", r.status_code == 400)
        r = await admin.get("/api/admin/requests", params={"status": "success"})
        j = r.json()
        check(
            "请求日志按成功筛选",
            j["total"] == 1 and j["items"][0]["key_name"] == "测试 Key",
            str(j),
        )
        r = await admin.get("/api/admin/requests", params={"version": "4"})
        check("请求日志按版本筛选无结果", r.json()["total"] == 0)
        r = await admin.get("/api/admin/keys")
        first = r.json()["keys"][0]
        r = await admin.get("/api/admin/requests", params={"key_id": first["id"]})
        check("请求日志按 Key 筛选", r.json()["total"] == 2)

        # 6. 停用 / 启用 / 撤销
        r = await admin.post(f"/api/admin/keys/{key_id}/toggle", json={"enabled": False})
        check("停用 Key 成功", r.status_code == 200 and r.json()["record"]["enabled"] is False)
        async with client_for("10.1.0.3") as caller:
            r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": full_key}
            )
            check("停用后的 Key 返回 40101", r.json()["code"] == 40101)

        r = await admin.post(f"/api/admin/keys/{key_id}/toggle", json={"enabled": True})
        check("重新启用 Key 成功", r.status_code == 200 and r.json()["record"]["enabled"] is True)

        r = await admin.post("/api/admin/keys", json={"name": "保留 Key"})
        check("创建第二个 Key", r.status_code == 200 and r.json()["ok"] is True)
        second_id = r.json()["record"]["id"]
        second_key = r.json()["key"]

        r = await admin.delete(f"/api/admin/keys/{key_id}")
        check("撤销 Key 成功", r.status_code == 200 and r.json()["ok"] is True)
        async with client_for("10.1.0.4") as caller:
            r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": full_key}
            )
            check("撤销后的 Key 返回 40101", r.json()["code"] == 40101)
        r = await admin.delete(f"/api/admin/keys/{second_id}")
        check("撤销第二个 Key 成功", r.status_code == 200)
        r = await admin.get("/api/admin/me")
        check("无可用 Key 后回到开放模式", r.json()["auth_enabled"] is False)
        async with client_for("10.1.0.5") as caller:
            r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": second_key}
            )
            check("开放模式下请求可正常识别", r.status_code == 200 and r.json()["code"] == 0)

        # 7. 无效 API Key 前置限流：只限制错误尝试，不影响同 IP 正确 Key
        r = await admin.post("/api/admin/keys", json={"name": "限流测试 Key"})
        limited_key = r.json().get("key", "")
        base_total = (await admin.get("/api/admin/requests")).json()["total"]
        async with client_for("10.8.1.1") as attacker:
            codes = []
            for _ in range(5):
                r = await attacker.get(
                    "/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": "wrong"}
                )
                codes.append(r.json().get("code"))
            check("连续 5 次错误 Key 均返回 40101", codes == [40101] * 5, str(codes))
            mid_total = (await admin.get("/api/admin/requests")).json()["total"]
            check("前 5 次错误 Key 正常记入错误日志", mid_total == base_total + 5, f"{base_total}->{mid_total}")
            r = await attacker.get(
                "/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": "wrong"}
            )
            check(
                "超过阈值后错误 Key 返回 42901 且带 Retry-After",
                r.status_code == 429
                and r.json().get("code") == 42901
                and "retry-after" in r.headers,
                str(r.text),
            )
            blocked_total = (await admin.get("/api/admin/requests")).json()["total"]
            check("被前置限流拦截的请求不写入数据库", blocked_total == mid_total, f"{mid_total}->{blocked_total}")
            r = await attacker.get(
                "/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": limited_key}
            )
            check(
                "同 IP 限流期间携带正确 Key 仍可识别",
                r.status_code == 200 and r.json().get("code") == 0,
                str(r.text),
            )

        # 8. 管理后台登录失败限流
        async with client_for("10.8.2.1") as brute:
            statuses = []
            for _ in range(5):
                r = await brute.post("/api/admin/login", json={"password": "wrong"})
                statuses.append(r.status_code)
            check("连续 5 次错误密码均返回 401", statuses == [401] * 5, str(statuses))
            r = await brute.post("/api/admin/login", json={"password": "admin-test-pass"})
            check(
                "登录限流触发后返回 429 且带 Retry-After",
                r.status_code == 429 and r.json().get("ok") is False and "retry-after" in r.headers,
                str(r.text),
            )
            r = await brute.post(
                "/api/admin/login",
                content=b'{"password":"' + b"a" * (64 * 1024) + b'"}',
                headers={"Content-Type": "application/json"},
            )
            check(
                "已限流的登录请求先返回 429，不读取超大请求体",
                r.status_code == 429 and r.json().get("ok") is False,
                f"{r.status_code} {r.text[:200]}",
            )
        async with client_for("10.8.2.2") as other_admin:
            r = await other_admin.post("/api/admin/login", json={"password": "admin-test-pass"})
            check("登录限流按 IP 隔离，其他 IP 仍可登录", r.status_code == 200, str(r.text))
        # 8.1 并发登录请求不能绕过失败次数限流
        ip = "10.8.2.4"
        admin_module._login_limiter.clear(ip)
        orig_json_body = admin_module._json_body
        release_body = asyncio.Event()
        all_entered = asyncio.Event()
        entered = 0

        async def slow_body(_request):
            nonlocal entered
            entered += 1
            if entered >= 6:
                all_entered.set()
            await release_body.wait()
            return {"password": "wrong"}

        admin_module._json_body = slow_body
        try:
            async with client_for(ip) as burst:
                tasks = [
                    asyncio.create_task(
                        burst.post("/api/admin/login", json={"password": "wrong"})
                    )
                    for _ in range(6)
                ]
                await asyncio.wait_for(all_entered.wait(), timeout=1.0)
                release_body.set()
                responses = await asyncio.gather(*tasks)
                burst_statuses = [item.status_code for item in responses]
            check(
                "并发登录请求不会绕过失败次数限流",
                burst_statuses.count(401) == 5 and burst_statuses.count(429) == 1,
                str(burst_statuses),
            )
        finally:
            release_body.set()
            admin_module._json_body = orig_json_body
            admin_module._login_limiter.clear(ip)

        async with client_for("10.8.2.5") as oversized_admin:
            r = await oversized_admin.post(
                "/api/admin/login",
                content=b'{"password":"' + b"a" * (64 * 1024) + b'"}',
                headers={"Content-Type": "application/json"},
            )
            check(
                "管理员登录超过 64KB 的 JSON 请求体返回 413",
                r.status_code == 413
                and r.json().get("ok") is False
                and r.json().get("error") == "请求体过大",
                f"{r.status_code} {r.text[:200]}",
            )

        async with client_for("10.8.2.3") as reset_admin:
            for _ in range(4):
                await reset_admin.post("/api/admin/login", json={"password": "wrong"})
            r = await reset_admin.post("/api/admin/login", json={"password": "admin-test-pass"})
            check("未达阈值时正确密码可登录并清空失败计数", r.status_code == 200)
            for _ in range(4):
                await reset_admin.post("/api/admin/login", json={"password": "wrong"})
            r = await reset_admin.post("/api/admin/login", json={"password": "admin-test-pass"})
            check("登录成功后失败计数已重置", r.status_code == 200, str(r.text))

        # 9. 退出登录
        r = await admin.post("/api/admin/logout")
        check("退出登录成功", r.status_code == 200 and r.json()["ok"] is True)
        r = await admin.get("/api/admin/me")
        check("退出后 /me 返回 401", r.status_code == 401)

    check("SQLite 数据库文件已创建", (Path(_TMP.name) / "captcha-gateway.db").exists())

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    storage.flush_pending()
    _TMP.cleanup()
    sys.exit(1 if FAIL else 0)


asyncio.run(run())