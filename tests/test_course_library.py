import asyncio
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from s16trainer.control import PowerMap
from s16trainer.mock import MOCK_BIKE
from s16trainer.window import Window
from s16trainer.workouts import Stage, Workout

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def make_window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    windows = []

    def create():
        window = Window(tmp_path, tmp_path, EXAMPLES, simulated=True)
        window.timer.stop()
        windows.append(window)
        return window

    yield create
    for window in windows:
        window.trainer.close_journal()
        window._allow_close = True
        window.close()
    app.processEvents()


def test_import_persists_course_selection_and_uses_independent_copy(tmp_path, make_window):
    source = tmp_path / "导入文件.zwo"
    content = (EXAMPLES / "s16-sweet-spot-45.zwo").read_bytes()
    source.write_bytes(content)
    window = make_window()
    window._import_course(source)
    window._import_course(source)
    assert window.course_library.count() == 1
    original = window.trainer.workout
    assert window.trainer.mode == "resistance" and not window.trainer.active

    source.write_bytes(content.replace(b'Duration="240"', b'Duration="200"', 1))
    window._import_course(source)
    assert window.course_library.count() == 2
    updated = window.trainer.workout
    assert updated != original
    source.unlink()

    reopened = make_window()
    assert reopened.course_library.count() == 2
    assert reopened.trainer.workout == updated
    reopened.course_library.setCurrentRow(0)
    assert reopened.trainer.workout == original
    assert not reopened.trainer.active


def test_course_offset_shows_effective_gear_and_reference_coverage(make_window):
    window = make_window()
    window.connections.transport.simulated = False
    window.trainer.power_map = PowerMap.from_points(
        [(22, 75, 125), (22, 81, 134), (24, 75, 132), (24, 81, 144)],
        "hr_estimate", bike_address=MOCK_BIKE.address,
    )
    window.connections.bike.selection = MOCK_BIKE
    window._set_workout(Workout("偏移检查", (
        Stage("主组", 60, cadence=(76, 78), resistance=22),
        Stage("低踏频", 60, cadence=(68, 74), resistance=22),
    )))
    window.mode.setCurrentIndex(window.mode.findData("resistance"))
    window.offset.setValue(2)
    assert window.table.item(0, 2).text() == "约 136 W"
    assert window.table.item(1, 2).text() == "建议踏频无映射"
    assert window.table.item(0, 4).text() == "22"
    assert window.table.item(0, 5).text() == "24 档"

    for offset in (3, 4):
        window.offset.setValue(offset)
        assert window.table.item(0, 2).text() == "该档未标定"
        assert window.table.item(0, 3).text() == "76–78 rpm"
        assert window.table.item(0, 5).text() == f"{22 + offset} 档"

    window.table.item(0, 4).setText("20")
    assert window.table.item(0, 2).text() == "约 136 W"
    assert window.table.item(0, 5).text() == "24 档"


def test_delete_recycles_only_the_selected_library_copy(tmp_path, make_window, monkeypatch):
    source = tmp_path / "aerobic.zwo"
    content = (EXAMPLES / "s16-sweet-spot-45.zwo").read_bytes()
    source.write_bytes(content)
    window = make_window()
    window._import_course(EXAMPLES / "quick-check.zwo")
    window._import_course(source)
    copy = window.course_dir / source.name
    cues = copy.with_suffix("")
    cues.mkdir()
    (cues / "0-0.wav").write_bytes(b"cue")
    window._render(window.connections.now())
    library = window.course_library
    remove = library.itemWidget(library.currentItem()).findChild(QPushButton)
    result = QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QMessageBox, "question", lambda *_: result)
    remove.click()
    assert copy.exists() and window.course_library.count() == 2

    trash = tmp_path / "trash"
    trash.mkdir()
    blocking_trash = True

    class TrashFile:
        def __init__(self, name):
            self.path = Path(name)

        def moveToTrash(self):
            if blocking_trash:
                return False
            self.path.rename(trash / self.path.name)
            return True

    monkeypatch.setattr("s16trainer.window.QFile", TrashFile)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: None)
    result = QMessageBox.StandardButton.Yes
    remove.click()
    assert copy.exists() and window.trainer.workout is not None

    blocking_trash = False
    remove.click()
    assert source.read_bytes() == content
    assert (trash / source.name).read_bytes() == content
    assert (trash / cues.name / "0-0.wav").is_file()
    assert window.trainer.workout is None and window.course_library.currentItem() is None
    reopened = make_window()
    assert reopened.course_library.count() == 1
    assert reopened.trainer.workout is None


async def test_arm_waits_for_ready_bike_then_can_start_immediately(make_window):
    window = make_window()
    window._import_course(EXAMPLES / "s16-sweet-spot-45.zwo")
    manager = window.connections
    bike = manager.transport
    window.course_arm_button.click()
    assert window.armed_at is not None and not window.trainer.active
    await manager.select("bike", MOCK_BIKE)
    try:
        async with asyncio.timeout(2):
            while not window.trainer.hands_free_ready(manager.now(), window.armed_at):
                await asyncio.sleep(0.01)
        window._tick()
        assert window.trainer.active and not window.trainer.handover
        window.end_button.click()
        window._tick()
        await window.export_task
        window._render(manager.now())
        window.arm_button.click()
        assert window.armed_at is None
        assert window.trainer.active and not window.trainer.handover
        assert bike.writes == [b"\x00"]
    finally:
        if window.auto_task:
            await window.auto_task
        await manager.close()

def test_filter_and_delete_other_course(tmp_path, make_window, monkeypatch):
    w = make_window()
    w._import_course(EXAMPLES / "quick-check.zwo")
    w._import_course(EXAMPLES / "s16-sweet-spot-45.zwo")
    current = w.trainer.workout
    w.search.setText("quick")
    lib = w.course_library
    assert lib.item(1).isHidden() and not lib.item(0).isHidden()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr("s16trainer.window.QFile", lambda path: type("Trash", (), {"moveToTrash": lambda: True}))
    lib.itemWidget(lib.item(0)).findChild(QPushButton).click()
    assert w.trainer.workout is current and lib.currentItem() is lib.item(0)
    w.search.clear()
    assert not lib.item(0).isHidden()


@pytest.mark.parametrize("completed", [False, True])
def test_ride_notifications(make_window, monkeypatch, completed):
    w = make_window()
    w._import_course(EXAMPLES / "quick-check.zwo")
    sounds = []
    monkeypatch.setattr(w, "_play_cue", sounds.append)
    monkeypatch.setattr(w, "_launch", lambda coro: coro.close())
    monkeypatch.setattr(w, "_keep_display_on", lambda active: None)
    w._start()
    assert "训练开始" in w.ride_notice.text() and sounds == ["start"]
    if completed:
        w.trainer.tick(w.trainer.clock.begin + 65)
    else:
        w.trainer.stop()
    w._tick()
    w._tick()
    assert ("课程完成" if completed else "训练结束") in w.ride_notice.text()
    assert sounds == ["start", "done" if completed else "stop"]

def test_next_stage_countdown_and_offset(make_window, tmp_path):
    w = make_window()
    w._set_workout(Workout("间歇", (
        Stage("热身", 60, resistance=15, cadence=(75, 80)),
        Stage("主组", 120, resistance=22, cadence=(80, 85)),
    )))
    w.offset.setValue(1)
    w.trainer.start(tmp_path)
    start = w.trainer.clock.begin
    w._render(start + 49)
    assert w.upcoming.objectName() == "upcoming"
    assert w.stage_next.text() == "主组" and "23 档" in w.next_goal.text()
    assert "80–85 rpm" in w.next_goal.text()
    w._render(start + 50)
    assert w.upcoming.objectName() == "urgent" and "10 秒" in w.next_heading.text()
    w.trainer.clock.pause(start + 51)
    w._render(start + 52)
    assert "暂停" in w.stage_heading.text() and w.upcoming.objectName() == "upcoming"
    w.trainer.clock.resume(start + 53)
    w.trainer.tick(start + 63)
    w._render(start + 63)
    assert w.stage_name.text() == "主组" and "最后阶段" in w.next_heading.text()
    w.trainer.tick(start + 183)
    w._render(start + 183)
    assert w.stage_name.text() == "课程完成" and w.stage_next.text() != "热身"
