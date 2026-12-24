"""Build an open-loop S16 power table from the continuous first-ride workout."""

import argparse
import csv
import json
from pathlib import Path
from statistics import median
from xml.etree import ElementTree

from s16trainer.control import DEADBAND_WATTS, PowerMap

COURSE = "S16 首骑标定与耐力 · 50 分钟"
PLAN = ((5, 70), (5, 80), (5, 90), (8, 90), (8, 80), (8, 70), (10, 70), (10, 80), (10, 90))


def ride_points(path: Path) -> tuple[list[dict], int]:
    info = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    workout = info.get("workout") or {}
    if info.get("simulated") is not False or workout.get("name") != COURSE:
        raise ValueError("请选择首骑标定课程的实机记录 CSV 及同名 JSON")
    laps = {lap["index"]: lap for lap in info["laps"]}
    stages = workout["stages"]
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))

    points = []
    for index, (level, rpm) in enumerate(PLAN, 1):
        lap = laps.get(index)
        stage = stages[index]
        if stage["resistance"] != level or stage["cadence"] != [rpm, rpm] or stage["seconds"] != 60:
            raise ValueError(f"采样格 {index} 的预设、踏频或时长已修改")
        power_by_second = {}
        status = "阶段未完整执行"
        if lap and lap["reason"] == "completed" and 59.5 <= lap["timer"] <= 60.5:
            start = lap["end"] - 30
            for row in rows:
                if int(row["stage_index"]) != index or row["power_source"] != "ftms":
                    continue
                seconds_from_start = float(row["elapsed"]) - start
                if not 0 <= seconds_from_start < 30 or not all(row[k] for k in ("cadence", "power", "resistance")):
                    continue
                cadence, power = float(row["cadence"]), float(row["power"])
                if float(row["resistance"]) == level and abs(cadence - rpm) <= 3 and 0 < power <= 2500:
                    power_by_second[int(seconds_from_start)] = power
            status = "通过" if len(power_by_second) >= 24 else "末段有效秒数不足"
        power_w = round(median(power_by_second.values()), 1) if status == "通过" else None
        points.append(dict(resistance=level, cadence_rpm=rpm, power_w=power_w,
                           observed_seconds=len(power_by_second), status=status))
    return points, int(info["ftp"])


def select_grid(points: list[dict]) -> PowerMap | None:
    powers = {(p["resistance"], p["cadence_rpm"]): p["power_w"] for p in points if p["power_w"] is not None}
    for levels in ((5, 8, 10), (5, 10), (5, 8)):
        for cadences in ((70, 80, 90), (70, 90), (70, 80), (80, 90)):
            if any((gear, rpm) not in powers for gear in levels for rpm in cadences):
                continue
            by_level = [[powers[gear, rpm] for rpm in cadences] for gear in levels]
            if any(a >= b for row in by_level for a, b in zip(row, row[1:])):
                continue
            if any(a >= b for left, right in zip(by_level, by_level[1:]) for a, b in zip(left, right)):
                continue
            return PowerMap.from_points(
                ((level, rpm, powers[level, rpm]) for level in levels for rpm in cadences), "ftms")
    return None


def write_table(path: Path, rows: list[dict], fields: tuple[str, ...]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fields)
        writer.writeheader()
        writer.writerows(rows)


def write_followup(path: Path, profile: PowerMap, ftp: int) -> tuple[int, int, int] | None:
    low_gear, high_gear = min(profile.grid), max(profile.grid)
    rpm_low, rpm_high = profile.grid[low_gear][0][0], profile.grid[low_gear][-1][0]
    rpm = round((rpm_low + rpm_high) / 2)
    low, high = profile.power(low_gear, rpm), profile.power(high_gear, rpm)
    span = high - low
    a, b = round(low + 0.15 * span), round(high - 0.15 * span)
    if b - a <= DEADBAND_WATTS:
        a, b = round(low), round(high)
    if b - a <= DEADBAND_WATTS or not 0 < ftp <= 1500 or b / ftp > 5:
        return None

    doc = ElementTree.Element("workout_file")
    ElementTree.SubElement(doc, "name").text = "S16 功率映射复测与耐力 · 50 分钟"
    ElementTree.SubElement(doc, "description").text = (
        f"按 FTP {ftp} W 和 100% 强度运行。测量段目标 {a} / {b} / {a} W，建议 {rpm} rpm。"
        "热身、耐力和放松段自由踩踏。")
    ElementTree.SubElement(doc, "sportType").text = "bike"
    workout = ElementTree.SubElement(doc, "workout")
    blocks = ((360, None, "按舒适档连续热身"), (180, a, f"稳定 {rpm} rpm · {a} W"),
              (180, b, f"稳定 {rpm} rpm · {b} W"), (180, a, f"回到 {a} W"),
              (1800, None, "30 分钟耐力 · 按熟悉强度骑行"),
              (300, None, "调轻一档继续踩踏放松"))
    for seconds, target, cue in blocks:
        attrs = {"Duration": str(seconds)}
        if target is not None:
            attrs.update(Power=f"{target / ftp:.8f}", Cadence=str(rpm))
        step = ElementTree.SubElement(workout, "SteadyState" if target is not None else "FreeRide", attrs)
        ElementTree.SubElement(step, "textevent", timeoffset="0", message=cue)
    ElementTree.indent(doc, space="  ")
    ElementTree.ElementTree(doc).write(path, encoding="utf-8", xml_declaration=True)
    return rpm, a, b


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ride_csv", type=Path)
    args = parser.parse_args()
    path = args.ride_csv.absolute()
    try:
        points, ftp = ride_points(path)
        report = path.with_name(f"{path.stem}_S16采样核对.csv")
        write_table(report, points, ("resistance", "cadence_rpm", "power_w", "observed_seconds", "status"))
        print(f"采样核对表 {report}")
        profile = select_grid(points)
        if profile is None:
            print("可用档位和踏频覆盖不足，或功率次序不一致。请按核对表补测。")
            return 2
        table = path.with_name(f"{path.stem}_S16初始功率映射.csv")
        rows = [dict(resistance=gear, cadence_rpm=rpm, power_w=power, source=profile.source)
                for gear, section in profile.grid.items() for rpm, power in section]
        write_table(table, rows, ("resistance", "cadence_rpm", "power_w", "source"))
        print(f"实机初始映射 {table}")
        followup = path.with_name(f"{path.stem}_S16功率映射复测50分钟.zwo")
        if targets := write_followup(followup, profile, ftp):
            rpm, a, b = targets
            print(f"复测课程 {followup}\n保持 FTP {ftp} W、强度 100%，目标踏频 {rpm} rpm，目标 {a} / {b} / {a} W")
        else:
            print("当前数据没有足够的功率跨度来安排换档复测。")
        return 0
    except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        print(f"处理失败 {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
