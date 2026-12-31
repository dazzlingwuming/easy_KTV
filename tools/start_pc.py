"""Start the PC version by double-click. Creates its own environment once."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PACKAGES = ("qrcode[pil]>=8.0", "imageio-ffmpeg>=0.6.0")
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"


def ready() -> bool:
    check = [str(PYTHON), "-c", "import qrcode, PIL, imageio_ffmpeg"]
    return PYTHON.is_file() and subprocess.run(check, capture_output=True).returncode == 0


def prepare() -> None:
    print("第一次启动，正在准备运行环境，大约一两分钟……", flush=True)
    if not PYTHON.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(ROOT / ".venv")], check=True)
    pip = [str(PYTHON), "-m", "pip", "install", "--disable-pip-version-check", "-q"]
    subprocess.run([*pip, "-i", MIRROR, *PACKAGES], check=True)


def main() -> int:
    if sys.version_info < (3, 11):
        print("需要 Python 3.11 或更高版本，请先安装新版 Python。")
        return 1
    try:
        if not ready():
            prepare()
    except (OSError, subprocess.CalledProcessError):
        print("运行环境没有准备好，请检查网络后重新双击启动。")
        return 1
    print(
        "\n声屿 KTV 正在启动，浏览器会自动打开。\n"
        "手机点歌：手机连同一个 Wi-Fi，扫页面上的二维码。\n"
        "如果弹出防火墙提示，请允许「专用网络」。\n"
        "唱完后关掉这个窗口即可退出。\n",
        flush=True,
    )
    options = sys.argv[1:] or ["--lan", "--open"]
    return subprocess.run([str(PYTHON), "-m", "ktv_lab", "serve", *options], cwd=ROOT).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0) from None
