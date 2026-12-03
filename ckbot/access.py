"""Quem pode o quê: cargos e a trava das labels do bot (só o dono ativa; dono e dev pedem review)."""

from __future__ import annotations

from . import config

# O que cada cargo pode fazer na issue (spec, seção "Cargos").
CAN = {
    "dono": {"responder", "aprovar", "trocar_modelo", "label", "review", "babysit", "merge"},
    "dev": {"responder", "aprovar", "trocar_modelo", "review", "babysit"},
    "revisor": {"responder"},
}


def can(data: dict, repo: str, login: str, action: str) -> bool:
    role = config.role_of(data, repo, login)
    if role is not None and action == "merge":  # quem manda mergear é escolha do perfil
        return role in config.profile(data, repo).get("merge_por", ["dono"])
    return role is not None and action in CAN.get(role, set())


def last_labeler(events: list[dict], label: str) -> str | None:
    """Login de quem colocou `label` por último (eventos da issue em ordem cronológica)."""
    who = None
    for event in events:
        if (event.get("label") or {}).get("name") != label:
            continue
        if event.get("event") == "labeled":
            who = (event.get("actor") or {}).get("login")
        elif event.get("event") == "unlabeled":
            who = None
    return who


def label_allowed(data: dict, repo: str, events: list[dict], label: str,
                  action: str = "label") -> tuple[bool, str | None]:
    """(vale?, quem colocou). Vale se quem colocou a label por último pode `action`."""
    who = last_labeler(events, label)
    return (who is not None and can(data, repo, who, action)), who
