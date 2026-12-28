"""把项目 deps/ 里的外部依赖（ffmpeg/ffprobe/libmpv 及同目录 dll）复制到 exe 目录，
让产物脱离本机和 PATH 也能直接运行。

用法：python tools/copy_deps.py <dist 里的程序目录>
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from vcs import ffproc                                    # noqa: E402
from vcs.preview import find_libmpv                       # noqa: E402


def copy_into(src: Path, dst: Path, copied: list[str]) -> None:
    """复制单个文件到目标目录；已在目标目录则只记名字。"""
    if src.parent.resolve() == dst.resolve():
        if src.name not in copied:
            copied.append(src.name)
        return
    shutil.copy2(src, dst / src.name)
    if src.name not in copied:
        copied.append(src.name)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python tools/copy_deps.py <dist/VideoCutStudio>")
        return 2
    dst = Path(sys.argv[1])
    if not dst.is_dir():
        print(f"✗ 目录不存在: {dst}")
        return 2

    deps = ffproc.deps_dir()
    if not deps or deps.resolve() == dst.resolve():
        print(f" ! 未找到项目 deps/ 目录：{ROOT / 'deps'}")
    copied, failed = [], []

    # 1) ffmpeg / ffprobe：可执行文件 + 同目录动态库一起带（缺 dll 会「拷过去打不开」），再实跑验证
    for tool in ("ffmpeg", "ffprobe"):
        try:
            src = Path(ffproc.locate(tool))
        except Exception as e:
            print(f" ! 找不到 {tool}：{e}")
            failed.append(tool)
            continue
        copy_into(src, dst, copied)
        for lib in sorted(src.parent.glob("*.dll")) + sorted(src.parent.glob("*.dylib")):
            copy_into(lib, dst, copied)
        ok = subprocess.run([str(dst / src.name), "-version"], capture_output=True).returncode == 0
        if not ok:
            (dst / src.name).unlink(missing_ok=True)
            failed.append(tool)
            print(f" ✗ 拷过去的 {src.name} 跑不起来（依赖库不在旁边），已删除；"
                  "请检查 deps/ 里的 dll 是否齐全")

    # 2) libmpv 及其同目录依赖 dll（lua51.dll、vulkan-1.dll、libcrypto/libssl 等）
    lib = find_libmpv()
    if lib:
        libp = Path(lib)
        copy_into(libp, dst, copied)
        for side in sorted(libp.parent.glob("libmpv*.dylib")):
            copy_into(side, dst, copied)
        for dll in sorted(libp.parent.glob("*.dll")):
            copy_into(dll, dst, copied)
    else:
        failed.append("libmpv")
        print(" ✗ 没找到 libmpv-2.dll：预览会不可用。请把 libmpv-2.dll 及同目录 dll 放进 deps/")

    # 3) 兜底：deps/ 里所有 dll 都带上（以后 libmpv 换了版本、多出依赖也能自动带走）
    if deps:
        for dll in sorted(deps.glob("*.dll")):
            copy_into(dll, dst, copied)

    print("已复制：" + "、".join(copied) if copied else "什么都没复制")
    if failed:
        print("注意：这些依赖没能自带 →", "、".join(failed))
    print(f"来源：{deps}  目标：{dst}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
