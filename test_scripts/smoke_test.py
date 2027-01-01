"""冒烟测试：MOCK_MODE 下验证协议行为，不发起任何外部请求。

用法：
    pip install -r requirements-test.txt
    python test_scripts/smoke_test.py
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio
import os
import sys

os.environ.update(
    MOCK_MODE="1",
    API_KEY="test-key",
    MAX_CONCURRENCY="1",
    QUEUE_TIMEOUT="0.05",
    SOLVE_TIMEOUT="1",
    MOCK_DELAY="0.3",
    RATE_LIMIT_RPM="3",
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


async def main():
    H = {"X-API-Key": "test-key"}

    # 1. 鉴权
    async with client_for("10.0.0.1") as c:
        r = await c.get("/solve", params={"gt": "g", "challenge": "c"})
        j = r.json()
        check("无 Key 返回 40101/401", r.status_code == 401 and j["code"] == 40101 and j["data"] is None, str(j))
        r = await c.get("/solve", params={"gt": "g", "challenge": "c"}, headers={"X-API-Key": "wrong"})
        check("错误 Key 返回 40101", r.json()["code"] == 40101)

    # 2. 缺省 version 按 3 处理 + v3 成功信封
    async with client_for("10.0.0.2") as c:
        r = await c.get("/solve", params={"gt": "g", "challenge": "chal-123"}, headers=H)
        j = r.json()
        check("缺省 version 走 v3 且 code=0", r.status_code == 200 and j["code"] == 0, str(j))
        check("v3 data.validate 非空", bool(j["data"].get("validate")))
        check("v3 data.challenge 回传", j["data"].get("challenge") == "chal-123")
        check("信封含 request_id", bool(j.get("request_id")))

    # 3. v4 成功信封（risk_type 带签名串 + user_info 透传）
    async with client_for("10.0.0.3") as c:
        r = await c.get("/solve", params={
            "version": "4", "captcha_id": "cid-1",
            "risk_type": "icon|1700000000|nonce|hmacsig",
            "user_info": '{"session_id":"abc"}',
        }, headers=H)
        j = r.json()
        need = {"captcha_id", "lot_number", "captcha_output", "pass_token", "gen_time"}
        check("v4 code=0 且五字段齐全", j["code"] == 0 and need <= set(j["data"]), str(j))
        check("captcha_output 未做 URL 编码", "%3D" not in j["data"]["captcha_output"])

    # 4. 参数校验 / 版本校验
    async with client_for("10.0.0.4") as c:
        r = await c.get("/solve", params={"version": "3", "gt": "g"}, headers=H)
        check("v3 缺 challenge 返回 40001", r.json()["code"] == 40001)
        r = await c.get("/solve", params={"version": "4"}, headers=H)
        check("v4 缺 captcha_id 返回 40001", r.json()["code"] == 40001)
        r = await c.get("/solve", params={"version": "5"}, headers=H)
        check("不支持的版本返回 40002", r.json()["code"] == 40002)

    # 5. 识别失败：普通非 0 码，data=null，不带 Retry-After
    async with client_for("10.0.0.5") as c:
        r = await c.get("/solve", params={"gt": "fail", "challenge": "c"}, headers=H)
        j = r.json()
        check("识别失败返回 50001 且 data=null", j["code"] == 50001 and j["data"] is None)
        check("识别失败不带 Retry-After", "retry-after" not in r.headers)

    # 6. 识别超时
    async with client_for("10.0.0.6") as c:
        r = await c.get("/solve", params={"gt": "slow", "challenge": "c"}, headers=H)
        check("超时返回 50001", r.json()["code"] == 50001 and "timeout" in r.json()["message"])

    # 7. 限流 42901 + Retry-After
    async with client_for("10.0.0.7") as c:
        codes = []
        last = None
        for _ in range(4):
            last = await c.get("/solve", params={"gt": "g", "challenge": "c"}, headers=H)
            codes.append(last.json()["code"])
        check("超过 RPM 返回 42901", codes[:3] == [0, 0, 0] and codes[3] == 42901, str(codes))
        check("42901 带 Retry-After", "retry-after" in last.headers)

    # 8. 并发排队超时 50302 + Retry-After
    async with client_for("10.0.0.8") as c:
        r1, r2 = await asyncio.gather(
            c.get("/solve", params={"gt": "g", "challenge": "c"}, headers=H),
            c.get("/solve", params={"gt": "g", "challenge": "c"}, headers=H),
        )
        js = sorted([r1.json(), r2.json()], key=lambda j: j["code"])
        busy = r1 if r1.json()["code"] == 50302 else r2
        check("并发受限返回 50302", js[0]["code"] == 0 and js[1]["code"] == 50302, str(js))
        check("50302 带 Retry-After", "retry-after" in busy.headers)

    # 9. 根路径为导航页，打码接口固定为 /solve
    async with client_for("10.0.0.9") as c:
        r = await c.get("/")
        check(
            "根路径返回导航页 HTML",
            r.status_code == 200
            and "text/html" in r.headers.get("content-type", "")
            and "captcha-gateway" in r.text
            and "/solve" in r.text,
            f"{r.status_code} {r.headers.get('content-type')}",
        )
        r = await c.get("/", params={"gt": "g", "challenge": "c"}, headers=H)
        check(
            "根路径不返回打码 JSON",
            r.status_code == 200
            and "text/html" in r.headers.get("content-type", "")
            and not r.text.lstrip().startswith("{"),
        )
        r = await c.get("/custom/solve", params={"gt": "g", "challenge": "c"}, headers=H)
        check(
            "旧任意路径返回 404 信封",
            r.status_code == 404 and r.json().get("code") == 40400,
            str(r.text[:200]),
        )
        r = await c.get("/solve", params={"gt": "g", "challenge": "c"}, headers=H)
        check("/solve 正常受理", r.json()["code"] == 0)
        r = await c.get("/solve/", params={"gt": "g", "challenge": "c"}, headers=H)
        check("/solve/ 兼容受理", r.json()["code"] == 0)

    # 10. 查询参数原样透传到 v4 识别函数（签名 risk_type / JSON user_info），缺省为空
    import main as m
    orig_v4 = m.solve_v4
    captured = {}

    async def fake_v4(captcha_id, risk_type, user_info, rid="", meta_out=None):
        captured.update(captcha_id=captcha_id, risk_type=risk_type, user_info=user_info)
        return {"captcha_id": captcha_id, "lot_number": "l", "captcha_output": "o",
                "pass_token": "p", "gen_time": "1"}

    m.solve_v4 = fake_v4
    try:
        async with client_for("10.0.0.10") as c:
            signed = "icon|1700000000|nonce|hmacsig"
            info = '{"session_id":"abc"}'
            await c.get("/solve", params={"version": "4", "captcha_id": "cid", "risk_type": signed,
                                     "user_info": info}, headers=H)
            check("risk_type 签名串原样透传",
                  captured.get("risk_type") == signed, repr(captured.get("risk_type")))
            check("user_info JSON 原样透传",
                  captured.get("user_info") == info, repr(captured.get("user_info")))
            captured.clear()
            await c.get("/solve", params={"version": "4", "captcha_id": "cid"}, headers=H)
            check("缺省 risk_type/user_info 传 None",
                  captured.get("risk_type") is None and captured.get("user_info") is None, str(captured))
    finally:
        m.solve_v4 = orig_v4

    # 11. 非 GET 方法也返回 JSON 信封
    async with client_for("10.0.0.11") as c:
        r = await c.post("/solve", headers=H)
        j = r.json()
        check("405 返回 JSON 信封 code=40500", r.status_code == 405 and j.get("code") == 40500, str(j))

    # 12. 参数缺失的请求不消耗限流额度、也不返回可重试码
    async with client_for("10.0.0.7") as c:
        r = await c.get("/solve", params={"version": "3", "gt": "g"}, headers=H)
        check("限流耗尽后缺参请求仍返回 40001 而非 42901", r.json()["code"] == 40001, str(r.json()))

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


asyncio.run(main())
