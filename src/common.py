"""Shared settings and helper functions for all scripts."""
import hashlib
import json
import os
import platform
import socket
import statistics
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = ROOT / "sql"
DATA_DIR = ROOT / "data"
RESULTS_DIR = ROOT / "results"

# Three dataset sizes: images, model runs, mean detections per image per run
SCALES = {
    "S": dict(images=1000, runs=2, mean_dets=50),    # about 100 thousand rows
    "M": dict(images=2000, runs=5, mean_dets=100),   # about 1 million rows
    "L": dict(images=5000, runs=10, mean_dets=100),  # about 5 million rows
}

# id, short name, query file, column used for the checksum
QUERIES = [
    ("q1", "Filter by class and confidence", "q1_filter_class_conf.sql", "confidence"),
    ("q2", "Top-3 per image", "q2_topk_per_image.sql", "confidence"),
    ("q3", "Aggregates by run and model", "q3_agg_by_run_model.sql", "n"),
    ("q4", "Time window", "q4_time_window.sql", "n"),
]

# Balanced scoreboard (bench_suite.py): id, group, label, unit, who is expected to win by design (None = no expectation).
# The expectations are written down BEFORE measuring and the report checks them against the numbers.
SUITE = [
    ("A1", "Analytics", "Aggregates by run, model, class (Q3)", "ms", "DuckDB"),
    ("A2", "Analytics", "Top-3 per image, one run (Q2)", "ms", "DuckDB"),
    ("A3", "Analytics", "One day grouped by hour (Q4)", "ms", "DuckDB"),
    ("B1", "Selective reads", "Rare class, high confidence (Q1)", "ms", "PostgreSQL"),
    ("B2", "Selective reads", "Image lookup across three result sizes", "ms", "PostgreSQL"),
    ("B3", "Selective reads", "One-minute time window", "ms", "PostgreSQL"),
    ("B4", "Selective reads", "Point lookup by det_id", "ms", "PostgreSQL"),
    ("C1", "Writes", "Single-row INSERT", "ms", "PostgreSQL"),
    ("C2", "Writes", "Point UPDATE by det_id", "ms", "PostgreSQL"),
    ("C3", "Writes", "Batch INSERT (many rows, one statement)", "ms", "DuckDB"),
    ("C4", "Writes", "DELETE one whole run", "ms", None),
    ("D1", "Concurrency", "Concurrent lookups (inverse throughput)", "ms", None),
    ("D2", "Concurrency", "Concurrent inserts (inverse throughput)", "ms", "PostgreSQL"),
    ("E1", "Load and size", "Load CSV (untuned) / load + build indexes (tuned)", "s", "DuckDB"),
    ("E2", "Load and size", "Size on disk", "MB", "DuckDB"),
]
SUITE_GROUPS = ["Analytics", "Selective reads", "Writes", "Concurrency", "Load and size"]
TIE_FACTOR = 1.25      # results closer than this factor count as "close"

# scoreboard workload -> (query file, column used for the checksum)
SUITE_QUERIES = {
    "A1": ("q3_agg_by_run_model.sql", "n"),
    "A2": ("q2_topk_per_image.sql", "confidence"),
    "A3": ("q4_time_window.sql", "n"),
    "B1": ("q1_filter_class_conf.sql", "confidence"),
    "B2": ("b2_image_detections.sql", "confidence"),
    "B3": ("b3_minute_window.sql", "confidence"),
}

CSV_COLUMNS = [
    "det_id", "run_id", "model", "image_id", "image_name", "class_id",
    "class_name", "confidence", "x", "y", "w", "h", "detected_at",
]


def csv_path(name):
    return DATA_DIR / f"{name}.csv"


def meta_path(name):
    return DATA_DIR / f"{name}.meta.json"


def load_meta(name):
    with open(meta_path(name), encoding="utf-8") as f:
        return json.load(f)


def derive_params(class_counts, min_run_id, median_ts, conf_counts=None):
    """Query parameters are derived from the data so they are sensible for any dataset.

    class_counts: dict class -> number of rows
    median_ts: pandas.Timestamp, median detection time
    conf_counts: dict threshold -> (dict class -> number of rows with confidence >= threshold).
        Used to choose a Q1 class and confidence threshold that really return rows.
    """
    import pandas as pd

    q1_class, q1_conf = None, "0.8"
    if conf_counts:
        # Highest threshold at which some class still has at least 100 matching rows;
        # among those classes take the rarest (the most selective filter).
        for thr in (0.8, 0.7, 0.5, 0.3, 0.1, 0.05):
            pool = {k: v for k, v in conf_counts.get(thr, {}).items() if v >= 100}
            if pool:
                q1_class, q1_conf = min(pool, key=pool.get), str(thr)
                break
    if q1_class is None:                          # tiny or odd data: use the most frequent class, lowest threshold
        q1_class = max(class_counts, key=class_counts.get)
        q1_conf = "0.05" if conf_counts else "0.8"
    day = pd.Timestamp(median_ts).normalize()    # the day that contains the median time
    return dict(
        CLASS=q1_class,
        CONF=q1_conf,
        RUN=str(int(min_run_id)),
        T_FROM=str(day),
        T_TO=str(day + pd.Timedelta(days=1)),
    )


def read_query(filename, params):
    """Reads a query file and substitutes parameters of the form @NAME@."""
    text = (SQL_DIR / filename).read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("--")]
    sql = "\n".join(lines).strip().rstrip(";")
    for key, value in params.items():
        sql = sql.replace(f"@{key}@", str(value))
    return sql


def run_sql_file_text(filename):
    """Text of an SQL file without comment lines (used for the tuning scripts)."""
    text = (SQL_DIR / filename).read_text(encoding="utf-8")
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("--"))


def result_check(filename, rows):
    """Hash the complete result multiset with common representations for numeric columns."""
    real_columns = {
        "q1_filter_class_conf.sql": (2, 3, 4, 5, 6),
        "q2_topk_per_image.sql": (2,),
        "b2_image_detections.sql": (3, 4, 5, 6, 7),
        "b3_minute_window.sql": (2,),
    }
    average_columns = {"q3_agg_by_run_model.sql": 4, "q4_time_window.sql": 2}
    encoded = []
    for row in rows:
        values = [str(value) for value in row]
        for i in real_columns.get(filename, ()):
            number = float(values[i])
            values[i] = struct.pack(">f", number or 0.0).hex()
        if filename in average_columns:
            i = average_columns[filename]
            values[i] = f"{float(values[i]):.8f}"
        encoded.append(json.dumps(values, ensure_ascii=False))
    digest = hashlib.sha256("\n".join(sorted(encoded)).encode("utf-8")).hexdigest()
    return dict(rows=len(encoded), sha256=digest)


def results_match(a, b):
    if "sha256" in a or "sha256" in b:
        return a == b
    # Saved results from the earlier benchmark used row counts and a column sum.
    return a["rows"] == b["rows"] and abs(a["sum"] - b["sum"]) <= 1e-6 * max(1.0, abs(a["sum"]))


def summarize(times):
    return dict(
        median=statistics.median(times),
        min=min(times),
        max=max(times),
        runs=len(times),
    )


def env_info():
    mem_gb = None
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    mem_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                    break
    except OSError:
        pass
    return dict(
        host=socket.gethostname(),
        os=f"{platform.system()} {platform.release()}",
        cpu_count=os.cpu_count(),
        ram_gb=mem_gb,
        python=platform.python_version(),
    )


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
