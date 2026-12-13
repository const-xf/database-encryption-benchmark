#!/usr/bin/env python3
"""Analysis of the full experiment run.

Run from the repo folder:
    python src/analyse.py
    python src/analyse.py --results results/results.csv --loads results/loads.csv --out results/analysis

Rules (fixed before the full-run results were examined):
  * Each group (engine, size, clients, workload, config) has 5 repetitions. Results are the
    median with the min-max range; overhead is computed from medians on the same engine,
    size, clients and workload.
  * Throughput overhead = median throughput of C0 / median throughput of Cx - 1 (slowdown).
    p95 overhead      = median p95 of Cx / median p95 of C0 - 1.
  * Tests: two-sided Mann-Whitney U (Cx vs C0) on throughput, 5 vs 5, with scipy.stats.mannwhitneyu.
    The null distribution is exact (all 252 splits, also when values are tied), so the smallest
    possible p value is 2/252 = 0.0079 (complete separation). p values are NOT corrected for
    the number of comparisons.
  * P: common workload set W1, W3, W4, W5, W6, W8 at 100K records with one client. Per workload
    the overhead is the mean of the throughput slowdown and the p95 overhead; P's overhead is the
    mean over the six workloads. W2 and W7 are reported separately (they count through F).
  * T: storage overhead from the 1,000,000-record loads (total bytes, data + indexes).
  * Bands (P and T): <10% = 5, 10-25% = 4, 25-50% = 3, 50-100% = 2, >100% = 1.
  * Score = 0.35 S + 0.25 P + 0.20 F + 0.10 T + 0.10 K, plus a sensitivity analysis.
"""
import argparse
import csv
import math
import os
import statistics as st
from collections import defaultdict

import scipy
from scipy import stats

CONFIGS = ["C0", "C1", "C2", "C3", "C4"]
DBS = ["pg", "mongo"]
P_SET = ["W1", "W3", "W4", "W5", "W6", "W8"]
READ_WL = {"W1", "W2", "W3", "W7"}
WRITE_WL = {"W4", "W5", "W6", "W8"}
S = {"C0": 1, "C1": 2, "C2": 2, "C3": 4.5, "C4": 3.5}
F = {"C0": 5, "C1": 5, "C2": 5, "C3": 4, "C4": 4.5}
K = {"C0": 5, "C1": 4, "C2": 4, "C3": 4, "C4": 4}
STORAGE_KEY = {"C0": ("plain", "plain"), "C1": ("plain", "plain"), "C2": ("enc", "plain"),
               "C3": ("plain", "enc"), "C4": ("plain", "enc_idx")}
WEIGHTS = {"base": (.35, .25, .20, .10, .10),
           "security-heavy": (.50, .15, .15, .10, .10),
           "performance-heavy": (.20, .40, .15, .15, .10),
           "equal": (.20, .20, .20, .20, .20)}
EDGES = (10, 25, 50, 100)


# ---------------------------------------------------------------- helpers
def band(overhead_pct, scale=1.0):
    e = [x * scale for x in EDGES]
    if overhead_pct < e[0]:
        return 5
    if overhead_pct < e[1]:
        return 4
    if overhead_pct < e[2]:
        return 3
    if overhead_pct <= e[3]:
        return 2
    return 1



_MWU_METHOD = stats.PermutationMethod() if hasattr(stats, "PermutationMethod") else "auto"


def mwu_p(a, b):
    """Exact two-sided Mann-Whitney U p value (scipy.stats.mannwhitneyu)."""
    return float(stats.mannwhitneyu(a, b, alternative="two-sided", method=_MWU_METHOD).pvalue)


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def cv_pct(v):
    """Coefficient of variation in percent, with the sample standard deviation (ddof = 1)."""
    return 100 * float(stats.variation(v, ddof=1)) if len(v) > 1 and st.mean(v) else float("nan")


def fmt(x, nd=1):
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{nd}f}"


def md_table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def write_csv(path, header, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


# ---------------------------------------------------------------- loading
def load(results_path, loads_path):
    groups = defaultdict(list)
    unsupported = set()
    with open(results_path, newline="") as f:
        for r in csv.DictReader(f):
            key = (r["db"], r["size"], r["clients"], r["workload"], r["config"])
            if r["unsupported"] == "1":
                unsupported.add(key)
                continue
            groups[key].append({k: fnum(r[k]) for k in
                                ("rep", "throughput", "p50_ms", "p95_ms", "p99_ms", "max_ms",
                                 "cpu_db_pct", "mem_db_mb", "cpu_client_pct", "mem_client_mb", "errors")})
    storage = {}
    with open(loads_path, newline="") as f:
        for r in csv.DictReader(f):                       # the last row per dataset wins
            storage[(r["db"], r["volume"], r["variant"], r["size"])] = int(r["total_bytes"])
    return groups, unsupported, storage


def col(rows, name):
    return [r[name] for r in rows if r[name] is not None]


def med(groups, key, name):
    v = col(groups[key], name)
    return st.median(v) if v else None


# ---------------------------------------------------------------- P, T, scores
def p_overhead(groups, db, config, thr_stat=st.median, p95_stat=st.median, size="100k", clients="1"):
    parts = []
    for w in P_SET:
        base, cur = groups.get((db, size, clients, w, "C0")), groups.get((db, size, clients, w, config))
        if not base or not cur:
            return None
        t0, t1 = thr_stat(col(base, "throughput")), thr_stat(col(cur, "throughput"))
        q0, q1 = p95_stat(col(base, "p95_ms")), p95_stat(col(cur, "p95_ms"))
        parts.append(50 * ((t0 / t1 - 1) + (q1 / q0 - 1)))   # mean of the two overheads, in percent
    return sum(parts) / len(parts)


def t_overhead(storage, db, config, size="1m"):
    base = storage[(db, "plain", "plain", size)]
    vol, var = STORAGE_KEY[config]
    return 100 * (storage[(db, vol, var, size)] / base - 1)


def total_score(s, p, f, t, k, weights):
    return sum(w * x for w, x in zip(weights, (s, p, f, t, k)))


def scenarios():
    yield "base (median, 35/25/20/10/10)", dict(weights="base")
    for name in ("security-heavy", "performance-heavy", "equal"):
        yield f"weights: {name}", dict(weights=name)
    yield "band edges x0.8", dict(weights="base", scale=0.8)
    yield "band edges x1.2", dict(weights="base", scale=1.2)
    yield "P from mean of runs", dict(weights="base", thr=st.mean, p95=st.mean)
    yield "P from best run (max throughput, min p95)", dict(weights="base", thr=max, p95=min)


def score_table(groups, storage, db, weights="base", scale=1.0, thr=st.median, p95=st.median):
    rows = {}
    for c in CONFIGS:
        po = p_overhead(groups, db, c, thr, p95)
        to = t_overhead(storage, db, c)
        pb, tb = band(po, scale), band(to, scale)
        rows[c] = dict(P_over=po, P=pb, T_over=to, T=tb, S=S[c], F=F[c], K=K[c],
                       total=total_score(S[c], pb, F[c], tb, K[c], WEIGHTS[weights]))
    return rows


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default="results/results.csv")
    ap.add_argument("--loads", default="results/loads.csv")
    ap.add_argument("--out", default="results/analysis")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    groups, unsupported, storage = load(args.results, args.loads)
    report = []

    # ---- integrity
    n_rows = sum(len(v) for v in groups.values()) + 5 * len(unsupported)
    errs = sum(sum(r["errors"] or 0 for r in v) for v in groups.values())
    report.append(f"## Data check\n\n{n_rows} runs ({sum(len(v) for v in groups.values())} measured, "
                  f"{5 * len(unsupported)} unsupported by design), errors in measured runs: {int(errs)}, "
                  f"groups: {len(groups)}, repetitions per group: {sorted({len(v) for v in groups.values()})}\n\n"
                  f"Mann-Whitney: SciPy {scipy.__version__}, "
                  f"{'exact permutation null' if hasattr(stats, 'PermutationMethod') else 'method auto (exact only without ties)'}\n")

    # ---- summary and stability
    summary, cvs = [], {}
    for key in sorted(groups):
        v = groups[key]
        thr = col(v, "throughput")
        cvs[key] = cv_pct(thr)
        summary.append(list(key) + [len(v), round(st.median(thr), 2), min(thr), max(thr), round(cvs[key], 2),
                                    med(groups, key, "p50_ms"), med(groups, key, "p95_ms"),
                                    med(groups, key, "p99_ms"), med(groups, key, "cpu_db_pct"),
                                    med(groups, key, "cpu_client_pct"), med(groups, key, "mem_db_mb")])
    write_csv(os.path.join(args.out, "summary.csv"),
              ["db", "size", "clients", "workload", "config", "n", "median_throughput", "min_throughput",
               "max_throughput", "cv_pct", "median_p50_ms", "median_p95_ms", "median_p99_ms",
               "median_cpu_db_pct", "median_cpu_client_pct", "median_mem_db_mb"], summary)
    allcv = [x for x in cvs.values() if not math.isnan(x)]
    rows = [["all", len(allcv), fmt(st.median(allcv)), fmt(max(allcv)), sum(x > 5 for x in allcv),
             sum(x > 10 for x in allcv)]]
    for label, wl in (("read workloads (W1,W2,W3,W7)", READ_WL), ("write workloads (W4,W5,W6,W8)", WRITE_WL)):
        x = [cvs[k] for k in cvs if k[3] in wl and not math.isnan(cvs[k])]
        rows.append([label, len(x), fmt(st.median(x)), fmt(max(x)), sum(v > 5 for v in x), sum(v > 10 for v in x)])
    for c in CONFIGS:
        x = [cvs[k] for k in cvs if k[4] == c and not math.isnan(cvs[k])]
        rows.append([f"config {c}", len(x), fmt(st.median(x)), fmt(max(x)), sum(v > 5 for v in x), sum(v > 10 for v in x)])
    report.append("## Stability (CV of throughput over 5 repetitions)\n\n" +
                  md_table(["set", "groups", "median CV %", "max CV %", "groups > 5%", "groups > 10%"], rows) + "\n")

    # ---- overhead and tests
    cells = sorted({k[:4] for k in groups})
    over = []
    for (db, size, cl, w) in cells:
        base = groups.get((db, size, cl, w, "C0"))
        if not base:
            continue
        b_thr, b_p95 = col(base, "throughput"), col(base, "p95_ms")
        for c in CONFIGS[1:]:
            cur = groups.get((db, size, cl, w, c))
            if not cur:
                continue
            thr, p95 = col(cur, "throughput"), col(cur, "p95_ms")
            slow = 100 * (st.median(b_thr) / st.median(thr) - 1)
            rise = 100 * (st.median(p95) / st.median(b_p95) - 1)
            sep = max(thr) < min(b_thr) or min(thr) > max(b_thr)
            over.append([db, size, cl, w, c, round(st.median(b_thr), 2), round(st.median(thr), 2),
                         round(slow, 2), round(rise, 2), round(mwu_p(thr, b_thr), 4), int(sep)])
    write_csv(os.path.join(args.out, "overhead.csv"),
              ["db", "size", "clients", "workload", "config", "c0_median_throughput", "median_throughput",
               "throughput_slowdown_pct", "p95_rise_pct", "mwu_p_throughput", "ranges_separated"], over)

    def overhead_table(db, size, cl, workloads):
        idx = {(r[3], r[4]): r for r in over if r[0] == db and r[1] == size and r[2] == cl}
        rows = []
        for w in workloads:
            line = [w]
            base = groups.get((db, size, cl, w, "C0"))
            line.append(fmt(st.median(col(base, "throughput")), 0) if base else "-")
            for c in CONFIGS[1:]:
                r = idx.get((w, c))
                line.append("n/a" if (db, size, cl, w, c) in unsupported else
                            ("-" if r is None else f"{r[7]:+.0f}% (p={r[9]:.3f}{'*' if r[10] else ''})"))
            rows.append(line)
        return md_table(["workload", "C0 median ops/s", "C1", "C2", "C3", "C4"], rows)

    report.append("## Throughput slowdown vs C0 (median of 5; p = exact Mann-Whitney, uncorrected; "
                  "* = ranges do not overlap)\n")
    for db in DBS:
        report.append(f"### {db}, 100K records, 1 client\n\n" +
                      overhead_table(db, "100k", "1", ["W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8"]) + "\n")
        report.append(f"### {db}, 1M records, 1 client\n\n" +
                      overhead_table(db, "1m", "1", ["W1", "W2", "W4", "W8"]) + "\n")
        report.append(f"### {db}, 100K records, 16 clients\n\n" +
                      overhead_table(db, "100k", "16", ["W1", "W8"]) + "\n")

    # ---- CPU at 16 clients
    rows = []
    for db in DBS:
        for w in ("W1", "W8"):
            for c in CONFIGS:
                k = (db, "100k", "16", w, c)
                rows.append([db, w, c, fmt(med(groups, k, "cpu_db_pct"), 0), fmt(med(groups, k, "cpu_client_pct"), 0)])
    report.append("## CPU at 16 clients (median % of one core; database cap is 200%)\n\n" +
                  md_table(["db", "workload", "config", "DB CPU %", "client CPU %"], rows) + "\n")

    # ---- storage
    rows = []
    for db in DBS:
        for size in ("100k", "1m"):
            base = storage[(db, "plain", "plain", size)]
            for c in CONFIGS:
                vol, var = STORAGE_KEY[c]
                b = storage[(db, vol, var, size)]
                rows.append([db, size, c, f"{b / 1e6:.1f}", f"{100 * (b / base - 1):+.1f}%"])
    report.append("## Storage (total bytes = data + indexes)\n\n" +
                  md_table(["db", "size", "config", "MB", "vs C0"], rows) + "\n")

    # ---- scores
    sc_rows, sens_rows, csv_scores = [], [], []
    for db in DBS:
        t = score_table(groups, storage, db)
        for c in CONFIGS:
            r = t[c]
            sc_rows.append([db, c, fmt(r["P_over"]) + "%", r["P"], fmt(r["T_over"]) + "%", r["T"],
                            r["S"], r["F"], r["K"], f"{r['total']:.2f}"])
            csv_scores.append([db, c, r["P_over"], r["P"], r["T_over"], r["T"], r["S"], r["F"], r["K"], r["total"]])
        for name, opts in scenarios():
            t2 = score_table(groups, storage, db, **{k: v for k, v in opts.items()})
            ranking = sorted(CONFIGS, key=lambda c: -t2[c]["total"])
            sens_rows.append([db, name, " > ".join(f"{c} {t2[c]['total']:.2f}" for c in ranking)])
    write_csv(os.path.join(args.out, "scores.csv"),
              ["db", "config", "P_overhead_pct", "P", "T_overhead_pct", "T", "S", "F", "K", "total"], csv_scores)
    report.append("## Scores (weights S35 P25 F20 T10 K10)\n\n" +
                  md_table(["db", "config", "P overhead", "P", "T overhead", "T", "S", "F", "K", "total"], sc_rows) + "\n")
    report.append("## Sensitivity (ranking by total score)\n\n" +
                  md_table(["db", "scenario", "ranking"], sens_rows) + "\n")

    # ---- P per workload detail
    rows = []
    for db in DBS:
        for c in CONFIGS[1:]:
            line = [db, c]
            for w in P_SET:
                b, x = groups[(db, "100k", "1", w, "C0")], groups[(db, "100k", "1", w, c)]
                t0, t1 = st.median(col(b, "throughput")), st.median(col(x, "throughput"))
                q0, q1 = st.median(col(b, "p95_ms")), st.median(col(x, "p95_ms"))
                line.append(f"{50 * ((t0 / t1 - 1) + (q1 / q0 - 1)):+.0f}%")
            rows.append(line)
    report.append("## P per workload (mean of throughput slowdown and p95 rise)\n\n" +
                  md_table(["db", "config"] + P_SET, rows) + "\n")

    text = "\n".join(report)
    with open(os.path.join(args.out, "report.md"), "w") as f:
        f.write(text)
    print(text)
    print(f"\nFiles written to {args.out}/ (report.md, summary.csv, overhead.csv, scores.csv)")


if __name__ == "__main__":
    main()
