"""把 libmpv 画面嵌进 QWidget。

三条实测硬约束（都踩过，别改回去）：

1. 必须 native window（winId 有效），但**不能**加 WA_PaintOnScreen —— Qt 不擦背景时，
   mpv 还没画东西的窗口里是脏帧存，肉眼看着像"视频在放"，其实 current_vo=None。
2. brew 的 mpv 0.42 在 macOS 只有 `macvk`(Vulkan via Metal) 这个 gpu-context
   （`--gpu-context=help` 只列 auto/macvk/displayvk，没有 cocoa），它初始化会
   `dispatch_sync` 回**主队列**。
3. 所以 **mpv 的创建和一切读写都不能发生在 GUI 线程**：
   - 主线程 `MPV(wid=)` 直接自锁，栈停在 `mac_vk_init → __DISPATCH_WAIT_FOR_QUEUE__`；
   - 即便改成"子线程建对象、GUI 线程用 50ms 定时器读属性"，还是会死，栈停在
     `mpv.py _get_property`，表现是界面主循环彻底停摆（切好的文件已经写出来了，
     但进度/校验回不来）。

本文件的做法：一条 mpv 专属线程持有对象，命令经队列进来、属性轮询在线程内做，
结果用 Qt Signal 投回 GUI 线程。GUI 线程永不直接碰 mpv。
"""
from __future__ import annotations

import queue
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import preview as _preview


class MpvWidget(QWidget):
    positionChanged = Signal(float)
    durationChanged = Signal(float)
    pausedChanged = Signal(bool)
    ready = Signal()
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_NativeWindow, True)
        self.setAttribute(Qt.WA_PaintOnScreen, False)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(240)
        self.setStyleSheet("background:#000;")
        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending: str | None = None
        self.info: dict = {}          # GUI 线程只读这个，绝不问 mpv
        self._dur = 0.0
        self._pos = -1.0
        self._paused: bool | None = None

    # ---------------- mpv 专属线程 ----------------
    def showEvent(self, ev):
        super().showEvent(ev)
        self._start()

    def _start(self):
        if self._thread is not None or not self.isVisible():
            return
        wid = int(self.winId())        # 只有 GUI 线程能问 Qt
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, args=(wid,),
                                        daemon=True, name="mpv-thread")
        self._thread.start()

    def _serve(self, wid: int):
        player = None
        last_err = None
        for mode in ("full", "nohw", "audio"):      # 逐级降级：硬解→软解→纯音频
            try:
                player = _preview.create(wid=wid, mode=mode)
                break
            except Exception as e:                   # noqa: BLE001
                last_err = f"{mode}: {type(e).__name__}: {e}"
        if player is None:
            self.error.emit(last_err or "libmpv 创建失败")
            self._thread = None
            return
        self.ready.emit()
        if self._pending:
            self._q.put(("load", (self._pending,)))
        while not self._stop.is_set():
            try:
                cmd = self._q.get(timeout=0.08)
            except queue.Empty:
                cmd = None
            if cmd is not None:
                name, args = cmd
                if name == "quit":
                    break
                try:
                    self._apply(player, name, args)
                except Exception:                    # noqa: BLE001
                    pass
            self._refresh(player)
        try:
            player.terminate()
        except Exception:                            # noqa: BLE001
            pass
        self._thread = None

    def _apply(self, p, name: str, args: tuple):
        if name == "load":
            p.loadfile(args[0])
            p.pause = "yes"
        elif name == "pause":
            p.pause = args[0]
        elif name == "toggle":
            p.pause = "no" if p.pause else "yes"
        elif name == "seek":
            t, rel = args
            p.seek(t, "relative" if rel else "absolute", "exact")
        elif name == "step":
            p.pause = "yes"
            p.command("frame-step" if args[0] > 0 else "frame-back-step")
        elif name == "speed":
            p.speed = args[0]
        elif name == "volume":
            p.volume = args[0]
        elif name == "mute":
            p.aid = "no"                 # 无音频设备的机器：mpv 音频初始化卡死播放 → 禁音频重试
        elif name == "snapshot":
            # 顺带成为正式功能：导出当前帧做封面/缩略图
            p.command("screenshot-to-file", args[0], args[1] if len(args) > 1 else "video")

    def _refresh(self, p):
        try:
            d = p.duration or 0.0
            if d and d != self._dur:
                self._dur = d
                self.durationChanged.emit(d)
            pos = p.time_pos
            if pos is not None and abs(pos - self._pos) > 0.02:
                self._pos = pos
                self.positionChanged.emit(float(pos))
            paused = bool(p.pause)
            if paused != self._paused:
                self._paused = paused
                self.pausedChanged.emit(paused)
            self.info = {"duration": d, "time_pos": pos, "pause": paused,
                         "video_codec": p.video_codec, "current_vo": p.current_vo}
        except Exception:                            # noqa: BLE001 关窗瞬间取不到属性
            pass

    # ---------------- 对外接口：一律入队，立即返回 ----------------
    def _send(self, name: str, *args):
        if self._thread is None:
            self._start()
        self._q.put((name, args))

    def load(self, path: str):
        self._pending = path
        self._start()
        if self._thread is None:          # 窗口还没 realize，showEvent 时 _serve 会自己取
            self._pending = path

    def play(self):
        self._send("pause", "no")

    def pause(self):
        self._send("pause", "yes")

    def toggle(self):
        self._send("toggle")

    def seek(self, t: float, relative: bool = False):
        self._send("seek", float(t), bool(relative))

    def step_frame(self, delta: int = 1):
        self._send("step", int(delta))

    def set_speed(self, v: float):
        self._send("speed", float(v))

    def set_volume(self, v: int):
        self._send("volume", int(v))

    def snapshot(self, path: str, mode: str = "video"):
        """让 mpv 把 VO 正在渲染的帧存成文件（取封面/缩略图用）。"""
        self._send("snapshot", path, mode)

    @property
    def is_ready(self) -> bool:
        return self._thread is not None

    @property
    def player(self):
        """恒为 None：GUI 线程不允许直接操作 mpv，状态读 self.info。"""
        return None

    def shutdown(self):
        if self._thread is not None:
            self._stop.set()
            self._q.put(("quit", ()))
            self._thread.join(timeout=3)
            self._thread = None

    def closeEvent(self, ev):
        self.shutdown()
        super().closeEvent(ev)
