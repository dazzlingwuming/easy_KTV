from __future__ import annotations

import hashlib
import html
import json
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .audio import (
    FINAL_AUDIO_BITRATE_KBPS,
    FINAL_AUDIO_CHANNELS,
    FINAL_AUDIO_CODEC,
    FINAL_AUDIO_CONTAINER,
    FINAL_AUDIO_SAMPLE_RATE,
    encode_pcm_wav_to_aac_m4a,
)
from .bilibili import REQUEST_HEADERS, build_url_opener
from .catalog import LibraryStore
from .lyrics import LyricCandidate, automatic_match, search_lyrics


PORTABLE_FORMAT_VERSION = 4
MANIFEST_NAME = "manifest.json"
LYRICS_SIDECAR_NAME = "lyrics.json"
MAX_COVER_BYTES = 8 * 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _song_directory(media_root: Path, song_id: str) -> Path:
    root = media_root.expanduser().resolve()
    normalized = str(song_id or "").strip()
    if not normalized or normalized.startswith("."):
        raise ValueError("无效的歌曲目录 ID")
    target = (root / normalized).resolve()
    if target.parent != root:
        raise ValueError("歌曲目录不在当前曲库中")
    return target


def _manifest(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _direct_file(directory: Path, value: object) -> Path | None:
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return None
    relative = Path(text)
    if len(relative.parts) == 2 and relative.parts[0] == directory.name:
        relative = Path(relative.parts[1])
    if len(relative.parts) != 1 or relative.name in {"", ".", ".."}:
        return None
    candidate = (directory / relative.name).resolve()
    if candidate.parent != directory.resolve() or not candidate.is_file():
        return None
    return candidate


def _asset_filename(payload: dict[str, Any], kind: str) -> str:
    raw_assets = payload.get("assets")
    if not isinstance(raw_assets, list):
        return ""
    for item in raw_assets:
        if not isinstance(item, dict) or str(item.get("kind") or "") != kind:
            continue
        value = str(item.get("relativePath") or "").replace("\\", "/")
        return value.rsplit("/", 1)[-1]
    return ""


def _portable_paths(
    directory: Path,
    payload: dict[str, Any],
) -> dict[str, Path]:
    tracks = payload.get("tracks")
    tracks = tracks if isinstance(tracks, dict) else {}
    playback = payload.get("playback")
    playback = playback if isinstance(playback, dict) else {}
    sidecars = payload.get("sidecars")
    sidecars = sidecars if isinstance(sidecars, dict) else {}
    song = payload.get("song")
    song = song if isinstance(song, dict) else {}
    values = {
        "video": (
            tracks.get("video")
            or playback.get("video")
            or _asset_filename(payload, "video")
        ),
        "original": (
            tracks.get("original")
            or playback.get("original_mode")
            or _asset_filename(payload, "original")
        ),
        "accompaniment": (
            tracks.get("accompaniment")
            or playback.get("accompaniment_mode")
            or _asset_filename(payload, "accompaniment")
        ),
        "cover": sidecars.get("cover") or song.get("coverFile"),
        "lyrics": sidecars.get("lyrics") or LYRICS_SIDECAR_NAME,
    }
    paths: dict[str, Path] = {}
    for kind, value in values.items():
        candidate = _direct_file(directory, value)
        if candidate is not None and candidate.stat().st_size > 0:
            paths[kind] = candidate
    return paths


def _cover_suffix(url: str, content_type: str = "") -> str:
    by_type = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }
    normalized_type = content_type.partition(";")[0].strip().casefold()
    if normalized_type in by_type:
        return by_type[normalized_type]
    suffix = Path(urllib.parse.urlparse(url).path).suffix.casefold()
    return suffix if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"} else ".jpg"


def _placeholder_cover(directory: Path, *, title: str, artist: str) -> Path:
    destination = directory / "cover.svg"
    safe_title = html.escape((title or "本地歌曲")[:80])
    safe_artist = html.escape((artist or "声屿 KTV")[:80])
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540" '
        'viewBox="0 0 960 540">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop stop-color="#132c4b"/><stop offset="1" stop-color="#3f3272"/>'
        '</linearGradient></defs><rect width="960" height="540" fill="url(#g)"/>'
        '<circle cx="780" cy="110" r="170" fill="#769cff" opacity=".12"/>'
        '<text x="64" y="360" fill="#f2f6ff" font-size="58" '
        f'font-family="sans-serif" font-weight="700">{safe_title}</text>'
        '<text x="66" y="418" fill="#aabbd3" font-size="28" '
        f'font-family="sans-serif">{safe_artist}</text></svg>'
    )
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(svg, encoding="utf-8")
    os.replace(temporary, destination)
    return destination


def ensure_portable_cover(
    directory: Path,
    *,
    source_url: str,
    title: str,
    artist: str,
    cookie_file: Path | None = None,
) -> Path:
    """Cache a small cover, with an offline SVG fallback.

    Cover retrieval must never invalidate an otherwise complete import.  The
    generated fallback keeps every song package self-contained even when the
    upstream image host is temporarily unavailable.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for candidate in directory.glob("cover.*"):
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    url = str(source_url or "").strip()
    if url:
        partial: Path | None = None
        try:
            opener, _ = build_url_opener(cookie_file)
            request = urllib.request.Request(url, headers=dict(REQUEST_HEADERS))
            with opener.open(request, timeout=20.0) as response:
                content_type = str(response.headers.get("Content-Type") or "")
                if content_type and not content_type.casefold().startswith("image/"):
                    raise ValueError("封面地址没有返回图片")
                destination = directory / f"cover{_cover_suffix(url, content_type)}"
                partial = destination.with_name(f".{destination.name}.part")
                received = 0
                with partial.open("wb") as output:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > MAX_COVER_BYTES:
                            raise ValueError("封面文件超过 8 MB")
                        output.write(chunk)
                if received <= 0:
                    raise ValueError("封面文件为空")
                os.replace(partial, destination)
                return destination
        except (OSError, ValueError, urllib.error.URLError):
            if partial is not None:
                partial.unlink(missing_ok=True)
    return _placeholder_cover(directory, title=title, artist=artist)


def _lyric_payload(song_id: str, selected: dict[str, Any]) -> dict[str, Any]:
    return {
        "formatVersion": 1,
        "songId": song_id,
        "candidate": {
            "id": str(selected.get("candidateId") or selected.get("id") or ""),
            "provider": str(selected.get("provider") or ""),
            "title": str(selected.get("title") or ""),
            "artist": str(selected.get("artist") or ""),
            "album": str(selected.get("album") or ""),
            "duration": float(selected.get("duration") or 0),
            "syncType": str(selected.get("syncType") or "line"),
            "lyric": str(selected.get("lyric") or ""),
            "translatedLyric": str(selected.get("translatedLyric") or ""),
            "selectedAt": float(selected.get("selectedAt") or time.time()),
        },
    }


def write_lyrics_sidecar(
    media_root: Path,
    song_id: str,
    selected: dict[str, Any],
    *,
    store: LibraryStore | None = None,
) -> bool:
    """Persist selected lyrics beside media so SQLite can be rebuilt."""
    directory = _song_directory(media_root, song_id)
    if not directory.is_dir():
        return False
    sidecar = directory / LYRICS_SIDECAR_NAME
    _atomic_write_json(sidecar, _lyric_payload(song_id, selected))
    manifest_path = directory / MANIFEST_NAME
    payload = _manifest(manifest_path)
    if payload is not None:
        sidecars = payload.get("sidecars")
        sidecars = dict(sidecars) if isinstance(sidecars, dict) else {}
        sidecars["lyrics"] = sidecar.name
        payload["sidecars"] = sidecars
        raw_assets = payload.get("assets")
        assets = [
            dict(item)
            for item in raw_assets
            if isinstance(item, dict)
            and str(item.get("kind") or "") != "lyrics"
        ] if isinstance(raw_assets, list) else []
        assets.append(_portable_asset(song_id, "lyrics", sidecar))
        payload["assets"] = assets
        try:
            current_format = int(payload.get("format_version") or 1)
        except (TypeError, ValueError):
            current_format = 1
        payload["format_version"] = max(
            PORTABLE_FORMAT_VERSION,
            current_format,
        )
        _atomic_write_json(manifest_path, payload)

        build = payload.get("build")
        build_id = str(build.get("id") or "") if isinstance(build, dict) else ""
        required = {"id", "kind", "relativePath", "bytes", "sha256"}
        if store is not None and build_id and all(required.issubset(item) for item in assets):
            database_assets = [dict(item) for item in assets]
            database_assets.append(
                _portable_asset(song_id, "manifest", manifest_path)
            )
            try:
                store.publish_media_build(
                    build_id=build_id,
                    manifest_path=f"{song_id}/{MANIFEST_NAME}",
                    assets=database_assets,
                )
            except KeyError:
                # Rebuilt/legacy catalogs may not contain historical build
                # rows.  The portable sidecar and manifest remain sufficient.
                pass
    return True


def attach_automatic_lyrics(
    store: LibraryStore,
    media_root: Path,
    song_id: str,
) -> dict[str, Any] | None:
    """Give a song without lyrics a confident match. Never replaces a choice."""
    song = store.get_song(song_id)
    if song is None or song.get("hasEmbeddedLyrics"):
        return None
    existing = store.get_lyrics(song_id)
    if existing is not None:
        return existing
    title = str(song.get("title") or "")
    artist = str(song.get("artist") or "")
    if not title or not artist:
        return None
    duration = float(song.get("durationSeconds") or 0)
    result = search_lyrics(
        f"{title} {artist}"[:120],
        title=title,
        artist=artist,
        duration=duration,
    )
    candidate = automatic_match(result, duration=duration)
    if candidate is None or not write_lyrics_sidecar(
        media_root,
        song_id,
        candidate.public_dict(),
        store=store,
    ):
        return None
    return store.save_lyrics(song_id, candidate)


def _candidate_from_sidecar(path: Path) -> LyricCandidate | None:
    payload = _manifest(path)
    raw = payload.get("candidate") if payload else None
    if not isinstance(raw, dict):
        return None
    lyric = str(raw.get("lyric") or "")
    candidate_id = str(raw.get("id") or "")
    provider = str(raw.get("provider") or "")
    if not lyric or not candidate_id or not provider:
        return None
    return LyricCandidate(
        id=candidate_id,
        provider=provider,
        title=str(raw.get("title") or ""),
        artist=str(raw.get("artist") or ""),
        album=str(raw.get("album") or ""),
        duration=float(raw.get("duration") or 0),
        lyric=lyric,
        translated_lyric=str(raw.get("translatedLyric") or ""),
        match_score=1.0,
    )


def _song_metadata(
    directory: Path,
    payload: dict[str, Any],
    stored: dict[str, Any] | None = None,
) -> dict[str, Any]:
    song = payload.get("song")
    song = dict(song) if isinstance(song, dict) else {}
    source = payload.get("source")
    source = source if isinstance(source, dict) else {}
    stored = stored or {}
    bvid = str(song.get("bvid") or stored.get("bvid") or source.get("bvid") or "")
    if not bvid:
        bvid = f"LOCAL{hashlib.sha256(directory.name.encode()).hexdigest()[:12]}"
    return {
        "id": directory.name,
        "bvid": bvid,
        "cid": int(song.get("cid") or stored.get("cid") or source.get("cid") or 0),
        "page": int(song.get("page") or stored.get("page") or source.get("page") or 1),
        "title": str(song.get("title") or stored.get("title") or source.get("title") or directory.name),
        "artist": str(song.get("artist") or stored.get("artist") or source.get("owner") or ""),
        "sourceOwner": str(song.get("sourceOwner") or stored.get("sourceOwner") or source.get("owner") or ""),
        "durationSeconds": float(song.get("durationSeconds") or stored.get("durationSeconds") or source.get("duration") or 0),
        "quality": str(song.get("quality") or stored.get("quality") or "本地恢复"),
        "status": str(song.get("status") or stored.get("status") or "ready"),
        "remoteCoverUrl": str(song.get("remoteCoverUrl") or stored.get("coverUrl") or source.get("cover_url") or ""),
    }


def reindex_portable_library(store: LibraryStore, media_root: Path) -> dict[str, int]:
    """Recover playable catalog rows from per-song manifests and sidecars."""
    root = media_root.expanduser().resolve()
    result = {"scanned": 0, "songs": 0, "lyrics": 0, "skipped": 0}
    if not root.is_dir():
        return result
    for directory in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
        if not directory.is_dir() or directory.name.startswith("."):
            continue
        result["scanned"] += 1
        payload = _manifest(directory / MANIFEST_NAME)
        if payload is None:
            result["skipped"] += 1
            continue
        paths = _portable_paths(directory, payload)
        if "original" not in paths:
            result["skipped"] += 1
            continue
        metadata = _song_metadata(directory, payload, store.get_song(directory.name))
        media = {
            kind: f"/media/{directory.name}/{path.name}"
            for kind, path in paths.items()
            if kind in {"video", "original", "accompaniment"}
        }
        media["manifest"] = f"/media/{directory.name}/{MANIFEST_NAME}"
        ready = "accompaniment" in paths
        cover = paths.get("cover")
        store.upsert_song(
            {
                **metadata,
                "status": "ready" if ready else metadata["status"],
                "coverUrl": (
                    f"/media/{directory.name}/{cover.name}"
                    if cover is not None
                    else metadata["remoteCoverUrl"]
                ),
                "media": media,
                "metadata": {
                    "hasEmbeddedLyrics": False,
                    "reindexedFromManifest": True,
                    "activeBuildId": str(payload.get("build", {}).get("id") or "")
                    if isinstance(payload.get("build"), dict)
                    else "",
                },
            }
        )
        result["songs"] += 1
        lyrics_path = paths.get("lyrics")
        if lyrics_path is not None and store.get_lyrics(directory.name) is None:
            candidate = _candidate_from_sidecar(lyrics_path)
            if candidate is not None:
                store.save_lyrics(directory.name, candidate)
                result["lyrics"] += 1
    return result


def _copy_verified(source: Path, destination: Path) -> int:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    if source.stat().st_size != destination.stat().st_size:
        raise OSError(f"迁移校验失败：{source.name} 大小不一致")
    if _sha256(source) != _sha256(destination):
        raise OSError(f"迁移校验失败：{source.name} 哈希不一致")
    return destination.stat().st_size


def _portable_asset(song_id: str, kind: str, path: Path) -> dict[str, Any]:
    format_info: dict[str, Any] = {}
    if kind in {"original", "accompaniment"} and path.suffix.casefold() == ".m4a":
        format_info = {
            "container": FINAL_AUDIO_CONTAINER,
            "codec": FINAL_AUDIO_CODEC,
            "bitrateKbps": FINAL_AUDIO_BITRATE_KBPS,
            "sampleRate": FINAL_AUDIO_SAMPLE_RATE,
            "channels": FINAL_AUDIO_CHANNELS,
        }
    elif kind == "lyrics":
        format_info = {"container": "json", "schema": "easy-ktv-lyrics-v1"}
    elif kind == "manifest":
        format_info = {"container": "json", "schema": "easy-ktv-manifest-v4"}
    return {
        "id": f"asset-{uuid.uuid4().hex}",
        "kind": kind,
        "relativePath": f"{song_id}/{path.name}",
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "durationSeconds": None,
        "format": format_info,
    }


def _copy_portable_file(kind: str, source: Path, destination: Path) -> tuple[Path, int]:
    if kind not in {"original", "accompaniment"}:
        return destination, _copy_verified(source, destination)
    suffix = source.suffix.casefold()
    if suffix == ".wav":
        compact = destination.with_suffix(".m4a")
        encode_pcm_wav_to_aac_m4a(source, compact)
        return compact, compact.stat().st_size
    if suffix != ".m4a":
        raise ValueError(
            f"{source.parent.name} 的 {kind} 音轨不是可迁移的 WAV/M4A 格式"
        )
    return destination, _copy_verified(source, destination)


def migrate_portable_library(
    *,
    store: LibraryStore,
    source_root: Path,
    target_root: Path,
) -> dict[str, Any]:
    """Copy complete songs to an empty volume, verify, then publish atomically.

    The source is never removed.  Hidden staging/superseded files, downloaded
    source audio, WAV files and the non-playback vocals stem are deliberately
    excluded from the destination package.
    """
    source = source_root.expanduser().resolve()
    target = target_root.expanduser().resolve()
    if source == target:
        raise ValueError("源曲库与目标曲库相同，无需迁移")
    if not source.is_dir():
        raise OSError("当前曲库硬盘未连接，无法迁移")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and any(target.iterdir()):
        raise ValueError("目标曲库不是空目录；为避免合并错库，请直接切换或换一块空硬盘")

    packages: list[tuple[Path, dict[str, Any], dict[str, Path], dict[str, Any]]] = []
    required_bytes = 0
    for directory in sorted(source.iterdir(), key=lambda path: path.name.casefold()):
        if not directory.is_dir() or directory.name.startswith("."):
            continue
        payload = _manifest(directory / MANIFEST_NAME)
        if payload is None:
            continue
        paths = _portable_paths(directory, payload)
        if "original" not in paths or "accompaniment" not in paths:
            continue
        selected_lyrics = store.get_lyrics(directory.name)
        if selected_lyrics is not None and "lyrics" not in paths:
            write_lyrics_sidecar(
                source,
                directory.name,
                selected_lyrics,
                store=store,
            )
            payload = _manifest(directory / MANIFEST_NAME) or payload
            paths = _portable_paths(directory, payload)
        metadata = _song_metadata(directory, payload, store.get_song(directory.name))
        packages.append((directory, payload, paths, metadata))
        required_bytes += sum(path.stat().st_size for path in paths.values())
        required_bytes += (directory / MANIFEST_NAME).stat().st_size
    if not packages:
        raise ValueError("当前曲库没有可迁移的完整歌曲")

    available = shutil.disk_usage(target.parent).free
    reserve = 64 * 1024 * 1024
    if available < required_bytes + reserve:
        raise OSError(
            "目标硬盘空间不足：至少还需保留 "
            f"{required_bytes + reserve - available} 字节"
        )

    staging = target.with_name(f".{target.name}.migration-{uuid.uuid4().hex}")
    staging.mkdir(parents=False, exist_ok=False)
    copied_bytes = 0
    try:
        for directory, original_manifest, paths, metadata in packages:
            destination = staging / directory.name
            destination.mkdir()
            copied: dict[str, Path] = {}
            for kind in ("video", "original", "accompaniment", "cover", "lyrics"):
                path = paths.get(kind)
                if path is None:
                    continue
                output = destination / path.name
                output, output_bytes = _copy_portable_file(
                    kind,
                    path,
                    output,
                )
                copied_bytes += output_bytes
                copied[kind] = output
            if "cover" not in copied:
                copied["cover"] = ensure_portable_cover(
                    destination,
                    source_url=metadata["remoteCoverUrl"],
                    title=metadata["title"],
                    artist=metadata["artist"],
                )
                copied_bytes += copied["cover"].stat().st_size

            build = original_manifest.get("build")
            build = dict(build) if isinstance(build, dict) else {}
            source_metadata = original_manifest.get("source")
            source_metadata = dict(source_metadata) if isinstance(source_metadata, dict) else {}
            source_metadata.pop("cached_audio", None)
            source_metadata.pop("cached_video", None)
            tracks = {
                kind: copied[kind].name
                for kind in ("video", "original", "accompaniment")
                if kind in copied
            }
            sidecars = {
                "cover": copied["cover"].name,
                "lyrics": (
                    copied["lyrics"].name
                    if "lyrics" in copied
                    else LYRICS_SIDECAR_NAME
                ),
            }
            manifest = {
                "format_version": PORTABLE_FORMAT_VERSION,
                "song": {
                    key: value
                    for key, value in metadata.items()
                    if key != "remoteCoverUrl"
                }
                | {
                    "status": "ready",
                    "coverFile": copied["cover"].name,
                    "remoteCoverUrl": metadata["remoteCoverUrl"],
                },
                "source": source_metadata,
                "build": build,
                "tracks": tracks,
                "playback": {
                    "original_mode": copied["original"].name,
                    "accompaniment_mode": copied["accompaniment"].name,
                    **(
                        {"video": copied["video"].name}
                        if "video" in copied
                        else {}
                    ),
                    "switching": "seek both tracks to the same media timestamp",
                },
                "sidecars": sidecars,
                "storage": {
                    "profile": "portable-space-saving-aac",
                    "container": FINAL_AUDIO_CONTAINER,
                    "codec": FINAL_AUDIO_CODEC,
                    "bitrate_kbps": FINAL_AUDIO_BITRATE_KBPS,
                    "wav_retained": False,
                    "source_audio_retained": False,
                    "vocals_retained": False,
                },
                "assets": [
                    _portable_asset(directory.name, kind, path)
                    for kind, path in copied.items()
                ],
            }
            _atomic_write_json(destination / MANIFEST_NAME, manifest)

        if target.exists():
            target.rmdir()
        os.replace(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {
        "songsCopied": len(packages),
        "bytesCopied": copied_bytes,
        "sourcePreserved": True,
        "targetLibraryPath": str(target),
    }
