"""把用户给的切点变成一份可执行的切割计划。

核心：所有内部边界统一吸附到「<= 切点的最近关键帧」，因此
  段1 = [0, k1)  段2 = [k1, k2)  ...
相邻段首尾严格相接，既不丢帧也不重复，段大小之和自然 ≈ 原文件大小。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from bisect import bisect_left
from pathlib import Path

from . import index as _index


@dataclass
class PlanOptions:
    mode: str = "copy"                 # copy = 纯无损吸附关键帧；precise = 边界局部重编码（未实现）
    min_gap: float = 0.5               # 吸附后过近的两点合并，避免产生碎片段
    naming: str = "{stem}_part{n}{ext}"
    out_dir: str | None = None
    force_ext: str | None = None       # 强制输出容器，例如源含杜比视界时改 .mkv
    dovi_inject: bool = True           # MP4 产物注入源的 dvvC（ffmpeg 自己不会写）


@dataclass
class Segment:
    n: int
    start: float
    end: float
    requested_start: float | None
    requested_end: float | None
    name: str
    boundary_gops: list = field(default_factory=list)   # precise 模式需要局部重编码的边界
    est_bytes: int | None = None                        # 预计字节数（有关键帧偏移时是精确值）
    est_exact: bool = False                             # True = 按文件偏移算的，非按时长摊的

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def drift_start(self) -> float:
        return 0.0 if self.requested_start is None else self.start - self.requested_start

    @property
    def drift_end(self) -> float:
        return 0.0 if self.requested_end is None else self.end - self.requested_end


# 实测：ffmpeg 写 MP4/MOV 时会把 HEVC sample entry 从 dvh1+dvvC 退成 hev1+hvcC，
# 杜比视界的配置框丢失（RPU 字节还在，但播放器不再认它是 DV）。MKV 能保住。
DV_LOSSY_CONTAINERS = {".mp4", ".mov", ".m4v"}


def choose_ext(info, src: str | Path, prefer: str | None = None,
               dovi_mkv: bool = False) -> tuple[str, str]:
    """决定输出容器。

    dovi_mkv=False（默认）：保持源容器。MP4 装不下杜比配置框这件事如实告知，不擅自改扩展名，
    因为上传平台（B站等）会重编码，且 VLC/剪映 对 MKV 的旋转标记支持差，默认给 MKV 反而添堵。
    dovi_mkv=True：源是杜比视界时输出 .mkv，保住 dvvC 配置框，用于本地留母版。
    """
    ext = (prefer or Path(src).suffix or ".mp4").lower()
    if not ext.startswith("."):
        ext = "." + ext
    v = info.video if info is not None else None
    if v is not None and v.is_dolby_vision and ext in DV_LOSSY_CONTAINERS:
        if dovi_mkv:
            return ".mkv", (f"源是 Dolby Vision profile {v.dovi.get('dv_profile')}，"
                            f"{ext} 装不下 dvvC 配置框，已按你的选择改输出 .mkv（保住杜比标识）")
        return ext, (f"ℹ 源是 Dolby Vision profile {v.dovi.get('dv_profile')}：MP4 封装会丢 dvvC 配置框"
                     "（画面数据不动，仍是 10bit HLG HDR）。上传平台会重编码，一般无所谓；"
                     "要留杜比母版就加 --container .mkv")
    # 视频侧没杜比，也看一眼音频：TrueHD / AC-4 在 mp4 里常被拒（OPPO 以后若有杜比全景声就是这条）
    for a in (info.audios if info is not None else []):
        if (a.codec_name or "").lower() in ("truehd", "ac4", "ac-4") and ext in DV_LOSSY_CONTAINERS:
            # 这条是真会写不出来，不是取舍问题，保持强制 MKV
            return ".mkv", f"音轨是 {a.codec_name}（杜比），{ext} 封装会被拒写，已自动改成 .mkv"
    return ext, ""


def _out_name(src: Path, n: int, opts: PlanOptions) -> str:
    ext = opts.force_ext or (src.suffix or ".mp4")
    if not ext.startswith("."):
        ext = "." + ext
    return opts.naming.format(stem=src.stem, n=n, ext=ext)


def _offset_at(t: float, keys: list[float], offs: list[int], filesize: int) -> int:
    if t <= 0.0005:
        return 0                       # 第一段要含文件头（ftyp/mdat 之前的那截）
    i = bisect_left(keys, t - 0.0005)
    return offs[i] if i < len(keys) else filesize


def fill_estimates(segs: list[Segment], keys: list[float], offs: list[int] | None,
                   filesize: int, duration: float) -> None:
    """给每段填预计大小。有字节偏移就走偏移差（含音频/字幕/封装开销，且各段之和=源大小），
    拿不到偏移才退回按时长摊。"""
    usable = bool(offs) and len(offs) == len(keys) and offs and offs[0] >= 0
    for s in segs:
        if usable:
            s.est_bytes = max(_offset_at(s.end, keys, offs, filesize)
                              - _offset_at(s.start, keys, offs, filesize), 0)
            s.est_exact = True
        else:
            s.est_bytes = int(filesize * (s.duration / duration)) if duration else None
            s.est_exact = False


def split_for_limit(seg: Segment, keys: list[float], offs: list[int] | None,
                    filesize: int, limit_bytes: int) -> list[float]:
    """把一个超限段按字节均分，返回建议的新切点（都是真实关键帧时刻）。"""
    if not offs or not seg.est_exact or limit_bytes <= 0 or (seg.est_bytes or 0) <= limit_bytes:
        return []
    n = -(-seg.est_bytes // limit_bytes)                 # 向上取整
    if n < 2:
        return []
    a = bisect_left(keys, seg.start - 0.0005)
    b = bisect_left(keys, seg.end - 0.0005)
    if b - a < n:
        return []                                        # 关键帧不够切这么多刀
    base = offs[a]
    span = max((offs[b] if b < len(keys) else filesize) - base, 1)
    out: list[float] = []
    for j in range(1, int(n)):
        target = base + span * j / n
        cand = [i for i in range(a + 1, b) if keys[i] > seg.start + 0.5 and keys[i] < seg.end - 0.5]
        if not cand:
            continue
        best = min(cand, key=lambda i: abs(offs[i] - target))
        if all(abs(keys[best] - x) > 0.5 for x in out):
            out.append(keys[best])
    return sorted(out)


def build_plan(src: str | Path, cuts: list[float], duration: float,
               keys: list[float], opts: PlanOptions | None = None,
               offsets: list[int] | None = None, filesize: int = 0) -> list[Segment]:
    opts = opts or PlanOptions()
    p = Path(src)
    if not cuts:
        raise ValueError("没有任何切点")
    interior = sorted({round(float(c), 3) for c in cuts
                       if opts.min_gap < float(c) < duration - opts.min_gap})
    if not interior:
        raise ValueError("切点全部落在首尾边界外，无法成段")

    reqs: list[float] = []
    if opts.mode == "copy":
        bounds: list[float] = []
        for c in interior:
            k = _index.snap_prev(keys, c)
            if not bounds or (k - bounds[-1]) >= opts.min_gap:
                bounds.append(k)
                reqs.append(c)
        # 末段太短就没意义：把最后一个边界收回，并入上一段
        while bounds and (duration - bounds[-1]) < opts.min_gap:
            bounds.pop()
            reqs.pop()
        marks = [0.0] + bounds + [duration]
    elif opts.mode == "precise":
        # 精确切：边界保留在用户给定时刻，由 cut 层对跨越边界的 GOP 做局部重编码
        marks = [0.0] + interior + [duration]
        reqs = list(interior)
    else:
        raise ValueError(f"未知模式 {opts.mode}")

    segs: list[Segment] = []
    for i in range(len(marks) - 1):
        segs.append(Segment(
            n=i + 1, start=marks[i], end=marks[i + 1],
            requested_start=reqs[i - 1] if i > 0 else 0.0,
            requested_end=reqs[i] if i < len(reqs) else duration,
            name=_out_name(p, i + 1, opts),
            boundary_gops=[]))
    if offsets is not None or filesize:
        fill_estimates(segs, keys, offsets, filesize or 0, duration)
    else:
        for s in segs:
            s.est_bytes, s.est_exact = None, False
    return segs


def estimate(seg: Segment, total_size: int, duration: float) -> int:
    """按平均码率估每段字节数，供界面显示预计体积。"""
    if duration <= 0:
        return 0
    return int(total_size * (seg.duration / duration))


def drift_report(seg: Segment) -> str:
    return (f"part{seg.n}: {seg.start:.3f} → {seg.end:.3f} "
            f"({seg.duration:.1f}s) 吸附偏移 起{seg.drift_start:+.2f}s 止{seg.drift_end:+.2f}s")
