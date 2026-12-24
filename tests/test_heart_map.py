import csv
import json
import sqlite3

from s16trainer.bluetooth import Connections
from s16trainer.heart_map import GEARS, rebuild, ride_evidence, update_from_export
from s16trainer.mock import MOCK_BIKE, MockTransport
from s16trainer.recording import export_activity
from s16trainer.ride_grid import read_grid, sync_grid
from s16trainer.trainer import Trainer
from s16trainer.workouts import Stage, Workout


def make_profile():
    return {
        "schema": 1, "device": "MERACH S16", "source": "hr_estimate",
        "bike_address": MOCK_BIKE.address, "baseline_scale": 0.45,
        "reference": {"rest_hr": 64, "indoor_w_per_bpm": 2.13},
        "seed_rides": {"first": {"bins": [[level, rpm, 220, 10]
                                        for level in GEARS for rpm in (72, 76)]}},
        "new_rides": {},
    }


def test_estimate_keeps_raw_in_csv_and_out_of_fit(tmp_path):
    transport = MockTransport(auto_emit=False)
    transport.simulated = False  # Exercise the real-device source and export rules without BLE.
    connections = Connections(transport, now=lambda: 1.0)
    connections.bike.selection = MOCK_BIKE
    connections.telemetry.receive_bike({"cadence": 74, "resistance": 15, "power": 220}, 1.0)
    tr = Trainer(connections, tmp_path)
    tr.power_map = rebuild(make_profile())
    tr.workout = Workout("gear course", (Stage("steady", 300, cadence=(72, 76), resistance=15),))
    tr.set_mode("resistance")
    sample = tr.start(tmp_path)
    assert (sample.power, sample.power_source, sample.ftms_power_w) == (99, "hr_estimated", 220)
    assert sample.target_w is None and sample.reference_w == 99
    tr.set_mode("mapping")
    assert tr.target(1.0) is None and tr.reference_power(tr.workout.stages[0]) is None
    tr.stop()
    fit = export_activity(tr.finished)
    meta = json.loads(fit.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["fit_validation"]["values"].get("power", 0) == 0
    assert not meta["analysis"]["trusted_power"]
    with fit.with_suffix(".csv").open(encoding="utf-8", newline="") as file:
        row = next(csv.DictReader(file))
        assert row["power"] == "99" and row["ftms_power_w"] == "220"
    connections.telemetry.receive_bike({"cadence": 94, "resistance": 15, "power": 280}, 1.0)
    assert tr.power(1.0) == (None, None, None)


def test_export_update_requires_same_bike_and_two_rides_to_change_scale(tmp_path):
    profile = make_profile()
    rebuild(profile)
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")

    def ride(name, address):
        fit = tmp_path / f"{name}.fit"
        fit.with_suffix(".json").write_text(
            json.dumps({"id": name, "simulated": False, "bike_address": address}), encoding="utf-8")
        with fit.with_suffix(".csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("elapsed", "resistance", "cadence", "heart_rate", "ftms_power_w"))
            writer.writerows((i, 15, 74, 122, 220) for i in range(380))
        return fit

    assert update_from_export(path, ride("another-bike", "different")) is None
    one = ride("second", MOCK_BIKE.address)
    assert update_from_export(path, one).power(15, 74) == 99
    before = path.read_bytes()
    assert update_from_export(path, one) is None and path.read_bytes() == before
    assert update_from_export(path, ride("third", MOCK_BIKE.address)).power(15, 74) == 108.9


def test_new_gear_learns_from_steady_data_without_a_coverage_gap(tmp_path):
    payload = make_profile()
    path = tmp_path / "ride.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("elapsed", "resistance", "cadence", "heart_rate", "ftms_power_w"))
        writer.writerows((i, 14, 74 + i % 2, 108, 220) for i in range(20))
        writer.writerows((i, 16, 74 + i % 2, 112, 240) for i in range(20, 170))
    evidence = ride_evidence(path, payload["reference"])
    assert {row[0] for row in evidence["bins"]} == {16}
    payload["new_rides"]["ride"] = evidence
    profile = rebuild(payload)
    assert profile.power(16, 74) == 108
    assert profile.power(16, 72) == profile.power(17, 72) == 99
    assert profile.power(22, 70) is None


def test_sustained_new_gear_keeps_stable_samples_before_ninety_seconds(tmp_path):
    payload = make_profile()
    path = tmp_path / "ride.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("elapsed", "resistance", "cadence", "heart_rate", "ftms_power_w"))
        writer.writerows((i, 24, 75 + i % 3 if i < 90 else 80, 125, 300) for i in range(115))
    payload["new_rides"]["ride"] = ride_evidence(path, payload["reference"])
    profile = rebuild(payload)
    assert profile.power(24, 77) == 135
    assert profile.lookup(190, 77, tuple(range(1, 33)), 22) == (
        None, "目标高于当前踏频的估算范围，保持阻力"
    )


def test_25_low_cadence_requires_paired_packets_and_stable_gear(tmp_path):
    payload = make_profile()
    path = tmp_path / "ride.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("elapsed", "resistance", "cadence", "heart_rate", "ftms_power_w",
                         "ftms_power_received_s", "ftms_cadence_received_s", "ftms_resistance_received_s"))
        writer.writerows((s, 25, 46, 115, 185, s, s, s) for s in range(80))
        writer.writerows((s, 24, 48, 115, 193, s, s, s) for s in range(80, 85))
        writer.writerows((s, 25, 48, 115, 193, s, s - 1, s) for s in range(85, 190))
        writer.writerows((s, 25, 49 + s % 2, 115, 197 + 4 * (s % 2), s, s, s)
                         for s in range(190, 310))

    evidence = ride_evidence(path, payload["reference"])
    assert [row[:3] for row in evidence["bins"]] == [[25, 49, 197], [25, 50, 201]]
    assert evidence["scale"] is None
    payload["new_rides"]["ride"] = evidence
    profile = rebuild(payload)
    assert profile.power(25, 48) is None
    assert profile.power(25, 49) == 88.7


def test_grid_updates_once_per_real_ride_and_keeps_projections_out_of_control(tmp_path):
    payload = make_profile()
    payload["grid_max_hr"] = 191
    path = tmp_path / "profile.json"
    sync_grid(path, tmp_path, payload, [("icu", "2026-01-01", 1800, 140, 143, 130)])
    path.write_text(json.dumps(payload), encoding="utf-8")
    fit = tmp_path / "20261212-203000-1234abcd.fit"
    meta = {"id": fit.stem, "simulated": False, "bike_address": MOCK_BIKE.address}
    fit.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    with fit.with_suffix(".csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("elapsed", "resistance", "cadence", "heart_rate", "ftms_power_w",
                         "ftms_power_received_s", "ftms_cadence_received_s", "ftms_resistance_received_s"))
        writer.writerows((i, 26, 91 + i % 2, 140, 370 + i % 2 * 4, i, i, i) for i in range(400))
    for _ in range(2):
        profile = update_from_export(path, fit)
        grid = read_grid(path, profile.version)
        assert len(grid) == 32 * 81
        assert grid[26, 91][2:4] == ("sample", 1)
        assert grid[32, 91][2] == "projection" and profile.power(32, 91) is None
    with sqlite3.connect(path.with_suffix(".sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM rides").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM windows").fetchone()[0] == 2
