# PostgreSQL vs. DuckDB for object-detection metadata

Which database works better for summarizing millions of detections, and which responds faster when a reviewer opens one image? This Modern Database Systems semester project compares those tasks on the same synthetic records, along with data loading, updates, deletes, and concurrent reads and inserts.

[Query timings (CSV)](results/summary.csv) · [Full benchmark results (JSON)](results/results_suite.json)

## Results at a glance

On 4,876,407 detections, DuckDB finished the grouped summary about 16.5 times as fast as PostgreSQL. With secondary indexes, PostgreSQL returned the sampled images about 11 times as fast as DuckDB. The choice of ingestion method also mattered.

| Workload | PostgreSQL | DuckDB |
| --- | ---: | ---: |
| Grouped counts and mean confidence, baseline | 1,276.18 ms | 77.16 ms |
| Image lookup, baseline | 374.35 ms | 5.67 ms |
| Image lookup, tuned | 1.44 ms | 16.09 ms |
| Initial CSV load, baseline | 56.19 s | 7.72 s |
| Storage after loading, baseline | 650.9 MB | 132.1 MB |
| Append 5,000 rows with one INSERT, tuned | 265.09 ms | 1,802.35 ms |
| Append 5,000 rows with CSV COPY, tuned | 115.18 ms | 129.54 ms |
| Four readers and four writers, tuned | 10,752 ops/s | 1,180 ops/s |

Lower values are better except for throughput. These measurements come from the [large-dataset suite](results/results_suite.json) on Windows 10 with eight logical CPUs, Python 3.12.10, PostgreSQL 18.6, and DuckDB 2.0.1. The [scaling experiment](results/summary.csv) ran separately, so its timings differ slightly.

## Run the benchmark

The following commands use PowerShell from the repository root. Python 3.12 is the reference version. The dependencies are unpinned, so a new installation may use different versions.

### 1. Set up Python

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
```

For a quick check without PostgreSQL, run the small DuckDB benchmark. The script generates missing synthetic data automatically.

```powershell
& $python src/run_all.py --skip postgres --scales S --suite-light --out runs/duckdb/results --report-out runs/duckdb/report
```

### 2. Prepare PostgreSQL

> [!WARNING]
> Use a dedicated test database. The benchmark drops and recreates the `detections` table and issues `CHECKPOINT`. Run it on a local test instance with a role that can perform both operations.

Install the PostgreSQL client tools on the host. The scripts call `psql` even if the server runs in Docker. Choose **one** server setup below. Both examples use the local `postgres` role and port 5432.

**Existing PostgreSQL server** — Create the database once. If you already have a dedicated `detbench` database, skip the `createdb` command.

```powershell
$env:PGPASSWORD = (Get-Credential -UserName postgres -Message "Local PostgreSQL login").GetNetworkCredential().Password
createdb -h 127.0.0.1 -p 5432 -U postgres detbench
```

**Docker Compose** — Make sure port 5432 is free. Choose a password for the local container. Compose creates the database on first initialization.

```powershell
$env:DBMS_POSTGRES_PASSWORD = (Get-Credential -UserName postgres -Message "Local Docker database password").GetNetworkCredential().Password
$env:PGPASSWORD = $env:DBMS_POSTGRES_PASSWORD
docker compose up -d
```

Check the connection before starting. If the container is still initializing, wait for it to become ready and retry.

```powershell
psql -h 127.0.0.1 -p 5432 -U postgres -d detbench -c "SELECT version();"
```

### 3. Compare both engines

Run both engines on the same machine. The short run checks the workflow. The full run benchmarks all three scales and runs the workload suite on the largest one.

```powershell
$pg = @("--host", "127.0.0.1", "--port", "5432", "--user", "postgres", "--db", "detbench")

# Quick comparison
& $python src/run_all.py @pg --scales S --suite-light --out runs/quick/results --report-out runs/quick/report

# Full comparison
& $python src/run_all.py @pg --scales S,M,L --out runs/full/results --report-out runs/full/report
```

Open `runs/full/report/report.docx` for the generated report. The output folder also contains figures. JSON measurements, query plans, DuckDB files, and `summary.csv` go into `runs/full/results/`. Choose new output paths to retain previous runs. Omitting the output flags writes into the repository's `results/` and `report/` directories.

When finished, stop the container if you used Compose, then clear the session credentials.

```powershell
# Docker users only, before clearing the password
docker compose stop

Remove-Item Env:PGPASSWORD, Env:DBMS_POSTGRES_PASSWORD -ErrorAction SilentlyContinue
```

## Experimental design

Each record describes one detected object, including its image, model run, class, confidence, bounding box, and timestamp. The project measures database performance after inference. It does not train a model or evaluate detection accuracy.

| Dataset | Rows | Metadata |
| --- | ---: | --- |
| S | 91,211 | [S.meta.json](data/S.meta.json) |
| M | 934,886 | [M.meta.json](data/M.meta.json) |
| L | 4,876,407 | [L.meta.json](data/L.meta.json) |

The [generator](src/generate_data.py) uses seed 42 by default. Large CSV and database files stay local. Dataset L covers 5,000 images across ten model runs. The generator writes records in run and image order, which can help time filters skip groups of rows.

| Suite | Operations |
| --- | --- |
| A1–A3 | Grouped summaries, top three detections per image, hourly aggregation for one day |
| B1–B4 | Class and confidence filter, image retrieval, one-minute window, primary-key lookup |
| C1–C4 | Single-row insert, confidence update, multi-row insert, deletion of a model run |
| D1–D2 | Read-only and write-only clients, with mixed traffic reported separately |
| E1–E2 | CSV loading and storage after loading |

- **Starting data.** Both engines reload the same CSV for each configuration and enforce a primary key on `det_id`. The suite checks row counts, ID ranges, and SHA-256 digests of query results. It rounds averages to eight decimal places before comparison.
- **Indexing.** [PostgreSQL](sql/tuning_postgres.sql) adds B-tree indexes on image ID, class with confidence, and timestamp. [DuckDB](sql/tuning_duckdb.sql) adds an adaptive radix tree index on image ID. The tuned configurations use different index sets.
- **Sampling.** The full suite uses a warm-up and five timed analytical executions. It runs each image and minute query 30 times. Image retrieval reports the median of three image-level medians, sampled near the 25th, 50th, and 95th percentiles of detection count.
- **Mixed traffic.** At 2, 4, and 8 clients, half the clients read existing IDs and half insert new IDs. A barrier starts them together. Each reader performs 1,000 lookups and each writer performs 200 inserts. Combined throughput divides completed operations by the time until the last client finishes.

### Interpreting the comparison

PostgreSQL ran first through separate `psql` sessions. DuckDB ran inside Python with a cursor per worker thread. These paths include different client overheads. Each concurrency configuration ran once, so the results describe short trials with a 5:1 read-to-insert ratio. They do not establish sustained capacity or request latency.

Initial loading includes checkpointing and PostgreSQL statistics collection. Storage compares the PostgreSQL relation and its indexes with the complete DuckDB file. The delete test includes rows added earlier in the tuned phase.

## Explore the project

- [Benchmark entry point](src/run_all.py) and [workload suite](src/bench_suite.py)
- [SQL schemas and queries](sql/) and [concurrent client code](src/bench_oltp.py)
- [PostgreSQL plans](results/explain_suite_postgres.txt) and [DuckDB plans](results/explain_suite_duckdb.txt)
- [PostgreSQL scaling results](results/results_postgres.json) and [DuckDB scaling results](results/results_duckdb.json)

### Rebuild the generated report from saved results

After Python setup, copy the saved JSON files to a separate directory. This keeps the published summary intact and requires no running database.

```powershell
New-Item -ItemType Directory -Force runs/saved/results | Out-Null
Copy-Item results/results_*.json runs/saved/results/
& $python src/make_report.py --results runs/saved/results --out runs/saved/report
```

The [report generator](src/make_report.py) produces a benchmark summary. The entire `report/` directory is excluded from Git.

### Use your own YOLO predictions

Use [the converter](src/yolo_to_csv.py) with label folders containing confidence scores. Replace the example paths with your own. The converter defaults to COCO class names. Use `--names visdrone` for VisDrone labels. The example creates simulated timestamps.

```powershell
& $python src/yolo_to_csv.py --name real --simulate-time --run n_640=path/to/labels_640 --run n_960=path/to/labels_960
& $python src/run_all.py --custom real --skip postgres --out runs/real/results --report-out runs/real/report
```

