# 0.7.4：节省空间的最终音轨

> 0.8.4 更新：本页的编码性能分析仍有效，但最终目录契约已经收紧。现在只发布原唱和伴奏
> 两条 M4A；`02_vocals.*` 与重复的 `source_audio_*` 在两条播放轨和清单校验成功后删除。
> 外置盘迁移会保留源盘不动，只在目标盘生成精简便携目录。详见
> [EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md](EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md)。

## 结论

Spleeter 仍然在处理阶段使用 `44.1 kHz / 双声道 / PCM16 WAV`，但 WAV 不再作为正常曲库中的最终播放文件。新的导入任务会把以下两条播放音轨编码为 **96 kbps AAC/M4A**：

- `00_original.m4a`
- `01_accompaniment.m4a`

这个码率是“空间优先”的默认值。它不是无损格式，也没有试图根据视频体积设置硬上限；个人曲库只需保证播放器能稳定播放并显著降低占用。

MV 视频保持原样。原始 DASH 音频只在处理期间用于恢复；两条播放 M4A 完成并通过校验后，
会与 vocals 调试轨一起移除，避免同一首歌重复占用空间。

## 新导入的处理顺序

```text
DASH 音频 → 临时 PCM WAV → Spleeter 分离 → 三条临时 WAV
                                           ↓
                              两条 96 kbps AAC/M4A
                                           ↓
                   校验成功后移除 WAV/vocals/源音频 → 发布曲库
```

桌面版每一条 M4A 都会再由 FFmpeg 完整解码校验；Android APK 使用系统
`MediaCodec`/`MediaMuxer` 编码封装，再由 `MediaExtractor` 检查容器中确实存在可播放音轨。
两条播放 M4A 全部成功后才删除 staging 目录中的 WAV、vocals 和源音频。因此失败任务不会替换已经可播放的曲库版本。

`manifest.json`、SQLite 的播放器 URL，以及有 build 追踪的 `media_assets` 都会记录新的 M4A 文件与码率信息。

## AAC 与 M4A 不是两次压缩

AAC 是有损音频编码，M4A 是装 AAC 数据、时间戳和索引的 MP4 音频容器。当前流程只编码
一次，不存在“先压缩 AAC，再压缩 M4A”的第二遍算法。M4A 封装本身只占很小的时间和空间，
并且比裸 `.aac` 更适合可靠 seek、获取时长以及在 Android/WebView/机顶盒上播放。

没有改用其他格式的原因：

- MP3 编码器不是 Android 设备必须提供的系统组件，相同体积下效率通常也低于 AAC；
- Opus 很适合低码率，但老旧机顶盒、系统 `MediaCodec` 编码端和容器支持不如 AAC/M4A
  一致；
- FLAC 是无损格式，空间占用与“个人曲库空间优先”的目标冲突；
- WAV 没有压缩，正是本次需要从最终曲库移除的格式。

因此格式继续使用 **96 kbps AAC + M4A 容器**，性能问题应修编码循环，而不是牺牲播放兼容性。

## Android 0.8.3 编码性能修正

0.8.2 在 Android 同步 `MediaCodec` 循环中，每轮最多提交一块 PCM，然后只取一个 AAC
输出包。输出队列堵住后，代码仍会先在不可用的输入队列上等待最多 10 ms。真机上一首
`243.275` 秒歌曲约有 `10,478` 个 AAC 帧，这些重复等待会累计到约 100 秒。

修正前在 OnePlus Android 16 真机上连续编码的音轨完成时间分别相隔 `132` 秒和 `133` 秒，
即每条只能达到约 `1.83x` 实时速度。这不是 AAC 算法的正常成本，而是队列消费顺序造成的
人为延迟。

0.8.3 改为：

1. 循环填满当前所有可用的输入缓冲区，但只做非阻塞探测，拿不到时不等待；
2. 输出侧最多等待一次拿到首包，随后立即无等待地排空所有已完成输出；
3. 每处理 5% 的采样帧回报一次单轨进度，任务页不再长时间停在同一数字；
4. 音轨处理期间暂停均衡器、唱片和任务图标等装饰动画，并关闭高成本模糊效果，避免
   WebView 绘制与音频后台任务争抢功耗；
5. 每条编码完成后记录音频时长、墙钟耗时、实时倍速和实际编码器名称，便于目标盒子验收。

本地构建与回归测试已经通过；0.8.3 修正后的真机倍速和温升必须在设备重新连接后用同一段
音频复测，不能用理论值代替验收数据。可执行
`.\android-tv\scripts\benchmark-aac.ps1`，用独立测试 APK 跑与导入任务相同的 MediaCodec 路径。

## 迁移现有曲库

先停止当前播放和 KTV 服务，避免播放器正读取要替换的 WAV。先执行只读预览：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab compact-library-audio
```

预览会列出每首歌的 WAV 体积、预计 M4A 体积和预计可释放空间，**不会创建、改写或删除媒体文件，也不会打开/创建 SQLite 数据库**。

确认后才执行实际迁移：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab compact-library-audio --apply
```

实际迁移的单首歌顺序是：

1. 创建并校验所有目标 M4A；
2. 更新 `manifest.json`、歌曲播放地址与可用的 build 资产记录；
3. 仅在前两步成功后删除 `00_original.wav`、`01_accompaniment.wav`、`02_vocals.*` 和重复的 `source_audio_*`。

如果某个目标 M4A 已经存在，命令会跳过该首歌，不会覆盖它。若删除旧 WAV 失败，新的 M4A 和播放路径仍会保留，同时命令会报告仍存在的冗余 WAV。

可显式调整码率（48–192 kbps），例如：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab compact-library-audio --bitrate-kbps 128 --apply
```

默认 96 kbps 更适合本项目的“个人、低配、空间优先”定位；若主观听感不满意，再重新导入或在有原 WAV 备份时使用更高码率迁移。
