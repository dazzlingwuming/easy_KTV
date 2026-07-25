# 声屿 KTV：0.5 房间状态实现说明

更新日期：2026-07-25  
范围：0.4 原型后的 P0-B 落地；仍只面向受控家庭 / 小包房本地测试环境。

## 已完成

0.5 把运行中最容易丢失、最容易被局域网误操作的部分从 `DemoState` 迁入 SQLite：

- `rooms`、`queue_entries`、`player_state`、`room_events`、`device_sessions`、`room_join_tokens`、`room_commands`；
- 所有队列和播放器写入在 `BEGIN IMMEDIATE` SQLite 事务内执行，并递增房间 `revision`；
- 客户端命令必须携带 `expected_revision` 和 `command_id`；过期命令返回 `409` 和完整最新快照；相同命令 ID 重试返回先前结果，不重复点歌；
- 当前歌曲不再保留在待唱队列中：队列条目会在 `pending → singing → played` 间转换，并保留最近历史；
- 本机主控通过 HttpOnly host session 使用队列/播放器管理；二维码使用 15 分钟、仅存哈希的 join token 换取 guest session；
- guest 能搜索、导入请求、点歌和撤回自己的待唱项；host 才能置顶、清空、切歌、暂停、修改歌词和删除曲库；
- 浏览器优先通过 WebSocket 收到 `queue.changed` / `player.changed`，断开时退回 5 秒快照轮询；
- 媒体 Range 请求同样要求有效房间会话，避免同一局域网的未加入设备直接读取本地音视频。

`DemoState` 仍保留给旧单元测试和静态演示歌曲；Web 服务运行时的 `queue` / `player` 只把它当缓存，SQLite 是唯一业务真相。

## 运行方式

```powershell
.\.venv\Scripts\python.exe -m ktv_lab serve --host 0.0.0.0
```

先在服务所在电脑的根页面打开主控。主控页面会获得 HttpOnly host cookie；点击“邀请/扫码”后，服务生成二维码。手机必须扫描该二维码进入，不能把没有 `join` 参数的 `/room/03` 当作可加入房间的公开地址。

二维码里的 join token 会在成功交换后从手机浏览器地址栏移除，浏览器以后靠 HttpOnly session cookie 续用会话。重新打开主控二维码或服务器进程重启后，会生成新的 token；数据库只保留 token 的 SHA-256 哈希。

## 当前 API

### 房间与会话

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/rooms/{room_id}/join` | join token | 交换二维码 token，设置 guest cookie。 |
| `GET` | `/api/v1/rooms/{room_id}/snapshot` | room session | 返回歌曲、任务、队列、播放器、`revision` 和 `eventId`。 |
| `GET` | `/api/v1/rooms/{room_id}/events?after={event_id}` | room session | WebSocket Upgrade；返回已持久化事件。 |
| `GET` | `/api/room` | host | 返回当前可扫码的短期 join URL。 |
| `GET` | `/api/join-qr.png` | host | 返回当前 join URL 对应二维码。 |

### 队列与播放器

| 方法 | 路径 | 权限 | 必填字段 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/rooms/{room_id}/queue` | host / guest | `songId`、`singer`、`expected_revision`、`command_id` |
| `PATCH` | `/api/v1/rooms/{room_id}/queue/{entry_id}` | host | `action: "priority"`、`expected_revision`、`command_id` |
| `DELETE` | `/api/v1/rooms/{room_id}/queue/{entry_id}` | host / 本人 guest | URL query：`expected_revision`、`command_id` |
| `DELETE` | `/api/v1/rooms/{room_id}/queue` | host | URL query：`expected_revision`、`command_id` |
| `POST` | `/api/v1/rooms/{room_id}/player/commands` | host | `action`、`expected_revision`、`command_id`；切歌还需 `songId`、`queueItemId`。 |

成功响应均含新的 `revision`、`eventId`、`queue`、`player`；写操作还包含可直接用于恢复 UI 的 `snapshot`。`409` 响应形如：

```json
{
  "code": "revision_conflict",
  "actualRevision": 18,
  "snapshot": { "revision": 18, "queue": [], "player": {} }
}
```

前端不会自动重放冲突命令，以免一个“删除/置顶/切歌”在用户不知情时作用到更新后的队列。

## WebSocket 事件

事件端点使用标准 RFC 6455 文本帧。连接成功先收到：

```json
{"type":"ready","eventId":18,"revision":7}
```

之后每条持久化状态变化会收到：

```json
{
  "type": "event",
  "event": {
    "id": 19,
    "revision": 8,
    "type": "queue.changed",
    "payload": {"action":"added","entryId":"queue-...","songId":"..."}
  }
}
```

前端以事件触发一次短防抖的 snapshot 拉取，因此即使事件帧只携带增量信息，UI 也始终依据服务器完整快照恢复。事件来自 SQLite，而不是进程内广播；服务重启后仍可按 `after` 补读。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

现有测试覆盖：SQLite 重启后的队列恢复、revision 冲突、命令幂等、guest 仅能撤回自己的点歌、当前/已唱条目转换、join token 轮换和 room event 日志。

## 尚未完成，不能误判为上线级能力

- 目前先固定使用 `03` 房间；表结构和 API 已参数化，但房间创建、管理员交接、display/worker 自助注册和设备管理页尚未实现。
- join token 有 TTL 且可由重新生成二维码轮换，但尚无显式的“立即撤销所有 guest 会话 / 邀请码”管理按钮。
- WebSocket 是低依赖实现：每个连接短周期查询持久化事件；尚无连接数量、心跳、事件保留上限、速率限制或监控指标。
- 队列还没有连续点歌上限、重复策略、处理中歌曲调度、等待时间估算和完整的已唱历史 UI。
- 导入任务仍是单进程线程模型，重启恢复、取消、重试、资源哈希、staging 原子发布和多版本 build 仍属于 P0-C。
- 房间权限防止了匿名 LAN 调用主控 API，但不等于 HTTPS、网络隔离、正式身份系统或商用安全审计。
- Bilibili 媒体和歌词的内容/公开播放授权问题没有因技术实现而消失；仍只能在有权使用的受控测试环境验证。
