"""Bluetooth SIG FTMS and HRS wire formats used by the S16."""

from dataclasses import dataclass
from struct import pack, unpack


def uuid(number: str) -> str:
    return f"0000{number.lower()}-0000-1000-8000-00805f9b34fb"


FTMS = uuid("1826")
FEATURE = uuid("2acc")
BIKE_DATA = uuid("2ad2")
RESISTANCE_RANGE = uuid("2ad6")
POWER_RANGE = uuid("2ad8")
CONTROL_POINT = uuid("2ad9")
MACHINE_STATUS = uuid("2ada")
HRS = uuid("180d")
HEART_RATE = uuid("2a37")

REQUEST_CONTROL = 0x00
SET_RESISTANCE = 0x04
RESPONSE_CODE = 0x80
CONTROL_LOST = 0xFF
TARGET_RESISTANCE_CHANGED = 0x07
MACHINE_RESET = 0x01


@dataclass(frozen=True)
class Features:
    measurements: int
    targets: int

    @property
    def resistance_target(self) -> bool:
        return bool(self.targets & (1 << 2))

    @property
    def power_target(self) -> bool:
        return bool(self.targets & (1 << 3))

    @property
    def power_measurement(self) -> bool:
        return bool(self.measurements & (1 << 14))


def parse_features(data: bytes) -> Features:
    if len(data) != 8:
        raise ValueError("无效 FTMS Feature 长度")
    return Features(*unpack("<II", data))


@dataclass(frozen=True)
class ResistanceRange:
    levels: tuple[int, ...]

    def clamp(self, level: float) -> int:
        return min(self.levels, key=lambda valid: abs(valid - level))


def parse_resistance_range(data: bytes) -> ResistanceRange:
    if len(data) == 3:
        low, high, step = (level * 10 for level in data)
    elif len(data) == 6:
        low, high, step = unpack("<hhH", data)
    else:
        raise ValueError("无效 FTMS 阻力范围长度")
    # Also accept an exact whole-level encoding of the known S16 1–32 range.
    if (low, high, step) == (1, 32, 1):
        low, high, step = 10, 320, 10
    if step == 0 or low > high:
        raise ValueError("无效 FTMS 阻力范围")
    levels = tuple(level for level in range(1, 33)
                   if low <= level * 10 <= high and (level * 10 - low) % step == 0)
    if not levels:
        raise ValueError("设备范围内没有 S16 整数档")
    return ResistanceRange(levels)


def resistance_command(level: int) -> bytes:
    if not 1 <= level <= 32:
        raise ValueError("S16 档位须在 1–32")
    return pack("<Bh", SET_RESISTANCE, level * 10)


def parse_control_response(data: bytes) -> tuple[int, int]:
    if len(data) < 3 or data[0] != RESPONSE_CODE:
        raise ValueError("无效 FTMS 控制响应")
    return data[1], data[2]


def parse_status(data: bytes) -> tuple[int, float | None]:
    if not data:
        raise ValueError("空 FTMS 设备状态")
    if data[0] == TARGET_RESISTANCE_CHANGED:
        if len(data) != 3:
            raise ValueError("无效 FTMS 目标档位状态")
        return data[0], unpack("<h", data[1:])[0] / 10
    return data[0], None


def parse_bike_data(data: bytes) -> tuple[bool, dict[str, int | float | None]]:
    if len(data) < 2:
        raise ValueError("FTMS 骑行包缺少 flags")
    flags = int.from_bytes(data[:2], "little")
    more = bool(flags & 1)
    energy = 5 if flags & 0x100 else 0
    # Recognize signed 8-bit GSS resistance and the widely used legacy
    # 16-bit field by full packet length, including every flagged optional field.
    expected = (2 + (0 if more else 2) + energy
                + sum(n for bit, n in enumerate((2, 2, 2, 3, 2, 2, 2, 0, 1, 1, 2, 2), 1)
                      if flags & (1 << bit)))
    resistance_size = 2
    if flags & 0x20 and len(data) == expected - 1:
        resistance_size = 1
        expected -= 1
    if len(data) != expected:
        raise ValueError(f"FTMS 骑行包长度与 flags 不符，flags={flags:#06x}")
    offset = 2

    def take(size: int, signed: bool = False) -> int:
        nonlocal offset
        value = int.from_bytes(data[offset:offset + size], "little", signed=signed)
        offset += size
        return value

    def scaled(size: int, divisor: int) -> float | None:
        value = take(size)
        return None if value == (1 << (size * 8)) - 1 else value / divisor

    values: dict[str, int | float | None] = {}
    if not more:
        values["speed_kmh"] = scaled(2, 100)
    if flags & 0x02:
        take(2)  # average speed
    if flags & 0x04:
        values["cadence"] = scaled(2, 2)
    if flags & 0x08:
        take(2)  # average cadence
    if flags & 0x10:
        distance = take(3)
        values["distance"] = None if distance == 0xFFFFFF else distance
    if flags & 0x20:
        level = take(resistance_size, signed=True)
        values["resistance"] = level if 1 <= level <= 32 else None
    if flags & 0x40:
        power = take(2, signed=True)
        values["power"] = None if power in (-32768, 32767) else power
    return more, values


@dataclass(frozen=True)
class HeartRate:
    bpm: int
    rr_seconds: tuple[float, ...]
    contact: bool | None
    energy_kj: int | None


def parse_heart_rate(data: bytes) -> HeartRate:
    if len(data) < 2:
        raise ValueError("心率包过短")
    flags = data[0]
    hr_size = 2 if flags & 1 else 1
    energy_size = 2 if flags & 8 else 0
    header = 1 + hr_size + energy_size
    if len(data) < header:
        raise ValueError("心率包字段不完整")
    rr = data[header:]
    if (flags & 16 and (not rr or len(rr) % 2)) or (rr and not flags & 16):
        raise ValueError("无效 RR 间期长度")
    return HeartRate(
        int.from_bytes(data[1:1 + hr_size], "little"),
        tuple(int.from_bytes(rr[i:i + 2], "little") / 1024 for i in range(0, len(rr), 2)),
        bool(flags & 2) if flags & 4 else None,
        int.from_bytes(data[1 + hr_size:header], "little") if energy_size else None,
    )
