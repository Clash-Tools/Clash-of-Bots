"""The privacy guardrail (docs/RULES.md, rule 12). Fake values are put together at run time, so that this
file passes the check itself."""

import hashlib
import importlib.util
from pathlib import Path

import cv2
import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "privacy_check.py"
spec = importlib.util.spec_from_file_location("privacy_check", SCRIPT)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)

PNG = cv2.imencode(".png", np.zeros((4, 4, 3), np.uint8))[1].tobytes()
JPG = cv2.imencode(".jpg", np.zeros((4, 4, 3), np.uint8))[1].tobytes()


def manifest(**files: bytes) -> bytes:
    return "".join(f"{hashlib.sha256(d).hexdigest()}  {p}\n" for p, d in files.items()).encode()


@pytest.mark.parametrize("text, what", [
    ("mail me: jane.doe" + "@" + "mailbox.org", "e-mail address"),
    ("open /home/" + "jane/notes", "home folder"),
    ("C:\\Users\\" + "jane", "home folder"),
    ("phone at 192.168." + "0.17:5555", "LAN address"),
    ("aa:bb:cc:" + "dd:ee:01", "MAC address"),
    ("tag #" + "8QYL2PV0R", "player or clan tag"),
    ("serial ZY" + "22ABCDEF", "phone serial"),
    ("token ghp_" + "a1" * 18, "secret"),
    ("-----BEGIN " + "PRIVATE KEY-----", "secret"),
])
def test_personal_data_in_text_is_found(text, what):
    assert pc.check_text("fine\n" + text) == [(2, what)]


@pytest.mark.parametrize("text", [
    "192.168.1.5:5555", "/home/alice/.local", "clash-tools@users.noreply.github.com", "#2PQ8Y0L", "#000000",
    "version 6.11.2.0", "AB12CD34EF",
])
def test_placeholders_pass(text):
    assert pc.check_text(text) == []


def test_private_words_are_whole_words_in_any_case_and_never_printed():
    assert pc.check_text("Clan NORTH STARS won\nnorthern starships", ["North Stars"]) == [(1, "private word")]
    found = pc.check_files({"a.txt": b"the North Stars clan"}, ["North Stars"])
    assert found == ["a.txt:1: private word"]


def test_picture_needs_a_review_of_exactly_these_bytes():
    assert "not reviewed" in pc.check_files({"a.png": PNG})[0]
    assert pc.check_files({"a.png": PNG, pc.MANIFEST: manifest(**{"a.png": PNG})}) == []
    changed = pc.check_files({"a.png": PNG + b"x", pc.MANIFEST: manifest(**{"a.png": PNG})})
    assert len(changed) == 1 and "not reviewed" in changed[0]
    assert "not in the repository" in pc.check_files({pc.MANIFEST: manifest(**{"a.png": PNG})})[0]


def test_metadata_and_file_kinds():
    assert not pc.has_metadata(PNG) and not pc.has_metadata(JPG)
    assert pc.has_metadata(PNG[:33] + (4).to_bytes(4) + b"tEXtabcd" + b"\0" * 4 + PNG[33:])
    assert pc.has_metadata(JPG[:2] + b"\xff\xe1\x00\x04ab" + JPG[2:])
    for name in ("run.log", "app.apk", ".env", "docs/HANDOVER.md"):
        assert "never belongs" in pc.check_files({name: b"x"})[0]


def test_the_repository_itself_is_clean():
    root = SCRIPT.parents[1]
    if not (root / ".git").exists():
        pytest.skip("not a git checkout")
    assert pc.check_files(pc.index_files(root)) == []
