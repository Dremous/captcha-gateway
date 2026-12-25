"""WebUI 管理后台 API 回归测试（MOCK_MODE，不发起外部请求）。

用法：python test_admin.py
"""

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
    DATA_DIR=_TMP.name,
    MAX_CONCURRENCY="2",
    QUEUE_TIMEOUT="0.1",
    SOLVE_TIMEOUT="1",
    MOCK_DELAY="0",
    RATE_LIMIT_RPM="0",
    RETRY_AFTER="5",
)

import httpx  # noqa: E402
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
            r = await caller.get("/", params={"gt": "g", "challenge": "c"})
            check("未携带 Key 返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
            r = await caller.get(
                "/", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": "wrong"}
            )
            check("错误 Key 返回 40101", r.json()["code"] == 40101)

            r = await caller.get(
                "/", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": full_key}
            )
            check(
                "使用 WebUI 下发的 Key 识别成功",
                r.status_code == 200 and r.json()["code"] == 0,
                str(r.json()),
            )

            # 参数缺失也记入日志，便于后台排查
            r = await caller.get(
                "/", params={"version": "3", "gt": "g"}, headers={"X-API-Key": full_key}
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
            "Key 调用次数与成功次数已累计",
            rec["use_count"] == 2 and rec["success_count"] == 1 and rec["last_used_at"],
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
            r = await caller.get(
                "/", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": full_key}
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
            r = await caller.get(
                "/", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": full_key}
            )
            check("撤销后的 Key 返回 40101", r.json()["code"] == 40101)
        r = await admin.delete(f"/api/admin/keys/{second_id}")
        check("撤销第二个 Key 成功", r.status_code == 200)
        r = await admin.get("/api/admin/me")
        check("无可用 Key 后回到开放模式", r.json()["auth_enabled"] is False)
        async with client_for("10.1.0.5") as caller:
            r = await caller.get(
                "/", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": second_key}
            )
            check("开放模式下请求可正常识别", r.status_code == 200 and r.json()["code"] == 0)

        # 7. 退出登录
        r = await admin.post("/api/admin/logout")
        check("退出登录成功", r.status_code == 200 and r.json()["ok"] is True)
        r = await admin.get("/api/admin/me")
        check("退出后 /me 返回 401", r.status_code == 401)

    check("SQLite 数据库文件已创建", (Path(_TMP.name) / "captcha-gateway.db").exists())

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    _TMP.cleanup()
    sys.exit(1 if FAIL else 0)


asyncio.run(run())