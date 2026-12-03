"""Limpeza de disco: worktrees do ckbot que ninguém usa mais e, com disco baixo, as cópias
abandonadas dos agentes (ex.: /tmp/opencode/*).

Regra única de segurança: só apaga cópia sem mudança local e com o commit já no GitHub. O resto
fica e vai para o log. Worktree apagada à toa não perde nada: o ckbot recria quando precisar.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import time
from pathlib import Path

IDLE_SECONDS = 3 * 3600  # cópia de agente mexida nas últimas 3 h está em uso
REBUILDS = ("node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".vite", ".next", "coverage")


def git(path, *args) -> tuple[int, str]:
    done = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)
    return done.returncode, done.stdout.strip()


def free_gb(path) -> float:
    return shutil.disk_usage(path).free / 1e9


def keep_reason(path) -> str | None:
    """Por que a cópia não pode sumir (None = pode)."""
    if git(path, "status", "--porcelain")[1]:
        return "mudança local"
    if not git(path, "branch", "-r", "--contains", "HEAD")[1]:
        return "commit fora do GitHub"
    return None


def process_dirs() -> set[str]:
    found = set()
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if pid.isdigit():
            try:
                found.add(os.path.realpath(os.readlink(f"/proc/{pid}/cwd")))
            except OSError:
                pass
    return found


def in_use(path, cwds: set[str]) -> bool:
    real = os.path.realpath(path)
    return any(c == real or c.startswith(real + os.sep) for c in cwds)


def newest_change(path) -> float:
    best = 0.0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in REBUILDS and d != ".git"]
        for name in files:
            try:
                best = max(best, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    return best


def drop(path) -> bool:
    """Remove a worktree (o git recusa se ela tiver mudança) ou o clone solto."""
    if os.path.isfile(os.path.join(path, ".git")):  # worktree: o .git é um arquivo
        _, common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        main = os.path.dirname(common)
        ok = git(main, "worktree", "remove", str(path))[0] == 0
        git(main, "worktree", "prune")
        return ok
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.exists(path)


def sweep_ckbot(base, needed: set[int], cwds: set[str] | None = None,
                idle: int = 3600) -> tuple[list[str], list[str]]:
    """Worktrees em <clone>/.ckbot/worktrees cujo número (issue ou PR) não está em `needed` e
    que ninguém mexe há `idle` segundos (worktree recém-criada tem tudo com a hora de agora)."""
    cwds = process_dirs() if cwds is None else cwds
    removed, kept = [], []
    for path in sorted(Path(base, ".ckbot", "worktrees").glob("*")):
        head = path.name.removeprefix("pr-").split("-", 1)[0]
        if not path.is_dir() or not head.isdigit() or int(head) in needed or in_use(path, cwds):
            continue
        if time.time() - newest_change(path) < idle:
            continue
        reason = keep_reason(path)
        if reason is None and drop(path):
            removed.append(path.name)
        else:
            kept.append(f"{path.name} ({reason or 'git recusou'})")
    return removed, kept


def sweep_abandoned(patterns: list[str], cwds: set[str] | None = None,
                    idle: int = IDLE_SECONDS) -> tuple[list[str], list[str]]:
    """Cópias de agente paradas há `idle` segundos: some a limpa; a com trabalho perde só o node_modules."""
    cwds = process_dirs() if cwds is None else cwds
    removed, kept = [], []
    now = time.time()
    for path in sorted(p for pattern in patterns for p in glob.glob(pattern)):
        if not os.path.isdir(path) or os.path.islink(path) or in_use(path, cwds):
            continue
        if now - newest_change(path) < idle:
            continue
        if not os.path.exists(os.path.join(path, ".git")):
            # pasta que agrupa cópias (eval-pastas/main...) entra pelas filhas; o resto é sobra de build
            subs = [s for s in glob.glob(path + "/*") if os.path.exists(os.path.join(s, ".git"))]
            if subs:
                more_removed, more_kept = sweep_abandoned(subs, cwds, idle)
                removed += more_removed
                kept += more_kept
            elif now - newest_change(path) >= 24 * 3600:
                shutil.rmtree(path, ignore_errors=True)
                removed.append(path)
            continue
        reason = keep_reason(path)
        if reason is None and drop(path):
            removed.append(path)
            continue
        for root, dirs, _ in os.walk(path):  # guarda o trabalho, tira só o que se refaz
            for name in list(dirs):
                full = os.path.join(root, name)
                if name == ".git":
                    dirs.remove(name)
                elif name in REBUILDS and git(path, "check-ignore", "-q", full)[0] == 0:
                    shutil.rmtree(full, ignore_errors=True)
                    dirs.remove(name)
        kept.append(f"{path} ({reason or 'git recusou'}; tirei só node_modules e afins)")
    return removed, kept
