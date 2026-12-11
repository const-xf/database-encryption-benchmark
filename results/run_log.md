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
