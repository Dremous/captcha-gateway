"""v4 内核兼容层回归测试：验证 load/verify 查询参数符合规范。

- risk_type 有值（含签名串）原样发送；缺省时不发送（不能变成 'ai'）
- user_info 仅在 load 中原样发送；缺省时不发送

不发起网络请求：替换基类 _get_jsonp 以记录查询参数。需要安装 wulu-geetest-bypass。
"""

import asyncio
import os
import sys

os.environ.setdefault("MOCK_MODE", "1")  # 仅避免意外加载真实求解，不影响兼容层类

import main as m  # noqa: E402
from wulu_geetest_bypass import Geetest  # noqa: E402

PASS, FAIL = 0, 0
captured: dict[str, dict] = {}


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


async def fake_get_jsonp(self, path, query, what):
    captured[path] = dict(query)
    return {"data": {}}


async def run():
    Geetest._get_jsonp = fake_get_jsonp
    Kernel = m._geetest_v4_class()

    signed = "icon|1700000000|nonce|hmacsig"
    info = '{"session_id":"abc"}'
    k = Kernel(captcha_id="cid-1", risk_type=signed, user_info=info)
    await k.load()
    check("load 携带签名 risk_type 原样", captured["/load"].get("risk_type") == signed,
          repr(captured["/load"].get("risk_type")))
    check("load 携带 user_info 原样", captured["/load"].get("user_info") == info,
          repr(captured["/load"].get("user_info")))

    # verify 查询由原库构造：带 risk_type 时保留，不应带 user_info
    await k._get_jsonp("/verify", {"captcha_id": "cid-1", "risk_type": k.risk_type}, "verify")
    check("verify 保留 risk_type", captured["/verify"].get("risk_type") == signed)
    check("verify 不带 user_info", "user_info" not in captured["/verify"])

    captured.clear()
    k2 = Kernel(captcha_id="cid-1")
    await k2.load()
    check("缺省 risk_type 不发送", "risk_type" not in captured["/load"], repr(captured["/load"]))
    check("缺省 user_info 不发送", "user_info" not in captured["/load"])
    await k2._get_jsonp("/verify", {"captcha_id": "cid-1", "risk_type": k2.risk_type}, "verify")
    check("缺省 risk_type 在 verify 也不发送", "risk_type" not in captured["/verify"],
          repr(captured["/verify"]))

    # solve_v4 字段提取：内核 resolve() 0.5.x 实际返回 dict（文档写的是数据对象）
    orig_cls, orig_mock = m._geetest_v4_class, m.MOCK_MODE

    class FakeDictKernel:
        def __init__(self, **kwargs):
            pass

        async def resolve(self, retry=3):
            return {"captcha_id": "cid-d", "lot_number": "ln", "captcha_output": "out==",
                    "pass_token": "pt", "gen_time": "1700000000"}

    class FakeObjKernel:
        def __init__(self, **kwargs):
            pass

        async def resolve(self, retry=3):
            return type("Sec", (), {"lot_number": "ln", "captcha_output": "out==",
                                    "pass_token": "pt", "gen_time": 1700000000})()

    m.MOCK_MODE = False
    try:
        m._geetest_v4_class = lambda: FakeDictKernel
        d = await m.solve_v4("cid-req", None, None)
        check("resolve 返回 dict 时字段正确提取",
              d["captcha_id"] == "cid-d" and d["lot_number"] == "ln" and d["captcha_output"] == "out=="
              and d["pass_token"] == "pt" and d["gen_time"] == "1700000000", str(d))
        m._geetest_v4_class = lambda: FakeObjKernel
        d2 = await m.solve_v4("cid-req", None, None)
        check("resolve 返回对象时字段正确提取且 captcha_id 回退请求值",
              d2["captcha_id"] == "cid-req" and d2["gen_time"] == 1700000000, str(d2))
    finally:
        m._geetest_v4_class, m.MOCK_MODE = orig_cls, orig_mock

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


asyncio.run(run())