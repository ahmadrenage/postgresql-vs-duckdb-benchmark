"""Runs everything with one command: data -> PostgreSQL -> DuckDB -> balanced scoreboard -> report.

  python src/run_all.py                      # datasets S, M, L, both DBMS
  python src/run_all.py --scales S,M         # only the smaller datasets
  python src/run_all.py --custom real        # your own dataset data/real.csv (see yolo_to_csv.py)

Run both DBMS on the SAME machine, otherwise the timing comparison is meaningless.
"""
import argparse

import bench_duckdb
import bench_suite
import bench_postgres
import generate_data
import make_report
from common import RESULTS_DIR, SCALES


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scales", default="S,M,L")
    ap.add_argument("--custom", help="name of a ready dataset data/<name>.csv instead of synthetic ones")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--out", default=str(RESULTS_DIR))
    ap.add_argument("--skip", choices=("postgres", "duckdb"), help="skip this DBMS")
    ap.add_argument("--report-out", help="directory for the report and figures")
    ap.add_argument("--no-suite", "--no-oltp", dest="no_suite", action="store_true",
                    help="skip the balanced scoreboard (selective reads, writes, concurrency)")
    ap.add_argument("--suite-light", action="store_true",
                    help="smaller scoreboard (fewer operations); only for a quick check")
    ap.add_argument("--psql", default="psql")
    ap.add_argument("--host")
    ap.add_argument("--port")
    ap.add_argument("--user")
    ap.add_argument("--db", default="detbench")
    a = ap.parse_args()

    scales = a.custom if a.custom else a.scales
    if not a.custom:
        for name in a.scales.split(","):
            generate_data.generate(name.strip(), **SCALES[name.strip()])

    common = ["--scales", scales, "--repeats", str(a.repeats), "--out", a.out]
    engines = [engine for engine in ("postgres", "duckdb") if a.skip != engine]
    if "postgres" in engines:
        pg = ["--psql", a.psql, "--db", a.db]
        for flag, v in (("--host", a.host), ("--port", a.port), ("--user", a.user)):
            if v:
                pg += [flag, v]
        bench_postgres.main(common + pg)
    if "duckdb" in engines:
        bench_duckdb.main(common)
    if not a.no_suite:
        ol = ["--scales", scales, "--out", a.out, "--engines", ",".join(engines), "--psql", a.psql,
              "--db", a.db, "--repeats", str(a.repeats)]
        if a.suite_light:
            ol += ["--lookups", "300", "--inserts", "300", "--updates", "200", "--batch", "1000",
                   "--client-reads", "200", "--client-writes", "50", "--clients", "1,4"]
        for flag, v in (("--host", a.host), ("--port", a.port), ("--user", a.user)):
            if v:
                ol += [flag, v]
        bench_suite.main(ol)
    report_args = ["--results", a.out, "--engines", ",".join(engines)]
    if a.no_suite:
        report_args += ["--no-suite"]
    if a.report_out:
        report_args += ["--out", a.report_out]
    make_report.main(report_args)


if __name__ == "__main__":
    main()
