#!/usr/bin/env python3
"""离线评测九宫格点选求解器（在 GitHub Actions 中运行）。

用法：
    python test_scripts/eval_nine.py --model clip-vit-base-patch32
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from nine_solver import NineSolver, MODEL_SPECS, _softmax, select_matches

ROOT = _REPO_ROOT
DATA_DIR = ROOT / "tests" / "samples" / "nine"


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
    raise ValueError(method)


def threshold_metrics(
    samples: list[dict], scores_list: list[np.ndarray], threshold: float, max_matches: int = 5
) -> dict:
    exact = 0
    tp = fp = fn = 0
    predicted_sets = []
    for sample, scores in zip(samples, scores_list):
        true = sample["matches"]
        pred = set(select_matches(scores, threshold, max_matches=max_matches))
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
        "max_matches": max_matches,
        "exact": exact,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "avg_clicks": sum(len(p) for p in predicted_sets) / len(predicted_sets) if predicted_sets else 0.0,
        "predicted": predicted_sets,
    }


def sweep_threshold(
    samples: list[dict], scores_list: list[np.ndarray], max_matches: int = 5
) -> dict:
    all_scores = sorted({round(float(v), 4) for scores in scores_list for v in scores})
    candidates = [round(all_scores[0] - 0.01, 4)] if all_scores else [0.0]
    for a, b in zip(all_scores, all_scores[1:]):
        candidates.append(round((a + b) / 2.0, 4))
    if all_scores:
        candidates.append(round(all_scores[-1] + 0.01, 4))
    best = None
    for th in candidates:
        m = threshold_metrics(samples, scores_list, th, max_matches=max_matches)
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



def relative_threshold_metrics(
    samples: list[dict], scores_list: list[np.ndarray], ratio: float, max_matches: int = 5
) -> dict:
    """按 max(score) 的相对比例选格，避免不同图片 softmax 置信度尺度差异。"""
    exact = 0
    tp = fp = fn = 0
    predicted_sets = []
    for sample, scores in zip(samples, scores_list):
        top = float(max(scores))
        th = top * ratio if top > 0 else ratio
        pred = set(select_matches(scores, th, max_matches=max_matches))
        predicted_sets.append(pred)
        true = sample["matches"]
        exact += int(pred == true)
        tp += len(pred & true)
        fp += len(pred - true)
        fn += len(true - pred)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "threshold": ratio,
        "max_matches": max_matches,
        "exact": exact,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "avg_clicks": sum(len(p) for p in predicted_sets) / len(predicted_sets) if predicted_sets else 0.0,
        "predicted": predicted_sets,
    }


def sweep_relative(
    samples: list[dict], scores_list: list[np.ndarray], max_matches: int = 5
) -> dict:
    ratios = {0.0}
    for scores in scores_list:
        top = float(max(scores))
        if top > 0:
            ratios.update(round(float(x) / top, 4) for x in scores)
    ratios = sorted(ratios)
    cands = [(ratios[i] + ratios[i + 1]) / 2 for i in range(len(ratios) - 1)]
    if ratios:
        cands.append(ratios[-1])
    best = None
    for ratio in sorted(set(round(x, 4) for x in cands)):
        m = relative_threshold_metrics(samples, scores_list, ratio, max_matches=max_matches)
        key = (m["exact"], round(m["f1"], 4), ratio)
        if best is None or key > best[0]:
            best = (key, m)
    return best[1]


def gap_select(scores: np.ndarray, max_matches: int = 5) -> set[int]:
    """按排序后相邻分数的最大断层决定点击数量（1~max_matches）。"""
    order = sorted(range(len(scores)), key=lambda i: float(scores[i]), reverse=True)
    vals = [float(scores[i]) for i in order]
    gaps = []
    for k in range(1, min(max_matches, len(scores) - 1) + 1):
        gaps.append((vals[k - 1] - vals[k], k))
    _, k = max(gaps)
    return set(order[:k])


def gap_metrics(
    samples: list[dict], scores_list: list[np.ndarray], max_matches: int = 5
) -> dict:
    exact = 0
    tp = fp = fn = 0
    predicted_sets = []
    for sample, scores in zip(samples, scores_list):
        pred = gap_select(scores, max_matches=max_matches)
        predicted_sets.append(pred)
        true = sample["matches"]
        exact += int(pred == true)
        tp += len(pred & true)
        fp += len(pred - true)
        fn += len(true - pred)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "threshold": None,
        "max_matches": max_matches,
        "exact": exact,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "avg_clicks": sum(len(p) for p in predicted_sets) / len(predicted_sets) if predicted_sets else 0.0,
        "predicted": predicted_sets,
    }



def template_experiment(solver: NineSolver, samples: list[dict], encoded_list: list[dict]) -> None:
    """比较不同提示图标文本模板对零样本分类/匹配效果的影响。"""
    templates = [
        ("line_icon", "a black and white line drawing icon of a {}."),
        ("line_drawing", "a black and white line drawing of a {}."),
        ("simple_line", "a simple line drawing of a {}."),
        ("simple_icon", "a simple black and white icon of a {}."),
        ("photo", "a photo of a {}."),
        ("clipart", "a clipart of a {}."),
    ]
    embeds = []
    for name, tpl in templates:
        if tpl == solver.backbone.spec["icon_template"]:
            emb = solver._text_icon
        else:
            print(f"编码模板 {name}: {tpl!r} ...", flush=True)
            emb = solver.backbone.embed_texts([tpl.format(x) for x in solver.labels])
        embeds.append((name, emb))
        # 看 prompt 的 top5 标签是否包含人工目标词
        hit = 0
        for sample, enc in zip(samples, encoded_list):
            probs = _softmax((emb @ enc["vis_prompt"]) * 100.0)
            top = [solver.labels[j].lower() for j in np.argsort(-probs)[:5]]
            target = sample["prompt"].lower()
            hit += int(any(target in x or x in target for x in top))
        print(f"  {name} prompt top5 命中目标词: {hit}/{len(samples)}")
        for sample, enc in zip(samples, encoded_list):
            probs = _softmax((emb @ enc["vis_prompt"]) * 100.0)
            top = [solver.labels[j] for j in np.argsort(-probs)[:5]]
            print(f"    {sample['file']} ({sample['prompt']}): {', '.join(top)}")
        sl = []
        for enc in encoded_list:
            prompt_cos = emb @ enc["vis_prompt"]
            prompt_p = _softmax(prompt_cos * 100.0)
            cell_p = _softmax(enc["cell_cos"] * 100.0, axis=1)
            sl.append(cell_p @ prompt_p)
        print("    dot T=100 固定相对阈值 exact: " + " ".join(
            f"{r}:{relative_threshold_metrics(samples, sl, r, max_matches=solver.max_matches)['exact']}/{len(samples)}"
            for r in (0.1, 0.2, 0.3, 0.4, 0.5)
        ))
        best_rel = sweep_relative(samples, sl, max_matches=solver.max_matches)
        best_abs = sweep_threshold(samples, sl, max_matches=solver.max_matches)
        print(f"    best rel exact={best_rel['exact']}/{len(samples)}@{best_rel['threshold']} F1={best_rel['f1']:.3f}; abs exact={best_abs['exact']}/{len(samples)}@{best_abs['threshold']} F1={best_abs['f1']:.3f}")

    # 平均全部/部分模板再匹配
    for subset in (("line_icon", "line_drawing", "simple_line", "simple_icon", "photo", "clipart"),
                   ("line_icon", "simple_line", "photo"),
                   ("line_icon", "line_drawing", "photo")):
        arr = np.stack([dict(embeds)[n] for n in subset]).mean(axis=0)
        arr = arr / np.maximum(np.linalg.norm(arr, axis=1, keepdims=True), 1e-12)
        sl = []
        for enc in encoded_list:
            prompt_cos = arr @ enc["vis_prompt"]
            prompt_p = _softmax(prompt_cos * 100.0)
            cell_p = _softmax(enc["cell_cos"] * 100.0, axis=1)
            sl.append(cell_p @ prompt_p)
        print(f"\n平均模板 {subset} dot T=100 固定相对阈值 exact: " + " ".join(
            f"{r}:{relative_threshold_metrics(samples, sl, r, max_matches=solver.max_matches)['exact']}/{len(samples)}"
            for r in (0.1, 0.2, 0.3, 0.4, 0.5)
        ))
        rel = sweep_relative(samples, sl, max_matches=solver.max_matches)
        print(f"  best rel exact={rel['exact']}/{len(samples)}@{rel['threshold']} F1={rel['f1']:.3f}")


def _cells_text(cells) -> str:
    return "[" + ", ".join(str(x) for x in sorted(cells)) + "]"


def _threshold_label(mode: str, threshold) -> str:
    if mode in ("abs", "absolute"):
        return f"`absolute` {threshold}"
    if mode in ("rel", "relative_max"):
        return f"`relative_max` {threshold}"
    return "`gap` 断层选格"


def build_summary_markdown(
    model: str,
    samples: list[dict],
    solver: NineSolver,
    production: dict,
    results: list[tuple],
) -> str:
    n_samples = len(samples)
    total_cells = sum(len(s["matches"]) for s in samples)
    lines = [
        "## 九宫格离线评测摘要",
        "",
        f"- **模型**：`{model}`",
        f"- **样本**：{n_samples} 张 / {total_cells} 个正确格子",
        f"- **评测配置**：`{solver.method}` T={solver.temperature:g}，最多 {solver.max_matches} 格",
        "",
        "| 方案 | 选格规则 | 精确匹配 | P | R | F1 | 平均点击 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| 当前默认规则 | {_threshold_label(solver.threshold_mode, solver.threshold)} | "
            f"{production['exact']}/{n_samples} | {production['precision']:.3f} | "
            f"{production['recall']:.3f} | {production['f1']:.3f} | {production['avg_clicks']:.2f} |"
        ),
    ]

    best_predicted = None
    if results:
        exact, f1, method, temp, best, exact_k, hit, total, mode, _, _, _ = results[0]
        lines.append(
            f"| 全局最佳方案 | `{method}` T={temp:g}，{_threshold_label(mode, best['threshold'])} | "
            f"{exact}/{n_samples} | {best['precision']:.3f} | {best['recall']:.3f} | "
            f"{f1:.3f} | {best['avg_clicks']:.2f} |"
        )
        lines.extend([
            "",
            f"- **最佳方案 TopK**：TopK 至少含全部正确格 {exact_k}/{n_samples}，单元格命中 {hit}/{total}",
        ])
        best_predicted = best["predicted"]

    def append_failures(title: str, predicted_sets: list[set[int]]) -> None:
        rows = []
        for sample, pred in zip(samples, predicted_sets):
            if set(pred) != sample["matches"]:
                rows.append(
                    f"| `{sample['file']}` | {_cells_text(sample['matches'])} | {_cells_text(pred)} |"
                )
        lines.extend(["", f"### {title}（{len(rows)} 张）", ""])
        if rows:
            lines.extend(["| 样本 | 正确答案 | 预测 |", "| --- | --- | --- |", *rows])
        else:
            lines.append("全部匹配。")

    append_failures("当前默认规则未完全匹配", production["predicted"])
    if best_predicted is not None:
        append_failures("全局最佳方案未完全匹配", best_predicted)
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="clip-vit-base-patch32", choices=sorted(MODEL_SPECS))
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--data-dir", default=str(DATA_DIR))
    parser.add_argument("--single", default="", help="只评测指定分数方法，例如 hist:50")
    parser.add_argument("--template-exp", action="store_true", help="比较提示图标文本模板")
    parser.add_argument(
        "--summary-file",
        default="",
        help="将 Markdown 评测摘要写入指定文件（供 CI 写入 GITHUB_STEP_SUMMARY）",
    )
    args = parser.parse_args()

    model_dir = args.model_dir or str(Path.home() / ".cache" / "nine-models" / args.model)
    samples = load_samples(Path(args.data_dir))
    print(f"模型: {args.model}  目录: {model_dir}  样本数: {len(samples)}")
    solver = NineSolver(model_name=args.model, model_dir=model_dir, auto_download=True)
    print(
        f"标签数: {len(solver.labels)}  文本模板: "
        f"{solver.backbone.spec['photo_template']!r} / {solver.backbone.spec['icon_template']!r}"
    )

    encoded_list = []
    for sample in samples:
        try:
            enc = solver.encode_nine(sample["path"].read_bytes())
        except Exception as exc:
            print(f"!! 解析失败 {sample['file']}: {type(exc).__name__}: {exc}")
            raise
        encoded_list.append(enc)

    if args.template_exp:
        template_experiment(solver, samples, encoded_list)
        return 0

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
        for method in ("hist", "dot"):
            for temp in (10.0, 20.0, 30.0, 50.0, 75.0, 100.0, 150.0, 200.0):
                variants.append((method, temp))
        variants.append(("direct", 10.0))

    results = []
    score_cache: dict[tuple[str, float], list[np.ndarray]] = {}
    n_samples = len(samples)
    max_matches = solver.max_matches
    print("\n================ 评测结果 ================")
    for method, temp in variants:
        scores_list = [compute_scores(enc, method, temp) for enc in encoded_list]
        score_cache[(method, temp)] = scores_list
        best = sweep_threshold(samples, scores_list, max_matches=max_matches)
        exact_k, hit, total = topk_metrics(samples, scores_list)
        rel = sweep_relative(samples, scores_list, max_matches=max_matches)
        gap = gap_metrics(samples, scores_list, max_matches=max_matches)
        pick_key = max(
            [("abs", best), ("rel", rel), ("gap", gap)],
            key=lambda kv: (kv[1]["exact"], round(kv[1]["f1"], 4)),
        )
        mode, pick = pick_key
        results.append((pick["exact"], pick["f1"], method, temp, pick, exact_k, hit, total, mode, best, rel, gap))
        print(
            f"{method:<6} T={temp:<5}  "
            f"abs_thr={best['threshold']:<7} exact={best['exact']}/{n_samples} F1={best['f1']:.3f} | "
            f"rel_thr={rel['threshold']:<5} exact={rel['exact']}/{n_samples} F1={rel['f1']:.3f} | "
            f"gap exact={gap['exact']}/{n_samples} F1={gap['f1']:.3f} | "
            f"topK_exact={exact_k}/{n_samples} hit={hit}/{total}"
        )

    results.sort(key=lambda x: (x[0], x[1]), reverse=True)
    print("\n按 exact / F1 排序前 5:")
    for exact, f1, method, temp, best, exact_k, hit, total, mode, abs_m, rel_m, gap_m in results[:8]:
        print(
            f"  {method} T={temp} [{mode}]: exact={exact}/{n_samples} F1={f1:.3f} "
            f"abs={abs_m['exact']}/{n_samples}@{abs_m['threshold']} rel={rel_m['exact']}/{n_samples}@{rel_m['threshold']} "
            f"gap={gap_m['exact']}/{n_samples} topK_exact={exact_k}/{n_samples} hit={hit}/{total}"
        )

    calibration_key = variants[0] if args.single else (solver.method, solver.temperature)
    calibration_scores = score_cache.get(calibration_key)
    if calibration_scores is None:
        calibration_scores = [compute_scores(enc, *calibration_key) for enc in encoded_list]
    calibration_method, calibration_temp = calibration_key
    print(
        f"\n================ 选格规则校准（{calibration_method} T={calibration_temp:g}，最多 5 格） ================"
    )
    for cap in (4, 5):
        abs_best = sweep_threshold(samples, calibration_scores, max_matches=cap)
        print(
            f"max={cap} absolute={abs_best['threshold']}: exact={abs_best['exact']}/{n_samples} "
            f"P={abs_best['precision']:.3f} R={abs_best['recall']:.3f} F1={abs_best['f1']:.3f} avg_clicks={abs_best['avg_clicks']:.2f}"
        )
        for ratio in (0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6):
            m = relative_threshold_metrics(samples, calibration_scores, ratio, max_matches=cap)
            print(
                f"max={cap} relative={ratio:.2f}: exact={m['exact']}/{n_samples} "
                f"P={m['precision']:.3f} R={m['recall']:.3f} F1={m['f1']:.3f} avg_clicks={m['avg_clicks']:.2f}"
            )
        gm = gap_metrics(samples, calibration_scores, max_matches=cap)
        print(
            f"max={cap} gap: exact={gm['exact']}/{n_samples} "
            f"P={gm['precision']:.3f} R={gm['recall']:.3f} F1={gm['f1']:.3f} avg_clicks={gm['avg_clicks']:.2f}"
        )
    if solver.threshold_mode == "relative_max":
        production = relative_threshold_metrics(
            samples, calibration_scores, solver.threshold, max_matches=solver.max_matches
        )
    else:
        production = threshold_metrics(
            samples, calibration_scores, solver.threshold, max_matches=solver.max_matches
        )
    print(
        f"当前规则: mode={solver.threshold_mode} threshold={solver.threshold} "
        f"max_matches={solver.max_matches} -> exact={production['exact']}/{n_samples} "
        f"P={production['precision']:.3f} R={production['recall']:.3f} F1={production['f1']:.3f} "
        f"avg_clicks={production['avg_clicks']:.2f}"
    )

    # 固定相对阈值敏感度 + 每个格子的相对分数（用于判断余量）
    for method, temp in (("dot", 75.0), ("dot", 100.0)):
        if (method, temp) not in score_cache:
            continue
        sl = score_cache[(method, temp)]
        print(f"\n固定相对阈值 exact（{method} T={temp}, max={max_matches}）: " + " ".join(
            f"{r}:{relative_threshold_metrics(samples, sl, r, max_matches=max_matches)['exact']}/{n_samples}"
            for r in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
        ))
        print(f"逐格相对分数（{method} T={temp}，*=正确）:")
        for sample, scores in zip(samples, sl):
            top = float(max(scores)) or 1.0
            print("  " + sample["file"] + ": " + " ".join(
                f"{i}:{float(scores[i])/top:.2f}{'*' if i in sample['matches'] else ''}" for i in range(9)
            ))

    if results:
        _, _, method, temp, best, _, _, _, mode, abs_m, rel_m, gap_m = results[0]
        print(f"\n最佳方案 {method} T={temp} [{mode}] 逐样本:")
        for sample, pred, pred_abs, pred_rel, pred_gap in zip(samples, best["predicted"], abs_m["predicted"], rel_m["predicted"], gap_m["predicted"]):
            true = sample["matches"]
            print(
                f"  {sample['file']} true={sorted(true)} pick={sorted(pred)} "
                f"abs={sorted(pred_abs)} rel={sorted(pred_rel)} gap={sorted(pred_gap)}"
            )
        print("\n最佳方案逐格分数:")
        for sample, scores in zip(samples, score_cache[(method, temp)]):
            print(
                f"  {sample['file']} ({sample['prompt']}): "
                + " ".join(
                    f"{i}:{scores[i]:.3f}{'*' if i in sample['matches'] else ''}" for i in range(9)
                )
            )
    if args.summary_file and results:
        summary = build_summary_markdown(args.model, samples, solver, production, results)
        summary_path = Path(args.summary_file)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(summary, encoding="utf-8")
        print(f"\n摘要已写入: {summary_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())