from __future__ import annotations

import hashlib
import json
import os
import uuid
import wave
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
    validate_final_audio_bitrate,
)
from .catalog import LibraryStore


_FINAL_STEMS = (
    ("original", "00_original.wav"),
    ("accompaniment", "01_accompaniment.wav"),
)


@dataclass(frozen=True)
class AudioTrackPlan:
    kind: str
    source: Path
    destination: Path
    source_bytes: int
    duration_seconds: float
    estimated_output_bytes: int


@dataclass(frozen=True)
class LibraryAudioPlan:
    song_id: str
    directory: Path
    tracks: tuple[AudioTrackPlan, ...]
    redundant_files: tuple[Path, ...] = ()
    issues: tuple[str, ...] = ()

    @property
    def can_apply(self) -> bool:
        return bool(self.tracks or self.redundant_files) and not self.issues

    @property
    def source_bytes(self) -> int:
        return sum(track.source_bytes for track in self.tracks) + sum(
            path.stat().st_size
            for path in self.redundant_files
            if path.is_file()
        )

    @property
    def estimated_output_bytes(self) -> int:
        return sum(track.estimated_output_bytes for track in self.tracks)

    @property
    def estimated_reclaimed_bytes(self) -> int:
        return max(0, self.source_bytes - self.estimated_output_bytes)


@dataclass(frozen=True)
class LibraryAudioResult:
    song_id: str
    output_files: tuple[Path, ...]
    removed_files: tuple[Path, ...]
    retained_source_files: tuple[Path, ...]
    source_bytes: int
    output_bytes: int
    removed_bytes: int

    @property
    def reclaimed_bytes(self) -> int:
        return max(0, self.removed_bytes - self.output_bytes)


class LibraryAudioCompactor:
    """Conservatively replace finalized KTV stem WAVs with compact AAC/M4A.

    ``plan`` is read-only.  ``apply`` always creates and validates every M4A,
    then updates metadata, and only then removes the redundant WAV files.
    The published package keeps only the two playback tracks.  Once both are
    safe, the debug vocals stem and duplicate downloaded source audio are
    removed as well; the MV is never transcoded.
    """

    def __init__(
        self,
        *,
        store: LibraryStore | None,
        media_root: Path,
        bitrate_kbps: int = FINAL_AUDIO_BITRATE_KBPS,
    ) -> None:
        self.store = store
        self.media_root = media_root.resolve()
        self.bitrate_kbps = validate_final_audio_bitrate(bitrate_kbps)

    @staticmethod
    def _estimated_output_bytes(duration_seconds: float, bitrate_kbps: int) -> int:
        # AAC/M4A has a small container overhead.  This is deliberately an
        # estimate for the dry-run display, not a promise about final bytes.
        payload = round(duration_seconds * bitrate_kbps * 1_000 / 8)
        return max(16 * 1024, payload + 8 * 1024)

    def plan(self) -> list[LibraryAudioPlan]:
        if not self.media_root.is_dir():
            return []

        plans: list[LibraryAudioPlan] = []
        for directory in sorted(
            (
                path
                for path in self.media_root.iterdir()
                if path.is_dir() and not path.name.startswith(".")
            ),
            key=lambda path: path.name.casefold(),
        ):
            plan = self.plan_directory(directory)
            if plan is not None:
                plans.append(plan)
        return plans

    def plan_directory(self, directory: Path) -> LibraryAudioPlan | None:
        """Build a read-only conversion plan for one song/output directory."""
        directory = directory.resolve()
        try:
            directory.relative_to(self.media_root)
        except ValueError as exc:
            raise ValueError("待转换目录不在指定曲库目录内") from exc
        if not directory.is_dir() or directory.name.startswith("."):
            return None

        tracks: list[AudioTrackPlan] = []
        issues: list[str] = []
        for kind, filename in _FINAL_STEMS:
            source = directory / filename
            if not source.is_file():
                continue
            destination = source.with_suffix(".m4a")
            if destination.exists():
                issues.append(
                    f"{source.name} 的目标文件已存在：{destination.name}"
                )
                continue
            try:
                info = inspect_pcm_wav(source)
                if info.frames <= 0:
                    raise ValueError("没有有效采样点")
            except (OSError, ValueError, EOFError, wave.Error) as exc:
                issues.append(f"无法读取 {source.name}：{exc}")
                continue
            tracks.append(
                AudioTrackPlan(
                    kind=kind,
                    source=source,
                    destination=destination,
                    source_bytes=source.stat().st_size,
                    duration_seconds=round(info.duration_seconds, 6),
                    estimated_output_bytes=self._estimated_output_bytes(
                        info.duration_seconds,
                        self.bitrate_kbps,
                    ),
                )
            )
        if not tracks and not issues:
            has_playback_pair = all(
                any(
                    (directory / f"{stem}{suffix}").is_file()
                    for suffix in (".wav", ".m4a")
                )
                for stem in ("00_original", "01_accompaniment")
            )
            redundant = self._redundant_files(directory) if has_playback_pair else ()
            if not redundant:
                return None
        else:
            has_playback_pair = all(
                any(
                    (directory / f"{stem}{suffix}").is_file()
                    for suffix in (".wav", ".m4a")
                )
                for stem in ("00_original", "01_accompaniment")
            )
            redundant = self._redundant_files(directory) if has_playback_pair else ()
        return LibraryAudioPlan(
            song_id=directory.name,
            directory=directory,
            tracks=tuple(tracks),
            redundant_files=tuple(redundant),
            issues=tuple(issues),
        )

    @staticmethod
    def _redundant_files(directory: Path) -> tuple[Path, ...]:
        candidates = [
            directory / "02_vocals.wav",
            directory / "02_vocals.m4a",
            *directory.glob("source_audio_*"),
        ]
        return tuple(
            sorted(
                {
                    path.resolve()
                    for path in candidates
                    if path.is_file() and not path.name.endswith(".part")
                },
                key=lambda path: path.name.casefold(),
            )
        )

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _m4a_format(self) -> dict[str, Any]:
        return {
            "container": FINAL_AUDIO_CONTAINER,
            "codec": FINAL_AUDIO_CODEC,
            "bitrateKbps": self.bitrate_kbps,
            "sampleRate": FINAL_AUDIO_SAMPLE_RATE,
            "channels": FINAL_AUDIO_CHANNELS,
        }

    @staticmethod
    def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
        temporary = path.with_name(
            f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)

    def _rewrite_manifest(
        self,
        plan: LibraryAudioPlan,
    ) -> tuple[Path | None, dict[str, Any] | None]:
        manifest_path = plan.directory / "manifest.json"
        if not manifest_path.is_file():
            return None, None
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"无法更新 {plan.song_id} 的 manifest.json：{exc}") from exc
        if not isinstance(raw, dict):
            raise RuntimeError(f"无法更新 {plan.song_id} 的 manifest.json：根节点不是对象")
        payload = raw
        try:
            format_version = int(payload.get("format_version") or 1)
        except (TypeError, ValueError):
            format_version = 1
        payload["format_version"] = max(format_version, 4)
        source = payload.get("source")
        if isinstance(source, dict):
            source = dict(source)
            source.pop("cached_audio", None)
            payload["source"] = source

        tracks = payload.get("tracks")
        if not isinstance(tracks, dict):
            tracks = {}
        playback = payload.get("playback")
        if not isinstance(playback, dict):
            playback = {}
        for track in plan.tracks:
            tracks[track.kind] = track.destination.name
            if track.kind == "original":
                playback["original_mode"] = track.destination.name
            elif track.kind == "accompaniment":
                playback["accompaniment_mode"] = track.destination.name
        tracks.pop("vocals", None)
        playback.setdefault(
            "switching",
            "seek both tracks to the same media timestamp",
        )
        payload["tracks"] = tracks
        payload["playback"] = playback
        payload["storage"] = {
            "profile": "space-saving-aac",
            "container": FINAL_AUDIO_CONTAINER,
            "codec": FINAL_AUDIO_CODEC,
            "bitrate_kbps": self.bitrate_kbps,
            "wav_retained": False,
            "source_audio_retained": False,
            "vocals_retained": False,
        }

        old_notes = payload.get("notes")
        notes = (
            [str(note) for note in old_notes]
            if isinstance(old_notes, list)
            else []
        )
        notes = [note for note in notes if "三条 WAV" not in note]
        notes.append(
            "WAV 仅用于分离过程；发布到个人曲库的音轨为 "
            f"{self.bitrate_kbps} kbps AAC/M4A。"
        )
        payload["notes"] = list(dict.fromkeys(notes))

        raw_assets = payload.get("assets")
        assets = [item for item in raw_assets if isinstance(item, dict)] if isinstance(raw_assets, list) else []
        assets = [
            item
            for item in assets
            if str(item.get("kind") or "") not in {"vocals", "sourceAudio"}
        ]
        by_kind = {str(item.get("kind") or ""): item for item in assets}
        for track in plan.tracks:
            asset = by_kind.get(track.kind)
            if asset is None:
                asset = {
                    "id": f"asset-{uuid.uuid4().hex}",
                    "kind": track.kind,
                }
                assets.append(asset)
            asset.update(
                {
                    "relativePath": f"{plan.song_id}/{track.destination.name}",
                    "bytes": track.destination.stat().st_size,
                    "sha256": self._sha256(track.destination),
                    "durationSeconds": track.duration_seconds,
                    "format": self._m4a_format(),
                }
            )
        if assets:
            payload["assets"] = assets

        self._atomic_write_json(manifest_path, payload)
        return manifest_path, payload

    def _update_song_media(self, plan: LibraryAudioPlan) -> None:
        if self.store is None:
            return
        song = self.store.get_song(plan.song_id)
        if song is None:
            return
        media = dict(song.get("media") or {})
        media.pop("vocals", None)
        media.pop("sourceAudio", None)
        for track in plan.tracks:
            media[track.kind] = (
                f"/media/{plan.song_id}/{track.destination.name}"
            )
        self.store.update_song_media(plan.song_id, media)

    def _refresh_media_build(
        self,
        *,
        plan: LibraryAudioPlan,
        manifest_path: Path | None,
        payload: dict[str, Any] | None,
    ) -> None:
        if self.store is None:
            return
        if manifest_path is None or payload is None:
            return
        build = payload.get("build")
        build_id = str(build.get("id") or "") if isinstance(build, dict) else ""
        raw_assets = payload.get("assets")
        if not build_id or not isinstance(raw_assets, list):
            return

        assets: list[dict[str, Any]] = []
        required = {"id", "kind", "relativePath", "bytes", "sha256"}
        for item in raw_assets:
            if not isinstance(item, dict) or not required.issubset(item):
                return
            if str(item.get("kind")) == "manifest":
                continue
            assets.append(dict(item))
        assets.append(
            {
                "id": f"asset-{uuid.uuid4().hex}",
                "kind": "manifest",
                "relativePath": f"{plan.song_id}/{manifest_path.name}",
                "bytes": manifest_path.stat().st_size,
                "sha256": self._sha256(manifest_path),
                "durationSeconds": None,
                "format": {},
            }
        )
        try:
            self.store.publish_media_build(
                build_id=build_id,
                manifest_path=f"{plan.song_id}/{manifest_path.name}",
                assets=assets,
            )
        except KeyError:
            # Older libraries have manifests but no P0-C build row.  The
            # playable files and song metadata remain valid without one.
            return

    def apply(self, plan: LibraryAudioPlan) -> LibraryAudioResult:
        if not plan.can_apply:
            details = "; ".join(plan.issues) or "没有可转换的最终 WAV 音轨"
            raise ValueError(f"不能转换 {plan.song_id}：{details}")

        planned_source_bytes = plan.source_bytes
        outputs: list[Path] = []
        metadata_started = False
        try:
            for track in plan.tracks:
                encode_pcm_wav_to_aac_m4a(
                    track.source,
                    track.destination,
                    bitrate_kbps=self.bitrate_kbps,
                )
                outputs.append(track.destination)

            metadata_started = True
            manifest_path, manifest = self._rewrite_manifest(plan)
            self._update_song_media(plan)
            self._refresh_media_build(
                plan=plan,
                manifest_path=manifest_path,
                payload=manifest,
            )
        except BaseException:
            if not metadata_started:
                for output in outputs:
                    output.unlink(missing_ok=True)
            raise

        removed: list[Path] = []
        retained: list[Path] = []
        removal_sizes = {
            track.source: track.source_bytes for track in plan.tracks
        }
        removal_sizes.update(
            {
                path: path.stat().st_size
                for path in plan.redundant_files
                if path.is_file()
            }
        )
        for path in removal_sizes:
            try:
                path.unlink()
            except OSError:
                retained.append(path)
            else:
                removed.append(path)
        return LibraryAudioResult(
            song_id=plan.song_id,
            output_files=tuple(outputs),
            removed_files=tuple(removed),
            retained_source_files=tuple(retained),
            source_bytes=planned_source_bytes,
            output_bytes=sum(path.stat().st_size for path in outputs),
            removed_bytes=sum(
                removal_sizes[path]
                for path in removed
            ),
        )
