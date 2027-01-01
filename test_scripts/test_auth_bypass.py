"""本机 / IP 子网白名单免鉴权回归测试（设置通过管理 API 读写，MOCK_MODE）。

用法：python test_scripts/test_auth_bypass.py
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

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
)

import httpx  # noqa: E402
import access  # noqa: E402
import landing  # noqa: E402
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


async def solve_request(ip: str, headers: dict | None = None):
    async with client_for(ip) as caller:
        return await caller.get("/solve", params={"gt": "g", "challenge": "c"}, headers=headers)


async def run():
    # 1. CIDR 规范化与非法项拒绝
    try:
        access.normalize_cidrs("bad-cidr, 10.0.0.0/33")
        invalid_ok = False
    except ValueError as exc:
        invalid_ok = "无效" in str(exc)
    check("CIDR 工具拒绝非法项", invalid_ok)
    check(
        "CIDR 工具支持单个 IP、去重并规范化为网络",
        access.normalize_cidrs("192.168.50.7, 10.20.0.0/16, fd00:1234::/32, 10.20.0.0/16")
        == ["192.168.50.7/32", "10.20.0.0/16", "fd00:1234::/32"],
    )

    # 2. 未登录不能读写系统设置
    async with client_for("10.9.0.1") as guest:
        r = await guest.get("/api/admin/settings")
        check("未登录读取系统设置返回 401", r.status_code == 401)
        r = await guest.put("/api/admin/settings", json={"localhost_bypass": False})
        check("未登录修改系统设置返回 401", r.status_code == 401)

    # 3. 管理员登录并检查默认设置
    async with client_for("127.0.0.1") as admin:
        r = await admin.get("/api/admin/me")
        check("本机未登录访问管理后台仍返回 401", r.status_code == 401)
        r = await admin.post("/api/admin/login", json={"password": "admin-test-pass"})
        check("本机正确管理密码登录成功", r.status_code == 200 and r.json().get("ok") is True)

        r = await admin.get("/api/admin/settings")
        j = r.json()
        check(
            "默认设置：本机免鉴权关闭、白名单为空",
            r.status_code == 200
            and j.get("settings") == {"localhost_bypass": False, "ip_bypass_cidrs": [], "public_base_url": ""},
            str(j),
        )

        r = await admin.put("/api/admin/settings", json={})
        check("空设置更新返回 400", r.status_code == 400)
        r = await admin.put("/api/admin/settings", json={"localhost_bypass": "yes"})
        check("localhost_bypass 非布尔值返回 400", r.status_code == 400)
        r = await admin.put(
            "/api/admin/settings",
            json={"localhost_bypass": False, "ip_bypass_cidrs": ["bad-cidr", "10.0.0.0/33"]},
        )
        check("非法 CIDR 返回 400", r.status_code == 400 and r.json().get("ok") is False)
        r = await admin.get("/api/admin/settings")
        check(
            "非法提交不会部分保存",
            r.json().get("settings") == {"localhost_bypass": False, "ip_bypass_cidrs": [], "public_base_url": ""},
        )

        # 4. 默认关闭本机免鉴权，显式开启后回环地址才免鉴权
        r = await solve_request("127.0.0.1")
        check("默认关闭时 IPv4 回环地址返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
        r = await solve_request("::1")
        check("默认关闭时 IPv6 回环地址返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
        r = await solve_request("127.0.0.1", headers={"X-API-Key": "bypass-test-key"})
        check("默认关闭时回环地址携带有效 Key 成功", r.json()["code"] == 0)

        r = await admin.put("/api/admin/settings", json={"localhost_bypass": True})
        check(
            "管理后台可显式开启本机免鉴权",
            r.status_code == 200
            and r.json().get("settings", {}).get("localhost_bypass") is True,
            r.text,
        )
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

        # 5. 通过管理后台关闭本机免鉴权并设置 CIDR 白名单
        r = await admin.put(
            "/api/admin/settings",
            json={
                "localhost_bypass": False,
                "ip_bypass_cidrs": ["10.20.0.0/16", "fd00:1234::/32", "192.168.50.7"],
            },
        )
        j = r.json()
        check(
            "管理后台保存本机开关与白名单并规范化 CIDR",
            r.status_code == 200
            and j.get("settings", {}).get("localhost_bypass") is False
            and j.get("settings", {}).get("ip_bypass_cidrs")
            == ["10.20.0.0/16", "fd00:1234::/32", "192.168.50.7/32"],
            str(j),
        )
        raw = storage.get_settings(("localhost_bypass", "ip_bypass_cidrs"))
        check(
            "设置写入 SQLite settings 表",
            raw.get("localhost_bypass") == "false"
            and "10.20.0.0/16" in raw.get("ip_bypass_cidrs", ""),
            str(raw),
        )

        # 6. 关闭本机免鉴权后回环地址需要 Key
        r = await solve_request("127.0.0.1")
        check("后台关闭后回环地址返回 40101", r.status_code == 401 and r.json()["code"] == 40101)
        r = await solve_request("::1")
        check("后台关闭后 IPv6 回环地址返回 40101", r.json()["code"] == 40101)
        r = await solve_request("127.0.0.1", headers={"X-API-Key": "bypass-test-key"})
        check("后台关闭后回环地址携带有效 Key 成功", r.json()["code"] == 0)

        # 7. 白名单命中免鉴权
        r = await solve_request("10.20.1.5")
        check("IPv4 子网白名单免 Key 识别成功", r.json()["code"] == 0, str(r.json()))
        r = await solve_request("192.168.50.7")
        check("白名单单个 IP 免 Key 识别成功", r.json()["code"] == 0)
        r = await solve_request("fd00:1234::5")
        check("IPv6 子网白名单免 Key 识别成功", r.json()["code"] == 0)
        r = await solve_request("::ffff:10.20.1.5")
        check("IPv4 映射地址命中 IPv4 白名单", r.json()["code"] == 0)

        # 8. 白名单外仍需鉴权，不能伪造转发头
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

        # 9. 日志记录免鉴权来源
        r = await admin.get("/api/admin/requests", params={"limit": 100})
        logs = r.json().get("items", [])
        check(
            "请求日志记录本机免鉴权来源",
            any(
                item.get("key_name") == "本机免鉴权" and item.get("key_id") is None
                for item in logs
            ),
        )
        check(
            "请求日志记录 IP 白名单免鉴权来源",
            any(
                item.get("key_name") == "IP 白名单免鉴权" and item.get("key_id") is None
                for item in logs
            ),
        )

        # 10. 重新开启本机免鉴权并清空白名单
        r = await admin.put(
            "/api/admin/settings",
            json={"localhost_bypass": True, "ip_bypass_cidrs": ""},
        )
        j = r.json()
        check(
            "管理后台重新开启本机免鉴权并清空白名单",
            r.status_code == 200
            and j.get("settings")
            == {"localhost_bypass": True, "ip_bypass_cidrs": [], "public_base_url": ""},
            str(j),
        )

        # 10.1 对外接口域名设置与公开状态
        r = await admin.put(
            "/api/admin/settings", json={"public_base_url": "captcha.example.com/"}
        )
        j = r.json()
        check(
            "裸域名自动补全 https 并去除末尾斜杠",
            r.status_code == 200
            and j.get("settings", {}).get("public_base_url")
            == "https://captcha.example.com",
            str(j),
        )
        r = await admin.get("/api/public/status")
        j = r.json()
        check(
            "公开状态接口返回配置的接口域名",
            r.status_code == 200
            and j.get("public_base_url") == "https://captcha.example.com"
            and j.get("api_url") == "https://captcha.example.com/solve",
            str(j),
        )
        r = await admin.get("/")
        page = r.text
        check(
            "导航页使用配置的接口域名并保留调用示例占位钩子",
            r.status_code == 200
            and "https://captcha.example.com/solve" in page
            and 'class="example-base" data-configured="1">https://captcha.example.com</span>' in page,
            page[:500],
        )
        r = await admin.put(
            "/api/admin/settings", json={"public_base_url": "https://example.com/path"}
        )
        check("域名不允许包含路径", r.status_code == 400)
        r = await admin.put(
            "/api/admin/settings", json={"public_base_url": "ftp://example.com"}
        )
        check("域名只允许 http/https", r.status_code == 400)
        r = await admin.put(
            "/api/admin/settings",
            json={"public_base_url": 'https://x"><img src=x onerror=alert(1)>'},
        )
        check("域名拒绝 HTML 注入字符", r.status_code == 400)
        r = await admin.put(
            "/api/admin/settings", json={"public_base_url": "https://exa mple.com"}
        )
        check("域名拒绝空白字符", r.status_code == 400)
        r = await admin.put(
            "/api/admin/settings", json={"public_base_url": "https://example.com:99999"}
        )
        check("域名拒绝非法端口", r.status_code == 400)
        check(
            "域名校验支持 IDN 并规范化为 punycode",
            access.normalize_public_base_url("例子.测试")
            == "https://xn--fsqu00a.xn--0zwm56d",
            access.normalize_public_base_url("例子.测试"),
        )
        escaped_page = landing.render_landing(
            False, 'https://x"><img src=x onerror=alert(1)>'
        )
        check(
            "导航页对未经校验的域名仍做 HTML 转义",
            "<img src=x onerror=alert(1)>" not in escaped_page
            and "&lt;img src=x onerror=alert(1)&gt;" in escaped_page,
        )
        r = await admin.get("/api/admin/settings")
        check(
            "非法域名不会覆盖已保存域名",
            r.json().get("settings", {}).get("public_base_url")
            == "https://captcha.example.com",
        )
        r = await admin.put("/api/admin/settings", json={"public_base_url": ""})
        check(
            "可清空接口域名恢复使用当前访问域名",
            r.status_code == 200
            and r.json().get("settings", {}).get("public_base_url") == "",
        )
        r = await admin.get("/")
        page = r.text
        check(
            "未配置域名时导航页保留占位并由前端替换为当前访问域名",
            r.status_code == 200
            and 'class="example-base" data-configured="0">http://服务器地址:8000</span>' in page
            and "querySelectorAll('.example-base')" in page,
            page[:500],
        )

        r = await solve_request("127.0.0.1")
        check("重新开启后回环地址免 Key 识别成功", r.json()["code"] == 0)
        r = await solve_request("10.20.1.5")
        check("清空白名单后原白名单 IP 返回 40101", r.json()["code"] == 40101)
        r = await solve_request("not-an-ip")
        check("非法来源 IP 不会触发免鉴权", r.status_code == 401 and r.json()["code"] == 40101)

        # 模拟进程重启后读取持久化设置
        storage._INITIALIZED = False
        check(
            "设置持久化在 SQLite 中",
            access.get_settings()
            == {"localhost_bypass": True, "ip_bypass_cidrs": [], "public_base_url": ""},
        )


def main_entry():
    asyncio.run(run())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main_entry()
