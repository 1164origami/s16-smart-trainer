"""Run the shared trainer for a 30-minute synthetic ZWO ride without waiting 30 minutes."""

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path

from s16trainer.bluetooth import Connections
from s16trainer.mock import MOCK_BIKE, MOCK_HR, MockTransport
from s16trainer.recording import export_activity, read_journal
from s16trainer.trainer import Trainer
from s16trainer.workouts import load_workout

ROOT = Path(__file__).resolve().parents[1]


async def generate(output: Path) -> Path:
    second = 0
    now = lambda: second
    transport = MockTransport(now, auto_emit=False)
    links = Connections(transport, now=now, retry_delay=0.008)
    try:
        await links.select("bike", MOCK_BIKE)
        await links.select("hr", MOCK_HR)
        async with asyncio.timeout(3):
            while not (links.can_control and links.hr.connected):
                await asyncio.sleep(0.005)
        tr = Trainer(links, output / "simulation-recovery")
        tr.workout = load_workout(ROOT / "examples" / "sweet-spot-30.zwo")
        tr.set_mode("resistance")
        await tr.manual_apply(5)
        transport.emit()
        tr.start(output, datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc).timestamp())
        active_transitions = []
        last_level = 5
        changes = []
        for second in range(1, 1816):
            if second in (610, 625):
                tr.toggle_pause()
            if second == 760:
                await transport.drop(MOCK_HR)
            if second == 780:
                transport.available.add(MOCK_HR.address)
                # Wait for rediscovery without advancing training time.
                async with asyncio.timeout(3):
                    while not links.hr.connected:
                        await asyncio.sleep(0.005)
            transport.emit()
            sample = tr.tick()
            if sample and (not active_transitions or sample.stage_index != active_transitions[-1][0]):
                active_transitions.append((sample.stage_index, sample.timer, sample.stage))
            if ack := await tr.apply_automatic():
                assert abs(ack - last_level) <= 2
                changes.append((second, last_level, ack))
                last_level = ack
        assert tr.finished, "course did not stop at 1800 s active"
        data = read_journal(tr.finished)
        assert (data.timer, data.elapsed, len(data.samples), len(data.laps)) == (1800, 1815, 1800, 8)
        assert [int(lap.timer) for lap in data.laps] == [300, 300, 100, 300, 100, 300, 100, 300]
        assert [item[1] for item in active_transitions] == [1, 300, 600, 700, 1000, 1100, 1400, 1500]
        assert len(changes) >= 14
        assert all(b[0] - a[0] >= 2 for a, b in zip(changes, changes[1:]))
        assert sum(s.heart_rate is None for s in data.samples) == 20
        assert all(s.power is not None and s.cadence is not None for s in data.samples)
        fit = export_activity(tr.finished)
        detail = {
            "source": "Mock GATT transport; accelerated monotonic clock",
            "transitions": active_transitions,
            "resistance_changes": changes,
            "heart_rate_missing": 20,
            "active_seconds": data.timer,
            "elapsed_seconds": data.elapsed,
        }
        (output / "simulation.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
        return fit
    finally:
        await links.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(asyncio.run(generate(args.output.resolve())))
