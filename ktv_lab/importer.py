from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .audio import (
    FINAL_AUDIO_BITRATE_KBPS,
    FINAL_AUDIO_CHANNELS,
    FINAL_AUDIO_CODEC,
    FINAL_AUDIO_CONTAINER,
    FINAL_AUDIO_SAMPLE_RATE,
    encode_pcm_wav_to_aac_m4a,
    inspect_pcm_wav,
)
from .bilibili import (
    BilibiliError,
    choose_audio,
    choose_video,
    download_audio,
    download_video,
    extract_bvid,
    resolve_video,
)
from .catalog import LibraryStore
from .library_portability import (
    attach_automatic_lyrics,
    PORTABLE_FORMAT_VERSION,
    ensure_portable_cover,
)
from .separation import default_assets_root, separate_media


PIPELINE_VERSION = "spleeter-2stems-fp16-chunked-aac-v2"
INTERNAL_LIBRARY_LIMIT_BYTES = 2 * 1024**3
INTERNAL_FREE_RESERVE_BYTES = 1024**3


class ImportCancelled(RuntimeError):
    """Raised at a durable worker checkpoint after a cancellation request."""


@dataclass(frozen=True)
class ImportOptions:
    source: str
    page: int = 1
    title_hint: str = ""
    artist_hint: str = ""
    with_video: bool = True
    prepare_stems: bool = True
    max_video_height: int = 1080
    has_embedded_lyrics: bool = False

    def persisted(self) -> dict[str, Any]:
        """Return only deterministic options; credentials never belong in SQLite."""
        return {
            "page": self.page,
            "titleHint": self.title_hint,
            "artistHint": self.artist_hint,
            "withVideo": self.with_video,
            "prepareStems": self.prepare_stems,
            "maxVideoHeight": self.max_video_height,
            "hasEmbeddedLyrics": self.has_embedded_lyrics,
        }

    @classmethod
    def from_persisted(
        cls,
        *,
        source: str,
        values: dict[str, Any],
    ) -> "ImportOptions":
        return cls(
            source=source,
            page=int(values.get("page") or 1),
            title_hint=str(values.get("titleHint") or ""),
            artist_hint=str(values.get("artistHint") or ""),
            with_video=bool(values.get("withVideo", True)),
            prepare_stems=bool(values.get("prepareStems", True)),
            max_video_height=int(values.get("maxVideoHeight") or 1080),
            has_embedded_lyrics=bool(
                values.get("hasEmbeddedLyrics", False)
            ),
        )


class ImportManager:
    """Serial, resumable Bilibili download and media-build worker.

    The thread pool remains deliberately single-worker for low-memory devices.
    Unlike the old in-memory queue, every submitted job now has a persisted
    spec, checkpoint and attempt history.  A service restart re-queues that
    spec, re-resolves expiring CDN URLs and retains ``.part`` files in staging
    for Range continuation.
    """

    def __init__(
        self,
        *,
        store: LibraryStore,
        media_root: Path,
        cookie_file: Path | None = None,
        assets_root: Path | None = None,
        resume_pending: bool = True,
        allow_unavailable: bool = False,
        auto_lyrics: bool = False,
    ) -> None:
        self.store = store
        self.auto_lyrics = auto_lyrics
        self.media_root = media_root.resolve()
        self.allow_unavailable = allow_unavailable
        if self.media_root.exists() or not allow_unavailable:
            self.media_root.mkdir(parents=True, exist_ok=True)
        # Keep the configured *path* even before the user has logged in.  A
        # personal KTV server can stay open while its owner completes a QR
        # login in the settings page; each new job snapshots whether that path
        # exists so it can immediately use the newly written Cookie.
        self.cookie_file = cookie_file.resolve() if cookie_file else None
        self.assets_root = (
            assets_root.resolve()
            if assets_root
            else default_assets_root().resolve()
        )
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="ktv-import",
        )
        self._lock = threading.RLock()
        self._active_song_ids: set[str] = set()
        self._futures: dict[str, Future[Any]] = {}
        if resume_pending:
            self._resume_pending_jobs()

    @staticmethod
    def _storage_state() -> dict[str, Any]:
        configured = os.environ.get("KTV_STORAGE_STATE_FILE", "").strip()
        if not configured:
            return {}
        try:
            payload = json.loads(Path(configured).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _directory_bytes(root: Path) -> int:
        total = 0
        if not root.is_dir():
            return 0
        for directory, _, filenames in os.walk(root):
            for filename in filenames:
                try:
                    total += (Path(directory) / filename).stat().st_size
                except OSError:
                    continue
        return total

    def _ensure_media_root(self) -> None:
        state = self._storage_state()
        if str(state.get("mode") or "") == "offline" or state.get("mounted") is False:
            raise RuntimeError("已选择的曲库硬盘未连接；不会自动改用内置存储")
        try:
            self.media_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError("曲库硬盘未连接或当前不可写") from exc
        if not self.media_root.is_dir() or not os.access(self.media_root, os.W_OK):
            raise RuntimeError("曲库硬盘未连接或当前不可写")
        if str(state.get("mode") or "") == "internal-temporary":
            library_bytes = self._directory_bytes(self.media_root)
            free_bytes = shutil.disk_usage(self.media_root).free
            if library_bytes >= INTERNAL_LIBRARY_LIMIT_BYTES:
                raise RuntimeError(
                    "内置临时曲库已达到 2 GB 上限；请连接外置硬盘后再导入"
                )
            if free_bytes < INTERNAL_FREE_RESERVE_BYTES:
                raise RuntimeError(
                    "内置存储不足 1 GB 安全余量；请连接外置硬盘后再导入"
                )

    def _ensure_estimated_capacity(self, required_bytes: int) -> None:
        state = self._storage_state()
        if str(state.get("mode") or "") != "internal-temporary":
            return
        library_bytes = self._directory_bytes(self.media_root)
        free_bytes = shutil.disk_usage(self.media_root).free
        if library_bytes + required_bytes > INTERNAL_LIBRARY_LIMIT_BYTES:
            raise RuntimeError(
                "这首歌的下载与处理空间会超过内置临时曲库 2 GB 上限；"
                "请先选择外置硬盘"
            )
        if free_bytes - required_bytes < INTERNAL_FREE_RESERVE_BYTES:
            raise RuntimeError(
                "内置存储无法在处理后保留 1 GB 安全余量；请先选择外置硬盘"
            )

    def _cookie_file_for_job(self) -> Path | None:
        """Return a Cookie path only when it exists at job start."""
        candidate = self.cookie_file
        return candidate if candidate is not None and candidate.is_file() else None

    @staticmethod
    def song_id_for(bvid: str, page: int) -> str:
        return f"bili-{bvid.lower()}-p{page}"

    @staticmethod
    def _validate_options(options: ImportOptions) -> str:
        bvid = extract_bvid(options.source)
        if options.page < 1:
            raise ValueError("分 P 必须大于等于 1")
        if options.max_video_height < 360:
            raise ValueError("视频高度上限不能低于 360")
        return bvid

    def _resume_pending_jobs(self) -> None:
        """Schedule recoverable persisted jobs without touching legacy rows."""
        for recovered in self.store.recoverable_jobs():
            job = recovered["job"]
            spec = recovered["spec"]
            old_build_id = str(spec.get("checkpoint", {}).get("buildId") or "")
            if old_build_id:
                self.store.fail_media_build(
                    old_build_id,
                    "服务重启；由新的恢复尝试接管。",
                )
            try:
                options = ImportOptions.from_persisted(
                    source=str(spec["source"]),
                    values=dict(spec["options"]),
                )
                bvid = self._validate_options(options)
                self._submit(
                    job_id=str(job["id"]),
                    song_id=str(job["songId"]),
                    bvid=bvid,
                    options=options,
                )
            except Exception as exc:
                message = str(exc).strip()[:2000] or type(exc).__name__
                self.store.update_job(
                    str(job["id"]),
                    status="failed",
                    phase="failed",
                    stage="恢复任务规格无效",
                    progress=0,
                    eta="请重新导入",
                    error=message,
                    error_code="invalid_recovery_spec",
                )

    def _submit(
        self,
        *,
        job_id: str,
        song_id: str,
        bvid: str,
        options: ImportOptions,
    ) -> None:
        with self._lock:
            if song_id in self._active_song_ids:
                raise ValueError("该歌曲已有正在执行的导入任务")
            self._active_song_ids.add(song_id)
            future = self._executor.submit(
                self._run,
                job_id,
                song_id,
                bvid,
                options,
            )
            self._futures[job_id] = future

        def forget_finished(_: Future[Any]) -> None:
            with self._lock:
                self._futures.pop(job_id, None)

        future.add_done_callback(forget_finished)

    def start(
        self,
        options: ImportOptions,
    ) -> dict[str, Any]:
        self._ensure_media_root()
        bvid = self._validate_options(options)
        song_id = self.song_id_for(bvid, options.page)
        with self._lock:
            existing = self.store.get_song(song_id)
            if existing and existing.get("ready"):
                return {
                    "song": existing,
                    "job": None,
                    "reused": True,
                }
            if song_id in self._active_song_ids:
                active_job = next(
                    (
                        job
                        for job in self.store.list_jobs()
                        if job["songId"] == song_id
                        and job["status"] in {"waiting", "running"}
                    ),
                    None,
                )
                return {
                    "song": existing,
                    "job": active_job,
                    "reused": True,
                }

            placeholder = self.store.upsert_song(
                {
                    "id": song_id,
                    "bvid": bvid,
                    "page": options.page,
                    "title": options.title_hint.strip() or bvid,
                    "artist": options.artist_hint.strip(),
                    "status": "processing",
                    "metadata": {
                        "hasEmbeddedLyrics": (
                            options.has_embedded_lyrics
                        ),
                    },
                }
            )
            job_id = f"job-{uuid.uuid4().hex[:12]}"
            job = self.store.create_job(
                job_id=job_id,
                song_id=song_id,
                bvid=bvid,
                stage="等待读取 B站片源",
                source=options.source,
                options=options.persisted(),
            )
            self._submit(
                job_id=job_id,
                song_id=song_id,
                bvid=bvid,
                options=options,
            )
            return {
                "song": placeholder,
                "job": job,
                "reused": False,
            }

    def retry(self, job_id: str) -> dict[str, Any]:
        self._ensure_media_root()
        existing_job = self.store.get_job(job_id)
        if existing_job is None:
            raise KeyError(f"任务不存在：{job_id}")
        spec = self.store.get_job_spec(job_id)
        if spec is None:
            raise ValueError("任务没有可恢复的导入规格")
        option_values = spec.get("options")
        if not isinstance(option_values, dict):
            raise ValueError("任务的导入选项损坏，无法重试")
        try:
            options = ImportOptions.from_persisted(
                source=str(spec["source"]),
                values=option_values,
            )
            bvid = self._validate_options(options)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("任务的导入规格无效，无法重试") from exc
        with self._lock:
            if str(existing_job["songId"]) in self._active_song_ids:
                raise ValueError("该歌曲已有正在执行的导入任务")
            job = self.store.retry_job(job_id)
            stored = self.store.get_song(str(job["songId"])) or {}
            self.store.upsert_song(
                {
                    **stored,
                    "id": str(job["songId"]),
                    "bvid": bvid,
                    "page": options.page,
                    "status": "processing",
                }
            )
            try:
                self._submit(
                    job_id=job_id,
                    song_id=str(job["songId"]),
                    bvid=bvid,
                    options=options,
                )
            except Exception as exc:
                message = str(exc).strip()[:2000] or type(exc).__name__
                self.store.update_job(
                    job_id,
                    status="failed",
                    phase="failed",
                    stage="无法重新提交任务",
                    progress=0,
                    eta="可重试",
                    error=message,
                    error_code="executor",
                )
                self.store.upsert_song(
                    {
                        **stored,
                        "id": str(job["songId"]),
                        "bvid": bvid,
                        "page": options.page,
                        "status": "failed",
                    }
                )
                raise
        return {
            "job": self.store.get_job(job_id),
            "song": self.store.get_song(str(existing_job["songId"])),
        }

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.store.request_job_cancel(job_id)
        if job["status"] == "cancelled":
            with self._lock:
                future = self._futures.get(job_id)
                if future is not None and future.cancel():
                    self._active_song_ids.discard(str(job["songId"]))
        return {"job": self.store.get_job(job_id)}

    def is_active(self, song_id: str) -> bool:
        """Whether this process is still writing media for ``song_id``."""
        with self._lock:
            return song_id in self._active_song_ids

    def _check_cancel(self, job_id: str) -> None:
        if self.store.is_job_cancel_requested(job_id):
            raise ImportCancelled("已收到取消请求；保留 staging 文件以便之后重试。")

    def _update_job(
        self,
        job_id: str,
        *,
        phase: str,
        stage: str,
        progress: int,
        eta: str,
        checkpoint: dict[str, Any] | None = None,
    ) -> None:
        self.store.update_job(
            job_id,
            status="running",
            phase=phase,
            stage=stage,
            progress=max(0, min(99, progress)),
            eta=eta,
            error="",
            error_code="",
            checkpoint=checkpoint,
        )

    @staticmethod
    def _audio_suffix(mime_type: str, kind: str) -> str:
        if kind == "flac" or "flac" in mime_type.casefold():
            return ".flac"
        return ".m4a"

    @staticmethod
    def _media_url(song_id: str, filename: str) -> str:
        return "/media/" + "/".join([song_id, filename])

    def _staging_dir(
        self,
        job_id: str,
        checkpoint: dict[str, Any],
    ) -> Path:
        configured = str(checkpoint.get("stagingDir") or "").strip()
        if configured:
            candidate = (self.media_root / configured).resolve()
            try:
                candidate.relative_to(self.media_root)
            except ValueError as exc:
                raise ValueError("任务 staging 路径不在曲库目录内") from exc
            return candidate
        return (self.media_root / ".staging" / job_id).resolve()

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _asset_record(
        self,
        *,
        build_id: str,
        kind: str,
        path: Path,
        song_id: str,
        duration_seconds: float | None = None,
    ) -> dict[str, Any]:
        if not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError(f"构建资产缺失或为空：{path.name}")
        format_info: dict[str, Any] = {}
        duration = duration_seconds
        if path.suffix.casefold() == ".wav":
            wav = inspect_pcm_wav(path)
            if wav.frames <= 0:
                raise RuntimeError(f"WAV 没有有效采样点：{path.name}")
            duration = round(wav.duration_seconds, 6)
            format_info = {
                "container": "wav",
                "sampleRate": wav.sample_rate,
                "channels": wav.channels,
                "sampleWidthBytes": wav.sample_width,
                "frames": wav.frames,
            }
        elif (
            path.suffix.casefold() == ".m4a"
            and kind in {"original", "accompaniment", "vocals"}
        ):
            format_info = {
                "container": FINAL_AUDIO_CONTAINER,
                "codec": FINAL_AUDIO_CODEC,
                "bitrateKbps": FINAL_AUDIO_BITRATE_KBPS,
                "sampleRate": FINAL_AUDIO_SAMPLE_RATE,
                "channels": FINAL_AUDIO_CHANNELS,
            }
        return {
            "id": f"asset-{uuid.uuid4().hex}",
            "kind": kind,
            "relativePath": f"{song_id}/{path.name}",
            "bytes": path.stat().st_size,
            "sha256": self._sha256(path),
            "durationSeconds": duration,
            "format": format_info,
            "_buildId": build_id,
        }

    def _compact_separated_tracks(
        self,
        *,
        job_id: str,
        tracks: dict[str, Path],
        checkpoint: dict[str, Any],
    ) -> tuple[dict[str, Path], dict[str, float]]:
        """Turn temporary separator WAVs into final AAC/M4A tracks.

        Every M4A is fully encoded and verified before a single temporary WAV
        is removed.  This method only operates inside the unpublished staging
        directory, so a failed import never changes a currently playable song.
        """
        compacted: dict[str, Path] = {}
        durations: dict[str, float] = {}
        staging_root = (self.media_root / ".staging").resolve()
        for source in tracks.values():
            try:
                source.resolve().relative_to(staging_root)
            except ValueError as exc:
                raise ValueError("仅允许压缩未发布的 staging 音轨") from exc
            # A cancelled or failed attempt may leave a compacted output in
            # its reusable staging directory.  It is never a published asset,
            # and a fresh WAV exists beside it, so clearing it prevents a
            # retry from being blocked by the no-overwrite encoder contract.
            source.with_suffix(".m4a").unlink(missing_ok=True)
        total = len(tracks)
        try:
            for index, (kind, source) in enumerate(tracks.items(), start=1):
                self._check_cancel(job_id)
                destination = source.with_suffix(".m4a")
                last_reported_percent = -1

                def encoding_progress(percent: int) -> None:
                    nonlocal last_reported_percent
                    bounded = max(0, min(100, int(percent)))
                    if bounded == last_reported_percent:
                        return
                    last_reported_percent = bounded
                    completed_tracks = (index - 1) + bounded / 100
                    overall = 85 + round(
                        completed_tracks / max(total, 1) * 4
                    )
                    self._update_job(
                        job_id,
                        phase="encoding",
                        stage=(
                            f"压缩最终 AAC 音轨 {index}/{total}"
                            f" · {bounded}%"
                            f"（{FINAL_AUDIO_BITRATE_KBPS} kbps）"
                        ),
                        progress=overall,
                        eta="正在快速编码并写入 M4A 容器",
                        checkpoint=checkpoint,
                    )

                info = encode_pcm_wav_to_aac_m4a(
                    source,
                    destination,
                    progress_callback=encoding_progress,
                )
                compacted[kind] = destination
                durations[kind] = round(info.duration_seconds, 6)
        except BaseException:
            for destination in compacted.values():
                destination.unlink(missing_ok=True)
            raise

        self._check_cancel(job_id)
        for source in tracks.values():
            source.unlink()
        return compacted, durations

    def _write_build_manifest(
        self,
        *,
        staging_dir: Path,
        build_id: str,
        source_version_id: str,
        assets: list[dict[str, Any]],
        media_files: dict[str, Path],
        song: dict[str, Any],
        cover_path: Path,
    ) -> Path:
        manifest_path = staging_dir / "manifest.json"
        payload: dict[str, Any] = {}
        if manifest_path.is_file():
            try:
                raw = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    payload = raw
            except (OSError, json.JSONDecodeError):
                payload = {}
        payload["format_version"] = PORTABLE_FORMAT_VERSION
        payload["build"] = {
            "id": build_id,
            "source_version_id": source_version_id,
            "pipeline_version": PIPELINE_VERSION,
            "published_by": "ktv_lab.importer",
        }
        source = payload.get("source")
        if isinstance(source, dict):
            source = dict(source)
            source.pop("cached_audio", None)
            source.pop("cached_video", None)
            payload["source"] = source
        payload["song"] = {
            "id": str(song["id"]),
            "bvid": str(song.get("bvid") or ""),
            "cid": int(song.get("cid") or 0),
            "page": int(song.get("page") or 1),
            "title": str(song.get("title") or song["id"]),
            "artist": str(song.get("artist") or ""),
            "sourceOwner": str(song.get("sourceOwner") or ""),
            "durationSeconds": float(song.get("durationSeconds") or 0),
            "quality": str(song.get("quality") or ""),
            "status": str(song.get("status") or "ready"),
            "coverFile": cover_path.name,
            "remoteCoverUrl": str(song.get("remoteCoverUrl") or ""),
        }
        final_tracks = {
            kind: path
            for kind, path in media_files.items()
            if kind in {"video", "original", "accompaniment"}
        }
        payload["tracks"] = {
            kind: path.name for kind, path in final_tracks.items()
        }
        playback: dict[str, Any] = {
            "switching": "seek both tracks to the same media timestamp",
        }
        if video := final_tracks.get("video"):
            playback["video"] = video.name
        if original := final_tracks.get("original"):
            playback["original_mode"] = original.name
        if accompaniment := final_tracks.get("accompaniment"):
            playback["accompaniment_mode"] = accompaniment.name
        payload["playback"] = playback
        sidecars = payload.get("sidecars")
        sidecars = dict(sidecars) if isinstance(sidecars, dict) else {}
        sidecars["cover"] = cover_path.name
        # The fixed sidecar path may be created later when the owner chooses
        # lyrics.  At that point the manifest and its catalog hash are updated
        # atomically with the new sidecar asset.
        sidecars["lyrics"] = "lyrics.json"
        payload["sidecars"] = sidecars
        payload["storage"] = {
            "profile": "portable-space-saving-aac",
            "container": FINAL_AUDIO_CONTAINER,
            "codec": FINAL_AUDIO_CODEC,
            "bitrate_kbps": FINAL_AUDIO_BITRATE_KBPS,
            "wav_retained": False,
            "source_audio_retained": False,
            "vocals_retained": False,
        }
        existing_notes = payload.get("notes")
        notes = (
            [str(note) for note in existing_notes]
            if isinstance(existing_notes, list)
            else []
        )
        notes = [
            note
            for note in notes
            if "三条 WAV" not in note and "人声补零" not in note
        ]
        notes.append(
            "WAV 仅用于分离过程；曲库只发布原唱和伴奏两条 "
            f"{FINAL_AUDIO_BITRATE_KBPS} kbps AAC/M4A 音轨。"
        )
        payload["notes"] = list(dict.fromkeys(notes))
        payload["assets"] = [
            {
                key: value
                for key, value in asset.items()
                if not key.startswith("_")
            }
            for asset in assets
        ]
        temporary = manifest_path.with_name(
            f".{manifest_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, manifest_path)
        return manifest_path

    def _publish_staging(self, staging_dir: Path, song_id: str) -> Path:
        """Atomically replace only a non-ready legacy/failed directory.

        Existing bytes are moved into a recoverable ``.superseded`` directory
        rather than deleted.  A successful job never exposes a half-built
        directory at ``library/<song_id>`` because the final rename happens
        only after every asset and manifest has been validated.
        """
        staging_dir = staging_dir.resolve()
        final_dir = (self.media_root / song_id).resolve()
        try:
            staging_dir.relative_to(self.media_root / ".staging")
            final_dir.relative_to(self.media_root)
        except ValueError as exc:
            raise RuntimeError("拒绝发布到曲库目录之外") from exc
        if not staging_dir.is_dir():
            raise RuntimeError("staging 目录不存在，无法发布")
        if final_dir.exists():
            archive_root = (self.media_root / ".superseded").resolve()
            archive_root.mkdir(parents=True, exist_ok=True)
            archive = archive_root / (
                f"{song_id}-{int(time.time())}-{uuid.uuid4().hex[:8]}"
            )
            os.replace(final_dir, archive)
        os.replace(staging_dir, final_dir)
        return final_dir

    @staticmethod
    def _failure_code(exc: Exception) -> str:
        if isinstance(exc, BilibiliError):
            return "source_or_network"
        if isinstance(exc, OSError):
            return "storage_or_io"
        if isinstance(exc, ValueError):
            return "validation"
        return "pipeline"

    def _attach_lyrics(self, song_id: str) -> None:
        """The song is already playable, so a lyric failure is never an error."""
        if not self.auto_lyrics:
            return
        try:
            attach_automatic_lyrics(self.store, self.media_root, song_id)
        except Exception as exc:  # noqa: BLE001 - providers fail in many ways
            print(f"[lyrics] automatic match skipped: {exc}")

    def _run(
        self,
        job_id: str,
        song_id: str,
        bvid: str,
        options: ImportOptions,
    ) -> None:
        build_id = ""
        checkpoint = self.store.get_job_spec(job_id) or {}
        checkpoint_values = dict(checkpoint.get("checkpoint") or {})
        staging_dir = self._staging_dir(job_id, checkpoint_values)
        checkpoint_values["stagingDir"] = str(
            staging_dir.relative_to(self.media_root)
        ).replace("\\", "/")
        try:
            self._ensure_media_root()
            self._check_cancel(job_id)
            self._update_job(
                job_id,
                phase="resolving",
                stage="解析 BVID / CID / DASH",
                progress=3,
                eta="正在连接 B站",
                checkpoint=checkpoint_values,
            )
            # Snapshot the auth state for this job.  Login writes the Cookie
            # atomically, so an in-flight job is not exposed to a partial
            # credential file if the owner re-authenticates later.
            cookie_file = self._cookie_file_for_job()
            resource = resolve_video(
                bvid,
                page=options.page,
                cookie_file=cookie_file,
            )
            self._check_cancel(job_id)
            audio = choose_audio(resource.audio)
            video = (
                choose_video(
                    resource.video,
                    max_height=options.max_video_height,
                )
                if options.with_video
                else None
            )
            estimated_download = resource.duration * (
                audio.bandwidth + (video.bandwidth if video is not None else 0)
            ) / 8
            estimated_processing = 0.0
            if options.prepare_stems:
                # Original, accompaniment and vocals exist together only in
                # staging.  The final package keeps two AAC tracks, but the
                # peak-space check must include all temporary PCM bytes.
                estimated_processing = (
                    resource.duration * 44_100 * 2 * 2 * 3
                    + resource.duration * FINAL_AUDIO_BITRATE_KBPS * 1_000 / 8 * 2
                )
            self._ensure_estimated_capacity(
                round((estimated_download + estimated_processing + 8 * 1024**2) * 1.1)
            )
            title = options.title_hint.strip() or resource.title
            artist = options.artist_hint.strip() or resource.owner
            quality_parts = [f"{audio.kbps:.0f} kbps"]
            if video is not None:
                quality_parts.insert(
                    0,
                    f"{video.height}P {video.codec_family.upper()}",
                )

            source_metadata: dict[str, object] = {
                "type": "bilibili",
                **resource.public_dict(),
                "selected_audio": audio.public_dict(),
                "authenticated": cookie_file is not None,
            }
            if video is not None:
                source_metadata["selected_video"] = video.public_dict()
            source_fingerprint = json.dumps(
                {
                    "bvid": resource.bvid,
                    "cid": resource.cid,
                    "page": resource.page,
                    "audio": audio.id,
                    "video": video.id if video is not None else 0,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            source_version_id = (
                "source-"
                + hashlib.sha256(source_fingerprint.encode("utf-8")).hexdigest()[:24]
            )
            self.store.upsert_source_version(
                source_id=source_version_id,
                song_id=song_id,
                bvid=resource.bvid,
                cid=resource.cid,
                page=resource.page,
                audio_id=audio.id,
                video_id=video.id if video is not None else 0,
                source=source_metadata,
            )
            build_id = f"build-{uuid.uuid4().hex}"
            self.store.create_media_build(
                build_id=build_id,
                song_id=song_id,
                job_id=job_id,
                source_version_id=source_version_id,
                pipeline_version=PIPELINE_VERSION,
            )
            checkpoint_values["buildId"] = build_id
            # Persist the build linkage before any directory or network work.
            # A process loss in the next few instructions can then mark this
            # exact build as interrupted during recovery instead of orphaning
            # an untraceable "building" row.
            self._update_job(
                job_id,
                phase="resolving",
                stage="已确定来源与构建版本",
                progress=8,
                eta="准备下载媒体",
                checkpoint=checkpoint_values,
            )
            song_metadata: dict[str, Any] = {
                "id": song_id,
                "bvid": resource.bvid,
                "cid": resource.cid,
                "page": resource.page,
                "title": title,
                "artist": artist,
                "sourceOwner": resource.owner,
                "durationSeconds": resource.duration,
                "coverUrl": resource.cover_url,
                "remoteCoverUrl": resource.cover_url,
                "status": "processing",
                "quality": " · ".join(quality_parts),
                "metadata": {
                    "hasEmbeddedLyrics": options.has_embedded_lyrics,
                },
            }
            self.store.upsert_song(song_metadata)
            staging_dir.mkdir(parents=True, exist_ok=True)
            cover_path = ensure_portable_cover(
                staging_dir,
                source_url=resource.cover_url,
                title=title,
                artist=artist,
                cookie_file=cookie_file,
            )

            audio_path = staging_dir / (
                f"source_audio_{audio.id}"
                f"{self._audio_suffix(audio.mime_type, audio.kind)}"
            )
            source_metadata["cached_audio"] = audio_path.name
            self._update_job(
                job_id,
                phase="downloading",
                stage="下载 B站 DASH 音频",
                progress=12,
                eta="取决于片源大小；支持断点续传",
                checkpoint=checkpoint_values,
            )
            download_audio(
                audio,
                audio_path,
                cookie_file=cookie_file,
                cancel_check=lambda: self._check_cancel(job_id),
            )
            self._check_cancel(job_id)

            video_path: Path | None = None
            if video is not None:
                video_path = staging_dir / (
                    f"source_video_{video.id}_{video.codec_family}.m4s"
                )
                source_metadata["cached_video"] = video_path.name
                self._update_job(
                    job_id,
                    phase="downloading",
                    stage="下载 B站 DASH 视频",
                    progress=36,
                    eta="取决于片源大小；支持断点续传",
                    checkpoint=checkpoint_values,
                )
                download_video(
                    video,
                    video_path,
                    cookie_file=cookie_file,
                    cancel_check=lambda: self._check_cancel(job_id),
                )
                self._check_cancel(job_id)

            media_files: dict[str, Path] = {}
            media_durations: dict[str, float] = {}
            if video_path is not None:
                media_files["video"] = video_path

            song_status = "downloaded"
            if options.prepare_stems:
                self._update_job(
                    job_id,
                    phase="decoding",
                    stage="解码并生成原唱轨",
                    progress=58,
                    eta="随后进行低内存分离",
                    checkpoint=checkpoint_values,
                )

                def separation_progress(done: int, total: int) -> None:
                    self._check_cancel(job_id)
                    ratio = done / max(total, 1)
                    self._update_job(
                        job_id,
                        phase="separating",
                        stage=f"分离人声与伴奏 {done}/{total}",
                        progress=62 + round(ratio * 24),
                        eta="CPU 处理中；可在分块边界取消",
                        checkpoint=checkpoint_values,
                    )

                separated = separate_media(
                    audio_path,
                    staging_dir,
                    assets_root=self.assets_root,
                    threads=4,
                    chunk_seconds=11.0,
                    overlap_seconds=2.0,
                    source_metadata=source_metadata,
                    progress_callback=separation_progress,
                )
                self._check_cancel(job_id)
                self._update_job(
                    job_id,
                    phase="encoding",
                    stage=(
                        "将临时 WAV 压缩为最终 AAC/M4A "
                        f"（{FINAL_AUDIO_BITRATE_KBPS} kbps）"
                    ),
                    progress=85,
                    eta="正在降低曲库占用空间",
                    checkpoint=checkpoint_values,
                )
                compacted_tracks, media_durations = (
                    self._compact_separated_tracks(
                        job_id=job_id,
                        tracks={
                            "original": separated.original,
                            "accompaniment": separated.accompaniment,
                        },
                        checkpoint=checkpoint_values,
                    )
                )
                # The isolated-vocals stem and downloaded DASH source are
                # processing inputs, not playback assets.  Removing them only
                # after both final M4A files validated keeps retries safe and
                # prevents the audio package from dwarfing the MV.
                separated.vocals.unlink()
                audio_path.unlink()
                media_files.update(compacted_tracks)
                song_status = "ready"
            else:
                media_files["original"] = audio_path

            self._update_job(
                job_id,
                phase="validating",
                stage="校验媒体哈希、长度与格式",
                progress=90,
                eta="准备原子发布",
                checkpoint=checkpoint_values,
            )
            self._check_cancel(job_id)
            asset_files = dict(media_files)
            asset_files["cover"] = cover_path
            assets = [
                self._asset_record(
                    build_id=build_id,
                    kind=kind,
                    path=path,
                    song_id=song_id,
                    duration_seconds=media_durations.get(kind),
                )
                for kind, path in asset_files.items()
            ]
            manifest_path = self._write_build_manifest(
                staging_dir=staging_dir,
                build_id=build_id,
                source_version_id=source_version_id,
                assets=assets,
                media_files=media_files,
                song={
                    **song_metadata,
                    "status": song_status,
                },
                cover_path=cover_path,
            )
            assets.append(
                self._asset_record(
                    build_id=build_id,
                    kind="manifest",
                    path=manifest_path,
                    song_id=song_id,
                )
            )
            self._check_cancel(job_id)
            self._update_job(
                job_id,
                phase="publishing",
                stage="原子发布已校验媒体",
                progress=97,
                eta="正在切换曲库版本",
                checkpoint=checkpoint_values,
            )
            published_dir = self._publish_staging(staging_dir, song_id)
            manifest_relative = f"{song_id}/{manifest_path.name}"
            self.store.publish_media_build(
                build_id=build_id,
                manifest_path=manifest_relative,
                assets=assets,
            )
            media = {
                kind: self._media_url(song_id, path.name)
                for kind, path in media_files.items()
            }
            media["manifest"] = self._media_url(song_id, manifest_path.name)
            stored = self.store.get_song(song_id) or {}
            self.store.upsert_song(
                {
                    **stored,
                    "id": song_id,
                    "bvid": resource.bvid,
                    "cid": resource.cid,
                    "page": resource.page,
                    "title": title,
                    "artist": artist,
                    "sourceOwner": resource.owner,
                    "durationSeconds": resource.duration,
                    "coverUrl": self._media_url(song_id, cover_path.name),
                    "status": song_status,
                    "quality": " · ".join(quality_parts),
                    "media": media,
                    "metadata": {
                        "hasEmbeddedLyrics": (
                            options.has_embedded_lyrics
                        ),
                        "activeBuildId": build_id,
                    },
                }
            )
            self.store.update_job(
                job_id,
                status="completed",
                phase="ready",
                stage=(
                    "已校验并发布视频与 KTV 音轨"
                    if song_status == "ready"
                    else "已校验并发布音视频缓存，尚未生成伴奏"
                ),
                progress=100,
                eta="已完成",
                error="",
                error_code="",
                checkpoint={
                    **checkpoint_values,
                    "publishedDir": str(
                        published_dir.relative_to(self.media_root)
                    ).replace("\\", "/"),
                },
            )
            self._attach_lyrics(song_id)
        except ImportCancelled as exc:
            if build_id:
                self.store.fail_media_build(build_id, str(exc))
            self.store.update_job(
                job_id,
                status="cancelled",
                phase="cancelled",
                stage="已取消，已保留可续 staging 文件",
                progress=0,
                eta="可重试",
                error="",
                error_code="cancelled",
                checkpoint=checkpoint_values,
            )
            existing = self.store.get_song(song_id) or {}
            self.store.upsert_song(
                {
                    **existing,
                    "id": song_id,
                    "bvid": bvid,
                    "page": options.page,
                    "title": (
                        existing.get("title")
                        or options.title_hint
                        or bvid
                    ),
                    "artist": (
                        existing.get("artist")
                        or options.artist_hint
                    ),
                    "status": "failed",
                }
            )
        except Exception as exc:
            message = str(exc).strip()[:2000] or type(exc).__name__
            if build_id:
                self.store.fail_media_build(build_id, message)
            self.store.update_job(
                job_id,
                status="failed",
                phase="failed",
                stage="导入失败（已保留 staging 以便重试）",
                progress=0,
                eta="可重试",
                error=message,
                error_code=self._failure_code(exc),
                checkpoint=checkpoint_values,
            )
            existing = self.store.get_song(song_id) or {}
            self.store.upsert_song(
                {
                    **existing,
                    "id": song_id,
                    "bvid": bvid,
                    "page": options.page,
                    "title": (
                        existing.get("title")
                        or options.title_hint
                        or bvid
                    ),
                    "artist": (
                        existing.get("artist")
                        or options.artist_hint
                    ),
                    "status": "failed",
                }
            )
        finally:
            with self._lock:
                self._active_song_ids.discard(song_id)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)
