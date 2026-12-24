"""Calibrated power lookup and guarded resistance changes."""

from bisect import bisect_left
import csv
from dataclasses import dataclass
import hashlib
import json
from math import isfinite
from pathlib import Path

RIDE_CADENCE_MIN = 45
MIN_COMMAND_INTERVAL = 2.0
MAX_CHANGE = 2
MAX_RISE_PER_SECOND = 1.0
DEADBAND_WATTS = 8


@dataclass(frozen=True)
class PowerMap:
    source: str
    version: str
    grid: dict[int, tuple[tuple[float, float], ...]]
    feedback_ok: bool = False
    bike_address: str | None = None

    @classmethod
    def from_points(cls, rows, source: str = "imported", *, quality=None, bike_address=None) -> "PowerMap":
        cells: dict[int, dict[float, float]] = {}
        for raw_level, raw_cadence, raw_power in rows:
            level, rpm, power = float(raw_level), float(raw_cadence), float(raw_power)
            if (not level.is_integer() or not 1 <= level <= 32 or not 20 <= rpm <= 160
                    or not isfinite(power) or not 0 <= power <= 2500):
                raise ValueError("标定档位、踏频或功率超出有效范围")
            by_cadence = cells.setdefault(int(level), {})
            if rpm in by_cadence:
                raise ValueError(f"标定表重复档位 / 踏频 {int(level)} / {rpm:g}")
            by_cadence[rpm] = power
        if len(cells) < 2 or any(len(row) < 2 for row in cells.values()):
            raise ValueError("标定表至少需要两档，每档至少两个不同踏频")
        if source not in ("ftms", "external_meter", "imported", "mock", "hr_estimate"):
            raise ValueError("未知标定来源")
        if source == "hr_estimate" and not isinstance(bike_address, str):
            raise ValueError("心率参照映射须与单车绑定")
        grid = {level: tuple(sorted(cells[level].items())) for level in sorted(cells)}
        digest = hashlib.sha256(json.dumps([source, grid], sort_keys=True).encode()).hexdigest()
        ready = False
        if quality and source in ("ftms", "mock") and len(grid) >= 3:
            bands = [cells[level] for level in grid]
            shared = set.intersection(*(set(row) for row in bands))
            ready = (
                len(shared) >= 3
                and len(quality) == sum(len(row) for row in bands)
                and all(row.get("samples", 0) >= 8
                        and 0 <= row.get("rmse_w", 1000) <= max(8, row["power_w"] * .05)
                        for row in quality)
                and all(all(a[1] < b[1] for a, b in zip(row, row[1:])) for row in grid.values())
                and all(all(low[rpm] < high[rpm] for rpm in shared)
                        for low, high in zip(bands, bands[1:]))
            )
        return cls(source, digest[:16], grid, ready, bike_address)

    @classmethod
    def load(cls, path: Path) -> "PowerMap":
        if path.stat().st_size > 2_000_000:
            raise ValueError("标定文件超过 2 MB")
        try:
            if path.suffix.lower() == ".csv":
                with path.open(encoding="utf-8-sig", newline="") as file:
                    rows = list(csv.DictReader(file))
                    sources = {row.get("source") or "imported" for row in rows}
                    if len(sources) > 1:
                        raise ValueError("标定 CSV 混有多种功率来源")
                    return cls.from_points(
                        ((row["resistance"], row["cadence_rpm"], row["power_w"]) for row in rows),
                        next(iter(sources), "imported"),
                    )
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if data["device"] != "MERACH S16" or data["schema"] != 1:
                raise ValueError("标定须为 MERACH S16 schema 1")
            return cls.from_points(
                ((p["resistance"], p["cadence_rpm"], p["power_w"]) for p in data["points"]),
                data.get("source", "imported"), quality=data["points"], bike_address=data.get("bike_address"),
            )
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError("标定文件的字段或格式有误") from exc

    def power(self, level: int, rpm: float) -> float | None:
        if self.source == "hr_estimate":
            # A newly learned gear can cover fewer cadences than its neighbors.
            # Use measured coverage first, then bracket using available rows.
            low = None
            for band in self.grid:
                value = self._at_cadence(band, rpm)
                if value is None:
                    continue
                if band == level:
                    return value
                if band > level:
                    if low is None:
                        return None
                    previous, watts = low
                    return watts + (value - watts) * (level - previous) / (band - previous)
                low = (band, value)
            return None
        bands = tuple(self.grid)
        right = bisect_left(bands, level)
        if right < len(bands) and bands[right] == level:
            return self._at_cadence(bands[right], rpm)
        if right == 0 or right == len(bands):
            return None
        lo, hi = bands[right - 1], bands[right]
        a, b = self._at_cadence(lo, rpm), self._at_cadence(hi, rpm)
        return a + (b - a) * (level - lo) / (hi - lo) if a is not None and b is not None else None

    def _at_cadence(self, level: int, rpm: float) -> float | None:
        row = self.grid[level]
        index = bisect_left(row, (rpm, -1))
        if index < len(row) and row[index][0] == rpm:
            return row[index][1]
        if index == 0 or index == len(row):
            return None
        rpm_a, power_a = row[index - 1]
        rpm_b, power_b = row[index]
        return power_a + (power_b - power_a) * (rpm - rpm_a) / (rpm_b - rpm_a)

    def lookup(self, target: int, rpm: float, levels: tuple[int, ...],
               current: int | None) -> tuple[int | None, str]:
        powers = {level: power for level in levels if (power := self.power(level, rpm)) is not None}
        if not powers:
            return None, "当前踏频没有标定数据"
        if self.source == "hr_estimate" and target > max(powers.values()):
            if current is None or current <= max(powers):
                return None, "目标高于当前踏频的估算范围，保持阻力"
        outside = target < min(powers.values()) or target > max(powers.values())
        status = "超出当前踏频下的可控范围" if outside else "功率查表控制"
        if current in powers and abs(powers[current] - target) <= DEADBAND_WATTS:
            return current, status
        best = min(powers, key=lambda level: (abs(powers[level] - target), abs(level - (current or level))))
        return best, status

    def correct(self, target: int, measured: int, rpm: float, reference: int,
                base: int, levels: tuple[int, ...]) -> tuple[int, str]:
        if abs(reference - base) > 2:
            return base, "功率查表控制"
        error = target - measured
        if abs(error) <= DEADBAND_WATTS:
            return reference, "反馈修正 · 误差在死区内"
        next_level = reference + (1 if error > 0 else -1)
        if next_level in levels and abs(next_level - base) <= 2:
            here, there = self.power(reference, rpm), self.power(next_level, rpm)
            if here is not None and there is not None and abs(error - (there - here)) < abs(error):
                return next_level, "反馈修正 · 单档调整"
        return reference, "已到反馈修正边界，检查目标与踏频"


def limit_automatic(
    desired: int, reference: int | None, cadence: float | None, levels: tuple[int, ...],
    elapsed_since_command: float,
) -> tuple[int | None, str]:
    if reference is None:
        return None, "等待设备档位，或先手动设档"
    if desired == reference:
        return None, ""
    if desired > reference and (cadence is None or cadence < RIDE_CADENCE_MIN):
        return None, "踏频过低或已超时，暂停自动升档"
    if elapsed_since_command < MIN_COMMAND_INTERVAL:
        return None, ""
    max_rise = int(min(MAX_CHANGE, elapsed_since_command * MAX_RISE_PER_SECOND))
    if desired > reference:
        options = [level for level in levels if reference < level <= min(desired, reference + max_rise)]
        return max(options, default=None), ""
    options = [level for level in levels if max(desired, reference - MAX_CHANGE) <= level < reference]
    return min(options, default=None), ""
