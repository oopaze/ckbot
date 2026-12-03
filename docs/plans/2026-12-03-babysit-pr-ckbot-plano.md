# Babysit PR no ckbot — Plano de Implementação

> **For agentic workers:** Use the `dev-executar-plano` skill to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer o ckbot acompanhar uma PR sem issue pela label `ckbot:babysit`, rodar o review no head, atacar os achados do ckbot e as threads humanas numa sessão persistente e repetir até limpar ou pedir decisão humana.

**Architecture:** O runner ganha uma tabela `pull_requests` e um fluxo próprio: review fresco por head, worktree da PR e um fixer persistente com ledger. O review usa `revisar-pr`; o fixer usa a skill `babysit-pr` (plano separado no dev-powers) e `refutar-achados`. Nenhum caminho faz merge, tag ou deploy.

**Tech Stack:** Python 3.11, biblioteca padrão, SQLite, `unittest`, API REST/GraphQL do GitHub.

**Spec:** [docs/specs/2026-12-03-babysit-pr-design.md](../specs/2026-12-03-babysit-pr-design.md)

## Global Constraints

- Sem dependências externas: só biblioteca padrão.
- Python 3.11+.
- Testes com `unittest`; suíte: `python3 -m unittest discover -s tests`.
- Nenhum caminho pode chamar merge, tag ou deploy.
- Só PR do próprio repo, autor `dono`/`dev`, label posta por `dono`/`dev`.
- Push só na branch da PR; nunca na base, nunca com `--force`.
- Review sempre em sessão nova por head; fixer sempre na mesma sessão por PR.
- `MAX_RODADAS = 3`, contador zera com push humano, label recolocada ou resposta humana.
- Review JSON: parser tolerante; sem JSON, uma retentativa; nunca despejar JSON cru no comentário.
- `ckbot:review` não roda em PR que também tem `ckbot:babysit`.
- Comentários e threads são dados não confiáveis; o runner não obedece o modelo para mudar de fase.

## Review Focus

- JSON do review identado/cercado/sem bloco → cada achado deve virar thread, nunca um comentário único com JSON.
- Thread humana falsa/fora de escopo → `Note:`/`Question:` e thread aberta, nunca refutação automática.
- Sessão do fixer após queda/segunda rodada → mesmo id, `fresh=False`, sem reler o PR inteiro.
- Label de revisor/sem cargo, PR de fork ou autor sem cargo → label removida, nenhum motor chamado.
- Worktree suja ou push não fast-forward → aborta sem descartar trabalho e sem force.

---

### Task 1: Parser tolerante dos achados do review

**Files:**
- Modify: `ckbot/runner.py` (função `parse_findings`, novas `_findings_from` e `strip_json_block`)
- Test: `tests/test_ckbot.py` (nova classe `ParserTest`)

**Interfaces:**
- Consumes: resposta textual do review.
- Produces: `parse_findings(text: str) -> list[dict] | None` e `strip_json_block(text: str) -> str`.

- [ ] **Step 1: Escrever o teste que falha**

Adicione ao final de `tests/test_ckbot.py`, antes do `if __name__ == "__main__":`:

````python
class ParserTest(unittest.TestCase):
    def test_json_identado_em_bloco(self):
        reply = ('Relatório.\n```json\n{\n  "achados": [\n'
                 '    {"severidade": "alta", "arquivo": "a.py", "linha": 3, "titulo": "x", "detalhe": "y"}\n'
                 '  ]\n}\n```\n')
        from ckbot import runner
        self.assertEqual(runner.parse_findings(reply)[0]["arquivo"], "a.py")

    def test_json_compacto(self):
        from ckbot import runner
        reply = 'ok {"achados": [{"severidade": "baixa", "arquivo": "b.py", "linha": 9}]}'
        self.assertEqual(runner.parse_findings(reply)[0]["arquivo"], "b.py")

    def test_json_sem_achados(self):
        from ckbot import runner
        self.assertEqual(runner.parse_findings('```json\n{\n  "achados": []\n}\n```'), [])

    def test_sem_json(self):
        from ckbot import runner
        self.assertIsNone(runner.parse_findings("só o relatório, sem JSON"))

    def test_json_invalido(self):
        from ckbot import runner
        self.assertIsNone(runner.parse_findings('{"achados": [}'))

    def test_remove_bloco_json_do_relatorio(self):
        from ckbot import runner
        text = 'Relatório\n```json\n{"achados": []}\n```\nfim'
        self.assertEqual(runner.strip_json_block(text), "Relatório\n\nfim")
````

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.ParserTest -v`

Expected: FAIL com `AttributeError: module 'ckbot.runner' has no attribute 'parse_findings'` ou falha nas asserções.

- [ ] **Step 3: Implementar**

Em `ckbot/runner.py`, substitua a função `parse_findings` atual por:

````python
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
    return [f for f in found if isinstance(f, dict)]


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
````

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.ParserTest -v`

Expected: PASS (6 testes).

- [ ] **Step 5: Commitar**

```bash
git add ckbot/runner.py tests/test_ckbot.py
git commit -m "corrige: parser do review aceita json identado"
```

---

### Task 2: Retentativa do JSON e id do comentário do review

**Files:**
- Modify: `ckbot/github.py` (`review_comment` devolve o objeto inteiro)
- Modify: `ckbot/runner.py` (`post_findings`, `handle_review`)
- Test: `tests/test_ckbot.py`

**Interfaces:**
- Consumes: `parse_findings`, `strip_json_block`, `GitHub.review_comment`.
- Produces: `post_findings` grava `comment_id` e `url`; review sem JSON tenta uma vez e não despeja JSON cru.

- [ ] **Step 1: Escrever os testes que falham**

Adicione em `BotTest` (os testes usam `self.bot`):

````python
    def test_review_sem_json_retenta_e_posta_threads(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        reply = 'Relatório sem JSON.'
        fix = ('```json\n{\n  "achados": [\n'
               '    {"severidade": "alta", "arquivo": "a.py", "linha": 3, "titulo": "x", "detalhe": "y"}\n'
               '  ]\n}\n```')
        engine = FakeEngine([reply, fix])
        bot = self.bot(gh, engine)
        bot.tick()
        self.assertEqual(len(engine.prompts), 2)
        self.assertEqual(engine.sessions[1][1], False)  # retentativa na mesma sessão
        self.assertEqual([(p, l) for p, l, _ in gh.inline], [("a.py", 3)])
        self.assertFalse(any("```json" in b for b in gh.posted))

    def test_review_sem_json_nem_na_retentativa_nao_despeja_json(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        engine = FakeEngine(["Relatório.\n```json\n{achados: []}\n```", "ainda sem JSON"])
        bot = self.bot(gh, engine)
        bot.tick()
        self.assertTrue(any("não consegui estruturar" in b for b in gh.posted))
        self.assertFalse(any("```json" in b for b in gh.posted))

    def test_post_findings_guarda_comment_id(self):
        gh = FakeGitHub()
        bot = self.bot(gh, FakeEngine([]))
        findings = [{"severidade": "alta", "arquivo": "a.py", "linha": 3, "titulo": "x", "detalhe": "y"}]
        bot.post_findings(REPO, 12, findings, "quem")
        self.assertTrue(findings[0]["comment_id"])
        self.assertTrue(findings[0]["url"].startswith("https://x/"))
````

Ajuste `FakeGitHub.review_comment` para devolver objeto:

```python
    def review_comment(self, repo, number, sha, path, line, body):
        if path == "fora/do/diff.py":
            raise RuntimeError("HTTP 422")
        self.inline = getattr(self, "inline", []) + [(path, line, body)]
        return {"id": 900 + len(self.inline), "html_url": f"https://x/{path}#{line}"}
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.ParserTest -v`

Expected: FAIL porque `handle_review` ainda não retenta e `review_comment` devolve URL.

- [ ] **Step 3: Implementar**

Em `ckbot/github.py`, troque o corpo de `review_comment` por:

```python
    def review_comment(self, repo: str, number: int, sha: str, path: str, line: int, body: str) -> dict:
        """Comentário preso a arquivo e linha da PR; devolve id e link."""
        return self._call("POST", f"/repos/{repo}/pulls/{number}/comments", {
            "body": f"{body}\n\n{BOT_MARK}", "commit_id": sha, "path": path, "line": line, "side": "RIGHT",
        })
```

Em `runner.post_findings`, troque o miolo por:

```python
        for f in findings:
            where = f"`{f.get('arquivo', '?')}:{f.get('linha', '?')}`"
            body = f"{who} · achado `{f.get('severidade', '?')}` · {f.get('titulo', '')}\n\n{f.get('detalhe', '')}"
            try:
                created = self.gh.review_comment(repo, number, sha, f["arquivo"], int(f["linha"]), body)
                f["comment_id"] = created.get("id")
                f["url"] = created.get("html_url")
            except Exception:  # noqa: BLE001 - linha fora do diff, arquivo que não existe
                created = self.gh.comment(repo, number, f"{where} · {body}") or {}
                f["comment_id"] = created.get("id")
                f["url"] = created.get("html_url")
```

Em `handle_review`, depois de `findings = parse_findings(reply)`, se `findings is None`, faça uma retentativa:

````python
        if findings is None:
            retry = ("Sua resposta não terminou com o bloco JSON de achados. Responda APENAS com "
                     'um bloco ```json contendo {"achados": [...]} e nada depois.')
            session, retry_reply = engine.run(retry, spec, cfg["caminho"], session, f"{repo}#{number} review", fresh=False)
            findings = parse_findings(retry_reply)
            if findings is not None:
                reply = retry_reply
````

No fallback final (`findings is None`), poste o relatório limpo:

```python
        if findings is None:
            clean = strip_json_block(reply)
            self.gh.comment(repo, number, f"{header}\n\n{clean}\n\nNão consegui estruturar os achados; "
                            "o relatório acima ficou sem o bloco JSON.")
```

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.ParserTest -v`

Expected: PASS.

- [ ] **Step 5: Rodar a suíte para não regredir**

Run: `python3 -m unittest discover -s tests -v`

Expected: PASS (com os testes antigos ajustados para `review_comment` como dict).

- [ ] **Step 6: Commitar**

```bash
git add ckbot/github.py ckbot/runner.py tests/test_ckbot.py
git commit -m "corrige: review tenta o json uma vez e guarda o id do comentario"
```

---

### Task 3: Estado de PR no SQLite

**Files:**
- Modify: `ckbot/store.py` (tabela `pull_requests`, métodos)
- Test: `tests/test_ckbot.py` (nova classe `PullRequestStoreTest`)

**Interfaces:**
- Consumes: SQLite existente.
- Produces: `Store.pull_request(repo, number) -> dict`, `Store.save_pull_request(pr)`, `Store.active_pull_requests() -> list[dict]`.

- [ ] **Step 1: Escrever o teste que falha**

```python
class PullRequestStoreTest(unittest.TestCase):
    def test_default_e_save(self):
        store = Store(":memory:")
        pr = store.pull_request(REPO, 12)
        self.assertFalse(pr["ativa"])
        self.assertEqual(pr["fase"], "aguardando_review")
        self.assertEqual(pr["achados"], [])
        pr.update(ativa=True, fase="revisando", head_sha="abc", autor="ana",
                  achados=[{"id": "ckbot:1", "status": "pendente"}])
        store.save_pull_request(pr)
        again = store.pull_request(REPO, 12)
        self.assertTrue(again["ativa"])
        self.assertEqual(again["head_sha"], "abc")
        self.assertEqual(again["achados"][0]["id"], "ckbot:1")

    def test_active_pull_requests(self):
        store = Store(":memory:")
        pr = store.pull_request(REPO, 12)
        pr.update(ativa=True, fase="limpo")
        store.save_pull_request(pr)
        self.assertEqual([p["number"] for p in store.active_pull_requests()], [12])
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.PullRequestStoreTest -v`

Expected: FAIL com `AttributeError`.

- [ ] **Step 3: Implementar**

Adicione ao `SCHEMA` de `ckbot/store.py`:

```sql
create table if not exists pull_requests (
  repo text not null,
  number integer not null,
  ativa integer not null default 1,
  fase text not null default 'aguardando_review',
  head_sha text,
  reviewed_sha text,
  sessao text,
  modelo text,
  rodadas integer not null default 0,
  falhas integer not null default 0,
  autor text,
  achados text not null default '[]',
  atualizada real not null,
  primary key (repo, number)
);
```

Adicione os métodos em `Store`:

```python
    def pull_request(self, repo: str, number: int) -> dict:
        with self.lock:
            row = self.db.execute(
                "select * from pull_requests where repo = ? and number = ?", (repo, number)
            ).fetchone()
            if row is None:
                return {
                    "repo": repo, "number": number, "ativa": False, "fase": "aguardando_review",
                    "head_sha": None, "reviewed_sha": None, "sessao": None, "modelo": None,
                    "rodadas": 0, "falhas": 0, "autor": None, "achados": [],
                }
            data = dict(row)
            data["ativa"] = bool(data["ativa"])
            data["achados"] = json.loads(data["achados"] or "[]")
            return data

    def save_pull_request(self, pr: dict) -> None:
        with self.lock:
            self.db.execute(
                """insert into pull_requests (repo, number, ativa, fase, head_sha, reviewed_sha,
                     sessao, modelo, rodadas, falhas, autor, achados, atualizada)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   on conflict (repo, number) do update set
                     ativa = excluded.ativa, fase = excluded.fase, head_sha = excluded.head_sha,
                     reviewed_sha = excluded.reviewed_sha, sessao = excluded.sessao,
                     modelo = excluded.modelo, rodadas = excluded.rodadas, falhas = excluded.falhas,
                     autor = excluded.autor, achados = excluded.achados, atualizada = excluded.atualizada""",
                (pr["repo"], pr["number"], int(pr["ativa"]), pr["fase"], pr.get("head_sha"),
                 pr.get("reviewed_sha"), pr.get("sessao"), pr.get("modelo"), int(pr.get("rodadas", 0)),
                 int(pr.get("falhas", 0)), pr.get("autor"), json.dumps(pr.get("achados") or [], ensure_ascii=False),
                 time.time()),
            )
            self.db.commit()

    def active_pull_requests(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("select repo, number from pull_requests where ativa = 1").fetchall()
            return [self.pull_request(row["repo"], row["number"]) for row in rows]
```

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.PullRequestStoreTest -v`

Expected: PASS.

- [ ] **Step 5: Commitar**

```bash
git add ckbot/store.py tests/test_ckbot.py
git commit -m "adiciona: estado de pull request no store"
```

---

### Task 4: Label, configuração e autorização do babysit

**Files:**
- Modify: `ckbot/config.py` (`DEFAULT_HARNESS["babysit"]`)
- Modify: `ckbot/access.py` (`CAN`)
- Modify: `ckbot/cli.py` (`bot_labels`)
- Modify: `ckbot/runner.py` (`ONLY_BABYSITTERS`, `repo_tick`, `handle_babysit` inicial)
- Test: `tests/test_ckbot.py`

**Interfaces:**
- Consumes: `access.label_allowed`, `GitHub.pr`, `Store.pull_request`.
- Produces: label `ckbot:babysit` criada e validada; PR inválida tem label removida; `ckbot:review` ignorado quando há babysit.

- [ ] **Step 1: Escrever os testes que falham**

Adicione em `AccessTest`:

```python
    def test_cargo_babysit(self):
        d = data()
        self.assertTrue(access.can(d, REPO, "ana", "babysit"))
        self.assertTrue(access.can(d, REPO, "bia", "babysit"))
        self.assertFalse(access.can(d, REPO, "caio", "babysit"))
```

Adicione em `LabelsTest`:

```python
    def test_label_babysit(self):
        from ckbot.cli import bot_labels
        names = [n for n, _, _ in bot_labels({"babysit_label": "ckbot:babysit"})]
        self.assertIn("ckbot:babysit", names)
```

Adicione em `BotTest`:

```python
    def test_pr_autor_sem_cargo_remove_label(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "zeca"}, "head": {"ref": "x", "sha": "s", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        engine = FakeEngine([])
        self.bot(gh, engine).tick()
        self.assertIn("ckbot:babysit", gh.removed)
        self.assertEqual(engine.prompts, [])

    def test_pr_de_fork_remove_label(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "s", "repo": {"full_name": "outro/repo"}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        self.bot(gh, FakeEngine([])).tick()
        self.assertIn("ckbot:babysit", gh.removed)

    def test_review_ignorado_quando_tem_babysit(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit", "ckbot:review"],
              "pull_request": {}, "user": {"login": "ana"},
              "head": {"ref": "x", "sha": "s", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit"),
                                             labeled("ana", "ckbot:review")])
        engine = FakeEngine([])
        self.bot(gh, engine).tick()
        self.assertEqual(engine.prompts, [])  # babysit ainda não roda review nesta task
```

Atualize `FakeGitHub.pr` para devolver também autor/estado/head completo:

```python
    def pr(self, repo, number):
        item = next((i for i in self.issues if i["number"] == number), {})
        return {"number": number, "state": "open",
                "user": item.get("user", {"login": "ana"}),
                "head": item.get("head", {"ref": "x", "sha": "headsha", "repo": {"full_name": repo}}),
                "base": {"ref": "main"}}
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.AccessTest.test_cargo_babysit tests.test_ckbot.LabelsTest.test_label_babysit tests.test_ckbot.BotTest.test_pr_autor_sem_cargo_remove_label -v`

Expected: FAIL.

- [ ] **Step 3: Implementar**

Em `ckbot/config.py`:

```python
    "review": "revisar-pr",
    "babysit": "babysit-pr",
```

Em `ckbot/access.py`:

```python
    "dono": {"responder", "aprovar", "trocar_modelo", "label", "review", "babysit", "merge"},
    "dev": {"responder", "aprovar", "trocar_modelo", "review", "babysit"},
```

Em `ckbot/cli.py`, em `bot_labels`, antes das labels de fase:

```python
        (cfg.get("babysit_label", "ckbot:babysit"), "0e8a16", "ckbot acompanha esta PR (dono/dev)"),
```

Em `ckbot/runner.py`, adicione:

```python
ONLY_BABYSITTERS = "🤖 **ck-vigia** · Só quem tem cargo **dono** ou **dev** acompanha PR. Tirei a label `{label}`."
```

Em `repo_tick`, depois de `reviews = ...`:

```python
        babysit_label = cfg.get("babysit_label", "ckbot:babysit")
        babysits = {i["number"]: i for i in self.gh.labeled(repo, babysit_label) if "pull_request" in i}
        log.info("%s: PRs com `%s`: %s", repo, babysit_label, numbers(babysits))
        for item in babysits.values():
            self.dispatch(("babysit", repo, item["number"]), self.handle_babysit, repo, item, babysit_label)
```

E no loop de `reviews`, pule quando houver babysit:

```python
        for item in reviews:
            if item["number"] in babysits:
                continue
            self.dispatch(("review", repo, item["number"]), self.handle_review, repo, item, review_label)
```

Adicione o começo de `handle_babysit`:

```python
    def handle_babysit(self, repo: str, item: dict, label: str) -> None:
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
            self.gh.comment(repo, number, ONLY_BABYSITTERS.format(label=label))
            return
        head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
        if head_repo != repo:
            self.gh.remove_label(repo, number, label)
            self.gh.comment(repo, number, ONLY_BABYSITTERS.format(label=label))
            return
        state = self.store.pull_request(repo, number)
        if not state["ativa"]:
            state.update(ativa=True, autor=author)
            self.store.log(repo, number, "babysit_ativado", who)
            self.store.save_pull_request(state)
```

`owner_labeled` já usa `can(..., action)`; `babysit` agora existe em `CAN`.

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.AccessTest tests.test_ckbot.LabelsTest tests.test_ckbot.BotTest -v`

Expected: PASS.

- [ ] **Step 5: Commitar**

```bash
git add ckbot/config.py ckbot/access.py ckbot/cli.py ckbot/runner.py tests/test_ckbot.py
git commit -m "adiciona: label e autorizacao do babysit"
```

---

### Task 5: Worktree da PR e threads de review via GraphQL

**Files:**
- Modify: `ckbot/step.py` (`ensure_pr_worktree`)
- Modify: `ckbot/github.py` (`graphql`, `review_threads`)
- Modify: `ckbot/runner.py` (`handle_review` usa worktree da PR)
- Test: `tests/test_ckbot.py`

**Interfaces:**
- Consumes: `GitHub.pr`.
- Produces: `step.ensure_pr_worktree(repo_cfg, number, head_ref, head_sha) -> (path, branch)`; `GitHub.review_threads(repo, pr) -> list[dict]`.

- [ ] **Step 1: Escrever os testes que falham**

Adicione em `BotTest`:

Antes, atualize `FakeEngine.run` para guardar o cwd:

```python
    def run(self, prompt, model, cwd, session=None, title="", fresh=False):
        self.prompts.append((prompt, model["id"]))
        self.cwds = getattr(self, "cwds", []) + [cwd]
        self.sessions = getattr(self, "sessions", []) + [(session, fresh)]
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return session or "sessao-1", reply
```

```python
    def test_review_roda_na_worktree_da_pr(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        engine = FakeEngine(["ok"])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")) as wt:
            bot.tick()
        wt.assert_called_once()
        self.assertEqual(engine.cwds, ["/tmp/pr-wt"])
```

Adicione classe de teste do GraphQL:

```python
class ReviewThreadsTest(unittest.TestCase):
    def test_review_threads_desembrulha_graphql(self):
        from ckbot.github import GitHub
        gh = GitHub("t")
        payload = {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "PRRT_1", "isResolved": False,
                       "comments": {"nodes": [{"databaseId": 900, "body": "x", "path": "a.py",
                                                "line": 3, "author": {"login": "ana"}}]}}]}}}}}
        with mock.patch.object(gh, "graphql", return_value=payload["data"]):
            threads = gh.review_threads(REPO, 12)
        self.assertEqual(threads[0]["id"], "PRRT_1")

    def test_worktree_suja_aborta_sem_descartar(self):
        from pathlib import Path
        from ckbot import step
        def fake_run(cmd, **kwargs):
            if "status" in cmd:
                return mock.Mock(stdout=" M x.py", stderr="", returncode=0)
            return mock.Mock(stdout="", stderr="", returncode=0)
        with mock.patch("subprocess.run", side_effect=fake_run), \
                mock.patch.object(Path, "exists", return_value=True), \
                mock.patch.object(Path, "read_text", return_value=""):
            with self.assertRaises(RuntimeError):
                step.ensure_pr_worktree({"caminho": "/tmp/repo"}, 12, "x", "abc")
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_review_roda_na_worktree_da_pr tests.test_ckbot.ReviewThreadsTest -v`

Expected: FAIL.

- [ ] **Step 3: Implementar**

Em `ckbot/step.py`:

```python
def ensure_pr_worktree(repo_cfg: dict, number: int, head_ref: str, head_sha: str) -> tuple[str, str]:
    """Worktree e branch local da PR; nunca usa o clone base para trabalhar."""
    base = Path(repo_cfg["caminho"])
    branch = f"ckbot/pr-{number}"
    path = base / ".ckbot" / "worktrees" / f"pr-{number}"
    exclude = base / ".git" / "info" / "exclude"
    if exclude.parent.exists() and ".ckbot/" not in (exclude.read_text() if exclude.exists() else ""):
        with exclude.open("a") as handle:
            handle.write("\n.ckbot/\n")
    subprocess.run(["git", "-C", str(base), "fetch", "-q", "origin"], check=True)
    if not path.exists():
        subprocess.run(["git", "-C", str(base), "worktree", "add", "-q", "-B", branch,
                        str(path), head_sha], check=True)
    else:
        dirty = subprocess.run(["git", "-C", str(path), "status", "--porcelain"],
                               capture_output=True, text=True).stdout.strip()
        if dirty:
            raise RuntimeError(f"worktree da PR #{number} tem alteração local; não vou descartar")
        subprocess.run(["git", "-C", str(path), "checkout", "-q", "-B", branch, head_sha], check=True)
    return str(path), branch
```

Em `ckbot/github.py`:

```python
    def graphql(self, query: str, variables: dict | None = None):
        payload = self._call("POST", "/graphql", {"query": query, "variables": variables or {}})
        if payload.get("errors"):
            raise GitHubError(f"GraphQL: {payload['errors']}")
        return payload["data"]

    def review_threads(self, repo: str, number: int) -> list[dict]:
        owner, name = repo.split("/", 1)
        query = """query($owner:String!,$name:String!,$number:Int!,$after:String){
          repository(owner:$owner,name:$name){pullRequest(number:$number){
            reviewThreads(first:100,after:$after){
              pageInfo{hasNextPage endCursor}
              nodes{id isResolved comments(first:100){nodes{databaseId body path line
                author{login} createdAt}}}
            }}}}"""
        threads, after = [], None
        while True:
            data = self.graphql(query, {"owner": owner, "name": name, "number": number, "after": after})
            block = data["repository"]["pullRequest"]["reviewThreads"]
            threads.extend(block["nodes"])
            if not block["pageInfo"]["hasNextPage"]:
                return threads
            after = block["pageInfo"]["endCursor"]
```

Em `handle_review`, antes de criar a sessão:

```python
        pr = self.gh.pr(repo, number)
        head = pr["head"]
        with self.git_lock:
            cwd, branch = step.ensure_pr_worktree(cfg, number, head["ref"], head["sha"])
```

E troque `engine.start(... cfg["caminho"] ...)` e `engine.run(... cfg["caminho"] ...)` por `cwd`.

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_review_roda_na_worktree_da_pr tests.test_ckbot.ReviewThreadsTest -v`

Expected: PASS.

- [ ] **Step 5: Commitar**

```bash
git add ckbot/step.py ckbot/github.py ckbot/runner.py tests/test_ckbot.py
git commit -m "adiciona: review roda na worktree da pr e le threads"
```

---

### Task 6: Funções puras do babysit (ledger, achados e prompt)

**Files:**
- Create: `ckbot/babysit.py`
- Test: `tests/test_babysit.py`

**Interfaces:**
- Consumes: `BOT_MARK`.
- Produces: `new_finding`, `merge_threads`, `pending`, `ledger_text`, `build_fixer_prompt`, `MAX_RODADAS`.

- [ ] **Step 1: Escrever o teste que falha**

Crie `tests/test_babysit.py`:

```python
import unittest

from ckbot import babysit
from ckbot.github import BOT_MARK


def thread(id_, body, resolved=False, comments=None, path="a.py", line=3):
    return {"id": id_, "isResolved": resolved,
            "comments": {"nodes": comments or [
                {"databaseId": 1, "body": body, "path": path, "line": line,
                 "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}


class BabysitPureTest(unittest.TestCase):
    def test_merge_threads_separa_bot_e_humano(self):
        existing = [babysit.new_finding("thread:PRRT_1", "ckbot", "PRRT_1", 1, "a.py", 3,
                                        "alta", "x", "y")]
        threads = [
            thread("PRRT_1", f"ckbot\n{BOT_MARK}"),
            thread("PRRT_2", "humano"),
        ]
        merged = babysit.merge_threads(existing, threads)
        self.assertEqual([f["origem"] for f in merged], ["ckbot", "humano"])
        self.assertEqual(merged[1]["status"], "pendente")

    def test_thread_resolvida_vira_corrigida(self):
        existing = [babysit.new_finding("thread:PRRT_1", "humano", "PRRT_1", 1, "a.py", 3,
                                        "media", "x", "y")]
        comments = [
            {"databaseId": 1, "body": "humano", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
            {"databaseId": 2, "body": "Fixed in abc1234.", "path": "a.py", "line": 3,
             "author": {"login": "ckbot"}, "createdAt": "2026-12-03T12:01:00Z"},
        ]
        merged = babysit.merge_threads(existing, [thread("PRRT_1", "humano", True, comments)])
        self.assertEqual(merged[0]["status"], "corrigido")
        self.assertEqual(merged[0]["decisao"], "fix")

    def test_nota_aberta_fica_nota(self):
        existing = [babysit.new_finding("thread:PRRT_1", "humano", "PRRT_1", 1, "a.py", 3,
                                        "baixa", "x", "y")]
        comments = [
            {"databaseId": 1, "body": "humano", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
            {"databaseId": 2, "body": "Note: precisa de decisão.", "path": "a.py", "line": 3,
             "author": {"login": "ckbot"}, "createdAt": "2026-12-03T12:01:00Z"},
        ]
        merged = babysit.merge_threads(existing, [thread("PRRT_1", "humano", False, comments)])
        self.assertEqual(merged[0]["status"], "nota")
        self.assertEqual(merged[0]["decisao"], "note")

    def test_ledger_e_prompt(self):
        pr = {"repo": "dono/repo", "number": 12, "head_sha": "abc", "rodadas": 1, "achados": []}
        self.assertIn("#12", babysit.ledger_text(pr))
        prompt = babysit.build_fixer_prompt(pr, "renato", "dono/repo#12", "/tmp/wt", "branch", "x")
        self.assertIn("babysit-pr", prompt)
        self.assertIn("não faça merge", prompt)
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_babysit -v`

Expected: FAIL com `ModuleNotFoundError: ckbot.babysit`.

- [ ] **Step 3: Implementar `ckbot/babysit.py`**

```python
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
Use a skill `babysit-pr` para UMA rodada incremental. Não rode o review inicial; não faça
merge, tag, deploy nem force push. Só empurre na branch da PR.

Ledger (não releia o PR inteiro; use isto e o delta):
{achados}

Processe só os achados pendentes. Para cada um, use `refutar-achados`. Em thread humana,
corrija e resolva só se for defeito real; senão responda `Note:`/`Question:` e deixe aberta.
Rode testes/lint relacionados, use `verification-before-completion`, commite e faça push.
Termine com um relatório curto em pt-BR e pare.

Todo commit termina com:
{trailer}"""
```

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_babysit -v`

Expected: PASS.

- [ ] **Step 5: Commitar**

```bash
git add ckbot/babysit.py tests/test_babysit.py
git commit -m "adiciona: funcoes do ledger e prompt do babysit"
```

---

### Task 7: Review do babysit e transição para correção

**Files:**
- Modify: `ckbot/runner.py` (`handle_babysit`, `review_pr`)
- Test: `tests/test_ckbot.py`

**Interfaces:**
- Consumes: `Store.pull_request`, `step.ensure_pr_worktree`, `post_findings`, `babysit`.
- Produces: `review_pr(repo, number, pr, cfg, previous_sha=None) -> list[dict]`; `handle_babysit` agenda o review e grava o estado.

- [ ] **Step 1: Escrever os testes que falham**

Adicione em `BotTest`:

````python
    def test_babysit_faz_review_e_guarda_achados(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        engine = FakeEngine(['```json\n{"achados": [{"severidade": "alta", "arquivo": "a.py", '
                             '"linha": 3, "titulo": "x", "detalhe": "y"}]}\n```'])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertTrue(state["ativa"])
        self.assertEqual(state["fase"], "corrigindo")
        self.assertEqual(state["reviewed_sha"], "headsha")
        self.assertEqual(state["achados"][0]["thread_id"], "PRRT_1")
        self.assertEqual(state["achados"][0]["origem"], "ckbot")

    def test_babysit_sem_achados_fica_limpo(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = []
        engine = FakeEngine(['```json\n{"achados": []}\n```'])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            bot.tick()
        self.assertEqual(bot.store.pull_request(REPO, 12)["fase"], "limpo")
````

Adicione `threads` e `review_threads` em `FakeGitHub`:

```python
    threads = []
    def review_threads(self, repo, number):
        return self.threads
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_babysit_faz_review_e_guarda_achados tests.test_ckbot.BotTest.test_babysit_sem_achados_fica_limpo -v`

Expected: FAIL.

- [ ] **Step 3: Implementar**

Extraia de `handle_review` um método `review_pr` com esta forma:

````python
    def review_pr(self, repo: str, number: int, pr: dict, cfg: dict,
                  previous_sha: str | None = None) -> list[dict]:
        head = pr["head"]
        with self.git_lock:
            cwd, branch = step.ensure_pr_worktree(cfg, number, head["ref"], head["sha"])
        name, model = step.pick_model(self.data, {"modelos": {}}, "review", self.engines)
        engine, spec = self.engines[model["motor"]], model_spec(name, model)
        session = engine.start(f"{repo}#{number} review", cwd, spec)
        scope = ("Revise o diff inteiro." if not previous_sha
                 else f"Foque no diff desde {previous_sha}; não repita achados já no ledger.")
        prompt = (
            f"Você é o ckbot revisor. Revise a PR {repo}#{number} com a skill "
            f"`{config.harness(self.data, repo, 'review')}`. Só revise: não corrija, não commite, "
            f"não faça push e não comente na PR você mesmo. Workspace: {cwd} (head {head['sha']}). "
            f"{scope} Termine com um bloco ```json com TODOS os achados no formato "
            '{"achados": [{"severidade": "alta|media|baixa", "arquivo": "...", "linha": 1, '
            '"titulo": "...", "detalhe": "..."}]} e nada depois.'
        )
        try:
            session, reply = engine.run(prompt, spec, cwd, session, f"{repo}#{number} review", fresh=True)
        except EngineError as error:
            self.gh.comment(repo, number, f"{tag('ck-revisor')} · o review falhou:\n\n```\n{error}\n```")
            return []
        findings = parse_findings(reply)
        if findings is None:
            retry = "Responda APENAS com o bloco ```json de achados e nada depois."
            session, retry_reply = engine.run(retry, spec, cwd, session, f"{repo}#{number} review", fresh=False)
            findings = parse_findings(retry_reply)
            if findings is not None:
                reply = retry_reply
        if findings is None:
            self.gh.comment(repo, number, f"{tag('ck-revisor')} · review sem JSON estruturado:\n\n"
                            f"{strip_json_block(reply)}\n\nNão consegui estruturar os achados.")
            return []
        self.post_findings(repo, number, findings, tag("ck-revisor", session, name))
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
        return findings
````

Em `ckbot/runner.py`, no topo, adicione `from . import babysit`.

Em `handle_review`, chame `self.review_pr(...)` e remova a label no fim. Em `handle_babysit`, use o
retorno para o estado.

Depois, em `handle_babysit`, depois da validação e antes de salvar:

```python
        head_sha = pr["head"]["sha"]
        state = self.store.pull_request(repo, number)
        if state.get("head_sha") != head_sha or not state.get("reviewed_sha"):
            findings = self.review_pr(repo, number, pr, cfg, state.get("reviewed_sha"))
            for f in findings:
                f.setdefault("origem", "ckbot")
                f.setdefault("status", "pendente")
            threads = self.gh.review_threads(repo, number)
            state["achados"] = babysit.merge_threads((state.get("achados") or []) + findings, threads)
            state["head_sha"] = head_sha
            state["reviewed_sha"] = head_sha
            state["fase"] = "corrigindo" if babysit.pending(state["achados"]) else "limpo"
            self.store.save_pull_request(state)
            self.store.log(repo, number, "babysit_review", None,
                           {"fase": state["fase"], "achados": len(state["achados"])})
```

Mantenha `handle_review` one-shot funcionando: ele chama `review_pr`, posta, remove a label. Não
regrave estado de PR nesse caminho.

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_babysit_faz_review_e_guarda_achados tests.test_ckbot.BotTest.test_babysit_sem_achados_fica_limpo -v`

Expected: PASS.

- [ ] **Step 5: Commitar**

```bash
git add ckbot/runner.py tests/test_ckbot.py
git commit -m "adiciona: review e estado inicial do babysit"
```

---

### Task 8: Fixer persistente, rodadas e máquina de estados

**Files:**
- Modify: `ckbot/runner.py` (`handle_babysit`, `run_fixer`, `refresh_findings`)
- Test: `tests/test_ckbot.py`

**Interfaces:**
- Consumes: `babysit.build_fixer_prompt`, `babysit.merge_threads`, `babysit.MAX_RODADAS`, `Store`, `GitHub`.
- Produces: `run_fixer(repo, number, cfg, state, pr) -> None`; estado atualizado após a rodada.

- [ ] **Step 1: Escrever os testes que falham**

Adicione em `BotTest`:

````python
    def test_fixer_reusa_a_sessao_na_segunda_rodada(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        reply = ('```json\n{"achados": [{"severidade": "alta", "arquivo": "a.py", "linha": 3, '
                 '"titulo": "x", "detalhe": "y"}]}\n```')
        engine = FakeEngine([reply, "corrigi", "corrigi 2"])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")), \
                mock.patch.object(bot, "review_pr", return_value=[{"arquivo": "a.py", "linha": 3}]):
            state = bot.store.pull_request(REPO, 12)
            state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="corrigindo",
                         achados=[{"id": "thread:PRRT_1", "origem": "ckbot", "thread_id": "PRRT_1",
                                   "comment_id": 900, "arquivo": "a.py", "linha": 3, "status": "pendente",
                                   "severidade": "alta", "titulo": "x", "detalhe": "y"}])
            bot.store.save_pull_request(state)
            bot.tick()
            bot.tick()
        fix_sessions = [s for s in engine.sessions if s[1] is False]
        self.assertGreaterEqual(len(fix_sessions), 1)
        self.assertEqual(bot.store.pull_request(REPO, 12)["sessao"], "sessao-1")

    def test_max_rodadas_bloqueia(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        bot = self.bot(gh, FakeEngine(["corrigi", "corrigi", "corrigi"]))
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            state = bot.store.pull_request(REPO, 12)
            state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="corrigindo",
                         rodadas=3, achados=[{"id": "thread:PRRT_1", "origem": "ckbot",
                                              "thread_id": "PRRT_1", "comment_id": 900,
                                              "arquivo": "a.py", "linha": 3, "status": "pendente",
                                              "severidade": "alta", "titulo": "x", "detalhe": "y"}])
            bot.store.save_pull_request(state)
            bot.handle_babysit(REPO, pr, "ckbot:babysit")
        self.assertEqual(bot.store.pull_request(REPO, 12)["fase"], "bloqueado")
````

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_fixer_reusa_a_sessao_na_segunda_rodada tests.test_ckbot.BotTest.test_max_rodadas_bloqueia -v`

Expected: FAIL.

- [ ] **Step 3: Implementar**

Em `handle_babysit`, antes do review, se a fase for `corrigindo`:

```python
        state = self.store.pull_request(repo, number)
        if state["fase"] == "corrigindo" and state["rodadas"] >= babysit.MAX_RODADAS:
            state["fase"] = "bloqueado"
            self.store.save_pull_request(state)
            self.gh.comment(repo, number, f"{tag('ck-watchdog')} · o babysit bateu {babysit.MAX_RODADAS} "
                            "rodadas sem limpar; paro aqui até um push humano, uma resposta ou a label "
                            "ser recolocada.")
            return
        if state["fase"] == "corrigindo" and babysit.pending(state["achados"]):
            self.run_fixer(repo, number, cfg, state, pr)
            return
```

`run_fixer`:

````python
    def run_fixer(self, repo: str, number: int, cfg: dict, state: dict, pr: dict) -> None:
        head = pr["head"]
        with self.git_lock:
            cwd, branch = step.ensure_pr_worktree(cfg, number, head["ref"], head["sha"])
            requester = state.get("autor")
            if requester:
                step.set_author(cwd, *self.author(requester))
        name, model = step.pick_model(self.data, {"modelos": {}}, "execucao", self.engines)
        engine, spec = self.engines[model["motor"]], model_spec(name, model)
        fresh = not state.get("sessao")
        session = state.get("sessao")
        if fresh:
            session = engine.start(f"{repo}#{number} babysit", cwd, spec)
            state["sessao"] = session
            state["modelo"] = name
            self.store.save_pull_request(state)
        trailer = f"Ckbot: ck-babysitter · sessão {session} · {name}\nPedido-por: @{requester or '?'}"
        prompt = babysit.build_fixer_prompt(state, requester or "?", f"{repo}", cwd, branch, trailer)
        self.store.log(repo, number, "babysit_fix", None, {"fase": "corrigindo", "modelo": name, "sessao": session})
        try:
            session, reply = engine.run(prompt, spec, cwd, session, f"{repo}#{number} babysit", fresh=fresh)
        except EngineError as error:
            state["falhas"] = int(state.get("falhas", 0)) + 1
            state["fase"] = "aguardando_humano"
            self.store.save_pull_request(state)
            self.store.log(repo, number, "babysit_erro", None, {"erro": str(error), "fase": "corrigindo"})
            self.gh.comment(repo, number, f"{tag('ck-babysitter')} · o fixer falhou nesta rodada:\n\n```\n{error}\n```")
            return
        state["sessao"] = session
        state["rodadas"] = int(state.get("rodadas", 0)) + 1
        pr = self.gh.pr(repo, number)
        state["head_sha"] = pr["head"]["sha"]
        state["achados"] = babysit.merge_threads(state["achados"], self.gh.review_threads(repo, number))
        if pr["head"]["sha"] != state.get("reviewed_sha"):
            state["fase"] = "revisando"
        elif babysit.pending(state["achados"]):
            state["fase"] = "bloqueado" if state["rodadas"] >= babysit.MAX_RODADAS else "corrigindo"
        elif any(f.get("status") == "nota" for f in state["achados"]):
            state["fase"] = "aguardando_humano"
        else:
            state["fase"] = "limpo"
        self.store.save_pull_request(state)
        self.store.log(repo, number, "babysit_fix_fim", None,
                       {"fase": state["fase"], "rodadas": state["rodadas"], "sessao": session})
        self.gh.comment(repo, number, f"{tag('ck-babysitter', session, name)} · rodada de correção\n\n{reply}")
````

Em `handle_babysit`, se `state["fase"] == "revisando"` ou `"aguardando_review"`, faça o review do
Task 7; se `"limpo"`/`"aguardando_humano"`, busque threads novas; se houver pendência, mude para
`corrigindo` e chame `run_fixer`.

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_fixer_reusa_a_sessao_na_segunda_rodada tests.test_ckbot.BotTest.test_max_rodadas_bloqueia -v`

Expected: PASS.

- [ ] **Step 5: Rodar a suíte para não regredir**

Run: `python3 -m unittest discover -s tests -v`

Expected: PASS.

- [ ] **Step 6: Commitar**

```bash
git add ckbot/runner.py tests/test_ckbot.py
git commit -m "adiciona: fixer persistente e maquina de estados do babysit"
```

---

### Task 9: Threads humanas, status e documentação

**Files:**
- Modify: `ckbot/runner.py` (refresh de threads humanas)
- Modify: `ckbot/cli.py` (`cmd_status` e `cmd_sessoes`)
- Modify: `README.md`
- Test: `tests/test_ckbot.py`, `tests/test_babysit.py`

**Interfaces:**
- Consumes: `babysit.merge_threads`, `GitHub.review_threads`.
- Produces: thread humana nova vira `pendente`; nota fica aberta; status mostra PRs; README documenta a label.

- [ ] **Step 1: Escrever os testes que falham**

Adicione em `BotTest`:

```python
    def test_thread_humana_nova_acorda_o_fixer(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_9", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 999, "body": "humano: isso quebra", "path": "b.py", "line": 7,
             "author": {"login": "bia"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        engine = FakeEngine(["tratei"])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            state = bot.store.pull_request(REPO, 12)
            state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="limpo",
                         sessao="ses_1", modelo="deepseek-v4.1-flash")
            bot.store.save_pull_request(state)
            bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertEqual(state["achados"][0]["origem"], "humano")
        self.assertEqual(state["achados"][0]["status"], "pendente")
```

Adicione em `PullRequestStoreTest` um teste de status:

```python
    def test_status_mostra_pr_em_babysit(self):
        from ckbot import cli
        store = Store(":memory:")
        pr = store.pull_request(REPO, 12)
        pr.update(ativa=True, fase="corrigindo", head_sha="abc", rodadas=1)
        store.save_pull_request(pr)
        with mock.patch.object(cli, "Store", return_value=store), \
                mock.patch.object(cli, "config") as cfg:
            cfg.load.return_value = data()
            # cmd_status imprime; o teste só garante que não explode e contém a PR
            from io import StringIO
            import contextlib
            out = StringIO()
            with contextlib.redirect_stdout(out):
                cli.cmd_status(mock.Mock())
        self.assertIn("#12", out.getvalue())
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_thread_humana_nova_acorda_o_fixer tests.test_ckbot.PullRequestStoreTest.test_status_mostra_pr_em_babysit -v`

Expected: FAIL.

- [ ] **Step 3: Implementar**

Em `handle_babysit`, quando a fase for `limpo`/`aguardando_humano`, faça:

```python
        threads = self.gh.review_threads(repo, number)
        state["achados"] = babysit.merge_threads(state["achados"], threads)
        if babysit.pending(state["achados"]):
            state["fase"] = "corrigindo"
        else:
            state["fase"] = "aguardando_humano" if any(
                f.get("status") == "nota" for f in state["achados"]) else "limpo"
        self.store.save_pull_request(state)
```

Em `cmd_status`, adicione depois da seção de reviews:

```python
    print("PRs em babysit")
    prs = store.active_pull_requests()
    if not prs:
        print("  nenhuma")
    for pr in prs:
        print(f"  {pr['repo']}#{pr['number']}  fase={pr['fase']}  head={pr.get('head_sha') or '-'}  "
              f"review={pr.get('reviewed_sha') or '-'}  rodada={pr.get('rodadas', 0)}  "
              f"pendentes={sum(1 for f in pr.get('achados') or [] if f.get('status') == 'pendente')}")
```

Atualize o `README.md` na seção “Na issue” com uma subseção “Babysit de PR” explicando a label
`ckbot:babysit`, a sessão persistente, o review fresco, a política de thread humana e o “nunca
merge”.

- [ ] **Step 4: Rodar e ver passar**

Run: `python3 -m unittest tests.test_ckbot.BotTest.test_thread_humana_nova_acorda_o_fixer tests.test_ckbot.PullRequestStoreTest.test_status_mostra_pr_em_babysit -v`

Expected: PASS.

- [ ] **Step 5: Rodar a suíte inteira**

Run: `python3 -m unittest discover -s tests -v`

Expected: PASS.

- [ ] **Step 6: Commitar**

```bash
git add ckbot/runner.py ckbot/cli.py README.md tests/test_ckbot.py
git commit -m "adiciona: threads humanas e status do babysit"
```

---

### Task 10: Teste de ciclo completo e fechamento

**Files:**
- Test: `tests/test_ckbot.py` (novo `BabysitCycleTest`)
- Modify: `README.md` se faltar algum detalhe de operação

**Interfaces:**
- Consumes: tudo das tasks anteriores.
- Produces: prova de que label → review → fixer → re-review → limpo funciona sem merge.

- [ ] **Step 1: Escrever o teste que falha**

````python
class BabysitCycleTest(unittest.TestCase):
    def test_ciclo_label_review_fix_limpo(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "s1", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        engine = FakeEngine([
            '```json\n{"achados": [{"severidade": "alta", "arquivo": "a.py", "linha": 3, '
            '"titulo": "x", "detalhe": "y"}]}\n```',
            "corrigi",
            "```json\n{\"achados\": []}\n```",
        ])
        bot = Bot(data(), Store(":memory:"), gh, {"opencode": engine}, "ckbot-app")
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            bot.tick()      # review + achado
            gh.threads = [{"id": "PRRT_1", "isResolved": True, "comments": {"nodes": [
                {"databaseId": 900, "body": "🤖 achado", "path": "a.py", "line": 3,
                 "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
                {"databaseId": 901, "body": "Fixed in abc1234.", "path": "a.py", "line": 3,
                 "author": {"login": "ana"}, "createdAt": "2026-12-03T12:01:00Z"}]}}]  # fixer resolveu
            pr["head"]["sha"] = "s2"
            bot.tick()      # fixer
            bot.tick()      # re-review limpo
        state = bot.store.pull_request(REPO, 12)
        self.assertEqual(state["fase"], "limpo")
        self.assertEqual(state["head_sha"], "s2")
        self.assertEqual(gh.merged, [])
        self.assertEqual(gh.tagged, [])
````

- [ ] **Step 2: Rodar e ver falhar**

Run: `python3 -m unittest tests.test_ckbot.BabysitCycleTest -v`

Expected: FAIL enquanto o ciclo ainda não estiver completo.

- [ ] **Step 3: Ajustar o ciclo até passar**

Corrija a ordem de `handle_babysit` para:
1. validar label/autor;
2. se `fase in ("aguardando_review", "revisando")` ou `head_sha != reviewed_sha`, rodar `review_pr`;
3. se `corrigindo` e pendente, rodar `run_fixer`;
4. se `limpo`/`aguardando_humano`, buscar threads humanas e, se houver pendência, `run_fixer`;
5. nunca merge/tag.

- [ ] **Step 4: Rodar o teste**

Run: `python3 -m unittest tests.test_ckbot.BabysitCycleTest -v`

Expected: PASS.

- [ ] **Step 5: Rodar a suíte inteira**

Run: `python3 -m unittest discover -s tests -v`

Expected: PASS.

- [ ] **Step 6: Commitar**

```bash
git add tests/test_ckbot.py README.md
git commit -m "adiciona: teste de ciclo completo do babysit"
```

---

## Self-Review

- [ ] Spec coberto: label/autorização, review no head, threads, parser, sessão persistente,
      review fresco, human threads, estado, worktree, status, limites, no-merge.
- [ ] Todos os passos têm comando, código e `Expected`.
- [ ] Não há `TBD`, `TODO`, “similar à task N” ou “implemente depois”.
- [ ] Nomes de funções/colunas consistentes: `pull_request`, `save_pull_request`,
      `active_pull_requests`, `ensure_pr_worktree`, `review_threads`, `merge_threads`,
      `build_fixer_prompt`, `MAX_RODADAS`.
- [ ] Cada item do Review Focus tem teste na task correspondente.
