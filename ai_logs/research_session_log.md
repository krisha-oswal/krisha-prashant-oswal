# AI Research & Engineering Session Log (Raw Trail & Dead Ends)

This log records the iterative AI-assisted investigation of the Ridgeline Schools Weather Network pack, including dead ends and bugs discovered along the way.

---

## Prompt 1 — Initial Schema & Exploratory Profiling
**Goal:** Inspect `stations.csv`, `maintenance_log.md`, `data/S01..S08.csv`, and `gps/S01..S08.nmea` without guessing faults in advance.

**Initial findings:**
- `S03 temp_c`: `-40.0` / `85.0` extremes and `481` consecutive `6.5` readings.
- `S05 rh_pct`: `100–105%` (`max_const_run = 21` at `104.0`).
- `S04 rain_mm`: `max = 11.2 mm` in a 10-min bin.
- `S05 metadata`: `stations.csv` lat `39.5700` vs GPS median `39.7540` (~20.5 km off).
- `S06 gps`: clock offset jumps from `+1s` to `-21599s` (`-6h`) on 2025-03-24.
- `S08 csv`: `5978` rows, `144` duplicate timestamps (`2025-04-05`), `2150 min` gap (`2025-03-16 13:50`..`2025-03-18 01:40`).
- `S02 gps`: `30` NMEA lines fail XOR checksum (`calc ^ got == 0x5A` bit pattern, ~2.5% serial noise; 97.4% valid).

---

## Iteration `v0.1` — Naive Baseline Checker (Dead End #1)
**Hypothesis:** Start simple: physical bounds + flatlines (`>= 12` steps) + raw cross-station MAD outlier filter (`|x - median| > 5 * MAD`).

**Result:** **401 flags** — massive false-positive disaster!
- Flagged `S01 pressure_hpa` for the *entire* 6 weeks (`709 hPa` vs `~840 hPa`) because `S01` sits at 2,913 m while other stations sit at 1,437–1,891 m.
- Flagged `S01 temp_c` and `S01 wind_kmh` as outliers during real alpine cold snaps and mountain ridge gales.
- Missed `S02 pressure_hpa` `+6.6 hPa` step (masked by elevation differences), `S07 wind_kmh` `0.25x` calibration drop, `S04 temp_c` daytime solar heating, `S04 rain_mm` clogged funnel, and `S05` coordinate error.

---

## Iteration `v0.2` — NMEA GPS, Clock Alignment & Peer-Median Pressure (Dead End #2 & #3)
**Hypothesis:** Parse NMEA checksums + `$GPRMC`/`$GPGGA` to fix metadata & align clock shifts before cross-station checks; detect pressure steps via `P_station - median(peers)`; add daily residual check for `wind_kmh`.

**What broke in `v0.2`:**
1. **1-second GPS rounding bug:** Snapped `S06` offset to `round(-21599.0) = -21599s` instead of nearest minute (`-21600s`). Shifted all post-reboot `S06` timestamps to `:09/:19/:29` instead of `:10/:20/:30`, breaking exact timestamp joins across the whole network!
2. **Peer-median shift bug:** Subtracting `np.median(raw_peers)` failed when `S08` dropped out (16 March) and when `S02` stepped `+6.5 hPa` (21 March): because `S02` is middle-ranked in elevation/pressure, jumping `S02` shifted the peer median, causing **all 6 healthy stations (S03–S08)** to trigger fake pressure step flags!
3. **Additive wind residual failure:** Flagged normal windy storm days (`2025-03-04`) across 6 stations while failing to isolate `S07`'s multiplicative `0.25x` swap.
4. **Fragmented RH & light-rain false flatlines:** `S05` RH fluctuated between `100.0` (in bounds) and `101–105` (out of bounds), fragmenting into 30 tiny rows; `rain_mm == 0.2` during steady light rain (`S06`, `S08`) and `rh_pct == 100.0` for 2.5h during real March 30 rain (`S05`, `S06`) triggered false flatline flags.

---

## Iteration `v0.3` — Pairwise Baselines, Log-Ratio Wind & Solar Bias
**Fixes applied:**
- Nearest-minute rounding (`round(med_off / 60) * 60 = -21600s`) for clock shifts.
- **Pairwise peer differences** `P_sid(t) - P_p(t)` for pressure steps -> eliminated all 6 false positives and nailed `S02` `+6.60 hPa` at `2025-03-21 17:20`.
- **Multiplicative log-ratio wind change-point** (`>= 4 km/h`) -> nailed `S07` at `2025-03-26 15:40` (`0.25x`), zero false positives on `S01`.
- **Rain clog + dry-weather dump detector** -> nailed `S04` (`2025-03-29 01:20`..`2025-04-02 16:30`, `33.4 mm` dump).
- **Daytime (`GHI>400`) vs nighttime (`GHI<20`) temperature residual** -> caught `S04` solar heating bias (initially picked `2025-04-04` onset because `argmax(mean_after - mean_before)` shifts late on a growing ramp!).

---

## Iteration `v1.0` — Onset Refinement & Unseen Synthetic Pack Stress Test
**Refinements:**
- Replaced `argmax` split with baseline-exceedance forward-mean onset for `S04 temp_c` (`2025-03-18 12:00`, right after the 15 March fence/post repaint and two cloudy days).
- Used pairwise `(pre_ratio / post_ratio)` across peers for `S07 wind_kmh` (`3.95x`, ~`4.0x`).
- Built an unseen synthetic 6-station test pack (`A01..A06`, May–June 2025) and ran `check_network.py` from an external working directory: caught all 5 injected faults, AND revealed one last edge case where smooth noise-free synthetic pressure sine crests stayed rounded to `0.1 hPa` for >2 hours -> raised `pressure_hpa` flatline minimum run to 36 intervals (6h).
