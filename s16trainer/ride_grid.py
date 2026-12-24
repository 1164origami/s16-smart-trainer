"""Personal planning estimates. Only observed bike packets and steady HR windows are evidence."""

from collections import defaultdict
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
from statistics import median


def steady_windows(path: Path):
    """Non-overlapping minutes after warm-up and 90 s continuously in one gear."""
    start = previous = last_packet = gear = None
    window = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            now = float(row["elapsed"])
            level = int(row["resistance"] or 0)
            rpm = float(row["cadence"] or 0)
            raw = row.get("ftms_power_w") or (row["power"] if row["power_source"] == "ftms" else None)
            if (not 1 <= level <= 32 or not 40 <= rpm <= 120 or not raw
                    or not 20 <= float(raw) <= 1000):
                gear = None
                continue
            if level != gear or not 0 < now - previous <= 2.5:
                start = now
                window.clear()
            gear, previous = level, now
            packet = row.get("ftms_power_received_s") or now
            if packet == last_packet:
                continue
            last_packet = packet
            bpm = int(row["heart_rate"] or 0)
            if now - start < 90 or now < 240 or not 70 <= bpm <= 200:
                window.clear()
                continue
            window.append((now, rpm, float(raw), bpm))
            if now - window[0][0] < 59:
                continue
            times, cadences, watts, hearts = zip(*window)
            half = len(window) // 2
            if (len(window) >= 45 and times[-1] - times[0] <= 62
                    and max(cadences) - min(cadences) <= 8
                    and abs(median(hearts[:half]) - median(hearts[half:])) <= 5):
                yield times[0], level, median(cadences), median(watts), median(hearts)
            window.clear()


def heart_curve(windows, scale, rest, slope):
    # Each session gets one vote per neighbourhood. Shrink sparse evidence toward ICU.
    curve = {}
    for watts in range(0, 401, 5):
        nearby = defaultdict(list)
        for ride, raw, bpm in windows:
            delta = watts - raw * scale
            if abs(delta) <= 10:
                nearby[ride].append(bpm + delta / slope)
        votes = [median(values) for values in nearby.values()]
        prior = rest + watts / slope
        estimate = (3 * prior + sum(votes)) / (3 + len(votes))
        curve[watts] = max(curve.get(watts - 5, (0,))[0], estimate), len(votes)
    return curve


def grid_rows(profile, payload, windows, slope):
    """Interpolate the bike-reported watts per rpm, extrapolate only for planning."""
    scale = payload["scale"]
    rest = payload["reference"]["rest_hr"]
    curve = heart_curve(windows, scale, rest, slope)
    points = {(p["resistance"], p["cadence_rpm"]): p["rides"] for p in payload["points"]}
    ratios = {g: median(w / rpm for rpm, w in row) for g, row in profile.grid.items()}
    gears = sorted(ratios)
    gradient = median((ratios[b] - ratios[a]) / (b - a)
                      for a in gears for b in gears if b > a)
    for gear in range(1, 33):
        lo = max((g for g in gears if g <= gear), default=gears[0])
        hi = min((g for g in gears if g >= gear), default=gears[-1])
        rate = gradient if lo == hi else (ratios[hi] - ratios[lo]) / (hi - lo)
        factor = ratios[lo] + (gear - lo) * rate
        previous_watts = 0
        for rpm in range(40, 121):
            count = points.get((gear, rpm), 0)
            watts = profile.power(gear, rpm)
            basis = "sample" if count else "interpolation"
            if watts is None:
                watts = max(0, factor * rpm)
                basis = "projection"
            watts = max(previous_watts, watts)
            previous_watts = watts
            lower = int(watts // 5) * 5
            if lower + 5 in curve:
                left, n = curve[lower]
                right, m = curve[lower + 5]
                heart = left + (right - left) * (watts - lower) / 5
                support = min(n, m)
            else:
                heart, support = None, 0
            if heart is not None and heart > payload["grid_max_hr"]:
                heart = None
            yield gear, rpm, round(watts, 1), round(heart) if heart is not None else None, basis, count, support


def sync_grid(path, folder, payload, icu_rows=()):
    """Archive ride evidence and replace the derived grid in one SQLite transaction."""
    from .heart_map import rebuild, ride_evidence

    with closing(sqlite3.connect(path.with_suffix(".sqlite3"))) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS icu(id TEXT PRIMARY KEY, started TEXT, seconds INTEGER,
                watts REAL, weighted_w REAL, bpm REAL);
            CREATE TABLE IF NOT EXISTS rides(id TEXT PRIMARY KEY, evidence TEXT);
            CREATE TABLE IF NOT EXISTS windows(ride TEXT, start_s REAL, gear INTEGER,
                rpm REAL, bike_w REAL, bpm REAL, PRIMARY KEY(ride, start_s));
            CREATE TABLE IF NOT EXISTS grid(gear INTEGER, rpm INTEGER, estimated_w REAL,
                expected_bpm INTEGER, basis TEXT, point_rides INTEGER, nearby_hr_rides INTEGER,
                PRIMARY KEY(gear, rpm));
            CREATE TABLE IF NOT EXISTS model(version TEXT, scale REAL, rest_hr REAL,
                icu_w_per_bpm REAL, icu_count INTEGER, bike TEXT);
        """)
        prior = db.execute("SELECT bike FROM model").fetchone()
        if prior and prior[0] != payload["bike_address"]:
            raise ValueError("骑行数据库绑定了另一台单车")
        db.executemany("INSERT OR REPLACE INTO icu VALUES (?,?,?,?,?,?)", icu_rows)
        rest = payload["reference"]["rest_hr"]
        slopes = [w / (hr - rest) for w, hr in db.execute(
            "SELECT watts,bpm FROM icu WHERE weighted_w BETWEEN watts*0.95 AND watts*1.06 AND bpm>95")
                  if hr > rest]
        if slopes:
            payload["grid_icu_slope"] = median(slopes)
        slope = payload.get("grid_icu_slope", payload["reference"]["indoor_w_per_bpm"])
        archive = {k: json.loads(v) for k, v in db.execute("SELECT id,evidence FROM rides")}
        for file in sorted(folder.glob("????????-??????-????????.csv")):
            if file.stem in archive or not file.with_suffix(".json").exists():
                continue
            try:
                meta = json.loads(file.with_suffix(".json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("simulated", True) or meta.get("id") != file.stem:
                continue
            if meta.get("bike_address") != payload["bike_address"] and file.stem not in payload["seed_rides"]:
                continue
            ride = ride_evidence(file, payload["reference"])
            archive[file.stem] = ride
            db.execute("INSERT INTO rides VALUES (?,?)", (file.stem, json.dumps(ride)))
            db.executemany("INSERT INTO windows VALUES (?,?,?,?,?,?)",
                           ((file.stem, *row) for row in steady_windows(file)))
        recent = payload["new_rides"] | {k: v for k, v in archive.items()
                                        if k not in payload["seed_rides"] and v["bins"]}
        payload["new_rides"] = dict(sorted(recent.items())[-12:])
        profile = rebuild(payload, archive)
        windows = db.execute("SELECT ride,bike_w,bpm FROM windows").fetchall()
        db.execute("DELETE FROM grid")
        db.executemany("INSERT INTO grid VALUES (?,?,?,?,?,?,?)", grid_rows(profile, payload, windows, slope))
        db.execute("DELETE FROM model")
        db.execute("INSERT INTO model VALUES (?,?,?,?,?,?)",
                   (profile.version, payload["scale"], rest, slope, len(slopes), payload["bike_address"]))
        return profile


def read_grid(path, version):
    database = path.with_suffix(".sqlite3")
    if not database.is_file():
        return {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        if not db.execute("SELECT 1 FROM model WHERE version=?", (version,)).fetchone():
            return {}
        return {(g, r): (w, hr, basis, n, h) for g, r, w, hr, basis, n, h in db.execute(
            "SELECT gear,rpm,estimated_w,expected_bpm,basis,point_rides,nearby_hr_rides FROM grid")}
