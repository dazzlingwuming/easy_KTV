from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import threading
import time
import urllib.parse
import uuid
import webbrowser
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import qrcode
from qrcode.constants import ERROR_CORRECT_Q
from qrcode.image.svg import SvgPathFillImage

from .android_storage import (
    AndroidStorageUnavailable,
    desktop_storage_state,
    select_storage_volume,
    storage_volumes,
)
from .auth import (
    clear_pending_qr_login,
    has_pending_qr_login,
    poll_qr_login_once,
    start_qr_login,
    verify_login,
)
from .bilibili import (
    BilibiliError,
    choose_audio,
    choose_video,
    resolve_video,
    search_videos,
)
from .catalog import (
    LibraryStore,
    RoomPermissionError,
    RoomRevisionConflict,
)
from .importer import ImportManager, ImportOptions
from .lyrics import (
    LyricCandidate,
    LyricError,
    parse_lrc,
    search_lyrics,
    zego_word_payload_to_krc,
)
from .library_portability import (
    migrate_portable_library,
    reindex_portable_library,
    write_lyrics_sidecar,
)


PROJECT_ROOT = Path(
    os.environ.get("KTV_PROJECT_ROOT", Path(__file__).resolve().parent.parent)
).expanduser().resolve()
WEB_ROOT = Path(
    os.environ.get("KTV_WEB_ROOT", PROJECT_ROOT / "web")
).expanduser().resolve()
MEDIA_ROOT = Path(
    os.environ.get("KTV_MEDIA_ROOT", PROJECT_ROOT / "library")
).expanduser().resolve()
PRIVATE_ROOT = Path(
    os.environ.get("KTV_PRIVATE_ROOT", PROJECT_ROOT / ".private")
).expanduser().resolve()
CATALOG_PATH = Path(
    os.environ.get("KTV_CATALOG_PATH", MEDIA_ROOT / "ktv.sqlite3")
).expanduser().resolve()
STORAGE_STATE_FILE = Path(
    os.environ.get("KTV_STORAGE_STATE_FILE", PROJECT_ROOT / ".storage-state.json")
).expanduser().resolve()
DEFAULT_COOKIE_FILE = PRIVATE_ROOT / "bilibili.cookies.txt"
DEFAULT_LOGIN_PENDING_FILE = PRIVATE_ROOT / "bilibili-login.json"
DEFAULT_LOGIN_PENDING_COOKIE_FILE = (
    PRIVATE_ROOT / "bilibili-login.cookies.txt"
)
DEFAULT_LOGIN_QR_FILE = PRIVATE_ROOT / "bilibili-login-qr.svg"
DEFAULT_ROOM_ID = "03"
ROOM_SESSION_COOKIE = "shengyu_ktv_session"
HOST_SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
GUEST_SESSION_TTL_SECONDS = 12 * 60 * 60
JOIN_TOKEN_TTL_SECONDS = 15 * 60
STORAGE_SUMMARY_CACHE_SECONDS = 2.0
_VIDEO_STORAGE_SUFFIXES = frozenset({
    ".m4s", ".mp4", ".mkv", ".mov", ".ts", ".webm", ".avi",
})
_AUDIO_STORAGE_SUFFIXES = frozenset({
    ".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav",
})


class RoomAuthenticationError(PermissionError):
    """Raised when a room API request has no valid bearer session."""


def _storage_file_kind(path: Path) -> str:
    """Classify a stored file for the local-library usage card."""
    suffix = path.suffix.casefold()
    name = path.name.casefold()
    # Bilibili DASH stores both streams as .m4s.  The importer gives those
    # files explicit names, so check audio before the generic video suffix.
    if suffix in _AUDIO_STORAGE_SUFFIXES or (
        suffix == ".m4s" and "audio" in name
    ):
        return "audio"
    if suffix in _VIDEO_STORAGE_SUFFIXES:
        return "video"
    return "other"


def _collect_storage_summary(media_root: Path) -> dict[str, Any]:
    """Return real disk and library usage without trusting UI placeholders.

    The disk figures describe the volume which contains ``library``.  Media
    figures are calculated from the actual files currently under that folder,
    including files retained while an import is being processed.
    """
    root = media_root.resolve()
    disk_path = root
    while not disk_path.exists() and disk_path != disk_path.parent:
        disk_path = disk_path.parent
    try:
        disk = shutil.disk_usage(disk_path)
        total_bytes = int(disk.total)
        free_bytes = int(disk.free)
        used_bytes = int(disk.used)
    except OSError:
        total_bytes = 0
        free_bytes = 0
        used_bytes = 0

    totals = {"video": 0, "audio": 0, "other": 0}
    cached_song_ids: set[str] = set()
    if root.is_dir():
        try:
            paths = root.rglob("*")
            for path in paths:
                try:
                    if not path.is_file():
                        continue
                    size = max(0, int(path.stat().st_size))
                    relative = path.relative_to(root)
                except (OSError, ValueError):
                    continue
                kind = _storage_file_kind(path)
                totals[kind] += size
                if (
                    kind in {"video", "audio"}
                    and len(relative.parts) >= 2
                    and not relative.parts[0].startswith(".")
                ):
                    cached_song_ids.add(relative.parts[0])
        except OSError:
            # A concurrent import/delete may briefly change a directory while
            # it is being scanned.  The next short-lived cache refresh will
            # retry, while the reliable disk-free value remains available.
            pass

    library_bytes = sum(totals.values())
    summary: dict[str, Any] = {
        "totalBytes": total_bytes,
        "freeBytes": free_bytes,
        "usedBytes": used_bytes,
        "videoBytes": totals["video"],
        "audioBytes": totals["audio"],
        "libraryOtherBytes": totals["other"],
        "libraryBytes": library_bytes,
        "cachedSongCount": len(cached_song_ids),
        "updatedAt": int(time.time() * 1000),
    }
    try:
        storage_state = json.loads(STORAGE_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        storage_state = {}
    if isinstance(storage_state, dict):
        summary.update(
            {
                key: storage_state[key]
                for key in (
                    "volumeId",
                    "displayName",
                    "mode",
                    "removable",
                    "supportsKeepOnUninstall",
                )
                if key in storage_state
            }
        )
    root_available = root.is_dir()
    configured_mode = str(summary.get("mode") or "")
    summary["mounted"] = root_available and configured_mode != "offline"
    summary["writable"] = bool(
        summary["mounted"] and os.access(root, os.W_OK)
    )
    if not summary["mounted"]:
        summary["mode"] = "offline"
        summary["totalBytes"] = 0
        summary["freeBytes"] = 0
        summary["usedBytes"] = 0
    return summary


def _local_ipv4_addresses() -> frozenset[str]:
    """Return the IPv4 addresses which identify this computer itself.

    A server bound to ``0.0.0.0`` can be reached through both 127.0.0.1 and
    its Wi-Fi address.  The latter must still be recognised as the local TV
    controller when the browser opens it, while a different LAN device must
    remain a QR-joined guest.
    """
    candidates = {"127.0.0.1"}
    try:
        candidates.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        candidates.update(
            item[4][0]
            for item in socket.getaddrinfo(
                socket.gethostname(),
                None,
                socket.AF_INET,
            )
        )
    except OSError:
        pass

    addresses: set[str] = set()
    for address in candidates:
        try:
            value = ipaddress.ip_address(address)
        except ValueError:
            continue
        if value.version == 4 and not value.is_unspecified:
            addresses.add(str(value))
    return frozenset(addresses)


def _detect_lan_ipv4() -> str | None:
    """Return a likely Wi-Fi/Ethernet IPv4 address for a local QR code."""
    candidates = {
        address
        for address in _local_ipv4_addresses()
        if not ipaddress.ip_address(address).is_loopback
        and not ipaddress.ip_address(address).is_link_local
    }
    private = [
        address
        for address in candidates
        if ipaddress.ip_address(address).is_private
    ]
    if not private:
        return None

    def priority(address: str) -> tuple[int, str]:
        value = ipaddress.ip_address(address)
        normal_private = (
            value in ipaddress.ip_network("10.0.0.0/8")
            or value in ipaddress.ip_network("172.16.0.0/12")
            or value in ipaddress.ip_network("192.168.0.0/16")
        )
        return (0 if normal_private else 1, address)

    return sorted(private, key=priority)[0]


SONG_SEED: tuple[dict[str, Any], ...] = (
    {
        "id": "song-qhc",
        "title": "青花瓷",
        "artist": "周杰伦",
        "duration": "04:04",
        "durationSeconds": 244,
        "ready": True,
        "bvid": "BV1RH4y1h7An",
        "coverUrl": (
            "https://i1.hdslb.com/bfs/archive/"
            "0fcf9090aed9d6b16593c237999bdb1650019091.png"
        ),
        "sourceOwner": "账号已注销",
        "quality": "1080P · 222 kbps",
    },
    {
        "id": "song-hl",
        "title": "后来",
        "artist": "刘若英",
        "duration": "05:41",
        "durationSeconds": 341,
        "ready": True,
        "bvid": "BV1zV411x7BH",
        "coverUrl": (
            "https://i2.hdslb.com/bfs/archive/"
            "4bd2d4cc597f5820378b757781680dc2e5496957.jpg"
        ),
    },
    {
        "id": "song-hktk",
        "title": "海阔天空",
        "artist": "BEYOND",
        "duration": "05:24",
        "durationSeconds": 324,
        "ready": True,
        "bvid": "BV1Px411G7k4",
        "coverUrl": (
            "https://i0.hdslb.com/bfs/archive/"
            "54c698749177f29792798eadea2afcbbdfb9e64f.jpg"
        ),
    },
    {
        "id": "song-xy",
        "title": "小幸运",
        "artist": "田馥甄",
        "duration": "04:36",
        "durationSeconds": 276,
        "ready": True,
        "bvid": "BV1QL4y1t7z4",
        "coverUrl": (
            "https://i0.hdslb.com/bfs/archive/"
            "fee1f0abfac2ad76b39e04d5ea9f852870b0baa3.jpg"
        ),
    },
    {
        "id": "song-r",
        "title": "如愿",
        "artist": "王菲",
        "duration": "04:25",
        "durationSeconds": 265,
        "ready": True,
    },
    {
        "id": "song-gj",
        "title": "告白气球",
        "artist": "周杰伦",
        "duration": "03:35",
        "durationSeconds": 215,
        "ready": True,
    },
    {
        "id": "song-nx",
        "title": "年少有为",
        "artist": "李荣浩",
        "duration": "04:39",
        "durationSeconds": 279,
        "ready": False,
    },
    {
        "id": "song-wm",
        "title": "屋顶",
        "artist": "周杰伦 / 温岚",
        "duration": "05:17",
        "durationSeconds": 317,
        "ready": True,
    },
    {
        "id": "song-nmd",
        "title": "你最珍贵",
        "artist": "张学友 / 高慧君",
        "duration": "04:49",
        "durationSeconds": 289,
        "ready": True,
    },
    {
        "id": "song-hry",
        "title": "红日",
        "artist": "李克勤",
        "duration": "04:51",
        "durationSeconds": 291,
        "ready": True,
    },
    {
        "id": "song-gyg",
        "title": "光阴的故事",
        "artist": "罗大佑",
        "duration": "03:55",
        "durationSeconds": 235,
        "ready": False,
    },
    {
        "id": "song-xdh",
        "title": "相爱很难",
        "artist": "张学友 / 梅艳芳",
        "duration": "03:44",
        "durationSeconds": 224,
        "ready": True,
    },
)


QUEUE_SEED: tuple[dict[str, str], ...] = ()


TASK_SEED: tuple[dict[str, Any], ...] = ()


@dataclass
class DemoState:
    """Thread-safe state for the UI prototype.

    The production design replaces this in-memory store with SQLite plus an
    event log. Keeping the preview state here makes the prototype runnable
    without adding framework or database dependencies to the audio lab.
    """

    songs: list[dict[str, Any]] = field(
        default_factory=lambda: [dict(item) for item in SONG_SEED]
    )
    queue: list[dict[str, Any]] = field(
        default_factory=lambda: [dict(item) for item in QUEUE_SEED]
    )
    tasks: list[dict[str, Any]] = field(
        default_factory=lambda: [dict(item) for item in TASK_SEED]
    )
    player: dict[str, Any] = field(
        default_factory=lambda: {
            "status": "paused",
            "songId": "",
            "queueItemId": "",
            "singer": "",
            "mode": "accompaniment",
            "positionSeconds": 78,
            "pitch": 0,
            "tempo": 1.0,
            "musicVolume": 82,
        }
    )
    _lock: threading.RLock = field(
        default_factory=threading.RLock,
        repr=False,
    )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": 2,
                "serverTime": int(time.time()),
                "songs": [dict(item) for item in self.songs],
                "queue": [dict(item) for item in self.queue],
                "tasks": [dict(item) for item in self.tasks],
                "player": dict(self.player),
            }

    def merge_songs(self, songs: list[dict[str, Any]]) -> None:
        with self._lock:
            positions = {
                str(item.get("id")): index
                for index, item in enumerate(self.songs)
            }
            for incoming in songs:
                song_id = str(incoming.get("id") or "")
                if not song_id:
                    continue
                if song_id in positions:
                    index = positions[song_id]
                    self.songs[index] = {
                        **self.songs[index],
                        **dict(incoming),
                    }
                else:
                    positions[song_id] = len(self.songs)
                    self.songs.append(dict(incoming))

    def merge_tasks(self, tasks: list[dict[str, Any]]) -> None:
        with self._lock:
            positions = {
                str(item.get("id")): index
                for index, item in enumerate(self.tasks)
            }
            for incoming in tasks:
                task_id = str(incoming.get("id") or "")
                if not task_id:
                    continue
                if task_id in positions:
                    index = positions[task_id]
                    self.tasks[index] = {
                        **self.tasks[index],
                        **dict(incoming),
                    }
                else:
                    self.tasks.insert(0, dict(incoming))
                    positions = {
                        str(item.get("id")): index
                        for index, item in enumerate(self.tasks)
                    }

    def delete_song(self, song_id: str) -> dict[str, Any]:
        """Remove a library song from room state and its dependent entries.

        The active song intentionally cannot be deleted: a KTV room should
        never make the player lose its current media halfway through a song.
        Pending orders for a removed version are discarded with it.
        """
        with self._lock:
            if str(self.player.get("songId") or "") == song_id:
                raise ValueError("正在演唱或待唱这首歌，请先切换歌曲后再删除")
            index = next(
                (
                    position
                    for position, item in enumerate(self.songs)
                    if item.get("id") == song_id
                ),
                None,
            )
            if index is None:
                raise KeyError(f"曲库中不存在歌曲：{song_id}")
            song = self.songs.pop(index)
            previous_queue_count = len(self.queue)
            previous_task_count = len(self.tasks)
            self.queue[:] = [
                item for item in self.queue
                if item.get("songId") != song_id
            ]
            self.tasks[:] = [
                item for item in self.tasks
                if item.get("songId") != song_id
            ]
            return {
                "song": dict(song),
                "removedQueue": previous_queue_count - len(self.queue),
                "removedTasks": previous_task_count - len(self.tasks),
            }

    def search_songs(self, query: str) -> list[dict[str, Any]]:
        normalized = query.casefold().strip()
        with self._lock:
            if not normalized:
                return [dict(item) for item in self.songs]
            return [
                dict(item)
                for item in self.songs
                if normalized
                in " ".join(
                    (
                        str(item.get("title", "")),
                        str(item.get("artist", "")),
                        str(item.get("bvid", "")),
                    )
                ).casefold()
            ]

    def add_to_queue(self, song_id: str, singer: str) -> dict[str, Any]:
        with self._lock:
            song = next(
                (item for item in self.songs if item["id"] == song_id),
                None,
            )
            if song is None:
                raise KeyError(f"曲库中不存在歌曲：{song_id}")
            item = {
                "id": f"queue-{uuid.uuid4().hex[:10]}",
                "songId": song_id,
                "singer": (singer.strip() or "本桌")[:12],
            }
            self.queue.append(item)
            return dict(item)

    def remove_from_queue(self, queue_id: str) -> dict[str, Any]:
        with self._lock:
            index = next(
                (
                    position
                    for position, item in enumerate(self.queue)
                    if item["id"] == queue_id
                ),
                None,
            )
            if index is None:
                raise KeyError(f"已点队列中不存在：{queue_id}")
            return self.queue.pop(index)

    def clear_queue(self) -> int:
        with self._lock:
            removed = len(self.queue)
            self.queue.clear()
            return removed

    def prioritize(self, queue_id: str) -> dict[str, Any]:
        with self._lock:
            item = self.remove_from_queue(queue_id)
            self.queue.insert(0, item)
            return dict(item)

    def _take_queue_item_for_player(
        self,
        queue_item_id: str,
        song_id: str,
        *,
        allow_song_match: bool = False,
    ) -> dict[str, Any] | None:
        """Consume exactly one pending entry when it becomes current.

        Queue entries represent *upcoming* songs only.  The active song is
        stored on ``player`` so that the room screen, the MV screen, and
        phone ordering clients all see the same pending list.
        """
        index: int | None = None
        if queue_item_id:
            index = next(
                (
                    position
                    for position, item in enumerate(self.queue)
                    if item["id"] == queue_item_id
                ),
                None,
            )
            if index is None:
                raise KeyError(f"已点队列中不存在：{queue_item_id}")
            if self.queue[index]["songId"] != song_id:
                raise ValueError("待唱条目与切换歌曲不一致")
        elif allow_song_match:
            index = next(
                (
                    position
                    for position, item in enumerate(self.queue)
                    if item["songId"] == song_id
                ),
                None,
            )
        if index is None:
            return None
        return self.queue.pop(index)

    def control_player(
        self,
        action: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            song_id = str(payload.get("songId", "")).strip()
            queue_item_id = str(payload.get("queueItemId", "")).strip()
            previous_song_id = str(self.player.get("songId") or "")
            if song_id and not any(
                item["id"] == song_id for item in self.songs
            ):
                raise ValueError("songId 不在当前曲库中")
            queue_item: dict[str, Any] | None = None
            if action == "toggle":
                self.player["status"] = (
                    "paused"
                    if self.player["status"] == "playing"
                    else "playing"
                )
            elif action == "play":
                already_current = (
                    queue_item_id
                    and queue_item_id
                    == str(self.player.get("queueItemId") or "")
                    and song_id == previous_song_id
                )
                if queue_item_id and not already_current:
                    if not song_id:
                        raise ValueError("开始演唱需要 songId")
                    queue_item = self._take_queue_item_for_player(
                        queue_item_id,
                        song_id,
                    )
                self.player["status"] = "playing"
            elif action == "pause":
                self.player["status"] = "paused"
            elif action == "mode":
                mode = str(payload.get("mode", ""))
                if mode not in {"original", "accompaniment"}:
                    raise ValueError("mode 必须是 original 或 accompaniment")
                self.player["mode"] = mode
            elif action == "seek":
                position = max(0.0, float(payload.get("positionSeconds", 0)))
                self.player["positionSeconds"] = position
            elif action == "replay":
                self.player["positionSeconds"] = 0
            elif action == "next":
                if not song_id:
                    raise ValueError("切歌需要 songId")
                queue_item = self._take_queue_item_for_player(
                    queue_item_id,
                    song_id,
                    # Compatibility for an older client that only sends a
                    # song ID.  New clients always send the queue item ID.
                    allow_song_match=not queue_item_id,
                )
                self.player["status"] = "playing"
                self.player["positionSeconds"] = 0
            else:
                raise ValueError(f"不支持的播放控制：{action}")
            if song_id:
                self.player["songId"] = song_id
            if queue_item is not None:
                self.player["queueItemId"] = queue_item["id"]
                self.player["singer"] = queue_item["singer"]
            elif (
                action in {"play", "next"}
                and song_id
                and (action == "next" or previous_song_id != song_id)
            ):
                self.player["queueItemId"] = ""
                self.player["singer"] = str(
                    payload.get("singer") or "本桌"
                ).strip()[:12]
            if "positionSeconds" in payload and action != "next":
                self.player["positionSeconds"] = max(
                    0.0,
                    float(payload["positionSeconds"]),
                )
            return dict(self.player)


class KtvRequestHandler(SimpleHTTPRequestHandler):
    server_version = "KtvPreview/0.7"
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".m4s": "video/mp4",
        ".m4a": "audio/mp4",
        ".flac": "audio/flac",
        ".wav": "audio/wav",
    }

    def __init__(
        self,
        *args: Any,
        state: DemoState,
        store: LibraryStore,
        importer: ImportManager,
        **kwargs: Any,
    ) -> None:
        self.state = state
        self.store = store
        self.importer = importer
        self._pending_cookies: list[str] = []
        self._cached_session: dict[str, Any] | None = None
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def _refresh_persistent_state(self) -> None:
        stored_songs = self.store.list_songs()
        stored_tasks = self.store.list_jobs()
        stored_song_ids = {str(song["id"]) for song in stored_songs}
        stored_task_ids = {str(task["id"]) for task in stored_tasks}
        seed_song_ids = {str(song["id"]) for song in SONG_SEED}
        with self.state._lock:
            # ``merge_*`` is intentionally additive for the offline demo.  A
            # deleted persistent catalog item, however, must not reappear on
            # the next bootstrap because an old in-process preview cache kept
            # a copy of it.
            self.state.songs[:] = [
                item
                for item in self.state.songs
                if str(item.get("id") or "") in seed_song_ids
                or str(item.get("id") or "") in stored_song_ids
            ]
            self.state.tasks[:] = [
                item
                for item in self.state.tasks
                if not str(item.get("id") or "").startswith("job-")
                or str(item.get("id") or "") in stored_task_ids
            ]
        self.state.merge_songs(stored_songs)
        self.state.merge_tasks(stored_tasks)
        room_snapshot = self.store.room_snapshot(DEFAULT_ROOM_ID)
        with self.state._lock:
            # DemoState remains useful to old unit tests and for seeded preview
            # songs, but the running web service treats SQLite as the source of
            # truth for room queue/player state.
            self.state.queue = [dict(item) for item in room_snapshot["queue"]]
            self.state.player = dict(room_snapshot["player"])

    @staticmethod
    def _public_session(session: dict[str, Any]) -> dict[str, Any]:
        return {
            "role": session["role"],
            "displayName": session.get("displayName", ""),
            "expiresAt": session.get("expiresAt"),
        }

    def _request_session_token(self) -> str:
        header_token = self.headers.get("X-KTV-Session", "").strip()
        if header_token:
            return header_token[:512]
        try:
            cookies = SimpleCookie()
            cookies.load(self.headers.get("Cookie", ""))
        except (TypeError, ValueError):
            return ""
        morsel = cookies.get(ROOM_SESSION_COOKIE)
        return morsel.value[:512] if morsel is not None else ""

    def _current_session(self) -> dict[str, Any] | None:
        if self._cached_session is not None:
            return self._cached_session
        session = self.store.get_session(self._request_session_token())
        if session is not None:
            self._cached_session = session
        return session

    def _queue_session_cookie(
        self,
        token: str,
        *,
        max_age: int,
    ) -> None:
        safe_token = str(token or "").strip()
        if not safe_token:
            return
        self._pending_cookies.append(
            f"{ROOM_SESSION_COOKIE}={safe_token}; Path=/; Max-Age={max(1, int(max_age))}; "
            "HttpOnly; SameSite=Lax"
        )

    def _is_local_host_client(self) -> bool:
        try:
            client = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        if client.is_loopback:
            return True
        local_addresses = getattr(self.server, "local_ipv4_addresses", ())
        return client.version == 4 and str(client) in local_addresses

    def _ensure_local_host_session(self) -> dict[str, Any] | None:
        """Issue a host cookie only to the process running the TV UI.

        A QR guest visits ``/room/<id>`` and never receives this cookie.  A
        random LAN visitor opening the root URL also cannot bootstrap a host
        session, which keeps client-side hidden buttons from becoming the only
        authorization boundary.
        """
        existing = self._current_session()
        if existing is not None:
            return existing
        if not self._is_local_host_client():
            return None
        created = self.store.create_session(
            DEFAULT_ROOM_ID,
            role="host",
            display_name="本机主控",
            ttl_seconds=HOST_SESSION_TTL_SECONDS,
        )
        self._queue_session_cookie(
            created["token"],
            max_age=HOST_SESSION_TTL_SECONDS,
        )
        self._cached_session = {
            key: value
            for key, value in created.items()
            if key != "token"
        }
        return self._cached_session

    def _require_room_session(
        self,
        room_id: str,
        *,
        roles: set[str] | None = None,
    ) -> dict[str, Any]:
        normalized_room_id = str(room_id or "").strip().lower()
        if normalized_room_id != DEFAULT_ROOM_ID:
            raise RoomPermissionError(
                f"个人版本只支持固定 {DEFAULT_ROOM_ID} 房间"
            )
        session = self._current_session()
        if session is None:
            raise RoomAuthenticationError("请先通过包厢二维码加入，或在本机主控页面打开服务")
        if session["roomId"] != normalized_room_id:
            raise RoomPermissionError("当前会话不属于这个房间")
        if roles is not None and session["role"] not in roles:
            raise RoomPermissionError("当前设备没有执行此操作的权限")
        return session

    @staticmethod
    def _command_fields(payload: dict[str, Any]) -> tuple[int, str]:
        expected_revision = payload.get(
            "expected_revision",
            payload.get("expectedRevision"),
        )
        command_id = payload.get("command_id", payload.get("commandId"))
        if isinstance(expected_revision, bool):
            raise ValueError("expected_revision 必须是整数")
        try:
            revision = int(expected_revision)
        except (TypeError, ValueError) as exc:
            raise ValueError("每个房间写操作都必须携带 expected_revision") from exc
        return revision, str(command_id or "")

    def _bootstrap_payload(
        self,
        session: dict[str, Any],
        *,
        room_id: str = DEFAULT_ROOM_ID,
    ) -> dict[str, Any]:
        self._refresh_persistent_state()
        room_snapshot = self.store.room_snapshot(
            room_id,
            viewer_session_id=session["id"],
        )
        with self.state._lock:
            songs = [dict(item) for item in self.state.songs]
            tasks = [dict(item) for item in self.state.tasks]
        return {
            "version": 4,
            "songs": songs,
            "tasks": tasks,
            "storage": self._storage_summary(),
            "session": self._public_session(session),
            **room_snapshot,
        }

    def _storage_summary(self) -> dict[str, Any]:
        """Use a tiny shared cache so recurring room snapshots stay cheap."""
        now = time.monotonic()
        lock = getattr(self.server, "storage_summary_lock", None)
        if lock is None:
            return _collect_storage_summary(MEDIA_ROOT)
        with lock:
            cached = getattr(self.server, "storage_summary_cache", None)
            if cached is not None:
                cached_at, payload = cached
                if now - cached_at < STORAGE_SUMMARY_CACHE_SECONDS:
                    return dict(payload)
            payload = _collect_storage_summary(MEDIA_ROOT)
            self.server.storage_summary_cache = (now, payload)
            return dict(payload)

    @staticmethod
    def _storage_volumes_payload() -> dict[str, Any]:
        try:
            payload = storage_volumes()
        except AndroidStorageUnavailable:
            if os.environ.get("KTV_ANDROID_RUNTIME") == "1":
                raise
            return desktop_storage_state(MEDIA_ROOT)
        payload = dict(payload)
        payload["android"] = True
        payload["supportsSelection"] = True
        return payload

    def _invalidate_storage_summary(self) -> None:
        lock = getattr(self.server, "storage_summary_lock", None)
        if lock is None:
            return
        with lock:
            self.server.storage_summary_cache = None

    def _send_room_command(
        self,
        response: dict[str, Any],
        *,
        status: HTTPStatus = HTTPStatus.OK,
    ) -> None:
        snapshot = response.get("snapshot")
        payload = {
            key: value
            for key, value in response.items()
            if key != "snapshot"
        }
        if isinstance(snapshot, dict):
            payload.update(
                {
                    "room": snapshot.get("room"),
                    "queue": snapshot.get("queue", []),
                    "history": snapshot.get("history", []),
                    "player": snapshot.get("player", {}),
                    "revision": snapshot.get(
                        "revision",
                        payload.get("revision", 0),
                    ),
                    "eventId": snapshot.get(
                        "eventId",
                        payload.get("eventId", 0),
                    ),
                }
            )
        self._send_json(payload, status)

    def _send_revision_conflict(self, exc: RoomRevisionConflict) -> None:
        self._send_json(
            {
                "error": str(exc),
                "code": "revision_conflict",
                "expectedRevision": exc.expected_revision,
                "actualRevision": exc.actual_revision,
                "snapshot": exc.snapshot,
            },
            HTTPStatus.CONFLICT,
        )

    def _validate_room_song(self, song_id: str) -> str:
        normalized_song_id = str(song_id or "").strip()
        if not normalized_song_id:
            raise ValueError("songId 不能为空")
        self._refresh_persistent_state()
        with self.state._lock:
            exists = any(
                str(song.get("id") or "") == normalized_song_id
                for song in self.state.songs
            )
        if not exists:
            raise ValueError("songId 不在当前曲库中")
        return normalized_song_id

    def _get_join_token(self, room_id: str) -> tuple[str, float]:
        """Keep a single short-lived raw QR credential only in process memory."""
        cache = getattr(self.server, "room_join_tokens", {})
        now = time.time()
        cached = cache.get(room_id)
        if cached is not None:
            token, expires_at = cached
            if expires_at > now + 5:
                return token, expires_at
        token = self.store.create_join_token(
            room_id,
            ttl_seconds=JOIN_TOKEN_TTL_SECONDS,
        )
        expires_at = now + JOIN_TOKEN_TTL_SECONDS
        cache[room_id] = (token, expires_at)
        self.server.room_join_tokens = cache
        return token, expires_at

    @staticmethod
    def _media_directory_for_song(song_id: str) -> Path:
        """Return exactly one imported-song directory under ``library``."""
        media_root = MEDIA_ROOT.resolve()
        target = (media_root / song_id).resolve()
        if target == media_root or target.parent != media_root:
            raise ValueError("无效的歌曲媒体目录")
        try:
            target.relative_to(media_root)
        except ValueError as exc:
            raise ValueError("无效的歌曲媒体目录") from exc
        return target

    def _delete_song_media(self, song_id: str) -> None:
        media_directory = self._media_directory_for_song(song_id)
        if not media_directory.exists():
            return
        if not media_directory.is_dir():
            raise OSError("歌曲媒体目录异常，未执行删除")
        shutil.rmtree(media_directory)
        self._invalidate_storage_summary()

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[web] {self.address_string()} - {format % args}")

    def translate_path(self, path: str) -> str:
        parsed_path = urllib.parse.urlparse(path).path
        if parsed_path.startswith("/media/"):
            relative = Path(
                urllib.parse.unquote(
                    parsed_path.removeprefix("/media/")
                )
            )
            candidate = (MEDIA_ROOT / relative).resolve()
            try:
                candidate.relative_to(MEDIA_ROOT.resolve())
            except ValueError:
                return str(MEDIA_ROOT / ".invalid")
            return str(candidate)
        return super().translate_path(path)

    def end_headers(self) -> None:
        request_path = urllib.parse.urlparse(self.path).path
        if request_path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        elif request_path.endswith((".html", ".js", ".css")) or request_path == "/":
            # The Android all-in-one APK may keep WebView's HTTP cache across an
            # in-place app update, while packaged asset mtimes are unchanged.
            # Never let an upgraded APK run an older app shell or navigation
            # script after a 304 revalidation.
            self.send_header("Cache-Control", "no-store")
        else:
            self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for cookie in self._pending_cookies:
            self.send_header("Set-Cookie", cookie)
        super().end_headers()

    def _send_json(
        self,
        payload: dict[str, Any] | list[Any],
        status: HTTPStatus = HTTPStatus.OK,
    ) -> None:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_error_json(
        self,
        message: str,
        status: HTTPStatus,
    ) -> None:
        self._send_json({"error": message}, status)

    def _join_url(self, room_id: str = DEFAULT_ROOM_ID) -> str:
        host = self.headers.get("Host", "").strip()
        if not re.fullmatch(r"[0-9A-Za-z.\-\[\]:]{1,255}", host):
            host = f"127.0.0.1:{self.server.server_port}"
        host_name = (
            host[1:host.find("]")]
            if host.startswith("[") and "]" in host
            else host.rsplit(":", 1)[0]
        )
        if host_name in {"localhost", "127.0.0.1", "::1"}:
            provider = getattr(self.server, "join_host_provider", None)
            if callable(provider):
                try:
                    join_host = provider()
                except Exception:
                    join_host = ""
            else:
                join_host = getattr(self.server, "join_host", "")
            if join_host:
                host = f"{join_host}:{self.server.server_port}"
            elif os.environ.get("KTV_ANDROID_RUNTIME") == "1":
                return ""
        join_token, _ = self._get_join_token(room_id)
        encoded_token = urllib.parse.quote(join_token, safe="")
        return f"http://{host}/room/{room_id}?join={encoded_token}"

    def _send_join_qr(self, room_id: str = DEFAULT_ROOM_ID) -> None:
        join_url = self._join_url(room_id)
        if not join_url:
            self._send_error_json(
                "未检测到可供手机访问的局域网地址",
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
            return
        qr = qrcode.QRCode(
            version=4,
            error_correction=ERROR_CORRECT_Q,
            box_size=4,
            border=3,
        )
        qr.add_data(join_url)
        qr.make(fit=True)
        image = qr.make_image(
            image_factory=SvgPathFillImage,
            fill_color="#07111f",
            back_color="#ffffff",
        )
        output = io.BytesIO()
        image.save(output)
        encoded = output.getvalue()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Vary", "Host")
        self.end_headers()
        self.wfile.write(encoded)

    def _send_bilibili_login_qr(self) -> None:
        """Serve the transient Bilibili QR only to the local host session."""
        lock = getattr(self.server, "bilibili_login_lock", None)
        if lock is None:
            raise RuntimeError("Bilibili 登录服务尚未初始化")
        with lock:
            if (
                not has_pending_qr_login(DEFAULT_LOGIN_PENDING_FILE)
                or not DEFAULT_LOGIN_QR_FILE.is_file()
            ):
                self._send_error_json(
                    "没有可用的登录二维码，请先点击“扫码登录”",
                    HTTPStatus.NOT_FOUND,
                )
                return
            try:
                encoded = DEFAULT_LOGIN_QR_FILE.read_bytes()
            except OSError as exc:
                raise BilibiliError("无法读取登录二维码，请重新生成") from exc
        if not encoded:
            self._send_error_json(
                "登录二维码为空，请重新生成",
                HTTPStatus.NOT_FOUND,
            )
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json(self, limit: int = 1024 * 1024) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Content-Length 无效") from exc
        if length <= 0:
            return {}
        if length > limit:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体不是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return payload

    def _send_media_file(
        self,
        media_path: Path,
        *,
        head_only: bool = False,
    ) -> None:
        size = media_path.stat().st_size
        start = 0
        end = max(0, size - 1)
        status = HTTPStatus.OK
        range_header = self.headers.get("Range", "").strip()
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not match or not any(match.groups()):
                self.send_response(
                    HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE
                )
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            raw_start, raw_end = match.groups()
            if raw_start:
                start = int(raw_start)
                end = int(raw_end) if raw_end else max(0, size - 1)
            else:
                suffix_length = int(raw_end)
                start = max(0, size - suffix_length)
                end = max(0, size - 1)
            if size == 0 or start >= size or end < start:
                self.send_response(
                    HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE
                )
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            end = min(end, size - 1)
            status = HTTPStatus.PARTIAL_CONTENT

        content_length = 0 if size == 0 else end - start + 1
        self.send_response(status)
        self.send_header(
            "Content-Type",
            self.guess_type(str(media_path)),
        )
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_length))
        self.send_header(
            "Last-Modified",
            self.date_time_string(media_path.stat().st_mtime),
        )
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header(
                "Content-Range",
                f"bytes {start}-{end}/{size}",
            )
        self.end_headers()
        if head_only or content_length == 0:
            return
        remaining = content_length
        with media_path.open("rb") as source:
            source.seek(start)
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    @staticmethod
    def _websocket_frame(payload: bytes) -> bytes:
        """Build a small unmasked server-to-client RFC 6455 text frame."""
        length = len(payload)
        if length < 126:
            return bytes((0x81, length)) + payload
        if length < 65_536:
            return bytes((0x81, 126)) + length.to_bytes(2, "big") + payload
        return bytes((0x81, 127)) + length.to_bytes(8, "big") + payload

    def _send_websocket_json(self, payload: dict[str, Any]) -> None:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.wfile.write(self._websocket_frame(encoded))
        self.wfile.flush()

    def _serve_room_events_websocket(
        self,
        room_id: str,
        session: dict[str, Any],
        *,
        after_event_id: int,
    ) -> None:
        key = self.headers.get("Sec-WebSocket-Key", "").strip()
        if not key or len(key) > 256:
            self._send_error_json("缺少有效的 Sec-WebSocket-Key", HTTPStatus.BAD_REQUEST)
            return
        accept = base64.b64encode(
            hashlib.sha1(
                (
                    key
                    + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
                ).encode("ascii")
            ).digest()
        ).decode("ascii")
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        cursor = max(0, after_event_id)
        try:
            initial = self.store.room_snapshot(
                room_id,
                viewer_session_id=session["id"],
            )
            self._send_websocket_json(
                {
                    "type": "ready",
                    "eventId": initial["eventId"],
                    "revision": initial["revision"],
                }
            )
            while True:
                changes = self.store.room_events_since(
                    room_id,
                    after_event_id=cursor,
                    limit=100,
                )
                for event in changes["events"]:
                    cursor = event["id"]
                    self._send_websocket_json({"type": "event", "event": event})
                if changes["hasMore"]:
                    continue
                # The event log is durable; this short wait only avoids a
                # second process-wide pub/sub dependency in the low-spec
                # prototype.  Polling remains a client fallback, not its
                # primary synchronization path.
                time.sleep(0.25)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            return
        finally:
            self.close_connection = True

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, POST, PATCH, DELETE, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query_values = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path in {"/", "/index.html"}:
                self._ensure_local_host_session()
            if parsed.path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "service": "ktv-room-service",
                        "version": "0.7.0",
                        "webRoot": WEB_ROOT.is_dir(),
                        "catalog": CATALOG_PATH.is_file(),
                        "roomState": "sqlite-revisioned",
                        "events": "websocket",
                        "bilibili": {
                            "search": True,
                            "dash": True,
                            "cookieFilePresent": (
                                DEFAULT_COOKIE_FILE.is_file()
                            ),
                            "authenticated": (
                                DEFAULT_COOKIE_FILE.is_file()
                            ),
                        },
                        "lyrics": {
                            "providers": [
                                "QQ音乐",
                                "网易云音乐",
                                "LRCLIB",
                            ],
                            "lineSync": True,
                            "wordSyncWhenAvailable": True,
                        },
                    }
                )
                return
            event_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/events",
                parsed.path,
            )
            if event_match:
                room_id = urllib.parse.unquote(event_match.group(1)).lower()
                session = self._require_room_session(room_id)
                if self.headers.get("Upgrade", "").lower() != "websocket":
                    self._send_error_json(
                        "该接口需要 WebSocket Upgrade",
                        HTTPStatus.UPGRADE_REQUIRED,
                    )
                    return
                after_event_id = int(
                    query_values.get("after", ["0"])[0]
                )
                self._serve_room_events_websocket(
                    room_id,
                    session,
                    after_event_id=after_event_id,
                )
                return
            snapshot_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/snapshot",
                parsed.path,
            )
            if snapshot_match:
                room_id = urllib.parse.unquote(snapshot_match.group(1)).lower()
                session = self._require_room_session(room_id)
                self._send_json(
                    self._bootstrap_payload(session, room_id=room_id)
                )
                return
            if parsed.path == "/api/join-qr.svg":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                self._send_join_qr(DEFAULT_ROOM_ID)
                return
            if parsed.path == "/api/bilibili/login/status":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                self._send_json(
                    {
                        "login": verify_login(DEFAULT_COOKIE_FILE),
                        "pending": has_pending_qr_login(
                            DEFAULT_LOGIN_PENDING_FILE
                        ),
                    }
                )
                return
            if parsed.path == "/api/bilibili/login/qr.svg":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                self._send_bilibili_login_qr()
                return
            if parsed.path == "/api/room":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                _, expires_at = self._get_join_token(DEFAULT_ROOM_ID)
                self._send_json(
                    {
                        "room": DEFAULT_ROOM_ID,
                        "joinUrl": self._join_url(DEFAULT_ROOM_ID),
                        "expiresAt": expires_at,
                    }
                )
                return
            if parsed.path == "/api/bootstrap":
                session = self._current_session() or self._ensure_local_host_session()
                if session is None:
                    raise RoomAuthenticationError(
                        "请先通过包厢二维码加入"
                    )
                self._send_json(self._bootstrap_payload(session))
                return
            if parsed.path == "/api/songs":
                self._require_room_session(DEFAULT_ROOM_ID)
                self._refresh_persistent_state()
                query = query_values.get("q", [""])[0]
                self._send_json(
                    {"songs": self.state.search_songs(query)}
                )
                return
            if parsed.path == "/api/storage/volumes":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                self._send_json(self._storage_volumes_payload())
                return
            if parsed.path == "/api/jobs":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                self._send_json({"jobs": self.store.list_jobs()})
                return
            job_match = re.fullmatch(r"/api/jobs/([^/]+)", parsed.path)
            if job_match:
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                job_id = urllib.parse.unquote(job_match.group(1)).strip()
                job = self.store.get_job_detail(job_id)
                if job is None:
                    raise KeyError(f"任务不存在：{job_id}")
                self._send_json({"job": job})
                return
            if parsed.path == "/api/bilibili/search":
                self._require_room_session(DEFAULT_ROOM_ID)
                query = query_values.get("q", [""])[0]
                page = int(query_values.get("page", ["1"])[0])
                page_size = int(
                    query_values.get("page_size", ["24"])[0]
                )
                cookie_file = (
                    DEFAULT_COOKIE_FILE
                    if DEFAULT_COOKIE_FILE.is_file()
                    else None
                )
                result = search_videos(
                    query,
                    page=page,
                    page_size=page_size,
                    cookie_file=cookie_file,
                )
                self._send_json(result.public_dict())
                return
            if parsed.path == "/api/lyrics/search":
                self._require_room_session(DEFAULT_ROOM_ID)
                query = query_values.get("q", [""])[0]
                title = query_values.get("title", [""])[0]
                artist = query_values.get("artist", [""])[0]
                duration = float(
                    query_values.get("duration", ["0"])[0]
                )
                result = search_lyrics(
                    query,
                    title=title,
                    artist=artist,
                    duration=duration,
                )
                self._send_json(result.public_dict())
                return
            lyric_match = re.fullmatch(
                r"/api/songs/([^/]+)/lyrics",
                parsed.path,
            )
            if lyric_match:
                self._require_room_session(DEFAULT_ROOM_ID)
                song_id = urllib.parse.unquote(lyric_match.group(1))
                self._send_json(
                    {
                        "songId": song_id,
                        "lyrics": self.store.get_lyrics(song_id),
                    }
                )
                return
            if parsed.path.startswith("/api/"):
                self._send_error_json(
                    "接口不存在",
                    HTTPStatus.NOT_FOUND,
                )
                return
        except RoomRevisionConflict as exc:
            self._send_revision_conflict(exc)
            return
        except RoomAuthenticationError as exc:
            self._send_error_json(str(exc), HTTPStatus.UNAUTHORIZED)
            return
        except RoomPermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
            return
        except AndroidStorageUnavailable as exc:
            self._send_error_json(str(exc), HTTPStatus.SERVICE_UNAVAILABLE)
            return
        except (ValueError, KeyError) as exc:
            self._send_error_json(
                str(exc),
                HTTPStatus.BAD_REQUEST,
            )
            return
        except (BilibiliError, LyricError, OSError) as exc:
            self._send_error_json(
                str(exc),
                HTTPStatus.BAD_GATEWAY,
            )
            return
        if parsed.path.startswith("/media/"):
            try:
                self._require_room_session(DEFAULT_ROOM_ID)
            except RoomAuthenticationError as exc:
                self._send_error_json(str(exc), HTTPStatus.UNAUTHORIZED)
                return
            except RoomPermissionError as exc:
                self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
                return
            media_path = Path(self.translate_path(self.path))
            if not media_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "媒体尚未缓存")
                return
            self._send_media_file(media_path)
            return
        if parsed.path == "/" or parsed.path.startswith("/room/"):
            self.path = "/index.html"
        super().do_GET()

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/media/"):
            try:
                self._require_room_session(DEFAULT_ROOM_ID)
            except RoomAuthenticationError as exc:
                self._send_error_json(str(exc), HTTPStatus.UNAUTHORIZED)
                return
            except RoomPermissionError as exc:
                self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
                return
            media_path = Path(self.translate_path(self.path))
            if not media_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "媒体尚未缓存")
                return
            self._send_media_file(media_path, head_only=True)
            return
        if parsed.path == "/" or parsed.path.startswith("/room/"):
            self.path = "/index.html"
        super().do_HEAD()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            payload = self._read_json()
            join_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/join",
                parsed.path,
            )
            if join_match:
                room_id = urllib.parse.unquote(join_match.group(1)).lower()
                if room_id != DEFAULT_ROOM_ID:
                    raise ValueError(
                        f"个人版本只支持固定 {DEFAULT_ROOM_ID} 房间"
                    )
                existing = self._current_session()
                if existing is not None and existing["roomId"] == room_id:
                    self._cached_session = existing
                else:
                    joined = self.store.join_room(
                        room_id,
                        str(
                            payload.get("join_token")
                            or payload.get("joinToken")
                            or ""
                        ),
                        display_name=str(
                            payload.get("display_name")
                            or payload.get("displayName")
                            or "手机用户"
                        ),
                        ttl_seconds=GUEST_SESSION_TTL_SECONDS,
                    )
                    self._queue_session_cookie(
                        joined["token"],
                        max_age=GUEST_SESSION_TTL_SECONDS,
                    )
                    self._cached_session = {
                        key: value
                        for key, value in joined.items()
                        if key != "token"
                    }
                self._send_json(
                    {
                        "session": self._public_session(self._cached_session),
                        "snapshot": self._bootstrap_payload(
                            self._cached_session,
                            room_id=room_id,
                        ),
                    },
                    HTTPStatus.CREATED,
                )
                return
            if parsed.path == "/api/storage/select":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                volume_id = str(payload.get("volumeId") or "").strip()
                action = str(payload.get("action") or "switch").strip()
                if action not in {"switch", "migrate"}:
                    raise ValueError("存储操作只能是 switch 或 migrate")
                volumes_payload = storage_volumes()
                target = next(
                    (
                        item
                        for item in volumes_payload.get("volumes", [])
                        if isinstance(item, dict)
                        and str(item.get("id") or "") == volume_id
                    ),
                    None,
                )
                if target is None:
                    raise ValueError("找不到所选存储设备，请重新插拔后刷新")
                if not target.get("mounted") or not target.get("writable"):
                    raise ValueError("所选存储设备当前未挂载或不可写")
                if volume_id == str(volumes_payload.get("selectedVolumeId") or ""):
                    if action == "migrate":
                        raise ValueError("源曲库与目标曲库相同，无需迁移")
                    self._send_json(
                        {"ok": True, "restartRequired": False, "unchanged": True}
                    )
                    return
                migration: dict[str, Any] | None = None
                if action == "migrate":
                    if not target.get("removable"):
                        raise ValueError("内置存储只用于小型临时曲库，不接收整库迁移")
                    target_library = str(target.get("libraryPath") or "").strip()
                    if not target_library or not Path(target_library).is_absolute():
                        raise ValueError("Android 返回的目标曲库路径无效")
                    migration = migrate_portable_library(
                        store=self.store,
                        source_root=MEDIA_ROOT,
                        target_root=Path(target_library),
                    )
                selection = select_storage_volume(volume_id)
                self._send_json(
                    {
                        **selection,
                        "migration": migration,
                    }
                )
                return
            if parsed.path == "/api/imports":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host", "guest"},
                )
                result = self.importer.start(
                    ImportOptions(
                        source=str(payload.get("source", "")).strip(),
                        page=int(payload.get("page", 1)),
                        title_hint=str(
                            payload.get("title") or ""
                        ).strip(),
                        artist_hint=str(
                            payload.get("artist") or ""
                        ).strip(),
                        with_video=bool(
                            payload.get("withVideo", True)
                        ),
                        prepare_stems=bool(
                            payload.get("prepareStems", True)
                        ),
                        max_video_height=int(
                            payload.get("maxVideoHeight", 1080)
                        ),
                        has_embedded_lyrics=bool(
                            payload.get(
                                "hasEmbeddedLyrics",
                                False,
                            )
                        ),
                    )
                )
                self._refresh_persistent_state()
                self._send_json(
                    result,
                    (
                        HTTPStatus.OK
                        if result.get("reused")
                        else HTTPStatus.ACCEPTED
                    ),
                )
                return
            if parsed.path == "/api/bilibili/login/start":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                with self.server.bilibili_login_lock:
                    start_qr_login(
                        pending_file=DEFAULT_LOGIN_PENDING_FILE,
                        pending_cookie_file=(
                            DEFAULT_LOGIN_PENDING_COOKIE_FILE
                        ),
                        qr_file=DEFAULT_LOGIN_QR_FILE,
                    )
                self._send_json(
                    {
                        "state": "waiting_scan",
                        "message": "请使用 Bilibili App 扫描二维码并确认。",
                        "qrAvailable": True,
                    },
                    HTTPStatus.CREATED,
                )
                return
            if parsed.path == "/api/bilibili/login/poll":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                with self.server.bilibili_login_lock:
                    result = poll_qr_login_once(
                        pending_file=DEFAULT_LOGIN_PENDING_FILE,
                        pending_cookie_file=(
                            DEFAULT_LOGIN_PENDING_COOKIE_FILE
                        ),
                        cookie_file=DEFAULT_COOKIE_FILE,
                        qr_file=DEFAULT_LOGIN_QR_FILE,
                    )
                self._send_json(result)
                return
            if parsed.path == "/api/bilibili/login/cancel":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                with self.server.bilibili_login_lock:
                    clear_pending_qr_login(
                        pending_file=DEFAULT_LOGIN_PENDING_FILE,
                        pending_cookie_file=(
                            DEFAULT_LOGIN_PENDING_COOKIE_FILE
                        ),
                        qr_file=DEFAULT_LOGIN_QR_FILE,
                    )
                self._send_json(
                    {
                        "state": "cancelled",
                        "message": "已取消本次扫码登录。",
                    }
                )
                return
            job_action_match = re.fullmatch(
                r"/api/jobs/([^/]+)/(retry|cancel)",
                parsed.path,
            )
            if job_action_match:
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                job_id = urllib.parse.unquote(
                    job_action_match.group(1)
                ).strip()
                action = job_action_match.group(2)
                result = (
                    self.importer.retry(job_id)
                    if action == "retry"
                    else self.importer.cancel(job_id)
                )
                self._refresh_persistent_state()
                self._send_json(result)
                return
            provider_word_match = re.fullmatch(
                r"/api/songs/([^/]+)/lyrics/provider-word",
                parsed.path,
            )
            if provider_word_match:
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                song_id = urllib.parse.unquote(provider_word_match.group(1))
                song = self.store.get_song(song_id)
                if song is None:
                    raise KeyError(f"song not found: {song_id}")
                provider = str(
                    payload.get("provider") or "ZEGO Online KTV"
                ).strip()
                if not provider:
                    raise ValueError("word lyric provider is required")
                lyric = zego_word_payload_to_krc(
                    payload.get("wordLyrics")
                )
                candidate = LyricCandidate(
                    id=(
                        f"provider:{provider}:"
                        f"{str(payload.get('externalId') or uuid.uuid4().hex)}"
                    ),
                    provider=provider,
                    title=str(payload.get("title") or song["title"]),
                    artist=str(payload.get("artist") or song["artist"]),
                    album=str(payload.get("album") or ""),
                    duration=float(
                        payload.get("duration")
                        or song.get("durationSeconds")
                        or 0
                    ),
                    lyric=lyric,
                    translated_lyric=str(
                        payload.get("translatedLyric") or ""
                    ),
                    match_score=1.0,
                )
                if not write_lyrics_sidecar(
                    MEDIA_ROOT,
                    song_id,
                    candidate.public_dict(),
                    store=self.store,
                ):
                    raise RuntimeError(
                        "歌曲硬盘未连接，歌词未保存；不会只写入内部索引"
                    )
                selected = self.store.save_lyrics(song_id, candidate)
                self._send_json({"lyrics": selected})
                return
            lyric_match = re.fullmatch(
                r"/api/songs/([^/]+)/lyrics",
                parsed.path,
            )
            if lyric_match:
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                song_id = urllib.parse.unquote(lyric_match.group(1))
                raw_candidate = payload.get("candidate")
                if not isinstance(raw_candidate, dict):
                    raise ValueError("candidate 必须是歌词候选对象")
                candidate = LyricCandidate(
                    id=str(raw_candidate.get("id") or ""),
                    provider=str(
                        raw_candidate.get("provider") or ""
                    ),
                    title=str(raw_candidate.get("title") or ""),
                    artist=str(raw_candidate.get("artist") or ""),
                    album=str(raw_candidate.get("album") or ""),
                    duration=float(
                        raw_candidate.get("duration") or 0
                    ),
                    lyric=str(raw_candidate.get("lyric") or ""),
                    translated_lyric=str(
                        raw_candidate.get("translatedLyric") or ""
                    ),
                    match_score=float(
                        raw_candidate.get("matchScore") or 0
                    ),
                )
                if (
                    not candidate.id
                    or not candidate.provider
                    or not parse_lrc(candidate.lyric)
                ):
                    raise ValueError("歌词候选缺少有效的同步歌词")
                if not write_lyrics_sidecar(
                    MEDIA_ROOT,
                    song_id,
                    candidate.public_dict(),
                    store=self.store,
                ):
                    raise RuntimeError(
                        "歌曲硬盘未连接，歌词未保存；不会只写入内部索引"
                    )
                selected = self.store.save_lyrics(song_id, candidate)
                self._send_json({"lyrics": selected})
                return
            queue_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/queue",
                parsed.path,
            )
            if queue_match or parsed.path == "/api/queue":
                room_id = (
                    urllib.parse.unquote(queue_match.group(1)).lower()
                    if queue_match
                    else DEFAULT_ROOM_ID
                )
                session = self._require_room_session(
                    room_id,
                    roles={"host", "guest"},
                )
                expected_revision, command_id = self._command_fields(payload)
                song_id = self._validate_room_song(payload.get("songId", ""))
                result = self.store.enqueue_room_song(
                    room_id,
                    song_id=song_id,
                    singer=str(payload.get("singer") or ""),
                    requested_by_session_id=session["id"],
                    expected_revision=expected_revision,
                    command_id=command_id,
                )
                self._send_room_command(
                    result,
                    status=HTTPStatus.CREATED,
                )
                return
            if (
                parsed.path.startswith("/api/queue/")
                and parsed.path.endswith("/priority")
            ):
                queue_id = urllib.parse.unquote(
                    parsed.path.removeprefix("/api/queue/").removesuffix(
                        "/priority"
                    )
                ).strip("/")
                session = self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                expected_revision, command_id = self._command_fields(payload)
                result = self.store.prioritize_room_queue_entry(
                    DEFAULT_ROOM_ID,
                    queue_id,
                    actor_session_id=session["id"],
                    expected_revision=expected_revision,
                    command_id=command_id,
                )
                self._send_room_command(result)
                return
            player_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/player/commands",
                parsed.path,
            )
            if player_match or parsed.path == "/api/player/control":
                room_id = (
                    urllib.parse.unquote(player_match.group(1)).lower()
                    if player_match
                    else DEFAULT_ROOM_ID
                )
                session = self._require_room_session(
                    room_id,
                    roles={"host"},
                )
                expected_revision, command_id = self._command_fields(payload)
                if payload.get("songId"):
                    self._validate_room_song(str(payload.get("songId")))
                result = self.store.control_room_player(
                    room_id,
                    action=str(payload.get("action", "")),
                    payload=payload,
                    actor_session_id=session["id"],
                    expected_revision=expected_revision,
                    command_id=command_id,
                )
                self._send_room_command(result)
                return
            if parsed.path == "/api/bilibili/inspect":
                self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                self._inspect_bilibili(payload)
                return
            self._send_error_json("接口不存在", HTTPStatus.NOT_FOUND)
        except RoomRevisionConflict as exc:
            self._send_revision_conflict(exc)
        except RoomAuthenticationError as exc:
            self._send_error_json(str(exc), HTTPStatus.UNAUTHORIZED)
        except RoomPermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except KeyError as exc:
            self._send_error_json(str(exc.args[0]), HTTPStatus.NOT_FOUND)
        except (
            BilibiliError,
            LyricError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            payload = self._read_json()
            priority_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/queue/([^/]+)",
                parsed.path,
            )
            if priority_match:
                room_id = urllib.parse.unquote(priority_match.group(1)).lower()
                queue_id = urllib.parse.unquote(priority_match.group(2)).strip()
                action = str(payload.get("action") or "priority").strip()
                if action != "priority":
                    raise ValueError("当前仅支持 queue priority 操作")
                session = self._require_room_session(
                    room_id,
                    roles={"host"},
                )
                expected_revision, command_id = self._command_fields(payload)
                result = self.store.prioritize_room_queue_entry(
                    room_id,
                    queue_id,
                    actor_session_id=session["id"],
                    expected_revision=expected_revision,
                    command_id=command_id,
                )
                self._send_room_command(result)
                return
            self._send_error_json("接口不存在", HTTPStatus.NOT_FOUND)
        except RoomRevisionConflict as exc:
            self._send_revision_conflict(exc)
        except RoomAuthenticationError as exc:
            self._send_error_json(str(exc), HTTPStatus.UNAUTHORIZED)
        except RoomPermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except KeyError as exc:
            self._send_error_json(str(exc.args[0]), HTTPStatus.NOT_FOUND)
        except (RuntimeError, ValueError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            song_match = re.fullmatch(r"/api/songs/([^/]+)", parsed.path)
            if song_match:
                session = self._require_room_session(
                    DEFAULT_ROOM_ID,
                    roles={"host"},
                )
                song_id = urllib.parse.unquote(song_match.group(1)).strip()
                if not song_id:
                    raise ValueError("歌曲 ID 不能为空")
                self._refresh_persistent_state()
                if self.importer.is_active(song_id):
                    raise ValueError(
                        "歌曲仍在后台准备中，请等待任务结束后再删除"
                    )
                with self.state._lock:
                    removed_tasks = sum(
                        1
                        for item in self.state.tasks
                        if item.get("songId") == song_id
                    )
                removed_queue = self.store.remove_song_from_room_queue(
                    DEFAULT_ROOM_ID,
                    song_id,
                    actor_session_id=session["id"],
                )
                with self.state._lock:
                    stored = self.store.get_song(song_id)
                    if stored is None:
                        raise KeyError(f"曲库中不存在歌曲：{song_id}")
                    self._delete_song_media(song_id)
                    deleted = self.store.delete_song(song_id)
                    if deleted is None:
                        raise KeyError(f"曲库中不存在歌曲：{song_id}")
                self._refresh_persistent_state()
                snapshot = self.store.room_snapshot(
                    DEFAULT_ROOM_ID,
                    viewer_session_id=session["id"],
                )
                self._send_json(
                    {
                        "song": deleted,
                        "removedQueue": removed_queue,
                        "removedTasks": removed_tasks,
                        "queue": snapshot["queue"],
                        "revision": snapshot["revision"],
                        "eventId": snapshot["eventId"],
                    }
                )
                return
            clear_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/queue",
                parsed.path,
            )
            if clear_match or parsed.path == "/api/queue":
                room_id = (
                    urllib.parse.unquote(clear_match.group(1)).lower()
                    if clear_match
                    else DEFAULT_ROOM_ID
                )
                session = self._require_room_session(
                    room_id,
                    roles={"host"},
                )
                query_values = urllib.parse.parse_qs(parsed.query)
                expected_raw = query_values.get(
                    "expected_revision",
                    query_values.get("expectedRevision", [None]),
                )[0]
                command_id = query_values.get(
                    "command_id",
                    query_values.get("commandId", [""]),
                )[0]
                expected_revision, command_id = self._command_fields(
                    {
                        "expected_revision": expected_raw,
                        "command_id": command_id,
                    }
                )
                result = self.store.clear_room_queue(
                    room_id,
                    actor_session_id=session["id"],
                    expected_revision=expected_revision,
                    command_id=command_id,
                )
                self._send_room_command(result)
                return
            queue_match = re.fullmatch(
                r"/api/v1/rooms/([^/]+)/queue/([^/]+)",
                parsed.path,
            )
            legacy_queue_match = re.fullmatch(r"/api/queue/([^/]+)", parsed.path)
            if queue_match or legacy_queue_match:
                room_id = (
                    urllib.parse.unquote(queue_match.group(1)).lower()
                    if queue_match
                    else DEFAULT_ROOM_ID
                )
                queue_id = urllib.parse.unquote(
                    (queue_match or legacy_queue_match).group(
                        2 if queue_match else 1
                    )
                ).strip()
                session = self._require_room_session(room_id)
                query_values = urllib.parse.parse_qs(parsed.query)
                expected_raw = query_values.get(
                    "expected_revision",
                    query_values.get("expectedRevision", [None]),
                )[0]
                command_id = query_values.get(
                    "command_id",
                    query_values.get("commandId", [""]),
                )[0]
                expected_revision, command_id = self._command_fields(
                    {
                        "expected_revision": expected_raw,
                        "command_id": command_id,
                    }
                )
                result = self.store.remove_room_queue_entry(
                    room_id,
                    queue_id,
                    actor_session_id=session["id"],
                    can_manage=session["role"] == "host",
                    expected_revision=expected_revision,
                    command_id=command_id,
                )
                self._send_room_command(result)
                return
            self._send_error_json("接口不存在", HTTPStatus.NOT_FOUND)
        except RoomRevisionConflict as exc:
            self._send_revision_conflict(exc)
        except RoomAuthenticationError as exc:
            self._send_error_json(str(exc), HTTPStatus.UNAUTHORIZED)
        except RoomPermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except KeyError as exc:
            self._send_error_json(str(exc.args[0]), HTTPStatus.NOT_FOUND)
        except (OSError, ValueError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)

    def _inspect_bilibili(self, payload: dict[str, Any]) -> None:
        source = str(payload.get("source", "")).strip()
        if not source:
            raise ValueError("source 不能为空")
        page = int(payload.get("page", 1))
        cookie_file = (
            DEFAULT_COOKIE_FILE if DEFAULT_COOKIE_FILE.is_file() else None
        )
        resource = resolve_video(
            source,
            page=page,
            cookie_file=cookie_file,
        )
        best = choose_audio(resource.audio)
        response = resource.public_dict()
        response["bestAudio"] = (
            f"{best.kind} · {best.kbps:.1f} kbps · {best.codecs}"
        )
        if resource.video:
            best_video = choose_video(resource.video, max_height=1080)
            response["bestVideo"] = (
                f"{best_video.width}x{best_video.height} · "
                f"{best_video.codec_family} · {best_video.mbps:.2f} Mbps"
            )
        response["authenticated"] = cookie_file is not None
        self._send_json(response)


def serve_web(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    open_browser: bool = False,
    public_host: str | None = None,
    join_host_provider: Callable[[], str] | None = None,
    shutdown_event: threading.Event | None = None,
) -> None:
    if not WEB_ROOT.is_dir() or not (WEB_ROOT / "index.html").is_file():
        raise FileNotFoundError(f"找不到前端资源：{WEB_ROOT}")
    if not (1 <= port <= 65535):
        raise ValueError("端口必须在 1–65535 之间")

    store = LibraryStore(CATALOG_PATH)
    recovered = reindex_portable_library(store, MEDIA_ROOT)
    if recovered["songs"]:
        print(
            "已从曲库清单校验/恢复 "
            f"{recovered['songs']} 首歌曲、{recovered['lyrics']} 份歌词。"
        )
    store.ensure_room(DEFAULT_ROOM_ID)
    state = DemoState()
    importer = ImportManager(
        store=store,
        media_root=MEDIA_ROOT,
        cookie_file=DEFAULT_COOKIE_FILE,
        allow_unavailable=os.environ.get("KTV_ANDROID_RUNTIME") == "1",
        resume_pending=MEDIA_ROOT.is_dir(),
    )
    state.merge_songs(store.list_songs())
    state.merge_tasks(store.list_jobs())

    def handler(*args: Any, **kwargs: Any) -> KtvRequestHandler:
        return KtvRequestHandler(
            *args,
            state=state,
            store=store,
            importer=importer,
            **kwargs,
        )

    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.local_ipv4_addresses = _local_ipv4_addresses()
    server.storage_summary_lock = threading.RLock()
    server.storage_summary_cache = None
    # Raw QR join credentials live only for their 15 minute lifetime in this
    # process.  SQLite stores a hash, so a copied database is not a usable
    # bearer-token source.
    server.room_join_tokens = {}
    # A QR key is a short-lived credential.  The threaded HTTP server must not
    # generate, poll and discard that small private state concurrently.
    server.bilibili_login_lock = threading.RLock()
    join_host = (public_host or "").strip()
    if join_host and not re.fullmatch(r"[0-9A-Za-z.\-]{1,253}", join_host):
        raise ValueError("public_host 必须是主机名或 IPv4 地址")
    if (
        host in {"0.0.0.0", "::"}
        and not join_host
        and join_host_provider is None
    ):
        join_host = _detect_lan_ipv4() or ""
    server.join_host = join_host
    server.join_host_provider = join_host_provider
    is_wildcard_host = host in {"0.0.0.0", "::"}
    controller_host = "127.0.0.1" if is_wildcard_host else host
    if ":" in controller_host and not controller_host.startswith("["):
        controller_host = f"[{controller_host}]"
    url = f"http://{controller_host}:{port}/"
    print("声屿 KTV 界面已启动。")
    print(f"本机主控：{url}")
    if join_host:
        print(
            "手机点歌（同一 Wi-Fi）：请在本机主控中打开“手机点歌”并扫描二维码；"
            f"二维码会使用 http://{join_host}:{port}/。"
        )
    elif is_wildcard_host:
        print(
            "未能自动识别局域网 IPv4；请检查 Wi-Fi，或以 "
            "--public-host <本机局域网IP> 指定二维码地址。"
        )
    print("按 Ctrl+C 停止。")
    if open_browser:
        webbrowser.open(url)
    try:
        if shutdown_event is None:
            server.serve_forever(poll_interval=0.25)
        else:
            server.timeout = 0.25
            while not shutdown_event.is_set():
                server.handle_request()
    except KeyboardInterrupt:
        print("\n正在停止界面服务…")
    finally:
        importer.shutdown()
        server.server_close()
