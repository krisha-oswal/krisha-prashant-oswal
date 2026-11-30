# Engineering Decisions

## 01 · The visit
Send the volunteer technician to S04 (Foothills Community Garden) on a clear day between 11:00 AM and 2:00 PM local time, because the fault only shows up in strong midday sun.

First check on site: hold a shaded handheld reference thermometer next to the station for a few minutes and compare it against S04's live reading. Looking at the thermometer cover alone won't tell us how many degrees warm it actually is. After recording that offset, inspect the vented cover and post for paint clogging the air slots or glare bouncing off the white fence painted on 15 March, clean or swap the cover if airflow is restricted, and pour water through the rain funnel (10-tip test) to confirm the 2 April unclogging is holding.

A visit next week cannot recover S04's March 15–April 11 temperatures—those stay excluded unless the side-by-side test lets us model the bias—but it stops future daytime errors before late spring and summer heat.

Why S04 and not S03 (Valley Library): S03 is the honest runner-up because it has an unresolved hardware fault (four isolated -40 °C / +85 °C wiring spikes through 8 April, plus an 80-hour freeze at 6.5 °C on 18–21 March) whose cause we don't know. S02's pressure jump (+6.6 hPa), S06's clock shift (-6 hours), and S07's wind scaling (0.25x) are all steady offsets we can adjust in software first. Between S04 and S03, S04 is biasing every sunny day right now (+3.8 °C average in week 6), while S03 only dropped four 10-minute readings outside its March freeze.

## 02 · Your least certain call
I am least sure about S04 temp_c (2025-03-15 12:00 to 2025-04-11 23:50, exclude)—both the exact start date and whether nighttime readings should be excluded too.

- For excluding from 15 March: the maintenance log puts the fence and post repainting on 15 March, and S04's daytime-minus-nighttime temperature residual climbs from -0.6 °C before mid-March to +3.8 °C in week 6 (r = 0.86 with sunlight). Starting conservatively on 15 March avoids keeping biased afternoons.
- Against a blanket exclusion: 17–18 March were overcast/cool nights where the bias hadn't clearly separated yet, S04's nighttime readings remain near normal (-0.1 °C vs peers in week 6), and a date match with the painting isn't proof by itself.

What would settle it: one 24-hour side-by-side run against a shaded reference thermometer on site, which separates real garden warmth from cover heating and confirms whether S04's nights are still clean enough to use.

## 03 · Where the AI was wrong
1. In an early summary and report draft, the AI wrote: *"7 of 8 stations are usable... Exclude only 4 specific sensor windows"* and *"reads up to +6.9 °C too warm."* Checking those lines against flags.csv and the raw CSVs showed three slips at once: it said "three desk fixes" while listing four stations, S04 is still usable outside its clogged rain week and mid-March+ daytime temperatures, and +6.9 °C was one 10-minute difference against a 3-station subset rather than the week-6 average bias (+3.8 °C).
2. In the v0.2 checker, the AI subtracted `np.median(peers)` to check pressure steps (`"res_vals.append(float(aligned[sid][t]['pressure_hpa']) - np.median(peers))"`). That looked standard, yet running it flagged all six healthy stations (S03–S08) with fake pressure jumps as soon as S08 dropped out and middle-ranked S02 stepped +6.6 hPa—because both events shifted the peer median. Switching to pairwise differences fixed it.

## 04 · Scaling to 500 unattended stations next year
- Change: Group each station with nearby peers in the same elevation band instead of comparing against one network-wide median, adjust pressure for elevation before comparing, and roll interval flags up into ranked station summaries.
- Drop: Per-event `keep` rows for normal mountain cold snaps or windstorms (at 500 stations they would bury real problems), and individual -40/+85 °C spike alerts from human queues (mask isolated rail codes silently; alert only if spike counts climb).
- Refuse to automate: Unattended `correct` edits (like auto-multiplying wind by 4x or shifting pressure without a person checking first, since one wrong change-point would silently rewrite official data) and automated technician dispatches without human review.

## 05 · By hand: solar noon at S04 on 20 March 2025
- S04 is at 105.146° W. Earth turns 15° per hour (4 minutes per degree).
- Mean solar noon offset from Greenwich: 105.146 / 15 ≈ 7.01 hours = 7 h 01 min, so mean solar noon is 19:01 UTC.
- Around 20 March (vernal equinox), the Equation of Time is roughly -7.5 min (sun runs slow), putting highest sun near **19:08–19:09 UTC**.
- Usefulness here: Comparing daily peak sunlight (`ghi_wm2`) against ~19:05 UTC checks station clocks independently of GPS—catching S06's 6-hour clock shift when its solar noon jumps from ~18.8 UTC to ~13.0 UTC after 24 March.
