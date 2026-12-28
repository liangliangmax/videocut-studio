"""Windows 一键打包 exe（PyInstaller，onedir）。

只能在 Windows 上产出可用 exe —— PyInstaller 不能跨平台，从 macOS 打不出 Windows 版本。

依赖都从项目自带的 deps/ 读取（ffmpeg.exe、ffprobe.exe、libmpv-2.dll 及同目录 dll），
不用联网下载，也不依赖系统 PATH 里装的 ffmpeg。

用法（Windows）：
    py -3.11 tools\\build_windows_exe.py
或双击 build_exe.bat。

产物：dist\\VideoCutStudio\\VideoCutStudio.exe（同目录已放好 deps/ 里的 ffmpeg/ffprobe/libmpv）
把整个 dist\\VideoCutStudio 目录拷走即可在别人机器上用。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "VideoCutStudio"
DEPS = ROOT / "deps"

# 打包后要一起带走的运行时文件（deps/ 里必须齐全）
REQUIRED_DEPS = (
    "ffmpeg.exe",
    "ffprobe.exe",
    "libmpv-2.dll",
    "lua51.dll",
    "vulkan-1.dll",
    "libcrypto-3-x64.dll",
    "libssl-3-x64.dll",
)


def run(cmd: list[str], **kw) -> int:
    print("+ " + " ".join(str(c) for c in cmd), flush=True)
    return subprocess.call([str(c) for c in cmd], **kw)


def venv_py(root: Path) -> Path:
    """venv 里的解释器路径（Windows 是 Scripts\\，类 Unix 是 bin/）。"""
    return (root / ".venv" / "Scripts" / "python.exe") if os.name == "nt" \
        else (root / ".venv" / "bin" / "python")


def clean_build_env() -> dict:
    """去掉 PATH 里的 conda/anaconda 目录再交给 PyInstaller，并强制指向 deps/。

    否则 PyInstaller 分析 Qt6Core.dll 的 icuuc.dll 依赖时，会把 anaconda 的
    icuuc.dll（C++ 修饰名导出，没有 ucnv_open）收进 _internal；运行时它盖掉
    系统自带的 icuuc.dll，导致 import QtCore 报“找不到指定的程序”。
    """
    env = os.environ.copy()
    parts = env.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(p for p in parts if "conda" not in p.lower())
    env["VCS_FFMPEG"] = str(DEPS / "ffmpeg.exe")
    env["VCS_FFPROBE"] = str(DEPS / "ffprobe.exe")
    env["VCS_LIBMPV"] = str(DEPS / "libmpv-2.dll")
    return env


def check_deps() -> list[str]:
    """检查 deps/ 下的必需文件；返回缺失项。"""
    if not DEPS.is_dir():
        return list(REQUIRED_DEPS)
    return [n for n in REQUIRED_DEPS if not (DEPS / n).is_file()]


def print_missing(missing: list[str]) -> None:
    print(f"✗ 依赖不完整：{DEPS}")
    print("  缺少：" + "、".join(missing))
    print("  请把 ffmpeg.exe、ffprobe.exe、libmpv-2.dll 及其同目录 dll（lua51.dll、vulkan-1.dll、"
          "libcrypto-3-x64.dll、libssl-3-x64.dll）放进 deps/ 后重跑。")
    print("  只缺 ffmpeg/ffprobe 时可加 --download，让 tools/fetch_deps.py 下载到 deps/。")


def venv_ready(vpy: Path) -> bool:
    """venv 里构建依赖是否已装好（已装好就跳过 pip，离线也能直接编译）。

    用 find_spec 只查包是否安装，不真正 import mpv —— 直接 import mpv 会因为
    系统 PATH 里没有 libmpv 报错，而这一步并不需要加载它。
    """
    probe = ("import importlib.util as u; "
             "assert all(u.find_spec(m) for m in ('PySide6', 'PyInstaller', 'mpv'))")
    try:
        r = subprocess.run([str(vpy), "-c", probe], capture_output=True, timeout=60)
        return r.returncode == 0
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onefile", action="store_true",
                    help="打成单文件 exe（启动慢、每次解压到临时目录；默认用 onedir）")
    ap.add_argument("--force", action="store_true", help="非 Windows 也继续（产物大概率不可用）")
    ap.add_argument("--download", action="store_true",
                    help="deps/ 缺 ffmpeg/ffprobe 时先用 tools/fetch_deps.py 下载到 deps/")
    a = ap.parse_args()

    if os.name != "nt" and not a.force:
        print(f"✗ 当前平台 {sys.platform} 不是 Windows。PyInstaller 必须在目标系统上跑，"
              "否则打出的东西跑不起来。\n  在 Windows 上执行本脚本；确实要强行试就加 --force")
        return 2

    missing = check_deps()
    if missing and a.download:
        print("deps/ 缺少 " + "、".join(missing) + "，尝试下载 ffmpeg/ffprobe …")
        run([Path(sys.executable), str(ROOT / "tools" / "fetch_deps.py"), "--dest", str(DEPS)])
        missing = check_deps()
    if missing:
        print_missing(missing)
        return 1

    py = Path(sys.executable)
    venv = ROOT / ".venv"
    vpy = venv_py(ROOT)
    if not vpy.exists():
        print("建虚拟环境…")
        if run([py, "-m", "venv", str(venv)]):
            return 1

    if venv_ready(vpy):
        print("构建环境已就绪（跳过 pip 安装）")
    else:
        if run([vpy, "-m", "pip", "install", "-q", "--upgrade", "pip"]):
            return 1
        if run([vpy, "-m", "pip", "install", "-q", "-e", str(ROOT)]):
            return 1
        if run([vpy, "-m", "pip", "install", "-q", "pyinstaller"]):
            return 1

    build_env = clean_build_env()

    print("\n--- 环境自检 ---")
    subprocess.call([str(vpy), "-m", "vcs", "doctor"], env=build_env)      # 不阻断，只提示

    print("\n--- PyInstaller ---")
    cmd = [str(vpy), "-m", "PyInstaller", "--noconfirm", "--clean", "--name", NAME,
           "--windowed", "--collect-all", "PySide6", "--hidden-import", "mpv",
           "--exclude-module", "tkinter"]
    cmd += ["--onefile"] if a.onefile else ["--onedir"]
    cmd += ["--paths", str(ROOT / "src"), str(ROOT / "launcher.py")]
    if run(cmd, cwd=str(ROOT), env=build_env):
        print("✗ 打包失败。常见原因：没装 Visual C++ 运行库、杀毒软件拦了写盘、PySide6 版本过新。")
        return 1

    out = ROOT / "dist" / (f"{NAME}.exe" if a.onefile else NAME)
    target = out if out.is_dir() else out.parent

    # 兜底：Qt6Core.dll 依赖 Windows 自带的 icuuc.dll；若 _internal 里混入了别的
    # icuuc.dll / icudt*.dll（例如 conda 的），运行时会盖掉系统版本导致 QtCore 加载失败。
    idir = target / "_internal" if (target / "_internal").is_dir() else target
    for p in list(idir.glob("icuuc*.dll")) + list(idir.glob("icudt*.dll")):
        try:
            p.unlink()
            print(f"已清理会盖掉系统 ICU 的文件：{p.name}")
        except OSError:
            pass

    print(f"\n--- 从 deps/ 复制外部依赖到 {target} ---")
    if subprocess.call([str(vpy), str(ROOT / "tools" / "copy_deps.py"), str(target)],
                       env=build_env):
        print("✗ 外部依赖复制/校验失败，产物不完整")
        return 1

    size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 2**20 if target.is_dir() else 0
    print(f"\n完成。产物：{out}" + (f"  共 {size:.0f} MiB" if size else ""))
    print("提示：整个产物目录拷走即可使用（已自带 ffmpeg/ffprobe/libmpv 及 dll）。")
    print("提示：exe 未签名，首次运行 Windows 可能弹 SmartScreen「已保护你的电脑」→ 点「更多信息 → 仍要运行」。")
    print("验证：双击 exe，或命令行跑（无界面自检）：dist\\VideoCutStudio\\VideoCutStudio.exe 见 README")
    return 0


if __name__ == "__main__":
    sys.exit(main())
