# 0.9 播放引擎契约（Web UI ↔ Android 原生播放器）

一套 Web 界面服务电脑、手机和机顶盒。界面只依赖“播放引擎”接口：

- `WebPlaybackEngine`：电脑浏览器、手机浏览器使用，基于 `<audio>` / `<video>`。
- `NativePlaybackEngine`：Android APK 内使用，基于 Media3。仅当 `window.KtvNativePlayer` 存在时启用。

## 总原则

1. **声音是主时钟。** 任何情况下都不为了追视频而 seek 正在发声的音轨。
2. 视频永远静音，由视频追声音：偏差 < 40 ms 不处理；40–500 ms 微调视频速度（0.95–1.05）；> 500 ms 才 seek 视频。
3. 原唱和伴奏同时预备好，切换用约 80 ms 等功率交叉淡化，不停顿、不重新缓冲。
4. 视频失败不影响声音；没有视频时照常播放。

## JS → 原生：`window.KtvNativePlayer`

所有方法都是 `@JavascriptInterface`，可从任意线程被调用，内部切到主线程。

| 方法 | 说明 |
|---|---|
| `getCapabilities(): String` | JSON：`{"version":1,"pitch":true,"tempo":true,"video":true}` |
| `load(json: String)` | 见下 |
| `play()` / `pause()` | |
| `seekTo(positionMs: Double)` | |
| `setMode(mode: String)` | `original` / `accompaniment` |
| `setVolume(value: Double)` | 0–1 |
| `setPitch(semitones: Int)` | -6 到 6，不改变速度 |
| `setTempo(rate: Double)` | 0.8 到 1.2，不改变音高 |
| `setVideoVisible(visible: Boolean)` | 演唱屏打开/关闭时调用 |
| `unload()` | 停止并释放媒体 |

`load` 参数：

```json
{
  "loadId": 12, "songId": "…",
  "original": "/api/…", "accompaniment": "/api/…", "video": "/api/…",
  "positionMs": 0, "autoplay": true, "mode": "accompaniment",
  "volume": 0.82, "pitch": 0, "tempo": 1.0, "gainDb": 0.0
}
```

媒体地址可为相对路径或 null，相对地址按 WebView 当前 origin 解析；只接受该 origin。媒体接口需要 host 会话，
原生请求必须带上 `CookieManager` 中该 origin 的 Cookie。伴奏为空时用原唱。

## 原生 → JS：`window.__ktvNativePlayerEvent(event)`

| type | 字段 |
|---|---|
| `ready` | `loadId, durationMs, hasVideo` |
| `position` | `loadId, positionMs, playing, tempo`（播放中每 250 ms，状态变化和 seek 后立即发一次） |
| `ended` | `loadId`（每次 load 只发一次） |
| `error` | `loadId, fatal, code, message`（视频错误 `fatal=false`） |
| `focus` | `loadId, state`（`lost` / `ducked` / `gained`） |

`loadId` 不是当前值的事件一律丢弃。JS 用 `performance.now()` 和 `tempo` 在两次 `position` 之间插值，供歌词逐帧绘制。

## 画面层级

原生视频 Surface 在 WebView 下方。演唱屏打开且原生引擎启用时，页面加 `is-native-video` 类，
`html/body` 与演唱屏背景透明，露出视频；其它时候界面保持不透明，视频隐藏。
