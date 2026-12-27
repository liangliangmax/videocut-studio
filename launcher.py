"""PyInstaller 入口（打包 exe 用；日常开发直接 ./start.sh 或 start.bat）。"""
import os
import sys

if getattr(sys, "frozen", False):
    # _internal 不在 LoadLibrary 默认搜索路径里：prepend 进 PATH，让 ctypes CDLL 找得到 libmpv-2.dll
    os.environ["PATH"] = sys._MEIPASS + os.pathsep + os.environ.get("PATH", "")

from vcs.ui.app import main

if __name__ == "__main__":
    sys.exit(main())
