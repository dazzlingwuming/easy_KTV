# Android 外置硬盘曲库 0.8.4 实施说明

更新日期：2026-07-31

## 已实现的产品行为

- APK 通过 Android `getExternalFilesDirs(null)` 枚举内置存储和所有已挂载外置卷，不申请
  `MANAGE_EXTERNAL_STORAGE`。
- 用户在“设置 → 存储与性能”中显式选择硬盘。选择按卷 UUID 持久化，不依赖设备数组顺序。
- 没有外置硬盘时使用内置临时模式：曲库上限 2 GB，并预留至少 1 GB 设备空间。
- 已选择的硬盘被拔出时，应用仍可启动并显示“离线”；不会自动切换到内置存储，也不会接受新导入。
- 多块硬盘各自拥有独立曲库。用户可以仅切换，也可以把当前完整歌曲复制、逐文件 SHA-256
  校验后再切换；源硬盘不会被删除，目标曲库非空时拒绝自动合并。
- 每块硬盘的媒体放在 Android 管理的应用专属 `library/`，SQLite 索引按卷 ID 留在内部私有目录。
- `android:hasFragileUserData="true"` 已写入清单。Android 10+ 卸载时可由系统提供“保留应用数据”
  选择；Android 9 及以下和部分 OEM 是否显示，以设备系统为准。

## 每首歌的便携目录

新导入及迁移后的完整歌曲只发布播放必需内容：

- DASH MV（存在 MV 时，不转码）；
- 原唱 AAC/M4A；
- 伴奏 AAC/M4A；
- `lyrics.json`（选定歌词后写入）；
- 本地封面，远端封面失败时生成离线 SVG 占位封面；
- `manifest.json`，包含歌曲元数据、相对路径、资产长度和 SHA-256。

不会发布下载源音频、PCM WAV、单独 vocals 调试轨或 `.staging`。旧曲库迁移遇到最终 WAV 时，
会先编码成 M4A；所有目标文件校验完成后才原子发布目标 `library/`。

SQLite 丢失或重新安装后，`reindex_portable_library` 会扫描每个歌曲目录的清单，恢复歌曲媒体映射，
并从 `lyrics.json` 恢复选定歌词。恢复只处理完整、路径安全且实际存在的文件。

## 关键代码

- Android 卷枚举与 UUID 选择：`android-tv/app/src/main/java/.../StorageCoordinator.kt`
- 内部索引/外部媒体路径：`RuntimePaths.kt`、`ktv_lab/android_entry.py`
- Android 桥接：`ktv_lab/android_storage.py`
- 清单、封面、歌词、重建与迁移：`ktv_lab/library_portability.py`
- 新导入精简发布和内置容量保护：`ktv_lab/importer.py`
- host-only API：`GET /api/storage/volumes`、`POST /api/storage/select`
- 设置界面：`web/index.html`、`web/app.js`、`web/styles.css`

## 已完成验证

- Python 单元测试：45 项通过，包含索引重建、歌词恢复、迁移过滤、旧 WAV 转码和源数据保留。
- 800×360 手机横屏浏览器回归：设置页可进入、可纵向滚动、无横向溢出、控制台无错误。
- Android `assembleDebug` / `assembleDebugAndroidTest`：成功。
- 0.8.4 ARM64 APK：v2 签名有效，`targetSdkVersion=35`，清单包含
  `hasFragileUserData=true`。

本轮没有连接中的 ADB 设备，也没有可用的实体 USB/SSD，因此尚不能声称已在真实机顶盒上完成
插拔、多硬盘、卸载保留提示和大批量迁移验收。下一轮应使用一块空盘和一块已有曲库盘逐项验证，
不要用模拟结果替代真机结论。

## 真机验收顺序

1. 安装 0.8.4，先在无外置盘状态确认“内置临时模式”提示。
2. 插入空盘，刷新设备，执行“使用空曲库”，确认重启后卷 UUID 和路径不变。
3. 导入一首歌，确认硬盘目录中没有 WAV、vocals 或重复 `source_audio_*`。
4. 选择歌词，删除内部测试索引后重启，确认歌曲与歌词能从清单恢复。
5. 插入第二块空盘，执行“复制并切换”，核对源盘仍在、目标文件哈希一致。
6. 拔出当前盘，确认应用离线但不回退；插回原盘并重启后恢复。
7. 在 Android 系统卸载界面检查“保留应用数据”提示；先选择保留完成重装回归，再用测试数据验证删除选项。
