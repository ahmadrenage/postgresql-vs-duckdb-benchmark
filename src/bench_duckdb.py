"""Measurements for DuckDB. Measures the same things as bench_postgres.py with the same queries.

  - load time (COPY from CSV) and CHECKPOINT (write to disk);
  - database file size;
  - time of each query (1 warm-up run + N measured runs) in two modes:
    "default" (all threads) and "single" (one thread);
  - EXPLAIN ANALYZE for every query;
  - result checksums.

Install:  pip install duckdb
"""
import argparse
import re
import sys
import time
from pathlib import Path

from common import (QUERIES, RESULTS_DIR, SQL_DIR, csv_path,
                    env_info, load_meta, read_query, result_check, save_json, summarize)


def run_script(con, text):
    """Runs an SQL file: strips comments and executes the statements one by one."""
    text = "\n".join(re.sub(r"--.*$", "", ln) for ln in text.splitlines())
    for stmt in text.split(";"):
        if stmt.strip():
            con.execute(stmt)


def time_queries(con, sqls, repeats):
    res = []
    for sql in sqls:
        times = []
        for _ in range(1 + repeats):
            t0 = time.perf_counter()
            con.execute(sql).fetchall()
            times.append(time.perf_counter() - t0)
        d = summarize(times[1:])
        d["first"] = times[0]
        d["all"] = times
        res.append(d)
    return res


def run_scale(duckdb, name, repeats, out_dir):
    meta = load_meta(name)
    params = meta["params"]
    csv = csv_path(name).resolve().as_posix()
    db_file = out_dir / f"{name}.duckdb"
    for p in (db_file, Path(str(db_file) + ".wal")):
        if p.exists():
            p.unlink()
    print(f"\n=== DuckDB, dataset {name}: {meta['rows']:,} rows ===")

    con = duckdb.connect(str(db_file))
    run_script(con, (SQL_DIR / "schema_duckdb.sql").read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    con.execute(f"COPY detections FROM '{csv}' (FORMAT csv, HEADER true)")
    copy_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    con.execute("CHECKPOINT")
    checkpoint_s = time.perf_counter() - t0
    rows = con.execute("SELECT count(*) FROM detections").fetchone()[0]
    con.close()
    print(f"  load: {copy_s:.2f} s, CHECKPOINT: {checkpoint_s:.2f} s")

    db_bytes = db_file.stat().st_size
    storage = dict(rows=int(rows), table_bytes=None, index_bytes=None, total_bytes=int(db_bytes),
                   csv_bytes=csv_path(name).stat().st_size)
    print(f"  database file: {db_bytes / 1e6:.1f} MB")

    # Queries run against data from the file: reopen the database, read-only.
    con = duckdb.connect(str(db_file), read_only=True)
    try:
        threads = int(con.execute("SELECT current_setting('threads')").fetchone()[0])
    except Exception:
        threads = None

    sqls = [read_query(f, params) for _, _, f, _ in QUERIES]

    explain_lines = []
    for (qid, title, _, _), sql in zip(QUERIES, sqls):
        plan = con.execute("EXPLAIN ANALYZE " + sql).fetchall()
        text = "\n".join(str(row[-1]) for row in plan)
        explain_lines += [f"-- {qid.upper()}: {title}", sql + ";", "", text.rstrip(), "", "=" * 70, ""]
    (out_dir / f"explain_duckdb_{name}.txt").write_text("\n".join(explain_lines), encoding="utf-8")

    checks = {}
    for (qid, _, filename, _), sql in zip(QUERIES, sqls):
        checks[qid] = result_check(filename, con.execute(sql).fetchall())
        if checks[qid]["rows"] == 0:
            print(f"  WARNING: query {qid} returned 0 rows with parameters {params}; its timing is not meaningful")

    timings = {}
    for cfg in ("default", "single"):
        if cfg == "single":
            con.execute("SET threads TO 1")
        res = time_queries(con, sqls, repeats)
        timings[cfg] = {qid: r for (qid, *_), r in zip(QUERIES, res)}
        print(f"  [{cfg}] " + ", ".join(f"{qid}={r['median'] * 1000:.0f} ms"
                                         for (qid, *_), r in zip(QUERIES, res)))
    con.close()

    return dict(
        meta=dict(rows=meta["rows"], source=meta["source"], images=meta["images"], runs=meta["runs"],
                  time_simulated=meta.get("time_simulated", False)),
        params=params,
        load=dict(copy_s=copy_s, analyze_s=0.0, checkpoint_s=checkpoint_s),
        storage=storage,
        checks=checks,
        timings=timings,
        threads=threads,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scales", default="S,M,L")
    ap.add_argument("--repeats", type=int, default=5, help="number of measured runs after the warm-up")
    ap.add_argument("--out", default=str(RESULTS_DIR))
    args = ap.parse_args(argv)

    try:
        import duckdb
    except ImportError:
        sys.exit("The duckdb package is not installed. Run: pip install duckdb")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    result = dict(engine="duckdb", version=duckdb.__version__, settings={}, env=env_info(), scales={})
    for name in [s.strip() for s in args.scales.split(",")]:
        result["scales"][name] = run_scale(duckdb, name, args.repeats, out_dir)
        result["settings"]["threads"] = result["scales"][name].get("threads")
    save_json(out_dir / "results_duckdb.json", result)
    print(f"\nDone: {out_dir / 'results_duckdb.json'}")


if __name__ == "__main__":
    main()
