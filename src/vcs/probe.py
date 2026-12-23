"""媒体探测：流信息 + Dolby Vision / HDR 指纹。

指纹（fingerprint）是给 verify 用的：切割前后必须逐项一致，任何不一致都视为丢失。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

from . import ffproc


def _side_data(stream: dict) -> dict:
    """把 side_data_list 摊平成 {类型: 内容}。DOVI configuration record 就在这里。"""
    out = {}
    for sd in stream.get("side_data_list") or []:
        stype = sd.get("side_data_type")
        if stype:
            out[stype] = {k: v for k, v in sd.items() if k != "side_data_type"}
    return out


@dataclass
class StreamInfo:
    index: int
    codec_type: str
    codec_name: str
    profile: str | None = None
    pix_fmt: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    bit_rate: int | None = None
    channels: int | None = None
    sample_rate: int | None = None
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    color_range: str | None = None
    bit_depth: int | None = None
    tags: dict = field(default_factory=dict)
    side_data: dict = field(default_factory=dict)

    @property
    def dovi(self) -> dict | None:
        for k, v in self.side_data.items():
            if "DOVI" in k.upper():
                return v
        return None

    @property
    def is_dolby_vision(self) -> bool:
        d = self.dovi
        return bool(d and d.get("dv_profile"))

    @property
    def hdr_kind(self) -> str:
        if self.is_dolby_vision:
            return f"Dolby Vision (profile {self.dovi.get('dv_profile')})"
        if self.color_transfer in ("smpte2084", "arib-std-b67"):
            return "HDR10" if self.color_transfer == "smpte2084" else "HLG"
        return "SDR"


@dataclass
class MediaInfo:
    path: str
    duration: float
    size: int
    format_name: str
    bit_rate: int | None
    streams: list[StreamInfo]
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def video(self) -> StreamInfo | None:
        return next((s for s in self.streams if s.codec_type == "video"), None)

    @property
    def audios(self) -> list[StreamInfo]:
        return [s for s in self.streams if s.codec_type == "audio"]

    def summary(self) -> str:
        v = self.video
        lines = [f"{Path(self.path).name}: {self.duration/60:.1f} 分钟, {self.size/2**30:.2f} GiB, {self.format_name}"]
        if v:
            lines.append(f"  视频: {v.codec_name}/{v.profile} {v.width}x{v.height} "
                         f"{v.fps:.2f}fps {v.bit_depth or '?'}bit {v.color_transfer} "
                         f"→ {v.hdr_kind}, {(v.bit_rate or 0) // 1000}kbps")
        for a in self.audios:
            lines.append(f"  音频: {a.codec_name}/{a.profile} {a.channels}ch "
                         f"{a.sample_rate}Hz {a.bit_rate or '?'}bps")
        for s in self.streams:
            if s.codec_type not in ("video", "audio"):
                lines.append(f"  其他: {s.codec_type} {s.codec_name}")
        return "\n".join(lines)


def _parse_fps(st: dict) -> float | None:
    for key in ("avg_frame_rate", "r_frame_rate"):
        fr = st.get(key)
        if fr and fr != "0/0":
            try:
                n, d = fr.split("/")
                return float(n) / float(d)
            except Exception:
                pass
    return None


def _bit_depth(st: dict) -> int | None:
    d = st.get("bits_per_raw_sample")
    if d and str(d).isdigit():
        return int(d)
    pf = st.get("pix_fmt") or ""
    if "10le" in pf or "12le" in pf:
        return int(pf.split("le")[0][-2:])
    return 8 if pf else None


def probe(path: str | Path) -> MediaInfo:
    data = ffproc.ffprobe_json("-show_format", "-show_streams", "-show_data", str(path))
    fmt = data.get("format", {})
    streams = []
    for st in data.get("streams", []):
        streams.append(StreamInfo(
            index=st.get("index"), codec_type=st.get("codec_type"), codec_name=st.get("codec_name"),
            profile=st.get("profile"), pix_fmt=st.get("pix_fmt"), width=st.get("width"),
            height=st.get("height"), fps=_parse_fps(st),
            bit_rate=int(st["bit_rate"]) if st.get("bit_rate") else None,
            channels=st.get("channels"), sample_rate=int(st["sample_rate"]) if st.get("sample_rate") else None,
            color_space=st.get("color_space"), color_transfer=st.get("color_transfer"),
            color_primaries=st.get("color_primaries"), color_range=st.get("color_range"),
            bit_depth=_bit_depth(st), tags=st.get("tags", {}), side_data=_side_data(st),
        ))
    return MediaInfo(
        path=str(path), duration=float(fmt.get("duration") or 0), size=int(fmt.get("size") or Path(path).stat().st_size),
        format_name=fmt.get("format_name", ""), bit_rate=int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
        streams=streams, raw=data)


def fingerprint(mi: MediaInfo) -> dict:
    """与容器/时长无关的“内容指纹”，用于切前切后比对。"""
    streams = []
    for s in mi.streams:
        streams.append({
            "codec_type": s.codec_type, "codec_name": s.codec_name, "profile": s.profile,
            "pix_fmt": s.pix_fmt, "width": s.width, "height": s.height, "fps": s.fps,
            "bit_depth": s.bit_depth, "channels": s.channels, "sample_rate": s.sample_rate,
            "color_space": s.color_space, "color_transfer": s.color_transfer,
            "color_primaries": s.color_primaries, "color_range": s.color_range,
            "dovi": s.dovi,
        })
    return {"streams": streams}


def dump(mi: MediaInfo) -> str:
    d = asdict(mi)
    d.pop("raw", None)
    return json.dumps(d, ensure_ascii=False, indent=2)
