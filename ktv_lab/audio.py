from __future__ import annotations

import os
import subprocess
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

import imageio_ffmpeg


MODEL_SAMPLE_RATE = 44_100
MODEL_CHANNELS = 2
MODEL_SAMPLE_WIDTH = 2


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
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(),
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
