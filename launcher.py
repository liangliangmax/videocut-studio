"""PyInstaller 入口（打包 exe 用；日常开发直接 ./start.sh 或 start.bat）。"""
import sys

from vcs.ui.app import main

if __name__ == "__main__":
    sys.exit(main())
