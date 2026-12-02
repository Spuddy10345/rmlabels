"""Vendored browser libraries must match the hashes recorded in VENDOR.md."""

import hashlib
import re
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent.parent / "rmlabels" / "web" / "static" / "vendor"
VENDOR_MD = VENDOR_DIR / "VENDOR.md"

ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|(.*)$", re.MULTILINE)
SHA_RE = re.compile(r"\b[0-9a-f]{64}\b")


def _rows():
    text = VENDOR_MD.read_text(encoding="utf-8")
    for match in ROW_RE.finditer(text):
        yield match.group(1), match.group(2)


def test_vendored_files_match_vendor_md():
    rows = list(_rows())
    assert rows, "VENDOR.md has no `file` table rows"
    for name, rest in rows:
        path = VENDOR_DIR / name
        assert path.is_file(), f"{name} listed in VENDOR.md but missing"
        shas = SHA_RE.findall(rest)
        assert len(shas) == 1, f"{name}: expected exactly one SHA-256 on its row"
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual == shas[0], f"{name}: sha256 {actual} != recorded {shas[0]}"
