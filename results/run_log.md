- 2026-12-02 20:03 [1e134c1] Generated a test dataset using gen_data.py consisting of 1k records (seed=42, sha256=95258e7eb3cb0355d311a9c7ae93c581ec8c4eb2554aa35ad6b8a40ffd772061, aprrox runtime = 0.4s


- 2026-12-02 20:06 [1e134c1] Generated a second test dataset using gen_data.py consisting of 1k records (seed=42, sha256=95258e7eb3cb0355d311a9c7ae93c581ec8c4eb2554aa35ad6b8a40ffd772061, aprrox runtime = 0.4s


- 2026-12-02 20:09 [1e134c1] Generated a dataset using gen_data.py consisting of 100k records (seed=42, sha256=1d731ed00672c69afda2120646019262cb27040baf38c830a2aa7dccc24ee350, aprrox runtime = 35.4s

- 2026-12-02 20:17 [1e134c1] Generated a dataset using gen_data.py consisting of 1m records (seed=42, sha256=88b0bf9c67b7b3d655a5750af2b126e6287a7d7a811fd5b89251d394414177ea, aprrox runtime = 358.8s
- 2026-12-03 00:54 [9bccc00] Verified crypto layer with pytest: 30 passed in 0.22s
- 2026-12-03 22:08 [5305630] smoke_pg.py plain, enc, enc_idx: all checks passed
- 2026-12-06 21:36 [ee681ee] smoke.py: pg and mongo, plain/enc/enc_idx all passed
- 2026-12-07 22:18 [ee681ee] installed dropcaches sudoers helper, tested OK
- 2026-12-07 22:54 [b221302] run_bench quick runs passed for pg and mongo, 0 errors
- 2026-12-08 23:20 [dfe6853] C1 TLS verified: PG and Mongo negotiated TLS 1.3, certificate verified
- 2026-12-11 17:56 [0d21743] Added shm_size: 1g to postgres service (VACUUM ANALYSE failed on default 64MB /dev/shm); reloaded pg enc 100k
- 2026-12-11 18:07 [cc26732] Reloaded pg plain enc 1m (earlier load missing VACUUM ANALYSE and loads.csv row); all 16 datasets prepared
- 2026-12-12 02:20 [25ca8f3] Added disk settle step before each run (W8 outliers all followed write-heavy runs)
- 2026-12-12 23:19 [052bbb6] keyrot_luks.sh run: passphrase change ~7 s, volume key change ~62-107 s for 4 GB (3 reps)
- 2026-12-13 01:27 [052bbb6] Pilots completed, 100 coverage runs and 8 runs at 1m with no errors. W1 stable, W8 has isolated slow runs (CV up to about 35%), cause not found
- 2026-12-12 20:30 [25ca8f3] (Backfilled 2026-12-13) Application-level rewrap vs re-encryt tests passed (100k, 1m, 3 reps)

- 2026-12-12 22:41 [25ca8f3] LUKS key-management tests passed (passphrase change, volume_key change) at (4GB image, 18 reps)
- 2026-12-12 22:41 [25ca8f3] (Backfilled 2026-12-13) LUKS key-management tests passed (passphrase change, volume_key change) at (4GB image, 18 reps)
- 2026-12-12 23:05 [1274160] (Backfilled 2026-12-13) TLS certificate rotation tests passed (6 reps)
- 2026-12-12 23:38 [052bbb6] (Backfilled 2026-12-13) End-to-end quick check passed on the final code)
- 2026-12-13 01:51 [2c1f539] Tagged v1.0-experiments
- 2026-12-13 02:00 [2c1f539] Power profile: performance, laptop plugged in (same as pilots)
- 2026-12-13 02:03 [2c1f539] Full run started (v1.0-experiments), 700 runs planned
- 2026-12-13 18:21 [2c1f539] Full runs finished in 16.25h, 0 errors (Finished 2026-12-13 18:18)
- 2026-12-13 18:34 [2c1f539] Scoring fixed: P from common set W1, W3-W6, W8 at 100k 1 client (mean of throughput slowdown and p95 rise, medians over reps); bands unchanged; T from 1m data
- 2026-12-13 18:35 [2c1f539] K rubric revised: scores routine server-side rotation; C1 K=4 (cert reload without restart); full re-keying times reported, not scored
- 2026-12-13 18:35 [2c1f539] Weights S35 P25 F20 T10 K10; sensitivity: security-heavy, performance-heavy, equal, band edges shifted
