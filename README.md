# videocut-studio

把一个大视频无损切成多段：**stream copy，不重编码**。项目同时提供命令行引擎 `vcs` 和 Windows 桌面界面 `VideoCutStudio`（PySide6 + libmpv），两者共用同一套切割/校验逻辑。

> 当前状态以本 README 为准（最近更新：2026-12-29）。
> 更详细的实现原理、历史实测数据见 **`docs/实现与打包.md`**；该文档写于早期 macOS 阶段，里面部分“Windows 未验证”的旧结论已被本 README 的新进展覆盖。

适用场景：演唱会/长录像等素材按曲目分段，要求每段的视频码率、音频码率、位深、色彩、旋转方向、Dolby Vision 配置与源一致，切完各段加起来 ≈ 原文件大小。

---

## 一、为什么是 copy 而不是“设成同样的码率”

码率是编码的**结果**，不是编码器的输入参数。一旦重编码：

- 视频码率必然改变，画质二次损失；
- Dolby Vision 的 RPU 与 `dvvC/dvcC` 配置无法重新生成（ffmpeg 没有杜比视界编码器）；
- Dolby TrueHD / 带 Atmos 元数据的 E-AC-3 等音轨同样没有可用的重编码路径。

所以本项目的切割是「按关键帧重新封装」：压缩包原样搬运，不解码、不编码，速度只受磁盘 IO 限制。GPU 只用于**预览解码**，不参与切割。

唯一的物理约束：**无损 copy 只能切在关键帧（I 帧）上**。界面输入的切点会被吸附到 `<= 切点` 的最近关键帧，吸附偏移在时间轴和分段表中如实显示；`precise`（边界局部重编码、切点精确到帧）模式只在接口里预留，**当前未实现**，原因见“已知问题”。

---

## 二、当前状态（2026-12-29）

已验证环境：

- Windows 11 专业版 26H2（`10.0.26300.10253`）
- Python 3.12.9（项目 `.venv`）
- PySide6 6.12.1、shiboken6 6.12.1
- python-mpv 1.0.8、PyInstaller 6.22.3
- ffmpeg / ffprobe：`deps\ffmpeg.exe`、`deps\ffprobe.exe`（n9.0.1 构建）
- 外部依赖：`deps\` 下的 `ffmpeg.exe`、`ffprobe.exe`、`libmpv-2.dll`、`lua51.dll`、`vulkan-1.dll`、`libcrypto-3-x64.dll`、`libssl-3-x64.dll`
- 打包产物：`dist\VideoCutStudio\`（onedir，约 1079 MiB），整个目录拷走即可运行

状态图例：✅ 已实现且实测通过；◻ 已实现，但需真实素材/特定环境确认；⚠ 已知问题或未实现。

### 功能实现总览

| 模块 | 已实现功能 | 状态 |
|---|---|---|
| 媒体探测 `probe` | 流信息、编码/profile/位深/色彩/fps/码率、旋转矩阵、Dolby Vision side data、容器杜比 fourcc | ✅ 样例与 CLI/GUI 扫描正常 |
| 关键帧索引 `index` | 通读包索引得到关键帧时间 + 每帧字节偏移；`.vcs_cache/keys2-*.json` 缓存，按路径/大小/mtime 失效；GOP 统计 | ✅ 样例扫描、缓存逻辑正常 |
| 切割计划 `plan` | 切点吸附到前一关键帧、过近边界合并、末段过短回收、精确字节大小预估、超限按字节均分补刀、容器规则 | ✅ 切点集成测试与样例切割通过 |
| 无损切割 `cut` | ffmpeg stream copy、串行切割、进度解析、跳过已存在文件、MP4 `dvvC` 注入、容器拒写时回退 | ✅ 主流程样例通过；回退分支本轮未触发 |
| 切后校验 `verify` | 流指纹、位深/色彩/fps/旋转、每条音轨、杜比 side data 与容器标记、体积/时长/视频帧数/音频包数守恒；`partial` 部分校验 | ✅ 样例 4 段全部通过（仅有接缝重叠警告） |
| 界面切点操作 | `norm_cuts()` 保证升序去重；乱序添加、删除、拖动跨越、清除、超限补刀均保持时间轴序号与 `p.cuts` 一致 | ✅ 两组集成测试通过 |
| 时间轴缩略图 | 按当前视窗时间网格请求缺帧；120ms 防抖；后台并行 `ffmpeg` 抽帧；每批 16 帧；`cover` 裁切、缺失格先用最近帧半透明垫底；缓存上限 1200 | ✅ 放大后自动从 24 帧补到 39 帧，铺满可见区域 |
| 预览播放 | libmpv 专属线程持有对象，命令队列 + 属性轮询；硬解→软解→纯音频三级降级；播放/暂停、逐帧、跳转、倍速、音量；预览失败不影响切割 | ◻ 历史 macOS 环境实测通过；Windows 本轮未单独验证硬解画面 |
| 界面工作流 | 打开/扫描、时间轴、分段表、输出目录、模式/容器选项、16 GB 上限标红与补刀、只切选中段、后台切割、自动校验、日志/进度 | ✅ 本轮样例加载、切点、缩略图与回归测试通过 |
| 命令行 `vcs` | `probe / keys / plan / cut / verify / doctor / selftest / gui` | ✅ 本轮 `cut --verify`、`doctor` 实测通过 |
| 打包与依赖 | 从 `deps\` 离线打包、`copy_deps` 复制并实跑校验、清理 conda ICU 覆盖、Git LFS 管理大文件 | ✅ 构建成功，dist/桌面依赖哈希与 `deps\` 完全一致 |

### 本轮实测记录（Windows，2026-12-29）

1. **打包链路**
   - `tools/build_windows_exe.py` 在 `.venv` 已就绪时直接跳过 pip（日志“构建环境已就绪（跳过 pip 安装）”）；
   - 强制 `VCS_FFMPEG / VCS_FFPROBE / VCS_LIBMPV` 指向 `deps\`，过滤 PATH 中的 conda 项，删除产物中的 `icuuc*.dll` / `icudt*.dll`；
   - `tools/copy_deps.py` 复制 7 个依赖并实跑 `ffmpeg/ffprobe -version`；产物 `dist\VideoCutStudio` 约 1079 MiB；
   - `dist\VideoCutStudio` 与桌面部署目录的 7 个依赖 SHA-256 均与 `deps\` 一致，`VideoCutStudio.exe` 一致（4,323,595 字节，2026-12-29 00:19:42）。

2. **CLI 切割 + 校验（样例 `sample.mp4`：HEVC Main10 720p30、12 秒）**
   - `--cuts 3,6,9 --overwrite --verify` 输出 4 段，全部 `ok`，退出码 0；
   - `verify` 四段均 `[OK]`，结论「内容无损，通过」；
   - 警告项为 open-GOP 接缝重叠：视频帧合计 375 vs 源 360（每切点约 5 帧）、音频包 543 vs 518（每切点约 8.3 包）、体积 3.0 vs 2.8 MiB；属于 copy 接缝重叠而非丢帧，校验按 `soft` 警告处理。

3. **切点顺序/拖动/删除集成测试**（`QT_QPA_PLATFORM=offscreen`，退出码 0）
   - 乱序加 4 个切点 `(50, 20, 80, 10)` → 自动规范为 `[10, 20, 50, 80]`；
   - 右键删除指定序号切点、删除末尾切点、重新添加后，分段表与时间轴始终按时间升序，分段首尾严格相接；
   - 拖动切点越过其他切点（如 `15s` 拖到 `40s`）后重新排序，不丢切点、不串位；
   - 另一组测试覆盖 `pop_cut`、`move_cut` 跨序拖动及 `cutAdded/cutMoved/cutRemoved` 流程。

4. **缩略图缩放补帧**
   - `timeline_worker_test.py`：初始 fit 24 帧 → 视窗 `[4,7]` 36 帧 → `[4.8,5.8]` 42 帧，请求数 = 收到数 = 42；
   - `mw_zoom_test3.py`（真实 `MainWindow` + `sample.mp4`）：扫描到 6 个关键帧，fit 24 帧；放大到视窗 `(5.43, 6.57)` 后自动补到 39 帧，无空档；
   - `cut_thumb_test.py`：初始 17 帧、放大后 18 帧，补齐后不再重复请求。

5. **环境依赖定位**
   - `python -m vcs.cli doctor` 正确识别 `deps\ffmpeg.exe`、`deps\ffprobe.exe`、`deps\libmpv-2.dll` 和 PySide6；
   - 本机 D 盘仅剩约 4.3 GiB，`doctor` 因 `<20 GiB` 提示“输出盘可用不足”，把输出目录换到空闲盘即可（非程序故障）。

### 历史实测记录（早期 macOS 阶段，见 `docs/实现与打包.md`）

以下项目有历史实测记录，但本轮 Windows 环境没有对应真实素材，未重新跑：

- 真实 OPPO 杜比视界 profile 8.4 素材切 4 段，`dvvC` 注入后 4 段均为 `dv_profile=8` + `Display Matrix`，解码零错误；
- 每段大小按字节偏移预估：内部段误差约 ±0.02%，末段约 −1.4%；
- 47 GiB 源在仅剩 2.29 GiB 的盘上被磁盘硬拦截，一字节未写；
- `--only` 分批出片 + partial 校验、MP4/MKV 容器规则、libmpv 嵌入预览与 `snapshot` 截图。

### ◻ 已实现但尚未验证/需真实素材确认

- **Windows 端 libmpv 硬解预览**：`preview.hwdec()` 在 Windows 返回 `d3d11va`、`gpu_context()` 返回 `d3d11`，`MpvWidget` 已实现独立线程与三级降级；但本轮没有逐项确认 AMD/Intel/NVIDIA 上的真实硬解画面与帧率。
- **真实杜比视界素材在 Windows 上的 `dvvC` 注入**：注入逻辑与自检还原已实现，并有过早期 OPPO 素材记录；本轮样例不含 Dolby Vision，未重跑。
- **异常回退分支**：MP4 封装拒写某条流时自动改 `.mkv` 重试、全流复制失败时退回仅音视频流、`--faststart` 时跳过 `dvvC` 注入，这些分支已实现但本轮样例未触发。
- **大文件实切**：50 GB 级 Long-GOP/open-GOP 真实素材的完整切割与 `verify` 耗时未在本轮复测（需长时间通读源和所有分段）。
- **B站上传验收**：MP4 + `dvvC` 注入后的平台杜比视界档识别、16 GB 上限口径，只能在真实投稿后确认。
- **`dvvC` 注入的复杂变体**：目前验证过/按单视频轨 + `hvc1` entry + `moov` 在文件末尾设计；多视频轨、`dvh1`、MKV 源等未覆盖。
- **未签名 exe**：SmartScreen 提示和杀软误报率未知；首次运行需「更多信息 → 仍要运行」。

### ⚠ 未实现或已知问题

1. **`precise` 模式未实现**：`plan.PlanOptions.mode="precise"` 只保留接口，`cut.cut_one()` 会显式抛出 `NotImplementedError`。原因是边界重编码会丢杜比视界 RPU 并改变码率；界面选择 `precise` 时只打印警告，实际切割请用 `copy`。
2. **界面「覆盖已存在」复选框未接线**：`main_window.py` 目前只创建了该复选框，`Project.options()` / `CutWorker` 没有把 `overwrite` 传给 `cut_all()`，因此 GUI 遇到同名非空产物会按“已存在，跳过”处理。需要覆盖时请用 CLI 的 `--overwrite`，或先手动删除旧产物。
3. **GUI 杜比提示文案偏旧**：源为杜比视界且未勾选“留杜比母版→输出 MKV”时，日志仍提示“会丢 dvvC 配置框”；实际 `cut` 默认 `dovi_inject=True`，会在 `moov` 位于尾部时把源 `dvvC` 注入 MP4（除非用 CLI `--no-dovi-inject` 关闭）。
4. **自动化 `--shot` 旧问题**：`vcs-gui --file ... --shot ...` 截图在旧环境曾出现 `0xC0000005` 崩溃，本轮未复测；日常 GUI 与 offscreen 集成测试不受影响。
5. **`vcs doctor` 的输出盘门槛**：剩余空间 `<20 GiB` 会判为“缺输出盘”，即使实际只切小文件；用 `-o` 指向空闲盘即可。

---

## 三、功能说明（按最新代码）

### 1. 引擎层（纯标准库，不依赖 Qt）

- `ffproc.py`：定位 `ffmpeg/ffprobe`；Windows 下所有子进程带 `CREATE_NO_WINDOW` 不弹黑框；解析 `-progress pipe:1` 输出。
- `probe.py`：`ffprobe` 读取容器/流/side data，生成 `MediaInfo` 与 `fingerprint()`。
- `index.py`：`scan()` 扫描 `v:0` 包，记录关键帧时间与字节偏移；缓存目录为源文件旁的 `.vcs_cache/`；`snap_prev/snap_next/gop_stats`。
- `plan.py`：`build_plan()` 生成切点吸附后的连续分段；`fill_estimates()` 用关键帧字节偏移差计算每段预计大小（拿不到偏移才按时长摊）；`split_for_limit()` 为超限段按字节均分找真实关键帧切点；`choose_ext()` 决定容器。
- `cut.py`：`copy_argv()` 组装 `-ss <start> -i <src> -t <dur> -map 0 -c copy -map_metadata 0 -map_chapters 0 -avoid_negative_ts make_zero`；`cut_all()` 串行执行；非空且未指定覆盖的产物会跳过。
- `verify.py`：逐段流指纹、旋转、杜比标记、音轨比对；全量模式下再查体积、时长、视频帧数、音频包数守恒；`Check.soft=True` 的接缝重叠只记为 `⚠`，不阻塞“通过”。
- `mp4box.py`：纯标准库读写 MP4 box；从源 `hvc1/hev1` sample entry 取出 `dvvC/dvcC`，追加到目标产物并同步更新各级祖先 box 大小；只处理 `moov` 在尾部；写完重新解析自检，失败按原始大小和 tail 还原。
- 明确不做：`precise` 精确切点重编码。

### 2. 桌面界面（PySide6 + libmpv）

- **主窗口**：深色主题；顶部打开文件；预览区；走带控制（回到开头、上一帧、播放/暂停、下一帧、跳到片尾、倍速 0.25/0.5/1/2/4/8、音量 0–100）；时间轴；分段表；输出/模式/容器/上限/补刀/覆盖控件；开始切割、只切选中段、清除切点、进度条；右侧日志与校验报告。
- **时间轴**（`TimelineWidget` 自绘）：
  - 刻度尺（按缩放自适应步长）、缩略图带、关键帧 tick、段块（段号/时长/吸附偏移）、橙色切点手柄与时间标签、青色吸附预览线与“实际下刀 ±偏移”文字、播放头、缩放后的底部概览条；
  - 空白处双击加切点、右键点切点删除、拖动切点移动（同时显示吸附目标）、拖动轴体 scrub、点刻度尺跳转、滚轮以鼠标位置为锚缩放、Shift+滚轮平移；
  - 停留/点击过的位置作为“切点@光标”锚点（白色点线）。
- **切点规范化**：`norm_cuts()` 在每次增/删/拖/清/补刀后统一做 `round(3)`、升序、相距 `<0.05s` 去重；拖动和删除均按时间轴排序后的索引操作，修复过乱序添加导致删错/拖错/分段错乱的问题。
- **缩略图**：`TimelineWidget` 以当前视窗宽度按目标格宽约 110px 计算时间网格与 nice step；缩放/平移/窗口大小变化后经 120ms 防抖发出 `thumbsWanted`；`MainWindow` 将缺失时刻入队，每批 16 个交给 `ThumbWorker`；`ThumbWorker` 用线程池（最多 8 个并行）跑 `ffmpeg -ss t -frames:v 1 -vf scale=160:-2`；切视频时递增 token 丢弃旧任务结果；缓存超过 1200 帧时丢弃离视窗中心最远的帧。绘制用 cover 裁切，精准帧未到时先用最近帧半透明填充。
- **预览**：`MpvWidget` 用独立 `mpv-thread` 持有 mpv，GUI 线程只通过队列发命令、只读 `widget.info` 快照；创建失败按 `full → nohw → audio` 降级；没有 libmpv 时只记录“预览不可用”，扫描/切割仍可用。`MpvWidget.snapshot()` 是导出当前 VO 帧的接口（封面/截图用），时间轴缩略图走的是后台 ffmpeg，不依赖它。
- **切割/校验线程**：`ScanWorker`（probe + 关键帧扫描 + 容器杜比标记读取）、`CutWorker`、`VerifyWorker` 全部在 QThread；切完自动 `VerifyWorker` 并回填报告；只切选中段时用 `partial=True` 跳过“合计 vs 源”守恒比较。
- **空间与上限**：
  - 单段上限默认 16.0 GB，按十进制 `10^9` 字节解释（避免 16 GiB 实际超平台限制）；超限段号与预计大小标红加粗；
  - 「超限补刀」调用 `suggest_splits()`，对超限段按字节均分选真实关键帧切点；
  - 开始切割前按“所选段预计字节和 × 1.03 + 64 MiB”检查输出盘空间，不足直接拒绝；GUI 首次在源目录切割会要求另选输出目录。

### 3. 杜比视界与容器（当前实现）

- `-c copy` 直接写 MP4/MOV 会丢 `dvvC` 配置框；写 MKV 能原生保留，但 QuickTime/部分剪辑软件不识别 MKV，VLC 对 MKV 旋转标记支持也差。
- **当前默认**：保持源容器（例如 OPPO 的 `.mp4`），对 MP4/MOV/M4V 产物默认 `dovi_inject=True`，由 `mp4box.inject()` 把源 `dvvC/dvcC` 原样注入；GUI 不暴露关闭开关，CLI 可用 `--no-dovi-inject` 关闭。
- 界面勾选「留杜比母版→输出 MKV」时，`force_ext=".mkv"`，输出 MKV 以原生保住杜比配置（用于本地留档）。
- 音轨为 TrueHD / AC-4 且目标为 MP4 系容器时，`choose_ext()` 自动改 `.mkv`，避免封装被拒。
- `--faststart`（仅 CLI）会把 `moov` 前移，导致注入需要重写整文件，`mp4box.inject()` 会安全跳过并在 note 说明；默认不加 faststart，80 GB 级素材也避免二次重排。

---

## 四、快速开始

### 1. 获取代码与依赖

```powershell
git clone https://github.com/liangliangmax/videocut-studio.git
cd videocut-studio
git lfs install
git lfs pull
```

- 三个超 100 MiB 的文件（`deps/ffmpeg.exe`、`deps/ffprobe.exe`、`deps/libmpv-2.dll`）由 **Git LFS** 管理（见 `.gitattributes`）；如果不执行 `git lfs pull`，它们只是几百字节的指针文件，打包/预览会失败。
- 另外四个小 dll（`lua51.dll`、`vulkan-1.dll`、`libcrypto-3-x64.dll`、`libssl-3-x64.dll`）和 `deps/README.md` 是普通 Git 文件。
- 不想用 Git LFS 时，也可以手动把上述 7 个文件放进 `deps\`；`deps\README.md` 有各文件用途说明。

### 2. 源码运行（Windows，已实测）

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\python -m vcs.cli doctor    # 可选：环境自检
start.bat                                # 启动 GUI
```

- 源码运行优先从项目 `deps\` 找 `ffmpeg/ffprobe/libmpv`，不要求系统 PATH 里装 ffmpeg。
- `start.sh` 是 macOS/Linux 入口（`.venv/bin/python -u -m vcs.ui.app`）。
- 命令行可直接用 `.venv\Scripts\python -m vcs.cli ...` 或 `.venv\Scripts\vcs.exe ...`。

### 3. 打包 exe（Windows）

```powershell
build_exe.bat
# 或
.venv\Scripts\python tools\build_windows_exe.py
# 可选参数：--onefile（单文件）、--download（deps 缺 ffmpeg/ffprobe 时尝试下载）
```

脚本流程：

1. 校验 `deps\` 必需文件（缺文件会打印清单并中止；`--download` 只尝试补 ffmpeg/ffprobe）；
2. `.venv` 不存在则创建；已就绪则检测 `PySide6 / PyInstaller / mpv` 后跳过 pip（离线也能打包）；否则联网安装；
3. 清理 PATH 中 conda 项，强制 `VCS_FFMPEG / VCS_FFPROBE / VCS_LIBMPV` 指向 `deps\`；
4. 跑 `vcs doctor` 提示环境（不阻断）；
5. PyInstaller `--onedir --windowed --collect-all PySide6 --hidden-import mpv`（默认 onedir；单文件用 `--onefile`）；
6. 删除产物 `_internal` 里可能覆盖系统 ICU 的 `icuuc*.dll` / `icudt*.dll`；
7. `tools\copy_deps.py` 把 `deps\` 的 7 个依赖复制到产物目录，并实跑 `ffmpeg/ffprobe -version` 校验。

产物为 `dist\VideoCutStudio\`，**整个目录拷走**（不要只拷 exe）。当前构建约 1079 MiB；exe 未签名，首次运行 Windows 可能弹 SmartScreen。

---

## 五、界面速查

```
顶部：打开视频… | 文件名
预览：libmpv 画面（GPU 硬解，失败自动降级）
走带：⏮  ◀  ▶‖  ▶  ⏭ | 时间 | 倍速 | 音量 | 缩放 - + 适应 | ＋切点@光标
时间轴：刻度尺 / 缩略图带 / 关键帧 tick / 段块 / 切点 / 吸附预览 / 播放头 / 概览条
分段表：段 | 起 | 止 | 时长 | 吸附偏移 | 预计大小 | 状态/实际
控制行：输出目录 | 模式 | 留杜比母版→输出 MKV | 上限 GB | 超限补刀 | 覆盖已存在
操作行：[开始切割] [只切选中段] [清除切点] 进度条
右栏：日志 / 校验报告
```

快捷键与鼠标操作：

| 操作 | 作用 |
|---|---|
| 空格 | 播放/暂停 |
| `←` / `→` | 上一帧 / 下一帧（并暂停） |
| `Ctrl+O` / `Ctrl+Q` | 打开视频 / 退出 |
| `I` | 在播放位置打切点 |
| `B` | 鼠标停在时间轴上时，在鼠标位置打切点 |
| `O` | 在当前播放位置打切点（收尾点） |
| `Delete`（菜单快捷键） | 删除最靠后的切点 |
| 时间轴空白处双击 | 在该时刻加切点 |
| 右键点击切点 | 删除该切点 |
| 拖动切点 | 移动切点，实时显示吸附目标与偏差 |
| 拖动轴体 | 播放头跟手 scrub，预览实时跳转 |
| 点击刻度尺 | 跳转到该时刻 |
| 滚轮 | 以鼠标位置为锚缩放时间轴 |
| `Shift+滚轮` | 平移时间轴 |
| 鼠标在时间轴上停稳/点击后按「＋切点@光标」 | 在锚点打切点；从未停过则按播放位置打 |
| 分段表点击某行 | 预览跳到该段起点并滚动时间轴 |

补充：

- 分段表支持 Ctrl/Shift 多选，「只切选中段」只切选中的几段；只切部分段时自动走 partial 校验。
- 修改切点后旧的“实际大小”结果会被清空，重新切割后再填回。
- 「超限补刀」按字节均分而不是按时间均分；落点必须是真实关键帧，关键帧不够时不会强行拆。
- 界面「覆盖已存在」当前未接线（见“已知问题”）。

### 界面自动化/调试参数

```powershell
.venv\Scripts\python -m vcs.ui.app --file sample.mp4 --cuts 3,6,9 --out out --autocut
# --shot out.png：加载并渲染后保存窗口截图（旧环境曾崩溃，慎用）
# VCS_VERBOSE=1：把界面日志同步打印到 stdout
# VCS_DEBUG=1：每 10 秒把线程栈追加到 %USERPROFILE%\vcs-debug.log
```

---

## 六、命令行速查

```text
vcs doctor [文件] [-o 输出目录]         环境自检；给文件时体检编码/杜比/GOP/自动切点
vcs probe  <src> [--json]               流信息、HDR/Dolby Vision、容器杜比标记
vcs keys   <src> [--no-cache]           关键帧数量与 GOP 统计（首次建索引）
vcs plan   <src> --cuts 12,1:03,00:12:30.5 [--mode copy|precise] [--min-gap 0.5]
vcs cut    <src> --cuts ... [选项]
vcs verify <src> seg1.mp4 seg2.mp4 ...
vcs selftest [--dir D] [--minutes 0.5]  生成固定 GOP 的 HEVC 样例并跑通切/验
vcs gui    [--file F] [--cuts ...]
```

`vcs cut` 主要选项：

| 选项 | 含义 |
|---|---|
| `--cuts` | 逗号分隔切点，支持 `30`、`1:03`、`01:20:30.5` |
| `-o, --out` | 输出目录（默认与源同目录） |
| `--mode` | `copy`（默认，无损吸附）或 `precise`（未实现） |
| `--min-gap` | 吸附后过近切点合并阈值，默认 0.5s |
| `--naming` | 命名模板，默认 `{stem}_part{n}{ext}` |
| `--container` | 强制输出容器 `.mp4` / `.mkv`；默认保持源容器（杜比源默认 MP4 + 注入 `dvvC`） |
| `--no-dovi-inject` | 关闭 MP4/MOV/M4V 产物的 `dvvC` 注入 |
| `--only` | 只切指定段号（如 `1` 或 `1,3`），空间不足时分批出片 |
| `--overwrite` | 覆盖同名非空产物（默认跳过） |
| `--faststart` | MP4 系产物 moov 前置（会跳过 `dvvC` 注入） |
| `--force` | 空间不足也强行开切（可能留下残缺文件） |
| `--verify` | 切完立即校验，失败返回非 0 |

说明：`cut` 会在开切前按“所选段预计大小之和 × 1.03 + 64 MiB”检查输出盘空间；预计大小优先来自关键帧字节偏移，拿不到偏移时才按时长估算。`--only` 走 partial 校验，不比较“合计 vs 源”。

---

## 七、目录结构

```text
videocut-studio/
├── README.md                 # 本文件：最新状态与快速上手
├── docs/实现与打包.md         # 详细实现原理与历史实测记录（macOS 阶段）
├── pyproject.toml            # 包元数据、vcs / vcs-gui 入口
├── launcher.py               # PyInstaller 入口
├── start.bat / start.sh      # 源码启动 GUI
├── build_exe.bat             # Windows 一键打包
├── deps/                     # 外部依赖（3 个大文件 LFS + 4 个小 dll + README）
├── tools/
│   ├── build_windows_exe.py  # 校验 deps → venv → PyInstaller → 清理 ICU → copy_deps
│   ├── copy_deps.py          # 从 deps/ 复制并实跑校验外部依赖
│   └── fetch_deps.py         # 应急下载 ffmpeg/ffprobe 到 deps/
└── src/vcs/
    ├── ffproc.py             # ffmpeg/ffprobe 定位、子进程封装、进度解析
    ├── probe.py              # 媒体探测与指纹
    ├── index.py              # 关键帧索引 + 字节偏移 + 缓存
    ├── plan.py               # 切点吸附、分段、大小预估、超限补刀、容器规则
    ├── cut.py                # stream copy 切割、回退、dvvC 注入调用
    ├── mp4box.py             # MP4 box 解析与 dvvC/dvcC 注入（带自检还原）
    ├── verify.py             # 切后流/杜比/音轨/体积/时长/包数校验
    ├── cli.py                # probe / keys / plan / cut / verify / doctor / selftest / gui
    └── ui/
        ├── app.py            # 深色主题、入口、自动化参数、VCS_DEBUG
        ├── main_window.py    # 主窗口、切点规范化、缩略图批次队列、切割/校验调度
        ├── model.py          # Project 状态 + ScanWorker / CutWorker / VerifyWorker
        ├── mpv_widget.py     # libmpv 专属线程封装与降级
        └── timeline.py       # 自绘时间轴、视窗缩略图网格与交互
```

---

## 八、设计约束与踩过的坑（别改回去）

1. **切点必须始终升序去重**：`p.cuts` 与时间轴标记按同一顺序索引；任何新增路径都先过 `norm_cuts()`。乱序直接 `append/pop` 会导致删错、拖错、分段错乱。
2. **缩略图按视窗按需抽取**：不能用固定时间间隔铺满全片（放大后格子变稀、变空）；应按当前视窗与 nice step 计算网格，缺哪帧补哪帧，并在视窗变化后继续补抽。绘制必须 cover 裁切，缺失精准帧时先用最近帧半透明垫底。
3. **mpv 不碰 GUI 线程**：`MpvWidget` 用独立线程持有 mpv，命令走队列，属性在线程内轮询后再用 Signal 投回主线程；GUI 只读 `info` 字典。
4. **不要加 `WA_PaintOnScreen`**：否则 mpv 没画画面时 Qt 不擦背景，会显示脏帧存；判断预览是否在工作要看 `video_codec/current_vo`，不要用 `widget.grab()` 判断画面。
5. **Python 侧不要直接读/写 mpv 对象**：`MpvWidget.player` 恒为 `None` 是故意的；所有操作走 `load/seek/toggle/...` 队列接口。
6. **打包必须过滤 conda ICU**：conda 的 `icuuc.dll` 会覆盖 Qt6Core 依赖的系统版本，导致 `import QtCore` 失败；构建脚本已从 PATH 去掉 conda 并清理产物里的 `icuuc*.dll` / `icudt*.dll`。
7. **打包依赖只从 `deps\` 找**：构建时强制 `VCS_*` 指向 `deps\`；运行时按「环境变量 → exe 同目录 → 项目 `deps\` → vendor → PATH → 常见安装位置」定位。整个 `dist\VideoCutStudio` 拷走即可。
8. **默认不加 `+faststart`**：会把 moov 前移、重排 mdat，几十 GB 素材等于再写一遍；而且会让 `dvvC` 注入被安全跳过。
9. **`dvvC` 注入必须自检**：任何失败或自检读不回同一块 box，都按记录的原始 size 和 tail 整份还原，绝不留“看起来成功”的坏文件。
10. **校验分硬失败与软警告**：open-GOP 接缝重复少量帧/音频包是 copy 的固有现象，记为 `⚠`；只有丢帧/丢音轨/丢杜比/丢旋转/体积时长异常等才判失败。
11. **`vcs doctor` 的磁盘门槛**：默认要求输出盘 ≥20 GiB，空间不足会报缺；可在别处输出。

---

## 九、故障排查

| 现象 | 排查/解决 |
|---|---|
| clone 后 `ffmpeg.exe` 只有几百字节，打包报缺依赖 | 没拉 LFS：`git lfs install && git lfs pull` |
| 打包提示 `deps\` 缺少文件 | 把 7 个依赖放进 `deps\`；只缺 ffmpeg/ffprobe 可试 `--download` |
| 打包/启动报 `QtCore` 找不到入口 | 确认用 `build_exe.bat` / `tools\build_windows_exe.py` 构建，且产物里没有 conda 的 `icuuc*.dll`、`icudt*.dll` |
| 预览黑屏或“预览不可用” | 确认 `deps\libmpv-2.dll` 等 dll 完整；没有 libmpv 不影响扫描/切割；自动化请用 `vcs doctor` 看 libmpv 路径 |
| 打开文件扫描很久 | 首次要通读整个文件建关键帧索引；同目录 `.vcs_cache` 缓存命中后秒开 |
| 开始切割被“空间不足”拦住 | 无损切是整份复制，需求 ≈ 所选段预计和 ×1.03 + 64 MiB；换输出盘或清理空间 |
| `vcs doctor` 说输出盘可用不足 | 默认门槛 20 GiB；用 `-o` 指向空闲盘，或只是切小文件可直接在 GUI/CLI 指定输出目录 |
| 切完播放器显示横屏 | 用 `vcs verify` 或 ffprobe 对比源/产物 `Display Matrix`/rotate；两边一致说明是播放器不认（常见于 VLC + MKV），优先用 MP4 或 mpv/IINA |
| `verify` 报帧数/包数 ⚠ | 看详情是“重复”还是“丢失”；少量重复是 open-GOP 接缝，`丢失` 才是硬伤 |
| 要覆盖已有输出但 GUI 没反应 | GUI「覆盖已存在」当前未接线；用 CLI `--overwrite` 或先删旧文件 |
| `vcs doctor` 报缺 `MP4Box` | 那是可选外部工具（GPAC），当前切割不依赖它；忽略即可 |

---

## 十、验收标准（怎么算切对了）

对源和产物逐项检查：

- 编码/profile、分辨率、`pix_fmt` 与位深、色彩三要素（primaries/transfer/matrix/range）、帧率（±2%）一致；
- `Display Matrix` / rotate 一致；
- 每条音轨都在，codec/声道数/采样率一致；
- 杜比源：`DOVI configuration record` 还在，容器里有 `dvvC`（或 MKV 对应标记），profile 一致；
- 体积、时长守恒；视频帧数/音频包数不丢失（允许 open-GOP 接缝的少量重复警告）；
- 结论「内容无损，通过」。

`vcs cut --verify` / GUI 自动校验与 `vcs verify` 已把以上项目自动化。真实素材上平台前的最终确认（B站 杜比档识别、16 GB 口径、长时间播放兼容性）仍需上传后人工验证。
