"""Builds the report (report/report.docx), figures and results/summary.csv from the measurement files.

All numbers and conclusions in sections 6-8 are computed from results_postgres.json, results_duckdb.json
and results_suite.json. If the DuckDB file is missing, the report is built as a draft (no comparison).

  python src/make_report.py --results results
"""
import argparse
import csv
import textwrap
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, NullFormatter
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

import suite_report
from common import QUERIES, ROOT, load_json, read_query, results_match

FONT = "Times New Roman"
C_PG, C_DUCK = "#2B6CB0", "#DD8A2E"
QIDS = [q[0] for q in QUERIES]
QNAMES = {q[0]: q[1] for q in QUERIES}
QFILES = {q[0]: q[2] for q in QUERIES}
SHOW_SQL = True        # set to False with --no-sql to shorten the report by about half a page


# ---------- number formatting ----------
def num(x, d=1):
    return f"{x:,.{d}f}"


def ms(sec):
    v = sec * 1000
    return num(v, 1) if v < 10 else num(v, 0)


def mb(b):
    return num(b / 1e6, 1)


def times(r):
    return f"{r:.1f}x"


# ---------- data ----------
class Data:
    def __init__(self, res_dir, engines=None, include_suite=True):
        self.dir = Path(res_dir)
        measured = {}
        for engine in ("postgres", "duckdb"):
            path = self.dir / f"results_{engine}.json"
            if (engines is None and path.exists()) or (engines is not None and engine in engines):
                measured[engine] = load_json(path)
        self.pg = measured.get("postgres")
        self.dk = measured.get("duckdb")
        base = self.pg or self.dk
        if not base:
            raise ValueError(f"No analytical results in {self.dir}")
        self.scales = sorted(base["scales"], key=lambda s: base["scales"][s]["meta"]["rows"])
        if self.pg and self.dk:
            self.scales = [s for s in self.scales if s in self.dk["scales"]]
        if not self.scales:
            raise ValueError("The engine results have no datasets in common")
        self.main = "M" if "M" in self.scales else self.scales[-1]
        spath = self.dir / "results_suite.json"
        self.su = None
        self.warnings = []
        if include_suite and self.pg and self.dk and spath.exists():
            o = load_json(spath)
            if "postgresql" in o and "duckdb" in o:
                dataset = o["dataset"]
                if dataset in self.scales and all(d["scales"][dataset]["meta"]["rows"] == o["rows"]
                                                  for d in (self.pg, self.dk)):
                    self.su = o
                else:
                    self.warnings.append("The scoreboard dataset does not match the analytical results.")
        self.same_machine = True
        if self.pg and self.dk:
            a, b = self.pg["env"], self.dk["env"]
            if a["host"] != b["host"] or a["cpu_count"] != b["cpu_count"]:
                self.same_machine = False
                self.warnings.append("PostgreSQL and DuckDB were measured on DIFFERENT machines: the timing comparison is not valid!")
            self.checks_ok = self._checks()
            if self.su:
                probs = suite_report.checks_ok(self.su)
                self.warnings += probs
                self.checks_ok = self.checks_ok and not probs
        else:
            self.checks_ok = None

    def _checks(self):
        ok = True
        for s in self.scales:
            for q in QIDS:
                a, b = self.pg["scales"][s]["checks"][q], self.dk["scales"][s]["checks"][q]
                if not results_match(a, b):
                    ok = False
                    self.warnings.append(f"Results of query {q} on dataset {s} differ between the DBMS: {a} vs {b}")
        return ok

    def t(self, eng, scale, cfg, q):
        d = self.pg if eng == "pg" else self.dk
        return d["scales"][scale]["timings"][cfg][q]["median"]

    def sc(self, eng, scale):
        d = self.pg if eng == "pg" else self.dk
        return d["scales"][scale]

    def plan(self, qid, n=9):
        f = self.dir / f"explain_postgres_{self.main}.txt"
        if not f.exists():
            return ""
        for block in f.read_text(encoding="utf-8").split("=" * 70):
            if block.strip().startswith(f"-- {qid.upper()}"):
                lines = block.strip().splitlines()
                i = next((k for k, ln in enumerate(lines) if ln == "" and k > 1), 0)
                plan = [ln for ln in lines[i + 1:] if "Buffers:" not in ln and not ln.startswith("Planning")]
                return "\n".join(ln[:104] for ln in plan[:n])
        return ""


# ---------- figures ----------
def style_axes(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#999999")
    ax.grid(axis="y", color="#e5e5e5", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors="#444444", labelsize=9)


def fig_scaling(D, out):
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 4.6), dpi=200, sharex=True)
    base = "pg" if D.pg else "dk"
    rows = [D.sc(base, s)["meta"]["rows"] for s in D.scales]
    for ax, q in zip(axes.ravel(), QIDS):
        if D.pg:
            ax.plot(rows, [D.t("pg", s, "default", q) * 1000 for s in D.scales], "-o", color=C_PG,
                    markersize=6, linewidth=2, label="PostgreSQL")
        if D.dk:
            ax.plot(rows, [D.t("dk", s, "default", q) * 1000 for s in D.scales], "-s", color=C_DUCK,
                    markersize=6, linewidth=2, label="DuckDB", markerfacecolor="white", markeredgewidth=1.8)
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_title(f"{q.upper()}: {QNAMES[q]}", fontsize=9, color="#333333")
        ax.set_xticks(rows)
        ax.set_xticklabels([num(r / 1e6, 1) for r in rows], fontsize=8)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: num(v, 0)))
        ax.yaxis.set_minor_formatter(NullFormatter())
        style_axes(ax)
    for ax in axes[:, 0]:
        ax.set_ylabel("time, ms", fontsize=9)
    for ax in axes[1, :]:
        ax.set_xlabel("rows in the table, millions", fontsize=9)
    axes[0, 0].legend(frameon=False, fontsize=8, loc="upper left")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


# ---------- docx ----------
def set_font(run, size=None, bold=None, italic=None, name=FONT):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    if size:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic


def shade(cell, color):
    tcPr = cell._element.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color)
    tcPr.append(shd)


class Doc:
    def __init__(self):
        d = self.d = Document()
        sec = d.sections[0]
        sec.page_width, sec.page_height = Cm(21), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.2)
        sec.top_margin = sec.bottom_margin = Cm(2.0)
        st = d.styles["Normal"]
        st.font.name = FONT
        st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        st.font.size = Pt(11)
        st.paragraph_format.space_after = Pt(5)
        st.paragraph_format.line_spacing = 1.08
        for name, size in (("Heading 1", 14), ("Heading 2", 12)):
            h = d.styles[name]
            h.font.name = FONT
            h.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
            h.element.rPr.rFonts.set(qn("w:ascii"), FONT)
            h.element.rPr.rFonts.set(qn("w:hAnsi"), FONT)
            for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                h.element.rPr.rFonts.attrib.pop(qn(attr), None)
            h.font.size = Pt(size)
            h.font.bold = True
            h.font.color.rgb = None
            h.paragraph_format.space_before = Pt(10)
            h.paragraph_format.space_after = Pt(4)
            h.paragraph_format.keep_with_next = True
        # page number
        p = sec.footer.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run()
        for tag, text in (("begin", None), (None, "PAGE"), ("end", None)):
            if tag:
                el = OxmlElement("w:fldChar")
                el.set(qn("w:fldCharType"), tag)
            else:
                el = OxmlElement("w:instrText")
                el.set(qn("xml:space"), "preserve")
                el.text = text
            r._r.append(el)
        set_font(r, 9)

    def h1(self, text):
        self.d.add_heading(text, level=1)

    def p(self, text, bold_prefix=None, italic=False, size=None, align=None, after=None):
        para = self.d.add_paragraph()
        if bold_prefix:
            set_font(para.add_run(bold_prefix), size, bold=True)
        set_font(para.add_run(text), size, italic=italic)
        if align:
            para.alignment = align
        if after is not None:
            para.paragraph_format.space_after = Pt(after)
        if italic and after == 2:                 # table captions stay with their table
            para.paragraph_format.keep_with_next = True
        return para

    def bullets(self, items):
        for it in items:
            para = self.d.add_paragraph(style="List Bullet")
            para.paragraph_format.space_after = Pt(2)
            if isinstance(it, tuple):
                set_font(para.add_run(it[0]), bold=True)
                set_font(para.add_run(it[1]))
            else:
                set_font(para.add_run(it))

    def table(self, rows, widths, size=9.5, right_from=None):
        t = self.d.add_table(rows=len(rows), cols=len(rows[0]))
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        lay = OxmlElement("w:tblLayout")
        lay.set(qn("w:type"), "fixed")
        t._tbl.tblPr.append(lay)
        for j, wcm in enumerate(widths):
            t.columns[j].width = Cm(wcm)
        for i, row in enumerate(rows):
            trPr = t.rows[i]._tr.get_or_add_trPr()
            trPr.append(OxmlElement("w:cantSplit"))
            for j, val in enumerate(row):
                c = t.cell(i, j)
                c.width = Cm(widths[j])
                para = c.paragraphs[0]
                para.paragraph_format.space_after = Pt(0)
                para.paragraph_format.line_spacing = 1.0
                if i < len(rows) - 1:
                    para.paragraph_format.keep_with_next = True
                if right_from is not None and j >= right_from and i > 0:
                    para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                set_font(para.add_run(str(val)), size, bold=(i == 0))
                if i == 0:
                    shade(c, "E8E8E8")
        self.d.add_paragraph().paragraph_format.space_after = Pt(2)

    def code(self, text):
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            para = self.d.add_paragraph()
            para.paragraph_format.space_after = Pt(0)
            para.paragraph_format.line_spacing = 1.0
            para.paragraph_format.keep_with_next = i < len(lines) - 1
            set_font(para.add_run(ln), 7.5, name="Courier New")
        self.d.add_paragraph().paragraph_format.space_after = Pt(2)

    def figure(self, path, caption, width=16.4):
        self.d.add_picture(str(path), width=Cm(width))
        self.d.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        self.d.paragraphs[-1].paragraph_format.keep_with_next = True
        self.p(caption, italic=True, size=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    def save(self, path):
        self.d.save(str(path))


# ---------- per-query explanations ----------
def build(D, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    fdir = out_dir / "figures"
    fdir.mkdir(exist_ok=True)
    fig_scaling(D, fdir / "fig_scaling.png")
    if not D.pg:
        doc = Doc()
        doc.h1("DuckDB benchmark on object-detection metadata")
        doc.p(f"DuckDB {D.dk['version']}. This run contains results for one engine.")
        rows = [["Dataset", "Rows", "CSV load and checkpoint (s)", "Database file (MB)"]]
        for scale in D.scales:
            d = D.sc("dk", scale)
            rows.append([scale, num(d["meta"]["rows"], 0),
                         num(d["load"]["copy_s"] + d["load"]["checkpoint_s"], 2),
                         mb(d["storage"]["total_bytes"])])
        doc.table(rows, [3, 3.5, 5.5, 4.6], right_from=1)
        doc.figure(fdir / "fig_scaling.png", "Median query timings with default parallelism.", width=12.2)
        path = out_dir / "report.docx"
        doc.save(path)
        return path

    M = D.main
    pgm = D.sc("pg", M)
    dkm = D.sc("dk", M) if D.dk else None
    meta = pgm["meta"]
    params = pgm["params"]
    env = D.pg["env"]
    synthetic = meta["source"] == "synthetic"
    have_suite = bool(D.su and D.dk)

    doc = Doc()
    doc.p("Comparing a Classical Relational and a Modern Specialized DBMS "
          "for Storing and Querying Object-Detection Metadata", size=15,
          align=WD_ALIGN_PARAGRAPH.CENTER, after=2).runs[0].bold = True
    doc.p("Course: Modern Database Systems. Author: Ahmad. November 2026", size=10.5,
          align=WD_ALIGN_PARAGRAPH.CENTER, after=6)

    if not D.dk:
        doc.p("DRAFT. DuckDB has not been measured yet, so the result sections contain no comparison. "
              "Run python src/run_all.py on one machine for both systems and the report will be rebuilt.",
              size=10).runs[0].bold = True
    for w in D.warnings:
        doc.p("WARNING: " + w, size=10).runs[0].bold = True

    # 1
    doc.h1("1. Goal")
    doc.p("An object-detection model (for example, YOLO) returns, for every image, a list of boxes: the object class, "
          "the confidence and the coordinates. When there are many runs and images, this metadata has to be stored and "
          "queried: \"where did the model confidently find buses?\", \"which model is more confident on average?\", "
          "\"what did it find in this one image?\", \"relabel this detection\". This work compares PostgreSQL (a classical "
          "relational DBMS) and DuckDB (a modern specialized analytical DBMS) on identical data. The question is not which "
          "system is better, but where each one wins and where it loses, and why that follows from its architecture. "
          "For this reason the workloads come from both sides: scans and aggregates, selective reads through indexes, "
          "single-row writes, concurrent clients, loading and storage.")
    doc.p("Training YOLO, evaluating detection quality and building a CV pipeline are out of scope. YOLO and VisDrone are "
          "only the source of the data shape: a table of ready detections. Database design, triggers and partitioning are also "
          "out of scope; the only tuning is the set of secondary indexes described in section 5.")

    # 2
    doc.h1("2. Main classes of modern DBMS")
    doc.table([
        ["Class", "Main idea", "Typical task and examples"],
        ["Classical relational (row-oriented)", "Data by rows, ACID transactions, B-tree indexes", "Orders, payments; PostgreSQL, MySQL"],
        ["Columnar analytical (OLAP)", "Data by columns, compression, vectorized execution", "Reports and aggregates over big tables; DuckDB, ClickHouse"],
        ["Document", "JSON documents without a rigid schema", "Catalogs, profiles with varying fields; MongoDB"],
        ["Key-value", "Lookup by key, often in memory", "Cache, sessions; Redis"],
        ["Graph", "Nodes and edges, relationship traversal", "Social networks, recommendations; Neo4j"],
        ["Time series", "Time-based partitioning, compression, windows", "Metrics, sensors; TimescaleDB, InfluxDB"],
        ["Vector", "Nearest-neighbor search over embeddings", "Similar-image search; Milvus, pgvector"],
        ["NewSQL (distributed)", "SQL and ACID across many nodes", "Global services; CockroachDB, TiDB"],
    ], [4.4, 5.9, 6.3], size=9)
    doc.p("Detection metadata looks like a log: after a model run the rows are appended in batches, and most queries read "
          "many rows but few columns (filters, groupings, averages). That is an analytical (OLAP) workload, which suits "
          "columnar systems. But a real application also looks up one image, corrects one detection or serves many users at once, "
          "which are transactional (OLTP) tasks where row stores are strong. A vector DBMS would be needed for finding "
          "similar images by embeddings, but that is a different task.")

    # 3
    doc.h1("3. Choosing the second DBMS: DuckDB")
    doc.bullets([
        ("Easy to reproduce. ", "DuckDB runs inside the Python process: no server is needed, installation is "
                               "pip install duckdb, and the database is a single file. Anyone can repeat the measurements."),
        ("The same SQL. ", "The DuckDB dialect is close to PostgreSQL, so the queries are identical in both systems. "
                          "Then any time difference comes from the design of the DBMS, not from different query text."),
        ("A fair pairing needs both kinds of workload. ", "DuckDB is built for analytics and PostgreSQL for transactions, so a test "
              "of only one kind would decide the result in advance. The test therefore includes both."),
        ("Why not ClickHouse or MongoDB. ", "ClickHouse targets billions of rows, but it needs a separate server "
              "(or Docker) and has its own dialect; for our data size this is extra complexity. MongoDB stores documents: "
              "for a table with identical fields its main advantage (a flexible schema) is not needed, and the queries "
              "would have to be rewritten as aggregation pipelines. We would then be comparing data models, not engines."),
    ])

    # 4
    doc.h1("4. How the two systems are built and what to expect")
    doc.table([
        ["", "PostgreSQL", "DuckDB"],
        ["Storage", "Rows in 8 KB pages. Every row has a service header (23 bytes) for MVCC.",
         "Each column is stored separately, in blocks of about 120 thousand rows. Columns are compressed (dictionary, RLE, bit-packing)."],
        ["What is read", "The whole row, even if only 2 columns out of 13 are needed. B-tree indexes jump to single rows.",
         "Only the needed columns. Min/max values (zone maps) are kept per block, so blocks can be skipped. Indexes (ART) exist but are advised only for point queries."],
        ["Query execution", "Iterator model: operators pass one row at a time. Parallelism through worker processes "
                            "(up to 2 per query by default).",
         "Vectorized execution: operators pass batches of 2048 values, which suits the cache and the CPU. Parallelism "
         "through threads, all cores by default."],
        ["Writes", "MVCC, WAL, row-level locking, many concurrent clients, one row appended to one page.",
         "ACID and MVCC, but designed for one process and bulk loading; a row insert touches every column's storage, and a single writer process owns the file."],
        ["Deployment", "Client-server: the result goes to the client through a socket.", "Embedded: the result is handed to the same process."],
    ], [2.6, 7.0, 7.0], size=9)
    doc.p("Expectations before measuring (these were fixed in the code before the first run).", size=11).runs[0].bold = True
    doc.bullets([
        ("Analytics (A1-A3): ", "DuckDB, because it reads fewer columns, processes batches and skips blocks."),
        ("Selective reads (B1-B4): ", "PostgreSQL, because B-tree indexes jump straight to a few rows; DuckDB can only scan blocks or use its ART index."),
        ("Writes (C1, C2, D2): ", "PostgreSQL for single-row inserts, updates and concurrent inserts. For one big batch insert (C3), the load (E1) and "
                                  "the size on disk (E2): DuckDB. No expectation for deleting a whole run (C4) or for concurrent lookups (D1)."),
        ("Both can surprise us: ", "indexes make writes slower and files larger, DuckDB has no client-server round trip, and "
                                   "small data hides architectural differences. Every case where the result differs from the expectation is reported in section 7."),
    ])

    # 5
    doc.h1("5. Data, queries and method")
    if synthetic:
        doc.p("The data is synthetic metadata that looks like YOLO output for VisDrone aerial images: 10 classes "
              "(pedestrian, car, bus and others), three models with different mean confidence, and runs on different days. "
              "Boxes and confidences are random; this is not the output of a real model. The script src/yolo_to_csv.py "
              "converts real YOLO predictions into the same table.")
    else:
        doc.p("The data is the metadata of real runs of a detection model (YOLO output, converted by src/yolo_to_csv.py).")
    rows = [["Dataset", "Rows", "Images", "Runs", "CSV, MB"]]
    for s in D.scales:
        m = D.sc("pg", s)
        rows.append([s, num(m["meta"]["rows"], 0), num(m["meta"]["images"], 0), num(m["meta"]["runs"], 0),
                     mb(m["storage"]["csv_bytes"])])
    doc.table(rows, [3, 3.5, 3.5, 3.5, 3.5], right_from=1)
    doc.p("There is a single flat table with 13 columns: det_id, run_id, model, image_id, image_name, class_id, "
          "class_name, confidence, x, y, w, h, detected_at. The analytical queries (files in the sql/ folder) are: "
          f"Q1 - all detections of class \"{params['CLASS']}\" with confidence of at least {params['CONF']}; "
          f"Q2 - the three most confident detections per image of run {params['RUN']} (window function row_number); "
          "Q3 - detection count and mean confidence per run, model and class; "
          f"Q4 - detection count per hour for the day {params['T_FROM'][:10]}. The scoreboard adds: all detections of one image, "
          "detections in a one-minute window, lookup by det_id, single-row INSERT, point UPDATE, batch INSERT and DELETE of a run.")
    if not SHOW_SQL:
        doc.p("The full text of the queries is in the sql/ folder of the repository.", size=10)
    for q in QIDS if SHOW_SQL else []:
        doc.code(read_query(QFILES[q], params) + ";")
    pgs = D.pg["settings"]
    duck_thr = D.dk["settings"].get("threads") if D.dk else None
    legacy = bool(D.dk and D.sc("dk", M)["storage"]["index_bytes"] == 0)
    ram = f", {env['ram_gb']} GB RAM" if env["ram_gb"] else ""
    n_repeats = pgm["timings"]["default"]["q1"]["runs"]
    method = [
        f"One machine operates on {env['os']} with {env['cpu_count']} logical CPUs{ram}. "
        f"{D.pg['version']}" + (f", DuckDB {D.dk['version']}." if D.dk else "."),
        f"Default settings for both (PostgreSQL: shared_buffers = {pgs['shared_buffers']}, "
        f"up to {pgs['max_parallel_workers_per_gather']} parallel workers per query"
        + (f", DuckDB threads: {duck_thr}" if duck_thr else "") + ").",
        ("In this historical run PostgreSQL enforces a primary key and DuckDB has no baseline index."
         if legacy else "Both engines enforce the det_id primary key in the baseline. The tuned setup adds secondary indexes."),
        f"Analytical queries use a warm cache, one warm-up, and the median of {n_repeats} measured runs. "
        "Timings are reported with default parallelism and one worker.",
        "PostgreSQL time: \\timing in psql (the result is sent to the client and discarded). DuckDB time: execute and fetchall in Python. "
        "Both systems receive the same SQL and input parameters. Concurrent clients may finish in different orders.",
        "Size: pg_total_relation_size for PostgreSQL; file size after CHECKPOINT for DuckDB. Loading: \\copy and COPY from the same CSV.",
    ]
    if D.dk:
        method.append(("Historical checks use row counts and a column sum. " if legacy else
                       "Result checks compare all returned columns and rows, with averages rounded to eight decimal places. ")
                      + ("The saved checks agree across both engines." if D.checks_ok else
                         "The engines returned different checks. See the warning at the top."))
    doc.bullets(method)

    # 6
    doc.h1(f"6. Results: loading, size and the analytical queries (dataset {M}, {num(meta['rows'], 0)} rows)")
    pg_fin = pgm["load"]["analyze_s"] + pgm["load"]["checkpoint_s"]
    pg_tot = pgm["load"]["copy_s"] + pg_fin
    dash = "-"
    lrows = [["Metric", "PostgreSQL", "DuckDB"]]
    lrows.append(["Source CSV size, MB", mb(pgm["storage"]["csv_bytes"]), mb(pgm["storage"]["csv_bytes"])])
    lrows.append(["Load (COPY), s", num(pgm["load"]["copy_s"], 2), num(dkm["load"]["copy_s"], 2) if dkm else dash])
    lrows.append(["ANALYZE and CHECKPOINT (PostgreSQL) / CHECKPOINT (DuckDB), s", num(pg_fin, 2),
                  num(dkm["load"]["checkpoint_s"], 2) if dkm else dash])
    lrows.append(["Total load time, s", num(pg_tot, 2),
                  num(dkm["load"]["copy_s"] + dkm["load"]["checkpoint_s"], 2) if dkm else dash])
    lrows.append(["Table size, MB", mb(pgm["storage"]["table_bytes"]),
                  mb(dkm["storage"]["table_bytes"]) if legacy else dash])
    lrows.append(["Primary key (index), MB", mb(pgm["storage"]["index_bytes"]), "none" if legacy else dash])
    lrows.append(["Total on disk, MB", mb(pgm["storage"]["total_bytes"]), mb(dkm["storage"]["total_bytes"]) if dkm else dash])
    doc.p("Table 1. Initial loading and storage footprint. DuckDB reports its database file as a whole.",
          italic=True, size=9.5, after=2)
    doc.table(lrows, [9.0, 3.8, 3.8], right_from=1)

    qrows = [["Query", "PostgreSQL, ms", "DuckDB, ms", "PG / DuckDB",
              "PostgreSQL 1 process, ms", "DuckDB 1 thread, ms", "PG / DuckDB"]]
    for q in QIDS:
        a, b = D.t("pg", M, "default", q), D.t("pg", M, "single", q)
        if D.dk:
            c, d = D.t("dk", M, "default", q), D.t("dk", M, "single", q)
            qrows.append([q.upper(), ms(a), ms(c), num(a / c, 1), ms(b), ms(d), num(b / d, 1)])
        else:
            qrows.append([q.upper(), ms(a), dash, dash, ms(b), dash, dash])
    doc.p(f"Table 2. Analytical queries without secondary indexes, median of {n_repeats} runs. "
          "A PG / DuckDB ratio below 1 means PostgreSQL is faster.", italic=True, size=9.5, after=2)
    doc.table(qrows, [1.6, 2.5, 2.3, 2.1, 3.0, 2.7, 2.1], right_from=1, size=9)
    doc.figure(fdir / "fig_scaling.png", "Figure 1. How the analytical query time grows with table size (both axes logarithmic).", width=12.2)

    # 7
    rows = None
    if have_suite:
        rows = suite_report.section(doc, D.su, 7, fdir)
    n_an = 8 if have_suite else 7
    n_conc = n_an + 1

    # analysis
    doc.h1(f"{n_an}. Analysis: what comes from the architecture")
    if not D.dk:
        doc.p("This section will appear after DuckDB is measured.")
    else:
        sing = [D.t("pg", M, "single", q) / D.t("dk", M, "single", q) for q in QIDS]
        dflt = [D.t("pg", M, "default", q) / D.t("dk", M, "default", q) for q in QIDS]
        doc.p("With parallelism switched off, the PostgreSQL / DuckDB ratio for Q1-Q4 is "
              + ", ".join(num(x, 1) for x in sing) + ". With default parallelism it is "
              + ", ".join(num(x, 1) for x in dflt) + ". "
              "The one-worker results compare sequential requests with parallel query execution disabled. "
              "Several engine characteristics, including storage format, compression, and execution, can contribute to the observed gap. "
              "Without secondary indexes the filters Q1 and Q4 must read everything in PostgreSQL, which is the situation "
              "the scoreboard corrects with the tuned setup.",
              bold_prefix="Architecture and parallelism. ")

        first, last = D.scales[0], D.scales[-1]
        if first != last:
            rr = D.sc("pg", last)["meta"]["rows"] / D.sc("pg", first)["meta"]["rows"]
            g_pg = D.t("pg", last, "default", "q3") / D.t("pg", first, "default", "q3")
            g_dk = D.t("dk", last, "default", "q3") / D.t("dk", first, "default", "q3")
            doc.p(f"Dataset {last} has {num(rr, 0)} times more rows than {first}. The time of Q3 grew {num(g_pg, 1)}x in "
                  f"PostgreSQL and {num(g_dk, 1)}x in DuckDB (Figure 1). Time growth close to the growth of the data "
                  "means the query is bound by reading and processing all rows; a slower growth means fixed costs "
                  "dominated at the small size.", bold_prefix="Data growth. ")

        rb_dk = dkm["storage"]["total_bytes"] / dkm["storage"]["rows"]
        rb_pg = pgm["storage"]["total_bytes"] / pgm["storage"]["rows"]
        rr_ = rb_pg / rb_dk
        doc.p(f"In PostgreSQL one row takes about {num(rb_pg, 0)} bytes including the primary key, in DuckDB about "
              f"{num(rb_dk, 0)} bytes; " + (f"the DuckDB file is {num(rr_, 1)}x smaller. " if rr_ >= 1 else f"the PostgreSQL files are {num(1 / rr_, 1)}x smaller. ") +
              "A PostgreSQL row has a header and alignment padding, while DuckDB compresses neighboring values of each column. "
              f"Loading took {num(pg_tot, 1)} s in PostgreSQL and {num(dkm['load']['copy_s'] + dkm['load']['checkpoint_s'], 1)} s in DuckDB.",
              bold_prefix="Storage and loading. ")
        if have_suite:
            doc.p("The reasons for each win and loss are given next to the numbers in section 7, so that an explanation always "
                  "sits beside the result it explains and a result that contradicts the design is not hidden.",
                  bold_prefix="Wins and losses. ")

    # conclusions
    doc.h1(f"{n_conc}. Conclusions and limitations")
    if D.dk:
        if have_suite:
            doc.bullets(suite_report.conclusion_bullets(D.su, rows))
        else:
            wins = [q for q in QIDS if D.t("pg", M, "default", q) / D.t("dk", M, "default", q) >= 1.5]
            doc.bullets([
                f"On dataset {M} DuckDB is clearly faster than PostgreSQL (by 1.5x or more) in: "
                + (", ".join(q.upper() for q in wins) if wins else "none of the queries") + ". Details are in Table 2.",
                "This report covers analytical queries on both engines. Run python src/run_all.py without --no-suite "
                "to include selective reads, writes, and concurrent clients.",
            ])
    else:
        doc.p("Conclusions will appear after DuckDB is measured.")
    lim = [
        "The benchmark uses a warm cache for query timing. CSV load times do not control the operating-system cache.",
        "Tuning was limited to a few secondary indexes chosen by hand; other options (partitioning, other index types, "
        "memory settings, DuckDB sorted loading) were not studied and could change some results.",
        "The data sizes are small by DBMS standards (up to a few million rows); on billions of rows the picture may change.",
    ]
    if have_suite:
        lim.append("PostgreSQL times include the client-server round trip (psql), DuckDB is embedded; PostgreSQL clients are separate "
                   "processes and DuckDB clients are threads in one process; durability settings are the defaults; the write "
                   "tests are micro-benchmarks. Reasons given for unexpected results are hypotheses, not tested.")
    if meta.get("time_simulated"):
        lim.insert(0, "The detection timestamps are simulated (run k on day k, 5 seconds per image) because the real runs "
                      "finished within minutes; the time queries therefore test the time-range mechanism, not real usage patterns.")
    if synthetic:
        lim.insert(0, "The synthetic class and confidence distributions model typical detector output. "
                      "Different distributions and physical row orders may change the timings.")
    doc.p("Limitations.", size=11).runs[0].bold = True
    doc.bullets(lim)

    doc.h1("References")
    doc.bullets([
        "Raasveldt M., Mühleisen H. DuckDB: an Embeddable Analytical Database. SIGMOD, 2019.",
        "Stonebraker M. et al. C-Store: A Column-oriented DBMS. VLDB, 2005.",
        "Boncz P., Zukowski M., Nes N. MonetDB/X100: Hyper-Pipelining Query Execution. CIDR, 2005.",
        "PostgreSQL documentation (postgresql.org/docs): physical storage, indexes, parallel query, EXPLAIN.",
        "DuckDB documentation (duckdb.org/docs): storage, indexes, execution format and query processing.",
    ])
    path = out_dir / "report.docx"
    doc.save(path)
    return path


def write_summary(D):
    out = D.dir / "summary.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["engine", "scale", "rows", "config", "query", "median_ms", "min_ms", "max_ms", "first_ms"])
        for eng, name in (("pg", "postgresql"), ("dk", "duckdb")):
            d = D.pg if eng == "pg" else D.dk
            if not d:
                continue
            for s in d["scales"]:
                for cfg, qs in d["scales"][s]["timings"].items():
                    for q, v in qs.items():
                        w.writerow([name, s, d["scales"][s]["meta"]["rows"], cfg, q, round(v["median"] * 1000, 3),
                                    round(v["min"] * 1000, 3), round(v["max"] * 1000, 3), round(v["first"] * 1000, 3)])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(ROOT / "results"))
    ap.add_argument("--out", default=str(ROOT / "report"))
    ap.add_argument("--engines", choices=("postgres", "duckdb", "postgres,duckdb"))
    ap.add_argument("--no-suite", action="store_true", help="ignore any saved suite results")
    ap.add_argument("--no-sql", action="store_true", help="do not print the SQL texts in the report (saves space)")
    a = ap.parse_args(argv)
    global SHOW_SQL
    SHOW_SQL = not a.no_sql
    D = Data(a.results, a.engines.split(",") if a.engines else None, not a.no_suite)
    for w in D.warnings:
        print("WARNING:", w)
    print("Summary:", write_summary(D))
    print("Report:", build(D, Path(a.out)))


if __name__ == "__main__":
    main()
