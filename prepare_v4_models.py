#!/usr/bin/env python3
"""构建阶段预下载 v4 公开模型，运行时从镜像内缓存直接加载。"""

from __future__ import annotations

import os
from pathlib import Path


def main() -> None:
    cache_dir = Path(os.environ.get("WULU_CACHE_DIR", "/app/model-cache")).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)

    from wulu_geetest_bypass_icon.hub import (
        get_locate_model_path as get_icon_locate_model_path,
        get_model_path as get_icon_model_path,
        get_siamese_model_path,
    )
    from wulu_geetest_bypass_phrase.hub import (
        get_detect_model_path,
        get_dict_path,
        get_order_model_path,
        get_tokenizer_path,
    )
    from wulu_geetest_bypass_word.hub import (
        get_locate_model_path as get_word_locate_model_path,
        get_rec_model_path,
    )

    getters = (
        ("phrase/order.onnx", get_order_model_path),
        ("phrase/detect.onnx", get_detect_model_path),
        ("phrase/tokenizer.json", get_tokenizer_path),
        ("phrase/dict.json", get_dict_path),
        ("word/locate.onnx", get_word_locate_model_path),
        ("word/ppocrv6_rec.onnx", get_rec_model_path),
        ("icon/direction.onnx", get_icon_model_path),
        ("icon/locate.onnx", get_icon_locate_model_path),
        ("icon/siamese.onnx", get_siamese_model_path),
    )

    total_size = 0
    for name, getter in getters:
        path = Path(getter()).resolve()
        if cache_dir not in path.parents:
            raise RuntimeError(f"{name}: model path escaped cache dir: {path}")
        if not path.is_file():
            raise RuntimeError(f"{name}: model file missing: {path}")
        size = path.stat().st_size
        total_size += size
        print(f"{name}: {path} ({size} bytes)", flush=True)

    print(f"v4 public models ready: {len(getters)} files, {total_size} bytes")


if __name__ == "__main__":
    main()