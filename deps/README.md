# deps/

打包 Windows exe 所需的全部外部二进制，`tools/build_windows_exe.py` 与 `tools/copy_deps.py`
直接从这里读取并复制进产物目录，**不需要联网下载，也不依赖系统 PATH 里的 ffmpeg**。

| 文件 | 用途 |
| --- | --- |
| `ffmpeg.exe` / `ffprobe.exe` | 探测、抽帧、无损切割（Gyan FFmpeg release essentials，静态构建） |
| `libmpv-2.dll` | 预览播放（mpv shared 构建） |
| `lua51.dll`、`vulkan-1.dll`、`libcrypto-3-x64.dll`、`libssl-3-x64.dll` | libmpv 运行所需同目录 dll |

- 打包：`build_exe.bat` 或 `py -3.12 tools\build_windows_exe.py`。
- 产物：`dist\VideoCutStudio\`，整个目录拷走即可在别的 Windows 机器上直接运行。
- 源码运行（`start.bat` / `python -m vcs`）也会优先从本目录找 ffmpeg/ffprobe/libmpv。
- 二进制文件较大，已在 `.gitignore` 里排除，不入 git；本目录只保留本说明。
