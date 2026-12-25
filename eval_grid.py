#!/usr/bin/env python3
"""离线评测九宫格点选求解器（在 GitHub Actions 中运行）。

用法：
    python eval_grid.py --model clip-vit-base-patch32
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from grid_solver import GridSolver, MODEL_SPECS, _softmax, select_matches

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "tests" / "grid_samples"


def load_samples(data_dir: Path) -> list[dict]:
    entries = json.loads((data_dir / "labels.json").read_text(encoding="utf-8"))
    for e in entries:
        e["path"] = data_dir / e["file"]
        e["matches"] = set(int(x) for x in e["matches"])
    return entries


def compute_scores(encoded: dict, method: str, temperature: float) -> np.ndarray:
    prompt_probs = _softmax(encoded["prompt_cos"] * temperature)
    cell_probs = _softmax(encoded["cell_cos"] * temperature, axis=1)
    if method == "hist":
        return np.minimum(prompt_probs[None, :], cell_probs).sum(axis=1)
    if method == "dot":
        return cell_probs @ prompt_probs
    if method == "direct":
        return encoded["direct"]
    if method == "hist+direct":
        return np.minimum(prompt_probs[None, :], cell_probs).sum(axis=1) + 0.5 * encoded["direct"]
    raise ValueError(method)


def threshold_metrics(samples: list[dict], scores_list: list[np.ndarray], threshold: float) -> dict:
    exact = 0
    tp = fp = fn = 0
    predicted_sets = []
    for sample, scores in zip(samples, scores_list):
        true = sample["matches"]
        pred = set(select_matches(scores, threshold))
        predicted_sets.append(pred)
        exact += int(pred == true)
        tp += len(pred & true)
        fp += len(pred - true)
        fn += len(true - pred)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "threshold": threshold,
        "exact": exact,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "predicted": predicted_sets,
    }


def sweep_threshold(samples: list[dict], scores_list: list[np.ndarray]) -> dict:
    all_scores = sorted({round(float(v), 4) for scores in scores_list for v in scores})
    candidates = [round(all_scores[0] - 0.01, 4)] if all_scores else [0.0]
    for a, b in zip(all_scores, all_scores[1:]):
        candidates.append(round((a + b) / 2.0, 4))
    if all_scores:
        candidates.append(round(all_scores[-1] + 0.01, 4))
    best = None
    for th in candidates:
        m = threshold_metrics(samples, scores_list, th)
        key = (m["exact"], round(m["f1"], 4), -abs(th - 0.5))
        if best is None or key > best[0]:
            best = (key, m)
    return best[1]


def topk_metrics(samples: list[dict], scores_list: list[np.ndarray]) -> tuple[int, int, int]:
    """按真实答案数量取 top-k，衡量排序本身是否足以选出正确格子。"""
    exact = 0
    hit = total = 0
    for sample, scores in zip(samples, scores_list):
        true = sample["matches"]
        k = len(true)
        order = sorted(range(9), key=lambda i: float(scores[i]), reverse=True)
        pred = set(order[:k])
        exact += int(pred == true)
        hit += len(pred & true)
        total += k
    return exact, hit, total


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="clip-vit-base-patch32", choices=sorted(MODEL_SPECS))
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--data-dir", default=str(DATA_DIR))
    parser.add_argument("--single", default="", help="只评测指定分数方法，例如 hist:50")
    args = parser.parse_args()

    model_dir = args.model_dir or str(Path.home() / ".cache" / "grid-models" / args.model)
    samples = load_samples(Path(args.data_dir))
    print(f"模型: {args.model}  目录: {model_dir}  样本数: {len(samples)}")
    solver = GridSolver(model_name=args.model, model_dir=model_dir, auto_download=True)
    print(
        f"标签数: {len(solver.labels)}  文本模板: "
        f"{solver.backbone.spec['photo_template']!r} / {solver.backbone.spec['icon_template']!r}"
    )

    encoded_list = []
    for sample in samples:
        try:
            enc = solver.encode_grid(sample["path"].read_bytes())
        except Exception as exc:
            print(f"!! 解析失败 {sample['file']}: {type(exc).__name__}: {exc}")
            raise
        encoded_list.append(enc)

    # 展示提示图标和每个格子的 Top-5 标签，便于排查语义误判
    for sample, enc in zip(samples, encoded_list):
        prompt_p = _softmax(enc["prompt_cos"] * solver.temperature)
        cell_p = _softmax(enc["cell_cos"] * solver.temperature, axis=1)
        p_top = np.argsort(-prompt_p)[:5]
        print(f"\n[{sample['file']}] 目标={sample['prompt']} 答案={sorted(sample['matches'])}")
        print("  prompt:", ", ".join(f"{solver.labels[j]}:{prompt_p[j]:.3f}" for j in p_top))
        for i in range(9):
            top = np.argsort(-cell_p[i])[:5]
            mark = "*" if i in sample["matches"] else " "
            print(
                f"  {mark}{i} (r{i // 3 + 1}c{i % 3 + 1}): "
                + ", ".join(f"{solver.labels[j]}:{cell_p[i, j]:.3f}" for j in top)
            )

    variants: list[tuple[str, float]] = []
    if args.single:
        method, _, temp = args.single.partition(":")
        variants = [(method, float(temp or solver.temperature))]
    else:
        for method in ("hist", "dot", "direct"):
            for temp in (10.0, 20.0, 30.0, 50.0, 75.0, 100.0):
                if method == "direct" and temp != 10.0:
                    continue
                variants.append((method, temp))

    results = []
    score_cache: dict[tuple[str, float], list[np.ndarray]] = {}
    print("\n================ 评测结果 ================")
    for method, temp in variants:
        scores_list = [compute_scores(enc, method, temp) for enc in encoded_list]
        score_cache[(method, temp)] = scores_list
        best = sweep_threshold(samples, scores_list)
        exact_k, hit, total = topk_metrics(samples, scores_list)
        results.append((best["exact"], best["f1"], method, temp, best, exact_k, hit, total))
        print(
            f"{method:<6} T={temp:<5}  "
            f"最佳阈值={best['threshold']:<7} exact={best['exact']}/{len(samples)} "
            f"F1={best['f1']:.3f} P={best['precision']:.3f} R={best['recall']:.3f}  "
            f"topK_exact={exact_k}/{len(samples)} hit={hit}/{total}"
        )

    results.sort(key=lambda x: (x[0], x[1]), reverse=True)
    print("\n按 exact / F1 排序前 5:")
    for exact, f1, method, temp, best, exact_k, hit, total in results[:5]:
        print(
            f"  {method} T={temp}: exact={exact}/9 F1={f1:.3f} thr={best['threshold']} "
            f"topK_exact={exact_k}/9 hit={hit}/{total}"
        )

    if results:
        _, _, method, temp, best, _, _, _ = results[0]
        print(f"\n最佳方案 {method} T={temp} 逐样本（阈值 {best['threshold']}）:")
        for sample, pred in zip(samples, best["predicted"]):
            true = sample["matches"]
            ok = "OK" if pred == true else "XX"
            print(f"  {ok} {sample['file']} true={sorted(true)} pred={sorted(pred)}")
        print("\n最佳方案逐格分数:")
        for sample, scores in zip(samples, score_cache[(method, temp)]):
            print(
                f"  {sample['file']} ({sample['prompt']}): "
                + " ".join(
                    f"{i}:{scores[i]:.3f}{'*' if i in sample['matches'] else ''}" for i in range(9)
                )
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())