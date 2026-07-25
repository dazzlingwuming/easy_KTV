from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .auth import poll_qr_login, start_qr_login, verify_login
from .bilibili import (
    BilibiliError,
    VideoResource,
    choose_audio,
    choose_video,
    download_audio,
    download_video,
    resolve_video,
)
from .separation import default_assets_root, separate_media
from .webapp import serve_web


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PRIVATE_DIR = PROJECT_ROOT / ".private"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
DEFAULT_COOKIE_FILE = PRIVATE_DIR / "bilibili.cookies.txt"
DEFAULT_PENDING_FILE = PRIVATE_DIR / "bilibili-login.json"
DEFAULT_PENDING_COOKIE_FILE = PRIVATE_DIR / "bilibili-login.cookies.txt"
DEFAULT_QR_FILE = PRIVATE_DIR / "bilibili-login-qr.png"


def _cookie_file_for(args: argparse.Namespace) -> Path | None:
    if getattr(args, "anonymous", False):
        return None
    cookie_file = getattr(args, "cookie_file", DEFAULT_COOKIE_FILE)
    return cookie_file if cookie_file.exists() else None


def _safe_name(value: str, limit: int = 56) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or "audio")[:limit]


def _print_resource(resource: VideoResource) -> None:
    print(f"BVID:    {resource.bvid}")
    print(f"CID:     {resource.cid}")
    print(f"标题:    {resource.title}")
    print(f"UP主:    {resource.owner}")
    print(f"分P:     {resource.page}/{resource.pages}")
    print(f"时长:    {resource.duration:.1f} 秒")
    print("视频流:")
    for item in sorted(
        resource.video,
        key=lambda stream: (
            stream.height,
            stream.codec_family,
            stream.bandwidth,
        ),
        reverse=True,
    ):
        print(
            f"  id={item.id:<5} {item.width}x{item.height:<5} "
            f"{item.frame_rate:<8} {item.mbps:>5.2f} Mbps  "
            f"{item.codec_family:<5} {item.host}"
        )
    print("音频流:")
    for item in sorted(
        resource.audio,
        key=lambda stream: (stream.kind, -stream.bandwidth, -stream.id),
    ):
        print(
            f"  id={item.id:<5} kind={item.kind:<7} "
            f"{item.kbps:>6.1f} kbps  {item.codecs:<12} "
            f"{item.mime_type:<12} {item.host}"
        )


def _print_result(result) -> None:
    print(f"\nKTV 音轨已生成：{result.original.parent}")
    print(f"  原唱：{result.original.name}")
    print(f"  伴奏：{result.accompaniment.name}")
    print(f"  人声：{result.vocals.name}")
    print(f"  清单：{result.manifest.name}")
    print(
        f"  时长 {result.audio.duration_seconds:.1f} 秒，"
        f"{result.chunks} 块，总耗时 {result.elapsed_seconds:.2f} 秒，"
        f"RTF {result.real_time_factor:.4f}"
    )


def command_inspect(args: argparse.Namespace) -> int:
    cookie_file = _cookie_file_for(args)
    resource = resolve_video(
        args.source,
        page=args.page,
        cookie_file=cookie_file,
    )
    print(f"认证:    {'本地登录' if cookie_file else '匿名'}")
    _print_resource(resource)
    if args.json:
        print(json.dumps(resource.public_dict(), ensure_ascii=False, indent=2))
    return 0


def command_separate(args: argparse.Namespace) -> int:
    source = args.input.resolve()
    output_dir = (
        args.out.resolve()
        if args.out
        else (OUTPUTS_DIR / _safe_name(source.stem)).resolve()
    )
    result = separate_media(
        source,
        output_dir,
        assets_root=args.assets_dir,
        threads=args.threads,
        chunk_seconds=args.chunk_seconds,
        overlap_seconds=args.overlap_seconds,
        source_metadata={
            "type": "local",
            "input_name": source.name,
        },
    )
    _print_result(result)
    return 0


def command_prepare(args: argparse.Namespace) -> int:
    if args.video_id is not None and not args.with_video:
        raise ValueError("--video-id 需要同时使用 --with-video")
    cookie_file = _cookie_file_for(args)
    resource = resolve_video(
        args.source,
        page=args.page,
        cookie_file=cookie_file,
    )
    print(f"认证:    {'本地登录' if cookie_file else '匿名'}")
    _print_resource(resource)
    stream = choose_audio(resource.audio, audio_id=args.audio_id)
    print(
        f"选用: id={stream.id}, {stream.kind}, "
        f"{stream.kbps:.1f} kbps, {stream.codecs}"
    )

    output_dir = (
        args.out.resolve()
        if args.out
        else (
            OUTPUTS_DIR
            / f"{resource.bvid}_{_safe_name(resource.title)}"
        ).resolve()
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    source_audio = output_dir / f"source_audio_{stream.id}.m4s"
    print(f"下载到 {source_audio} ...", flush=True)
    download_audio(stream, source_audio, cookie_file=cookie_file)

    selected_video = None
    source_video = None
    if args.with_video:
        selected_video = choose_video(
            resource.video,
            video_id=args.video_id,
            max_height=args.max_video_height,
        )
        print(
            f"选用视频: id={selected_video.id}, "
            f"{selected_video.width}x{selected_video.height}, "
            f"{selected_video.codec_family}, "
            f"{selected_video.mbps:.2f} Mbps"
        )
        source_video = (
            output_dir
            / (
                f"source_video_{selected_video.id}_"
                f"{selected_video.codec_family}.m4s"
            )
        )
        print(f"下载到 {source_video} ...", flush=True)
        download_video(
            selected_video,
            source_video,
            cookie_file=cookie_file,
        )

    source_metadata: dict[str, object] = {
        "type": "bilibili",
        **resource.public_dict(),
        "selected_audio": stream.public_dict(),
        "cached_audio": source_audio.name,
        "authenticated": cookie_file is not None,
    }
    if selected_video is not None and source_video is not None:
        source_metadata["selected_video"] = selected_video.public_dict()
        source_metadata["cached_video"] = source_video.name
    result = separate_media(
        source_audio,
        output_dir,
        assets_root=args.assets_dir,
        threads=args.threads,
        chunk_seconds=args.chunk_seconds,
        overlap_seconds=args.overlap_seconds,
        source_metadata=source_metadata,
    )
    _print_result(result)
    return 0


def command_login(args: argparse.Namespace) -> int:
    if args.status:
        status = verify_login(args.cookie_file)
        if not status["logged_in"]:
            print("当前没有有效的 Bilibili 登录。")
            return 1
        vip = "是" if status["vip_status"] else "否"
        print(f"已登录：{status['username']}（MID {status['mid']}）")
        print(f"大会员有效：{vip}；vipType={status['vip_type']}")
        return 0

    if args.poll:
        status = poll_qr_login(
            pending_file=args.pending_file,
            pending_cookie_file=args.pending_cookie_file,
            cookie_file=args.cookie_file,
            qr_file=args.qr_file,
            timeout_seconds=args.timeout,
        )
        if not status["logged_in"]:
            raise BilibiliError("扫码成功但登录状态校验失败")
        vip = "是" if status["vip_status"] else "否"
        print(f"登录成功：{status['username']}（MID {status['mid']}）")
        print(f"大会员有效：{vip}；vipType={status['vip_type']}")
        print(f"Cookie 已仅保存到本地：{args.cookie_file.resolve()}")
        return 0

    qr_path = start_qr_login(
        pending_file=args.pending_file,
        pending_cookie_file=args.pending_cookie_file,
        qr_file=args.qr_file,
    )
    print(f"二维码已生成：{qr_path.resolve()}")
    print("请用哔哩哔哩 App 扫码确认，然后运行：ktv-lab login --poll")
    return 0


def command_serve(args: argparse.Namespace) -> int:
    serve_web(
        host="0.0.0.0" if args.lan else args.host,
        port=args.port,
        open_browser=args.open,
        public_host=args.public_host,
    )
    return 0


def _add_auth_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cookie-file",
        type=Path,
        default=DEFAULT_COOKIE_FILE,
        help="本地 Cookie 文件；默认 .private/bilibili.cookies.txt",
    )
    parser.add_argument(
        "--anonymous",
        action="store_true",
        help="忽略本地登录，强制匿名请求",
    )


def _add_separator_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--assets-dir",
        type=Path,
        default=default_assets_root(),
        help="sherpa-onnx 最小运行库与 Spleeter FP16 模型目录",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="CPU 推理线程数，默认最多 4",
    )
    parser.add_argument(
        "--chunk-seconds",
        type=float,
        default=11.0,
        help="分块长度，默认 11 秒",
    )
    parser.add_argument(
        "--overlap-seconds",
        type=float,
        default=2.0,
        help="相邻分块交叉淡化长度，默认 2 秒",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ktv-lab",
        description="Bilibili 取流与 CPU 轻量 KTV 音轨预处理",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare_parser = subparsers.add_parser(
        "prepare",
        help="从 Bilibili 选取最高档音频并生成 KTV 原唱/伴奏音轨",
    )
    prepare_parser.add_argument("source", help="BVID 或 Bilibili 视频 URL")
    prepare_parser.add_argument("--page", type=int, default=1, help="分 P，默认 1")
    prepare_parser.add_argument(
        "--audio-id",
        type=int,
        help="指定 DASH 音频 ID；默认自动选择最高档",
    )
    prepare_parser.add_argument(
        "--with-video",
        action="store_true",
        help="同时缓存选中的 Bilibili DASH 视频流",
    )
    prepare_parser.add_argument(
        "--video-id",
        type=int,
        help="指定 DASH 视频 ID；需要同时使用 --with-video",
    )
    prepare_parser.add_argument(
        "--max-video-height",
        type=int,
        default=1080,
        help="视频高度上限，默认 1080；同档优先 H.264",
    )
    prepare_parser.add_argument(
        "--out",
        type=Path,
        help="输出目录；默认 outputs/BVID_标题",
    )
    _add_auth_arguments(prepare_parser)
    _add_separator_arguments(prepare_parser)
    prepare_parser.set_defaults(handler=command_prepare)

    separate_parser = subparsers.add_parser(
        "separate",
        help="将本地音频或视频生成为严格等长的 KTV 音轨",
    )
    separate_parser.add_argument("input", type=Path, help="本地媒体文件")
    separate_parser.add_argument(
        "--out",
        type=Path,
        help="输出目录；默认 outputs/输入文件名",
    )
    _add_separator_arguments(separate_parser)
    separate_parser.set_defaults(handler=command_separate)

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="列出 Bilibili 视频的 DASH 音频表示",
    )
    inspect_parser.add_argument("source", help="BVID 或 Bilibili 视频 URL")
    inspect_parser.add_argument("--page", type=int, default=1, help="分 P，默认 1")
    inspect_parser.add_argument(
        "--json",
        action="store_true",
        help="同时输出 JSON",
    )
    _add_auth_arguments(inspect_parser)
    inspect_parser.set_defaults(handler=command_inspect)

    login_parser = subparsers.add_parser(
        "login",
        help="通过哔哩哔哩 App 扫码登录，本地保存 Cookie",
    )
    action = login_parser.add_mutually_exclusive_group()
    action.add_argument(
        "--poll",
        action="store_true",
        help="扫码后等待手机确认",
    )
    action.add_argument(
        "--status",
        action="store_true",
        help="检查当前本地登录状态",
    )
    login_parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="等待扫码确认秒数，默认 180",
    )
    login_parser.add_argument(
        "--cookie-file",
        type=Path,
        default=DEFAULT_COOKIE_FILE,
    )
    login_parser.add_argument(
        "--pending-file",
        type=Path,
        default=DEFAULT_PENDING_FILE,
    )
    login_parser.add_argument(
        "--pending-cookie-file",
        type=Path,
        default=DEFAULT_PENDING_COOKIE_FILE,
    )
    login_parser.add_argument(
        "--qr-file",
        type=Path,
        default=DEFAULT_QR_FILE,
    )
    login_parser.set_defaults(handler=command_login)

    serve_parser = subparsers.add_parser(
        "serve",
        help="启动声屿 KTV 的本地界面与原型 API",
    )
    network_parser = serve_parser.add_mutually_exclusive_group()
    network_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="监听地址；局域网访问可使用 0.0.0.0",
    )
    network_parser.add_argument(
        "--lan",
        action="store_true",
        help="允许同一 Wi-Fi 的手机扫码点歌（等同于 --host 0.0.0.0）",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="监听端口，默认 8765",
    )
    serve_parser.add_argument(
        "--public-host",
        default="",
        help="二维码使用的局域网主机/IP；多网卡时可手动指定",
    )
    serve_parser.add_argument(
        "--open",
        action="store_true",
        help="启动后使用系统默认浏览器打开",
    )
    serve_parser.set_defaults(handler=command_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except (BilibiliError, OSError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
