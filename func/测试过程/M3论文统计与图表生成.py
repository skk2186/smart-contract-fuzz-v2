#!/usr/bin/env python3
"""M3-Batch 4: 论文全量统计显著性检验（McNemar / Fisher / Wilcoxon / A12）、LaTeX 三线表与矢量 SVG 图表生成。"""

from __future__ import annotations

import json
import math
import statistics
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
M3_DIR = ROOT / "deepseek/结果/M3论文正式实验"
OUT_DIR = M3_DIR / "论文图表与统计"

BATCH1_PATH = M3_DIR / "batch1_48targets_summary.json"
BATCH2_PATH = M3_DIR / "batch2_52real_summary.json"
BATCH3_PATH = M3_DIR / "Medusa跨引擎对比/batch3_medusa_48targets_summary.json"


# ---------- Pure-Python Exact Statistical Tests ----------

def mcnemar_exact_p(b: int, c: int) -> float:
    """Two-sided exact McNemar test p-value from discordant pairs (b: A wins, c: B wins)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def fisher_exact_two_sided_p(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher's exact test p-value for 2x2 contingency table [[a, b], [c, d]]."""
    r1, r2 = a + b, c + d
    c1, n = a + c, a + b + c + d
    if n == 0:
        return 1.0

    def hyper(x: int) -> float:
        return (math.comb(r1, x) * math.comb(r2, c1 - x)) / math.comb(n, c1)

    p_obs = hyper(a)
    lo = max(0, c1 - r2)
    hi = min(r1, c1)
    p_sum = 0.0
    for x in range(lo, hi + 1):
        px = hyper(x)
        if px <= p_obs + 1e-12:
            p_sum += px
    return min(1.0, p_sum)


def vargha_delaney_a12(xs: list[float], ys: list[float]) -> float | None:
    """Vargha-Delaney A12 effect size: P(X > Y) + 0.5 * P(X == Y)."""
    if not xs or not ys:
        return None
    gt = 0.0
    for x in xs:
        for y in ys:
            if x > y:
                gt += 1.0
            elif x == y:
                gt += 0.5
    return round(gt / (len(xs) * len(ys)), 4)


def wilcoxon_signed_rank_p(diffs: list[float]) -> tuple[float | None, float | None]:
    """Two-sided normal-approximation Wilcoxon signed-rank test (with continuity correction) on paired diffs."""
    nz = [d for d in diffs if abs(d) > 1e-12]
    n = len(nz)
    if n < 3:
        return None, None
    ranked = sorted((abs(d), 1 if d > 0 else -1) for d in nz)
    # Assign average ranks for ties
    w_pos = 0.0
    w_neg = 0.0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(ranked[j + 1][0] - ranked[i][0]) <= 1e-12:
            j += 1
        avg_rank = (i + 1 + j + 1) / 2.0
        for k in range(i, j + 1):
            if ranked[k][1] > 0:
                w_pos += avg_rank
            else:
                w_neg += avg_rank
        i = j + 1
    w = min(w_pos, w_neg)
    mean_w = n * (n + 1) / 4.0
    sd_w = math.sqrt(n * (n + 1) * (2 * n + 1) / 24.0)
    if sd_w == 0:
        return w, 1.0
    z = (abs(w - mean_w) - 0.5) / sd_w
    p = math.erfc(max(0.0, z) / math.sqrt(2.0))
    return round(w, 2), p


def fmt_p(p: float | None) -> str:
    if p is None:
        return "N/A"
    if p < 1e-4:
        return f"{p:.2e} (***)"
    if p < 0.001:
        return f"{p:.4f} (***)"
    if p < 0.01:
        return f"{p:.4f} (**)"
    if p < 0.05:
        return f"{p:.4f} (*)"
    return f"{p:.4f} (ns)"


# ---------- Publication-Grade SVG Generators ----------

def _svg_header(w: int, h: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<style>',
        '  .bg { fill: #ffffff; }',
        '  .title { font-family: "Segoe UI", Arial, sans-serif; font-size: 16px; font-weight: 700; fill: #1a202c; }',
        '  .subtitle { font-family: "Segoe UI", Arial, sans-serif; font-size: 12px; fill: #4a5568; }',
        '  .axis { stroke: #2d3748; stroke-width: 1.2; }',
        '  .grid { stroke: #e2e8f0; stroke-width: 1; stroke-dasharray: 3,3; }',
        '  .tick { font-family: "Segoe UI", Arial, sans-serif; font-size: 11px; fill: #4a5568; }',
        '  .val { font-family: "Segoe UI", Arial, sans-serif; font-size: 11px; font-weight: 600; fill: #1a202c; }',
        '  .legend { font-family: "Segoe UI", Arial, sans-serif; font-size: 11.5px; fill: #2d3748; }',
        '</style>',
        f'<rect class="bg" width="{w}" height="{h}" rx="6"/>',
        f'<text class="title" x="{w // 2}" y="28" text-anchor="middle">{title}</text>',
    ]


def render_fig1_ablation(b1_stats: dict[str, Any], out_path: Path) -> None:
    """Grouped bar chart: RQ1 & RQ3 Falsification Rate (Any-Seed vs All-3-Seed) across 4 arms."""
    w, h = 760, 420
    lines = _svg_header(w, h, "RQ1 & RQ3: Counterexample Detection Rate Across 48 Benchmark Targets (3 Paired Seeds)")
    lines.append(f'<text class="subtitle" x="{w // 2}" y="47" text-anchor="middle">Echidna 2.3.2 (50,000 txs / 60s) — Monotonic Ablation Progression</text>')

    arms = [
        ("native", "Native Echidna"),
        ("oneshot", "One-Shot LLM"),
        ("stage1_only", "Stage1-Only (No S2)"),
        ("hybrid", "Hybrid (Ours Full)"),
    ]
    left, right, top, bottom = 75, 40, 82, 70
    plot_w = w - left - right
    plot_h = h - top - bottom

    # Y-axis grid (0% to 100%)
    for pct in range(0, 101, 20):
        y = top + plot_h * (1 - pct / 100.0)
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}"/>')
        lines.append(f'<text class="tick" x="{left - 10}" y="{y + 4:.1f}" text-anchor="end">{pct}%</text>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}"/>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{w - right}" y2="{top + plot_h}"/>')
    lines.append(f'<text class="tick" x="22" y="{top + plot_h / 2:.1f}" text-anchor="middle" transform="rotate(-90 22 {top + plot_h / 2:.1f})">Falsification Rate (%)</text>')

    group_w = plot_w / len(arms)
    bar_w = 42
    colors = ("#4c78a8", "#f58518")  # Any-seed (blue), All-3-seed (orange)

    for idx, (arm_key, arm_label) in enumerate(arms):
        s = b1_stats["overall"][arm_key]
        any_pct = 100.0 * s["any_falsified"] / s["n"]
        all_pct = 100.0 * s["all3_falsified"] / s["n"]
        cx = left + group_w * (idx + 0.5)

        for b_idx, (pct, cnt, col) in enumerate([(any_pct, s["any_falsified"], colors[0]), (all_pct, s["all3_falsified"], colors[1])]):
            bx = cx - bar_w - 4 if b_idx == 0 else cx + 4
            bh = plot_h * (pct / 100.0)
            by = top + plot_h - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" fill="{col}" rx="3"/>')
            lines.append(f'<text class="val" x="{bx + bar_w / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle">{pct:.1f}% ({cnt})</text>')

        lines.append(f'<text class="legend" x="{cx:.1f}" y="{top + plot_h + 22}" text-anchor="middle" font-weight="600">{arm_label}</text>')
        lines.append(f'<text class="tick" x="{cx:.1f}" y="{top + plot_h + 38}" text-anchor="middle">Avg cost: ${s["avg_cost_usd"]:.4f}</text>')

    # Legend
    lx, ly = w - 260, 62
    lines.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" fill="{colors[0]}" rx="2"/>')
    lines.append(f'<text class="legend" x="{lx + 17}" y="{ly}">Any-Seed (≥1/3)</text>')
    lines.append(f'<rect x="{lx + 125}" y="{ly - 10}" width="12" height="12" fill="{colors[1]}" rx="2"/>')
    lines.append(f'<text class="legend" x="{lx + 142}" y="{ly}">All-3-Seeds (3/3)</text>')

    lines.append("</svg>")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def render_fig2_dual_engine(b1_stats: dict[str, Any], b3_stats: dict[str, Any], out_path: Path) -> None:
    """Grouped bar chart: RQ4 Cross-Engine Generalization (Echidna 2.3.2 & Medusa 1.5.1)."""
    w, h = 760, 400
    lines = _svg_header(w, h, "RQ4: Cross-Engine Generalization with Frozen Hybrid Seeds (Zero Extra LLM Cost)")
    lines.append(f'<text class="subtitle" x="{w // 2}" y="47" text-anchor="middle">Identical Seed Bank Evaluated on Both Echidna 2.3.2 and Medusa 1.5.1 Across 48 Targets</text>')

    categories = [
        ("Echidna (All 48, Any)", b1_stats["overall"]["native"]["any_falsified"], b1_stats["overall"]["hybrid"]["any_falsified"], 48),
        ("Echidna (All 48, 3/3)", b1_stats["overall"]["native"]["all3_falsified"], b1_stats["overall"]["hybrid"]["all3_falsified"], 48),
        ("Medusa (All 48)", b3_stats["overall"]["native"], b3_stats["overall"]["seeded"], 48),
        ("Medusa (A1: 42)", b3_stats["A1"]["native"], b3_stats["A1"]["seeded"], 42),
        ("Medusa (A2: 6)", b3_stats["A2"]["native"], b3_stats["A2"]["seeded"], 6),
    ]
    left, right, top, bottom = 70, 35, 84, 65
    plot_w = w - left - right
    plot_h = h - top - bottom

    for pct in range(0, 101, 20):
        y = top + plot_h * (1 - pct / 100.0)
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}"/>')
        lines.append(f'<text class="tick" x="{left - 10}" y="{y + 4:.1f}" text-anchor="end">{pct}%</text>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}"/>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{w - right}" y2="{top + plot_h}"/>')

    group_w = plot_w / len(categories)
    bar_w = 34
    col_nat, col_seed = "#94a3b8", "#0d9488"

    for idx, (label, nat_c, seed_c, denom) in enumerate(categories):
        cx = left + group_w * (idx + 0.5)
        for b_idx, (cnt, col) in enumerate([(nat_c, col_nat), (seed_c, col_seed)]):
            pct = 100.0 * cnt / denom
            bx = cx - bar_w - 3 if b_idx == 0 else cx + 3
            bh = plot_h * (pct / 100.0)
            by = top + plot_h - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" fill="{col}" rx="3"/>')
            lines.append(f'<text class="val" x="{bx + bar_w / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle">{pct:.1f}%</text>')
        lines.append(f'<text class="tick" x="{cx:.1f}" y="{top + plot_h + 20}" text-anchor="middle" font-weight="600">{label}</text>')
        lines.append(f'<text class="tick" x="{cx:.1f}" y="{top + plot_h + 36}" text-anchor="middle">{nat_c}/{denom} → {seed_c}/{denom}</text>')

    lx, ly = w - 260, 62
    lines.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" fill="{col_nat}" rx="2"/>')
    lines.append(f'<text class="legend" x="{lx + 17}" y="{ly}">Native Engine</text>')
    lines.append(f'<rect x="{lx + 115}" y="{ly - 10}" width="12" height="12" fill="{col_seed}" rx="2"/>')
    lines.append(f'<text class="legend" x="{lx + 132}" y="{ly}">+ Hybrid Seeds</text>')

    lines.append("</svg>")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def render_fig3_ttfb_speedup(speedups: list[dict[str, Any]], out_path: Path) -> None:
    """Horizontal bar chart of top TTFB speedups where both Native and Hybrid falsified."""
    top_rows = [r for r in speedups if r["speedup"] >= 1.15][:10]
    w, h = 760, max(300, 110 + len(top_rows) * 34)
    lines = _svg_header(w, h, "TTFB Speedup on Multi-Transaction Targets Falsified by Both Native & Hybrid")
    lines.append(f'<text class="subtitle" x="{w // 2}" y="47" text-anchor="middle">Median Time-to-First-Bug Ratio (Native Echidna / Hybrid Echidna, 3 Paired Seeds)</text>')

    left, right, top, bottom = 215, 115, 76, 45
    plot_w = w - left - right
    max_val = max((r["speedup"] for r in top_rows), default=10.0)
    axis_max = math.ceil(max_val / 5.0) * 5.0

    for tick in range(0, int(axis_max) + 1, max(5, int(axis_max // 5))):
        x = left + plot_w * (tick / axis_max)
        lines.append(f'<line class="grid" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{h - bottom}"/>')
        lines.append(f'<text class="tick" x="{x:.1f}" y="{h - bottom + 18}" text-anchor="middle">{tick}x</text>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{h - bottom}"/>')
    lines.append(f'<line class="axis" x1="{left}" y1="{h - bottom}" x2="{w - right}" y2="{h - bottom}"/>')

    for idx, r in enumerate(top_rows):
        y = top + idx * 34 + 6
        bw = plot_w * (r["speedup"] / axis_max)
        lines.append(f'<text class="legend" x="{left - 10}" y="{y + 15}" text-anchor="end">{r["project"]}</text>')
        lines.append(f'<rect x="{left}" y="{y}" width="{bw:.1f}" height="22" fill="#2563eb" rx="3"/>')
        lines.append(
            f'<text class="val" x="{left + bw + 8:.1f}" y="{y + 15}">'
            f'{r["speedup"]:.2f}x ({r["native_ttfb"]:.2f}s → {r["hybrid_ttfb"]:.2f}s)</text>'
        )

    lines.append("</svg>")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def render_fig4_real_protocols(b2_by_proj: dict[str, Any], out_path: Path) -> None:
    """Grouped bar chart: RQ2 Real Multi-Contract Protocol Seed-Only LCOV Line Coverage (One-Shot vs Hybrid)."""
    projs = sorted(b2_by_proj.keys())
    w, h = 760, 400
    lines = _svg_header(w, h, "RQ2: Real-World Multi-Contract Protocols — Cold-Start Seed-Only LCOV Coverage")
    lines.append(f'<text class="subtitle" x="{w // 2}" y="47" text-anchor="middle">Mean Seed-Only LCOV Line Coverage (%) at t=0 (testLimit=0) Across 52 Native Properties</text>')

    left, right, top, bottom = 70, 35, 84, 65
    plot_w = w - left - right
    plot_h = h - top - bottom

    for pct in range(0, 101, 20):
        y = top + plot_h * (1 - pct / 100.0)
        lines.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}"/>')
        lines.append(f'<text class="tick" x="{left - 10}" y="{y + 4:.1f}" text-anchor="end">{pct}%</text>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}"/>')
    lines.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{w - right}" y2="{top + plot_h}"/>')

    group_w = plot_w / max(1, len(projs))
    bar_w = 30
    col_1s, col_hyb = "#f59e0b", "#10b981"

    for idx, proj in enumerate(projs):
        st = b2_by_proj[proj]
        cx = left + group_w * (idx + 0.5)
        for b_idx, (pct, col) in enumerate([(st["oneshot_so_lcov_pct"], col_1s), (st["hybrid_so_lcov_pct"], col_hyb)]):
            val = pct or 0.0
            bx = cx - bar_w - 3 if b_idx == 0 else cx + 3
            bh = plot_h * (val / 100.0)
            by = top + plot_h - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" fill="{col}" rx="3"/>')
            lines.append(f'<text class="val" x="{bx + bar_w / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle">{val:.1f}%</text>')
        lines.append(f'<text class="tick" x="{cx:.1f}" y="{top + plot_h + 20}" text-anchor="middle" font-weight="600">{proj}</text>')
        lines.append(f'<text class="tick" x="{cx:.1f}" y="{top + plot_h + 36}" text-anchor="middle">N={st["n"]}</text>')

    lx, ly = w - 260, 62
    lines.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" fill="{col_1s}" rx="2"/>')
    lines.append(f'<text class="legend" x="{lx + 17}" y="{ly}">One-Shot LLM</text>')
    lines.append(f'<rect x="{lx + 115}" y="{ly - 10}" width="12" height="12" fill="{col_hyb}" rx="2"/>')
    lines.append(f'<text class="legend" x="{lx + 132}" y="{ly}">Hybrid (Ours)</text>')

    lines.append("</svg>")
    out_path.write_text("\n".join(lines), encoding="utf-8")


# ---------- Main Aggregation ----------

def analyze_batch1() -> dict[str, Any]:
    data = json.loads(BATCH1_PATH.read_text(encoding="utf-8"))
    rows = data["results"]
    by_task: dict[str, dict[str, Any]] = defaultdict(dict)
    by_arm: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_group_arm: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_task[r["global_task_id"]][r["arm"]] = r
        by_arm[r["arm"]].append(r)
        by_group_arm[(r["group"], r["arm"])].append(r)

    def _agg(items: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(items)
        any_f = sum(1 for x in items if x["echidna_fuzz_any_falsified"])
        all3 = sum(1 for x in items if x["echidna_fuzz_all_falsified"])
        runs_f = sum(x["echidna_fuzz_falsified_runs"] for x in items)
        runs_t = sum(x["echidna_fuzz_total_runs"] for x in items)
        anvil = sum(1 for x in items if x["anvil_counterexample"])
        so = sum(1 for x in items if x["echidna_seed_only_falsified"])
        valid_t = sum(1 for x in items if x["valid_seed_count"] > 0)
        ttfbs = [x["echidna_fuzz_median_ttfb"] for x in items if x["echidna_fuzz_median_ttfb"] is not None]
        cost = float(sum((Decimal(str(x["api_usage"].get("estimated_cost_usd_offpeak", "0"))) for x in items), Decimal(0)))
        toks = sum(int(x["api_usage"].get("total_tokens", 0)) for x in items)
        return {
            "n": n,
            "any_falsified": any_f,
            "any_rate": round(100.0 * any_f / n, 1) if n else 0.0,
            "all3_falsified": all3,
            "all3_rate": round(100.0 * all3 / n, 1) if n else 0.0,
            "falsified_runs": runs_f,
            "total_runs": runs_t,
            "anvil_ce": anvil,
            "seed_only_ce": so,
            "valid_seed_targets": valid_t,
            "median_ttfb": round(statistics.median(ttfbs), 3) if ttfbs else None,
            "median_gen_seconds": round(statistics.median([x["seed_gen_seconds"] for x in items]), 2) if n else 0.0,
            "total_tokens": toks,
            "total_cost_usd": round(cost, 4),
            "avg_cost_usd": round(cost / n, 4) if n else 0.0,
        }

    overall = {arm: _agg(by_arm[arm]) for arm in ["native", "oneshot", "stage1_only", "hybrid"]}
    a1 = {arm: _agg(by_group_arm[("A1_PublicClassic", arm)]) for arm in ["native", "oneshot", "stage1_only", "hybrid"]}
    a2 = {arm: _agg(by_group_arm[("A2_DeFiStateful", arm)]) for arm in ["native", "oneshot", "no_layer1", "stage1_only", "hybrid"]}

    # Statistical tests (McNemar paired + Fisher exact)
    def paired_binary_test(arm_a: str, arm_b: str, field: str) -> dict[str, Any]:
        a_only = b_only = both = neither = 0
        for tid, m in by_task.items():
            va = bool(m[arm_a][field])
            vb = bool(m[arm_b][field])
            if va and vb:
                both += 1
            elif va and not vb:
                a_only += 1
            elif not va and vb:
                b_only += 1
            else:
                neither += 1
        n = len(by_task)
        tot_a = both + a_only
        tot_b = both + b_only
        return {
            "comparison": f"{arm_a} vs {arm_b} ({field})",
            "a_wins_only": a_only,
            "b_wins_only": b_only,
            "both": both,
            "neither": neither,
            "mcnemar_p": mcnemar_exact_p(a_only, b_only),
            "fisher_p": fisher_exact_two_sided_p(tot_a, n - tot_a, tot_b, n - tot_b),
        }

    tests = [
        paired_binary_test("hybrid", "native", "echidna_fuzz_any_falsified"),
        paired_binary_test("hybrid", "native", "echidna_fuzz_all_falsified"),
        paired_binary_test("hybrid", "oneshot", "echidna_fuzz_any_falsified"),
        paired_binary_test("hybrid", "oneshot", "echidna_fuzz_all_falsified"),
        paired_binary_test("stage1_only", "oneshot", "echidna_fuzz_any_falsified"),
        paired_binary_test("stage1_only", "native", "echidna_fuzz_all_falsified"),
        paired_binary_test("hybrid", "stage1_only", "anvil_counterexample"),
    ]

    # Paired TTFB Wilcoxon test
    speedups = []
    nat_ttfbs, hyb_ttfbs, diffs = [], [], []
    for tid, m in sorted(by_task.items()):
        nr, hr = m["native"], m["hybrid"]
        if nr["echidna_fuzz_any_falsified"] and hr["echidna_fuzz_any_falsified"]:
            nt, ht = nr["echidna_fuzz_median_ttfb"], hr["echidna_fuzz_median_ttfb"]
            if nt and ht and ht > 0:
                nat_ttfbs.append(nt)
                hyb_ttfbs.append(ht)
                diffs.append(nt - ht)
                speedups.append({
                    "task_id": tid,
                    "project": nr["project"],
                    "native_ttfb": nt,
                    "hybrid_ttfb": ht,
                    "speedup": round(nt / ht, 2),
                })
    speedups.sort(key=lambda x: x["speedup"], reverse=True)
    w_stat, w_p = wilcoxon_signed_rank_p(diffs)
    a12_ttfb = vargha_delaney_a12(nat_ttfbs, hyb_ttfbs)
    disagreements = sum(1 for r in rows if r["anvil_counterexample"] != r["echidna_seed_only_falsified"])

    return {
        "overall": overall,
        "A1": a1,
        "A2": a2,
        "tests": tests,
        "paired_ttfb": {
            "n": len(speedups),
            "median_native_s": round(statistics.median(nat_ttfbs), 3) if nat_ttfbs else None,
            "median_hybrid_s": round(statistics.median(hyb_ttfbs), 3) if hyb_ttfbs else None,
            "mean_native_s": round(statistics.mean(nat_ttfbs), 3) if nat_ttfbs else None,
            "mean_hybrid_s": round(statistics.mean(hyb_ttfbs), 3) if hyb_ttfbs else None,
            "wilcoxon_W": w_stat,
            "wilcoxon_p": w_p,
            "vargha_delaney_A12": a12_ttfb,
            "top_speedups": speedups,
        },
        "anvil_echidna_disagreements": disagreements,
    }


def analyze_batch3() -> dict[str, Any]:
    data = json.loads(BATCH3_PATH.read_text(encoding="utf-8"))
    rows = data["results"]
    a_only = b_only = both = neither = 0
    g_counts = {"overall": {"n": 0, "native": 0, "seeded": 0}, "A1": {"n": 0, "native": 0, "seeded": 0}, "A2": {"n": 0, "native": 0, "seeded": 0}}
    for r in rows:
        nf = bool(r["native_medusa"]["falsified"])
        sf = bool(r["seeded_medusa"]["falsified"])
        gk = "A1" if r["group"] == "A1_PublicClassic" else "A2"
        for k in ("overall", gk):
            g_counts[k]["n"] += 1
            g_counts[k]["native"] += int(nf)
            g_counts[k]["seeded"] += int(sf)
        if sf and nf:
            both += 1
        elif sf and not nf:
            a_only += 1
        elif not sf and nf:
            b_only += 1
        else:
            neither += 1
    n = len(rows)
    return {
        **g_counts,
        "seeded_wins_only": a_only,
        "native_wins_only": b_only,
        "mcnemar_p": mcnemar_exact_p(a_only, b_only),
        "fisher_p": fisher_exact_two_sided_p(both + a_only, n - (both + a_only), both + b_only, n - (both + b_only)),
    }


def analyze_batch2() -> dict[str, Any] | None:
    if not BATCH2_PATH.is_file():
        return None
    data = json.loads(BATCH2_PATH.read_text(encoding="utf-8"))
    rows = data["results"]
    by_task: dict[str, dict[str, Any]] = defaultdict(dict)
    by_proj_arm: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    by_arm: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_task[r["global_task_id"]][r["arm"]] = r
        by_proj_arm[(r["project"], r["arm"])].append(r)
        by_arm[r["arm"]].append(r)

    def _so_pct(r: dict[str, Any]) -> float:
        so = r.get("echidna_seed_only") or {}
        hit, found = so.get("lcov_lines_hit"), so.get("lcov_lines_found")
        if hit is not None and found:
            return 100.0 * hit / found
        return 0.0

    def _so_instr(r: dict[str, Any]) -> float:
        return float(r.get("echidna_seed_only_instructions") or 0.0)

    arm_summary = {}
    for arm in ["native", "oneshot", "hybrid"]:
        items = by_arm[arm]
        n = len(items)
        if not n:
            continue
        valid_t = sum(1 for x in items if x["valid_seed_count"] > 0)
        tot_seeds = sum(x["valid_seed_count"] for x in items)
        any_f = sum(1 for x in items if x["echidna_fuzz_any_falsified"])
        so_instrs = [_so_instr(x) for x in items]
        so_pcts = [_so_pct(x) for x in items]
        fuzz_instrs = [x["echidna_fuzz_mean_instructions"] for x in items if x["echidna_fuzz_mean_instructions"] is not None]
        fuzz_pcts = [x["echidna_fuzz_mean_lcov_pct"] for x in items if x["echidna_fuzz_mean_lcov_pct"] is not None]
        cost = float(sum((Decimal(str(x["api_usage"].get("estimated_cost_usd_offpeak", "0"))) for x in items), Decimal(0)))
        arm_summary[arm] = {
            "n": n,
            "valid_seed_targets": valid_t,
            "valid_seed_rate": round(100.0 * valid_t / n, 1),
            "mean_valid_seeds": round(tot_seeds / n, 2),
            "falsified_targets": any_f,
            "mean_so_instr": round(statistics.mean(so_instrs), 1),
            "mean_so_lcov_pct": round(statistics.mean(so_pcts), 2),
            "mean_fuzz_instr": round(statistics.mean(fuzz_instrs), 1) if fuzz_instrs else None,
            "mean_fuzz_lcov_pct": round(statistics.mean(fuzz_pcts), 2) if fuzz_pcts else None,
            "total_cost_usd": round(cost, 4),
            "avg_cost_usd": round(cost / n, 4),
        }

    # Per-project summary
    projects = sorted({r["project"] for r in rows})
    by_proj = {}
    for p in projects:
        o_items = by_proj_arm[(p, "oneshot")]
        h_items = by_proj_arm[(p, "hybrid")]
        n_items = by_proj_arm[(p, "native")]
        by_proj[p] = {
            "n": len(n_items),
            "oneshot_valid_targets": sum(1 for x in o_items if x["valid_seed_count"] > 0),
            "hybrid_valid_targets": sum(1 for x in h_items if x["valid_seed_count"] > 0),
            "oneshot_so_instr": round(statistics.mean([_so_instr(x) for x in o_items]), 1) if o_items else 0.0,
            "hybrid_so_instr": round(statistics.mean([_so_instr(x) for x in h_items]), 1) if h_items else 0.0,
            "oneshot_so_lcov_pct": round(statistics.mean([_so_pct(x) for x in o_items]), 2) if o_items else 0.0,
            "hybrid_so_lcov_pct": round(statistics.mean([_so_pct(x) for x in h_items]), 2) if h_items else 0.0,
            "native_fuzz_instr": round(statistics.mean([x["echidna_fuzz_mean_instructions"] for x in n_items if x["echidna_fuzz_mean_instructions"]]), 1) if n_items else 0.0,
            "hybrid_fuzz_instr": round(statistics.mean([x["echidna_fuzz_mean_instructions"] for x in h_items if x["echidna_fuzz_mean_instructions"]]), 1) if h_items else 0.0,
        }

    # Paired Wilcoxon on seed-only instructions & LCOV% (Hybrid vs One-Shot)
    so_instr_diffs = []
    so_pct_diffs = []
    hyb_so_i, one_so_i = [], []
    hyb_valid_only = one_valid_only = 0
    for tid, m in by_task.items():
        if "hybrid" in m and "oneshot" in m:
            hi, oi = _so_instr(m["hybrid"]), _so_instr(m["oneshot"])
            hp, op = _so_pct(m["hybrid"]), _so_pct(m["oneshot"])
            hyb_so_i.append(hi)
            one_so_i.append(oi)
            so_instr_diffs.append(hi - oi)
            so_pct_diffs.append(hp - op)
            hv, ov = m["hybrid"]["valid_seed_count"] > 0, m["oneshot"]["valid_seed_count"] > 0
            if hv and not ov:
                hyb_valid_only += 1
            elif ov and not hv:
                one_valid_only += 1
    w_i, p_i = wilcoxon_signed_rank_p(so_instr_diffs)
    w_l, p_l = wilcoxon_signed_rank_p(so_pct_diffs)
    return {
        "arms": arm_summary,
        "by_project": by_proj,
        "tests": {
            "valid_seed_mcnemar_p": mcnemar_exact_p(hyb_valid_only, one_valid_only),
            "hyb_valid_only": hyb_valid_only,
            "one_valid_only": one_valid_only,
            "so_instr_wilcoxon_p": p_i,
            "so_instr_A12": vargha_delaney_a12(hyb_so_i, one_so_i),
            "so_lcov_wilcoxon_p": p_l,
        },
    }


def write_latex_tables(b1: dict[str, Any], b2: dict[str, Any] | None, b3: dict[str, Any], out_path: Path) -> None:
    tex = []
    tex.append("% Auto-generated CCF-C Paper Tables (booktabs format)")
    tex.append("\\begin{table}[t]")
    tex.append("\\centering")
    tex.append("\\caption{RQ1 \\& RQ3: Counterexample Detection and Ablation Across 48 Benchmark Targets (Echidna 2.3.2, 3 Paired Seeds, 50,000 txs / 60s).}")
    tex.append("\\label{tab:rq1_rq3_main}")
    tex.append("\\begin{tabular}{lcccccc}")
    tex.append("\\toprule")
    tex.append("Method & Any-Seed (/48) & All-3-Seeds (/48) & Runs (/144) & Anvil/SO CE & Med. Gen (s) & Avg Cost (\\$) \\\\")
    tex.append("\\midrule")
    labels = [
        ("native", "Native Echidna"),
        ("oneshot", "One-Shot LLM"),
        ("stage1_only", "Stage1-Only (w/o S2)"),
        ("hybrid", "\\textbf{Hybrid (Ours Full)}"),
    ]
    for k, lbl in labels:
        s = b1["overall"][k]
        tex.append(
            f"{lbl} & {s['any_falsified']}/48 ({s['any_rate']:.1f}\\%) & "
            f"{s['all3_falsified']}/48 ({s['all3_rate']:.1f}\\%) & "
            f"{s['falsified_runs']}/144 & {s['anvil_ce']}/{s['seed_only_ce']} & "
            f"{s['median_gen_seconds']:.2f} & {s['avg_cost_usd']:.4f} \\\\"
        )
    tex.append("\\bottomrule")
    tex.append("\\end{tabular}")
    tex.append("\\end{table}\n")

    tex.append("\\begin{table}[t]")
    tex.append("\\centering")
    tex.append("\\caption{RQ4: Cross-Engine Generalization on Echidna 2.3.2 and Medusa 1.5.1 Reusing Frozen Hybrid Seeds (Zero Extra LLM Cost).}")
    tex.append("\\label{tab:rq4_dual_engine}")
    tex.append("\\begin{tabular}{llccc}")
    tex.append("\\toprule")
    tex.append("Engine & Benchmark Subset & Native & + Hybrid Seeds & Gain \\\\")
    tex.append("\\midrule")
    e_all_n, e_all_h = b1["overall"]["native"]["any_falsified"], b1["overall"]["hybrid"]["any_falsified"]
    e_3_n, e_3_h = b1["overall"]["native"]["all3_falsified"], b1["overall"]["hybrid"]["all3_falsified"]
    m_all_n, m_all_s = b3["overall"]["native"], b3["overall"]["seeded"]
    m_a1_n, m_a1_s = b3["A1"]["native"], b3["A1"]["seeded"]
    m_a2_n, m_a2_s = b3["A2"]["native"], b3["A2"]["seeded"]
    tex.append(f"Echidna 2.3.2 (Any) & All 48 ($A_1+A_2$) & {e_all_n}/48 ({100*e_all_n/48:.1f}\\%) & \\textbf{{{e_all_h}/48 ({100*e_all_h/48:.1f}\\%)}} & +{100*(e_all_h-e_all_n)/48:.1f} pp \\\\")
    tex.append(f"Echidna 2.3.2 (All-3) & All 48 ($A_1+A_2$) & {e_3_n}/48 ({100*e_3_n/48:.1f}\\%) & \\textbf{{{e_3_h}/48 ({100*e_3_h/48:.1f}\\%)}} & +{100*(e_3_h-e_3_n)/48:.1f} pp \\\\")
    tex.append(f"Medusa 1.5.1 & All 48 ($A_1+A_2$) & {m_all_n}/48 ({100*m_all_n/48:.1f}\\%) & \\textbf{{{m_all_s}/48 ({100*m_all_s/48:.1f}\\%)}} & +{100*(m_all_s-m_all_n)/48:.1f} pp \\\\")
    tex.append(f"Medusa 1.5.1 & $A_1$ Public/Mainnet (42) & {m_a1_n}/42 ({100*m_a1_n/42:.1f}\\%) & \\textbf{{{m_a1_s}/42 ({100*m_a1_s/42:.1f}\\%)}} & +{100*(m_a1_s-m_a1_n)/42:.1f} pp \\\\")
    tex.append(f"Medusa 1.5.1 & $A_2$ DeFi Stateful (6) & {m_a2_n}/6 ({100*m_a2_n/6:.1f}\\%) & \\textbf{{{m_a2_s}/6 ({100*m_a2_s/6:.1f}\\%)}} & +{100*(m_a2_s-m_a2_n)/6:.1f} pp \\\\")
    tex.append("\\bottomrule")
    tex.append("\\end{tabular}")
    tex.append("\\end{table}\n")

    if b2:
        tex.append("\\begin{table}[t]")
        tex.append("\\centering")
        tex.append("\\caption{RQ2: Seed Validity and Cold-Start Coverage Across 52 Native Properties of 6 Real-World Multi-Contract Protocols.}")
        tex.append("\\label{tab:rq2_real_protocols}")
        tex.append("\\begin{tabular}{lcccccc}")
        tex.append("\\toprule")
        tex.append("Protocol & Props & 1-Shot Valid & Hybrid Valid & 1-Shot SO LCOV & Hybrid SO LCOV & Hybrid SO Instr \\\\")
        tex.append("\\midrule")
        for proj, st in sorted(b2["by_project"].items()):
            tex.append(
                f"{proj} & {st['n']} & {st['oneshot_valid_targets']}/{st['n']} & "
                f"\\textbf{{{st['hybrid_valid_targets']}/{st['n']}}} & "
                f"{st['oneshot_so_lcov_pct']:.1f}\\% & \\textbf{{{st['hybrid_so_lcov_pct']:.1f}\\%}} & "
                f"{st['hybrid_so_instr']:.0f} \\\\"
            )
        tex.append("\\bottomrule")
        tex.append("\\end{tabular}")
        tex.append("\\end{table}\n")

    out_path.write_text("\n".join(tex), encoding="utf-8")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    b1 = analyze_batch1()
    b3 = analyze_batch3()
    b2 = analyze_batch2()

    render_fig1_ablation(b1, OUT_DIR / "fig1_falsification_ablation.svg")
    render_fig2_dual_engine(b1, b3, OUT_DIR / "fig2_dual_engine_generalization.svg")
    render_fig3_ttfb_speedup(b1["paired_ttfb"]["top_speedups"], OUT_DIR / "fig3_ttfb_speedup.svg")
    if b2:
        render_fig4_real_protocols(b2["by_project"], OUT_DIR / "fig4_real_protocol_coverage.svg")

    write_latex_tables(b1, b2, b3, OUT_DIR / "paper_tables.tex")
    report = {"batch1_rq1_rq3": b1, "batch2_rq2": b2, "batch3_rq4": b3}
    (OUT_DIR / "statistical_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== Statistical Significance Summary ===")
    for t in b1["tests"]:
        print(f"  [B1] {t['comparison']:52s} | A_only={t['a_wins_only']:2d} B_only={t['b_wins_only']:2d} | McNemar p={fmt_p(t['mcnemar_p'])} | Fisher p={fmt_p(t['fisher_p'])}")
    pt = b1["paired_ttfb"]
    print(f"  [B1 TTFB] N={pt['n']} | Med: {pt['median_native_s']}s vs {pt['median_hybrid_s']}s | Mean: {pt['mean_native_s']}s vs {pt['mean_hybrid_s']}s | Wilcoxon p={fmt_p(pt['wilcoxon_p'])} | A12={pt['vargha_delaney_A12']}")
    print(f"  [B3 Medusa] Seeded_only={b3['seeded_wins_only']} Native_only={b3['native_wins_only']} | McNemar p={fmt_p(b3['mcnemar_p'])} | Fisher p={fmt_p(b3['fisher_p'])}")
    if b2:
        print(f"  [B2 Real] Arms={b2['arms']}")
        print(f"  [B2 Tests] {b2['tests']}")
    print(f"Outputs written to: {OUT_DIR}")


if __name__ == "__main__":
    main()
