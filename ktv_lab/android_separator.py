from __future__ import annotations

import atexit
import ctypes
import os
import threading
from pathlib import Path


class _MultiChannelWave(ctypes.Structure):
    _fields_ = [
        ("samples", ctypes.POINTER(ctypes.POINTER(ctypes.c_float))),
        ("num_channels", ctypes.c_int32),
        ("num_samples", ctypes.c_int32),
        ("sample_rate", ctypes.c_int32),
    ]


class _SpleeterModelConfig(ctypes.Structure):
    _fields_ = [
        ("vocals", ctypes.c_char_p),
        ("accompaniment", ctypes.c_char_p),
    ]


class _UvrModelConfig(ctypes.Structure):
    _fields_ = [("model", ctypes.c_char_p)]


class _ModelConfig(ctypes.Structure):
    _fields_ = [
        ("spleeter", _SpleeterModelConfig),
        ("uvr", _UvrModelConfig),
        ("num_threads", ctypes.c_int32),
        ("debug", ctypes.c_int32),
        ("provider", ctypes.c_char_p),
    ]


class _SeparationConfig(ctypes.Structure):
    _fields_ = [("model", _ModelConfig)]


class _Stem(ctypes.Structure):
    _fields_ = [
        ("samples", ctypes.POINTER(ctypes.POINTER(ctypes.c_float))),
        ("num_channels", ctypes.c_int32),
        ("n", ctypes.c_int32),
    ]


class _Output(ctypes.Structure):
    _fields_ = [
        ("stems", ctypes.POINTER(_Stem)),
        ("num_stems", ctypes.c_int32),
        ("sample_rate", ctypes.c_int32),
    ]


def _native_library(filename: str) -> ctypes.CDLL:
    native_dir = os.environ.get("KTV_ANDROID_NATIVE_LIB_DIR", "").strip()
    if native_dir:
        candidate = Path(native_dir) / filename
        if candidate.is_file():
            return ctypes.CDLL(
                str(candidate),
                mode=getattr(ctypes, "RTLD_GLOBAL", 0x100),
            )
    return ctypes.CDLL(
        filename,
        mode=getattr(ctypes, "RTLD_GLOBAL", 0x100),
    )


class _AndroidSourceSeparator:
    def __init__(
        self,
        *,
        vocals_model: Path,
        accompaniment_model: Path,
        threads: int,
    ) -> None:
        # onnxruntime must enter the process namespace before the sherpa C API.
        self._onnxruntime = _native_library("libonnxruntime.so")
        self._api = _native_library("libsherpa-onnx-c-api.so")
        self._configure_signatures()
        self.key = (
            str(vocals_model.resolve()),
            str(accompaniment_model.resolve()),
            threads,
        )
        self._vocals_bytes = self.key[0].encode("utf-8")
        self._accompaniment_bytes = self.key[1].encode("utf-8")
        config = _SeparationConfig()
        config.model.spleeter.vocals = self._vocals_bytes
        config.model.spleeter.accompaniment = self._accompaniment_bytes
        config.model.num_threads = threads
        config.model.debug = 0
        config.model.provider = b"cpu"
        self._handle = self._api.SherpaOnnxCreateOfflineSourceSeparation(
            ctypes.byref(config)
        )
        if not self._handle:
            raise RuntimeError("无法创建 Android Spleeter 分离器，请检查 ONNX 模型")

    def _configure_signatures(self) -> None:
        api = self._api
        api.SherpaOnnxCreateOfflineSourceSeparation.argtypes = [
            ctypes.POINTER(_SeparationConfig)
        ]
        api.SherpaOnnxCreateOfflineSourceSeparation.restype = ctypes.c_void_p
        api.SherpaOnnxDestroyOfflineSourceSeparation.argtypes = [
            ctypes.c_void_p
        ]
        api.SherpaOnnxDestroyOfflineSourceSeparation.restype = None
        api.SherpaOnnxReadWaveMultiChannel.argtypes = [ctypes.c_char_p]
        api.SherpaOnnxReadWaveMultiChannel.restype = ctypes.POINTER(
            _MultiChannelWave
        )
        api.SherpaOnnxFreeMultiChannelWave.argtypes = [
            ctypes.POINTER(_MultiChannelWave)
        ]
        api.SherpaOnnxFreeMultiChannelWave.restype = None
        api.SherpaOnnxOfflineSourceSeparationProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_float)),
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
        ]
        api.SherpaOnnxOfflineSourceSeparationProcess.restype = ctypes.POINTER(
            _Output
        )
        api.SherpaOnnxDestroySourceSeparationOutput.argtypes = [
            ctypes.POINTER(_Output)
        ]
        api.SherpaOnnxDestroySourceSeparationOutput.restype = None
        api.SherpaOnnxWriteWaveMultiChannel.argtypes = [
            ctypes.POINTER(ctypes.POINTER(ctypes.c_float)),
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_char_p,
        ]
        api.SherpaOnnxWriteWaveMultiChannel.restype = ctypes.c_int32

    def close(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle:
            self._api.SherpaOnnxDestroyOfflineSourceSeparation(handle)
            self._handle = None

    def separate(
        self,
        *,
        input_path: Path,
        vocals_path: Path,
        accompaniment_path: Path,
    ) -> None:
        wave = self._api.SherpaOnnxReadWaveMultiChannel(
            str(input_path).encode("utf-8")
        )
        if not wave:
            raise RuntimeError("Android 分离器无法读取输入 PCM WAV")
        output = None
        try:
            content = wave.contents
            output = self._api.SherpaOnnxOfflineSourceSeparationProcess(
                self._handle,
                content.samples,
                content.num_channels,
                content.num_samples,
                content.sample_rate,
            )
            if not output or output.contents.num_stems < 2:
                raise RuntimeError("Android Spleeter 没有返回完整的两条音轨")
            result = output.contents
            vocals = result.stems[0]
            accompaniment = result.stems[1]
            vocals_ok = self._api.SherpaOnnxWriteWaveMultiChannel(
                vocals.samples,
                vocals.n,
                result.sample_rate,
                vocals.num_channels,
                str(vocals_path).encode("utf-8"),
            )
            accompaniment_ok = self._api.SherpaOnnxWriteWaveMultiChannel(
                accompaniment.samples,
                accompaniment.n,
                result.sample_rate,
                accompaniment.num_channels,
                str(accompaniment_path).encode("utf-8"),
            )
            if not vocals_ok or not accompaniment_ok:
                raise RuntimeError("Android 分离器无法写入输出 PCM WAV")
        finally:
            if output:
                self._api.SherpaOnnxDestroySourceSeparationOutput(output)
            self._api.SherpaOnnxFreeMultiChannelWave(wave)


_cache_lock = threading.RLock()
_cached_separator: _AndroidSourceSeparator | None = None


def separate_chunk(
    *,
    input_path: Path,
    vocals_path: Path,
    accompaniment_path: Path,
    vocals_model: Path,
    accompaniment_model: Path,
    threads: int,
) -> None:
    global _cached_separator
    key = (
        str(vocals_model.resolve()),
        str(accompaniment_model.resolve()),
        threads,
    )
    with _cache_lock:
        if _cached_separator is None or _cached_separator.key != key:
            if _cached_separator is not None:
                _cached_separator.close()
            _cached_separator = _AndroidSourceSeparator(
                vocals_model=vocals_model,
                accompaniment_model=accompaniment_model,
                threads=threads,
            )
        _cached_separator.separate(
            input_path=input_path,
            vocals_path=vocals_path,
            accompaniment_path=accompaniment_path,
        )


def _close_cached_separator() -> None:
    global _cached_separator
    with _cache_lock:
        if _cached_separator is not None:
            _cached_separator.close()
            _cached_separator = None


atexit.register(_close_cached_separator)
