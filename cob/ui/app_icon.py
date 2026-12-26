"""The app icon: assets/logo.svg on a light tile, so it shows on dark and light taskbars alike.

The window and tray use it at runtime. The builds write it to files for the menu entry (Linux) and the
exe (Windows): `python -m cob.ui.app_icon <folder>`."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from cob.core.paths import app_root

APP_ID = "clash-of-bots"  # name of the .desktop file and its icon
SIZES = (16, 24, 32, 48, 64, 128, 256)
TILE = QColor("#F0FDFA")


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(TILE)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.2, size * 0.2)
    pad = size * 0.02
    QSvgRenderer(str(app_root() / "assets" / "logo.svg")).render(
        p, QRectF(pad, pad, size - 2 * pad, size - 2 * pad))
    p.end()
    return img


def app_icon() -> QIcon:
    icon = QIcon()
    for size in SIZES:
        icon.addPixmap(QPixmap.fromImage(draw(size)))
    return icon


def _png(size: int) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert draw(size).save(buf, "PNG")
    return bytes(buf.data().data())


def write_files(folder: Path) -> None:
    """<folder>/<size>.png for each size and clash-of-bots.ico with all of them."""
    folder.mkdir(parents=True, exist_ok=True)
    pngs = [_png(size) for size in SIZES]
    header, offset = struct.pack("<HHH", 0, 1, len(SIZES)), 6 + 16 * len(SIZES)
    for size, png in zip(SIZES, pngs, strict=True):
        (folder / f"{size}.png").write_bytes(png)
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    (folder / f"{APP_ID}.ico").write_bytes(header + b"".join(pngs))


def identify_app() -> None:
    """Tell the desktop which app the windows belong to, before the first one opens.

    Linux (Wayland) looks the icon up through the .desktop file of this name. Windows groups the
    taskbar button under this ID and shows the window's icon on it."""
    QGuiApplication.setDesktopFileName(APP_ID)
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClashTools.ClashOfBots")


if __name__ == "__main__":
    app = QGuiApplication(["app_icon", "-platform", "offscreen"])
    write_files(Path(sys.argv[1]))
