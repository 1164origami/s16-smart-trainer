"""Recoverable activity journal and validated offline FIT, CSV, JSON exports."""

from collections import Counter
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
import csv
import io
import json
import logging
import os
from pathlib import Path
import time
from uuid import uuid4

import fitdecode
from fit_tool import FitFileBuilder
from fit_tool.profile.messages.activity_message import ActivityMessage
from fit_tool.profile.messages.event_message import EventMessage
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.session_message import SessionMessage
from fit_tool.profile.profile_type import (
    Activity, ActivityType, Event, EventType, FileType, Manufacturer, Sport, SubSport,
)

from .analytics import summarize
from .workouts import Lap, RideClock, TimerEvent

log = logging.getLogger(__name__)
FIT_EPOCH_UNIX_S = 631_065_600  # 1989-12-31 UTC


@dataclass(frozen=True)
class Sample:
    elapsed: float
    timer: float
    stage_index: int
    stage: str
    target_w: int | None = None
    ftp: int | None = None
    intensity: int = 100
    cadence: float | None = None
    heart_rate: int | None = None
    rr_seconds: tuple[float, ...] = ()
    power: int | None = None
    power_source: str | None = None
    calibration_version: str | None = None
    speed_kmh: float | None = None
    distance_m: float | None = None
    resistance: int | None = None
    acknowledged_resistance: int | None = None
    device_target_resistance: float | None = None
    desired_resistance: int | None = None
    control_mode: str = "manual"
    ftms_cadence_received_s: float | None = None
    ftms_resistance_received_s: float | None = None
    ftms_power_received_s: float | None = None
    ftms_power_w: int | None = None
    reference_w: int | None = None


def atomic_write(path: Path, content: bytes) -> None:
    part = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with part.open("xb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def utc_iso(unix_s: float) -> str:
    return datetime.fromtimestamp(unix_s, timezone.utc).isoformat(timespec="milliseconds")


class Journal:
    def __init__(self, directory: Path, *, start: float, metadata: dict):
        identifier = datetime.fromtimestamp(start).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
        self.path = directory / f"{identifier}.pending.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("x", encoding="utf-8", newline="\n")
        self._events = self._laps = 0
        self._sync = time.monotonic()
        try:
            offset = datetime.fromtimestamp(start).astimezone().utcoffset()
            self._append({"schema": 1, "id": identifier, "unix_start": start,
                          "local_offset_s": int(offset.total_seconds()), **metadata}, True)
        except OSError:
            self.close()
            raise

    def _append(self, data: dict, sync: bool) -> None:
        self._file.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n")
        self._file.flush()
        now = time.monotonic()
        if sync or now - self._sync >= 5:
            os.fsync(self._file.fileno())
            self._sync = now

    def checkpoint(self, clock: RideClock, now: float, sample: Sample | None = None, sync=False) -> None:
        point = clock.end if clock.end is not None else now
        self._append({
            "elapsed": clock.elapsed(now),
            "timer": clock.timer(now),
            "reason": clock.reason,
            "events": [asdict(event) for event in clock.events[self._events:]],
            "laps": [asdict(lap) for lap in clock.laps[self._laps:]],
            "open_lap": None if clock.end is not None else asdict(clock.open_lap(point, "recovered")),
            "sample": asdict(sample) if sample else None,
        }, sync)
        self._events, self._laps = len(clock.events), len(clock.laps)

    def close(self):
        self._file.close()


@dataclass
class ActivityData:
    header: dict
    samples: list[Sample]
    events: list[TimerEvent]
    laps: list[Lap]
    elapsed: float
    timer: float
    reason: str


def read_journal(path: Path) -> ActivityData:
    def entries(file):
        for line in file:
            if not line.endswith(b"\n"):
                break  # a process exit can leave one partial line
            yield json.loads(line)

    with path.open("rb") as file:
        records = entries(file)
        header = next(records, None)
        if not header or header.get("schema") != 1:
            raise ValueError("无效的训练恢复文件")
        samples, events, laps = [], [], []
        last = None
        for last in records:
            events.extend(TimerEvent(**item) for item in last["events"])
            laps.extend(Lap(**item) for item in last["laps"])
            if sample := last["sample"]:
                samples.append(Sample(**sample))
    if not last or not samples or not events:
        raise ValueError("恢复文件尚无有效的采样")
    reason = last["reason"]
    if not reason:
        reason = "recovered"
        if (item := last["open_lap"]) and (item["end"] - item["start"] > 1e-6 or not laps):
            laps.append(Lap(**item))
        events.append(TimerEvent(last["elapsed"], "stop"))
    return ActivityData(header, samples, events, laps, last["elapsed"], last["timer"], reason)


def _millis(unix: float, offset: float = 0) -> int:
    # FIT datetime fields have one-second resolution. CSV retains milliseconds.
    return int(unix + offset) * 1000


def _optional(message, name: str, value, upper: float, *, integer=False) -> None:
    if value is not None:
        value = round(value) if integer else value
        if 0 <= value <= upper:
            setattr(message, name, value)


def encode_fit(data: ActivityData) -> bytes:
    start = data.header["unix_start"]
    builder = FitFileBuilder(auto_define=True)
    file_id = FileIdMessage()
    file_id.type = FileType.ACTIVITY
    file_id.manufacturer = Manufacturer.DEVELOPMENT
    file_id.product = 1
    file_id.time_created = _millis(start)
    builder.add(file_id)

    ordered = []
    for event in data.events:
        message = EventMessage()
        message.timestamp = _millis(start, event.elapsed)
        message.event = Event.TIMER
        message.event_type = {"start": EventType.START, "resume": EventType.START,
                              "pause": EventType.STOP, "stop": EventType.STOP_ALL}[event.kind]
        ordered.append((event.elapsed, 3 if event.kind == "stop" else 0, message))
    for sample in data.samples:
        message = RecordMessage()
        message.timestamp = _millis(start, sample.elapsed)
        message.activity_type = ActivityType.CYCLING
        _optional(message, "heart_rate", sample.heart_rate, 254, integer=True)
        if sample.power_source != "hr_estimated":
            _optional(message, "power", sample.power, 65534, integer=True)
        _optional(message, "cadence", sample.cadence, 254, integer=True)
        _optional(message, "speed", sample.speed_kmh / 3.6 if sample.speed_kmh is not None else None, 65.534)
        _optional(message, "distance", sample.distance_m, 42_949_672)
        ordered.append((sample.elapsed, 2, message))

    distances = [(s.elapsed, s.distance_m) for s in data.samples if s.distance_m is not None]
    distance_cursor = 0
    lap_distance_end = 0.0
    for index, lap in enumerate(data.laps):
        message = LapMessage()
        message.message_index = index
        message.timestamp = _millis(start, lap.end)
        message.start_time = _millis(start, lap.start)
        message.total_elapsed_time = lap.end - lap.start
        message.total_timer_time = lap.timer
        message.event = Event.LAP
        message.event_type = EventType.STOP
        message.sport = Sport.CYCLING
        message.sub_sport = SubSport.INDOOR_CYCLING
        previous = distance_cursor
        while distance_cursor < len(distances) and distances[distance_cursor][0] <= lap.end + 1e-6:
            distance_cursor += 1
        if distance_cursor > previous:
            distance_end = distances[distance_cursor - 1][1]
            message.total_distance = distance_end - lap_distance_end
            lap_distance_end = distance_end
        ordered.append((lap.end, 1, message))
    for _, _, message in sorted(ordered, key=lambda row: row[:2]):
        builder.add(message)

    session = SessionMessage()
    session.message_index = 0
    session.timestamp = _millis(start, data.elapsed)
    session.start_time = _millis(start)
    session.total_timer_time = data.timer
    session.total_elapsed_time = data.elapsed
    session.event = Event.SESSION
    session.event_type = EventType.STOP
    session.sport = Sport.CYCLING
    session.sub_sport = SubSport.INDOOR_CYCLING
    session.first_lap_index = 0
    session.num_laps = len(data.laps)
    if distances:
        session.total_distance = distances[-1][1]
    builder.add(session)

    activity = ActivityMessage()
    activity.timestamp = session.timestamp
    # fit-tool exposes local_date_time as raw FIT seconds.
    activity.local_timestamp = int(start + data.elapsed) - FIT_EPOCH_UNIX_S + data.header.get("local_offset_s", 0)
    activity.total_timer_time = data.timer
    activity.num_sessions = 1
    activity.type = Activity.MANUAL
    activity.event = Event.ACTIVITY
    activity.event_type = EventType.STOP
    builder.add(activity)
    return builder.build_bytes()


def validate_fit(content: bytes, data: ActivityData) -> dict:
    counts: Counter[str] = Counter()
    values: Counter[str] = Counter()
    recorded = []
    events = []
    timestamps = []
    session = None
    with fitdecode.FitReader(io.BytesIO(content), check_crc=fitdecode.CrcCheck.RAISE) as reader:
        for message in reader:
            if not isinstance(message, fitdecode.FitDataMessage):
                continue
            counts[message.name] += 1
            if value := message.get_value("timestamp", fallback=None):
                timestamps.append(value.timestamp())
            if message.name == "record":
                recorded.append(message.get_value("timestamp").timestamp())
                for name in ("heart_rate", "power", "cadence", "speed", "distance"):
                    if message.get_value(name, fallback=None) is not None:
                        values[name] += 1
                if any(message.get_value(name, fallback=None) is not None
                       for name in ("position_lat", "position_long")):
                    raise ValueError("室内 FIT 存在坐标")
            elif message.name == "event":
                events.append(message.get_value("timestamp").timestamp())
            elif message.name == "session":
                session = message
    required = {"file_id": 1, "record": len(data.samples), "event": len(data.events),
                "lap": len(data.laps), "session": 1, "activity": 1}
    if any(counts[kind] != expected for kind, expected in required.items()):
        raise ValueError(f"FIT 消息数量异常 {dict(counts)}")
    start = data.header["unix_start"]
    expected = [_millis(start, item.elapsed) // 1000 for item in data.samples]
    expected_events = [_millis(start, item.elapsed) // 1000 for item in data.events]
    if (recorded != expected or timestamps != sorted(timestamps)
            or events != expected_events or events != sorted(events)):
        raise ValueError("FIT 时间戳或顺序异常")
    if (session.get_value("sport") != "cycling"
            or session.get_value("sub_sport") != "indoor_cycling"
            or abs(session.get_value("total_timer_time") - data.timer) > 0.002
            or abs(session.get_value("total_elapsed_time") - data.elapsed) > 0.002):
        raise ValueError("FIT Session 类型或时间异常")
    return {"crc": "ok", "decoder": "fitdecode", "messages": dict(counts), "values": dict(values),
            "first_record_utc": utc_iso(recorded[0]), "last_record_utc": utc_iso(recorded[-1])}


def export_activity(journal_path: Path, override_output: Path | None = None) -> Path:
    data = read_journal(journal_path)
    output = override_output or Path(data.header["output"])
    output.mkdir(parents=True, exist_ok=True)
    stem = data.header["id"]
    fit_path = output / f"{stem}.fit"
    content = encode_fit(data)
    validation = validate_fit(content, data)
    csv_text = io.StringIO(newline="")
    table = csv.DictWriter(csv_text, ("timestamp_utc", *(item.name for item in fields(Sample))))
    table.writeheader()
    for sample in data.samples:
        row = asdict(sample)
        row["timestamp_utc"] = utc_iso(data.header["unix_start"] + sample.elapsed)
        row["rr_seconds"] = "|".join(f"{seconds:.5f}" for seconds in sample.rr_seconds)
        table.writerow(row)
    metadata = {
        **{key: value for key, value in data.header.items() if key != "output"},
        "started_utc": utc_iso(data.header["unix_start"]),
        "elapsed_s": data.elapsed,
        "timer_s": data.timer,
        "end_reason": data.reason,
        "power_sources": dict(Counter(s.power_source for s in data.samples if s.power_source)),
        "calibration_versions": sorted({s.calibration_version for s in data.samples if s.calibration_version}),
        "laps": [asdict(item) for item in data.laps],
        "timer_events": [asdict(item) for item in data.events],
        "fit_validation": validation,
        "analysis": summarize(data.samples, data.timer, data.header.get("workout"),
                              data.header.get("max_heart_rate", 0)),
    }
    atomic_write(fit_path, content)
    atomic_write(output / f"{stem}.csv", csv_text.getvalue().encode("utf-8-sig"))
    atomic_write(output / f"{stem}.json", json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"))
    journal_path.unlink()
    log.info("FIT export verified %s, %s", fit_path, validation)
    return fit_path
