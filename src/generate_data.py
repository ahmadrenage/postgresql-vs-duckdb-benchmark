"""Generator of detection metadata that looks like YOLO output for aerial images (VisDrone).

This is synthetic data: boxes and confidences are random. It lets us compare the DBMS
on datasets of different sizes (S, M, L). Real YOLO predictions are converted into the
same CSV by yolo_to_csv.py.

Example:  python src/generate_data.py --scales S,M
"""
import argparse
import time

import numpy as np
import pandas as pd

from common import (CSV_COLUMNS, DATA_DIR, SCALES, csv_path, derive_params,
                    meta_path, save_json)

# 10 VisDrone-DET classes. Shares are approximate: cars and pedestrians are frequent, buses are rare.
CLASSES = ["pedestrian", "people", "bicycle", "car", "van", "truck",
           "tricycle", "awning-tricycle", "bus", "motor"]
WEIGHTS = np.array([0.24, 0.08, 0.04, 0.36, 0.05, 0.03, 0.02, 0.01, 0.02, 0.15])

# Three "models": the larger the model, the higher the mean confidence (Beta distribution parameters).
MODELS = ["yolo_n", "yolo_s", "yolo_m"]
BETA_A = np.array([4.5, 5.0, 5.5])
BETA_B = np.array([3.5, 3.0, 2.5])
DET_FACTOR = np.array([0.9, 1.0, 1.1])  # a larger model finds slightly more objects

BASE_TIME = np.datetime64("2026-03-01T09:00:00")
SECONDS_PER_IMAGE = 5   # one model processes one image in 5 seconds (nominal)


def generate(name, images, runs, mean_dets, seed=42, force=False):
    out = csv_path(name)
    if out.exists() and meta_path(name).exists() and not force:
        print(f"[{name}] already exists: {out.name} (use --force to regenerate)")
        return
    t0 = time.perf_counter()
    rng = np.random.default_rng(seed)
    DATA_DIR.mkdir(exist_ok=True)

    # Object density per image (the same for all runs).
    sigma = 0.8
    density = rng.lognormal(mean=np.log(mean_dets) - sigma ** 2 / 2, sigma=sigma, size=images)
    run_model = np.arange(runs) % len(MODELS)                      # which model is used in which run
    lam = density[None, :] * DET_FACTOR[run_model][:, None]         # runs x images
    counts = rng.poisson(lam)                                       # detections per (run, image)
    total = int(counts.sum())

    run_idx = np.repeat(np.repeat(np.arange(runs), images), counts.ravel())
    img_idx = np.repeat(np.tile(np.arange(images), runs), counts.ravel())
    model_idx = run_model[run_idx]

    class_id = rng.choice(len(CLASSES), size=total, p=WEIGHTS)
    confidence = np.clip(rng.beta(BETA_A[model_idx], BETA_B[model_idx]), 0.05, 0.9999)

    # Time: run k happens on day k, images are processed in order.
    offset = run_idx * 86400 + img_idx * SECONDS_PER_IMAGE
    ts_ms = (offset * 1000 + rng.integers(0, 1000, size=total)).astype("int64")
    detected_at = BASE_TIME.astype("datetime64[ms]") + ts_ms.astype("timedelta64[ms]")

    names_img = np.array([f"img_{i:06d}.jpg" for i in range(images)])
    names_cls = np.array(CLASSES)
    names_model = np.array(MODELS)

    # Write the CSV in chunks so everything is not held in memory as one pandas table.
    chunk = 500_000
    first = True
    for start in range(0, total, chunk):
        sl = slice(start, min(start + chunk, total))
        n = sl.stop - sl.start
        df = pd.DataFrame({
            "det_id": np.arange(sl.start + 1, sl.stop + 1, dtype="int64"),
            "run_id": run_idx[sl] + 1,
            "model": names_model[model_idx[sl]],
            "image_id": img_idx[sl],
            "image_name": names_img[img_idx[sl]],
            "class_id": class_id[sl],
            "class_name": names_cls[class_id[sl]],
            "confidence": np.round(confidence[sl], 4),
            "x": np.round(rng.uniform(0, 1900, n), 1),
            "y": np.round(rng.uniform(0, 1050, n), 1),
            "w": np.round(rng.lognormal(3.2, 0.5, n), 1),
            "h": np.round(rng.lognormal(3.4, 0.5, n), 1),
            "detected_at": pd.to_datetime(detected_at[sl]),
        })[CSV_COLUMNS]
        df.to_csv(out, mode="w" if first else "a", header=first, index=False,
                  date_format="%Y-%m-%d %H:%M:%S.%f")
        first = False

    class_counts = {c: int(v) for c, v in zip(CLASSES, np.bincount(class_id, minlength=len(CLASSES)))}
    median_ts = pd.Timestamp(np.sort(detected_at)[total // 2])
    conf_counts = {thr: {c: int(v) for c, v in zip(CLASSES, np.bincount(class_id[confidence >= thr], minlength=len(CLASSES)))}
                   for thr in (0.8, 0.7, 0.5, 0.3, 0.1, 0.05)}
    params = derive_params(class_counts, 1, median_ts, conf_counts)
    meta = dict(
        name=name, source="synthetic", seed=seed, rows=total, images=images, runs=runs,
        models=MODELS, classes=CLASSES, class_counts=class_counts,
        csv_bytes=out.stat().st_size, params=params,
    )
    save_json(meta_path(name), meta)
    print(f"[{name}] rows: {total:,}, CSV: {out.stat().st_size / 1e6:.1f} MB, "
          f"time: {time.perf_counter() - t0:.1f} s, query parameters: {params}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scales", default="S,M,L", help="for example S,M or S,M,L")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    for name in args.scales.split(","):
        name = name.strip().upper()
        generate(name, seed=args.seed, force=args.force, **SCALES[name])


if __name__ == "__main__":
    main()
