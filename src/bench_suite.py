"""Balanced scoreboard: 15 workloads where each system can win or lose (PostgreSQL vs DuckDB).

Why this exists: scans and aggregates favour a column store by design, so a benchmark made only of them says
little. Here the workloads come in five groups, and the expected winner of each one is written down in
common.SUITE before anything is measured:

  A  Analytics        aggregates, top-k per image, one day by hour           expected: DuckDB
  B  Selective reads  rare class, one image, one minute, point lookup         expected: PostgreSQL (with indexes)
  C  Writes           single-row insert, point update, batch insert, delete   mostly PostgreSQL, batch: DuckDB
  D  Concurrency      many clients doing lookups / single-row inserts
  E  Load and size    CSV load time, size on disk                             expected: DuckDB

Both setups independently load the same CSV and enforce the same primary key.
PostgreSQL adds three secondary B-tree indexes and DuckDB adds an image ART index.
The scoreboard compares the BEST setup of each system for every workload. Indexes cost something (slower writes,
more disk), and that cost is measured too (the untuned and tuned columns of C1, C2 and E1, E2).

Caveats (also in the report): PostgreSQL timings include the client-server round trip (psql), DuckDB is embedded;
PostgreSQL clients are separate processes, DuckDB clients are threads of one process; default durability settings;
 warm cache; both systems get the same statements and parameters.
"""
import argparse
import csv
import datetime as dt
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

from bench_duckdb import run_script, time_queries as duck_time_queries
from bench_oltp import (INSERT_VALUES, WARMUP, Ids, batch_sql, duck_concurrent, duck_times, insert_sql, lock_test,
                        lookup_sql, pg_concurrent, pg_times, stats)
from bench_postgres import TIME_RE, Psql, time_queries as pg_time_queries
from common import (CSV_COLUMNS, RESULTS_DIR, SQL_DIR, SUITE_QUERIES, csv_path, env_info,
                    load_meta, read_query, result_check, run_sql_file_text, save_json, summarize)


class PgEngine:
    name = "postgres"

    def __init__(self, a, dataset):
        self.pg = Psql(a.psql, a.host, a.port, a.user, a.db)
        self.dataset = dataset

    def load(self):
        self.pg.run((SQL_DIR / "schema_postgres.sql").read_text(encoding="utf-8"))
        t0 = time.perf_counter()
        self.pg.run(f"\\copy detections FROM '{csv_path(self.dataset).resolve().as_posix()}' WITH (FORMAT csv, HEADER true)\n")
        copy_s = time.perf_counter() - t0
        t0 = time.perf_counter()
        self.pg.run("ANALYZE detections;\nCHECKPOINT;\n")
        return copy_s, time.perf_counter() - t0

    def size_bytes(self):
        self.pg.run("CHECKPOINT;")
        return int(self.pg.scalar_row("SELECT pg_total_relation_size('detections')")[0])

    def tune(self):
        t0 = time.perf_counter()
        self.pg.run(run_sql_file_text("tuning_postgres.sql") + "\nCHECKPOINT;\n")
        return time.perf_counter() - t0

    def row(self, sql):
        return self.pg.scalar_row(sql)

    def rows(self, sql):
        return self.pg.rows(sql)

    def append_csv(self, path):
        sql = f"\\copy detections FROM '{path.resolve().as_posix()}' WITH (FORMAT csv, HEADER true)"
        timings = TIME_RE.findall(self.pg.run(f"\\timing on\n{sql}\n"))
        if len(timings) != 1:
            raise RuntimeError("Expected one psql timing for batch COPY")
        return float(timings[0]) / 1000

    def query_times(self, sqls, repeats):
        return pg_time_queries(self.pg, sqls, [], repeats)

    def op_times(self, sqls):
        return pg_times(self.pg, sqls)

    def concurrent(self, per_client):
        scripts = [f"\\o {os.devnull}\n" + "\n".join(s + ";" for s in ops) + "\n" for ops in per_client]
        return pg_concurrent(self.pg, scripts)

    def explain(self, sql):
        return self.pg.run("EXPLAIN (ANALYZE, BUFFERS) " + sql + ";").rstrip()

    def close(self):
        pass


class DuckEngine:
    name = "duckdb"

    def __init__(self, dataset, work_dir):
        import duckdb
        self.dataset = dataset
        self.duckdb = duckdb
        self.db_file = work_dir / "suite.duckdb"
        self.con = None

    def load(self):
        self.close()
        for p in (self.db_file, Path(str(self.db_file) + ".wal")):
            if p.exists():
                p.unlink()
        self.con = self.duckdb.connect(str(self.db_file))
        run_script(self.con, (SQL_DIR / "schema_duckdb.sql").read_text(encoding="utf-8"))
        t0 = time.perf_counter()
        self.con.execute(f"COPY detections FROM '{csv_path(self.dataset).resolve().as_posix()}' (FORMAT csv, HEADER true)")
        copy_s = time.perf_counter() - t0
        t0 = time.perf_counter()
        self.con.execute("CHECKPOINT")
        return copy_s, time.perf_counter() - t0

    def size_bytes(self):
        self.con.execute("CHECKPOINT")
        return self.db_file.stat().st_size

    def tune(self):
        t0 = time.perf_counter()
        run_script(self.con, run_sql_file_text("tuning_duckdb.sql"))
        self.con.execute("CHECKPOINT")
        return time.perf_counter() - t0

    def row(self, sql):
        r = self.con.execute(sql).fetchone()
        return list(r) if r else []

    def rows(self, sql):
        return self.con.execute(sql).fetchall()

    def append_csv(self, path):
        start = time.perf_counter()
        self.con.execute(f"COPY detections FROM '{path.resolve().as_posix()}' (FORMAT csv, HEADER true)")
        return time.perf_counter() - start

    def query_times(self, sqls, repeats):
        return duck_time_queries(self.con, sqls, repeats)

    def op_times(self, sqls):
        return duck_times(self.con, sqls)

    def concurrent(self, per_client):
        return duck_concurrent(self.con, per_client)

    def explain(self, sql):
        return "\n".join(str(row[-1]) for row in self.rows("EXPLAIN ANALYZE " + sql)).rstrip()

    def close(self):
        if self.con is not None:
            self.con.close()
            self.con = None


def image_samples(eng):
    return eng.rows("""
        WITH sizes AS (
            SELECT image_id, count(*) AS detections FROM detections GROUP BY image_id
        ), ranked AS (
            SELECT *, row_number() OVER (ORDER BY detections, image_id) AS pos,
                   count(*) OVER () AS n FROM sizes
        )
        SELECT image_id, detections FROM ranked
        WHERE pos IN (floor((n - 1) * 0.25) + 1, floor((n - 1) * 0.50) + 1,
                      floor((n - 1) * 0.95) + 1)
        ORDER BY pos
    """)


def run_engine(eng, a, work_dir):
    wl, detail, plans = {}, {}, {"untuned": {}, "tuned": {}}
    out = dict(workloads=wl, detail=detail, checks={}, starts={}, plans=plans,
               concurrency={"read": {}, "write": {}, "mixed": {}})

    def put(wid, phase, value, det=None):
        wl.setdefault(wid, {"untuned": None, "tuned": None})[phase] = value
        if det is not None:
            detail[f"{wid}.{phase}"] = det

    for phase in ("untuned", "tuned"):
        print(f"\n=== {eng.name}, {phase}: loading {a.dataset} ===")
        copy_s, finish_s = eng.load()
        build_s = eng.tune() if phase == "tuned" else 0
        size_mb = eng.size_bytes() / 1e6
        put("E1", phase, copy_s + finish_s + build_s,
            dict(copy_s=copy_s, finish_s=finish_s, build_s=build_s))
        put("E2", phase, size_mb)
        if phase == "tuned":
            out["index"] = dict(build_s=build_s, extra_mb=size_mb - wl["E2"]["untuned"])

        row_count, min_id, max_id = map(int, eng.row("SELECT count(*), min(det_id), max(det_id) FROM detections"))
        # Select real IDs, including on datasets where detection IDs are not contiguous.
        mid = eng.row(f"SELECT detected_at FROM detections WHERE det_id >= {(min_id + max_id) // 2} ORDER BY det_id LIMIT 1")
        minute = dt.datetime.fromisoformat(str(mid[0])).replace(second=0, microsecond=0)
        params = dict(load_meta(a.dataset)["params"], M_FROM=str(minute), M_TO=str(minute + dt.timedelta(minutes=1)))
        out["params"] = params
        out["starts"][phase] = dict(rows=row_count, min_det_id=min_id, max_det_id=max_id)
        if row_count != load_meta(a.dataset)["rows"]:
            raise RuntimeError(f"{eng.name} loaded {row_count} rows for {a.dataset}, which disagrees with its metadata")
        samples = [dict(image_id=int(image), rows=int(rows)) for image, rows in image_samples(eng)]
        out["image_samples"] = samples

        queries = {
            wid: (filename, read_query(filename, params))
            for wid, (filename, _) in SUITE_QUERIES.items() if wid != "B2"
        }
        filename = SUITE_QUERIES["B2"][0]
        for j, sample in enumerate(samples, start=1):
            queries[f"B2.{j}"] = (filename, read_query(filename, dict(IMAGE=sample["image_id"])))

        checks = {wid: result_check(filename, eng.rows(sql)) for wid, (filename, sql) in queries.items()}
        out["checks"][phase] = checks
        if phase == "tuned" and (checks != out["checks"]["untuned"] or out["starts"][phase] != out["starts"]["untuned"]):
            raise RuntimeError(f"{eng.name} tuned and untuned phases did not start with the same results")
        for wid, check in checks.items():
            if check["rows"] == 0:
                print(f"  WARNING: {wid} returned no rows")

        slow = ("A1", "A2", "A3", "B1")
        for wid, stats_ in zip(slow, eng.query_times([queries[w][1] for w in slow], a.repeats)):
            put(wid, phase, stats_["median"] * 1000, stats_)
        fast = [wid for wid in queries if wid.startswith("B2.") or wid == "B3"]
        image_times = []
        for wid, stats_ in zip(fast, eng.query_times([queries[w][1] for w in fast], a.fast_repeats)):
            if wid == "B3":
                put(wid, phase, stats_["median"] * 1000, stats_)
            else:
                sample = samples[int(wid.split(".")[1]) - 1]
                image_times.append(dict(sample, median_ms=stats_["median"] * 1000, timing_s=stats_))
        put("B2", phase, statistics.median(v["median_ms"] for v in image_times), image_times)

        # Use independent seeds and keep plan collection from consuming workload IDs.
        rng = random.Random(42)
        ids = Ids(max_id + 1)
        lookup_ids = range(min_id, max_id + 1)
        if row_count != len(lookup_ids):
            lookup_ids = [int(row[0]) for row in eng.rows("SELECT det_id FROM detections ORDER BY det_id")]
        warmup = [lookup_sql(i) for i in lookup_ids[:WARMUP]]
        lookups = [lookup_sql(rng.choice(lookup_ids)) for _ in range(a.lookups)]
        stat = stats(eng.op_times(warmup + lookups)[len(warmup):])
        put("B4", phase, stat["median_ms"], stat)

        for wid in ("A3", "B1", *fast):
            plans[phase][wid] = eng.explain(queries[wid][1])
        plans[phase]["B4"] = eng.explain(lookups[0])

        first = ids.take(a.inserts)
        stat = stats(eng.op_times([insert_sql(first + k) for k in range(a.inserts)]))
        put("C1", phase, stat["median_ms"], stat)
        updates = [f"UPDATE detections SET confidence = 0.99 WHERE det_id = {rng.choice(lookup_ids)}"
                   for _ in range(a.updates)]
        stat = stats(eng.op_times(updates))
        put("C2", phase, stat["median_ms"], stat)
        print(f"  starting rows {row_count:,}, load {wl['E1'][phase]:.2f} s, size {size_mb:.1f} MB")

    # Run the longer write and concurrency workloads on the tuned configuration.
    batches = [batch_sql(ids.take(a.batch), a.batch) for _ in range(a.repeats)]
    batch_stats = summarize(eng.op_times(batches))
    put("C3", "tuned", batch_stats["median"] * 1000, dict(batch_stats, rows=a.batch))
    csv_times = []
    batch_path = work_dir / "append.csv"
    for _ in range(a.repeats):
        first = ids.take(a.batch)
        with batch_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(CSV_COLUMNS)
            writer.writerows((first + i, *INSERT_VALUES) for i in range(a.batch))
        csv_times.append(eng.append_csv(batch_path))
    out["batch_copy"] = dict(summarize(csv_times), rows_per_batch=a.batch)

    def concurrent(kind, readers, writers):
        per_client = [[lookup_sql(rng.choice(lookup_ids)) for _ in range(a.client_reads)] for _ in range(readers)]
        for _ in range(writers):
            first = ids.take(a.client_writes)
            per_client.append([insert_sql(first + j) for j in range(a.client_writes)])
        wall = eng.concurrent(per_client)
        read_ops = readers * a.client_reads
        write_ops = writers * a.client_writes
        k = readers + writers
        out["concurrency"][kind][str(k)] = dict(
            clients=k, readers=readers, writers=writers, wall_s=wall, ops=read_ops + write_ops,
            ops_per_s=(read_ops + write_ops) / wall,
            read_ops=read_ops, write_ops=write_ops, reads_per_s=read_ops / wall, writes_per_s=write_ops / wall,
        )

    for k in a.clients:
        concurrent("read", k, 0)
        concurrent("write", 0, k)
        if k >= 2:
            concurrent("mixed", k // 2, k - k // 2)
            mixed = out["concurrency"]["mixed"][str(k)]
            print(f"  {k} mixed clients: {mixed['reads_per_s']:,.0f} reads/s, {mixed['writes_per_s']:,.0f} writes/s")

    kmax = str(max(a.clients))
    for wid, kind in (("D1", "read"), ("D2", "write")):
        c = out["concurrency"][kind][kmax]
        put(wid, "tuned", 1000 / c["ops_per_s"], dict(clients=c["clients"]))

    inserted = int(eng.row(f"SELECT count(*) FROM detections WHERE det_id > {max_id}")[0])
    if inserted != ids.next - max_id - 1:
        raise RuntimeError(f"{eng.name} wrote {inserted} rows, expected {ids.next - max_id - 1}")
    out["inserted_rows"] = inserted

    if eng.name == "duckdb":
        out["lock"] = lock_test(eng.db_file)

    run = params["RUN"]
    deleted = int(eng.row(f"SELECT count(*) FROM detections WHERE run_id = {run}")[0])
    elapsed = eng.op_times([f"DELETE FROM detections WHERE run_id = {run}"])[0]
    if int(eng.row(f"SELECT count(*) FROM detections WHERE run_id = {run}")[0]):
        raise RuntimeError(f"{eng.name} left rows from deleted run {run}")
    put("C4", "tuned", elapsed * 1000, dict(rows=deleted))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scales", default="S,M,L", help="the largest of these datasets is used")
    ap.add_argument("--repeats", type=int, default=5, help="measured runs for the slow queries (A1-A3, B1)")
    ap.add_argument("--fast-repeats", type=int, default=30, help="measured runs for the fast queries (B2, B3)")
    ap.add_argument("--lookups", type=int, default=1000)
    ap.add_argument("--inserts", type=int, default=1000)
    ap.add_argument("--updates", type=int, default=500)
    ap.add_argument("--batch", type=int, default=5000)
    ap.add_argument("--clients", default="1,2,4,8")
    ap.add_argument("--client-reads", type=int, default=1000, help="lookups per client")
    ap.add_argument("--client-writes", type=int, default=200, help="inserts per client")
    ap.add_argument("--engines", default="postgres,duckdb")
    ap.add_argument("--psql", default="psql")
    ap.add_argument("--host", default=os.environ.get("PGHOST"))
    ap.add_argument("--port", default=os.environ.get("PGPORT"))
    ap.add_argument("--user", default=os.environ.get("PGUSER"))
    ap.add_argument("--db", default=os.environ.get("PGDATABASE", "detbench"))
    ap.add_argument("--out", default=str(RESULTS_DIR))
    a = ap.parse_args(argv)
    a.clients = [int(x) for x in a.clients.split(",")]
    counts = (a.repeats, a.fast_repeats, a.lookups, a.inserts, a.updates, a.batch, a.client_reads, a.client_writes)
    if min(*a.clients, *counts) < 1:
        ap.error("repeat, operation, and client counts must be positive")
    if len(set(a.clients)) != len(a.clients):
        ap.error("client counts must be distinct")

    names = [s.strip() for s in a.scales.split(",")]
    a.dataset = max(names, key=lambda n: load_meta(n)["rows"])
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    result = dict(method_version=2, dataset=a.dataset, rows=load_meta(a.dataset)["rows"], env=env_info(),
                  settings=dict(repeats=a.repeats, fast_repeats=a.fast_repeats, lookups=a.lookups, inserts=a.inserts,
                                updates=a.updates, batch=a.batch, clients=a.clients,
                                client_reads=a.client_reads, client_writes=a.client_writes))
    engines = [e.strip() for e in a.engines.split(",")]
    if not set(engines) <= {"postgres", "duckdb"}:
        ap.error("--engines must list postgres, duckdb, or both")
    with tempfile.TemporaryDirectory(dir=out_dir, prefix="suite-") as directory:
        work_dir = Path(directory)
        if "postgres" in engines:
            pg = PgEngine(a, a.dataset)
            result["postgresql_version"] = pg.row("SELECT version()")[0].split(" on ")[0]
            result["postgresql"] = run_engine(pg, a, work_dir)
        if "duckdb" in engines:
            try:
                duck = DuckEngine(a.dataset, work_dir)
            except ImportError:
                sys.exit("The duckdb package is not installed. Run: pip install duckdb")
            try:
                result["duckdb"] = run_engine(duck, a, work_dir)
                result["duckdb_version"] = duck.duckdb.__version__
            finally:
                duck.close()
    if "postgresql" in result and "duckdb" in result:
        for key in ("params", "starts", "checks", "image_samples", "inserted_rows"):
            if result["postgresql"][key] != result["duckdb"][key]:
                raise RuntimeError(f"PostgreSQL and DuckDB disagree on suite {key}")
    for engine_key, filename in (("postgresql", "postgres"), ("duckdb", "duckdb")):
        if engine_key in result:
            lines = []
            for phase, plans in result[engine_key]["plans"].items():
                for wid, plan in plans.items():
                    lines += [f"-- {wid}, {phase} setup", plan, "", "=" * 70, ""]
            (out_dir / f"explain_suite_{filename}.txt").write_text("\n".join(lines), encoding="utf-8")
    save_json(out_dir / "results_suite.json", result)
    print(f"\nDone: {out_dir / 'results_suite.json'}")


if __name__ == "__main__":
    main()
