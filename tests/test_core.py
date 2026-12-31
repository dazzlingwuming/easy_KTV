from __future__ import annotations

import array
import io
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ktv_lab.bilibili import (
    AudioRepresentation,
    VideoRepresentation,
    choose_audio,
    choose_video,
    download_audio,
    clean_music_title,
    extract_bvid,
)
from ktv_lab.auth import has_pending_qr_login, poll_qr_login_once, start_qr_login
from ktv_lab.audio import (
    FINAL_AUDIO_BITRATE_KBPS,
    encode_pcm_wav_to_aac_m4a,
)
from ktv_lab.android_entry import _normalize_join_host
from ktv_lab.catalog import (
    LibraryStore,
    RoomPermissionError,
    RoomRevisionConflict,
)
from ktv_lab.compaction import LibraryAudioCompactor
from ktv_lab.lyrics import (
    LyricCandidate,
    _dedupe_candidates,
    parse_lrc,
    parse_word_lrc,
    zego_word_payload_to_krc,
)
from ktv_lab.importer import ImportManager
from ktv_lab.library_portability import (
    migrate_portable_library,
    reindex_portable_library,
    write_lyrics_sidecar,
)
from ktv_lab.separation import (
    _StemWriter,
    _blend,
    _chunk_starts,
)
import ktv_lab.webapp as webapp_module
from ktv_lab.webapp import (
    DemoState,
    KtvRequestHandler,
    _collect_storage_summary,
    _detect_lan_ipv4,
)


class BilibiliTests(unittest.TestCase):
    def test_extract_bvid_from_url(self) -> None:
        self.assertEqual(
            extract_bvid("https://www.bilibili.com/video/BV1RH4y1h7An?p=1"),
            "BV1RH4y1h7An",
        )

    def test_choose_audio_prefers_flac_then_bandwidth(self) -> None:
        regular = AudioRepresentation(
            id=30280,
            bandwidth=320_000,
            mime_type="audio/mp4",
            codecs="mp4a.40.2",
            kind="regular",
            base_url="https://example.invalid/regular",
            backup_urls=(),
        )
        flac = AudioRepresentation(
            id=30251,
            bandwidth=900_000,
            mime_type="audio/flac",
            codecs="fLaC",
            kind="flac",
            base_url="https://example.invalid/flac",
            backup_urls=(),
        )
        self.assertIs(choose_audio([regular, flac]), flac)
        self.assertIs(choose_audio([regular, flac], audio_id=30280), regular)

    def test_choose_video_respects_height_and_prefers_h264(self) -> None:
        av1_1080 = VideoRepresentation(
            id=80,
            bandwidth=2_000_000,
            mime_type="video/mp4",
            codecs="av01.0.08M.08",
            width=1920,
            height=1080,
            frame_rate="30",
            base_url="https://example.invalid/av1",
            backup_urls=(),
        )
        h264_1080 = VideoRepresentation(
            id=80,
            bandwidth=1_800_000,
            mime_type="video/mp4",
            codecs="avc1.640028",
            width=1920,
            height=1080,
            frame_rate="30",
            base_url="https://example.invalid/h264",
            backup_urls=(),
        )
        h264_720 = VideoRepresentation(
            id=64,
            bandwidth=900_000,
            mime_type="video/mp4",
            codecs="avc1.64001F",
            width=1280,
            height=720,
            frame_rate="30",
            base_url="https://example.invalid/720",
            backup_urls=(),
        )
        self.assertIs(
            choose_video([av1_1080, h264_1080, h264_720]),
            h264_1080,
        )
        self.assertIs(
            choose_video(
                [av1_1080, h264_1080, h264_720],
                max_height=720,
            ),
            h264_720,
        )

    def test_music_title_cleanup_removes_video_noise(self) -> None:
        cleaned = clean_music_title(
            "【4K修复】周杰伦《青花瓷》官方 MV｜无损音质"
        )
        self.assertNotIn("4K", cleaned)
        self.assertNotIn("无损音质", cleaned)
        self.assertIn("青花瓷", cleaned)
        self.assertNotIn("MV", clean_music_title("青花瓷MV 2160P修复版"))
        self.assertNotIn("2160P", clean_music_title("青花瓷MV 2160P修复版"))

    def test_audio_download_resumes_a_retained_partial_file(self) -> None:
        class FakeResponse:
            def __init__(self) -> None:
                self._body = io.BytesIO(b"efgh")
                self.status = 206
                self.headers = {
                    "Content-Range": "bytes 4-7/8",
                    "Content-Length": "4",
                }

            def read(self, size: int = -1) -> bytes:
                return self._body.read(size)

            def __enter__(self) -> "FakeResponse":
                return self

            def __exit__(self, *args: object) -> None:
                return None

        class FakeOpener:
            def __init__(self) -> None:
                self.range_header = ""

            def open(self, request: object, *, timeout: float) -> FakeResponse:
                self.range_header = request.get_header("Range")
                return FakeResponse()

        stream = AudioRepresentation(
            id=30280,
            bandwidth=320_000,
            mime_type="audio/mp4",
            codecs="mp4a.40.2",
            kind="regular",
            base_url="https://example.invalid/audio",
            backup_urls=(),
        )
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "audio.m4a"
            partial = destination.with_suffix(".m4a.part")
            partial.write_bytes(b"abcd")
            opener = FakeOpener()
            with patch(
                "ktv_lab.bilibili.build_url_opener",
                return_value=(opener, None),
            ):
                downloaded = download_audio(stream, destination)
            self.assertEqual(opener.range_header, "bytes=4-")
            self.assertEqual(downloaded.read_bytes(), b"abcdefgh")
            self.assertFalse(partial.exists())

    def test_qr_login_poll_reports_only_safe_waiting_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending.json"
            pending_cookie = root / "pending.cookies.txt"
            qr_file = root / "login.svg"
            pending.write_text('{"qrcode_key":"private-key"}', encoding="utf-8")
            pending_cookie.write_text("temporary", encoding="utf-8")
            qr_file.write_bytes(b"qr")
            with patch(
                "ktv_lab.auth.build_url_opener",
                return_value=(object(), object()),
            ), patch(
                "ktv_lab.auth._read_json",
                return_value={"data": {"code": 86101}},
            ):
                result = poll_qr_login_once(
                    pending_file=pending,
                    pending_cookie_file=pending_cookie,
                    cookie_file=root / "account.cookies.txt",
                    qr_file=qr_file,
                )
            self.assertEqual(result["state"], "waiting_scan")
            self.assertNotIn("private-key", str(result))
            self.assertTrue(has_pending_qr_login(pending))
            self.assertTrue(qr_file.is_file())

    def test_starting_a_new_qr_revokes_the_previous_short_lived_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending.json"
            pending_cookie = root / "pending.cookies.txt"
            qr_file = root / "login.svg"
            pending.write_text('{"qrcode_key":"old-private-key"}', encoding="utf-8")
            pending_cookie.write_text("old temporary cookie", encoding="utf-8")
            qr_file.write_bytes(b"old qr")
            with patch(
                "ktv_lab.auth._read_json",
                return_value={
                    "data": {
                        "url": "https://passport.bilibili.com/h5-app/passport/login/scan",
                        "qrcode_key": "new-private-key",
                    }
                },
            ):
                generated = start_qr_login(
                    pending_file=pending,
                    pending_cookie_file=pending_cookie,
                    qr_file=qr_file,
                )
            self.assertEqual(generated, qr_file)
            self.assertTrue(has_pending_qr_login(pending))
            self.assertNotIn("old-private-key", pending.read_text(encoding="utf-8"))
            self.assertTrue(qr_file.is_file())
            self.assertIn(b"<svg", qr_file.read_bytes())

    def test_qr_login_expiry_discards_every_transient_credential(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending.json"
            pending_cookie = root / "pending.cookies.txt"
            qr_file = root / "login.png"
            pending.write_text('{"qrcode_key":"private-key"}', encoding="utf-8")
            pending_cookie.write_text("temporary", encoding="utf-8")
            qr_file.write_bytes(b"qr")
            with patch(
                "ktv_lab.auth.build_url_opener",
                return_value=(object(), object()),
            ), patch(
                "ktv_lab.auth._read_json",
                return_value={"data": {"code": 86038}},
            ):
                result = poll_qr_login_once(
                    pending_file=pending,
                    pending_cookie_file=pending_cookie,
                    cookie_file=root / "account.cookies.txt",
                    qr_file=qr_file,
                )
            self.assertEqual(result["state"], "expired")
            self.assertFalse(pending.exists())
            self.assertFalse(pending_cookie.exists())
            self.assertFalse(qr_file.exists())

    def test_qr_login_success_publishes_only_verified_account_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending.json"
            pending_cookie = root / "pending.cookies.txt"
            qr_file = root / "login.png"
            pending.write_text('{"qrcode_key":"private-key"}', encoding="utf-8")
            pending_cookie.write_text("temporary", encoding="utf-8")
            qr_file.write_bytes(b"qr")
            expected_login = {
                "logged_in": True,
                "username": "本机测试账号",
                "mid": 42,
                "vip_status": 1,
                "vip_type": 2,
            }
            with patch(
                "ktv_lab.auth.build_url_opener",
                return_value=(object(), object()),
            ), patch(
                "ktv_lab.auth._read_json",
                return_value={"data": {"code": 0, "url": ""}},
            ), patch(
                "ktv_lab.auth._verify_and_publish_cookie_jar",
                return_value=expected_login,
            ):
                result = poll_qr_login_once(
                    pending_file=pending,
                    pending_cookie_file=pending_cookie,
                    cookie_file=root / "account.cookies.txt",
                    qr_file=qr_file,
                )
            self.assertEqual(result["state"], "success")
            self.assertEqual(result["login"], expected_login)
            self.assertNotIn("private-key", str(result))
            self.assertFalse(pending.exists())
            self.assertFalse(pending_cookie.exists())
            self.assertFalse(qr_file.exists())


class AudioCompressionTests(unittest.TestCase):
    @staticmethod
    def _write_pcm_wav(path: Path, *, seconds: float = 0.5) -> None:
        frames = round(44_100 * seconds)
        samples = array.array("h", [0, 1_200, -1_200, 0] * (frames // 2))
        with wave.open(str(path), "wb") as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(44_100)
            output.writeframes(samples.tobytes())

    def test_pcm_wav_is_encoded_to_smaller_playable_m4a(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "stem.wav"
            destination = root / "stem.m4a"
            progress: list[int] = []
            self._write_pcm_wav(source)

            info = encode_pcm_wav_to_aac_m4a(
                source,
                destination,
                progress_callback=progress.append,
            )

            self.assertTrue(source.is_file())
            self.assertTrue(destination.is_file())
            self.assertGreater(destination.stat().st_size, 0)
            self.assertLess(destination.stat().st_size, source.stat().st_size)
            self.assertAlmostEqual(info.duration_seconds, 0.5, places=3)
            self.assertEqual(progress, [0, 100])

    def test_library_migration_updates_manifest_and_player_media(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            library = Path(temporary) / "library"
            song_id = "bili-space-saving-p1"
            song_directory = library / song_id
            song_directory.mkdir(parents=True)
            source_names = {
                "original": "00_original.wav",
                "accompaniment": "01_accompaniment.wav",
                "vocals": "02_vocals.wav",
            }
            for filename in source_names.values():
                self._write_pcm_wav(song_directory / filename)
            (song_directory / "manifest.json").write_text(
                json.dumps(
                    {
                        "format_version": 1,
                        "tracks": dict(source_names),
                        "playback": {
                            "original_mode": source_names["original"],
                            "accompaniment_mode": source_names["accompaniment"],
                        },
                        "notes": ["三条 WAV 的采样率完全一致。"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            store = LibraryStore(library / "ktv.sqlite3")
            store.upsert_song(
                {
                    "id": song_id,
                    "bvid": "BV1space",
                    "cid": 1,
                    "title": "空间测试",
                    "status": "ready",
                    "durationSeconds": 0.5,
                    "media": {
                        kind: f"/media/{song_id}/{filename}"
                        for kind, filename in source_names.items()
                    },
                }
            )
            compactor = LibraryAudioCompactor(
                store=store,
                media_root=library,
            )

            plans = compactor.plan()
            self.assertEqual(len(plans), 1)
            self.assertTrue(plans[0].can_apply)
            self.assertEqual(len(plans[0].tracks), 2)
            self.assertEqual(
                {path.name for path in plans[0].redundant_files},
                {"02_vocals.wav"},
            )
            result = compactor.apply(plans[0])

            self.assertEqual(
                result.reclaimed_bytes,
                result.removed_bytes - result.output_bytes,
            )
            self.assertLess(result.output_bytes, result.source_bytes)
            for kind, filename in source_names.items():
                self.assertFalse((song_directory / filename).exists())
                compacted = song_directory / Path(filename).with_suffix(".m4a").name
                self.assertEqual(compacted.is_file(), kind != "vocals")
            stored = store.get_song(song_id)
            assert stored is not None
            self.assertTrue(stored["media"]["original"].endswith("00_original.m4a"))
            self.assertTrue(
                stored["media"]["accompaniment"].endswith("01_accompaniment.m4a")
            )
            manifest = json.loads(
                (song_directory / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["tracks"]["original"], "00_original.m4a")
            self.assertEqual(
                manifest["playback"]["accompaniment_mode"],
                "01_accompaniment.m4a",
            )
            self.assertNotIn("vocals", manifest["tracks"])
            self.assertEqual(
                manifest["storage"]["bitrate_kbps"],
                FINAL_AUDIO_BITRATE_KBPS,
            )

    def test_new_import_manifest_points_to_final_m4a_stems(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = LibraryStore(root / "library" / "ktv.sqlite3")
            manager = ImportManager(
                store=store,
                media_root=root / "library",
                resume_pending=False,
            )
            try:
                staging = root / "library" / ".staging" / "job-aac"
                staging.mkdir(parents=True)
                (staging / "manifest.json").write_text(
                    json.dumps(
                        {
                            "tracks": {
                                "original": "00_original.wav",
                                "accompaniment": "01_accompaniment.wav",
                                "vocals": "02_vocals.wav",
                            },
                            "playback": {
                                "original_mode": "00_original.wav",
                                "accompaniment_mode": "01_accompaniment.wav",
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                media_files = {
                    kind: staging / filename
                    for kind, filename in {
                        "original": "00_original.m4a",
                        "accompaniment": "01_accompaniment.m4a",
                    }.items()
                }
                for path in media_files.values():
                    path.write_bytes(b"m4a")
                cover = staging / "cover.jpg"
                cover.write_bytes(b"cover")

                manifest_path = manager._write_build_manifest(
                    staging_dir=staging,
                    build_id="build-aac",
                    source_version_id="source-aac",
                    assets=[],
                    media_files=media_files,
                    song={
                        "id": "bili-aac-p1",
                        "bvid": "BV1aac",
                        "title": "便携歌曲",
                        "artist": "测试歌手",
                        "status": "ready",
                    },
                    cover_path=cover,
                )

                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    manifest["tracks"]["original"],
                    "00_original.m4a",
                )
                self.assertEqual(
                    manifest["playback"]["accompaniment_mode"],
                    "01_accompaniment.m4a",
                )
                self.assertFalse(manifest["storage"]["wav_retained"])
                self.assertFalse(manifest["storage"]["vocals_retained"])
                self.assertNotIn("vocals", manifest["tracks"])
                self.assertEqual(manifest["song"]["title"], "便携歌曲")
                self.assertEqual(manifest["sidecars"]["cover"], "cover.jpg")
            finally:
                manager.shutdown()


class PortableLibraryTests(unittest.TestCase):
    @staticmethod
    def _create_song_package(root: Path, song_id: str = "bili-portable-p1") -> Path:
        directory = root / song_id
        directory.mkdir(parents=True)
        files = {
            "video": "source_video_80_avc.m4s",
            "original": "00_original.m4a",
            "accompaniment": "01_accompaniment.m4a",
            "cover": "cover.jpg",
        }
        for kind, filename in files.items():
            (directory / filename).write_bytes((kind * 7).encode("utf-8"))
        (directory / "manifest.json").write_text(
            json.dumps(
                {
                    "format_version": 4,
                    "song": {
                        "id": song_id,
                        "bvid": "BV1portable",
                        "cid": 42,
                        "page": 1,
                        "title": "硬盘里的歌",
                        "artist": "测试歌手",
                        "sourceOwner": "测试来源",
                        "durationSeconds": 123.0,
                        "quality": "1080P · AAC",
                        "status": "ready",
                        "coverFile": files["cover"],
                    },
                    "tracks": {
                        key: value
                        for key, value in files.items()
                        if key in {"video", "original", "accompaniment"}
                    },
                    "playback": {
                        "video": files["video"],
                        "original_mode": files["original"],
                        "accompaniment_mode": files["accompaniment"],
                    },
                    "sidecars": {
                        "cover": files["cover"],
                        "lyrics": "lyrics.json",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return directory

    def test_manifest_and_lyrics_rebuild_a_missing_internal_index(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / "ssd-library"
            song_id = "bili-portable-p1"
            self._create_song_package(library, song_id)
            selected = {
                "candidateId": "manual:portable",
                "provider": "手动",
                "title": "硬盘里的歌",
                "artist": "测试歌手",
                "album": "",
                "duration": 123.0,
                "syncType": "line",
                "lyric": "[00:00.00]第一句\n[00:02.00]第二句",
                "translatedLyric": "",
                "selectedAt": 100.0,
            }
            self.assertTrue(write_lyrics_sidecar(library, song_id, selected))
            manifest = json.loads(
                (library / song_id / "manifest.json").read_text(encoding="utf-8")
            )
            lyric_asset = next(
                asset for asset in manifest["assets"] if asset["kind"] == "lyrics"
            )
            self.assertGreater(lyric_asset["bytes"], 0)
            self.assertEqual(len(lyric_asset["sha256"]), 64)

            rebuilt = LibraryStore(root / "internal" / "rebuilt.sqlite3")
            result = reindex_portable_library(rebuilt, library)

            self.assertEqual(result["songs"], 1)
            self.assertEqual(result["lyrics"], 1)
            song = rebuilt.get_song(song_id)
            assert song is not None
            self.assertTrue(song["ready"])
            self.assertTrue(song["media"]["original"].endswith("00_original.m4a"))
            self.assertTrue(song["coverUrl"].endswith("cover.jpg"))
            lyrics = rebuilt.get_lyrics(song_id)
            assert lyrics is not None
            self.assertEqual(lyrics["candidateId"], "manual:portable")

    def test_migration_copies_only_playback_package_and_preserves_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source-library"
            target = root / "target-library"
            song_id = "bili-portable-p1"
            source_song = self._create_song_package(source, song_id)
            (source_song / "02_vocals.m4a").write_bytes(b"not needed")
            (source_song / "source_audio_30280.m4a").write_bytes(b"not needed")
            (source_song / "temporary.wav").write_bytes(b"not needed")
            store = LibraryStore(root / "catalog.sqlite3")
            store.upsert_song(
                {
                    "id": song_id,
                    "bvid": "BV1portable",
                    "cid": 42,
                    "title": "硬盘里的歌",
                    "artist": "测试歌手",
                    "durationSeconds": 123,
                    "status": "ready",
                }
            )

            result = migrate_portable_library(
                store=store,
                source_root=source,
                target_root=target,
            )

            self.assertEqual(result["songsCopied"], 1)
            self.assertTrue(result["sourcePreserved"])
            self.assertTrue((source_song / "02_vocals.m4a").is_file())
            target_names = {path.name for path in (target / song_id).iterdir()}
            self.assertEqual(
                target_names,
                {
                    "source_video_80_avc.m4s",
                    "00_original.m4a",
                    "01_accompaniment.m4a",
                    "cover.jpg",
                    "manifest.json",
                },
            )
            manifest = json.loads(
                (target / song_id / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertNotIn("vocals", manifest["tracks"])
            self.assertEqual(
                {asset["kind"] for asset in manifest["assets"]},
                {"video", "original", "accompaniment", "cover"},
            )

    def test_missing_selected_drive_never_creates_an_internal_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing_library = root / "unplugged-volume" / "library"
            state_file = root / "storage-state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "volumeId": "USB-UUID",
                        "mode": "offline",
                        "mounted": False,
                        "writable": False,
                    }
                ),
                encoding="utf-8",
            )
            store = LibraryStore(root / "internal" / "catalog.sqlite3")
            with patch.dict(
                os.environ,
                {"KTV_STORAGE_STATE_FILE": str(state_file)},
            ):
                manager = ImportManager(
                    store=store,
                    media_root=missing_library,
                    resume_pending=False,
                    allow_unavailable=True,
                )
                try:
                    with self.assertRaisesRegex(RuntimeError, "不会自动改用内置存储"):
                        manager._ensure_media_root()
                finally:
                    manager.shutdown()
            self.assertFalse(missing_library.exists())

    def test_migration_compacts_legacy_playback_wavs_on_the_target_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "legacy-library"
            target = root / "ssd-library"
            song_id = "bili-legacy-p1"
            directory = source / song_id
            directory.mkdir(parents=True)
            AudioCompressionTests._write_pcm_wav(directory / "00_original.wav")
            AudioCompressionTests._write_pcm_wav(directory / "01_accompaniment.wav")
            (directory / "cover.jpg").write_bytes(b"cover")
            (directory / "manifest.json").write_text(
                json.dumps(
                    {
                        "song": {
                            "id": song_id,
                            "bvid": "BV1legacy",
                            "title": "旧 WAV 歌曲",
                            "status": "ready",
                        },
                        "tracks": {
                            "original": "00_original.wav",
                            "accompaniment": "01_accompaniment.wav",
                        },
                        "sidecars": {"cover": "cover.jpg"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            store = LibraryStore(root / "catalog.sqlite3")

            migrate_portable_library(
                store=store,
                source_root=source,
                target_root=target,
            )

            self.assertTrue((directory / "00_original.wav").is_file())
            migrated = target / song_id
            self.assertTrue((migrated / "00_original.m4a").is_file())
            self.assertTrue((migrated / "01_accompaniment.m4a").is_file())
            self.assertFalse(any(migrated.glob("*.wav")))


class ChunkingTests(unittest.TestCase):
    def test_sixty_seconds_uses_expected_grid(self) -> None:
        rate = 44_100
        starts = _chunk_starts(60 * rate, 11 * rate, 2 * rate)
        self.assertEqual(
            [start // rate for start in starts],
            [0, 9, 18, 27, 36, 45, 54],
        )

    def test_overlap_only_tail_is_not_reprocessed(self) -> None:
        rate = 44_100
        starts = _chunk_starts(56 * rate, 11 * rate, 2 * rate)
        self.assertEqual(starts[-1], 45 * rate)

    def test_crossfade_keeps_correlated_level(self) -> None:
        earlier = array.array("h", [1000, 1000, 1000, 1000])
        later = array.array("h", [1000, 1000, 1000, 1000])
        blended = _blend(earlier, later, overlap_frames=2)
        self.assertEqual(blended.tolist(), earlier.tolist())

    def test_streaming_writer_preserves_timeline_length(self) -> None:
        first = array.array("h", [1000, 1000] * 4)
        second = array.array("h", [2000, 2000] * 4)
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "merged.wav"
            writer = _StemWriter(destination)
            writer.add(0, first)
            writer.add(2, second)
            writer.close(6)
            with wave.open(str(destination), "rb") as merged:
                self.assertEqual(merged.getnframes(), 6)
                self.assertEqual(merged.getnchannels(), 2)
                samples = array.array("h")
                samples.frombytes(merged.readframes(6))
            self.assertEqual(
                samples.tolist(),
                [1000, 1000, 1000, 1000, 1000, 1000,
                 2000, 2000, 2000, 2000, 2000, 2000],
            )


class WebPrototypeStateTests(unittest.TestCase):
    def sample_state(self) -> DemoState:
        return DemoState(songs=[{"id": "song-qhc"}, {"id": "song-hl"}])

    def test_empty_catalog_has_no_samples(self) -> None:
        self.assertEqual(DemoState().snapshot()["songs"], [])

    def test_bootstrap_serves_singing_history_from_one_room_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "library.sqlite3"
            store = LibraryStore(database)
            actor = store.create_session("03", role="host")["id"]
            store.control_room_player(
                "03", action="play", payload={"songId": "a", "singer": "甲"},
                actor_session_id=actor, expected_revision=0, command_id="start-001",
            )
            store.enqueue_room_song(
                "03", song_id="b", singer="乙", requested_by_session_id=actor,
                expected_revision=1, command_id="enqueue-001",
            )
            handler = object.__new__(KtvRequestHandler)
            handler.state = DemoState()
            handler.store = LibraryStore(database)
            session = {"id": actor, "role": "host"}
            with patch.object(handler, "_storage_summary", return_value={}), patch.object(
                handler.store, "room_snapshot", wraps=handler.store.room_snapshot
            ) as snapshot:
                payload = handler._bootstrap_payload(session)
                snapshot.assert_called_once_with("03", viewer_session_id=actor)
            self.assertEqual(payload["ranking"], [{"songId": "a", "count": 1}])
            self.assertEqual(payload["history"][0]["singer"], "甲")
            self.assertTrue(payload["queue"][0]["isOwn"])
            self.assertFalse(handler.state.queue[0]["isOwn"])

    def test_storage_summary_uses_actual_library_files_and_disk_usage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            library = Path(temporary) / "library"
            song_directory = library / "bili-test-p1"
            song_directory.mkdir(parents=True)
            (song_directory / "source_video_80_avc.m4s").write_bytes(b"v" * 13)
            (song_directory / "source_audio_30280.m4s").write_bytes(b"a" * 7)
            (song_directory / "manifest.json").write_bytes(b"{}")
            with patch(
                "ktv_lab.webapp.shutil.disk_usage",
                return_value=SimpleNamespace(total=1_000, used=400, free=600),
            ):
                summary = _collect_storage_summary(library)

        self.assertEqual(summary["totalBytes"], 1_000)
        self.assertEqual(summary["freeBytes"], 600)
        self.assertEqual(summary["usedBytes"], 400)
        self.assertEqual(summary["videoBytes"], 13)
        self.assertEqual(summary["audioBytes"], 7)
        self.assertEqual(summary["libraryOtherBytes"], 2)
        self.assertEqual(summary["libraryBytes"], 22)
        self.assertEqual(summary["cachedSongCount"], 1)

    def test_qr_address_prefers_the_adapter_with_a_router(self) -> None:
        routes = webapp_module._parse_default_routes(
            "  0.0.0.0  0.0.0.0  198.18.0.2  198.18.0.1  0\n"
            "  0.0.0.0  0.0.0.0  192.168.2.1  192.168.2.237  35\n"
        )
        self.assertEqual(routes, ("198.18.0.1", "192.168.2.237"))
        addresses = frozenset(
            {"127.0.0.1", "192.168.126.1", "192.168.2.237", "192.168.70.1", "198.18.0.1"}
        )
        with (
            patch.object(webapp_module, "_local_ipv4_addresses", return_value=addresses),
            patch.object(webapp_module, "_default_route_ipv4", return_value=routes),
        ):
            self.assertEqual(_detect_lan_ipv4(), "192.168.2.237")

    def test_lan_address_detection_ignores_loopback_and_link_local(self) -> None:
        with patch(
            "ktv_lab.webapp.socket.gethostbyname_ex",
            return_value=(
                "ktv-host",
                [],
                ["127.0.0.1", "169.254.30.4", "192.168.18.95"],
            ),
        ), patch(
            "ktv_lab.webapp.socket.getaddrinfo",
            return_value=[],
        ):
            self.assertEqual(_detect_lan_ipv4(), "192.168.18.95")

    def test_android_join_host_accepts_only_reachable_ipv4(self) -> None:
        self.assertEqual(_normalize_join_host("192.168.18.95"), "192.168.18.95")
        self.assertEqual(_normalize_join_host("127.0.0.1"), "")
        self.assertEqual(_normalize_join_host("169.254.30.4"), "")
        self.assertEqual(_normalize_join_host("not-an-address"), "")

    def test_join_url_uses_dynamic_android_lan_address(self) -> None:
        handler = SimpleNamespace(
            headers={"Host": "127.0.0.1:8765"},
            server=SimpleNamespace(
                server_port=8765,
                join_host="",
                join_host_provider=lambda: "192.168.18.95",
            ),
            _get_join_token=lambda room_id: ("short-lived-token", 0),
        )
        url = KtvRequestHandler._join_url(handler)
        self.assertEqual(
            url,
            "http://192.168.18.95:8765/room/03?join=short-lived-token",
        )

    def test_android_join_url_is_unavailable_without_lan_address(self) -> None:
        handler = SimpleNamespace(
            headers={"Host": "127.0.0.1:8765"},
            server=SimpleNamespace(
                server_port=8765,
                join_host="192.168.18.44",
                join_host_provider=lambda: "",
            ),
            _get_join_token=lambda room_id: ("must-not-be-used", 0),
        )
        with patch.dict(os.environ, {"KTV_ANDROID_RUNTIME": "1"}):
            self.assertEqual(KtvRequestHandler._join_url(handler), "")

    def test_local_lan_address_is_allowed_only_for_the_controller_host(self) -> None:
        local = SimpleNamespace(
            client_address=("192.168.18.95", 43210),
            server=SimpleNamespace(local_ipv4_addresses={"192.168.18.95"}),
        )
        remote = SimpleNamespace(
            client_address=("192.168.18.96", 43210),
            server=SimpleNamespace(local_ipv4_addresses={"192.168.18.95"}),
        )
        self.assertTrue(KtvRequestHandler._is_local_host_client(local))
        self.assertFalse(KtvRequestHandler._is_local_host_client(remote))

    def test_personal_web_scope_rejects_non_default_room_before_session_lookup(self) -> None:
        with self.assertRaises(RoomPermissionError):
            KtvRequestHandler._require_room_session(object(), "another-room")

    def test_queue_add_prioritize_and_remove(self) -> None:
        state = self.sample_state()
        first = state.add_to_queue("song-qhc", "林一")
        second = state.add_to_queue("song-hl", "周周")
        self.assertEqual(
            [item["songId"] for item in state.snapshot()["queue"]],
            ["song-qhc", "song-hl"],
        )

        state.prioritize(second["id"])
        self.assertEqual(
            [item["songId"] for item in state.snapshot()["queue"]],
            ["song-hl", "song-qhc"],
        )

        removed = state.remove_from_queue(first["id"])
        self.assertEqual(removed["songId"], "song-qhc")
        self.assertEqual(len(state.snapshot()["queue"]), 1)

    def test_player_mode_is_validated(self) -> None:
        state = self.sample_state()
        self.assertEqual(
            state.control_player("play", {})["status"],
            "playing",
        )
        self.assertEqual(
            state.control_player("pause", {})["status"],
            "paused",
        )
        player = state.control_player(
            "mode",
            {"mode": "original"},
        )
        self.assertEqual(player["mode"], "original")
        player = state.control_player("next", {"songId": "song-hl"})
        self.assertEqual(player["songId"], "song-hl")
        self.assertEqual(player["status"], "playing")
        self.assertEqual(player["positionSeconds"], 0)
        with self.assertRaises(ValueError):
            state.control_player("next", {})
        with self.assertRaises(ValueError):
            state.control_player("mode", {"mode": "unexpected"})

    def test_switching_to_a_queued_song_consumes_only_that_entry(self) -> None:
        state = self.sample_state()
        first = state.add_to_queue("song-qhc", "林一")
        second = state.add_to_queue("song-hl", "周周")

        player = state.control_player(
            "next",
            {
                "songId": first["songId"],
                "queueItemId": first["id"],
            },
        )
        self.assertEqual(player["songId"], "song-qhc")
        self.assertEqual(player["queueItemId"], first["id"])
        self.assertEqual(player["singer"], "林一")
        self.assertEqual(
            [item["id"] for item in state.snapshot()["queue"]],
            [second["id"]],
        )

        # Reopening or resuming the MV must not try to consume it twice.
        resumed = state.control_player(
            "play",
            {
                "songId": first["songId"],
                "queueItemId": first["id"],
            },
        )
        self.assertEqual(resumed["queueItemId"], first["id"])
        self.assertEqual(
            [item["id"] for item in state.snapshot()["queue"]],
            [second["id"]],
        )

        player = state.control_player(
            "next",
            {
                "songId": second["songId"],
                "queueItemId": second["id"],
            },
        )
        self.assertEqual(player["songId"], "song-hl")
        self.assertEqual(player["singer"], "周周")
        self.assertEqual(state.snapshot()["queue"], [])

    def test_deleting_song_removes_pending_orders_but_protects_current(self) -> None:
        state = self.sample_state()
        removed_queue_item = state.add_to_queue("song-qhc", "林一")
        kept_queue_item = state.add_to_queue("song-hl", "周周")

        removal = state.delete_song("song-qhc")
        self.assertEqual(removal["song"]["id"], "song-qhc")
        self.assertEqual(removal["removedQueue"], 1)
        self.assertEqual(
            [item["id"] for item in state.snapshot()["queue"]],
            [kept_queue_item["id"]],
        )
        self.assertNotEqual(removed_queue_item["id"], kept_queue_item["id"])

        state.control_player("next", {"songId": "song-hl"})
        with self.assertRaises(ValueError):
            state.delete_song("song-hl")

    def test_persistent_items_merge_into_preview_state(self) -> None:
        state = DemoState(tasks=[])
        state.merge_songs(
            [{"id": "local-song", "title": "本地歌", "ready": True}]
        )
        state.merge_tasks(
            [{
                "id": "job-one",
                "songId": "local-song",
                "status": "running",
                "stage": "下载音频",
                "progress": 20,
            }]
        )
        snapshot = state.snapshot()
        self.assertTrue(
            any(song["id"] == "local-song" for song in snapshot["songs"])
        )
        self.assertEqual(snapshot["tasks"][0]["id"], "job-one")


class PersistedRoomStateTests(unittest.TestCase):
    def test_queue_is_durable_revisioned_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "library.sqlite3"
            store = LibraryStore(database)
            host = store.create_session("03", role="host")
            initial = store.room_snapshot("03", viewer_session_id=host["id"])
            created = store.enqueue_room_song(
                "03",
                song_id="song-qhc",
                singer="林一",
                requested_by_session_id=host["id"],
                expected_revision=initial["revision"],
                command_id="room-command-0001",
            )
            self.assertEqual(created["revision"], 1)
            self.assertEqual(created["item"]["songId"], "song-qhc")
            self.assertTrue(created["item"]["isOwn"])

            replayed = store.enqueue_room_song(
                "03",
                song_id="song-qhc",
                singer="林一",
                requested_by_session_id=host["id"],
                # A retried HTTP request can carry the revision it observed
                # before the first attempt.  command_id wins before conflict.
                expected_revision=initial["revision"],
                command_id="room-command-0001",
            )
            self.assertTrue(replayed["replayed"])
            self.assertEqual(replayed["revision"], 1)

            with self.assertRaises(RoomRevisionConflict) as conflict:
                store.enqueue_room_song(
                    "03",
                    song_id="song-hl",
                    singer="周周",
                    requested_by_session_id=host["id"],
                    expected_revision=0,
                    command_id="room-command-0002",
                )
            self.assertEqual(conflict.exception.actual_revision, 1)
            self.assertEqual(conflict.exception.snapshot["queue"][0]["songId"], "song-qhc")

            # A new process/store instance reads exactly the same room state.
            restarted = LibraryStore(database)
            restored = restarted.room_snapshot("03", viewer_session_id=host["id"])
            self.assertEqual(restored["revision"], 1)
            self.assertEqual([item["songId"] for item in restored["queue"]], ["song-qhc"])

    def test_guest_can_withdraw_only_own_pending_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            host = store.create_session("03", role="host")
            guest = store.create_session("03", role="guest")
            snapshot = store.room_snapshot("03", viewer_session_id=host["id"])
            guest_entry = store.enqueue_room_song(
                "03",
                song_id="song-qhc",
                singer="客人",
                requested_by_session_id=guest["id"],
                expected_revision=snapshot["revision"],
                command_id="room-command-0010",
            )
            host_entry = store.enqueue_room_song(
                "03",
                song_id="song-hl",
                singer="主控",
                requested_by_session_id=host["id"],
                expected_revision=guest_entry["revision"],
                command_id="room-command-0011",
            )
            with self.assertRaises(RoomPermissionError):
                store.remove_room_queue_entry(
                    "03",
                    host_entry["item"]["id"],
                    actor_session_id=guest["id"],
                    can_manage=False,
                    expected_revision=host_entry["revision"],
                    command_id="room-command-0012",
                )

            removed = store.remove_room_queue_entry(
                "03",
                guest_entry["item"]["id"],
                actor_session_id=guest["id"],
                can_manage=False,
                expected_revision=host_entry["revision"],
                command_id="room-command-0013",
            )
            self.assertEqual(removed["item"]["status"], "cancelled")
            self.assertEqual([item["songId"] for item in removed["queue"]], ["song-hl"])

    def test_player_consumes_one_entry_and_history_survives(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            host = store.create_session("03", role="host")
            snapshot = store.room_snapshot("03", viewer_session_id=host["id"])
            first = store.enqueue_room_song(
                "03",
                song_id="song-qhc",
                singer="林一",
                requested_by_session_id=host["id"],
                expected_revision=snapshot["revision"],
                command_id="room-command-0020",
            )
            second = store.enqueue_room_song(
                "03",
                song_id="song-hl",
                singer="周周",
                requested_by_session_id=host["id"],
                expected_revision=first["revision"],
                command_id="room-command-0021",
            )
            player = store.control_room_player(
                "03",
                action="next",
                payload={
                    "songId": "song-qhc",
                    "queueItemId": first["item"]["id"],
                },
                actor_session_id=host["id"],
                expected_revision=second["revision"],
                command_id="room-command-0022",
            )
            self.assertEqual(player["player"]["queueItemId"], first["item"]["id"])
            self.assertEqual([item["songId"] for item in player["queue"]], ["song-hl"])
            self.assertTrue(
                any(item["status"] == "singing" for item in player["snapshot"]["history"])
            )

    def test_sung_history_counts_starts_not_commands_or_cancellations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "library.sqlite3"
            store = LibraryStore(database)
            actor = store.create_session("03", role="host")["id"]
            entry = store.enqueue_room_song(
                "03", song_id="ignored", singer="客人", requested_by_session_id=actor,
                expected_revision=0, command_id="history-add-0001",
            )
            store.remove_room_queue_entry(
                "03", entry["item"]["id"], actor_session_id=actor, can_manage=True,
                expected_revision=entry["revision"], command_id="history-remove-0001",
            )

            def command(action, **fields):
                revision = store.room_snapshot("03")["revision"]
                params = dict(
                    action=action, payload=fields, actor_session_id=actor,
                    expected_revision=revision, command_id=f"history-command-{revision}",
                )
                result = store.control_room_player("03", **params)
                self.assertEqual(store.control_room_player("03", **params),
                                 {**result, "replayed": True})
                return result

            command("play", songId="a", singer="甲")
            command("pause")
            command("play", songId="a")
            command("replay")
            command("next", songId="b", ended=True)
            command("next", songId="a", singer="乙")
            command("finish", songId="a")
            restored = LibraryStore(database).room_snapshot("03")
            self.assertEqual(restored["ranking"], [
                {"songId": "a", "count": 2}, {"songId": "b", "count": 1},
            ])
            self.assertEqual([row["status"] for row in restored["history"]],
                             ["finished", "played", "finished"])
            self.assertEqual(restored["history"][0]["singer"], "乙")
            self.assertEqual(restored["queue"], [])
            self.assertEqual(restored["player"]["status"], "paused")
            self.assertEqual(store.room_snapshot("04")["ranking"], [])
            for _ in range(31):
                command("next", songId="b")
            snapshot = store.room_snapshot("03")
            self.assertEqual(len(snapshot["history"]), 30)
            self.assertEqual(snapshot["ranking"][0], {"songId": "b", "count": 32})
            # A late end event for a different performance of the same song
            # must not finish the current one. A remote stop isn't a full play.
            with self.assertRaises(ValueError):
                command("finish", songId="b", queueItemId="previous-performance")
            with self.assertRaises(ValueError):
                command("next", songId="a", ended=True, fromQueueItemId="previous-performance")
            stopped = command("stop", songId="b", queueItemId=snapshot["player"]["queueItemId"])
            self.assertEqual(stopped["snapshot"]["history"][0]["status"], "played")
            self.assertEqual(stopped["snapshot"]["player"]["songId"], "")
            self.assertEqual(stopped["snapshot"]["ranking"], snapshot["ranking"])

    def test_join_tokens_are_hashed_rotatable_and_event_backed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            first_token = store.create_join_token("03", ttl_seconds=60)
            guest = store.join_room("03", first_token, display_name="手机")
            self.assertEqual(store.get_session(guest["token"])["role"], "guest")

            second_token = store.create_join_token("03", ttl_seconds=60)
            with self.assertRaises(RoomPermissionError):
                store.join_room("03", first_token)
            self.assertNotEqual(first_token, second_token)

            host = store.create_session("03", role="host")
            snapshot = store.room_snapshot("03", viewer_session_id=host["id"])
            store.enqueue_room_song(
                "03",
                song_id="song-qhc",
                singer="主控",
                requested_by_session_id=host["id"],
                expected_revision=snapshot["revision"],
                command_id="room-command-0030",
            )
            events = store.room_events_since("03", after_event_id=0)
            self.assertEqual(events["events"][-1]["type"], "queue.changed")
            self.assertEqual(events["events"][-1]["revision"], 1)


class PersistentImportJobTests(unittest.TestCase):
    @staticmethod
    def _seed_song(store: LibraryStore, song_id: str = "bili-job-p1") -> None:
        store.upsert_song(
            {
                "id": song_id,
                "bvid": "BV1RH4y1h7An",
                "page": 1,
                "title": "任务测试歌",
                "status": "processing",
            }
        )

    @staticmethod
    def _create_recoverable_job(
        store: LibraryStore,
        *,
        job_id: str = "job-recoverable",
        song_id: str = "bili-job-p1",
    ) -> None:
        store.create_job(
            job_id=job_id,
            song_id=song_id,
            bvid="BV1RH4y1h7An",
            source="https://www.bilibili.com/video/BV1RH4y1h7An?p=1",
            options={
                "page": 1,
                "withVideo": True,
                "prepareStems": True,
                "maxVideoHeight": 1080,
            },
        )

    def test_running_job_survives_restart_as_a_new_recovery_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "library.sqlite3"
            store = LibraryStore(database)
            self._seed_song(store)
            self._create_recoverable_job(store)
            store.update_job(
                "job-recoverable",
                status="running",
                phase="downloading",
                stage="下载音频",
                progress=37,
                checkpoint={
                    "stagingDir": ".staging/job-recoverable",
                    "buildId": "build-interrupted",
                },
            )

            restarted = LibraryStore(database)
            recovered = restarted.recoverable_jobs()
            self.assertEqual(len(recovered), 1)
            job = recovered[0]["job"]
            self.assertEqual(job["status"], "waiting")
            self.assertEqual(job["phase"], "queued")
            self.assertEqual(job["attempt"], 2)
            self.assertEqual(
                recovered[0]["spec"]["checkpoint"]["stagingDir"],
                ".staging/job-recoverable",
            )
            detail = restarted.get_job_detail("job-recoverable")
            self.assertEqual(detail["attempts"][0]["attempt"], 2)
            self.assertEqual(detail["attempts"][0]["status"], "waiting")
            self.assertEqual(detail["attempts"][1]["status"], "interrupted")

    def test_pending_cancellation_is_settled_on_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "library.sqlite3"
            store = LibraryStore(database)
            self._seed_song(store)
            self._create_recoverable_job(store, job_id="job-stop-on-restart")
            store.update_job(
                "job-stop-on-restart",
                status="running",
                phase="downloading",
                stage="下载音频",
                progress=37,
            )
            requested = store.request_job_cancel("job-stop-on-restart")
            self.assertEqual(requested["status"], "running")
            self.assertTrue(requested["cancelRequested"])

            restarted = LibraryStore(database)
            self.assertEqual(restarted.recoverable_jobs(), [])
            job = restarted.get_job("job-stop-on-restart")
            self.assertIsNotNone(job)
            assert job is not None
            self.assertEqual(job["status"], "cancelled")
            self.assertEqual(job["phase"], "cancelled")
            detail = restarted.get_job_detail("job-stop-on-restart")
            self.assertIsNotNone(detail)
            assert detail is not None
            self.assertEqual(detail["attempts"][0]["status"], "cancelled")

    def test_cancel_then_retry_tracks_a_new_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            self._seed_song(store)
            self._create_recoverable_job(store, job_id="job-cancel")
            cancelled = store.request_job_cancel("job-cancel")
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertTrue(cancelled["cancelRequested"])

            retried = store.retry_job("job-cancel")
            self.assertEqual(retried["status"], "waiting")
            self.assertEqual(retried["phase"], "queued")
            self.assertEqual(retried["attempt"], 2)
            self.assertFalse(retried["cancelRequested"])
            detail = store.get_job_detail("job-cancel")
            self.assertEqual(
                [(item["attempt"], item["status"]) for item in detail["attempts"]],
                [(2, "waiting"), (1, "cancelled")],
            )

    def test_staging_publish_replaces_only_after_directory_is_ready(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "library"
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            manager = ImportManager(
                store=store,
                media_root=root,
                resume_pending=False,
            )
            try:
                staging = root / ".staging" / "job-publish"
                staging.mkdir(parents=True)
                (staging / "manifest.json").write_text("{}", encoding="utf-8")
                (staging / "00_original.wav").write_bytes(b"new-build")
                legacy = root / "bili-job-p1"
                legacy.mkdir()
                (legacy / "partial.bin").write_bytes(b"old-partial")

                published = manager._publish_staging(staging, "bili-job-p1")
                self.assertEqual(
                    (published / "00_original.wav").read_bytes(),
                    b"new-build",
                )
                archived = list((root / ".superseded").iterdir())
                self.assertEqual(len(archived), 1)
                self.assertTrue((archived[0] / "partial.bin").is_file())
            finally:
                manager.shutdown()

    def test_import_manager_detects_cookie_created_after_server_start(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cookie_file = root / "private" / "bilibili.cookies.txt"
            manager = ImportManager(
                store=LibraryStore(root / "library.sqlite3"),
                media_root=root / "library",
                cookie_file=cookie_file,
                resume_pending=False,
            )
            try:
                self.assertIsNone(manager._cookie_file_for_job())
                cookie_file.parent.mkdir(parents=True)
                cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
                self.assertEqual(manager._cookie_file_for_job(), cookie_file.resolve())
            finally:
                manager.shutdown()


class LyricsTests(unittest.TestCase):
    def test_line_and_word_timestamps_are_parsed_without_faking(self) -> None:
        lyric = (
            "[00:01.00]<00:01.00>青<00:01.50>花<00:02.00>\n"
            "[00:03.00]天青色等烟雨"
        )
        self.assertEqual(
            [line.text for line in parse_lrc(lyric)],
            ["青花", "天青色等烟雨"],
        )
        word_lines = parse_word_lrc(lyric)
        self.assertEqual(len(word_lines), 1)
        self.assertEqual(
            [word.text for word in word_lines[0].words],
            ["青", "花"],
        )
        offset_words = parse_word_lrc(
            "[offset:200]\n[00:01.00]<00:01.00>青<00:01.50>花<00:02.00>"
        )
        self.assertEqual(offset_words[0].time, 1.2)
        self.assertEqual(offset_words[0].words[0].time, 1.2)

    def test_plaintext_word_formats_normalize_to_one_timeline(self) -> None:
        samples = {
            "yrc": "[1000,1200](1000,400,0)青(1400,300,0)花(1700,500,0)瓷",
            "krc": "[1000,1200]<0,400,0>青<400,300,0>花<700,500,0>瓷",
            "qrc": "[1000,1200]青(1000,400)花(1400,300)瓷(1700,500)",
        }
        for source, lyric in samples.items():
            with self.subTest(source=source):
                word_lines = parse_word_lrc(lyric)
                self.assertEqual(len(word_lines), 1)
                self.assertEqual(word_lines[0].text, "青花瓷")
                self.assertEqual(
                    [(word.time, word.end, word.text) for word in word_lines[0].words],
                    [(1.0, 1.4, "青"), (1.4, 1.7, "花"), (1.7, 2.2, "瓷")],
                )
                self.assertEqual(
                    [(line.time, line.text) for line in parse_lrc(lyric)],
                    [(1.0, "青花瓷")],
                )

    def test_zego_word_payload_uses_the_same_word_timeline(self) -> None:
        payload = {
            "lines": [
                {
                    "begin_time": 1000,
                    "duration": 1200,
                    "content": "\u9752\u82b1\u74f7",
                    "words": [
                        {"offset": 0, "duration": 400, "word": "\u9752"},
                        {"offset": 400, "duration": 300, "word": "\u82b1"},
                        {"offset": 700, "duration": 500, "word": "\u74f7"},
                    ],
                }
            ]
        }
        lyric = zego_word_payload_to_krc({"lyrics": payload})
        self.assertEqual(
            lyric,
            "[1000,1200]<0,400,0>\u9752<400,300,0>\u82b1<700,500,0>\u74f7",
        )
        words = parse_word_lrc(lyric)[0].words
        self.assertEqual(
            [(word.time, word.end, word.text) for word in words],
            [(1.0, 1.4, "\u9752"), (1.4, 1.7, "\u82b1"), (1.7, 2.2, "\u74f7")],
        )

    def test_high_confidence_word_timing_is_ranked_before_line_only(self) -> None:
        line_only = LyricCandidate(
            id="line",
            provider="line",
            title="same",
            artist="artist",
            album="",
            duration=240,
            lyric="[00:01.00]line only",
            translated_lyric="",
            match_score=1.0,
        )
        word_timed = LyricCandidate(
            id="word",
            provider="word",
            title="other",
            artist="artist",
            album="",
            duration=240,
            lyric="[00:01.00]<00:01.00>a<00:01.50>b<00:02.00>",
            translated_lyric="",
            match_score=0.9,
        )
        ranked = _dedupe_candidates((line_only, word_timed))
        self.assertEqual([candidate.id for candidate in ranked], ["word", "line"])

    def test_line_lyrics_do_not_receive_synthetic_word_timeline(self) -> None:
        candidate = LyricCandidate(
            id="line-only",
            provider="test",
            title="青花瓷",
            artist="周杰伦",
            album="",
            duration=5.0,
            lyric="[00:01.00]青花\n[00:03.00]瓷",
            translated_lyric="",
            match_score=1.0,
        )
        payload = candidate.public_dict()
        self.assertEqual(payload["wordTiming"], "none")
        self.assertEqual(payload["wordLines"], [])
        self.assertNotIn("estimatedWordLines", payload)

    def test_catalog_persists_selected_lyrics_and_media(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            song = store.upsert_song(
                {
                    "id": "bili-test-p1",
                    "bvid": "BV1RH4y1h7An",
                    "title": "青花瓷",
                    "artist": "周杰伦",
                    "status": "ready",
                    "durationSeconds": 244,
                    "media": {
                        "video": "/media/bili-test-p1/video.m4s",
                        "original": "/media/bili-test-p1/original.wav",
                        "accompaniment": (
                            "/media/bili-test-p1/accompaniment.wav"
                        ),
                    },
                }
            )
            self.assertTrue(song["ready"])
            self.assertIn("accompaniment", song["media"])
            selected = store.save_lyrics(
                song["id"],
                LyricCandidate(
                    id="qq:1",
                    provider="QQ音乐",
                    title="青花瓷",
                    artist="周杰伦",
                    album="我很忙",
                    duration=244,
                    lyric="[00:01.00]素胚勾勒出青花笔锋浓转淡",
                    translated_lyric="",
                    match_score=1.0,
                ),
            )
            self.assertEqual(selected["syncType"], "line")
            self.assertEqual(selected["lines"][0]["time"], 1.0)
            self.assertEqual(selected["wordTiming"], "none")
            self.assertNotIn("estimatedWordLines", selected)

            word_selected = store.save_lyrics(
                song["id"],
                LyricCandidate(
                    id="manual:word",
                    provider="手动导入",
                    title="青花瓷",
                    artist="周杰伦",
                    album="",
                    duration=244,
                    lyric=(
                        "[1000,1200](1000,400,0)青(1400,300,0)花"
                        "(1700,500,0)瓷"
                    ),
                    translated_lyric="",
                    match_score=1.0,
                ),
            )
            self.assertEqual(word_selected["syncType"], "word")
            self.assertEqual(
                [word["text"] for word in word_selected["wordLines"][0]["words"]],
                ["青", "花", "瓷"],
            )

    def test_catalog_delete_song_cleans_related_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = LibraryStore(Path(temporary) / "library.sqlite3")
            song = store.upsert_song(
                {
                    "id": "bili-remove-p1",
                    "bvid": "BV1RH4y1h7An",
                    "title": "待删除歌曲",
                    "status": "ready",
                    "media": {"original": "/media/bili-remove-p1/original.wav"},
                }
            )
            job = store.create_job(
                job_id="job-remove",
                song_id=song["id"],
                bvid=song["bvid"],
            )
            store.save_lyrics(
                song["id"],
                LyricCandidate(
                    id="manual:remove",
                    provider="测试",
                    title=song["title"],
                    artist="",
                    album="",
                    duration=0,
                    lyric="[00:01.00]待删除歌词",
                    translated_lyric="",
                    match_score=1.0,
                ),
            )

            deleted = store.delete_song(song["id"])
            self.assertEqual(deleted["id"], song["id"])
            self.assertIsNone(store.get_song(song["id"]))
            self.assertIsNone(store.get_lyrics(song["id"]))
            self.assertIsNone(store.get_job(job["id"]))
            self.assertIsNone(store.delete_song(song["id"]))


if __name__ == "__main__":
    unittest.main()
