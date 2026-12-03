"""Textos que o ckbot escreve no GitHub, por idioma do perfil.

O código escreve o modelo em português (o idioma do perfil padrão); para outro idioma, o modelo
é a chave do catálogo. Um teste garante que todo modelo usado no código tenha tradução.
"""

from __future__ import annotations

EN = {
    # trava das labels
    "🤖 **ck-vigia** · Só quem tem cargo **dono** liga o ckbot. Tirei a label `{label}`.":
        "🤖 **ck-vigia** · Only an **owner** can turn ckbot on. I removed the `{label}` label.",
    "🤖 **ck-vigia** · Só quem tem cargo **dono** ou **dev** pede review ao ckbot. Tirei a label `{label}`.":
        "🤖 **ck-vigia** · Only an **owner** or a **dev** can ask ckbot for a review. I removed the `{label}` label.",
    "🤖 **ck-vigia** · Só quem tem cargo **dono** ou **dev** acompanha PR. Tirei a label `{label}`.":
        "🤖 **ck-vigia** · Only an **owner** or a **dev** can ask ckbot to look after a PR. I removed the `{label}` label.",
    "🤖 **ck-vigia** · vi a label e já estou olhando (fase `{fase}`). Respondo aqui quando terminar.":
        "🤖 **ck-vigia** · I saw the label and I'm on it (phase `{fase}`). I'll reply here when it's done.",
    # issue
    "{who} · a validação espera o review da PR #{pr} terminar: o resultado dele abre a mensagem do Gate 2.":
        "{who} · validation waits for the review of PR #{pr}: its result opens the Gate 2 message.",
    "{who} · Pausado. Recoloque a label para retomar.": "{who} · Paused. Put the label back to resume.",
    "{who} · fechando a issue, como pedido.": "{who} · closing this issue, as asked.",
    "{who} · a PR #{pr} está aberta e coloquei `{label}` nela: o review roda numa sessão nova, sem o contexto desta issue.":
        "{who} · PR #{pr} is open and I added `{label}` to it: the review runs in a fresh session, without this issue's context.",
    # fases
    "entendendo a issue e decidindo o caminho": "understanding the issue and choosing the path",
    "levantando perguntas e opções": "raising questions and options",
    "fazendo os mocks e prints": "making the mocks and screenshots",
    "escrevendo a spec": "writing the spec",
    "escrevendo o plano": "writing the plan",
    "implementando o plano": "implementing the plan",
    "atacando os achados do review (refutar e corrigir) e validando":
        "working through the review findings (refute or fix) and validating",
    "na fase {phase}": "in phase {phase}",
    ", commits no nome de @{requester}": ", commits as @{requester}",
    "{who} · caí no meio da fase `{phase}` (começada às {since}) e estou retomando agora, na mesma sessão.":
        "{who} · I went down in the middle of phase `{phase}` (started at {since}) and I'm resuming now, in the same session.",
    "{who} · começando a fase `{phase}`: {doing}. Skill `{skill}`, branch `{branch}`{author}. Respondo aqui quando terminar.":
        "{who} · starting phase `{phase}`: {doing}. Skill `{skill}`, branch `{branch}`{author}. I'll reply here when it's done.",
    "{who} · A assinatura do Claude bateu o limite de uso. Volto quando liberar.":
        "{who} · The Claude subscription hit its usage limit. I'll come back when it frees up.",
    "{who} · O motor falhou nesta fase e parei aqui:\n\n```\n{error}\n```":
        "{who} · The engine failed in this phase and I stopped here:\n\n```\n{error}\n```",
    "{who} · fase `{phase}` · {minutes} min": "{who} · phase `{phase}` · {minutes} min",
    # babysit
    "{who} · o review falhou antes de rodar:\n\n```\n{error}\n```":
        "{who} · the review failed before it ran:\n\n```\n{error}\n```",
    "{who} · o babysit bateu {n} rodadas sem limpar; paro aqui até um push humano, uma resposta ou a label ser recolocada.":
        "{who} · {n} rounds without coming out clean; I'm stopping here until a human push, a reply, or the label is put back.",
    "{who} · a rodada terminou sem commit e com achados pendentes; paro aqui até um push humano, uma resposta ou a label ser recolocada.":
        "{who} · the round ended without a commit and with findings still open; I'm stopping here until a human push, a reply, or the label is put back.",
    "{who} · o fixer falhou antes de rodar:\n\n```\n{error}\n```":
        "{who} · the fixer failed before it ran:\n\n```\n{error}\n```",
    "{who} · a sessão do fixer não pôde ser retomada; na próxima volta reconstruo o contexto pelo ledger.":
        "{who} · the fixer's session could not be resumed; next round I rebuild the context from the ledger.",
    "{who} · o fixer falhou nesta rodada:\n\n```\n{error}\n```":
        "{who} · the fixer failed in this round:\n\n```\n{error}\n```",
    "{who} · rodada de correção\n\n{reply}": "{who} · fix round\n\n{reply}",
    # review
    "{who} · achado `{sev}` · {title}\n\n{detail}": "{who} · finding `{sev}` · {title}\n\n{detail}",
    "continuando na sessão do review anterior, só no que mudou. ":
        "continuing in the previous review session, only on what changed. ",
    "caí no meio do review anterior e estou retomando a mesma sessão. ":
        "I went down in the middle of the previous review and I'm resuming the same session. ",
    "caí no meio do review anterior e estou recomeçando numa sessão nova. ":
        "I went down in the middle of the previous review and I'm restarting in a fresh session. ",
    "{who} · {again}revisando a PR: comento aqui cada achado no arquivo; quem refuta e corrige é o ckbot que acompanha a PR.":
        "{who} · {again}reviewing this PR: I comment each finding on its file; whoever looks after the PR refutes or fixes them.",
    "{who} · {again}revisando a PR #{n}. Os achados saem na PR.":
        "{who} · {again}reviewing PR #{n}. The findings go on the PR.",
    "{header}\n\n{clean}\n\nNão consegui estruturar os achados; o relatório acima ficou sem o bloco JSON.":
        "{header}\n\n{clean}\n\nI could not structure the findings; the report above has no JSON block.",
    "nenhum": "none",
    "{header}\n\n{n} achado(s) ({summary}), cada um comentado no arquivo. Quem refuta e corrige é o ckbot da issue.":
        "{header}\n\n{n} finding(s) ({summary}), each one commented on its file. The issue's ckbot refutes or fixes them.",
    "{who} · review da PR #{n} terminou; o relatório está na PR.":
        "{who} · the review of PR #{n} is done; the report is on the PR.",
    # merge e release
    "a PR #{pr} ainda está aberta: peça o merge antes (ou \"mergeia e gera a tag\").":
        "PR #{pr} is still open: ask for the merge first (or \"merge it and tag it\").",
    "mergeando a PR #{pr} (`{head}` → `{base}`)...": "merging PR #{pr} (`{head}` → `{base}`)...",
    "o GitHub recusou o merge da PR #{pr}:\n\n```\n{error}\n```":
        "GitHub refused to merge PR #{pr}:\n\n```\n{error}\n```",
    "PR #{pr} mergeada (`{sha}`).": "PR #{pr} merged (`{sha}`).",
    "a PR #{pr} já está mergeada (`{sha}`); sigo para a tag.": "PR #{pr} is already merged (`{sha}`); moving on to the tag.",
    "a PR #{pr} já está mergeada (`{sha}`).": "PR #{pr} is already merged (`{sha}`).",
    "não achei PR aberta nem mergeada desta issue (branch `{n}-...`). Nada mergeado.":
        "I found no open or merged PR for this issue (branch `{n}-...`). Nothing merged.",
    "esta issue não tem PR: a tag sai do topo da `{base}` (`{sha}`).":
        "this issue has no PR: the tag goes on the tip of `{base}` (`{sha}`).",
    "tags estão desligadas neste repositório; fiz só o merge.": "tags are turned off for this repository; I only merged.",
    "criando a tag `{tag}` em `{sha}` e a release...": "creating tag `{tag}` on `{sha}` and the release...",
    "a tag `{tag}` falhou:\n\n```\n{error}\n```": "tag `{tag}` failed:\n\n```\n{error}\n```",
    "tag `{tag}` e release criadas: {link}": "tag `{tag}` and release created: {link}",
    # fluxo nb (perfil autopilot)
    "{who} · preparando: triagem, se vale a pena, duplicatas e ordem por impacto. Posto a ordem aqui.":
        "{who} · preparing: triage, worth-it check, duplicates and impact order. I'll post the order here.",
    "{who} · pronto para atacar, nesta ordem:\n\n{report}": "{who} · ready to work, in this order:\n\n{report}",
    "{who} · propostas para fechar (só com o seu sim; nada foi fechado):\n\n{rows}":
        "{who} · proposed to close (only with your yes; nothing was closed):\n\n{rows}",
    "{who} · o fix da unidade {unit} terminou sem PR aberta; parei aqui.":
        "{who} · the fix for unit {unit} finished without an open PR; I stopped here.",
    "{who} · a unidade {unit} precisa de você: {reason}": "{who} · unit {unit} needs you: {reason}",
    "{who} · Pronto. A PR #{pr} foi revisada e está pronta. Para aceitar, responda \"merge it\" aqui.":
        "{who} · Done. PR #{pr} is reviewed and ready. To accept it, reply \"merge it\" here.",
    # notas do orquestrador
    "@{author} não pode trocar o modelo.": "@{author} cannot change the model.",
    "Não tenho o modelo \"{name}\". Disponíveis: {models}.": "I don't have the model \"{name}\". Available: {models}.",
    "O motor do {name} ({motor}) não está configurado.": "The engine for {name} ({motor}) is not set up.",
    "O {name} não aceita effort \"{effort}\"; ficou o padrão.": "{name} does not take effort \"{effort}\"; kept the default.",
    "@{author} não pode mudar o effort.": "@{author} cannot change the effort.",
    "Effort \"{effort}\" não existe; use low, medium, high, xhigh ou max.":
        "Effort \"{effort}\" does not exist; use low, medium, high, xhigh or max.",
    "@{author}: só o dono manda o ckbot mergear.": "@{author}: your role cannot ask ckbot to merge.",
    "@{author}: só o dono manda o ckbot gerar release.": "@{author}: your role cannot ask ckbot for a release.",
    "@{author}: só o dono manda o ckbot fechar a issue.": "@{author}: only an owner can ask ckbot to close the issue.",
    "@{author} não pode {kind} o bot.": "@{author} cannot {kind} the bot.",
    "Ainda não sei fazer isto: \"{x}\".": "I can't do this yet: \"{x}\".",
    "Modelo de {fases}: {modelo}{effort}.": "Model for {fases}: {modelo}{effort}.",
    "Effort de {fases}: {esforco}.": "Effort for {fases}: {esforco}.",
    "Fase {fase} pulada.": "Phase {fase} skipped.",
    "A assinatura do Claude bateu o limite; esta fase passou para o OpenCode.":
        "The Claude subscription hit its limit; this phase moved to OpenCode.",
}

# Instrução de idioma acrescentada aos prompts quando o perfil não é pt-BR.
LANGUAGE_NOTE = {
    "en": "\n\nWrite everything that goes to GitHub (comments, replies, PR title and body, commit "
          "messages) in English.",
}


def t(lang: str, template: str, **values) -> str:
    """Texto no idioma do perfil; sem tradução cadastrada, o próprio modelo em português."""
    text = EN.get(template, template) if lang == "en" else template
    return text.format(**values) if values else text


def language_note(lang: str) -> str:
    return LANGUAGE_NOTE.get(lang, "")
