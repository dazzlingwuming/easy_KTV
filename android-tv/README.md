# Easy KTV Android TV 一体 APK

该工程把现有 KTV 的页面、SQLite 曲库、B 站扫码登录/搜索/下载、歌词、
断点任务、人声分离和 AAC/M4A 收尾全部放在同一个 APK 进程内，不依赖电脑或云服务器。

## 运行结构

- `MainActivity`：电视固定横屏。手机和平板跟随系统旋转设置，旋转时保留 WebView 和播放器，
  按新窗口的刘海和手势区域调整布局，视频等比居中。
- `KtvNativePlayer`：0.9.0 起按[播放引擎契约](../docs/PLAYER_ENGINE_0_9_CONTRACT.md)
  用 Media3 1.4.1 同时预备原唱和伴奏。单轨失败时，另一轨接续播放，本次加载内忽略切回失败轨的请求。
  发声音轨提供歌词和视频的时钟。静音视频显示在 WebView 下方的 SurfaceView 上，首帧出现后才让 WebView 透明。
  视频优先硬解，手机和平板可回退到软解。电视仅对尺寸已知且不超过 1280×720（含竖屏等效尺寸）的
  视频尝试软解。连续两个 2 秒窗口出现停帧、大量丢帧或反复追赶音频时，电视停止软解并继续播放音频。
- `KtvRuntimeService`：前台常驻服务，启动 APK 内嵌 Python 后端。
- `AndroidMediaBridge`：使用系统 `MediaExtractor`/`MediaCodec` 完成音频解码和
  96 kbps AAC/M4A 编码，不在 Android 上打包 FFmpeg；0.8.3 起会一次填满当前可用的
  PCM 输入缓冲区、批量排空已完成的 AAC 输出，并每 5% 回报单轨进度。
- `android_separator.py`：通过 Python `ctypes` 直接调用 sherpa-onnx C API，在
  ARM CPU 上运行并复用 Spleeter FP16 双轨模型。
- 曲库媒体：用户显式选择的内置/外置卷之应用专属 `library/`；选择按 UUID 记忆，拔盘不自动回退。
- 曲库索引：按存储卷分开的 SQLite 文件，留在应用内部私有目录；索引丢失时可从歌曲清单恢复。
- Cookie、登录临时态、Web 资源和模型：应用私有内部存储。

支持 `arm64-v8a` 和 `armeabi-v7a`，最低 Android 7.0（API 24）。模拟器单独构建时传入
`-PeasyKtvEmulatorX86=true`，使用 `vendor/jniLibs/x86`，常规安装包仍只含 ARM 库。

## 构建

需要 JDK 17、Python 3.11 和 Google Android CLI。PowerShell 执行：

```powershell
.\android-tv\scripts\build-debug-apk.ps1
```

脚本会校验并准备官方 sherpa-onnx v1.13.4 Android 运行库和 Spleeter FP16
模型，然后安装 API 35 构建工具并生成已签名、可直接侧载的 debug APK：

```text
android-tv/app/build/outputs/apk/debug/app-universal-debug.apk
android-tv/app/build/outputs/apk/debug/app-arm64-v8a-debug.apk
android-tv/app/build/outputs/apk/debug/app-armeabi-v7a-debug.apk
android-tv/app/build/outputs/apk/debug/easy-ktv-android16-arm64-v8a-v0.9.0-debug.apk
```

`universal` 是兼容两种 ARM 系统的一体包；已知盒子 ABI 时安装对应的小包可以少占空间。
可先用 `adb shell getprop ro.product.cpu.abi` 查询。
最后一个文件是与 ARM64 小包内容相同、但名称明确的 Android 16 手机测试包，不包含
`armeabi-v7a` 32 位库。

仓库路径包含中文时，脚本会自动复制构建输入到系统临时目录下的纯英文路径，构建结束后再把
APK 复制回来并清理临时目录，避免 Windows 版 AAPT 读取中文路径失败。脚本还会逐个校验 APK
签名。

Debug 和 release 均启用 v1、v2、v3 签名。要覆盖安装原版，在本地创建
`android-tv/signing.properties`（UTF-8，已忽略），填写原密钥的 `storeFile`、
`storePassword`、`keyAlias`、`keyPassword`，每行一个 `键=值`。
`storeFile` 可用绝对路径或相对 `android-tv/` 的路径，Windows 推荐使用正斜杠。
没有该文件时两个构建类型都使用默认调试密钥，仅适合测试。不要提交密钥和密码。

## 播放验收

在 `android-tv/` 下，`:app:testDebugUnitTest` 覆盖主时钟交接、双轨就绪、单轨故障、等功率淡化、
视频尺寸、软解降级、视频漂移阈值和同源地址校验。真机还需验证以下场景。

- 分别在准备和播放期间让原唱或伴奏无法读取。检查 `ready` 只发一次，非致命错误的 `code` 对应
  失败轨（`original` 或 `accompaniment`），播放位置连续。两轨均失败时应收到致命错误。
- 手机和平板在演唱屏播放时来回旋转，检查页面及播放进度保留，视频比例正确，切歌和退出按钮可触达。
- 使用缺少硬解码器的片源，检查电视上 720p 软解、1080p 仅播放音频、持续卡顿后停止软解，
  以及手机上 1080p 软解。另用支持硬解的 1080p 片源确认电视可正常显示。
- 连续切换原唱和伴奏，同时变调、变速、拖动进度，确认两轨无停顿，歌词不追视频跳动。
- 打开和退出演唱屏，测试无视频、无伴奏和视频解码失败。确认界面恢复不透明，音频继续。
- 测试遥控器播放、暂停、下一首、停止和返回，检查来电、拔出耳机、退到后台和活动重建后
  不会重复发声。只有前台播放时常亮。

## 安装

安装到已开启 USB/网络调试的机顶盒：

```powershell
adb connect 机顶盒IP:5555
adb install -r .\android-tv\app\build\outputs\apk\debug\app-universal-debug.apk
```

首次启动会把约 38 MiB 的 ONNX 模型释放到应用私有目录，启动时间比后续稍长。
下载和分离的实际速度由机顶盒 CPU、网络和散热决定。
音轨处理期间页面会暂停装饰动画和高成本模糊效果，避免 WebView 与后台媒体任务争抢功耗。

0.8.4 起可在“设置 → 存储与性能”显式选择外置 SSD。没有外置盘时内置临时曲库限制为
2 GB 并预留 1 GB；多盘之间不会自动切换或合并。Android 10+ 卸载时系统可根据清单中的
`hasFragileUserData` 提供保留数据选项，实际提示仍取决于设备厂商系统。详细设计与真机验收清单见
[`docs/EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md`](../docs/EXTERNAL_SSD_LIBRARY_0_8_4_IMPLEMENTATION.md)。

手机或机顶盒连接并授权 ADB 后，可以用独立测试 APK 对与导入任务完全相同的
AAC/MediaCodec 路径做 60 秒基准，同时记录测试前后的系统温度摘要：

```powershell
.\android-tv\scripts\benchmark-aac.ps1
```

基准 APK 位于
`android-tv/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk`，只写入并删除应用缓存中的
测试文件，不会进入用户曲库，也不会打进正式安装包。无设备时只能确认它可以编译，不能据此声称
真机性能或温升已经通过。
