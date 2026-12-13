"""Measurements for PostgreSQL. Works through the psql command-line client (no Python driver needed).

What is measured:
  - load time (\\copy from CSV) and ANALYZE / CHECKPOINT time;
  - table and index size;
  - time of each query (1 warm-up run + N measured runs) in two modes:
    "default" (parallel workers allowed) and "single" (one process);
  - EXPLAIN (ANALYZE, BUFFERS) for every query;
  - result checksums (to confirm both DBMS return the same answers).

The connection comes from arguments or from the usual libpq environment variables (PGHOST, PGPORT ...).
"""
import argparse
import csv
import io
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from common import (QUERIES, RESULTS_DIR, SQL_DIR, csv_path, env_info,
                    load_meta, read_query, result_check, save_json, summarize)

TIME_RE = re.compile(r"^Time: ([\d.]+) ms", re.M)


class Psql:
    def __init__(self, psql, host, port, user, db):
        self.base = [psql, "-X", "-q", "-A", "-t", "-w", "-v", "ON_ERROR_STOP=1", "-d", db]
        if host:
            self.base += ["-h", host]
        if port:
            self.base += ["-p", str(port)]
        if user:
            self.base += ["-U", user]

    def run(self, script):
        p = subprocess.run(self.base, input=script, capture_output=True, text=True)
        if p.returncode != 0:
            sys.exit(f"psql error:\n{p.stderr}\nScript:\n{script[:500]}")
        return p.stdout

    def scalar_row(self, sql):
        out = self.run(sql + ";").strip().splitlines()
        return out[-1].split("|") if out else []

    def rows(self, sql):
        out = self.run(f"COPY ({sql}) TO STDOUT WITH (FORMAT CSV);")
        return list(csv.reader(io.StringIO(out)))


def time_queries(pg, sqls, setup, repeats):
    """One psql session: for every query 1 warm-up + `repeats` measured runs using \\timing."""
    lines = setup + ["\\timing on", f"\\o {os.devnull}"]   # SET before \timing so it is not measured
    for sql in sqls:
        for _ in range(1 + repeats):
            lines.append(sql + ";")
    out = pg.run("\n".join(lines) + "\n")
    times = [float(t) / 1000.0 for t in TIME_RE.findall(out)]   # seconds
    expected = len(sqls) * (1 + repeats)
    if len(times) != expected:
        sys.exit(f"Expected {expected} timings, got {len(times)}. psql output:\n{out[:500]}")
    res = []
    for i in range(len(sqls)):
        chunk = times[i * (1 + repeats):(i + 1) * (1 + repeats)]
        d = summarize(chunk[1:])
        d["first"] = chunk[0]
        d["all"] = chunk
        res.append(d)
    return res


def run_scale(pg, name, repeats, out_dir):
    meta = load_meta(name)
    params = meta["params"]
    csv = csv_path(name).resolve().as_posix()
    print(f"\n=== PostgreSQL, dataset {name}: {meta['rows']:,} rows ===")

    pg.run((SQL_DIR / "schema_postgres.sql").read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    pg.run(f"\\copy detections FROM '{csv}' WITH (FORMAT csv, HEADER true)\n")
    copy_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    pg.run("ANALYZE detections;")
    analyze_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    pg.run("CHECKPOINT;")                      # flush data to disk, like CHECKPOINT in DuckDB
    checkpoint_s = time.perf_counter() - t0
    print(f"  load: {copy_s:.2f} s, ANALYZE: {analyze_s:.2f} s, CHECKPOINT: {checkpoint_s:.2f} s")

    rows, heap, idx, total = pg.scalar_row(
        "SELECT count(*), pg_relation_size('detections'), pg_indexes_size('detections'), "
        "pg_total_relation_size('detections') FROM detections")
    storage = dict(rows=int(rows), table_bytes=int(heap), index_bytes=int(idx), total_bytes=int(total),
                   csv_bytes=csv_path(name).stat().st_size)
    print(f"  table: {int(heap) / 1e6:.1f} MB, index (PK): {int(idx) / 1e6:.1f} MB")

    sqls = [read_query(f, params) for _, _, f, _ in QUERIES]

    # EXPLAIN ANALYZE into a file
    explain_lines = []
    for (qid, title, _, _), sql in zip(QUERIES, sqls):
        out = pg.run(f"EXPLAIN (ANALYZE, BUFFERS) {sql};")
        explain_lines += [f"-- {qid.upper()}: {title}", sql + ";", "", out.rstrip(), "", "=" * 70, ""]
    (out_dir / f"explain_postgres_{name}.txt").write_text("\n".join(explain_lines), encoding="utf-8")

    # Checksums
    checks = {}
    for (qid, _, filename, _), sql in zip(QUERIES, sqls):
        checks[qid] = result_check(filename, pg.rows(sql))
        if checks[qid]["rows"] == 0:
            print(f"  WARNING: query {qid} returned 0 rows with parameters {params}; its timing is not meaningful")

    # Query timings
    configs = {
        "default": [],                                              # parallel workers allowed
        "single": ["SET max_parallel_workers_per_gather = 0;"],     # one process
    }
    timings = {}
    for cfg, setup in configs.items():
        res = time_queries(pg, sqls, setup, repeats)
        timings[cfg] = {qid: r for (qid, *_), r in zip(QUERIES, res)}
        print(f"  [{cfg}] " + ", ".join(f"{qid}={r['median'] * 1000:.0f} ms"
                                         for (qid, *_), r in zip(QUERIES, res)))

    return dict(
        meta=dict(rows=meta["rows"], source=meta["source"], images=meta["images"], runs=meta["runs"],
                  time_simulated=meta.get("time_simulated", False)),
        params=params,
        load=dict(copy_s=copy_s, analyze_s=analyze_s, checkpoint_s=checkpoint_s),
        storage=storage,
        checks=checks,
        timings=timings,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scales", default="S,M,L")
    ap.add_argument("--repeats", type=int, default=5, help="number of measured runs after the warm-up")
    ap.add_argument("--psql", default="psql")
    ap.add_argument("--host", default=os.environ.get("PGHOST"))
    ap.add_argument("--port", default=os.environ.get("PGPORT"))
    ap.add_argument("--user", default=os.environ.get("PGUSER"))
    ap.add_argument("--db", default=os.environ.get("PGDATABASE", "detbench"))
    ap.add_argument("--out", default=str(RESULTS_DIR))
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    pg = Psql(args.psql, args.host, args.port, args.user, args.db)
    version = pg.scalar_row("SELECT version()")[0].split(" on ")[0]
    settings = {}
    for s in ("shared_buffers", "work_mem", "max_parallel_workers_per_gather", "effective_cache_size"):
        settings[s] = pg.scalar_row(f"SHOW {s}")[0]

    result = dict(engine="postgresql", version=version, settings=settings, env=env_info(), scales={})
    for name in [s.strip() for s in args.scales.split(",")]:
        result["scales"][name] = run_scale(pg, name, args.repeats, out_dir)
    save_json(out_dir / "results_postgres.json", result)
    print(f"\nDone: {out_dir / 'results_postgres.json'}")


if __name__ == "__main__":
    main()
