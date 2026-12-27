"""关键帧索引。

无损 copy 只能切在关键帧上，所以切点必须先吸附。80G 文件的关键帧表要扫一遍全文件
（ffprobe 解包只读头部，不解码），因此建缓存，避免每次开文件重扫。
"""
from __future__ import annotations

import hashlib
import json
import time
from bisect import bisect_right, bisect_left
from pathlib import Path

from . import ffproc


def _cache_key(path: Path) -> str:
    st = path.stat()
    h = hashlib.sha1()
    h.update(str(path.resolve()).encode())
    h.update(str(st.st_size).encode())
    h.update(str(int(st.st_mtime)).encode())
    return h.hexdigest()[:24]


def cache_dir(path: Path) -> Path:
    d = path.parent / ".vcs_cache"
    d.mkdir(exist_ok=True)
    return d


def scan(src: str | Path, on_progress=None, use_cache: bool = True,
         stream: str = "v:0") -> tuple[list[float], list[int]]:
    """返回 (关键帧时间列表, 对应包在文件中的字节偏移列表)。

    偏移用来精确预估每段大小：段字节 ≈ 下一个关键帧偏移 - 本段起点偏移，
    天然把音频、字幕、封装开销全算进去，且各段之和等于源文件大小。
    """
    p = Path(src)
    if not p.exists():
        raise FileNotFoundError(p)
    cfile = cache_dir(p) / f"keys2-{_cache_key(p)}.json"
    if use_cache and cfile.exists():
        try:
            data = json.loads(cfile.read_text())
            if data.get("size") == p.stat().st_size and len(data.get("offs", [])) == len(data["keys"]):
                if on_progress:
                    on_progress(1.0, len(data["keys"]))
                return data["keys"], data["offs"]
        except Exception:
            pass  # 缓存坏了/旧版无偏移，就重建

    mi = ffproc.ffprobe_json("-show_format", str(p))
    duration = float(mi.get("format", {}).get("duration") or 0)

    cmd = ffproc.ffprobe_args("-select_streams", stream, "-analyzeduration", "200M",
                              "-probesize", "200M",
                              "-show_entries", "packet=pts_time,pos,flags",
                              "-of", "csv=p=0", str(p))
    proc = __import__("subprocess").Popen(cmd, stdout=__import__("subprocess").PIPE,
                                          stderr=__import__("subprocess").PIPE, text=True, bufsize=1 << 20,
                                          creationflags=ffproc.CNO)
    keys: list[float] = []
    offs: list[int] = []
    last_report = 0.0
    assert proc.stdout is not None
    for line in proc.stdout:
        if ",K" not in line:          # 行形如 0.000000,69356,K__
            continue
        parts = line.strip().split(",")
        if len(parts) < 3:
            continue
        try:
            t = float(parts[0])
            pos = int(parts[1])
        except ValueError:
            continue
        if t < 0:
            continue
        keys.append(t)
        offs.append(pos)
        if on_progress and duration and (t - last_report) > 5:
            last_report = t
            on_progress(min(t / duration, 0.999), len(keys))
    proc.wait()
    if proc.returncode != 0:
        err = proc.stderr.read() if proc.stderr else ""
        raise ffproc.FFmpegError(f"关键帧索引失败: {err.strip()[-300:]}")
    pair = sorted(zip(keys, offs), key=lambda x: x[0])
    keys = [k for k, _ in pair]
    offs = [o for _, o in pair]
    if any(o < 0 for o in offs):          # 管道/特殊输入拿不到偏移
        offs = [-1] * len(offs)

    if keys:
        cfile.write_text(json.dumps({"keys": keys, "offs": offs, "count": len(keys),
                                     "duration": duration, "size": p.stat().st_size,
                                     "built_at": time.strftime("%F %T")}))
    if on_progress:
        on_progress(1.0, len(keys))
    return keys, offs


def keyframes(src: str | Path, on_progress=None, use_cache: bool = True,
              stream: str = "v:0") -> list[float]:
    """返回视频流所有关键帧的时间（秒，升序）。"""
    return scan(src, on_progress, use_cache, stream)[0]


def snap_prev(keys: list[float], t: float) -> float:
    """<= t 的最近关键帧（copy 切割的真实起点）。"""
    i = bisect_right(keys, t)
    return keys[i - 1] if i else (keys[0] if keys else 0.0)


def snap_next(keys: list[float], t: float) -> float:
    """>= t 的最近关键帧（用于让上一段提前收尾，保证不重叠）。"""
    i = bisect_left(keys, t)
    return keys[i] if i < len(keys) else keys[-1]


def gop_stats(keys: list[float]) -> dict:
    if len(keys) < 2:
        return {"count": len(keys), "avg": None, "max": None, "min": None}
    gaps = [b - a for a, b in zip(keys, keys[1:])]
    return {"count": len(keys), "avg": sum(gaps) / len(gaps), "max": max(gaps), "min": min(gaps)}
