from __future__ import annotations

import http.cookiejar
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import qrcode
from qrcode.image.svg import SvgPathFillImage

from .bilibili import BilibiliError, REQUEST_HEADERS, build_url_opener


QR_GENERATE_API = (
    "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
)
QR_POLL_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
NAV_API = "https://api.bilibili.com/x/web-interface/nav"
LOGIN_COOKIE_NAMES = {
    "DedeUserID",
    "DedeUserID__ckMd5",
    "SESSDATA",
    "bili_jct",
    "sid",
}
POLL_MESSAGES = {
    86101: "等待扫码",
    86090: "已扫码，等待手机确认",
    86038: "二维码已过期",
}
POLL_STATES = {
    86101: "waiting_scan",
    86090: "waiting_confirm",
    86038: "expired",
}


def _read_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=REQUEST_HEADERS)
    try:
        with opener.open(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            payload = json.loads(response.read().decode(charset))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        raise BilibiliError(f"Bilibili 登录请求失败：{exc}") from exc
    if payload.get("code", 0) != 0:
        raise BilibiliError(
            f"Bilibili 登录接口错误 {payload.get('code')}："
            f"{payload.get('message') or payload.get('msg') or '未知错误'}"
        )
    return payload


def start_qr_login(
    *,
    pending_file: Path,
    pending_cookie_file: Path,
    qr_file: Path,
) -> Path:
    # Starting over deliberately revokes any prior short-lived QR credential,
    # including when the following network request happens to fail.
    clear_pending_qr_login(
        pending_file=pending_file,
        pending_cookie_file=pending_cookie_file,
        qr_file=qr_file,
    )
    pending_file.parent.mkdir(parents=True, exist_ok=True)
    pending_cookie_file.parent.mkdir(parents=True, exist_ok=True)
    qr_file.parent.mkdir(parents=True, exist_ok=True)
    opener, jar = build_url_opener()
    payload = _read_json(opener, QR_GENERATE_API)
    data = payload.get("data") or {}
    login_url = str(data.get("url") or "")
    qrcode_key = str(data.get("qrcode_key") or "")
    if not login_url or not qrcode_key:
        raise BilibiliError("二维码登录接口没有返回 URL 或 qrcode_key")

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(login_url)
    qr.make(fit=True)
    image = qr.make_image(
        image_factory=SvgPathFillImage,
        fill_color="black",
        back_color="white",
    )
    image.save(qr_file)

    pending_file.write_text(
        json.dumps(
            {
                "qrcode_key": qrcode_key,
                "created_at": int(time.time()),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    jar.save(
        filename=str(pending_cookie_file),
        ignore_discard=True,
        ignore_expires=True,
    )
    return qr_file


def has_pending_qr_login(pending_file: Path) -> bool:
    """Return whether a locally generated QR login is still pollable.

    The QR key itself deliberately never leaves the private pending file.  The
    web UI only needs this boolean in order to decide whether it can display
    its locally served QR image and start polling.
    """
    if not pending_file.is_file():
        return False
    try:
        pending = json.loads(pending_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool(str(pending.get("qrcode_key") or "").strip())


def clear_pending_qr_login(
    *,
    pending_file: Path,
    pending_cookie_file: Path,
    qr_file: Path | None = None,
) -> None:
    """Discard the short-lived QR credential without touching account Cookie."""
    for path in (pending_file, pending_cookie_file, qr_file):
        if path is None:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise BilibiliError(f"无法清除待登录二维码文件：{path}") from exc


def _cookie_from_query(
    name: str,
    value: str,
    *,
    expires: int | None,
) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=".bilibili.com",
        domain_specified=True,
        domain_initial_dot=True,
        path="/",
        path_specified=True,
        secure=True,
        expires=expires,
        discard=False,
        comment=None,
        comment_url=None,
        rest={"HttpOnly": None},
        rfc2109=False,
    )


def _merge_success_url_cookies(
    jar: http.cookiejar.MozillaCookieJar,
    success_url: str,
) -> None:
    parsed = urllib.parse.urlparse(success_url)
    values = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    expires_value = (values.get("Expires") or [None])[0]
    try:
        expires = int(expires_value) if expires_value else None
    except ValueError:
        expires = None
    for name in LOGIN_COOKIE_NAMES:
        items = values.get(name)
        if items:
            jar.set_cookie(
                _cookie_from_query(name, items[0], expires=expires)
            )


def _verify_and_publish_cookie_jar(
    jar: http.cookiejar.MozillaCookieJar,
    cookie_file: Path,
) -> dict[str, Any]:
    """Verify a newly received Cookie before atomically replacing the old one."""
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = cookie_file.with_name(
        f".{cookie_file.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    try:
        jar.save(
            filename=str(temporary_file),
            ignore_discard=True,
            ignore_expires=True,
        )
        status = verify_login(temporary_file)
        if not status["logged_in"]:
            raise BilibiliError("扫码成功但登录状态校验失败")
        os.replace(temporary_file, cookie_file)
        return status
    finally:
        try:
            temporary_file.unlink(missing_ok=True)
        except OSError:
            # The verified file has already been atomically published, or the
            # next login will overwrite a stale temporary file.  Do not hide a
            # successful login merely because best-effort cleanup failed.
            pass


def poll_qr_login_once(
    *,
    pending_file: Path,
    pending_cookie_file: Path,
    cookie_file: Path,
    qr_file: Path | None = None,
) -> dict[str, Any]:
    """Poll a Bilibili QR login once without blocking a web request thread.

    The result intentionally contains only a coarse state, a display message
    and, after success, non-secret account status.  It never exposes the QR
    key, login URL, redirect URL or any Cookie value.
    """
    if not pending_file.exists():
        raise BilibiliError("没有待确认的二维码，请先生成新的二维码")
    try:
        pending = json.loads(pending_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BilibiliError("待登录二维码文件无效，请重新生成") from exc
    qrcode_key = str(pending.get("qrcode_key") or "")
    if not qrcode_key:
        raise BilibiliError("待登录文件缺少 qrcode_key")

    opener, jar = build_url_opener(
        pending_cookie_file if pending_cookie_file.exists() else None
    )
    query = urllib.parse.urlencode({"qrcode_key": qrcode_key})
    payload = _read_json(opener, f"{QR_POLL_API}?{query}")
    data = payload.get("data") or {}
    try:
        status = int(data.get("code", -1))
    except (TypeError, ValueError):
        status = -1

    if status == 0:
        success_url = str(data.get("url") or "")
        if success_url:
            _merge_success_url_cookies(jar, success_url)
        try:
            login = _verify_and_publish_cookie_jar(jar, cookie_file)
        finally:
            # A successful QR is single-use.  Keeping its key or the image on
            # disk would only leave an unnecessary credential behind.
            clear_pending_qr_login(
                pending_file=pending_file,
                pending_cookie_file=pending_cookie_file,
                qr_file=qr_file,
            )
        return {
            "state": "success",
            "message": "登录成功，后续导入会使用该账号有权访问的档位。",
            "login": login,
        }

    if status == 86038:
        clear_pending_qr_login(
            pending_file=pending_file,
            pending_cookie_file=pending_cookie_file,
            qr_file=qr_file,
        )
        return {
            "state": "expired",
            "message": POLL_MESSAGES[status],
        }

    return {
        "state": POLL_STATES.get(status, "waiting"),
        "message": POLL_MESSAGES.get(status, f"登录状态：{status}"),
    }


def poll_qr_login(
    *,
    pending_file: Path,
    pending_cookie_file: Path,
    cookie_file: Path,
    qr_file: Path | None = None,
    timeout_seconds: float = 180.0,
    interval_seconds: float = 2.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_state = ""
    while time.monotonic() < deadline:
        result = poll_qr_login_once(
            pending_file=pending_file,
            pending_cookie_file=pending_cookie_file,
            cookie_file=cookie_file,
            qr_file=qr_file,
        )
        state = str(result["state"])
        if state != last_state:
            print(result["message"], flush=True)
            last_state = state
        if state == "success":
            return dict(result["login"])
        if state == "expired":
            raise BilibiliError("二维码已过期，请重新生成")
        time.sleep(interval_seconds)
    raise BilibiliError("等待扫码确认超时，请重新运行 login --poll")


def verify_login(cookie_file: Path) -> dict[str, Any]:
    if not cookie_file.exists():
        return {
            "logged_in": False,
            "username": "",
            "mid": 0,
            "vip_status": 0,
            "vip_type": 0,
        }
    opener, _ = build_url_opener(cookie_file)
    payload = _read_json(opener, NAV_API)
    data = payload.get("data") or {}
    return {
        "logged_in": bool(data.get("isLogin")),
        "username": str(data.get("uname") or ""),
        "mid": int(data.get("mid") or 0),
        "vip_status": int(data.get("vipStatus") or 0),
        "vip_type": int(data.get("vipType") or 0),
    }
