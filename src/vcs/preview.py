"""libmpv 加载与播放器封装（预览用，GPU 硬解）。

macOS 上 ctypes.util.find_library('mpv') 不会搜 /opt/homebrew/lib，直接 import mpv 会抛
"Cannot find libmpv in the usual places"。这里先定位真实 so/dll，再在导入期间临时接管
find_library —— 比让用户去设 DYLD_LIBRARY_PATH 靠谱，也不污染全局环境。
"""
from __future__ import annotations

import ctypes.util
import os
import sys
from pathlib import Path

from .ffproc import bundle_dirs as _bundle_dirs

_MAC = ("/opt/homebrew/lib/libmpv.2.dylib", "/opt/homebrew/lib/libmpv.dylib",
        "/usr/local/lib/libmpv.2.dylib", "/usr/local/lib/libmpv.dylib")
_WIN = ("mpv-2.dll", "libmpv-2.dll", "mpv.dll")


def find_libmpv() -> str | None:
    env = os.environ.get("VCS_LIBMPV")
    if env and Path(env).exists():
        return env
    # 打包版/项目自带：先找 exe 旁边、项目 deps/、vendor/<平台>，再找系统位置
    names = _WIN if os.name == "nt" else ("libmpv.2.dylib", "libmpv.dylib")
    from .ffproc import deps_dir as _deps, vendor_dir as _vendor
    dd, vd = _deps(), _vendor()
    bases = list(_bundle_dirs()) + ([dd] if dd else []) + ([vd] if vd else []) \
        + [Path.cwd(), Path(__file__).parent]
    for base in bases:
        for name in names:
            p = base / name
            if p.exists():
                return str(p)
    if sys.platform == "darwin":
        return next((p for p in _MAC if Path(p).exists()), None)
    if os.name == "nt":
        for name in _WIN:
            hit = __import__("shutil").which(name)
            if hit:
                return hit
        return None
    return ctypes.util.find_library("mpv")


_mpv_mod = None


def load_mpv():
    """返回已导入的 mpv 模块（找不到 libmpv 抛 RuntimeError，带可操作提示）。"""
    global _mpv_mod
    if _mpv_mod is not None:
        return _mpv_mod
    lib = find_libmpv()
    if lib is None and os.name != "nt":
        raise RuntimeError(
            "找不到 libmpv。macOS: `brew install mpv`；或用 VCS_LIBMPV 指定 "
            "libmpv.*.dylib 路径；Windows: 把 mpv-2.dll 放到程序目录或 PATH。")
    orig = ctypes.util.find_library
    if lib:
        ctypes.util.find_library = lambda n: lib if n == "mpv" else orig(n)
        # python-mpv 的 import 不走 ctypes.util.find_library，它直接按名字 CDLL，
        # Windows 上 DLL 搜索路径含 PATH——把 dll 所在目录临时加进去，否则 import mpv 抛 OSError
        dll_dir = str(Path(lib).parent)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = dll_dir + os.pathsep + old_path
        try:
            os.add_dll_directory(dll_dir)          # Python 3.8+ Windows；旧版本没有就忽略
        except (AttributeError, OSError):
            pass
    try:
        import mpv as _m
        _mpv_mod = _m
        return _m
    finally:
        ctypes.util.find_library = orig


def hwdec() -> str:
    """跨平台的硬解选择：m4pro → videotoolbox；Windows/AMD → d3d11va（DXVA）。"""
    if sys.platform == "darwin":
        return "videotoolbox"
    if os.name == "nt":
        return "d3d11va"
    return "auto"


def gpu_context() -> str | None:
    """嵌入 wid 时是否要显式指定 gpu-context。

    注意：brew 的 mpv 0.42 在这台机器上 `--gpu-context=help` 只给出
    `auto | macvk | displayvk`——**没有 cocoa**（Apple 已废弃 GL），而 macvk 初始化会
    `dispatch_sync` 回主队列。所以不能在主线程同步建 MPV(wid=)，见 MpvWidget 的
    子线程创建；这里不再强行指定 context（写过 "macos" 会直接 ValueError）。
    """
    if os.name == "nt":
        return "d3d11"
    return None


def create(wid: int | None = None, mode: str = "full", **extra):
    """建 mpv 实例。

    mode：full=硬解嵌入；nohw=软解嵌入；audio=纯音频（vo=null，预览黑但走带活）。
    关键区别：`vo=libmpv` 只用于应用自己通过 render API 取帧绘制；**要把画面嵌进
    Qt 的原生窗口（传 wid），必须用 vo=gpu + 合适的 gpu-context**，否则 mpv 不会
    创建任何输出，表现是 video_codec/current_vo 全为 None，窗口里只剩脏帧存。
    """
    mpv = load_mpv()
    kw = dict(terminal="no", ytdl=False, keep_open="yes", hwdec=hwdec())
    if mode == "nohw":
        kw["hwdec"] = "no"
    if mode == "audio":
        kw["vo"] = "null"
        wid = None
    if wid:
        kw.update(wid=str(wid), vo="gpu")
        ctx = gpu_context()
        if ctx:
            kw["gpu_context"] = ctx
    else:
        kw.update(vo="libmpv")
    kw.update(extra)
    return mpv.MPV(**kw)
