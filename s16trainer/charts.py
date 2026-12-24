"""Theme-aware Qt-native cycling cockpit charts, zone profiles, and cadence gauge."""

from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from .recording import Sample
from .workouts import Workout

PALETTES = {
    "dark": {
        "bg": QColor("#111720"),
        "grid": QColor("#1f2c3c"),
        "text": QColor("#8ea0b5"),
        "text_strong": QColor("#e6eef7"),
        "power": QColor("#00f19f"),
        "target": QColor("#38bdf8"),
        "heart": QColor("#ff4d79"),
        "cadence": QColor("#fbbf24"),
        "playhead": QColor("#00f19f"),
        "pill_bg": QColor("#00f19f"),
        "pill_fg": QColor("#07130f"),
        "zones": (
            QColor("#64748b"),  # Z1 Recovery
            QColor("#38bdf8"),  # Z2 Aerobic
            QColor("#00e599"),  # Z3 Tempo
            QColor("#f59e0b"),  # Z4 Sweet Spot / Threshold
            QColor("#ff4d79"),  # Z5 VO2 / Burst
        ),
    },
    "light": {
        "bg": QColor("#ffffff"),
        "grid": QColor("#e2e8f0"),
        "text": QColor("#526477"),
        "text_strong": QColor("#0f2133"),
        "power": QColor("#00875a"),
        "target": QColor("#125ac1"),
        "heart": QColor("#c81e51"),
        "cadence": QColor("#d97706"),
        "playhead": QColor("#00875a"),
        "pill_bg": QColor("#007952"),
        "pill_fg": QColor("#ffffff"),
        "zones": (
            QColor("#94a3b8"),
            QColor("#3b82f6"),
            QColor("#10b981"),
            QColor("#f59e0b"),
            QColor("#e11d48"),
        ),
    },
}


BG = PALETTES["light"]["bg"]
GRID = PALETTES["light"]["grid"]
TEXT = PALETTES["light"]["text"]
POWER = PALETTES["light"]["power"]
TARGET = PALETTES["light"]["target"]
HEART = PALETTES["light"]["heart"]


def mmss(seconds: float) -> str:
    n = max(0, int(seconds))
    return f"{n // 60:02}:{n % 60:02}"


def _painter(widget: QWidget, bg: QColor = BG) -> QPainter:
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillRect(widget.rect(), bg)
    return painter


def _label(painter: QPainter, x: float, y: float, text: str, color: QColor = TEXT) -> None:
    painter.setPen(color)
    painter.drawText(QPointF(x, y), text)


def _grid(painter: QPainter, area: QRectF, limit: int, pal: dict | None = None, floor: int = 0) -> None:
    grid_col = pal["grid"] if pal else GRID
    text_col = pal["text"] if pal else TEXT
    span = max(1, limit - floor)
    for i in range(0, 5, 2 if area.height() < 72 else 1):
        y = area.bottom() - area.height() * i / 4
        pen = QPen(grid_col, 1, Qt.PenStyle.DashLine if (pal and i > 0) else Qt.PenStyle.SolidLine)
        painter.setPen(pen)
        painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        _label(painter, 8, y + 4, str(round(floor + span * i / 4)), text_col)


def _smart_axis_bounds(values: list[float], *, is_gear: bool = False) -> tuple[int, int]:
    """Compute a zoomed Y-axis (floor, ceiling) so subtle gear/watt differences stand out clearly."""
    valid = [float(v) for v in values if v is not None and v > 0]
    if not valid:
        return (0, 28) if is_gear else (0, 150)
    lo, hi = min(valid), max(valid)
    if is_gear:
        floor = max(0, int(lo) - 4)
        ceiling = min(32, max(floor + 8, int(hi) + 2))
        if ceiling - floor < 8:
            floor = max(0, ceiling - 8)
        return floor, ceiling
    # Power (W): start near 60-100+ W when all stages sit well above 0 so 21/23/25 gears clearly separate
    step = 20 if (hi - lo) > 90 else 10
    pad_lo = max(15.0, (hi - lo) * 0.22)
    pad_hi = max(10.0, (hi - lo) * 0.14)
    if lo >= 70:
        floor = max(60, (int(lo - pad_lo) // step) * step)
    else:
        floor = max(0, (int(lo - 10) // 10) * 10)
    ceiling = ((int(hi + pad_hi) + step - 1) // step) * step
    if ceiling - floor < 40:
        ceiling = floor + 40
    return floor, ceiling


def _stage_zone_color(stage, gear: int | None, ftp: int, intensity: int, pal: dict) -> QColor:
    zones = pal["zones"]
    if stage.start_ftp is not None and ftp:
        pct = stage.start_ftp * intensity
        if pct < 60:
            return zones[0]
        if pct < 76:
            return zones[1]
        if pct < 88:
            return zones[2]
        if pct < 103:
            return zones[3]
        return zones[4]
    lvl = gear if gear is not None else (stage.resistance or 14)
    if lvl <= 16:
        return zones[0]
    if lvl <= 20:
        return zones[1]
    if lvl <= 23:
        return zones[2]
    if lvl <= 25:
        return zones[3]
    return zones[4]


class CadenceGauge(QWidget):
    """Compact horizontal target-cadence range bar with knee-safe visual feedback."""

    def __init__(self):
        super().__init__()
        self.theme = "dark"
        self.cadence: float | None = None
        self.band: tuple[int, int] | None = None
        self.setFixedHeight(16)
        self.setAccessibleName("踏频目标区间条")

    def set_theme(self, theme: str) -> None:
        if theme in PALETTES and theme != self.theme:
            self.theme = theme
            self.update()

    def set_state(self, cadence: float | None, band: tuple[int, int] | None) -> None:
        if cadence != self.cadence or band != self.band:
            self.cadence = cadence
            self.band = band
            self.update()

    def paintEvent(self, event) -> None:
        pal = PALETTES.get(self.theme, PALETTES["dark"])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = max(40.0, float(self.width()) - 12.0)
        left = 6.0
        cy = self.height() / 2.0
        track_h = 6.0
        track = QRectF(left, cy - track_h / 2, w, track_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(pal["grid"])
        painter.drawRoundedRect(track, 3.0, 3.0)

        lo_scale, hi_scale = 50.0, 110.0

        def pos(rpm: float) -> float:
            frac = max(0.0, min(1.0, (rpm - lo_scale) / (hi_scale - lo_scale)))
            return left + w * frac

        if self.band:
            b_lo, b_hi = self.band
            x1 = pos(b_lo)
            x2 = max(x1 + 6.0, pos(b_hi))
            zone_col = QColor(pal["power"])
            zone_col.setAlpha(155)
            painter.setBrush(zone_col)
            painter.drawRoundedRect(QRectF(x1, cy - track_h / 2, x2 - x1, track_h), 3.0, 3.0)

        if self.cadence is not None:
            cx = pos(self.cadence)
            dot_col = pal["power"]
            if self.band:
                if self.cadence < self.band[0] - 2:
                    dot_col = pal["heart"] if self.cadence < 68 else pal["cadence"]
                elif self.cadence > self.band[1] + 3:
                    dot_col = pal["target"]
            glow = QColor(dot_col)
            glow.setAlpha(75)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(cx, cy), 7.0, 7.0)
            painter.setBrush(dot_col)
            painter.drawEllipse(QPointF(cx, cy), 4.2, 4.2)
        painter.end()


class WorkoutChart(QWidget):
    def __init__(self):
        super().__init__()
        self.theme = "dark"
        self.workout: Workout | None = None
        self.ftp = 220
        self.intensity = 100
        self.playhead: float | None = None
        self.references = ()
        self.gears = ()
        self.setMinimumHeight(115)
        self.setAccessibleName("课程目标功率、参考功率或阻力档位")

    def set_theme(self, theme: str) -> None:
        if theme in PALETTES and theme != self.theme:
            self.theme = theme
            self.update()

    def show_course(self, workout, ftp, intensity, playhead=None, references=(), gears=()) -> None:
        values = (ftp, intensity, playhead)
        if (self.workout is not workout or values != (self.ftp, self.intensity, self.playhead)
                or references != self.references or gears != self.gears):
            self.workout = workout
            self.ftp, self.intensity, self.playhead = values
            self.references = references
            self.gears = gears
            self.update()

    def paintEvent(self, event) -> None:
        pal = PALETTES.get(self.theme, PALETTES["dark"])
        painter = _painter(self, pal["bg"])
        if not self.workout:
            _label(painter, 16, self.height() / 2 + 4, "导入 ZWO 后显示课程强度剖面与档位分布", pal["text"])
            painter.end()
            return
        area = QRectF(42, 32, max(1, self.width() - 58), max(1, self.height() - 56))
        total = self.workout.seconds
        stage_watts = []
        for stage in self.workout.stages:
            w0 = stage.watts(0, self.ftp, self.intensity)
            w1 = stage.watts(stage.seconds, self.ftp, self.intensity)
            if w0 is not None:
                stage_watts.append(w0)
            if w1 is not None:
                stage_watts.append(w1)
        ref_watts = [v for v in self.references if v is not None]
        use_gears = not stage_watts and not ref_watts
        if use_gears:
            gears = self.gears or tuple(stage.resistance for stage in self.workout.stages)
            floor, ceiling = _smart_axis_bounds([g for g in gears if g is not None], is_gear=True)
        else:
            floor, ceiling = _smart_axis_bounds(stage_watts + ref_watts, is_gear=False)
        span_y = max(1.0, float(ceiling - floor))
        _grid(painter, area, ceiling, pal, floor=floor)
        _label(painter, 8, 17, "档" if use_gears else "W", pal["text"])

        playhead_pill_rect = None
        if self.playhead is not None:
            px_pre = area.left() + area.width() * min(self.playhead, total) / total
            tw_pre = painter.fontMetrics().horizontalAdvance(mmss(self.playhead)) + 16
            pill_x_pre = max(area.left(), min(area.right() - tw_pre, px_pre - tw_pre / 2))
            playhead_pill_rect = (pill_x_pre - 4, pill_x_pre + tw_pre + 4)

        offset = 0.0
        last_label_right = -100.0
        for index, stage in enumerate(self.workout.stages):
            stage_start = offset
            left = area.left() + area.width() * stage_start / total
            offset += stage.seconds
            right = area.left() + area.width() * offset / total
            a = stage.watts(0, self.ftp, self.intensity)
            b = stage.watts(stage.seconds, self.ftp, self.intensity)
            estimate = self.references[index] if index < len(self.references) else None
            gear = self.gears[index] if index < len(self.gears) else stage.resistance
            zone_col = _stage_zone_color(stage, gear, self.ftp, self.intensity, pal)

            is_active = self.playhead is not None and stage_start <= self.playhead < offset
            is_done = self.playhead is not None and offset <= self.playhead

            if gear is not None:
                label = f"{gear}档"
                width = painter.fontMetrics().horizontalAdvance(label)
                cx = (left + right - width) / 2
                collides_pill = (playhead_pill_rect is not None and
                                 not (cx + width < playhead_pill_rect[0] or cx > playhead_pill_rect[1]))
                if right - left >= width + 4 and cx > last_label_right + 8 and not collides_pill:
                    _label(painter, cx, 18, label, pal["text_strong"] if is_active else zone_col)
                    last_label_right = cx + width

            if use_gears:
                a = b = gear
            elif a is None and estimate is not None:
                a = b = estimate

            if a is not None and b is not None:
                y_a = area.bottom() - area.height() * max(0.04, min(1.0, (a - floor) / span_y))
                y_b = area.bottom() - area.height() * max(0.04, min(1.0, (b - floor) / span_y))
                grad = QLinearGradient(left, min(y_a, y_b), left, area.bottom())
                top_col = QColor(zone_col)
                bot_col = QColor(zone_col)
                if is_active:
                    top_col.setAlpha(215)
                    bot_col.setAlpha(55)
                elif is_done:
                    top_col.setAlpha(70)
                    bot_col.setAlpha(18)
                else:
                    top_col.setAlpha(145)
                    bot_col.setAlpha(30)
                grad.setColorAt(0.0, top_col)
                grad.setColorAt(1.0, bot_col)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(grad)
                painter.drawPolygon(QPolygonF([
                    QPointF(left, area.bottom()),
                    QPointF(left, y_a),
                    QPointF(right, y_b),
                    QPointF(right, area.bottom()),
                ]))
                is_reference = not use_gears and estimate is not None and stage.start_ftp is None
                stroke_col = QColor(pal["text_strong"] if is_active else zone_col)
                if is_done:
                    stroke_col.setAlpha(110)
                painter.setPen(QPen(stroke_col, 2.5 if is_active else 1.8,
                                    Qt.PenStyle.DashLine if is_reference else Qt.PenStyle.SolidLine))
                painter.drawLine(QPointF(left, y_a), QPointF(right, y_b))
            else:
                painter.fillRect(QRectF(left, area.bottom() - 5, right - left, 5), pal["grid"])

            sep = QColor(pal["grid"])
            sep.setAlpha(140)
            painter.setPen(QPen(sep, 1))
            painter.drawLine(QPointF(right, area.top()), QPointF(right, area.bottom()))

        for i in range(5):
            text = mmss(total * i / 4)
            x = area.left() + area.width() * i / 4 - painter.fontMetrics().horizontalAdvance(text) / 2
            _label(painter, max(area.left(), min(area.right() - 32, x)), area.bottom() + 17, text, pal["text"])

        if self.playhead is not None:
            px = area.left() + area.width() * min(self.playhead, total) / total
            painter.setPen(QPen(pal["playhead"], 2.2))
            painter.drawLine(QPointF(px, area.top() - 2), QPointF(px, area.bottom()))
            tag = mmss(self.playhead)
            font = QFont(painter.font())
            font.setPointSize(9)
            font.setBold(True)
            painter.setFont(font)
            tw = painter.fontMetrics().horizontalAdvance(tag) + 12
            pill_x = max(area.left(), min(area.right() - tw, px - tw / 2))
            pill = QRectF(pill_x, area.top() - 23, tw, 18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pal["pill_bg"])
            painter.drawRoundedRect(pill, 5, 5)
            painter.setPen(pal["pill_fg"])
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, tag)
        painter.end()


class LiveChart(QWidget):
    def __init__(self):
        super().__init__()
        self.theme = "dark"
        self.samples: deque[Sample] = deque(maxlen=185)
        self.cadence_band: tuple[int, int] | None = None
        self.setMinimumHeight(155)
        self.setAccessibleName("近三分钟实际功率、目标功率、心率与踏频曲线")

    def set_theme(self, theme: str) -> None:
        if theme in PALETTES and theme != self.theme:
            self.theme = theme
            self.update()

    def set_cadence_band(self, band: tuple[int, int] | None) -> None:
        if band != self.cadence_band:
            self.cadence_band = band
            self.update()

    def reset(self) -> None:
        self.samples.clear()
        self.update()

    def append(self, sample: Sample) -> None:
        self.samples.append(sample)
        self.update()

    def paintEvent(self, event) -> None:
        pal = PALETTES.get(self.theme, PALETTES["dark"])
        painter = _painter(self, pal["bg"])
        legend = (
            (12, "实时功率 W", pal["power"]),
            (108, "目标/参考 W", pal["target"]),
            (214, "心率 bpm", pal["heart"]),
            (302, "踏频 rpm", pal["cadence"]),
        )
        for x, label, color in legend:
            if x + 65 < self.width():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(QPointF(x + 4, 13.5), 3.5, 3.5)
                _label(painter, x + 12, 18, label, color)

        area = QRectF(42, 34, max(1, self.width() - 86), max(1, self.height() - 58))
        points = list(self.samples)
        power_vals = []
        for item in points:
            if item.power is not None and item.power > 0:
                power_vals.append(item.power)
            t_val = item.target_w if item.target_w is not None else item.reference_w
            if t_val is not None and t_val > 0:
                power_vals.append(t_val)
        pw_floor, ceiling = _smart_axis_bounds(power_vals, is_gear=False) if power_vals else (60, 180)
        hearts = [p.heart_rate for p in points if p.heart_rate is not None]
        hr_floor = max(0, 10 * ((min(hearts) - 8) // 10)) if hearts else 60
        hr_ceiling = max(hr_floor + 20, 10 * ((max(hearts) + 17) // 10)) if hearts else 195
        _grid(painter, area, ceiling, pal, floor=pw_floor)

        for i in range(0, 5, 2 if area.height() < 72 else 1):
            y = area.bottom() - area.height() * i / 4
            _label(painter, area.right() + 7, y + 4,
                   str(round(hr_floor + (hr_ceiling - hr_floor) * i / 4)), pal["heart"])

        if points:
            right = max(30, points[-1].elapsed)
            left = max(0, right - 180)
            span = right - left
            painter.save()
            painter.setClipRect(area.adjusted(-2, -2, 2, 2))

            # Optional target cadence shaded band (mapped on 40..120 rpm scale)
            if self.cadence_band:
                c_lo, c_hi = self.cadence_band
                y_hi = area.bottom() - area.height() * max(0.0, min(1.0, (c_hi - 40.0) / 80.0))
                y_lo = area.bottom() - area.height() * max(0.0, min(1.0, (c_lo - 40.0) / 80.0))
                band_col = QColor(pal["cadence"])
                band_col.setAlpha(24)
                painter.fillRect(QRectF(area.left(), y_hi, area.width(), max(2.0, y_lo - y_hi)), band_col)

            series_specs = (
                ("power", float(pw_floor), float(ceiling), pal["power"], 2.3, Qt.PenStyle.SolidLine, True),
                ("target_w", float(pw_floor), float(ceiling), pal["target"], 1.8,
                 Qt.PenStyle.DashLine if any(p.reference_w is not None for p in points) else Qt.PenStyle.SolidLine, False),
                ("heart_rate", float(hr_floor), float(hr_ceiling), pal["heart"], 2.3, Qt.PenStyle.SolidLine, True),
                ("cadence", 40.0, 120.0, pal["cadence"], 1.6, Qt.PenStyle.DotLine, False),
            )

            for field, low, high, color, width, style, fill_area in series_specs:
                segments: list[list[QPointF]] = []
                cur: list[QPointF] = []
                prev_time = None
                for sample in points:
                    val = getattr(sample, field)
                    if field == "target_w" and val is None:
                        val = sample.reference_w
                    if val is None or sample.elapsed < left:
                        if cur:
                            segments.append(cur)
                            cur = []
                        prev_time = None
                        continue
                    x = area.left() + area.width() * (sample.elapsed - left) / span
                    y = area.bottom() - area.height() * max(0.0, min(1.0, (val - low) / max(1e-6, high - low)))
                    pt = QPointF(x, y)
                    if prev_time is not None and sample.elapsed - prev_time >= 2.5:
                        if cur:
                            segments.append(cur)
                        cur = [pt]
                    else:
                        cur.append(pt)
                    prev_time = sample.elapsed
                if cur:
                    segments.append(cur)

                for seg in segments:
                    if fill_area and len(seg) >= 2:
                        poly = QPainterPath()
                        poly.moveTo(seg[0].x(), area.bottom())
                        for pt in seg:
                            poly.lineTo(pt)
                        poly.lineTo(seg[-1].x(), area.bottom())
                        poly.closeSubpath()
                        grad = QLinearGradient(0, area.top(), 0, area.bottom())
                        c_top = QColor(color)
                        c_bot = QColor(color)
                        c_top.setAlpha(58 if self.theme == "dark" else 42)
                        c_bot.setAlpha(2)
                        grad.setColorAt(0.0, c_top)
                        grad.setColorAt(1.0, c_bot)
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(grad)
                        painter.drawPath(poly)

                    painter.setPen(QPen(color, width, style))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    if len(seg) >= 2:
                        path = QPainterPath(seg[0])
                        for pt in seg[1:]:
                            path.lineTo(pt)
                        painter.drawPath(path)
                    else:
                        painter.drawPoint(seg[0])

                if segments and segments[-1] and field in ("power", "heart_rate"):
                    tip = segments[-1][-1]
                    halo = QColor(color)
                    halo.setAlpha(85)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(halo)
                    painter.drawEllipse(tip, 6.0, 6.0)
                    painter.setBrush(color)
                    painter.drawEllipse(tip, 3.2, 3.2)

            painter.restore()
            for i in range(4):
                t = left + i * span / 3
                _label(painter, area.left() + area.width() * i / 3 - 13, area.bottom() + 17, mmss(t), pal["text"])
        else:
            _label(painter, area.left() + 14, area.top() + 24, "开始训练后绘制近 3 分钟实时功率、心率与踏频曲线", pal["text"])
        painter.end()
