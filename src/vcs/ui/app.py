"""GUI 入口。

    python -m vcs.ui.app [--file 某视频.mp4] [--shot out.png] [--cuts 30,60,90]

`--shot` 供自动化验证：加载 → 等关键帧扫完 → 加切点并生成计划 → 抓窗口图 → 退出。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QMessageBox

from ..cli import parse_time
from .main_window import MainWindow


def dark_palette() -> QPalette:
    p = QPalette()
    bg, base, text = QColor("#1f2126"), QColor("#181a1e"), QColor("#dfe2e7")
    p.setColor(QPalette.Window, bg)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, base)
    p.setColor(QPalette.AlternateBase, QColor("#212429"))
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, QColor("#2b2e34"))
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.Highlight, QColor("#2f7d4f"))
    p.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.ToolTipBase, base)
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.PlaceholderText, QColor("#7d828b"))
    return p


def save_shot(w: MainWindow, path: str):
    try:
        pix = w.grab()
        pix.save(path)
        print(f"SHOT_SAVED {path} {pix.width()}x{pix.height()}")
    except Exception as e:                       # noqa: BLE001
        print(f"SHOT_FAILED {type(e).__name__}: {e}")
    finally:
        QApplication.instance().quit()


def run(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="vcs-gui")
    # VCS_DEBUG=1：每 10 秒把全部线程栈打进日志，界面万一僵住我能直接看到卡在哪
    debug = os.environ.get("VCS_DEBUG")
    if debug:
        import faulthandler
        fh = open(os.path.expanduser("~/vcs-debug.log"), "a", buffering=1)
        fh.write(f"\n===== 启动 {time.strftime('%F %T')} =====\n")
        faulthandler.enable(file=fh)
        faulthandler.dump_traceback_later(10, repeat=True, file=fh)
        print(f"诊断模式开启，线程栈每 10 秒写入 ~/vcs-debug.log", flush=True)
    ap.add_argument("--file", help="启动即加载的视频")
    ap.add_argument("--cuts", default="", help="逗号分隔切点：30 或 1:00 或 01:20.5")
    ap.add_argument("--shot", help="验证用：渲染后保存截图并退出")
    ap.add_argument("--autocut", action="store_true", help="验证用：加完切点直接开始切割并校验")
    ap.add_argument("--out", help="输出目录（给了就不弹目录选择框，供自动化测试用）")
    a = ap.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    w = MainWindow()
    w.show()
    # 从 shell/脚本里启动时窗口可能落在后面，显式拉到前面
    # 注意：requestActivate() 是 QWidget 的 protected 槽，PySide6 里 Python 侧调不到，会 AttributeError
    w.raise_()
    w.activateWindow()
    print(f"VideoCut Studio 已启动（PID {__import__('os').getpid()}）：文件 → 打开视频", flush=True)

    cuts = [parse_time(x) for x in a.cuts.split(",") if x.strip()]

    def finish(rep=None):
        info = w.preview.info or {}
        if info:
            print("--- 预览解码:", " ".join(f"{k}={info[k]}" for k in
                  ("video_codec", "current_vo", "duration", "time_pos") if k in info), "---")
        else:
            print("--- 预览未就绪（mpv 线程没建起来） ---")
        if rep is not None:
            print("--- 校验结论 ok=%s，失败项 %d ---" % (rep["ok"], len(rep["failures"])))
        print("--- 日志尾部 ---")
        print("\n".join(w.log.toPlainText().splitlines()[-14:]))
        if a.shot:
            save_shot(w, a.shot)
        else:
            QApplication.instance().quit()

    def after_scan(keys, meta):
        if a.out:
            w.p.out_dir = a.out
            w.out_edit.setText(a.out)
            w.ask_output = False
        for c in cuts:
            w.add_cut(c)
        if a.autocut:
            w.preview.seek(min(20.0, max(w.p.duration - 1, 0)))
            w.preview.play()                     # 让解码器真挂上，才好查硬解属性
            w.on_verify_done = finish
            QTimer.singleShot(400, w.on_cut)
        elif a.shot:
            w.preview.seek(20.0)
            w.preview.play()                     # 真跑一会儿，解码器才会挂上，属性才有值
            QTimer.singleShot(1500, lambda: finish())

    if a.file:
        w.on_scan_done = after_scan
        w.load(a.file)
    elif a.shot:
        QTimer.singleShot(800, lambda: finish())

    return app.exec()


def main() -> int:
    try:
        return run()
    except RuntimeError as e:                    # libmpv 缺失等
        QMessageBox.critical(None, "缺少运行库", str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
