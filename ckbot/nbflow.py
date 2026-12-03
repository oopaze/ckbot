"""Fluxo nb (perfil `autopilot`): fila por impacto, sem gates, com o plugin nb-powers.

O ckbot faz aqui o papel do `nb-batch` do plugin: roda o `nb.py` para tudo que é determinístico
(buscar, lotes, pontuação, grupos, fila, labels de estado) e abre uma sessão de modelo por lote ou
por unidade com a skill, o modelo e o effort que o `nb.py` manda. O loop de review de cada PR é o
babysit do próprio ckbot.

Ativação, só por dono ou dev:
- `nb: solve` numa issue → prepara e resolve aquela issue;
- `nb: batch` numa issue cujo corpo traz `search: <busca do GitHub>` ou `numbers: 1,2,3`
  (sem isso, todas as issues abertas) → prepara o grupo e posta a ordem na issue.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from . import access, config, step, texts

log = logging.getLogger("ckbot")

PLUGIN_DIR = Path.home() / ".local" / "share" / "ckbot" / "plugins"
SOLVE, BATCH, REVIEWED = "nb: solve", "nb: batch", "nb: reviewed"
LABELS = [
    (SOLVE, "5319e7", "ckbot solves this issue end to end (owner or dev)"),
    (BATCH, "5319e7", "ckbot prepares and solves the group in this issue's body (owner or dev)"),
]
MERGE_RE = re.compile(r"\bmerge\s+(it|this|them|all|now)\b", re.I)
NEGATION_RE = re.compile(r"\b(don'?t|do not|not yet|wait|hold|no)\b", re.I)
PREPARING = "{who} · preparando: triagem, se vale a pena, duplicatas e ordem por impacto. Posto a ordem aqui."
PREPARED = "{who} · pronto para atacar, nesta ordem:\n\n{report}"
NOT_WORTH = "{who} · propostas para fechar (só com o seu sim; nada foi fechado):\n\n{rows}"
NO_PR = "{who} · o fix da unidade {unit} terminou sem PR aberta; parei aqui."
STOPPED = "{who} · a unidade {unit} precisa de você: {reason}"
READY = "{who} · Pronto. A PR #{pr} foi revisada e está pronta. Para aceitar, responda \"merge it\" aqui."


def scope_from(body: str) -> list[str]:
    """Argumentos do `nb.py fetch` a partir do corpo da issue de lote."""
    for line in (body or "").splitlines():
        found = re.match(r"\s*(search|numbers)\s*:\s*(.+)", line, re.I)
        if found:
            return [f"--{found.group(1).lower()}", found.group(2).strip()]
    return []


def wants_merge(body: str) -> bool:
    first = (body or "").strip().splitlines()[0] if (body or "").strip() else ""
    return bool(MERGE_RE.search(first)) and not NEGATION_RE.search(first)


class NbFlow:
    def __init__(self, bot):
        self.bot = bot
        self.ticks = 0

    # ---------- infraestrutura ----------
    def clone(self, repo: str) -> Path:
        return Path(config.repo(self.bot.data, repo)["caminho"])

    def nb(self, repo: str, *args: str) -> str:
        """Roda o `nb.py` do plugin no clone do repositório (o `gh` usa o token do ckbot)."""
        plugin = config.profile(self.bot.data, repo)["plugin_fluxo"]
        script = PLUGIN_DIR / plugin / "scripts" / "nb.py"
        env = {**os.environ, "GH_TOKEN": self.bot.gh.token or os.environ.get("GH_TOKEN", "")}
        done = subprocess.run([sys.executable, str(script), *args], cwd=self.clone(repo), env=env,
                              capture_output=True, text=True, timeout=900)
        if done.returncode:
            raise RuntimeError(f"nb.py {' '.join(args[:2])}: {done.stderr.strip()[-400:]}")
        return done.stdout

    def state(self, repo: str, name: str, default):
        path = self.clone(repo) / ".nb-powers" / name
        return json.loads(path.read_text()) if path.exists() else default

    def say(self, repo: str, number: int, template: str, **values) -> None:
        self.bot.gh.comment(repo, number, self.bot.t(repo, template, **values))

    def run_skill(self, repo: str, skill: str, model: dict, task: str, cwd: Path, title: str) -> str:
        """Uma sessão nova com a skill, o modelo e o effort pedidos."""
        name = model["model"]
        if name not in self.bot.data["modelos"]:
            raise RuntimeError(f"o modelo {name} não está na lista de modelos do ckbot")
        spec = {"id": name, **self.bot.data["modelos"][name], "esforco": model["effort"]}
        engine = self.bot.engines[spec["motor"]]
        prompt = f"Use the {skill} skill. {task}" + texts.language_note(self.bot.lang(repo))
        session = engine.start(title, str(cwd), spec)
        self.bot.store.log(repo, 0, "nb_sessao", None, {"skill": skill, "modelo": name, "sessao": session})
        return engine.run(prompt, spec, str(cwd), session, title, fresh=True)[1]

    # ---------- volta ----------
    def tick(self, repo: str, cfg: dict) -> None:
        self.ticks += 1
        for label in (SOLVE, BATCH):
            for item in self.bot.gh.labeled(repo, label):
                if "pull_request" in item:
                    continue
                scope = ["--numbers", str(item["number"])] if label == SOLVE else scope_from(item.get("body"))
                self.bot.dispatch(("prepare", repo, item["number"]), self.prepare, repo, item, label, scope)
        if not (self.clone(repo) / ".nb-powers" / "units.json").exists():
            return
        self.sync_reviews(repo, cfg)
        self.merge_requests(repo)
        if self.ticks % 10 == 1:  # labels de estado: a cada 10 voltas basta
            try:
                self.nb(repo, "fetch")
                self.nb(repo, "prs", "--apply")
            except Exception as error:  # noqa: BLE001 - label é conveniência; não para a volta
                log.warning("%s: labels de estado: %s", repo, error)
        if any(k[0] == "prepare" and k[1] == repo for k in self.bot.busy()) or self.bot.draining:
            return  # não começa unidade com a fila sendo refeita ou versão nova esperando
        limit = int(self.bot.data.get("paralelo", 0) or 0)
        free = max(0, limit - len(self.bot.busy())) if limit else 3
        if not free:
            return
        for unit in json.loads(self.nb(repo, "queue", "--take", str(free)) or "[]"):
            uid = unit.pop("unit")
            if not self.bot.dispatch(("unit", repo, int(uid)), self.solve_unit, repo, uid, unit):
                self.nb(repo, "unit", uid, "--status", "queued")  # não coube agora: volta para a fila

    # ---------- preparo ----------
    def prepare(self, repo: str, item: dict, label: str, scope: list[str]) -> None:
        number = item["number"]
        who = self.bot.owner_labeled(repo, number, label, "babysit")  # dono ou dev
        if not who:
            return
        self.say(repo, number, PREPARING, who=step_tag("ck-vigia"))
        if not (self.clone(repo) / ".nb-powers" / "config.json").exists():
            self.nb(repo, "init")
        self.nb(repo, "fetch", *scope)
        phases = json.loads(self.nb(repo, "routes"))["phases"]
        for phase, skill_event in (("triage", "triagem"), ("sieve", "peneira"), ("recheck", "peneira")):
            self.nb(repo, "batches", phase)
            results = []
            for batch in sorted((self.clone(repo) / ".nb-powers" / "batches").glob(f"{phase}-*.json")):
                result = self.clone(repo) / ".nb-powers" / "results" / batch.name
                result.parent.mkdir(parents=True, exist_ok=True)
                mode = " in recheck mode" if phase == "recheck" else ""
                self.run_skill(repo, config.harness(self.bot.data, repo, skill_event), phases[phase],
                               f"Work{mode} on {batch}. Write the result to {result}. Return only the file path.",
                               self.clone(repo), f"{repo} nb {phase} {batch.stem}")
                if result.exists():
                    results.append(str(result))
            if results:
                self.nb(repo, "ingest", phase, *results)
        self.nb(repo, "units")
        self.say(repo, number, PREPARED, who=step_tag("ck-vigia"), report=self.nb(repo, "report"))
        sieve = self.state(repo, "sieve.json", {})
        rows = [f"- #{n} — {s.get('class', '?')}: {s.get('reason', '')}"
                + (f" (duplicate of #{s['duplicate_of']})" if s.get("duplicate_of") else "")
                for n, s in sorted(sieve.items(), key=lambda kv: int(kv[0])) if s.get("verdict") == "SKIP"]
        if rows:
            self.say(repo, number, NOT_WORTH, who=step_tag("ck-vigia"), rows="\n".join(rows))
        self.bot.gh.remove_label(repo, number, label)  # recolocar a label prepara de novo
        self.bot.store.log(repo, number, "nb_preparado", who, {"escopo": scope})

    # ---------- unidade ----------
    def solve_unit(self, repo: str, uid: str, unit: dict) -> None:
        cfg = config.repo(self.bot.data, repo)
        first = unit["issues"][0]
        route = unit["route"]
        unit_json = json.dumps({"unit": uid, **unit}, ensure_ascii=False)
        plan_note = ""
        if route.get("plan"):
            plan = self.clone(repo) / ".nb-powers" / "plans" / f"{uid}.md"
            self.run_skill(repo, config.harness(self.bot.data, repo, "plano"), route["plan"],
                           f"Plan this unit: {unit_json}. Write the plan to {plan}. Return only the path.",
                           self.clone(repo), f"{repo}#{first} plan")
            text = plan.read_text() if plan.exists() else ""
            if text.startswith("STOP:"):
                self.nb(repo, "unit", uid, "--status", "needs_owner")
                self.say(repo, first, STOPPED, who=step_tag("ck-planner"), unit=uid, reason=text[5:].strip())
                return
            plan_note = f" Follow the plan at {plan}."
        titles = {i["number"]: i["title"] for i in self.state(repo, "issues.json", [])}
        with self.bot.git_lock:
            cwd, branch = step.ensure_worktree(cfg, first, titles.get(first, "nb"))
        self.run_skill(repo, config.harness(self.bot.data, repo, "execucao"), route["fix"],
                       f"Fix this unit: {unit_json}.{plan_note} Workspace: {cwd}, branch {branch} (already "
                       "checked out). Return the PR number and the tests you ran.", Path(cwd), f"{repo}#{first} fix")
        pr = self.bot.gh.pr_for_issue(repo, first)
        if pr is None:
            self.nb(repo, "unit", uid, "--status", "needs_owner")
            self.say(repo, first, NO_PR, who=step_tag("ck-executor"), unit=uid)
            return
        self.nb(repo, "unit", uid, "--status", "review", "--pr", str(pr["number"]))
        self.bot.gh.add_labels(repo, pr["number"], [cfg.get("babysit_label", "ckbot:babysit")])

    def sync_reviews(self, repo: str, cfg: dict) -> None:
        """O babysit decide quando a PR está limpa; aqui a unidade acompanha."""
        for uid, unit in self.state(repo, "units.json", {}).items():
            if unit.get("status") != "review" or not unit.get("pr"):
                continue
            fase = self.bot.store.pull_request(repo, unit["pr"]).get("fase")
            if fase == "limpo":
                self.bot.gh.add_labels(repo, unit["pr"], [REVIEWED])
                self.nb(repo, "unit", uid, "--status", "ready")
                self.say(repo, unit["issues"][0], READY, who=step_tag("ck-executor"), pr=unit["pr"])
            elif fase == "bloqueado":
                self.bot.gh.add_labels(repo, unit["pr"], ["status: needs your decision"])
                self.nb(repo, "unit", uid, "--status", "needs_owner")

    def merge_requests(self, repo: str) -> None:
        """"merge it" de quem o perfil deixa mergear, na issue ou na PR de uma unidade pronta."""
        for uid, unit in self.state(repo, "units.json", {}).items():
            if unit.get("status") != "ready" or not unit.get("pr"):
                continue
            first = unit["issues"][0]
            comments = self.bot.gh.comments(repo, first) + self.bot.gh.comments(repo, unit["pr"])
            asks = [c for c in comments if wants_merge(c.get("body"))
                    and not from_bot(self.bot.data, repo, self.bot.me, c)  # o "pronto" do bot cita "merge it"
                    and access.can(self.bot.data, repo, c["user"]["login"], "merge")]
            if not asks or self.bot.store.logged(repo, first, "nb_merge", {"pr": unit["pr"]}):
                continue
            self.bot.store.log(repo, first, "nb_merge", asks[-1]["user"]["login"], {"pr": unit["pr"]})
            if self.bot.merge_and_tag(repo, first, "", merge=True):
                self.nb(repo, "unit", uid, "--status", "merged")


def step_tag(who: str) -> str:
    from .runner import tag  # import tardio: runner importa este módulo
    return tag(who)


def from_bot(data: dict, repo: str, me: str, comment: dict) -> bool:
    from .runner import from_bot as check
    return check(data, repo, me, comment)
