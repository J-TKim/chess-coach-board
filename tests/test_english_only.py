"""The app ships in English except for the six piece names in Line vision.
A user's own notes may be in any language and live in the data folder."""
from __future__ import annotations

import os
import re

from server import config

HANGUL_BLOCKS = (
    (0x1100, 0x11FF), (0x3130, 0x318F), (0xA960, 0xA97F), (0xAC00, 0xD7AF), (0xD7B0, 0xD7FF), (0xFFA0, 0xFFDC),
)
HANGUL = re.compile("[" + "".join(f"{chr(low)}-{chr(high)}" for low, high in HANGUL_BLOCKS) + "]")


def _hangul_lines(root: str) -> list[str]:
    hits = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    lines = fh.read().splitlines()
            except (UnicodeDecodeError, OSError):
                continue  # binary data (puzzle shards, icons) has no text to check
            for n, line in enumerate(lines, start=1):
                if not HANGUL.search(line):
                    continue
                if (path == os.path.join(config.PROJECT_ROOT, "server", "core", "puzzle_lines.py")
                        and line == 'PIECES = ("", "폰", "나이트", "비숍", "룩", "퀸", "킹")'):
                    continue
                hits.append(f"{path}:{n}")
    return hits


def test_no_hangul_in_server_or_frontend():
    for top in ("server", "frontend"):
        assert _hangul_lines(os.path.join(config.PROJECT_ROOT, top)) == []


def test_the_check_finds_hangul_in_text_and_skips_binary_files(tmp_path):
    (tmp_path / "strings.py").write_text(f'LABEL = "{chr(0xD55C)}"\nOK = "chess"\n', encoding="utf-8")
    (tmp_path / "shard.gz").write_bytes(b"\x1f\x8b\x08\x00\xff\xfe")
    assert _hangul_lines(str(tmp_path)) == [f"{tmp_path / 'strings.py'}:1"]
