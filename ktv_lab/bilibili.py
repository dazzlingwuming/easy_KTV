from __future__ import annotations

import hashlib
import html
import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable


VIEW_API = "https://api.bilibili.com/x/web-interface/view"
PLAYURL_API = "https://api.bilibili.com/x/player/playurl"
WBI_PLAYURL_API = "https://api.bilibili.com/x/player/wbi/playurl"
NAV_API = "https://api.bilibili.com/x/web-interface/nav"
SEARCH_API = "https://api.bilibili.com/x/web-interface/search/type"
BVID_PATTERN = re.compile(r"(BV[0-9A-Za-z]{10})", re.IGNORECASE)
WBI_MIXIN_KEY_TABLE = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)
REQUEST_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    "Referer": "https://www.bilibili.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}


class BilibiliError(RuntimeError):
    """Raised when Bilibili metadata or media retrieval fails."""


def build_url_opener(
    cookie_file: Path | None = None,
) -> tuple[urllib.request.OpenerDirector, http.cookiejar.MozillaCookieJar]:
    filename = str(cookie_file.resolve()) if cookie_file else None
    jar = http.cookiejar.MozillaCookieJar(filename)
    if cookie_file and cookie_file.exists():
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except (OSError, http.cookiejar.LoadError) as exc:
            raise BilibiliError(f"无法读取登录 Cookie 文件：{cookie_file}") from exc
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar)
    )
    return opener, jar


@dataclass(frozen=True)
class AudioRepresentation:
    id: int
    bandwidth: int
    mime_type: str
    codecs: str
    kind: str
    base_url: str
    backup_urls: tuple[str, ...]

    @property
    def kbps(self) -> float:
        return round(self.bandwidth / 1000.0, 1)

    @property
    def host(self) -> str:
        return urllib.parse.urlparse(self.base_url).hostname or ""

    @property
    def candidate_urls(self) -> tuple[str, ...]:
        return (self.base_url, *self.backup_urls)

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "bandwidth": self.bandwidth,
            "kbps": self.kbps,
            "mime_type": self.mime_type,
            "codecs": self.codecs,
            "host": self.host,
            "backup_count": len(self.backup_urls),
        }


@dataclass(frozen=True)
class VideoRepresentation:
    id: int
    bandwidth: int
    mime_type: str
    codecs: str
    width: int
    height: int
    frame_rate: str
    base_url: str
    backup_urls: tuple[str, ...]

    @property
    def mbps(self) -> float:
        return round(self.bandwidth / 1_000_000.0, 2)

    @property
    def host(self) -> str:
        return urllib.parse.urlparse(self.base_url).hostname or ""

    @property
    def candidate_urls(self) -> tuple[str, ...]:
        return (self.base_url, *self.backup_urls)

    @property
    def codec_family(self) -> str:
        normalized = self.codecs.casefold()
        if normalized.startswith(("avc1", "avc3")):
            return "h264"
        if normalized.startswith(("hev1", "hvc1")):
            return "hevc"
        if normalized.startswith("av01"):
            return "av1"
        return "other"

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "bandwidth": self.bandwidth,
            "mbps": self.mbps,
            "mime_type": self.mime_type,
            "codecs": self.codecs,
            "codec_family": self.codec_family,
            "width": self.width,
            "height": self.height,
            "frame_rate": self.frame_rate,
            "host": self.host,
            "backup_count": len(self.backup_urls),
        }


@dataclass(frozen=True)
class VideoResource:
    bvid: str
    cid: int
    page: int
    pages: int
    title: str
    owner: str
    duration: float
    source_url: str
    cover_url: str
    video: tuple[VideoRepresentation, ...]
    audio: tuple[AudioRepresentation, ...]

    def public_dict(self) -> dict[str, Any]:
        return {
            "bvid": self.bvid,
            "cid": self.cid,
            "page": self.page,
            "pages": self.pages,
            "title": self.title,
            "owner": self.owner,
            "duration": self.duration,
            "source_url": self.source_url,
            "cover_url": self.cover_url,
            "video": [item.public_dict() for item in self.video],
            "audio": [item.public_dict() for item in self.audio],
        }


@dataclass(frozen=True)
class BilibiliSearchResult:
    bvid: str
    title: str
    clean_title: str
    owner: str
    owner_id: int
    duration: float
    cover_url: str
    plays: int
    published_at: int
    description: str
    tags: tuple[str, ...]

    @property
    def source_url(self) -> str:
        return f"https://www.bilibili.com/video/{self.bvid}"

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": f"bili-{self.bvid.lower()}",
            "bvid": self.bvid,
            "title": self.title,
            "cleanTitle": self.clean_title,
            "artist": "",
            "sourceOwner": self.owner,
            "ownerId": self.owner_id,
            "duration": _format_duration(self.duration),
            "durationSeconds": self.duration,
            "coverUrl": self.cover_url,
            "plays": self.plays,
            "publishedAt": self.published_at,
            "description": self.description,
            "tags": list(self.tags),
            "sourceUrl": self.source_url,
            "source": "Bilibili",
            "ready": False,
            "remote": True,
            "quality": "待读取 DASH 档位",
        }


@dataclass(frozen=True)
class BilibiliSearchPage:
    query: str
    page: int
    page_size: int
    total: int
    results: tuple[BilibiliSearchResult, ...]

    def public_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "page": self.page,
            "pageSize": self.page_size,
            "total": self.total,
            "results": [item.public_dict() for item in self.results],
        }


def extract_bvid(value: str) -> str:
    match = BVID_PATTERN.search(value.strip())
    if not match:
        raise BilibiliError(f"无法从输入中识别 BVID：{value}")
    raw = match.group(1)
    return f"BV{raw[2:]}"


def _request_json(
    url: str,
    timeout: float = 20.0,
    *,
    opener: urllib.request.OpenerDirector | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={**REQUEST_HEADERS, **(headers or {})},
    )
    try:
        if opener is None:
            response_context = urllib.request.urlopen(request, timeout=timeout)
        else:
            response_context = opener.open(request, timeout=timeout)
        with response_context as response:
            charset = response.headers.get_content_charset() or "utf-8"
            payload = json.loads(response.read().decode(charset))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        raise BilibiliError(f"请求失败：{url}\n{exc}") from exc

    code = payload.get("code", 0)
    if code != 0:
        message = payload.get("message") or payload.get("msg") or "未知错误"
        raise BilibiliError(f"Bilibili API 返回错误 {code}：{message}")
    return payload


def _strip_html(value: object) -> str:
    return html.unescape(
        re.sub(r"<[^>]+>", "", str(value or ""))
    ).strip()


def clean_music_title(value: object) -> str:
    """Remove common Bilibili presentation noise without inventing metadata."""

    text = _strip_html(value)
    text = re.sub(
        r"[【\[][^】\]]*(?:4k|8k|hdr|hi-?res|无损|修复|画质|音质|"
        r"字幕|歌词|完整版|收藏级|珍藏|超清)[^】\]]*[】\]]",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"[（(][^）)]*(?:4k|8k|hdr|hi-?res|无损|修复|画质|音质|"
        r"字幕|完整版)[^）)]*[）)]",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[《》「」『』“”\"'【】\[\]]", " ", text)
    text = re.sub(
        r"(?:(?<![A-Za-z])(?:mv|pv|amv|official|video|audio)"
        r"(?![A-Za-z])|(?<!\d)\d{3,4}p(?![A-Za-z0-9])|"
        r"(?<!\d)\d{2,3}fps(?![A-Za-z0-9])|官方|完整版|高清|超清|"
        r"无损(?:音质)?|高音质|Hi-?Res|修复版|重制版|歌词版|"
        r"中字|单曲循环)",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[|｜/_—–-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_duration(value: object) -> float:
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = str(value or "").strip()
    if not text:
        return 0.0
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return max(0.0, float(text))
    try:
        parts = [float(item) for item in text.split(":")]
    except ValueError:
        return 0.0
    if len(parts) == 2:
        return max(0.0, parts[0] * 60 + parts[1])
    if len(parts) == 3:
        return max(0.0, parts[0] * 3600 + parts[1] * 60 + parts[2])
    return 0.0


def _format_duration(seconds: float) -> str:
    total = max(0, round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _normalize_cover_url(value: object) -> str:
    url = str(value or "").strip()
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("http://"):
        return f"https://{url.removeprefix('http://')}"
    return url if url.startswith("https://") else ""


def _wbi_mixin_key(
    opener: urllib.request.OpenerDirector,
) -> str:
    nav_payload = _request_json(NAV_API, opener=opener)
    wbi_image = (nav_payload.get("data") or {}).get("wbi_img") or {}

    def path_key(value: object) -> str:
        path = urllib.parse.urlparse(str(value or "")).path
        return Path(path).stem

    source = (
        f"{path_key(wbi_image.get('img_url'))}"
        f"{path_key(wbi_image.get('sub_url'))}"
    )
    if len(source) < 64:
        raise BilibiliError("Bilibili 没有返回可用的 WBI 密钥")
    return "".join(source[index] for index in WBI_MIXIN_KEY_TABLE)[:32]


def _create_wbi_query(
    params: dict[str, object],
    mixin_key: str,
    *,
    timestamp: int | None = None,
) -> str:
    cleaned: dict[str, str] = {}
    for key, value in params.items():
        if value is None or value == "":
            continue
        cleaned[key] = re.sub(r"[!'()*]", "", str(value))
    cleaned["wts"] = str(timestamp or int(time.time()))
    query = "&".join(
        f"{urllib.parse.quote(key, safe='')}="
        f"{urllib.parse.quote(cleaned[key], safe='')}"
        for key in sorted(cleaned)
    )
    signature = hashlib.md5(
        f"{query}{mixin_key}".encode("utf-8")
    ).hexdigest()
    return f"{query}&w_rid={signature}"


def search_videos(
    query: str,
    *,
    page: int = 1,
    page_size: int = 24,
    cookie_file: Path | None = None,
) -> BilibiliSearchPage:
    normalized_query = re.sub(r"\s+", " ", query).strip()
    if not normalized_query:
        raise ValueError("搜索关键词不能为空")
    if len(normalized_query) > 100:
        raise ValueError("搜索关键词不能超过 100 个字符")
    if page < 1:
        raise ValueError("page 必须大于等于 1")
    page_size = min(42, max(1, page_size))

    direct_bvid = BVID_PATTERN.search(normalized_query)
    if direct_bvid:
        resource = resolve_video(
            direct_bvid.group(1),
            cookie_file=cookie_file,
        )
        result = BilibiliSearchResult(
            bvid=resource.bvid,
            title=resource.title,
            clean_title=clean_music_title(resource.title),
            owner=resource.owner,
            owner_id=0,
            duration=resource.duration,
            cover_url=resource.cover_url,
            plays=0,
            published_at=0,
            description="",
            tags=(),
        )
        return BilibiliSearchPage(
            query=normalized_query,
            page=1,
            page_size=1,
            total=1,
            results=(result,),
        )

    params = {
        "__refresh__": "true",
        "page": page,
        "page_size": page_size,
        "platform": "pc",
        "highlight": 1,
        "single_column": 0,
        "keyword": normalized_query,
        "search_type": "video",
        "dynamic_offset": 0,
        "preload": "true",
        "com2co": "true",
    }
    opener, _ = build_url_opener(cookie_file)
    referer = (
        "https://search.bilibili.com/all?keyword="
        f"{urllib.parse.quote(normalized_query)}"
    )
    payload = _request_json(
        f"{SEARCH_API}?{urllib.parse.urlencode(params)}",
        opener=opener,
        headers={
            "Cookie": "buvid3=0",
            "Referer": referer,
        },
    )
    data = payload.get("data") or {}
    found: list[BilibiliSearchResult] = []
    for item in data.get("result") or []:
        bvid = str(item.get("bvid") or "").strip()
        if not BVID_PATTERN.fullmatch(bvid):
            continue
        raw_title = _strip_html(item.get("title"))
        tags = tuple(
            tag.strip()
            for tag in str(item.get("tag") or "").split(",")
            if tag.strip()
        )
        found.append(
            BilibiliSearchResult(
                bvid=bvid,
                title=raw_title,
                clean_title=clean_music_title(raw_title) or raw_title,
                owner=_strip_html(item.get("author") or item.get("uname")),
                owner_id=int(item.get("mid") or item.get("uid") or 0),
                duration=_parse_duration(item.get("duration")),
                cover_url=_normalize_cover_url(item.get("pic")),
                plays=int(item.get("play") or 0)
                if str(item.get("play") or "0").isdigit()
                else 0,
                published_at=int(item.get("pubdate") or 0),
                description=_strip_html(item.get("description")),
                tags=tags,
            )
        )
    return BilibiliSearchPage(
        query=normalized_query,
        page=page,
        page_size=page_size,
        total=int(data.get("numResults") or len(found)),
        results=tuple(found),
    )


def _stream_from_dict(item: dict[str, Any], kind: str) -> AudioRepresentation:
    base_url = item.get("baseUrl") or item.get("base_url") or ""
    backup = item.get("backupUrl") or item.get("backup_url") or []
    if not base_url:
        raise BilibiliError("音频表示缺少 baseUrl")
    return AudioRepresentation(
        id=int(item.get("id", 0)),
        bandwidth=int(item.get("bandwidth", 0)),
        mime_type=str(item.get("mimeType") or item.get("mime_type") or ""),
        codecs=str(item.get("codecs") or ""),
        kind=kind,
        base_url=str(base_url),
        backup_urls=tuple(str(url) for url in backup if url),
    )


def _collect_audio(play_data: dict[str, Any]) -> tuple[AudioRepresentation, ...]:
    dash = play_data.get("dash") or {}
    found: list[AudioRepresentation] = []

    for item in dash.get("audio") or []:
        found.append(_stream_from_dict(item, "regular"))

    dolby = dash.get("dolby") or {}
    dolby_audio = dolby.get("audio")
    if isinstance(dolby_audio, dict):
        found.append(_stream_from_dict(dolby_audio, "dolby"))
    elif isinstance(dolby_audio, list):
        found.extend(_stream_from_dict(item, "dolby") for item in dolby_audio)

    flac = dash.get("flac") or {}
    flac_audio = flac.get("audio")
    if isinstance(flac_audio, dict):
        found.append(_stream_from_dict(flac_audio, "flac"))
    elif isinstance(flac_audio, list):
        found.extend(_stream_from_dict(item, "flac") for item in flac_audio)

    unique: dict[tuple[int, str, str], AudioRepresentation] = {}
    for item in found:
        unique[(item.id, item.kind, item.base_url)] = item
    return tuple(unique.values())


def _video_stream_from_dict(item: dict[str, Any]) -> VideoRepresentation:
    base_url = item.get("baseUrl") or item.get("base_url") or ""
    backup = item.get("backupUrl") or item.get("backup_url") or []
    if not base_url:
        raise BilibiliError("视频表示缺少 baseUrl")
    return VideoRepresentation(
        id=int(item.get("id", 0)),
        bandwidth=int(item.get("bandwidth", 0)),
        mime_type=str(item.get("mimeType") or item.get("mime_type") or ""),
        codecs=str(item.get("codecs") or ""),
        width=int(item.get("width") or 0),
        height=int(item.get("height") or 0),
        frame_rate=str(item.get("frameRate") or item.get("frame_rate") or ""),
        base_url=str(base_url),
        backup_urls=tuple(str(url) for url in backup if url),
    )


def _collect_video(play_data: dict[str, Any]) -> tuple[VideoRepresentation, ...]:
    dash = play_data.get("dash") or {}
    unique: dict[tuple[int, str, str], VideoRepresentation] = {}
    for raw in dash.get("video") or []:
        item = _video_stream_from_dict(raw)
        unique[(item.id, item.codecs, item.base_url)] = item
    return tuple(unique.values())


def resolve_video(
    source: str,
    *,
    page: int = 1,
    fnval: int = 4048,
    cookie_file: Path | None = None,
) -> VideoResource:
    bvid = extract_bvid(source)
    opener, _ = build_url_opener(cookie_file)
    view_url = f"{VIEW_API}?{urllib.parse.urlencode({'bvid': bvid})}"
    view_payload = _request_json(view_url, opener=opener)
    view_data = view_payload.get("data") or {}
    pages = view_data.get("pages") or []
    if not pages:
        raise BilibiliError("视频没有可播放的分 P 信息")
    if page < 1 or page > len(pages):
        raise BilibiliError(f"分 P 超出范围：请求 {page}，实际共有 {len(pages)} P")

    page_data = pages[page - 1]
    cid = int(page_data["cid"])
    play_params = {
        "bvid": bvid,
        "cid": cid,
        "fnval": fnval,
        "fnver": 0,
        "fourk": 1,
        "qn": 127,
    }
    try:
        signed_query = _create_wbi_query(
            play_params,
            _wbi_mixin_key(opener),
        )
        play_payload = _request_json(
            f"{WBI_PLAYURL_API}?{signed_query}",
            opener=opener,
        )
    except BilibiliError:
        # 匿名环境或接口灰度期间保留旧 playurl 作为兼容回退。
        query = urllib.parse.urlencode(play_params)
        play_payload = _request_json(
            f"{PLAYURL_API}?{query}",
            opener=opener,
        )
    play_data = play_payload.get("data") or {}
    video = _collect_video(play_data)
    audio = _collect_audio(play_data)
    if not audio:
        raise BilibiliError("playurl 没有返回 DASH 音频；可能需要登录或内容受限")

    owner = view_data.get("owner") or {}
    page_title = str(page_data.get("part") or "").strip()
    video_title = str(view_data.get("title") or bvid).strip()
    title = page_title if len(pages) > 1 and page_title else video_title
    duration = float(page_data.get("duration") or view_data.get("duration") or 0)
    return VideoResource(
        bvid=bvid,
        cid=cid,
        page=page,
        pages=len(pages),
        title=title,
        owner=str(owner.get("name") or ""),
        duration=duration,
        source_url=f"https://www.bilibili.com/video/{bvid}?p={page}",
        cover_url=str(view_data.get("pic") or ""),
        video=video,
        audio=audio,
    )


def choose_audio(
    streams: Iterable[AudioRepresentation],
    *,
    audio_id: int | None = None,
) -> AudioRepresentation:
    candidates = list(streams)
    if audio_id is not None:
        matching = [item for item in candidates if item.id == audio_id]
        if not matching:
            available = ", ".join(str(item.id) for item in candidates)
            raise BilibiliError(
                f"没有音频 ID {audio_id}；当前可用 ID：{available}"
            )
        candidates = matching

    if not candidates:
        raise BilibiliError("没有可选择的音频表示")

    kind_rank = {"regular": 0, "dolby": 1, "flac": 2}
    return max(
        candidates,
        key=lambda item: (
            kind_rank.get(item.kind, 0),
            item.bandwidth,
            item.id,
        ),
    )


def choose_video(
    streams: Iterable[VideoRepresentation],
    *,
    video_id: int | None = None,
    max_height: int = 1080,
) -> VideoRepresentation:
    candidates = list(streams)
    if video_id is not None:
        matching = [item for item in candidates if item.id == video_id]
        if not matching:
            available = ", ".join(str(item.id) for item in candidates)
            raise BilibiliError(
                f"没有视频 ID {video_id}；当前可用 ID：{available}"
            )
        candidates = matching

    if not candidates:
        raise BilibiliError("没有可选择的视频表示")
    if max_height < 1:
        raise ValueError("max_height 必须大于等于 1")

    within_limit = [item for item in candidates if item.height <= max_height]
    if within_limit:
        candidates = within_limit
    else:
        lowest_height = min(item.height for item in candidates)
        candidates = [
            item for item in candidates if item.height == lowest_height
        ]

    codec_rank = {"h264": 3, "hevc": 2, "av1": 1, "other": 0}
    return max(
        candidates,
        key=lambda item: (
            item.height,
            codec_rank[item.codec_family],
            item.bandwidth,
            item.width,
        ),
    )


def _expected_total_bytes(response: Any, start_offset: int) -> int | None:
    """Read a best-effort complete length without trusting a CDN blindly."""
    headers = getattr(response, "headers", None)
    content_range = headers.get("Content-Range", "") if headers else ""
    match = re.search(r"/(\d+)$", str(content_range))
    if match:
        return int(match.group(1))
    content_length = headers.get("Content-Length", "") if headers else ""
    try:
        length = int(content_length)
    except (TypeError, ValueError):
        return None
    return max(0, start_offset) + length


def _download_representation(
    candidate_urls: Iterable[str],
    destination: Path,
    *,
    timeout: float,
    cookie_file: Path | None,
    failure_label: str,
    cancel_check: Callable[[], None] | None,
) -> Path:
    """Download a DASH representation with Range resume and atomic finalize.

    ``.part`` is intentionally retained on transient CDN errors and process
    restarts.  A fresh metadata resolve can provide a new signed URL; when its
    server honours ``Range`` we append from the retained offset, otherwise a
    200 response safely starts the partial file over instead of concatenating
    two whole resources.
    """
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.stat().st_size > 0:
        return destination

    partial = destination.with_suffix(f"{destination.suffix}.part")
    errors: list[str] = []
    opener, _ = build_url_opener(cookie_file)
    for url in candidate_urls:
        if cancel_check is not None:
            cancel_check()
        previous_size = partial.stat().st_size if partial.exists() else 0
        headers = dict(REQUEST_HEADERS)
        if previous_size > 0:
            headers["Range"] = f"bytes={previous_size}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(request, timeout=timeout) as response:
                # Do not evaluate ``getcode`` as a ``getattr`` default: some
                # compliant response wrappers expose ``status`` only.
                status_value = getattr(response, "status", None)
                if status_value is None:
                    status_value = response.getcode()
                status = int(status_value)
                append = previous_size > 0 and status == 206
                start_offset = previous_size if append else 0
                expected_total = _expected_total_bytes(response, start_offset)
                with partial.open("ab" if append else "wb") as output:
                    while True:
                        if cancel_check is not None:
                            cancel_check()
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
            if partial.stat().st_size == 0:
                raise BilibiliError("CDN 返回了空文件")
            if (
                expected_total is not None
                and partial.stat().st_size != expected_total
            ):
                raise BilibiliError(
                    "CDN 连接在完整媒体到达前结束："
                    f"实际 {partial.stat().st_size} bytes，"
                    f"期望 {expected_total} bytes"
                )
            os.replace(partial, destination)
            return destination
        except (OSError, urllib.error.URLError, BilibiliError) as exc:
            errors.append(f"{urllib.parse.urlparse(url).hostname}: {exc}")

    raise BilibiliError(f"所有{failure_label} CDN 地址都下载失败：\n" + "\n".join(errors))


def download_audio(
    stream: AudioRepresentation,
    destination: Path,
    *,
    timeout: float = 45.0,
    cookie_file: Path | None = None,
    cancel_check: Callable[[], None] | None = None,
) -> Path:
    return _download_representation(
        stream.candidate_urls,
        destination,
        timeout=timeout,
        cookie_file=cookie_file,
        failure_label="音频",
        cancel_check=cancel_check,
    )


def download_video(
    stream: VideoRepresentation,
    destination: Path,
    *,
    timeout: float = 45.0,
    cookie_file: Path | None = None,
    cancel_check: Callable[[], None] | None = None,
) -> Path:
    return _download_representation(
        stream.candidate_urls,
        destination,
        timeout=timeout,
        cookie_file=cookie_file,
        failure_label="视频",
        cancel_check=cancel_check,
    )
