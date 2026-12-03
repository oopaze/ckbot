"""Funções puras do babysit de PR: achados, ledger e prompt."""

from __future__ import annotations

from .github import BOT_MARK

MAX_RODADAS = 3
OLD_BOT = ("**ckbot**", "🤖 **ck-revisor**")


def new_finding(id_, origem, thread_id, comment_id, arquivo, linha, severidade, titulo, detalhe):
    return {
        "id": id_, "origem": origem, "thread_id": thread_id, "comment_id": comment_id,
        "arquivo": arquivo, "linha": linha, "severidade": severidade,
        "titulo": titulo, "detalhe": detalhe, "status": "pendente", "decisao": None,
        "commit": None, "ultimo_comentario_id": comment_id, "ultimo_comentario_em": None,
    }


def _is_bot(body: str) -> bool:
    return BOT_MARK in (body or "") or (body or "").lstrip().startswith(OLD_BOT)


def _decision(body: str) -> tuple[str, str]:
    text = (body or "").lstrip()
    for prefix, decision, status in (
        ("Fixed in", "fix", "corrigido"),
        ("Refuting:", "refute", "refutado"),
        ("Not adding:", "refute", "refutado"),
        ("Note:", "note", "nota"),
        ("Question:", "note", "nota"),
    ):
        if text.startswith(prefix):
            return decision, status
    return "", "pendente"


def merge_threads(existing: list[dict], threads: list[dict]) -> list[dict]:
    by_thread = {f["thread_id"]: f for f in existing if f.get("thread_id")}
    by_comment = {f["comment_id"]: f for f in existing if f.get("comment_id")}
    out = list(existing)
    for t in threads:
        comments = (t.get("comments") or {}).get("nodes") or []
        if not comments:
            continue
        first, last = comments[0], comments[-1]
        origem = "ckbot" if _is_bot(first.get("body")) else "humano"
        f = by_thread.get(t["id"]) or by_comment.get(first.get("databaseId"))
        if f is None:
            f = new_finding(f"thread:{t['id']}", origem, t["id"], first.get("databaseId"),
                            first.get("path") or "?", first.get("line") or 0,
                            "?", "thread de review", first.get("body") or "")
            out.append(f)
        f["thread_id"] = t["id"]
        f["ultimo_comentario_id"] = last.get("databaseId")
        f["ultimo_comentario_em"] = last.get("createdAt")
        decision, status = _decision(last.get("body") or "")
        if t.get("isResolved"):
            f["status"] = status if status != "pendente" else "resolvido"
            f["decisao"] = decision or None
        elif status in ("nota",):
            f["status"] = "nota"
            f["decisao"] = decision
        elif _is_bot(last.get("body")):
            f["status"] = "pendente" if not decision else status
        else:
            f["status"] = "pendente"
    return out


def pending(achados: list[dict]) -> list[dict]:
    return [f for f in achados if f.get("status") == "pendente"]


def ledger_text(pr: dict) -> str:
    lines = [f"# PR #{pr['number']} · head {pr.get('head_sha') or '?'} · rodada {pr.get('rodadas', 0)}"]
    for f in pr.get("achados") or []:
        lines.append(
            f"- [{f.get('origem')}] {f.get('status')} {f.get('arquivo')}:{f.get('linha')} — "
            f"{f.get('titulo')} (thread {f.get('thread_id') or 'sem thread'}, commit {f.get('commit') or '-'})"
        )
    return "\n".join(lines)


def build_fixer_prompt(pr: dict, autor: str, repo: str, cwd: str, branch: str, trailer: str) -> str:
    achados = ledger_text(pr)
    return f"""Você é o ckbot no babysit da PR {repo}#{pr['number']}.
Workspace: {cwd} (branch {branch}). Autor dos commits: {autor}.
Use a skill `babysit-pr` para UMA rodada incremental. Não rode o review inicial; não faça merge,
tag, deploy nem force push. Só empurre na branch da PR.

Ledger (não releia o PR inteiro; use isto e o delta):
{achados}

Processe só os achados pendentes. Para cada um, use `refutar-achados`. Em thread humana,
corrija e resolva só se for defeito real; senão responda `Note:`/`Question:` e deixe aberta.
Rode testes/lint relacionados, use `verification-before-completion`, commite e faça push.
Termine com um relatório curto em pt-BR e pare.

Todo commit termina com:
{trailer}"""
