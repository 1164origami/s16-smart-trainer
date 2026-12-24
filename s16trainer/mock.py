"""Simulated GATT devices using the same connections and codecs as hardware."""

import asyncio
from math import sin
from struct import pack, unpack
import time

from .bluetooth import Device, Identity
from .protocol import (
    BIKE_DATA, CONTROL_LOST, CONTROL_POINT, FEATURE, FTMS, HEART_RATE, HRS,
    MACHINE_STATUS, POWER_RANGE, REQUEST_CONTROL, RESISTANCE_RANGE, SET_RESISTANCE,
)

MOCK_BIKE = Identity("MRK-S16 模拟单车", "MOCK-BIKE")
MOCK_HR = Identity("模拟心率带", "MOCK-HR")


def synthetic_power(level: int, cadence: float) -> float:
    return level * 12 * (cadence / 85) ** 1.45


class MockTransport:
    simulated = True

    def __init__(self, now=time.monotonic, auto_emit=True):
        self.now = now
        self.auto_emit = auto_emit
        self.available = {MOCK_BIKE.address, MOCK_HR.address}
        self.clients: dict[str, MockClient] = {}
        self.writes: list[bytes] = []
        self.level = 5
        self.cadence: float | None = None
        self.send_power = True
        self.power_factor = 1.0
        self.send_distance = True
        self.silence_opcode: int | None = None
        self.reject_opcode: int | None = None
        self._distance = 0.0
        self._last_emit: float | None = None

    async def discover(self, seconds: float) -> list[Device]:
        await asyncio.sleep(0)
        return [Device(dev, (service,), None) for dev, service in ((MOCK_BIKE, FTMS), (MOCK_HR, HRS))
                if dev.address in self.available]

    def client(self, device: Device, disconnected):
        client = MockClient(self, device.identity, disconnected)
        self.clients[device.identity.address] = client
        return client

    async def drop(self, identity: Identity) -> None:
        self.available.discard(identity.address)
        client = self.clients.get(identity.address)
        if client:
            await client.disconnect()

    def lose_control(self) -> None:
        self.clients[MOCK_BIKE.address].emit(MACHINE_STATUS, bytes([CONTROL_LOST]))

    def emit(self) -> None:
        now = self.now()
        rpm = self.cadence if self.cadence is not None else 85 + 4 * sin(now / 14)
        speed = rpm * 0.32
        power = round(synthetic_power(self.level, rpm) * self.power_factor)
        if self._last_emit is not None:
            self._distance += speed / 3.6 * (now - self._last_emit)
        self._last_emit = now
        flags = 0x24 | (0x10 if self.send_distance else 0) | (0x40 if self.send_power else 0)
        packet = pack("<HHH", flags, round(speed * 100), round(rpm * 2))
        if self.send_distance:
            packet += int(self._distance).to_bytes(3, "little")
        packet += pack("<h", self.level)
        if self.send_power:
            packet += pack("<h", power)
        bike = self.clients.get(MOCK_BIKE.address)
        if bike:
            bike.emit(BIKE_DATA, packet)
        hr = self.clients.get(MOCK_HR.address)
        if hr:
            bpm = min(195, round(106 + self.level * 2.1 + 7 * sin(now / 27)))
            hr.emit(HEART_RATE, pack("<BBH", 0x16, bpm, round(60 * 1024 / bpm)))


class MockClient:
    def __init__(self, device: MockTransport, identity: Identity, disconnected):
        self.transport = device
        self.identity = identity
        self.disconnected = disconnected
        self.callbacks: dict = {}
        self.is_connected = False
        self.services = self
        self.task: asyncio.Task | None = None
        self.control = False

    def get_service(self, uuid: str):
        supported = FTMS if self.identity == MOCK_BIKE else HRS
        return supported if uuid == supported else None

    async def connect(self) -> None:
        if self.identity.address not in self.transport.available:
            raise RuntimeError("模拟设备不在线")
        self.is_connected = True
        if self.transport.auto_emit and self.identity == MOCK_BIKE:
            self.task = asyncio.create_task(self._notifications())
        # HR continues to send even if the bike is gone.
        if self.transport.auto_emit and self.identity == MOCK_HR:
            self.task = asyncio.create_task(self._notifications())

    async def _notifications(self) -> None:
        while self.is_connected:
            await asyncio.sleep(0.5)
            self.transport.emit()

    async def disconnect(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        if self.is_connected:
            self.is_connected = False
            self.disconnected(self)

    async def start_notify(self, uuid, callback, **kwargs) -> None:
        if uuid == CONTROL_POINT:
            assert kwargs.get("force_indicate")
        self.callbacks[uuid] = callback

    def emit(self, uuid: str, packet: bytes) -> None:
        if self.is_connected and uuid in self.callbacks:
            self.callbacks[uuid](uuid, packet)

    async def read_gatt_char(self, uuid: str) -> bytes:
        return {
            FEATURE: pack("<II", (1 << 1) | (1 << 2) | (1 << 7) | (1 << 14), 1 << 2),
            RESISTANCE_RANGE: pack("<hhH", 10, 320, 10),
            POWER_RANGE: pack("<hhH", 0, 1000, 1),
        }[uuid]

    async def write_gatt_char(self, uuid, packet, *, response) -> None:
        assert uuid == CONTROL_POINT and response
        self.transport.writes.append(bytes(packet))
        opcode = packet[0]
        await asyncio.sleep(0)
        if not self.is_connected:
            raise RuntimeError("模拟 GATT 断开")
        if opcode == self.transport.silence_opcode:
            return
        result = 1
        level = None
        if opcode == self.transport.reject_opcode:
            result = 4
        elif opcode == REQUEST_CONTROL:
            self.control = True
        elif not self.control:
            result = 5
        elif opcode == SET_RESISTANCE:
            tenths = unpack("<h", packet[1:])[0]
            if tenths % 10 or not 10 <= tenths <= 320:
                result = 3
            else:
                level = tenths // 10
        else:
            result = 2
        self.emit(CONTROL_POINT, bytes([0x80, opcode, result]))
        if level is not None:
            self.transport.level = level
            self.emit(MACHINE_STATUS, pack("<Bh", 0x07, level * 10))
