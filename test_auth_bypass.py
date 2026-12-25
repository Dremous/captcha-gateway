"""本机 / IP 子网白名单免鉴权回归测试（MOCK_MODE，不发起外部请求）。

用法：python test_auth_bypass.py
"""

import asyncio
import os
import tempfile

_TMP = tempfile.TemporaryDirectory()
os.environ.update(
    MOCK_MODE="1",
    API_KEY="bypass-test-key",
    ADMIN_PASSWORD="admin-test-pass",
    DATA_DIR=_TMP.name,
    MAX_CONCURRENCY="2",
    QUEUE_TIMEOUT="0.1",
    SOLVE_TIMEOUT="1",
    MOCK_DELAY="0",
    RATE_LIMIT_RPM="0",
    AUTH_BYPASS_LOCALHOST="1",
    AUTH_BYPASS_CIDRS="10.20.0.0/16, fd00:1234::/32, 192.168.50.7",
)

import httpx  # noqa: E402
import ipaddress  # noqa: E402
import main  # noqa: E402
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


async def solve_request(ip: str, headers: dict | None = None):
    async with client_for(ip) as caller:
        return await caller.get("/", params={"gt": "g", "challenge": "c"}, headers=headers)


async def run():
    # 1. 解析 AUTH_BYPASS_CIDRS
    nets = main.parse_bypass_cidrs("bad-cidr, 10.0.0.0/33, 10.1.2.3, fd00::/8")
    check(
        "CIDR 解析支持单个 IP 并忽略非法项",
        len(nets) == 2
        and ipaddress.ip_network("10.1.2.3/32") in nets
        and ipaddress.ip_network("fd00::/8") in nets,
        str(nets),
    )
    check(
        "启动配置加载了白名单子网",
        len(main.AUTH_BYPASS_NETWORKS) == 3,
        str(main.AUTH_BYPASS_NETWORKS),
    )

    # 2. 本机回环地址免鉴权
    r = await solve_request("127.0.0.1")
    check("IPv4 本机免 Key 识别成功", r.status_code == 200 and r.json()["code"] == 0, str(r.json()))
    r = await solve_request("127.6.6.6")
    check("127.0.0.0/8 内地址免 Key 识别成功", r.json()["code"] == 0)
    r = await solve_request("::1")
    check("IPv6 ::1 免 Key 识别成功", r.json()["code"] == 0)
    r = await solve_request("::ffff:127.0.0.1")
    check("IPv4 映射的 ::ffff:127.0.0.1 免 Key 识别成功", r.json()["code"] == 0)
    r = await solve_request("127.0.0.1", headers={"X-API-Key": "wrong"})
    check("本机携带错误 Key 仍免鉴权成功", r.json()["code"] == 0)

    # 3. 白名单命中免鉴权
    r = await solve_request("10.20.1.5")
    check("IPv4 子网白名单免 Key 识别成功", r.json()["code"] == 0, str(r.json()))
    r = await solve_request("192.168.50.7")
    check("白名单单个 IP 免 Key 识别成功", r.json()["code"] == 0)
    r = await solve_request("fd00:1234::5")
    check("IPv6 子网白名单免 Key 识别成功", r.json()["code"] == 0)
    r = await solve_request("::ffff:10.20.1.5")
    check("IPv4 映射地址命中 IPv4 白名单", r.json()["code"] == 0)

    # 4. 白名单外仍需鉴权，且不能伪造转发头绕过
    r = await solve_request("10.21.0.1")
    check("白名单外无 Key 返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
    r = await solve_request("192.168.50.8")
    check("相邻单 IP 之外无 Key 返回 40101", r.json()["code"] == 40101)
    r = await solve_request("fd00:9999::1")
    check("白名单外 IPv6 无 Key 返回 40101", r.json()["code"] == 40101)
    r = await solve_request("10.21.0.1", headers={"X-Forwarded-For": "10.20.1.5"})
    check("伪造 X-Forwarded-For 无法绕过鉴权", r.json()["code"] == 40101)
    r = await solve_request("10.21.0.1", headers={"X-API-Key": "bypass-test-key"})
    check("白名单外携带有效 Key 识别成功", r.json()["code"] == 0)

    # 5. 管理后台不受免鉴权影响
    async with client_for("127.0.0.1") as admin:
        r = await admin.get("/api/admin/me")
        check("本机未登录访问管理后台仍返回 401", r.status_code == 401)
        r = await admin.get("/api/admin/keys")
        check("本机未登录访问 Key 接口仍返回 401", r.status_code == 401)
        r = await admin.post("/api/admin/login", json={"password": "wrong"})
        check("本机错误管理密码仍登录失败", r.status_code == 401)
        r = await admin.post("/api/admin/login", json={"password": "admin-test-pass"})
        check("本机正确管理密码登录成功", r.status_code == 200 and r.json()["ok"] is True)
        r = await admin.get("/api/admin/requests", params={"limit": 50})
        logs = r.json().get("items", [])
        check(
            "请求日志记录本机免鉴权来源",
            any(
                item.get("key_name") == "本机免鉴权" and item.get("key_id") is None
                for item in logs
            ),
            str(logs[:2]),
        )
        check(
            "请求日志记录 IP 白名单免鉴权来源",
            any(
                item.get("key_name") == "IP 白名单免鉴权" and item.get("key_id") is None
                for item in logs
            ),
            str(logs[:2]),
        )

    # 6. 关闭本机免鉴权后回环地址需要 Key，白名单仍生效
    main.AUTH_BYPASS_LOCALHOST = False
    r = await solve_request("127.0.0.1")
    check("关闭本机免鉴权后回环地址返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
    r = await solve_request("127.0.0.1", headers={"X-API-Key": "bypass-test-key"})
    check("关闭本机免鉴权后回环地址携带 Key 成功", r.json()["code"] == 0)
    r = await solve_request("10.20.1.5")
    check("关闭本机免鉴权不影响 IP 白名单", r.json()["code"] == 0)
    main.AUTH_BYPASS_LOCALHOST = True

    # 7. 非法来源 IP 不触发免鉴权
    r = await solve_request("not-an-ip")
    check("非法来源 IP 不会触发免鉴权", r.status_code == 401 and r.json()["code"] == 40101)


def main_entry():
    asyncio.run(run())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main_entry()
