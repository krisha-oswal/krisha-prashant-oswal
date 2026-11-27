# Engineering Decisions

## 01 · The visit (1 hour, 1 station next week)
Send the technician to **S04 (Foothills Community Garden)**.

- **Check first (0–15 min):** Inspect the passive radiation shield and thermometer housing for paint on the louvers, blocked airflow, or bright glare off the newly painted white fence and post (repainted 15 March).
- **Remainder of visit (15–60 min):** Clean or swap the radiation shield if louvers are obstructed, verify S04's air temperature in full midday sun against a shaded handheld reference probe, and run a 10-tip water test through the rain funnel (cleaned 2 April) while checking cable terminations.
- **Why S04 and not the second-best (S06, South Hills Fire Station):** S06's `-6h` logger clock shift (MDT instead of UTC) affects all channels, *but* historical S06 data is 100% recoverable in software (`+6h`) and a local fire-station volunteer can reset the logger clock by phone. By contrast, S04's daytime temperature bias is nonlinear and worsening—rising from roughly `+1 °C` in mid-March to **`+6.9 °C` peak** in bright sun by 11 April—so it cannot be reliably inverted at a desk and loses S04's spring temperature record unless fixed physically. (Similarly, S02's `+6.6 hPa` pressure offset and S07's `0.25x` wind scaling are stable constants fixable in software first.)

## 02 · Your least certain call
My least certain call in `flags.csv` is **S04 `temp_c` (`2025-03-18 12:00` to `2025-04-11 23:50`, `exclude`)**—specifically both the exact onset day and whether nighttime readings should be excluded along with daytime readings.

- **Evidence to exclude from mid-March:** The maintenance log dates the fence/post repaint to 15 March; daytime (`GHI > 400 W/m²`) minus nighttime temperature residuals climb from `-0.6 °C` pre-March 15 to `+1.0..+2.8 °C` in Weeks 3–5 and **`+4.7 °C` mean (`+6.9 °C` peak)** by 11 April, while correlation with GHI jumps from `r = 0.12` to `r = 0.86`.
- **Evidence against blanket exclusion:** Nighttime residuals remain normal (`-0.1 °C` to `-1.5 °C`), cool/windy weather on 17–18 March delayed the detector trigger until 18 March (even though the repaint happened 15 March), and a milder warming could reflect local garden microclimate rather than shield failure.
- **Single piece of information to settle it:** A **24-hour collocated comparison with an aspirated reference thermometer (plus visual inspection of the shield louvers)**—which immediately separates genuine garden warming from solar shield heating and confirms whether S04 nighttime temperatures remain unbiased.

## 03 · Where an automated/AI approach was wrong
1. **Naive MAD cross-station outliers (`v0.1`):** The first-pass checker used `|val - network_median| > 5 * MAD` across all 8 stations. It looked standard on paper, but generated **401 false flags**—marking all 6 weeks of S01's pressure (`~709 hPa` vs `~840 hPa`), cold snaps (`-18.7 °C`), and ridge gusts (`60.4 km/h`) as faults simply because S01 sits at 2,913 m (~1,300 m higher than the rest). Catching that forced elevation-aware comparisons and `keep` logic.
2. **Raw peer-median pressure baseline & 1s GPS jitter (`v0.2`):** Subtracting `np.median(raw_peers)` failed as soon as S08 dropped out (16 March) and S02 stepped `+6.5 hPa` (21 March): shifting the peer set/middle rank moved the median, triggering **false pressure step flags on all 6 healthy stations (S03–S08)**. Simultaneously, rounding NMEA clock offset to the nearest second (`-21599s`) shifted S06 timestamps to `:09/:19/:29` instead of `:10/:20/:30`. Fixing both required pairwise peer baselines and nearest-minute rounding (`-21600s`).

## 04 · Scaling to 500 unattended stations next year
- **Change:** Replace global 8-station peer medians with **spatial/elevation k-nearest neighbors** (using `stations.csv` distance and elevation bands), normalize pressure hypsometrically before comparison, and aggregate flags into ranked **station-level incident tickets** rather than raw interval rows.
- **Drop:** Per-event `keep` rows for normal alpine weather (at 500 stations this would flood operators with thousands of non-actionable alerts) and individual `-40/+85 °C` spike rows from human queues (silently mask single-sample hardware fault codes; alert only when spike frequency rises).
- **Refuse to automate:** **Unattended `correct` edits** (e.g., auto-multiplying wind by `3.95x` or adding `6.6 hPa` directly into published climate products without human sign-off—one false change-point from a real local windbreak or sensor icing would silently corrupt official records) and **automated technician dispatch** without human review of site access and maintenance history.

## 05 · By hand: Solar noon at S04 on 20 March 2025
- S04 longitude is **`105.146° W`**. Earth rotates `360° / 24 h = 15°/hour` (`4 minutes per degree`).
- Mean solar noon offset from Greenwich (`0°`): `105.146° / 15°/h ≈ 7.01 hours = 7 h 01 min`, giving mean solar noon at **`19:01 UTC`**.
- On 20 March (vernal equinox), the Equation of Time is roughly `-7.5 min` (the apparent sun runs ~7.5 min behind mean time), so highest sun occurs around **`19:01 + 7.5 min ≈ 19:08–19:09 UTC`**.
- **Why it is useful here:** Comparing each station's daily `ghi_wm2` peak/centroid against `~19:05 UTC` verifies logger clocks **independently of GPS NMEA files**—immediately exposing S06's `-6h` clock shift when its solar centroid jumps from `18.8 UTC` to `13.0 UTC` after 24 March.
