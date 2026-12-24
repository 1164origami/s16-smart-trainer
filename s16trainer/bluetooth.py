"""Concurrent FTMS and HRS connections with rediscovery."""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from bleak import BleakClient, BleakScanner

from .ftms import AcquireResponseTimeout, ControlError, ControlPoint
from .protocol import (
    BIKE_DATA, CONTROL_LOST, CONTROL_POINT, FEATURE, FTMS, HEART_RATE, HRS,
    MACHINE_RESET, MACHINE_STATUS, RESISTANCE_RANGE, Features, HeartRate,
    ResistanceRange, parse_bike_data, parse_features, parse_heart_rate,
    parse_resistance_range, parse_status,
)

log = logging.getLogger(__name__)
DATA_TIMEOUT = 3.0
S16_NAME = "MRK-S16"


@dataclass(frozen=True)
class Identity:
    name: str
    address: str


@dataclass(frozen=True)
class Device:
    identity: Identity
    uuids: tuple[str, ...]
    native: object

    def matches(self, role: str) -> bool:
        if role == "bike":
            return FTMS in self.uuids or self.identity.name.upper().startswith(S16_NAME)
        return HRS in self.uuids


@dataclass(frozen=True)
class Measurement:
    value: int | float
    when: float


class Telemetry:
    def __init__(self):
        self.bike: dict[str, Measurement] = {}
        self.heart: tuple[HeartRate, float] | None = None

    def bike_value(self, name: str, now: float) -> int | float | None:
        sample = self.bike.get(name)
        return sample.value if sample and 0 <= now - sample.when <= DATA_TIMEOUT else None

    def heart_value(self, now: float) -> HeartRate | None:
        if self.heart:
            data, when = self.heart
            if 0 <= now - when <= DATA_TIMEOUT and data.contact is not False and data.bpm > 0:
                return data
        return None

    def receive_bike(self, values: dict, now: float) -> None:
        for name, value in values.items():
            if value is None:
                self.bike.pop(name, None)
            else:
                self.bike[name] = Measurement(value, now)


class BleakTransport:
    simulated = False

    async def discover(self, seconds: float) -> list[Device]:
        found = await BleakScanner.discover(timeout=seconds, return_adv=True)
        return [
            Device(Identity(ad.local_name or dev.name or "未命名设备", dev.address),
                   tuple(uuid.lower() for uuid in ad.service_uuids), dev)
            for dev, ad in found.values()
        ]

    def client(self, device: Device, disconnected: Callable):
        return BleakClient(device.native, disconnected_callback=disconnected,
                           timeout=12, winrt={"use_cached_services": False})


@dataclass
class Link:
    selection: Identity | None = None
    status: str = "未连接"
    task: asyncio.Task | None = None
    client: object = None
    control: ControlPoint | None = None
    features: Features | None = None
    limits: ResistanceRange | None = None
    connected: bool = False
    ack: Measurement | None = None
    target_status: Measurement | None = None
    drop: asyncio.Event = field(default_factory=asyncio.Event)
    error: str = ""


class Connections:
    def __init__(self, transport, *, now=time.monotonic, scan_time=4.0, retry_delay=3.0,
                 control_timeout=4.0):
        self.transport = transport
        self.now = now
        self.scan_time = scan_time
        self.retry_delay = retry_delay
        self.control_timeout = control_timeout
        self.telemetry = Telemetry()
        self.links = {"bike": Link(), "hr": Link()}
        self._role_locks = {role: asyncio.Lock() for role in self.links}
        self._scan_lock = asyncio.Lock()
        self._found: list[Device] = []
        self._last_scan = float("-inf")

    @property
    def bike(self) -> Link:
        return self.links["bike"]

    @property
    def hr(self) -> Link:
        return self.links["hr"]

    @property
    def can_control(self) -> bool:
        link = self.bike
        return bool(link.connected and link.limits and link.control and link.control.has_control)

    async def scan(self, *, refresh=False) -> list[Device]:
        started = self.now()
        async with self._scan_lock:
            if self.now() - self._last_scan > 2 or (refresh and self._last_scan < started):
                self._found = await self.transport.discover(self.scan_time)
                self._last_scan = self.now()
                log.info("扫描到 %d 个 BLE 广播，FTMS/S16 %d，HRS %d", len(self._found),
                         sum(dev.matches("bike") for dev in self._found),
                         sum(dev.matches("hr") for dev in self._found))
            return self._found.copy()

    async def select(self, role: str, identity: Identity) -> None:
        async with self._role_locks[role]:
            await self._disconnect(role)
            link = self.links[role]
            link.selection = identity
            link.status = f"搜索 {identity.name}"
            link.task = asyncio.create_task(self._maintain(role, link, identity))

    async def disconnect(self, role: str) -> None:
        async with self._role_locks[role]:
            await self._disconnect(role)

    async def _disconnect(self, role: str) -> None:
        link = self.links[role]
        if link.task:
            link.task.cancel()
            try:
                await link.task
            except asyncio.CancelledError:
                pass
        link.task = None
        link.selection = None
        link.status = "未连接"
        link.error = ""

    async def close(self) -> None:
        await asyncio.gather(*(self.disconnect(role) for role in self.links))

    @staticmethod
    def _find(found: list[Device], role: str, identity: Identity) -> Device:
        for device in found:
            if device.identity.address == identity.address:
                return device
        named = [dev for dev in found if dev.matches(role)
                 and dev.identity.name == identity.name and identity.name != "未命名设备"]
        if len(named) == 1:
            return named[0]
        if len(named) > 1:
            raise ControlError("发现多个同名设备，请重新扫描后选定")
        raise ControlError(f"未发现 {identity.name} 广播")

    def _clear_link(self, role: str, link: Link) -> None:
        link.connected = False
        if link.control:
            link.control.invalidate()
        link.ack = link.target_status = None
        if role == "bike":
            self.telemetry.bike.clear()
        else:
            self.telemetry.heart = None

    async def _maintain(self, role: str, link: Link, identity: Identity) -> None:
        while True:
            try:
                link.status = f"搜索 {identity.name}"
                dev = self._find(await self.scan(), role, link.selection or identity)
                link.selection = dev.identity
                link.status = f"连接 {dev.identity.name}"
                link.drop.clear()

                def dropped(client) -> None:
                    if link.client is client:
                        self._clear_link(role, link)
                        link.drop.set()
                        link.status = "连接中断，正在重连"
                        log.warning("%s disconnected", role)

                client = self.transport.client(dev, dropped)
                link.client = client
                async with asyncio.timeout(18):
                    await client.connect()
                    if role == "bike":
                        await self._setup_bike(client, link)
                    else:
                        await self._setup_hr(client, link)
                if link.drop.is_set() or not client.is_connected:
                    raise ControlError("订阅期间设备断开")
                link.connected = True
                link.error = ""
                link.status = f"已连接 · {dev.identity.name}"
                log.info("%s connected %s", role, dev.identity.name)
                if link.control:
                    while not link.control.lost.is_set():
                        try:
                            await link.control.acquire()
                            link.status = f"已连接 · {dev.identity.name}"
                            break
                        except AcquireResponseTimeout:
                            link.status = "骑行数据已连接 · 等待自动控制"
                            log.warning("控制请求未获回执，保留连接和骑行数据")
                            try:
                                await asyncio.wait_for(link.control.lost.wait(), self.control_timeout)
                            except TimeoutError:
                                pass
                    await link.control.lost.wait()
                    if not link.drop.is_set():
                        raise ControlError("控制会话已失效")
                else:
                    await link.drop.wait()
                raise ControlError("设备断开")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                link.error = str(exc) or type(exc).__name__
                link.status = f"等待重连 · {link.error}"
                log.warning("%s reconnect: %s", role, link.error)
            finally:
                self._clear_link(role, link)
                client, link.client = link.client, None
                link.control = link.features = link.limits = None
                if client is not None:
                    try:
                        async with asyncio.timeout(5):
                            await client.disconnect()
                    except Exception:
                        log.warning("关闭 %s 连接失败", role, exc_info=True)
            await asyncio.sleep(self.retry_delay)

    async def _setup_bike(self, client, link: Link) -> None:
        service = client.services.get_service(FTMS)
        if service is None:
            raise ControlError("未发现 FTMS 服务")
        feature = await client.read_gatt_char(FEATURE)
        link.features = parse_features(feature)
        log.info("FTMS features raw=%s", bytes(feature).hex(" "))
        if link.features.resistance_target:
            raw = await client.read_gatt_char(RESISTANCE_RANGE)
            link.limits = parse_resistance_range(raw)
            log.info("FTMS resistance range raw=%s levels=%s", bytes(raw).hex(" "), link.limits.levels)
        previous = None
        first_data = True

        def bike_data(_, data):
            nonlocal previous, first_data
            if link.client is not client or link.drop.is_set():
                return
            try:
                _, values = parse_bike_data(bytes(data))
            except ValueError as exc:
                log.warning("%s raw=%s", exc, bytes(data).hex(" "))
                return
            if first_data:
                log.info("FTMS riding data raw=%s fields=%s", bytes(data).hex(" "), tuple(values))
                first_data = False
            if "resistance" in values and values["resistance"] != previous:
                previous = values["resistance"]
                log.info("FTMS measured resistance %s", previous)
            self.telemetry.receive_bike(values, self.now())

        def status(_, data):
            if link.client is not client or link.drop.is_set():
                return
            log.info("FTMS status %s", bytes(data).hex(" "))
            try:
                code, level = parse_status(bytes(data))
            except ValueError as exc:
                log.warning("%s", exc)
                return
            if code in (CONTROL_LOST, MACHINE_RESET) and link.control:
                link.control.invalidate()
                link.ack = link.target_status = None
            elif level is not None and link.limits and level in link.limits.levels:
                link.target_status = Measurement(level, self.now())

        await client.start_notify(BIKE_DATA, bike_data)
        await client.start_notify(MACHINE_STATUS, status)
        if link.features.resistance_target:
            async def write(packet: bytes) -> None:
                await client.write_gatt_char(CONTROL_POINT, packet, response=True)

            cp = ControlPoint(write, self.control_timeout)
            link.control = cp

            def indicated(_, data):
                if link.client is client and not link.drop.is_set():
                    cp.indication(bytes(data))

            await client.start_notify(CONTROL_POINT, indicated, force_indicate=True)

    async def _setup_hr(self, client, link: Link) -> None:
        if client.services.get_service(HRS) is None:
            raise ControlError("未发现标准 Heart Rate Service")

        def heart_rate(_, data):
            if link.client is not client or link.drop.is_set():
                return
            try:
                self.telemetry.heart = parse_heart_rate(bytes(data)), self.now()
            except ValueError as exc:
                log.warning("心率通知被忽略：%s", exc)

        await client.start_notify(HEART_RATE, heart_rate)

    def resistance_reference(self, now: float) -> int | None:
        observed = self.telemetry.bike_value("resistance", now)
        if observed is not None:
            return int(observed)
        latest = max((s for s in (self.bike.ack, self.bike.target_status) if s is not None),
                     key=lambda s: s.when, default=None)
        return int(latest.value) if latest else None

    async def set_resistance(self, level: int, guard=None) -> int | None:
        link = self.bike
        cp, limits = link.control, link.limits
        if not self.can_control or cp is None or limits is None:
            raise ControlError("单车当前不可控")
        target = limits.clamp(level)
        if not await cp.set_resistance(target, guard):
            return None
        if link.control is not cp or not self.can_control:
            raise ControlError("收到响应后控制会话已失效")
        link.ack = Measurement(target, self.now())
        return target
