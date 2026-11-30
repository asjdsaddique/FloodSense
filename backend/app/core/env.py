"""Reads settings from a .env file so you never have to export variables by hand. No extra package needed.
Looks for backend/.env first, then the project-root .env. Real environment variables (Render, Docker, your shell) always win."""
import os
from pathlib import Path


def _parse(line: str):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    k, v = line.split("=", 1)
    k, v = k.strip(), v.strip()
    if v and v[0] in "\"'" and v.find(v[0], 1) > 0:          # quoted value: keep everything inside the quotes
        q = v[0]; v = v[1:v.find(q, 1)]
    else:                                                # unquoted: drop a trailing  # comment
        v = v.split(" #", 1)[0].strip()
    return k, v


def load() -> list:
    loaded = []
    here = Path(__file__).resolve().parents[2]   # backend/
    for p in (here / ".env", here.parent / ".env"):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                kv = _parse(line)
                if kv and kv[1] != "" and kv[0] not in os.environ:
                    os.environ[kv[0]] = kv[1]
            loaded.append(str(p))
    return loaded


LOADED = load()
