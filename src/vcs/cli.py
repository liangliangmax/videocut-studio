"""命令行入口。GUI 用的是同一套引擎，逻辑不重复实现。

  vcs probe   <src>
  vcs keys    <src>
  vcs plan    <src> --cuts 12,1:03,00:12:30.5
  vcs cut     <src> --cuts ... -o <outdir> [--verify]
  vcs verify  <src> seg1.mp4 seg2.mp4 ...
  vcs selftest [--minutes 2]
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import cut as _cut
from . import index as _index
from . import plan as _plan
from . import probe as _probe
from . import verify as _verify


def parse_time(s: str) -> float:
    s = s.strip()
    if ":" in s:
        parts = [float(x) for x in s.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0.0)
        h, m, sec = parts[-3:]
        return h * 3600 + m * 60 + sec
    return float(s)


def _parse_cuts(text: str) -> list[float]:
    return sorted({parse_time(x) for x in text.split(",") if x.strip()})


def _bar(frac, n: int = 30) -> str:
    if frac is None:
        return "\r" + " " * 40 + "\r"
    k = int(frac * n)
    return f"\r[{'#' * k}{'.' * (n - k)}] {frac * 100:5.1f}%"


def cmd_probe(a):
    mi = _probe.probe(a.src)
    print(mi.summary())
    v = mi.video
    if v:
        print(f"  DOVI side data: {v.dovi}")
        print(f"  容器杜比标记: {_verify.container_markers(a.src)}")
    if a.json:
        print(_probe.dump(mi))


def cmd_keys(a):
    src = Path(a.src)
    mi = _probe.probe(src)
    keys = _index.keyframes(src, on_progress=lambda f, n: print(_bar(f) + f"  {n} 帧", end=""),
                            use_cache=not a.no_cache)
    st = _index.gop_stats(keys)
    print(f"\n关键帧 {st['count']} 个；GOP 平均 {st['avg']:.2f}s，最短 {st['min']:.2f}s，最长 {st['max']:.2f}s")
    print(f"→ 无损切点的最小间隔约 {st['avg']:.1f}s；总时长 {mi.duration:.1f}s")


def _make_plan(src, cuts_text, opts):
    p = Path(src)
    mi = _probe.probe(p)
    user_ext = opts.force_ext
    ext, why = _plan.choose_ext(mi, p, user_ext)
    if user_ext:
        opts.force_ext = user_ext
        if ext != user_ext and why:
            print(f"⚠ 你指定用 {user_ext}，代价：{why.replace('已自动改成 .mkv', '该容器装不下杜比配置')}")
    else:
        opts.force_ext = ext
        if why:
            print(why)
    print(f"扫描关键帧（首次会缓存到 {p.parent/'.vcs_cache'}）...")
    keys, offs = _index.scan(p, on_progress=lambda f, n: print(_bar(f), end=""))
    print()
    cuts = _parse_cuts(cuts_text)
    segs = _plan.build_plan(p, cuts, mi.duration, keys, opts, offsets=offs, filesize=mi.size)
    for s in segs:
        est = s.est_bytes if s.est_bytes else _plan.estimate(s, mi.size, mi.duration)
        tag = "" if s.est_exact else "（按时长估算）"
        print(_plan.drift_report(s) + f"  预计 {_hsize(est)}{tag}")
    tot = sum(s.est_bytes or 0 for s in segs)
    print(f"合计预计 {_hsize(tot)}，源文件 {_hsize(mi.size)}")
    return mi, keys, segs


def cmd_plan(a):
    opts = _plan.PlanOptions(mode=a.mode, min_gap=a.min_gap, out_dir=a.out,
                             force_ext=getattr(a, "container", None))
    _make_plan(a.src, a.cuts, opts)


def _hsize(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.2f} TiB"


def cmd_cut(a):
    opts = _plan.PlanOptions(mode=a.mode, min_gap=a.min_gap, out_dir=a.out, naming=a.naming,
                             force_ext=getattr(a, "container", None),
                             dovi_inject=not getattr(a, "no_dovi_inject", False))
    mi, keys, segs = _make_plan(a.src, a.cuts, opts)
    only = getattr(a, "only", None)
    if only:
        want = {int(x) for x in str(only).replace(" ", "").split(",") if x}
        segs = [s for s in segs if s.n in want]
        if not segs:
            print(f"✗ --only 里的段号都不存在（要 {sorted(want)}）")
            return 2
        print("只切：" + "、".join(f"part{s.n}（{_hsize(s.est_bytes or 0)}）" for s in segs)
              + "  ← 分批出片：传完删掉再切下一批")
    outdir = Path(a.out or Path(a.src).parent)
    outdir.mkdir(parents=True, exist_ok=True)
    print(f"\n输出目录: {outdir}  共 {len(segs)} 段")
    free = shutil.disk_usage(outdir).free
    need = int(sum(s.est_bytes or 0 for s in segs) or mi.size)
    need = int(need * 1.03) + (64 << 20)
    if free < need and not getattr(a, "force", False):
        print(f"✗ 中止：目标盘 {outdir} 只剩 {_hsize(free)}，这次需要约 {_hsize(need)}。")
        print("  无损切是整份复制，写到一半空间耗尽会留下一堆残缺文件。")
        print("  把输出指到外接盘（-o /Volumes/你的盘/...），或先腾空间；确要强行尝试加 --force")
        return 2
    results = _cut.cut_all(a.src, segs, outdir, opts, overwrite=a.overwrite, faststart=a.faststart,
                           on_progress=lambda seg, f: print(f"  part{seg.n} " + _bar(f), end=""))
    print()
    for r in results:
        print(f"[{r.status:7}] part{r.n} {r.name}  {_hsize(r.size)}  {r.elapsed:.1f}s {r.note}")
    if a.verify:
        rep = _verify.verify(a.src, [r.path for r in results if r.status in ("ok", "skipped")],
                             mi_src=mi, partial=bool(only))
        print("\n" + _verify.render(rep))
        return 0 if rep["ok"] else 1
    return 0


def cmd_verify(a):
    rep = _verify.verify(a.src, a.segments)
    print(_verify.render(rep))
    return 0 if rep["ok"] else 1


def cmd_doctor(a):
    """环境自检：一条命令告诉你缺什么、怎么装（Windows / macOS 通用）。"""
    import os
    import subprocess
    from . import ffproc

    bad = []

    def line(good, name, detail="", hint=""):
        if not good:
            bad.append(name)
        print(f" {'✓' if good else '✗'} {name}" + (f"  {detail}" if detail else "")
              + (f"\n     ↳ {hint}" if (hint and not good) else ""))

    win = os.name == "nt"
    print(f"平台 {sys.platform} · Python {sys.version.split()[0]}")

    for tool in ("ffmpeg", "ffprobe"):
        try:
            path = ffproc.locate(tool)
            out = subprocess.run([path, "-version"], capture_output=True, text=True,
                                 creationflags=ffproc.CNO).stdout
            line(True, tool, f"{path}\n     {out.splitlines()[0] if out else '?'}")
        except Exception:
            line(False, tool, "未找到",
                 ("winget install Gyan.FFmpeg（或下 BtbN 构建把 bin 加进 PATH）；"
                  "也可设环境变量 VCS_FFMPEG / VCS_FFPROBE" if win else "brew install ffmpeg"))

    try:
        import PySide6
        line(True, "PySide6（界面）", getattr(PySide6, "__version__", "?"))
    except Exception as e:
        cmd = ".venv\\Scripts\\pip install -e ." if win else ".venv/bin/pip install -e ."
        line(False, "PySide6（界面）", type(e).__name__, f"在项目目录执行 {cmd}")

    try:
        from .preview import find_libmpv
        lib = find_libmpv()
        line(bool(lib), "libmpv（仅预览需要）", lib or "未找到",
             ("下载 mpv 的 shared 构建（BtbN 的 libmpv-2.dll），放到 exe 同目录或 PATH；"
              "缺它不影响切割，只是没画面预览" if win else "brew install mpv"))
    except Exception as e:
        line(False, "libmpv（仅预览需要）", f"{type(e).__name__}: {e}")

    mp4box = shutil.which("MP4Box")
    print(f" {'·' if not mp4box else '✓'} MP4Box（可选，等间隔切分备用）  {mp4box or '未安装'}"
          + ("" if mp4box else f"\n     ↳ {'choco install gpac 或 winget install GPAC.GPAC' if win else 'brew install gpac'}"))

    out_dir = Path(a.out or ".").resolve()
    free = shutil.disk_usage(out_dir).free
    line(free >= (20 << 30), f"输出盘可用（{out_dir}）", f"{free / 2**30:.1f} GiB",
         "无损切是整份复制：单段多大就得留多大 + 余量，建议 ≥20 GiB；"
         "另外别把输出放 FAT32 盘（单文件 4GB 上限），NTFS / exFAT 可以")

    if getattr(a, "file", None):
        try:
            mi = _probe.probe(a.file)
            v = mi.video
            need = -(-int(mi.size) // int(16e9))
            print(f"\n{Path(a.file).name}: {mi.duration/60:.1f} 分钟 · {_hsize(mi.size)} "
                  f"· 按 16 GB 上限至少 {need} 段")
            if v:
                print(f"  视频 {v.codec_name}/{v.profile} {v.width}x{v.height} {v.bit_depth}bit "
                      f"{v.color_transfer}{' · Dolby Vision' if v.is_dolby_vision else ' · 无杜比'}")
            print(f"  音频 {[(x.codec_name, x.channels, x.sample_rate) for x in mi.audios]}")
            keys, offs = _index.scan(a.file)
            st = _index.gop_stats(keys)
            print(f"  关键帧 {len(keys)} 个，GOP {st['avg']:.2f}s → 切点精度约 {st['avg']:.1f}s")
            lim = int(16e9)
            whole = _plan.Segment(n=1, start=0.0, end=mi.duration, requested_start=None,
                                  requested_end=None, name="", est_bytes=mi.size, est_exact=True)
            pts = sorted(set(round(x, 3) for x in _plan.split_for_limit(whole, keys, offs, mi.size, lim)))
            print(f"  自动切点：" + (f"--cuts {','.join(str(p) for p in pts)}" if pts
                                    else f"整片 {_hsize(mi.size)} ≤ 16 GB，无需分段"))
        except Exception as e:
            print(f"\n ! 读不了这个文件：{type(e).__name__}: {e}")

    print("\n结论：" + ("环境齐备，可以切割" if not bad else "缺：" + "、".join(bad)))
    return 0 if not bad else 1


def cmd_selftest(a):
    """生成一个固定 GOP 的 HEVC 样例 → 切 → 验，跑通全链路（不含真实杜比视界）。"""
    import subprocess
    from . import ffproc
    d = Path(a.dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    src = d / "sample.mp4"
    secs = int(a.minutes * 60)
    print(f"生成 {secs}s 样例（4K 太重，用 1080p/HEVC/main10 + GOP≈2s 模拟关键帧结构）...")
    subprocess.run([ffproc.locate("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=30:duration={secs}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}",
                    "-c:v", "libx265", "-pix_fmt", "p010le", "-x265-params",
                    "keyint=60:min-keyint=60:scenecut=0:pools=4", "-c:a", "aac", "-b:a", "256k",
                    str(src)], check=True, creationflags=ffproc.CNO)
    cuts = ",".join(f"{i * (secs / 4):.2f}" for i in range(1, 4))
    print(f"切点: {cuts}")
    ns = argparse.Namespace(src=str(src), cuts=cuts, mode="copy", min_gap=0.5,
                            out=str(d / "out"), overwrite=True, faststart=False,
                            naming="{stem}_part{n}{ext}", verify=True)
    return cmd_cut(ns)


def cmd_gui(a):
    from .ui.app import run as gui_run
    argv = []
    if a.file:
        argv += ["--file", a.file]
    if a.cuts:
        argv += ["--cuts", a.cuts]
    return gui_run(argv)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vcs", description="无损视频切割引擎")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe"); p.add_argument("src"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_probe)
    p = sub.add_parser("keys"); p.add_argument("src"); p.add_argument("--no-cache", action="store_true"); p.set_defaults(fn=cmd_keys)
    for name, fn in (("plan", cmd_plan), ("cut", cmd_cut)):
        p = sub.add_parser(name); p.add_argument("src"); p.add_argument("--cuts", required=True)
        p.add_argument("--mode", choices=["copy", "precise"], default="copy")
        p.add_argument("--min-gap", type=float, default=0.5)
        p.add_argument("-o", "--out", default=None)
        if name == "cut":
            p.add_argument("--naming", default="{stem}_part{n}{ext}")
            p.add_argument("--container", default=None,
                           help="强制输出容器（.mp4/.mkv）；默认源含杜比时自动转 .mkv")
            p.add_argument("--no-dovi-inject", action="store_true",
                           help="不把源的 dvvC 注入 MP4 产物（默认注入，产物才仍是杜比视界）")
            p.add_argument("--overwrite", action="store_true")
            p.add_argument("--force", action="store_true",
                           help="空间不足也强行开切（可能留下残缺文件）")
            p.add_argument("--only", default=None,
                           help="只切指定段号（如 1 或 1,3），磁盘放不下整片时分批出片")
            p.add_argument("--faststart", action="store_true")
            p.add_argument("--verify", action="store_true")
        p.set_defaults(fn=fn)
    p = sub.add_parser("verify"); p.add_argument("src"); p.add_argument("segments", nargs="+"); p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("selftest"); p.add_argument("--dir", default="./_selftest"); p.add_argument("--minutes", type=float, default=0.5); p.set_defaults(fn=cmd_selftest)
    p = sub.add_parser("doctor", help="环境自检：缺什么、怎么装")
    p.add_argument("file", nargs="?", default=None, help="顺带体检一个视频文件（会建关键帧索引）")
    p.add_argument("-o", "--out", default=None, help="检查这个输出目录的剩余空间")
    p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("gui", help="打开图形界面")
    p.add_argument("--file", default=None); p.add_argument("--cuts", default="")
    p.set_defaults(fn=cmd_gui)

    a = ap.parse_args(argv)
    r = a.fn(a)
    return r or 0


if __name__ == "__main__":
    sys.exit(main())
