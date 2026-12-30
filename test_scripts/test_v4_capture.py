"""v4 请求级样本捕获回归测试：不加载真实模型、不发网络请求。

覆盖：请求目录/meta、请求上下文内尝试图片与答案/诊断落盘、
solve_v4 成功/失败 outcome、无上下文时的旧调试样本回退。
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
from pathlib import Path

os.environ.setdefault("MOCK_MODE", "1")

import main as m  # noqa: E402
import v4_solvers  # noqa: E402
from errors import SolveFailure  # noqa: E402

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def _only_subdir(root: Path) -> Path:
    dirs = [p for p in root.iterdir() if p.is_dir()]
    assert len(dirs) == 1, f"expected one request dir, got {dirs}"
    return dirs[0]


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)

        old_v4 = m.V4_CAPTURE_DIR
        capture_root = base / "meta"
        m.V4_CAPTURE_DIR = str(capture_root)
        try:
            cap_dir = m._make_v4_capture_dir(
                "abcd1234efgh", "cap/../id", "word|1700000000|nonce|sig"
            )
        finally:
            m.V4_CAPTURE_DIR = old_v4
        check("v4 样本目录创建成功", cap_dir is not None and cap_dir.is_dir(), str(cap_dir))
        check(
            "v4 目录名清理非法字符",
            cap_dir is not None and "/" not in cap_dir.name,
            str(cap_dir),
        )
        meta = json.loads((cap_dir / "meta.json").read_text(encoding="utf-8"))
        check(
            "v4 meta.json 含请求信息",
            meta.get("request_id") == "abcd1234efgh"
            and meta.get("version") == 4
            and meta.get("captcha_id") == "cap/../id"
            and meta.get("risk_type") == "word|1700000000|nonce|sig"
            and meta.get("risk_name") == "word",
            str(meta),
        )

        # 内核 auto_solve 钩子：保存加载到的图片和答案
        from wulu_geetest_bypass import Geetest

        hook_root = base / "hook"
        hook_root.mkdir()
        Kernel = m._geetest_v4_class()
        token = v4_solvers.set_capture_context(hook_root)
        orig_auto = Geetest.__dict__["auto_solve"]
        try:
            Geetest.auto_solve = classmethod(
                lambda cls, data: {"userresponse": "[1,2]", "passtime": 100, "track": "drop"}
            )
            answer = Kernel.auto_solve(
                {
                    "captcha_type": "word",
                    "imgs": b"\xff\xd8\xff\xe0bg",
                    "ques": [b"\x89PNG\r\n\x1a\nq1", b"\xff\xd8\xffq2"],
                }
            )
        finally:
            Geetest.auto_solve = orig_auto
            v4_solvers.reset_capture_context(token)
        attempt = hook_root / "attempt_01"
        check(
            "auto_solve 钩子保存背景图/题图",
            answer.get("userresponse") == "[1,2]"
            and (attempt / "imgs.jpg").read_bytes() == b"\xff\xd8\xff\xe0bg"
            and (attempt / "q01.png").read_bytes() == b"\x89PNG\r\n\x1a\nq1"
            and (attempt / "q02.jpg").read_bytes() == b"\xff\xd8\xffq2",
            str(list(attempt.iterdir())) if attempt.is_dir() else "missing attempt",
        )
        ans_json = json.loads((attempt / "answer.json").read_text(encoding="utf-8"))
        check(
            "auto_solve 答案落盘并去掉大字段 track",
            ans_json.get("userresponse") == "[1,2]" and "track" not in ans_json,
            str(ans_json),
        )

        # solve_v4 成功：目录、attempt、debug、outcome 均写入且上下文恢复
        orig_cls, orig_mock = m._geetest_v4_class, m.MOCK_MODE

        class FakeOkKernel:
            def __init__(self, **kwargs):
                pass

            async def resolve(self, retry=3):
                v4_solvers.save_v4_attempt(
                    {
                        "captcha_type": "word",
                        "imgs": b"\xff\xd8\xff\xe0bg",
                        "ques": [b"\xff\xd8\xffq1"],
                    }
                )
                v4_solvers._save_debug_sample(
                    "word", b"\xff\xd8\xff\xe0bg", info={"stage": "detect"}
                )
                v4_solvers.save_v4_answer({"userresponse": "[2]", "passtime": 50})
                return {
                    "captcha_id": "cid-req",
                    "lot_number": "ln",
                    "captcha_output": "out==",
                    "pass_token": "pt",
                    "gen_time": "1700000000",
                }

        success_root = base / "success"
        m.MOCK_MODE = False
        m.V4_CAPTURE_DIR = str(success_root)
        m._geetest_v4_class = lambda: FakeOkKernel
        try:
            data = await m.solve_v4("cid-req", "word|sig", None, "abcd1234efgh")
        finally:
            m._geetest_v4_class, m.MOCK_MODE, m.V4_CAPTURE_DIR = orig_cls, orig_mock, old_v4
        req = _only_subdir(success_root)
        attempt = req / "attempt_01"
        outcome = json.loads((req / "outcome.json").read_text(encoding="utf-8"))
        check(
            "v4 成功请求保存图片、诊断和 outcome.json",
            data.get("pass_token") == "pt"
            and (attempt / "imgs.jpg").exists()
            and (attempt / "q01.jpg").exists()
            and (attempt / "debug_word_01.json").exists()
            and outcome.get("ok") is True
            and outcome.get("result", {}).get("captcha_output") == "out==",
            str(outcome),
        )
        check(
            "v4 请求完成后清理捕获上下文",
            v4_solvers._V4_CAPTURE_CTX.get() is None,
        )

        class FakeFailKernel:
            def __init__(self, **kwargs):
                pass

            async def resolve(self, retry=3):
                v4_solvers.save_v4_attempt(
                    {"captcha_type": "phrase", "imgs": b"\xff\xd8\xff\xe0bg"}
                )
                raise RuntimeError("verify failed")

        failure_root = base / "failure"
        m.MOCK_MODE = False
        m.V4_CAPTURE_DIR = str(failure_root)
        m._geetest_v4_class = lambda: FakeFailKernel
        raised = None
        try:
            await m.solve_v4("cid-req", "phrase", None, "fail1234efgh")
        except SolveFailure as exc:
            raised = exc
        finally:
            m._geetest_v4_class, m.MOCK_MODE, m.V4_CAPTURE_DIR = orig_cls, orig_mock, old_v4
        fail_req = _only_subdir(failure_root)
        fail_out = json.loads((fail_req / "outcome.json").read_text(encoding="utf-8"))
        check(
            "v4 失败请求同样保存图片和失败 outcome.json",
            raised is not None
            and raised.stage == "verify"
            and (fail_req / "attempt_01" / "imgs.jpg").exists()
            and fail_out.get("ok") is False
            and fail_out.get("error_stage") == "verify"
            and "verify failed" in fail_out.get("error", ""),
            str(fail_out),
        )

        unsupported_root = base / "unsupported"
        m.MOCK_MODE = False
        m.V4_CAPTURE_DIR = str(unsupported_root)
        try:
            try:
                await m.solve_v4("cid-req", "space", None, "unsup1234")
            except SolveFailure:
                pass
        finally:
            m.MOCK_MODE = orig_mock
            m.V4_CAPTURE_DIR = old_v4
        check(
            "不支持题型在创建样本目录前拒绝",
            not unsupported_root.exists(),
            str(unsupported_root),
        )

        # 无请求上下文时仍兼容旧的独立调试样本保存
        legacy_root = base / "legacy"
        old_env = os.environ.get("V4_CAPTURE_DIR")
        os.environ["V4_CAPTURE_DIR"] = str(legacy_root)
        try:
            saved = v4_solvers._save_debug_sample(
                "phrase", b"\xff\xd8\xff\xe0bg", info={"stage": "legacy"}
            )
        finally:
            if old_env is None:
                os.environ.pop("V4_CAPTURE_DIR", None)
            else:
                os.environ["V4_CAPTURE_DIR"] = old_env
        check(
            "无捕获上下文时保留旧调试样本回退",
            saved is not None and saved.parent == legacy_root and (saved / "phrase_bg.jpg").exists(),
            str(saved),
        )

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


asyncio.run(run())
