from __future__ import annotations

import os
import ipaddress
import sqlite3
import socket
import threading
import time
from pathlib import Path


_lock = threading.RLock()
_server_thread: threading.Thread | None = None
_server_stop_event: threading.Event | None = None
_server_error = ""
_join_host = ""


def _normalize_join_host(value: str) -> str:
    try:
        address = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return ""
    if (
        address.version != 4
        or address.is_unspecified
        or address.is_loopback
        or address.is_link_local
    ):
        return ""
    return str(address)


def set_join_host(value: str) -> str:
    """Update the phone-controller address after Android network changes."""
    global _join_host
    normalized = _normalize_join_host(value)
    with _lock:
        _join_host = normalized
    return normalized


def _current_join_host() -> str:
    with _lock:
        return _join_host


def _migrate_legacy_catalog(media_root: Path, catalog_path: Path) -> None:
    """Move the old external SQLite catalog with SQLite's WAL-aware backup."""
    legacy = media_root / "ktv.sqlite3"
    if catalog_path.is_file() or not legacy.is_file():
        return
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = catalog_path.with_name(f".{catalog_path.name}.migrating")
    temporary.unlink(missing_ok=True)
    source: sqlite3.Connection | None = None
    destination: sqlite3.Connection | None = None
    try:
        source = sqlite3.connect(legacy)
        destination = sqlite3.connect(temporary)
        try:
            source.backup(destination)
            checked = destination.execute("PRAGMA integrity_check").fetchone()
            if not checked or str(checked[0]).casefold() != "ok":
                raise RuntimeError("旧曲库索引完整性检查失败")
        finally:
            if destination is not None:
                destination.close()
            if source is not None:
                source.close()
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    if not temporary.is_file() or temporary.stat().st_size <= 0:
        temporary.unlink(missing_ok=True)
        raise RuntimeError("旧曲库索引迁移校验失败")
    os.replace(temporary, catalog_path)


def start_server(
    project_root: str,
    web_root: str,
    media_root: str,
    catalog_path: str,
    private_root: str,
    separator_assets: str,
    native_lib_dir: str,
    storage_state_file: str,
    port: int = 8765,
    public_host: str = "",
) -> str:
    """Start the complete KTV backend inside the Android application process."""
    global _server_thread, _server_stop_event, _server_error
    with _lock:
        set_join_host(public_host)
        if _server_thread is not None and _server_thread.is_alive():
            return f"http://127.0.0.1:{port}/"

        paths = {
            "KTV_PROJECT_ROOT": project_root,
            "KTV_WEB_ROOT": web_root,
            "KTV_MEDIA_ROOT": media_root,
            "KTV_CATALOG_PATH": catalog_path,
            "KTV_PRIVATE_ROOT": private_root,
            "KTV_SEPARATOR_ASSETS": separator_assets,
            "KTV_STORAGE_STATE_FILE": storage_state_file,
        }
        for key, value in paths.items():
            resolved = Path(value).expanduser().resolve()
            if key == "KTV_MEDIA_ROOT":
                # A remembered USB volume may be temporarily unplugged.  Keep
                # its exact path without creating a misleading fallback on
                # internal storage; the server can still start from its small
                # internal catalog and report the library as offline.
                if resolved.exists():
                    resolved.mkdir(parents=True, exist_ok=True)
            elif key.endswith("_PATH") or key.endswith("_FILE"):
                resolved.parent.mkdir(parents=True, exist_ok=True)
            else:
                resolved.mkdir(parents=True, exist_ok=True)
            os.environ[key] = str(resolved)
        os.environ["KTV_ANDROID_NATIVE_LIB_DIR"] = str(
            Path(native_lib_dir).expanduser().resolve()
        )
        os.environ["KTV_ANDROID_RUNTIME"] = "1"
        _migrate_legacy_catalog(
            Path(os.environ["KTV_MEDIA_ROOT"]),
            Path(os.environ["KTV_CATALOG_PATH"]),
        )
        _server_error = ""
        _server_stop_event = threading.Event()
        stop_event = _server_stop_event
        initial_join_host = _join_host

        def run() -> None:
            global _server_error
            try:
                # Import only after the Android-specific paths are installed.
                from .webapp import serve_web

                # The TV WebView uses loopback, while the phone controller
                # reaches this same single room over the local Wi-Fi address.
                serve_web(
                    host="0.0.0.0",
                    port=port,
                    open_browser=False,
                    public_host=initial_join_host or None,
                    join_host_provider=_current_join_host,
                    shutdown_event=stop_event,
                )
            except BaseException as exc:
                _server_error = f"{type(exc).__name__}: {exc}"

        _server_thread = threading.Thread(
            target=run,
            name="easy-ktv-http",
            daemon=True,
        )
        _server_thread.start()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if _server_error:
                raise RuntimeError(_server_error)
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return f"http://127.0.0.1:{port}/"
            except OSError:
                if not _server_thread.is_alive():
                    break
                time.sleep(0.1)
        if _server_error:
            raise RuntimeError(_server_error)
        raise RuntimeError("KTV 本机服务在 20 秒内没有开始监听")


def stop_server(timeout: float = 0.75) -> str:
    """Ask the embedded HTTP server to stop before Android exits."""
    # Do not wait for ``start_server``'s startup lock here. Android may ask the
    # service to stop while its assets or socket are still being prepared; the
    # stop signal itself is thread-safe and must never stall the UI thread.
    stop_event = _server_stop_event
    thread = _server_thread
    if stop_event is not None:
        stop_event.set()
    if (
        thread is not None
        and thread.is_alive()
        and thread is not threading.current_thread()
    ):
        thread.join(max(0.0, float(timeout)))
    return "stopping" if thread is not None and thread.is_alive() else "stopped"


def server_status() -> str:
    with _lock:
        if _server_error:
            return f"error:{_server_error}"
        if _server_thread is not None and _server_thread.is_alive():
            return "running"
        return "stopped"
