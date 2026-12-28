"""主窗口：预览 + 时间轴 + 段列表 + 日志，全部复用 src/vcs 引擎，不在 UI 层重写逻辑。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QThread, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence, QImage
from ..ffproc import CNO, locate as ff_locate
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSlider,
                               QSplitter, QStatusBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import plan as _plan
from .. import verify as _verify
from ..ffproc import FFmpegError
from .model import CutWorker, Project, ScanWorker, VerifyWorker
from .mpv_widget import MpvWidget
from .timeline import TimelineWidget, fmt


def hsize(n: float) -> str:
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or u == "TiB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.2f} {u}"
        n /= 1024
    return f"{n:.2f} TiB"


class ThumbWorker(QThread):
    """后台按指定时刻并行抽帧：ffmpeg -ss t -frames:v 1。

    抽到一帧就通过 one 发一帧，界面边抽边显示；时间轴缩放/平移时由
    TimelineWidget 发出 thumbsWanted，这里只抽当前视窗缺的那些帧。
    """
    one = Signal(float, object)
    done = Signal(object)

    def __init__(self, path, times, parent=None):
        super().__init__(parent)
        self.path = path
        self.times = [round(float(t), 3) for t in times]

    def run(self):
        import subprocess, tempfile
        from concurrent.futures import ThreadPoolExecutor, as_completed
        if not self.times:
            self.done.emit([])
            return
        ffmpeg = ff_locate("ffmpeg")
        tmp = tempfile.gettempdir()
        tag = f"{os.getpid()}_{id(self)}"

        def grab(arg):
            idx, t = arg
            png = os.path.join(tmp, f"vcs_thumb_{tag}_{idx}.png")
            try:
                r = subprocess.run([ffmpeg, "-ss", f"{t:.3f}", "-i", self.path,
                                    "-frames:v", "1", "-vf", "scale=160:-2", "-y", png],
                                   capture_output=True, timeout=60, creationflags=CNO)
                if r.returncode == 0 and os.path.exists(png):
                    return t, png
            except Exception:
                pass
            try:
                if os.path.exists(png):
                    os.remove(png)
            except OSError:
                pass
            return t, None

        out = []
        # 4K 60fps 长视频单帧 seek+解码约 1~2 秒；并行抽帧把整批时间压到原来 1/6 左右
        workers = min(8, max(2, os.cpu_count() or 4), len(self.times))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(grab, (i, t)) for i, t in enumerate(self.times)]
            for fut in as_completed(futs):
                try:
                    t, png = fut.result()
                except Exception:
                    continue
                if not png:
                    continue
                img = QImage(png)
                try:
                    os.remove(png)
                except OSError:
                    pass
                if not img.isNull():
                    out.append((t, img))
                    self.one.emit(t, img)
        out.sort(key=lambda x: x[0])
        self.done.emit(out)


def norm_cuts(cuts, min_gap: float = 0.05) -> list[float]:
    """切点规范化：始终升序、去重（相距 < min_gap 视为同一点）。"""
    out: list[float] = []
    for c in sorted(round(float(x), 3) for x in cuts):
        if not out or c - out[-1] >= min_gap:
            out.append(c)
    return out


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("VideoCut Studio — 无损分段")
        self.resize(1280, 800)
        self.p = Project()
        self.on_scan_done = None          # 供外部（测试/脚本）挂回调
        self.on_verify_done = None
        self.ask_output = True            # 交互式确认输出目录；自动化测试里关掉
        self._scan = self._cutw = self._ver = None
        self._thumbw = None
        self._thumb_gen = 0
        self._thumb_queue: list[float] = []
        self._thumb_queued: set[float] = set()
        self._thumb_active = False
        self._thumb_logged = False
        self._build_ui()
        self._build_menu()
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("打开一个视频文件开始")

    # ---------------- UI ----------------
    def _build_ui(self):
        root = QWidget()
        v = QVBoxLayout(root)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        # 顶部：文件与输出
        top = QHBoxLayout()
        self.btn_open = QPushButton("打开视频…")
        self.btn_open.clicked.connect(self.on_open)
        self.file_label = QLabel("未选择文件")
        self.file_label.setStyleSheet("color:#c8cbd0")
        top.addWidget(self.btn_open)
        top.addWidget(self.file_label, 1)
        v.addLayout(top)

        # 预览
        self.preview = MpvWidget()
        self.preview.positionChanged.connect(self.on_position)
        self.preview.durationChanged.connect(lambda d: None)
        self.preview.error.connect(lambda m: (self.log_line(f"✗ 预览不可用: {m}"),
                                              self.statusBar().showMessage(f"⚠ 预览不可用: {m}")))
        self.preview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        v.addWidget(self.preview, 5)

        # 走带（引用 timeline，所以 timeline 必须先建）
        self.timeline = TimelineWidget()
        self.timeline.setMinimumHeight(120)

        bar = QHBoxLayout()
        for text, slot in (("⏮", lambda: self.preview.seek(0)),
                           ("◀", lambda: self.preview.step_frame(-1)),
                           ("▶‖", self._toggle_play),
                           ("▶", lambda: self.preview.step_frame(1)),
                           ("⏭", lambda: self.preview.seek(self.p.duration - 0.1))):
            b = QPushButton(text)
            b.setFixedWidth(44)
            b.clicked.connect(slot)
            bar.addWidget(b)
        self.time_label = QLabel("00:00.000 / --:--")
        self.time_label.setStyleSheet("color:#e8eaee;font-family:Menlo,Consolas;")
        bar.addWidget(self.time_label)
        bar.addSpacing(16)
        bar.addWidget(QLabel("倍速"))
        self.speed = QComboBox()
        self.speed.addItems(["0.25", "0.5", "1", "2", "4", "8"])
        self.speed.setCurrentText("1")
        self.speed.currentTextChanged.connect(lambda t: self.preview.set_speed(float(t)))
        bar.addWidget(self.speed)
        bar.addSpacing(16)
        bar.addWidget(QLabel("音量"))
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(100)
        self.vol.setFixedWidth(120)
        self.vol.setToolTip("预览音量 0–100。只影响预览播放的声音；输出文件不受影响——"
                           "切割是 stream copy，音频包原样搬运，码率/音量都不变。")
        self.vol.valueChanged.connect(self.preview.set_volume)
        bar.addWidget(self.vol)
        bar.addSpacing(16)
        bar.addWidget(QLabel("缩放"))
        for text, fn in (("-", lambda: self.timeline.zoom(1.6)), ("+", lambda: self.timeline.zoom(1 / 1.6)),
                         ("适应", self.timeline.fit)):
            b = QPushButton(text)
            b.setFixedWidth(44)
            b.clicked.connect(fn)
            bar.addWidget(b)
        self.btn_cut_at_cursor = QPushButton("＋切点@光标")
        self.btn_cut_at_cursor.setFixedWidth(96)
        self.btn_cut_at_cursor.setToolTip("先在时间轴上要下刀的位置停一下（或点一下，点线即落点），"
                                          "再点这个按钮；鼠标停在目标处直接按 B 更稳（不用移开鼠标）。"
                                          "没在轴体上停过则按播放位打")
        self.btn_cut_at_cursor.clicked.connect(self.add_cut_at_cursor)
        bar.addWidget(self.btn_cut_at_cursor)
        bar.addStretch(1)
        bar.addWidget(QLabel("拖轴体=跟手scrub  滚轮=缩放  shift+滚轮=平移  尺点击=跳  双击=加切点  右键切点=删除  I=播放位切点  B=鼠标处切点"))
        v.addLayout(bar)

        # 时间轴接线（实例已在走带之前创建）
        self.timeline.cutAdded.connect(self.add_cut)
        self.timeline.cutMoved.connect(self.move_cut)
        self.timeline.cutRemoved.connect(self.remove_cut)
        self.timeline.seekRequested.connect(self.on_seek)
        self.timeline.thumbsWanted.connect(self._on_thumbs_wanted)
        v.addWidget(self.timeline, 2)

        # 下半：段列表 + 日志
        split = QSplitter(Qt.Horizontal)
        left = QGroupBox("分段")
        lv = QVBoxLayout(left)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["段", "起", "止", "时长", "吸附偏移", "预计大小", "状态/实际"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(168)          # 至少看得见 6 段，别被下方控件挤掉
        for i, w in enumerate((48, 88, 88, 74, 108, 104, 150)):
            self.table.setColumnWidth(i, w)
        self.table.cellClicked.connect(self.on_row_click)
        lv.addWidget(self.table)

        ctrl = QHBoxLayout()
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("输出目录（默认与源同目录）")
        btn_out = QPushButton("选择…")
        btn_out.clicked.connect(self.on_pick_out)
        self.out_edit.editingFinished.connect(
            lambda: setattr(self.p, "out_dir", self.out_edit.text().strip() or self.p.out_dir))
        self.mode = QComboBox()
        self.mode.addItems(["copy（无损吸附关键帧）", "precise（未实现，见日志）"])
        self.mode.currentIndexChanged.connect(self.on_mode)
        self.overwrite = QCheckBox("覆盖已存在")
        self.dv_mkv = QCheckBox("留杜比母版→输出 MKV")
        self.dv_mkv.setChecked(False)
        self.dv_mkv.setToolTip("默认不勾：保持 MP4，上传 B站/剪映/VLC 兼容性最好（B站 会重编码，杜比标识留不住）。\n"
                               "勾选则输出 MKV，保住 Dolby Vision 的 dvvC 配置框；"
                               "注意 VLC 打开 MKV 可能不认旋转标记（竖拍会躺倒），请用 IINA/mpv。")
        self.dv_mkv.toggled.connect(self._apply_container_rule)
        # 上传上限（B站普通账号单文件 16GB）：预计大小超了就在表里标红
        self.limit_gb = QDoubleSpinBox()
        self.limit_gb.setRange(0.1, 500.0)
        self.limit_gb.setDecimals(1)
        self.limit_gb.setValue(16.0)
        self.limit_gb.setSuffix(" GB 上限")
        self.limit_gb.setToolTip("单段预计大小超过这个值就标红；点右边“超限补刀”自动在段内按字节均分补切点。")
        self.limit_gb.valueChanged.connect(self.refresh_plan)
        self.btn_split = QPushButton("超限补刀")
        self.btn_split.setToolTip("给所有超过上限的段自动补切点（切在真实关键帧上，仍然无损）")
        self.btn_split.clicked.connect(self.on_autosplit)
        ctrl.addWidget(QLabel("输出"))
        ctrl.addWidget(self.out_edit, 1)
        ctrl.addWidget(btn_out)
        ctrl.addWidget(self.mode)
        ctrl.addWidget(self.dv_mkv)
        ctrl.addWidget(self.limit_gb)
        ctrl.addWidget(self.btn_split)
        ctrl.addWidget(self.overwrite)
        lv.addLayout(ctrl)

        runbar = QHBoxLayout()
        self.btn_cut = QPushButton("开始切割")
        self.btn_cut.setStyleSheet("background:#2f7d4f;color:white;padding:6px 14px;font-weight:600;")
        self.btn_cut.clicked.connect(self.on_cut_all)
        self.btn_cut.setEnabled(False)
        self.btn_only = QPushButton("只切选中段")
        self.btn_only.setToolTip("在下面的「分段」表里选一段或多段（Ctrl/Shift 多选）再按。"
                                 "磁盘放不下整片时用它分批出片：切→传→删→再切下一批。")
        self.btn_only.clicked.connect(self.on_cut_selected)
        self.btn_only.setEnabled(False)
        self.btn_clear = QPushButton("清除切点")
        self.btn_clear.clicked.connect(self.clear_cuts)
        self.prog = QProgressBar()
        self.prog.setTextVisible(True)
        self.prog.setFormat("%p%")
        runbar.addWidget(self.btn_cut)
        runbar.addWidget(self.btn_only)
        runbar.addWidget(self.btn_clear)
        runbar.addWidget(self.prog, 1)
        lv.addLayout(runbar)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setStyleSheet("background:#15161a;color:#c9ccd2;")
        right = QGroupBox("日志 / 校验")
        rv = QVBoxLayout(right)
        rv.addWidget(self.log)

        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([760, 460])
        v.addWidget(split, 5)
        # 预览 : 时间轴 : 下方面板 的高度配比，避免分段表被压扁
        v.setStretch(1, 4)      # 预览
        v.setStretch(3, 3)      # 时间轴
        v.setStretch(4, 6)      # 分段 + 日志
        self.setCentralWidget(root)

    def _build_menu(self):
        m = self.menuBar().addMenu("文件")
        m.addAction(QAction("打开视频…", self, shortcut=QKeySequence("Ctrl+O"), triggered=self.on_open))
        m.addSeparator()
        m.addAction(QAction("退出", self, shortcut=QKeySequence("Ctrl+Q"), triggered=self.close))
        e = self.menuBar().addMenu("编辑")
        e.addAction(QAction("在播放位置打切点", self, shortcut=QKeySequence("I"), triggered=self.cut_at_playhead))
        e.addAction(QAction("删除最近的切点", self, shortcut=QKeySequence("Delete"), triggered=self.pop_cut))
        e.addAction(QAction("清除全部切点", self, triggered=self.clear_cuts))

    def keyPressEvent(self, ev):
        k = ev.key()
        if k == Qt.Key_Space:
            self._toggle_play()
        elif k == Qt.Key_Left:
            self.preview.step_frame(-1)
        elif k == Qt.Key_Right:
            self.preview.step_frame(1)
        elif k in (Qt.Key_I,):
            self.cut_at_playhead()
        elif k in (Qt.Key_B,):
            self.cut_at_mouse()
        elif k in (Qt.Key_O,):
            self.mark_out()
        else:
            super().keyPressEvent(ev)

    # ---------------- 日志 ----------------
    def log_line(self, s: str):
        self.log.appendPlainText(s)
        if os.environ.get("VCS_VERBOSE"):          # 自动化测试/排障时把界面日志同时打到 stdout
            print(f"[ui] {s}", flush=True)

    # ---------------- 打开与扫描 ----------------
    def on_open(self):
        fn, _ = QFileDialog.getOpenFileName(self, "选择视频", str(Path.home()),
                                           "视频 (*.mp4 *.mov *.m4v *.mkv *.ts *.mpg);;所有文件 (*)")
        if fn:
            self.load(fn)

    def load(self, fn: str):
        # 作废上一个视频还在跑的缩略图任务，清空队列
        self._thumb_gen += 1
        self._thumb_queue = []
        self._thumb_queued = set()
        self._thumb_active = False
        self._thumb_logged = False
        self._thumbw = None
        self.p = Project(path=fn, out_dir=str(Path(fn).parent))
        self.out_edit.setText(self.p.out_dir)
        self.file_label.setText(Path(fn).name)
        self.table.setRowCount(0)
        self.timeline.set_thumbs([])                  # 清掉上一个视频的缩略图
        self.log.clear()
        self.log_line(f"打开: {fn}")
        try:
            self.preview.load(fn)
        except RuntimeError as e:                    # libmpv 缺失
            self.log_line(f"⚠ 预览不可用: {e}")
        self.prog.setRange(0, 100)
        self.prog.setValue(0)
        self.prog.setFormat("扫描关键帧 %p%")
        self._scan = ScanWorker(fn, self)
        self._scan.progress.connect(self._on_scan_progress)
        self._scan.finished_ok.connect(self.on_scanned)
        self._scan.failed.connect(lambda m: (self.log_line("✗ " + m), self.prog.setFormat("失败")))
        self._scan.start()
        self.log_line("正在扫描关键帧：需要通读整个文件的包索引，大文件（几十 GB）可能要几分钟，"
                      "进度条会走；扫过一次后会缓存，再打开就秒出")

    def _on_thumb(self, t, img):
        w = self.sender()
        if not isinstance(w, ThumbWorker) or getattr(w, "token", -1) != self._thumb_gen:
            return                                    # 已切到别的视频，丢掉旧任务结果
        self.timeline.add_thumb(t, img)

    def _on_thumbs_wanted(self, times):
        """时间轴当前视窗（缩放/平移后）缺少的缩略图时刻 → 排队后台抽取。"""
        if not self.p.path or not self.p.info or not times:
            return
        for t in times:
            key = round(float(t), 3)
            if key not in self._thumb_queued:
                self._thumb_queued.add(key)
                self._thumb_queue.append(key)
        self._pump_thumbs()

    def _pump_thumbs(self):
        if self._thumb_active or not self._thumb_queue or not self.p.path:
            return
        batch = self._thumb_queue[:16]
        del self._thumb_queue[:16]
        w = ThumbWorker(self.p.path, batch, self)
        w.token = self._thumb_gen
        w.one.connect(self._on_thumb)
        w.done.connect(self._on_thumbs_batch_done)
        self._thumbw = w
        self._thumb_active = True
        w.start()

    def _on_thumbs_batch_done(self, results):
        w = self.sender()
        if not isinstance(w, ThumbWorker):
            return
        for t in w.times:
            self._thumb_queued.discard(round(float(t), 3))
        if getattr(w, "token", -1) != self._thumb_gen:
            return
        self._thumb_active = False
        if results and not self._thumb_logged:
            self._thumb_logged = True
            self.log_line(f"缩略图 {len(results)} 帧已抽（后台 ffmpeg，不冻 UI）")
        self._pump_thumbs()

    def _on_scan_progress(self, frac: float, n: int):
        self.prog.setValue(int(frac * 100))
        self.prog.setFormat(f"扫描关键帧 %p%（已扫 {n} 个关键帧）")

    def on_scanned(self, keys, meta):
        self.p.keys = keys
        self.p.offs = meta.get("offs") or []
        self.p.info = meta["info"]
        g = meta["gop"]
        self.timeline.set_media(self.p.duration, keys)   # 会自动请求当前视窗的缩略图
        self.btn_cut.setEnabled(bool(keys))
        self.btn_only.setEnabled(bool(keys))
        self.prog.setFormat("就绪")
        self.prog.setValue(100)
        info = self.p.info
        v = info.video
        self.log_line(info.summary())
        self.log_line(f"关键帧 {len(keys)} 个；GOP 均值 {g['avg']:.2f}s（最短 {g['min']:.2f}，最长 {g['max']:.2f}）"
                      if g.get("avg") else "⚠ 没找到关键帧，可能不是可切容器")
        self.log_line(f"杜比视界: {'是 → ' + v.hdr_kind if v and v.is_dolby_vision else '未检出 side data'}；"
                      f"容器标记 {meta.get('markers') or '无'}")
        self.statusBar().showMessage(
            f"{Path(self.p.path).name} · {fmt(self.p.duration)} · {hsize(info.size)} · "
            f"{'杜比视界' if v and v.is_dolby_vision else '非杜比'} · GOP≈{g.get('avg', 0):.1f}s")
        if self.on_scan_done:
            self.on_scan_done(keys, meta)
        self._apply_container_rule()

    # ---------------- 切点 ----------------
    def add_cut(self, t: float):
        if not self.p.duration:
            return
        if any(abs(t - c) < 0.05 for c in self.p.cuts):
            return
        self.p.cuts = norm_cuts(self.p.cuts + [round(t, 3)])
        self.refresh_plan()

    def add_cut_at_cursor(self):
        """＋切点@光标：按鼠标在时间轴上停稳/点过的位置打切点。"""
        t = self.timeline.hover_t
        if t is None:
            t = self._pos
            self.log_line("鼠标还没在时间轴上停过：按播放位打了切点")
        self.add_cut(t)

    def cut_at_mouse(self):
        """鼠标正停在时间轴上时按 B：就在鼠标当前处打切点（不用把鼠标移去按钮）。"""
        t = self.timeline.live_hover_t
        if t is None or not self.timeline.underMouse():
            self.log_line("鼠标先停在时间轴要下刀的位置，再按 B")
            return
        self.add_cut(t)

    def cut_at_playhead(self):
        if self.p.duration:
            self.add_cut(self._pos)

    def mark_out(self):
        self.add_cut(self._pos)

    def pop_cut(self):
        if self.p.cuts:
            self.p.cuts = norm_cuts(self.p.cuts)[:-1]
            self.refresh_plan()

    def clear_cuts(self):
        self.p.cuts = []
        self.refresh_plan()

    def move_cut(self, i: int, t: float):
        # i 是时间轴上按升序排列的切点序号；始终按升序处理，拖过其它切点/重排也不会错位
        ordered = norm_cuts(self.p.cuts)
        if 0 <= i < len(ordered):
            ordered[i] = round(t, 3)
            self.p.cuts = norm_cuts(ordered)
            self.refresh_plan()

    def remove_cut(self, i: int):
        # 同样按时间轴显示顺序（升序）删除，不能直接 pop 未排序的 p.cuts
        ordered = norm_cuts(self.p.cuts)
        if 0 <= i < len(ordered):
            ordered.pop(i)
            self.p.cuts = ordered
            self.refresh_plan()

    def _apply_container_rule(self, *_a):
        """源含杜比视界时的容器取舍，交给你勾，默认 MP4（上传 B站 兼容性优先）。"""
        info = self.p.info
        v = info.video if info else None
        if v is None or not getattr(v, "is_dolby_vision", False):
            self.p.force_ext = None
            return
        if getattr(self.dv_mkv, "isChecked", lambda: False)():
            self.p.force_ext = ".mkv"
            self.log_line("ℹ 留杜比母版：输出 .mkv，保住 Dolby Vision 的 dvvC 配置框。"
                          "注意 VLC 打开 MKV 可能不认旋转标记（竖拍躺倒），请用 IINA / mpv。")
        else:
            self.p.force_ext = None
            self.log_line("ℹ 保持 MP4（上传/剪辑兼容最好）：会丢 dvvC 配置框，画面数据不动，"
                          "仍是 10bit HLG HDR；B站 上传后本来也会重编码。要留杜比母版就勾上左边那项。")
        self.refresh_plan()

    def on_mode(self, idx: int):
        self.p.mode = "precise" if idx == 1 else "copy"
        if self.p.mode == "precise":
            self.log_line("⚠ precise：边界那一小段会重编码，**该段前部会失去杜比视界 RPU**（ffmpeg 无杜比编码器），"
                          "且码率改变。要真正无损请用 copy。")
        self.refresh_plan()

    def refresh_plan(self):
        self.p.results = []          # 切点变了，之前的“实际大小”就不再对应这些段了
        self.timeline.set_cuts(self.p.cuts)
        try:
            segs = self.p.rebuild_plan()
        except Exception as e:                       # noqa: BLE001
            self.log_line(f"计划失败: {e}")
            segs = []
        self.timeline.set_segments(segs)
        self._fill_table(segs)

    def _limit_bytes(self) -> int:
        """平台说的 16G 按十进制 GB（10^9）算，比 1GiB 严——宁可少切一点也不上传被拒。"""
        return int(self.limit_gb.value() * 1_000_000_000)

    def _fill_table(self, segs):
        self.table.setRowCount(len(segs))
        limit = self._limit_bytes()
        res = {r.n: r for r in self.p.results}
        over = []
        for r, s in enumerate(segs):
            est = s.est_bytes
            est_txt = ("—" if not est else (("≈ " if not s.est_exact else "") + hsize(est)))
            got = res.get(s.n)
            st_txt = (f"{'✓' if got.status == 'ok' else '·'} 实际 {hsize(got.size)}" if got else "待切")
            vals = [f"part{s.n}", fmt(s.start), fmt(s.end), f"{s.duration:.2f}s",
                    f"{s.drift_start:+.2f} / {s.drift_end:+.2f}s", est_txt, st_txt]
            red = bool(limit and est and est > limit)
            if red:
                over.append(s)
            for c, val in enumerate(vals):
                it = QTableWidgetItem(str(val))
                it.setTextAlignment(Qt.AlignCenter if c < 5 else Qt.AlignRight | Qt.AlignVCenter)
                if red and c in (0, 5):
                    it.setForeground(QColor(255, 132, 132))
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self.table.setItem(r, c, it)
        if not segs:
            return
        tot = sum(s.est_bytes or 0 for s in segs)
        src = int(getattr(self.p.info, "size", 0) or 0)
        lim = f"{self.limit_gb.value():g} GB（{limit/2**30:.1f} GiB）"
        msg = f"{len(segs)} 段 · 预计合计 {hsize(tot)}（源 {hsize(src)}）"
        if over:
            self.statusBar().showMessage(msg + f" · ⚠ {len(over)} 段超过 {lim} 上限")
            self.log_line("⚠ 超过上限：" + "、".join(f"part{s.n} {hsize(s.est_bytes)}" for s in over)
                          + f"（上限 {lim}）。点“超限补刀”会在这些段里按字节均分补关键帧切点，仍然无损。")
        else:
            self.statusBar().showMessage(msg + f" · 全部 ≤ {lim} ✓")
        sig = (len(segs), tot)
        if over or sig != getattr(self, "_last_sig", None):
            self._last_sig = sig
            self.log_line(msg + ("" if over else f" · 全部 ≤ {lim} ✓")
                          + ("" if any(getattr(s, "est_exact", False) for s in segs) else "（按时长估算）"))

    def on_autosplit(self):
        """给超限段补切点：按字节均分，落点必须是真实关键帧。"""
        limit = self._limit_bytes()
        pts = self.p.suggest_splits(limit)
        if not pts:
            self.log_line("没有超过上限的段，或者段内关键帧数量不足以再切。")
            return
        before = {round(float(x), 3) for x in self.p.cuts}
        added = sorted(set(round(float(x), 3) for x in pts) - before)
        self.p.cuts = norm_cuts(list(before) + added)
        self.refresh_plan()
        self.log_line(f"已补 {len(added)} 个切点（按 {self.limit_gb.value():g} GB 均分）："
                      + "、".join(fmt(t) for t in added))

    def on_row_click(self, row, _col):
        if 0 <= row < len(self.p.segments):
            t = self.p.segments[row].start
            self.preview.seek(t)
            self.timeline.ensure_visible(t)

    def on_pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "输出目录", self.out_edit.text() or str(Path.home()))
        if d:
            self.out_edit.setText(d)
            self.p.out_dir = d

    # ---------------- 播放位置 ----------------
    _pos = 0.0

    def _toggle_play(self):
        self.preview.toggle()
        self._diag_pos = self._pos
        QTimer.singleShot(2500, self._play_diag)

    def _play_diag(self):
        # 播放停滞诊断：Δ≈0 = mpv 没真放（vo/gpu/音频初始化问题），日志留痕供跨机器排查
        self.log_line(f"play+2.5s: pos {self._pos:.2f}（Δ{self._pos - self._diag_pos:+.2f}）")

    def on_position(self, t: float):
        self._pos = t
        self.timeline.set_playhead(t)
        ms = int(round(t * 1000))
        self.time_label.setText(f"{ms // 60000:02d}:{ms % 60000 // 1000:02d}.{ms % 1000:03d}")

    def on_seek(self, t: float):
        self.preview.seek(t)

    # ---------------- 切割 ----------------
    def on_cut_all(self):
        self.p.only = []
        self.on_cut()

    def on_cut_selected(self):
        rows = {i.row() for i in self.table.selectedIndexes()}
        nos = sorted(self.p.segments[r].n for r in rows if r < len(self.p.segments))
        if not nos:
            self.log_line("先在「分段」表里点选要切的段（可 Ctrl/Shift 多选），再按这个按钮。")
            return
        self.p.only = nos
        self.on_cut()

    def _pending(self) -> list:
        only = set(self.p.only)
        return [s for s in self.p.segments if not only or s.n in only]

    def on_cut(self):
        if not self.p.segments:
            self.log_line("没有切点，双击时间轴或用 I 键加")
            return
        segs = self._pending()
        if not segs:
            self.p.only = []
            self.log_line("选中的段不存在，已重置为全部段。")
            return
        if self.p.only:
            self.log_line("本次只切：" + "、".join(f"part{s.n}（{hsize(s.est_bytes or 0)}）" for s in segs))
        # 默认与源同目录会越切越乱（part1..partN 混在源片旁边），首次开切前确认一次
        src_dir = str(Path(self.p.path).parent)
        if self.ask_output and (not self.p.out_dir or self.p.out_dir == src_dir):
            d = QFileDialog.getExistingDirectory(self, "选择输出目录（建议单独建一个，别和源混放）",
                                                self.p.out_dir or src_dir)
            if not d:
                self.log_line("已取消：没选输出目录")
                return
            self.p.out_dir = d
            self.out_edit.setText(d)
        out = Path(self.p.out_dir or src_dir)
        out.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(out).free
        # 无损切 ≈ 把源完整复制一遍，需要的是「所有段预计大小之和 + 余量」，不是源的一半
        need = sum((s.est_bytes or 0) for s in segs) or int(getattr(self.p.info, "size", 0) or 0)
        need = int(need * 1.03) + (64 << 20)
        if free < need:
            self.log_line(f"✗ 已拒绝开始：输出盘 {out} 只剩 {hsize(free)}，本次要写约 {hsize(need)}。"
                          "无损切是整份复制，写到一半空间耗尽会留下一堆残缺文件。")
            self.log_line("  要么把输出目录换到外接盘（点「选择…」），要么先腾出内置盘空间："
                          "JetBrains/浏览器缓存通常在 ~/Library/Caches 里，可以安全清。")
            QMessageBox.warning(self, "空间不足",
                                f"输出盘只剩 {hsize(free)}，这次需要约 {hsize(need)}。\n\n"
                                "请把输出目录改到外接盘，或先清理空间后再切。")
            return
        self.p.results = []
        self.log_line(f"开始切割 {len(segs)} 段 → {out}")
        self.btn_cut.setEnabled(False)
        self.btn_only.setEnabled(False)
        self.prog.setRange(0, len(segs))
        self.prog.setValue(0)
        self.prog.setFormat("第 %v / %m 段")
        self._cutw = CutWorker(self.p, self)
        self._cutw.seg_progress.connect(
            lambda n, f: self.prog.setFormat(f"第 {n}/{len(self.p.segments)} 段 {f * 100:.0f}%"))
        self._cutw.seg_done.connect(self._on_seg_done)
        self._cutw.all_done.connect(self.on_cut_done)
        self._cutw.failed.connect(lambda m: (self.log_line("✗ " + m), self.btn_cut.setEnabled(True),
                                             self.btn_only.setEnabled(True)))
        self._cutw.start()

    def _on_seg_done(self, r):
        self.log_line(f"[{r.status}] part{r.n} {r.name} {hsize(r.size)} {r.elapsed:.1f}s {r.note}")
        if 0 <= r.n - 1 < self.table.rowCount():
            self.table.item(r.n - 1, 6).setText(("✓ " if r.status == "ok" else "· ") + f"实际 {hsize(r.size)}")

    def on_cut_done(self, results):
        self.p.results = results
        self.btn_cut.setEnabled(True)
        self.btn_only.setEnabled(True)
        self.prog.setFormat("切割完成")
        ok = [r.path for r in results if r.status in ("ok", "skipped")]
        self.log_line(f"完成 {len(ok)}/{len(results)} 段，开始校验…")
        # 校验要通读源文件与每个分段（80G 级别要几分钟），进度条切成忙碌态，别让人以为死了
        self.prog.setRange(0, 0)
        self.prog.setFormat("校验中：正在通读源与各段核对包数/流指纹，大文件需要几分钟…")
        self.log_line("校验中：需通读源文件和所有分段，几十 GB 素材要等几分钟，进度条会一直流动。")
        self._ver = VerifyWorker(self.p.path, ok, self.p.info, self, partial=bool(self.p.only))
        self._ver.done.connect(self.on_verified)
        self._ver.failed.connect(lambda m: self.log_line("✗ 校验失败: " + m))
        self._ver.start()

    def on_verified(self, rep: dict):
        self.p.report = rep
        self.prog.setRange(0, 1)
        self.prog.setValue(1)
        self.prog.setFormat("校验完成")
        self.log_line("")
        self.log_line(_verify.render(rep))
        self.log_line("")
        if rep["ok"]:
            self.statusBar().showMessage("校验通过：流指纹、杜比标记、包数全部守恒")
        else:
            self.statusBar().showMessage(f"⚠ 校验发现 {len(rep['failures'])} 项问题，见右侧日志")
        if self.on_verify_done:
            self.on_verify_done(rep)
