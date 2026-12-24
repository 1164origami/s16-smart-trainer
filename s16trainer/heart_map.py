"""Build a resistance/cadence estimate from repeatable S16 data and a rider's HR reference."""

import csv
import json
import logging
from collections import defaultdict
from pathlib import Path
from statistics import median

from .control import PowerMap
from .recording import atomic_write
from .ride_grid import sync_grid

log = logging.getLogger(__name__)
GEARS = (12, 15, 18, 22)


def ride_evidence(csv_path: Path, reference: dict) -> dict:
    bins = defaultdict(list)
    ratios = []
    steady = []
    pending = []
    gear = None
    start = previous = -10
    heart_start = None
    last_packet = None
    with csv_path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            now = float(row["elapsed"])
            raw = row.get("ftms_power_w")
            if not raw and row.get("power_source") == "ftms":
                raw = row["power"]
            if not (row["resistance"] and row["cadence"] and raw):
                gear = None
                continue
            level, rpm, power = int(row["resistance"]), float(row["cadence"]), float(raw)
            packet = row.get("ftms_power_received_s")
            paired = (packet and packet == row.get("ftms_cadence_received_s")
                      == row.get("ftms_resistance_received_s") and 0 <= now - float(packet) <= 3)
            normal = 55 <= rpm <= 90 and 60 <= power <= 450
            extended = paired and 40 <= rpm <= 120 and 20 <= power <= 1000
            if not (1 <= level <= 32 and (normal or extended)):
                gear = None
                continue
            if gear != level or not 0 < now - previous <= 2.5:
                start = now
                heart_start = None
                steady.clear()
                pending.clear()
            gear, previous = level, now
            # Extending the bike's curve must not widen the HR calibration window.
            if not normal:
                heart_start = None
                steady.clear()
            elif heart_start is None:
                heart_start = now
            packet = packet or now
            if packet == last_packet:
                continue
            last_packet = packet
            held = now - start
            if level in GEARS and held >= 15:
                bins[level, round(rpm)].append(power)
            elif level not in GEARS and held >= 90:
                for bucket, value in pending:
                    bins[bucket].append(value)
                pending.clear()
                bins[level, round(rpm)].append(power)
            elif level not in GEARS and held >= 30:
                # Keep settled samples only after the entire hold qualifies.
                pending.append(((level, round(rpm)), power))
            bpm = int(row["heart_rate"] or 0)
            if heart_start is None or now - heart_start < 90 or now < 240 or not (
                    65 <= rpm <= 90 and 95 <= bpm <= 145):
                steady.clear()
                continue
            steady.append((now, rpm, bpm, power))
            if now - steady[0][0] < 59:
                continue
            rpms = [r[1] for r in steady]
            hearts = [r[2] for r in steady]
            if len(steady) >= 45 and max(rpms) - min(rpms) <= 8:
                half = len(hearts) // 2
                if abs(median(hearts[:half]) - median(hearts[half:])) <= 5:
                    equivalent = (median(hearts) - reference["rest_hr"]) * reference["indoor_w_per_bpm"]
                    ratios.append(equivalent / median(r[3] for r in steady))
            steady.clear()
    return {
        "bins": [[gear, rpm, round(median(values), 1), len(values)]
                 for (gear, rpm), values in sorted(bins.items()) if len(values) >= 5],
        "steady_minutes": len(ratios),
        "scale": round(median(ratios), 5) if len(ratios) >= 2 else None,
    }


def rebuild(payload: dict, archive=None) -> PowerMap:
    evidence = (archive or {}) | payload["seed_rides"] | payload["new_rides"]
    base = payload["baseline_scale"]
    new_scales = [ride["scale"] for ride in payload["new_rides"].values() if ride["scale"] is not None]
    scale = base
    if len(new_scales) >= 2:
        scale = min(base * 1.10, max(base * 0.90, median([base, base, *new_scales])))
    observations = defaultdict(list)
    for ride in evidence.values():
        for gear, rpm, raw, _ in ride["bins"]:
            observations[gear, rpm].append(raw)
    points = []
    for gear in sorted({level for level, _ in observations}):
        rpms = sorted(rpm for level, rpm in observations if level == gear)
        if len(rpms) < 2:
            continue
        floor = 0
        for rpm in rpms:
            raw = median(observations[gear, rpm])
            floor = max(floor, round(raw * scale, 1))
            points.append({"resistance": gear, "cadence_rpm": rpm,
                           "power_w": floor, "bike_reported_w": raw,
                           "rides": len(observations[gear, rpm])})
    profile = PowerMap.from_points(
        ((pt["resistance"], pt["cadence_rpm"], pt["power_w"]) for pt in points),
        "hr_estimate", bike_address=payload["bike_address"],
    )
    payload.update(points=points, scale=round(scale, 5), version=profile.version)
    return profile


def update_from_export(path: Path, fit: Path) -> PowerMap | None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("source") != "hr_estimate":
        return None
    metadata = json.loads(fit.with_suffix(".json").read_text(encoding="utf-8"))
    if metadata["simulated"] or metadata.get("bike_address") != payload["bike_address"]:
        return None
    ride_id = metadata["id"]
    if "grid_max_hr" in payload:
        profile = sync_grid(path, fit.parent, payload)
        atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        return profile
    if ride_id in payload["seed_rides"] or ride_id in payload["new_rides"]:
        return None
    evidence = ride_evidence(fit.with_suffix(".csv"), payload["reference"])
    if not evidence["bins"]:
        return None
    payload["new_rides"][ride_id] = evidence
    payload["new_rides"] = dict(sorted(payload["new_rides"].items())[-12:])
    profile = rebuild(payload)
    atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    log.info("心率参照映射复算档位=%s 会话=%s 稳态分钟=%s 表=%s",
             sorted({row[0] for row in evidence["bins"]}), ride_id, evidence["steady_minutes"], profile.version)
    return profile
