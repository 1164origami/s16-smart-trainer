"""Independently check an exported activity using the official Garmin decoder."""

import argparse
from collections import Counter
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path

from garmin_fit_sdk import Decoder, Stream


def verify(path: Path) -> dict:
    decoder = Decoder(Stream.from_file(str(path)))
    if not decoder.is_fit() or not decoder.check_integrity():
        raise ValueError("Garmin SDK integrity check failed")
    messages, errors = Decoder(Stream.from_file(str(path))).read()
    if errors:
        raise ValueError(f"Garmin SDK decode errors: {errors}")
    meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    with path.with_suffix(".csv").open(encoding="utf-8-sig", newline="") as file:
        samples = list(csv.DictReader(file))
    assert messages["file_id_mesgs"][0]["type"] == "activity"
    activity, = messages["activity_mesgs"]
    session, = messages["session_mesgs"]
    records = messages["record_mesgs"]
    laps = messages["lap_mesgs"]
    events = messages["event_mesgs"]
    assert session["sport"] == "cycling" and session["sub_sport"] == "indoor_cycling"
    assert activity["num_sessions"] == 1
    assert len(records) == len(samples)
    assert len(laps) == session["num_laps"] == len(meta["laps"])
    assert abs(session["total_timer_time"] - meta["timer_s"]) < 0.002
    assert abs(session["total_elapsed_time"] - meta["elapsed_s"]) < 0.002
    assert abs(sum(lap["total_timer_time"] for lap in laps) - meta["timer_s"]) < 0.002 * len(laps)
    assert abs(sum(lap["total_elapsed_time"] for lap in laps) - meta["elapsed_s"]) < 0.002 * len(laps)
    if "total_distance" in session:
        assert abs(sum(lap.get("total_distance", 0) for lap in laps)
                   - session["total_distance"]) < .011 * len(laps)
    kinds = {"start": "start", "resume": "start", "pause": "stop", "stop": "stop_all"}
    assert [item["event_type"] for item in events] == [kinds[e["kind"]] for e in meta["timer_events"]]
    assert all(item["event"] == "timer" for item in events)
    values = Counter()
    last = 0
    for rec, row in zip(records, samples):
        stamp = rec["timestamp"].timestamp()
        assert last <= stamp == int(datetime.fromisoformat(row["timestamp_utc"]).timestamp())
        last = stamp
        assert rec["activity_type"] == "cycling"
        assert "position_lat" not in rec and "position_long" not in rec
        for name, field, maximum in (("heart_rate", "heart_rate", 254), ("cadence", "cadence", 254),
                                     ("power", "power", 65534)):
            value = round(float(row[field])) if row[field] else None
            if value is not None and 0 <= value <= maximum:
                assert rec[name] == value, (name, rec.get(name), value)
                values[name] += 1
            else:
                assert name not in rec
        if row["distance_m"]:
            assert abs(rec["distance"] - float(row["distance_m"])) < 0.011
            values["distance"] += 1
        else:
            assert "distance" not in rec
        if row["speed_kmh"]:
            assert abs(rec["speed"] - float(row["speed_kmh"]) / 3.6) < 0.002
            values["speed"] += 1
    return {
        "decoder": "garmin-fit-sdk 21.221.0",
        "fit": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "crc": "ok",
        "timestamp_order_and_csv_values": "ok",
        "gps_fields": 0,
        "sport": session["sport"],
        "sub_sport": session["sub_sport"],
        "timer_seconds": session["total_timer_time"],
        "elapsed_seconds": session["total_elapsed_time"],
        "records": len(records),
        "sensor_records": dict(values),
        "lap_timer_seconds": [lap["total_timer_time"] for lap in laps],
        "timer_events": [item["event_type"] for item in events],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("fit", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = json.dumps(verify(args.fit), ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(result + "\n", encoding="utf-8")
    print(result)
