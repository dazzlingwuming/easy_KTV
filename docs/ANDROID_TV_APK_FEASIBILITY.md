# Android TV / 机顶盒一体 APK 实现说明

> 更新日期：2026-07-26
> 当前结论：采用单 APK、本机运行方案，不依赖电脑后端或云服务器。

## 目标边界

这是个人 KTV，只维护一个固定房间。电视端负责以下全部工作：

- B 站扫码登录、搜索、清晰度选择与断点下载；
- SQLite 曲库、分页、歌单、歌词与播放队列；
- Android 本机解码、Spleeter 人声/伴奏分离；
- 最终音轨压缩为 96 kbps AAC/M4A；
- MV、原唱、伴奏和歌词播放；
- 同一 Wi-Fi 下的手机扫码点歌。

手机只是访问机顶盒 APK 在局域网内提供的单房间页面，不是第二套后端，也不形成
多房间架构。

## 已采用的结构

```text
一个 Easy KTV APK
├─ MainActivity / WebView
│  └─ 复用 web/ 的电视界面、播放器、歌词和遥控器交互
├─ KtvRuntimeService（前台常驻）
│  └─ Chaquopy Python 3.11
│     ├─ 本机 HTTP/API（127.0.0.1 + 局域网）
│     ├─ B 站登录、搜索、下载和任务恢复
│     ├─ SQLite 曲库、歌词和单房间状态
│     └─ 11 秒分块、2 秒重叠与交叉淡化
├─ AndroidMediaBridge
│  ├─ MediaExtractor / MediaCodec 解码为 44.1 kHz stereo PCM16
│  └─ MediaCodec / MediaMuxer 编码 96 kbps AAC/M4A
└─ sherpa-onnx C API
   ├─ arm64-v8a + armeabi-v7a
   ├─ Spleeter 2-stems FP16 模型
   └─ Python ctypes 直接调用，模型进程内复用
```

Android 不再调用 `imageio-ffmpeg`、Windows EXE、DLL 或 `cmd.exe`。桌面版仍保留原来的
FFmpeg 和 Windows sherpa-onnx 路径，两端由运行时环境自动选择。

## 存储设计

- 曲库媒体位于应用专属外部存储 `library/`，存储卡片继续按真实磁盘统计。
- B 站 Cookie、二维码临时态、Web 资源和 SQLite 相关私有数据位于应用私有目录。
- ONNX 模型随 APK 分发，首次启动释放到应用私有目录。
- 分离中的 WAV 只是工作文件；M4A 编码和校验成功后，正式曲库不保留大体积 WAV。
- APK 升级不清空曲库；卸载应用会由 Android 清除应用专属数据。

## 构建输入

- JDK 17
- Android API 35 / Build Tools 35.0.0
- Gradle 8.9 / Android Gradle Plugin 8.7.3
- Chaquopy 17.0 / Python 3.11
- sherpa-onnx Android v1.13.4
- `sherpa-onnx-spleeter-2stems-fp16`

原生库、模型和 Android SDK 不提交到 Git。构建脚本会从官方来源下载并校验：

```powershell
.\android-tv\scripts\build-debug-apk.ps1
```

输出：

```text
android-tv/app/build/outputs/apk/debug/app-universal-debug.apk
```

同目录还会生成单 ABI 小包；已知盒子 ABI 时优先安装对应小包以节省存储。

## Android 10 TV 兼容实测（2026-08-01）

- 已创建并实测官方 Android TV API 29 AVD：`EasyKtv_TV_API29`，1920×1080、2 GB
  内存、2 核、无触摸、D-pad，系统 WebView 为 83.0.4103.101。
- 应用的 `minSdk` 仍为 API 24；Android 10 上 Activity、Chaquopy Python、本机 HTTP/API、
  SQLite 状态、完整页面渲染和 WebSocket 房间事件均已实际启动成功。
- 遥控器已验证“左栏 → 中间 → 右栏”、连续下按到设置、左栏独立跟随滚动和设置页进入中间；
  焦点滚动不会再带动无关的中间页或右侧队列。
- 实测修复了 Android 10 原厂旧 WebView 的三处兼容问题：`String.replaceAll`、不支持
  `100dvh` 时缺少 `100vh` 回退，以及旧 `scrollIntoView` 错误滚动整个文档。
- APK 覆盖升级现在按包的 `lastUpdateTime` 原子刷新解包后的 Web 资源；模型使用独立版本
  标记，不会因为页面更新而重复复制大模型。
- 该官方 API 29 TV 镜像只有 x86 且不提供 ARM 指令翻译，因此另有仅供模拟器启动/UI/API
  回归的 `easy-ktv-android10-x86-emulator-v0.8.4-debug.apk`。x86 测试包不包含 ARM-only
  sherpa-onnx 分离库，不能用于真实机顶盒或验证人声分离性能。正式交付仍使用完整的
  `arm64-v8a` / `armeabi-v7a` APK。

## 设备侧现实约束

- 支持 Android 7.0 及以上的 `arm64-v8a`、`armeabi-v7a` 设备。
- 模型推理完全使用 CPU；具体分离耗时、峰值内存和温控降频必须以目标盒子实测为准。
- 低端盒子处理歌曲时应保持前台服务供电，不应强退应用。
- WebView 必须能解码所选 H.264 MV 和 AAC；导入器仍优先选择兼容性较好的 H.264。
- 扫码登录只提升账号实际有权访问的音画质，不绕过会员、地区或版权限制。
- 如果路由器启用了 AP 隔离，手机即使连接同一 Wi-Fi 也可能无法访问机顶盒。

## 验收顺序

1. Python 回归测试全部通过。
2. Gradle 成功生成同时包含两种 ARM ABI、模型、Web 和 Python 代码的 APK。
3. 检查 APK 清单、原生库和模型文件。
4. 安装到目标盒子，验证启动、遥控器、B 站扫码、下载、分离和 AAC 收尾。
5. 用一首有 MV 的完整歌曲验证原唱/伴奏切换、歌词逐句推进和播放结束。
6. 用手机扫描点歌二维码，确认显示的是盒子局域网地址而不是 `127.0.0.1`。

## 当前验收状态

2026-07-26 已完成上述第 1–3 项：

- 41 项 Python 回归测试通过；
- 从中文仓库路径运行自动脚本，Gradle `assembleDebug` 成功且临时英文构建目录已自动清理；
- universal APK 已通过 v2 签名和 zipalign 校验；
- 清单确认为 `com.dazzlingwuming.easyktv` 0.8.3、最低 API 24、Android TV
  Leanback 入口，且触摸屏不是必需项；
- 包内已核验两种 ARM ABI 的 ONNX Runtime / sherpa-onnx C API、Spleeter 双模型、
  Python 运行时、Web 页面和上游许可证。

第 4–6 项必须连接目标机顶盒后执行；当前开发机没有已授权的 ADB 设备，因此尚未冒充为真机通过。

工程入口和构建细节见 [`android-tv/README.md`](../android-tv/README.md)。

## 返回与手机扫码点歌修正（2026-08-01）

- Android 返回键先交给 Web 应用处理：依次关闭页面弹窗、移动抽屉和 MV 全屏，再按应用内
  历史返回搜索/曲库/任务/设置等页面；到达“发现”根页后才显示原生退出确认。
- 确认退出会停止前台服务、关闭内置 HTTP 服务、释放唤醒锁并结束专用 KTV 进程；取消按钮
  默认获得遥控器焦点。API 33 以上使用 `OnBackInvokedCallback`，旧系统继续兼容传统返回键。
- 电视 WebView 仍使用正确的内部地址 `127.0.0.1:8765`；手机点歌二维码改由 Android
  `ConnectivityManager` 提供当前 Wi-Fi/有线网络 IPv4，格式为
  `http://<机顶盒局域网IP>:8765/room/03?join=<短期凭据>`。
- Wi-Fi 重连或 DHCP 地址变化会同步更新二维码地址；动态地址为空时不会回退到旧 IP 或
  `127.0.0.1`，而是明确显示“未连接局域网”。二维码响应使用 `no-store` 和时间戳避免缓存。
- 48 项 Python 回归测试、Python 3.11 编译检查、Gradle 完整构建与 APK v2 签名校验通过。
  ARM64 APK 已覆盖安装到 Android 16（API 36）手机，但依照用户安排未自动启动，也未代替
  用户完成触摸、遥控器或实际手机扫码验收。
