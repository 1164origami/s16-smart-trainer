"""Windows training, course, and device views."""

import asyncio
from dataclasses import asdict, replace
import json
import logging
import sqlite3
from math import ceil
from pathlib import Path
import sys
import time
import zipfile

if sys.platform == "win32":
    from ctypes import windll
    import winsound

from PySide6.QtCore import QFile, QSize, QSettings, QSignalBlocker, QTimer, Qt, QUrl
from PySide6.QtGui import QCloseEvent, QDesktopServices, QPainter, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QSizePolicy, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import __version__
from .analytics import DEFAULT_RESTING_HR, hr_zone_index
from .bluetooth import BleakTransport, Connections, DATA_TIMEOUT, Identity
from .calibration_dialog import CalibrationDialog
from .charts import CadenceGauge, LiveChart, WorkoutChart, mmss
from .control import PowerMap
from .heart_map import update_from_export
from .mock import MOCK_BIKE, MOCK_HR, MockTransport, synthetic_power
from .recording import atomic_write, export_activity
from .ride_grid import read_grid
from .trainer import Trainer
from .workouts import load_workout, parse_workout, read_workout_file

log = logging.getLogger(__name__)
ARM_SECONDS = 240
HR_ZONE_NAMES = ("Z1 恢复", "Z2 燃脂", "Z3 节奏", "Z4 阈值", "Z5 无氧")
HR_ZONE_COLORS = ("#64748b", "#38bdf8", "#00e599", "#f59e0b", "#ff4d79")

STYLE_DARK = """
QMainWindow, QTabWidget::pane, QWidget#root, QDialog { background: #090d12; }
QWidget { color: #e5edf5; font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 14px; }
QLabel[muted="true"] { color: #8c9eb2; }
QLabel#appTitle { font-size: 23px; font-weight: 800; color: #00f19f; letter-spacing: 0.4px; }
QLabel#modeBadge, QLabel#connBadge {
    background: #131c27; color: #9eb1c6; border: 1px solid #223042;
    padding: 4px 11px; border-radius: 999px; font-weight: 600; font-size: 13px;
}
QLabel#modeBadge[tone="ok"], QLabel#connBadge[tone="ok"] {
    background: #0a2820; color: #00f19f; border-color: #135a44;
}
QLabel#modeBadge[tone="warn"], QLabel#connBadge[tone="warn"] {
    background: #2c1e07; color: #fbbf24; border-color: #7c510a;
}
QLabel#metricValue { font-weight: 800; color: #f1f6fb; }
QLabel#metricValue[color="pink"] { color: #ff4d79; }
QLabel#metricValue[color="green"] { color: #00f19f; }
QLabel#metricValue[color="blue"] { color: #38bdf8; }
QLabel#metricValue[color="amber"] { color: #fbbf24; }
QLabel#metricValue[color="violet"] { color: #c084fc; }
QFrame#panel, QFrame#current, QFrame#upcoming, QFrame#urgent, QFrame#kpiCard {
    background: #111720; border: 1px solid #1e2a39; border-radius: 14px;
}
QFrame#current { background: #08231c; border: 1.5px solid #00c985; }
QFrame#upcoming { background: #0c1c30; border: 1px solid #244b78; }
QFrame#urgent { background: #331e05; border: 2px solid #f59e0b; }
QFrame#current QLabel { color: #aefce0; }
QFrame#upcoming QLabel { color: #bae6fd; }
QFrame#urgent QLabel { color: #fde68a; }
QProgressBar { background: #1a2432; border: 0; border-radius: 3px; }
QProgressBar::chunk { background: #00f19f; border-radius: 3px; }
QProgressBar#totalProgress::chunk { background: #38bdf8; border-radius: 3px; }
QTabWidget::pane { border: 0; }
QTabBar::tab { color: #8c9eb2; padding: 8px 24px; font-weight: 650; border-bottom: 3px solid transparent; }
QTabBar::tab:selected { color: #00f19f; border-bottom-color: #00f19f; }
QPushButton, QSpinBox, QComboBox, QLineEdit {
    background: #151e2a; color: #e5edf5; border: 1px solid #28384c;
    border-radius: 8px; min-height: 27px; padding: 4px 12px;
}
QPushButton:hover, QTabBar::tab:hover { background: #1c2939; color: #00f19f; border-color: #345270; }
QPushButton#primary { background: #00d98e; color: #06140f; border: 1px solid #00f19f; font-weight: 800; }
QPushButton#primary:hover { background: #00f19f; color: #04100b; }
QPushButton#end:enabled { color: #ff6b8b; border-color: #6b2435; background: #261218; }
QPushButton#end:enabled:hover { background: #3a1721; color: #ff8ca5; }
QPushButton:disabled, QPushButton#primary:disabled, QSpinBox:disabled, QComboBox:disabled {
    background: #10161e; color: #516173; border-color: #1a2430;
}
QPushButton:focus, QSpinBox:focus, QComboBox:focus, QLineEdit:focus { border: 1px solid #00f19f; }
QComboBox QAbstractItemView, QListWidget, QTableWidget {
    background: #111720; color: #e5edf5; border: 1px solid #1e2a39;
    selection-background-color: #0d3228; selection-color: #00f19f;
}
QLabel#courseTitle { font-size: 19px; font-weight: 750; color: #f1f6fb; }
QLabel#libraryTitle { font-size: 15px; font-weight: 700; color: #cbd8e6; }
QPushButton#trash { background: transparent; border: none; padding: 3px; color: #7c8ea3; font-size: 13px; }
QPushButton#trash:hover { background: #35161f; color: #ff6b8b; }
QListWidget::item { padding: 0px; border-bottom: 1px solid #1b2634; }
QListWidget::item:hover { background: #16212e; }
QListWidget::item:selected { background: #0b2b22; border-left: 4px solid #00f19f; }
QTableWidget { alternate-background-color: #151d28; gridline-color: #1e2a39; }
QHeaderView::section { background: #16202c; color: #9eb1c6; border: 0; padding: 8px; font-weight: 600; }
QToolTip { color: #e5edf5; background: #16202c; border: 1px solid #2f435a; }
"""

STYLE_LIGHT = """
QMainWindow, QTabWidget::pane, QWidget#root, QDialog { background: #f2f5f9; }
QWidget { color: #142638; font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 14px; }
QLabel[muted="true"] { color: #526477; }
QLabel#appTitle { font-size: 23px; font-weight: 800; color: #006f51; }
QLabel#modeBadge, QLabel#connBadge {
    background: #e6ecf2; color: #475b6f; border: 1px solid #ced8e3;
    padding: 4px 11px; border-radius: 999px; font-weight: 600; font-size: 13px;
}
QLabel#modeBadge[tone="ok"], QLabel#connBadge[tone="ok"] {
    background: #def7ec; color: #006646; border-color: #9ae0c4;
}
QLabel#modeBadge[tone="warn"], QLabel#connBadge[tone="warn"] {
    background: #fef3c7; color: #92400e; border-color: #f6c967;
}
QLabel#metricValue { font-weight: 800; color: #0f2133; }
QLabel#metricValue[color="pink"] { color: #c32650; }
QLabel#metricValue[color="green"] { color: #007953; }
QLabel#metricValue[color="blue"] { color: #125ac1; }
QLabel#metricValue[color="amber"] { color: #c26d00; }
QLabel#metricValue[color="violet"] { color: #7e22ce; }
QFrame#panel, QFrame#current, QFrame#upcoming, QFrame#urgent, QFrame#kpiCard {
    background: white; border: 1px solid #dce3ea; border-radius: 14px;
}
QFrame#current { background: #e0f7ed; border: 1.5px solid #6bd3ae; }
QFrame#upcoming { background: #e8f1ff; border: 1px solid #a9cdfb; }
QFrame#urgent { background: #fff0ce; border: 2px solid #e48409; }
QFrame#current QLabel { color: #005e44; }
QFrame#upcoming QLabel { color: #104d9e; }
QFrame#urgent QLabel { color: #8c3900; }
QProgressBar { background: #e2e8f0; border: 0; border-radius: 3px; }
QProgressBar::chunk { background: #00875a; border-radius: 3px; }
QProgressBar#totalProgress::chunk { background: #125ac1; border-radius: 3px; }
QTabWidget::pane { border: 0; }
QTabBar::tab { color: #536677; padding: 8px 24px; font-weight: 600; border-bottom: 3px solid transparent; }
QTabBar::tab:selected { color: #006b4b; border-bottom-color: #00875a; }
QPushButton, QSpinBox, QComboBox, QLineEdit {
    background: white; color: #19344a; border: 1px solid #bfccda;
    border-radius: 8px; min-height: 27px; padding: 4px 12px;
}
QPushButton:hover, QTabBar::tab:hover { background: #ebf5f2; color: #006447; }
QPushButton#primary { background: #007952; color: white; border: 1px solid #007952; font-weight: 700; }
QPushButton#primary:hover { background: #006346; }
QPushButton#end:enabled { color: #b12640; border-color: #e7b6bd; }
QPushButton:disabled, QPushButton#primary:disabled, QSpinBox:disabled, QComboBox:disabled {
    background: #f4f6f8; color: #8491a0; border-color: #e2e8ee;
}
QPushButton:focus, QSpinBox:focus, QComboBox:focus, QLineEdit:focus { border: 1px solid #00875a; }
QComboBox QAbstractItemView, QListWidget, QTableWidget {
    background: white; border: 1px solid #dce3ea; selection-background-color: #d8f3e8; selection-color: #005d41;
}
QLabel#courseTitle { font-size: 19px; font-weight: 700; }
QLabel#libraryTitle { font-size: 15px; font-weight: 700; }
QPushButton#trash { background: transparent; border: none; padding: 3px; color: #727f91; font-size: 13px; }
QPushButton#trash:hover { background: #ffe9ec; color: #aa1c38; }
QListWidget::item { padding: 0px; border-bottom: 1px solid #e5eaf0; }
QListWidget::item:hover { background: #f2f8f6; }
QListWidget::item:selected { background: #def7ec; border-left: 4px solid #00875a; }
QTableWidget { alternate-background-color: #f6f8fa; gridline-color: #e5eaf0; }
QHeaderView::section { background: #e9eff5; color: #354c64; border: 0; padding: 8px; }
QToolTip { color: #132638; background: white; border: 1px solid #cad6e1; }
"""
STYLE = STYLE_DARK


def muted(text="") -> QLabel:
    label = QLabel(text)
    label.setProperty("muted", True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def spin(lo, hi, value, suffix="") -> QSpinBox:
    control = QSpinBox()
    control.setRange(lo, hi)
    control.setValue(value)
    control.setSuffix(suffix)
    control.setKeyboardTracking(False)
    return control


def panel() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("panel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(13, 9, 13, 9)
    layout.setSpacing(4)
    return frame, layout


def cadence_label(cadence) -> str:
    if not cadence:
        return "—"
    lo, hi = cadence
    return f"{lo} rpm" if lo == hi else f"{lo}–{hi} rpm"


class RideLabel(QLabel):
    """Keep long ZWO labels and power ramps inside their column."""
    def paintEvent(self, event):
        if self.fontMetrics().horizontalAdvance(self.text()) <= self.width():
            return super().paintEvent(event)
        painter = QPainter(self)
        font = self.font()
        font.setPixelSize(max(13, int(font.pixelSize() * self.width() /
                                      self.fontMetrics().horizontalAdvance(self.text()))))
        painter.setFont(font)
        painter.setPen(self.palette().windowText().color())
        text = painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), self.alignment(), text)
        painter.end()


class Metric:
    def __init__(self, name, color="", extra_widget=None):
        self.frame, layout = panel()
        self.value = RideLabel("—")
        self.value.setObjectName("metricValue")
        self.value.setProperty("color", color)
        self.detail = RideLabel(" ")
        self.detail.setProperty("muted", True)
        self.name = muted(name)
        for label in (self.name, self.value, self.detail):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.name)
        layout.addWidget(self.value)
        if extra_widget is not None:
            layout.addWidget(extra_widget)
        layout.addWidget(self.detail)

    def set_color(self, color: str) -> None:
        if self.value.property("color") != color:
            self.value.setProperty("color", color)
            self.value.style().unpolish(self.value)
            self.value.style().polish(self.value)
            self.value.update()


class Window(QMainWindow):
    def __init__(self, data_dir: Path, documents: Path, examples: Path, simulated: bool):
        super().__init__()
        self.data_dir = data_dir
        self.examples = examples
        self.course_dir = data_dir / "courses"
        self.settings = QSettings(str(data_dir / "settings.ini"), QSettings.Format.IniFormat)
        self.output = Path(self.settings.value("output", str(documents / "S16 Smart Trainer")))
        self.real_map: PowerMap | None = None
        self.planning_grid = {}
        if profile := self.settings.value("calibration", ""):
            try:
                loaded = PowerMap.load(Path(profile))
                if loaded.source != "mock":
                    self.real_map = loaded
                    self._load_planning_grid(Path(profile))
            except (OSError, ValueError) as exc:
                log.warning("无法加载标定表 %s", exc)
        self.mock_mode = simulated
        self.trainer = Trainer(Connections(MockTransport() if simulated else BleakTransport()), data_dir)
        self.trainer.ftp = self.settings.value("ftp", 220, int)
        self.trainer.max_heart_rate = self.settings.value("maxHeartRate", 0, int)
        self.last_fit = None
        self._use_profile()
        self._tasks: set[asyncio.Task] = set()
        self.export_task = None
        self.auto_task = None
        self.armed_at = None
        self._voice_workout = None
        self._cue_dir = None
        self._last_cue = None
        self._cue_after = 0.0
        self._announced_handover = False
        self._switching = False
        self._scanning = False
        self._closing = False
        self._display_awake = False
        self._allow_close = False
        self._export_result = ""
        self.calibration_dialog = None
        self.theme = self.settings.value("ui/theme", "dark")
        if self.theme not in ("dark", "light"):
            self.theme = "dark"
        self._live_trimp = 0.0
        self._last_trimp_ts = None
        self._refresh_pending()

        self.setWindowTitle(f"S16 Smart Trainer {__version__}")
        self.resize(1240, 840)
        self.setMinimumSize(960, 660)
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 13, 18, 10)
        layout.setSpacing(9)
        layout.addLayout(self._header())
        self.tabs = QTabWidget()
        self.tabs.addTab(self._training_view(), "训练")
        self.tabs.addTab(self._course_view(), "课程")
        self.tabs.addTab(self._device_view(), "设备与设置")
        layout.addWidget(self.tabs, 1)
        self.footer = muted()
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.footer)
        self.ride_notice = QLabel(root)
        self.ride_notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.ride_notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.ride_notice.hide()
        self.notice_timer = QTimer(self, singleShot=True)
        self.notice_timer.timeout.connect(self.ride_notice.hide)
        self._apply_theme(self.theme, persist=False)
        self._restore_course_library()
        QShortcut(QKeySequence("F11"), self, activated=self._fullscreen)
        QShortcut(QKeySequence("Esc"), self, activated=lambda: self.showNormal() if self.isFullScreen() else None)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    @property
    def connections(self) -> Connections:
        return self.trainer.connections

    def _launch(self, coroutine) -> asyncio.Task:
        async def run():
            try:
                return await coroutine
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("界面操作失败")
                self._export_result = str(exc) or type(exc).__name__
                return None

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _header(self):
        row = QHBoxLayout()
        row.setSpacing(8)
        title = QLabel("S16 Smart Trainer")
        title.setObjectName("appTitle")
        self.mode_badge = QLabel()
        self.mode_badge.setObjectName("modeBadge")
        self.bike_badge = QLabel()
        self.bike_badge.setObjectName("connBadge")
        self.hr_badge = QLabel()
        self.hr_badge.setObjectName("connBadge")
        self.theme_button = QPushButton("浅色模式")
        self.theme_button.setToolTip("在深色骑行驾驶舱与日间浅色主题之间切换")
        self.theme_button.clicked.connect(self._toggle_theme)
        fullscreen = QPushButton("全屏 · F11")
        fullscreen.clicked.connect(self._fullscreen)
        row.addWidget(title)
        row.addWidget(self.mode_badge)
        row.addStretch(1)
        row.addWidget(self.bike_badge)
        row.addWidget(self.hr_badge)
        row.addSpacing(4)
        row.addWidget(self.theme_button)
        row.addWidget(fullscreen)
        return row

    def _set_badge_tone(self, label: QLabel, tone: str) -> None:
        if label.property("tone") != tone:
            label.setProperty("tone", tone)
            label.style().unpolish(label)
            label.style().polish(label)
            label.update()

    def _apply_theme(self, theme: str, *, persist: bool = True) -> None:
        self.theme = "light" if theme == "light" else "dark"
        self.setStyleSheet(STYLE_LIGHT if self.theme == "light" else STYLE_DARK)
        self.theme_button.setText("深色驾驶舱" if self.theme == "light" else "浅色模式")
        for chart in (self.training_chart, self.live_chart, self.course_chart, self.cadence_gauge):
            chart.set_theme(self.theme)
        if persist:
            self.settings.setValue("ui/theme", self.theme)
            self.settings.sync()

    def _toggle_theme(self) -> None:
        self._apply_theme("light" if self.theme == "dark" else "dark")

    @staticmethod
    def _stage_labels(column):
        labels = [RideLabel() for _ in range(3)]
        for label in labels:
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            column.addWidget(label)
        return labels

    def resizeEvent(self, event):
        super().resizeEvent(event)
        scale = min(1.65, max(.78, min(self.width() / 1200, self.height() / 810)))
        for caption in self.chart_captions:
            caption.setVisible(self.height() >= 755)

        def size(label, px, weight=700):
            label.setStyleSheet(f"font-size: {round(px * scale)}px; font-weight: {weight};")
        for label in (self.stage_heading, self.time_heading, self.next_heading):
            size(label, 20)
        for label in (self.stage_name, self.stage_next):
            size(label, 32)
        for label in (self.stage_goal, self.next_goal):
            size(label, 27)
        size(self.stage_time, 62)
        size(self.ride_time, 16, 600)
        for metric in self.metrics.values():
            size(metric.name, 19, 600)
            size(metric.value, 68)
            size(metric.detail, 14, 500)

    def _stage_goal(self, stage):
        if not stage:
            return ""
        tr = self.trainer
        if stage.resistance is not None and (tr.mode == "resistance" or stage.start_ftp is None):
            goal = f"{tr.preset_gear(stage.resistance)} 档"
        else:
            goal = self._stage_power(stage)
        if stage.cadence:
            goal += "   " + cadence_label(stage.cadence)
        return goal

    def _training_view(self) -> QWidget:
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        stages = QHBoxLayout()
        stages.setSpacing(10)
        current, left = panel()
        current.setObjectName("current")
        timer, middle = panel()
        self.upcoming, right = panel()
        self.upcoming.setObjectName("upcoming")
        self.stage_heading, self.stage_name, self.stage_goal = self._stage_labels(left)
        self.time_heading, self.stage_time, self.ride_time = self._stage_labels(middle)
        self.stage_progress = QProgressBar()
        self.stage_progress.setRange(0, 1000)
        self.stage_progress.setValue(0)
        self.stage_progress.setTextVisible(False)
        self.stage_progress.setFixedHeight(6)
        self.total_progress = QProgressBar()
        self.total_progress.setObjectName("totalProgress")
        self.total_progress.setRange(0, 1000)
        self.total_progress.setValue(0)
        self.total_progress.setTextVisible(False)
        self.total_progress.setFixedHeight(4)
        middle.addWidget(self.stage_progress)
        middle.addWidget(self.total_progress)
        self.next_heading, self.stage_next, self.next_goal = self._stage_labels(right)
        stages.addWidget(current, 36)
        stages.addWidget(timer, 28)
        stages.addWidget(self.upcoming, 36)
        layout.addLayout(stages)

        self.course_caption = RideLabel()
        self.course_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.course_caption.setProperty("muted", True)
        self.course_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.course_caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.course_caption)
        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        self.cadence_gauge = CadenceGauge()
        self.metrics = {
            "hr": Metric("心率", "pink"),
            "power": Metric("实时功率", "green"),
            "target": Metric("目标功率", "blue"),
            "cadence": Metric("踏频", "amber", extra_widget=self.cadence_gauge),
            "resistance": Metric("回报档位", "violet"),
        }
        for metric in self.metrics.values():
            metrics.addWidget(metric.frame, 1)
        layout.addLayout(metrics)
        self.training_chart = WorkoutChart()
        self.live_chart = LiveChart()
        self.chart_captions = []
        charts = QHBoxLayout()
        for title, chart in (("课程进度", self.training_chart), ("实时曲线   /   近 3 分钟", self.live_chart)):
            frame, column = panel()
            caption = QLabel(title)
            caption.setObjectName("libraryTitle")
            column.addWidget(caption)
            self.chart_captions.append(caption)
            chart.setMinimumHeight(96)
            column.addWidget(chart, 1)
            charts.addWidget(frame, 1)
        layout.addLayout(charts, 1)

        controls, control_layout = panel()
        actions = QHBoxLayout()
        self.start_button = QPushButton("开始训练")
        self.start_button.setObjectName("primary")
        self.arm_button = QPushButton("踩踏启动")
        self.arm_button.setToolTip("选好带预设档位的课程。点一次后上车，最多等待 4 分钟；录不到车端数据时用旋钮跟练。")
        self.pause_button = QPushButton("暂停")
        self.skip_button = QPushButton("跳过阶段")
        self.end_button = QPushButton("结束并导出")
        self.end_button.setObjectName("end")
        self.start_button.clicked.connect(lambda: self._start())
        self.arm_button.clicked.connect(self._arm)
        self.pause_button.clicked.connect(lambda: self._action(self.trainer.toggle_pause))
        self.skip_button.clicked.connect(lambda: self._action(self.trainer.skip))
        self.end_button.clicked.connect(lambda: self._action(self.trainer.stop))
        for button in (self.start_button, self.arm_button, self.pause_button, self.skip_button, self.end_button):
            actions.addWidget(button)
        actions.addStretch()
        self.intensity = spin(50, 150, 100, " %")
        self.intensity.setAccessibleName("目标强度")
        self.intensity.valueChanged.connect(lambda value: setattr(self.trainer, "intensity", value))
        actions.addWidget(muted("目标强度"))
        actions.addWidget(self.intensity)
        control_layout.addLayout(actions)

        modes = QHBoxLayout()
        self.mode = QComboBox()
        for label, key in (("手动", "manual"), ("课程阻力", "resistance"), ("功率映射", "mapping")):
            self.mode.addItem(label, key)
        self.mode.currentIndexChanged.connect(lambda _: self._set_control_mode())
        self._update_mapping_option()
        self.gear = spin(1, 32, 5, " 档")
        self.gear.setAccessibleName("手动档位")
        self.manual_button = QPushButton("设定阻力")
        self.manual_button.clicked.connect(lambda: self._launch(self.trainer.manual_apply(self.gear.value())))
        self.auto_button = QPushButton("恢复自动")
        self.auto_button.clicked.connect(lambda: self.trainer.resume_automatic())
        self.command = muted()
        self.command.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for item in (muted("控制模式"), self.mode, self.gear, self.manual_button, self.auto_button):
            modes.addWidget(item)
        modes.addWidget(self.command, 1)
        control_layout.addLayout(modes)
        layout.addWidget(controls)
        return view

    def _course_view(self) -> QWidget:
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.import_button = QPushButton("导入 ZWO")
        self.sample_button = QPushButton("1 分钟试骑")
        self.sweet_button = QPushButton("45 分钟甜区")
        self.clear_button = QPushButton("取消选课")
        self.course_arm_button = QPushButton("踩踏启动")
        self.course_arm_button.setObjectName("primary")
        self.import_button.clicked.connect(self._pick_course)
        self.sample_button.clicked.connect(lambda: self._load_course(self.examples / "quick-check.zwo"))
        self.sweet_button.clicked.connect(self._sweet_spot)
        self.clear_button.clicked.connect(lambda: self._set_workout(None))
        self.course_arm_button.clicked.connect(self._arm)
        self.course_name = QLabel("自由骑")
        self.course_name.setTextFormat(Qt.TextFormat.PlainText)
        self.course_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.course_name.setObjectName("courseTitle")
        bar.addWidget(self.course_name, 1)
        for item in (self.sample_button, self.sweet_button, self.clear_button):
            bar.addWidget(item)
        bar.addWidget(self.course_arm_button)
        layout.addLayout(bar)
        content = QHBoxLayout()
        library_panel, library_layout = panel()
        library_panel.setMinimumWidth(286)
        library_panel.setMaximumWidth(370)
        heading = QHBoxLayout()
        self.library_title = QLabel("课程库")
        self.library_title.setObjectName("libraryTitle")
        heading.addWidget(self.library_title, 1)
        heading.addWidget(self.import_button)
        library_layout.addLayout(heading)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索课程名或文件名")
        library_layout.addWidget(self.search)
        self.course_library = QListWidget()
        self.course_library.setAccessibleName("已导入的课程")
        self.course_library.currentItemChanged.connect(self._select_library_course)
        self.course_library.itemActivated.connect(self._open_selected)
        self.course_library.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.search.textChanged.connect(self._filter_courses)
        self.search.returnPressed.connect(self._choose_match)
        QShortcut(QKeySequence("Delete"), self.course_library, activated=self._delete_library_course,
                  context=Qt.ShortcutContext.WidgetShortcut)
        library_layout.addWidget(self.course_library, 1)
        self.library_empty = muted("导入过的课程会显示在这里")
        library_layout.addWidget(self.library_empty)
        library_layout.addWidget(muted("单击选课   /   双击进入训练页"))
        enter = QPushButton("进入训练页   →")
        enter.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        library_layout.addWidget(enter)
        content.addWidget(library_panel, 2)
        detail = QVBoxLayout()
        self.course_chart = WorkoutChart()
        self.course_chart.setMinimumHeight(164)
        detail.addWidget(self.course_chart)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["阶段", "时长", "目标／参考功率", "建议踏频", "预设档位", "偏移后档位"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.itemChanged.connect(self._stage_edit)
        detail.addWidget(self.table, 1)
        content.addLayout(detail, 5)
        layout.addLayout(content, 1)
        presets = QHBoxLayout()
        self.default_gear = spin(1, 32, 5, " 档")
        self.offset = spin(-31, 31, 0, " 档")
        self.default_gear.setAccessibleName("默认课程档位")
        self.offset.setAccessibleName("课程档位偏移")
        self.default_gear.valueChanged.connect(self._set_default_gear)
        self.offset.valueChanged.connect(self._set_course_offset)
        for item in (muted("默认课程档位"), self.default_gear, muted("整体偏移"), self.offset,
                     muted("双击预设档位可编辑。留空使用默认值，自由骑留空时保持档位。")):
            presets.addWidget(item)
        presets.addStretch(1)
        layout.addLayout(presets)
        self.course_warnings = muted()
        self.course_warnings.setWordWrap(True)
        layout.addWidget(self.course_warnings)
        return view

    def _device_view(self) -> QWidget:
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 8, 0, 0)
        row = QHBoxLayout()
        self.mock_button = QPushButton()
        self.mock_button.clicked.connect(lambda: self._launch(self.switch_mode(not self.mock_mode)))
        self.scan_button = QPushButton("扫描 BLE")
        self.scan_button.clicked.connect(lambda: self._launch(self.scan()))
        row.addWidget(self.mock_button)
        row.addWidget(self.scan_button)
        self.scan_info = muted()
        row.addWidget(self.scan_info, 1)
        layout.addLayout(row)

        self.selectors = {}
        self.device_details = {}
        for role, title in (("bike", "单车 · FTMS"), ("hr", "心率设备 · Heart Rate Service")):
            frame, body = panel()
            body.addWidget(QLabel(title))
            controls = QHBoxLayout()
            selection = QComboBox()
            selection.setAccessibleName(title)
            selection.setPlaceholderText("扫描后选择设备")
            self.selectors[role] = selection
            connect = QPushButton("连接")
            disconnect = QPushButton("断开")
            connect.clicked.connect(lambda _, kind=role: self._launch(self.choose(kind)))
            disconnect.clicked.connect(lambda _, kind=role: self._launch(self.connections.disconnect(kind)))
            controls.addWidget(selection, 1)
            controls.addWidget(connect)
            controls.addWidget(disconnect)
            body.addLayout(controls)
            self.device_details[role] = muted()
            self.device_details[role].setWordWrap(True)
            body.addWidget(self.device_details[role])
            layout.addWidget(frame)

        settings, body = panel()
        fields = QGridLayout()
        ftp = spin(1, 1500, self.trainer.ftp, " W")
        ftp.setAccessibleName("FTP")
        ftp.valueChanged.connect(self._ftp_changed)
        max_hr = spin(0, 254, self.trainer.max_heart_rate, " bpm")
        max_hr.setAccessibleName("最大心率")
        max_hr.setSpecialValueText("未设置")
        max_hr.valueChanged.connect(self._set_max_hr)
        hr_settings = QHBoxLayout()
        hr_settings.addWidget(muted("最大心率"))
        hr_settings.addWidget(max_hr)
        hr_settings.addStretch(1)
        map_button = QPushButton("导入标定 JSON / CSV")
        map_button.clicked.connect(self._import_map)
        self.calibration_button = QPushButton("功率标定")
        self.calibration_button.clicked.connect(self._calibrate)
        self.feedback = QCheckBox("允许单档反馈修正")
        self.feedback.setToolTip("使用实时 FTMS 功率，需合格标定表与回报档位")
        self.feedback.toggled.connect(lambda enabled: setattr(self.trainer, "feedback_enabled", enabled))
        self.map_status = muted()
        self.map_status.setWordWrap(True)
        fields.addWidget(muted("骑行 FTP"), 0, 0)
        fields.addWidget(ftp, 0, 1)
        fields.addLayout(hr_settings, 0, 2)
        fields.addWidget(map_button, 1, 0)
        fields.addWidget(self.calibration_button, 1, 1)
        fields.addWidget(self.map_status, 1, 2)
        self.output_label = muted(str(self.output))
        self.output_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        folder = QPushButton("更改记录目录")
        folder.clicked.connect(self._choose_output)
        open_button = QPushButton("打开记录目录")
        open_button.clicked.connect(self._show_output)
        fields.addWidget(folder, 2, 0)
        fields.addWidget(open_button, 2, 1)
        fields.addWidget(self.output_label, 2, 2)
        fields.addWidget(self.feedback, 3, 0, 1, 3)
        fields.setColumnStretch(2, 1)
        body.addLayout(fields)
        layout.addWidget(settings)

        output = QHBoxLayout()
        self.recover_button = QPushButton("恢复并导出")
        self.recover_button.clicked.connect(lambda: self._launch(self.recover()))
        diag = QPushButton("导出诊断")
        diag.clicked.connect(self._diagnostics)
        self.report_button = QPushButton("上次训练报告")
        self.report_button.setEnabled(False)
        self.report_button.clicked.connect(self._show_report)
        output.addWidget(self.recover_button)
        output.addWidget(diag)
        output.addWidget(self.report_button)
        output.addStretch()
        layout.addLayout(output)
        layout.addStretch(1)
        return view

    def _use_profile(self) -> None:
        if self.mock_mode:
            points = [(level, rpm, synthetic_power(level, rpm)) for level in range(1, 33)
                      for rpm in (50, 60, 70, 80, 90, 100, 110)]
            quality = [{"power_w": power, "samples": 12, "rmse_w": 0} for _, _, power in points]
            self.trainer.power_map = PowerMap.from_points(points, "mock", quality=quality)
        else:
            self.trainer.power_map = self.real_map

    def _update_mapping_option(self) -> None:
        item = self.mode.model().item(self.mode.findData("mapping"))
        available = self.trainer.mapping_available
        item.setEnabled(available)
        if available and self.trainer.power_map.source == "hr_estimate":
            item.setText("功率映射（心率估算）")
        else:
            item.setText("功率映射" if available else "功率映射（需标定）")
        self.mode.setToolTip("" if available else "功率映射需要标定。课程按档位换档请选择「课程阻力」。")
        if not available and self.mode.currentData() == "mapping":
            self.mode.setCurrentIndex(self.mode.findData("manual"))

    async def initialize(self) -> None:
        if self.mock_mode:
            await self.scan()
            await self.connections.select("bike", MOCK_BIKE)
            await self.connections.select("hr", MOCK_HR)
        else:
            for role in ("bike", "hr"):
                saved = self.settings.value(f"device/{role}", "")
                if saved:
                    try:
                        await self.connections.select(role, Identity(**json.loads(saved)))
                    except (ValueError, TypeError):
                        log.warning("忽略无效的已存设备 %s", role)
        self._update_mapping_option()
        self._update_course()

    async def switch_mode(self, simulated: bool) -> None:
        if self.trainer.active or self.armed_at is not None or self._switching or self._scanning:
            return
        self._switching = True
        self.mock_button.setEnabled(False)
        try:
            await self.connections.close()
            self.mock_mode = simulated
            self.trainer.connections = Connections(MockTransport() if simulated else BleakTransport())
            self._use_profile()
            self._update_mapping_option()
            self.feedback.setChecked(False)
            for combo in self.selectors.values():
                combo.clear()
            self.scan_info.clear()
            await self.initialize()
        finally:
            self._switching = False

    async def scan(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self.scan_button.setEnabled(False)
        self.scan_info.setText("扫描中…")
        try:
            connection = self.connections
            found = await connection.scan(refresh=True)
            if self.connections is not connection:
                return
            for role, combo in self.selectors.items():
                selected = connection.links[role].selection or combo.currentData()
                combo.clear()
                for dev in sorted(found, key=lambda item: item.identity.name):
                    if dev.matches(role):
                        combo.addItem(f"{dev.identity.name}  ·  {dev.identity.address}", dev.identity)
                        if dev.identity == selected:
                            combo.setCurrentIndex(combo.count() - 1)
            self.scan_info.setText(f"发现单车 {self.selectors['bike'].count()} 台、心率设备 {self.selectors['hr'].count()} 台")
        except Exception as exc:
            log.warning("BLE 扫描失败: %s", exc)
            self.scan_info.setText(f"扫描失败 · {exc}")
        finally:
            self._scanning = False
            self.scan_button.setEnabled(True)

    async def choose(self, role) -> None:
        if self._switching:
            return
        device = self.selectors[role].currentData()
        if device:
            if not self.mock_mode:
                self.settings.setValue(f"device/{role}", json.dumps(asdict(device), ensure_ascii=False))
                self.settings.sync()
            await self.connections.select(role, device)
            self._update_mapping_option()
            self._update_course()
        else:
            self.scan_info.setText("请先扫描并选择设备")

    def _fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _pick_course(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "导入课程", "", "Zwift 课程 (*.zwo)")
        if filename:
            try:
                self._import_course(Path(filename))
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "ZWO 导入失败", str(exc))

    def _import_course(self, source: Path) -> None:
        data = read_workout_file(source)
        workout = parse_workout(data, source.stem)
        self.course_dir.mkdir(parents=True, exist_ok=True)
        stem = source.stem[:100]
        path = self.course_dir / f"{stem}.zwo"
        suffix = 2
        while path.exists() or path.with_suffix("").is_dir():
            if path.is_file() and read_workout_file(path) == data:
                break
            path = self.course_dir / f"{stem} ({suffix}).zwo"
            suffix += 1
        if not path.exists():
            atomic_write(path, data)
        self.search.clear()
        item = self._library_item(path, workout)
        with QSignalBlocker(self.course_library):
            self.course_library.setCurrentItem(item)
        self._select_library_course(item)
        self.course_library.scrollToItem(item)

    def _library_item(self, path: Path, workout) -> QListWidgetItem:
        for index in range(self.course_library.count()):
            item = self.course_library.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == path.name:
                return item
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, path.name)
        item.setToolTip(f"{workout.name}\n{path.name}")
        item.setSizeHint(QSize(0, 76))
        item.setData(Qt.ItemDataRole.AccessibleTextRole, workout.name)
        self.course_library.addItem(item)
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(12, 6, 6, 6)
        labels = QVBoxLayout()
        title = QLabel()
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setText(workout.name)
        title.setWordWrap(True)
        title.setMaximumHeight(40)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.setStyleSheet("font-weight: 600;")
        labels.addWidget(title)
        labels.addWidget(muted(f"{mmss(ceil(workout.seconds))}    /    {len(workout.stages)} 段"))
        line.addLayout(labels, 1)
        remove = QPushButton("删除")
        remove.setObjectName("trash")
        remove.setAccessibleName("删除 " + workout.name)
        remove.clicked.connect(lambda: self._delete_library_course(item))
        line.addWidget(remove)
        self.course_library.setItemWidget(item, row)
        self.library_title.setText(f"课程库   {self.course_library.count()}")
        self.library_empty.hide()
        return item

    def _restore_course_library(self) -> None:
        selected = self.settings.value("course/selected", "")
        for path in sorted(self.course_dir.glob("*.zwo"), reverse=True):
            try:
                item = self._library_item(path, load_workout(path))
            except (OSError, ValueError) as exc:
                log.warning("无法读取课程库项目 %s：%s", path.name, exc)
                continue
            if path.name == selected:
                self.course_library.setCurrentItem(item)

    def _select_library_course(self, item: QListWidgetItem | None) -> None:
        if item is None or self.trainer.active or self.armed_at is not None:
            return
        path = self.course_dir / item.data(Qt.ItemDataRole.UserRole)
        try:
            workout = load_workout(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "课程加载失败", str(exc))
            return
        self._set_workout(workout, library=True)
        self.settings.setValue("course/selected", path.name)
        self.settings.sync()
        if all(stage.resistance is not None for stage in workout.stages):
            self.mode.setCurrentIndex(self.mode.findData("resistance"))
        elif self.trainer.mode == "resistance":
            self.mode.setCurrentIndex(self.mode.findData("manual"))
        cues = path.with_suffix("")
        if cues.is_dir():
            self._voice_workout = workout
            self._cue_dir = cues
        self._update_course()

    def _filter_courses(self, text):
        query = text.strip().casefold()
        count = 0
        for i in range(self.course_library.count()):
            item = self.course_library.item(i)
            match = query in item.toolTip().casefold()
            item.setHidden(not match)
            count += match
        self.library_title.setText(f"课程库   {count}")
        self.library_empty.setText("没有匹配的课程" if query else "导入过的课程会显示在这里")
        self.library_empty.setVisible(not count)

    def _choose_match(self):
        for i in range(self.course_library.count()):
            if not self.course_library.item(i).isHidden():
                self.course_library.setCurrentRow(i)
                self.course_library.setFocus()
                break

    def _open_selected(self, item):
        if self.settings.value("course/selected") == item.data(Qt.ItemDataRole.UserRole):
            self.tabs.setCurrentIndex(0)

    def _delete_library_course(self, item=None) -> None:
        if item is None:
            item = self.course_library.currentItem()
            if item is not None and item.isHidden():
                return
        if item is None or self.trainer.active or self.armed_at is not None:
            return
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self, "删除课程", f"将以下课程移入回收站？\n\n{item.toolTip()}\n\n保留原始文件和训练记录。",
            buttons.Yes | buttons.Cancel, buttons.Cancel,
        )
        if answer != buttons.Yes:
            return
        path = self.course_dir / item.data(Qt.ItemDataRole.UserRole)
        if path.exists() and not QFile(str(path)).moveToTrash():
            QMessageBox.warning(self, "删除课程失败", "无法将课程移入回收站。")
            return

        with QSignalBlocker(self.course_library):
            self.course_library.takeItem(self.course_library.row(item))
            if self.settings.value("course/selected") == path.name:
                self._set_workout(None)
        self._filter_courses(self.search.text())
        cues = path.with_suffix("")
        if cues.is_dir() and not QFile(str(cues)).moveToTrash():
            QMessageBox.warning(self, "课程已删除", "课程已移入回收站，关联语音未能一同移入。")

    def _load_course(self, path: Path) -> None:
        try:
            self._set_workout(load_workout(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "ZWO 导入失败", str(exc))

    def _sweet_spot(self) -> None:
        self._load_course(self.examples / "s16-sweet-spot-45.zwo")
        if self.trainer.workout and self.trainer.workout.name == "S16 甜区试骑 · 45 分钟":
            self._voice_workout = self.trainer.workout
            self._cue_dir = self.examples / "s16-sweet-spot-cues"
            self.mode.setCurrentIndex(self.mode.findData("resistance"))
            self.offset.setValue(0)
            self.tabs.setCurrentIndex(0)

    def _set_workout(self, workout, *, library=False) -> None:
        if self.trainer.active or self.armed_at is not None:
            return
        self.trainer.clock = None
        self.trainer.workout = workout
        self._voice_workout = self._cue_dir = None
        if not library:
            with QSignalBlocker(self.course_library):
                self.course_library.setCurrentRow(-1)
            self.settings.remove("course/selected")
            self.settings.sync()
        self._update_course()

    def _load_planning_grid(self, path: Path) -> None:
        self.planning_grid = {}
        if self.real_map and self.real_map.source == "hr_estimate":
            try:
                self.planning_grid = read_grid(path, self.real_map.version)
            except (sqlite3.Error, ValueError):
                log.exception("无法读取骑行参考网格")

    def _grid_tip(self, stage) -> str:
        tr = self.trainer
        if (not self.planning_grid or not stage.cadence or stage.resistance is None
                or tr.power_map is not self.real_map or tr.mode != "resistance"):
            return ""
        gear = tr.stage_gear(stage)
        rpm = round(sum(stage.cadence) / 2)
        point = self.planning_grid.get((gear, rpm))
        if not point:
            return ""
        watts, bpm, basis, rides, support = point
        origin = {"sample": f"车报采样 {rides} 次骑行", "interpolation": "插值",
                  "projection": "外推，待实骑验证"}[basis]
        heart = f"约 {bpm} bpm" if bpm is not None else "超出范围"
        return (f"{gear} 档 · {rpm} rpm · 估算 {watts:g} W（{origin}）\n"
                f"预计稳态心率 {heart} · 邻近功率有 {support} 次骑行参照")

    def _update_course(self) -> None:
        workout = self.trainer.workout
        self.course_name.setText(f"{workout.name}  ·  {mmss(workout.seconds)}" if workout else "自由骑")
        self.course_name.setToolTip(workout.name if workout else "")
        self.course_warnings.setText("；".join(workout.warnings) if workout else "")
        with QSignalBlocker(self.table):
            stages = workout.stages if workout else ()
            self.table.setRowCount(len(stages))
            for i, stage in enumerate(stages):
                for j, value in enumerate((stage.name, mmss(ceil(stage.seconds)), self._course_power(stage),
                                           cadence_label(stage.cadence), str(stage.resistance or ""),
                                           self._course_gear_label(stage))):
                    item = QTableWidgetItem(value)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if j == 2:
                        item.setToolTip(self._grid_tip(stage))
                    if j != 4:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(i, j, item)

    def _course_gear_label(self, stage) -> str:
        gear = self.trainer.stage_gear(stage)
        return f"{gear} 档" if gear is not None else "—"

    def _course_power(self, stage) -> str:
        tr = self.trainer
        if stage.start_ftp is not None or stage.resistance is None:
            return self._stage_power(stage)
        if (reference := tr.reference_power(stage)) is not None:
            return f"约 {reference} W"
        if not tr.mapping_available:
            return "暂无本车映射"
        gear = tr.stage_gear(stage)
        grid = tr.power_map.grid
        if not min(grid) <= gear <= max(grid):
            return "该档未标定"
        if stage.cadence is None:
            return "未设建议踏频"
        return "建议踏频无映射" if tr.mode == "resistance" else "仅课程阻力模式显示"

    def _stage_power(self, stage) -> str:
        if stage is None:
            return "—"
        a = stage.watts(0, self.trainer.ftp, self.trainer.intensity)
        b = stage.watts(stage.seconds, self.trainer.ftp, self.trainer.intensity)
        if a is None:
            reference = self.trainer.reference_power(stage)
            if reference is not None:
                return f"约 {reference} W"
            return f"{stage.resistance} 档" if stage.resistance is not None else "自由配速"
        return f"{a} W" if a == b else f"{a} → {b} W"

    def _set_control_mode(self) -> None:
        self.trainer.set_mode(self.mode.currentData())
        self._update_course()

    def _set_course_offset(self, value: int) -> None:
        self.trainer.offset = value
        self._update_course()

    def _set_default_gear(self, value: int) -> None:
        self.trainer.resistance = value
        self._update_course()

    def _stage_edit(self, item: QTableWidgetItem) -> None:
        workout = self.trainer.workout
        if self.trainer.active or not workout or item.column() != 4:
            return
        original = workout.stages[item.row()]
        value = item.text().strip()
        if value and (not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 32):
            with QSignalBlocker(self.table):
                item.setText(str(original.resistance or ""))
            self.course_warnings.setText("预设档位须为 1–32，或留空")
            return
        stages = list(workout.stages)
        stages[item.row()] = replace(original, resistance=int(value) if value else None)
        self.trainer.workout = replace(workout, stages=tuple(stages))
        row = item.row()
        with QSignalBlocker(self.table):
            self.table.item(row, 2).setText(self._course_power(stages[row]))
            self.table.item(row, 2).setToolTip(self._grid_tip(stages[row]))
            self.table.item(row, 5).setText(self._course_gear_label(stages[row]))
        self.course_warnings.setText("；".join(workout.warnings))

    def _ftp_changed(self, value: int) -> None:
        self.trainer.ftp = value
        self.settings.setValue("ftp", value)
        self.settings.sync()
        self._update_course()

    def _set_max_hr(self, value: int) -> None:
        self.trainer.max_heart_rate = value
        self.settings.setValue("maxHeartRate", value)
        self.settings.sync()

    def _import_map(self) -> None:
        if self.trainer.active or self.mock_mode:
            self._export_result = "请在实机模式、训练开始前导入 S16 标定"
            return
        filename, _ = QFileDialog.getOpenFileName(self, "导入 S16 标定", "", "标定表 (*.json *.csv)")
        if not filename:
            return
        try:
            profile = PowerMap.load(Path(filename))
            if profile.source == "mock":
                raise ValueError("模拟表只能用于模拟设备")
            self.apply_profile(profile, Path(filename))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "标定导入失败", str(exc))

    def apply_profile(self, profile: PowerMap, path: Path) -> None:
        self.trainer.power_map = profile
        self._update_mapping_option()
        self.feedback.setChecked(False)
        if not self.mock_mode:
            self.real_map = profile
            self._load_planning_grid(path)
            self.settings.setValue("calibration", str(path))
            self.settings.sync()
        self._export_result = f"已应用标定 · {path}"
        self._update_course()

    def _calibrate(self) -> None:
        if not self.trainer.active and not self.trainer.busy and self.connections.can_control:
            self.calibration_dialog = CalibrationDialog(self)
            self.calibration_dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.calibration_dialog.finished.connect(lambda: setattr(self, "calibration_dialog", None))
            self.calibration_dialog.open()

    def _choose_output(self) -> None:
        target = QFileDialog.getExistingDirectory(self, "选择记录目录", str(self.output))
        if target:
            self.output = Path(target)
            self.settings.setValue("output", target)
            self.settings.sync()
            self.output_label.setText(target)
            self.output_label.setToolTip(target)

    def _show_output(self) -> None:
        try:
            self.output.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output)))
        except OSError as exc:
            self._export_result = str(exc)

    def _refresh_pending(self) -> None:
        self.pending = sorted((self.data_dir / "pending").glob("*.pending.jsonl"))

    async def _export(self, path: Path, override_output: Path | None = None) -> None:
        self._export_result = "正在导出并复读校验 FIT…"
        try:
            fit = await asyncio.to_thread(export_activity, path, override_output)
            self.last_fit = fit
            self.report_button.setEnabled(True)
            self._export_result = f"已导出并校验 · {fit}"
        except Exception as exc:
            log.exception("导出 FIT 失败，保留恢复记录")
            self._export_result = f"导出失败，已保留恢复记录 · {exc}"
        else:
            profile = self.real_map
            if not self.mock_mode and profile and profile.source == "hr_estimate":
                active_path = Path(self.settings.value("calibration"))
                try:
                    updated = await asyncio.to_thread(update_from_export, active_path, fit)
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                    log.exception("已保存训练记录，心率参照映射复算失败")
                    self._export_result += " · 映射复算失败"
                else:
                    if updated is not None and self.real_map is profile:
                        self.real_map = self.trainer.power_map = updated
                        self._load_planning_grid(active_path)
                        self._update_mapping_option()
                        self._update_course()
                        self._export_result += " · 心率参照映射已复算"
        finally:
            self._refresh_pending()

    async def recover(self) -> None:
        if self.trainer.active or (self.export_task and not self.export_task.done()):
            return
        self.export_task = asyncio.current_task()
        self._refresh_pending()
        for path in self.pending:
            await self._export(path, self.output)

    def _show_report(self) -> None:
        try:
            meta = json.loads(self.last_fit.with_suffix(".json").read_text(encoding="utf-8"))
            result = meta["analysis"]
        except (OSError, KeyError, ValueError) as exc:
            self._export_result = f"无法读取训练报告 · {exc}"
            return

        def shown(value, unit=""):
            return f"{value:g}{unit}" if value is not None else "—"

        def avgmax(key, unit):
            info = result[key]
            return f"{shown(info['average'])} / {shown(info['max'], unit)}"

        power_names = {"ftms": "单车上报（精度待验证）", "mock_ftms": "模拟上报",
                       "mock_estimated": "模拟估算", "estimated": "模型估算", "external_meter": "外部功率计",
                       "hr_estimated": "心率参照估算"}
        source = "、".join(power_names.get(tag, tag) for tag in result["power_sources"]) or "—"
        hr_zones = result.get("max_hr_zone_s")
        decoupling = result.get("aerobic_decoupling_pct")
        dec_basis = {"power": "功率/心率", "gear_cadence": "档位×踏频/心率"}.get(result.get("decoupling_basis"), "")
        dec_text = f"{decoupling:+.1f}%" if decoupling is not None else "—"
        dec_hint = (f"{dec_basis} · " + ("有氧稳健" if decoupling <= 5 else "轻微漂移" if decoupling <= 8 else "心率漂移偏高")
                    if decoupling is not None else "需 ≥10 分钟有效骑行")

        dialog = QDialog(self)
        dialog.setWindowTitle("S16 训练分析报告")
        dialog.setMinimumWidth(620)
        dialog.setStyleSheet(self.styleSheet())
        root = QVBoxLayout(dialog)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        course_name = (meta.get("workout") or {}).get("name") or "自由骑行"
        header = QLabel(course_name)
        header.setObjectName("courseTitle")
        root.addWidget(header)
        sub = muted(f"有效 {mmss(meta['timer_s'])}  ·  总经过 {mmss(meta['elapsed_s'])}  ·  完成率 {shown(result['course_completion_pct'], '%')}")
        root.addWidget(sub)

        grid = QGridLayout()
        grid.setSpacing(10)
        cards = [
            ("均 / 最大心率", avgmax("heart_rate", " bpm"), "pink", f"覆盖 {mmss(result['heart_rate']['coverage_s'])}"),
            ("平均踏频", shown(result["cadence"]["average"], " rpm"), "amber", f"最高 {shown(result['cadence']['max'], ' rpm')}"),
            ("心率负荷 TRIMP", shown(result.get("hr_trimp")), "green", "Banister 心率负荷（非外置功率TSS）"),
            ("有氧解耦率", dec_text, "blue", dec_hint),
            ("均 / 最高功率", avgmax("power", " W"), "green", source),
            ("心率估算消耗", shown(result.get("est_kcal_hr"), " kcal"), "violet",
             f"NP {shown(result['np_w'], ' W')} · TSS {shown(result['tss'])}"),
        ]
        for idx, (label_txt, val_txt, col, detail_txt) in enumerate(cards):
            card = QFrame()
            card.setObjectName("kpiCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(3)
            cl.addWidget(muted(label_txt))
            val = QLabel(val_txt)
            val.setObjectName("metricValue")
            val.setProperty("color", col)
            val.setStyleSheet("font-size: 22px; font-weight: 800;")
            cl.addWidget(val)
            d_lbl = muted(detail_txt)
            d_lbl.setStyleSheet("font-size: 12px;")
            cl.addWidget(d_lbl)
            grid.addWidget(card, idx // 3, idx % 3)
        root.addLayout(grid)

        if hr_zones:
            z_frame, z_lay = panel()
            z_lay.addWidget(QLabel("心率区间分布（Z1–Z5）"))
            total_z = max(1.0, sum(hr_zones))
            for i, secs in enumerate(hr_zones):
                row_l = QHBoxLayout()
                row_l.setSpacing(8)
                nm = QLabel(HR_ZONE_NAMES[i])
                nm.setFixedWidth(74)
                bar = QProgressBar()
                bar.setRange(0, 1000)
                bar.setValue(int(round(1000 * secs / total_z)))
                bar.setTextVisible(False)
                bar.setFixedHeight(10)
                bar.setStyleSheet(f"QProgressBar::chunk {{ background: {HR_ZONE_COLORS[i]}; border-radius: 4px; }}")
                tm = muted(f"{mmss(secs)} ({round(100 * secs / total_z)}%)")
                tm.setFixedWidth(92)
                tm.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                row_l.addWidget(nm)
                row_l.addWidget(bar, 1)
                row_l.addWidget(tm)
                z_lay.addLayout(row_l)
            root.addWidget(z_frame)

        note_text = "功率口径校验：已通过外部功率计验证。" if result["trusted_power"] else (
            "功率口径校验：当前非独立功率计实测，IF / TSS 保持留空不伪造；请优先参考 TRIMP、心率区间与有氧解耦率跟踪进步。"
        )
        note = muted(note_text)
        note.setWordWrap(True)
        root.addWidget(note)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        close_btn = QPushButton("关闭报告")
        close_btn.setObjectName("primary")
        close_btn.clicked.connect(dialog.accept)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)
        dialog.exec()

    def _diagnostics(self) -> None:
        suggested = self.output / "S16-BLE-诊断.zip"
        name, _ = QFileDialog.getSaveFileName(self, "导出诊断", str(suggested), "ZIP (*.zip)")
        if name:
            try:
                with zipfile.ZipFile(name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for log_path in sorted(self.data_dir.glob("trainer.log*")):
                        archive.write(log_path, log_path.name)
                    archive.writestr("devices.txt", "\n".join(
                        f"{role} {link.status} {link.error}" for role, link in self.connections.links.items()))
                self._export_result = f"已导出 · {name}"
            except OSError as exc:
                self._export_result = str(exc)

    def _can_start(self) -> bool:
        return (not self.trainer.active and not self.trainer.busy and not self._switching and not self._closing
                and self.calibration_dialog is None and (not self.export_task or self.export_task.done()))

    def _can_arm(self) -> bool:
        workout = self.trainer.workout
        return (self._can_start() and self.trainer.mode == "resistance" and workout is not None
                and all(stage.resistance is not None for stage in workout.stages))

    def _arm(self) -> None:
        if self.armed_at is not None:
            self.armed_at = None
            self.ride_notice.hide()
        elif self._can_arm():
            now = self.connections.now()
            self._export_result = ""
            self.tabs.setCurrentIndex(0)
            log.info("已预备踩踏启动 · %s", self.trainer.workout.name)
            if self.trainer.hands_free_ready(now, now - DATA_TIMEOUT):
                self._start(hands_free=True)
            else:
                self.armed_at = now
                self._notice("准备骑行", "等待踩踏 · 尚未计时", "#b5dbff")

    def _start(self, *, hands_free=False) -> None:
        if not self._can_start() or self.armed_at is not None:
            return
        self._export_result = ""
        self.live_chart.reset()
        self._live_trimp = 0.0
        self._last_trimp_ts = None
        self._last_cue = None
        self._cue_after = 0.0
        self._announced_handover = False
        sample = self._action(lambda: self.trainer.start(self.output, hands_free=hands_free))
        if sample:
            self.live_chart.append(sample)
            self._notice("训练开始", "计时已启动", "#75edbe")
            if not hands_free or self.trainer.workout is not self._voice_workout:
                self._play_cue("start")
                self._last_cue = "stage-0"

    def _notice(self, heading, detail, color):
        label = self.ride_notice
        label.setStyleSheet(f"background: {color}; color: #0b1720; border-radius: 10px; padding: 14px 32px;")
        label.setText(f'<span style="font-size:32px;font-weight:700">{heading}</span>'
                      f'<br><span style="font-size:16px">{detail}</span>')
        label.adjustSize()
        label.move((self.centralWidget().width() - label.width()) // 2, (self.centralWidget().height() - label.height()) // 2 + 85)
        label.show()
        label.raise_()
        self.notice_timer.start(4500)

    def _play_cue(self, name: str) -> None:
        folder = self._cue_dir
        if name == "done" and folder and not (folder / "done.wav").is_file():
            folder = None
        if name in ("knob", "start", "stop") or folder is None:
            folder = self.examples / "s16-sweet-spot-cues"
        clip = folder / (name + ".wav")
        if sys.platform == "win32" and clip.is_file():
            try:
                winsound.PlaySound(str(clip), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                return
            except RuntimeError:
                log.warning("无法播放骑行口令 %s", name)
        QApplication.beep()

    def _ride_cues(self, now: float) -> None:
        tr = self.trainer
        clock = tr.clock
        if not tr.hands_free or clock is None:
            return
        if tr.active and tr.handover and not self._announced_handover:
            self._announced_handover = True
            self._last_cue = None
            self._cue_after = now + 3
            self._play_cue("knob")
            return
        if now < self._cue_after:
            return
        if clock.reason == "completed":
            cue = "done"
        elif clock.running and clock.stage:
            offset = max((t for t, _ in clock.stage.cues if t <= clock.stage_time(now)), default=0)
            cue = f"{clock.index}-{int(offset)}"
            if tr.workout is not self._voice_workout or tr.offset:
                cue = f"stage-{clock.index}"
        else:
            return
        if cue != self._last_cue:
            self._last_cue = cue
            self._play_cue(cue)

    def _action(self, action):
        try:
            return action()
        except OSError as exc:
            self.trainer.close_journal()
            self._refresh_pending()
            log.exception("训练记录写入中断")
            self._export_result = f"训练记录写入中断 · {exc}"
            return None

    def _tick(self) -> None:
        now = self.connections.now()
        if self.armed_at is not None and (now - self.armed_at >= ARM_SECONDS
                                         or self.trainer.hands_free_ready(now, self.armed_at)):
            self.armed_at = None
            self._start(hands_free=True)
        if sample := self._action(lambda: self.trainer.tick(now)):
            self.live_chart.append(sample)
        self._keep_display_on(self.trainer.active and self.trainer.clock.running)
        if self.trainer.finished:
            path, self.trainer.finished = self.trainer.finished, None
            clock = self.trainer.clock
            completed = clock.reason == "completed"
            self._notice("课程完成" if completed else "训练结束",
                         f"骑行用时  {mmss(clock.timer(now))}", "#75edbe" if completed else "#b5dbff")
            self._last_cue = "done"
            self._play_cue("done" if completed else "stop")
            self.export_task = self._launch(self._export(path))
        if (self.trainer.active and self.trainer.clock.running and self.trainer.mode != "manual"
                and not self.trainer.handover and not self.trainer.busy
                and (self.auto_task is None or self.auto_task.done())):
            self.auto_task = self._launch(self.trainer.apply_automatic())
        self._ride_cues(now)
        self._render(now)

    def _keep_display_on(self, active: bool) -> None:
        if sys.platform != "win32" or self._display_awake == active:
            return
        continuous, system_required, display_required = 0x80000000, 0x1, 0x2
        flags = continuous | system_required | display_required if active else continuous
        if windll.kernel32.SetThreadExecutionState(flags):
            self._display_awake = active
        else:
            log.warning("Windows 屏幕电源请求失败 · active=%s", active)

    def _render(self, now: float) -> None:
        tr = self.trainer
        clock = tr.clock
        connected = self.connections
        bike, heart = connected.bike, connected.hr
        telemetry = connected.telemetry
        hr = telemetry.heart_value(now)
        cadence = telemetry.bike_value("cadence", now)
        level = telemetry.bike_value("resistance", now)
        power, source, _ = tr.power(now)
        target = tr.target(now)
        percent = f"{round(100 * power / tr.ftp)}% FTP" if power is not None else "— % FTP"
        if source == "ftms":
            percent = "S16 车报功率"
        power_source = {None: "等待读数", "ftms": "FTMS 上报", "estimated": "模型估算",
                        "mock_ftms": "模拟上报", "mock_estimated": "模拟估算", "hr_estimated": "心率参照估算"}[source]
        if tr.mapping_available and tr.power_map.source == "hr_estimate":
            raw = telemetry.bike_value("power", now)
            percent = f"车报 {raw} W" if raw is not None else "等车报功率"
            if source is None and level is not None and cadence is not None:
                power_source = "估算表未覆盖"
        hr_age = max(0, now - telemetry.heart[1]) if telemetry.heart else None
        zone_idx = hr_zone_index(hr.bpm if hr else None, tr.max_heart_rate)
        if tr.active and clock and clock.running and hr and tr.max_heart_rate > DEFAULT_RESTING_HR:
            if self._last_trimp_ts is not None:
                dt = max(0.0, min(2.0, now - self._last_trimp_ts))
                hrr = max(0.0, min(1.2, (hr.bpm - DEFAULT_RESTING_HR) / (tr.max_heart_rate - DEFAULT_RESTING_HR)))
                from math import exp as _exp
                self._live_trimp += (dt / 60.0) * hrr * 0.64 * _exp(1.92 * hrr)
            self._last_trimp_ts = now
        else:
            self._last_trimp_ts = None

        zone_tag = f"{HR_ZONE_NAMES[zone_idx]} · " if zone_idx is not None else ""
        trimp_tag = f" · TRIMP {self._live_trimp:.1f}" if tr.active and self._live_trimp >= 0.5 else ""
        hr_detail = (f"{zone_tag}bpm{trimp_tag}" if hr else
                     "信号超时" if hr_age is not None and hr_age > DATA_TIMEOUT else
                     "接触不良" if telemetry.heart and telemetry.heart[0].contact is False else "未收到心率")
        device_info = (f"设备目标 {bike.target_status.value:g} 档" if bike.target_status else "等待设备状态")
        control_info = f" · 确认 {bike.ack.value:g}" if bike.ack else ""
        stage = clock.stage if clock and tr.active else None
        next_stage = clock.next_stage if clock and tr.active else tr.workout.stages[0] if tr.workout else None
        if clock and clock.end is not None and self.armed_at is None:
            next_stage = None
        display_stage = stage or next_stage
        if not tr.active and display_stage is not None:
            target = display_stage.watts(0, tr.ftp, tr.intensity)
        reference = tr.reference_power(display_stage) if target is None else None
        preset = tr.preset_gear(display_stage.resistance) if display_stage and display_stage.resistance is not None else None
        self.metrics["target"].name.setText(
            "参考功率" if reference is not None else "课程档位"
            if target is None and display_stage and display_stage.resistance is not None else "目标功率")
        if target is not None:
            target_detail = f"W · {round(100 * target / tr.ftp)}% FTP"
        elif reference is not None:
            target, target_detail = reference, f"W · {preset} 档 · {cadence_label(display_stage.cadence)}"
        elif preset is not None:
            target, target_detail = preset, "档 · 该阶段无功率目标"
        else:
            target_detail = "W · 无当前目标"

        cad_band = stage.cadence if stage and stage.cadence else (display_stage.cadence if display_stage and display_stage.cadence else None)
        self.cadence_gauge.set_state(cadence, cad_band)
        self.live_chart.set_cadence_band(cad_band)
        if cadence is not None and cad_band:
            if cadence < cad_band[0] - 2:
                cad_status = "偏低 · 护膝提频" if cadence < 68 else "略低 · 提频"
                self.metrics["cadence"].set_color("pink" if cadence < 68 else "amber")
            elif cadence > cad_band[1] + 3:
                cad_status = "偏高 · 轻收"
                self.metrics["cadence"].set_color("blue")
            else:
                cad_status = "命中目标"
                self.metrics["cadence"].set_color("green")
            cad_detail = f"{cad_status} · 目标 {cadence_label(cad_band)}"
        else:
            self.metrics["cadence"].set_color("amber")
            cad_detail = f"rpm · 目标 {cadence_label(cad_band)}" if cad_band else "rpm"

        data = {
            "hr": (hr.bpm if hr else None, hr_detail),
            "power": (power, f"W · {power_source} · {percent}"),
            "target": (target, target_detail),
            "cadence": (cadence, cad_detail),
            "resistance": (level, device_info + control_info),
        }
        for key, (value, detail) in data.items():
            self.metrics[key].value.setText(f"{value:g}" if value is not None else "—")
            self.metrics[key].detail.setText(detail)
            self.metrics[key].detail.setToolTip(detail)

        self.mode_badge.setText("模拟驾驶舱" if self.mock_mode else "实机模式")
        self._set_badge_tone(self.mode_badge, "warn" if self.mock_mode else "ok")
        self.bike_badge.setText("● 单车 · 可控" if connected.can_control else
                                "● 单车 · 仅数据" if bike.connected else "○ 单车 · 未连接")
        self._set_badge_tone(self.bike_badge, "ok" if connected.can_control else "warn" if bike.connected else "idle")
        self.hr_badge.setText("● 心率 · 实时" if hr else "● 心率 · 等待" if heart.connected else "○ 心率 · 未连接")
        self._set_badge_tone(self.hr_badge, "ok" if hr else "warn" if heart.connected else "idle")
        self.bike_badge.setToolTip(bike.status)
        self.hr_badge.setToolTip(heart.status)
        self.device_details["hr"].setText(f"{heart.status}  ·  {hr_detail}")
        feature_info = ""
        if bike.features:
            feature_info = (f"  ·  功率测量 {'支持' if bike.features.power_measurement else '未声明'}"
                            f"  ·  功率目标 {'已声明' if bike.features.power_target else '未声明'}")
        limits = f"  ·  {bike.limits.levels[0]}–{bike.limits.levels[-1]} 档" if bike.limits else ""
        self.device_details["bike"].setText(bike.status + limits + feature_info)
        self.mock_button.setText("切换到实机" if self.mock_mode else "启用模拟设备")
        armed = self.armed_at is not None
        hands_free_locked = armed or (tr.active and tr.hands_free)
        self.mock_button.setEnabled(not tr.active and not armed and not self._switching and not self._scanning)
        profile = tr.power_map
        profile_label = {"mock": "模拟标定", "ftms": "单车上报标定",
                         "external_meter": "外部功率计数据", "imported": "导入标定",
                         "hr_estimate": "心率参照估算"}
        self.map_status.setText(f"{profile_label[profile.source]} · {profile.version}" if profile
                                else "尚无 S16 标定，功率映射等待导入")
        self.feedback.setEnabled(bool(profile and profile.feedback_ok))
        self.calibration_button.setEnabled(not tr.active and not armed and not tr.busy and connected.can_control)
        self.scan_button.setEnabled(not self._scanning and not self._switching)

        running = tr.active and clock.running
        ended = bool(clock and clock.end is not None and not armed)
        timer = clock.timer(now) if clock and not armed else 0
        remaining = clock.remaining(now) if clock and not armed else tr.workout.seconds if tr.workout else None
        stage_left = clock.stage_remaining(now) if stage else None
        urgent = running and stage_left is not None and 0 < stage_left <= 10
        panel_name = "urgent" if urgent else "upcoming"
        if self.upcoming.objectName() != panel_name:
            self.upcoming.setObjectName(panel_name)
            for widget in (self.upcoming, self.next_heading, self.stage_next, self.next_goal):
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.update()
        if tr.active:
            heading = "当前阶段" if running else "已暂停"
            if stage:
                heading += f"   {clock.index + 1} / {len(tr.workout.stages)}"
            state = stage.name if stage else "自由骑"
            goal = self._stage_goal(stage)
            if tr.hands_free and stage and stage.resistance is None and tr.course_gear() is not None:
                goal = f"{tr.course_gear()} 档   {cadence_label(stage.cadence)}"
            if tr.hands_free and tr.handover and tr.course_gear() is not None:
                goal = f"旋钮调到 {tr.course_gear()} 档"
        else:
            heading = "等待踩踏" if armed else "本次训练" if ended else "准备训练"
            state = ("课程完成" if clock.reason == "completed" else "训练结束") if ended else (
                "上车踩踏" if armed else "已选课程" if tr.workout else "自由骑")
            goal = f"共 {len(tr.workout.stages)} 段" if tr.workout else "自主控制节奏"
        self.stage_heading.setText(heading)
        self.stage_name.setText(state)
        self.stage_goal.setText(goal)
        if armed:
            title, seconds = "预备倒计时", max(0, ARM_SECONDS - (now - self.armed_at))
        elif stage:
            title, seconds = "本段剩余", stage_left
        elif tr.active or ended:
            title, seconds = "骑行用时", int(timer)
        else:
            title, seconds = "课程时长", remaining
        self.time_heading.setText(title)
        self.stage_time.setText(mmss(ceil(seconds)) if seconds is not None else "—")
        progress = f"已骑 {mmss(timer)}"
        if remaining is not None:
            progress += f"   剩余 {mmss(ceil(remaining))}"
        self.ride_time.setText(progress if tr.active else "计时已停止" if ended else "尚未计时")
        if tr.active and stage and stage.seconds > 0:
            self.stage_progress.setValue(int(min(1000, max(0, 1000 * clock.stage_time(now) / stage.seconds))))
        else:
            self.stage_progress.setValue(1000 if ended else 0)
        if tr.workout and tr.workout.seconds > 0 and (tr.active or ended):
            self.total_progress.setValue(int(min(1000, max(0, 1000 * timer / tr.workout.seconds))))
        else:
            self.total_progress.setValue(0)
        if ended:
            caption, following, next_goal = "训练记录", "计时结束", "查看下方导出状态"
        elif next_stage:
            caption = "下一阶段" if tr.active else "起始阶段"
            if urgent:
                caption = f"{ceil(stage_left)} 秒后切换"
            caption += f"   ·   {mmss(ceil(next_stage.seconds))}"
            following, next_goal = next_stage.name, self._stage_goal(next_stage)
        elif stage:
            caption, following, next_goal = "最后阶段", "即将完成" if urgent else "本段后结束", "保持节奏"
        else:
            caption, following, next_goal = "下一阶段", "自由骑行", "无预设阶段"
        self.next_heading.setText(caption)
        self.stage_next.setText(following)
        self.next_goal.setText(next_goal)
        cues = [text for t, text in stage.cues if 0 <= clock.stage_time(now) - t < 7] if stage else []
        self.course_caption.setText(cues[-1] if cues else tr.workout.name if tr.workout else "自由骑")
        for label in (self.stage_name, self.stage_next, self.stage_goal, self.next_goal, self.course_caption):
            label.setToolTip(label.text())
        playhead = (sum(item.seconds for item in clock.workout.stages[:clock.index]) + clock.stage_time(now)
                    if stage and clock.workout else None)
        references = tuple(tr.reference_power(item) for item in tr.workout.stages) if tr.workout else ()
        gears = (tuple(tr.preset_gear(item.resistance) if item.resistance is not None else None
                       for item in tr.workout.stages) if tr.workout else ())
        self.training_chart.show_course(tr.workout, tr.ftp, tr.intensity, playhead, references, gears)
        self.course_chart.show_course(tr.workout, tr.ftp, tr.intensity, references=references, gears=gears)

        control = tr.control_message
        if tr.active and tr.handover:
            control = f"用车端旋钮 · {tr.handover}"
        elif not connected.can_control:
            control = bike.status if bike.selection else "先在「设备与设置」连接单车"
            if bike.connected:
                control = "单车已连接，FTMS 阻力控制权限不可用"
        elif tr.mode == "manual":
            control = "课程自动换档请选择「课程阻力」" if tr.workout else "选档后点「设定阻力」"
        self.command.setText("  ·  ".join(filter(None, (control, tr.command_message))))
        self.command.setToolTip(self.command.text())
        finished_export = not self.export_task or self.export_task.done()
        self.start_button.setEnabled(self._can_start() and not armed)
        self.arm_button.setEnabled(armed or self._can_arm())
        self.arm_button.setText("取消预备" if armed else "踩踏启动")
        self.course_arm_button.setEnabled(self.arm_button.isEnabled())
        self.course_arm_button.setText(self.arm_button.text())
        self.pause_button.setEnabled(tr.active)
        self.pause_button.setText("暂停" if running or not tr.active else "继续")
        self.skip_button.setEnabled(tr.active and stage is not None)
        self.end_button.setEnabled(tr.active)
        self.manual_button.setEnabled(connected.can_control and not tr.busy and not hands_free_locked)
        self.auto_button.setEnabled(tr.can_resume_automatic(now))
        self.mode.setEnabled(not hands_free_locked)
        self.offset.setEnabled(not hands_free_locked)
        for widget in (self.import_button, self.sample_button, self.sweet_button, self.clear_button,
                       self.course_library, self.search, self.table):
            widget.setEnabled(not tr.active and not armed)
        self.recover_button.setEnabled(bool(self.pending) and not tr.active and finished_export)
        self.recover_button.setText(f"恢复并导出（{len(self.pending)}）" if self.pending else "恢复并导出")
        message = self._export_result
        if armed:
            if not bike.connected:
                waiting = "等待单车连接，上车后保持踩踏"
            elif not connected.can_control:
                waiting = "骑行数据已连接，正在申请自动换档权限"
            else:
                waiting = "已取得换档权限，等待实时踏频和档位"
            message = f"{waiting}。准备就绪立即开课，预备满 4 分钟转为旋钮跟练。"
        elif tr.active and tr.handover:
            message = "课程与记录照常 · 这次骑行由车端旋钮换档"
        elif tr.active and cadence is None:
            device = "踏频数据超时" if bike.connected else "单车未连接"
            message = f"{device} · 自动升档暂停，训练继续记录"
        if not message and self.pending:
            message = f"找到 {len(self.pending)} 份待恢复记录，可在设备与设置中导出"
        self.footer.setText(message)
        self.footer.setToolTip(message)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_close:
            event.accept()
            return
        event.ignore()
        if not self._closing:
            self._closing = True
            self.timer.stop()
            self._keep_display_on(False)
            self._launch(self._shutdown())

    async def _shutdown(self) -> None:
        self._action(self.trainer.stop)
        if self.export_task and not self.export_task.done():
            await self.export_task
        if self.trainer.finished:
            await self._export(self.trainer.finished)
        await self.connections.close()
        self.settings.sync()
        self._allow_close = True
        self.close()
