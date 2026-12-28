"""ffmpeg / ffprobe 进程封装：定位、执行、进度解析。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_CANDIDATES = {
    "ffmpeg": ["ffmpeg", "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg",
               "C:\\ffmpeg\\bin\\ffmpeg.exe", "C:\\ProgramData\\chocolatey\\bin\\ffmpeg.exe"],
    "ffprobe": ["ffprobe", "/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe",
                "C:\\ffmpeg\\bin\\ffprobe.exe", "C:\\ProgramData\\chocolatey\\bin\\ffprobe.exe"],
}


class FFmpegError(RuntimeError):
    pass


# Windows 下 subprocess 调 ffmpeg/ffprobe 一律无控制台窗口（CREATE_NO_WINDOW），否则黑框框弹不停
CNO = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def bundle_dirs() -> list[Path]:
    """打包运行（PyInstaller）时，程序自己所在的目录 —— 让 exe 能自带 ffmpeg/libmpv，
    不依赖目标机器装没装。源码运行时返回空。"""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
        base = getattr(sys, "_MEIPASS", None)
        if base:
            dirs.append(Path(base))
    return dirs


def _project_root() -> Path | None:
    """源码运行时定位项目根（src/vcs/ffproc.py → 上两级），打包运行返回 None。"""
    try:
        r = Path(__file__).resolve().parents[2]
        return r if (r / "pyproject.toml").exists() else None
    except OSError:
        return None


def deps_dir() -> Path | None:
    """项目自带的打包依赖目录：项目根下的 deps/（ffmpeg、ffprobe、libmpv 及同目录 dll）。

    源码运行时从这里找；打包版的外部依赖已复制到 exe 同目录，由 bundle_dirs() 覆盖。
    """
    root = _project_root()
    if root is not None:
        d = root / "deps"
        if d.is_dir():
            return d
    return None


def vendor_dir() -> Path | None:
    """旧版第三方二进制目录：vendor/windows、vendor/macos、vendor/linux（兼容保留）。"""
    # 注意：Windows 上 sys.platform 是 "win32" 不是 "nt"，要用 os.name 判断
    tag = {"nt": "windows", "darwin": "macos"}.get(os.name, "linux")
    for base in bundle_dirs() + ([_project_root()] if _project_root() else []):
        if base is None:
            continue
        d = base / "vendor" / tag
        if d.is_dir():
            return d
    return None


def locate(tool: str) -> str:
    """优先环境变量 VCS_FFMPEG / VCS_FFPROBE，其次随程序同目录，再次项目 deps/、vendor/，再到 PATH，最后常见安装位置。"""
    env = os.environ.get("VCS_FFMPEG" if tool == "ffmpeg" else "VCS_FFPROBE")
    if env and Path(env).exists():
        return env
    names = (f"{tool}.exe", tool) if os.name == "nt" else (tool,)
    search = list(bundle_dirs())
    for extra in (deps_dir(), vendor_dir()):
        if extra is not None:
            search.append(extra)
    for d in search:
        for n in names:
            p = d / n
            if p.exists():
                return str(p)
    found = shutil.which(tool)
    if found:
        return found
    for c in _CANDIDATES[tool]:
        p = Path(c)
        if p.exists():
            return str(p)
    raise FFmpegError(f"找不到 {tool}，请安装或用 VCS_{tool.upper()} 指定路径")


def version() -> str:
    out = subprocess.run([locate("ffmpeg"), "-version"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", creationflags=CNO)
    return out.stdout.splitlines()[0] if out.stdout else "unknown"


def ffprobe_args(*extra: str) -> list[str]:
    return [locate("ffprobe"), "-v", "error", "-hide_banner", *extra]


def ffprobe_json(*extra: str) -> dict:
    cmd = ffprobe_args("-of", "json", *extra)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=CNO)
    if p.returncode != 0:
        raise FFmpegError(f"ffprobe 失败: {p.stderr.strip()[:400]}")
    return json.loads(p.stdout or "{}")


_KV = re.compile(r"^([a-zA-Z_]+)=([^\n]*)$")


def run_with_progress(cmd: list[str], on_progress=None, timeout: float | None = None) -> subprocess.CompletedProcess:
    """执行 ffmpeg（要求命令里带 `-progress pipe:1`），逐行解析 out_time_ms / frame 等字段。"""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", bufsize=1, creationflags=CNO)
    last = {"out_time_sec": None, "frame": None, "speed": None}
    assert proc.stdout is not None
    for line in proc.stdout:
        m = _KV.match(line.strip())
        if not m:
            continue
        k, v = m.group(1), m.group(2)
        if k == "out_time_ms" and v.isdigit():          # 名字骗人：实际单位是微秒
            last["out_time_sec"] = int(v) / 1_000_000
        elif k == "frame":
            last["frame"] = int(v) if v.isdigit() else None
        elif k == "speed":
            last["speed"] = v
        if on_progress:
            on_progress(dict(last))
    err = proc.stderr.read() if proc.stderr else ""
    rc = proc.wait(timeout=timeout)
    if rc != 0:
        raise FFmpegError(f"ffmpeg 退出码 {rc}: {_tail(err)}")
    return proc.returncode, err  # type: ignore[return-value]


def _tail(text: str, n: int = 600) -> str:
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return " | ".join(lines[-6:])[-n:] if lines else "(无输出)"
