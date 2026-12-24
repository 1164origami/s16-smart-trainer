"""Import cycle workouts and execute them against a monotonic clock."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException


@dataclass(frozen=True)
class Stage:
    name: str
    seconds: float
    start_ftp: float | None = None
    end_ftp: float | None = None
    cadence: tuple[int, int] | None = None
    resistance: int | None = None
    cues: tuple[tuple[float, str], ...] = ()

    def watts(self, stage_seconds: float, ftp: int, intensity: int) -> int | None:
        if self.start_ftp is None or self.end_ftp is None:
            return None
        fraction = min(1.0, max(0.0, stage_seconds / self.seconds))
        percent = self.start_ftp + (self.end_ftp - self.start_ftp) * fraction
        return round(percent * ftp * intensity / 100)


@dataclass(frozen=True)
class Workout:
    name: str
    stages: tuple[Stage, ...]
    warnings: tuple[str, ...] = ()

    @property
    def seconds(self) -> float:
        return sum(stage.seconds for stage in self.stages)


def read_workout_file(path: Path) -> bytes:
    with path.open("rb") as file:
        data = file.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("ZWO 文件超过 2 MB")
    return data


def load_workout(path: Path) -> Workout:
    return parse_workout(read_workout_file(path), path.stem)


def parse_workout(data: bytes, fallback_name: str = "骑行课程") -> Workout:
    try:
        root = ElementTree.fromstring(data)
    except (ParseError, DefusedXmlException) as exc:
        raise ValueError(f"无法读取 ZWO 文件（{exc}）") from exc

    def tag(element):
        return element.tag.rsplit("}", 1)[-1]

    workout = next((node for node in root if tag(node) == "workout"), None)
    if tag(root) != "workout_file" or workout is None:
        raise ValueError("ZWO 缺少 workout_file / workout 元素")
    metadata = {tag(node): (node.text or "").strip() for node in root if node is not workout}
    if metadata.get("sportType", "bike").lower() not in ("", "bike", "cycling"):
        raise ValueError("请选择骑行 ZWO 课程")
    names = {"Warmup": "热身", "Cooldown": "冷身", "SteadyState": "稳态",
             "Ramp": "渐变", "FreeRide": "自由骑", "IntervalsT": "间歇"}
    unknown = sorted({tag(node) for node in workout
                      if tag(node) not in names and tag(node).lower() != "textevent"})
    if unknown:
        raise ValueError("课程含不支持的训练阶段 " + "、".join(unknown))

    stages: list[Stage] = []
    warnings: set[str] = set()

    def number(attrs, key, low, high, default=None, integer=False):
        if key not in attrs:
            if default is not None:
                return default
            raise ValueError(f"缺少 {key}")
        try:
            value = float(attrs[key])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{key} 不是数字") from exc
        if not isfinite(value) or not low <= value <= high or (integer and not value.is_integer()):
            raise ValueError(f"{key} 超出有效范围 {low}–{high}")
        return int(value) if integer else value

    def cadence(attrs, *keys):
        for key in keys:
            if key in attrs:
                target = number(attrs, key, 0, 254, integer=True)
                return (target, target) if target else None
        if keys == ("Cadence",) and ("CadenceLow" in attrs or "CadenceHigh" in attrs):
            low = number(attrs, "CadenceLow", 0, 254, default=0, integer=True)
            high = number(attrs, "CadenceHigh", 0, 254, default=0, integer=True)
            return (min(low, high), max(low, high)) if low and high else ((low or high),) * 2
        return None

    def resistance(attrs, key):
        return number(attrs, key, 1, 32, integer=True) if key in attrs else None

    for index, node in enumerate(workout, 1):
        kind, attrs = tag(node), node.attrib
        if kind.lower() == "textevent":
            warnings.add("课程级文字提示未导入")
            continue
        try:
            if attrs.get("units", "%").strip().lower() not in ("", "%", "ftp", "percent"):
                raise ValueError("功率单位须为 FTP 比例")
            special = {"ramptest", "ftptest", "forced_performance_test", "endatroadtime",
                       "failthresholdduration", "neverfails"}
            if any(key.lower() in special for key in attrs):
                warnings.add("FTP 测试或路程触发逻辑未执行，按文件中的固定时长骑行")
            if kind == "IntervalsT":
                count = number(attrs, "Repeat", 1, 500, integer=True)
                on = number(attrs, "OnDuration", 0.1, 86_400)
                off = number(attrs, "OffDuration", 0, 86_400)
                on_power = number(attrs, "OnPower", 0, 5)
                off_power = number(attrs, "OffPower", 0, 5, default=0) if not off else number(attrs, "OffPower", 0, 5)
                on_cadence = cadence(attrs, "Cadence")
                off_cadence = cadence(attrs, "CadenceResting", "CadenceRest")
                for rep in range(1, count + 1):
                    stages.append(Stage(f"间歇 {rep}/{count}", on, on_power, on_power,
                                        on_cadence, resistance(attrs, "ResistanceOn")))
                    if off:
                        stages.append(Stage(f"恢复 {rep}/{count}", off, off_power, off_power,
                                            off_cadence, resistance(attrs, "ResistanceOff")))
                if len(node):
                    warnings.add("间歇组内的文字提示或附加元素未导入")
            else:
                seconds = number(attrs, "Duration", 0.1, 86_400)
                begin = end = None
                if kind == "SteadyState":
                    begin = end = number(attrs, "Power", 0, 5)
                elif kind != "FreeRide":
                    begin = number(attrs, "PowerLow", 0, 5)
                    end = number(attrs, "PowerHigh", 0, 5)
                cues = []
                for child in node:
                    if tag(child).lower() == "textevent":
                        offset = number(child.attrib, "timeoffset", 0, seconds, default=0)
                        if message := child.get("message"):
                            cues.append((offset, message[:240]))
                    else:
                        warnings.add(f"未导入附加元素 {tag(child)}")
                label = attrs.get("Label", "").strip()[:60] or names[kind]
                stages.append(Stage(label, seconds, begin, end, cadence(attrs, "Cadence"),
                                    resistance(attrs, "Resistance"), tuple(sorted(cues))))
            if len(stages) > 5000:
                raise ValueError("课程超过 5000 个阶段")
        except ValueError as exc:
            raise ValueError(f"第 {index} 项 {kind}（{exc}）") from exc
    if not stages or sum(stage.seconds for stage in stages) > 86_400:
        raise ValueError("有效课程时长须在 0–24 小时之间")
    return Workout(metadata.get("name") or fallback_name, tuple(stages), tuple(sorted(warnings)))


@dataclass(frozen=True)
class TimerEvent:
    elapsed: float
    kind: str


@dataclass(frozen=True)
class Lap:
    index: int
    name: str
    start: float
    end: float
    timer: float
    reason: str


class RideClock:
    def __init__(self, workout: Workout | None, now: float):
        self.workout = workout
        self.index = 0
        self.begin = now
        self.end: float | None = None
        self._lap_start = now
        self._lap_timer = 0.0
        self._segment_start: float | None = now
        self._saved_timer = 0.0
        self.events = [TimerEvent(0.0, "start")]
        self.laps: list[Lap] = []
        self.reason: str | None = None

    @property
    def running(self) -> bool:
        return self._segment_start is not None and self.end is None

    @property
    def stage(self) -> Stage | None:
        if self.workout and self.index < len(self.workout.stages):
            return self.workout.stages[self.index]
        return None

    @property
    def next_stage(self) -> Stage | None:
        if self.workout and self.index + 1 < len(self.workout.stages):
            return self.workout.stages[self.index + 1]
        return None

    def elapsed(self, now: float) -> float:
        return (self.end if self.end is not None else now) - self.begin

    def timer(self, now: float) -> float:
        return self._saved_timer + (now - self._segment_start if self.running else 0.0)

    def stage_time(self, now: float) -> float:
        return max(0, self.timer(now) - self._lap_timer)

    def stage_remaining(self, now: float) -> float | None:
        return max(0, self.stage.seconds - self.stage_time(now)) if self.stage else None

    def remaining(self, now: float) -> float | None:
        if self.end is not None and self.workout:
            return 0
        if self.workout:
            after = sum(stage.seconds for stage in self.workout.stages[self.index + 1:])
            return (self.stage_remaining(now) or 0.0) + after
        return None

    def open_lap(self, now: float, reason: str) -> Lap:
        return Lap(self.index, self.stage.name if self.stage else "自由骑",
                   self._lap_start - self.begin, now - self.begin, self.stage_time(now), reason)

    def _close_lap(self, now: float, reason: str) -> None:
        lap = self.open_lap(now, reason)
        if lap.end - lap.start > 1e-6 or not self.laps:
            self.laps.append(lap)
        self._lap_start = now
        self._lap_timer = self.timer(now)

    def advance(self, now: float) -> None:
        while self.running and self.stage and self.stage_time(now) + 1e-9 >= self.stage.seconds:
            boundary = min(now, now - (self.stage_time(now) - self.stage.seconds))
            if self.next_stage is None:
                self.finish(boundary, "completed")
                break
            self._close_lap(boundary, "completed")
            self.index += 1

    def pause(self, now: float) -> None:
        self.advance(now)
        if self.running:
            self._saved_timer = self.timer(now)
            self._segment_start = None
            self.events.append(TimerEvent(self.elapsed(now), "pause"))

    def resume(self, now: float) -> None:
        if self.end is None and not self.running:
            self._segment_start = now
            self.events.append(TimerEvent(self.elapsed(now), "resume"))

    def skip(self, now: float) -> None:
        self.advance(now)
        if not self.stage or self.end is not None:
            return
        if self.next_stage is None:
            self.finish(now, "skipped")
        else:
            self._close_lap(now, "skipped")
            self.index += 1

    def finish(self, now: float, reason: str = "ended_early") -> None:
        if self.end is None:
            self._close_lap(now, reason)
            self._saved_timer = self.timer(now)
            self._segment_start = None
            self.end = now
            self.reason = reason
            self.events.append(TimerEvent(self.elapsed(now), "stop"))
