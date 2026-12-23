"""执行切割：stream copy 为主，边界重编码在 precise 模式下分块处理。"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import ffproc
from . import mp4box as _mp4box
from .plan import Segment, PlanOptions


@dataclass
class CutResult:
    n: int
    name: str
    path: str
    size: int
    elapsed: float
    status: str          # ok | skipped | failed
    note: str = ""


def copy_argv(src: str | Path, seg: Segment, out: str | Path, opts: PlanOptions,
              faststart: bool = False, media_only: bool = False) -> list[str]:
    dur = max(seg.end - seg.start, 0.001)
    a = [ffproc.locate("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
         "-y", "-progress", "pipe:1", "-nostats",
         "-ss", f"{seg.start:.6f}", "-i", str(src)]
    a += ["-t", f"{dur:.6f}"]
    a += (["-map", "0:v", "-map", "0:a", "-map", "0:s?"] if media_only else ["-map", "0"])
    a += ["-c", "copy", "-map_metadata", "0", "-map_chapters", "0",
          "-avoid_negative_ts", "make_zero"]
    if faststart and Path(out).suffix.lower() in (".mp4", ".mov", ".m4v"):
        a += ["-movflags", "+faststart"]      # 注意：会重排文件，80G 级别很慢，默认关
    a.append(str(out))
    return a


def cut_one(src, seg: Segment, out, opts: PlanOptions, on_progress=None,
            faststart=False, overwrite=False) -> CutResult:
    """on_progress(frac) —— frac 是该段内的 0..1 进度。"""
    if opts.mode == "precise":
        raise NotImplementedError(
            "precise 模式未实现。原因不是偷懒：边界那一小段必须重编码，而 ffmpeg 没有"
            "杜比视界编码器，重编码会让**每段开头失去 Dolby Vision RPU**（退化成 HDR10 或 SDR），"
            "音频也要跟着重编码，与「码率一致 + 保留杜比」互相矛盾。"
            "等看到真实素材的 GOP 结构后再决定要不要做（若手机是 closed GOP、关键帧间隔≈1s，"
            "copy 的吸附误差本来就小于 1s，precise 收益为零）。")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.stat().st_size > 0 and not overwrite:
        return CutResult(seg.n, seg.name, str(out), out.stat().st_size, 0.0, "skipped", "已存在，跳过")

    def cb(state: dict):
        if on_progress is None:
            return
        t = state.get("out_time_sec")
        if t is not None:
            on_progress(min(t / max(seg.duration, 0.001), 1.0))

    t0 = time.time()
    note = ""
    alt: Path | None = None
    try:
        ffproc.run_with_progress(copy_argv(src, seg, out, opts, faststart), cb)
    except ffproc.FFmpegError as e:
        msg = str(e)
        looks_like_stream_issue = ("data" in msg or "Stream map" in msg
                                   or "Unknown codec" in msg or "not supported" in msg.lower())
        if looks_like_stream_issue and out.suffix.lower() in (".mp4", ".mov", ".m4v"):
            # 容器不支持某条流（典型：mp4 写 ac-4 / truehd 被拒）→ 换 mkv 重试，
            # 杜比音频在 mkv 里是原生支持的
            alt = out.with_suffix(".mkv")
            note = f"{out.suffix} 封装被拒，已改 .mkv 重试：{msg[:140]}"
            ffproc.run_with_progress(copy_argv(src, seg, alt, opts, faststart), cb)
        elif looks_like_stream_issue:
            note = f"全流复制失败，退回仅音视频流：{msg[:120]}"
            ffproc.run_with_progress(copy_argv(src, seg, out, opts, faststart, media_only=True), cb)
        else:
            raise

    final = out if out.exists() else alt
    if (final and final.exists() and getattr(opts, "dovi_inject", True)
            and final.suffix.lower() in (".mp4", ".mov", ".m4v")):
        # ffmpeg copy 不会写 dvvC，杜比标识会丢；这里把源文件的框原样搬回来（自检不过会自动还原）
        inj = _mp4box.inject(src, final)
        if inj.get("changed") or not inj.get("ok"):
            note = (note + "；" if note else "") + inj["reason"]
    size = final.stat().st_size if final and final.exists() else 0
    return CutResult(seg.n, seg.name, str(final) if final else str(out), size,
                     time.time() - t0, "ok", note)


def cut_all(src, segments: list[Segment], out_dir: str | Path, opts: PlanOptions,
            on_progress=None, on_segment=None, faststart=False, overwrite=False) -> list[CutResult]:
    """顺序执行。同盘并行只会让磁头/SSD 来回跳，反而更慢，所以默认串行。"""
    out_dir = Path(out_dir)
    results: list[CutResult] = []
    for seg in segments:
        try:
            r = cut_one(src, seg, out_dir / seg.name, opts,
                        on_progress=(lambda f, _s=seg: on_progress(_s, f) if on_progress else None),
                        faststart=faststart, overwrite=overwrite)
        except (ffproc.FFmpegError, OSError) as e:
            r = CutResult(seg.n, seg.name, str(out_dir / seg.name), 0, 0.0, "failed", str(e)[:200])
        results.append(r)
        if on_segment:
            on_segment(r)
        if r.status == "failed":
            break
    return results
