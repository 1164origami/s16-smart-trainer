import asyncio
from pathlib import Path

import fitdecode
import pytest
from garmin_fit_sdk import Decoder, Stream

from s16trainer.bluetooth import Connections
from s16trainer.ftms import ControlError
from s16trainer.mock import MOCK_BIKE, MOCK_HR, MockTransport
from s16trainer.protocol import SET_RESISTANCE
from s16trainer.recording import encode_fit, export_activity, read_journal, validate_fit
from s16trainer.trainer import Trainer
from s16trainer.workouts import Stage, Workout, load_workout

ROOT = Path(__file__).resolve().parents[1]


class FakeClock:
    second = 0.0

    def __call__(self):
        return self.second


async def wait_for(predicate, timeout=1):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.001)


async def connect(now, hr=True):
    mock = MockTransport(now, auto_emit=False)
    manager = Connections(mock, now=now, retry_delay=0.005, control_timeout=0.04)
    await manager.select("bike", MOCK_BIKE)
    if hr:
        await manager.select("hr", MOCK_HR)
    await wait_for(lambda: manager.can_control and (manager.hr.connected or not hr))
    mock.emit()
    return mock, manager


async def test_device_requests_rejection_control_lost_and_reconnect(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now)
    try:
        tr = Trainer(manager, tmp_path)
        for level in (5, 10, 20, 5):
            assert await tr.manual_apply(level) == level
        assert [msg.hex() for msg in mock.writes] == ["00", "043200", "046400", "04c800", "043200"]
        assert manager.bike.target_status.value == 5
        mock.reject_opcode = SET_RESISTANCE
        assert await tr.manual_apply(10) is None
        assert manager.bike.ack.value == 5
        mock.reject_opcode = None
        mock.lose_control()
        with pytest.raises(ControlError):
            await manager.set_resistance(10)
        await wait_for(lambda: manager.can_control)
        assert mock.writes.count(b"\x00") == 2
        assert manager.bike.ack is None
        now.second = 4
        assert manager.telemetry.heart_value(now()) is None
        mock.emit()
        assert manager.telemetry.heart_value(now()) is not None
        await mock.drop(MOCK_HR)
        assert not manager.hr.connected
        assert manager.can_control and manager.telemetry.heart_value(now()) is None
        mock.available.add(MOCK_HR.address)
        await wait_for(lambda: manager.hr.connected)
        mock.emit()
        assert manager.telemetry.heart_value(now()) is not None
        await mock.drop(MOCK_BIKE)
        assert manager.telemetry.bike_value("cadence", now()) is None and not manager.can_control
        now.second = 7
        mock.available.add(MOCK_BIKE.address)
        await wait_for(lambda: manager.can_control)
        assert mock.writes.count(b"\x00") == 3
    finally:
        await manager.close()


async def test_auto_stale_low_cadence_manual_override_and_bounds(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now, hr=False)
    try:
        tr = Trainer(manager, tmp_path)
        tr.workout = load_workout(ROOT / "examples" / "quick-check.zwo")
        tr.set_mode("resistance")
        tr.offset = 31  # 5 + 31 is clamped to 32
        tr.start(tmp_path, 1794834230.123)
        mock.cadence = 0
        mock.emit()
        assert await tr.apply_automatic() is None and len(mock.writes) == 1
        now.second = 4
        assert await tr.apply_automatic() is None and len(mock.writes) == 1
        mock.cadence = 90
        mock.emit()
        assert await tr.apply_automatic() == 7
        mock.emit()
        now.second = 5
        assert await tr.apply_automatic() is None
        now.second = 6
        mock.emit()
        assert await tr.apply_automatic() == 9
        assert await tr.manual_apply(5) == 5 and tr.override
        now.second = 9
        mock.emit()
        assert await tr.apply_automatic() is None
        tr.override = False
        assert await tr.apply_automatic() == 7
        tr.stop()
    finally:
        await manager.close()


async def test_early_export_and_recovery_with_missing_sensors(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now, hr=False)
    try:
        tr = Trainer(manager, tmp_path)
        mock.send_power = mock.send_distance = False
        manager.telemetry.bike.clear()
        mock.emit()
        tr.start(tmp_path, 1794834230.123)
        now.second = 1
        mock.emit()
        tr.tick()
        now.second = 1.5
        tr.toggle_pause()
        now.second = 4
        tr.tick()
        pending = tr._journal.path
        tr.close_journal()
        with pending.open("ab") as file:
            file.write(b'{"elapsed": 5, "incom')
        data = read_journal(pending)
        assert (data.reason, data.elapsed, data.timer) == ("recovered", 4, 1.5)
        assert [event.kind for event in data.events] == ["start", "pause", "stop"]
        assert len(data.samples) == 2 and len(data.laps) == 1
        actual = export_activity(pending)
        assert not pending.exists() and actual.with_suffix(".csv").exists() and actual.with_suffix(".json").exists()
        decoder = Decoder(Stream.from_file(str(actual)))
        assert decoder.check_integrity()
        messages, errors = Decoder(Stream.from_file(str(actual))).read()
        assert not errors
        for row in messages["record_mesgs"]:
            assert all(key not in row for key in ("heart_rate", "power", "distance", "position_lat", "position_long"))
        assert messages["session_mesgs"][0]["sub_sport"] == "indoor_cycling"

        tr.start(tmp_path, 1794834250.123)
        now.second = 6
        tr.tick()
        tr.stop()
        data = read_journal(tr.finished)
        assert data.reason == "ended_early"
        payload = encode_fit(data)
        assert validate_fit(payload, data)["crc"] == "ok"
        stripped = payload[:-1] + bytes([payload[-1] ^ 1])
        with pytest.raises(fitdecode.FitCRCError):
            validate_fit(stripped, data)
    finally:
        await manager.close()


async def test_hands_free_ack_does_not_replace_gear_report(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now, hr=False)
    try:
        tr = Trainer(manager, tmp_path)
        tr.workout = load_workout(ROOT / "examples" / "s16-sweet-spot-45.zwo")
        tr.set_mode("resistance")
        mock.level, mock.cadence = 12, 78
        mock.emit()
        assert not tr.hands_free_ready(now(), 0.1)
        now.second = 1
        mock.emit()
        assert tr.hands_free_ready(now(), 0.1)
        first = tr.start(tmp_path, hands_free=True)
        assert first.resistance == first.desired_resistance == 12 and not tr.handover
        assert first.ftms_resistance_received_s == first.ftms_power_received_s == 0

        now.second = 241
        mock.emit()
        row = tr.tick()
        assert row.desired_resistance == 15 and row.resistance == 12
        assert await tr.apply_automatic() == 14
        mock.level = 12  # Device acknowledged the request, but the rider is still at 12.
        now.second = 244
        mock.emit()
        row = tr.tick()
        assert (row.resistance, row.acknowledged_resistance, row.device_target_resistance) == (12, 14, 14)
        assert await tr.apply_automatic() is None

        now.second = 254
        mock.level = 14
        mock.emit()
        assert await tr.apply_automatic() == 15
        now.second = 255
        mock.emit()
        tr.tick()
        now.second = 256
        mock.level = 14  # Rider takes over with the physical knob.
        mock.emit()
        row = tr.tick()
        assert row.control_mode == "resistance"
        assert await tr.apply_automatic() is None
        now.second = 260
        mock.emit()
        row = tr.tick()
        assert row.control_mode == "knob" and row.desired_resistance == 15
        assert row.resistance == 14 and tr.clock.running
        assert await tr.apply_automatic() is None and len(mock.writes) == 3
        assert tr.resume_automatic()
        assert not tr.handover
        assert await tr.apply_automatic() is None
        now.second = 262
        mock.emit()
        assert await tr.apply_automatic() == 15
        tr.stop()
    finally:
        await manager.close()


async def test_short_one_gear_excursions_do_not_disable_course(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now, hr=False)
    try:
        tr = Trainer(manager, tmp_path)
        tr.workout = load_workout(ROOT / "examples" / "s16-sweet-spot-45.zwo")
        tr.set_mode("resistance")
        mock.level, mock.cadence = 12, 78
        mock.emit()
        tr.start(tmp_path, hands_free=True)
        for second, gear in ((1, 13), (3, 13), (4, 12), (9, 13), (11, 13), (12, 12)):
            now.second, mock.level = second, gear
            mock.emit()
            tr.tick()
            assert await tr.apply_automatic() is None
            assert not tr.handover
        now.second = 241
        mock.emit()
        tr.tick()
        assert await tr.apply_automatic() == 14
        tr.stop()
    finally:
        await manager.close()


async def test_course_keeps_planned_gear_during_sustained_low_cadence(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now, hr=False)
    try:
        tr = Trainer(manager, tmp_path)
        tr.workout = Workout("S16", (
            Stage("工作", 300, cadence=(76, 78), resistance=22),
            Stage("恢复", 300, cadence=(71, 75), resistance=15),
        ))
        tr.offset = 3
        tr.set_mode("resistance")
        mock.level, mock.cadence = 25, 78
        mock.emit()
        tr.start(tmp_path, hands_free=True)

        def sample(second, rpm):
            now.second, mock.cadence = second, rpm
            mock.emit()
            return tr.tick()

        for second in range(1, 300):
            assert sample(second, 78 if second < 200 else 71).desired_resistance == 25
            assert await tr.apply_automatic() is None
        assert not tr.handover and len(mock.writes) == 1
        assert sample(300, 71).desired_resistance == 18
        assert await tr.apply_automatic() == 23  # First bounded step toward recovery gear.
        tr.stop()
    finally:
        await manager.close()


async def test_hands_free_falls_back_without_a_matching_gear_and_keeps_clock(tmp_path):
    now = FakeClock()
    mock, manager = await connect(now, hr=False)
    try:
        tr = Trainer(manager, tmp_path)
        tr.workout = load_workout(ROOT / "examples" / "s16-sweet-spot-45.zwo")
        tr.set_mode("resistance")
        tr.start(tmp_path, hands_free=True)
        assert await tr.apply_automatic() == 7
        for second in (5, 13, 21, 23, 24):
            now.second, mock.level = second, 5
            mock.emit()
            tr.tick()
            assert await tr.apply_automatic() is None
        assert "7 档" in tr.handover
        assert tr.clock.running and tr.clock.timer(now()) == 24
        assert len(mock.writes) == 2
        tr.stop()

        await mock.drop(MOCK_BIKE)
        no_link = tr.start(tmp_path, hands_free=True)
        mock.available.add(MOCK_BIKE.address)
        await wait_for(lambda: manager.can_control)
        mock.emit()
        assert no_link.control_mode == "knob" and no_link.desired_resistance == 12
        commands = len(mock.writes)
        assert await tr.apply_automatic() is None and len(mock.writes) == commands
        tr.stop()
    finally:
        await manager.close()


async def test_missing_control_reply_preserves_telemetry_and_retries():
    now = FakeClock()
    mock = MockTransport(now, auto_emit=False)
    mock.silence_opcode = 0
    manager = Connections(mock, now=now, control_timeout=0.02)
    try:
        await manager.select("bike", MOCK_BIKE)
        await wait_for(lambda: manager.bike.connected)
        client = manager.bike.client
        await wait_for(lambda: len(mock.writes) >= 2)
        mock.emit()
        assert manager.telemetry.bike_value("cadence", now()) is not None
        assert not manager.can_control
        assert all(packet == bytes([0]) for packet in mock.writes)
        mock.silence_opcode = None
        await wait_for(lambda: manager.can_control)
        assert manager.bike.client is client
        assert await manager.set_resistance(12) == 12
    finally:
        await manager.close()
