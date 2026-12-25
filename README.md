# Database Encryption Benchmark: PostgreSQL 16 vs MongoDB 7

Code, data and results for a comparative study of database encryption techniques. Five configurations are implemented identically on both engines and measured on one laptop:

| Config | What it is |
|---|---|
| C0 | Baseline, no encryption |
| C1 | TLS 1.3 in transit (self-signed certificate, server authentication only) |
| C2 | LUKS2 volume encryption (aes-xts-plain64) against a plain volume, both loop-mounted ext4 on the same disk |
| C3 | Application-level field encryption (AES-256-GCM, envelope keys) |
| C4 | C3 plus an HMAC-SHA256 blind index on email |

Eight workloads (W1-W8) are run at 100K and 1M records, with 1 and 16 clients, five repetitions each. The paper reports medians with minimum-maximum ranges, exact Mann-Whitney U tests, key-management costs and a weighted scoring model with sensitivity analysis.

Paper: Database Encryption Techniques: A Comparative Analysis of Performance, Storage, and Security Trade-Offs on PostgreSQL and MongoDB

## Repository layout

```
src/
  gen_data.py       seeded synthetic dataset generator
  crypto.py         key handling, AES-256-GCM, key wrapping, HKDF, HMAC
  codec.py          plain / encrypted record codecs (C0-C2, C3, C4)
  db_pg.py          PostgreSQL adapter
  db_mongo.py       MongoDB adapter
  workloads.py      workloads W1-W8
  run_bench.py      experiment runner (prepare, run)
  analyse.py        statistics and scoring; writes results/analysis/
  make_figures.py   figures; writes results/figures/
  smoke.py          functional check of an adapter and codec
  check_tls.py      checks that TLS 1.3 is negotiated (C1)
  keyrot_app.py     C3/C4 key rewrap and re-encryption timing
  keyrot_tls.py     C1 certificate rotation timing
  test_crypto.py    30 unit tests of the cryptographic layer
  pilot_summary.py  summary of pilot runs (needs pilot CSVs, not included)
scripts/keyrot_luks.sh   C2 passphrase vs volume-key change timing (sudo)
docker-compose.yml       PostgreSQL and MongoDB (profiles: pg, mongo; 2 CPUs, 4 GB each)
docker-compose.tls.yml   override that enables TLS 1.3 (C1)
mount_volumes.sh / unmount_volumes.sh   mount the C2 volumes
logrun.sh                appends to results/run_log.md
results/                 raw data, analysis, figures, logs (see below)
docs/screenshots/        screenshots of execution
```

## What is included and what is not

Included: all source code, raw results (`results/results.csv`, 700 planned runs, 680 measured, 20 unsupported by design, 0 errors), dataset load sizes (`results/loads.csv`), key-management timings (`results/keyrot_*.csv`), analysis output, figures, run log and environment records.

Not included, for security or size: `keys/`, `certs/`, `.env`, `data/` (generated datasets), pilot and quick-run CSVs, and iostat logs. Datasets are reproducible with `gen_data.py` (fixed seed). Keys and certificates must be created on your own machine. Never commit them.

## Requirements

- Linux (the experiments used Zorin OS 18.1, Ubuntu 24.04 base, kernel 7.0.0-44-generic), Python 3.12, git
- Docker Engine with the Compose plugin (the paper used Docker 29.10.1 and Compose 5.8.0). Your user must be in the `docker` group, or prefix `docker` commands with `sudo`. The `postgres:16` and `mongo:7` images are downloaded on first use. Check the installation with `docker run --rm hello-world`.
- `cryptsetup` and sudo, only for C2 and the LUKS key test
- About 16 hours for the full run. A short check is described below.

Tested versions are in `results/software_versions.txt`; Python packages are pinned in `requirements.txt`.

## Setup

Run all commands from the repository folder, whatever you named it after cloning.

```bash
git clone https://github.com/<your-username>/database-encryption-benchmark.git
cd database-encryption-benchmark
python3 -m venv .venv
source .venv/bin/activate          # shows (.venv) in the prompt
pip install -r requirements.txt
```

Create a `.env` file in the repository folder (it is not committed):

```
PG_PASSWORD=choose-a-password
MONGO_PASSWORD=choose-a-password
```

The runner sets `DATA_DIR` itself for each configuration, so `.env` does not need it and should not be changed between configurations. The two mount points are fixed in `src/run_bench.py` as `/mnt/plaindb` (C0, C1, C3, C4) and `/mnt/encdb` (C2 encrypted volume), so create the volumes at those paths. For manual `docker compose` commands, set `DATA_DIR` on the command line as in the examples below.

Keys for C3/C4 are created in `keys/` on first use by `src/crypto.py`.

## Quick verification (no databases needed)

```bash
pytest                              # expect: 30 passed
python src/analyse.py --results results/results.csv --loads results/loads.csv --out results/analysis
git status                          # expect a clean tree: the committed analysis is reproduced
```

## Reproducing the experiments

All steps need `(.venv)` active and are run from the repository folder.

**1. Generate the datasets** (seeded, so identical every time):

```bash
python src/gen_data.py --n 1000 --out data/users_1k.jsonl
python src/gen_data.py --n 100000
python src/gen_data.py --n 1000000
```

**2. Functional (smoke) test.** This drops and recreates the `users` table or collection in the `bench` database, so point `DATA_DIR` at a scratch folder:

```bash
mkdir -p /tmp/smoke-data/pg /tmp/smoke-data/mongo
set -a; source .env; set +a
DATA_DIR=/tmp/smoke-data docker compose --profile pg up -d
python src/smoke.py --db pg --variant enc_idx      # also: plain, enc
DATA_DIR=/tmp/smoke-data docker compose --profile pg down
```

For MongoDB use `--profile mongo` and `--db mongo`.

**3. TLS check (C1).** Create a self-signed certificate in `certs/` (from the repository folder):

```bash
mkdir -p certs && cd certs
openssl req -x509 -newkey rsa:3072 -nodes -keyout server.key -out server.crt -days 365 \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
cat server.key server.crt > server.pem      # MongoDB needs the key and certificate in one file
chmod 600 server.key server.pem
cd ..
```

Then, with a scratch `DATA_DIR` as in step 2:

```bash
DATA_DIR=/tmp/smoke-data docker compose -f docker-compose.yml -f docker-compose.tls.yml --profile pg up -d
python src/check_tls.py --db pg
DATA_DIR=/tmp/smoke-data docker compose -f docker-compose.yml -f docker-compose.tls.yml --profile pg down
```

**4. C2 volumes (one-off setup).** C2 compares a LUKS2 volume with a plain volume, both loop-mounted ext4 images on the same disk. Create them once (sudo; `cryptsetup luksFormat` asks you to type `YES` in capitals and choose a passphrase, and cryptsetup 2.7.0 creates LUKS2 by default; add `--type luks2` on older versions):

```bash
sudo mkdir -p /data
# Plain volume
sudo fallocate -l 20G /data/plain.img
sudo mkfs.ext4 -F /data/plain.img
sudo mkdir -p /mnt/plaindb
sudo mount -o loop /data/plain.img /mnt/plaindb
# Encrypted volume
sudo fallocate -l 20G /data/encrypt.img
sudo cryptsetup luksFormat /data/encrypt.img
sudo cryptsetup open /data/encrypt.img encdb
sudo mkfs.ext4 /dev/mapper/encdb
sudo mkdir -p /mnt/encdb
sudo mount /dev/mapper/encdb /mnt/encdb
# Database folders (the database containers run as user 999)
sudo mkdir -p /mnt/plaindb/pg /mnt/plaindb/mongo /mnt/encdb/pg /mnt/encdb/mongo
sudo chown -R 999:999 /mnt/plaindb/pg /mnt/plaindb/mongo /mnt/encdb/pg /mnt/encdb/mongo
```

After a reboot, `./mount_volumes.sh` mounts both volumes again (sudo and the LUKS passphrase) and `./unmount_volumes.sh` unmounts them.

**5. Run the benchmark.** Both volumes must be mounted and the page-cache drop helper installed (`--no-dropcache` skips it, but the paper did not).

```bash
python src/run_bench.py prepare                       # load datasets once (resumable)
python src/run_bench.py run                           # run the matrix (resumable)
```

Options (`python src/run_bench.py run --help`): `--quick` (1k-record smoke run), `--db {pg,mongo,both}`, `--sizes {1k,100k,1m}`, `--configs C0..C4`, `--workloads W1..W8`, `--reps`, `--warmup`, `--measure`, `--w5-batches`, `--w7-scans`, `--settle`, `--no-dropcache`, `--out`, `--seed`. Defaults for a full run are 5 repetitions, 15 s warm-up, 60 s measurement, 20 W5 batches and 10 W7 scans; `--quick` uses 1 repetition, 1 s, 3 s and 2 batches. Run order is shuffled with a fixed seed (2026). The full run is resumable if interrupted. A normal run writes `results/results.csv`, a `--quick` run writes `results/quick.csv`, and `--out <path>` overrides this. Dataset loads are always appended to `results/loads.csv`.

A short check (writes `results/quick.csv`):

```bash
python src/run_bench.py prepare --quick
python src/run_bench.py run --quick --db pg
```

`prepare` appends to `results/loads.csv`, which is part of the committed results. After a trial, restore it with `git checkout -- results/loads.csv`.

**6. Analyse and plot.**

```bash
python src/analyse.py --results results/results.csv --loads results/loads.csv --out results/analysis
python src/make_figures.py                 # writes results/figures/ as PNG and PDF
```

Options: `--results`, `--loads`, `--out` (default `results/figures`) and `--formats png pdf`. The key-management figure also reads `results/keyrot_tls.csv`, `results/keyrot_app.csv` and `results/keyrot_luks*.csv`. `results/analysis/report.md` holds every table quoted in the paper.

**7. Key-management tests.** These need the volumes mounted and no benchmark or containers running. They append to `results/keyrot_*.csv`, so back up or restore those files with `git checkout -- results/keyrot_app.csv results/keyrot_tls.csv results/keyrot_luks.csv` after a trial.

```bash
python src/keyrot_tls.py --db pg --reps 1
python src/keyrot_app.py --db pg --sizes 100k --reps 1
bash scripts/keyrot_luks.sh 1 1          # SIZE_GB REPS, uses a throw-away image, needs sudo
```

## Results

Full tables are in `results/analysis/report.md`. All values are medians of five repetitions, relative to C0 on the same engine (positive means worse).

| Figure | Content |
|---|---|
| `fig2_throughput_slowdown` | Throughput slowdown by workload and configuration |
| `fig3_p95_latency` | p95 latency overhead |
| `fig4_storage` | Storage overhead (data plus indexes) |
| `fig5_scale_concurrency` | Slowdown for W1 and W8 by data size and client count |
| `fig6_key_management` | Key-management operation times |
| `fig7_scores` | Weighted scores with sensitivity range |
| `figS1_run_to_run_variation` | Run-to-run variation (appendix) |
| `figS2_cpu_16_clients` | CPU use at 16 clients (appendix) |

![Slowdown by data size and client count](results/figures/fig5_scale_concurrency.png)

*Slowdown factor against C0 (1 = same).*

![Weighted scores](results/figures/fig7_scores.png)

## Screenshots of execution

| File in `docs/screenshots/` | Shows |
|---|---|
| `01-pytest-30-passed.png` | 30 unit tests passing in a fresh clone |
| `02-results-csv-rows.png` | 701 lines in `results.csv` (header plus 700 runs) |
| `03-run-log-full-run.png` | Run log: tag, 700 runs, 16.25 h, 0 errors |
| `04-report-data-check.png` | Data check and stability summary |
| `05-report-pg-100k-slowdown.png` | PostgreSQL 100K throughput slowdown table |
| `06-analyse-reproduction.png` | `analyse.py` run in a fresh clone |
| `07-scores-and-clean-git-status.png` | Scores, and a clean `git status` (results reproduced) |
| `08-smoke-postgresql.png`, `09-smoke-mongodb.png` | Smoke tests (1,000 records, scratch data) |
| `10-tls-mongodb.png`, `11-tls-postgresql.png` | TLS 1.3 negotiated, certificate verified |
| `12-key-tests-postgresql.png`, `13-key-tests-mongodb.png` | Single-repetition key-management tests on a 1 GB image |
| `14-figure-scalability.png` | Scalability figure |
| `15-quick-run-start.png`, `16-quick-run-end.png` | Quick benchmark run (PostgreSQL, 1k records): 50 runs, 0 errors, `quick_demo.csv` |

The smoke, TLS and key-test screenshots are functional demonstrations. The reported figures come from the full run in `results/`.

## Seeds

- Dataset generation (`gen_data.py`): seed 42
- Run order shuffle (`run_bench.py`): seed 2026
- Per-client operation sequence (`workloads.py`): derived from `crc32(workload|n|client_id|rep)`, so it is identical across configurations

## Provenance notes

- The experiments ran at tag `v1.0-experiments` (commit `2c1f539`). Later commits add analysis, figures, documentation and fixes to usage notes only.
- `results/keyrot_*.csv` were produced by earlier commits (one with uncommitted changes); the LUKS statistics pool `keyrot_luks.csv` and `keyrot_luks_earlier.csv` (n = 18).
- `results/loads.csv` has 24 rows: 8 smoke-test loads of 1,000 records and the 16 final datasets.
- `results/system_info.txt` was captured under kernel 7.0.0-43; `environment.txt` and the experiments used 7.0.0-44.
- Findings are relative to C0 on one laptop with client and database sharing the host. See the paper for limitations.


