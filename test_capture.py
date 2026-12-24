"""v3 样本保存回归测试：不加载真实模型、不发网络请求。

覆盖：样本目录/meta、点选图片保存、求解成功/失败记录。
"""

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("MOCK_MODE", "1")

import main as m  # noqa: E402

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


class FakeResult:
    coords = [(12.0, 34.0), (56.0, 78.0)]
    confidences = [0.99, 0.8]
    k = 2
    m = 2
    margin = float("inf")


class FakeSolver:
    def solve(self, image: bytes):
        return FakeResult()


class FailSolver:
    def solve(self, image: bytes):
        raise RuntimeError("no answer boxes detected")


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_capture = m.CAPTURE_DIR
        m.CAPTURE_DIR = str(root)
        try:
            cap_dir = m._make_capture_dir("abcd1234efgh", "gt/../x", "chal-1")
        finally:
            m.CAPTURE_DIR = old_capture
        check("样本目录创建成功", cap_dir is not None and cap_dir.is_dir(), str(cap_dir))
        check("目录名清理非法字符", cap_dir is not None and "/" not in cap_dir.name)
        meta = json.loads((cap_dir / "meta.json").read_text(encoding="utf-8"))
        check(
            "meta.json 含请求信息",
            meta.get("request_id") == "abcd1234efgh"
            and meta.get("gt") == "gt/../x"
            and meta.get("challenge") == "chal-1",
            str(meta),
        )

        d = root / "samples"
        d.mkdir()
        cap = m._CapturingClickSolver(d)
        cap._solver = FakeSolver()
        res = cap.solve(b"\xff\xd8\xff\xe0fakejpeg")
        check("返回原求解结果", res.k == 2 and res.m == 2)
        check(
            "保存实际送入模型的图片",
            (d / "click_01.jpg").read_bytes() == b"\xff\xd8\xff\xe0fakejpeg",
        )
        rec = json.loads((d / "click_01.json").read_text(encoding="utf-8"))
        check(
            "成功记录包含坐标/k/m/margin",
            rec.get("coords") == [[12.0, 34.0], [56.0, 78.0]]
            and rec.get("k") == 2
            and rec.get("m") == 2
            and rec.get("margin") is None
            and "error" not in rec,
            str(rec),
        )

        cap2 = m._CapturingClickSolver(d)
        cap2._solver = FailSolver()
        threw = False
        try:
            cap2.solve(b"\x89PNG\r\n\x1a\nfakepng")
        except RuntimeError:
            threw = True
        check("求解异常继续上抛", threw)
        check("保存 PNG 图片", (d / "click_01.png").exists())
        rec2 = json.loads((d / "click_01.json").read_text(encoding="utf-8"))
        check(
            "失败记录包含 error",
            "no answer boxes detected" in rec2.get("error", ""),
            str(rec2),
        )

        m._write_outcome(d, {"ok": False, "error": "boom"})
        out = json.loads((d / "outcome.json").read_text(encoding="utf-8"))
        check("outcome.json 写入", out.get("ok") is False and out.get("error") == "boom")

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


run()