"""Hard guardrail: no personal data in the repository (docs/RULES.md, rule 12).

    python scripts/privacy_check.py                    every tracked file, as staged in the git index
    python scripts/privacy_check.py --commits A..B     also the messages of these commits
    python scripts/privacy_check.py --message FILE     only this commit message (commit-msg hook)
    python scripts/privacy_check.py approve FILE...    record pictures you have looked at, at full size

Text is searched for e-mail addresses, home folders, LAN addresses, MAC addresses, player tags, phone
serials and secrets. A picture cannot be searched, so each one (and any other binary file) must be listed
with its SHA-256 in privacy/reviewed-images.txt: a new or changed picture fails until somebody has looked
at it and approved exactly those bytes. Pictures with metadata (EXIF, PNG text) are refused.

Words only you know to be private (your player, clan or real name) go one per line in
.git/private-words. That file is never committed; the hooks on your machine check it. A finding never
prints the value itself, because CI logs are public. There is no switch to ignore a finding.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

MANIFEST = "privacy/reviewed-images.txt"
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".tif", ".tiff"}
FORBIDDEN = {".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".db", ".sqlite", ".sqlite3",
             ".log", ".apk", ".zip", ".mp4", ".mkv", ".h264"}
PRIVATE_NOTES = ("docs/handoff/", "docs/research/", "docs/HANDOVER.md", "captures/")

RULES: list[tuple[str, re.Pattern[str], re.Pattern[str] | None]] = [  # name, finds, placeholders allowed
    ("e-mail address", re.compile(r"[\w.+-]+(?:\[bot\])?@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"),
     re.compile(r".*@(?:users\.noreply\.github\.com|(?:[\w-]+\.)*example\.(?:com|org|net))"
                r"|(?:git|noreply|support)@github\.com")),
    ("home folder", re.compile(r"(?:/home/|/Users/|[A-Za-z]:\\{1,2}Users\\{1,2})[A-Za-z0-9][\w.-]*"),
     re.compile(r".*[/\\](?:alice|bob|user|runner|Public)")),
    ("LAN address", re.compile(r"(?<![\d.])(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))"
                               r"\.\d{1,3}\.\d{1,3}(?![\d.])"),
     re.compile(r"192\.168\.1\.\d+|10\.0\.0\.\d+|10\.0\.2\.\d+")),
    ("MAC address", re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b"), re.compile(r"(?:00:){5}00")),
    ("player or clan tag", re.compile(r"#(?=[0289PYLQGRJCUV]*[PYLQGRJUV])[0289PYLQGRJCUV]{7,10}\b"),
     re.compile(r"#2PQ8Y0L")),
    ("phone serial", re.compile(r"\bZ[DY]\d{2}[0-9A-Z]{6}\b|\bR[0-9][0-9A-Z]{9}\b|\badb-[0-9A-Z]{8,}(?=-)"),
     re.compile(r"adb-(?:AB12CD34EF|R5CT30XYZ)")),
    ("secret", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{30,}|\bAKIA[0-9A-Z]{16}\b"
                          r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\beyJ[\w-]{15,}\.[\w-]{15,}\.[\w-]{10,}"
                          r"|\b\d{8,10}:AA[\w-]{33}\b|discord(?:app)?\.com/api/webhooks/\d{15,}/[\w-]{40,}"),
     None),
]


def git(*args: str, root: Path | None = None, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=root, input=data, check=True, capture_output=True).stdout


def private_words(root: Path) -> list[str]:
    """This machine's own private words: .git/private-words, the login name and the git e-mail address."""
    common = Path(git("rev-parse", "--git-common-dir", root=root).decode().strip())
    path = (root / common) / "private-words"
    words = path.read_text("utf-8").splitlines() if path.exists() else []
    words = [w.strip() for w in words if w.strip() and not w.startswith("#")]
    email = subprocess.run(["git", "config", "user.email"], cwd=root, capture_output=True, text=True)
    email = email.stdout.strip()
    if email and not email.endswith("@users.noreply.github.com"):
        words.append(email)
    try:
        login = getpass.getuser()
    except (OSError, KeyError):
        login = ""
    if len(login) >= 6 and login not in {"runner", "ubuntu", "vscode"}:
        words.append(login)
    return words


def check_text(text: str, words: list[str] = ()) -> list[tuple[int, str]]:
    """(line number, what was found) for each finding. The value itself is left out on purpose."""
    private = [re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.IGNORECASE) for w in words]
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for name, finds, allowed in RULES:
            if any(not (allowed and allowed.fullmatch(m.group())) for m in finds.finditer(line)):
                out.append((n, name))
        if any(p.search(line) for p in private):
            out.append((n, "private word"))
    return out


def has_metadata(data: bytes) -> bool:
    """EXIF, XMP, comments or PNG text: places where a camera or editor stores names, dates and locations."""
    if data.startswith(b"\x89PNG"):
        pos = 8
        while pos + 8 <= len(data):
            size, kind = int.from_bytes(data[pos:pos + 4]), data[pos + 4:pos + 8]
            if kind in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
                return True
            pos += size + 12
        return False
    if data.startswith(b"\xff\xd8"):
        pos = 2
        while pos + 4 <= len(data) and data[pos] == 0xFF and data[pos + 1] != 0xDA:
            if data[pos + 1] in (0xE1, 0xED, 0xFE):
                return True
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4])
        return False
    return data.startswith(b"RIFF") and (b"EXIF" in data or b"XMP " in data)


def is_binary(path: str, data: bytes) -> bool:
    return PurePosixPath(path).suffix.lower() in IMAGES or b"\0" in data


def parse_manifest(text: str) -> dict[str, str]:
    rows = (line.split("  ", 1) for line in text.splitlines() if line and not line.startswith("#"))
    return {path: digest for digest, path in rows}


def index_files(root: Path) -> dict[str, bytes]:
    """Every tracked file with its staged content: what the next commit will hold."""
    entries = []
    for row in git("ls-files", "-s", "-z", root=root).decode().split("\0"):
        if row and not row.startswith("160000"):  # not a submodule
            meta, path = row.split("\t", 1)
            entries.append((path, meta.split()[1]))
    raw = git("cat-file", "--batch", root=root, data="".join(f"{sha}\n" for _, sha in entries).encode())
    files, pos = {}, 0
    for path, _ in entries:
        end = raw.index(b"\n", pos)
        size = int(raw[pos:end].split()[2])
        files[path] = raw[end + 1:end + 1 + size]
        pos = end + size + 2
    return files


def check_files(files: dict[str, bytes], words: list[str] = ()) -> list[str]:
    reviewed = parse_manifest(files.get(MANIFEST, b"").decode("utf-8"))
    out = []
    for path, data in files.items():
        name = PurePosixPath(path)
        if name.suffix.lower() in FORBIDDEN or name.name.startswith(".env") or path.startswith(PRIVATE_NOTES):
            out.append(f"{path}: this kind of file never belongs in the repository")
        out += [f"{path}: {what} in the file name" for _, what in check_text(path, words)]
        if not is_binary(path, data):
            out += [f"{path}:{n}: {what}" for n, what in check_text(data.decode("utf-8", "replace"), words)]
            continue
        if has_metadata(data):
            out.append(f"{path}: picture carries metadata (EXIF or text); save it again without")
        if reviewed.get(path) != hashlib.sha256(data).hexdigest():
            out.append(f"{path}: picture not reviewed; look at it at full size, blur every name (scripts/"
                       f"anonymize_fixtures.py), then: python scripts/privacy_check.py approve {path}")
    out += [f"{p}: listed in {MANIFEST} but not in the repository" for p in reviewed if p not in files]
    return out


def approve(root: Path, names: list[str]) -> int:
    manifest = root / MANIFEST
    text = manifest.read_text("utf-8") if manifest.exists() else ""
    head = [line for line in text.splitlines() if line.startswith("#")]
    rows = {p: d for p, d in parse_manifest(text).items() if (root / p).exists()}
    for name in names:
        path = Path(name).resolve()
        data = path.read_bytes()
        if has_metadata(data):
            print(f"{name}: carries metadata (EXIF or text); save it again without")
            return 1
        rows[path.relative_to(root.resolve()).as_posix()] = hashlib.sha256(data).hexdigest()
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text("\n".join(head + [f"{d}  {p}" for p, d in sorted(rows.items())]) + "\n", "utf-8")
    print(f"approved {len(names)}; now: git add {MANIFEST}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(git("rev-parse", "--show-toplevel").decode().strip())
    if argv[:1] == ["approve"]:
        if len(argv) < 2:
            print("approve needs the pictures you looked at")
            return 2
        return approve(root, argv[1:])
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--commits", metavar="A..B")
    p.add_argument("--message", type=Path, metavar="FILE")
    a = p.parse_args(argv)
    words = private_words(root)
    if a.message:
        text = a.message.read_text("utf-8").split("------------------------ >8 ---")[0]  # git's scissors line
        found = [f"commit message:{n}: {what}" for n, what in check_text(text, words)]
    else:
        found = check_files(index_files(root), words)
        if a.commits:
            for row in git("log", "--format=%h%x01%B%x00", a.commits, root=root).decode().split("\0"):
                sha, _, body = row.strip().partition("\x01")
                found += [f"commit {sha} message:{n}: {what}" for n, what in check_text(body, words)]
    for line in found:
        print(line)
    if found:
        print(f"\nprivacy check FAILED: {len(found)} finding(s). Remove the data; see docs/RULES.md rule 12.")
        return 1
    print("privacy check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
