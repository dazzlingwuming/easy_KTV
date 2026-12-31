# Easy KTV Android TV 一体 APK

该工程把现有 KTV 的页面、SQLite 曲库、B 站扫码登录/搜索/下载、歌词、
断点任务、人声分离和 AAC/M4A 收尾全部放在同一个 APK 进程内，不依赖电脑或云服务器。

## 运行结构

- `MainActivity`：电视横屏 WebView 与遥控器入口。
- `KtvRuntimeService`：前台常驻服务，启动 APK 内嵌 Python 后端。
- `AndroidMediaBridge`：使用系统 `MediaExtractor`/`MediaCodec` 完成音频解码和
  96 kbps AAC/M4A 编码，不在 Android 上打包 FFmpeg；0.8.3 起会一次填满当前可用的
  PCM 输入缓冲区、批量排空已完成的 AAC 输出，并每 5% 回报单轨进度。
- `android_separator.py`：通过 Python `ctypes` 直接调用 sherpa-onnx C API，在
  ARM CPU 上运行并复用 Spleeter FP16 双轨模型。
- 曲库媒体：用户显式选择的内置/外置卷之应用专属 `library/`；选择按 UUID 记忆，拔盘不自动回退。
- 曲库索引：按存储卷分开的 SQLite 文件，留在应用内部私有目录；索引丢失时可从歌曲清单恢复。
- Cookie、登录临时态、Web 资源和模型：应用私有内部存储。

支持 `arm64-v8a` 和 `armeabi-v7a`，最低 Android 7.0（API 24）。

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
android-tv/app/build/outputs/apk/debug/easy-ktv-android16-arm64-v8a-v0.8.4-debug.apk
```

`universal` 是兼容两种 ARM 系统的一体包；已知盒子 ABI 时安装对应的小包可以少占空间。
可先用 `adb shell getprop ro.product.cpu.abi` 查询。
最后一个文件是与 ARM64 小包内容相同、但名称明确的 Android 16 手机测试包，不包含
`armeabi-v7a` 32 位库。

仓库路径包含中文时，脚本会自动复制构建输入到系统临时目录下的纯英文路径，构建结束后再把
APK 复制回来并清理临时目录，避免 Windows 版 AAPT 读取中文路径失败。脚本还会逐个校验 APK
签名；构建输出中的 debug 签名适合侧载测试，正式对外分发前应另配长期保管的 release 签名。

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
