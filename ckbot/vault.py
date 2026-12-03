"""Segredos do ckbot (senha do OpenCode, token do Claude, token do GitHub).

ponytail: arquivo JSON com permissão 0600; trocar pelo chaveiro do sistema quando o bot rodar
em máquina compartilhada. Nunca imprimir um valor daqui.
"""

from __future__ import annotations

import json
import os

from .config import CONFIG_DIR

VAULT_FILE = CONFIG_DIR / "secrets.json"


def _read() -> dict:
    if not VAULT_FILE.exists():
        return {}
    return json.loads(VAULT_FILE.read_text())


def get(name: str) -> str | None:
    return os.environ.get(name.upper()) or _read().get(name)


def put(name: str, value: str) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    data = _read()
    data[name] = value
    fd = os.open(VAULT_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle)
    os.chmod(VAULT_FILE, 0o600)


def mask(value: str | None) -> str:
    return "(vazio)" if not value else f"…{value[-4:]}"
