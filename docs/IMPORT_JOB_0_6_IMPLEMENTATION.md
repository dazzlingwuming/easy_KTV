# 声屿 KTV：0.6 可恢复导入任务实现

> 更新日期：2026-07-25  
> 范围：0.6 已落地的媒体构建可靠性主干；它不是完整的曲库版本管理系统。

## 1. 本轮交付

导入任务不再只有粗粒度的 `waiting/running/completed/failed` 记录。新任务会持久化其来源、选项、
检查点、尝试历史和构建资产，并能在同一服务进程重启后继续排队。下载的 `.part` 文件会尝试以 HTTP
Range 续传；完整资源只会从 staging 目录发布到曲库目录后才标记为可用。

实现入口：

- [catalog.py](../ktv_lab/catalog.py)：SQLite schema、任务/尝试/来源/build/asset 记录；
- [importer.py](../ktv_lab/importer.py)：串行执行、恢复、取消、重试、staging 与发布；
- [bilibili.py](../ktv_lab/bilibili.py)：带 Range 的音视频下载；
- [webapp.py](../ktv_lab/webapp.py)：主控 API；
- [app.js](../web/app.js)：任务页的取消/重试操作。

## 2. 持久化模型与兼容规则

SQLite schema v2 新增以下表：

| 表 | 职责 |
| --- | --- |
| `job_details` | 任务来源、选项、当前 phase、checkpoint、取消标记和错误码。 |
| `job_attempts` | 每次执行的状态、阶段、进度、错误与开始/结束时间。 |
| `source_versions` | BVID、CID、分 P、音视频表示等可追溯来源。 |
| `media_builds` | 一次流水线/模型版本对应的构建记录与发布状态。 |
| `media_assets` | 每个发布资产的相对路径、字节数、SHA-256、实际媒体格式和时长。 |

旧版任务没有完整的来源和选项，启动时会被明确标为失败，而不会假装可以恢复。只有有
`job_details` 的 v2 任务会进入恢复流程。这避免使用不完整的旧记录误下载或误发布资源。

## 3. 阶段、恢复与控制

任务的可诊断阶段为：

```text
resolving → downloading → decoding → separating → encoding → validating → publishing → ready
```

- 新任务将来源、选项和 staging 路径写入 checkpoint 后再排队。
- 服务启动时，持久化的 `waiting/running` v2 任务会被重新排为 `waiting`；被中断的 attempt 会保留，
  并建立新的恢复 attempt。过期 CDN 地址会在 `resolving` 阶段重新解析。
- `POST /api/jobs/{job_id}/cancel`：等待中任务立即取消；运行中任务在下载块与阶段边界检查协作式
  取消。staging 和 `.part` 会保留，便于诊断或后续重试。
- `POST /api/jobs/{job_id}/retry`：仅失败或已取消的 v2 任务可重试；attempt 递增并复用 checkpoint。
- `GET /api/jobs/{job_id}` 返回任务详情、来源、当前能力和 attempt 历史；`GET /api/jobs` 返回任务列表。
  这些接口均要求本机 host session，guest 无法管理导入任务。

取消是安全检查点语义，不是对任意外部进程的强制 kill；已进入不可中断的单个 FFmpeg 或分离子步骤时，
需要等该步骤返回后才会停止。

## 4. 下载、校验和发布

下载器对存在的 `*.part` 文件发送 `Range: bytes=<已有长度>-`。服务返回 `206` 时继续追加；若 CDN
忽略 Range 并返回完整 `200`，下载器会安全地从头重写，避免把完整内容附在旧片段后。下载完成后才
以原子替换去掉 `.part` 后缀。

每次构建在 `library/.staging/<job-id>/` 里输出媒体与 `manifest.json`。分离阶段会检查临时 WAV 的采样率、
声道、位深、帧数/时长；随后把原唱和伴奏两条播放音轨编码为 96 kbps AAC/M4A 并完整解码校验。
两条都成功后才移除 staging 中的 WAV、vocals 和重复源音频，并记录各发布资产的 SHA-256、字节数、
格式和时长。通过校验后，目录移动到
`library/<song-id>/`，再把歌曲标记为 ready；已有的未完成旧目录会先移动到
`library/.superseded/`，而不是静默覆盖。

现有 WAV 曲库不在服务升级时自动修改；需通过 `compact-library-audio` 先预览，再显式使用 `--apply`
迁移。详细顺序见 [SPACE_SAVING_AUDIO_0_7_4_IMPLEMENTATION.md](SPACE_SAVING_AUDIO_0_7_4_IMPLEMENTATION.md)。

这套顺序的目标是：失败和中断不能把半成品暴露为 ready。极端的进程/磁盘故障仍可能留下可诊断的
staging 或已发布但尚未登记完成的目录；下次重试会保留旧目录并重新构建，而不会把它误标为可播放。

## 5. 已验证的回归

`tests/test_core.py` 共 30 项测试已通过，新增覆盖：

- 保留 `.part` 后使用 HTTP Range 续传；
- 运行中任务在重启后转为新的恢复 attempt；
- 取消后的任务可以创建下一次 retry attempt；
- 服务重启时已请求取消的任务会结算为 cancelled，而不会永久卡在 running；
- staging 发布时不会覆盖旧的半成品目录。

本地 Web 页面也已验证能加载任务页且没有应用层 console error/warning；旧的已完成任务没有 retry/cancel
按钮属于预期，因为它们没有 v2 可恢复任务规格。

## 6. 仍未完成，不能误判

- Worker 仍在 Web 服务进程内的单线程执行器中；还不是可独立守护、可跨进程监管的 worker。
- `source_versions` / `media_builds` / `media_assets` 已可追溯，但尚无“启用版本、保留/删除旧版本”UI 和
  播放中的 build 保护。
- 没有磁盘配额、TTL 清理、低空间预案、全量校验扫描或可视化诊断日志。
- 下载断点续传已覆盖当前适配器的 HTTP Range；网络重试/退避、更多 CDN 异常分类仍需补齐。

- 还没有服务被杀中断时的端到端媒体回归，或个人曲库规模下的性能/备份验证；多设备浏览器 E2E 已不在产品范围。

下一步应先完成版本启用/安全删除、磁盘治理和曲库分组/分页的长期规模策略，再进入更大的音频体验。
