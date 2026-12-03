"""Vigia: a cada volta, olha as issues e PRs com as labels do bot e dá o próximo passo."""

from __future__ import annotations

import json
import logging
import re
import threading
import time

from . import access, babysit, cleanup, config, nbflow, orchestrator, step, texts, update
from .engines import Claude, EngineError, LimitReached
from .github import BOT_MARK

log = logging.getLogger("ckbot")

# Quem fala em cada comentário (com token pessoal, tudo sai na conta do dono).
ROLE = {"triagem": "ck-triador", "brainstorm": "ck-planner", "mock": "ck-designer", "spec": "ck-planner",
        "plano": "ck-planner", "execucao": "ck-executor", "validacao": "ck-validador"}


def tag(who: str, session: str | None = None, model: str | None = None) -> str:
    """Cabeçalho de quem fala: etiqueta · sessão · modelo."""
    parts = [f"🤖 **{who}**"] + ([f"sessão `{session}`"] if session else []) + ([f"`{model}`"] if model else [])
    return " · ".join(parts)


ONLY_OWNER = "🤖 **ck-vigia** · Só quem tem cargo **dono** liga o ckbot. Tirei a label `{label}`."
ONLY_REVIEWERS = "🤖 **ck-vigia** · Só quem tem cargo **dono** ou **dev** pede review ao ckbot. Tirei a label `{label}`."
ONLY_BABYSITTERS = "🤖 **ck-vigia** · Só quem tem cargo **dono** ou **dev** acompanha PR. Tirei a label `{label}`."
LOOKING = "🤖 **ck-vigia** · vi a label e já estou olhando (fase `{fase}`). Respondo aqui quando terminar."
STALLED = ("{who} · a rodada terminou sem commit e com achados pendentes; paro aqui até um push humano, "
           "uma resposta ou a label ser recolocada.")
BLOCKED = ("{who} · o babysit bateu {n} rodadas sem limpar; paro aqui até um push humano, uma resposta ou a label "
           "ser recolocada.")
PHASE_ORDER = list(config.PHASES)
DOING = {
    "triagem": "entendendo a issue e decidindo o caminho",
    "brainstorm": "levantando perguntas e opções",
    "mock": "fazendo os mocks e prints",
    "spec": "escrevendo a spec",
    "plano": "escrevendo o plano",
    "execucao": "implementando o plano",
    "validacao": "atacando os achados do review (refutar e corrigir) e validando",
}


# Começo dos comentários do bot antes da marca (até a v0.3.2).
OLD_BOT = ("**ckbot**", "Só quem tem cargo", "Pausado.", "A assinatura do Claude", "O motor falhou",
           "O review falhou")


def from_bot(data: dict, repo: str, me: str, comment: dict) -> bool:
    body = comment.get("body") or ""
    if BOT_MARK in body:
        return True
    if comment["user"]["login"].lower() != me:
        return False
    # conta só do bot: tudo dela é do bot; conta de gente (token pessoal): só o que tem cara de bot
    return config.role_of(data, repo, me) is None or body.lstrip().startswith(OLD_BOT)


FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def _findings_from(raw: str) -> list[dict] | None:
    try:
        obj = json.JSONDecoder().raw_decode(raw.strip())[0]
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(obj, dict):
        return None
    found = obj.get("achados")
    if not isinstance(found, list):
        return None
    return found if all(isinstance(f, dict) for f in found) else None


def parse_findings(text: str) -> list[dict] | None:
    """Achados do último JSON com `achados`, compacto, identado ou cercado por ```."""
    text = text or ""
    for block in reversed(FENCE.findall(text)):
        found = _findings_from(block)
        if found is not None:
            return found
    for match in reversed(list(re.finditer(r'\{\s*"achados"\s*:', text))):
        found = _findings_from(text[match.start():])
        if found is not None:
            return found
    return None


def strip_json_block(text: str) -> str:
    """Remove blocos ```json do relatório de fallback."""
    return FENCE.sub("", text or "").strip()


def findings_text(findings: list[dict]) -> str:
    return "\n".join(
        f"- [{f.get('severidade', '?')}] {f.get('arquivo', '?')}:{f.get('linha', '?')} — "
        f"{f.get('titulo', '')}: {f.get('detalhe', '')} ({f.get('url', 'sem link')})" for f in findings
    ) or "(nenhum achado)"


def next_tag(tags: list[str]) -> str:
    """Próximo patch depois da maior tag `vX.Y.Z` (por número); sem tags, v0.1.0."""
    found = [tuple(map(int, m.groups())) for m in (re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", t) for t in tags) if m]
    if not found:
        return "v0.1.0"
    major, minor, patch = max(found)
    return f"v{major}.{minor}.{patch + 1}"


def numbers(items) -> str:
    return ", ".join(f"#{n}" for n in items) or "nenhuma"


def model_spec(name: str, model: dict) -> dict:
    return {"id": name, **model}


class Bot:
    def __init__(self, data: dict, store, gh, engines: dict, me: str):
        self.data, self.store, self.gh, self.engines = data, store, gh, engines
        self.me = me.lower()
        self.swept: dict[str, float] = {}  # última limpeza de disco por repositório
        self.running: dict[tuple, threading.Thread] = {}  # um passo por issue/PR de cada vez
        self.git_lock = threading.Lock()
        self.authors: dict[str, tuple[str, str]] = {}
        self.labels_ready: set[str] = set()  # labels do repositório já conferidas neste processo
        self.nbflow = nbflow.NbFlow(self)
        self.ready_marked: set[tuple] = set()  # PRs do babysit com a label de pronto (neste processo)
        self.ready_seen: set[tuple] = set()    # PRs já conferidas neste processo  # fluxo do perfil autopilot (fila do nb-powers)
        self.draining = False  # versão nova esperando: não começa passo novo até os atuais acabarem  # `git worktree add` no mesmo clone não pode ser simultâneo

    # Idioma do perfil do repositório (texts.py)
    def lang(self, repo: str) -> str:
        return config.profile(self.data, repo)["idioma"]

    def t(self, repo: str, template: str, **values) -> str:
        return texts.t(self.lang(repo), template, **values)

    # Volta completa
    def tick(self, wait: bool = True) -> None:
        for repo in self.data["repos"]:
            try:
                self.repo_tick(repo)
            except Exception:  # noqa: BLE001 - um repositório com erro não para os outros
                log.exception("falha no repositório %s", repo)
        if wait:  # `run --uma-vez` e testes: a volta só acaba quando os passos acabam
            for thread in list(self.running.values()):
                thread.join()

    # Paralelo: cada issue/PR roda numa thread; o trabalho pesado já é outro processo
    # (`claude`) ou outro servidor (OpenCode), aqui só se espera.
    def busy(self) -> set:
        self.running = {k: t for k, t in self.running.items() if t.is_alive()}
        return set(self.running)

    def dispatch(self, key: tuple, fn, *args) -> bool:
        """Roda `fn` numa thread; False quando não começou (já rodando, limite, versão nova)."""
        busy = self.busy()
        if key in busy:
            log.info("%s#%s: passo ainda rodando", key[1], key[2])
            return False
        if self.draining:
            log.info("%s#%s: versão nova do ckbot esperando; começo depois de reiniciar", key[1], key[2])
            return False
        limit = int(self.data.get("paralelo", 0) or 0)
        if limit:
            # vagas guardadas para o outro tipo (issue x review) que ele ainda não está usando
            other = "review" if key[0] == "issue" else "issue"
            held = max(0, int((self.data.get("reserva") or {}).get(other, 0))
                       - sum(1 for k in busy if k[0] == other))
            if len(busy) + held >= limit:
                log.info("%s#%s: limite de %s em paralelo (%s guardada(s) para %s); fica para a próxima volta",
                         key[1], key[2], limit, held, other)
                return False

        def guarded():
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 - erro numa issue não derruba as outras
                log.exception("falha em %s#%s", key[1], key[2])

        thread = threading.Thread(target=guarded, name=f"{key[1]}#{key[2]}", daemon=True)
        self.running[key] = thread
        thread.start()
        return True

    def run_forever(self, plugin_paths=()) -> None:
        every = self.data.get("atualizar_a_cada_minutos", 10) * 60
        started_at = update.head(update.ROOT)
        last_update = time.monotonic()
        while True:
            if update.enabled(self.data) and not self.draining:
                # outro comando (ex.: `ckbot comentarios`) pode ter atualizado o clone: o processo
                # no ar ficou velho. Senão, a cada `every`, olha se saiu tag nova.
                changed = update.head(update.ROOT) != started_at
                if not changed and time.monotonic() - last_update >= every:
                    last_update = time.monotonic()
                    latest = update.latest_tag(update.ROOT)
                    changed = bool(latest) and latest != update.version(update.ROOT)
                    if not changed and not self.busy():
                        update.ensure_latest(self.data, list(plugin_paths))  # só plugins, se for o caso
                if changed:
                    self.draining = True
                    if self.must_wait():
                        log.info("versão nova do ckbot: não começo passo novo; reinicio quando os passos no "
                                 "Claude acabarem")
            if self.draining and not self.must_wait():
                log.info("reiniciando com a versão nova")
                update.ensure_latest(self.data, list(plugin_paths))  # baixa e reinicia se o ckbot mudou
                if update.head(update.ROOT) != started_at:
                    update.restart()  # o clone já estava na versão nova (outro comando atualizou)
                self.draining = False  # nada mudou (ex.: clone com alteração local): segue na versão atual
            self.tick(wait=False)
            time.sleep(self.data.get("intervalo_segundos", 60))

    def must_wait(self) -> bool:
        """Reiniciar agora mata o `claude -p` dos passos no Claude (é filho deste processo). Os do
        OpenCode seguem no servidor dele e, na volta seguinte, o passo se reconecta à sessão."""
        return Claude.active > 0

    def ensure_labels(self, repo: str, cfg: dict) -> None:
        """Cria no repositório as labels que faltam (uma vez por processo)."""
        if repo in self.labels_ready:
            return
        extra = nbflow.LABELS if config.profile(self.data, repo)["fluxo"] == "nb" else []
        for name, color, description in config.bot_labels(cfg) + extra:
            try:
                self.gh.create_label(repo, name, color, description)
            except Exception as error:  # noqa: BLE001 - label é conveniência; não para a volta
                log.warning("%s: não consegui criar a label %s: %s", repo, name, error)
        self.labels_ready.add(repo)

    def repo_tick(self, repo: str) -> None:
        cfg = config.repo(self.data, repo)
        self.ensure_labels(repo, cfg)
        label = cfg.get("label", "ckbot")
        labeled = {i["number"]: i for i in self.gh.labeled(repo, label) if "pull_request" not in i}
        busy = self.busy()
        for issue in self.store.active():
            if (issue["repo"] == repo and issue["number"] not in labeled
                    and ("issue", repo, issue["number"]) not in busy):  # pausa quando o passo acabar
                issue["ativa"] = False  # tirar a label pausa; recolocar retoma
                self.store.save(issue)
                self.store.log(repo, issue["number"], "pausada")
        review_label = cfg.get("review_label", "ckbot:review")
        reviews = self.gh.labeled(repo, review_label)
        babysit_label = cfg.get("babysit_label", "ckbot:babysit")
        babysits = {i["number"]: i for i in self.gh.labeled(repo, babysit_label) if "pull_request" in i}
        for pr_state in self.store.active_pull_requests():
            if (pr_state["repo"] == repo and pr_state["number"] not in babysits
                    and ("babysit", repo, pr_state["number"]) not in busy):
                live = self.gh.pr(repo, pr_state["number"])
                pr_state["ativa"] = False
                pr_state["fase"] = "concluido" if (
                    live.get("state") == "closed" or live.get("merged_at")) else "parado"
                self.store.save_pull_request(pr_state)
                self.store.log(repo, pr_state["number"], "babysit_parado")
        log.info("%s: issues com `%s`: %s · PRs com `%s`: %s · babysit: %s", repo, label, numbers(labeled),
                 review_label, numbers(i["number"] for i in reviews), numbers(babysits))
        for item in labeled.values():
            self.dispatch(("issue", repo, item["number"]), self.handle_issue, repo, item, label)
        for item in babysits.values():
            self.dispatch(("babysit", repo, item["number"]), self.handle_babysit, repo, item, babysit_label)
        if config.profile(self.data, repo)["fluxo"] == "nb":
            try:
                self.nbflow.tick(repo, cfg)
            except Exception:  # noqa: BLE001 - a fila do nb não pode derrubar o resto da volta
                log.exception("%s: fluxo nb", repo)
        for item in reviews:
            if item["number"] in babysits:
                self.gh.remove_label(repo, item["number"], review_label)
                continue
            self.dispatch(("review", repo, item["number"]), self.handle_review, repo, item, review_label)
        self.cleanup(repo, cfg, set(labeled) | set(babysits) | {i["number"] for i in reviews})

    # Limpeza de disco
    def cleanup(self, repo: str, cfg: dict, labeled: set[int]) -> None:
        """Fim da PR ou da entrega: apaga a worktree que ninguém usa mais (a cada 10 min). Disco
        abaixo de `disco_minimo_gb`: na hora, e também as cópias abandonadas dos agentes."""
        now = time.monotonic()
        try:
            low = cleanup.free_gb(cfg["caminho"]) < float(self.data.get("disco_minimo_gb", 5))
        except OSError:
            return  # clone ainda não existe
        if now - self.swept.get(repo, -1e9) < (120 if low else 600):
            return
        self.swept[repo] = now
        needed = (labeled | {k[2] for k in self.busy() if k[1] == repo}
                  | {i["number"] for i in self.store.active() if i["repo"] == repo}
                  | {p["number"] for p in self.store.active_pull_requests() if p["repo"] == repo})
        try:
            removed, kept = cleanup.sweep_ckbot(cfg["caminho"], needed)
            if low:
                log.warning("%s: disco com menos de %s GB livres; limpando cópias abandonadas", repo,
                            self.data.get("disco_minimo_gb", 5))
                more_removed, more_kept = cleanup.sweep_abandoned(
                    self.data.get("limpeza_abandonadas", ["/tmp/opencode/*", "/tmp/eval-*"]))
                removed, kept = removed + more_removed, kept + more_kept
        except Exception:  # noqa: BLE001 - limpeza não pode derrubar a volta
            log.exception("%s: limpeza de disco", repo)
            return
        if removed or kept:
            log.info("%s: limpeza apagou %s; ficaram %s (livre: %.1f GB)", repo, ", ".join(removed) or "nada",
                     ", ".join(kept) or "nada", cleanup.free_gb(cfg["caminho"]))

    # Trava das labels
    def owner_labeled(self, repo: str, number: int, label: str, action: str = "label") -> bool:
        allowed, who = access.label_allowed(self.data, repo, self.gh.events(repo, number), label, action)
        if not allowed and action in ("review", "babysit") and (who or "").lower() == self.me:
            allowed = True  # o próprio bot pediu o review/babysit da PR que abriu
        if not allowed:
            self.gh.remove_label(repo, number, label)
            if action == "review":
                text = ONLY_REVIEWERS
            elif action == "babysit":
                text = ONLY_BABYSITTERS
            else:
                text = ONLY_OWNER
            self.gh.comment(repo, number, self.t(repo, text, label=label))
            self.store.log(repo, number, "label_recusada", who, {"label": label})
        return who if allowed else None  # quem colocou (verdadeiro) ou None

    # Issues
    def conversation(self, repo: str, comments: list[dict]) -> list[dict]:
        out = []
        for c in comments:
            login = c["user"]["login"]
            if from_bot(self.data, repo, self.me, c):
                continue
            out.append({"id": c["id"], "login": login, "body": c["body"],
                        "cargo": config.role_of(self.data, repo, login)})
        return out

    def handle_issue(self, repo: str, item: dict, label: str) -> None:
        number = item["number"]
        issue = self.store.issue(repo, number)
        first = False
        if not issue["ativa"]:
            who = self.owner_labeled(repo, number, label)
            if not who:
                log.info("%s#%s: label não foi posta por um dono; removida", repo, number)
                return
            issue["pedido_por"] = who
            log.info("%s#%s: ativada", repo, number)
            self.gh.comment(repo, number, self.t(repo, LOOKING, fase=issue["fase"]))
            first = issue["ultimo_comentario"] == 0 and issue["fase"] == "triagem"
            issue["ativa"] = True
            self.store.log(repo, number, "ativada")
        if issue["fase"] == "validacao" and issue.get("pr") and self.review_pending(repo, issue["pr"]):
            # a validação abre pelo review: espera ele acabar (sem ler comentários, que ficam para depois)
            if not self.store.logged(repo, number, "esperando_review", {"pr": issue["pr"]}):
                self.gh.comment(repo, number, self.t(
                    repo, "{who} · a validação espera o review da PR #{pr} terminar: o resultado dele abre a "
                    "mensagem do Gate 2.", who=tag("ck-vigia"), pr=issue["pr"]))
                self.store.log(repo, number, "esperando_review", None, {"pr": issue["pr"]})
            self.store.save(issue)
            log.info("%s#%s: esperando o review da PR #%s para validar", repo, number, issue["pr"])
            return
        talk = self.conversation(repo, self.gh.comments(repo, number, issue["ultimo_comentario"]))
        with_role = [c for c in talk if c["cargo"]]
        if with_role:
            issue["pedido_por"] = with_role[-1]["login"]  # os commits do passo saem no nome dele
        if talk:
            issue["ultimo_comentario"] = max(c["id"] for c in talk)
        if not first and issue["aguardando"] and not with_role:
            self.store.save(issue)  # só conversa sem cargo: guarda e espera
            log.info("%s#%s: fase %s, aguardando resposta de quem tem cargo", repo, number, issue["fase"])
            return
        notes = self.apply_instructions(repo, issue, with_role)
        if not issue["ativa"]:
            log.info("%s#%s: pausada por comentário", repo, number)
            return
        if issue["fase"] == "pronto":  # só merge (pedido do dono) acontece aqui
            if notes:
                self.gh.comment(repo, number, tag("ck-vigia") + "\n\n" + "".join(f"> {n}\n" for n in notes))
            log.info("%s#%s: pronta, nada a fazer", repo, number)
            self.store.save(issue)
            return
        review = None
        if issue["fase"] == "validacao" and issue.get("pr"):
            review = self.last_review(repo, issue["pr"])
        self.run_phase(repo, item, issue, talk, notes, first, review)

    def apply_instructions(self, repo: str, issue: dict, with_role: list[dict]) -> list[str]:
        if not with_role:
            return []
        raw = orchestrator.interpret(self.ask_orchestrator, with_role, self.data, repo,
                                     issue["fase"], config.PHASES)
        valid, notes = orchestrator.validate(raw, self.data, repo, issue["fase"], set(self.engines))
        for item in valid:
            if item["tipo"] == "modelo":
                for phase in item["fases"]:
                    issue["modelos"][phase] = item["modelo"]
                    if item.get("esforco"):
                        issue["esforcos"][phase] = item["esforco"]
                effort = f" (effort {item['esforco']})" if item.get("esforco") else ""
                notes.append(self.t(repo, "Modelo de {fases}: {modelo}{effort}.", fases=", ".join(item["fases"]),
                                    modelo=item["modelo"], effort=effort))
            elif item["tipo"] == "esforco":
                for phase in item["fases"]:
                    issue["esforcos"][phase] = item["esforco"]
                notes.append(self.t(repo, "Effort de {fases}: {esforco}.", fases=", ".join(item["fases"]),
                                    esforco=item["esforco"]))
            elif item["tipo"] == "pausar":
                issue["ativa"] = False
                self.gh.remove_label(repo, issue["number"], config.repo(self.data, repo).get("label", "ckbot"))
                self.gh.comment(repo, issue["number"], self.t(
                    repo, "{who} · Pausado. Recoloque a label para retomar.", who=tag("ck-vigia")))
            elif item["tipo"] == "fechar":
                self.gh.comment(repo, issue["number"], self.t(
                    repo, "{who} · fechando a issue, como pedido.", who=tag("ck-vigia")))
                self.gh.close_issue(repo, issue["number"])
                issue["ativa"] = False  # fechada: o vigia para de olhar
                self.store.log(repo, issue["number"], "fechada")
            elif item["tipo"] in ("merge", "release"):
                self.store.save(issue)
                if self.merge_and_tag(repo, issue["number"], item["tag"], merge=item["tipo"] == "merge"):
                    step.apply_footer(self.gh, repo, issue["number"], issue,
                                      {"fase": "pronto", "proxima": None, "aguardando": False})
            elif item["tipo"] == "pular" and item.get("fase") in PHASE_ORDER:
                position = PHASE_ORDER.index(item["fase"])
                if issue["fase"] == item["fase"] and position + 1 < len(PHASE_ORDER):
                    issue["fase"] = PHASE_ORDER[position + 1]
                    notes.append(self.t(repo, "Fase {fase} pulada.", fase=item["fase"]))
        self.store.save(issue)
        self.store.log(repo, issue["number"], "instrucoes", None, {"validas": valid, "avisos": notes})
        return notes

    def handle_babysit(self, repo: str, item: dict, label: str) -> None:
        self.babysit_step(repo, item, label)
        self.sync_ready_label(repo, item["number"])

    def sync_ready_label(self, repo: str, number: int) -> None:
        """PR do babysit sem achado pendente nem pergunta aberta ganha a label de pronto; perde
        quando um achado novo ou um commit novo reabre o ciclo. Só chama o GitHub na transição."""
        state = self.store.pull_request(repo, number)
        if not state.get("ativa"):
            return
        ready_label = config.repo(self.data, repo).get("ready_label", "ckbot:pronto")
        key = (repo, number)
        if state.get("fase") == "limpo":
            if key not in self.ready_marked:
                self.gh.add_labels(repo, number, [ready_label])
                self.ready_marked.add(key)
                self.store.log(repo, number, "babysit_pronto")
        elif key in self.ready_marked or key not in self.ready_seen:
            self.gh.remove_label(repo, number, ready_label)  # 404 (não estava lá) é ignorado
            self.ready_marked.discard(key)
        self.ready_seen.add(key)

    def babysit_step(self, repo: str, item: dict, label: str) -> None:
        number = item["number"]
        cfg = config.repo(self.data, repo)
        pr = self.gh.pr(repo, number)
        if pr.get("state") in ("closed",):
            state = self.store.pull_request(repo, number)
            state.update(ativa=False, fase="concluido")
            self.store.save_pull_request(state)
            return
        who = self.owner_labeled(repo, number, label, "babysit")
        if not who:
            return
        author = ((pr.get("user") or {}).get("login") or "").lower()
        if not access.can(self.data, repo, author, "babysit"):
            self.gh.remove_label(repo, number, label)
            self.gh.comment(repo, number, self.t(repo, ONLY_BABYSITTERS, label=label))
            return
        head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
        if head_repo != repo:
            self.gh.remove_label(repo, number, label)
            self.gh.comment(repo, number, self.t(repo, ONLY_BABYSITTERS, label=label))
            return
        state = self.store.pull_request(repo, number)
        if not state["ativa"]:
            state.update(ativa=True, autor=author, pedido_por=who)
            if state["fase"] in ("bloqueado", "parado", "concluido"):
                state.update(rodadas=0, review_falhou=None,
                             fase="corrigindo" if babysit.pending(state["achados"]) else "limpo")
            self.store.log(repo, number, "babysit_ativado", who)
            self.store.save_pull_request(state)
        head_sha = pr["head"]["sha"]
        if state.get("head_sha") and state["head_sha"] != head_sha:
            state["rodadas"] = 0  # push humano: zera o limite de loop automático
            state["review_falhou"] = None
        if (state.get("reviewed_sha") != head_sha
                and state.get("review_falhou") != head_sha):
            try:
                findings = self.review_pr(repo, number, pr, cfg, state.get("reviewed_sha"),
                                           babysit.ledger_text(state))
            except Exception as error:  # noqa: BLE001 - worktree/rede não podem sumir no log
                state.update(fase="aguardando_humano", review_falhou=head_sha,
                             falhas=int(state.get("falhas", 0)) + 1)
                self.store.save_pull_request(state)
                self.store.log(repo, number, "babysit_erro", None, {"erro": str(error), "fase": "review"})
                self.gh.comment(repo, number, self.t(repo, "{who} · o review falhou antes de rodar:\n\n```\n{error}\n```",
                                                     who=tag("ck-revisor"), error=error))
                return
            if findings is None:
                state.update(fase="aguardando_humano", head_sha=head_sha,
                             review_falhou=head_sha, falhas=int(state.get("falhas", 0)) + 1)
                self.store.save_pull_request(state)
                return
            threads = self.gh.review_threads(repo, number)
            state["achados"] = babysit.merge_threads((state.get("achados") or []) + findings, threads)
            state["head_sha"] = head_sha
            state["reviewed_sha"] = head_sha
            state["review_falhou"] = None
            state["fase"] = "corrigindo" if babysit.pending(state["achados"]) else "limpo"
            self.store.save_pull_request(state)
            self.store.log(repo, number, "babysit_review", None,
                           {"fase": state["fase"], "achados": len(state["achados"])})
            return
        state = self.store.pull_request(repo, number)
        before = {f["thread_id"]: f.get("ultimo_comentario_id")
                  for f in state["achados"] if f.get("thread_id")}
        state["achados"] = babysit.merge_threads(state["achados"], self.gh.review_threads(repo, number))
        human_new = any(
            f.get("ultimo_autor") == "humano" and f.get("thread_id")
            and f.get("ultimo_comentario_id") != before.get(f["thread_id"])
            for f in state["achados"]
        )
        if human_new:
            state["rodadas"] = 0
            if state["fase"] in ("bloqueado", "aguardando_humano"):
                state["fase"] = "corrigindo"
            self.store.save_pull_request(state)
        if state["fase"] == "corrigindo":
            limit = config.profile(self.data, repo).get("babysit_rodadas")
            if limit and int(state.get("rodadas", 0)) >= limit:
                state["fase"] = "bloqueado"
                self.store.save_pull_request(state)
                self.gh.comment(repo, number, self.t(repo, BLOCKED, who=tag("ck-watchdog"), n=limit))
                return
            if babysit.pending(state["achados"]):
                try:
                    self.run_fixer(repo, number, cfg, state, pr)
                except Exception as error:  # noqa: BLE001 - worktree/rede não podem sumir no log
                    state["falhas"] = int(state.get("falhas", 0)) + 1
                    state["fase"] = "aguardando_humano"
                    self.store.save_pull_request(state)
                    self.store.log(repo, number, "babysit_erro", None,
                                   {"erro": str(error), "fase": "corrigindo"})
                    self.gh.comment(repo, number, self.t(repo, "{who} · o fixer falhou antes de rodar:\n\n```\n{error}\n```",
                                                         who=tag("ck-babysitter"), error=error))
                return
        if state["fase"] in ("limpo", "aguardando_humano"):
            threads = self.gh.review_threads(repo, number)
            state["achados"] = babysit.merge_threads(state["achados"], threads)
            if babysit.pending(state["achados"]):
                state["fase"] = "corrigindo"
                state["rodadas"] = 0
            else:
                state["fase"] = "aguardando_humano" if any(
                    f.get("status") == "nota" for f in state["achados"]) else "limpo"
            self.store.save_pull_request(state)

    def run_fixer(self, repo: str, number: int, cfg: dict, state: dict, pr: dict) -> None:
        head = pr["head"]
        with self.git_lock:
            cwd, branch = step.ensure_pr_worktree(cfg, number, head["ref"], head["sha"])
            requester = state.get("autor")
            if requester:
                step.set_author(cwd, *self.author(requester))
        name, model = step.pick_model(self.data, {"modelos": {}}, "execucao", self.engines)
        engine, spec = self.engines[model["motor"]], model_spec(name, model)
        if state.get("modelo") and state["modelo"] != name:
            state["sessao"] = None
        fresh = not state.get("sessao")
        session = state.get("sessao")
        if fresh:
            session = engine.start(f"{repo}#{number} babysit", cwd, spec)
            state["sessao"] = session
            state["modelo"] = name
            self.store.save_pull_request(state)
        pedido = state.get("pedido_por") or requester or "?"
        trailer = f"Ckbot: ck-babysitter · sessão {session} · {name}\nPedido-por: @{pedido}"
        prompt = babysit.build_fixer_prompt(
            state, requester or "?", repo, cwd, branch, trailer, head["ref"], pr.get("title") or "",
            pr.get("body") or "", skill=config.harness(self.data, repo, "babysit"),
            refute=config.harness(self.data, repo, "refutar"),
            report="English" if self.lang(repo) == "en" else "pt-BR")
        prompt += texts.language_note(self.lang(repo))
        self.store.log(repo, number, "babysit_fix", None,
                       {"fase": "corrigindo", "modelo": name, "motor": model["motor"], "sessao": session, "cwd": cwd})
        try:
            session, reply = engine.run(prompt, spec, cwd, session, f"{repo}#{number} babysit", fresh=fresh)
        except EngineError as error:
            state["falhas"] = int(state.get("falhas", 0)) + 1
            if state.get("sessao"):
                state["sessao"] = None
                state["modelo"] = None
                state["fase"] = "corrigindo"
                self.store.save_pull_request(state)
                self.store.log(repo, number, "babysit_erro", None,
                               {"erro": str(error), "fase": "corrigindo", "reconstruir": True})
                self.gh.comment(repo, number, self.t(
                    repo, "{who} · a sessão do fixer não pôde ser retomada; na próxima volta reconstruo o contexto "
                    "pelo ledger.", who=tag("ck-babysitter")))
            else:
                state["fase"] = "aguardando_humano"
                self.store.save_pull_request(state)
                self.store.log(repo, number, "babysit_erro", None, {"erro": str(error), "fase": "corrigindo"})
                self.gh.comment(repo, number, self.t(repo, "{who} · o fixer falhou nesta rodada:\n\n```\n{error}\n```",
                                                     who=tag("ck-babysitter"), error=error))
            return
        state["sessao"] = session
        state["rodadas"] = int(state.get("rodadas", 0)) + 1
        pr = self.gh.pr(repo, number)
        state["head_sha"] = pr["head"]["sha"]
        state["achados"] = babysit.merge_threads(state["achados"], self.gh.review_threads(repo, number))
        state["achados"] = babysit.merge_general_comments(state["achados"], self.gh.comments(repo, number))
        limit = config.profile(self.data, repo).get("babysit_rodadas")
        stalled = False
        if pr["head"]["sha"] != state.get("reviewed_sha"):
            state["fase"] = "revisando"
        elif babysit.pending(state["achados"]):
            # sem commit novo e ainda com achado pendente: girar de novo só gastaria cota
            stalled = not (limit and state["rodadas"] >= limit)
            state["fase"] = "aguardando_humano" if stalled else "bloqueado"
        elif any(f.get("status") == "nota" for f in state["achados"]):
            state["fase"] = "aguardando_humano"
        else:
            state["fase"] = "limpo"
        self.store.save_pull_request(state)
        self.store.log(repo, number, "babysit_fix_fim", None,
                       {"fase": state["fase"], "rodadas": state["rodadas"], "sessao": session})
        self.gh.comment(repo, number, self.t(repo, "{who} · rodada de correção\n\n{reply}",
                                             who=tag("ck-babysitter", session, name), reply=reply))
        if state["fase"] == "bloqueado":
            self.gh.comment(repo, number, self.t(repo, BLOCKED, who=tag("ck-watchdog"), n=limit))
        elif stalled:
            self.gh.comment(repo, number, self.t(repo, STALLED, who=tag("ck-watchdog")))

    def review_pending(self, repo: str, pr: int) -> bool:
        """Review da PR na fila (label ainda lá) ou rodando."""
        if ("review", repo, pr) in self.busy():
            return True
        label = config.repo(self.data, repo).get("review_label", "ckbot:review")
        return any(i["number"] == pr for i in self.gh.labeled(repo, label))

    def last_review(self, repo: str, pr: int) -> tuple[int, str, str] | None:
        """Achados do último review da PR (os guardados; review antigo: o relatório na PR)."""
        refute = config.harness(self.data, repo, "refutar")
        stored = self.store.last_log(repo, pr, "review")
        if stored and stored.get("achados") is not None:
            return pr, findings_text(stored["achados"]), refute
        found = [c["body"] for c in self.gh.comments(repo, pr) if "· review ·" in (c["body"] or "")]
        return (pr, found[-1].replace(BOT_MARK, "").strip(), refute) if found else None

    def request_review(self, repo: str, number: int, issue: dict) -> None:
        """PR nova da issue: coloca a label de review uma vez (o review roda na volta seguinte)."""
        pr = self.gh.pr_for_issue(repo, number)
        if pr is None or issue.get("pr") == pr["number"]:
            return
        issue["pr"] = pr["number"]
        label = config.repo(self.data, repo).get("review_label", "ckbot:review")
        self.gh.add_labels(repo, pr["number"], [label])
        self.gh.comment(repo, number, self.t(
            repo, "{who} · a PR #{pr} está aberta e coloquei `{label}` nela: o review roda numa sessão nova, sem o "
            "contexto desta issue.", who=tag("ck-vigia"), pr=pr["number"], label=label))
        log.info("%s#%s: review pedido na PR #%s", repo, number, pr["number"])

    def merge_and_tag(self, repo: str, number: int, tag: str, merge: bool = True) -> bool:
        """Merge da PR da issue (se `merge`) e, se pedido, tag e release; comenta cada passo na issue.
        PR já mergeada: pula o merge e a tag sai do commit do merge."""
        say = lambda template, **kw: self.gh.comment(  # noqa: E731 (`tag` aqui é a versão)
            repo, number, "🤖 **ck-release** · " + self.t(repo, template, **kw))
        pr = self.gh.pr_for_issue(repo, number)
        if pr is not None and not merge:
            say("a PR #{pr} ainda está aberta: peça o merge antes (ou \"mergeia e gera a tag\").", pr=pr["number"])
            return False
        if pr is not None:
            say("mergeando a PR #{pr} (`{head}` → `{base}`)...", pr=pr["number"], head=pr["head"]["ref"],
                base=pr["base"]["ref"])
            log.info("%s#%s: mergeando a PR #%s", repo, number, pr["number"])
            try:
                sha = self.gh.merge_pr(repo, pr["number"], config.repo(self.data, repo).get("merge_metodo", "merge"))
            except Exception as error:  # noqa: BLE001 - conflito, check falhando, revisão pendente
                say("o GitHub recusou o merge da PR #{pr}:\n\n```\n{error}\n```", pr=pr["number"], error=error)
                return False
            say("PR #{pr} mergeada (`{sha}`).", pr=pr["number"], sha=sha[:7])
            self.store.log(repo, number, "merge", None, {"pr": pr["number"], "sha": sha})
        else:
            done = self.gh.merged_pr_for_issue(repo, number)
            if done is not None:
                sha = done["merge_commit_sha"]
                say("a PR #{pr} já está mergeada (`{sha}`); sigo para a tag." if tag else
                    "a PR #{pr} já está mergeada (`{sha}`).", pr=done["number"], sha=sha[:7])
            elif merge:
                say("não achei PR aberta nem mergeada desta issue (branch `{n}-...`). Nada mergeado.", n=number)
                return False
            else:
                base = config.repo(self.data, repo).get("base", "main")
                sha = self.gh.branch_sha(repo, base)
                say("esta issue não tem PR: a tag sai do topo da `{base}` (`{sha}`).", base=base, sha=sha[:7])
        if not tag:
            return True
        if not config.profile(self.data, repo)["tag_no_merge"]:
            say("tags estão desligadas neste repositório; fiz só o merge.")
            return True
        if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
            tag = next_tag(self.gh.tags(repo))
        say("criando a tag `{tag}` em `{sha}` e a release...", tag=tag, sha=sha[:7])
        try:
            self.gh.create_tag(repo, tag, sha)
            link = self.gh.create_release(repo, tag)
        except Exception as error:  # noqa: BLE001 - tag que já existe, token sem permissão
            say("a tag `{tag}` falhou:\n\n```\n{error}\n```", tag=tag, error=error)
            return True
        say("tag `{tag}` e release criadas: {link}", tag=tag, link=link)
        self.store.log(repo, number, "tag", None, {"tag": tag, "sha": sha})
        log.info("%s#%s: tag %s criada", repo, number, tag)
        return True

    def ask_orchestrator(self, prompt: str) -> str:
        name = self.data["orquestrador"]
        model = self.data["modelos"][name]
        cwd = next(iter(self.data["repos"].values()))["caminho"]
        return self.engines[model["motor"]].run(prompt, model_spec(name, model), cwd,
                                                title="ckbot orquestrador")[1]

    def author(self, login: str) -> tuple[str, str]:
        """(nome, e-mail noreply do GitHub) do login: o commit fica ligado à conta dele."""
        if login not in self.authors:
            profile = self.gh.user(login)
            self.authors[login] = (profile.get("name") or login,
                                   f"{profile['id']}+{login}@users.noreply.github.com")
        return self.authors[login]

    def run_phase(self, repo, item, issue, talk, notes, first, review=None) -> None:
        number, phase = item["number"], issue["fase"]
        cfg = config.repo(self.data, repo)
        name, model = step.pick_model(self.data, issue, phase, self.engines)
        engine, spec = self.engines[model["motor"]], model_spec(name, model)
        key = f"{phase}:{name}"
        role = ROLE.get(phase, "ck-vigia")
        with self.git_lock:
            cwd, branch = step.ensure_worktree(cfg, number, item["title"])
            requester = issue.get("pedido_por")
            if requester:
                step.set_author(cwd, *self.author(requester))
        # caiu no meio desta fase? (último registro é um início sem fim)
        last = self.store.last_event(repo, number, ("passo_inicio", "passo", "erro", "limite"))
        resuming = bool(last and last[0] == "passo_inicio" and last[2].get("fase") == phase)
        session = issue["sessoes"].get(key)
        fresh = session is None
        if fresh:  # sessão criada antes de rodar: o id sai no aviso e fica salvo se o bot cair
            session = engine.start(f"{repo}#{number} {phase}", cwd, spec)
            issue["sessoes"][key] = session
        issue["aguardando"] = False  # trabalhando: se cair, a próxima volta retoma
        self.store.save(issue)
        self.store.log(repo, number, "passo_inicio", None, {"fase": phase, "modelo": name, "sessao": session})
        effort = f" ({model['esforco']})" if model.get("esforco") else ""
        who = tag(role, session, f"{name}{effort}")
        skill = config.harness(self.data, repo, phase)
        trailer = f"Ckbot: {role} · sessão {session} · {name}" + (f"\nPedido-por: @{requester}" if requester else "")
        prompt = step.build_prompt(
            repo=repo, issue_data=item, phase=phase, skill=skill,
            cwd=cwd, branch=branch, conversation=talk, notes=notes,
            prints=self.data["prints"]["modo"], first=first, review=review, trailer=trailer,
        ) + texts.language_note(self.lang(repo))
        log.info("%s#%s: rodando fase %s com %s (sessão %s)", repo, number, phase, name, session)
        doing = self.t(repo, DOING[phase]) if phase in DOING else self.t(repo, "na fase {phase}", phase=phase)
        if resuming:
            since = time.strftime("%H:%M", time.localtime(last[1]))
            self.gh.comment(repo, number, self.t(
                repo, "{who} · caí no meio da fase `{phase}` (começada às {since}) e estou retomando agora, na "
                "mesma sessão.", who=who, phase=phase, since=since))
        else:
            author = self.t(repo, ", commits no nome de @{requester}", requester=requester) if requester else ""
            self.gh.comment(repo, number, self.t(
                repo, "{who} · começando a fase `{phase}`: {doing}. Skill `{skill}`, branch `{branch}`{author}. "
                "Respondo aqui quando terminar.", who=who, phase=phase, doing=doing, skill=skill, branch=branch,
                author=author))
        started = time.monotonic()
        try:
            session, reply = engine.run(prompt, spec, cwd, session, f"{repo}#{number} {phase}", fresh=fresh)
        except LimitReached:
            self.store.log(repo, number, "limite", None, {"fase": phase})
            if self.data["claude"].get("ao_bater_limite") == "opencode" and "opencode" in self.engines:
                issue["modelos"][phase] = next(n for n, m in self.data["modelos"].items() if m["motor"] == "opencode")
                notes.append(self.t(repo, "A assinatura do Claude bateu o limite; esta fase passou para o OpenCode."))
                self.store.save(issue)
                return self.run_phase(repo, item, issue, talk, notes, first, review)
            log.warning("%s#%s: assinatura do Claude no limite", repo, number)
            self.gh.comment(repo, number, self.t(
                repo, "{who} · A assinatura do Claude bateu o limite de uso. Volto quando liberar.", who=who))
            issue["aguardando"] = True
            self.store.save(issue)
            return None
        except EngineError as error:
            log.error("%s#%s: motor falhou na fase %s: %s", repo, number, phase, error)
            self.gh.comment(repo, number, self.t(
                repo, "{who} · O motor falhou nesta fase e parei aqui:\n\n```\n{error}\n```", who=who, error=error))
            self.store.log(repo, number, "erro", None, {"erro": str(error), "fase": phase})
            issue["aguardando"] = True
            self.store.save(issue)
            return None
        minutes = int((time.monotonic() - started) // 60)
        who = tag(role, session, f"{name}{effort}")
        header = (self.t(repo, "{who} · fase `{phase}` · {minutes} min", who=who, phase=phase, minutes=minutes)
                  + "\n\n" + "".join(f"> {n}\n" for n in notes))
        self.gh.comment(repo, number, header + ("\n" if notes else "") + reply)
        issue["sessoes"][key] = session
        step.apply_footer(self.gh, repo, number, issue, step.parse_footer(reply))
        self.request_review(repo, number, issue)
        self.store.save(issue)
        self.store.log(repo, number, "passo", None, {"fase": phase, "modelo": name, "motor": model["motor"],
                                                      "sessao": session, "cwd": cwd})
        log.info("%s#%s: fase %s respondida na issue (sessão %s, %s)", repo, number, phase, session, model["motor"])
        return None

    # Review por label
    def post_findings(self, repo: str, number: int, findings: list[dict], who: str,
                      sha: str | None = None) -> None:
        """Um comentário por achado, preso ao arquivo e à linha; fora do diff, comentário solto com o caminho."""
        sha = sha or self.gh.pr(repo, number)["head"]["sha"]
        for f in findings:
            where = f"`{f.get('arquivo', '?')}:{f.get('linha', '?')}`"
            body = self.t(repo, "{who} · achado `{sev}` · {title}\n\n{detail}", who=who, sev=f.get("severidade", "?"),
                          title=f.get("titulo", ""), detail=f.get("detalhe", ""))
            try:
                created = self.gh.review_comment(repo, number, sha, f["arquivo"], int(f["linha"]), body)
                f["comment_id"] = created.get("id")
                f["url"] = created.get("html_url")
            except Exception:  # noqa: BLE001 - linha fora do diff, arquivo que não existe
                created = self.gh.comment(repo, number, f"{where} · {body}") or {}
                f["comment_id"] = created.get("id")
                f["url"] = created.get("html_url")

    def review_pr(self, repo: str, number: int, pr: dict, cfg: dict,
                  previous_sha: str | None = None, ledger: str = "",
                  reuse_session: bool = False) -> list[dict] | None:
        """Review no head da PR; posta os achados e devolve a lista."""
        name, model = step.pick_model(self.data, {"modelos": {}, "esforcos": self.data.get("esforcos", {})},
                                      "review", self.engines)
        engine, spec = self.engines[model["motor"]], model_spec(name, model)
        head = pr["head"]
        with self.git_lock:
            cwd, branch = step.ensure_pr_worktree(cfg, number, head["ref"], head["sha"])
        last = self.store.last_event(repo, number, ("review_inicio", "review"))
        fell = bool(last and last[0] == "review_inicio")
        # Review de novo na mesma PR (label `ckbot:review`): retoma a sessão do último review que
        # terminou, mesmo modelo e mesmo effort, e revisa só o que mudou. Babysit: sessão nova.
        prev = self.store.last_log(repo, number, "review") or {}
        reuse = (reuse_session and bool(prev.get("sessao")) and prev.get("motor") == model["motor"]
                 and prev.get("modelo") == name and prev.get("esforco") == model.get("esforco"))
        fell_session = (last[2].get("sessao") if fell and model["motor"] == "opencode" and not reuse
                        and last[2].get("modelo") == name and last[2].get("esforco") == model.get("esforco")
                        else None)  # o review seguiu rodando no OpenCode: reconecta em vez de refazer
        session = (prev["sessao"] if reuse else fell_session
                   or engine.start(f"{repo}#{number} review", cwd, spec))
        log.info("%s#%s: review com %s (sessão %s%s)", repo, number, name, session,
                 ", retomada" if reuse else "")
        self.store.log(repo, number, "review_inicio", None, {"modelo": name, "sessao": session,
                                                              "esforco": model.get("esforco")})
        issue_number = self.store.issue_for_pr(repo, number)
        effort = f" ({model['esforco']})" if model.get("esforco") else ""
        who = tag("ck-revisor", session, f"{name}{effort}")
        again = (self.t(repo, "continuando na sessão do review anterior, só no que mudou. ") if reuse else
                 self.t(repo, "caí no meio do review anterior e estou retomando a mesma sessão. ") if fell_session else
                 self.t(repo, "caí no meio do review anterior e estou recomeçando numa sessão nova. ") if fell else "")
        self.gh.comment(repo, number, self.t(
            repo, "{who} · {again}revisando a PR: comento aqui cada achado no arquivo; quem refuta e corrige é o "
            "ckbot que acompanha a PR.", who=who, again=again))
        if issue_number:
            self.gh.comment(repo, issue_number, self.t(
                repo, "{who} · {again}revisando a PR #{n}. Os achados saem na PR.", who=who, again=again, n=number))
        scope = ("Revise o diff inteiro." if not previous_sha
                 else f"Foque no diff desde {previous_sha}; não repita achados já no ledger.")
        rules = (
            "Só revise: não corrija nada, não refute, "
            "não faça commit, merge nem deploy, e não comente na PR você mesmo (o ckbot posta cada "
            "achado separado, no arquivo e na linha; quem refuta e corrige é o ckbot que acompanha a PR). "
            # o review levava 20-40 min rodando vitest, build, preview e Playwright (medido em 03/12)
            "Review é leitura: leia o diff e o código em volta. NÃO rode a suíte de testes inteira, build, "
            "typecheck do projeto, preview, servidor nem navegador: quem valida com testes e prints é quem "
            "acompanha a PR. Só se precisar confirmar um achado, rode o teste do arquivo mexido. "
            "Termine a resposta com TODOS os achados neste JSON, um item por achado:\n"
            '{"achados": [{"severidade": "alta|media|baixa", "arquivo": "<caminho no repo>", '
            '"linha": <linha no arquivo novo>, "titulo": "<uma linha>", "detalhe": "<o problema, '
            'o cenário que quebra e a sugestão>"}]}\n'
            'Sem achados: {"achados": []}.'
        )
        fresh_prompt = (
            f"Você é o ckbot revisor. Revise a PR {repo}#{number} com a skill "
            f"`{config.harness(self.data, repo, 'review')}`. " + rules + " "
            f"Workspace: {cwd} (head {head['sha']}). {scope} "
            f"Ledger anterior (não repita achados já registrados):\n{ledger or '(vazio)'}\n"
        )
        since = f"o commit `{prev['sha']}`" if prev.get("sha") else "o seu último review"
        prompt = fresh_prompt if not reuse else (
            f"A PR {repo}#{number} recebeu commits novos desde {since}. Atualize a branch da PR e "
            "revise só o que mudou desde então (o resto você já revisou nesta sessão). Não repita "
            "achados do review anterior: devolva só os novos. " + rules
        )
        prompt += texts.language_note(self.lang(repo))
        engine_failed = False
        try:
            try:
                session, reply = engine.run(prompt, spec, cwd, session, f"{repo}#{number} review",
                                            fresh=not reuse)
            except EngineError:
                if not reuse:
                    raise
                # ponytail: a sessão antiga sumiu (apagada, outro servidor): refaz do zero uma vez
                session = engine.start(f"{repo}#{number} review", cwd, spec)
                who = tag("ck-revisor", session, f"{name}{effort}")
                session, reply = engine.run(fresh_prompt, spec, cwd, session,
                                            f"{repo}#{number} review", fresh=True)
        except EngineError as error:
            engine_failed = True
            reply = f"O review falhou:\n\n```\n{error}\n```"
        header = f"{who} · review"
        findings = parse_findings(reply)
        if findings is None and not engine_failed:
            retry = ("Sua resposta não terminou com o bloco JSON de achados. Responda APENAS com "
                     'um bloco ```json contendo {"achados": [...]} e nada depois.')
            session, retry_reply = engine.run(retry, spec, cwd, session,
                                              f"{repo}#{number} review", fresh=False)
            findings = parse_findings(retry_reply)
            if findings is not None:
                reply = retry_reply
        if findings is None:
            clean = strip_json_block(reply)
            self.gh.comment(repo, number, self.t(
                repo, "{header}\n\n{clean}\n\nNão consegui estruturar os achados; o relatório acima ficou sem o "
                "bloco JSON.", header=header, clean=clean))
            self.store.log(repo, number, "review", None, {"fase": "review", "modelo": name,
                                                           "motor": model["motor"], "sessao": session,
                                                           "cwd": cwd, "sha": head["sha"],
                                                           "esforco": model.get("esforco"), "achados": None})
            return None
        self.post_findings(repo, number, findings, who, head["sha"])
        counts = {}
        for f in findings:
            counts[f.get("severidade", "?")] = counts.get(f.get("severidade", "?"), 0) + 1
        summary = ", ".join(f"{n} {sev}" for sev, n in counts.items()) or self.t(repo, "nenhum")
        self.gh.comment(repo, number, self.t(
            repo, "{header}\n\n{n} achado(s) ({summary}), cada um comentado no arquivo. Quem refuta e corrige é o "
            "ckbot da issue.", header=header, n=len(findings), summary=summary))
        threads = self.gh.review_threads(repo, number)
        thread_by_comment = {}
        for t in threads:
            nodes = (t.get("comments") or {}).get("nodes") or []
            if nodes:
                thread_by_comment[nodes[0].get("databaseId")] = t["id"]
        for f in findings:
            f["origem"] = "ckbot"
            f["status"] = "pendente"
            f["id"] = f"ckbot:{f.get('comment_id')}"
            f["thread_id"] = thread_by_comment.get(f.get("comment_id"))
        self.store.log(repo, number, "review", None, {"fase": "review", "modelo": name,
                                                       "motor": model["motor"], "sessao": session,
                                                       "cwd": cwd, "sha": head["sha"],
                                                       "esforco": model.get("esforco"), "achados": findings})
        if issue_number:
            self.gh.comment(repo, issue_number, self.t(
                repo, "{who} · review da PR #{n} terminou; o relatório está na PR.", who=who, n=number))
        log.info("%s#%s: review respondido na PR (sessão %s, %s)", repo, number, session, model["motor"])
        return findings

    def handle_review(self, repo: str, item: dict, label: str) -> None:
        number = item["number"]
        if not self.owner_labeled(repo, number, label, "review"):
            return
        pr = self.gh.pr(repo, number)
        self.review_pr(repo, number, pr, config.repo(self.data, repo), reuse_session=True)
        self.gh.remove_label(repo, number, label)  # recolocar a label roda de novo
