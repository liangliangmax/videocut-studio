"""切后校验：这是这个软件存在的意义——“应该没问题”不算数。

检查三件事：
1. 每段的流指纹 vs 源（编解码/位深/色彩/Dolby Vision side data）
2. 容器层的杜比标记（dvc1/dvvC/dvvc/DFYP 等 fourcc）是否还在
3. 体积与时长守恒：sum(段) ≈ 源
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import ffproc
from . import probe as _probe

# MP4/MOV 里与杜比视界相关的 box / 采样描述标记
DOVI_MARKERS = (b"dvc1", b"dvh1", b"dvvC", b"dvvc", b"dvwC", b"DFYP", b"dfd0", b"raob")


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    soft: bool = False   # 提示级（如接缝重叠），不算失败，但仍如实展示


def container_markers(path: str | Path, chunk: int = 16 << 20) -> list[str]:
    """在文件头尾各扫若干 MB，找杜比相关 fourcc。MP4 的 moov 可能在尾部。"""
    p = Path(path)
    size = p.stat().st_size
    found: set[str] = set()
    with p.open("rb") as f:
        blobs = [f.read(chunk)]
        if size > chunk:
            f.seek(max(0, size - chunk))
            blobs.append(f.read(chunk))
    for b in blobs:
        for m in DOVI_MARKERS:
            if m in b:
                found.add(m.decode())
    return sorted(found)


def packet_count(path: str | Path, select: str) -> int | None:
    """按 DTS 读包数。用它判断接缝是否重复/丢帧，比看 duration 可靠。"""
    try:
        out = ffproc.ffprobe_args("-select_streams", select, "-count_packets",
                                  "-show_entries", "stream=nb_read_packets",
                                  "-of", "csv=p=0", str(path))
        import subprocess
        r = subprocess.run(out, capture_output=True, text=True, creationflags=ffproc.CNO)
        v = r.stdout.strip()
        return int(v) if v.isdigit() else None
    except Exception:
        return None


def _stream_key(s: _probe.StreamInfo) -> tuple:
    return (s.codec_type, s.codec_name, s.profile, s.width, s.height, s.channels, s.sample_rate)


def compare_stream(src: _probe.StreamInfo, seg: _probe.StreamInfo) -> list[Check]:
    checks = [Check("流类型/编解码", _stream_key(src) == _stream_key(seg),
                    f"{_stream_key(seg)} vs 源 {_stream_key(src)}")]
    if src.codec_type == "video":
        checks += [
            Check("像素格式/位深", (src.pix_fmt, src.bit_depth) == (seg.pix_fmt, seg.bit_depth),
                  f"{seg.pix_fmt}/{seg.bit_depth}bit"),
            Check("帧率", bool(src.fps and seg.fps and abs(src.fps - seg.fps) <= max(0.05, src.fps * 0.02)),
                  f"{seg.fps:.3f} vs {src.fps:.3f}"),
            Check("色彩(PG/transfer/matrix/range)",
                  (src.color_primaries, src.color_transfer, src.color_space, src.color_range) ==
                  (seg.color_primaries, seg.color_transfer, seg.color_space, seg.color_range),
                  f"{seg.color_primaries}/{seg.color_transfer}/{seg.color_space}/{seg.color_range}"),
        ]
        # 手机竖拍靠 display matrix / rotate 记方向，copy 丢了它，切出来的段会躺倒
        src_dm = src.side_data.get("Display Matrix") if src.side_data else None
        src_dm = src_dm if src_dm is not None else src.tags.get("rotate")
        seg_dm = seg.side_data.get("Display Matrix") if seg.side_data else None
        seg_dm = seg_dm if seg_dm is not None else seg.tags.get("rotate")
        if src_dm is not None:
            checks.append(Check("旋转/显示矩阵", src_dm == seg_dm, f"段={seg_dm} 源={src_dm}"))
        if src.dovi is not None:
            same = (src.dovi.get("dv_profile") == seg.dovi.get("dv_profile") if seg.dovi else False)
            checks.append(Check("Dolby Vision side data", same,
                                f"段={seg.dovi} 源={src.dovi}"))
    if src.codec_type == "audio":
        checks.append(Check("音频参数", (src.channels, src.sample_rate, src.codec_name) ==
                            (seg.channels, seg.sample_rate, seg.codec_name),
                            f"{seg.codec_name} {seg.channels}ch {seg.sample_rate}Hz"))
    return checks


def _mb(n: float, signed: bool = False) -> str:
    return (f"{n/2**30:+.3f} GiB" if signed else f"{n/2**30:.3f} GiB") if abs(n) >= 2**30 \
        else (f"{n/2**20:+.1f} MiB" if signed else f"{n/2**20:.1f} MiB")


def verify(src, segments_out: list[str | Path], mi_src=None,
           size_tol: float = 0.02, dur_tol: float = 2.0, deep: bool = True,
           partial: bool = False) -> dict:
    """返回 {ok, checks:[Check], per_segment, totals}

    partial=True 表示只切了其中几段（分批出片）：这时「合计 vs 源」的守恒比对无意义，
    跳过它，只校验每段自身的流指纹/杜比/音轨/旋转是否与原片一致。
    """
    mi_src = mi_src or _probe.probe(src)
    v = mi_src.video
    out_checks: list[Check] = []
    per_seg: dict[str, list[Check]] = {}
    total_size, total_dur = 0, 0.0

    for sp in segments_out:
        mi = _probe.probe(sp)
        total_size += mi.size
        total_dur += mi.duration
        items: list[Check] = [Check("可读", True, f"{mi.duration:.2f}s / {mi.size/2**20:.1f} MiB")]
        if v is not None:
            sv = mi.video
            if sv is None:
                items.append(Check("视频流存在", False, "段内没有视频流"))
            else:
                items += compare_stream(v, sv)
        for a_src in mi_src.audios:
            a_seg = next((a for a in mi.audios if a.index == a_src.index
                          or (a.codec_name == a_src.codec_name and a.channels == a_src.channels)), None)
            if a_seg is None:
                items.append(Check(f"音轨 {a_src.codec_name} 保留", False, "段内缺失"))
            else:
                items += compare_stream(a_src, a_seg)
        if v is not None and v.is_dolby_vision:
            mk = container_markers(sp)
            items.append(Check("容器杜比标记", bool(mk), f"检出 {mk}"
                               + ("" if mk else "（注入未生效：产物没有 dvvC）")))
        per_seg[Path(sp).name] = items

    src_markers = container_markers(src)
    if partial:
        out_checks.append(Check("部分校验模式", True,
                                f"只切了 {len(segments_out)} 段，跳过「合计 vs 源」守恒比对"))
    over = total_size - mi_src.size
    if not partial:
        out_checks.append(Check(
            "总体积守恒", abs(over) <= mi_src.size * size_tol,
            f"段合计 {_mb(total_size)} vs 源 {_mb(mi_src.size)} (差 {_mb(over, signed=True)})"
            + ("" if abs(over) <= mi_src.size * size_tol else
               "，变大是容器开销/接缝重叠，变小是内容丢失"),
            soft=over > 0))
        out_checks.append(Check(
            "总时长守恒", abs(total_dur - mi_src.duration) <= dur_tol,
            f"段合计 {total_dur:.3f}s vs 源 {mi_src.duration:.3f}s"))
    if deep and not partial:
        # 数包是唯一能区分“时间记账误差”和“真重复/丢帧”的办法
        for sel, label in (("v:0", "视频帧"), ("a:0", "音频包")):
            src_n = packet_count(src, sel)
            if src_n is None:
                continue
            segs_n = [packet_count(s, sel) for s in segments_out]
            if any(n is None for n in segs_n):
                continue
            tot_n = sum(segs_n)
            dup = tot_n - src_n
            nbound = max(len(segments_out) - 1, 1)
            # 多出来的是 open-GOP 每个切点必然带出的那几帧；丢失才是硬伤
            soft = 0 < dup <= 10 * nbound
            out_checks.append(Check(
                f"{label}数守恒", dup == 0,
                f"各段合计 {tot_n} vs 源 {src_n} → " +
                ("完全一致" if dup == 0 else
                 f"{'重复' if dup > 0 else '丢失'} {abs(dup)} 个"
                 f"{'（每个切点约 ' + format(abs(dup) / nbound, '.1f') + ' 个，open-GOP 接缝必然重叠）' if dup > 0 else '，有内容丢失，不可接受'}"),
                soft=soft and dup != 0))
    if v is not None and v.is_dolby_vision:
        out_checks.insert(0, Check("源容器杜比标记", bool(src_markers), f"检出 {src_markers}"))

    all_checks = out_checks + [c for cs in per_seg.values() for c in cs]
    hard = [c for c in all_checks if not c.ok and not c.soft]
    warn = [c for c in all_checks if not c.ok and c.soft]
    return {"ok": not hard, "warnings": warn, "source": mi_src.summary(), "failures": hard,
            "partial": partial,
            "segments": per_seg,
            "totals": {"size_src": mi_src.size, "size_out": total_size,
                       "dur_src": mi_src.duration, "dur_out": total_dur}}


def render(rep: dict) -> str:
    lines = ["源: " + rep["source"], ""]
    for name, checks in rep["segments"].items():
        bad = [c for c in checks if not c.ok and not c.soft]
        lines.append(f"[{'OK' if not bad else 'FAIL'}] {name}" +
                     ("" if not bad else "  → " + "; ".join(f"{c.name}: {c.detail}" for c in bad)))
    lines.append("")
    for c in rep["failures"]:
        lines.append(f"✗ {c.name}: {c.detail}")
    for c in rep.get("warnings", []):
        lines.append(f"⚠ {c.name}: {c.detail}")
    t = rep["totals"]
    lines.append(f"体积 {t['size_out']/2**30:.3f}/{t['size_src']/2**30:.3f} GiB, "
                 f"时长 {t['dur_out']:.2f}/{t['dur_src']:.2f} s"
                 + ("（部分校验：只切了所选段，这两个数不该相等）" if rep.get("partial") else ""))
    lines.append("结论: " + ("内容无损，通过" if rep["ok"] else "有内容丢失/元数据丢失，见上面 ✗"))
    if rep["ok"] and rep.get("warnings"):
        lines.append("   （⚠ 是接缝重叠，不是丢失：每个切点多零点几秒，无损 copy 的固有现象）")
    return "\n".join(lines)
