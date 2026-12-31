from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class AndroidStorageUnavailable(RuntimeError):
    """Raised when Android's native multi-volume bridge is unavailable."""


def _coordinator() -> Any:
    if os.environ.get("KTV_ANDROID_RUNTIME") != "1":
        raise AndroidStorageUnavailable("当前不是 Android 一体版运行环境")
    try:
        from java import jclass
    except ImportError as exc:  # pragma: no cover - Chaquopy-only module.
        raise AndroidStorageUnavailable("Android 存储桥接模块不可用") from exc
    return jclass("com.dazzlingwuming.easyktv.StorageCoordinator")


def storage_volumes() -> dict[str, Any]:
    """Return the mounted Android app-specific storage volumes.

    The native side resolves removable media and persists the selection by
    filesystem UUID.  Keeping that work in Kotlin avoids guessing Android
    mount paths from Python.
    """
    coordinator = _coordinator()
    try:
        payload = json.loads(str(coordinator.volumesJson()))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AndroidStorageUnavailable("Android 返回了无效的存储设备信息") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("volumes"), list):
        raise AndroidStorageUnavailable("Android 存储设备信息不完整")
    return payload


def select_storage_volume(volume_id: str) -> dict[str, Any]:
    normalized = str(volume_id or "").strip()
    if not normalized:
        raise ValueError("必须选择一个存储设备")
    coordinator = _coordinator()
    try:
        payload = json.loads(str(coordinator.selectVolume(normalized)))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AndroidStorageUnavailable("Android 未能保存存储设备选择") from exc
    if not isinstance(payload, dict):
        raise AndroidStorageUnavailable("Android 存储选择结果无效")
    if not payload.get("ok"):
        raise ValueError(str(payload.get("message") or "无法选择该存储设备"))
    return payload


def desktop_storage_state(media_root: Path) -> dict[str, Any]:
    """Small read-only fallback used by the desktop development server."""
    resolved = media_root.expanduser().resolve()
    return {
        "android": False,
        "supportsSelection": False,
        "selectedVolumeId": "desktop",
        "active": {
            "volumeId": "desktop",
            "displayName": "当前电脑曲库",
            "mode": "desktop",
            "mounted": resolved.is_dir(),
            "writable": resolved.is_dir() and os.access(resolved, os.W_OK),
            "removable": False,
        },
        "volumes": [],
    }
