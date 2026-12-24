"""Gather stable S16 power by cadence and resistance, then save a versioned table."""

from dataclasses import asdict, dataclass
import csv
from datetime import datetime, timezone
import io
import json
from math import isfinite, sqrt
from pathlib import Path
from statistics import fmean, median

from .control import PowerMap, RIDE_CADENCE_MIN
from .recording import atomic_write


@dataclass(frozen=True)
class Point:
    resistance: int
    cadence_rpm: int
    power_w: float
    mean_rpm: float
    samples: int
    rejected: int
    rmse_w: float


class Calibration:
    def __init__(self, levels: tuple[int, ...], cadences: tuple[int, ...], seconds: int, tolerance: int):
        self.plan = tuple((level, rpm) for level in levels for rpm in cadences)
        self.seconds = seconds
        self.tolerance = tolerance
        self.points: list[Point] = []
        self._stable: float | None = None
        self._last_sample = float("-inf")
        self._readings: list[tuple[float, int]] = []
        self.message = "等待读数"

    @property
    def target(self) -> tuple[int, int] | None:
        return self.plan[len(self.points)] if len(self.points) < len(self.plan) else None

    def observe(self, when: float, level: int | None, rpm: float | None, power: int | None) -> None:
        if self.target is None or when - self._last_sample < 0.85:
            return
        target_level, target_rpm = self.target
        if (level != target_level or rpm is None or not isfinite(rpm) or
                abs(rpm - target_rpm) > self.tolerance or power is None or not 0 < power <= 2500):
            self.reset_window("等待车端回报档位、功率和稳定踏频")
            return
        if self._stable is None:
            self._stable = when
        self._last_sample = when
        if when - self._stable < 3:
            self.message = "踏频已进入区间，稳定 3 秒后采样"
            return
        self._readings.append((rpm, power))
        elapsed = when - self._stable - 3
        self.message = f"采样 {min(self.seconds, int(elapsed))}/{self.seconds} 秒"
        if elapsed < self.seconds:
            return
        watts = [power for _, power in self._readings]
        center = median(watts)
        threshold = max(6, 4.45 * median(abs(power - center) for power in watts))
        good = [(cadence, w) for cadence, w in self._readings if abs(w - center) <= threshold]
        if len(good) < max(5, self.seconds * 0.8):
            self.reset_window("有效样本不足，重测本格")
            return
        power = median(w for _, w in good)
        rmse = sqrt(fmean((value - power) ** 2 for _, value in good))
        self.points.append(Point(target_level, target_rpm, power, round(fmean(c for c, _ in good), 2),
                                 len(good), len(watts) - len(good), round(rmse, 2)))
        self.reset_window("进入下一格" if self.target else "采样完成，可保存标定")

    def reset_window(self, message: str) -> None:
        self._stable = None
        self._readings.clear()
        self.message = message

    def save(self, path: Path, source: str, reference: PowerMap | None = None) -> PowerMap:
        if self.target:
            raise ValueError("采样尚未完成")
        rows = [asdict(point) for point in self.points]
        for row in rows:
            row["external_w"] = reference.power(row["resistance"], row["cadence_rpm"]) if reference else None
            row["external_error_w"] = (round(row["power_w"] - row["external_w"], 2)
                                       if row["external_w"] is not None else None)
        payload = {
            "schema": 1, "device": "MERACH S16", "source": source,
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sampling_s": self.seconds, "cadence_tolerance_rpm": self.tolerance,
            "reference_version": reference.version if reference else None, "points": rows,
        }
        profile = PowerMap.from_points(
            ((p.resistance, p.cadence_rpm, p.power_w) for p in self.points),
            source, quality=rows,
        )
        payload["version"], payload["feedback_eligible"] = profile.version, profile.feedback_ok
        file = io.StringIO(newline="")
        writer = csv.DictWriter(file, [*rows[0], "source"])
        writer.writeheader()
        writer.writerows({**row, "source": source} for row in rows)
        atomic_write(path.with_suffix(".csv"), file.getvalue().encode("utf-8-sig"))
        atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        return profile


def calibration_axis(text: str, lo: int, hi: int, title: str) -> tuple[int, ...]:
    try:
        values = sorted(set(int(word.strip()) for word in text.replace("，", ",").split(",")))
    except ValueError as exc:
        raise ValueError(f"{title}须用逗号分隔整数") from exc
    if len(values) < 2 or not all(lo <= n <= hi for n in values):
        raise ValueError(f"{title}至少两个，范围 {lo}–{hi}")
    return tuple(values)


def configure(levels: str, cadences: str, seconds: int, tolerance: int) -> Calibration:
    return Calibration(
        calibration_axis(levels, 1, 32, "档位"),
        calibration_axis(cadences, RIDE_CADENCE_MIN, 135, "踏频"),
        seconds, tolerance,
    )
