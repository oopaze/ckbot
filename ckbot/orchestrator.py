"""Orquestrador: entende os comentários novos (linguagem natural) e separa instrução para o bot
(trocar modelo, pausar, pular fase) do que é conversa da tarefa.

O modelo devolve JSON; o código valida tudo (modelo fora da lista, cargo sem permissão).
"""

from __future__ import annotations

import json
import re

from . import access, config, texts

PROMPT = """Você é o orquestrador do ckbot. Leia os comentários abaixo (feitos numa issue do
GitHub em que um agente está trabalhando) e separe o que é INSTRUÇÃO PARA O BOT do que é
conversa sobre a tarefa.

Instruções possíveis:
- trocar o modelo de uma ou mais fases (ex.: "usa o opus na spec", "executa com o deepseek"),
  com ou sem effort (ex.: "opus com effort max na spec");
- mudar só o effort de uma ou mais fases (ex.: "sobe o effort da execução", "effort baixo no
  plano"): low, medium, high, xhigh ou max;
- pausar o bot; retomar; pular uma fase (ex.: "pula o mock");
- mergear a PR da issue, com ou sem tag (ex.: "pode mergear", "mergeia e gera a tag",
  "mergeia e tagueia v1.4.0"). "tag": a versão pedida, "proxima" se pediu tag sem dizer qual,
  vazio se não pediu tag;
- gerar tag/release SEM pedir merge (ex.: "gera a release", "tagueia v1.4.0"): tipo "release";
- fechar a issue (ex.: "pode fechar", "fecha a issue"): tipo "fechar".
Pedido ao bot que não é nenhum destes (ex.: "abre outra issue", "apaga a branch") vai em
"pedido_desconhecido", para o bot avisar que não sabe fazer.

Modelos disponíveis (use exatamente estes nomes): {models}
Fases: {phases}
Fase atual: {phase}

Comentários:
{comments}

Responda APENAS com JSON:
{{"instrucoes": [{{"tipo": "modelo", "modelo": "<nome>", "esforco": "<effort ou vazio>", "fases": ["<fase>"], "autor": "<login>"}},
                 {{"tipo": "esforco", "esforco": "<effort>", "fases": ["<fase>"], "autor": "<login>"}},
                 {{"tipo": "pausar", "autor": "<login>"}},
                 {{"tipo": "pular", "fase": "<fase>", "autor": "<login>"}},
                 {{"tipo": "merge", "tag": "<vX.Y.Z, proxima ou vazio>", "autor": "<login>"}},
                 {{"tipo": "release", "tag": "<vX.Y.Z ou proxima>", "autor": "<login>"}},
                 {{"tipo": "fechar", "autor": "<login>"}}],
 "pedido_fora_da_lista": "<modelo pedido que não está na lista, ou vazio>",
 "pedido_desconhecido": "<pedido ao bot que ele não sabe fazer, ou vazio>"}}
Sem instrução nenhuma: {{"instrucoes": [], "pedido_fora_da_lista": "", "pedido_desconhecido": ""}}. "fases" vazio = fase atual."""


def parse_json(text: str) -> dict:
    """Aceita JSON puro, cercado por ``` ou com texto em volta."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return {"instrucoes": []}
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return {"instrucoes": []}


def validate(raw: dict, data: dict, repo: str, phase: str, available_engines: set[str]) -> tuple[list, list]:
    """(instruções válidas, avisos). Só vale modelo da lista, com motor ligado, de quem pode."""
    models = data["modelos"]
    valid, notes = [], []
    lang = config.profile(data, repo)["idioma"]
    say = lambda template, **kw: notes.append(texts.t(lang, template, **kw))  # noqa: E731
    for item in raw.get("instrucoes") or []:
        author = (item.get("autor") or "").lower()
        kind = item.get("tipo")
        if kind == "modelo":
            name = item.get("modelo")
            if not access.can(data, repo, author, "trocar_modelo"):
                say("@{author} não pode trocar o modelo.", author=author)
            elif name not in models:
                say("Não tenho o modelo \"{name}\". Disponíveis: {models}.", name=name, models=", ".join(models))
            elif models[name]["motor"] not in available_engines:
                say("O motor do {name} ({motor}) não está configurado.", name=name, motor=models[name]["motor"])
            else:
                chosen = {"tipo": "modelo", "modelo": name, "fases": item.get("fases") or [phase]}
                effort = item.get("esforco")
                if effort and effort in config.EFFORTS[models[name]["motor"]]:
                    chosen["esforco"] = effort
                elif effort:
                    say("O {name} não aceita effort \"{effort}\"; ficou o padrão.", name=name, effort=effort)
                valid.append(chosen)
        elif kind == "esforco":
            effort = item.get("esforco")
            if not access.can(data, repo, author, "trocar_modelo"):
                say("@{author} não pode mudar o effort.", author=author)
            elif effort not in config.EFFORTS["claude"]:
                say("Effort \"{effort}\" não existe; use low, medium, high, xhigh ou max.", effort=effort)
            else:
                valid.append({"tipo": "esforco", "esforco": effort, "fases": item.get("fases") or [phase]})
        elif kind in ("merge", "release"):
            if access.can(data, repo, author, "merge"):
                tag = (item.get("tag") or "").strip() or ("proxima" if kind == "release" else "")
                valid.append({"tipo": kind, "tag": tag})
            else:
                say("@{author}: só o dono manda o ckbot mergear." if kind == "merge" else
                    "@{author}: só o dono manda o ckbot gerar release.", author=author)
        elif kind == "fechar":
            if access.can(data, repo, author, "merge"):
                valid.append({"tipo": "fechar"})
            else:
                say("@{author}: só o dono manda o ckbot fechar a issue.", author=author)
        elif kind in ("pausar", "retomar", "pular"):
            if access.can(data, repo, author, "aprovar"):
                valid.append({k: v for k, v in item.items() if k != "autor"})
            else:
                say("@{author} não pode {kind} o bot.", author=author, kind=kind)
    if raw.get("pedido_desconhecido"):
        say("Ainda não sei fazer isto: \"{x}\".", x=raw["pedido_desconhecido"])
    if raw.get("pedido_fora_da_lista"):
        say("Não tenho o modelo \"{name}\". Disponíveis: {models}.", name=raw["pedido_fora_da_lista"],
            models=", ".join(models))
    return valid, notes


def interpret(run_model, comments: list[dict], data: dict, repo: str, phase: str, phases) -> dict:
    """`run_model(prompt) -> texto` chama o modelo orquestrador."""
    lines = "\n".join(f"- @{c['login']} ({c['cargo']}): {c['body']}" for c in comments)
    prompt = PROMPT.format(models=", ".join(data["modelos"]), phases=", ".join(phases),
                           phase=phase, comments=lines)
    return parse_json(run_model(prompt))
