"""v4 内核兼容层回归测试：验证查询参数、资源 bytes 归一化与错误分类。

- risk_type 有值（含签名串）原样发送；缺省时不发送（不能变成 'ai'）
- 0.6.x 上游在 load 中原样发送 user_info；缺省时不发送
- 0.6.x 上游将 wreq 0.13+ 的 memoryview 资源响应转换为 bytes
- pencil/space 前置返回 unsupported；canvas 交由上游 0.6.1+ 处理；nine/icon 上游错误有明确语义

不发起网络请求：替换基类 _get_jsonp 与 client 以模拟内核响应。需要安装 wulu-geetest-bypass。
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio
import json
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("MOCK_MODE", "1")  # 仅避免意外加载真实求解，不影响兼容层类

import main as m  # noqa: E402
from errors import SolveFailure  # noqa: E402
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


class FakeResourceResponse:
    def __init__(self, data):
        self._data = data

    async def bytes(self):
        return self._data


class FakeResourceClient:
    def __init__(self, data):
        self._data = data

    async def get(self, url):
        return FakeResourceResponse(self._data)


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

    # 兼容层记录上游 /load 返回的真实 captcha_type，供缺省 risk_type 的 outcome 使用
    load_calls = {"n": 0}

    async def fake_type_jsonp(self, path, query, what):
        captured[path] = dict(query)
        load_calls["n"] += 1
        if load_calls["n"] == 2:
            raise RuntimeError("load retry failed")
        return {"data": {"captcha_type": " svg_icon "}}

    Geetest._get_jsonp = fake_type_jsonp
    try:
        listener_types = []
        k3 = Kernel(captcha_id="cid-auto")
        k3._v4_type_listener = listener_types.append
        await k3.load()
        check("load 记录上游实际 captcha_type", k3.last_captcha_type == "svg_icon",
              repr(k3.last_captcha_type))
        check("load 同步通知自动判型监听器", listener_types == ["svg_icon"],
              repr(listener_types))
        reload_failed = False
        try:
            await k3.load()
        except RuntimeError:
            reload_failed = True
        check("重试 load 失败后清空 last_captcha_type",
              reload_failed and k3.last_captcha_type is None,
              f"failed={reload_failed} type={k3.last_captcha_type!r}")
    finally:
        Geetest._get_jsonp = fake_get_jsonp

    # 0.6.x 上游将 wreq 0.13+ 的 memoryview 响应归一化为 bytes
    k2.static_url = "https://static.example.test"
    k2.client = FakeResourceClient(memoryview(b"resource-bytes"))
    raw = await k2._load_resource("/captcha.svg")
    check("上游 memoryview 资源响应归一化为 bytes",
          isinstance(raw, bytes) and raw == b"resource-bytes", repr(raw))
    k2.client = FakeResourceClient(b"plain-bytes")
    raw2 = await k2._load_resource("/captcha.svg")
    check("bytes 资源响应保持可用",
          isinstance(raw2, bytes) and raw2 == b"plain-bytes", repr(raw2))

    # 0.6.0 起 resolve() 以 pointer_type 关键字调用 auto_solve，兼容层必须透传
    seen_auto = {}
    orig_auto = Geetest.auto_solve

    def fake_upstream_auto(cls, data, *, pointer_type=None):
        seen_auto["pointer_type"] = pointer_type
        seen_auto["data"] = data
        return {"userresponse": "", "passtime": 0}

    Geetest.auto_solve = classmethod(fake_upstream_auto)
    try:
        auto_ans = Kernel.auto_solve({"captcha_type": "ai"}, pointer_type="touch")
    finally:
        Geetest.auto_solve = orig_auto
    check("v4 兼容层 auto_solve 接收并透传 pointer_type",
          seen_auto.get("pointer_type") == "touch" and auto_ans.get("userresponse") == "",
          f"seen={seen_auto!r} ans={auto_ans!r}")

    # solve_v4 字段提取：内核 resolve() 当前返回 dict，同时兼容带属性的数据对象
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

    def raising_kernel(message: str):
        class FakeErrorKernel:
            def __init__(self, **kwargs):
                pass

            async def resolve(self, retry=3):
                raise RuntimeError(message)

        return FakeErrorKernel

    m.MOCK_MODE = False
    try:
        m._geetest_v4_class = lambda: FakeDictKernel
        d = await m.solve_v4("cid-req", None, None)
        check("resolve 返回 dict 时字段正确提取",
              d["captcha_id"] == "cid-d" and d["lot_number"] == "ln" and d["captcha_output"] == "out=="
              and d["pass_token"] == "pt" and d["gen_time"] == "1700000000", str(d))

        # 同步 CPU 求解必须在线程中执行，不能阻塞主事件循环
        blocking_started = threading.Event()
        blocking_release = threading.Event()

        class BlockingResolveKernel:
            def __init__(self, **kwargs):
                self.last_captcha_type = "canvas"

            async def resolve(self, retry=3):
                blocking_started.set()
                if not blocking_release.wait(2.0):
                    raise RuntimeError("blocking release timeout")
                return {"captcha_id": "cid-block", "lot_number": "ln",
                        "captcha_output": "out==", "pass_token": "pt",
                        "gen_time": "1700000000"}

        m._geetest_v4_class = lambda: BlockingResolveKernel
        blocking_task = asyncio.create_task(m.solve_v4("cid-block", None, None))
        await asyncio.to_thread(blocking_started.wait, 1.0)
        t0 = time.monotonic()
        await asyncio.sleep(0.05)
        elapsed = time.monotonic() - t0
        still_running = not blocking_task.done()
        blocking_release.set()
        d_block = await asyncio.wait_for(blocking_task, timeout=2.0)
        check("v4 同步阻塞求解在线程执行，主事件循环保持响应",
              still_running and elapsed < 0.8 and d_block.get("captcha_id") == "cid-block",
              f"running={still_running} elapsed={elapsed:.3f} data={d_block}")

        # 缺省 risk_type 时 outcome 记录上游实际判型；显式 risk_type 仍以基础题型名为准
        class FakeAutoKernel:
            def __init__(self, **kwargs):
                self.last_captcha_type = "svg_icon"

            async def resolve(self, retry=3):
                return {"captcha_id": "cid-auto", "lot_number": "ln", "captcha_output": "out==",
                        "pass_token": "pt", "gen_time": "1700000000"}

        class FakeAutoFailKernel:
            def __init__(self, **kwargs):
                self.last_captcha_type = "svg_icon"

            async def resolve(self, retry=3):
                raise RuntimeError("verify failed")

        class FakeNoTypeKernel:
            def __init__(self, **kwargs):
                pass

            async def resolve(self, retry=3):
                return {"captcha_id": "cid-notype", "lot_number": "ln", "captcha_output": "out==",
                        "pass_token": "pt", "gen_time": "1700000000"}

        def outcome_in(case_dir):
            dirs = list(case_dir.iterdir())
            if len(dirs) != 1:
                return {"_dirs": [p.name for p in dirs]}
            return json.loads((dirs[0] / "outcome.json").read_text(encoding="utf-8"))

        orig_capture_dir = m.V4_CAPTURE_DIR
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)

            def use_dir(name):
                case_dir = base / name
                case_dir.mkdir()
                m.V4_CAPTURE_DIR = str(case_dir)
                return case_dir

            try:
                case_std = use_dir("autostd")
                m._geetest_v4_class = lambda: FakeAutoKernel
                meta_std = {}
                await m.solve_v4("cid-auto", None, None, meta_out=meta_std)
                out = outcome_in(case_std)
                check("缺省 risk_type outcome 记录实际 captcha_type",
                      out.get("captcha_type") == "svg_icon" and out.get("ok") is True, str(out))
                check("缺省 risk_type 成功结果写入 meta_out 实际判型",
                      meta_std.get("captcha_type") == "svg_icon"
                      and meta_std.get("solver") == "wulu", str(meta_std))

                case_sig = use_dir("autosig")
                meta_sig = {}
                await m.solve_v4(
                    "cid-auto", "canvas|1700000000|nonce|sig", None, meta_out=meta_sig
                )
                out2 = outcome_in(case_sig)
                check("显式 risk_type outcome 记录基础题型名",
                      out2.get("captcha_type") == "canvas", str(out2))
                check("显式 risk_type 成功结果写入 meta_out 基础题型名",
                      meta_sig.get("captcha_type") == "canvas", str(meta_sig))

                case_fail = use_dir("autofail")
                m._geetest_v4_class = lambda: FakeAutoFailKernel
                meta_fail = {}
                failure_ok = False
                try:
                    await m.solve_v4("cid-auto", None, None, meta_out=meta_fail)
                except SolveFailure as exc:
                    failure_ok = exc.captcha_type == "v4"
                out3 = outcome_in(case_fail)
                check("缺省 risk_type 失败 outcome 也记录实际 captcha_type",
                      out3.get("captcha_type") == "svg_icon" and out3.get("ok") is False and failure_ok,
                      str(out3))
                check("缺省 risk_type 失败写入 meta_out 实际判型且 API 保持 v4",
                      meta_fail.get("captcha_type") == "svg_icon"
                      and meta_fail.get("solver") == "wulu"
                      and meta_fail.get("error_stage") == out3.get("error_stage")
                      and meta_fail.get("challenge_expired") == out3.get("challenge_expired"),
                      f"meta={meta_fail!r} outcome={out3!r}")

                case_miss = use_dir("automiss")
                m._geetest_v4_class = lambda: FakeNoTypeKernel
                meta_miss = {}
                await m.solve_v4("cid-notype", None, None, meta_out=meta_miss)
                out4 = outcome_in(case_miss)
                check("上游未提供 captcha_type 时 outcome 回退 v4",
                      out4.get("captcha_type") == "v4", str(out4))
                check("上游未提供 captcha_type 时 meta_out 回退 v4",
                      meta_miss.get("captcha_type") == "v4", str(meta_miss))

                class CaptureContextKernel:
                    def __init__(self, **kwargs):
                        self.last_captcha_type = "canvas"

                    async def resolve(self, retry=3):
                        from v4_solvers import save_v4_attempt
                        save_v4_attempt({"captcha_type": "canvas", "imgs": b"capture-context"})
                        return {"captcha_id": "cid-cap", "lot_number": "ln",
                                "captcha_output": "out==", "pass_token": "pt",
                                "gen_time": "1700000000"}

                case_ctx = use_dir("ctx")
                m._geetest_v4_class = lambda: CaptureContextKernel
                await m.solve_v4("cid-cap", None, None)
                case_dirs = [p for p in case_ctx.iterdir() if p.is_dir()]
                attempt_dir = case_dirs[0] / "attempt_01" if len(case_dirs) == 1 else case_ctx / "missing"
                attempt_meta = attempt_dir / "meta.json"
                attempt_img = attempt_dir / "imgs.bin"
                check("v4 线程执行保留样本捕获上下文",
                      len(case_dirs) == 1
                      and attempt_meta.is_file()
                      and attempt_img.is_file()
                      and attempt_img.read_bytes() == b"capture-context",
                      f"dirs={[p.name for p in case_ctx.iterdir()]} "
                      f"meta={attempt_meta.exists()} img={attempt_img.exists()}")
            finally:
                m.V4_CAPTURE_DIR = orig_capture_dir

        cancel_started = threading.Event()

        class SlowCancelKernel:
            def __init__(self, **kwargs):
                self.last_captcha_type = "svg_icon"

            async def resolve(self, retry=3):
                cancel_started.set()
                await asyncio.sleep(10)

        m._geetest_v4_class = lambda: SlowCancelKernel
        meta_cancel = {}
        cancel_task = asyncio.create_task(
            m.solve_v4("cid-cancel", None, None, meta_out=meta_cancel)
        )
        await asyncio.to_thread(cancel_started.wait, 1.0)
        cancel_task.cancel()
        cancelled = False
        try:
            await cancel_task
        except asyncio.CancelledError:
            cancelled = True
        check("solve_v4 取消时写入 meta_out 实际判型与 timeout 阶段",
              cancelled
              and meta_cancel.get("captcha_type") == "svg_icon"
              and meta_cancel.get("solver") == "wulu"
              and meta_cancel.get("error_stage") == "timeout"
              and meta_cancel.get("challenge_expired") is False,
              f"cancelled={cancelled} meta={meta_cancel!r}")

        m._geetest_v4_class = lambda: FakeDictKernel
        for rt in ("slide", "canvas"):
            d_supported = await m.solve_v4("cid-req", rt, None)
            check(f"可支持 risk_type {rt} 不被前置拦截",
                  d_supported["lot_number"] == "ln", str(d_supported))
        m._geetest_v4_class = lambda: FakeObjKernel
        d2 = await m.solve_v4("cid-req", None, None)
        check("resolve 返回对象时字段正确提取且 captcha_id 回退请求值",
              d2["captcha_id"] == "cid-req" and d2["gen_time"] == 1700000000, str(d2))

        # 不支持题型在请求/模型加载前拒绝，统一 unsupported/none
        for rt in ("pencil", "space", "pencil|1700000000|nonce|sig", "SPACE"):
            meta_unsupported = {}
            try:
                await m.solve_v4("cid-u", rt, None, meta_out=meta_unsupported)
                ok = False
                detail = "未抛异常"
            except SolveFailure as exc:
                ok = (
                    exc.stage == "unsupported"
                    and exc.captcha_type == "v4"
                    and exc.challenge_expired is False
                    and exc.solver == "none"
                    and "unsupported risk_type:" in str(exc)
                )
                detail = f"{exc!r} stage={exc.stage} solver={exc.solver}"
            check(f"v4 不支持题型 {rt} 前置拒绝为 unsupported", ok, detail)
            want_type = rt.split("|", 1)[0].strip().lower()
            check(f"v4 不支持题型 {rt} 写入 meta_out 实际题型",
                  meta_unsupported.get("captcha_type") == want_type
                  and meta_unsupported.get("solver") == "none"
                  and meta_unsupported.get("error_stage") == "unsupported"
                  and meta_unsupported.get("challenge_expired") is False,
                  str(meta_unsupported))

        # nine 模型 401 转为明确不可用信息
        m._geetest_v4_class = lambda: raising_kernel(
            "401 Client Error: Unauthorized for url: https://huggingface.co/wulu007/gt2/resolve/main/261019/nine.onnx"
        )
        try:
            await m.solve_v4("cid-n", "nine", None)
            ok = False
            detail = "未抛异常"
        except SolveFailure as exc:
            ok = (
                str(exc).startswith("v4 nine model unavailable:")
                and exc.stage == "load"
                and exc.solver == "wulu"
                and exc.captcha_type == "v4"
            )
            detail = f"{exc!r} stage={exc.stage} solver={exc.solver}"
        check("nine 模型 401 分类为 v4 nine model unavailable", ok, detail)

        # 404 / 超时等模型下载失败同样归为 load 阶段，不再落到 unknown
        for label, exc_factory in (
            (
                "404",
                lambda: RuntimeError(
                    "404 Client Error: Not Found for url: "
                    "https://hf-mirror.com/wulu007/gt2/resolve/main/261019/nine.onnx"
                ),
            ),
            (
                "timeout",
                lambda: TimeoutError(
                    "timed out downloading https://huggingface.co/wulu007/gt2/resolve/main/261019/nine.onnx"
                ),
            ),
        ):
            def raising_factory(_factory=exc_factory):
                class FakeModelErrorKernel:
                    def __init__(self, **kwargs):
                        pass

                    async def resolve(self, retry=3):
                        raise _factory()

                return FakeModelErrorKernel

            m._geetest_v4_class = raising_factory
            try:
                await m.solve_v4("cid-n", "nine", None)
                ok = False
                detail = "未抛异常"
            except SolveFailure as exc:
                ok = (
                    str(exc).startswith("v4 nine model unavailable:")
                    and exc.stage == "load"
                    and exc.solver == "wulu"
                    and exc.captcha_type == "v4"
                )
                detail = f"{exc!r} stage={exc.stage} solver={exc.solver}"
            check(f"nine 模型 {label} 分类为 v4 nine model unavailable", ok, detail)

        # 非模型加载问题的 nine 失败仍保持 verify
        m._geetest_v4_class = lambda: raising_kernel(
            "verify fail (fail_count=1) after 3 attempt(s)"
        )
        try:
            await m.solve_v4("cid-n", "nine", None)
            ok = False
            detail = "未抛异常"
        except SolveFailure as exc:
            ok = exc.stage == "verify" and exc.solver == "wulu"
            detail = f"{exc!r} stage={exc.stage} solver={exc.solver}"
        check("nine 验证失败保持 verify 阶段", ok, detail)

        # icon 未知方向资源 MD5 转为明确上游资源缺失
        m._geetest_v4_class = lambda: raising_kernel(
            "icon: question MD5 'c9adbdd89951d65129af961ec28f5444' is not a known direction asset"
        )
        try:
            await m.solve_v4("cid-i", "icon|1700000000|nonce|sig", None)
            ok = False
            detail = "未抛异常"
        except SolveFailure as exc:
            ok = (
                str(exc).startswith("v4 icon unavailable:")
                and "c9adbdd89951d65129af961ec28f5444" in str(exc)
                and exc.stage == "recognize"
                and exc.solver == "wulu"
                and exc.captcha_type == "v4"
            )
            detail = f"{exc!r} stage={exc.stage} solver={exc.solver}"
        check("icon 未知方向资源 MD5 分类为上游资源缺失", ok, detail)

        for label, exc_obj, want_stage in (
            ("failed to load 归为 load", RuntimeError("failed to load model"), "load"),
            ("verify failed 归为 verify", RuntimeError("verify failed"), "verify"),
            ("超时异常归为 timeout", TimeoutError("slow"), "timeout"),
            ("未知异常归为 unknown", RuntimeError("something odd"), "unknown"),
        ):
            got_stage, _expired = m._classify_v4_error(exc_obj)
            check(f"v4 错误分类：{label}", got_stage == want_stage, f"{got_stage} != {want_stage}")

        m.MOCK_MODE = True
        meta_mock_sig = {}
        mock_sig = await m.solve_v4(
            "cid-mock", "canvas|1700000000|nonce|sig", None, meta_out=meta_mock_sig
        )
        check("mock 模式显式 risk_type 成功写入实际题型与 mock 求解器",
              bool(mock_sig.get("lot_number"))
              and meta_mock_sig.get("captcha_type") == "canvas"
              and meta_mock_sig.get("solver") == "mock"
              and meta_mock_sig.get("error_stage") is None
              and meta_mock_sig.get("challenge_expired") is False,
              f"meta={meta_mock_sig!r} data={mock_sig!r}")
        meta_mock_auto = {}
        await m.solve_v4("cid-mock", None, None, meta_out=meta_mock_auto)
        check("mock 模式缺省 risk_type 成功写入 v4 与 mock 求解器",
              meta_mock_auto.get("captcha_type") == "v4"
              and meta_mock_auto.get("solver") == "mock"
              and meta_mock_auto.get("error_stage") is None,
              str(meta_mock_auto))
        meta_mock_fail = {}
        mock_fail_ok = False
        try:
            await m.solve_v4("fail", "canvas", None, meta_out=meta_mock_fail)
        except SolveFailure as exc:
            mock_fail_ok = (
                exc.stage == "recognize"
                and exc.captcha_type == "v4"
                and exc.solver == "mock"
            )
        check("mock 模式失败写入 meta_out 实际题型且 SolveFailure 保持兼容",
              mock_fail_ok
              and meta_mock_fail.get("captcha_type") == "canvas"
              and meta_mock_fail.get("solver") == "mock"
              and meta_mock_fail.get("error_stage") == "recognize",
              f"ok={mock_fail_ok} meta={meta_mock_fail!r}")
    finally:
        m._geetest_v4_class, m.MOCK_MODE = orig_cls, orig_mock

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


asyncio.run(run())