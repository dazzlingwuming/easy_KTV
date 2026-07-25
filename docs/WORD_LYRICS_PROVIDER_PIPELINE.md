# 逐字歌词接入链路

播放器内部只认一种时间轴：

```text
line start (ms) + word offset (ms) + word duration (ms) + word text
```

因此，不论最终供应商是谁，接入都只需要完成一次“供应商响应 -> 内部 KRC”的适配；播放器、固定双行歌词和歌词快慢调节都不需要重写。

## 已可用的真实逐字来源

现有 `/api/lyrics/search` 会搜索 QQ 音乐、网易云音乐和 LRCLIB，并识别下列真实逐字格式：

- Enhanced LRC：`[00:01.00]<00:01.00>青<00:01.50>花...`
- 明文 YRC
- 明文 QRC
- 明文 KRC

当搜索结果的 `syncType` 是 `word` 且 `wordTiming` 是 `source` 时，数据本身已经包含字级时间，播放器不会使用估算时间。高匹配的真实逐字候选会排在逐行候选之前，并显示“逐字优先”。

覆盖率不是 100%。没有真实逐字记录时，系统返回 `wordTiming: "none"`，演唱屏按完整歌词行切换；不会估算或伪造逐字进度。

## ZEGO 的正式逐字链路

ZEGO 的服务端 `DescribeSongLyric` 只返回普通 LRC，不能作为逐字接口使用。

真实逐字数据必须走 Web/Electron/移动端版权音乐 SDK：

```text
初始化版权音乐 SDK
    -> requestResource(songId, accompaniment)
    -> 从响应中取得 krc_token
    -> getKrcLyricByToken(krc_token)
    -> 返回 lyrics.lines[].words[]
    -> POST 到本项目的 provider-word 接口
    -> 转为内部明文 KRC 并保存
```

官方接口说明：

- [获取歌曲与歌词资源](https://doc-zh.zego.im/online-ktv-web/client-api/apis-to-obtain-songs-and-lyrics)
- [独唱方案中的逐字歌词流程](https://doc-zh.zego.im/online-ktv-web/implementation/ktv-solutions/solo)
- [服务端签名机制](https://doc-zh.zego.im/online-ktv-server/accessing-server-apis)

客户端 SDK 初始化时需要供应商下发的 AppId 与 AppSign/Token。ServerSecret 只能留在后端，用于服务端签名，不能进入网页代码。

## 本项目已提供的供应商导入接口

```http
POST /api/songs/{songId}/lyrics/provider-word
Content-Type: application/json
```

请求体示例：

```json
{
  "provider": "ZEGO Online KTV",
  "externalId": "supplier-song-id",
  "wordLyrics": {
    "lines": [
      {
        "begin_time": 1000,
        "duration": 1200,
        "content": "青花瓷",
        "words": [
          {"offset": 0, "duration": 400, "word": "青"},
          {"offset": 400, "duration": 300, "word": "花"},
          {"offset": 700, "duration": 500, "word": "瓷"}
        ]
      }
    ]
  }
}
```

该接口也接受 SDK 回调外层对象，例如 `{ "lyrics": { "lines": [...] } }` 或 `lyrics` 为 JSON 字符串。后端会转成：

```text
[1000,1200]<0,400,0>青<400,300,0>花<700,500,0>瓷
```

然后沿用现有 SQLite 保存、逐字渲染和歌词偏移功能。页面“查找歌词”弹窗中也提供了“导入供应商逐字 JSON”入口，便于在拿到测试账号后立即联调。

## 下一次拿到供应商凭据时要做的事

1. 在服务端保存 AppId、ServerSecret、VendorId，不提交到仓库，也不传给浏览器。
2. 用供应商曲库搜索把 B 站视频的标题、歌手和时长匹配成供应商 `songId`。
3. 在前端版权音乐 SDK 中申请资源并取得 `krc_token`。
4. 将 `getKrcLyricByToken` 的原始结果提交到 `provider-word` 接口。
5. 以 B 站视频的实际播放时长校验；不一致时继续使用现有的歌词加速、减速和复原。

其他供应商只要能返回每行起点、每个字的偏移和时长，同样可以新增一个很薄的适配器，不影响播放器。
