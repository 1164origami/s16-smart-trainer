"""Shared live-training entry point for the Qt app and simulated rides."""

from collections.abc import Callable
from dataclasses import asdict
import logging
from math import floor
from pathlib import Path
import time

from .bluetooth import Connections
from .control import MIN_COMMAND_INTERVAL, RIDE_CADENCE_MIN, PowerMap, limit_automatic
from .ftms import ControlError
from .recording import Journal, Sample
from .workouts import RideClock, Workout

log = logging.getLogger(__name__)
HANDS_FREE_TIMEOUT = 22.0
SINGLE_GEAR_CONFIRM_SECONDS = 4.0


class Trainer:
    def __init__(self, connections: Connections, data_dir: Path):
        self.connections = connections
        self.data_dir = data_dir
        self.workout: Workout | None = None
        self.clock: RideClock | None = None
        self.ftp = 220
        self.max_heart_rate = 0
        self.intensity = 100
        self.resistance = 5
        self.offset = 0
        self.mode = "manual"
        self.power_map: PowerMap | None = None
        self.feedback_enabled = False
        self.override = False
        self.busy = False
        self.control_message = ""
        self.command_message = ""
        self.hands_free = False
        self.handover = ""
        self._verified_gear = None
        self._gear_change_since = None
        self._shift_ack = None
        self._last_command = float("-inf")
        self._next_checkpoint = 0.0
        self._journal: Journal | None = None
        self.finished: Path | None = None
        self._distance_source = None
        self._distance_raw: float | None = None
        self._distance_sum = 0.0

    @property
    def active(self) -> bool:
        return self._journal is not None

    @property
    def mapping_available(self) -> bool:
        profile = self.power_map
        if profile is None or (profile.source == "mock") != self.connections.transport.simulated:
            return False
        bike = self.connections.bike.selection
        return profile.bike_address is None or (bike is not None and bike.address == profile.bike_address)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.override = False
        self.command_message = ""

    def hands_free_ready(self, now: float, since: float) -> bool:
        telemetry = self.connections.telemetry
        cadence = telemetry.bike_value("cadence", now)
        return (self.connections.can_control and cadence is not None and cadence >= RIDE_CADENCE_MIN
                and telemetry.bike["cadence"].when >= since
                and telemetry.bike_value("resistance", now) is not None)

    def start(self, output: Path, unix_start: float | None = None, *, hands_free=False) -> Sample | None:
        if self.active:
            raise ValueError("已有训练正在记录")
        now = self.connections.now()
        self.clock = RideClock(self.workout, now)
        self.finished = None
        self.override = False
        self.command_message = ""
        self.control_message = ""
        self.hands_free = hands_free
        self.handover = ""
        self._shift_ack = None
        self._verified_gear = None
        self._gear_change_since = None
        if hands_free:
            if self.hands_free_ready(now, now - HANDS_FREE_TIMEOUT):
                self._verified_gear = self.connections.telemetry.bike_value("resistance", now)
            else:
                self._hand_over("起步时未取得控制权限或实车踏频、档位")
            log.info("踩踏启动 %s · %s", self.workout.name if self.workout else "自由骑",
                     "课程阻力" if not self.handover else "车端旋钮")
        self._distance_raw = None
        self._distance_source = None
        self._distance_sum = 0.0
        self._next_checkpoint = now
        self._journal = Journal(
            self.data_dir / "pending",
            start=time.time() if unix_start is None else unix_start,
            metadata={
                "output": str(output.absolute()),
                "workout": asdict(self.workout) if self.workout else None,
                "ftp": self.ftp,
                "max_heart_rate": self.max_heart_rate,
                "initial_intensity": self.intensity,
                "initial_control_mode": self.mode,
                "hands_free": hands_free,
                "simulated": self.connections.transport.simulated,
                "bike_address": self.connections.bike.selection.address if self.connections.bike.selection else None,
            },
        )
        return self.tick(now)

    def target(self, now: float) -> int | None:
        if self.clock and self.active and self.clock.stage:
            return self.clock.stage.watts(self.clock.stage_time(now), self.ftp, self.intensity)
        return None

    def reference_power(self, stage) -> int | None:
        if (stage is None or stage.resistance is None or stage.cadence is None
                or not self.mapping_available or self.mode != "resistance"):
            return None
        rpm = sum(stage.cadence) / 2
        watts = self.power_map.power(self.preset_gear(stage.resistance), rpm)
        return round(watts) if watts is not None else None

    def power(self, now: float) -> tuple[int | None, str | None, str | None]:
        telemetry = self.connections.telemetry
        real = telemetry.bike_value("power", now)
        simulated = self.connections.transport.simulated
        profile = self.power_map
        use_hr_map = self.mapping_available and profile.source == "hr_estimate"
        if real is not None and not use_hr_map:
            return int(real), "mock_ftms" if simulated else "ftms", None
        if self.mapping_available:
            rpm = telemetry.bike_value("cadence", now)
            level = telemetry.bike_value("resistance", now)
            if rpm is not None and level is not None:
                value = profile.power(int(level), rpm)
                if value is not None:
                    source = "hr_estimated" if use_hr_map else "mock_estimated" if simulated else "estimated"
                    return round(value), source, profile.version
        return None, None, None

    def _distance(self, now: float) -> float | None:
        raw = self.connections.telemetry.bike_value("distance", now)
        if raw is None:
            self._distance_raw = None
            return None
        source = self.connections.bike.client
        if self._distance_raw is not None and source is self._distance_source and raw >= self._distance_raw:
            self._distance_sum += raw - self._distance_raw
        self._distance_source = source
        self._distance_raw = raw
        return self._distance_sum

    def _sample(self, now: float) -> Sample:
        clock = self.clock
        bike = self.connections.bike
        telemetry = self.connections.telemetry
        hr = telemetry.heart_value(now)
        level = telemetry.bike_value("resistance", now)
        power, source, version = self.power(now)

        def received(key):
            if telemetry.bike_value(key, now) is not None:
                return telemetry.bike[key].when - clock.begin

        return Sample(
            elapsed=clock.elapsed(now), timer=clock.timer(now), stage_index=clock.index,
            stage=clock.stage.name if clock.stage else "自由骑", target_w=self.target(now), ftp=self.ftp,
            reference_w=self.reference_power(clock.stage) if self.target(now) is None else None,
            intensity=self.intensity, cadence=telemetry.bike_value("cadence", now),
            heart_rate=hr.bpm if hr else None, rr_seconds=hr.rr_seconds if hr else (),
            power=power, power_source=source, calibration_version=version,
            speed_kmh=telemetry.bike_value("speed_kmh", now), distance_m=self._distance(now),
            resistance=int(level) if level is not None else None,
            acknowledged_resistance=int(bike.ack.value) if bike.ack else None,
            device_target_resistance=bike.target_status.value if bike.target_status else None,
            desired_resistance=(self.course_gear() if self.hands_free else self._goal(now)[0]),
            control_mode="knob" if self.handover else "override" if self.override else self.mode,
            ftms_cadence_received_s=received("cadence"), ftms_resistance_received_s=received("resistance"),
            ftms_power_received_s=received("power"),
            ftms_power_w=telemetry.bike_value("power", now),
        )

    def tick(self, now: float | None = None) -> Sample | None:
        if not self.active:
            return None
        now = self.connections.now() if now is None else now
        clock = self.clock
        clock.advance(now)
        if clock.end is not None:
            self._checkpoint(now, sync=True)
            return None
        self._verify_shift(now)
        if now + 1e-9 >= self._next_checkpoint:
            self._next_checkpoint = clock.begin + floor(max(0, now - clock.begin) + 1e-9) + 1
            sample = self._sample(now) if clock.running else None
            self._checkpoint(now, sample)
            return sample
        return None

    def _checkpoint(self, now: float, sample: Sample | None = None, sync=False) -> None:
        self._journal.checkpoint(self.clock, now, sample, sync)
        if self.clock.end is not None:
            self.finished = self._journal.path
            self._journal.close()
            self._journal = None

    def toggle_pause(self) -> None:
        if self.active:
            now = self.connections.now()
            if self.clock.running:
                self.clock.pause(now)
                self._distance_raw = None
            else:
                self.clock.resume(now)
            self._checkpoint(now, sync=True)

    def skip(self) -> None:
        if self.active:
            now = self.connections.now()
            self.clock.skip(now)
            self._checkpoint(now, sync=True)

    def stop(self) -> None:
        if self.active:
            now = self.connections.now()
            self.clock.advance(now)
            self.clock.finish(now)
            self._checkpoint(now, sync=True)

    def close_journal(self) -> None:
        if self._journal:
            try:
                self._journal.close()
            finally:
                self._journal = None

    def course_gear(self) -> int | None:
        stage = self.clock.stage if self.clock else None
        return self.stage_gear(stage)

    def stage_gear(self, stage) -> int | None:
        if stage and stage.start_ftp is None and stage.resistance is None:
            return None
        preset = stage.resistance if stage and stage.resistance is not None else self.resistance
        return self.preset_gear(preset)

    def preset_gear(self, preset: int) -> int:
        desired = preset + self.offset
        limits = self.connections.bike.limits
        return limits.clamp(desired) if limits else min(32, max(1, desired))

    def _hand_over(self, reason: str) -> None:
        if not self.handover:
            self.handover = reason
            log.warning("转车端旋钮: %s", reason)

    def can_resume_automatic(self, now: float) -> bool:
        return (self.active and self.clock.running and not self.busy and self.mode != "manual"
                and (bool(self.handover) or self.override)
                and self.hands_free_ready(now, now - HANDS_FREE_TIMEOUT))

    def resume_automatic(self) -> bool:
        now = self.connections.now()
        if not self.can_resume_automatic(now):
            return False
        self._verified_gear = self.connections.telemetry.bike_value("resistance", now)
        self._gear_change_since = self._shift_ack = None
        self._last_command = now
        self.handover = self.command_message = ""
        self.override = False
        log.info("用户恢复自动控制 · 车端 %s 档", self._verified_gear)
        return True

    def _verify_shift(self, now: float) -> None:
        if not self.hands_free or self.handover or self.busy or not self.active or not self.clock.running:
            return
        telemetry = self.connections.telemetry
        if not self.connections.can_control:
            self._hand_over("连接或控制权限中断")
        elif (cadence := telemetry.bike.get("cadence")) is None or now - cadence.when >= HANDS_FREE_TIMEOUT:
            self._hand_over("长时间没有新的踏频回报")
        elif (ack := self._shift_ack) is not None:
            gear = telemetry.bike.get("resistance")
            if gear and gear.when >= ack.when and gear.value == ack.value:
                self._verified_gear = gear.value
                self._shift_ack = None
                log.info("车端回读确认 %s 档", gear.value)
            elif now - ack.when >= HANDS_FREE_TIMEOUT:
                self._hand_over(f"指令确认后未收到对应的 {ack.value} 档车端回报")
        else:
            gear = telemetry.bike.get("resistance")
            if gear is None or now - gear.when >= HANDS_FREE_TIMEOUT:
                self._hand_over("长时间没有新的档位回报")
            elif telemetry.bike_value("resistance", now) is not None and gear.value != self._verified_gear:
                if self._gear_change_since is None:
                    self._gear_change_since = gear.when
                if (abs(gear.value - self._verified_gear) > 1
                        or gear.when - self._gear_change_since >= SINGLE_GEAR_CONFIRM_SECONDS):
                    self._hand_over("车端档位发生了非课程指令的变化")
            else:
                self._gear_change_since = None

    def _goal(self, now: float) -> tuple[int | None, str]:
        link = self.connections.bike
        if not self.active or not self.clock.running:
            return None, ""
        if self.handover:
            return None, f"用车端旋钮 · {self.handover}"
        if self.override:
            return None, "手动覆盖"
        if self.mode == "manual":
            return None, "手动模式"
        if not self.connections.can_control or link.limits is None:
            return None, "等待单车连接及控制权限"
        if self.mode == "resistance":
            level = self.course_gear()
            if level is None:
                return None, "自由骑 · 保持阻力"
            return level, f"课程目标 {level} 档"
        profile = self.power_map
        if not self.mapping_available:
            return None, "功率映射需要标定，可选择「课程阻力」按预设换档"
        if (target := self.target(now)) is None:
            return None, "当前阶段无功率目标"
        if (cadence := self.connections.telemetry.bike_value("cadence", now)) is None:
            return None, "等待实时踏频"
        reference = self.connections.resistance_reference(now)
        choice, status = profile.lookup(target, cadence, link.limits.levels, reference)
        telemetry = self.connections.telemetry
        if self.feedback_enabled and profile.feedback_ok and choice is not None:
            observed = telemetry.bike_value("resistance", now)
            measured = telemetry.bike_value("power", now)
            if observed is None or measured is None or measured < 0:
                return None, "等待实时功率和回报档位，暂停反馈调档"
            if (status == "功率查表控制" and now - self._last_command >= MIN_COMMAND_INTERVAL
                    and telemetry.bike["power"].when >= self._last_command):
                return profile.correct(target, int(measured), cadence, reference, choice, link.limits.levels)
        return choice, status

    def _propose(self, now: float) -> int | None:
        self._verify_shift(now)
        desired, self.control_message = self._goal(now)
        if desired is None:
            return None
        step, hold = self._bound(desired, now)
        if hold:
            self.control_message = f"{self.control_message} · {hold}"
        return step

    def _bound(self, desired: int, now: float) -> tuple[int | None, str]:
        limits = self.connections.bike.limits
        if not self.connections.can_control or limits is None:
            return None, "等待控制权限"
        telemetry = self.connections.telemetry
        cadence = telemetry.bike_value("cadence", now)
        if self.active and self.hands_free:
            if self._shift_ack is not None:
                return None, f"等车端回读 {self._shift_ack.value} 档"
            if telemetry.bike_value("resistance", now) != self._verified_gear:
                return None, "等待确认当前车端档位，暂缓换档"
        if ((cadence is None or cadence < RIDE_CADENCE_MIN)
                and telemetry.bike_value("resistance", now) is None):
            return None, "踏频或回报档位不明，保持阻力"
        return limit_automatic(
            limits.clamp(desired), self.connections.resistance_reference(now),
            cadence,
            limits.levels, now - self._last_command,
        )

    async def apply_calibration(self, level: int, current: Callable[[], bool]) -> int | None:
        if self.active or self.busy or not current():
            return None
        step, _ = self._bound(level, self.connections.now())
        if step is None:
            return None

        def still_valid() -> bool:
            now = self.connections.now()
            if self.active or not current() or self._bound(level, now)[0] != step:
                return False
            self._last_command = now
            return True

        return await self._send(step, still_valid)

    async def apply_automatic(self) -> int | None:
        if self.busy:
            return None
        now = self.connections.now()
        if (step := self._propose(now)) is None:
            return None

        def still_valid() -> bool:
            now = self.connections.now()
            if self._propose(now) != step:
                return False
            self._last_command = now
            return True

        return await self._send(step, still_valid, verify=self.hands_free)

    async def manual_apply(self, level: int) -> int | None:
        if self.busy:
            return None
        if self.active and self.mode != "manual":
            self.override = True
        self._last_command = self.connections.now()
        return await self._send(level)

    async def _send(self, level, guard=None, *, verify=False) -> int | None:
        self.busy = True
        self.command_message = f"发送 {level} 档，等待 FTMS 响应"
        try:
            confirmed = await self.connections.set_resistance(level, guard)
            if verify and confirmed is not None:
                self._shift_ack = self.connections.bike.ack
            self.command_message = f"FTMS 已确认 {confirmed} 档" if confirmed is not None else ""
            return confirmed
        except ControlError as exc:
            self.command_message = str(exc)
            if verify and self.active:
                self._hand_over(self.command_message)
            log.warning("阻力请求 %s: %s", level, exc)
            return None
        finally:
            self.busy = False
