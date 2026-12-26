"""App icon: visible on dark taskbars, complete .ico for the exe, same name as the .desktop file."""

import os
import struct
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_icon_files(qapp, tmp_path):
    from PySide6.QtGui import QImage

    from cob.ui.app_icon import SIZES, write_files

    write_files(tmp_path)
    ico = (tmp_path / "clash-of-bots.ico").read_bytes()
    assert struct.unpack_from("<HHH", ico) == (0, 1, len(SIZES))
    for k, size in enumerate(SIZES):
        length, offset = struct.unpack_from("<II", ico, 6 + 16 * k + 8)
        png = ico[offset:offset + length]
        assert png == (tmp_path / f"{size}.png").read_bytes()
        img = QImage.fromData(png)
        assert img.width() == size
        # light tile beside the shield, teal head in the middle
        assert img.pixelColor(size // 2, size // 32).lightness() > 200
        assert img.pixelColor(size // 2, round(size * 0.43)).lightness() < 130


def test_window_belongs_to_the_menu_entry(qapp):
    from PySide6.QtGui import QGuiApplication

    from cob.ui.app_icon import APP_ID, SIZES, identify_app

    identify_app()
    assert QGuiApplication.desktopFileName() == APP_ID
    entry = (ROOT / "packaging" / "linux" / f"{APP_ID}.desktop").read_text("utf-8")
    assert f"Icon={APP_ID}\n" in entry
    packed = (ROOT / "packaging" / "linux" / "nfpm.yaml").read_text("utf-8")
    assert all(f"hicolor/{s}x{s}/apps/{APP_ID}.png" in packed for s in SIZES)
