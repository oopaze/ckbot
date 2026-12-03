"""Funções puras do babysit de PR: achados, ledger e prompt."""

from __future__ import annotations

from .github import BOT_MARK

OLD_BOT = ("**ckbot**", "🤖 **ck-revisor**")


def new_finding(id_, origem, thread_id, comment_id, arquivo, linha, severidade, titulo, detalhe):
    return {
        "id": id_, "origem": origem, "thread_id": thread_id, "comment_id": comment_id,
        "arquivo": arquivo, "linha": linha, "severidade": severidade,
        "titulo": titulo, "detalhe": detalhe, "status": "pendente", "decisao": None,
        "commit": None, "ultimo_comentario_id": comment_id, "ultimo_comentario_em": None,
    }


def _is_bot(body: str) -> bool:
    text = (body or "").lstrip()
    return BOT_MARK in text or text.startswith(OLD_BOT) or bool(_decision(text)[0])


def _decision(body: str) -> tuple[str, str]:
    text = (body or "").lstrip()
    for prefix, decision, status in (
        ("Fixed in", "fix", "corrigido"),
        ("Refuting:", "refute", "refutado"),
        ("Not adding:", "refute", "refutado"),
        ("Note:", "note", "nota"),
        ("Question:", "note", "nota"),
    ):
        if text.startswith(prefix) or (text.startswith("Re:") and prefix in text):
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
        is_bot = _is_bot(last.get("body") or "")
        f["ultimo_autor"] = "bot" if is_bot else "humano"
        if t.get("isResolved"):
            f["status"] = "resolvido" if status in ("pendente", "nota") else status
            f["decisao"] = decision or None
        elif status == "nota" and is_bot:
            f["status"] = "nota"
            f["decisao"] = decision
        elif is_bot:
            f["status"] = "pendente" if not decision else status
        else:
            f["status"] = "pendente"
    return out


def merge_general_comments(achados: list[dict], comments: list[dict]) -> list[dict]:
    """Achado sem thread é respondido em comentário geral; acompanha o primeiro 'Re:'/decisão."""
    for f in achados:
        if f.get("thread_id"):
            continue
        for c in comments:
            if int(c.get("id") or 0) <= int(f.get("comment_id") or 0):
                continue
            body = c.get("body") or ""
            if not (body.lstrip().startswith("Re:") or _is_bot(body)):
                continue
            decision, status = _decision(body)
            if decision:
                f["status"] = status
                f["decisao"] = decision
                f["ultimo_comentario_id"] = c.get("id")
                f["url"] = c.get("html_url") or f.get("url")
                break
    return achados


def pending(achados: list[dict]) -> list[dict]:
    return [f for f in achados if f.get("status") == "pendente"]


def ledger_text(pr: dict) -> str:
    lines = [f"# PR #{pr['number']} · head {pr.get('head_sha') or '?'} · rodada {pr.get('rodadas', 0)}"]
    for f in pr.get("achados") or []:
        lines.append(
            f"- [{f.get('origem')}] {f.get('status')} {f.get('arquivo')}:{f.get('linha')} — "
            f"{f.get('titulo')} (thread {f.get('thread_id') or 'sem thread'}, "
            f"comment {f.get('comment_id') or '-'}, url {f.get('url') or '-'}, "
            f"último {f.get('ultimo_autor') or '?'}, commit {f.get('commit') or '-'})\n"
            f"  {str(f.get('detalhe') or '')[:500]}"
        )
    return "\n".join(lines)


def build_fixer_prompt(pr: dict, autor: str, repo: str, cwd: str, branch: str, trailer: str,
                       head_ref: str, title: str = "", body: str = "", skill: str = "refutar-achados",
                       refute: str = "refutar-achados", report: str = "pt-BR") -> str:
    achados = ledger_text(pr)
    skills = f"`{refute}`" if skill == refute else f"`{skill}` e `{refute}`"
    return f"""Você é o ckbot no babysit da PR {repo}#{pr['number']}: {title}
{str(body or '')[:2000]}

Workspace: {cwd} (branch {branch}). Autor dos commits: {autor}.
Faça UMA rodada incremental com {skills}. Não rode o review inicial; não faça merge,
tag, deploy nem force push. Só empurre na branch da PR com `git push origin HEAD:{head_ref}`.

Ledger (não releia o PR inteiro; use isto e o delta):
{achados}

Processe só os achados pendentes. O padrão é NÃO mudar código: verifique cada alegação no código
e decida pela tabela de `{refute}`. Corrija só o que quebra de verdade: caminho que roda (erro,
teste ou CI falhando), informação ou dado errado que o usuário vê, falha de segurança, regra
escrita do repositório. Redação, estilo, consistência, teste "por garantia" ou nit que não muda
o que o usuário vê é refutado com `Not adding:`, mesmo sendo real e estando no diff desta PR; a
severidade do revisor não decide nada. Em thread humana,
corrija e resolva só se for defeito real; senão responda `Note:`/`Question:` e deixe aberta.
Se a última palavra da thread for humana, trate como discussão, não como refutação automática.
Rode testes/lint relacionados, use `verification-before-completion`, commite e faça push.
Termine com um relatório curto em {report} e pare.

Todo commit termina com:
{trailer}"""
