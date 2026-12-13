#!/usr/bin/env python3
"""Figures for the Results section

Run from the repo folder:
    python src/make_figures.py
    python src/make_figures.py --out results/figures --formats png pdf

Reads results/results.csv and results/loads.csv through analyse.py, plus the key-management files
results/keyrot_tls.csv, results/keyrot_app.csv and results/keyrot_luks*.csv when they exist.
"""
import argparse
import csv
import glob
import os
import random
import statistics as st

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator

import analyse as A

COL = {"C0": "#7f7f7f", "C1": "#0072B2", "C2": "#009E73", "C3": "#D55E00", "C4": "#CC79A7"}
DBNAME = {"pg": "PostgreSQL", "mongo": "MongoDB"}
WL = ["W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8"]
OTHERS = ["C1", "C2", "C3", "C4"]

plt.rcParams.update({
    "figure.facecolor": "white", "axes.facecolor": "white", "savefig.facecolor": "white",
    "savefig.edgecolor": "white", "font.size": 8, "axes.titlesize": 9, "axes.labelsize": 8,
    "xtick.labelsize": 7.5, "ytick.labelsize": 7.5, "legend.fontsize": 7.5,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": "#dddddd", "grid.linewidth": 0.5, "axes.axisbelow": True,
})


def save(fig, out, name, formats):
    for ext in formats:
        fig.savefig(os.path.join(out, f"{name}.{ext}"), dpi=300, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print("wrote", name)


def mtime(s):
    if s < 1:
        return f"{s * 1000:.0f} ms" if s >= 0.1 else f"{s * 1000:.1f} ms"
    if s < 10:
        return f"{s:.1f} s"
    if s < 120:
        return f"{s:.0f} s"
    return f"{s / 60:.1f} min"


def axis_time(v, _=None):
    if v < 1:
        return f"{v * 1000:g} ms"
    return f"{v:g} s"


def median(groups, key, name):
    v = A.col(groups[key], name)
    return st.median(v)


def legend_top(fig, configs):
    handles = [plt.Rectangle((0, 0), 1, 1, color=COL[c]) for c in configs]
    fig.legend(handles, configs, loc="upper center", ncol=len(configs), frameon=False,
               bbox_to_anchor=(0.5, 1.02))


# ---------------------------------------------------------------- fig1 / fig2
def factor_fig(groups, unsupported, metric, ylabel, out, name, formats):
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.0), sharey=True)
    width = 0.2
    for ax, db in zip(axes, A.DBS):
        for i, c in enumerate(OTHERS):
            for j, w in enumerate(WL):
                kb, kc = (db, "100k", "1", w, "C0"), (db, "100k", "1", w, c)
                x = j + (i - 1.5) * width
                if kc not in groups:
                    ax.text(x, 1.15, "n/a", rotation=90, fontsize=5.5, ha="center", va="bottom", color="#555555")
                    continue
                if metric == "thr":
                    val = median(groups, kb, "throughput") / median(groups, kc, "throughput")
                else:
                    val = median(groups, kc, "p95_ms") / median(groups, kb, "p95_ms")
                ax.bar(x, val - 1, bottom=1, width=width * 0.92, color=COL[c])
                if val >= 5:
                    ax.text(x, val * 1.08, f"{val:.0f}x", ha="center", va="bottom", fontsize=5.5, rotation=90)
        ax.axhline(1, color="black", linewidth=0.8)
        ax.set_yscale("log")
        ax.set_ylim(0.7, 400)
        ax.set_xticks(range(len(WL)))
        ax.set_xticklabels(WL)
        ax.yaxis.set_major_locator(FixedLocator([0.8, 1, 2, 5, 10, 20, 50, 100, 200]))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
        ax.yaxis.set_minor_locator(NullLocator())
        ax.set_title(DBNAME[db])
        ax.set_xlabel("Workload")
    axes[0].set_ylabel(ylabel)
    legend_top(fig, OTHERS)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    save(fig, out, name, formats)


# ---------------------------------------------------------------- fig3
def scale_fig(groups, out, formats):
    scenarios = [("100K\n1 client", "100k", "1"), ("1M\n1 client", "1m", "1"), ("100K\n16 clients", "100k", "16")]
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 4.6), sharey=True)
    width = 0.2
    for r, db in enumerate(A.DBS):
        for cidx, w in enumerate(("W1", "W8")):
            ax = axes[r][cidx]
            for i, c in enumerate(OTHERS):
                for j, (_, size, cl) in enumerate(scenarios):
                    kb, kc = (db, size, cl, w, "C0"), (db, size, cl, w, c)
                    val = median(groups, kb, "throughput") / median(groups, kc, "throughput")
                    x = j + (i - 1.5) * width
                    ax.bar(x, val - 1, bottom=1, width=width * 0.92, color=COL[c])
                    ax.text(x, max(val, 1) + 0.015, f"{val:.2f}", ha="center", va="bottom", fontsize=5.5, rotation=90)
            ax.axhline(1, color="black", linewidth=0.8)
            ax.set_xticks(range(len(scenarios)))
            ax.set_xticklabels([s[0] for s in scenarios])
            ax.set_ylim(0.9, 1.75)
            ax.set_title(f"{DBNAME[db]}, {w}")
            if cidx == 0:
                ax.set_ylabel("Slowdown factor vs C0 (1 = same)")
    legend_top(fig, OTHERS)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    save(fig, out, "fig3_scale_concurrency", formats)


# ---------------------------------------------------------------- fig4
def storage_fig(storage, out, formats):
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.9), sharey=True)
    for ax, db in zip(axes, A.DBS):
        for k, (size, shade) in enumerate((("100k", 0.55), ("1m", 1.0))):
            for i, c in enumerate(OTHERS):
                v = A.t_overhead(storage, db, c, size)
                x = i + (k - 0.5) * 0.38
                ax.bar(x, v, width=0.34, color=COL[c], alpha=shade,
                       label=("100K records" if k == 0 else "1M records") if i == 0 else None,
                       edgecolor="white")
                ax.text(x, v + 2, f"{v:.0f}%", ha="center", va="bottom", fontsize=6)
        ax.set_xticks(range(len(OTHERS)))
        ax.set_xticklabels(OTHERS)
        ax.set_title(DBNAME[db])
        ax.set_xlabel("Configuration")
        ax.set_ylim(0, 170)
    axes[0].set_ylabel("Storage overhead vs C0 (%)")
    handles = [plt.Rectangle((0, 0), 1, 1, color="#444444", alpha=0.55), plt.Rectangle((0, 0), 1, 1, color="#444444")]
    fig.legend(handles, ["100K records (light)", "1M records (dark)"], loc="upper center", ncol=2,
               frameon=False, bbox_to_anchor=(0.5, 1.02))
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    save(fig, out, "fig4_storage", formats)


# ---------------------------------------------------------------- fig5
def cpu_fig(groups, out, formats):
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 4.4), sharey=True)
    cfgs = A.CONFIGS
    width = 0.38
    for r, db in enumerate(A.DBS):
        for cidx, w in enumerate(("W1", "W8")):
            ax = axes[r][cidx]
            for i, c in enumerate(cfgs):
                key = (db, "100k", "16", w, c)
                d, cl = median(groups, key, "cpu_db_pct"), median(groups, key, "cpu_client_pct")
                ax.bar(i - width / 2, d, width=width, color="#0072B2", label="Database" if i == 0 else None)
                ax.bar(i + width / 2, cl, width=width, color="#E69F00", label="Load generator (16 clients)" if i == 0 else None)
            ax.axhline(200, color="#444444", linewidth=0.8, linestyle="--")
            ax.set_xticks(range(len(cfgs)))
            ax.set_xticklabels(cfgs)
            ax.set_ylim(0, 290)
            ax.set_title(f"{DBNAME[db]}, {w}")
            if cidx == 0:
                ax.set_ylabel("CPU (% of one core)")
    handles = [plt.Rectangle((0, 0), 1, 1, color="#0072B2"), plt.Rectangle((0, 0), 1, 1, color="#E69F00"),
               Line2D([0], [0], color="#444444", linestyle="--", linewidth=0.8)]
    fig.legend(handles, ["Database container", "Load generator (16 client processes)",
                         "Database limit (2 cores)"], loc="upper center", ncol=3, frameon=False,
               bbox_to_anchor=(0.5, 1.02))
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    save(fig, out, "fig5_cpu_16_clients", formats)


# ---------------------------------------------------------------- fig6
def read_rows(pattern):
    rows = []
    for f in glob.glob(pattern):
        with open(f, newline="") as fh:
            rows += list(csv.DictReader(fh))
    return rows


def keymgmt_fig(out, formats):
    tls, app, luks = read_rows("results/keyrot_tls.csv"), read_rows("results/keyrot_app.csv"), read_rows("results/keyrot_luks*.csv")
    if not (tls and app and luks):
        print("skipping fig6: a key-management CSV is missing")
        return

    def m(rows, **kw):
        v = [float(r["seconds"]) for r in rows if all(r[k] == val for k, val in kw.items())]
        return st.median(v)

    bars = [  # label, seconds, config colour
        ("C1 certificate reload, PostgreSQL", m(tls, db="pg", operation="rotate_reload"), "C1"),
        ("C1 certificate reload, MongoDB", m(tls, db="mongo", operation="rotate_reload"), "C1"),
        ("C1 certificate by restart, PostgreSQL", m(tls, db="pg", operation="rotate_restart"), "C1"),
        ("C1 certificate by restart, MongoDB", m(tls, db="mongo", operation="rotate_restart"), "C1"),
        ("C2 LUKS passphrase change", m(luks, operation="passphrase_change", size_gb="4"), "C2"),
        ("C2 LUKS volume key change (4 GB image)", m(luks, operation="volume_key_change", size_gb="4"), "C2"),
        ("C3/C4 master-key rewrap", st.median([float(r["seconds"]) for r in app if r["operation"] == "kek_rewrap"]), "C3"),
        ("C3 re-encrypt 1M rows, PostgreSQL", m(app, db="pg", variant="enc", size="1m", operation="dek_reencrypt"), "C3"),
        ("C3 re-encrypt 1M rows, MongoDB", m(app, db="mongo", variant="enc", size="1m", operation="dek_reencrypt"), "C3"),
        ("C4 re-encrypt 1M rows, PostgreSQL", m(app, db="pg", variant="enc_idx", size="1m", operation="dek_reencrypt"), "C4"),
        ("C4 re-encrypt 1M rows, MongoDB", m(app, db="mongo", variant="enc_idx", size="1m", operation="dek_reencrypt"), "C4"),
    ]
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    y = list(range(len(bars)))[::-1]
    for yy, (label, secs, c) in zip(y, bars):
        ax.barh(yy, secs, color=COL[c], height=0.65)
        ax.text(secs * 1.12, yy, mtime(secs), va="center", fontsize=7)
    ax.set_yticks(y)
    ax.set_yticklabels([b[0] for b in bars])
    ax.set_xscale("log")
    ax.set_xlim(1e-3, 3e2)
    ax.set_xlabel("Median time (log scale)")
    ax.xaxis.set_major_locator(FixedLocator([1e-3, 1e-2, 1e-1, 1, 10, 100]))
    ax.xaxis.set_major_formatter(FuncFormatter(axis_time))
    ax.xaxis.set_minor_locator(NullLocator())
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    save(fig, out, "fig6_key_management", formats)


# ---------------------------------------------------------------- fig7
def score_fig(groups, storage, out, formats):
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.0), sharey=True)
    for ax, db in zip(axes, A.DBS):
        base = A.score_table(groups, storage, db)
        for i, c in enumerate(A.CONFIGS):
            vals = []
            for name, opts in A.scenarios():
                t = A.score_table(groups, storage, db, **opts)
                vals.append(t[c]["total"])
            ax.vlines(i, min(vals), max(vals), color=COL[c], linewidth=2.2, alpha=0.45)
            ax.scatter([i] * len(vals), vals, s=10, facecolors="white", edgecolors=COL[c], linewidths=0.9, zorder=3,
                       label="sensitivity scenarios" if i == 0 else None)
            ax.scatter([i], [base[c]["total"]], s=42, color=COL[c], zorder=4, edgecolors="black", linewidths=0.6,
                       label="base weights and bands" if i == 0 else None)
            ax.text(i + 0.12, base[c]["total"], f"{base[c]['total']:.2f}", fontsize=6.5, va="center")
        ax.set_xticks(range(len(A.CONFIGS)))
        ax.set_xticklabels(A.CONFIGS)
        ax.set_xlim(-0.5, len(A.CONFIGS) - 0.3)
        ax.set_ylim(2.8, 4.6)
        ax.set_title(DBNAME[db])
        ax.set_xlabel("Configuration")
    axes[0].set_ylabel("Weighted score (1-5)")
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, 1.02))
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    save(fig, out, "fig7_scores", formats)


# ---------------------------------------------------------------- figS1
def stability_fig(groups, out, formats):
    fig, ax = plt.subplots(figsize=(7.2, 2.8))
    rnd = random.Random(1)
    for j, w in enumerate(WL):
        for db, colr, off in (("pg", "#0072B2", -0.12), ("mongo", "#E69F00", 0.12)):
            v = [A.cv_pct(A.col(rows, "throughput")) for k, rows in groups.items() if k[0] == db and k[3] == w]
            ax.scatter([j + off + rnd.uniform(-0.07, 0.07) for _ in v], v, s=9, color=colr, alpha=0.75,
                       label=DBNAME[db] if j == 0 else None)
            ax.hlines(st.median(v), j + off - 0.14, j + off + 0.14, color="black", linewidth=1.2)
    ax.axhline(5, color="#444444", linestyle="--", linewidth=0.8)
    ax.text(len(WL) - 0.5, 5.8, "5%", ha="right", fontsize=7, color="#444444")
    ax.set_xticks(range(len(WL)))
    ax.set_xticklabels(WL)
    ax.set_ylabel("CV of throughput over 5 runs (%)")
    ax.set_xlabel("Workload (each point is one engine, size, client count and configuration; bar = median)")
    ax.legend(frameon=False, loc="upper left")
    fig.tight_layout()
    save(fig, out, "figS1_run_to_run_variation", formats)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default="results/results.csv")
    ap.add_argument("--loads", default="results/loads.csv")
    ap.add_argument("--out", default="results/figures")
    ap.add_argument("--formats", nargs="*", default=["png", "pdf"])
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    groups, unsupported, storage = A.load(args.results, args.loads)

    factor_fig(groups, unsupported, "thr", "Slowdown factor vs C0 (1 = same, log scale)", args.out,
               "fig1_throughput_slowdown", args.formats)
    factor_fig(groups, unsupported, "p95", "p95 latency factor vs C0 (1 = same, log scale)", args.out,
               "fig2_p95_latency", args.formats)
    scale_fig(groups, args.out, args.formats)
    storage_fig(storage, args.out, args.formats)
    cpu_fig(groups, args.out, args.formats)
    keymgmt_fig(args.out, args.formats)
    score_fig(groups, storage, args.out, args.formats)
    stability_fig(groups, args.out, args.formats)
    print(f"Figures written to {args.out}/")


if __name__ == "__main__":
    main()
