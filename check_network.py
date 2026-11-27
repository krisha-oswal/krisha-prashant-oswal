#!/usr/bin/env python3
"""Ridgeline weather network data quality checker (v0.1 baseline)."""

import csv
import os
import sys
from collections import Counter
from datetime import datetime
import numpy as np


SENSOR_COLS = [
    "temp_c",
    "rh_pct",
    "pressure_hpa",
    "wind_kmh",
    "wind_dir_deg",
    "rain_mm",
    "ghi_wm2",
]

PHYS_BOUNDS = {
    "temp_c": (-35.0, 45.0),
    "rh_pct": (0.0, 100.0),
    "pressure_hpa": (600.0, 1050.0),
    "wind_kmh": (0.0, 180.0),
    "wind_dir_deg": (0.0, 360.0),
    "rain_mm": (0.0, 50.0),
    "ghi_wm2": (0.0, 1400.0),
}


def load_pack(pack_dir):
    stations = {}
    with open(os.path.join(pack_dir, "stations.csv"), newline="") as f:
        for row in csv.DictReader(f):
            stations[row["station_id"]] = row

    data = {}
    for sid in sorted(stations):
        csv_path = os.path.join(pack_dir, "data", f"{sid}.csv")
        with open(csv_path, newline="") as f:
            data[sid] = list(csv.DictReader(f))
    return stations, data


def group_contiguous(timestamps, interval_min=10):
    """Group sorted YYYY-MM-DD HH:MM timestamps into contiguous spans."""
    if not timestamps:
        return []
    dts = sorted(datetime.strptime(t, "%Y-%m-%d %H:%M") for t in set(timestamps))
    spans = []
    start = prev = dts[0]
    for dt in dts[1:]:
        if (dt - prev).total_seconds() / 60.0 <= interval_min * 1.5:
            prev = dt
        else:
            spans.append((start.strftime("%Y-%m-%d %H:%M"), prev.strftime("%Y-%m-%d %H:%M")))
            start = prev = dt
    spans.append((start.strftime("%Y-%m-%d %H:%M"), prev.strftime("%Y-%m-%d %H:%M")))
    return spans


def check_v1(pack_dir):
    stations, data = load_pack(pack_dir)
    flags = []

    # 1. Timestamp gaps and duplicates
    for sid, rows in data.items():
        ts_list = [r["timestamp_utc"] for r in rows]
        counts = Counter(ts_list)
        dups = [t for t, c in counts.items() if c > 1]
        for s, e in group_contiguous(dups):
            flags.append({
                "station_id": sid,
                "channel": "all",
                "start_utc": s,
                "end_utc": e,
                "issue": "duplicate timestamps",
                "action": "exclude",
                "note": f"Timestamps repeated in logger CSV between {s} and {e}.",
            })

        dts = [datetime.strptime(t, "%Y-%m-%d %H:%M") for t in ts_list]
        for i in range(1, len(dts)):
            diff_min = (dts[i] - dts[i - 1]).total_seconds() / 60.0
            if diff_min > 15:
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": ts_list[i - 1],
                    "end_utc": ts_list[i],
                    "issue": "missing data gap",
                    "action": "exclude",
                    "note": f"Logger records jump {diff_min:.0f} minutes with no rows logged.",
                })

    # 2. Range checks & constant flatlines
    for sid, rows in data.items():
        for col in SENSOR_COLS:
            bad_ts = []
            for r in rows:
                val = float(r[col])
                lo, hi = PHYS_BOUNDS[col]
                if val < lo or val > hi:
                    bad_ts.append(r["timestamp_utc"])
            for s, e in group_contiguous(bad_ts):
                flags.append({
                    "station_id": sid,
                    "channel": col,
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "out of physical range",
                    "action": "exclude",
                    "note": f"{col} exceeds [{PHYS_BOUNDS[col][0]}, {PHYS_BOUNDS[col][1]}].",
                })

            # Flatlines >= 12 steps (2 hours), ignore 0.0 for rain/ghi
            run_start = 0
            for i in range(1, len(rows) + 1):
                same = (
                    i < len(rows)
                    and rows[i][col] == rows[i - 1][col]
                )
                if not same:
                    run_len = i - run_start
                    val = float(rows[run_start][col])
                    if run_len >= 12 and not (col in ("rain_mm", "ghi_wm2") and val == 0.0):
                        flags.append({
                            "station_id": sid,
                            "channel": col,
                            "start_utc": rows[run_start]["timestamp_utc"],
                            "end_utc": rows[i - 1]["timestamp_utc"],
                            "issue": "stuck sensor flatline",
                            "action": "exclude",
                            "note": f"{col} stayed constant at {val} for {run_len} consecutive intervals.",
                        })
                    run_start = i

    # 3. Naive cross-station MAD outlier check per timestamp
    by_ts = {}
    for sid, rows in data.items():
        for r in rows:
            by_ts.setdefault(r["timestamp_utc"], {})[sid] = r

    for col in ("temp_c", "pressure_hpa", "wind_kmh"):
        outliers = {sid: [] for sid in data}
        for ts, smap in sorted(by_ts.items()):
            if len(smap) < 5:
                continue
            vals = np.array([float(smap[s][col]) for s in smap])
            med = np.median(vals)
            mad = max(np.median(np.abs(vals - med)) * 1.4826, 0.5)
            for s, r in smap.items():
                if abs(float(r[col]) - med) > 5.0 * mad:
                    outliers[s].append(ts)
        for sid, ts_hits in outliers.items():
            for s, e in group_contiguous(ts_hits):
                if s != e:  # multi-step deviation
                    flags.append({
                        "station_id": sid,
                        "channel": col,
                        "start_utc": s,
                        "end_utc": e,
                        "issue": "cross-station outlier",
                        "action": "exclude",
                        "note": f"{col} deviates >5 MAD from raw network median.",
                    })

    return flags


def write_flags(flags, out_path="flags.csv"):
    fields = ["station_id", "channel", "start_utc", "end_utc", "issue", "action", "note"]
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in sorted(flags, key=lambda r: (r["station_id"], r["start_utc"], r["channel"])):
            w.writerow(row)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 check_network.py <pack_folder>", file=sys.stderr)
        sys.exit(1)
    result = check_v1(sys.argv[1])
    write_flags(result, "flags.csv")
    print(f"Wrote {len(result)} flags to flags.csv")
