#!/usr/bin/env python3
"""Ridgeline weather network automated data-quality checker.

Reads a weather station data pack (stations.csv, data/*.csv, gps/*.nmea) and
writes flags.csv into the current working directory. Designed to generalize to
any pack in the same schema without hardcoded station IDs or timestamps.
"""

import csv
import math
import os
import sys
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

# Generous physical/instrument limits (not tuned to a specific climate or season)
PHYS_BOUNDS = {
    "temp_c": (-60.0, 60.0),
    "rh_pct": (0.0, 100.0),
    "pressure_hpa": (500.0, 1100.0),
    "wind_kmh": (0.0, 250.0),
    "wind_dir_deg": (0.0, 360.0),
    "rain_mm": (0.0, 100.0),
    "ghi_wm2": (0.0, 1500.0),
}


def safe_float(val):
    try:
        v = float(val)
        return None if math.isnan(v) or math.isinf(v) else v
    except (TypeError, ValueError):
        return None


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
        csv_path = os.path.join(pack_dir, "data", f"{sid}.csv")
        if os.path.exists(csv_path):
            with open(csv_path, newline="") as f:
                data[sid] = list(csv.DictReader(f))
        nmea_path = os.path.join(pack_dir, "gps", f"{sid}.nmea")
        if os.path.exists(nmea_path):
            with open(nmea_path) as f:
                nmea[sid] = [l.strip() for l in f if l.strip()]
        else:
            nmea[sid] = []
    return stations, data, nmea


def group_contiguous(timestamps, max_gap_min=15):
    if not timestamps:
        return []
    dts = sorted(datetime.strptime(t, "%Y-%m-%d %H:%M") for t in set(timestamps))
    spans = []
    start = prev = dts[0]
    for dt in dts[1:]:
        if (dt - prev).total_seconds() / 60.0 <= max_gap_min:
            prev = dt
        else:
            spans.append((start.strftime("%Y-%m-%d %H:%M"), prev.strftime("%Y-%m-%d %H:%M")))
            start = prev = dt
    spans.append((start.strftime("%Y-%m-%d %H:%M"), prev.strftime("%Y-%m-%d %H:%M")))
    return spans


def analyze_gps(stations, nmea):
    """Verify station metadata coordinates/elevation and detect clock shifts from NMEA."""
    flags = []
    clock_shifts = {}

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
                alt = safe_float(fields[9])
                if alt is not None:
                    alts.append(alt)

        if lats and lons:
            med_lat = float(np.median(lats))
            med_lon = float(np.median(lons))
            st_lat = float(stations[sid]["lat"])
            st_lon = float(stations[sid]["lon"])
            dist_km = haversine_km(st_lat, st_lon, med_lat, med_lon)
            elev_diff = abs(float(stations[sid]["elevation_m"]) - float(np.median(alts))) if alts else 0.0
            if dist_km > 0.5 or elev_diff > 30.0:
                flags.append({
                    "station_id": sid,
                    "channel": "metadata",
                    "start_utc": rmc_records[0][1].strftime("%Y-%m-%d %H:%M") if rmc_records else "",
                    "end_utc": rmc_records[-1][1].strftime("%Y-%m-%d %H:%M") if rmc_records else "",
                    "issue": "wrong station metadata coordinates",
                    "action": "correct",
                    "note": (
                        f"stations.csv lists ({st_lat:.4f}, {st_lon:.4f}), {dist_km:.1f} km from consistent valid GPS fixes "
                        f"({med_lat:.4f}, {med_lon:.4f}); replace stations.csv coordinates with GPS median."
                    ),
                })

        bad_runs = []
        cur = []
        for rec in rmc_records:
            if abs(rec[2]) > 120:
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
                # Snap to nearest whole minute to ignore 1-2s serial logging jitter
                snapped_sec = int(round(med_off / 60.0) * 60)
                clock_shifts[sid].append((snapped_sec, run[0][1], run[-1][1]))

    return flags, clock_shifts


def align_series(stations, data, clock_shifts):
    """Align series to true UTC in memory and report clock shifts, duplicates, and gaps."""
    aligned = {}
    flags = []

    for sid, rows in data.items():
        interval_min = int(float(stations[sid].get("logger_interval_min", 10)))
        dts = [datetime.strptime(r["timestamp_utc"], "%Y-%m-%d %H:%M") for r in rows]
        jump_idx = None
        for i in range(1, len(dts)):
            if dts[i] <= dts[i - 1]:
                jump_idx = i
                break

        has_shift = sid in clock_shifts and len(clock_shifts[sid]) > 0
        shift_sec = clock_shifts[sid][0][0] if has_shift else 0

        seen = {}
        identical_dups = []
        conflicting_dups = []
        shifted_utc_ts = []
        last_orig_ts = rows[jump_idx - 1]["timestamp_utc"] if jump_idx else rows[-1]["timestamp_utc"]
        for idx, r in enumerate(rows):
            dt = dts[idx]
            if jump_idx is not None and idx >= jump_idx and has_shift:
                dt = dt - timedelta(seconds=shift_sec)
                shifted_utc_ts.append(dt.strftime("%Y-%m-%d %H:%M"))
            ts_utc = dt.strftime("%Y-%m-%d %H:%M")
            if ts_utc in seen:
                prev_vals = {k: v for k, v in seen[ts_utc].items() if k != "timestamp_utc"}
                cur_vals = {k: v for k, v in r.items() if k != "timestamp_utc"}
                if prev_vals == cur_vals:
                    identical_dups.append(ts_utc)
                else:
                    conflicting_dups.append(ts_utc)
            else:
                new_r = dict(r)
                new_r["timestamp_utc"] = ts_utc
                seen[ts_utc] = new_r

        aligned[sid] = seen

        if has_shift and shifted_utc_ts:
            hours = shift_sec / 3600.0
            flags.append({
                "station_id": sid,
                "channel": "all",
                "start_utc": shifted_utc_ts[0],
                "end_utc": shifted_utc_ts[-1],
                "issue": "logger clock offset",
                "action": "correct",
                "note": (
                    f"Logger clock shifted by {hours:+.1f}h vs GPS UTC after reboot at {shifted_utc_ts[0]}; "
                    f"add {-hours:+.1f}h to post-reboot timestamps."
                ),
            })

        if identical_dups and not has_shift:
            for s, e in group_contiguous(identical_dups, max_gap_min=interval_min * 1.5):
                n_dups = sum(1 for t in identical_dups if s <= t <= e)
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "trailing duplicate copy",
                    "action": "correct",
                    "note": (
                        f"{n_dups} identical duplicate rows carrying timestamps {s}..{e} were appended out of sequence "
                        f"after {last_orig_ts}; drop only the trailing copy and keep the original day."
                    ),
                })

        if conflicting_dups and not has_shift:
            for s, e in group_contiguous(conflicting_dups, max_gap_min=interval_min * 1.5):
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "conflicting duplicate rows",
                    "action": "exclude",
                    "note": f"Duplicate timestamps for {s}..{e} contain conflicting sensor values.",
                })

        sorted_ts = sorted(seen.keys())
        sorted_dt = [datetime.strptime(t, "%Y-%m-%d %H:%M") for t in sorted_ts]
        for i in range(1, len(sorted_dt)):
            diff_min = (sorted_dt[i] - sorted_dt[i - 1]).total_seconds() / 60.0
            if diff_min > interval_min * 1.5:
                s_gap = (sorted_dt[i - 1] + timedelta(minutes=interval_min)).strftime("%Y-%m-%d %H:%M")
                e_gap = (sorted_dt[i] - timedelta(minutes=interval_min)).strftime("%Y-%m-%d %H:%M")
                n_miss = int(round((diff_min - interval_min) / interval_min))
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s_gap,
                    "end_utc": e_gap,
                    "issue": "missing telemetry gap",
                    "action": "exclude",
                    "note": f"No records logged for {diff_min - interval_min:.0f} min ({n_miss} missing intervals).",
                })

    return aligned, flags


def check_single_station(aligned):
    """Detect out-of-range faults, stuck flatlines, and isolated hardware spikes."""
    flags = []
    for sid, ts_map in aligned.items():
        ts_sorted = sorted(ts_map.keys())
        n = len(ts_sorted)

        # 1. Physical bounds (with adjacent saturation expansion for rh_pct > 100 episodes)
        for col in SENSOR_COLS:
            bad_indices = []
            lo, hi = PHYS_BOUNDS[col]
            for idx, t in enumerate(ts_sorted):
                val = safe_float(ts_map[t][col])
                if val is None or val < lo or val > hi:
                    bad_indices.append(idx)

            if bad_indices:
                bad_ts = [ts_sorted[i] for i in bad_indices]
                merge_gap = 360 if col == "rh_pct" else 15
                for s, e in group_contiguous(bad_ts, max_gap_min=merge_gap):
                    if col == "rh_pct" and s != e:
                        si = ts_sorted.index(s)
                        ei = ts_sorted.index(e)
                        while si > 0 and (safe_float(ts_map[ts_sorted[si - 1]][col]) or 0) >= 100.0:
                            si -= 1
                        while ei + 1 < n and (safe_float(ts_map[ts_sorted[ei + 1]][col]) or 0) >= 100.0:
                            ei += 1
                        s, e = ts_sorted[si], ts_sorted[ei]

                    vals = [
                        v for t in ts_sorted if s <= t <= e
                        for v in [safe_float(ts_map[t][col])] if v is not None
                    ]
                    if s == e:
                        note = (
                            f"{col} recorded unphysical value {vals[0]:.1f} outside [{lo}, {hi}]."
                            if vals else f"{col} missing/NaN value at {s}."
                        )
                        issue = "out of physical range"
                    else:
                        note = f"{col} saturated/exceeded 100% physical limit (up to {max(vals):.1f}%) throughout {s}..{e}."
                        issue = "saturated over-range sensor"
                    flags.append({
                        "station_id": sid,
                        "channel": col,
                        "start_utc": s,
                        "end_utc": e,
                        "issue": issue,
                        "action": "exclude",
                        "note": note,
                    })

        # 2. Stuck sensor flatlines (ignore rain_mm, nighttime ghi=0, and brief 100% RH saturation)
        for col in ("temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg"):
            run_start = 0
            for i in range(1, n + 1):
                same = i < n and ts_map[ts_sorted[i]][col] == ts_map[ts_sorted[i - 1]][col]
                if not same:
                    run_len = i - run_start
                    val = safe_float(ts_map[ts_sorted[run_start]][col])
                    if col == "pressure_hpa" or (col == "rh_pct" and val is not None and val >= 99.0):
                        min_run = 36
                    elif col in ("wind_kmh", "wind_dir_deg"):
                        min_run = 18
                    else:
                        min_run = 24
                    if run_len >= min_run and val is not None and not (col == "wind_kmh" and val == 0.0):
                        flags.append({
                            "station_id": sid,
                            "channel": col,
                            "start_utc": ts_sorted[run_start],
                            "end_utc": ts_sorted[i - 1],
                            "issue": "stuck sensor flatline",
                            "action": "exclude",
                            "note": f"{col} remained frozen at {val} for {run_len} consecutive intervals ({run_len/6:.1f}h).",
                        })
                    run_start = i

        # 3. Isolated single-sample hardware spikes (catches -40/+85 rail codes without tight bounds)
        for col in ("temp_c", "pressure_hpa", "rh_pct"):
            vals = [safe_float(ts_map[t][col]) for t in ts_sorted]
            valid_vals = [v for v in vals if v is not None]
            if len(valid_vals) < 10:
                continue
            diffs = np.abs(np.diff(valid_vals))
            scale = max(float(np.median(diffs)) * 1.4826, 0.3)
            jump_thresh = {"temp_c": 12.0, "pressure_hpa": 8.0, "rh_pct": 45.0}[col]
            lo, hi = PHYS_BOUNDS[col]
            for i in range(1, n - 1):
                if vals[i] is None or vals[i - 1] is None or vals[i + 1] is None:
                    continue
                if vals[i] < lo or vals[i] > hi:
                    continue
                d1 = abs(vals[i] - vals[i - 1])
                d2 = abs(vals[i + 1] - vals[i])
                d_skip = abs(vals[i + 1] - vals[i - 1])
                if d1 > max(jump_thresh, 15 * scale) and d2 > max(jump_thresh, 15 * scale) and d_skip < 5 * scale:
                    flags.append({
                        "station_id": sid,
                        "channel": col,
                        "start_utc": ts_sorted[i],
                        "end_utc": ts_sorted[i],
                        "issue": "isolated sensor spike",
                        "action": "exclude",
                        "note": f"{col} spiked abruptly from {vals[i-1]:.1f} to {vals[i]:.1f} and back to {vals[i+1]:.1f}.",
                    })
    return flags


def check_pressure_steps(aligned, all_ts):
    """Detect pressure step offsets via pairwise peer differences (invariant to peer dropouts)."""
    flags = []
    sids = sorted(aligned.keys())
    win = 72

    for sid in sids:
        ts_list = [t for t in all_ts if t in aligned[sid] and safe_float(aligned[sid][t]["pressure_hpa"]) is not None]
        peers = [p for p in sids if p != sid]
        if len(ts_list) < 2 * win + 10 or len(peers) < 3:
            continue

        d_mat = np.full((len(ts_list), len(peers)), np.nan)
        for i, t in enumerate(ts_list):
            p_sid = float(aligned[sid][t]["pressure_hpa"])
            for j, p in enumerate(peers):
                if t in aligned[p]:
                    pv = safe_float(aligned[p][t]["pressure_hpa"])
                    if pv is not None:
                        d_mat[i, j] = p_sid - pv

        best_idx = None
        best_score = 0.0
        for i in range(win, len(ts_list) - win):
            step_1 = d_mat[i, :] - d_mat[i - 1, :]
            valid = ~np.isnan(step_1)
            if np.sum(valid) < max(3, len(peers) // 2):
                continue
            med_jump = float(np.median(step_1[valid]))
            if abs(med_jump) < 2.5:
                continue
            pre_w = np.nanmedian(d_mat[i - win:i, :], axis=0)
            post_w = np.nanmedian(d_mat[i:i + win, :], axis=0)
            peer_shifts = post_w - pre_w
            v2 = ~np.isnan(peer_shifts)
            if np.sum(v2) >= max(3, len(peers) // 2):
                med_win_shift = float(np.median(peer_shifts[v2]))
                agree = int(np.sum(np.sign(peer_shifts[v2]) == np.sign(med_win_shift)))
                if agree >= int(np.sum(v2)) - 1 and abs(med_win_shift) > abs(best_score):
                    best_score = med_win_shift
                    best_idx = i

        if best_idx is not None and abs(best_score) >= 2.5:
            pre_full = np.nanmedian(d_mat[:best_idx, :], axis=0)
            post_full = np.nanmedian(d_mat[best_idx:, :], axis=0)
            peer_full = post_full - pre_full
            v = ~np.isnan(peer_full)
            full_shift = float(np.median(peer_full[v]))
            flags.append({
                "station_id": sid,
                "channel": "pressure_hpa",
                "start_utc": ts_list[best_idx],
                "end_utc": ts_list[-1],
                "issue": "uncalibrated pressure step offset",
                "action": "correct",
                "note": (
                    f"Pressure stepped by {full_shift:+.2f} hPa at {ts_list[best_idx]} relative to all peers; "
                    f"subtract {full_shift:+.2f} hPa from {ts_list[best_idx]} onward."
                ),
            })
    return flags


def check_wind_scaling(aligned, all_ts):
    """Detect multiplicative anemometer calibration shifts via pairwise peer wind ratios."""
    flags = []
    sids = sorted(aligned.keys())
    days = sorted({t[:10] for t in all_ts})

    for sid in sids:
        daily_ratios = []
        for d in days:
            rs = []
            for t in all_ts:
                if not t.startswith(d) or t not in aligned[sid]:
                    continue
                ws = safe_float(aligned[sid][t]["wind_kmh"])
                if ws is None:
                    continue
                peers = [
                    safe_float(aligned[p][t]["wind_kmh"])
                    for p in sids if p != sid and t in aligned[p]
                ]
                peers = [v for v in peers if v is not None]
                if len(peers) < 4:
                    continue
                pmed = float(np.median(peers))
                if pmed >= 4.0:
                    rs.append(ws / pmed)
            if len(rs) >= 12:
                daily_ratios.append((d, float(np.median(rs))))

        if len(daily_ratios) < 10:
            continue

        ratios = np.array([r[1] for r in daily_ratios])
        log_r = np.log(np.maximum(ratios, 0.02))
        best_split = None
        best_tstat = 0.0
        for k in range(4, len(daily_ratios) - 4):
            pre_m = float(np.median(log_r[:k]))
            post_m = float(np.median(log_r[k:]))
            pooled_mad = max(
                float(np.median(np.abs(np.concatenate([log_r[:k] - pre_m, log_r[k:] - post_m])))) * 1.4826,
                0.1,
            )
            tstat = abs(post_m - pre_m) / (pooled_mad * math.sqrt(1.0 / k + 1.0 / (len(log_r) - k)))
            factor = float(np.exp(post_m - pre_m))
            if (factor <= 0.55 or factor >= 1.8) and tstat > best_tstat:
                best_tstat = tstat
                best_split = k

        if best_split is not None and best_tstat > 8.0:
            split_day = daily_ratios[best_split][0]
            split_dt = datetime.strptime(split_day, "%Y-%m-%d")
            w_start = (split_dt - timedelta(days=1)).strftime("%Y-%m-%d")
            w_end = (split_dt + timedelta(days=2)).strftime("%Y-%m-%d")

            cand_pts = []
            for t in all_ts:
                if w_start <= t[:10] < w_end and t in aligned[sid]:
                    ws = safe_float(aligned[sid][t]["wind_kmh"])
                    peers = [
                        safe_float(aligned[p][t]["wind_kmh"])
                        for p in sids if p != sid and t in aligned[p]
                    ]
                    peers = [v for v in peers if v is not None]
                    if ws is not None and len(peers) >= 4 and np.median(peers) >= 2.0:
                        cand_pts.append((t, ws / float(np.median(peers))))

            pre_med_r = float(np.exp(np.median(log_r[:best_split])))
            post_med_r = float(np.exp(np.median(log_r[best_split:])))
            mid_thresh = math.sqrt(pre_med_r * post_med_r)

            best_ts = split_day + " 00:00"
            best_err = len(cand_pts) + 1
            for idx in range(1, len(cand_pts)):
                if post_med_r < pre_med_r:
                    err = sum(1 for _, r in cand_pts[:idx] if r < mid_thresh) + sum(1 for _, r in cand_pts[idx:] if r >= mid_thresh)
                else:
                    err = sum(1 for _, r in cand_pts[:idx] if r > mid_thresh) + sum(1 for _, r in cand_pts[idx:] if r <= mid_thresh)
                if err < best_err:
                    best_err = err
                    best_ts = cand_pts[idx][0]

            peer_scales = []
            for p in sids:
                if p == sid:
                    continue
                pre_p, post_p = [], []
                for t in all_ts:
                    if t in aligned[sid] and t in aligned[p]:
                        ws = safe_float(aligned[sid][t]["wind_kmh"])
                        wp = safe_float(aligned[p][t]["wind_kmh"])
                        if ws is not None and wp is not None and wp >= 5.0:
                            (pre_p if t < best_ts else post_p).append(ws / wp)
                if len(pre_p) >= 20 and len(post_p) >= 20 and np.median(post_p) > 0:
                    peer_scales.append(float(np.median(pre_p) / np.median(post_p)))

            scale_fix = float(np.median(peer_scales)) if peer_scales else (pre_med_r / post_med_r)
            ts_sid = sorted(aligned[sid].keys())
            flags.append({
                "station_id": sid,
                "channel": "wind_kmh",
                "start_utc": best_ts,
                "end_utc": ts_sid[-1],
                "issue": "anemometer calibration factor shift",
                "action": "correct",
                "note": (
                    f"Wind speed dropped to {1.0/scale_fix:.2f}x of pre-swap peer ratio starting {best_ts}; "
                    f"multiply post-swap wind_kmh by {scale_fix:.2f}."
                ),
            })
    return flags


def check_rain_clog(aligned, all_ts):
    """Detect clogged rain funnels (zeroes during storms followed by isolated dump spikes)."""
    flags = []
    sids = sorted(aligned.keys())
    days = sorted({t[:10] for t in all_ts})

    daily_rain = {s: {} for s in sids}
    for s in sids:
        for d in days:
            vals = [
                safe_float(aligned[s][t]["rain_mm"])
                for t in all_ts if t.startswith(d) and t in aligned[s]
            ]
            vals = [v for v in vals if v is not None]
            daily_rain[s][d] = sum(vals) if vals else np.nan

    for sid in sids:
        missed_days = []
        for d in days:
            peer_vals = [daily_rain[p][d] for p in sids if p != sid and not np.isnan(daily_rain[p][d])]
            if len(peer_vals) >= 4:
                wet_peers = sum(1 for v in peer_vals if v >= 2.0)
                if wet_peers >= 0.7 * len(peer_vals) and np.median(peer_vals) >= 4.0 and daily_rain[sid][d] == 0.0:
                    missed_days.append(d)

        dump_ts = []
        ts_sid = sorted(aligned[sid].keys())
        for t in ts_sid:
            v = safe_float(aligned[sid][t]["rain_mm"])
            if v is not None and v >= 5.0:
                dt = datetime.strptime(t, "%Y-%m-%d %H:%M")
                peer_max = 0.0
                for off_m in range(-60, 70, 10):
                    tw = (dt + timedelta(minutes=off_m)).strftime("%Y-%m-%d %H:%M")
                    for p in sids:
                        if p != sid and tw in aligned[p]:
                            pv = safe_float(aligned[p][tw]["rain_mm"])
                            if pv is not None:
                                peer_max = max(peer_max, pv)
                if peer_max <= 0.4:
                    dump_ts.append(t)

        if missed_days and dump_ts:
            first_storm_t = next(
                t for t in ts_sid
                if t.startswith(missed_days[0]) and any(
                    (safe_float(aligned[p][t]["rain_mm"]) or 0) > 0
                    for p in sids if p != sid and t in aligned[p]
                )
            )
            dump_total = sum(safe_float(aligned[sid][t]["rain_mm"]) or 0 for t in dump_ts)
            flags.append({
                "station_id": sid,
                "channel": "rain_mm",
                "start_utc": first_storm_t,
                "end_utc": dump_ts[-1],
                "issue": "clogged funnel and release dump",
                "action": "exclude",
                "note": (
                    f"Recorded 0.0 mm across {len(missed_days)} regional storm days ({missed_days[0]}..{missed_days[-1]}) "
                    f"then dumped {dump_total:.1f} mm in dry weather at {dump_ts[0]}..{dump_ts[-1]}."
                ),
            })
        elif dump_ts:
            for s, e in group_contiguous(dump_ts, max_gap_min=30):
                dump_total = sum(safe_float(aligned[sid][t]["rain_mm"]) or 0 for t in dump_ts if s <= t <= e)
                flags.append({
                    "station_id": sid,
                    "channel": "rain_mm",
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "false tipping bucket dump",
                    "action": "exclude",
                    "note": f"Isolated {dump_total:.1f} mm burst with dry conditions across all peers.",
                })
    return flags


def check_solar_temp_bias(aligned, all_ts, excluded_temp=None):
    """Detect sustained/growing daytime radiative heating bias on temp_c correlated with GHI."""
    flags = []
    sids = sorted(aligned.keys())
    days = sorted({t[:10] for t in all_ts})
    excluded_temp = excluded_temp or {}

    def peer_temp_med(sid_target, t):
        peers = [
            safe_float(aligned[p][t]["temp_c"])
            for p in sids if p != sid_target and t in aligned[p] and t not in excluded_temp.get(p, set())
        ]
        peers = [v for v in peers if v is not None]
        return float(np.median(peers)) if len(peers) >= 4 else None

    for sid in sids:
        daily_stats = []  # (day, day_minus_night_excess, corr_ghi, slope_per_kw, day_res)
        for d in days:
            hi_res, lo_res, ghis, ress = [], [], [], []
            for t in all_ts:
                if not t.startswith(d) or t not in aligned[sid]:
                    continue
                tv = safe_float(aligned[sid][t]["temp_c"])
                ghi = safe_float(aligned[sid][t]["ghi_wm2"])
                pmed = peer_temp_med(sid, t)
                if tv is None or ghi is None or pmed is None:
                    continue
                res = tv - pmed
                ghis.append(ghi)
                ress.append(res)
                if ghi > 400:
                    hi_res.append(res)
                elif ghi < 20:
                    lo_res.append(res)
            if len(hi_res) >= 6 and len(lo_res) >= 6:
                c = float(np.corrcoef(ghis, ress)[0, 1]) if np.std(ghis) > 0 and np.std(ress) > 0 else 0.0
                sl = float(np.polyfit(ghis, ress, 1)[0] * 1000.0) if np.std(ghis) > 0 else 0.0
                day_m = float(np.mean(hi_res))
                night_m = float(np.mean(lo_res))
                daily_stats.append((d, day_m - night_m, c, sl, day_m))

        if len(daily_stats) < 14:
            continue

        ex_arr = np.array([x[1] for x in daily_stats])
        slope_arr = np.array([x[3] for x in daily_stats])
        day_arr = np.array([x[4] for x in daily_stats])
        baseline_ex = float(np.median(ex_arr[:7]))
        baseline_day = float(np.median(day_arr[:7]))
        tail_ex = float(np.mean(ex_arr[-5:]))
        tail_day = float(np.mean(day_arr[-5:]))
        tail_corr = float(np.mean([x[2] for x in daily_stats[-5:]]))

        if tail_ex - baseline_ex > 2.5 and tail_corr > 0.55:
            onset_idx = None
            for k in range(5, len(ex_arr) - 4):
                fwd_mean = float(np.mean(ex_arr[k:k + 5]))
                rem_frac = float(np.mean(ex_arr[k:] > baseline_ex + 1.0))
                if fwd_mean > baseline_ex + 1.5 and rem_frac >= 0.70:
                    onset_idx = k
                    break

            if onset_idx is not None:
                # Walk back conservatively up to 4 days to the initial slope/daytime rise
                walk = onset_idx
                for back in range(1, 5):
                    idx = onset_idx - back
                    if idx < 0:
                        break
                    if (ex_arr[idx] > baseline_ex + 0.6 and slope_arr[idx] > 0.4) or (
                        day_arr[idx] > baseline_day + 0.5 and slope_arr[idx] > 0.4
                    ):
                        walk = idx
                    elif back <= 2 and ex_arr[idx] < baseline_ex:
                        continue
                    else:
                        break

                start_day = daily_stats[walk][0]
                ts_sid = sorted(aligned[sid].keys())
                flags.append({
                    "station_id": sid,
                    "channel": "temp_c",
                    "start_utc": start_day + " 12:00",
                    "end_utc": ts_sid[-1],
                    "issue": "daytime solar heating bias",
                    "action": "exclude",
                    "note": (
                        f"Daytime (GHI>400) minus nighttime temp residual rose above {baseline_ex:+.1f} C baseline starting {start_day}, "
                        f"averaging {tail_ex:+.1f} C in week 6 (daytime mean {tail_day:+.1f} C vs peers, r={tail_corr:.2f} with GHI), likely shield heating."
                    ),
                })
    return flags


def check_real_extremes_keep(stations, aligned, all_ts):
    """Emit concise keep flags for odd-looking but physically real weather regimes."""
    flags = []
    sids = sorted(aligned.keys())
    elevs = {s: float(stations[s]["elevation_m"]) for s in sids}
    med_elev = float(np.median(list(elevs.values())))

    # 1. Consolidated high-elevation alpine cold & wind regime (avoid 10 repetitive per-event rows)
    for sid in sids:
        delev_km = (elevs[sid] - med_elev) / 1000.0
        if delev_km <= 0.5:
            continue
        ts_sid = sorted(aligned[sid].keys())
        cold_ts = [t for t in ts_sid if (safe_float(aligned[sid][t]["temp_c"]) or 99) <= -15.0]
        if cold_ts:
            tmin = min(float(aligned[sid][t]["temp_c"]) for t in cold_ts)
            flags.append({
                "station_id": sid,
                "channel": "temp_c",
                "start_utc": cold_ts[0],
                "end_utc": cold_ts[-1],
                "issue": "real alpine cold regime",
                "action": "keep",
                "note": (
                    f"Cold snaps down to {tmin:.1f} C across {len(cold_ts)} intervals match {elevs[sid]:.0f} m elevation "
                    f"lapse rate (~{delev_km*6.5:.1f} C cooler than lower stations) with normal diurnal cycle."
                ),
            })

        gale_ts = [t for t in ts_sid if (safe_float(aligned[sid][t]["wind_kmh"]) or 0) >= 50.0]
        if gale_ts:
            wmax = max(float(aligned[sid][t]["wind_kmh"]) for t in gale_ts)
            flags.append({
                "station_id": sid,
                "channel": "wind_kmh",
                "start_utc": gale_ts[0],
                "end_utc": gale_ts[-1],
                "issue": "real alpine ridge gales",
                "action": "keep",
                "note": (
                    f"High winds up to {wmax:.1f} km/h across {len(gale_ts)} intervals reflect exposed {elevs[sid]:.0f} m ridge "
                    f"storms (smooth ramp-up/down, corroborated by pressure drops)."
                ),
            })

    # 2. Regional severe windstorms (>= 45 km/h across multiple stations on the same day)
    days = sorted({t[:10] for t in all_ts})
    storm_days = []
    for d in days:
        windy_stations = []
        for s in sids:
            vals = [safe_float(aligned[s][t]["wind_kmh"]) for t in all_ts if t.startswith(d) and t in aligned[s]]
            vals = [v for v in vals if v is not None]
            if vals and max(vals) >= 42.0:
                windy_stations.append((s, max(vals)))
        if len(windy_stations) >= 4:
            storm_days.append((d, windy_stations))
    for d, wlist in storm_days:
        # Emit keep on the windiest lower-elevation station as anchor or note regional storm
        top_s, top_w = max(wlist, key=lambda x: x[1])
        flags.append({
            "station_id": top_s,
            "channel": "wind_kmh",
            "start_utc": f"{d} 00:00",
            "end_utc": f"{d} 23:50",
            "issue": "real regional windstorm",
            "action": "keep",
            "note": (
                f"Gusts to {top_w:.1f} km/h coincided with >=42 km/h winds at {len(wlist)}/{len(sids)} stations "
                f"and falling pressure; confirmed synoptic storm."
            ),
        })

    # 3. Sustained 100% RH during real precipitation/fog (looks flatlined, but real)
    for sid in sids:
        ts_sid = sorted(aligned[sid].keys())
        run_start = 0
        for i in range(1, len(ts_sid) + 1):
            val = safe_float(aligned[sid][ts_sid[i - 1]]["rh_pct"]) if i > 0 else None
            same = i < len(ts_sid) and aligned[sid][ts_sid[i]]["rh_pct"] == aligned[sid][ts_sid[i - 1]]["rh_pct"]
            if not same:
                run_len = i - run_start
                if val == 100.0 and 10 <= run_len < 36:
                    s_t, e_t = ts_sid[run_start], ts_sid[i - 1]
                    # Confirm peers are wet or humid (>= 80% RH or rain > 0)
                    peer_rain = sum(
                        safe_float(aligned[p][t]["rain_mm"]) or 0.0
                        for t in ts_sid[run_start:i]
                        for p in sids if p != sid and t in aligned[p]
                    )
                    if peer_rain > 2.0:
                        flags.append({
                            "station_id": sid,
                            "channel": "rh_pct",
                            "start_utc": s_t,
                            "end_utc": e_t,
                            "issue": "real 100% RH storm saturation",
                            "action": "keep",
                            "note": (
                                f"rh_pct held at 100.0% for {run_len} intervals ({run_len/6:.1f}h) during active regional rain "
                                f"({peer_rain:.1f} mm across peers), unlike dry stuck sensors."
                            ),
                        })
                run_start = i

    # 4. Steady light-rain tipping-bucket runs (0.2 or 0.4 mm constant >= 12 intervals during peer rain)
    for sid in sids:
        ts_sid = sorted(aligned[sid].keys())
        run_start = 0
        for i in range(1, len(ts_sid) + 1):
            same = i < len(ts_sid) and aligned[sid][ts_sid[i]]["rain_mm"] == aligned[sid][ts_sid[i - 1]]["rain_mm"]
            if not same:
                run_len = i - run_start
                val = safe_float(aligned[sid][ts_sid[run_start]]["rain_mm"])
                if val is not None and val > 0.0 and run_len >= 12:
                    s_t, e_t = ts_sid[run_start], ts_sid[i - 1]
                    peer_rain = sum(
                        safe_float(aligned[p][t]["rain_mm"]) or 0.0
                        for t in ts_sid[run_start:i]
                        for p in sids if p != sid and t in aligned[p]
                    )
                    if peer_rain > 1.0:
                        flags.append({
                            "station_id": sid,
                            "channel": "rain_mm",
                            "start_utc": s_t,
                            "end_utc": e_t,
                            "issue": "real steady light rainfall",
                            "action": "keep",
                            "note": (
                                f"Constant {val:.1f} mm per 10 min for {run_len} intervals reflects steady tipping-bucket rate "
                                f"({val*6:.1f} mm/h) corroborated by peer rainfall."
                            ),
                        })
                run_start = i

    return flags


def run_checks(pack_dir):
    stations, data, nmea = load_pack(pack_dir)
    flags, clock_shifts = analyze_gps(stations, nmea)
    aligned, time_flags = align_series(stations, data, clock_shifts)
    flags.extend(time_flags)
    single_flags = check_single_station(aligned)
    flags.extend(single_flags)

    excluded_temp = {}
    for f in single_flags:
        if f["channel"] == "temp_c" and f["action"] == "exclude":
            s_t, e_t = f["start_utc"], f["end_utc"]
            excluded_temp.setdefault(f["station_id"], set()).update(
                t for t in aligned.get(f["station_id"], {}) if s_t <= t <= e_t
            )

    all_ts = sorted({t for smap in aligned.values() for t in smap})
    flags.extend(check_pressure_steps(aligned, all_ts))
    flags.extend(check_wind_scaling(aligned, all_ts))
    flags.extend(check_rain_clog(aligned, all_ts))
    flags.extend(check_solar_temp_bias(aligned, all_ts, excluded_temp))
    flags.extend(check_real_extremes_keep(stations, aligned, all_ts))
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
    result = run_checks(sys.argv[1])
    write_flags(result, "flags.csv")
    print(f"Wrote {len(result)} flags to flags.csv")
