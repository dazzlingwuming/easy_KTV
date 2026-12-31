from __future__ import annotations

import array
import contextlib
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from .audio import (
    MODEL_CHANNELS,
    MODEL_SAMPLE_RATE,
    MODEL_SAMPLE_WIDTH,
    WavInfo,
    decode_to_model_wav,
    inspect_pcm_wav,
)


EXECUTABLE_NAME = "sherpa-onnx-offline-source-separation.exe"
VOCALS_MODEL_NAME = "vocals.fp16.onnx"
ACCOMPANIMENT_MODEL_NAME = "accompaniment.fp16.onnx"


@dataclass(frozen=True)
class SeparationAssets:
    root: Path
    executable: Path
    vocals_model: Path
    accompaniment_model: Path

    @classmethod
    def discover(cls, root: Path) -> "SeparationAssets":
        root = root.resolve()
        assets = cls(
            root=root,
            executable=root / "minimal-runtime" / EXECUTABLE_NAME,
            vocals_model=(
                root
                / "models"
                / "sherpa-onnx-spleeter-2stems-fp16"
                / VOCALS_MODEL_NAME
            ),
            accompaniment_model=(
                root
                / "models"
                / "sherpa-onnx-spleeter-2stems-fp16"
                / ACCOMPANIMENT_MODEL_NAME
            ),
        )
        required = [assets.vocals_model, assets.accompaniment_model]
        if os.environ.get("KTV_ANDROID_RUNTIME") != "1":
            required.insert(0, assets.executable)
        missing = [path for path in required if not path.is_file()]
        if missing:
            details = "\n".join(f"- {path}" for path in missing)
            raise FileNotFoundError(f"轻量分离资产不完整：\n{details}")
        return assets


@dataclass(frozen=True)
class SeparationResult:
    original: Path
    accompaniment: Path
    vocals: Path
    manifest: Path
    audio: WavInfo
    chunks: int
    elapsed_seconds: float

    @property
    def real_time_factor(self) -> float:
        return self.elapsed_seconds / max(self.audio.duration_seconds, 1e-9)


def default_assets_root() -> Path:
    configured = os.environ.get("KTV_SEPARATOR_ASSETS", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (
        Path(__file__).resolve().parent.parent
        / ".private"
        / "lightweight-separation"
    )


def _android_separator_runner():
    if os.environ.get("KTV_ANDROID_RUNTIME") != "1":
        return None
    try:
        from .android_separator import separate_chunk
    except ImportError as exc:  # pragma: no cover - only available in the APK
        raise RuntimeError("Android 人声分离运行库不可用") from exc
    return separate_chunk


def _chunk_starts(
    total_frames: int,
    chunk_frames: int,
    overlap_frames: int,
) -> list[int]:
    if total_frames <= 0:
        raise ValueError("输入音频不能为空")
    if chunk_frames <= 0:
        raise ValueError("分块长度必须大于 0")
    if overlap_frames < 0 or overlap_frames >= chunk_frames:
        raise ValueError("重叠长度必须满足 0 <= overlap < chunk")

    hop = chunk_frames - overlap_frames
    starts = [0]
    next_start = hop
    while next_start < total_frames:
        # 如果上一块已经覆盖到结尾，就不再生成只有重叠区的尾块。
        if next_start + overlap_frames >= total_frames:
            break
        starts.append(next_start)
        next_start += hop
    return starts


def _pcm_array(raw: bytes) -> array.array[int]:
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _pcm_bytes(samples: array.array[int]) -> bytes:
    if sys.byteorder == "little":
        return samples.tobytes()
    copied = array.array("h", samples)
    copied.byteswap()
    return copied.tobytes()


def _read_segment(source: wave.Wave_read, start: int, frames: int) -> bytes:
    source.setpos(start)
    return source.readframes(frames)


def _write_chunk(path: Path, raw: bytes) -> None:
    with wave.open(str(path), "wb") as destination:
        destination.setnchannels(MODEL_CHANNELS)
        destination.setsampwidth(MODEL_SAMPLE_WIDTH)
        destination.setframerate(MODEL_SAMPLE_RATE)
        destination.writeframes(raw)


def _read_stem(
    path: Path,
    *,
    expected_frames: int,
    fallback_tail: bytes | None,
) -> array.array[int]:
    with wave.open(str(path), "rb") as source:
        actual = (
            source.getframerate(),
            source.getnchannels(),
            source.getsampwidth(),
            source.getcomptype(),
        )
        expected = (
            MODEL_SAMPLE_RATE,
            MODEL_CHANNELS,
            MODEL_SAMPLE_WIDTH,
            "NONE",
        )
        if actual != expected:
            raise RuntimeError(
                f"模型输出 WAV 格式异常：{path}\n实际 {actual}，期望 {expected}"
            )
        samples = _pcm_array(source.readframes(min(source.getnframes(), expected_frames)))

    expected_samples = expected_frames * MODEL_CHANNELS
    if len(samples) > expected_samples:
        del samples[expected_samples:]
    elif len(samples) < expected_samples:
        missing = expected_samples - len(samples)
        if fallback_tail is None:
            samples.extend([0] * missing)
        else:
            fallback = _pcm_array(fallback_tail)
            samples.extend(fallback[-missing:])
    return samples


def _blend(
    earlier: array.array[int],
    later: array.array[int],
    overlap_frames: int,
) -> array.array[int]:
    overlap_samples = overlap_frames * MODEL_CHANNELS
    if overlap_samples == 0:
        return array.array("h")
    if len(earlier) < overlap_samples or len(later) < overlap_samples:
        raise RuntimeError("交叉淡化区超过可用音频长度")

    output = array.array("h", [0]) * overlap_samples
    denominator = max(overlap_frames - 1, 1)
    earlier_offset = len(earlier) - overlap_samples
    for frame in range(overlap_frames):
        phase = (math.pi / 2.0) * frame / denominator
        later_weight = math.sin(phase) ** 2
        earlier_weight = 1.0 - later_weight
        for channel in range(MODEL_CHANNELS):
            index = frame * MODEL_CHANNELS + channel
            value = (
                earlier[earlier_offset + index] * earlier_weight
                + later[index] * later_weight
            )
            output[index] = max(-32768, min(32767, round(value)))
    return output


class _StemWriter:
    def __init__(self, destination: Path) -> None:
        self._writer = wave.open(str(destination), "wb")
        self._writer.setnchannels(MODEL_CHANNELS)
        self._writer.setsampwidth(MODEL_SAMPLE_WIDTH)
        self._writer.setframerate(MODEL_SAMPLE_RATE)
        self._pending = array.array("h")
        self._pending_start = 0
        self._written_frames = 0

    def add(self, start: int, samples: array.array[int]) -> None:
        frames = len(samples) // MODEL_CHANNELS
        if not self._pending:
            self._pending = samples
            self._pending_start = start
            return

        pending_frames = len(self._pending) // MODEL_CHANNELS
        pending_end = self._pending_start + pending_frames
        if start < self._pending_start or start > pending_end:
            raise RuntimeError("分块时间线不连续")

        prefix_frames = start - self._pending_start
        prefix_samples = prefix_frames * MODEL_CHANNELS
        self._writer.writeframes(_pcm_bytes(self._pending[:prefix_samples]))
        self._written_frames += prefix_frames

        overlap_frames = pending_end - start
        overlap_samples = overlap_frames * MODEL_CHANNELS
        blended = _blend(self._pending, samples, overlap_frames)
        self._writer.writeframes(_pcm_bytes(blended))
        self._written_frames += overlap_frames

        self._pending = samples[overlap_samples:]
        self._pending_start = pending_end

    def close(self, total_frames: int) -> None:
        remaining = total_frames - self._written_frames
        if remaining < 0:
            self._writer.close()
            raise RuntimeError("拼接后的音频超过原始长度")
        expected_samples = remaining * MODEL_CHANNELS
        if len(self._pending) < expected_samples:
            self._pending.extend([0] * (expected_samples - len(self._pending)))
        self._writer.writeframes(_pcm_bytes(self._pending[:expected_samples]))
        self._written_frames += remaining
        self._writer.close()
        if self._written_frames != total_frames:
            raise RuntimeError("拼接后的音频长度与原始音频不一致")


def _is_reparse_point(path: Path) -> bool:
    attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    marker = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & marker)


def _ascii_alias_parent(root: Path) -> Path:
    candidates = [root.parent, *root.parents]
    for candidate in candidates:
        if str(candidate).isascii() and candidate.is_dir() and os.access(candidate, os.W_OK):
            return candidate
    raise RuntimeError(
        "找不到可写的纯 ASCII 目录，无法绕过 Windows 预编译程序的中文路径限制。"
        "请把项目放到纯英文上级目录，或通过 --assets-dir 指向纯英文路径。"
    )


@contextlib.contextmanager
def _cli_root(root: Path) -> Iterator[Path]:
    if str(root).isascii():
        yield root
        return
    if os.name != "nt":
        raise RuntimeError("当前模型运行库位于非 ASCII 路径，请移动到纯英文路径")

    parent = _ascii_alias_parent(root)
    alias = parent / f".ktv-separator-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    process = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(root)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if process.returncode != 0 or not alias.exists():
        message = (
            process.stderr or process.stdout
        ).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"创建模型运行时路径别名失败：{message}")
    try:
        yield alias
    finally:
        if alias.exists():
            if not _is_reparse_point(alias):
                raise RuntimeError(f"拒绝删除非路径别名：{alias}")
            os.rmdir(alias)


def _run_model_chunk(
    cli_root: Path,
    session_relative: Path,
    *,
    threads: int,
) -> float:
    runtime = cli_root / "minimal-runtime"
    model_dir = (
        cli_root / "models" / "sherpa-onnx-spleeter-2stems-fp16"
    )
    input_path = cli_root / session_relative / "input.wav"
    vocals_path = cli_root / session_relative / "vocals.wav"
    accompaniment_path = cli_root / session_relative / "accompaniment.wav"
    android_runner = _android_separator_runner()
    if android_runner is not None:
        started = time.perf_counter()
        android_runner(
            input_path=input_path,
            vocals_path=vocals_path,
            accompaniment_path=accompaniment_path,
            vocals_model=model_dir / VOCALS_MODEL_NAME,
            accompaniment_model=model_dir / ACCOMPANIMENT_MODEL_NAME,
            threads=threads,
        )
        elapsed = time.perf_counter() - started
        return elapsed

    command = [
        str(runtime / EXECUTABLE_NAME),
        f"--spleeter-vocals={model_dir / VOCALS_MODEL_NAME}",
        f"--spleeter-accompaniment={model_dir / ACCOMPANIMENT_MODEL_NAME}",
        f"--input-wav={input_path}",
        f"--output-vocals-wav={vocals_path}",
        f"--output-accompaniment-wav={accompaniment_path}",
        f"--num-threads={threads}",
        "--provider=cpu",
        "--print-args=false",
    ]
    started = time.perf_counter()
    process = subprocess.run(
        command,
        cwd=runtime,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    elapsed = time.perf_counter() - started
    if process.returncode != 0:
        details = (process.stderr or process.stdout).decode(
            "utf-8", errors="replace"
        ).strip()
        raise RuntimeError(f"Spleeter 分离失败：\n{details}")
    return elapsed


def _write_manifest(
    destination: Path,
    *,
    info: WavInfo,
    chunks: int,
    elapsed: float,
    threads: int,
    chunk_seconds: float,
    overlap_seconds: float,
    source_metadata: dict[str, object] | None,
) -> None:
    manifest = {
        "format_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "pipeline": "sherpa-onnx-spleeter-2stems-fp16-chunked",
        "source": source_metadata or {"type": "local"},
        "audio": {
            "sample_rate": info.sample_rate,
            "channels": info.channels,
            "sample_width_bytes": info.sample_width,
            "frames": info.frames,
            "duration_seconds": round(info.duration_seconds, 6),
        },
        "separation": {
            "provider": "cpu",
            "threads": threads,
            "chunk_seconds": chunk_seconds,
            "overlap_seconds": overlap_seconds,
            "chunks": chunks,
            "elapsed_seconds": round(elapsed, 4),
            "real_time_factor": round(
                elapsed / max(info.duration_seconds, 1e-9), 5
            ),
        },
        "tracks": {
            "original": "00_original.wav",
            "accompaniment": "01_accompaniment.wav",
            "vocals": "02_vocals.wav",
        },
        "playback": {
            "original_mode": "00_original.wav",
            "accompaniment_mode": "01_accompaniment.wav",
            "switching": "seek both tracks to the same media timestamp",
        },
        "notes": [
            "三条 WAV 的采样率、声道数和采样点数完全一致。",
            "模型偶尔缩短的尾部由原始音频补到伴奏、人声补零。",
            "分块重叠区使用 sin²/cos² 交叉淡化。",
        ],
    }
    temporary = destination.with_name(
        f".{destination.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, destination)


def separate_media(
    source: Path,
    output_dir: Path,
    *,
    assets_root: Path | None = None,
    threads: int = 4,
    chunk_seconds: float = 11.0,
    overlap_seconds: float = 2.0,
    source_metadata: dict[str, object] | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> SeparationResult:
    if threads < 1:
        raise ValueError("threads 必须大于等于 1")
    if chunk_seconds <= 0:
        raise ValueError("chunk-seconds 必须大于 0")
    if overlap_seconds < 0 or overlap_seconds >= chunk_seconds:
        raise ValueError("overlap-seconds 必须满足 0 <= overlap < chunk")

    assets = SeparationAssets.discover(assets_root or default_assets_root())
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    original = output_dir / "00_original.wav"
    accompaniment = output_dir / "01_accompaniment.wav"
    vocals = output_dir / "02_vocals.wav"
    manifest = output_dir / "manifest.json"
    run_id = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    accompaniment_temporary = (
        output_dir / f".01_accompaniment.{run_id}.processing.wav"
    )
    vocals_temporary = output_dir / f".02_vocals.{run_id}.processing.wav"

    info = decode_to_model_wav(source, original)
    chunk_frames = round(chunk_seconds * MODEL_SAMPLE_RATE)
    overlap_frames = round(overlap_seconds * MODEL_SAMPLE_RATE)
    starts = _chunk_starts(info.frames, chunk_frames, overlap_frames)

    session_name = f"work/session-{run_id}"
    session_relative = Path(session_name)
    actual_session = assets.root / session_relative
    actual_session.mkdir(parents=True, exist_ok=False)

    accompaniment_writer = _StemWriter(accompaniment_temporary)
    vocals_writer = _StemWriter(vocals_temporary)
    model_elapsed = 0.0
    pipeline_started = time.perf_counter()
    try:
        if progress_callback is not None:
            progress_callback(0, len(starts))
        with wave.open(str(original), "rb") as source_wav:
            with _cli_root(assets.root) as cli_root:
                for index, start in enumerate(starts, start=1):
                    frames = min(chunk_frames, info.frames - start)
                    raw_input = _read_segment(source_wav, start, frames)
                    _write_chunk(actual_session / "input.wav", raw_input)
                    print(
                        f"分离 {index}/{len(starts)}："
                        f"{start / MODEL_SAMPLE_RATE:.1f}–"
                        f"{(start + frames) / MODEL_SAMPLE_RATE:.1f} 秒",
                        flush=True,
                    )
                    model_elapsed += _run_model_chunk(
                        cli_root,
                        session_relative,
                        threads=threads,
                    )
                    accompaniment_samples = _read_stem(
                        actual_session / "accompaniment.wav",
                        expected_frames=frames,
                        fallback_tail=raw_input,
                    )
                    vocals_samples = _read_stem(
                        actual_session / "vocals.wav",
                        expected_frames=frames,
                        fallback_tail=None,
                    )
                    accompaniment_writer.add(start, accompaniment_samples)
                    vocals_writer.add(start, vocals_samples)
                    if progress_callback is not None:
                        progress_callback(index, len(starts))
        accompaniment_writer.close(info.frames)
        vocals_writer.close(info.frames)
    except BaseException:
        # 确保异常时 WAV 句柄也会关闭，保留已生成文件便于诊断。
        with contextlib.suppress(Exception):
            accompaniment_writer.close(info.frames)
        with contextlib.suppress(Exception):
            vocals_writer.close(info.frames)
        accompaniment_temporary.unlink(missing_ok=True)
        vocals_temporary.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(actual_session, ignore_errors=True)

    elapsed = time.perf_counter() - pipeline_started
    try:
        for path in (accompaniment_temporary, vocals_temporary):
            output_info = inspect_pcm_wav(path)
            if output_info != info:
                raise RuntimeError(f"输出音轨与原始音轨不等长：{path}")
    except BaseException:
        accompaniment_temporary.unlink(missing_ok=True)
        vocals_temporary.unlink(missing_ok=True)
        raise
    os.replace(accompaniment_temporary, accompaniment)
    os.replace(vocals_temporary, vocals)

    _write_manifest(
        manifest,
        info=info,
        chunks=len(starts),
        elapsed=elapsed,
        threads=threads,
        chunk_seconds=chunk_seconds,
        overlap_seconds=overlap_seconds,
        source_metadata=source_metadata,
    )
    print(
        f"模型累计 {model_elapsed:.3f} 秒；"
        f"总耗时 {elapsed:.3f} 秒；RTF {elapsed / info.duration_seconds:.4f}",
        flush=True,
    )
    return SeparationResult(
        original=original,
        accompaniment=accompaniment,
        vocals=vocals,
        manifest=manifest,
        audio=info,
        chunks=len(starts),
        elapsed_seconds=elapsed,
    )
