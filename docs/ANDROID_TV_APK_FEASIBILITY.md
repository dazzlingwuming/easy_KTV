# Android TV / 机顶盒 APK 可行性与路线

> 评估日期：2026-07-26
> 结论：**可以做成 APK，但当前 Windows/Python 原型不能直接“一键打包”为可用 APK。**

## 为什么不能直接打包

当前项目的页面（`web/`）可以复用，但导入和媒体流水线依赖 Windows/Python 运行环境：

- 通过 Python `http.server` 提供页面和 API，路径固定在项目目录；APK 内没有这套 Python 服务进程。
- 音频解码调用 `imageio-ffmpeg` 的外部 FFmpeg 可执行文件。
- 人声分离调用 `sherpa-onnx-offline-source-separation.exe`、Windows DLL 和 `cmd.exe`；这些二进制不能在 Android 上运行。
- SQLite、文件路径、后台下载和播放器生命周期都需要改为 Android 的存储、任务和媒体模型。

因此，把现有网页简单塞进 WebView 只能得到“界面壳”，不能可靠下载、处理或播放本地 KTV 媒体，也不能解决机顶盒的遥控器、音频焦点和双音轨同步。

## 推荐架构

采用 **Android TV 原生播放内核 + 可复用 Web 界面** 的混合方式：

```text
Web UI（现有 HTML/CSS/大部分 JS）
        │ WebView bridge
        ▼
Kotlin Android 层
  ├─ Media3 / ExoPlayer：视频、原唱、伴奏、单一播放时钟
  ├─ Room：曲库、队列、歌词、导入任务
  ├─ Android 存储：可选内部/外接盘曲库根目录与真实容量
  ├─ WorkManager / 前台任务：下载与可恢复导入
  └─ JNI / NDK（后期）：Android 版 sherpa-onnx 与 FFmpeg
```

- Web 静态页面可使用 Android 的 `WebViewAssetLoader` 从 APK 资源加载，不依赖本机 HTTP 服务，并保持同源策略。
- MV 和双音轨不要继续交给 WebView `<video> + <audio>`；应交给 Media3 `ExoPlayer`，由原生层提供准确时间轴、遥控器按键、音频焦点与生命周期处理。
- 歌词、曲库分页和存储卡可继续由 Web UI 显示，但通过受限的桥接 API 读取 Kotlin 数据。

官方参考：

- [WebViewAssetLoader](https://developer.android.com/reference/androidx/webkit/WebViewAssetLoader.html)
- [Android 应用内 Web 内容](https://developer.android.com/develop/ui/views/layout/webapps/load-local-content)
- [Media3 ExoPlayer 播放器](https://developer.android.com/media/implement/playback-app)

## 分阶段实施

1. **Android TV 播放 MVP**：Kotlin + Media3，读取电脑预处理后拷入机顶盒的本地曲库；先完成视频/原唱/伴奏播放、歌词和遥控器操作。此阶段就能产出可安装 APK。
2. **数据与界面迁移**：迁移 SQLite schema 到 Room，复用网页视觉和分页逻辑，接入真实存储信息、删除与安全检查。
3. **导入功能**：改写下载、登录、任务恢复和媒体校验，按 Android 生命周期运行；同时重新确认内容来源授权与平台条款。
4. **本机音轨分离（最后）**：为目标 ABI 编译 sherpa-onnx/FFmpeg 的 Android NDK 版本，评估每台机顶盒的 CPU、内存、散热和耗时。资源不足时保留“电脑预处理、机顶盒只播放”的路线。

## 当前构建条件

本机有 JDK 17，但当前仓库没有 Android Gradle 工程、Gradle Wrapper、Android 平台工具、`adb` 或 `sdkmanager`。因此本轮不能诚实地生成或签名 APK；先创建一个空壳 APK 没有实际部署价值。

开始第一阶段前，需要确定目标机顶盒的 Android 版本、CPU ABI（常见为 `arm64-v8a`）、内存、可用存储、遥控器形式，以及是否允许 USB/局域网导入。完成 Android 工程后，可用 Gradle 构建并签名可侧载的 release APK；Android 官方也明确将 APK 作为设备测试和直接分发的适合产物。

参考：[Android 从命令行构建](https://developer.android.com/build/building-cmdline) 与 [发布前签名准备](https://developer.android.com/studio/publish/preparing)。
