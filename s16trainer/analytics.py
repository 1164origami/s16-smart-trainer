"""Post-ride statistics that retain power provenance, HR-TRIMP, and aerobic decoupling."""

from bisect import bisect_right
from collections import deque
from math import exp
from statistics import fmean

POWER_PCT = (55, 75, 90, 105, 120, 150)
HEART_PCT = (60, 70, 80, 90)
DEFAULT_RESTING_HR = 68


def _number(value):
    return round(value, 2) if value is not None else None


def hr_zone_index(bpm: float | None, max_heart_rate: int) -> int | None:
    """Return 0..4 (Z1..Z5) from HEART_PCT thresholds, or None if unavailable."""
    if bpm is None or not max_heart_rate or max_heart_rate <= 0:
        return None
    return bisect_right(HEART_PCT, bpm * 100 / max_heart_rate)


def _compute_decoupling(samples, weights):
    """Compute first-half vs second-half aerobic decoupling (%) without fabricating power.

    Uses recorded/estimated power when coverage is sufficient; otherwise falls back to
    mechanical resistance * cadence proxy (explicitly labeled as 'gear_cadence').
    """
    power_pairs = []
    gear_pairs = []
    for row, dt in zip(samples, weights):
        if dt <= 0 or row.heart_rate is None or row.heart_rate <= 60:
            continue
        if row.cadence is not None and row.cadence < 35:
            continue
        if row.power is not None and row.power > 10:
            power_pairs.append((row.timer, dt, float(row.power), float(row.heart_rate)))
        if row.resistance is not None and row.resistance > 0 and row.cadence is not None and row.cadence >= 35:
            gear_pairs.append((row.timer, dt, float(row.resistance) * float(row.cadence), float(row.heart_rate)))

    if sum(p[1] for p in power_pairs) >= 600:
        series, basis = power_pairs, "power"
    elif sum(p[1] for p in gear_pairs) >= 600:
        series, basis = gear_pairs, "gear_cadence"
    else:
        return None, None

    total_dt = sum(p[1] for p in series)
    # Trim warmup (first 5 min) and cooldown (last 3 min) when ride body >= 20 min
    if total_dt >= 1200:
        t_start = series[0][0] + 300.0
        t_end = series[-1][0] - 180.0
        trimmed = [p for p in series if t_start <= p[0] <= t_end]
        if sum(p[1] for p in trimmed) >= 600:
            series = trimmed
            total_dt = sum(p[1] for p in series)

    half_dt = total_dt / 2.0
    acc = 0.0
    out1 = hr1 = dt1 = 0.0
    out2 = hr2 = dt2 = 0.0
    for _, dt, out, hr in series:
        if acc < half_dt:
            out1 += out * dt
            hr1 += hr * dt
            dt1 += dt
        else:
            out2 += out * dt
            hr2 += hr * dt
            dt2 += dt
        acc += dt

    if dt1 < 180 or dt2 < 180 or hr1 <= 0 or hr2 <= 0 or out1 <= 0 or out2 <= 0:
        return None, None
    ef1 = (out1 / dt1) / (hr1 / dt1)
    ef2 = (out2 / dt2) / (hr2 / dt2)
    if ef1 <= 0:
        return None, None
    decoupling = ((ef1 - ef2) / ef1) * 100.0
    return _number(decoupling), basis


def summarize(
    samples,
    timer: float,
    workout,
    max_heart_rate: int,
    *,
    resting_heart_rate: int = DEFAULT_RESTING_HR,
    weight_kg: float = 70.0,
) -> dict:
    weights = [min(1.0, max(0.0, end - row.timer)) for row, end in
               zip(samples, [s.timer for s in samples[1:]] + [timer])]

    def stats(field):
        pairs = [(getattr(row, field), dt) for row, dt in zip(samples, weights)
                 if getattr(row, field) is not None and getattr(row, field) >= 0]
        coverage = sum(dt for _, dt in pairs)
        return {
            "average": _number(sum(value * dt for value, dt in pairs) / coverage if coverage else None),
            "max": max((value for value, _ in pairs), default=None),
            "coverage_s": _number(coverage),
        }

    hr = stats("heart_rate")
    cadence = stats("cadence")
    power = stats("power")
    zones = [0.0] * (len(POWER_PCT) + 1)
    hr_zones = [0.0] * (len(HEART_PCT) + 1) if max_heart_rate else None
    sources = set()
    error = error_time = 0.0
    rolling = deque(maxlen=30)
    previous = None
    windows = []
    ftp_values = {row.ftp for row in samples}

    hr_trimp = 0.0
    hr_trimp_valid = bool(max_heart_rate and max_heart_rate > resting_heart_rate)
    trimp_time = 0.0
    est_kcal = 0.0
    kcal_time = 0.0

    for row, dt in zip(samples, weights):
        if row.heart_rate is not None and dt > 0:
            if hr_zones is not None:
                hr_zones[bisect_right(HEART_PCT, row.heart_rate * 100 / max_heart_rate)] += dt
            if hr_trimp_valid:
                hrr = max(0.0, min(1.2, (row.heart_rate - resting_heart_rate) / (max_heart_rate - resting_heart_rate)))
                hr_trimp += (dt / 60.0) * hrr * 0.64 * exp(1.92 * hrr)
                trimp_time += dt
            # Conservative Keytel HR energy estimate (male adult baseline, kcal/min >= 0)
            kcal_per_min = max(0.0, (-55.0969 + 0.6309 * row.heart_rate + 0.1988 * weight_kg + 0.2017 * 30.0) / 4.184)
            est_kcal += kcal_per_min * (dt / 60.0)
            kcal_time += dt

        if previous is not None and not .55 <= row.elapsed - previous <= 1.45:
            rolling.clear()
        previous = row.elapsed
        if row.power is not None and row.power >= 0:
            sources.add(row.power_source)
            if row.ftp:
                zones[bisect_right(POWER_PCT, row.power * 100 / row.ftp)] += dt
            if row.target_w is not None:
                error += abs(row.target_w - row.power) * dt
                error_time += dt
            rolling.append(row.power)
            if len(rolling) == 30:
                windows.append(fmean(rolling) ** 4)
        else:
            rolling.clear()

    recorded_power = sources in ({"ftms"}, {"mock_ftms"}, {"external_meter"})
    np = None
    if (recorded_power and timer >= 600 and power["coverage_s"] >= timer * .95
            and len(windows) >= timer * .8):
        np = fmean(windows) ** .25
    ftp = next(iter(ftp_values)) if len(ftp_values) == 1 else None
    intensity = np / ftp if np is not None and ftp and sources == {"external_meter"} else None
    tss = intensity ** 2 * timer / 36 if intensity is not None else None
    planned = sum(s["seconds"] for s in workout["stages"]) if workout else None
    decoupling_pct, decoupling_basis = _compute_decoupling(samples, weights)

    return {
        "heart_rate": hr,
        "cadence": cadence,
        "power": power,
        "np_w": _number(np),
        "if": _number(intensity),
        "tss": _number(tss),
        "hr_trimp": _number(hr_trimp) if trimp_time >= 30 else None,
        "aerobic_decoupling_pct": decoupling_pct,
        "decoupling_basis": decoupling_basis,
        "est_kcal_hr": round(est_kcal) if kcal_time >= 30 else None,
        "power_sources": sorted(sources - {None}),
        "trusted_power": sources == {"external_meter"},
        "ftp_zone_edges_pct": POWER_PCT,
        "ftp_zone_s": [_number(zone) for zone in zones] if recorded_power else None,
        "max_hr_zone_edges_pct": HEART_PCT if hr_zones is not None else None,
        "max_hr_zone_s": [_number(zone) for zone in hr_zones] if hr_zones is not None else None,
        "course_completion_pct": _number(100 * min(1, timer / planned)) if planned else None,
        "target_mae_w": _number(error / error_time) if recorded_power and error_time else None,
        "target_comparison_s": _number(error_time) if recorded_power else 0.0,
    }
