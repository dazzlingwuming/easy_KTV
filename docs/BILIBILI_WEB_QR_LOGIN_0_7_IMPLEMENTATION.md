# Bilibili Web 扫码登录（0.7）

更新日期：2026-07-25  
适用范围：个人、本机、固定 `03` 房间 KTV；仅用于请求账号本来有权访问的 Bilibili DASH 表示。

## 已落地的体验

在本机主控页面进入 **设置 → B站片源 → 扫码登录**：

1. 服务向 Bilibili 申请一次短期二维码；浏览器只加载本机受保护的 PNG，不接收二维码 URL 或 key。
2. 用户使用已登录的 Bilibili App 扫码并在手机确认；前端约每 1.7 秒发起一次轻量状态查询。
3. 成功后服务先用新 Cookie 请求 `nav` 校验，再以原子替换方式写入
   `.private/bilibili.cookies.txt`。
4. 页面显示已验证账号状态；不显示、导出或返回 Cookie、CSRF、二维码 key、成功跳转 URL 或 CDN
   签名 URL。

“取消”、关闭弹窗、二维码过期和登录成功都会清理以下短期文件：

```text
.private/bilibili-login.json
.private/bilibili-login.cookies.txt
.private/bilibili-login-qr.png
```

长期账号 Cookie 只有 `.private/bilibili.cookies.txt`；它仍被 `.gitignore` 排除，禁止共享。

## API 与权限

所有端点都要求固定 `03` 房间的 **host** 会话。guest、局域网裸访问者和没有本机 host session 的请求都不能
生成、读取或轮询 Bilibili 登录二维码。

| 方法 | 路径 | 作用 |
|---|---|---|
| `GET` | `/api/bilibili/login/status` | 校验本地 Cookie，返回非敏感账号状态和是否有待确认二维码。 |
| `POST` | `/api/bilibili/login/start` | 生成新的二维码，旧的待确认二维码被覆盖。 |
| `GET` | `/api/bilibili/login/qr.png` | 返回当前二维码 PNG；仅 host 可读，且 `Cache-Control: no-store`。 |
| `POST` | `/api/bilibili/login/poll` | 仅轮询一次，返回等待、已扫码、成功或过期状态。 |
| `POST` | `/api/bilibili/login/cancel` | 立即删除本次临时二维码状态，不删除长期账号 Cookie。 |

服务是 `ThreadingHTTPServer`，因此 Bilibili 登录文件的生成、轮询、读取和清理由
`bilibili_login_lock` 串行化，避免两个页面竞争同一二维码状态。

## 对导入质量的实际影响

登录不会承诺或绕过任何会员、地区、版权、内容等级或平台限制；它只让 Bilibili 按该账号的真实权限返回
可用表示。当前选择策略是：

- 音频：优先 FLAC，其次杜比，再按普通 DASH 码率选最高；
- 视频：在用户设置的 1080P / 720P / 480P 上限内选最高分辨率，同档优先 H.264，适合低配设备硬解；
- 设置页的画质上限保存在本机浏览器 `localStorage`，只影响之后创建的导入任务。

`ImportManager` 不再只在服务启动时读取 Cookie 是否存在。它会在每个新任务开始时快照 Cookie 路径，因此服务
启动后完成扫码的**后续新任务**会立即使用登录态；正在运行的任务继续使用自己的启动快照，避免认证文件替换
造成半截读取或来源版本混杂。

## 命令行兼容

原有命令仍可使用：

```powershell
.\.venv\Scripts\python.exe -m ktv_lab login
.\.venv\Scripts\python.exe -m ktv_lab login --poll
.\.venv\Scripts\python.exe -m ktv_lab login --status
```

命令行轮询已复用同一个单次轮询实现，并在成功/过期时同样清理临时二维码文件。

## 验证

- `python -m unittest discover -s tests -v`：覆盖等待、成功、过期时的二维码状态与临时文件清理，以及服务
  启动后新 Cookie 被导入器识别；
- 本机浏览器验证：二维码生成、等待状态、取消清理、登录状态展示、1080P/720P/480P 选择器和控制台无错误。

