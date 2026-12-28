"""Windows 一键打包 exe（PyInstaller，onedir）。

只能在 Windows 上产出可用 exe —— PyInstaller 不能跨平台，从 macOS 打不出 Windows 版本。

用法（Windows）：
    py -3.11 tools\\build_windows_exe.py
或双击 build_exe.bat。

产物：dist\\VideoCutStudio\\VideoCutStudio.exe（同目录已放好 ffmpeg/ffprobe/libmpv）
把整个 dist\\VideoCutStudio 目录拷走即可在别人机器上用。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "VideoCutStudio"


def run(cmd: list[str], **kw) -> int:
    print("+ " + " ".join(str(c) for c in cmd), flush=True)
    return subprocess.call([str(c) for c in cmd], **kw)


def venv_py(root: Path) -> Path:
    """venv 里的解释器路径（Windows 是 Scripts\\，类 Unix 是 bin/）。"""
    return (root / ".venv" / "Scripts" / "python.exe") if os.name == "nt" \
        else (root / ".venv" / "bin" / "python")


def clean_build_env() -> dict:
    """去掉 PATH 里的 conda/anaconda 目录再交给 PyInstaller。

    否则 PyInstaller 分析 Qt6Core.dll 的 icuuc.dll 依赖时，会把 anaconda 的
    icuuc.dll（C++ 修饰名导出，没有 ucnv_open）收进 _internal；运行时它盖掉
    系统自带的 icuuc.dll，导致 import QtCore 报“找不到指定的程序”。
    """
    env = os.environ.copy()
    parts = env.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(p for p in parts if "conda" not in p.lower())
    return env


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onefile", action="store_true",
                    help="打成单文件 exe（启动慢、每次解压到临时目录；默认用 onedir）")
    ap.add_argument("--force", action="store_true", help="非 Windows 也继续（产物大概率不可用）")
    ap.add_argument("--download", action="store_true",
                    help="构建前先跑 tools/fetch_deps.py 拉 ffmpeg 到 vendor/")
    a = ap.parse_args()

    if a.download:
        print("构建前先拉 ffmpeg 到 vendor/ …")

    if os.name != "nt" and not a.force:
        print(f"✗ 当前平台 {sys.platform} 不是 Windows。PyInstaller 必须在目标系统上跑，"
              "否则打出的东西跑不起来。\n  在 Windows 上执行本脚本；确实要强行试就加 --force")
        return 2

    if a.download:
        if run([Path(sys.executable), str(ROOT / "tools" / "fetch_deps.py")]):
            print("✗ 拉依赖失败，后续 copy_deps 会找不到 ffmpeg")

    py = Path(sys.executable)
    venv = ROOT / ".venv"
    vpy = venv_py(ROOT)
    if not vpy.exists():
        print("建虚拟环境…")
        if run([py, "-m", "venv", str(venv)]):
            return 1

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

    print(f"\n--- 复制外部依赖到 {target} ---")
    subprocess.call([str(vpy), str(ROOT / "tools" / "copy_deps.py"), str(target)], env=build_env)

    size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 2**20 if target.is_dir() else 0
    print(f"\n完成。产物：{out}" + (f"  共 {size:.0f} MiB" if size else ""))
    print("提示：exe 未签名，首次运行 Windows 可能弹 SmartScreen「已保护你的电脑」→ 点「更多信息 → 仍要运行」。")
    print("验证：双击 exe，或命令行跑（无界面自检）：dist\\VideoCutStudio\\VideoCutStudio.exe 见 README")
    return 0


if __name__ == "__main__":
    sys.exit(main())
