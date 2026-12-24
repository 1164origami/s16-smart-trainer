"""Short UI smoke scenario for a clean packaged process."""

import asyncio
import json
from pathlib import Path
import sys

from .bluetooth import BleakTransport
from .mock import MOCK_HR
from .recording import atomic_write


async def wait_for(condition, timeout=12):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.05)


async def exercise_window(window, destination: Path, real_scan=False):
    await wait_for(lambda: window.connections.can_control and window.connections.hr.connected)
    tr = window.trainer
    connection = window.connections
    mapping_index = window.mode.findData("mapping")
    assert window.mode.model().item(mapping_index).isEnabled()
    window.mode.setCurrentIndex(mapping_index)
    initial_profile, tr.power_map = tr.power_map, None
    window._update_mapping_option()
    assert not window.mode.model().item(mapping_index).isEnabled() and tr.mode == "manual"
    tr.power_map = initial_profile
    window._update_mapping_option()
    assert window.mode.model().item(mapping_index).isEnabled()
    await wait_for(lambda: connection.telemetry.heart_value(connection.now()) is not None)
    acks = []
    for level in (5, 10, 20, 5):
        window.gear.setValue(level)
        await wait_for(window.manual_button.isEnabled)
        window.manual_button.click()
        await wait_for(lambda: tr.command_message == f"FTMS 已确认 {level} 档" and not tr.busy)
        await wait_for(lambda: connection.telemetry.bike_value("resistance", connection.now()) == level)
        acks.append(level)
    window._import_course(window.examples / "quick-check.zwo")
    assert window.course_library.count() == 1
    assert window.trainer.workout.seconds > 0
    assert not window._display_awake
    window.tabs.setCurrentIndex(1)
    window.grab().save(str(destination / "courses.png"), "PNG")
    window.tabs.setCurrentIndex(0)
    window.mode.setCurrentIndex(window.mode.findData("resistance"))
    window.start_button.click()
    await wait_for(lambda: tr.active and window.pause_button.isEnabled())
    if sys.platform == "win32":
        assert window._display_awake
    await asyncio.sleep(1.15)
    window.pause_button.click()
    assert not tr.clock.running
    frozen = tr.clock.timer(connection.now())
    await asyncio.sleep(0.3)
    assert tr.clock.timer(connection.now()) == frozen
    assert not window._display_awake
    window.pause_button.click()
    assert tr.clock.running
    window.skip_button.click()
    assert tr.clock.index == 1
    await wait_for(lambda: connection.bike.ack.value > 5)
    if sys.platform == "win32":
        assert window._display_awake
    await connection.transport.drop(MOCK_HR)
    assert connection.telemetry.heart_value(connection.now()) is None
    assert tr.clock.running
    connection.transport.available.add(MOCK_HR.address)
    await wait_for(lambda: connection.telemetry.heart_value(connection.now()) is not None)
    await wait_for(lambda: window.hr_badge.text() == "心率 · 实时")
    window.grab().save(str(destination / "training.png"), "PNG")
    window.end_button.click()
    await wait_for(lambda: (window.export_task is not None and window.export_task.done()) or
                   "导出失败" in window.footer.text())
    fits = list(window.output.glob("*.fit"))
    assert len(fits) == 1, window.footer.text()
    results = json.loads(fits[0].with_suffix(".json").read_text(encoding="utf-8"))
    assert results["fit_validation"]["crc"] == "ok"
    assert results["analysis"]["power_sources"] == ["mock_ftms"]
    assert not window._display_awake
    await wait_for(window.calibration_button.isEnabled)
    window.calibration_button.click()
    dialog = window.calibration_dialog
    assert dialog is not None and dialog.isVisible()
    moment = connection.now()
    connection.now = connection.transport.now = lambda: moment
    dialog.levels.setText("5,7")
    dialog.cadences.setText("60,80")
    dialog.seconds.setValue(6)
    dialog.start.click()
    for _ in range(75):
        moment += 1
        connection.transport.emit()
        dialog._tick()
        if dialog.command is not None:
            await dialog.command
        if dialog.run.target is None:
            dialog._tick()
            break
    assert dialog.save.isEnabled() and len(dialog.run.points) == 4
    profile = dialog.run.save(destination / "mock-calibration.json", "mock")
    assert profile.source == "mock"
    dialog.reject()
    window._sweet_spot()
    connection.transport.cadence = 0
    connection.transport.emit()
    await wait_for(window.arm_button.isEnabled)
    window.arm_button.click()
    assert window.armed_at is not None and not window._display_awake
    moment += 1
    connection.transport.cadence = 78
    connection.transport.emit()
    await wait_for(lambda: tr.active and tr.hands_free)
    if sys.platform == "win32":
        assert window._display_awake
    window.end_button.click()
    await wait_for(lambda: not tr.active and not window._display_awake)
    report = {"scenario": "Qt controls, Mock BLE, end early, validated FIT",
              "acks": acks, "heart_reconnected": True, "pause_resume": True,
              "skipped": 1, "calibration_points": len(profile.grid) * 2, "fit": results["fit_validation"],
              "display_lifecycle": sys.platform == "win32"}
    if real_scan:
        async with asyncio.timeout(15):
            devices = await BleakTransport().discover(8)
        report["windows_ble"] = {"advertisements": len(devices),
                                 "ftms_or_s16": sum(dev.matches("bike") for dev in devices),
                                 "heart_rate": sum(dev.matches("hr") for dev in devices)}
    atomic_write(destination / "smoke.json", json.dumps(report, indent=2).encode("utf-8"))
