# KTV 低配版

## 0.9.0

一套界面同时用于电脑、手机和安卓机顶盒（安卓 7 及以上，32 位和 64 位 ARM）。

- 电脑：双击 `启动声屿KTV.bat`，第一次会自动准备运行环境。
- 安卓：工程在 [android-tv](android-tv/README.md)，机顶盒请安装 `universal` 包。
- 播放：声音为主时钟，原唱和伴奏平滑切换；安卓端由 Media3 播放，支持升降调。契约见
  [docs/PLAYER_ENGINE_0_9_CONTRACT.md](docs/PLAYER_ENGINE_0_9_CONTRACT.md)。
- 歌词：下载后自动匹配，有逐字时间时平滑扫过。
- 界面：规范见 [docs/UI_DESIGN_0_9.md](docs/UI_DESIGN_0_9.md)。修改 `web/*.js` 后要运行
  `node tools/build-legacy.js`，更新给安卓 8 老网页内核用的兼容版。

已在安卓 8 电视模拟器和电脑浏览器上测试，尚未在真实机顶盒和手机上验证。麦克风混音尚未实现。

这是面向 2–4 GB 内存设备的 CPU 离线 KTV 音轨预处理原型。当前技术路线已经
确定：使用 sherpa-onnx 运行 Spleeter 2-stem FP16 小模型，并用 11 秒分块、
2 秒重叠交叉淡化，把峰值私有内存从约 1.49 GB 降到约 382 MB。

产品定位是**个人、本机、固定 `03` 房间**的 KTV 客户端，不做多房间或多客户端运营系统。完整边界见
[docs/PERSONAL_SINGLE_ROOM_SCOPE.md](docs/PERSONAL_SINGLE_ROOM_SCOPE.md)。

这里的“离线”是指歌曲进入本地曲库时预处理，不是播放时联网，也不是用户开始唱歌
后才实时跑模型。播放器只在已经缓存且严格等长的两条音轨之间切换：

```text
Bilibili DASH 音频 ─→ 临时 44.1 kHz 双声道 WAV ─→ Spleeter 分块预处理
                                                     ├─→ 00_original.m4a
                                                     ├─→ 01_accompaniment.m4a
                                                     └─→ 临时 vocals（校验后删除）
```

项目现状、实测数据、目录含义、已知问题和下一阶段任务都记录在
[PROJECT_HANDOFF.md](PROJECT_HANDOFF.md)。下一位开发者应先阅读该文档。

机顶盒的一体 Android TV 工程位于 [`android-tv/`](android-tv/README.md)。它把曲库、
B 站扫码/下载、歌词、分离和播放全部放在同一个 APK 内；Android 使用系统 MediaCodec
和 ARM sherpa-onnx C API，不依赖电脑或云服务器。

## 已实现

- BVID 或 Bilibili 视频 URL 解析
- Bilibili 实时视频搜索（匿名搜索使用 `buvid3=0` 兼容策略）
- WBI `player/playurl` 签名解析，并保留非 WBI 兼容回退
- 多 P 视频选择
- 本地 Cookie 扫码登录（Web 设置页 + CLI；host-only 二维码、校验后原子保存）
- 普通、杜比、FLAC DASH 音频表示发现与最高档自动选择
- H.264 优先的 DASH 视频选择、视频/音频缓存和备用地址重试
- 任意 FFmpeg 可读媒体统一解码
- Android TV 一体 APK 使用 MediaExtractor/MediaCodec 解码和 AAC/M4A 编码
- `arm64-v8a`、`armeabi-v7a` sherpa-onnx C API 分离，模型在 APK 进程内复用
- Spleeter FP16 CPU 分块分离
- 流式交叉淡化，不把整首歌曲载入 Python 内存
- 原唱、伴奏、人声三条临时 WAV 的采样点级长度校验，最终只保存原唱/伴奏两条 96 kbps AAC/M4A
- 每首歌生成可离线重建索引的 `manifest.json`，并保存本地封面和已选歌词 sidecar
- Android 外置 SSD 按卷 UUID 显式选择；断盘不回退，多盘曲库互相独立
- SQLite 曲库、导入任务和歌词选择持久化
- 导入任务的 phase / attempt / checkpoint 持久化、host 取消/重试、服务重启重新排队
- HTTP Range `.part` 续传、staging 校验发布，以及来源/build/asset 哈希追溯
- 曲库按每页 12 首显示，可切换最近添加、歌手分组和占用空间视图
- SQLite 持久化房间、队列、播放器状态、已唱历史、命令幂等和事件日志
- host / guest 服务端权限、短期二维码加入会话与 WebSocket 房间同步
- QQ音乐、网易云音乐、LRCLIB 三源歌词检索与匹配评分
- 逐行歌词，以及词源真实提供时的逐字时间戳解析
- 本地视频 + 原唱/伴奏双轨播放器、媒体 Range 请求和漂移校正

当前同时包含 Windows/Python 桌面版和 Android TV 一体 APK；两端复用固定 `03` 房间、
可恢复导入、曲库分页、真实存储和 Web 播放界面。多房间管理和多客户端运营不在产品范围；
仍待增强的是 build 启用/安全删除、磁盘清理治理、麦克风链路、升降调 DSP，以及后续可选的
Android Media3 原生播放内核。机顶盒实现与设备验收路线见
[docs/ANDROID_TV_APK_FEASIBILITY.md](docs/ANDROID_TV_APK_FEASIBILITY.md)。
外置 SSD 的选择、迁移、便携歌曲目录和卸载保留边界见
[docs/EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md](docs/EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md)。

## 声屿 KTV 界面原型

仓库现在包含一套可运行的 KTV 产品界面，覆盖发现、搜索、热榜、歌手、离线曲库、
处理任务、系统设置、已点队列和全屏演唱。它使用现有 Python 环境提供静态页面与
本地原型 API，不需要安装 Node.js：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab serve --open
```

默认地址为 `http://127.0.0.1:8765/`，个人使用无需开启局域网访问。旧版兼容能力如需让同一局域网内的
手机访问，可显式使用：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab serve --lan --open
```

`--lan` 会让服务监听当前电脑的局域网地址，但浏览器仍会打开本机主控。手机点歌时：

1. 电脑和手机必须连接同一 Wi-Fi；
2. Windows 首次询问防火墙时，允许 Python 在“专用网络”上通信；
3. 在电脑主控中打开“手机点歌”并扫码加入，不要手输 `/room/03`；二维码带有短期加入凭据。

`127.0.0.1` 只代表本机电脑，不能供手机访问。DHCP 网络下局域网 IP 可能随 Wi-Fi 重连而变更，服务每次启动会重新检测并写入二维码。

二维码 guest 是保留的兼容能力，并非个人版本的主路径。若主动使用它，手机应扫描二维码而不是直接访问
裸 `/room/03`；如果电脑有多个网卡，可明确指定手机应访问的地址：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab serve --host 0.0.0.0 --public-host 192.168.1.20
```

页面中的推荐/热榜数据仍用于产品展示；搜索页、BVID 读取、DASH 视频/音频缓存、
低内存音轨分离、SQLite 任务、歌词检索与本地媒体播放已经连接真实实现。保留的手机房间兼容模式
会直接进入搜索点歌台，以 guest session 点歌或撤回自己的待唱项；个人本机使用不依赖这条路径。
主控与手机的兼容同步优先经由持久化事件 WebSocket，连接中断才回退到短轮询。房间状态 API 与尚未完成项见
[docs/ROOM_STATE_0_5_IMPLEMENTATION.md](docs/ROOM_STATE_0_5_IMPLEMENTATION.md)。
导入任务的恢复语义、API 与仍未完成的版本管理边界见
[docs/IMPORT_JOB_0_6_IMPLEMENTATION.md](docs/IMPORT_JOB_0_6_IMPLEMENTATION.md)。

如需登录 Bilibili，请在本机主控打开 **设置 → B站片源 → 扫码登录**。二维码只会显示给本机
host 会话；用 Bilibili App 扫描并在手机确认后，系统会校验登录状态，再把 Cookie 原子写入
`.private/bilibili.cookies.txt`。服务不必重启，**之后新建的导入任务**会立即使用该账号本来有权访问的
音频/视频档位；已经开始下载的任务继续使用它启动时的认证状态。关闭或取消二维码弹窗会清除本次
临时二维码和待确认信息。实现/API 边界见
[docs/BILIBILI_WEB_QR_LOGIN_0_7_IMPLEMENTATION.md](docs/BILIBILI_WEB_QR_LOGIN_0_7_IMPLEMENTATION.md)。

搜索任意歌曲后，B站结果会与本地曲库合并展示。点击结果右侧导入按钮，可先检查
实际 DASH 档位，再选择是否缓存视频、生成 KTV 音轨，以及视频是否已经自带歌词。
任务在本地串行执行，避免低内存设备同时运行多个分离模型。

歌词策略遵循三个边界：

- 视频已有字幕/歌词时，可标记“视频已有歌词”，播放器默认不叠加外部歌词；
- 视频无歌词时，可从 QQ音乐、网易云音乐、LRCLIB 搜索并人工确认；
- 只有词源真的返回逐字时间戳才显示“逐字”，普通 LRC 不伪造逐字进度。

完整的产品信息架构、Bilibili 单一数据源、任务状态机、数据库、API、媒体包和
低配部署方案见
[docs/PRODUCT_AND_BACKEND_DESIGN.md](docs/PRODUCT_AND_BACKEND_DESIGN.md)。
界面原创舞台图与歌手肖像的来源、许可证和正式发布注意事项见
[docs/ASSET_ATTRIBUTION.md](docs/ASSET_ATTRIBUTION.md)。

## 快速开始

PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

仓库当前已经保留 Windows x64 最小运行库和 FP16 模型，默认位置为：

```text
.private/lightweight-separation/
├─ minimal-runtime/
│  ├─ sherpa-onnx-offline-source-separation.exe
│  ├─ onnxruntime.dll
│  └─ onnxruntime_providers_shared.dll
└─ models/sherpa-onnx-spleeter-2stems-fp16/
   ├─ accompaniment.fp16.onnx
   └─ vocals.fp16.onnx
```

这些资产共约 53.7 MiB。实际推理不需要 PyTorch、TensorFlow、CUDA、NumPy 或
SciPy。

## 生成本地媒体的 KTV 音轨

```powershell
.\.venv\Scripts\python.exe -m ktv_lab separate "D:\music\song.mp3" `
  --out "outputs\song"
```

默认参数就是当前确认过的低内存方案：

```text
threads=4（不超过本机 CPU 数）
chunk-seconds=11
overlap-seconds=2
provider=cpu
```

## 从 Bilibili 获取并处理

先查看可用音频档位：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab inspect BV1RH4y1h7An
```

下载最高档音频并生成 KTV 音轨：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab prepare BV1RH4y1h7An `
  --out "outputs\青花瓷"
```

同时缓存不超过 1080P 的 Bilibili DASH 视频（同档优先 H.264）：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab prepare BV1RH4y1h7An `
  --with-video --max-video-height 1080 `
  --out "outputs\青花瓷"
```

指定分 P、视频 ID 或音频 ID：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab prepare "https://www.bilibili.com/video/BV..." `
  --page 2 --with-video --video-id 80 --audio-id 30280
```

## 扫码登录

部分高音质表示只有登录后才会返回。登录凭据只保存在 `.private`：

推荐直接在运行中的本机界面进入 **设置 → B站片源 → 扫码登录**。这里会持续显示“等待扫码 / 已扫码，
等待手机确认 / 登录成功”等状态，不需要手动复制 Cookie，也不需要重启服务。

也保留下面的命令行方式，适合没有打开界面时使用：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab login
# 用哔哩哔哩 App 扫描生成的二维码并在手机确认
.\.venv\Scripts\python.exe -m ktv_lab login --poll
.\.venv\Scripts\python.exe -m ktv_lab login --status
```

`.private/bilibili.cookies.txt` 是账号凭据，不要上传、提交或发给其他人。需要强制
匿名检查或下载时使用 `--anonymous`。

登录不会绕过会员、地区、版权或内容本身的访问限制。导入时音频会在 Bilibili 实际返回的表示中优先
选择 FLAC、杜比和更高码率；视频会在设置的上限（默认 1080P）内选择最高档、同档优先 H.264。可在
**设置 → B站片源**把后续新导入的画质上限改为 720P 或 480P，适配更低配置的播放设备。

## 输出契约

曲库导入完成后的每个歌曲目录至少包含：

```text
source_video_<id>_<codec>.m4s  MV（有 MV 时，保持下载格式）
00_original.m4a       原唱模式播放（96 kbps AAC）
01_accompaniment.m4a  伴奏模式播放（96 kbps AAC）
cover.*               本地封面或离线 SVG 占位图
lyrics.json           已选择歌词（选择后生成）
manifest.json         来源、时长、相对路径、文件长度和 SHA-256
```

分离阶段的三条 WAV 固定为 44.1 kHz、双声道、16-bit PCM，并保证采样点数相同；三条
临时轨校验完成、两条播放 M4A 均可解码后，才移除 WAV、vocals 和下载源音频。切换时不要重新开始播放；应让目标音轨 seek 到当前
媒体时间，再做很短的增益交叉淡化。

已有 WAV 曲库可先预览、再明确迁移：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab compact-library-audio
.\.venv\Scripts\python.exe -m ktv_lab compact-library-audio --apply
```

迁移只编码原唱/伴奏两条最终 WAV；两条 M4A 和清单提交成功后移除 vocals 与重复源音频，
MV 保持原样。完整安全顺序见
[docs/SPACE_SAVING_AUDIO_0_7_4_IMPLEMENTATION.md](docs/SPACE_SAVING_AUDIO_0_7_4_IMPLEMENTATION.md)。

## 重要边界

- 这是轻量神经网络方案，不是“零模型”的中央抵消。
- 分离结果很适合低配 KTV，但不等同于唱片公司提供的原始伴奏母带。
- Windows 版继续使用验证过的 CLI；机顶盒 APK 已通过 Python `ctypes` 直接调用
  sherpa-onnx C API，并在多个分块和歌曲之间复用同一个模型会话。
- 只处理你有权访问和使用的内容，并遵守平台条款及版权要求。

第三方来源和许可说明见 [NOTICE.md](NOTICE.md)。
