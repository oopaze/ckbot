"""Atualização por versão do ckbot e dos plugins, antes de todo comando.

- Repositório com tags `vX.Y.Z`: vai para a tag mais nova (é a "versão").
- Repositório sem tags (ex.: plugin que não versiona): segue a branch padrão (`pull --ff-only`).
- Clone com alteração local nunca é tocado: só avisa.
- Se o próprio ckbot mudou, o comando roda de novo com o código novo (`os.execv`).

Desligar: `CKBOT_NO_UPDATE=1` ou `"auto_update": false` no config.
Só funciona na instalação por clone (`pip install -e .`), que é a do README.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("ckbot")
ROOT = Path(__file__).resolve().parent.parent
TAG = re.compile(r"refs/tags/(v(\d+)\.(\d+)\.(\d+))$")


def _git(path: Path, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "", "timeout")


def latest_tag(path: Path) -> str | None:
    """Tag `vX.Y.Z` mais nova no remoto (por número, não por ordem alfabética)."""
    done = _git(path, "ls-remote", "--tags", "--refs", "origin", timeout=10)
    if done.returncode:
        return None
    found = [m for m in (TAG.search(line) for line in done.stdout.splitlines()) if m]
    if not found:
        return None
    return max(found, key=lambda m: tuple(int(g) for g in m.groups()[1:])).group(1)


def head(path: Path) -> str:
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def version(path: Path) -> str:
    """Tag do HEAD, ou o commit curto quando não está numa tag."""
    tag = _git(path, "describe", "--tags", "--exact-match", "HEAD").stdout.strip()
    return tag or head(path)[:7] or "?"


def update_repo(path: Path) -> bool:
    """Leva o clone para a versão mais nova. True se mudou."""
    if not (path / ".git").exists():
        return False
    name = "ckbot" if path == ROOT else path.name
    dirty = _git(path, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    before = head(path)
    tag = latest_tag(path)
    if tag:
        current = version(path)
        if current == tag:
            return False
        if dirty:
            notify(f"{name} tem versão nova ({current} → {tag}), mas o clone tem alteração local; não atualizei.")
            return False
        notify(f"{name}: versão nova {current} → {tag}. Atualizando…")
        if _git(path, "fetch", "-q", "--tags", "origin").returncode or \
                _git(path, "checkout", "-q", tag).returncode:
            notify(f"{name}: não consegui ir para {tag}; segue em {current}.")
            return False
    else:
        # sem tags: segue a branch padrão; só avisa quando há commit novo
        if _git(path, "fetch", "-q", "origin").returncode:
            return False
        behind = _git(path, "rev-list", "--count", "HEAD..@{u}").stdout.strip()
        if not behind or behind == "0":
            return False
        if dirty:
            notify(f"{name} tem {behind} commit(s) novo(s), mas o clone tem alteração local; não atualizei.")
            return False
        notify(f"{name}: {behind} commit(s) novo(s). Atualizando…")
        if _git(path, "merge", "--ff-only", "-q", "@{u}").returncode:
            notify(f"{name}: não consegui atualizar; segue em {version(path)}.")
            return False
    changed = head(path) != before
    if changed:
        notify(f"{name} atualizado para {version(path)}.")
    return changed


def notify(message: str) -> None:
    """Aviso de atualização: no terminal (stderr) e no log do serviço."""
    print(f"[ckbot] {message}", file=sys.stderr)
    log.info(message)


def enabled(data: dict) -> bool:
    return data.get("auto_update", True) and not os.environ.get("CKBOT_NO_UPDATE")


def ensure_latest(data: dict, plugin_paths: list[Path]) -> None:
    """Antes de qualquer comando: plugins e o próprio ckbot na versão mais nova."""
    if os.environ.pop("CKBOT_JUST_UPDATED", None) or not enabled(data):
        return
    for path in plugin_paths:
        update_repo(path)
    if update_repo(ROOT):
        notify("rodando o comando de novo com a versão nova.")
        restart()


def restart() -> None:
    """Troca o processo pelo mesmo comando com o código novo (sem checar de novo na partida)."""
    os.environ["CKBOT_JUST_UPDATED"] = "1"
    os.execv(sys.executable, [sys.executable, "-m", "ckbot.cli", *sys.argv[1:]])
