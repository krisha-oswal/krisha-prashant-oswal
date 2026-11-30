Krisha Oswal
krisha.oswal06@gmail.com
Video: https://drive.google.com/file/d/1ndhiSeZDEEKwE7Vor4iPW2GZyRYMcwa8/view?usp=drive_link
Run: python3 check_network.py <pack_folder>

# Ridgeline Weather Network Quality Checker

Automated data-quality checker for multi-station 10-minute weather packs (`stations.csv`, `data/*.csv`, `gps/*.nmea`).

## How to Run

Requires Python 3.9+ and `numpy`. From any working directory:

```bash
python3 check_network.py /path/to/data_pack
```

This writes `flags.csv` into the current working directory.

## What Each Check Does

1. **NMEA GPS & Metadata Verification (`analyze_gps`)**: Validates NMEA 0183 XOR checksums (`$GPRMC`, `$GPGGA`), flags coordinate/elevation mismatches between `stations.csv` and valid GPS fixes (`S05`), and detects sustained logger clock offsets (`S06` `-6.0h` MDT shift, snapped to nearest minute).
2. **UTC Alignment & Sequence Integrity (`align_series`)**: Re-aligns post-reboot clock-shifted series in memory before cross-station checks, detects missing telemetry gaps (`S08`), and classifies out-of-order exact duplicate blocks (`S08` `2025-04-05`).
3. **Single-Station Physical & Hardware Checks (`check_single_station`)**: Flags out-of-range faults and sustained saturation (`S05` RH `100–105%`, `S03` `-40/+85 °C` fault codes), frozen sensors (`S03` `6.5 °C` for 80.2h) while avoiding false positives on steady light rain (`0.2 mm`) or brief `100%` fog.
4. **Pairwise Pressure Step Detection (`check_pressure_steps`)**: Compares pairwise station-minus-peer pressure differences to detect uncalibrated step jumps (`S02` `+6.60 hPa` after barometer board swap) without being fooled by elevation differences or peer dropouts.
5. **Multiplicative Wind Calibration Shift (`check_wind_scaling`)**: Uses daily log-ratio change-points and pairwise peer wind ratios (`>= 5 km/h`) to detect anemometer k-factor swaps (`S07` `0.25x` scaling -> `3.95x` recovery multiplier).
6. **Clogged Rain Funnel & Dump Detection (`check_rain_clog`)**: Flags regional storm days with `0.0 mm` at one station followed by dry-weather tipping dumps (`S04` `33.4 mm` release).
7. **Solar-Coupled Daytime Temperature Bias (`check_solar_temp_bias`)**: Tracks daytime (`GHI > 400`) minus nighttime (`GHI < 20`) temperature residuals to catch radiation-shield heating (`S04` post-March 15).
8. **Real Extreme & Storm Verification (`check_real_extremes_keep`)**: Marks genuine high-elevation cold/gale regimes (`S01`), regional windstorms (`Mar 4`, `Mar 19`), sustained `100% RH` storm saturation, and steady `0.2 mm` light rain as `keep`.

## What I Did Not Get To

- Checking subtle `wind_dir_deg` compass alignment offsets (`±15–30°`) beyond visual/statistical screening (complicated by foothills terrain channeling).
- Building an automated correction-export script that outputs cleaned `data_clean/*.csv` files alongside `flags.csv`.
- Modeling wind-speed dependence in `S04` daytime shield heating to attempt partial nighttime/windy-day recovery.
