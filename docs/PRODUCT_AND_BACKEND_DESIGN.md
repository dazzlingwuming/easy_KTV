# 声屿 KTV：产品与后端设计

> 版本：0.6 功能原型  
> 范围：个人、本机、固定 `03` 房间 KTV；媒体来源仅限 Bilibili，播放前在本地完成缓存和伴奏预处理。
>
> 0.5 更新：本文的房间架构、并发规则和 `/api/v1` 草案已完成最小实现（固定 `03` 房间）。
> 实际 schema、权限、命令和 WebSocket 契约以
> [ROOM_STATE_0_5_IMPLEMENTATION.md](ROOM_STATE_0_5_IMPLEMENTATION.md) 为准。0.6 已完成任务恢复、
> Range 续传、staging 发布和 build/asset 追溯主干，详见
> [IMPORT_JOB_0_6_IMPLEMENTATION.md](IMPORT_JOB_0_6_IMPLEMENTATION.md)；版本启用/安全删除和 Android
> 原生化仍是后续工作。
>
> 产品范围以 [PERSONAL_SINGLE_ROOM_SCOPE.md](PERSONAL_SINGLE_ROOM_SCOPE.md) 为准：不新增多房间、
> 多客户端运营或设备角色管理；既有 QR guest 能力仅保留兼容。

## 1. 产品结论

这套产品不应被设计成“一个带搜索框的视频播放器”，而应由四个彼此解耦的体验面组成：

1. **点歌大厅**：搜索、推荐、歌手、榜单、本地曲库和歌曲详情。
2. **演唱屏**：视频、歌词、当前演唱者、下一首提示、原唱/伴奏、升降调和切歌。
3. **已点队列**：个人待唱、删除、重唱、未就绪状态与播放顺序。
4. **曲库后台**：B 站片源解析、下载、音轨分离、校验、缓存和失败重试。

“点歌”与“入库”必须分开。用户把歌曲加入已点队列时，如果本地已有严格校验过的资源，就可以立即排队；如果没有，应明确显示“处理中”和预计等待时间，不能让播放屏在轮到该歌曲时才开始跑模型。

## 2. 开源系统带来的设计取舍

参考的公开项目：

- [PiKaraoke](https://github.com/vicwomg/pikaraoke)：全屏播放器、本地 Web 点歌端、扫码加入、队列管理、升降调和低配设备部署。
- [KaraokeTube](https://github.com/bryce-hoehn/KaraokeTube)：电视主屏与多手机点歌端分离，浏览器作为统一显示层。
- [karaoke-for-jellyfin](https://github.com/johnpc/karaoke-for-jellyfin)：点歌端、电视端和管理端三端分离，队列确认、下一首倒计时和管理员控制。
- [bilibili-API-collect 搜索文档](https://github.com/SocialSisterYi/bilibili-API-collect/blob/master/docs/search/search_request.md)：Web 搜索的 WBI 签名、Cookie、分页和结果字段。
- [yt-dlp Bilibili 提取器](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/bilibili.py)：BVID/CID、WBI playurl、DASH 表示、字幕和登录态的工程化处理方式。

本项目吸收它们的交互和系统分层，不复制 YouTube/Jellyfin 数据层。数据适配器只有 Bilibili 一个实现，所有媒体资产最终都必须带上 BVID、CID 和选中的 DASH 表示 ID。

## 3. 信息架构

### 3.1 电视 / 触控主屏

| 页面 | 主要任务 | 关键状态 |
| --- | --- | --- |
| 发现 | 快速找到适合当晚的歌 | 推荐、分类、当前房间 |
| 搜索 | 本地优先，必要时导入 B 站 | 可立即唱 / 需处理 |
| 热榜 | 降低选歌成本 | 房间热唱、周榜/月榜 |
| 歌手 | 按歌手和拼音首字母找歌 | 热门歌手、歌曲数 |
| 曲库 | 管理个人已缓存媒体 | 歌手分组、分页、完整性、占用空间、最近添加 |
| 任务 | 管理入库流水线 | 下载、解码、分离、发布 |
| 设置 | 声音、片源、性能、设备 | 本地登录、低配策略 |
| 全屏演唱 | 唱歌时的唯一焦点 | 歌词、模式、进度、下一首 |

### 3.2 保留的手机点歌兼容模式（非主路径）

个人版本的默认入口是本机主控，不需要手机端。既有手机页只作为兼容能力保留，若用户主动使用，
只保留：

- 搜索和分类；
- 歌曲详情与点唱人昵称；
- 自己点的歌曲及顺序；
- 当前歌曲、下一首和等待时间；
- 房主授权后才能优先或删除其他人的歌曲。

### 3.3 本机权限边界

默认仅本机 host 使用。既有 guest / display / worker schema 是兼容历史，不应扩展为设备管理系统：

- `host`：唯一的默认本机操作者，管理曲库、队列、播放和任务；
- `guest`：仅为保留的 QR 兼容模式服务，不是新功能入口；
- `display` / `worker`：保留 schema 值，不接入实际设备，也不新增管理 UI。

## 4. 总体架构

```text
┌─────────────────────────── 局域网 ───────────────────────────┐
│                                                             │
│  手机点歌 PWA ─┐                                            │
│  电视/触控 UI ─┼─ HTTP API + WebSocket ─→ Room Service       │
│  管理页面 ─────┘                        ├─ Queue / Player 状态 │
│                                        ├─ Catalog / Search   │
│                                        └─ Device Sessions    │
│                                                   │         │
│                      ┌────────────────────────────┼──────┐  │
│                      ▼                            ▼      ▼  │
│                SQLite 元数据             Media Worker  Player│
│                + 事件日志                ├─ B站适配器  ├─ 视频 │
│                                          ├─ FFmpeg    ├─ 原唱 │
│                                          ├─ Spleeter  └─ 伴奏 │
│                                          └─ 校验发布          │
│                                               │              │
│                                               ▼              │
│                                      本地媒体目录 / 缓存      │
└─────────────────────────────────────────────────────────────┘
```

### 4.1 原型与正式版的边界

当前 `ktv_lab.webapp` 已将产品验证推进到可运行闭环：

- SQLite 持久化歌曲、导入任务和用户确认的歌词；
- 单工作线程串行执行 B站解析、DASH 下载和低内存分离；
- 页面轮询任务状态，并在完成后加载本地视频与双音轨；
- HTTP Range 响应支持媒体按需读取与 seek；
- 固定 `03` 房间的队列、播放器、历史、revision、session 和事件已持久化到 SQLite；
- WebSocket 事件同步已接入，轮询仅作断线回退。
- 导入任务已持久化来源、phase、checkpoint、attempt、build 和 asset；支持 Range `.part` 续传、
  host 取消/重试、服务启动重新排队与 staging 校验发布。

正式部署仍应继续补齐：

- 独立进程媒体 Worker、退避和生产级崩溃恢复；
- build 的启用/回滚/安全删除、播放保护和磁盘治理；
- 全库核验、结构化诊断、备份与恢复；
- 主机、点歌端和播放屏的设备令牌。

现有 B 站下载、FFmpeg 解码和 Spleeter 分离代码继续复用，不应在 UI 请求线程里直接执行。

## 5. Bilibili 单一数据源设计

社区接口不是稳定的官方开放 API，必须把它放在独立适配器后面，避免字段或签名变化扩散到整个系统。

### 5.1 搜索

生产搜索流程：

1. 客户端请求本地 `/api/v1/search?q=...`。
2. 服务端先查 SQLite 的标题、歌手、别名和拼音索引。
3. 本地结果不足时，再由 Bilibili Adapter 调用视频分类搜索；匿名请求使用
   `buvid3=0` 兼容 B站当前的 412 校验。
4. WBI 签名用于 `player/wbi/playurl`；所有请求都由服务端发起，浏览器不接触
   Cookie、签名密钥或 CDN 地址。
5. 返回结果分成“本地可唱”和“来自 B 站、需要处理”两组。

搜索排序不能只看 B 站综合排名。KTV 候选分数建议为：

```text
score =
  0.35 * 标题/歌手匹配
+ 0.20 * 官方 MV / CD 音轨可信度
+ 0.15 * 时长合理性（通常 2–8 分钟）
+ 0.15 * 播放/收藏等热度
+ 0.10 * 视频编码兼容性
+ 0.05 * 本机历史质量评分
```

现场版、翻唱和大段片头应降低优先级，但保留给用户手动选择。系统不应假装能完全自动识别“官方版本”。

### 5.2 片源解析

```text
BVID / URL
  → view：aid、cid、分 P、标题、UP 主、封面、时长
  → player/wbi/playurl：DASH video + audio
  → 选择表示
  → 下载并立即缓存
```

生产版应采用 WBI `playurl`；当前项目使用的非 WBI `playurl` 仍可作为兼容路径，但必须由适配器统一封装。

### 5.3 DASH 选择策略

视频策略：

1. 不超过设备设置的高度上限，默认 1080P；
2. 低配设备优先 AVC/H.264，确认硬解后才允许 HEVC/AV1；
3. 同档位选择较稳定的 CDN 地址并保留备用地址；
4. 缓存的是媒体文件，不长期保存会过期的 CDN URL。

音频策略：

1. 在账号合法可用的前提下，FLAC > Dolby > 普通 DASH；
2. 同类型选择带宽最高的表示；
3. 原始音频只作为输入和原唱参考，最终统一解码到 44.1 kHz、双声道、16-bit PCM；
4. 下载请求必须带正确的 Referer、User-Agent 和本地 Cookie。

### 5.4 缓存键

```text
source_key = bilibili:{bvid}:{cid}:{video_id}:{audio_id}
build_key  = {source_key}:{separator_model}:{pipeline_version}
```

同一个 BVID 的不同分 P、不同音频档位或不同模型版本不能复用同一份 `manifest.json`。

## 6. 媒体入库任务

### 6.1 状态机

```text
queued
  → resolving
  → downloading_video
  → downloading_audio
  → decoding
  → separating
  → validating
  → publishing
  → ready

任一阶段 → retry_wait → 原阶段
任一阶段 → failed
queued / retry_wait → cancelled
```

每个阶段独立保存：

- `attempt`；
- `started_at` / `finished_at`；
- `progress`；
- `error_code`；
- 对用户友好的 `message`；
- 诊断日志路径；
- 输入和输出文件哈希。

### 6.2 任务规则

- 对同一个 `build_key` 加分布式/进程级互斥，重复点歌只复用任务。
- 下载支持 `.part` 和 Range 断点续传；CDN URL 失效时重新解析，不从零重建整条任务。
- 分离继续使用已验证的 11 秒分块、2 秒重叠和最多 4 个 CPU 线程。
- 只有视频、原唱、伴奏和清单全部写完且校验成功后，才用原子重命名发布 `manifest.json`。
- 失败文件和中间 PCM 有独立 TTL；收藏歌曲不参与自动清理。
- UI 里的总进度应按阶段权重计算，而不是简单平均：

```text
解析 5% / 下载 25% / 解码 10% / 分离 50% / 校验与发布 10%
```

## 7. 媒体包契约

建议每首歌使用独立目录：

```text
library/{song_id}/
├─ video.mp4
├─ original.wav
├─ accompaniment.wav
├─ vocals.wav
├─ cover.webp
├─ lyrics.json
└─ manifest.json
```

`manifest.json` 至少包含：

```json
{
  "format_version": 2,
  "source": {
    "type": "bilibili",
    "bvid": "BV...",
    "cid": 123,
    "page": 1,
    "video_representation_id": 80,
    "audio_representation_id": 30280
  },
  "duration_seconds": 244.0,
  "tracks": {
    "video": "video.mp4",
    "original": "original.wav",
    "accompaniment": "accompaniment.wav",
    "vocals": "vocals.wav"
  },
  "separator": {
    "model": "spleeter-2stems-fp16",
    "chunk_seconds": 11,
    "overlap_seconds": 2
  },
  "validation": {
    "sample_rate": 44100,
    "channels": 2,
    "equal_sample_count": true,
    "video_audio_offset_ms": 0
  }
}
```

## 8. 播放器设计

### 8.1 主时钟

浏览器功能原型以当前发声音轨作为主时钟，并把静音视频漂移校正到音频时间；这样
切换原唱/伴奏时，用户实际听到的音频不会为了追赶视频而抖动。Android/Media3 版可
把视频和外部音频挂到统一播放时钟，但同样不能让多个播放器长期自由运行。

切换流程：

1. 预先打开目标音轨并保持静音；
2. 读取当前主时钟时间；
3. 目标音轨 seek 到同一时间；
4. 等待音轨进入可播放状态；
5. 80–150 ms 等功率交叉淡化；
6. 切换后继续监控漂移，超过阈值就重新对齐。

暂停、恢复、快进、重唱和切歌都走同一套状态机。升降调和变速属于播放器 DSP，不重新运行分离模型。

### 8.2 Web 原型与机顶盒

Web 原型适合产品验证、Windows 主机和手机点歌。正式 Android 机顶盒建议：

- Media3/ExoPlayer 负责视频、音轨和焦点；
- sherpa-onnx C/C++ API 复用模型会话；
- JNI 层只暴露任务进度和结果，不把 Python 或当前 Windows EXE 打包进去。

### 8.3 歌词

歌词数据结构同时支持逐行和逐字：

```json
{
  "offset_ms": 0,
  "lines": [
    {
      "start_ms": 78120,
      "end_ms": 82360,
      "text": "炊烟袅袅升起，隔江千万里",
      "words": [
        {"start_ms": 78120, "end_ms": 78420, "text": "炊"}
      ]
    }
  ]
}
```

没有可信歌词时应显示视频本身，不自动生成虚假的逐字时间戳。

0.4 原型的歌词源与策略来自本地 Listen2 实现思路：

- 并行查询 QQ音乐、网易云音乐和 LRCLIB；
- 标题、歌手、时长和结果排名共同计分，默认只有 `score >= 0.88` 标记推荐；
- 用户必须人工选择候选后才写入 SQLite；
- 普通 LRC 只按行同步；只有原文包含可解析的逐字时间标签才进入逐字模式；
- 视频标记为自带歌词时，播放器默认隐藏外部歌词，但用户仍可手动替换。

## 9. 数据模型

### 9.1 核心表

| 表 | 关键字段 |
| --- | --- |
| `songs` | `id`, `title`, `artist`, `aliases`, `language`, `status`, `active_build_id` |
| `bilibili_sources` | `bvid`, `cid`, `page`, `owner`, `cover_url`, `metadata_json` |
| `media_builds` | `build_key`, `song_id`, `model_version`, `manifest_path`, `status` |
| `media_assets` | `build_id`, `kind`, `path`, `bytes`, `sha256`, `duration_ms` |
| `preparation_jobs` | `id`, `build_key`, `stage`, `progress`, `attempt`, `error_code` |
| `rooms` | `id`, `name`, `join_code`, `host_secret_hash`, `status` |
| `queue_entries` | `id`, `room_id`, `song_id`, `singer`, `position`, `status`, `requested_by` |
| `player_state` | `room_id`, `queue_entry_id`, `status`, `position_ms`, `mode`, `pitch`, `revision` |
| `lyrics` | `song_id`, `kind`, `language`, `offset_ms`, `payload_json` |
| `device_sessions` | `id`, `room_id`, `role`, `name`, `last_seen_at` |
| `room_events` | `id`, `room_id`, `revision`, `type`, `payload_json`, `created_at` |

### 9.2 并发规则

- 队列顺序不使用小数位置无限插入；服务端在事务中重新编号。
- 每次队列和播放状态写入都增加 `revision`。
- 客户端写操作携带已知 `revision`；过期写返回 `409 Conflict` 并附最新状态。
- WebSocket 断线重连时从最后事件 ID 补事件；事件缺口过大则重新拉完整快照。

## 10. API 契约

0.4 兼容接口（仍受 session 权限保护）包括：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/api/health` | 本地服务健康检查 |
| `GET` | `/api/bootstrap` | 页面首次加载快照 |
| `GET` | `/api/songs?q=` | 本地歌曲搜索 |
| `GET` | `/api/jobs` | 持久化导入任务 |
| `GET` | `/api/bilibili/search?q=` | B站实时视频搜索 |
| `POST` | `/api/bilibili/inspect` | 读取 BVID、分 P 和 DASH 档位 |
| `GET` | `/api/bilibili/login/status` | host 检查本机 Bilibili 登录状态；不返回 Cookie。 |
| `POST` | `/api/bilibili/login/start` | host 生成本机扫码登录二维码。 |
| `GET` | `/api/bilibili/login/qr.png` | host 读取短期二维码 PNG。 |
| `POST` | `/api/bilibili/login/poll` | host 单次轮询扫码状态。 |
| `POST` | `/api/bilibili/login/cancel` | host 取消并清理短期二维码状态。 |
| `POST` | `/api/imports` | 创建视频/音频缓存与分离任务 |
| `GET` | `/api/lyrics/search?q=` | 三源并行歌词搜索 |
| `GET` | `/api/songs/{id}/lyrics` | 读取已选歌词 |
| `POST` | `/api/songs/{id}/lyrics` | 保存用户确认的歌词 |
| `POST` | `/api/queue` | 点歌 |
| `DELETE` | `/api/queue/{id}` | 删除已点 |
| `POST` | `/api/queue/{id}/priority` | 调整到下一首 |
| `DELETE` | `/api/queue` | 清空等待队列 |
| `POST` | `/api/player/control` | 播放、暂停、模式、seek、重唱 |

0.5 已实现的 `/api/v1` 房间接口：

```text
POST   /api/v1/rooms/{room_id}/join
GET    /api/v1/rooms/{room_id}/snapshot
POST   /api/v1/rooms/{room_id}/queue
PATCH  /api/v1/rooms/{room_id}/queue/{entry_id}       # priority
DELETE /api/v1/rooms/{room_id}/queue/{entry_id}
DELETE /api/v1/rooms/{room_id}/queue
POST   /api/v1/rooms/{room_id}/player/commands
WS     /api/v1/rooms/{room_id}/events?after={event_id}
```

播放命令使用幂等键：

```json
{
  "command_id": "01J...",
  "expected_revision": 183,
  "action": "switch_mode",
  "mode": "accompaniment"
}
```

## 11. 低配设备策略

- UI 首屏只加载 8–12 张封面，其他按需加载；
- 封面统一生成 320/640 两档 WebP，不直接把 B 站原图塞满内存；
- 播放和分离默认不同时发生；当前歌曲播放时 Worker 限速或暂停重任务；
- 同时最多一个分离任务、两个下载任务；
- SQLite 使用 WAL，但每次进度更新至少合并到 250–500 ms，避免写放大；
- 播放器进程优先级高于 Worker；
- 2 GB 设备默认 720P H.264，4 GB 设备可选 1080P；
- 定期记录 RSS、CPU 温度、RTF、解码丢帧和音视频漂移。

## 12. 安全、账号和版权边界

- B 站 Cookie 只保存在 `.private`，API 和日志都不得返回 Cookie、CSRF Token 或完整请求头；
- UI 不提供 Cookie 文本导出；
- Bilibili 扫码二维码、二维码 key 和待确认 Cookie 也是短期凭据：仅本机 host session 可访问，成功、过期或
  取消后立即删除；新 Cookie 必须先校验，再原子替换旧文件；
- 外部访问默认只监听 `127.0.0.1`，局域网模式需显式使用 `0.0.0.0`；
- 房间加入码是短期设备凭证，不等同于管理员密码；
- 不绕过付费、地区、会员或访问控制，只处理账号本身有权访问的内容；
- 社区接口会变化，错误必须可诊断、可降级，不能用反爬绕过作为稳定性方案；
- 用户应确认其缓存、处理和公开播放行为符合平台条款及适用版权规则。

## 13. 实施顺序

### Phase 1：产品闭环（0.4 已形成可运行原型）

- 当前界面原型与可滚动响应式页面；
- SQLite 曲库、导入任务与歌词；
- B 站实时搜索、WBI playurl、视频表示解析与缓存；
- 串行后台下载/分离任务；
- 原唱/伴奏同步播放器；
- 外部逐行歌词，以及有真实时间戳时的逐字歌词。

### Phase 2：单房间本机状态（已实现）

- [x] 固定 `03` 房间的 SQLite 队列、播放器、历史、revision 和命令幂等；
- [x] 既有 QR guest / WebSocket 保留为兼容能力；
- [ ] 个人待唱顺序、重复策略、完整已唱历史和本机恢复体验；
- [~] 多房间创建/关闭、邀请码撤销、display / worker 设备管理：明确不在个人版本范围；
- [~] 多设备 E2E：明确不作为后续验收门槛。

### Phase 3：体验增强

- 歌词人工偏移校正与更多合法词源；
- 升降调、速度、麦克风混音；
- 历史热榜和收藏；
- 质量回归歌单；
- Android Media3 / C++ 轻量运行时。

### 明确不在首版做

- 云端账号系统；
- 跨公网房间；
- 实时神经网络分离；
- 无依据的 AI 评分；
- 多个媒体来源适配器；
- 未经确认的自动歌词抓取。
