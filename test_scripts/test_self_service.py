"""公开自助申请 API Key 回归测试（MOCK_MODE，不发起外部请求）。

用法：python test_scripts/test_self_service.py
"""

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
_DATA_DIR = Path(_TMP.name)
# 先创建旧版表结构，验证新字段能自动迁移
_conn = sqlite3.connect(_DATA_DIR / "captcha-gateway.db")
_conn.executescript(
    """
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
    """
)
_conn.close()

os.environ.update(
    MOCK_MODE="1",
    API_KEY="self-service-fixed-key",
    ADMIN_PASSWORD="admin-test-pass",
    DATA_DIR=_TMP.name,
    MAX_CONCURRENCY="2",
    QUEUE_TIMEOUT="0.1",
    SOLVE_TIMEOUT="1",
    MOCK_DELAY="0",
    RATE_LIMIT_RPM="0",
    SELF_SERVICE_ENABLED="1",
    SELF_SERVICE_IP_DAILY_LIMIT="1",
)

import httpx  # noqa: E402
import public  # noqa: E402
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
    async with client_for("10.9.0.1") as visitor:
        r = await visitor.get("/api/public/status")
        j = r.json()
        check(
            "公开状态接口返回申请开关与限额",
            r.status_code == 200
            and j.get("enabled") is True
            and j.get("ip_daily_limit") == 1
            and j.get("public_base_url") == ""
            and j.get("api_url") == "/solve",
            str(j),
        )

        r = await visitor.get("/apply")
        check(
            "公开申请页路由可访问",
            r.status_code in (200, 503)
            and "text/html" in r.headers.get("content-type", "")
            and (r.status_code != 200 or "<div id=\"root\">" in r.text),
            f"{r.status_code} {r.headers.get('content-type')}",
        )

        r = await visitor.post("/api/public/keys", json={"name": ""})
        check("空应用名称返回 400", r.status_code == 400 and r.json().get("ok") is False)
        r = await visitor.post("/api/public/keys", json={"name": "a" * 65})
        check("应用名称超长返回 400", r.status_code == 400)
        r = await visitor.post("/api/public/keys", json={"name": "测试", "purpose": "p" * 201})
        check("用途说明超长返回 400", r.status_code == 400)
        r = await visitor.post(
            "/api/public/keys",
            content=b'{"name":"' + b"a" * (64 * 1024) + b'"}',
            headers={"Content-Type": "application/json"},
        )
        check(
            "自助申请超过 64KB 的 JSON 请求体返回 413",
            r.status_code == 413
            and r.json().get("ok") is False
            and r.json().get("error") == "请求体过大",
            f"{r.status_code} {r.text[:200]}",
        )

        r = await visitor.post(
            "/api/public/keys", json={"name": "访客应用", "purpose": "个人签到脚本"}
        )
        j = r.json()
        key1 = j.get("key", "")
        record1 = j.get("record") or {}
        check(
            "自助申请成功返回一次完整 Key",
            r.status_code == 200
            and key1.startswith("cgw_")
            and record1.get("source") == "self_service"
            and record1.get("purpose") == "个人签到脚本"
            and "created_ip" not in record1,
            str(j),
        )

        conn = sqlite3.connect(_DATA_DIR / "captcha-gateway.db")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(api_keys)").fetchall()}
        conn.close()
        check(
            "旧数据库自动补齐来源/用途/IP 字段",
            {"source", "purpose", "created_ip"} <= cols,
            str(cols),
        )

        r = await visitor.post("/api/public/keys", json={"name": "再申请一个"})
        check("同一 IP 超过每日限额返回 429", r.status_code == 429 and r.json().get("ok") is False)

    async with client_for("10.9.0.2") as visitor2:
        r = await visitor2.post("/api/public/keys", json={"name": "第二个应用"})
        j = r.json()
        key2 = j.get("key", "")
        record2 = j.get("record") or {}
        check(
            "不同 IP 可以正常申请",
            r.status_code == 200 and key2.startswith("cgw_") and record2.get("id") != record1.get("id"),
            str(j),
        )

    async with client_for("10.9.0.3") as caller:
        r = await caller.get("/solve", params={"gt": "g", "challenge": "c"})
        check("未携带 Key 访问打码接口返回 40101", r.json()["code"] == 40101)
        r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": key1}
        )
        check(
            "自助申请的 Key 可以调用打码接口",
            r.status_code == 200 and r.json()["code"] == 0,
            str(r.json()),
        )
        r = await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": key2}
        )
        check("第二个自助 Key 可以调用打码接口", r.status_code == 200 and r.json()["code"] == 0)

    async with client_for("10.9.0.9") as admin:
        r = await admin.post("/api/admin/login", json={"password": "admin-test-pass"})
        check("管理员登录成功", r.status_code == 200 and r.json().get("ok") is True)
        r = await admin.get("/api/admin/keys")
        body = r.text
        keys = r.json().get("keys", [])
        by_id = {item["id"]: item for item in keys}
        admin_record = by_id.get(record1.get("id"))
        second_record = by_id.get(record2.get("id"))
        check(
            "管理后台 Key 列表展示自助来源、用途和申请 IP",
            bool(admin_record)
            and admin_record.get("source") == "self_service"
            and admin_record.get("purpose") == "个人签到脚本"
            and admin_record.get("created_ip") == "10.9.0.1"
            and second_record is not None
            and second_record.get("created_ip") == "10.9.0.2",
            str(keys)[:400],
        )
        check("管理后台 Key 列表不泄露完整 Key", key1 not in body and key2 not in body)

        r = await admin.post(f"/api/admin/keys/{record2['id']}/toggle", json={"enabled": False})
        check("管理员可以停用自助 Key", r.status_code == 200 and r.json()["record"]["enabled"] is False)

        r = await admin.post("/api/admin/keys", json={"name": "管理员 Key"})
        admin_created = r.json().get("record") or {}
        check(
            "管理员创建的 Key 来源仍为 admin",
            r.status_code == 200
            and admin_created.get("source") == "admin"
            and admin_created.get("purpose") == ""
            and admin_created.get("created_ip") is None,
            str(admin_created),
        )

    async with client_for("10.9.0.4") as disabled_caller:
        r = await disabled_caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": key2}
        )
        check("被停用的自助 Key 返回 40101", r.status_code == 401 and r.json()["code"] == 40101)

    async with client_for("10.9.0.9") as admin:
        r = await admin.post("/api/admin/login", json={"password": "admin-test-pass"})
        check("管理员重新登录成功", r.status_code == 200 and r.json().get("ok") is True)
        r = await admin.delete(f"/api/admin/keys/{record2['id']}")
        check("管理员可以撤销自助 Key", r.status_code == 200 and r.json().get("ok") is True)

    async with client_for("10.9.0.6") as revoked_caller:
        r = await revoked_caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": key2}
        )
        check("被撤销的自助 Key 返回 40101", r.status_code == 401 and r.json()["code"] == 40101)

    public.SELF_SERVICE_ENABLED = False
    async with client_for("10.9.0.7") as closed_visitor:
        r = await closed_visitor.get("/api/public/status")
        check("关闭开关后状态接口显示未开放", r.json().get("enabled") is False)
        r = await closed_visitor.post("/api/public/keys", json={"name": "不应成功"})
        check("关闭开关后申请接口返回 403", r.status_code == 403 and r.json().get("ok") is False)
    public.SELF_SERVICE_ENABLED = True


def main_entry():
    asyncio.run(run())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main_entry()
