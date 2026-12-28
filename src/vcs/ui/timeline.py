"""达芬奇风格的自绘时间轴：刻度尺 + 关键帧刻度 + 段块 + 可拖拽切点 + 播放头 + 概览条。

重点是**如实表达吸附**：无损 copy 只能在关键帧下刀，所以拖动切点时同时画出
用户给的位置（橙色手柄）与真正会用的关键帧（青色虚线）+ 偏差秒数。
"""
from __future__ import annotations

import sys
from bisect import bisect_left, bisect_right

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

BG = QColor("#1b1c1f")
RULER = QColor("#26282c")
MAJOR = QColor("#4a4e55")
MINOR = QColor("#33363b")
TEXT = QColor("#c8cbd0")
KF = QColor("#5f8fb4")
MARK = QColor("#ffb74d")
SNAP = QColor("#4dd0c4")
HEAD = QColor("#f2f4f7")
LANES = [QColor("#2f5f8f"), QColor("#3c7a5e"), QColor("#7a5f3c"), QColor("#5f4a80")]

TICKS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200]
RULER_H = 26
THUMB_H = 44                      # 缩略图带：ruler 下方
LANE_Y = RULER_H + THUMB_H + 2   # 段块 lane 下移让位缩略图带
LANE_H = 42
MIN_GAP_PX = 78


def fmt(t: float, with_hour: bool = False) -> str:
    s = int(round(max(t, 0.0)))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h:d}:{m:02d}:{sec:02d}" if (with_hour or h) else f"{m:02d}:{sec:02d}"


def _snap_prev(keys: list[float], t: float) -> float:
    i = bisect_right(keys, t)
    return keys[i - 1] if i else (keys[0] if keys else t)


class TimelineWidget(QWidget):
    seekRequested = Signal(float)
    cutAdded = Signal(float)
    cutMoved = Signal(int, float)
    cutRemoved = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAutoFillBackground(True)
        self.setMouseTracking(True)
        self.setMinimumHeight(LANE_Y + LANE_H + 34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self.duration = 0.0
        self.keys: list[float] = []
        self.cuts: list[float] = []
        self.segments: list = []
        self.thumbs: list[tuple[float, object]] = []   # (t, QImage) 缩略图带
        self.thumb_total = 0                            # 本批缩略图预计总帧数（决定格子宽度）
        self.playhead = 0.0
        self.view = (0.0, 1.0)
        self.snap_preview: tuple[float, float] | None = None

        self._drag = -1
        self._scrub = False              # 拖轴体=播放头跟手 scrub（画面实时变）
        self._hover_t: float | None = None   # 鼠标当前在轴体上的实时位置（B 键用）
        self._hover_anchor: float | None = None  # 鼠标在轴体上停稳/点过的位置（切点@光标用）
        self._dwell = QTimer(self)
        self._dwell.setSingleShot(True)
        self._dwell.setInterval(150)
        self._dwell.timeout.connect(self._commit_hover)
        self._drag_off = 0.0
        self.fnt = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
        self.fnt.setPixelSize(11)

    # ---------- 坐标换算 ----------
    def t2x(self, t: float) -> float:
        a, b = self.view
        return (t - a) / max(b - a, 1e-6) * self.width()

    def x2t(self, x: float) -> float:
        a, b = self.view
        return a + x / max(self.width(), 1) * (b - a)

    # ---------- 数据注入 ----------
    def set_media(self, duration: float, keys: list[float]):
        self.duration = max(duration, 1.0)
        self.keys = keys
        self.view = (0.0, self.duration)
        self._hover_t = None
        self._hover_anchor = None
        self._dwell.stop()
        self.update()

    def set_cuts(self, cuts: list[float]):
        self.cuts = sorted(cuts)
        self.update()

    def set_segments(self, segs: list):
        self.segments = segs
        self.update()

    def set_thumbs(self, thumbs: list, total: int | None = None):
        self.thumbs = sorted(thumbs, key=lambda x: x[0])
        self.thumb_total = max(len(self.thumbs), 0 if total is None else int(total))
        self.update()

    def add_thumb(self, t: float, img):
        """后台抽到一帧就插进来（按时间排序），边抽边显示。"""
        i = bisect_left([x[0] for x in self.thumbs], t)
        self.thumbs.insert(i, (t, img))
        self.thumb_total = max(self.thumb_total, len(self.thumbs))
        self.update()

    def set_playhead(self, t: float):
        self.playhead = t
        self.update()

    # ---------- 视图操作 ----------
    def fit(self):
        if self.duration:
            self.view = (0.0, self.duration)
            self.update()

    def zoom(self, factor: float, anchor: float | None = None):
        a, b = self.view
        anchor = self.x2t(self.width() / 2) if anchor is None else anchor
        span = min(max((b - a) * factor, 0.5), self.duration)
        ratio = (anchor - a) / max(b - a, 1e-6)
        a2 = anchor - span * ratio
        b2 = a2 + span
        if a2 < 0:
            a2, b2 = 0.0, span
        if b2 > self.duration:
            a2, b2 = max(0.0, self.duration - span), self.duration
        self.view = (a2, b2)
        self.update()

    def pan(self, dt: float):
        a, b = self.view
        span = b - a
        a = min(max(a + dt, 0.0), max(self.duration - span, 0.0))
        self.view = (a, a + span)
        self.update()

    def ensure_visible(self, t: float):
        a, b = self.view
        if not (a <= t <= b):
            span = b - a
            self.view = (max(0.0, t - span / 2), min(self.duration, t + span / 2))
            self.update()

    # ---------- 交互 ----------
    def _marker_at(self, x: float) -> int:
        for i, c in enumerate(self.cuts):
            if abs(self.t2x(c) - x) <= 7:
                return i
        return -1

    def mousePressEvent(self, ev):
        x, y = ev.position().x(), ev.position().y()
        t = self.x2t(x)
        if ev.button() == Qt.LeftButton and self.duration:
            # 点过的位置直接算作锚点（停稳/点击后移开鼠标去按钮，也不会被途中的移动改掉）
            self._hover_anchor = min(max(t, 0.0), self.duration)
            self._hover_t = self._hover_anchor
            self._dwell.stop()
            self.update()
        if ev.button() == Qt.RightButton:
            i = self._marker_at(x)
            if i >= 0:
                self.cutRemoved.emit(i)
            return
        i = self._marker_at(x)
        if i >= 0:
            self._drag, self._drag_off = i, t - self.cuts[i]
            self.setCursor(Qt.SizeHorCursor)
            return
        if y <= RULER_H + 4:
            self.seekRequested.emit(min(max(t, 0.0), self.duration))
            return
        if self.duration:                      # 拖轴体 = 播放头跟手 scrub（画面实时变）
            self._scrub = True
            self.seekRequested.emit(min(max(t, 0.0), self.duration))

    def mouseMoveEvent(self, ev):
        x = ev.position().x()
        if self.duration:
            self._hover_t = min(max(self.x2t(x), 0.0), self.duration)
            self._dwell.start()          # 停稳 150ms 才把锚点定到这里；移向按钮途中不会覆盖
        if self._scrub:
            self.seekRequested.emit(min(max(self.x2t(x), 0.0), self.duration))
            return
        if self._drag < 0:
            self.setCursor(Qt.SizeHorCursor if self._marker_at(x) >= 0
                           else (Qt.PointingHandCursor if ev.position().y() <= RULER_H + 4
                                 else Qt.ArrowCursor))
            return
        t = min(max(self.x2t(x) - self._drag_off, 0.0), self.duration)
        self.snap_preview = (t, _snap_prev(self.keys, t))
        self.update()

    def mouseReleaseEvent(self, ev):
        self._scrub = False
        if self._drag >= 0:
            if self.snap_preview:
                self.cutMoved.emit(self._drag, self.snap_preview[0])
            self._drag, self.snap_preview = -1, None
            self.unsetCursor()
            self.update()

    def mouseDoubleClickEvent(self, ev):
        self.cutAdded.emit(min(max(self.x2t(ev.position().x()), 0.0), self.duration))

    def leaveEvent(self, ev):
        self._dwell.stop()               # 离开轴体去点按钮：保留最后停稳的位置
        super().leaveEvent(ev)

    def _commit_hover(self):
        if self._hover_t is not None:
            self._hover_anchor = self._hover_t
            self.update()

    def wheelEvent(self, ev):
        if ev.modifiers() & Qt.ShiftModifier:
            self.pan((self.view[1] - self.view[0]) * (0.2 if ev.angleDelta().y() < 0 else -0.2))
            return
        self.zoom(1 / 1.3 if ev.angleDelta().y() > 0 else 1.3, self.x2t(ev.position().x()))

    @property
    def hover_t(self) -> float | None:
        """鼠标在轴体上停稳（或点过）的位置时间；没停过为 None。"""
        return self._hover_anchor

    @property
    def live_hover_t(self) -> float | None:
        """鼠标此刻在轴体上的实时位置（鼠标停在轴体上按 B 时用）。"""
        return self._hover_t

    # ---------- 绘制 ----------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, BG)
        if self.duration <= 0:
            p.setPen(DIM)
            p.setFont(self.fnt)
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "先打开一个视频文件")
            p.end()
            return

        a, b = self.view
        span = max(b - a, 1e-6)
        step = next((t for t in TICKS if t / span * w >= MIN_GAP_PX), TICKS[-1])

        self._paint_ruler(p, w, a, b, span, step)
        self._paint_thumbs(p, w, a, b)
        self._paint_hover(p, w)
        self._paint_keyframes(p, w, a, b)
        self._paint_segments(p, w, a, b)
        self._paint_cuts(p, w, h)
        self._paint_snap(p, w)
        self._paint_playhead(p, w, h)
        self._paint_minimap(p, w, h)
        p.end()

    def _paint_ruler(self, p, w, a, b, span, step):
        p.fillRect(0, 0, w, RULER_H, RULER)
        p.setFont(self.fnt)
        first = int(a / step) * step
        n = 0
        while True:
            tt = first + step * n
            if tt > b + step:
                break
            px = self.t2x(tt)
            if -1 < px < w + 1:
                p.setPen(MAJOR)
                p.drawLine(int(px), RULER_H - 8, int(px), RULER_H)
                p.setPen(TEXT)
                p.drawText(QRectF(px + 5, 1, min(step / span * w - 8, 160), 15),
                           Qt.AlignLeft | Qt.AlignVCenter, fmt(tt, span > 3600))
                for k in range(1, 5):                      # 每格再分 5 份
                    sx = self.t2x(tt + step * k / 5)
                    if 0 <= sx <= w:
                        p.setPen(MINOR)
                        p.drawLine(int(sx), RULER_H - 3, int(sx), RULER_H)
            n += 1
        p.setPen(QColor("#3a3d42"))
        p.drawLine(0, RULER_H, w, RULER_H)

    def _paint_thumbs(self, p, w, a, b):
        """缩略图带：均匀抽的帧画在 ruler 下方；缩放视图时格子跟着变宽/裁掉。"""
        if not self.thumbs:
            if self.thumb_total:
                p.setPen(DIM)
                p.setFont(self.fnt)
                p.drawText(QRectF(0, RULER_H + 1, w, THUMB_H - 2), Qt.AlignCenter, "缩略图生成中…")
            return
        n = max(self.thumb_total, len(self.thumbs), 1)
        cell = w / n if self.duration else 0
        span = max(b - a, 1e-6)
        for t, img in self.thumbs:
            px = self.t2x(t)
            cw = max(cell * (b - a) / self.duration if self.duration else 0, 24)
            if px + cw < 0 or px > w:
                continue
            r = QRectF(px, RULER_H + 1, cw, THUMB_H - 2)
            p.drawImage(r, img)
            p.setPen(QColor(0, 0, 0, 90))
            p.drawLine(int(px), RULER_H + 1, int(px), RULER_H + THUMB_H)
        p.setPen(QColor("#3a3d42"))
        p.drawLine(0, RULER_H + THUMB_H, w, RULER_H + THUMB_H)

    def _paint_hover(self, p, w):
        """预览“＋切点@光标”会落在哪：鼠标停稳/点过的位置画一条点线。"""
        if self._hover_anchor is None:
            return
        px = self.t2x(self._hover_anchor)
        if -1 <= px <= w + 1:
            p.setPen(QPen(QColor(255, 255, 255, 110), 1, Qt.DotLine))
            p.drawLine(int(px), RULER_H + 1, int(px), LANE_Y + LANE_H + 2)

    def _paint_keyframes(self, p, w, a, b):
        if not self.keys:
            return
        p.setPen(QPen(QColor(KF.red(), KF.green(), KF.blue(), 150), 1))
        for k in self.keys[bisect_left(self.keys, a):]:
            if k > b:
                break
            px = self.t2x(k)
            p.drawLine(int(px), RULER_H + 1, int(px), RULER_H + 6)

    def _paint_segments(self, p, w, a, b):
        for idx, s in enumerate(self.segments):
            x1, x2 = self.t2x(s.start), self.t2x(s.end)
            if x2 < 0 or x1 > w:
                continue
            r = QRectF(max(x1, 0) + 1, LANE_Y, max(x2 - x1 - 2, 3), LANE_H)
            path = QPainterPath()
            path.addRoundedRect(r, 4, 4)
            p.fillPath(path, LANES[idx % len(LANES)])
            p.setPen(QColor(255, 255, 255, 70))
            p.drawPath(path)
            if r.width() > 78:
                p.setPen(QColor("#eef2f6"))
                p.drawText(r.adjusted(8, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft,
                           f"part{s.n} · {s.duration:.1f}s")
            if r.width() > 250:
                p.setPen(QColor("#d3ece8"))
                p.drawText(r.adjusted(8, 0, -8, 0), Qt.AlignVCenter | Qt.AlignRight,
                           f"吸附 {s.drift_start:+.2f}s / {s.drift_end:+.2f}s")

    def _paint_cuts(self, p, w, h):
        for c in self.cuts:
            px = self.t2x(c)
            if px < -10 or px > w + 10:
                continue
            p.setPen(QPen(MARK, 1.5))
            p.drawLine(int(px), RULER_H + 1, int(px), LANE_Y + LANE_H + 4)
            tri = QPainterPath()
            tri.moveTo(px - 6, RULER_H)
            tri.lineTo(px + 6, RULER_H)
            tri.lineTo(px, RULER_H + 10)
            tri.closeSubpath()
            p.fillPath(tri, MARK)
            p.setPen(MARK)
            p.drawText(QRectF(px - 34, LANE_Y + LANE_H + 5, 68, 15), Qt.AlignCenter, fmt(c))

    def _paint_snap(self, p, w):
        if not self.snap_preview:
            return
        ux, sx = self.snap_preview
        px, spx = self.t2x(ux), self.t2x(sx)
        p.setPen(QPen(SNAP, 1.4, Qt.DashLine))
        p.drawLine(int(spx), RULER_H, int(spx), LANE_Y + LANE_H + 6)
        p.setPen(SNAP)
        p.drawText(QRectF(min(px, spx) + 6, LANE_Y - 18, 260, 15), Qt.AlignLeft,
                   f"实际下刀 {fmt(sx)}（{sx - ux:+.2f}s）")

    def _paint_playhead(self, p, w, h):
        px = self.t2x(self.playhead)
        if not (0 <= px <= w):
            return
        p.setPen(QPen(HEAD, 1))
        p.drawLine(int(px), 0, int(px), LANE_Y + LANE_H + 4)
        p.fillRect(QRectF(px - 5, 0, 10, 5), HEAD)

    def _paint_minimap(self, p, w, h):
        """底部概览：整段长度 + 当前视窗位置，长时间轴下不迷路。"""
        a, b = self.view
        if b - a >= self.duration * 0.999:
            return
        y = h - 9
        p.fillRect(QRectF(0, y, w, 6), QColor("#33363b"))
        x1, x2 = self.t2x(a), self.t2x(b)
        p.fillRect(QRectF(max(0, x1), y, min(w, x2) - max(0, x1), 6), QColor("#6d7480"))
        p.setPen(QColor("#22242a"))
        p.drawLine(0, y - 1, w, y - 1)


DIM = QColor("#7d828b")
