#!/usr/bin/env python3
"""Ridgeline weather network data quality checker (v0.2: GPS/clock + station baselines)."""

import csv
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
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


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def parse_nmea_latlon(val, hemi):
    if not val or "." not in val:
        return None
    dot = val.index(".")
    deg_len = dot - 2
    deg = float(val[:deg_len])
    mins = float(val[deg_len:])
    res = deg + mins / 60.0
    return -res if hemi in ("S", "W") else res


def valid_nmea_checksum(sentence):
    if not sentence.startswith("$") or "*" not in sentence:
        return False
    body, csum = sentence[1:].split("*", 1)
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(csum.strip()[:2], 16)
    except ValueError:
        return False


def load_pack(pack_dir):
    stations = {}
    with open(os.path.join(pack_dir, "stations.csv"), newline="") as f:
        for row in csv.DictReader(f):
            stations[row["station_id"]] = row

    data = {}
    nmea = {}
    for sid in sorted(stations):
        with open(os.path.join(pack_dir, "data", f"{sid}.csv"), newline="") as f:
            data[sid] = list(csv.DictReader(f))
        nmea_path = os.path.join(pack_dir, "gps", f"{sid}.nmea")
        if os.path.exists(nmea_path):
            with open(nmea_path) as f:
                nmea[sid] = [l.strip() for l in f if l.strip()]
        else:
            nmea[sid] = []
    return stations, data, nmea


def group_contiguous(timestamps, interval_min=10):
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


def analyze_gps(stations, nmea):
    """Verify metadata and detect clock offsets from NMEA logs."""
    flags = []
    clock_shifts = {}  # sid -> list of (start_logger_dt, end_logger_dt, offset_sec)

    for sid, lines in nmea.items():
        lats, lons, alts = [], [], []
        rmc_records = []
        for line in lines:
            if "," not in line:
                continue
            log_ts_str, sent = line.split(",", 1)
            if not valid_nmea_checksum(sent):
                continue
            fields = sent.split("*")[0].split(",")
            if fields[0] == "$GPRMC" and len(fields) >= 10 and fields[2] == "A":
                t_str, d_str = fields[1], fields[9]
                if len(t_str) >= 6 and len(d_str) == 6:
                    gps_dt = datetime.strptime(d_str + t_str[:6], "%d%m%y%H%M%S")
                    log_dt = datetime.strptime(log_ts_str, "%Y-%m-%d %H:%M:%S")
                    offset_s = (log_dt - gps_dt).total_seconds()
                    rmc_records.append((log_dt, gps_dt, offset_s))
                lat = parse_nmea_latlon(fields[3], fields[4])
                lon = parse_nmea_latlon(fields[5], fields[6])
                if lat is not None and lon is not None:
                    lats.append(lat)
                    lons.append(lon)
            elif fields[0] == "$GPGGA" and len(fields) >= 10 and fields[6] != "0":
                if fields[9]:
                    alts.append(float(fields[9]))

        if lats and lons:
            med_lat = float(np.median(lats))
            med_lon = float(np.median(lons))
            st_lat = float(stations[sid]["lat"])
            st_lon = float(stations[sid]["lon"])
            dist_km = haversine_km(st_lat, st_lon, med_lat, med_lon)
            if dist_km > 0.5:
                flags.append({
                    "station_id": sid,
                    "channel": "metadata",
                    "start_utc": rmc_records[0][1].strftime("%Y-%m-%d %H:%M") if rmc_records else "",
                    "end_utc": rmc_records[-1][1].strftime("%Y-%m-%d %H:%M") if rmc_records else "",
                    "issue": "wrong station coordinates",
                    "action": "correct",
                    "note": (
                        f"stations.csv lists ({st_lat:.4f}, {st_lon:.4f}) which is {dist_km:.1f} km from "
                        f"consistent GPS fixes ({med_lat:.4f}, {med_lon:.4f}); replace metadata with GPS coords."
                    ),
                })

        # Detect sustained clock offset (> 60s from GPS UTC)
        bad_runs = []
        cur = []
        for rec in rmc_records:
            if abs(rec[2]) > 60:
                cur.append(rec)
            else:
                if len(cur) >= 2:
                    bad_runs.append(cur)
                cur = []
        if len(cur) >= 2:
            bad_runs.append(cur)

        if bad_runs:
            clock_shifts[sid] = []
            for run in bad_runs:
                med_off = float(np.median([r[2] for r in run]))
                hours = med_off / 3600.0
                s_utc = run[0][1].strftime("%Y-%m-%d %H:%M")
                e_utc = run[-1][1].strftime("%Y-%m-%d %H:%M")
                clock_shifts[sid].append((run[0][0], run[-1][0], round(med_off)))
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s_utc,
                    "end_utc": e_utc,
                    "issue": "logger clock offset",
                    "action": "correct",
                    "note": (
                        f"Logger clock shifted by {hours:+.1f}h relative to GPS UTC starting near {s_utc}; "
                        f"add {-hours:+.1f}h to post-reboot timestamps."
                    ),
                })

    return flags, clock_shifts


def align_series(data, clock_shifts):
    """Build clean UTC-aligned row dicts per station without mutating raw CSV files."""
    aligned = {}
    extra_flags = []

    for sid, rows in data.items():
        # Detect backward timestamp jumps (reboot clock reset or appended duplicate block)
        dts = [datetime.strptime(r["timestamp_utc"], "%Y-%m-%d %H:%M") for r in rows]
        jump_idx = None
        for i in range(1, len(dts)):
            if dts[i] <= dts[i - 1]:
                jump_idx = i
                break

        has_clock_shift = sid in clock_shifts and len(clock_shifts[sid]) > 0
        shift_sec = clock_shifts[sid][0][2] if has_clock_shift else 0

        seen = {}
        dup_block_ts = []
        for idx, r in enumerate(rows):
            dt = dts[idx]
            if jump_idx is not None and idx >= jump_idx and has_clock_shift:
                # Re-align shifted rows to true UTC
                dt = dt - timedelta(seconds=shift_sec)
            ts_utc = dt.strftime("%Y-%m-%d %H:%M")
            if ts_utc in seen:
                dup_block_ts.append(ts_utc)
            else:
                new_r = dict(r)
                new_r["timestamp_utc"] = ts_utc
                seen[ts_utc] = new_r

        aligned[sid] = seen

        # Report duplicate rows ONLY if not explained by the clock-shift overlap
        if dup_block_ts and not has_clock_shift:
            for s, e in group_contiguous(dup_block_ts):
                extra_flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "duplicate day block",
                    "action": "exclude",
                    "note": f"Exact duplicate rows for {s}..{e} appended out of sequence; drop duplicates.",
                })

        # Missing gaps (excluding post-clock-shift duplicate/backward jump)
        sorted_ts = sorted(seen.keys())
        sorted_dt = [datetime.strptime(t, "%Y-%m-%d %H:%M") for t in sorted_ts]
        for i in range(1, len(sorted_dt)):
            diff_min = (sorted_dt[i] - sorted_dt[i - 1]).total_seconds() / 60.0
            if diff_min > 15:
                s_gap = (sorted_dt[i - 1] + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
                e_gap = (sorted_dt[i] - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
                extra_flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s_gap,
                    "end_utc": e_gap,
                    "issue": "missing data gap",
                    "action": "exclude",
                    "note": f"No telemetry logged for {diff_min - 10:.0f} minutes ({int((diff_min-10)/10)} intervals).",
                })

    return aligned, extra_flags


def check_v2(pack_dir):
    stations, data, nmea = load_pack(pack_dir)
    flags, clock_shifts = analyze_gps(stations, nmea)
    aligned, time_flags = align_series(data, clock_shifts)
    flags.extend(time_flags)

    # Single-station bounds & flatlines on UTC-aligned series
    for sid, ts_map in aligned.items():
        ts_sorted = sorted(ts_map.keys())
        for col in SENSOR_COLS:
            bad_ts = []
            for t in ts_sorted:
                val = float(ts_map[t][col])
                lo, hi = PHYS_BOUNDS[col]
                if val < lo or val > hi:
                    bad_ts.append(t)
            for s, e in group_contiguous(bad_ts):
                flags.append({
                    "station_id": sid,
                    "channel": col,
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "out of physical range",
                    "action": "exclude",
                    "note": f"{col} exceeds physical range [{PHYS_BOUNDS[col][0]}, {PHYS_BOUNDS[col][1]}].",
                })

            # Flatlines >= 12 steps
            run_start = 0
            for i in range(1, len(ts_sorted) + 1):
                same = (
                    i < len(ts_sorted)
                    and ts_map[ts_sorted[i]][col] == ts_map[ts_sorted[i - 1]][col]
                )
                if not same:
                    run_len = i - run_start
                    val = float(ts_map[ts_sorted[run_start]][col])
                    if run_len >= 12 and not (col in ("rain_mm", "ghi_wm2") and val == 0.0):
                        flags.append({
                            "station_id": sid,
                            "channel": col,
                            "start_utc": ts_sorted[run_start],
                            "end_utc": ts_sorted[i - 1],
                            "issue": "stuck sensor flatline",
                            "action": "exclude",
                            "note": f"{col} stayed constant at {val} for {run_len} consecutive intervals.",
                        })
                    run_start = i

    # Build aligned time grid across network
    all_ts = sorted({t for smap in aligned.values() for t in smap})
    sids = sorted(aligned.keys())

    # Pressure step detection using station-relative anomaly
    for sid in sids:
        res_ts = []
        res_vals = []
        for t in all_ts:
            if sid not in aligned[t] if False else (t not in aligned[sid]):
                continue
            peers = [float(aligned[p][t]["pressure_hpa"]) for p in sids if p != sid and t in aligned[p]]
            if len(peers) >= 4:
                res_ts.append(t)
                res_vals.append(float(aligned[sid][t]["pressure_hpa"]) - np.median(peers))
        res_arr = np.array(res_vals)
        win = 72  # 12 hours before/after
        best_step = 0.0
        best_idx = None
        for i in range(win, len(res_arr) - win):
            jump = abs(res_arr[i] - res_arr[i - 1])
            if jump > 2.5:
                step = float(np.median(res_arr[i:i + win]) - np.median(res_arr[i - win:i]))
                if abs(step) > abs(best_step):
                    best_step = step
                    best_idx = i
        if best_idx is not None and abs(best_step) > 2.5:
            # Verify persistent offset across remainder
            full_post = float(np.median(res_arr[best_idx:]) - np.median(res_arr[:best_idx]))
            flags.append({
                "station_id": sid,
                "channel": "pressure_hpa",
                "start_utc": res_ts[best_idx],
                "end_utc": res_ts[-1],
                "issue": "uncalibrated pressure step offset",
                "action": "correct",
                "note": (
                    f"Station pressure jumped by {best_step:+.2f} hPa at {res_ts[best_idx]} vs network peers "
                    f"(full post shift {full_post:+.2f} hPa); subtract {full_post:+.2f} hPa from {res_ts[best_idx]} onward."
                ),
            })

    # Naive additive residual check on wind_kmh (testing in v0.2 to evaluate!)
    for sid in sids:
        res_ts = []
        res_vals = []
        for t in all_ts:
            if t not in aligned[sid]:
                continue
            peers = [float(aligned[p][t]["wind_kmh"]) for p in sids if p != sid and t in aligned[p]]
            if len(peers) >= 4:
                res_ts.append(t)
                res_vals.append(float(aligned[sid][t]["wind_kmh"]) - np.median(peers))
        res_arr = np.array(res_vals)
        # Check daily residual deviation > 4 km/h
        bad_days = []
        days = sorted({t[:10] for t in res_ts})
        for d in days:
            d_vals = [res_vals[i] for i, t in enumerate(res_ts) if t.startswith(d)]
            if d_vals and abs(np.mean(d_vals) - np.median(res_arr)) > 5.0:
                bad_days.append(d)
        if bad_days:
            flags.append({
                "station_id": sid,
                "channel": "wind_kmh",
                "start_utc": bad_days[0] + " 00:00",
                "end_utc": bad_days[-1] + " 23:50",
                "issue": "wind residual shift",
                "action": "exclude",
                "note": f"Daily wind residual shifted >5 km/h from station median on {len(bad_days)} days.",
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
    result = check_v2(sys.argv[1])
    write_flags(result, "flags.csv")
    print(f"Wrote {len(result)} flags to flags.csv")
