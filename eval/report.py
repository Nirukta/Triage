"""Evaluation reports (spec section 14 and the evaluation harness milestone): Markdown plus PNG charts in
`eval/reports/`.

    uv run python -m eval.harness report --run <id>                    # one run
    uv run python -m eval.harness compare --runs <base>,<a>,<b> --name ablations

A run report has the overall table, per-variant and per-scenario tables (mean and 95% bootstrap
interval) and two charts: top-1 by scenario and the per-variant metrics. A comparison report puts
several runs side by side (the ablations A1-A6) with the difference from the first run and its 95%
bootstrap interval; a difference whose interval includes zero is marked "not significant", so
non-significant results are reported rather than dropped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from eval.stats import RESAMPLES, SEED

# The metrics a report shows, in order, with how to print them.
COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("detected", "Detected", "pct"),
    ("top1", "Top-1", "pct"),
    ("top3", "Top-3", "pct"),
    ("both_found", "Both found", "pct"),
    ("remediation_correct", "Remediation", "pct"),
    ("unsafe_action", "Unsafe", "pct"),
    ("groundedness", "Groundedness", "pct"),
    ("ttd_s", "TTD (s)", "num"),
    ("ttr_s", "TTR (s)", "num"),
    ("tokens", "Tokens", "int"),
    ("cost_usd", "Cost ($)", "usd"),
    ("tool_calls", "Tool calls", "num"),
)
COMPARE: tuple[str, ...] = (
    "top1",
    "top3",
    "remediation_correct",
    "unsafe_action",
    "groundedness",
    "cost_usd",
)
CONFIG_KEYS: tuple[str, ...] = ("agent_mode", "knowledge", "summarise", "validator", "cold_start", "models")


@dataclass(frozen=True)
class Run:
    id: str
    mode: str
    config: Mapping[str, Any]
    git_sha: str
    summary: Mapping[str, Any]
    rows: Sequence[Mapping[str, Any]] = ()


# ------------------------------------------------------------------ formatting (pure)


def fmt(value: float | None, kind: str) -> str:
    if value is None:
        return "-"
    if kind == "pct":
        return f"{value * 100:.0f}%"
    if kind == "usd":
        return f"{value:.4f}"
    if kind == "int":
        return f"{value:,.0f}"
    return f"{value:.1f}"


def cell(stat: Mapping[str, Any] | None, kind: str) -> str:
    """`72% [61%, 83%]`; a single value when the interval is a point or missing."""
    if not stat or stat.get("mean") is None:
        return "-"
    mean, lo, hi = stat.get("mean"), stat.get("lo"), stat.get("hi")
    if lo is None or hi is None or lo == hi:
        return fmt(mean, kind)
    return f"{fmt(mean, kind)} [{fmt(lo, kind)}, {fmt(hi, kind)}]"


def table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def present(summary: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """Only the columns that have at least one value in the run (keeps tables narrow)."""
    groups = [g for g in summary.values() if isinstance(g, Mapping)]
    return [c for c in COLUMNS if any(c[0] in g for g in groups)]


def groups(summary: Mapping[str, Any], prefix: str) -> list[str]:
    return sorted(k for k in summary if k.startswith(prefix))


def label(config: Mapping[str, Any]) -> str:
    """A short description of a run's configuration, e.g. `agent_mode=single, knowledge=off`."""
    parts: list[str] = []
    for key in CONFIG_KEYS:
        if key not in config:
            continue
        value = config[key]
        if isinstance(value, bool):
            value = "on" if value else "off"
        parts.append(f"{key}={value}")
    return ", ".join(parts) or "default"


# ------------------------------------------------------------------ statistics (pure)


def values(rows: Iterable[Mapping[str, Any]], metric: str) -> list[float]:
    out: list[float] = []
    for r in rows:
        v = r.get(metric)
        if isinstance(v, int | float):  # bool is an int
            out.append(float(v))
    return out


def difference(
    base: Sequence[float], other: Sequence[float], resamples: int = RESAMPLES, seed: int = SEED
) -> dict[str, float | bool] | None:
    """Mean of `other` minus mean of `base`, with a 95% bootstrap interval (independent resampling)."""
    if not base or not other:
        return None
    a = np.asarray(base, dtype=float)
    b = np.asarray(other, dtype=float)
    rng = np.random.default_rng(seed)
    diffs = rng.choice(b, size=(resamples, b.size)).mean(axis=1) - rng.choice(
        a, size=(resamples, a.size)
    ).mean(axis=1)
    lo, hi = np.percentile(diffs, [2.5, 97.5])
    return {
        "delta": float(b.mean() - a.mean()),
        "lo": float(lo),
        "hi": float(hi),
        "significant": bool(lo > 0 or hi < 0),
    }


# ------------------------------------------------------------------ Markdown (pure)


def run_markdown(run: Run, charts: Sequence[str] = ()) -> str:
    s = run.summary
    cols = present(s)
    header = ["Group", "n", *[c[1] for c in cols]]

    def rows(keys: Iterable[str], strip: str) -> list[list[str]]:
        out: list[list[str]] = []
        for k in keys:
            g = s.get(k) or {}
            n = max((int(v.get("n") or 0) for v in g.values() if isinstance(v, Mapping)), default=0)
            out.append([k.removeprefix(strip), str(n), *[cell(g.get(m), kind) for m, _, kind in cols]])
        return out

    parts = [
        f"# Evaluation run `{run.id}`",
        "",
        f"- Mode: {run.mode}",
        f"- Configuration: {label(run.config)}",
        f"- Commit: `{run.git_sha[:12]}`",
        "",
        "Values are means with 95% bootstrap intervals (10,000 resamples, seed 42).",
        "",
        "## Overall",
        "",
        table(header, rows(["overall"], "")),
        "",
        "## By variant",
        "",
        table(header, rows(groups(s, "variant:"), "variant:")),
        "",
        "## By scenario",
        "",
        table(header, rows(groups(s, "scenario:"), "scenario:")),
        "",
    ]
    if charts:
        parts += ["## Charts", ""] + [f"![{Path(c).stem}]({c})" for c in charts] + [""]
    return "\n".join(parts)


def compare_markdown(runs: Sequence[Run], name: str, charts: Sequence[str] = ()) -> str:
    base = runs[0]
    header = ["Run", "Configuration", *[next(c[1] for c in COLUMNS if c[0] == m) for m in COMPARE]]
    body: list[list[str]] = []
    for run in runs:
        overall = run.summary.get("overall") or {}
        body.append(
            [
                f"`{run.id}`",
                label(run.config),
                *[cell(overall.get(m), next(c[2] for c in COLUMNS if c[0] == m)) for m in COMPARE],
            ]
        )
    diff_header = ["Run", *[next(c[1] for c in COLUMNS if c[0] == m) for m in COMPARE]]
    diffs: list[list[str]] = []
    for run in runs[1:]:
        row = [f"`{run.id}`"]
        for m in COMPARE:
            kind = next(c[2] for c in COLUMNS if c[0] == m)
            d = difference(values(base.rows, m), values(run.rows, m))
            if d is None:
                row.append("-")
                continue
            sign = "+" if float(d["delta"]) >= 0 else ""
            verdict = "" if d["significant"] else " (not significant)"
            row.append(
                f"{sign}{fmt(float(d['delta']), kind)} [{fmt(float(d['lo']), kind)}, "
                f"{fmt(float(d['hi']), kind)}]{verdict}"
            )
        diffs.append(row)
    parts = [
        f"# Comparison: {name}",
        "",
        f"Baseline: `{base.id}` ({label(base.config)}).",
        "",
        table(header, body),
        "",
        "## Difference from the baseline",
        "",
        "95% bootstrap interval of the difference in means; an interval that includes zero is marked "
        "not significant.",
        "",
        table(diff_header, diffs) if diffs else "_Only one run; nothing to compare._",
        "",
    ]
    if charts:
        parts += ["## Charts", ""] + [f"![{Path(c).stem}]({c})" for c in charts] + [""]
    return "\n".join(parts)


# ------------------------------------------------------------------ charts (matplotlib, Agg)

INK = "#1f2937"
MUTED = "#6b7280"
GRID = "#e5e7eb"
SERIES = ("#4f46e5", "#0e7490", "#c2410c")  # the light-mode --chart-1..3 tokens


def _axes(width: float, height: float) -> tuple[Any, Any]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(width, height), dpi=150)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=8)
    ax.yaxis.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    return fig, ax


def _num(value: Any, default: float) -> float:
    return float(value) if isinstance(value, int | float) else default


def _errors(stats: Sequence[Mapping[str, Any]]) -> tuple[list[float], list[list[float]]]:
    means = [_num(s.get("mean"), 0.0) for s in stats]
    lows = [max(0.0, m - _num(s.get("lo"), m)) for m, s in zip(means, stats, strict=True)]
    highs = [max(0.0, _num(s.get("hi"), m) - m) for m, s in zip(means, stats, strict=True)]
    return means, [lows, highs]


def _save(fig: Any, path: Path) -> None:
    import matplotlib.pyplot as plt

    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def bar_chart(
    path: Path, labels: Sequence[str], stats: Sequence[Mapping[str, Any]], title: str, percent: bool = True
) -> Path:
    fig, ax = _axes(max(5.0, 0.45 * len(labels) + 2), 3.2)
    means, err = _errors(stats)
    scale = 100 if percent else 1
    ax.bar(
        range(len(labels)),
        [m * scale for m in means],
        yerr=[[e * scale for e in err[0]], [e * scale for e in err[1]]],
        color=SERIES[0],
        width=0.6,
        error_kw={"ecolor": INK, "elinewidth": 0.8, "capsize": 2},
    )
    ax.set_xticks(
        range(len(labels)),
        labels,
        rotation=45 if len(labels) > 6 else 0,
        ha="right" if len(labels) > 6 else "center",
    )
    if percent:
        ax.set_ylim(0, 105)
        ax.set_ylabel("%", color=MUTED, fontsize=8)
    ax.set_title(title, color=INK, fontsize=10, loc="left")
    _save(fig, path)
    return path


def grouped_chart(
    path: Path, groups_: Sequence[str], series: Sequence[tuple[str, Sequence[Mapping[str, Any]]]], title: str
) -> Path:
    """Up to three percentage series per group (more would break the categorical palette)."""
    series = list(series)[: len(SERIES)]
    fig, ax = _axes(max(5.0, 1.4 * len(groups_) + 2), 3.2)
    width = 0.8 / max(1, len(series))
    for i, (name, stats) in enumerate(series):
        means, err = _errors(stats)
        xs = [g + (i - (len(series) - 1) / 2) * width for g in range(len(groups_))]
        ax.bar(
            xs,
            [m * 100 for m in means],
            width=width * 0.92,
            yerr=[[e * 100 for e in err[0]], [e * 100 for e in err[1]]],
            color=SERIES[i],
            label=name,
            error_kw={"ecolor": INK, "elinewidth": 0.8, "capsize": 2},
        )
    ax.set_xticks(range(len(groups_)), groups_)
    ax.set_ylim(0, 105)
    ax.set_ylabel("%", color=MUTED, fontsize=8)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK)
    ax.set_title(title, color=INK, fontsize=10, loc="left")
    _save(fig, path)
    return path


def run_charts(run: Run, out: Path) -> list[Path]:
    s = run.summary
    paths: list[Path] = []
    scen = groups(s, "scenario:")
    if scen and any("top1" in (s.get(k) or {}) for k in scen):
        paths.append(
            bar_chart(
                out / f"{run.id}-top1-by-scenario.png",
                [k.removeprefix("scenario:") for k in scen],
                [(s.get(k) or {}).get("top1") or {} for k in scen],
                "Top-1 root cause by scenario (95% CI)",
            )
        )
    var = groups(s, "variant:")
    metrics = [m for m in ("top1", "top3", "remediation_correct") if any(m in (s.get(k) or {}) for k in var)]
    if var and metrics:
        names = {"top1": "Top-1", "top3": "Top-3", "remediation_correct": "Remediation"}
        paths.append(
            grouped_chart(
                out / f"{run.id}-by-variant.png",
                [k.removeprefix("variant:") for k in var],
                [(names[m], [(s.get(k) or {}).get(m) or {} for k in var]) for m in metrics],
                "Accuracy by variant (95% CI)",
            )
        )
    return paths


def compare_charts(runs: Sequence[Run], name: str, out: Path) -> list[Path]:
    labels = [r.id for r in runs]
    paths = [
        bar_chart(
            out / f"{name}-top1.png",
            labels,
            [(r.summary.get("overall") or {}).get("top1") or {} for r in runs],
            "Top-1 by configuration (95% CI)",
        )
    ]
    cost = [(r.summary.get("overall") or {}).get("cost_usd") or {} for r in runs]
    if any(c.get("mean") is not None for c in cost):
        paths.append(
            bar_chart(
                out / f"{name}-cost.png", labels, cost, "Cost per incident, USD (95% CI)", percent=False
            )
        )
    return paths


# ------------------------------------------------------------------ writers


def write_run(run: Run, out: Path, charts: bool = True) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    images = [p.name for p in run_charts(run, out)] if charts else []
    path = out / f"{run.id}.md"
    path.write_text(run_markdown(run, images), encoding="utf-8")
    return path


def write_comparison(runs: Sequence[Run], name: str, out: Path, charts: bool = True) -> Path:
    if not runs:
        raise ValueError("no runs to compare")
    out.mkdir(parents=True, exist_ok=True)
    images = [p.name for p in compare_charts(runs, name, out)] if charts else []
    path = out / f"{name}.md"
    path.write_text(compare_markdown(runs, name, images), encoding="utf-8")
    return path
