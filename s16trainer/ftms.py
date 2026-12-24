"""A serialized FTMS Control Point transaction on one GATT connection."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from .protocol import (
    REQUEST_CONTROL, parse_control_response, resistance_command,
)

log = logging.getLogger(__name__)


class ControlError(Exception):
    pass


class AcquireResponseTimeout(ControlError):
    pass


class CommandRejected(ControlError):
    def __init__(self, opcode: int, result: int):
        self.result = result
        label = {2: "不支持指令", 3: "参数无效", 4: "执行失败", 5: "没有控制权限"}
        super().__init__(f"FTMS {opcode:02x} 返回 {result:02x}（{label.get(result, '未知结果')}）")


class ControlPoint:
    def __init__(self, write: Callable[[bytes], Awaitable[None]], timeout: float = 4):
        self._write = write
        self._timeout = timeout
        self._lock = asyncio.Lock()
        self._pending: tuple[int, asyncio.Future[int]] | None = None
        self.lost = asyncio.Event()
        self.has_control = False

    def indication(self, data: bytes) -> None:
        log.info("FTMS indication %s", data.hex(" "))
        try:
            opcode, result = parse_control_response(data)
        except ValueError:
            log.warning("忽略格式无效的 FTMS 控制响应")
            return
        if self._pending is None or self._pending[0] != opcode:
            log.warning("忽略没有对应请求的 FTMS 响应 opcode=%02x", opcode)
            return
        future = self._pending[1]
        if not future.done():
            future.set_result(result)

    def invalidate(self) -> None:
        self.has_control = False
        self.lost.set()
        if self._pending and not self._pending[1].done():
            self._pending[1].set_result(5)

    async def acquire(self) -> None:
        await self._command(bytes([REQUEST_CONTROL]))

    async def set_resistance(self, level: int, guard: Callable[[], bool] | None = None) -> bool:
        return await self._command(resistance_command(level), guard)

    async def _command(self, packet: bytes, guard: Callable[[], bool] | None = None) -> bool:
        opcode = packet[0]
        async with self._lock:
            if self.lost.is_set() or (opcode != REQUEST_CONTROL and not self.has_control):
                raise ControlError("单车控制权限不可用")
            if guard is not None and not guard():
                return False
            future = asyncio.get_running_loop().create_future()
            self._pending = opcode, future
            try:
                log.info("FTMS write %s", packet.hex(" "))
                async with asyncio.timeout(self._timeout):
                    await self._write(packet)
                try:
                    result = await asyncio.wait_for(future, self._timeout)
                except TimeoutError as exc:
                    if opcode == REQUEST_CONTROL:
                        raise AcquireResponseTimeout("等待单车授予控制权") from exc
                    raise
                if self.lost.is_set():
                    raise ControlError("指令期间连接或控制权限已丢失")
                if result != 1:
                    if result == 5:
                        self.invalidate()
                    raise CommandRejected(opcode, result)
                if opcode == REQUEST_CONTROL:
                    self.has_control = True
                return True
            except TimeoutError as exc:
                # A late response cannot be correlated to another command
                # with the same opcode. Replace the GATT session before retrying.
                self.invalidate()
                raise ControlError("等待 FTMS 响应超时，正在重连") from exc
            except asyncio.CancelledError:
                self.invalidate()
                raise
            except ControlError:
                raise
            except Exception as exc:
                self.invalidate()
                raise ControlError(f"FTMS 写入失败，正在重连（{exc}）") from exc
            finally:
                self._pending = None
                if not future.done():
                    future.cancel()
