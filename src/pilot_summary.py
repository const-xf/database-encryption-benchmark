#!/usr/bin/env python3
"""Summarise run-to-run variation in a pilot results file.

  python src/pilot_summary.py results/pilot.csv
Shows, for every (db, config, workload, size, clients) group with 2+ repetitions,
the mean throughput, the coefficient of variation (CV = SD / mean) of throughput
and of p95 latency, and the number of errors. Needs only the standard library.
"""
import csv
import statistics as st
import sys
from collections import defaultdict

path = sys.argv[1] if len(sys.argv) > 1 else "results/pilot.csv"
groups = defaultdict(list)
errors = defaultdict(int)
for r in csv.DictReader(open(path, newline="")):
    key = (r["db"], r["config"], r["workload"], r["size"], r["clients"])
    if r["unsupported"] == "1" or not r["throughput"]:
        continue
    groups[key].append((float(r["throughput"]), float(r["p95_ms"]) if r["p95_ms"] else None))
    errors[key] += int(r["errors"] or 0)


def cv(values):
    values = [v for v in values if v is not None]
    if len(values) < 2 or st.mean(values) == 0:
        return None
    return st.stdev(values) / st.mean(values) * 100


rows = []
for key, vals in groups.items():
    thr = [v[0] for v in vals]
    p95 = [v[1] for v in vals]
    rows.append((key, len(vals), st.mean(thr), cv(thr), cv(p95), errors[key]))

rows = [r for r in rows if r[3] is not None]
rows.sort(key=lambda r: -r[3])
print(f"{'db':6}{'cfg':5}{'wl':4}{'size':6}{'cl':>3}{'reps':>5}{'mean ops/s':>12}{'CV thr %':>10}{'CV p95 %':>10}{'errors':>8}")
for (db, cfg, wl, size, cl), n, mean, c_t, c_p, e in rows:
    print(f"{db:6}{cfg:5}{wl:4}{size:6}{cl:>3}{n:>5}{mean:>12.1f}{c_t:>10.1f}{(c_p if c_p is not None else float('nan')):>10.1f}{e:>8}")
if rows:
    cvs = [r[3] for r in rows]
    print(f"\ngroups: {len(rows)}  median CV: {st.median(cvs):.1f}%  max CV: {max(cvs):.1f}%  "
          f"groups above 5%: {sum(c > 5 for c in cvs)}  total errors: {sum(r[5] for r in rows)}")
else:
    print("No group has 2 or more repetitions yet.")
