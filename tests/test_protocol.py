import asyncio
from struct import pack

import pytest

from s16trainer.ftms import CommandRejected, ControlError, ControlPoint
from s16trainer.protocol import (
    parse_bike_data, parse_features, parse_heart_rate, parse_resistance_range,
    parse_status, resistance_command,
)


@pytest.mark.parametrize("resistance_format", ["b", "h"])
def test_indoor_bike_all_flags(resistance_format):
    data = pack("<HHHHH", 0x1FFE, 2975, 2810, 171, 166)
    data += (12345).to_bytes(3, "little")
    data += pack("<" + resistance_format + "hhHHBBBHH", 20, 194, 190, 48, 460, 8, 125, 73, 200, 400)
    assert parse_bike_data(data) == (False, {
        "speed_kmh": 29.75, "cadence": 85.5, "distance": 12345, "resistance": 20, "power": 194
    })


def test_indoor_bike_more_data_and_missing_fields():
    assert parse_bike_data(pack("<HHh", 0x45, 120, -12)) == (True, {"cadence": 60, "power": -12})
    assert parse_bike_data(pack("<HH", 0, 0)) == (False, {"speed_kmh": 0})
    assert parse_bike_data(pack("<HHHh", 0x44, 0xFFFF, 0xFFFF, 32767)) == (
        False, {"speed_kmh": None, "cadence": None, "power": None})
    with pytest.raises(ValueError, match="flags"):
        parse_bike_data(bytes.fromhex("54 00 50 0A"))


def test_resistance_word_and_feature_flags():
    assert [resistance_command(level).hex() for level in (5, 10, 20, 5)] == [
        "043200", "046400", "04c800", "043200"]
    limits = parse_resistance_range(pack("<hhH", 10, 320, 10))
    assert limits.levels == tuple(range(1, 33))
    assert limits.clamp(-4) == 1 and limits.clamp(35) == 32
    assert parse_resistance_range(pack("<hhH", 1, 32, 1)) == limits
    assert parse_resistance_range(bytes([1, 32, 1])) == limits
    assert parse_resistance_range(pack("<hhH", 30, 150, 20)).levels == (3, 5, 7, 9, 11, 13, 15)
    with pytest.raises(ValueError):
        parse_resistance_range(pack("<hhH", 10, 320, 0))
    feat = parse_features(pack("<II", 1 << 14, 1 << 2))
    assert feat.power_measurement and feat.resistance_target and not feat.power_target
    assert parse_status(bytes.fromhex("07 c8 00")) == (7, 20.0)
    assert parse_status(b"\xff") == (255, None)


def test_heart_8_16_bit_contact_energy_and_rr():
    assert parse_heart_rate(bytes.fromhex("00 80")).bpm == 128
    data = parse_heart_rate(pack("<BHHHH", 0x1F, 300, 6, 512, 1024))
    assert (data.bpm, data.contact, data.energy_kj, data.rr_seconds) == (300, True, 6, (0.5, 1.0))
    assert parse_heart_rate(bytes.fromhex("04 80")).contact is False
    with pytest.raises(ValueError, match="RR"):
        parse_heart_rate(bytes.fromhex("10 70 00"))


async def test_control_serializes_and_ignores_unrelated_responses():
    async def write(packet):
        issued.append(packet)
        sent.set()
        if packet[0] == 0:
            control.indication(b"\x80\x00\x01")

    issued = []
    sent = asyncio.Event()
    control = ControlPoint(write)
    await control.acquire()
    sent.clear()
    async with asyncio.timeout(1):
        first = asyncio.create_task(control.set_resistance(5))
        await sent.wait()
        sent.clear()
        second = asyncio.create_task(control.set_resistance(10))
        await asyncio.sleep(0)
        control.indication(b"\x80\x00\x01")
        assert not first.done() and not second.done()
        assert len(issued) == 2
        control.indication(b"\x80\x04\x01")
        assert await first
        await sent.wait()
        assert len(issued) == 3
        control.indication(b"\x80\x04\x01")
        assert await second
    assert issued == [b"\x00", b"\x04\x32\x00", b"\x04\x64\x00"]


async def test_control_error_timeout_and_late_indication():
    async def write(packet):
        if packet[0] == 0:
            control.indication(b"\x80\x00\x01")
        elif packet[1] == 50:
            control.indication(b"\x80\x04\x04")

    control = ControlPoint(write, timeout=0.025)
    await control.acquire()
    with pytest.raises(CommandRejected, match="04"):
        await control.set_resistance(5)
    assert control.has_control
    with pytest.raises(ControlError, match="超时"):
        await control.set_resistance(10)
    control.indication(b"\x80\x04\x01")
    assert not control.has_control
    with pytest.raises(ControlError, match="权限"):
        await control.set_resistance(10)
