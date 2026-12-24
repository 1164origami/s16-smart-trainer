"""Guided power sampling and comparison in the Windows app."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QTimer
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .calibration import configure
from .charts import GRID, HEART, POWER, TARGET, _grid, _label, _painter
from .control import PowerMap


class CalibrationChart(QWidget):
    def __init__(self):
        super().__init__()
        self.points = []
        self.reference: PowerMap | None = None
        self.setMinimumHeight(240)

    def paintEvent(self, event):
        painter = _painter(self)
        left = QRectF(44, 37, self.width() * .54 - 62, self.height() - 65)
        right = QRectF(self.width() * .54 + 27, 37, self.width() * .46 - 44, self.height() - 65)
        _label(painter, 14, 19, "功率曲线 W · 每条线对应一个踏频")
        _label(painter, right.left() - 23, 19, "格内拟合误差 RMSE W" if not self.reference else "与外表差值 W")
        if not self.points:
            _label(painter, 14, 60, "完成首个采样格后显示结果")
            painter.end()
            return
        levels = sorted({p.resistance for p in self.points})
        lo, hi = min(levels), max(levels)
        power_limit = max(50, ((int(max(p.power_w for p in self.points)) + 49) // 50) * 50)
        _grid(painter, left, power_limit)
        colors = (POWER, TARGET, HEART, QColor("#ffd078"), QColor("#bba1ff"))
        cadences = sorted({p.cadence_rpm for p in self.points})
        for i, rpm in enumerate(cadences):
            values = [p for p in self.points if p.cadence_rpm == rpm]
            color = colors[i % len(colors)]
            painter.setPen(QPen(color, 2))
            last = None
            for p in values:
                x = left.left() + left.width() * (p.resistance - lo) / max(hi - lo, 1)
                y = left.bottom() - left.height() * p.power_w / power_limit
                point = QPointF(x, y)
                painter.drawEllipse(point, 2, 2)
                if last:
                    painter.drawLine(last, point)
                last = point
            _label(painter, left.left() + 53 * (i % 6), left.bottom() + 18, str(rpm), color)
        errors = []
        for point in self.points:
            external = self.reference.power(point.resistance, point.cadence_rpm) if self.reference else None
            errors.append(point.rmse_w if not self.reference else point.power_w - external if external is not None else None)
        limit = max(5, max((abs(error) for error in errors if error is not None), default=0))
        origin = right.center().y() if self.reference else right.bottom()
        height = right.height() / (2 if self.reference else 1)
        _label(painter, right.left() - 27, right.top() + 5, f"{limit:.0f}")
        _label(painter, right.left() - 17, origin + 4, "0")
        if self.reference:
            _label(painter, right.left() - 27, right.bottom(), f"−{limit:.0f}")
        painter.setPen(QPen(GRID, 1))
        painter.drawLine(QPointF(right.left(), origin), QPointF(right.right(), origin))
        width = right.width() / len(errors)
        for i, error in enumerate(errors):
            if error is not None:
                x = right.left() + width * (i + .5)
                painter.setPen(QPen(HEART if self.reference else TARGET, max(1, min(width - 2, 12))))
                painter.drawLine(QPointF(x, origin), QPointF(x, origin - height * error / limit))
        painter.end()


class CalibrationDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.trainer = window.trainer
        self.run = None
        self.reference = None
        self.command = None
        self.original_cadence = None
        self.setWindowTitle("S16 功率标定")
        self.resize(890, 640)
        self.setMinimumSize(760, 600)
        layout = QVBoxLayout(self)
        fields = QFormLayout()
        self.levels = QLineEdit("5, 10, 15")
        self.cadences = QLineEdit("60, 70, 80, 90, 100")
        self.seconds = QSpinBox()
        self.seconds.setRange(6, 60)
        self.seconds.setValue(12)
        self.seconds.setSuffix(" 秒")
        self.tolerance = QSpinBox()
        self.tolerance.setRange(1, 8)
        self.tolerance.setValue(3)
        self.tolerance.setPrefix("±")
        self.tolerance.setSuffix(" rpm")
        for title, field in (("测试档位", self.levels), ("测试踏频", self.cadences),
                             ("每格采样", self.seconds), ("稳定区间", self.tolerance)):
            fields.addRow(title, field)
        layout.addLayout(fields)
        self.status = QLabel("踩踏后开始。按界面提示保持踏频，软件分级切换阻力。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)
        self.chart = CalibrationChart()
        layout.addWidget(self.chart)
        buttons = QHBoxLayout()
        self.start = QPushButton("开始采样")
        self.start.clicked.connect(self._start)
        compare = QPushButton("导入外表对照 CSV")
        compare.clicked.connect(self._reference)
        self.save = QPushButton("保存并应用")
        self.save.clicked.connect(self._save)
        self.save.setEnabled(False)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        for button in (self.start, compare, self.save, close):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        if self.window.mock_mode:
            self.original_cadence = self.trainer.connections.transport.cadence
        self.finished.connect(self._finish)

    def _start(self):
        if self.trainer.active or not self.trainer.connections.can_control:
            self.status.setText("请先连接并取得单车控制权限")
            return
        try:
            run = configure(self.levels.text(), self.cadences.text(), self.seconds.value(), self.tolerance.value())
            limits = self.trainer.connections.bike.limits.levels
            if any(level not in limits for level, _ in run.plan):
                raise ValueError("测试档位超出设备允许范围")
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.run = run
        levels, cadences = sorted({level for level, _ in run.plan}), sorted({rpm for _, rpm in run.plan})
        self.table.clear()
        self.table.setRowCount(len(levels))
        self.table.setColumnCount(len(cadences))
        self.table.setVerticalHeaderLabels([f"{level} 档" for level in levels])
        self.table.setHorizontalHeaderLabels([f"{rpm} rpm" for rpm in cadences])
        self.start.setEnabled(False)
        self.save.setEnabled(False)
        for item in (self.levels, self.cadences, self.seconds, self.tolerance):
            item.setEnabled(False)
        self.chart.points = []
        self.chart.update()
        self.timer.start()

    def _tick(self):
        run = self.run
        target = run.target
        if target is None:
            self.timer.stop()
            self.start.setText("重新标定")
            self.start.setEnabled(True)
            self.save.setEnabled(True)
            for item in (self.levels, self.cadences, self.seconds, self.tolerance):
                item.setEnabled(True)
            self.status.setText(run.message)
            return
        level, target_rpm = target
        links = self.trainer.connections
        now = links.now()
        if self.window.mock_mode:
            links.transport.cadence = target_rpm
        if not links.can_control:
            run.reset_window("设备断开，等待重连")
        else:
            telemetry = links.telemetry
            measured = telemetry.bike_value("resistance", now)
            rpm = telemetry.bike_value("cadence", now)
            power = telemetry.bike_value("power", now)
            before = len(run.points)
            if power is not None and rpm is not None and measured is not None:
                stamps = [telemetry.bike[field].when for field in ("cadence", "power", "resistance")]
                if max(stamps) - min(stamps) <= 1.25:
                    run.observe(telemetry.bike["power"].when, measured, rpm, int(power))
                else:
                    run.reset_window("等待同步的档位、踏频和功率通知")
            else:
                run.reset_window("等待单车上报实际档位、踏频和功率")
            if len(run.points) != before:
                self._show_points()
            elif measured != level and (self.command is None or self.command.done()):
                self.command = self.window._launch(self.trainer.apply_calibration(
                    level, lambda: self.isVisible() and self.timer.isActive() and self.run.target == target))
        measured_rpm = links.telemetry.bike_value("cadence", now)
        current = f"{measured_rpm:g} rpm" if measured_rpm is not None else "—"
        self.status.setText(f"{len(run.points)}/{len(run.plan)} 格 · {level} 档 @ {target_rpm} rpm "
                            f"· 当前 {current} · {run.message}")

    def _show_points(self):
        levels = sorted({level for level, _ in self.run.plan})
        cadences = sorted({rpm for _, rpm in self.run.plan})
        for p in self.run.points:
            text = f"{p.power_w:g} W"
            if self.reference and (reference := self.reference.power(p.resistance, p.cadence_rpm)) is not None:
                text += f" ({p.power_w - reference:+.0f} W)"
            self.table.setItem(levels.index(p.resistance), cadences.index(p.cadence_rpm), QTableWidgetItem(text))
        self.chart.points = self.run.points.copy()
        self.chart.reference = self.reference
        self.chart.update()

    def _reference(self):
        name, _ = QFileDialog.getOpenFileName(self, "导入外部功率计对照", "", "CSV (*.csv)")
        if name:
            try:
                self.reference = PowerMap.load(Path(name))
                if self.reference.source == "mock" and not self.window.mock_mode:
                    self.reference = None
                    raise ValueError("请使用实测外表数据")
                self.status.setText(f"外表对照已载入 · {Path(name).name}")
                if self.run:
                    self._show_points()
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "对照导入失败", str(exc))

    def _save(self):
        prefix = "mock" if self.window.mock_mode else "s16"
        name, _ = QFileDialog.getSaveFileName(
            self, "保存标定表和采样统计",
            f"{prefix}-calibration-{datetime.now():%Y%m%d-%H%M%S}.json", "JSON (*.json)")
        if name:
            path = Path(name).with_suffix(".json")
            try:
                source = "mock" if self.window.mock_mode else "ftms"
                profile = self.run.save(path, source, self.reference)
                self.window.apply_profile(profile, path)
                self.accept()
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "标定保存失败", str(exc))

    def _finish(self):
        self.timer.stop()
        if self.window.mock_mode:
            self.trainer.connections.transport.cadence = self.original_cadence
