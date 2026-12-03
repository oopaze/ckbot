"""Configuração do ckbot em JSON (~/.config/ckbot/config.json).

Nada de segredo aqui: senhas e tokens ficam no `vault` (arquivo 0600).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("CKBOT_HOME", Path.home() / ".config" / "ckbot"))
CONFIG_FILE = CONFIG_DIR / "config.json"

ROLES = ("dono", "dev", "revisor")
PHASES = (
    "triagem", "brainstorm", "mock", "spec", "plano", "execucao", "validacao", "pronto",
)


def bot_labels(cfg: dict) -> list[tuple[str, str, str]]:
    """Labels que o ckbot usa num repositório: (nome, cor, descrição)."""
    return [
        (cfg.get("label", "ckbot"), "5319e7", "Liga o ckbot nesta issue (só o dono)"),
        (cfg.get("review_label", "ckbot:review"), "1d76db", "ckbot revisa esta PR (dono ou dev)"),
        ("ckbot:aguardando", "fbca04", "ckbot esperando resposta"),
        (cfg.get("babysit_label", "ckbot:babysit"), "0e8a16", "ckbot acompanha esta PR (dono/dev)"),
    ] + [(f"ckbot:{phase}", "c5def5", f"ckbot na fase {phase}") for phase in PHASES if phase != "pronto"] + [
        (cfg.get("ready_label", "ckbot:pronto"), "2ea44f", "Pronta: issue no fim do ciclo ou PR sem achados pendentes"),
    ]

# Skill de cada evento; padrão dev-powers (spec, seção "Harness por evento").
DEFAULT_HARNESS = {
    "triagem": "dev-issues-em-lote",
    "bug": "dev-triagem-de-bug",
    "padrao": "dev-tarefa-rapida",
    "brainstorm": "dev-brainstorming",
    "mock": "mostrar-prints",
    "spec": "dev-brainstorming",
    "plano": "writing-plans",
    "execucao": "dev-executar-plano",
    "validacao": "testar-ticket",
    "review": "revisar-pr",
    "babysit": "refutar-achados",  # a `babysit-pr` nunca foi publicada: o protocolo da rodada está no prompt
    "refutar": "refutar-achados",
    "commit": "criar-commit",
    "pr": "criar-pr",
}

# Effort aceito por motor: no Claude Code é o `--effort`; no OpenCode é a `variant` do modelo.
EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "opencode": ("low", "medium", "high", "max"),
}

DEFAULT_MODELS = {
    "deepseek-v4.1-flash": {
        "motor": "opencode",
        "provider": "opencode-go",
        "esforco": "max",
        "fases": ["triagem", "brainstorm", "spec", "plano", "execucao", "validacao", "review"],
    },
    "sonnet": {"motor": "claude", "esforco": "high",
               "fases": ["triagem", "brainstorm", "spec", "plano", "review"]},
    "opus": {"motor": "claude", "esforco": "medium", "fases": ["brainstorm", "spec", "review"]},
    "haiku": {"motor": "claude", "esforco": "high", "fases": ["execucao"]},
}

DEFAULT = {
    "opencode": {"modo": "local", "url": "http://127.0.0.1:4096", "usuario": "opencode"},
    "claude": {"modo": "nenhum", "ao_bater_limite": "pausar"},
    "prints": {"modo": "repositorio"},
    "orquestrador": "deepseek-v4.1-flash",
    "intervalo_segundos": 60,
    "auto_update": True,
    "atualizar_a_cada_minutos": 10,
    "paralelo": 0,  # issues/PRs ao mesmo tempo; 0 = sem limite
    "reserva": {"review": 0, "issue": 0},  # vagas do paralelo sempre guardadas para cada tipo
    "repos": {},
    "modelos": DEFAULT_MODELS,
    "esforcos": {"review": "medium"},  # effort por fase acima do padrão do modelo (o pedido na issue vence)
    "plugins": {"dev-powers": {"origem": "git", "alvo": "oopaze/dev-powers"}},
    "harness": DEFAULT_HARNESS,
}


# Perfis: tudo o que muda de uma instalação para outra vira campo daqui, nunca um fork do código.
# Um repositório escolhe o perfil (`"perfil"` na config do repo); sem escolha, vale `dev-powers`,
# que é o comportamento de sempre. `perfis` no config.json sobrescreve campos de um perfil.
PROFILES = {
    "dev-powers": {
        "idioma": "pt-BR",          # língua de tudo que o ckbot escreve no GitHub
        "fluxo": "fases",           # fases com gates (triagem → … → pronto)
        "harness": {},              # skills por evento por cima do harness global
        "merge_por": ["dono"],      # cargos que mandam mergear pela issue
        "tag_no_merge": True,       # pode gerar tag/release depois do merge
        "plugin_fluxo": None,       # plugin que traz o preparador do fluxo (nb.py)
        "babysit_rodadas": None,    # teto de rodadas review→correção; None = sem limite (para quando
                                    # uma rodada termina sem commit e com achado pendente)
    },
    "autopilot": {
        "idioma": "en",
        "fluxo": "nb",              # fila por impacto, sem gates: prepara, planeja, corrige, babysit
        "harness": {
            "triagem": "nb-triage", "peneira": "nb-sieve", "plano": "nb-plan",
            "execucao": "nb-fix", "review": "nb-review", "refutar": "nb-refute",
            "babysit": "nb-refute",
        },
        "merge_por": ["dono", "dev"],
        "tag_no_merge": False,
        "plugin_fluxo": "nb-powers",
    },
}


def profile(data: dict, repo_name: str) -> dict:
    """Perfil efetivo do repositório: o padrão, o perfil escolhido e os ajustes do config."""
    name = data.get("repos", {}).get(repo_name, {}).get("perfil", "dev-powers")
    out = {"nome": name, **copy.deepcopy(PROFILES["dev-powers"])}
    out.update(copy.deepcopy(PROFILES.get(name, {})))
    out.update(copy.deepcopy((data.get("perfis") or {}).get(name, {})))
    return out


def load() -> dict:
    data = copy.deepcopy(DEFAULT)
    if CONFIG_FILE.exists():
        stored = json.loads(CONFIG_FILE.read_text())
        for key, value in stored.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict) and key not in (
                "repos", "modelos", "plugins"
            ):
                data[key].update(value)
            else:
                data[key] = value
    # config gravado por versão antiga: completa os campos novos dos modelos padrão
    for name, model in data["modelos"].items():
        if "variant" in model and "esforco" not in model:
            model["esforco"] = model.pop("variant")
        for field, default in DEFAULT_MODELS.get(name, {}).items():
            model.setdefault(field, default)
    return data


def save(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(CONFIG_FILE)


def repo(data: dict, name: str) -> dict:
    if name not in data["repos"]:
        raise KeyError(f"repositório {name} não configurado (ckbot repo add {name})")
    return data["repos"][name]


def role_of(data: dict, repo_name: str, login: str) -> str | None:
    """Cargo de um login no repositório (None = sem cargo)."""
    return repo(data, repo_name).get("cargos", {}).get(login.lower())


def harness(data: dict, repo_name: str, event: str) -> str:
    """Skill do evento: a do repositório, a do perfil, a global, nessa ordem."""
    custom = data["repos"].get(repo_name, {}).get("harness", {})
    return (custom.get(event) or profile(data, repo_name)["harness"].get(event)
            or data["harness"].get(event) or DEFAULT_HARNESS[event])
