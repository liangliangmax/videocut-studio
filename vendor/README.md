# vendor/

这里放**第三方二进制**（不入 git：单个文件上百 MB，GitHub 会拒收）。

打包机如果没装 ffmpeg，直接把文件丢进对应平台子目录即可，程序会优先用这里的：

```
vendor/
├── windows/   ffmpeg.exe  ffprobe.exe  [libmpv-2.dll + 它同目录的 dll]
└── macos/     ffmpeg      ffprobe      [libmpv.2.dylib]
```

自动拉取（Windows 上，约 114 MB 压缩包）：

```bat
py -3.12 tools\fetch_deps.py
```

查找优先级：环境变量 `VCS_FFMPEG` / `VCS_FFPROBE` / `VCS_LIBMPV` → 程序（exe）同目录 →
`vendor/<平台>/` → `PATH` → 常见安装位置。

- `ffmpeg` / `ffprobe` 必需：切割与全部校验都靠它们。
- `libmpv` 可选：只影响界面预览；缺它切割照跑，日志会写明。
- Gyan 的 `essentials` 构建是**静态**的（`bin` 目录只有 exe，没有 dll 依赖），所以适合直接塞进产物目录。
