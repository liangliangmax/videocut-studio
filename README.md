# videocut-studio

> 完整文档（实现原理、组件与版本、代码结构、运行、打包 exe、验收标准、故障排查）：
> **`docs/实现与打包.md`**。本文是摘要。

把一个大视频无损切成多段：**stream copy，不重编码**。

适用场景：演唱会等长素材按曲目切段，要求每段的视频码率、音频码率、位深、色彩、
Dolby Vision 与源完全一致，切完几段加起来 ≈ 原文件大小。

---

## 一、为什么是 copy 而不是"设成同样的码率"

码率是编码的**结果**，不是编码器的输入参数。一旦重编码：

- 视频码率必然改变（只能设 target 去逼近，画质二次损失，10bit HDR 重编码还会踩色度采样/_transfer 丢失）
- Dolby Vision 的 RPU 与 `dvvC/dvcC` config record 无法重新生成 —— **ffmpeg 没有杜比视界编码器**
- Dolby TrueHD / 带 Atmos 元数据的 E-AC-3 同样没有编码器，只能 copy

所以本项目的主体是「按关键帧切包 + 重封装」，不是「剪辑+导出」。GPU 只用于预览硬解
（m4pro → VideoToolbox，Radeon 780M → DXVA11/AMF），**切割本身不解码不编码，GPU 帮不上**，
速度只受磁盘 IO 限制。

## 二、唯一的物理约束：切点吸附

无损 copy 只能切在关键帧（I 帧）上。你在时间轴点的时刻会被吸附到
「可切的最近关键帧」，UI 必须如实显示这个偏差（`vcs plan` 的 `吸附偏移` 字段）。
`precise` 模式（边界局部重编码，切点精确到帧）在 `PlanOptions.mode` 里预留，尚未实现。

## 三、实测过的接缝行为（⚠ 开放问题）

用合成样例（HEVC main10 / 1080p30 / x265 `keyint=60 scenecut=0`，即 GOP=2s、bframes=4、
**open GOP**）切 4 段，`vcs verify` 的结果：

| 方案 | 实测结果 | 判定 |
|---|---|---|
| `-ss <pts>` 输入侧 + `-t <dur>`（当前默认） | 视频 912/900（+12 帧），音频 1313/1293（+20 包） | 接缝重复帧，可检出 |
| 输出侧 `-ss/-to` | 4 段合计 673/900 | **丢 227 帧，不可用** |
| 输入侧 `-ss/-to`（DTS 切分线） | 各段都变成 10s | ffmpeg 语义不可靠，弃 |
| `-frames:v/-frames:a` 指定精确包数 | 出现 178/180 | seek 丢帧，待调 |

关键发现：源里 `pts=6.0` 的关键帧其 `dts=5.866667`，且 pts 5.933/5.966 两帧属于**下一段**
（open GOP 的正常现象）。所以切分线本质是 DTS 问题，而 PTS 显示的切点会带
约一个 B 帧深度的误差。

**这些数字不能外推到你的手机素材。** 高通硬编通常是 closed GOP / 少量 B 帧，
接缝误差可能为 0。因此需要真实文件跑一遍 `selftest` 等价流程来定：

1. GOP 是 open 还是 closed、有无 B 帧 → 决定要不要做精确截尾
2. copy 之后 `dvvC/dvcC` + RPU 是否存活 → 决定 MP4 还是 MKV 输出
3. 音频实际编码（AAC / HE-AAC / E-AC-3）与声道数

```bash
PYTHONPATH=src python3 -m vcs.cli probe  "<你的 OPPO 视频.mp4>"
PYTHONPATH=src python3 -m vcs.cli keys    "<同上>"
PYTHONPATH=src python3 -m vcs.cli cut     "<同上>" --cuts 0:30,1:20 -o /tmp/t --verify
```

## 四、结构

```
src/vcs/
  ffproc.py   ffmpeg/ffprobe 定位与执行，-progress 解析
  probe.py    流信息 + Dolby Vision / HDR 指纹（side_data + 容器 fourcc）
  index.py    关键帧索引（扫一遍文件，缓存进 .vcs_cache/），snap_prev/next，GOP 统计
  plan.py     切点 → 吸附 → 段列表；命名 {stem}_part{n}{ext}
  cut.py      执行 copy 切割，全流失败自动退回仅音视频（手机视频常有 mebx 数据轨）
  verify.py   切后校验：流指纹 / 杜比标记 / 体积 / 时长 / **包数守恒**
  cli.py      probe | keys | plan | cut | verify | selftest
```

设计取舍：

- **串行切割**，不并行。同一块盘上并行只会让 IO 来回跳，80G 场景反而更慢。
- **关键帧索引缓存**在源文件旁的 `.vcs_cache/`，按 (路径,大小,mtime) 失效。80G 首扫一次要几分钟，之后秒开。
- **默认不加 `+faststart`**：它要重排 mdat，80G 级别等于再写一遍。
- **包数守恒是硬校验**，不是 duration 容差。duration 会被 edit list / 时间基骗过去，包数不会。

## 五、磁盘

无损切的输出总量 ≈ 源大小。80G 素材需要目标盘有 80G+ 空闲。`cut` 会在开切前检查并警告。

## 六、进度

- [x] M1 引擎：probe / 索引 / 吸附 / copy 切割 / 校验，CLI 全通，selftest 实测
- [x] M2 GUI：PySide6 + libmpv 主窗口、自绘时间轴（刻度尺/关键帧刻度/段块/可拖拽切点/吸附预览/播放头/概览条）、分段表、日志、后台线程扫描与切割
- [x] GUI 端到端复验通过：扫描 → 3 段计划 → 切割（`results=3, status=ok`）→ 校验结果回到界面 → 主循环不再冻结
- [x] 预览通路：mpv 专属线程 + 命令队列，实测 `video_codec=H.265/HEVC`、`current_vo=gpu`、
      `time_pos` 随播放推进；再用 `screenshot-to-file` 取出 VO 真实渲染帧确认是完整图卡
      （非黑屏、非脏帧存）。顺带把这个能力做成正式接口 `MpvWidget.snapshot()`（封面/缩略图用）
- [ ] M1.5 真实 OPPO 素材验证（DOVI 存活 + GOP 结构），据此决定是否实现截尾
- [ ] M3 precise 模式（见下）
- [ ] Windows 侧 DXVA11 预览验证

## 七、踩过的坑（别改回去）

1. **mpv 绝不能碰 GUI 线程**：macOS 上 mpv 0.42 只有 `macvk` gpu-context
   （`--gpu-context=help` 只列 auto/macvk/displayvk，没有 cocoa），初始化会 `dispatch_sync`
   回主队列。两种死法都实测过：
   - 主线程 `MPV(wid=)` → 栈停在 `mac_vk_init → __DISPATCH_WAIT_FOR_QUEUE__ → __ulock_wait`；
   - 子线程建对象、但 GUI 线程用 50ms 定时器读属性 → 栈停在 `mpv.py _get_property`，
     表现是**切割已经真的完成了、文件都写出来了，界面却永远收不到结果**（看着像卡死）。
   解法：`MpvWidget` 用一条专属线程持有 mpv，命令走 `queue.Queue`，属性轮询在线程内做，
   结果用 Signal 投回 GUI。GUI 侧只读 `widget.info` 字典。
2. **验证预览是否真出画面，别用 `widget.grab()`**：mpv 走外部图层，Qt 截图只会给黑块，
   据此判断"没画面"是错的。用 `MpvWidget.snapshot(path)`（内部 `screenshot-to-file`）
   取 VO 真正渲染的帧。
3. **不要加 `WA_PaintOnScreen`**：加了以后 Qt 不擦背景，mpv 没画东西时窗口里是脏帧存，肉眼看着像
   "视频在放"，其实 `current_vo=None`。判断预览是否真在工作，只认 `video_codec` / `current_vo`。
4. PySide6 里 `Qt.WidgetAttribute` 不支持 `|` 合并；`QSizePolicy().Expanding` 要写成
   `QSizePolicy.Expanding`。
5. 自测脚本别把输出接给 `grep | head`：管道缓冲会在进程被 kill 时把日志全丢掉，我两次误判
   "卡死" 都是这么来的（其中一次根本不是程序问题，是 shell 包装层 conda activate 崩了）。
   排障正确姿势：`faulthandler.dump_traceback_later(12, repeat=True)` + 输出写文件。

## 八、precise 模式为什么暂时不做

`cut.cut_one` 显式抛 `NotImplementedError`，不是偷懒：边界那一小段必须重编码，而
**ffmpeg 没有杜比视界编码器**，重编码会让每段开头丢掉 DV RPU（退化成 HDR10/SDR），
音频也得跟着重编码——这跟你「码率一致 + 保留杜比」的核心要求直接冲突。
真机实测：OPPO 与红米的 GOP 都固定在 **1.00–1.03s**，copy 的吸附误差 <1s，precise 收益为零，
所以这条路只留接口，不做实现。

## 九、杜比视界与容器（实测结论 + 已实现的注入）

- `-c copy` 写 **MP4/MOV 会丢 `dvvC`**：sample entry 从 `hvc1`+`dvvC` 退成只有 `hvcC`，RPU 字节还在码流里，
  但播放器/平台不再认它是杜比视界（画面退回 HLG，仍是 HDR）。ffmpeg 9.1 的 mp4 muxer **没有任何开关**能写这个框
  （`-h muxer=mp4` 里 dovi 相关为空），`-tag:v dvh1` 只改 fourcc 不补框，产物不合规，别用。
- **写 MKV 能保住**（DOVI side data + `dvvC` 都在），代价：QuickTime/照片.app 打不开，VLC 不读 MKV 的
  Rotation 标签 → 竖拍素材看着是躺的（文件没错，mpv/IINA 正常）。
- **已实现：`mp4box.inject()` 把源文件的 `dvvC` 原样搬进 MP4 产物**（`cut` 默认开启，`--no-dovi-inject` 关闭）。
  做法是在视频 sample entry 末尾追加这个子 box，并把 entry / stsd / stbl / mdia / **trak** / **moov** 各级
  size 一并加上；只在 moov 位于文件末尾时执行（ffmpeg 默认如此；开了 `--faststart` 会安全跳过并说明原因）。
  写完自检：重新解析读不回同一块 box 就整份还原，绝不留"看着成功其实坏了"的产物。
  实测：任意切点切 oppo.mp4 → 4 段全部 `dv_profile=8` + `Display Matrix` + 解码零错误。
- GPAC（`MP4Box -add src -split 10 -new part.mp4`）**等间隔**切分同样保住 `dvvC` + 旋转，而且接缝零重复帧，
  比 ffmpeg copy 更干净；但 26.07 不支持自定义切点（`[email protected]`、`/` 分隔、`#range=npt`、`:from/:to` 全部静默无效）。
- 上传平台侧：B站 杜比视界投稿要求 `mp4/mov/m4v`（不含 mkv）+ HEVC + 10bit + HLG + profile 8.4 +
  ≤3840x2160@60，码率建议 30000kbps。所以**给 B站 就该出 MP4 + 注入 dvvC**，MKV 只适合本地留档。

## 十、打包（exe / app）

- **只能在目标系统上打**：PyInstaller 不跨平台，mac 上打不出 Windows exe（反之亦然）。
  Windows 上双击 `build_exe.bat`，或 `py -3.11 tools\build_windows_exe.py`。
- 默认 **onedir**（`dist\VideoCutStudio\` 整个目录），不用 `--onefile`：PySide6 + libmpv 的单文件每次启动
  要解压到临时目录，慢且容易被杀软当成可疑程序。onedir 拷走即用。
- 打包依赖全部放在项目 **`deps/`**：`ffmpeg.exe`、`ffprobe.exe`、`libmpv-2.dll` 及同目录 dll
  （`lua51.dll`、`vulkan-1.dll`、`libcrypto-3-x64.dll`、`libssl-3-x64.dll`），详见 `deps/README.md`。
  构建脚本直接读取 `deps/`，不需要到处下载或依赖系统 PATH；`tools/copy_deps.py` 会把它们全部复制进
  产物目录。代码里 `ffproc.locate()` 和 `preview.find_libmpv()` 会先查 **exe 同目录**
  （`sys.frozen` / `sys._MEIPASS`），源码运行则查项目 `deps/`，所以目标机器不装 ffmpeg 也能跑。
- 源码运行与已就绪的 `.venv` 下重复编译都不再走 pip，离线也能直接打包；把 `dist\VideoCutStudio\`
  整个目录拷走即可使用。
- exe 没签名，首次运行 Windows 会弹 SmartScreen「已保护你的电脑」→「更多信息 → 仍要运行」。
- 打完的验证方式：GUI 直接双击；命令行自检走源码版（`py -m vcs doctor`），别用 GUI exe 跑 CLI。
- **自己机器上用不着打包**：`py -3.11 -m venv .venv && .venv\Scripts\pip install -e . && start.bat` 就够了，
  比 exe 省事、启动也快。打包只在「拷去别的机器 / 给别人」时才值得。


