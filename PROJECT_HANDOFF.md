# KTV 低配版：项目总览与交接文档

更新日期：2026-07-31
当前阶段：0.8.4；一体 Android TV APK 已加入外置 SSD 曲库、按卷独立索引、便携歌曲目录和断盘保护

## 下一阶段必读

外置 SSD 曲库的最终契约、便携目录、卸载保留行为和真机验收顺序见
[docs/EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md](docs/EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md)。
不要按挂载数组位置自动选盘，不要在当前盘缺失时偷偷回退内置存储，也不要把 SQLite、WAV、
vocals 或重复源音频放进最终歌曲目录。2026-07-31 已完成 45 项单元测试、800×360 浏览器回归和
0.8.4 APK 构建/签名检查；当时没有 ADB 设备或实体 SSD，真实插拔与卸载保留提示仍待机顶盒验收。

局域网手机点歌、主控会话、歌词滚动推进、真实存储信息和 MV 控件修正已在 0.7.3 落地；接手这些部分前请阅读
[docs/LAN_LYRICS_STORAGE_0_7_3_IMPLEMENTATION.md](docs/LAN_LYRICS_STORAGE_0_7_3_IMPLEMENTATION.md)：不要将 `127.0.0.1` 误解为手机地址；歌词必须按单侧滚动替换推进，不要恢复整组切换或静态存储占位数字。

机顶盒一体 APK 的当前结构、构建方式和设备验收顺序见
[docs/ANDROID_TV_APK_FEASIBILITY.md](docs/ANDROID_TV_APK_FEASIBILITY.md)。工程位于 `android-tv/`：
APK 内嵌现有 Python 后端和 Web 界面，音频改走 Android MediaCodec，分离通过 Python `ctypes`
直接调用 ARM sherpa-onnx C API；不要再恢复 Windows EXE、`cmd.exe` 或 Android/云端双后端方案。
2026-07-26 已从当前中文仓库路径实际完成 `assembleDebug`，并验证 universal APK 的 v2 签名、
zipalign、Android TV 清单、两种 ARM 原生库、双 ONNX 模型和内嵌 Web 资源。当前仅剩目标机顶盒上的
启动、扫码、下载、分离、切轨和性能实测，不能把“已构建”写成“已通过真机验收”。

曲库空间优先的最终音轨已在 0.7.4 落地：分离过程仍使用临时 WAV，但新导入最终保存 96 kbps AAC/M4A；现有曲库必须先用只读预览确认，再显式执行迁移，不能在代码升级时自动删改用户媒体。接手这部分前请阅读 [docs/SPACE_SAVING_AUDIO_0_7_4_IMPLEMENTATION.md](docs/SPACE_SAVING_AUDIO_0_7_4_IMPLEMENTATION.md)。不要恢复“音频总大小必须小于视频”的硬性规则，个人曲库只以节省空间与可播放性为准。
Android 0.8.3 已修复同步 MediaCodec 每取一个 AAC 包前重复等待输入缓冲区的问题，并加入
单轨 5% 进度及后台处理低功耗页面样式；修正前 243.275 秒真机音轨实测每条需 132–133 秒，
修正后的倍速仍须在设备重新连接后从 `EasyKtvMedia` 日志复核，不能把本地构建通过写成真机
性能验收通过。`android-tv/scripts/benchmark-aac.ps1` 会安装独立测试 APK，跑 60 秒同路径基准并
采集前后温度摘要。

手机横屏侧栏已改为“品牌固定、菜单区独立纵向滚动”。2026-07-26 在 800×360 视口实测菜单
可从 `scrollTop=0` 滑到 `156`，底部“任务/设置”完整露出且“设置”可正常进入；不要再把
`.side-nav` 本身恢复成无滚动的裁切容器。

本文件记录 0.4 媒体闭环、0.5 房间状态、0.6 导入可靠性与 0.7 Web Bilibili 扫码登录实现。继续开发成熟 KTV 能力前，请先阅读
[docs/NEXT_PHASE_MATURE_KTV_GAP_ANALYSIS.md](docs/NEXT_PHASE_MATURE_KTV_GAP_ANALYSIS.md)：
它按当前代码实际状态区分了真实后端、半实现和纯展示，并给出了房间同步、任务可靠性、
演唱音频、权限和商用合规的实施优先级。

本项目的产品边界已经收敛为**个人、本机、固定 `03` 房间**。继续开发前还必须阅读
[docs/PERSONAL_SINGLE_ROOM_SCOPE.md](docs/PERSONAL_SINGLE_ROOM_SCOPE.md)：不要新增多房间、多客户端运营、
设备角色或房间管理复杂度；现有扫码 guest 能力仅保留兼容，不再作为主路径。

接手房间相关工作前，必须再读
[docs/ROOM_STATE_0_5_IMPLEMENTATION.md](docs/ROOM_STATE_0_5_IMPLEMENTATION.md)：其中记录了已迁入
SQLite 的表、revision / command 幂等契约、二维码 guest session、WebSocket 事件格式，以及仍不能
误判为完成的边界。接手导入、曲库或任务工作前，必须再读
[docs/IMPORT_JOB_0_6_IMPLEMENTATION.md](docs/IMPORT_JOB_0_6_IMPLEMENTATION.md)：其中记录了 job/build/asset
schema、恢复语义、取消/重试 API、staging 发布规则和仍未完成的版本管理边界。

接手 Bilibili 登录、档位选择或导入认证工作前，必须读
[docs/BILIBILI_WEB_QR_LOGIN_0_7_IMPLEMENTATION.md](docs/BILIBILI_WEB_QR_LOGIN_0_7_IMPLEMENTATION.md)：Web
扫码的 host-only API、短期二维码清理、Cookie 原子校验/替换、导入任务的认证快照和画质上限都记录在此。

P0-C 的可靠性主干已经完成；下一优先级是版本启用/安全删除、磁盘清理治理，以及个人曲库的分组、
分页和搜索体验。不要重新把队列、播放器或任务状态写回内存，也不要把固定单房间产品扩展成房间平台。

本轮新增：

- SQLite 持久化 `rooms`、`queue_entries`、`player_state`、`room_events`、会话与 QR join token；
- 带 `revision` / `command_id` 的队列和播放器命令，冲突返回 `409 + snapshot`，弱网重试幂等；
- 本机 host cookie、短期二维码 guest session、guest/host 服务端权限检查；
- `/api/v1/rooms/{room_id}` snapshot / queue / player API 与 SQLite 事件日志 WebSocket；
- `job_details`、`job_attempts`、`source_versions`、`media_builds` 与 `media_assets` 的 SQLite 任务/构建追溯；
- 可恢复阶段、协作式取消、attempt 重试、重启重新排队、HTTP Range `.part` 续传与 staging 原子发布；
- 任务详情、重试和取消的 host-only API，以及任务页对应操作；
- 个人单房间范围已固化：Web API 只接受固定 `03`，既有扫码 guest 仅保留兼容；
- 曲库每页 12 首，支持最近添加、歌手分组、占用空间视图；曲库歌曲标题单独放大；
- `python -m ktv_lab serve` 启动完整的声屿 KTV 交互界面；
- Bilibili 实时搜索、WBI DASH 解析、H.264 优先视频缓存；
- 设置页可用 Bilibili App 扫码登录；二维码仅 host 可见，成功后校验并原子保存 Cookie，取消/过期会清除短期登录文件；
- 服务启动后完成扫码的后续导入任务会自动使用新登录态；视频上限 1080P / 720P / 480P 会实际传入新导入任务；
- SQLite 曲库、串行导入任务、任务轮询和可 seek 的媒体 Range 响应；
- QQ音乐、网易云音乐、LRCLIB 歌词搜索、人工选择和同步显示；
- 本地静音视频 + 原唱/伴奏双轨播放与漂移校正；
- `docs/PRODUCT_AND_BACKEND_DESIGN.md` 中的正式数据库、任务状态机、房间事件和播放器设计。

## 1. 一句话结论

低配版采用 **sherpa-onnx + Spleeter 2-stem FP16 + 11 秒分块/2 秒重叠**。
歌曲下载到曲库时在 CPU 上预处理，播放器运行时只切换已经生成的原唱和伴奏音轨。

传统中央抵消、频段抵消、STFT 声像掩码、REPET-SIM 和混合 DSP 已经实测淘汰。
它们不能可靠地区分与人声同声像、同时频的乐器，会出现“人声没下去”和“伴奏也被
吃掉”同时存在的问题。它们不再是本项目的备用主线路。

商业 KTV 的高质量伴奏可能来自发行方/制作方的独立 stems、官方伴奏母带或重新制作，
并不意味着歌手必须再把整首歌“录一遍伴奏”。从普通发行版的最终立体声混音倒推独立
音轨本来就是欠定问题；没有独立母带时，现代产品通常仍需要源分离模型。

## 2. 已确认的产品约束

| 项目 | 当前决定 |
|---|---|
| 目标设备 | 2–4 GB 内存机顶盒、低配主机，后续考虑 Android 手机 |
| 推理设备 | CPU；低配版不依赖 GPU |
| 处理时机 | 下载入库后预处理，不在演唱时实时分离 |
| 可接受等待 | 一首约 3 分钟歌曲在 1 分钟内处理完可接受 |
| 默认模型 | Spleeter 2-stem FP16 ONNX |
| 默认分块 | 11 秒 |
| 相邻重叠 | 2 秒，`sin²/cos²` 交叉淡化 |
| 默认线程 | 最多 4 线程 |
| 播放切换 | `original` 与 `accompaniment` 使用同一时间轴 |
| 高配版 | 另行使用更大模型/GPU，不与本项目混在一起 |

## 3. 当前流水线

```text
用户输入 BVID/URL
      │
      ▼
Bilibili view API ─→ cid、标题、分 P、时长
      │
      ▼
playurl API ─→ DASH 视频 + regular / Dolby / FLAC DASH 音频列表
      │
      ▼
视频：不超过高度上限，同档优先 H.264，可选缓存
音频：选定最高档，带 Referer 和本地 Cookie 下载 M4S
      │
      ▼
FFmpeg ─→ 临时 44.1 kHz / stereo / PCM16 原唱 WAV
      │
      ├──────────────────────────→ 00_original.wav（临时）
      │
      ▼
11 秒窗口、9 秒步长 ─→ Spleeter FP16 CPU
      │
      ├─→ 分块 accompaniment ─┐
      └─→ 分块 vocals ────────┤ 流式交叉淡化并校准长度
                               ├─→ 01_accompaniment.wav（临时）
                               └─→ 02_vocals.wav（临时）
                                        │
                                        ▼
                              96 kbps AAC/M4A 最终入库
                               ├─→ 00_original.m4a
                               └─→ 01_accompaniment.m4a

                         vocals WAV 与下载源音频在校验后删除
```

播放器不调用模型。它只读取清单，在同一媒体时间点切换：

```text
原唱模式: 00_original.m4a
伴奏模式: 01_accompaniment.m4a
```

切换建议：先让目标音轨 seek 到当前时间并完成预缓冲，再在 50–150 ms 内交叉淡化，
避免爆音和时间跳变。

## 4. 代码与目录

```text
KTV_低配版/
├─ ktv_lab/
│  ├─ auth.py          Bilibili 扫码登录和 Cookie 校验
│  ├─ bilibili.py      搜索、BVID、WBI playurl、DASH 选择和 CDN 下载
│  ├─ audio.py         FFmpeg 规范化解码、WAV 检查与 AAC/M4A 最终编码
│  ├─ separation.py    模型资产发现、分块推理、流式拼接、清单生成
│  ├─ catalog.py       SQLite 歌曲、任务和歌词持久化
│  ├─ compaction.py    已入库 WAV 的预览/显式 AAC 迁移
│  ├─ importer.py      串行 B站下载与音轨生成任务
│  ├─ lyrics.py        三源歌词搜索、评分、逐行/逐字解析
│  ├─ webapp.py        本地 API、媒体 Range 与静态页面服务
│  ├─ cli.py           prepare/separate/inspect/login/compact-library-audio 命令
│  └─ __main__.py      `python -m ktv_lab` 入口
├─ tests/
│  └─ test_core.py     BVID、音频选择、分块和拼接单元测试
├─ .private/           登录凭据、模型、Windows 运行库；禁止提交
├─ outputs/
│  └─ 轻量模型_Spleeter_FP16/
│     ├─ 青花瓷_60-120s/
│     ├─ 卓玛_60-120s/
│     └─ 测试报告.md
├─ README.md           使用说明
├─ PROJECT_HANDOFF.md  本文档
├─ NOTICE.md           第三方来源与许可
└─ pyproject.toml      Python 包与最小依赖
```

旧的 `dsp.py`、六算法比较入口、传统 DSP 测试、IDE 配置、构建缓存和旧试听目录已经
移除。它们被送入 Windows 回收站，没有不可恢复地擦除。

## 5. 命令接口

### 5.1 环境与测试

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

项目运行依赖只有：

- `imageio-ffmpeg`：附带 FFmpeg，用于媒体解码
- `qrcode` SVG 工厂：生成 Bilibili 登录和手机点歌二维码，不依赖 Pillow

模型推理由本地 exe + ONNX Runtime 完成。Python 不需要 NumPy、SciPy、PyTorch、
TensorFlow 或 CUDA。

### 5.2 查看 Bilibili 音频资源

```powershell
.\.venv\Scripts\python.exe -m ktv_lab inspect BV1RH4y1h7An
.\.venv\Scripts\python.exe -m ktv_lab inspect BV1Em4y157BG --json
```

`public_dict()` 和 JSON 输出不会包含 CDN 签名 URL，也不会包含 Cookie。

### 5.3 从 Bilibili 直接生成 KTV 音轨

```powershell
.\.venv\Scripts\python.exe -m ktv_lab prepare BV1RH4y1h7An `
  --out "outputs\青花瓷"
```

可选参数：

```text
--page N
--audio-id ID
--anonymous
--cookie-file PATH
--threads N
--chunk-seconds N
--overlap-seconds N
--assets-dir PATH
--out PATH
```

### 5.4 分离本地媒体

```powershell
.\.venv\Scripts\python.exe -m ktv_lab separate "D:\music\song.flac" `
  --out "outputs\song"
```

输入可以是 FFmpeg 能读取的音频或视频。无论输入是什么格式，模型前都会统一成
44.1 kHz、双声道、16-bit PCM。

### 5.5 登录

优先在本机 Web 界面 **设置 → B站片源 → 扫码登录** 完成授权。二维码、轮询和取消都由 host-only
API 管理，成功后无需重启服务；后续新导入任务会在启动时读取已验证的 Cookie。

命令行兼容入口：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab login
.\.venv\Scripts\python.exe -m ktv_lab login --poll
.\.venv\Scripts\python.exe -m ktv_lab login --status
```

Cookie 路径：`.private/bilibili.cookies.txt`。它相当于登录凭据，禁止共享；二维码 key、登录 URL、
Cookie 和 CDN 签名 URL 都不得出现在 API、前端、日志或文档示例中。

## 6. 每首歌的输出数据契约

```text
song/
├─ source_video_<id>_*.m4s  MV（存在时，保持下载格式）
├─ 00_original.m4a        原唱播放轨（96 kbps AAC）
├─ 01_accompaniment.m4a   伴奏播放轨（96 kbps AAC）
├─ cover.*                本地封面或离线 SVG 占位图
├─ lyrics.json            已选歌词（选择后生成）
└─ manifest.json          来源、相对路径、长度与 SHA-256
```

`source_audio_*`、`02_vocals.*` 和 PCM WAV 都是处理期临时文件，不属于 0.8.4 便携曲库契约。
0.7.4 曾把 vocals M4A 和下载源音频保留在最终目录；该旧约定已被外置 SSD 空间优先方案取代。

分离阶段的三个临时 WAV 必须同时满足：

- 44,100 Hz
- 2 声道
- 16-bit PCM
- 相同帧数
- 相同时间零点

模型的命令行输出在 60 秒样本上比输入少 1,003 个采样点，约 22.7 ms。当前实现把
缺少的伴奏尾部补为原始混音，把人声尾部补零，然后再次核验三轨长度。这是明确的
兼容处理，不能删掉。

`manifest.json` 是播放器和后续服务之间的正式接口。不要让播放器依赖目录扫描或
中文显示名猜测音轨用途。

## 7. 模型与运行资产

当前 Windows 验证资产：

| 文件 | 字节数 | SHA-256 |
|---|---:|---|
| `onnxruntime.dll` | 16,720,384 | `f4dcddcbe283c19a5046340460c23f64869132a299904d3b62ec5c353f5b56ed` |
| `onnxruntime_providers_shared.dll` | 10,752 | `92cee8b204ef376f3f5f52be94d3dc620e099aa3aeb8c5e2d17b455d6b912ef4` |
| `sherpa-onnx-offline-source-separation.exe` | 232,448 | `bbd571470f21f4cbbb1527c1cfdae276f272982f772b09d053c1ea8e2ce784bc` |
| `accompaniment.fp16.onnx` | 19,681,024 | `d14cea55793cc531a5875f5f4da08207d1c5ab9292e8e0099a104eecb014fcc0` |
| `vocals.fp16.onnx` | 19,681,017 | `24cef84aedcd1fe87c0b743ef3370ad34dc1fabf6c9014d6128a75a538c7b668` |

总计约 53.7 MiB。Windows 运行库来自 sherpa-onnx v1.13.4 x64 预编译包，模型来自
官方 `source-separation-models` 中的
`sherpa-onnx-spleeter-2stems-fp16`。

官方资料：

- [sherpa-onnx source separation models](https://k2-fsa.github.io/sherpa/onnx/source-separation/models.html)
- [sherpa-onnx C API source separation](https://k2-fsa.github.io/sherpa/onnx/c-api/html/source_separation.html)
- [sherpa-onnx Android build](https://k2-fsa.github.io/sherpa/onnx/android/build-sherpa-onnx.html)
- [Deezer Spleeter](https://github.com/deezer/spleeter)

## 8. 分块算法细节

默认参数：

```text
sample_rate = 44100
chunk = 11 seconds = 485100 frames
overlap = 2 seconds = 88200 frames
hop = 9 seconds = 396900 frames
```

60 秒输入的窗口起点为：

```text
0, 9, 18, 27, 36, 45, 54 秒
```

最后一块可以短于 11 秒。如果新窗口只剩下前一窗口已经覆盖的重叠区，则不再重复
处理。拼接器始终只在内存中保留当前分块和待写尾部，不会把整首歌曲加载到 Python
数组。

重叠区权重：

```text
old_weight = cos²(πt/2)
new_weight = sin²(πt/2)
old_weight + new_weight = 1
```

这对高度相关的相邻估计不会产生 `+3 dB` 增益。最终 PCM 做 16-bit 安全限幅。

## 9. 实测结果

输入：两首歌各约 60 秒，44.1 kHz、双声道、16-bit PCM，4 CPU 线程。

| 歌曲 | 模式 | 墙钟耗时 | 模型内部耗时 | 峰值工作集 | 峰值私有内存 |
|---|---:|---:|---:|---:|---:|
| 青花瓷 | 整段 | 3.902 s | 3.179 s | 1109.3 MiB | 1487.4 MiB |
| 青花瓷 | 11 s 分块 | 6.506 s | 3.752 s | 370.2 MiB | 382.4 MiB |
| 卓玛 | 整段 | 3.823 s | 3.159 s | 1108.9 MiB | 1487.4 MiB |
| 卓玛 | 11 s 分块 | 6.496 s | 3.720 s | 369.7 MiB | 381.9 MiB |

同一 11 秒块的线程测试：

| 线程 | 模型耗时 | 峰值私有内存 |
|---:|---:|---:|
| 1 | 0.721 s | 379.9 MiB |
| 2 | 0.633 s | 381.1 MiB |
| 4 | 0.546 s | 382.4 MiB |

结论：内存主要来自模型和固定中间张量，不是线程数。4 线程更快，内存只增加约
2.5 MiB。

正式 CLI 又做过一次完整 60 秒端到端验证，总耗时 14.28 秒、RTF 0.238。它与
原始实验的差异主要来自每块重新启动进程、模型加载、系统缓存/安全扫描和 FFmpeg/
拼接开销。当前机器上观察到的 60 秒总耗时范围是 6.5–14.3 秒，线性估算 3 分钟约
20–43 秒，仍在当前 1 分钟目标内，但不能把 PC 数据直接承诺给所有机顶盒。

sherpa-onnx 官方给出的 RK3588 Cortex-A76 Spleeter FP16 RTF 为：1/2/3/4 线程
约 0.258/0.176/0.138/0.127。正式嵌入式版复用 C API 会话后，应再在目标 SoC 上
测量模型、温控降频和完整流水线，而不是只引用官方数字。

正式实现与保留的青花瓷分块样本逐采样比较：相对误差约 `-72 dB`，最大 PCM 差值
`8/32768`，属于交叉淡化浮点舍入级差异。

## 10. 两个确认样本

### 青花瓷

- BVID：`BV1RH4y1h7An`
- 标题：周杰伦《青花瓷》MV (CD音轨)
- 时长：244 秒
- 2026-07-25 登录状态下最高返回：regular AAC，ID `30280`，约 222.4 kbps

### 卓玛

- BVID：`BV1Em4y157BG`
- 标题：【Hi-Res无损音质】亚东《卓玛》无损音质经典歌曲完整版
- 时长：289 秒
- 2026-07-25 登录状态下最高返回：regular AAC，ID `30280`，约 226.6 kbps

注意：第二个视频标题写有“Hi-Res”，但当次登录 API 实际没有返回 FLAC/Dolby
表示。程序应相信 `playurl` 返回的真实流信息，不能根据标题推断无损。

已保留的试听样本：

```text
outputs/轻量模型_Spleeter_FP16/青花瓷_60-120s/
outputs/轻量模型_Spleeter_FP16/卓玛_60-120s/
```

每个目录含原音、整段高内存结果、分块低内存结果和播放列表。保留它们是为了下一阶段
做回归试听，不能把它们误当自动化训练集或公开分发素材。

### 0.4 Web 入库闭环验收

2026-07-25 通过 `/api/imports` 对 `BV1r7411p7R4` 做了实际端到端入库：

- 242 秒，1080P H.264 视频 `35,587,747` 字节；
- DASH AAC 音频 `6,300,099` 字节；
- 原唱、伴奏、人声均为 44.1 kHz / stereo / PCM16；
- 三条 WAV 均为 `10,681,844` 帧，采样点严格等长；
- 视频、原唱和伴奏的 HTTP Range 请求均返回 `206`；
- 任务持久化为 `completed / 100%`；
- 外部歌词保存了 LRCLIB 提供的真实逐字时间戳，共 44 行；该视频同时标记为自带歌词，
  因而播放器默认显示视频歌词，用户可手动开启外部逐字歌词。

## 11. Windows 中文路径兼容

当前 sherpa-onnx Windows 预编译 CLI 不能可靠接收中文路径。项目路径本身包含中文，
所以 `separation.py` 会：

1. 在最近的可写纯 ASCII 上级目录创建一个随机 NTFS junction；
2. 让模型通过该别名读取运行库、模型和临时分块；
3. 完成后验证它确实是 reparse point；
4. 只删除 junction 本身，再删除 `.private` 内的本次临时工作目录。

模型程序从不直接接收中文输入/输出路径。Python 负责 Unicode 文件名与最终写入。
端到端验证后没有遗留 `.ktv-separator-*` 别名。

Android/C++ 版不应复制这套 Windows workaround；使用应用私有 ASCII 路径即可。

## 12. 下一位开发者的优先任务

### 0.8 已完成：APK 内可部署分离引擎

1. `android-tv/` 已取得官方 sherpa-onnx v1.13.4 的 `arm64-v8a`、`armeabi-v7a`
   `libonnxruntime.so` 和 `libsherpa-onnx-c-api.so`。
2. `ktv_lab/android_separator.py` 通过 `ctypes` 直接调用 source-separation C API。
3. `SherpaOnnxOfflineSourceSeparation` 按模型路径和线程数缓存，所有分块和连续歌曲复用会话。
4. Android 继续复用 11 s/2 s、尾部补齐、等长校验和交叉淡化规则。
5. Android 使用 MediaCodec 解码和 AAC/M4A 收尾，不打包 Windows EXE、DLL、`cmd.exe`
   或整个 `.venv`。

下一步不是重写分离器，而是在 2 GB、4 GB 真实设备上测峰值 RSS、RTF、温控降频和
连续处理多首歌。APK 内嵌的是经过筛选的 `ktv_lab` Python 源码和 Chaquopy 运行时，
这是当前单 APK 决策的一部分。

### P0：完成媒体资源包

当前 `prepare` 已能下载 DASH 音频，并可用 `--with-video` 缓存选定的视频表示。
下一步应把这些文件收束成正式媒体资源包：

1. 为视频缓存增加哈希、长度和来源校验；
2. 保证原唱、伴奏采用相同采样率、编码器延迟和时长；
3. 固化“一个视频 + 两个外部音频”的首版资源格式；
4. 最终清单写入视频、封面、标题、歌词和两条播放音轨；
5. 播放前执行整包完整性校验，并提供可恢复的单阶段重试。

建议先用一个视频文件加两个独立音频文件，播放器实现更直观；稳定后再评估是否 mux
成多音轨 MP4/MKV。

### P1：可选的原生播放器加固

0.8 首版 APK 复用当前 WebView 视频 + 双音轨播放器和持续漂移校正。目标盒子若出现
WebView 解码、音频焦点或长时间同步问题，再迁移到 Media3/ExoPlayer：

- 视频时间轴作为主时钟；
- 原唱和伴奏预先打开；
- 切换前把目标轨 seek 到主时钟位置；
- 短交叉淡化；
- 记录设备实际音频输出延迟；
- 快进、暂停、恢复后重新对齐。

不要同时让两套独立播放器自由运行很久，否则时钟漂移会逐渐累积。

### P0-C 后续：曲库版本与磁盘治理

0.6 已记录下载、解码、分离、校验和发布阶段，支持 `.part` Range 续传、取消、重试、重启恢复、
asset 哈希及 staging 发布。剩余工作是：

- 让用户启用、保留、删除具体 build，而不是只删除整首歌；
- 删除前保护正在播放和被其他 build 引用的媒体；
- 统计真实磁盘占用，按可解释策略清理 staging、失败物和过期版本；
- 为模型升级和不同 BVID/CID/音频档位安全重建，补 build 选择 UI；
- 将 worker 独立出 Web 服务进程，并添加退避、日志和监控。

### P1：质量策略

资源优先级建议：

1. 合法获得的官方伴奏/独立 stems；
2. 已验证质量的现成 KTV 双音轨资源；
3. 当前 Spleeter FP16 本地生成；
4. 分离失败则只提供原唱，不回退到传统中央抵消。

可用人声轨做离线质量检测，但不要仅凭 RMS 自动判断“好不好”；最终仍需一组人工
回归歌单，覆盖男声、女声、合唱、和声、强混响、说唱、现场版和左右偏置人声。

### P2：继续增强歌词与点歌 UI

- 增加歌词人工偏移校正、缓存失效策略和更多合法词源；
- 建立歌曲、歌手、拼音、热度索引；
- 遥控器焦点导航；
- 已下载/处理中/失败状态；
- 原唱/伴奏按钮、升降调、速度和麦克风混音。

升降调与变速应放在播放器 DSP 层，不要重新跑分离模型。

## 13. 已知限制和风险

- Spleeter 是轻量模型，复杂和声、混响、现场录音仍可能泄漏人声或损失乐器。
- 382 MB 是当前 Windows x64 分块测试的峰值私有内存，不是所有 ABI/SoC 的保证。
- Windows 桌面版当前每个分块仍启动一次 CLI；Android 版直接调用 C API 并复用模型。
- 分离过程使用 PCM WAV 方便校验，但 0.7.4 起曲库最终输出为 96 kbps AAC/M4A；旧 WAV 曲库需显式迁移，不能在升级时自动删除。
- Bilibili CDN 地址有时效，Cookie 会过期，部分内容还受区域、会员和版权限制。
- 当前适配器会保留 `.part` 并用 HTTP Range 尝试续传；完整资产已记录哈希/长度/格式，但仍缺
  全量校验扫描、磁盘配额和下载退避策略。
- 当前已有真实搜索/导入、SQLite、视频 + 双音轨 Web 播放和三源歌词；逐字歌词只在
  词源提供真实逐字标签时可用。固定单房间状态和任务断点续传已实现核心路径；历史多端兼容代码
  不再扩展；Android WebView 播放壳已实现，Media3 原生内核和麦克风链路尚未实现。
- 当前没有独立伴奏 ground truth，试听认可不等于客观 SDR/SIR 指标。

## 14. 安全与版权

- `.private` 和 `outputs` 已加入 `.gitignore`。
- 不要在日志、清单、异常上报中写 CDN 签名 URL、Cookie 或二维码登录状态文件。
- Cookie 只应保存在应用私有目录，并支持用户主动退出/清除。
- Bilibili 解析实现不等于获得内容再分发授权；只处理有权访问和使用的内容。
- 在发布软件前复核 sherpa-onnx、ONNX Runtime、Spleeter、FFmpeg、Listen1 以及模型
  文件的许可和 notice 要求。

## 15. 交接验收清单

下一位开发者开始前可以依次执行：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m ktv_lab --help
.\.venv\Scripts\python.exe -m ktv_lab login --status
.\.venv\Scripts\python.exe -m ktv_lab inspect BV1RH4y1h7An
```

需要重新做端到端回归时：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab separate `
  "outputs\轻量模型_Spleeter_FP16\青花瓷_60-120s\00_原始音频.wav" `
  --out "outputs\regression"
```

验收点：

- 命令退出码为 0；
- 没有遗留 `.ktv-separator-*` junction；
- 三条 WAV 参数和帧数完全一致；
- `manifest.json` 可按 UTF-8 正常解析；
- 伴奏主观试听没有新增拼接爆音；
- 完成后可删除 `outputs/regression`。
