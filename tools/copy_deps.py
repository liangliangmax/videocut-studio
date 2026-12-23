"""把外部依赖（ffmpeg/ffprobe/libmpv）复制到 exe 目录，让它离开 PATH 也能跑。

用法：python tools/copy_deps.py <dist 里的程序目录>
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from vcs import ffproc                                    # noqa: E402
from vcs.preview import find_libmpv                       # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python tools/copy_deps.py <dist/VideoCutStudio>")
        return 2
    dst = Path(sys.argv[1])
    if not dst.is_dir():
        print(f"✗ 目录不存在: {dst}")
        return 2
    copied, failed = [], []
    for tool in ("ffmpeg", "ffprobe"):
        try:
            src = Path(ffproc.locate(tool))
        except Exception as e:
            print(f" ! 找不到 {tool}：{e}")
            continue
        if src.parent.resolve() == dst.resolve():
            copied.append(src.name)                    # 已经在目标目录里了
            continue
        shutil.copy2(src, dst / src.name)
        # 光拷可执行文件不够：Homebrew 的 ffmpeg 靠绝对路径的 dylib，BtbN 的 ffmpeg.exe 靠同目录 dll，
        # 缺一个就变成「拷过去打不开」。所以把同目录的动态库一起带上，再实跑一次验证。
        for lib in sorted(src.parent.glob("*.dll")) + sorted(src.parent.glob("*.dylib")):
            shutil.copy2(lib, dst / lib.name)
        ok = subprocess.run([str(dst / src.name), "-version"], capture_output=True).returncode == 0
        if ok:
            copied.append(src.name)
        else:
            (dst / src.name).unlink(missing_ok=True)
            failed.append(tool)
            print(f" ✗ 拷过去的 {src.name} 跑不起来（依赖的系统库不在旁边），已删除；"
                  "这台机器请自行安装 ffmpeg 并放进 PATH")

    lib = find_libmpv()
    if lib and Path(lib).parent.resolve() != dst.resolve():
        shutil.copy2(lib, dst / Path(lib).name)
        for side in sorted(Path(lib).parent.glob("libmpv*.dylib")):
            shutil.copy2(side, dst / side.name)
        copied.append(Path(lib).name)
    elif not lib:
        print(" ! 没找到 libmpv：预览会不可用（切割不受影响）。"
              "Windows 下把 mpv shared 构建里的 libmpv-2.dll 丢进该目录即可")

    print("已复制：" + "、".join(copied) if copied else "什么都没复制")
    if failed:
        print("注意：这些工具没能自带 →", "、".join(failed))
    print(f"目标：{dst}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
