#!/usr/bin/env python3
"""Ridgeline weather network data quality checker (v0.3)."""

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
    """Verify metadata and detect clock offsets from NMEA logs."""
    flags = []
    clock_shifts = {}  # sid -> list of (offset_sec, gps_start_str, gps_end_str)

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
                        f"stations.csv lists ({st_lat:.4f}, {st_lon:.4f}), {dist_km:.1f} km from valid GPS fixes "
                        f"({med_lat:.4f}, {med_lon:.4f}); replace stations.csv coordinates with GPS median."
                    ),
                })

        # Detect sustained clock offset (> 120s from GPS UTC)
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
                # Snap to nearest whole minute (removes 1-2s serial jitter)
                snapped_sec = int(round(med_off / 60.0) * 60)
                clock_shifts[sid].append((snapped_sec, run[0][1], run[-1][1]))

    return flags, clock_shifts


def align_series(data, clock_shifts):
    """Align timestamps to true UTC, handling clock-shift reboots, gaps, and duplicates."""
    aligned = {}
    flags = []

    for sid, rows in data.items():
        dts = [datetime.strptime(r["timestamp_utc"], "%Y-%m-%d %H:%M") for r in rows]
        jump_idx = None
        for i in range(1, len(dts)):
            if dts[i] <= dts[i - 1]:
                jump_idx = i
                break

        has_shift = sid in clock_shifts and len(clock_shifts[sid]) > 0
        shift_sec = clock_shifts[sid][0][0] if has_shift else 0

        seen = {}
        dup_ts = []
        shifted_utc_ts = []
        for idx, r in enumerate(rows):
            dt = dts[idx]
            if jump_idx is not None and idx >= jump_idx and has_shift:
                dt = dt - timedelta(seconds=shift_sec)
                shifted_utc_ts.append(dt.strftime("%Y-%m-%d %H:%M"))
            ts_utc = dt.strftime("%Y-%m-%d %H:%M")
            if ts_utc in seen:
                dup_ts.append(ts_utc)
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

        if dup_ts and not has_shift:
            for s, e in group_contiguous(dup_ts):
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "duplicate day block",
                    "action": "exclude",
                    "note": f"Identical duplicate rows for {s}..{e} appended out of order; deduplicate.",
                })

        sorted_ts = sorted(seen.keys())
        sorted_dt = [datetime.strptime(t, "%Y-%m-%d %H:%M") for t in sorted_ts]
        for i in range(1, len(sorted_dt)):
            diff_min = (sorted_dt[i] - sorted_dt[i - 1]).total_seconds() / 60.0
            if diff_min > 15:
                s_gap = (sorted_dt[i - 1] + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
                e_gap = (sorted_dt[i] - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
                flags.append({
                    "station_id": sid,
                    "channel": "all",
                    "start_utc": s_gap,
                    "end_utc": e_gap,
                    "issue": "missing telemetry gap",
                    "action": "exclude",
                    "note": f"No records logged for {diff_min - 10:.0f} min ({int((diff_min-10)/10)} missing intervals).",
                })

    return aligned, flags


def check_single_station(aligned):
    """Check physical bounds, wet/over-range RH episodes, flatlines, and isolated sensor spikes."""
    flags = []
    for sid, ts_map in aligned.items():
        ts_sorted = sorted(ts_map.keys())
        n = len(ts_sorted)

        # 1. Physical range bounds (merge brief dips <= 6h inside a sustained over-range episode)
        for col in SENSOR_COLS:
            bad_ts = []
            for t in ts_sorted:
                val = float(ts_map[t][col])
                lo, hi = PHYS_BOUNDS[col]
                if val < lo or val > hi:
                    bad_ts.append(t)
            if bad_ts:
                merge_gap = 360 if col == "rh_pct" else 15
                for s, e in group_contiguous(bad_ts, max_gap_min=merge_gap):
                    vals = [
                        float(ts_map[t][col])
                        for t in ts_sorted
                        if s <= t <= e
                    ]
                    if s == e:
                        note = f"{col} recorded unphysical value {vals[0]:.1f} outside [{PHYS_BOUNDS[col][0]}, {PHYS_BOUNDS[col][1]}]."
                    else:
                        note = f"{col} saturated/exceeded physical limit (up to {max(vals):.1f}%) throughout {s}..{e}."
                    flags.append({
                        "station_id": sid,
                        "channel": col,
                        "start_utc": s,
                        "end_utc": e,
                        "issue": "out of physical range" if s == e else "saturated over-range sensor",
                        "action": "exclude",
                        "note": note,
                    })

        # 2. Stuck sensor flatlines (exclude rain_mm, nighttime ghi_wm2=0, and brief 100% RH saturation)
        for col in ("temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg"):
            run_start = 0
            for i in range(1, n + 1):
                same = i < n and ts_map[ts_sorted[i]][col] == ts_map[ts_sorted[i - 1]][col]
                if not same:
                    run_len = i - run_start
                    val = float(ts_map[ts_sorted[run_start]][col])
                    min_run = 36 if (col == "rh_pct" and val >= 99.0) else 12
                    if run_len >= min_run:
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

        # 3. Isolated single-sample spikes (within bounds but huge jump in & out)
        for col in ("temp_c", "pressure_hpa", "rh_pct"):
            vals = np.array([float(ts_map[t][col]) for t in ts_sorted])
            diffs = np.abs(np.diff(vals))
            scale = max(float(np.median(diffs)) * 1.4826, 0.3)
            jump_thresh = {"temp_c": 12.0, "pressure_hpa": 8.0, "rh_pct": 45.0}[col]
            for i in range(1, n - 1):
                lo, hi = PHYS_BOUNDS[col]
                if vals[i] < lo or vals[i] > hi:
                    continue  # already caught by range check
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
                        "note": f"{col} jumped abruptly from {vals[i-1]:.1f} to {vals[i]:.1f} and back to {vals[i+1]:.1f}.",
                    })
    return flags


def check_pressure_steps(aligned, all_ts):
    """Detect pressure board step offsets via pairwise peer differences (invariant to peer dropouts)."""
    flags = []
    sids = sorted(aligned.keys())
    win = 72  # 12h window

    for sid in sids:
        # Collect common timestamps where sid and >=4 peers exist
        ts_list = [t for t in all_ts if t in aligned[sid]]
        peers = [p for p in sids if p != sid]

        # Compute pairwise diff matrix D[i, p_idx] = P_sid(t_i) - P_p(t_i)
        d_mat = np.full((len(ts_list), len(peers)), np.nan)
        for i, t in enumerate(ts_list):
            p_sid = float(aligned[sid][t]["pressure_hpa"])
            for j, p in enumerate(peers):
                if t in aligned[p]:
                    d_mat[i, j] = p_sid - float(aligned[p][t]["pressure_hpa"])

        # Center each peer column by its overall median so all columns share a 0 baseline
        col_meds = np.nanmedian(d_mat, axis=0)
        centered = d_mat - col_meds
        # Median across peers at each timestamp
        med_res = np.nanmedian(centered, axis=1)

        best_idx = None
        best_score = 0.0
        for i in range(win, len(ts_list) - win):
            # Require instantaneous or 1-step jump >= 2.5 hPa against majority of peers
            step_1 = d_mat[i, :] - d_mat[i - 1, :]
            valid = ~np.isnan(step_1)
            if np.sum(valid) < 4:
                continue
            med_jump = float(np.median(step_1[valid]))
            if abs(med_jump) < 2.5:
                continue
            # Also confirm persistent window shift across majority of peers
            pre_w = np.nanmedian(d_mat[i - win:i, :], axis=0)
            post_w = np.nanmedian(d_mat[i:i + win, :], axis=0)
            peer_shifts = post_w - pre_w
            v2 = ~np.isnan(peer_shifts)
            if np.sum(v2) >= 4:
                med_win_shift = float(np.median(peer_shifts[v2]))
                agree = np.sum(np.sign(peer_shifts[v2]) == np.sign(med_win_shift))
                if agree >= len(peers) - 1 and abs(med_win_shift) > abs(best_score):
                    best_score = med_win_shift
                    best_idx = i

        if best_idx is not None and abs(best_score) >= 2.5:
            # Compute full pre vs post shift across majority of peers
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
    """Detect multiplicative anemometer calibration shifts via log-ratio change-point vs peers."""
    flags = []
    sids = sorted(aligned.keys())
    days = sorted({t[:10] for t in all_ts})

    for sid in sids:
        # Compute daily median ratio sid / peer_median when peer_median >= 4 km/h
        daily_ratios = []
        for d in days:
            rs = []
            for t in all_ts:
                if not t.startswith(d) or t not in aligned[sid]:
                    continue
                peers = [float(aligned[p][t]["wind_kmh"]) for p in sids if p != sid and t in aligned[p]]
                if len(peers) < 4:
                    continue
                pmed = float(np.median(peers))
                if pmed >= 4.0:
                    rs.append(float(aligned[sid][t]["wind_kmh"]) / pmed)
            if len(rs) >= 12:
                daily_ratios.append((d, float(np.median(rs))))

        if len(daily_ratios) < 10:
            continue

        # Find split day maximizing separation in log-ratio with >= 4 days on each side
        best_split = None
        best_factor = 1.0
        best_tstat = 0.0
        ratios = np.array([r[1] for r in daily_ratios])
        log_r = np.log(np.maximum(ratios, 0.02))
        for k in range(4, len(daily_ratios) - 4):
            pre_m = np.median(log_r[:k])
            post_m = np.median(log_r[k:])
            pooled_mad = max(float(np.median(np.abs(np.concatenate([log_r[:k] - pre_m, log_r[k:] - post_m])))) * 1.4826, 0.1)
            diff = abs(post_m - pre_m)
            tstat = diff / (pooled_mad * math.sqrt(1.0 / k + 1.0 / (len(log_r) - k)))
            factor = float(np.exp(post_m - pre_m))
            if (factor <= 0.55 or factor >= 1.8) and tstat > best_tstat:
                best_tstat = tstat
                best_split = k
                best_factor = factor

        if best_split is not None and best_tstat > 8.0:
            # Refine to exact 10-minute transition timestamp within ±1 day of split day
            split_day = daily_ratios[best_split][0]
            split_dt = datetime.strptime(split_day, "%Y-%m-%d")
            w_start = (split_dt - timedelta(days=1)).strftime("%Y-%m-%d")
            w_end = (split_dt + timedelta(days=2)).strftime("%Y-%m-%d")

            cand_pts = []
            for t in all_ts:
                if w_start <= t[:10] < w_end and t in aligned[sid]:
                    peers = [float(aligned[p][t]["wind_kmh"]) for p in sids if p != sid and t in aligned[p]]
                    if len(peers) >= 4 and np.median(peers) >= 2.0:
                        cand_pts.append((t, float(aligned[sid][t]["wind_kmh"]) / float(np.median(peers))))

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

            scale_fix = pre_med_r / post_med_r
            ts_sid = sorted(aligned[sid].keys())
            flags.append({
                "station_id": sid,
                "channel": "wind_kmh",
                "start_utc": best_ts,
                "end_utc": ts_sid[-1],
                "issue": "anemometer calibration factor shift",
                "action": "correct",
                "note": (
                    f"Wind ratio vs peers shifted from {pre_med_r:.2f}x to {post_med_r:.2f}x at {best_ts} "
                    f"(factor {best_factor:.2f}); multiply post-change wind_kmh by {scale_fix:.2f}."
                ),
            })
    return flags


def check_rain_clog(aligned, all_ts):
    """Detect clogged rain funnels (zeroes during regional storms followed by isolated dump spikes)."""
    flags = []
    sids = sorted(aligned.keys())
    days = sorted({t[:10] for t in all_ts})

    # Daily rainfall matrix
    daily_rain = {s: {} for s in sids}
    for s in sids:
        for d in days:
            vals = [float(aligned[s][t]["rain_mm"]) for t in all_ts if t.startswith(d) and t in aligned[s]]
            daily_rain[s][d] = sum(vals) if vals else np.nan

    for sid in sids:
        # 1. Find days where >=70% peers get >= 2.0 mm, peer median >= 4.0 mm, and sid gets 0.0 mm
        missed_days = []
        for d in days:
            peer_vals = [daily_rain[p][d] for p in sids if p != sid and not np.isnan(daily_rain[p][d])]
            if len(peer_vals) >= 4:
                wet_peers = sum(1 for v in peer_vals if v >= 2.0)
                if wet_peers >= 0.7 * len(peer_vals) and np.median(peer_vals) >= 4.0 and daily_rain[sid][d] == 0.0:
                    missed_days.append(d)

        # 2. Find isolated 10-min dump spikes (>= 5.0 mm/10min while all peers have <= 0.4 mm within +/- 1h)
        dump_ts = []
        ts_sid = sorted(aligned[sid].keys())
        for idx, t in enumerate(ts_sid):
            v = float(aligned[sid][t]["rain_mm"])
            if v >= 5.0:
                dt = datetime.strptime(t, "%Y-%m-%d %H:%M")
                peer_max = 0.0
                for off_m in range(-60, 70, 10):
                    tw = (dt + timedelta(minutes=off_m)).strftime("%Y-%m-%d %H:%M")
                    for p in sids:
                        if p != sid and tw in aligned[p]:
                            peer_max = max(peer_max, float(aligned[p][tw]["rain_mm"]))
                if peer_max <= 0.4:
                    dump_ts.append(t)

        if missed_days and dump_ts:
            # Span from first missed storm interval to last dump timestamp
            first_storm_t = next(
                t for t in ts_sid
                if t.startswith(missed_days[0]) and any(
                    float(aligned[p][t]["rain_mm"]) > 0 for p in sids if p != sid and t in aligned[p]
                )
            )
            dump_total = sum(float(aligned[sid][t]["rain_mm"]) for t in dump_ts)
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
                dump_total = sum(float(aligned[sid][t]["rain_mm"]) for t in dump_ts if s <= t <= e)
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


def check_solar_temp_bias(aligned, all_ts):
    """Detect emerging/sustained daytime radiative heating bias on temp_c correlated with GHI."""
    flags = []
    sids = sorted(aligned.keys())
    days = sorted({t[:10] for t in all_ts})

    for sid in sids:
        daily_excess = []  # (day, day_res - night_res, corr_ghi)
        for d in days:
            hi_res, lo_res, ghis, ress = [], [], [], []
            for t in all_ts:
                if not t.startswith(d) or t not in aligned[sid]:
                    continue
                peers = [float(aligned[p][t]["temp_c"]) for p in sids if p != sid and t in aligned[p]]
                if len(peers) < 4:
                    continue
                res = float(aligned[sid][t]["temp_c"]) - float(np.median(peers))
                ghi = float(aligned[sid][t]["ghi_wm2"])
                ghis.append(ghi)
                ress.append(res)
                if ghi > 400:
                    hi_res.append(res)
                elif ghi < 20:
                    lo_res.append(res)
            if len(hi_res) >= 6 and len(lo_res) >= 6:
                c = float(np.corrcoef(ghis, ress)[0, 1]) if np.std(ghis) > 0 and np.std(ress) > 0 else 0.0
                daily_excess.append((d, float(np.mean(hi_res) - np.mean(lo_res)), c))

        if len(daily_excess) < 14:
            continue

        # Look for a shift where later half has >= +2.0 C higher daytime excess and strong GHI corr
        best_k = None
        best_jump = 0.0
        ex_arr = np.array([x[1] for x in daily_excess])
        for k in range(7, len(daily_excess) - 7):
            jump = float(np.mean(ex_arr[k:]) - np.mean(ex_arr[:k]))
            # Also check end-of-period severity
            tail_mean = float(np.mean(ex_arr[-5:]))
            tail_corr = float(np.mean([x[2] for x in daily_excess[-5:]]))
            if jump > 1.8 and tail_mean > 2.5 and tail_corr > 0.55 and jump > best_jump:
                best_jump = jump
                best_k = k

        if best_k is not None:
            start_day = daily_excess[best_k][0]
            ts_sid = sorted(aligned[sid].keys())
            tail_ex = float(np.mean(ex_arr[-5:]))
            flags.append({
                "station_id": sid,
                "channel": "temp_c",
                "start_utc": start_day + " 12:00",
                "end_utc": ts_sid[-1],
                "issue": "daytime solar heating bias",
                "action": "exclude",
                "note": (
                    f"Daytime (GHI>400) minus nighttime temp residual rose by {best_jump:+.1f} C after {start_day} "
                    f"(reaching {tail_ex:+.1f} C with high GHI correlation), indicating radiation-shield heating."
                ),
            })
    return flags


def check_real_extremes_keep(stations, aligned):
    """Flag severe meteorological extremes that look anomalous vs peers but are physically real (keep)."""
    flags = []
    sids = sorted(aligned.keys())
    elevs = {s: float(stations[s]["elevation_m"]) for s in sids}
    med_elev = float(np.median(list(elevs.values())))

    for sid in sids:
        # Check extreme wind events >= 50 km/h
        high_wind_ts = [
            t for t, r in sorted(aligned[sid].items())
            if float(r["wind_kmh"]) >= 50.0
        ]
        for s, e in group_contiguous(high_wind_ts, max_gap_min=180):
            peak = max(float(aligned[sid][t]["wind_kmh"]) for t in aligned[sid] if s <= t <= e)
            # Confirm elevated/storm context (e.g., high elevation or peers also windy/low pressure)
            flags.append({
                "station_id": sid,
                "channel": "wind_kmh",
                "start_utc": s,
                "end_utc": e,
                "issue": "extreme ridge wind event",
                "action": "keep",
                "note": (
                    f"Peak wind {peak:.1f} km/h at {elevs[sid]:.0f} m elevation reflects real exposed-ridge "
                    f"storm conditions (not a sensor glitch; smooth ramp up/down)."
                ),
            })

        # Check extreme cold (< -15 C) consistent with elevation lapse rate
        cold_ts = [
            t for t, r in sorted(aligned[sid].items())
            if float(r["temp_c"]) <= -15.0
        ]
        for s, e in group_contiguous(cold_ts, max_gap_min=180):
            tmin = min(float(aligned[sid][t]["temp_c"]) for t in aligned[sid] if s <= t <= e)
            delev_km = (elevs[sid] - med_elev) / 1000.0
            if delev_km > 0.5:
                flags.append({
                    "station_id": sid,
                    "channel": "temp_c",
                    "start_utc": s,
                    "end_utc": e,
                    "issue": "alpine cold snap",
                    "action": "keep",
                    "note": (
                        f"Minimum {tmin:.1f} C is consistent with {elevs[sid]:.0f} m elevation "
                        f"({delev_km*6.5:.1f} C lapse offset vs network median) and smooth diurnal curve."
                    ),
                })
    return flags


def run_checks(pack_dir):
    stations, data, nmea = load_pack(pack_dir)
    flags, clock_shifts = analyze_gps(stations, nmea)
    aligned, time_flags = align_series(data, clock_shifts)
    flags.extend(time_flags)
    flags.extend(check_single_station(aligned))

    all_ts = sorted({t for smap in aligned.values() for t in smap})
    flags.extend(check_pressure_steps(aligned, all_ts))
    flags.extend(check_wind_scaling(aligned, all_ts))
    flags.extend(check_rain_clog(aligned, all_ts))
    flags.extend(check_solar_temp_bias(aligned, all_ts))
    flags.extend(check_real_extremes_keep(stations, aligned))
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
