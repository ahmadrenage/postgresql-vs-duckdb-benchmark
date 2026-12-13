"""Report parts for the balanced scoreboard (results_suite.json): scoreboard rows, figure and generated text.

Every sentence about who won is selected from the numbers. The expected winner of each workload comes from
common.SUITE and was fixed before measuring, so a result that contradicts the expectation is reported as such.
"""
import math

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, NullFormatter

from common import SUITE, SUITE_GROUPS, TIE_FACTOR, results_match

C_PG, C_DUCK = "#2B6CB0", "#DD8A2E"

# why the expected winner should win (written before measuring)
WHY = {
    "A1": "only 4 of 13 columns are read and grouping runs on batches of 2048 values",
    "A2": "only 3 columns are read, but both systems must still sort inside every image, so the gap is smaller",
    "A3": "only timestamps and confidence are read, and min/max values can let whole blocks be skipped",
    "B1": "a B-tree on (class_name, confidence) jumps straight to the few matching rows",
    "B2": "a B-tree on image_id reads one small group of rows",
    "B3": "a B-tree on detected_at reads only one minute of data",
    "B4": "the primary-key B-tree finds one row in a few page reads",
    "C1": "one row is appended to one page with one log record, while a column store touches every column",
    "C2": "one row version is written without touching the storage of other columns",
    "C3": "a column store appends many rows into column segments in one transaction",
    "D2": "server processes with row-level locking, while DuckDB threads share a single writer",
    "E1": "the bulk loader writes compressed columns, while PostgreSQL also writes a log and builds the primary key",
    "E2": "compressed columns and no per-row header (PostgreSQL has 23 bytes per row plus indexes)",
}
# why the opposite result can happen (possible causes, not proven)
HINT = {
    "A1": "the table may be too small, or PostgreSQL parallel workers hide the gap; compare dataset L",
    "A2": "sorting dominates the time in both systems",
    "A3": "PostgreSQL can use its time index when a day is a small share of the table",
    "B1": "DuckDB zone maps skip most blocks and it has no client-server round trip",
    "B2": "the benefit of an index depends on how many detections an image has and which plan each engine chooses",
    "B3": "DuckDB zone maps skip nearly all blocks because the data lies in time order",
    "B4": "DuckDB's index plus no round trip; a PostgreSQL time includes the psql client",
    "C1": "PostgreSQL waits for its log to reach disk at every commit and every statement is a round trip",
    "C2": "the same: commit wait and round trip",
    "C3": "multi-row INSERT and COPY take different ingestion paths in each engine",
    "D2": "DuckDB threads share one process without a round trip, and these inserts do not conflict",
    "E1": "PostgreSQL COPY is well optimized and the data is small",
    "E2": "the data is small and the indexes dominate the difference",
}


def fmt(v, unit="ms"):
    if v is None:
        return "-"
    if unit == "MB":
        return f"{v:,.1f}"
    if v < 0.1:
        return f"{v:.3f}"
    if v < 10:
        return f"{v:.2f}"
    if v < 100:
        return f"{v:.1f}"
    return f"{v:,.0f}"


def num(x, d=1):
    return f"{x:,.{d}f}"


def best(d):
    return min(v for v in d.values() if v is not None)


def board(S):
    """One row per workload: best value of each system, winner and the factor between them."""
    rows = []
    for wid, group, label, unit, expect in SUITE:
        if S.get("method_version", 1) == 1 and wid == "B2":
            label = "All detections of one image"
        pg, dk = S["postgresql"]["workloads"][wid], S["duckdb"]["workloads"][wid]
        bp, bd = best(pg), best(dk)
        ratio = bp / bd if bd > 0 else float("inf")      # > 1: DuckDB is faster
        if ratio >= TIE_FACTOR:
            winner, factor = "DuckDB", ratio
        elif ratio <= 1 / TIE_FACTOR:
            winner, factor = "PostgreSQL", 1 / ratio
        else:
            winner, factor = "Close", max(ratio, 1 / ratio)
        if expect is None:
            match = "none set"
        elif winner == expect:
            match = "yes"
        elif winner == "Close":
            match = "partly"
        else:
            match = "no"
        rows.append(dict(id=wid, group=group, label=label, unit=unit, expect=expect, pg=pg, dk=dk,
                         best_pg=bp, best_dk=bd, ratio=ratio, winner=winner, factor=factor, match=match))
    return rows


def checks_ok(S):
    problems = []
    pg, duck = (S[engine]["checks"] for engine in ("postgresql", "duckdb"))
    phases = ("untuned", "tuned") if S.get("method_version", 1) >= 2 else ("historical",)
    if phases == ("historical",):
        pg, duck = {"historical": pg}, {"historical": duck}
    for phase in phases:
        for wid in sorted(pg[phase].keys() | duck[phase].keys()):
            a, b = pg[phase].get(wid), duck[phase].get(wid)
            if a is None or b is None or not results_match(a, b):
                problems.append(f"Scoreboard workload {wid} ({phase}) returned different results in the two engines.")
    return problems


def fig_scoreboard(rows, out):
    fig, ax = plt.subplots(figsize=(7.2, 4.5), dpi=200)
    n = len(rows)
    for i, r in enumerate(rows):
        v = math.log10(r["ratio"])
        v = max(min(v, 3), -3)
        color = C_DUCK if v > 0 else C_PG
        ax.barh(n - 1 - i, v, color=color, height=0.62, zorder=3,
                hatch="////" if v > 0 else None, edgecolor="white", linewidth=0)
        ax.text(v + (0.08 if v >= 0 else -0.08), n - 1 - i, f"{r['factor']:.1f}x" if r["winner"] != "Close" else "close",
                ha="left" if v >= 0 else "right", va="center", fontsize=7.5, color="#333333")
    ax.axvline(0, color="#666666", linewidth=1, zorder=4)
    ax.set_yticks(range(n))
    ax.set_yticklabels([f"{r['id']}  {r['label']}" for r in rows][::-1], fontsize=7.5)
    ticks = [-2, -1, 0, 1, 2]
    ax.set_xticks(ticks)
    ax.set_xticklabels(["100x", "10x", "equal", "10x", "100x"], fontsize=8)
    ax.set_xlim(-3.2, 3.2)
    ax.xaxis.set_minor_formatter(NullFormatter())
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.grid(axis="x", color="#e5e5e5", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", length=0)
    ax.text(-0.05, 1.02, "Lower for PostgreSQL", transform=ax.transAxes, ha="right", fontsize=9, color=C_PG, fontweight="bold")
    ax.text(0.55, 1.02, "Lower for DuckDB", transform=ax.transAxes, ha="left", fontsize=9, color=C_DUCK, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def verdict(r):
    """One sentence for a workload: result, expectation, reason."""
    pgs, dks = fmt(r["best_pg"], r["unit"]), fmt(r["best_dk"], r["unit"])
    u = r["unit"]
    if r["winner"] == "Close":
        head = f"{r['id']}: close ({pgs} {u} PostgreSQL, {dks} {u} DuckDB)"
    else:
        head = f"{r['id']}: {r['winner']} by {r['factor']:.1f}x ({pgs} {u} against {dks} {u})"
    exp = r["expect"]
    if exp is None:
        return head + "; no expectation was set."
    if r["match"] == "yes":
        return head + f"; as expected: {WHY[r['id']]}."
    if r["match"] == "partly":
        return head + f"; the expected {exp} advantage did not show clearly ({WHY[r['id']]}). Possible reason: {HINT[r['id']]}."
    return head + f"; opposite to the expectation. Possible reason: {HINT[r['id']]}."


def table_rows(rows):
    out = [["Workload", "PG untuned", "PG tuned", "Duck untuned", "Duck tuned", "Winner", "Expected"]]
    for r in rows:
        u = r["unit"]
        label = f"{r['id']} {r['label']}" + ("" if u == "ms" else f" ({u})")
        win = r["winner"] if r["winner"] == "Close" else f"{r['winner']} {r['factor']:.1f}x"
        out.append([label, fmt(r["pg"]["untuned"], u), fmt(r["pg"]["tuned"], u), fmt(r["dk"]["untuned"], u),
                    fmt(r["dk"]["tuned"], u), win, r["expect"] or "-"])
    return out


def index_effects(S):
    """Benefit and cost of indexes, per system, from the untuned and tuned columns."""
    out = {}
    for key, name in (("postgresql", "PostgreSQL"), ("duckdb", "DuckDB")):
        w = S[key]["workloads"]
        gain = {i: w[i]["untuned"] / w[i]["tuned"] for i in ("B1", "B2", "B3", "B4")}
        cost = {i: w[i]["tuned"] / w[i]["untuned"] for i in ("C1", "C2")}
        out[name] = dict(gain=gain, cost=cost, build_s=S[key]["index"]["build_s"], extra_mb=S[key]["index"]["extra_mb"])
    return out


def section(doc, S, n, fdir):
    rows = board(S)
    fig_scoreboard(rows, fdir / "fig_scoreboard.png")
    st = S["settings"]
    modern = S.get("method_version", 1) >= 2
    doc.h1(f"{n}. Balanced scoreboard: where each system wins and loses")
    doc.p(f"Dataset {S['dataset']} ({num(S['rows'], 0)} rows) is used for {len(rows)} scored workloads covering "
          "analytics, selective reads, writes, concurrent clients, loading, and storage.")
    if modern:
        doc.p("Each engine loads the same CSV separately for each configuration, with a primary key on det_id. "
              "The tuned configuration adds PostgreSQL indexes on image_id, (class_name, confidence), and detected_at, "
              "and a DuckDB index on image_id. The suite checks starting rows and query results in both configurations "
              "before timed writes. Load time and size are measured before writes. Bulk appends, deletion, and "
              "concurrency use the tuned configuration.")
    else:
        doc.p("These historical measurements use a PostgreSQL primary key and an unindexed DuckDB baseline. "
              "The tuned phase follows writes from the untuned phase.")
    doc.p(f"The scoreboard compares the lowest measured value for each engine. Slow reads use {st['repeats']} runs "
          f"and B2 and B3 use {st['fast_repeats']} runs per parameter. B4, C1 and C2 report medians across "
          f"{num(st['lookups'], 0)}, {num(st['inserts'], 0)}, and {num(st['updates'], 0)} statements. "
          f"Each C3 statement inserts {num(st['batch'], 0)} rows. "
          f"D1 and D2 show milliseconds per completed operation calculated from throughput at {max(st['clients'])} clients. "
          "A ratio within a factor of 1.25 counts as close.")
    doc.p("Table 3. Scoreboard. Times are in ms unless shown otherwise. Lower values are better.",
          italic=True, size=9.5, after=2)
    doc.table(table_rows(rows), [5.1, 1.6, 1.6, 1.8, 1.7, 3.0, 1.9], right_from=1, size=8)
    doc.figure(fdir / "fig_scoreboard.png",
               "Figure 2. Best PostgreSQL measurement divided by the best DuckDB measurement (log scale).", width=14.2)

    pg_w = [r["id"] for r in rows if r["winner"] == "PostgreSQL"]
    dk_w = [r["id"] for r in rows if r["winner"] == "DuckDB"]
    close = [r["id"] for r in rows if r["winner"] == "Close"]
    hit = sum(1 for r in rows if r["match"] == "yes")
    n_exp = sum(1 for r in rows if r["expect"])
    doc.p(f"PostgreSQL won {len(pg_w)} workloads ({', '.join(pg_w) or 'none'}), DuckDB won {len(dk_w)} ({', '.join(dk_w) or 'none'}), "
          f"with {len(close)} close {'result' if len(close) == 1 else 'results'} ({', '.join(close) or 'none'}). "
          f"The prediction was right in {hit} of {n_exp} workloads "
          "with an expectation.", bold_prefix="Overall. ")

    for g in SUITE_GROUPS:
        gr = [r for r in rows if r["group"] == g]
        doc.p(" ".join(verdict(r) for r in gr), bold_prefix=f"{g}. ")

    ie = index_effects(S)
    parts = []
    for name in ("PostgreSQL", "DuckDB"):
        e = ie[name]
        parts.append(f"{name} spent {num(e['build_s'], 1)} s building indexes and used {num(e['extra_mb'], 1)} MB of extra storage. "
                     "B1–B4 untuned-to-tuned time ratios were "
                     + ", ".join(f"{num(e['gain'][i], 1)}x" for i in ("B1", "B2", "B3", "B4"))
                     + f". C1 and C2 tuned-to-untuned ratios were {num(e['cost']['C1'], 2)}x and "
                       f"{num(e['cost']['C2'], 2)}x.")
    doc.p(parts[0], bold_prefix="Index build cost and performance. ")
    doc.p(parts[1] + " For writes, a ratio above 1 means the tuned setup was slower.")
    if modern:
        image_rows = [["Detections", "PG untuned (ms)", "PG tuned (ms)", "Duck untuned (ms)", "Duck tuned (ms)"]]
        columns = [S[engine]["detail"][f"B2.{phase}"]
                   for engine in ("postgresql", "duckdb") for phase in ("untuned", "tuned")]
        for samples in zip(*columns):
            image_rows.append([num(samples[0]["rows"], 0)] + [fmt(s["median_ms"]) for s in samples])
        doc.p("B2 uses images near the 25th, 50th, and 95th percentiles by detection count. "
              "The scoreboard uses the median of the image-level medians. Query plans are saved for both engines.")
        doc.table(image_rows, [3, 3.4, 3.4, 3.4, 3.4], right_from=1, size=9)
        pg_copy, dk_copy = (S[engine]["batch_copy"]["median"] * 1000 for engine in ("postgresql", "duckdb"))
        doc.p(f"C3 reports the median of {st['repeats']} multi-row INSERT statements. "
              f"Appending the same CSV batch size with COPY took {fmt(pg_copy)} ms in PostgreSQL "
              f"and {fmt(dk_copy)} ms in DuckDB. Timings exclude writing the source CSV.")

    ks = [str(k) for k in st["clients"]]
    crow = [["Operations per second"] + [f"{k} client" if k == "1" else f"{k} clients" for k in ks]]
    for label, kind, eng in (("Lookups, PostgreSQL", "read", "postgresql"), ("Lookups, DuckDB", "read", "duckdb"),
                             ("Inserts, PostgreSQL", "write", "postgresql"), ("Inserts, DuckDB", "write", "duckdb")):
        crow.append([label] + [num(S[eng]["concurrency"][kind][k]["ops_per_s"], 0) for k in ks])
    doc.p(f"Table 4. Read-only and write-only throughput ({S['env']['cpu_count']} logical CPUs).",
          italic=True, size=9.5, after=2)
    doc.table(crow, [5.6] + [11.0 / len(ks)] * len(ks), right_from=1, size=9)
    if modern and S["postgresql"]["concurrency"]["mixed"]:
        mixed = [["Readers / writers", "PG reads/s", "PG writes/s", "DuckDB reads/s", "DuckDB writes/s"]]
        for k, pg in S["postgresql"]["concurrency"]["mixed"].items():
            dk = S["duckdb"]["concurrency"]["mixed"][k]
            mixed.append([f"{pg['readers']} / {pg['writers']}"] +
                         [num(m[f"{role}s_per_s"], 0) for m in (pg, dk) for role in ("read", "write")])
        doc.p("Table 5. Mixed workload. Reader and writer clients start together. "
              f"Each reader runs {num(st['client_reads'], 0)} lookups and each writer commits "
              f"{num(st['client_writes'], 0)} inserts. Each rate uses the elapsed time for the complete run.",
              italic=True, size=9.5, after=2)
        doc.table(mixed, [4.6, 3, 3, 3, 3], right_from=1, size=9)
    lk = S["duckdb"].get("lock", {})

    if lk:
        rw = "succeeded" if lk["rw"].startswith("OK") else "failed"
        ro = "succeeded" if lk["ro"].startswith("OK") else "failed"
        txt = (f"While the DuckDB benchmark held the database file open for writing, a second process's read-write "
               f"open {rw} and its read-only open {ro}. PostgreSQL clients connect through a server process.")
        if S["duckdb"].get("errors"):
            txt += f" DuckDB reported {len(S['duckdb']['errors'])} client errors in the concurrent runs."
        doc.p(txt, bold_prefix="File access. ")
    return rows


def conclusion_bullets(S, rows):
    pg_w = [r for r in rows if r["winner"] == "PostgreSQL"]
    dk_w = [r for r in rows if r["winner"] == "DuckDB"]
    close = [r for r in rows if r["winner"] == "Close"]
    surprises = [r["id"] for r in rows if r["match"] == "no"]
    out = [
        f"On dataset {S['dataset']} PostgreSQL won {len(pg_w)} of {len(rows)} scored workloads "
        f"({', '.join(r['id'] for r in pg_w) or 'none'}), DuckDB won {len(dk_w)} ({', '.join(r['id'] for r in dk_w) or 'none'}), "
        f"with {len(close)} close {'result' if len(close) == 1 else 'results'}. The scoreboard and figure show each margin.",
        "Use the per-workload results to compare the tested configurations for a given application. The mixed-workload "
        "table reports the effect of running readers alongside writers under the tested client models."
        if S.get("method_version", 1) >= 2 else
        "PostgreSQL led the indexed lookups and single-row write workloads in this run. DuckDB led the analytical, "
        "initial loading, and storage workloads.",
    ]
    if surprises:
        out.append("Where the result contradicted the prediction from the design (" + ", ".join(surprises) + "), the likely reasons are "
                   "given in section 7; these are hypotheses that this experiment did not test.")
    out.append("A practical option: keep the system of record and the transactional traffic in PostgreSQL, and run heavy "
               "analytics in DuckDB (it can read PostgreSQL tables or exported files).")
    return out
