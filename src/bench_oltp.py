"""Helpers for the scoreboard (bench_suite.py): psql timing, concurrent clients, DuckDB file-lock test.
It can still be run on its own for the original small set of tests below.

Extra measurements: point lookups, single-row inserts and concurrent clients (PostgreSQL vs DuckDB).

The four analytical queries favour a columnar system by design. These extra tests look at the opposite kind
of workload, so that the conclusion about "which system for which workload" rests on numbers, not only on theory.

  1. Point lookup:   SELECT * FROM detections WHERE det_id = <random id>
                     PostgreSQL uses the primary-key index; DuckDB is measured without an index and with an index.
  2. Inserts:        N single-row INSERT statements (each is its own transaction) and one batch INSERT of N rows.
  3. Concurrency:    1, 2, 4, 8 clients, each doing lookups or single-row inserts; throughput = operations / second.
                     PostgreSQL clients are separate psql sessions (processes); DuckDB clients are threads inside
                     one process, because a DuckDB database file can be opened for writing by one process only.
  4. File lock:      a second process tries to open the DuckDB file while the first one holds it.

Notes on fairness: PostgreSQL times include the client-server round trip (psql talks to the server), DuckDB is
embedded and has no such round trip. Both use default durability settings.
"""
import argparse
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

from bench_duckdb import run_script
from bench_postgres import TIME_RE, Psql
from common import DATA_DIR, RESULTS_DIR, SQL_DIR, csv_path, env_info, load_meta, save_json

INSERT_PREFIX = "INSERT INTO detections VALUES "
INSERT_VALUES = (1, "insert_test", 0, "img_ins.jpg", 2, "car", 0.5, 1.0, 2.0, 3.0, 4.0, "2026-03-01 09:00:00")
WARMUP = 200


def lookup_sql(i):
    return f"SELECT * FROM detections WHERE det_id = {i}"


def insert_sql(i):
    return INSERT_PREFIX + repr((i, *INSERT_VALUES))


def batch_sql(first_id, n):
    return INSERT_PREFIX + ", ".join(repr((first_id + k, *INSERT_VALUES)) for k in range(n))


def stats(times):
    t = sorted(times)
    n = len(t)
    return dict(n=n, median_ms=t[n // 2] * 1000, p95_ms=t[min(n - 1, int(0.95 * n))] * 1000,
                mean_ms=sum(t) / n * 1000, ops_per_s=n / sum(t))


class Ids:
    """Hands out unused det_id values for inserts."""
    def __init__(self, start):
        self.next = start

    def take(self, n):
        first = self.next
        self.next += n
        return first


# ---------------------------------------------------------------- PostgreSQL
def pg_times(pg, statements):
    lines = ["\\timing on", f"\\o {os.devnull}"] + [s + ";" for s in statements]
    out = pg.run("\n".join(lines) + "\n")
    times = [float(x) / 1000.0 for x in TIME_RE.findall(out)]
    if len(times) != len(statements):
        sys.exit(f"Expected {len(statements)} timings from psql, got {len(times)}")
    return times


def pg_concurrent(pg, scripts):
    """Runs one psql session per script in parallel. All sessions connect first, then start together."""
    def worker(i, ready):
        with subprocess.Popen(pg.base, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as p:
            try:
                p.stdin.write("SELECT 1;\n")
                p.stdin.flush()
                if p.stdout.readline().strip() != "1":
                    raise RuntimeError("psql failed to connect")
                ready.wait()
                _, err = p.communicate(input=scripts[i])
                if p.returncode:
                    raise RuntimeError(err.strip() or f"psql exited with status {p.returncode}")
            finally:
                if p.poll() is None:
                    p.kill()

    return timed_clients(len(scripts), worker)


def timed_clients(count, run_client):
    """Release connected clients together and invalidate incomplete runs."""
    starts = []
    ready = threading.Barrier(count, action=lambda: starts.append(time.perf_counter()))
    ends = [None] * count
    errors = []

    def worker(i):
        try:
            run_client(i, ready)
            ends[i] = time.perf_counter()
        except threading.BrokenBarrierError:
            return
        except Exception as exc:
            errors.append(f"client {i + 1}: {exc}")
            ready.abort()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors or any(end is None for end in ends):
        raise RuntimeError("Concurrent run failed: " + ("; ".join(errors) or "a client did not finish"))
    return max(ends) - starts[0]


def run_pg(pg, name, a, rng, rows):
    print(f"\n=== PostgreSQL, extra tests on dataset {name} ({rows:,} rows) ===")
    pg.run((SQL_DIR / "schema_postgres.sql").read_text(encoding="utf-8"))
    pg.run(f"\\copy detections FROM '{csv_path(name).resolve().as_posix()}' WITH (FORMAT csv, HEADER true)\n")
    pg.run("ANALYZE detections;")
    pg.run("CHECKPOINT;")
    max_id = int(pg.scalar_row("SELECT max(det_id) FROM detections")[0])
    ids = Ids(max_id + 1)
    res = {}

    sample = rng.randint(1, max_id)
    res["explain_lookup"] = pg.run("EXPLAIN (ANALYZE, BUFFERS) " + lookup_sql(sample) + ";").rstrip()

    look = [rng.randint(1, max_id) for _ in range(a.lookups)]
    t = pg_times(pg, [lookup_sql(i) for i in range(1, WARMUP + 1)] + [lookup_sql(i) for i in look])[WARMUP:]
    res["lookup"] = stats(t)
    print(f"  lookup: median {res['lookup']['median_ms']:.3f} ms, {res['lookup']['ops_per_s']:.0f} per second")

    first = ids.take(a.inserts)
    t = pg_times(pg, [insert_sql(first + k) for k in range(a.inserts)])
    single = stats(t)
    first = ids.take(a.inserts)
    bt = pg_times(pg, [batch_sql(first, a.inserts)])[0]
    res["insert"] = dict(single=single, batch=dict(rows=a.inserts, seconds=bt, rows_per_s=a.inserts / bt))
    print(f"  single-row inserts: {single['ops_per_s']:.0f} per second; batch: {a.inserts / bt:.0f} rows per second")

    res["concurrency"] = {"read": {}, "write": {}}
    for k in a.clients:
        scripts = []
        for _ in range(k):
            ops = [lookup_sql(rng.randint(1, max_id)) for _ in range(a.client_reads)]
            scripts.append(f"\\o {os.devnull}\n" + "\n".join(s + ";" for s in ops) + "\n")
        wall = pg_concurrent(pg, scripts)
        res["concurrency"]["read"][str(k)] = dict(clients=k, ops=k * a.client_reads, wall_s=wall,
                                                  ops_per_s=k * a.client_reads / wall)
        scripts = []
        for _ in range(k):
            first = ids.take(a.client_writes)
            ops = [insert_sql(first + j) for j in range(a.client_writes)]
            scripts.append(f"\\o {os.devnull}\n" + "\n".join(s + ";" for s in ops) + "\n")
        wall = pg_concurrent(pg, scripts)
        res["concurrency"]["write"][str(k)] = dict(clients=k, ops=k * a.client_writes, wall_s=wall,
                                                   ops_per_s=k * a.client_writes / wall)
        print(f"  {k} clients: lookups {res['concurrency']['read'][str(k)]['ops_per_s']:.0f}/s, "
              f"inserts {res['concurrency']['write'][str(k)]['ops_per_s']:.0f}/s")
    return res


# ---------------------------------------------------------------- DuckDB
def duck_times(con, statements):
    out = []
    for s in statements:
        t0 = time.perf_counter()
        con.execute(s).fetchall()
        out.append(time.perf_counter() - t0)
    return out


def duck_concurrent(con, per_client_statements):
    def worker(i, ready):
        with con.cursor() as cur:
            ready.wait()
            for s in per_client_statements[i]:
                cur.execute(s).fetchall()

    return timed_clients(len(per_client_statements), worker)


def lock_test(db_file):
    code = ("import duckdb, sys\n"
            "try:\n"
            "    duckdb.connect(sys.argv[1], read_only=(sys.argv[2] == 'ro'))\n"
            "    print('OK: opened')\n"
            "except Exception as e:\n"
            "    print('ERROR: ' + str(e).splitlines()[0][:220])\n")
    out = {}
    for mode in ("rw", "ro"):
        p = subprocess.run([sys.executable, "-c", code, str(db_file), mode], capture_output=True, text=True)
        out[mode] = (p.stdout.strip().splitlines() or [("ERROR: " + p.stderr.strip()[-200:])])[-1]
    return out


def run_duck(duckdb, name, a, rng, rows):
    print(f"\n=== DuckDB, extra tests on dataset {name} ({rows:,} rows) ===")
    db_file = DATA_DIR / f"{name}_oltp.duckdb"
    for p in (db_file, Path(str(db_file) + ".wal")):
        if p.exists():
            p.unlink()
    con = duckdb.connect(str(db_file))
    # This standalone benchmark keeps its original index-free lookup baseline.
    schema = (SQL_DIR / "schema_duckdb.sql").read_text(encoding="utf-8")
    run_script(con, schema.replace("BIGINT       PRIMARY KEY", "BIGINT       NOT NULL", 1))
    con.execute(f"COPY detections FROM '{csv_path(name).resolve().as_posix()}' (FORMAT csv, HEADER true)")
    con.execute("CHECKPOINT")
    max_id = int(con.execute("SELECT max(det_id) FROM detections").fetchone()[0])
    ids = Ids(max_id + 1)
    res = {}

    look = [rng.randint(1, max_id) for _ in range(a.lookups)]
    t = duck_times(con, [lookup_sql(i) for i in range(1, WARMUP + 1)] + [lookup_sql(i) for i in look])[WARMUP:]
    res["lookup"] = stats(t)
    print(f"  lookup (no index): median {res['lookup']['median_ms']:.3f} ms, {res['lookup']['ops_per_s']:.0f} per second")

    first = ids.take(a.inserts)
    single = stats(duck_times(con, [insert_sql(first + k) for k in range(a.inserts)]))
    first = ids.take(a.inserts)
    bt = duck_times(con, [batch_sql(first, a.inserts)])[0]
    res["insert"] = dict(single=single, batch=dict(rows=a.inserts, seconds=bt, rows_per_s=a.inserts / bt))
    print(f"  single-row inserts: {single['ops_per_s']:.0f} per second; batch: {a.inserts / bt:.0f} rows per second")

    res["concurrency"] = {"read": {}, "write": {}}
    res["concurrency_errors"] = []
    for k in a.clients:
        per = [[lookup_sql(rng.randint(1, max_id)) for _ in range(a.client_reads)] for _ in range(k)]
        wall = duck_concurrent(con, per)
        res["concurrency"]["read"][str(k)] = dict(clients=k, ops=k * a.client_reads, wall_s=wall,
                                                  ops_per_s=k * a.client_reads / wall)
        per = []
        for _ in range(k):
            first = ids.take(a.client_writes)
            per.append([insert_sql(first + j) for j in range(a.client_writes)])
        wall = duck_concurrent(con, per)
        res["concurrency"]["write"][str(k)] = dict(clients=k, ops=k * a.client_writes, wall_s=wall,
                                                   ops_per_s=k * a.client_writes / wall)
        print(f"  {k} clients: lookups {res['concurrency']['read'][str(k)]['ops_per_s']:.0f}/s, "
              f"inserts {res['concurrency']['write'][str(k)]['ops_per_s']:.0f}/s")
    res["lock"] = lock_test(db_file)          # the connection `con` is still open here
    print(f"  second process, read-write open: {res['lock']['rw']}")
    print(f"  second process, read-only open:  {res['lock']['ro']}")

    t0 = time.perf_counter()
    con.execute("CREATE INDEX idx_det_id ON detections(det_id)")
    res["index_build_s"] = time.perf_counter() - t0
    t = duck_times(con, [lookup_sql(i) for i in range(1, WARMUP + 1)] + [lookup_sql(i) for i in look])[WARMUP:]
    res["lookup_index"] = stats(t)
    print(f"  lookup (with index): median {res['lookup_index']['median_ms']:.3f} ms "
          f"(index build {res['index_build_s']:.2f} s)")
    con.close()
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scales", default="S,M,L", help="the largest of these datasets is used")
    ap.add_argument("--lookups", type=int, default=2000)
    ap.add_argument("--inserts", type=int, default=2000)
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

    names = [s.strip() for s in a.scales.split(",")]
    name = max(names, key=lambda n: load_meta(n)["rows"])
    rows = load_meta(name)["rows"]
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    result = dict(dataset=name, rows=rows, env=env_info(),
                  params=dict(lookups=a.lookups, inserts=a.inserts, clients=a.clients,
                              client_reads=a.client_reads, client_writes=a.client_writes))
    engines = [e.strip() for e in a.engines.split(",")]
    if "postgres" in engines:
        pg = Psql(a.psql, a.host, a.port, a.user, a.db)
        result["postgresql"] = run_pg(pg, name, a, rng, rows)
        (out_dir / "explain_postgres_lookup.txt").write_text(result["postgresql"]["explain_lookup"] + "\n", encoding="utf-8")
    if "duckdb" in engines:
        try:
            import duckdb
        except ImportError:
            sys.exit("The duckdb package is not installed. Run: pip install duckdb")
        result["duckdb"] = run_duck(duckdb, name, a, rng, rows)
        result["duckdb_version"] = duckdb.__version__
    save_json(out_dir / "results_oltp.json", result)
    print(f"\nDone: {out_dir / 'results_oltp.json'}")


if __name__ == "__main__":
    main()
