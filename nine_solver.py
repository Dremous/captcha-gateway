"""极验 v3「九宫格图片点选」验证码求解器。

题型：344x384 图片，上方 3x3 九张实景照片，左下角白底黑线提示图标；
需要点击九宫格中所有与提示图标物体相同的图片（答案数量因题目而异，最多不超过 5 个）。

实现：
1. 从图片中识别 3x3 网格与左下角提示图标；
2. 用 ONNX 视觉-文本模型（默认 MobileCLIP-S0，兼容 CLIP ViT-B/32）把提示图标和 9 个格子映射到物体标签词表；
3. 默认对提示图标和格子的图像向量直接相似度（direct）打分，兼容标签分布点积（dot）与直方图交集（hist）；
4. 按校准后的阈值（默认绝对分数，兼容相对最高分比例模式）选出匹配格子（最多 5 个）并返回点击结果（含 0 基格子索引）。

模型文件在 Docker 构建阶段下载并打包，运行时不访问外网。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
from PIL import Image, ImageOps

log = logging.getLogger("captcha-server.nine")


class NotNineCaptchaError(ValueError):
    """图片不是九宫格图片点选题型，应回退到经典点选求解器。"""


# ---------------- 九宫格几何解析 ----------------

@dataclass(frozen=True)
class NineLayout:
    cells: tuple[tuple[int, int, int, int], ...]
    prompt_box: tuple[int, int, int, int]
    nine_bottom: int

    @property
    def centers(self) -> tuple[tuple[float, float], ...]:
        return tuple(((x0 + x1) / 2.0, (y0 + y1) / 2.0) for x0, y0, x1, y1 in self.cells)


def _dark_bands(mask: np.ndarray, min_len: int = 2) -> list[tuple[int, int]]:
    bands: list[tuple[int, int]] = []
    start: int | None = None
    for i, flag in enumerate(mask):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if i - start >= min_len:
                bands.append((start, i))
            start = None
    if start is not None and len(mask) - start >= min_len:
        bands.append((start, len(mask)))
    return bands


def _find_two_separators(means: np.ndarray, size: int) -> tuple[tuple[int, int], tuple[int, int]] | None:
    bands = [
        b
        for b in _dark_bands(means < 25.0, min_len=2)
        if (b[1] - b[0]) <= max(12, int(size * 0.035))
        and 0.18 * size < (b[0] + b[1]) / 2.0 < 0.82 * size
    ]
    best = None
    best_score = None
    for i, a in enumerate(bands):
        for b in bands[i + 1:]:
            ca = (a[0] + a[1]) / 2.0
            cb = (b[0] + b[1]) / 2.0
            gap = cb - ca
            if not (0.26 * size <= gap <= 0.36 * size):
                continue
            err = abs(ca - size / 3.0) + abs(cb - 2.0 * size / 3.0)
            # 优先贴近 1/3、2/3，其次选更规整（宽度更大）的分隔带
            score = (round(err, 2), -(a[1] - a[0] + b[1] - b[0]))
            if best_score is None or score < best_score:
                best_score = score
                best = (a, b)
    return best


def _axis_cells(first: tuple[int, int], second: tuple[int, int], size: int) -> tuple[tuple[int, int], tuple[int, int], tuple[int, int]] | None:
    a0, a1 = first
    b0, b1 = second
    # 0..a0 | a1..b0 | b1..b1+a0（最后一条分隔线后还有同样宽/高的一格）
    cells = ((0, a0), (a1, b0), (b1, min(size, b1 + a0)))
    for x0, x1 in cells:
        if x1 - x0 < 24 or x0 < 0 or x1 > size:
            return None
    return cells


def detect_nine_layout(image: Image.Image) -> NineLayout | None:
    """检测 3x3 网格 + 底部左下角提示图标；不是该题型返回 None。"""
    gray = np.asarray(image.convert("L"), dtype=np.float32)
    h, w = gray.shape
    if h < 120 or w < 120:
        return None
    # 行分隔线：取网格区域（排除底部提示条）
    row_means = gray[: int(h * 0.86), :].mean(axis=1)
    row_seps = _find_two_separators(row_means, h)
    # 列分隔线：只取上方 75% 高度，避免底部黑色区域干扰
    col_means = gray[: int(h * 0.75), :].mean(axis=0)
    col_seps = _find_two_separators(col_means, w)
    if row_seps is None or col_seps is None:
        return None
    rows = _axis_cells(row_seps[0], row_seps[1], h)
    cols = _axis_cells(col_seps[0], col_seps[1], w)
    if rows is None or cols is None:
        return None
    cells = tuple(
        (x0, y0, x1, y1)
        for (y0, y1) in rows
        for (x0, x1) in cols
    )
    nine_bottom = rows[2][1]
    strip_h = h - nine_bottom
    if strip_h < 16 or strip_h > h * 0.25:
        return None

    # 底部白底提示框：通常在最左侧；先找到从左起连续的白色列，避免裁到右侧黑底区域
    strip = gray[nine_bottom:, :]
    white_cols = (strip[:3, :] > 225).mean(axis=0) > 0.6
    white_w = 0
    while white_w < len(white_cols) and white_cols[white_w]:
        white_w += 1
    if white_w < 20 or white_w > int(w * 0.6):
        return None
    left = strip[:, :white_w]
    # 去掉可能在提示条顶部的分隔线残留（取主体图标区域）
    icon_mask = left < 230
    icon_mask[:2, :] = False
    ys, xs = np.where(icon_mask)
    if len(xs) < 12:
        return None
    px0, px1 = int(xs.min()), int(xs.max()) + 1
    py0, py1 = int(ys.min()) + nine_bottom, int(ys.max()) + 1 + nine_bottom
    if px1 - px0 < 4 or py1 - py0 < 8:
        return None
    return NineLayout(cells=cells, prompt_box=(px0, py0, px1, py1), nine_bottom=nine_bottom)


def _pad_to_square(image: Image.Image, background=(255, 255, 255)) -> Image.Image:
    w, h = image.size
    side = max(w, h)
    canvas = Image.new("RGB", (side, side), background)
    canvas.paste(image, ((side - w) // 2, (side - h) // 2))
    return canvas


def extract_views(image: Image.Image, layout: NineLayout | None = None) -> tuple[Image.Image, list[Image.Image]]:
    """裁出提示图标（白底方形）与 9 个格子图片。"""
    layout = layout or detect_nine_layout(image)
    if layout is None:
        raise NotNineCaptchaError("not a 3x3 nine-cell captcha")
    x0, y0, x1, y1 = layout.prompt_box
    # 提示图标周围留白，模拟完整的白底图标
    prompt = image.crop((x0, y0, x1, y1)).convert("RGB")
    prompt = _pad_to_square(prompt)
    # 加一圈白边，避免线条贴边
    border = max(4, int(max(prompt.size) * 0.12))
    canvas = Image.new("RGB", (prompt.width + border * 2, prompt.height + border * 2), (255, 255, 255))
    canvas.paste(prompt, (border, border))
    cells = [image.crop(box).convert("RGB") for box in layout.cells]
    return canvas, cells


# ---------------- 模型与文件管理 ----------------

HF_BASE = "https://huggingface.co"

MODEL_SPECS: dict[str, dict] = {
    "clip-vit-base-patch32": {
        "repo": "Xenova/clip-vit-base-patch32",
        "revision": "6b7c523703ae26e39be4b03774966f8571c7f523",
        "files": {
            "vision_model.onnx": {
                "remote": "onnx/vision_model_quantized.onnx",
                "sha256": "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299",
                "size": 89117001,
            },
            "text_model.onnx": {
                "remote": "onnx/text_model_quantized.onnx",
                "sha256": "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a",
                "size": 64504507,
            },
            "tokenizer.json": {
                "remote": "tokenizer.json",
                "sha256": None,
                "size": 2224119,
            },
            "preprocessor_config.json": {
                "remote": "preprocessor_config.json",
                "sha256": None,
                "size": 520,
            },
        },
        "mean": [0.48145466, 0.4578275, 0.40821073],
        "std": [0.26862954, 0.26130258, 0.27577711],
        "max_len": 77,
        "pad_id": 49407,
        "eos_id": 49407,
        "photo_template": "a photo of a {}.",
        "icon_template": "a black and white line drawing icon of a {}.",
        "logit_scale": 100.0,
        "default_temperature": 150.0,
        "default_threshold": 0.003,
        "default_method": "dot",
        "default_threshold_mode": "absolute",
        "default_max_matches": 5,
    },
    # MobileCLIP（Xenova ONNX 导出，fp32 视觉塔 + int8 文本塔）：最短边缩放到 256 后中心裁剪，
    # 不做 mean/std 归一化；v3 提示图和格子裁图本身已是方形，用 pad_to_square + 256×256 缩放等价实现。
    "mobileclip-s0": {
        "repo": "Xenova/mobileclip_s0",
        "revision": "757d59c9c6870a76a4b0306f05f5061bca15c39f",
        "files": {
            "vision_model.onnx": {
                "remote": "onnx/vision_model.onnx",
                "sha256": "17d3c037b1d488c10c50e09f6009ea5a198caef4e0e8f4ea5617b7cb2d067ac0",
                "size": 45543630,
            },
            "text_model.onnx": {
                "remote": "onnx/text_model_quantized.onnx",
                "sha256": "b8557b10e5c23a0126c6d2e6eba48d240484979007917d128953b31618a04211",
                "size": 42799238,
            },
            "tokenizer.json": {
                "remote": "tokenizer.json",
                "sha256": None,
                "size": 2224081,
            },
            "preprocessor_config.json": {
                "remote": "preprocessor_config.json",
                "sha256": None,
                "size": 382,
            },
        },
        "mean": [0.0, 0.0, 0.0],
        "std": [1.0, 1.0, 1.0],
        "image_size": 256,
        "resample": 2,
        "output_keyword": "embed",
        "embed_dim": 512,
        "max_len": 77,
        "pad_id": 49407,
        "eos_id": 49407,
        "photo_template": "a photo of a {}.",
        "icon_template": "a black and white line drawing icon of a {}.",
        "logit_scale": 100.0,
        "default_temperature": 10.0,
        "default_threshold": 0.493094,
        "default_method": "direct",
        "default_threshold_mode": "absolute",
        "default_max_matches": 5,
    },
}


REQUIRED_MODEL_FILES = ("vision_model.onnx", "text_model.onnx", "tokenizer.json")


def model_files_ready(model_dir: str | Path) -> bool:
    """检查九宫格求解所需的全部模型文件是否存在且非空。"""
    base = Path(model_dir)
    for name in REQUIRED_MODEL_FILES:
        path = base / name
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                return False
        except OSError:
            return False
    return True


def _labels_file_ready(labels_path: str | Path | None = None) -> bool:
    path = Path(labels_path) if labels_path else Path(__file__).with_name("labels.txt")
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def solver_ready(
    model_dir: str | Path,
    *,
    labels_path: str | Path | None = None,
    model_name: str | None = None,
) -> bool:
    """检查九宫格求解器轻量就绪条件：模型文件、模型标识、标签词表与 ONNX Runtime。"""
    if not model_files_ready(model_dir):
        return False
    if model_name is not None:
        try:
            marker = Path(model_dir) / MODEL_ID_FILENAME
            if not marker.is_file():
                return False
            if marker.read_text(encoding="utf-8").strip() != model_id_for(model_name):
                return False
        except (KeyError, OSError):
            return False
    if not _labels_file_ready(labels_path):
        return False
    try:
        return importlib.util.find_spec("onnxruntime") is not None
    except Exception:
        return False


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


MODEL_ID_FILENAME = ".nine-model-id"


def model_id_for(model_name: str) -> str:
    spec = MODEL_SPECS[model_name]
    return f"{model_name}|{spec.get('revision', '')}"


def write_model_id(model_name: str, model_dir: str | Path) -> Path:
    path = Path(model_dir) / MODEL_ID_FILENAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(model_id_for(model_name) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def validate_model_dir(
    model_name: str,
    model_dir: str | Path,
    *,
    write_marker: bool = True,
) -> None:
    """确认模型目录与指定模型的标识一致；无标识时按规格校验文件。"""
    spec = MODEL_SPECS[model_name]
    base = Path(model_dir)
    if not model_files_ready(base):
        raise RuntimeError(f"九宫格模型文件缺失或为空: {base}")
    expected_id = model_id_for(model_name)
    marker = base / MODEL_ID_FILENAME
    if marker.is_file():
        try:
            actual_id = marker.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"读取九宫格模型标识失败: {marker}: {exc}") from exc
        if actual_id != expected_id:
            raise RuntimeError(
                f"九宫格模型目录不匹配: {base} 标识={actual_id or '空'} 期望={expected_id}；"
                "请更新 NINE_MODEL_DIR 或使用 MobileCLIP-S0 模型目录"
            )
        return
    # 兼容没有标识文件的旧目录或手动准备目录：按规格核对文件大小与 sha256。
    for local_name, meta in spec["files"].items():
        path = base / local_name
        if not path.is_file():
            if local_name in REQUIRED_MODEL_FILES:
                raise RuntimeError(f"九宫格模型文件缺失: {path}")
            continue
        expected_sha = meta.get("sha256")
        if expected_sha is not None:
            if _sha256_file(path) != expected_sha:
                raise RuntimeError(
                    f"九宫格模型文件与 {model_name} 不匹配: {path}；"
                    "请更新 NINE_MODEL_DIR 或使用 MobileCLIP-S0 模型目录"
                )
        elif meta.get("size") is not None and path.stat().st_size != int(meta["size"]):
            raise RuntimeError(
                f"九宫格模型文件大小与 {model_name} 不匹配: {path}；"
                "请更新 NINE_MODEL_DIR 或使用 MobileCLIP-S0 模型目录"
            )
    if write_marker:
        try:
            write_model_id(model_name, base)
        except OSError as exc:
            log.warning("写入九宫格模型标识失败 %s: %s", marker, exc)


def ensure_model_files(model_name: str, model_dir: str | Path) -> Path:
    """下载并校验固定版本的模型文件；已存在且校验通过则跳过。"""
    spec = MODEL_SPECS[model_name]
    target = Path(model_dir)
    target.mkdir(parents=True, exist_ok=True)
    for local_name, meta in spec["files"].items():
        path = target / local_name
        expected = meta.get("sha256")
        expected_size = meta.get("size")
        if path.exists():
            size_ok = expected_size is None or path.stat().st_size == int(expected_size)
            if expected is None and size_ok:
                continue
            if expected is not None and size_ok and _sha256_file(path) == expected:
                continue
        url = f"{HF_BASE}/{spec['repo']}/resolve/{spec['revision']}/{meta['remote']}"
        log.info("下载九宫格模型文件 %s -> %s", url, path)
        tmp = path.with_suffix(path.suffix + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": "captcha-gateway"})
        with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        if expected_size is not None and tmp.stat().st_size != int(expected_size):
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"模型文件大小校验失败: {local_name}")
        if expected is not None and _sha256_file(tmp) != expected:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"模型文件 sha256 校验失败: {local_name}")
        tmp.replace(path)
    write_model_id(model_name, target)
    return target


# ---------------- 视觉-文本 ONNX 推理 ----------------

def _softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    x = x - np.max(x, axis=axis, keepdims=True)
    e = np.exp(x)
    return e / np.sum(e, axis=axis, keepdims=True)


def parse_ort_threads(raw: str | int | None = None) -> int:
    """解析 ONNX Runtime 线程数；缺省或非法值回退默认值 2。"""
    if raw is None:
        raw = os.getenv("NINE_ORT_THREADS", "2")
    try:
        if isinstance(raw, bool):
            raise ValueError
        value = int(str(raw).strip())
    except (TypeError, ValueError, OverflowError):
        return 2
    return value if 1 <= value <= 256 else 2


class ClipBackbone:
    """视觉-文本 ONNX 模型（MobileCLIP-S0 / CLIP，vision + text），CPU 推理。"""

    def __init__(
        self,
        model_name: str,
        model_dir: str | Path,
        *,
        auto_download: bool = False,
        ort_threads: int | None = None,
    ):
        spec = MODEL_SPECS[model_name]
        self.spec = spec
        self.model_name = model_name
        self.model_dir = Path(model_dir)
        if auto_download:
            ensure_model_files(model_name, self.model_dir)
        vision_path = self.model_dir / "vision_model.onnx"
        if not vision_path.exists():
            raise FileNotFoundError(f"缺少九宫格模型文件: {vision_path}")

        import onnxruntime as ort

        self._ort = ort
        self._ort_threads = parse_ort_threads(ort_threads)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = self._ort_threads
        opts.inter_op_num_threads = 1
        self._vision = ort.InferenceSession(
            str(vision_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        # 文本模型与 tokenizer 首次真正需要时再加载；预计算文本向量缓存命中时不占用内存。
        self._text = None
        self._tokenizer = None
        self._text_lock = threading.Lock()
        self._mean = np.asarray(spec["mean"], dtype=np.float32)
        self._std = np.asarray(spec["std"], dtype=np.float32)
        self._image_size = int(spec.get("image_size", 224))
        self._resample = Image.Resampling(int(spec.get("resample", 3)))
        self._pad_to_square = bool(spec.get("pad_to_square", True))
        self._output_keyword = str(spec.get("output_keyword", "embed"))

    def _ensure_text(self):
        """按需加载视觉-文本模型的文本 ONNX 会话与 tokenizer（双检锁保证线程安全）。"""
        if self._text is not None and self._tokenizer is not None:
            return self._text, self._tokenizer
        with self._text_lock:
            if self._text is None or self._tokenizer is None:
                text_path = self.model_dir / "text_model.onnx"
                tokenizer_path = self.model_dir / "tokenizer.json"
                missing = [
                    str(path)
                    for path in (text_path, tokenizer_path)
                    if not path.exists()
                ]
                if missing:
                    raise FileNotFoundError(
                        f"缺少九宫格文本模型文件: {', '.join(missing)}"
                    )
                from tokenizers import Tokenizer

                opts = self._ort.SessionOptions()
                opts.intra_op_num_threads = self._ort_threads
                opts.inter_op_num_threads = 1
                session = self._ort.InferenceSession(
                    str(text_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                # tokenizers 1.x 移除了 enable_truncation 等方法；这里直接编码后按 max_len 截断
                tokenizer = Tokenizer.from_file(str(tokenizer_path))
                self._text = session
                self._tokenizer = tokenizer
        return self._text, self._tokenizer

    def _preprocess(self, images: Sequence[Image.Image]) -> np.ndarray:
        arrs = []
        for img in images:
            img = img.convert("RGB")
            if self._pad_to_square:
                img = _pad_to_square(img)
            img = img.resize((self._image_size, self._image_size), self._resample)
            arr = np.asarray(img, dtype=np.float32) / 255.0
            arr = (arr - self._mean) / self._std
            arrs.append(arr.transpose(2, 0, 1))
        return np.stack(arrs).astype(np.float32)

    @staticmethod
    def _pick_output(session, outputs: np.ndarray, keyword: str) -> np.ndarray:
        names = [o.name for o in session.get_outputs()]
        picked = None
        for name, val in zip(names, outputs):
            if keyword in name.lower():
                picked = np.asarray(val)
                break
        if picked is None:
            for name, val in zip(names, outputs):
                if "pooler" in name.lower():
                    picked = np.asarray(val)
                    break
        if picked is None:
            picked = np.asarray(outputs[0])
        if picked.ndim == 3:
            picked = picked[:, 0, :]
        if picked.ndim != 2:
            raise RuntimeError(f"unexpected ONNX output shape: {picked.shape} names={names}")
        return picked.astype(np.float32)

    @staticmethod
    def _normalize(x: np.ndarray) -> np.ndarray:
        norm = np.linalg.norm(x, axis=1, keepdims=True)
        return x / np.maximum(norm, 1e-12)

    def embed_images(self, images: Sequence[Image.Image], batch_size: int = 4) -> np.ndarray:
        out = []
        for start in range(0, len(images), batch_size):
            batch = self._preprocess(images[start:start + batch_size])
            input_name = self._vision.get_inputs()[0].name
            feeds = {input_name: batch}
            for inp in self._vision.get_inputs()[1:]:
                if "pixel" in inp.name.lower():
                    feeds[inp.name] = batch
            outputs = self._vision.run(None, feeds)
            emb = self._pick_output(self._vision, outputs, self._output_keyword)
            out.append(self._normalize(emb))
        return np.concatenate(out, axis=0)

    def _tokenize(
        self, texts: Sequence[str], tokenizer=None
    ) -> tuple[np.ndarray, np.ndarray]:
        if tokenizer is None:
            _, tokenizer = self._ensure_text()
        max_len = int(self.spec["max_len"])
        pad_id = int(self.spec["pad_id"])
        ids = np.full((len(texts), max_len), pad_id, dtype=np.int64)
        mask = np.zeros((len(texts), max_len), dtype=np.int64)
        encodings = tokenizer.encode_batch(list(texts))
        for i, enc in enumerate(encodings):
            seq = enc.ids[:max_len]
            ids[i, : len(seq)] = seq
            mask[i, : len(seq)] = 1
        return ids, mask

    def embed_texts(self, texts: Sequence[str], batch_size: int = 32) -> np.ndarray:
        text_session, tokenizer = self._ensure_text()
        out = []
        for start in range(0, len(texts), batch_size):
            ids, mask = self._tokenize(texts[start:start + batch_size], tokenizer)
            feeds = {}
            for inp in text_session.get_inputs():
                name = inp.name.lower()
                if "input_ids" in name:
                    feeds[inp.name] = ids
                elif "attention_mask" in name:
                    feeds[inp.name] = mask
            if not feeds:
                feeds[text_session.get_inputs()[0].name] = ids
            outputs = text_session.run(None, feeds)
            emb = self._pick_output(text_session, outputs, self._output_keyword)
            out.append(self._normalize(emb))
        return np.concatenate(out, axis=0)


# ---------------- 九宫格求解器 ----------------

def select_matches(
    scores: Sequence[float],
    threshold: float,
    max_matches: int = 5,
    *,
    mode: str = "absolute",
) -> list[int]:
    """按阈值选出匹配格子；至少点 1 个，按网格顺序返回索引。

    mode="absolute"：分数 >= threshold；
    mode="relative_max"：分数 >= max(scores) * threshold，避免不同图片
    softmax 置信度尺度不同导致固定绝对阈值漂移。
    """
    values = [float(x) for x in scores]
    if not values:
        return []
    if mode == "absolute":
        cutoff = float(threshold)
    elif mode == "relative_max":
        top = max(values)
        cutoff = top * float(threshold) if top > 0 else float(threshold)
    else:
        raise ValueError(f"unknown threshold mode: {mode}")
    order = sorted(range(len(values)), key=lambda i: values[i], reverse=True)
    selected = [i for i in order if values[i] >= cutoff][:max_matches]
    if not selected:
        selected = [order[0]]
    return sorted(selected)


@dataclass
class NineClickResult:
    """九宫格点选结果：兼容 gtlv.ClickResult 字段并携带 0 基格子索引。"""

    coords: list[tuple[float, float]]
    confidences: list[float]
    k: int
    m: int
    margin: float
    nine_indices: list[int]
    details: dict | None = None


class NineSolver:
    """九宫格点选求解器，输出 NineClickResult。"""

    def __init__(
        self,
        *,
        model_name: str | None = None,
        model_dir: str | Path | None = None,
        labels_path: str | Path | None = None,
        auto_download: bool = False,
        method: str | None = None,
        temperature: float | None = None,
        threshold: float | None = None,
        threshold_mode: str | None = None,
        max_matches: int | None = None,
        ort_threads: int | None = None,
    ):
        self.model_name = model_name or "mobileclip-s0"
        if self.model_name not in MODEL_SPECS:
            supported = ", ".join(sorted(MODEL_SPECS))
            raise ValueError(
                f"unsupported nine model: {self.model_name}; supported: {supported}"
            )
        spec = MODEL_SPECS[self.model_name]
        if model_dir is None:
            model_dir = os.getenv("NINE_MODEL_DIR") or f"/app/models/{self.model_name}"
        self.model_dir = Path(model_dir)
        if auto_download:
            ensure_model_files(self.model_name, self.model_dir)
        validate_model_dir(self.model_name, self.model_dir)
        self.backbone = ClipBackbone(
            self.model_name,
            self.model_dir,
            auto_download=False,
            ort_threads=ort_threads,
        )
        self.labels = self._load_labels(labels_path)
        self.method = method or os.getenv("NINE_SCORE_METHOD", spec["default_method"])
        if self.method not in ("hist", "dot", "direct"):
            raise ValueError(f"unknown nine score method: {self.method}")
        self.temperature = float(
            temperature
            if temperature is not None
            else os.getenv("NINE_SCORE_TEMPERATURE", spec["default_temperature"])
        )
        self.threshold = float(
            threshold
            if threshold is not None
            else os.getenv("NINE_SCORE_THRESHOLD", spec["default_threshold"])
        )
        self.threshold_mode = str(
            threshold_mode
            if threshold_mode is not None
            else os.getenv("NINE_SCORE_THRESHOLD_MODE", spec["default_threshold_mode"])
        )
        if self.threshold_mode not in ("relative_max", "absolute"):
            raise ValueError(f"unknown threshold mode: {self.threshold_mode}")
        self.max_matches = int(
            max_matches
            if max_matches is not None
            else os.getenv("NINE_MAX_MATCHES", str(spec.get("default_max_matches", 5)))
        )
        self._text_photo, self._text_icon = self._text_embeddings()

    @staticmethod
    def _load_labels(labels_path: str | Path | None) -> list[str]:
        path = Path(labels_path) if labels_path else Path(__file__).with_name("labels.txt")
        labels = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not labels:
            raise RuntimeError(f"标签词表为空: {path}")
        return labels

    def _text_embeddings(self) -> tuple[np.ndarray, np.ndarray]:
        spec = self.backbone.spec
        photo_prompt = spec["photo_template"]
        icon_prompt = spec["icon_template"]
        tag_src = (
            self.model_name
            + "|" + str(spec.get("revision", ""))
            + "|" + str(spec.get("max_len", ""))
            + "|" + str(spec.get("pad_id", ""))
            + "|" + photo_prompt + "|" + icon_prompt + "|" + "|".join(self.labels)
        )
        tag = hashlib.sha256(tag_src.encode("utf-8")).hexdigest()[:12]
        cache_path = self.model_dir / f"text_embeds_{tag}.npz"
        if cache_path.exists():
            try:
                data = np.load(cache_path)
                photo, icon = data["photo"], data["icon"]
                dim = int(spec.get("embed_dim", 512))
                if photo.shape == (len(self.labels), dim) and icon.shape == (len(self.labels), dim):
                    return photo.astype(np.float32), icon.astype(np.float32)
            except Exception as exc:  # 缓存损坏则重建
                log.warning("读取文本向量缓存失败 %s: %s", cache_path, exc)
        log.info("计算 %d 个物体标签的文本向量（首次启动较慢）", len(self.labels))
        photo = self.backbone.embed_texts([photo_prompt.format(x) for x in self.labels])
        icon = self.backbone.embed_texts([icon_prompt.format(x) for x in self.labels])
        try:
            np.savez_compressed(cache_path, photo=photo.astype(np.float16), icon=icon.astype(np.float16))
        except Exception as exc:
            log.warning("保存文本向量缓存失败 %s: %s", cache_path, exc)
        return photo, icon

    def encode_nine(self, image_bytes: bytes) -> dict:
        """解析九宫格并计算图像/文本向量，供 solve 与离线评测复用。"""
        try:
            from io import BytesIO

            image = Image.open(BytesIO(image_bytes)).convert("RGB")
        except Exception as exc:
            raise NotNineCaptchaError(f"cannot decode image: {exc}") from exc
        layout = detect_nine_layout(image)
        if layout is None:
            raise NotNineCaptchaError("not a 3x3 nine-cell captcha")
        prompt_img, cell_imgs = extract_views(image, layout)
        vis = self.backbone.embed_images([prompt_img] + cell_imgs)
        vis_prompt = vis[0]
        vis_cells = vis[1:]
        prompt_cos = self._text_icon @ vis_prompt          # (labels,)
        cell_cos = vis_cells @ self._text_photo.T          # (9, labels)
        direct = vis_cells @ vis_prompt                     # (9,)
        return {
            "layout": layout,
            "prompt_cos": prompt_cos,
            "cell_cos": cell_cos,
            "direct": direct,
            "vis_prompt": vis_prompt,
            "vis_cells": vis_cells,
        }

    def scores_from_encoded(
        self,
        encoded: dict,
        *,
        method: str | None = None,
        temperature: float | None = None,
        include_top_labels: bool = True,
    ) -> tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        list[list[tuple[str, float]]] | None,
    ]:
        method = method or self.method
        temp = float(self.temperature if temperature is None else temperature)
        prompt_probs = _softmax(encoded["prompt_cos"] * temp)
        cell_probs = _softmax(encoded["cell_cos"] * temp, axis=1)
        if method == "hist":
            scores = np.minimum(prompt_probs[None, :], cell_probs).sum(axis=1)
        elif method == "dot":
            scores = cell_probs @ prompt_probs
        elif method == "direct":
            scores = encoded["direct"]
        else:
            raise ValueError(f"unknown nine score method: {method}")
        top_labels = None
        if include_top_labels:
            top_idx = np.argsort(-cell_probs, axis=1)[:, :3]
            top_labels = [
                [(self.labels[j], float(cell_probs[i, j])) for j in top_idx[i]]
                for i in range(cell_probs.shape[0])
            ]
        return (
            scores.astype(np.float64),
            prompt_probs,
            cell_probs,
            top_labels,
        )

    def solve(self, image: bytes, *, include_details: bool = False):
        encoded = self.encode_nine(image)
        scores, prompt_probs, _, top_labels = self.scores_from_encoded(
            encoded, include_top_labels=include_details
        )
        selected = select_matches(
            scores, self.threshold, self.max_matches, mode=self.threshold_mode
        )
        layout: NineLayout = encoded["layout"]
        centers = layout.centers
        coords = [(float(centers[i][0]), float(centers[i][1])) for i in selected]
        confidences = [float(max(0.0, min(1.0, scores[i]))) for i in selected]
        selected_set = set(selected)
        selected_min = min(float(scores[i]) for i in selected)
        rest = [float(scores[i]) for i in range(len(scores)) if i not in selected_set]
        margin = selected_min - max(rest) if rest else selected_min
        details = None
        if include_details:
            prompt_top = [
                {"label": self.labels[j], "prob": round(float(prompt_probs[j]), 4)}
                for j in np.argsort(-prompt_probs)[:5]
            ]
            top_labels = top_labels or []
            details = {
                "solver": "nine",
                "model": self.model_name,
                "method": self.method,
                "temperature": self.temperature,
                "threshold": self.threshold,
                "threshold_mode": self.threshold_mode,
                "matched": selected,
                "scores": [round(float(x), 4) for x in scores],
                "margin": round(float(margin), 4),
                "prompt_top": prompt_top,
                "cells": [
                    {
                        "index": i,
                        "top": [
                            {"label": label, "prob": round(prob, 4)}
                            for label, prob in (top_labels[i] if i < len(top_labels) else [])
                        ],
                    }
                    for i in range(len(scores))
                ],
            }
        # nine 题型的 a 参数需要 1 基 col_row，保留 0 基格子索引供协议层编码。
        return NineClickResult(
            coords=coords,
            confidences=confidences,
            k=len(selected),
            m=len(scores),
            margin=float(margin),
            nine_indices=list(selected),
            details=details,
        )


class HybridClickSolver:
    """九宫格题型走 NineSolver，其余题型回退原 gtlv.Solver。"""

    def __init__(
        self,
        nine_solver: NineSolver | None = None,
        classic_solver=None,
        *,
        include_details: bool = False,
    ):
        self._nine = nine_solver
        self._classic = classic_solver
        self.include_details = include_details
        self.last_details = None

    def solve(self, image: bytes):
        if self._nine is not None:
            try:
                if self.include_details and isinstance(self._nine, NineSolver):
                    result = self._nine.solve(image, include_details=True)
                else:
                    result = self._nine.solve(image)
                details = getattr(result, "details", None)
                if details is None:
                    details = getattr(self._nine, "last_details", None)
                self.last_details = details
                return result
            except NotNineCaptchaError:
                pass
        if self._classic is None:
            from gtlv import Solver

            self._classic = Solver()
        result = self._classic.solve(image)
        self.last_details = None
        return result


def prepare_model(model_name: str, model_dir: str | Path) -> None:
    """Docker 构建阶段调用：下载模型并预计算标签文本向量。"""
    solver = NineSolver(model_name=model_name, model_dir=model_dir, auto_download=True)
    log.info(
        "九宫格模型准备完成 model=%s dir=%s labels=%d",
        solver.model_name,
        solver.model_dir,
        len(solver.labels),
    )


def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="九宫格点选求解器模型准备")
    parser.add_argument("--prepare", action="store_true", help="下载并校验模型、预计算文本向量")
    parser.add_argument("--model", default="mobileclip-s0")
    parser.add_argument("--model-dir", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.prepare:
        model_dir = args.model_dir or f"/app/models/{args.model}"
        prepare_model(args.model, model_dir)


if __name__ == "__main__":
    _main()