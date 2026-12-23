"""项目状态与后台线程。

扫关键帧 / 切割 / 校验都会阻塞几十秒到几分钟，一律放 QThread，UI 只收信号。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .. import cut as _cut
from .. import index as _index
from .. import plan as _plan
from .. import probe as _probe
from .. import verify as _verify


@dataclass
class Project:
    path: str = ""
    info: object = None
    keys: list = field(default_factory=list)
    offs: list = field(default_factory=list)            # 每个关键帧的字节偏移（精确预估大小用）
    cuts: list = field(default_factory=list)          # 用户切点（秒，未吸附）
    mode: str = "copy"
    min_gap: float = 0.5
    out_dir: str = ""
    naming: str = "{stem}_part{n}{ext}"
    force_ext: str | None = None
    only: list = field(default_factory=list)             # 只切这些段号（空间有限时分批出片）
    segments: list = field(default_factory=list)
    results: list = field(default_factory=list)
    report: dict = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return self.info.duration if self.info else 0.0

    def options(self) -> _plan.PlanOptions:
        return _plan.PlanOptions(mode=self.mode, min_gap=self.min_gap,
                                 out_dir=self.out_dir or str(Path(self.path).parent),
                                 naming=self.naming, force_ext=self.force_ext)

    def rebuild_plan(self) -> list:
        if not (self.info and self.cuts):
            self.segments = []
            return self.segments
        self.segments = _plan.build_plan(self.path, sorted(self.cuts), self.duration,
                                         self.keys, self.options(),
                                         offsets=self.offs or None,
                                         filesize=int(getattr(self.info, "size", 0) or 0))
        return self.segments

    def over_limit(self, limit_bytes: int) -> list:
        """返回预计大小超过上限的段。"""
        if limit_bytes <= 0:
            return []
        return [s for s in self.segments if (s.est_bytes or 0) > limit_bytes]

    def suggest_splits(self, limit_bytes: int) -> list[float]:
        """给所有超限段算出补刀切点（真实关键帧时刻）。"""
        out: list[float] = []
        for s in self.over_limit(limit_bytes):
            out += _plan.split_for_limit(s, self.keys, self.offs or None,
                                         int(getattr(self.info, "size", 0) or 0), limit_bytes)
        return sorted(set(round(x, 3) for x in out))


class ScanWorker(QThread):
    progress = Signal(float, int)
    finished_ok = Signal(list, dict)
    failed = Signal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path

    def run(self):
        try:
            info = _probe.probe(self.path)
            keys, offs = _index.scan(self.path, on_progress=lambda f, n: self.progress.emit(f or 0.0, n))
            # 容器 fourcc 扫描要读头尾各 16MB，放线程里做，别在 GUI 线程同步读盘
            markers = _verify.container_markers(self.path)
            self.finished_ok.emit(keys, {"info": info, "gop": _index.gop_stats(keys),
                                         "markers": markers, "offs": offs})
        except Exception as e:                       # noqa: BLE001
            self.failed.emit(f"{type(e).__name__}: {e}")


class CutWorker(QThread):
    seg_progress = Signal(int, float)
    seg_done = Signal(object)
    all_done = Signal(list)
    failed = Signal(str)

    def __init__(self, proj: Project, parent=None):
        super().__init__(parent)
        self.p = proj

    def run(self):
        try:
            opts = self.p.options()
            out = Path(self.p.out_dir or Path(self.p.path).parent)
            out.mkdir(parents=True, exist_ok=True)

            def on_prog(seg, frac):
                self.seg_progress.emit(seg.n, frac)

            segs = ([s for s in self.p.segments if s.n in set(self.p.only)]
                    if self.p.only else list(self.p.segments))
            res = _cut.cut_all(self.p.path, segs, out, opts,
                               on_progress=on_prog, on_segment=self.seg_done.emit)
            self.all_done.emit(res)
        except Exception as e:                       # noqa: BLE001
            self.failed.emit(f"{type(e).__name__}: {e}")


class VerifyWorker(QThread):
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, path: str, outputs: list, info=None, parent=None, partial: bool = False):
        super().__init__(parent)
        self.path, self.outputs, self.info = path, outputs, info
        self.partial = partial

    def run(self):
        try:
            self.done.emit(_verify.verify(self.path, self.outputs, mi_src=self.info,
                                          partial=self.partial))
        except Exception as e:                       # noqa: BLE001
            self.failed.emit(f"{type(e).__name__}: {e}")
