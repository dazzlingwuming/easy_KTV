from __future__ import annotations

import os
import subprocess
import uuid
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

MODEL_SAMPLE_RATE = 44_100
MODEL_CHANNELS = 2
MODEL_SAMPLE_WIDTH = 2

# WAV is the lossless working format required by the separator.  It is far too
# large to be the normal on-disk format for a personal KTV library, so all
# finalized stems are stored as AAC in an M4A container.  96 kbps is a
# deliberately storage-first default while remaining broadly playable in the
# desktop web player and an eventual Android player.
FINAL_AUDIO_CODEC = "aac"
FINAL_AUDIO_PROFILE = "aac_low"
FINAL_AUDIO_CONTAINER = "m4a"
FINAL_AUDIO_BITRATE_KBPS = 96
FINAL_AUDIO_SAMPLE_RATE = 44_100
FINAL_AUDIO_CHANNELS = 2
_MIN_FINAL_AUDIO_BITRATE_KBPS = 48
_MAX_FINAL_AUDIO_BITRATE_KBPS = 192


def _android_media_bridge():
    """Return the APK media bridge when running inside Chaquopy."""
    if os.environ.get("KTV_ANDROID_RUNTIME") != "1":
        return None
    try:
        from java import jclass
    except ImportError as exc:  # pragma: no cover - only available in the APK
        raise RuntimeError("Android 媒体桥接不可用") from exc
    return jclass("com.dazzlingwuming.easyktv.media.AndroidMediaBridge")


def _android_encoding_progress_listener(
    callback: Callable[[int], None] | None,
):
    """Wrap a Python callback as the APK's small Java progress interface."""
    if callback is None:
        return None
    try:
        from java import dynamic_proxy, jclass
    except ImportError as exc:  # pragma: no cover - only available in the APK
        raise RuntimeError("Android 编码进度桥接不可用") from exc

    listener_interface = jclass(
        "com.dazzlingwuming.easyktv.media.EncodingProgressListener"
    )

    class ProgressListener(dynamic_proxy(listener_interface)):
        def __init__(self) -> None:
            super().__init__()

        def onProgress(self, percent: int) -> None:
            callback(int(percent))

    return ProgressListener()


def _ffmpeg_executable() -> str:
    # Keep the desktop-only binary package out of the Android Python runtime.
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@dataclass(frozen=True)
class WavInfo:
    sample_rate: int
    channels: int
    sample_width: int
    frames: int

    @property
    def duration_seconds(self) -> float:
        return self.frames / self.sample_rate


def inspect_pcm_wav(path: Path) -> WavInfo:
    with wave.open(str(path), "rb") as source:
        info = WavInfo(
            sample_rate=source.getframerate(),
            channels=source.getnchannels(),
            sample_width=source.getsampwidth(),
            frames=source.getnframes(),
        )
        compression = source.getcomptype()
    if compression != "NONE":
        raise ValueError(f"只支持未压缩 PCM WAV：{path}")
    return info


def validate_final_audio_bitrate(bitrate_kbps: int) -> int:
    """Return a supported storage-first AAC bitrate or raise a clear error."""
    if isinstance(bitrate_kbps, bool) or not isinstance(bitrate_kbps, int):
        raise ValueError("AAC 码率必须是整数 kbps")
    if not _MIN_FINAL_AUDIO_BITRATE_KBPS <= bitrate_kbps <= _MAX_FINAL_AUDIO_BITRATE_KBPS:
        raise ValueError(
            "AAC 码率必须在 "
            f"{_MIN_FINAL_AUDIO_BITRATE_KBPS}–{_MAX_FINAL_AUDIO_BITRATE_KBPS} kbps 之间"
        )
    return bitrate_kbps


def encode_pcm_wav_to_aac_m4a(
    source: Path,
    destination: Path,
    *,
    bitrate_kbps: int = FINAL_AUDIO_BITRATE_KBPS,
    progress_callback: Callable[[int], None] | None = None,
) -> WavInfo:
    """Encode a validated PCM WAV into a compact, final-playback M4A file.

    The source is deliberately never changed here.  Callers can publish the
    M4A and update their metadata first, then remove a redundant WAV only
    after those durable steps succeeded.
    """
    source = source.resolve()
    destination = destination.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"找不到待压缩 WAV：{source}")
    if source.suffix.casefold() != ".wav":
        raise ValueError(f"仅支持 PCM WAV 输入：{source.name}")
    if destination.suffix.casefold() != ".m4a":
        raise ValueError(f"AAC 最终文件必须使用 .m4a：{destination.name}")
    if destination.exists():
        raise FileExistsError(f"目标 M4A 已存在，拒绝覆盖：{destination}")
    bitrate_kbps = validate_final_audio_bitrate(bitrate_kbps)

    source_info = inspect_pcm_wav(source)
    if source_info.frames <= 0:
        raise ValueError(f"WAV 没有有效采样点：{source.name}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f".{destination.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.m4a"
    )
    if progress_callback is not None:
        progress_callback(0)
    android_bridge = _android_media_bridge()
    if android_bridge is not None:
        progress_listener = _android_encoding_progress_listener(progress_callback)
        error = str(
            android_bridge.encodeWavToM4a(
                str(source),
                str(temporary),
                bitrate_kbps,
                progress_listener,
            )
            or ""
        ).strip()
        if error or not temporary.is_file() or temporary.stat().st_size <= 0:
            temporary.unlink(missing_ok=True)
            raise RuntimeError(f"Android AAC 编码失败：{error or '没有生成输出文件'}")
        os.replace(temporary, destination)
        if progress_callback is not None:
            progress_callback(100)
        return source_info

    command = [
        _ffmpeg_executable(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        str(FINAL_AUDIO_CHANNELS),
        "-ar",
        str(FINAL_AUDIO_SAMPLE_RATE),
        "-c:a",
        FINAL_AUDIO_CODEC,
        "-profile:a",
        FINAL_AUDIO_PROFILE,
        "-b:a",
        f"{bitrate_kbps}k",
        "-movflags",
        "+faststart",
        str(temporary),
    ]
    process = subprocess.run(
        command,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if process.returncode != 0 or not temporary.is_file() or temporary.stat().st_size <= 0:
        temporary.unlink(missing_ok=True)
        error = process.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg AAC 编码失败：\n{error}")

    # Do a full decode before replacing the destination.  A successful encode
    # command alone does not guarantee that a device will be able to read the
    # finalized container.
    validation = subprocess.run(
        [
            _ffmpeg_executable(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(temporary),
            "-map",
            "0:a:0",
            "-f",
            "null",
            "-",
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if validation.returncode != 0:
        temporary.unlink(missing_ok=True)
        error = validation.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"AAC 输出校验失败：\n{error}")

    os.replace(temporary, destination)
    if progress_callback is not None:
        progress_callback(100)
    return source_info


def decode_to_model_wav(source: Path, destination: Path) -> WavInfo:
    """Decode any FFmpeg-readable media to the model's canonical WAV format."""
    source = source.resolve()
    destination = destination.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"找不到输入媒体：{source}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f".{destination.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.wav"
    )
    android_bridge = _android_media_bridge()
    if android_bridge is not None:
        error = str(
            android_bridge.decodeToModelWav(str(source), str(temporary)) or ""
        ).strip()
        if error:
            temporary.unlink(missing_ok=True)
            raise RuntimeError(f"Android 音频解码失败：{error}")
        os.replace(temporary, destination)
        info = inspect_pcm_wav(destination)
        expected = (MODEL_SAMPLE_RATE, MODEL_CHANNELS, MODEL_SAMPLE_WIDTH)
        actual = (info.sample_rate, info.channels, info.sample_width)
        if actual != expected or info.frames == 0:
            destination.unlink(missing_ok=True)
            raise RuntimeError(
                "Android 解码输出格式不符合模型要求："
                f"实际 {actual}，期望 {expected}，frames={info.frames}"
            )
        return info

    command = [
        _ffmpeg_executable(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        str(MODEL_CHANNELS),
        "-ar",
        str(MODEL_SAMPLE_RATE),
        "-c:a",
        "pcm_s16le",
        str(temporary),
    ]
    process = subprocess.run(
        command,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if process.returncode != 0:
        temporary.unlink(missing_ok=True)
        error = process.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg 解码失败：\n{error}")

    os.replace(temporary, destination)
    info = inspect_pcm_wav(destination)
    expected = (MODEL_SAMPLE_RATE, MODEL_CHANNELS, MODEL_SAMPLE_WIDTH)
    actual = (info.sample_rate, info.channels, info.sample_width)
    if actual != expected or info.frames == 0:
        raise RuntimeError(
            "FFmpeg 输出格式不符合模型要求："
            f"实际 {actual}，期望 {expected}，frames={info.frames}"
        )
    return info
