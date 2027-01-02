"""九宫格几何解析与选择逻辑单元测试（不加载模型、不发网络请求）。

用法：python test_scripts/test_nine_layout.py
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("MOCK_MODE", "1")

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import nine_solver as gs  # noqa: E402
import main as m  # noqa: E402

ROOT = _REPO_ROOT
DATA = ROOT / "tests" / "samples" / "nine"

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def test_layouts():
    labels = json.loads((DATA / "labels.json").read_text(encoding="utf-8"))
    for entry in labels:
        image = Image.open(DATA / entry["file"]).convert("RGB")
        layout = gs.detect_nine_layout(image)
        if layout is None:
            check(f"识别九宫格布局 {entry['file']}", False, "layout=None")
            continue
        centers = layout.centers
        # 344x384 题型：3x3 格子中心应落在 56/172/288 附近
        expected = [(x, y) for y in (56.0, 172.0, 288.0) for x in (56.0, 172.0, 288.0)]
        ok_centers = all(
            abs(cx - ex) <= 3 and abs(cy - ey) <= 3
            for (cx, cy), (ex, ey) in zip(centers, expected)
        )
        x0, y0, x1, y1 = layout.prompt_box
        ok_prompt = 0 <= x0 < x1 <= 150 and 344 <= y0 < y1 <= 384 and (x1 - x0) >= 5 and (y1 - y0) >= 12
        prompt_img, cells = gs.extract_views(image, layout)
        ok_sizes = len(cells) == 9 and all(c.width > 90 and c.height > 90 for c in cells)
        check(
            f"布局/提示框/裁图 {entry['file']}",
            ok_centers and ok_prompt and ok_sizes,
            f"centers={centers[:2]} prompt={layout.prompt_box}",
        )


def test_non_nine():
    image = Image.new("RGB", (344, 384), (120, 130, 140))
    check("普通图片不会被误判为九宫格", gs.detect_nine_layout(image) is None)
    # 经典点选（图片里没有 3x3 黑线分隔）也返回 None
    noisy = Image.effect_noise((344, 384), 60).convert("RGB")
    check("噪点图不会被误判为九宫格", gs.detect_nine_layout(noisy) is None)


def test_select_matches():
    scores = [0.2, 0.9, 0.4, 0.85, 0.1, 0.6, 0.3, 0.15, 0.05]
    check("阈值筛选并保持网格顺序", gs.select_matches(scores, 0.5) == [1, 3, 5])
    check("阈值过高时至少返回最高分格", gs.select_matches(scores, 0.99) == [1])
    check("最多返回 max_matches 个", gs.select_matches(scores, 0.0, max_matches=2) == [1, 3])
    check(
        "默认最多返回 5 个格",
        gs.select_matches([0.9, 0.8, 0.7, 0.6, 0.5, 0.4], 0.0) == [0, 1, 2, 3, 4],
    )
    check(
        "相对阈值 0.45 选分数>=0.405 的格子",
        gs.select_matches(scores, 0.45, mode="relative_max") == [1, 3, 5],
    )
    check(
        "相对阈值 0.4 包含 0.4 分格",
        gs.select_matches(scores, 0.4, mode="relative_max") == [1, 2, 3, 5],
    )
    check(
        "相对阈值过高时至少返回最高分格",
        gs.select_matches(scores, 0.99, mode="relative_max") == [1],
    )
    check(
        "相对阈值下 max_matches 仍生效",
        gs.select_matches(scores, 0.0, mode="relative_max", max_matches=2) == [1, 3],
    )
    try:
        gs.select_matches(scores, 0.5, mode="bad")
        bad_mode_ok = False
    except ValueError:
        bad_mode_ok = True
    check("未知阈值模式报错", bad_mode_ok)
    spec = gs.MODEL_SPECS["mobileclip-s0"]
    check(
        "MobileCLIP-S0 九宫格默认参数为 direct/T10/绝对分数 0.493094/最多 5 格",
        spec["default_method"] == "direct"
        and spec["default_temperature"] == 10.0
        and spec["default_threshold_mode"] == "absolute"
        and spec["default_threshold"] == 0.493094
        and spec["default_max_matches"] == 5
        and spec["image_size"] == 256
        and spec["resample"] == 2
        and spec["embed_dim"] == 512,
        str({k: spec[k] for k in ("default_method", "default_temperature", "default_threshold_mode", "default_threshold", "default_max_matches", "image_size", "resample", "embed_dim")}),
    )
    check(
        "主程序默认九宫格模型为 mobileclip-s0",
        m.NINE_MODEL_NAME == "mobileclip-s0"
        and "clip-vit-base-patch32" in gs.MODEL_SPECS,
        f"model={m.NINE_MODEL_NAME} specs={sorted(gs.MODEL_SPECS)}",
    )
    backbone = object.__new__(gs.ClipBackbone)
    backbone._image_size = spec["image_size"]
    backbone._resample = Image.Resampling(spec["resample"])
    backbone._pad_to_square = True
    backbone._mean = np.asarray(spec["mean"], dtype=np.float32)
    backbone._std = np.asarray(spec["std"], dtype=np.float32)
    preprocessed = backbone._preprocess([Image.new("RGB", (100, 80), (128, 64, 32))])
    check(
        "MobileCLIP-S0 预处理输出 3×256×256 float32 张量",
        preprocessed.shape == (1, 3, 256, 256)
        and preprocessed.dtype == np.float32
        and float(preprocessed.min()) >= 0.0
        and float(preprocessed.max()) <= 1.0,
        f"shape={preprocessed.shape} dtype={preprocessed.dtype}",
    )


class FakeNine:
    def solve(self, image):
        raise gs.NotNineCaptchaError("not nine")


class FakeClassic:
    def __init__(self):
        self.called = 0
        self.last_details = None

    def solve(self, image):
        self.called += 1
        return {"classic": True}


class FakeNineOk:
    last_details = {"solver": "nine"}

    def solve(self, image):
        return {"nine": True}


def test_hybrid_fallback():
    classic = FakeClassic()
    hybrid = gs.HybridClickSolver(nine_solver=FakeNine(), classic_solver=classic)
    res = hybrid.solve(b"fake")
    check("非九宫格回退经典求解器", res == {"classic": True} and classic.called == 1)

    hybrid_ok = gs.HybridClickSolver(nine_solver=FakeNineOk(), classic_solver=classic)
    res2 = hybrid_ok.solve(b"fake")
    check("九宫格走 NineSolver 并暴露 details", res2 == {"nine": True} and hybrid_ok.last_details == {"solver": "nine"})


def test_nine_protocol():
    import gt_nine as gn

    check("nine 答案编码为 1 基 col_row", gn.nine_answer([0, 1, 7]) == "1_1,2_1,2_3")
    check("nine 答案编码单格", gn.nine_answer([4]) == "2_2")
    try:
        gn.nine_answer([])
        empty_bad = False
    except ValueError:
        empty_bad = True
    check("nine 空选格报错", empty_bad)

    try:
        gs.NineSolver(model_name="unknown-model")
        invalid_model_bad = False
    except ValueError as exc:
        invalid_model_bad = "unknown-model" in str(exc)
    check("未知九宫格模型名明确报 ValueError", invalid_model_bad)


def test_model_dir_validation():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in gs.REQUIRED_MODEL_FILES:
            (root / name).write_bytes(b"fake")
        try:
            gs.validate_model_dir("mobileclip-s0", root)
            legacy_bad = False
        except RuntimeError as exc:
            legacy_bad = "不匹配" in str(exc)
        check("无标识且文件与 MobileCLIP-S0 不匹配时拒绝加载", legacy_bad, str(root))
        gs.write_model_id("mobileclip-s0", root)
        expected_id = "mobileclip-s0|757d59c9c6870a76a4b0306f05f5061bca15c39f"
        check(
            "MobileCLIP-S0 模型标识内容正确",
            gs.model_id_for("mobileclip-s0") == expected_id
            and (root / gs.MODEL_ID_FILENAME).read_text(encoding="utf-8").strip() == expected_id,
        )
        try:
            gs.validate_model_dir("mobileclip-s0", root)
            matched_ok = True
        except RuntimeError:
            matched_ok = False
        check("标识匹配时模型目录校验通过", matched_ok)
        try:
            gs.validate_model_dir("clip-vit-base-patch32", root)
            mismatch_rejected = False
        except RuntimeError as exc:
            mismatch_rejected = "不匹配" in str(exc)
        check("模型标识与当前模型不一致时拒绝加载", mismatch_rejected)
        check(
            "solver_ready 在模型标识不匹配时返回 false",
            gs.solver_ready(root, model_name="clip-vit-base-patch32") is False,
        )


def test_main_builder_fallback():
    old_enabled = m.NINE_SOLVER_ENABLED
    m.NINE_SOLVER_ENABLED = False
    try:
        solver = m._build_click_solver(None)
        check("关闭九宫格时构建普通求解器", hasattr(solver, "solve"))
    finally:
        m.NINE_SOLVER_ENABLED = old_enabled


if __name__ == "__main__":
    test_layouts()
    test_non_nine()
    test_select_matches()
    test_nine_protocol()
    test_model_dir_validation()
    test_hybrid_fallback()
    test_main_builder_fallback()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)