"""Trusted structural verifier. Never import or execute worker output."""

import ast
import json
import re
from pathlib import Path


def verify(folder):
    files = list(folder.iterdir())
    if not 1 <= len(files) <= 16:
        raise ValueError
    for p in files:
        if (
            p.is_symlink()
            or not p.is_file()
            or p.stat().st_size > 512000
            or not re.fullmatch(
                r"[a-zA-Z_][a-zA-Z0-9_-]{0,62}\.(py|md|json|txt)", p.name
            )
        ):
            raise ValueError
        data = p.read_text(encoding="utf8")
        if not data.strip() or "\x00" in data:
            raise ValueError
        if p.suffix == ".py":
            ast.parse(data)
            compile(data, p.name, "exec")
        if p.suffix == ".json":
            json.loads(data)


if __name__ == "__main__":
    verify(Path("output"))
