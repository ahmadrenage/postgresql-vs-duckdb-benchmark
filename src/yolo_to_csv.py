"""Converts real YOLO predictions into a CSV for the measurements.

Expected format is YOLO with --save-txt --save-conf: one .txt file per image,
each line:  class x_center y_center width height confidence
(coordinates normalized to 0..1). Detection time is taken from the file modification time.

Example (two runs, two models):
  python src/yolo_to_csv.py --name real \
      --run yolo26n=runs/detect/n/labels --run yolo26s=runs/detect/s/labels
Then:
  python src/run_all.py --custom real
"""
import argparse
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from common import (CSV_COLUMNS, DATA_DIR, csv_path, derive_params, meta_path, save_json)

VISDRONE = ["pedestrian", "people", "bicycle", "car", "van", "truck",
            "tricycle", "awning-tricycle", "bus", "motor"]

# The 80 COCO classes, in the order used by COCO-pretrained YOLO models (class id 0..79).
COCO = ("person,bicycle,car,motorcycle,airplane,bus,train,truck,boat,traffic light,fire hydrant,stop sign,"
        "parking meter,bench,bird,cat,dog,horse,sheep,cow,elephant,bear,zebra,giraffe,backpack,umbrella,"
        "handbag,tie,suitcase,frisbee,skis,snowboard,sports ball,kite,baseball bat,baseball glove,skateboard,"
        "surfboard,tennis racket,bottle,wine glass,cup,fork,knife,spoon,bowl,banana,apple,sandwich,orange,"
        "broccoli,carrot,hot dog,pizza,donut,cake,chair,couch,potted plant,bed,dining table,toilet,tv,laptop,"
        "mouse,remote,keyboard,cell phone,microwave,oven,toaster,sink,refrigerator,book,clock,vase,scissors,"
        "teddy bear,hair drier,toothbrush").split(",")
PRESETS = {"coco": COCO, "visdrone": VISDRONE}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True, help="dataset name (creates data/<name>.csv)")
    ap.add_argument("--run", action="append", required=True, metavar="MODEL=FOLDER",
                    help="may be repeated; each --run is one model run")
    ap.add_argument("--names", default="coco",
                    help="'coco' (default: COCO-pretrained model such as yolo26n), 'visdrone' "
                         "(model trained on VisDrone), or class names separated by commas")
    ap.add_argument("--simulate-time", action="store_true",
                    help="use simulated processing timestamps (run k on day k, 5 s per image) instead of "
                         "file modification times; recommended, because real runs finish within minutes")
    ap.add_argument("--base-time", default="2026-03-01 09:00:00", help="start time for --simulate-time")
    ap.add_argument("--seconds-per-image", type=float, default=5.0)
    ap.add_argument("--img-w", type=float, default=1.0, help="image width, if you want pixels")
    ap.add_argument("--img-h", type=float, default=1.0)
    args = ap.parse_args()
    names = PRESETS.get(args.names.lower()) or args.names.split(",")

    rows = []
    stems = {}
    for run_id, spec in enumerate(args.run, start=1):
        model, folder = spec.split("=", 1)
        for f in sorted(Path(folder).glob("*.txt")):
            image_id = stems.setdefault(f.stem, len(stems))
            if args.simulate_time:
                base_ts = (datetime.fromisoformat(args.base_time) + timedelta(days=run_id - 1)
                           + timedelta(seconds=image_id * args.seconds_per_image))
            else:
                base_ts = datetime.fromtimestamp(f.stat().st_mtime)
            for line in f.read_text().splitlines():
                p = line.split()
                if len(p) < 6:
                    continue
                c = int(float(p[0]))
                cx, cy, w, h, conf = (float(v) for v in p[1:6])
                W, H = args.img_w, args.img_h
                ts = base_ts + timedelta(milliseconds=len(rows) % 1000) if args.simulate_time else base_ts
                rows.append((run_id, model, image_id, f.stem + ".jpg", c,
                             names[c] if c < len(names) else str(c), conf,
                             round((cx - w / 2) * W, 6), round((cy - h / 2) * H, 6), round(w * W, 6), round(h * H, 6), ts))
    if not rows:
        raise SystemExit("No detections found. Check the path and the file format.")

    df = pd.DataFrame(rows, columns=["run_id", "model", "image_id", "image_name", "class_id",
                                     "class_name", "confidence", "x", "y", "w", "h", "detected_at"])
    df.insert(0, "det_id", range(1, len(df) + 1))
    df = df[CSV_COLUMNS]
    DATA_DIR.mkdir(exist_ok=True)
    df.to_csv(csv_path(args.name), index=False, date_format="%Y-%m-%d %H:%M:%S.%f")

    counts = {k: int(v) for k, v in df["class_name"].value_counts().items()}
    median_ts = df["detected_at"].sort_values().iloc[len(df) // 2]
    conf_counts = {thr: {k: int(v) for k, v in df.loc[df["confidence"] >= thr, "class_name"].value_counts().items()}
                   for thr in (0.8, 0.7, 0.5, 0.3, 0.1, 0.05)}
    meta = dict(name=args.name, source="yolo", time_simulated=args.simulate_time, rows=len(df), images=int(df["image_id"].nunique()),
                runs=int(df["run_id"].nunique()), models=sorted(df["model"].unique().tolist()),
                class_counts=counts, csv_bytes=csv_path(args.name).stat().st_size,
                params=derive_params(counts, df["run_id"].min(), median_ts, conf_counts))
    save_json(meta_path(args.name), meta)
    print(f"Wrote {len(df):,} detections to {csv_path(args.name)}")


if __name__ == "__main__":
    main()
