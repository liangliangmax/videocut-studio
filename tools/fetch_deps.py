"""下载并解出打包需要的外部二进制，放进项目的 deps/ 目录。

项目已经自带完整的 deps/（ffmpeg.exe、ffprobe.exe、libmpv-2.dll 及同目录 dll），
平时打包不需要运行本脚本；它只用于换机器 / deps 丢失时重新拉取 ffmpeg+ffprobe。
libmpv-2.dll 及其依赖 dll 仍需手动放进 deps/。

用法（Windows）：
    py -3.12 tools\\fetch_deps.py            # 拉 ffmpeg + ffprobe 到 deps/（约 114 MB 压缩包）
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Gyan 的 essentials 构建是静态链接（bin 目录只有 ffmpeg.exe/ffprobe.exe/ffplay.exe，没有 dll 依赖）
FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
WANT = ("ffmpeg.exe", "ffprobe.exe")


def platform_tag(override: str | None = None) -> str:
    if override:
        return override
    # 注意：Windows 上 sys.platform 是 "win32" 不是 "nt"，要用 os.name 判断
    return {"nt": "windows", "darwin": "macos"}.get(os.name, "linux")


def download(url: str, dst: Path) -> None:
    print(f"下载 {url}\n  → {dst}")
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        _urlopen_to(url, tmp)
    except Exception as e:                            # 证书链不全（mac 的 python.org 版常见）等
        print(f"  ! 直连失败：{type(e).__name__}: {str(e)[:120]}")
        print("  · 改用 certifi 试一次")
        try:
            import ssl
            import certifi
            _urlopen_to(url, tmp, ssl.create_default_context(cafile=certifi.where()))
        except Exception as e2:
            print(f"  ! certifi 也不行：{type(e2).__name__}: {str(e2)[:120]}")
            print("  · 退回系统 curl（Windows 10+ / macOS 自带）")
            rc = subprocess.run(["curl", "-fL", "--retry", "3", "-o", str(tmp), url]).returncode
            if rc != 0 or not tmp.exists() or tmp.stat().st_size < 1 << 20:
                tmp.unlink(missing_ok=True)
                raise RuntimeError("下载失败：请手动下载 ffmpeg 后把 ffmpeg.exe/ffprobe.exe 解压到 deps/")
    tmp.replace(dst)


def _urlopen_to(url: str, tmp: Path, ctx=None) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "videocut-studio/0.1"})
    with urllib.request.urlopen(req, timeout=180, context=ctx) as r, \
            open(tmp, "wb") as f:                                      # noqa: S320, UP038
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                print(f"\r  {got / 2**20:6.0f} / {total / 2**20:.0f} MiB "
                      f"({got * 100 // total:3d}%)", end="", flush=True)
        print()


def extract_ffmpeg(zp: Path, out: Path) -> list[str]:
    got = []
    with zipfile.ZipFile(zp) as z:
        for name in z.namelist():
            base = Path(name).name
            if base in WANT or (base.endswith(".dll") and "bin/" in name.replace("\\", "/")):
                target = out / base
                with z.open(name) as src, open(target, "wb") as dst:
                    dst.write(src.read())
                got.append(base)
                print(f"  解出 {base}  {target.stat().st_size / 2**20:.1f} MiB")
    return got


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=None, help="目标目录，默认项目 deps/")
    ap.add_argument("--keep-zip", action="store_true")
    ap.add_argument("--force", action="store_true", help="已存在也重新拉")
    ap.add_argument("--mpv", default=None, help="（兼容保留）libmpv 需手动放进 deps/")
    ap.add_argument("--platform", choices=("windows", "macos", "linux"), default=None,
                    help="（兼容保留）仅用于提示当前平台")
    a = ap.parse_args()

    tag = platform_tag(a.platform)
    cur = platform_tag()
    if cur != "windows":
        print(f"! 当前平台 {cur}：拉到的是 Windows 二进制，本机跑不了。"
              "这个脚本是给 Windows 构建用的")
    out = Path(a.dest) if a.dest else (ROOT / "deps")
    out.mkdir(parents=True, exist_ok=True)

    have = [n for n in WANT if (out / n).exists()]
    if have and not a.force:
        print(f"已存在，跳过（要重来加 --force）：{('、'.join(have))}")
    else:
        zp = out / "ffmpeg-essentials.zip"
        download(FFMPEG_URL, zp)
        got = extract_ffmpeg(zp, out)
        if not got:
            print("✗ 压缩包里没找到 ffmpeg.exe / ffprobe.exe，可能上游改了目录结构")
            return 1
        if not a.keep_zip:
            zp.unlink(missing_ok=True)

    if platform_tag() == "windows":
        for n in WANT:
            p = out / n
            if p.exists():
                rc = subprocess.run([str(p), "-version"], capture_output=True).returncode
                print(f" {'✓' if rc == 0 else '✗'} {n} 自检 {'通过' if rc == 0 else '失败（缺 dll？）'}")

    mpv = next((p for p in out.glob("libmpv*.dll")), None) or next(out.glob("mpv*.dll"), None)
    if not mpv:
        print("\n· deps/ 里还没有 libmpv-2.dll：请把 mpv shared 构建里的 libmpv-2.dll"
              " 以及它同目录的 dll（lua51.dll、vulkan-1.dll、libcrypto-3-x64.dll、"
              "libssl-3-x64.dll）一起放进 " + str(out))

    print(f"\n目标目录：{out}")
    print("下一步：py -3.12 tools\\build_windows_exe.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
