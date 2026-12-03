import copy
import json
import threading
import time
import unittest
from unittest import mock

from ckbot import access, config, orchestrator, step
from ckbot.engines import EngineError, LimitReached
from ckbot.runner import Bot
from ckbot.store import Store

REPO = "dono/repo"


def data():
    d = copy.deepcopy(config.DEFAULT)
    d["repos"][REPO] = {
        "caminho": "/tmp/repo", "label": "ckbot", "review_label": "ckbot:review",
        "cargos": {"ana": "dono", "bia": "dev", "caio": "revisor"},
    }
    return d


def labeled(login, label="ckbot", event="labeled"):
    return {"event": event, "label": {"name": label}, "actor": {"login": login}}


class FakeGitHub:
    def __init__(self, issues=None, events=None, comments=None):
        self.issues = issues or []
        self.events_ = events or []
        self.comments_ = comments or []
        self.posted, self.added, self.removed = [], [], []

    def labeled(self, repo, label):
        return [i for i in self.issues if label in i["labels"]]

    def events(self, repo, number):
        return self.events_

    def comments(self, repo, number, after_id=0):
        return [c for c in self.comments_ if c["id"] > after_id]

    def comment(self, repo, number, body):
        self.posted.append(body)
        return {"id": 10_000 + len(self.posted)}

    def add_labels(self, repo, number, labels):
        self.added.extend(labels)

    def remove_label(self, repo, number, label):
        self.removed.append(label)

    def create_label(self, repo, name, color, description):
        self.labels = getattr(self, "labels", set())
        if name in self.labels:
            return False
        self.labels.add(name)
        return True

    pulls = []
    merged, tagged = [], []

    def pr_for_issue(self, repo, number):
        return next((p for p in self.pulls if p["head"]["ref"].startswith(f"{number}-")), None)

    def merge_pr(self, repo, number, method="merge"):
        self.merged = self.merged + [number]
        return "abc1234def"

    def tags(self, repo):
        return ["v0.1.9", "v0.1.10", "nada"]

    def create_tag(self, repo, tag, sha):
        self.tagged = self.tagged + [(tag, sha)]

    def create_release(self, repo, tag):
        return f"https://github.com/{repo}/releases/tag/{tag}"

    def user(self, login):
        return {"id": 42, "login": login, "name": login.title()}

    def pr(self, repo, number):
        item = next((i for i in self.issues if i["number"] == number), {})
        return {"number": number, "state": "open",
                "user": item.get("user", {"login": "ana"}),
                "head": item.get("head", {"ref": "x", "sha": "headsha", "repo": {"full_name": repo}}),
                "base": {"ref": "main"}}

    threads = []

    def review_threads(self, repo, number):
        return self.threads

    merged_prs, closed = [], []

    def merged_pr_for_issue(self, repo, number):
        return next((p for p in self.merged_prs if p["head"]["ref"].startswith(f"{number}-")), None)

    def branch_sha(self, repo, branch):
        return "mainsha1234"

    def close_issue(self, repo, number):
        self.closed = self.closed + [number]

    def review_comment(self, repo, number, sha, path, line, body):
        if path == "fora/do/diff.py":
            raise RuntimeError("HTTP 422")
        self.inline = getattr(self, "inline", []) + [(path, line, body)]
        return {"id": 899 + len(self.inline), "html_url": f"https://x/{path}#{line}"}


class FakeEngine:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def start(self, title, cwd, model):
        self.started = getattr(self, "started", 0) + 1
        return "sessao-1" if self.started == 1 else f"sessao-{self.started}"

    def run(self, prompt, model, cwd, session=None, title="", fresh=False):
        self.prompts.append((prompt, model["id"]))
        self.cwds = getattr(self, "cwds", []) + [cwd]
        self.sessions = getattr(self, "sessions", []) + [(session, fresh)]
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return session or "sessao-1", reply


FOOTER_WAIT = '\n<!-- ckbot: {"fase": "triagem", "proxima": "brainstorm", "aguardando": true} -->'


def comment(id_, login, body):
    return {"id": id_, "user": {"login": login}, "body": body}


ISSUE = {"number": 7, "title": "Painel de clima", "body": "Quero um painel.", "labels": ["ckbot"]}


class AccessTest(unittest.TestCase):
    def test_so_o_dono_ativa(self):
        d = data()
        self.assertEqual(access.label_allowed(d, REPO, [labeled("ana")], "ckbot"), (True, "ana"))
        self.assertEqual(access.label_allowed(d, REPO, [labeled("bia")], "ckbot"), (False, "bia"))
        # quem vale é o último que colocou
        events = [labeled("ana"), labeled("ana", event="unlabeled"), labeled("zeca")]
        self.assertEqual(access.label_allowed(d, REPO, events, "ckbot"), (False, "zeca"))

    def test_cargos(self):
        d = data()
        self.assertTrue(access.can(d, REPO, "BIA", "aprovar"))
        self.assertFalse(access.can(d, REPO, "caio", "aprovar"))
        self.assertFalse(access.can(d, REPO, "zeca", "responder"))

    def test_cargo_babysit(self):
        d = data()
        self.assertTrue(access.can(d, REPO, "ana", "babysit"))
        self.assertTrue(access.can(d, REPO, "bia", "babysit"))
        self.assertFalse(access.can(d, REPO, "caio", "babysit"))


class OrchestratorTest(unittest.TestCase):
    def test_valida_modelo_cargo_e_motor(self):
        d = data()
        raw = {"instrucoes": [
            {"tipo": "modelo", "modelo": "opus", "fases": ["spec"], "autor": "bia"},
            {"tipo": "modelo", "modelo": "gpt-9", "autor": "ana"},
            {"tipo": "modelo", "modelo": "sonnet", "autor": "caio"},
            {"tipo": "pausar", "autor": "zeca"},
        ], "pedido_fora_da_lista": ""}
        valid, notes = orchestrator.validate(raw, d, REPO, "brainstorm", {"opencode", "claude"})
        self.assertEqual(valid, [{"tipo": "modelo", "modelo": "opus", "fases": ["spec"]}])
        self.assertTrue(any("gpt-9" in n for n in notes))
        self.assertTrue(any("@caio" in n for n in notes))
        self.assertTrue(any("@zeca" in n for n in notes))
        # sem o motor do Claude, opus não vale
        valid, notes = orchestrator.validate(raw, d, REPO, "brainstorm", {"opencode"})
        self.assertEqual(valid, [])

    def test_effort(self):
        d = data()
        raw = {"instrucoes": [
            {"tipo": "modelo", "modelo": "opus", "esforco": "max", "fases": ["spec"], "autor": "ana"},
            {"tipo": "modelo", "modelo": "deepseek-v4.1-flash", "esforco": "xhigh", "autor": "ana"},
            {"tipo": "esforco", "esforco": "low", "fases": ["plano"], "autor": "bia"},
            {"tipo": "esforco", "esforco": "turbo", "autor": "ana"},
        ]}
        valid, notes = orchestrator.validate(raw, d, REPO, "execucao", {"opencode", "claude"})
        self.assertEqual(valid[0], {"tipo": "modelo", "modelo": "opus", "fases": ["spec"], "esforco": "max"})
        self.assertNotIn("esforco", valid[1])  # o OpenCode não tem xhigh
        self.assertEqual(valid[2], {"tipo": "esforco", "esforco": "low", "fases": ["plano"]})
        self.assertEqual(len(valid), 3)
        self.assertTrue(any("turbo" in n for n in notes))

    def test_json_com_texto_em_volta(self):
        self.assertEqual(orchestrator.parse_json('ok ```json\n{"instrucoes": []}\n```'), {"instrucoes": []})
        self.assertEqual(orchestrator.parse_json("sem json"), {"instrucoes": []})


class EffortTest(unittest.TestCase):
    def test_effort_da_issue_por_cima_do_padrao(self):
        d = data()
        issue = {"modelos": {"spec": "opus"}, "esforcos": {"spec": "max", "plano": "xhigh"}}
        engines = {"opencode": object(), "claude": object()}
        self.assertEqual(step.pick_model(d, issue, "spec", engines)[1]["esforco"], "max")
        # plano cai no deepseek (OpenCode), que não aceita xhigh: fica o padrão do modelo
        self.assertEqual(step.pick_model(d, issue, "plano", engines)[1]["esforco"], "max")

    def test_claude_recebe_effort(self):
        from ckbot.engines import Claude
        engine = Claude("api", "k")
        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(stdout='{"result": "ok", "session_id": "s"}', stderr="")
            engine.run("oi", {"id": "opus", "esforco": "max"}, "/tmp")
        command = run.call_args[0][0]
        self.assertEqual(command[command.index("--effort") + 1], "max")


class ConfigTest(unittest.TestCase):
    def test_config_antigo_ganha_o_effort_padrao(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({"modelos": {
                "deepseek-v4.1-flash": {"motor": "opencode", "provider": "opencode-go", "variant": "max",
                                        "fases": ["triagem"]},
                "sonnet": {"motor": "claude", "fases": ["spec"]},
            }}))
            with mock.patch.object(config, "CONFIG_FILE", path):
                models = config.load()["modelos"]
        self.assertEqual(models["deepseek-v4.1-flash"]["esforco"], "max")
        self.assertEqual(models["sonnet"]["esforco"], "high")
        self.assertEqual(models["sonnet"]["fases"], ["spec"])  # o que foi gravado vale


class ServiceAndUpdateTest(unittest.TestCase):
    def test_unit_do_systemd(self):
        from ckbot import cli
        text = cli.unit_text("opencode-v2.service")
        self.assertIn("After=network-online.target opencode-v2.service", text)
        self.assertIn("Restart=always", text)
        self.assertIn(" run\n", text)

    def fake_git(self, outputs):
        """`_git` falso: `outputs` mapeia o subcomando para stdout (lista = em sequência)."""
        calls = []

        def run(path, *args, timeout=20):
            calls.append(args)
            value = outputs.get(args[0], "")
            out = value.pop(0) if isinstance(value, list) else value
            return mock.Mock(stdout=out, stderr="", returncode=0)

        return run, calls

    def test_nao_mexe_em_clone_com_alteracao(self):
        from pathlib import Path
        from ckbot import update
        run, calls = self.fake_git({"status": " M ckbot/cli.py"})
        with mock.patch.object(update, "_git", run), mock.patch.object(Path, "exists", lambda self: True):
            self.assertFalse(update.update_repo(Path("/x")))
        self.assertFalse(any(a[0] in ("checkout", "merge") for a in calls))

    def test_avisa_versao_nova_mesmo_sem_poder_atualizar(self):
        import io
        from pathlib import Path
        from ckbot import update
        run, calls = self.fake_git({"status": " M x.py", "ls-remote": "x\trefs/tags/v0.3.0",
                                    "describe": "v0.2.1", "rev-parse": "aaa"})
        err = io.StringIO()
        with mock.patch.object(update, "_git", run), mock.patch.object(Path, "exists", lambda self: True), \
                mock.patch("sys.stderr", err):
            self.assertFalse(update.update_repo(Path("/x")))
        self.assertIn("v0.2.1 → v0.3.0", err.getvalue())
        self.assertFalse(any(a[0] == "checkout" for a in calls))

    def test_tag_mais_nova_por_numero(self):
        from pathlib import Path
        from ckbot import update
        listing = "a\trefs/tags/v0.9.0\nb\trefs/tags/v0.10.0\nc\trefs/tags/outra"
        run, _ = self.fake_git({"ls-remote": listing})
        with mock.patch.object(update, "_git", run):
            self.assertEqual(update.latest_tag(Path("/x")), "v0.10.0")

    def test_vai_para_a_versao_nova(self):
        from pathlib import Path
        from ckbot import update
        run, calls = self.fake_git({
            "status": "", "rev-parse": ["aaa", "bbb"],
            "ls-remote": "x\trefs/tags/v0.2.0", "describe": "v0.1.0",
        })
        with mock.patch.object(update, "_git", run), mock.patch.object(Path, "exists", lambda self: True):
            self.assertTrue(update.update_repo(Path("/x")))
        self.assertIn(("checkout", "-q", "v0.2.0"), calls)

    def test_desliga_por_variavel(self):
        from ckbot import update
        with mock.patch.dict("os.environ", {"CKBOT_NO_UPDATE": "1"}):
            self.assertFalse(update.enabled({"auto_update": True}))
        self.assertFalse(update.enabled({"auto_update": False}))


class FooterTest(unittest.TestCase):
    def test_rodape(self):
        self.assertEqual(step.parse_footer("texto" + FOOTER_WAIT),
                         {"fase": "triagem", "proxima": "brainstorm", "aguardando": True})
        self.assertIsNone(step.parse_footer("sem rodapé"))
        self.assertIsNone(step.parse_footer('<!-- ckbot: {"fase": "xpto"} -->'))


@mock.patch("ckbot.step.set_author", lambda cwd, name, email: None)
@mock.patch("ckbot.step.ensure_worktree", lambda cfg, n, t: ("/tmp/wt", "7-painel-de-clima"))
@mock.patch("ckbot.step.ensure_pr_worktree", lambda cfg, n, ref, sha: ("/tmp/pr-wt", f"ckbot/pr-{n}"))
class BotTest(unittest.TestCase):
    def bot(self, gh, engine, d=None):
        return Bot(d or data(), Store(":memory:"), gh, {"opencode": engine}, "ckbot-app")

    def test_repo_tick_cria_as_labels_que_faltam(self):
        gh = FakeGitHub()
        self.bot(gh, FakeEngine([])).tick()
        self.assertIn("ckbot", gh.labels)
        self.assertIn("ckbot:review", gh.labels)
        self.assertIn("ckbot:babysit", gh.labels)

    def test_label_de_quem_nao_e_dono_e_removida(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("bia")])
        engine = FakeEngine([])
        self.bot(gh, engine).tick()
        self.assertIn("ckbot", gh.removed)
        self.assertIn("dono", gh.posted[0])
        self.assertEqual(engine.prompts, [])

    def test_dono_ativa_e_o_bot_faz_a_triagem(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["É uma feature com design. Posso seguir?" + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        bot.tick()
        prompt, model = engine.prompts[0]
        self.assertIn("ckbot-issue", prompt)
        self.assertIn("dev-issues-em-lote", prompt)  # harness padrão da triagem
        self.assertIn("Quero um painel.", prompt)
        self.assertEqual(model, "deepseek-v4.1-flash")
        self.assertIn("já estou olhando", gh.posted[0])  # aviso antes da fase, que demora
        self.assertIn("começando a fase `triagem`", gh.posted[1])  # diz o que vai fazer
        self.assertIn("sessão `sessao-1`", gh.posted[2])
        row = bot.store.db.execute("select detalhe from log where evento = 'passo'").fetchone()
        self.assertEqual(json.loads(row["detalhe"])["sessao"], "sessao-1")
        self.assertTrue(gh.posted[0].startswith("🤖 **ck-vigia** · vi a label"))  # quem fala, sempre
        # etiqueta · sessão · modelo, já no aviso de início
        self.assertTrue(gh.posted[1].startswith("🤖 **ck-triador** · sessão `sessao-1` · `deepseek-v4.1-flash (max)` · começando"))
        self.assertTrue(gh.posted[2].startswith("🤖 **ck-triador** · sessão `sessao-1`"))
        self.assertIn("· fase `triagem`", gh.posted[2])
        self.assertIn("ckbot:aguardando", gh.added)
        # aguardando e sem comentário de quem tem cargo: não roda de novo
        gh.comments_.append(comment(1, "zeca", "faz em Rust"))
        bot.tick()
        self.assertEqual(len(engine.prompts), 1)

    def test_comentario_do_dev_troca_modelo_em_linguagem_natural(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        orchestrator_reply = '{"instrucoes": [{"tipo": "modelo", "modelo": "deepseek-v4.1-flash", "fases": ["spec"], "autor": "bia"}]}'
        engine = FakeEngine(["Posso seguir?" + FOOTER_WAIT, orchestrator_reply, "Primeira pergunta?" + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        bot.tick()
        gh.comments_.append(comment(2, "bia", "pode seguir, e a spec faz no deepseek"))
        bot.tick()
        issue = bot.store.issue(REPO, 7)
        self.assertEqual(issue["modelos"], {"spec": "deepseek-v4.1-flash"})
        self.assertIn("Modelo de spec: deepseek-v4.1-flash.", gh.posted[-1])
        self.assertIn("@bia (dev)", engine.prompts[-1][0])

    def test_toda_volta_loga_o_que_achou(self):
        with self.assertLogs("ckbot", "INFO") as logs:
            self.bot(FakeGitHub(), FakeEngine([])).tick()
        self.assertIn("issues com `ckbot`: nenhuma", logs.output[0])

    def test_review_avisa_na_pr_e_na_issue(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        gh.targets = []
        gh.comment = lambda repo, number, body: (gh.targets.append((number, body)), {"id": 1})[1]
        bot = self.bot(gh, FakeEngine(['{"achados": []}']))
        issue = bot.store.issue(REPO, 7)
        issue.update(ativa=True, fase="validacao", pr=12)
        bot.store.save(issue)
        bot.tick()
        on_issue = [b for n, b in gh.targets if n == 7]
        self.assertIn("revisando a PR #12", on_issue[0])
        self.assertIn("review da PR #12 terminou", on_issue[1])
        self.assertIn("revisando a PR", [b for n, b in gh.targets if n == 12][0])
        self.assertFalse(any("ainda" in b for _, b in gh.targets))  # sem aviso de 5 em 5 min

    def test_issues_rodam_em_paralelo(self):
        both = threading.Barrier(2, timeout=2)  # só passa se as duas fases rodarem juntas
        class Together(FakeEngine):
            def run(self, *a, **k):
                both.wait()
                return super().run(*a, **k)
        other = {**ISSUE, "number": 8}
        gh = FakeGitHub(issues=[ISSUE, other], events=[labeled("ana")])
        self.bot(gh, Together(["ok" + FOOTER_WAIT] * 2)).tick()
        self.assertEqual(sum(b.startswith("🤖 **ck-triador**") and "· fase `triagem`" in b for b in gh.posted), 2)

    def test_limite_de_paralelo(self):
        d = data()
        d["paralelo"] = 1
        other = {**ISSUE, "number": 8}
        engine = FakeEngine(["ok" + FOOTER_WAIT] * 2)
        bot = self.bot(FakeGitHub(issues=[ISSUE, other], events=[labeled("ana")]), engine, d)
        with mock.patch.object(threading.Thread, "is_alive", return_value=True):
            bot.tick(wait=False)  # a primeira "ainda roda": a segunda fica para a próxima volta
        for t in bot.running.values():
            t.join()
        self.assertEqual(len(bot.running), 1)

    def test_comentario_do_dono_pela_mesma_conta_do_bot_vale(self):
        # token pessoal: o bot comenta como "ana", que também é a dona
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["Posso seguir?" + FOOTER_WAIT, '{"instrucoes": []}', "Seguindo." + FOOTER_WAIT])
        bot = Bot(data(), Store(":memory:"), gh, {"opencode": engine}, "ana")
        bot.tick()
        gh.comments_ += [
            comment(1, "ana", "**ckbot** · fase `triagem` · resposta antiga, sem marca"),
            comment(2, "ana", "vi a label\n\n<!-- ckbot-bot -->"),
            comment(3, "ana", "Pode seguir"),
        ]
        bot.tick()
        self.assertEqual(len(engine.prompts), 3)  # triagem, orquestrador, próxima fase
        self.assertIn("Pode seguir", engine.prompts[-1][0])
        self.assertNotIn("resposta antiga", engine.prompts[-1][0])

    def test_tirar_a_label_pausa(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        bot = self.bot(gh, FakeEngine(["ok" + FOOTER_WAIT]))
        bot.tick()
        gh.issues = []
        bot.tick()
        self.assertFalse(bot.store.issue(REPO, 7)["ativa"])

    def test_limite_do_claude_pausa_e_avisa(self):
        d = data()
        d["modelos"] = {"sonnet": {"motor": "claude", "fases": ["triagem"]}}
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        bot = Bot(d, Store(":memory:"), gh, {"claude": FakeEngine([LimitReached("usage limit")])}, "ckbot-app")
        bot.tick()
        self.assertIn("limite", gh.posted[-1])
        self.assertTrue(bot.store.issue(REPO, 7)["aguardando"])

    def test_review_por_label_so_comenta(self):
        pr = {"number": 9, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        engine = FakeEngine(['{"achados": []}'])
        self.bot(gh, engine).tick()
        prompt = engine.prompts[0][0]
        self.assertIn("revisar-pr", prompt)
        self.assertIn("Só revise", prompt)  # o review não refuta nem corrige
        self.assertNotIn("refutar-achados", prompt)
        self.assertIn("ckbot:review", gh.removed)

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
        self.assertTrue(any("Não consegui estruturar" in b for b in gh.posted))
        self.assertFalse(any("```json" in b for b in gh.posted))

    def test_post_findings_guarda_comment_id(self):
        gh = FakeGitHub()
        bot = self.bot(gh, FakeEngine([]))
        findings = [{"severidade": "alta", "arquivo": "a.py", "linha": 3, "titulo": "x", "detalhe": "y"}]
        bot.post_findings(REPO, 12, findings, "quem")
        self.assertTrue(findings[0]["comment_id"])
        self.assertTrue(findings[0]["url"].startswith("https://x/"))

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
        engine = FakeEngine(['```json\n{"achados": []}\n```'])
        bot = self.bot(gh, engine)
        bot.tick()
        self.assertEqual(len(engine.prompts), 1)  # o babysit fez o review
        self.assertIn("ckbot:review", gh.removed)  # a label one-shot foi removida
        self.assertEqual(bot.store.pull_request(REPO, 12)["fase"], "limpo")

    def test_review_roda_na_worktree_da_pr(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        engine = FakeEngine(['{"achados": []}'])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")) as wt:
            bot.tick()
        wt.assert_called_once()
        self.assertEqual(engine.cwds, ["/tmp/pr-wt"])

    def test_babysit_faz_review_e_guarda_achados(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado\n<!-- ckbot-bot -->", "path": "a.py", "line": 3,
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
        self.assertEqual(gh.added.count("ckbot:pronto"), 1)  # PR sem achado: label de pronto
        bot.tick()
        self.assertEqual(gh.added.count("ckbot:pronto"), 1)  # só na transição, não a cada volta

    def test_fixer_reusa_a_sessao_na_segunda_rodada(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado\n<!-- ckbot-bot -->", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        engine = FakeEngine(["corrigi", "corrigi 2"])
        bot = self.bot(gh, engine)
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="corrigindo",
                     achados=[{"id": "thread:PRRT_1", "origem": "ckbot", "thread_id": "PRRT_1",
                               "comment_id": 900, "arquivo": "a.py", "linha": 3, "status": "pendente",
                               "severidade": "alta", "titulo": "x", "detalhe": "y"}])
        bot.store.save_pull_request(state)
        bot.tick()  # rodada 1 sem commit: espera uma pessoa (trava de "sem progresso")
        gh.threads[0]["comments"]["nodes"].append(
            {"databaseId": 901, "body": "Ainda quebra no caso X.", "path": "a.py", "line": 3,
             "author": {"login": "bia"}, "createdAt": "2026-12-03T12:05:00Z"})
        bot.tick()  # a resposta humana acorda o fixer, que retoma a mesma sessão
        fix_sessions = [s for s in engine.sessions if s[1] is False]
        self.assertGreaterEqual(len(fix_sessions), 1)
        self.assertEqual(bot.store.pull_request(REPO, 12)["sessao"], "sessao-1")

    def test_falha_de_review_nao_marca_head_revisado(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = []
        engine = FakeEngine(["sem json", "ainda sem json"])
        bot = self.bot(gh, engine)
        bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertIsNone(state["reviewed_sha"])
        self.assertEqual(state["review_falhou"], "headsha")
        self.assertEqual(len(engine.prompts), 2)
        bot.tick()
        self.assertEqual(len(engine.prompts), 2)  # não re-revisa o mesmo head falho

    def test_sessao_morta_do_fixer_e_reconstruida(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado\n<!-- ckbot-bot -->", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        class ExpireOnce(FakeEngine):
            def __init__(self, replies):
                super().__init__(replies)
                self.expired = False
            def run(self, prompt, model, cwd, session=None, title="", fresh=False):
                if session == "morta" and not self.expired:
                    self.expired = True
                    raise EngineError("sessão não existe")
                return super().run(prompt, model, cwd, session, title, fresh)
        engine = ExpireOnce(["corrigi"])
        bot = self.bot(gh, engine)
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="corrigindo",
                     sessao="morta", modelo="deepseek-v4.1-flash",
                     achados=[{"id": "thread:PRRT_1", "origem": "ckbot", "thread_id": "PRRT_1",
                               "comment_id": 900, "arquivo": "a.py", "linha": 3, "status": "pendente",
                               "severidade": "alta", "titulo": "x", "detalhe": "y"}])
        bot.store.save_pull_request(state)
        bot.tick()
        self.assertIsNone(bot.store.pull_request(REPO, 12)["sessao"])
        bot.tick()
        self.assertTrue(bot.store.pull_request(REPO, 12)["sessao"])
        self.assertGreaterEqual(getattr(engine, "started", 0), 1)

    def test_resposta_humana_desbloqueia(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
            {"databaseId": 901, "body": "Ainda quebra no caso X.", "path": "a.py", "line": 3,
             "author": {"login": "bia"}, "createdAt": "2026-12-03T12:01:00Z"}]}}]
        engine = FakeEngine(["corrigi"])
        bot = self.bot(gh, engine)
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="bloqueado",
                     rodadas=3, achados=[{"id": "thread:PRRT_1", "origem": "ckbot",
                                          "thread_id": "PRRT_1", "comment_id": 900,
                                          "arquivo": "a.py", "linha": 3, "status": "pendente",
                                          "severidade": "alta", "titulo": "x", "detalhe": "y",
                                          "ultimo_comentario_id": 900, "ultimo_autor": "bot"}])
        bot.store.save_pull_request(state)
        bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertEqual(state["fase"], "aguardando_humano")  # rodada sem commit: trava de "sem progresso"
        self.assertEqual(state["rodadas"], 1)

    def test_max_rodadas_bloqueia(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado\n<!-- ckbot-bot -->", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        d = data()
        d["perfis"] = {"dev-powers": {"babysit_rodadas": 3}}  # teto só quando o perfil pede
        bot = self.bot(gh, FakeEngine([]), d)
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="corrigindo",
                     rodadas=3, achados=[{"id": "thread:PRRT_1", "origem": "ckbot",
                                          "thread_id": "PRRT_1", "comment_id": 900,
                                          "arquivo": "a.py", "linha": 3, "status": "pendente",
                                          "severidade": "alta", "titulo": "x", "detalhe": "y"}])
        bot.store.save_pull_request(state)
        bot.handle_babysit(REPO, pr, "ckbot:babysit")
        self.assertEqual(bot.store.pull_request(REPO, 12)["fase"], "bloqueado")

    def test_thread_humana_nova_acorda_o_fixer(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_9", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 999, "body": "humano: isso quebra", "path": "b.py", "line": 7,
             "author": {"login": "bia"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        engine = FakeEngine(["tratei"])
        bot = self.bot(gh, engine)
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, head_sha="headsha", reviewed_sha="headsha", fase="limpo",
                     sessao="ses_1", modelo="deepseek-v4.1-flash")
        bot.store.save_pull_request(state)
        bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertEqual(state["achados"][0]["origem"], "humano")
        self.assertEqual(state["achados"][0]["status"], "pendente")

    def test_tirar_label_do_babysit_para(self):
        gh = FakeGitHub(issues=[], events=[])
        bot = self.bot(gh, FakeEngine([]))
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, fase="limpo")
        bot.store.save_pull_request(state)
        bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertFalse(state["ativa"])
        self.assertEqual(state["fase"], "parado")

    def test_recolocar_label_retoma_do_parado(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "headsha", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        bot = self.bot(gh, FakeEngine([]))
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=False, fase="parado", head_sha="headsha", reviewed_sha="headsha")
        bot.store.save_pull_request(state)
        bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertTrue(state["ativa"])
        self.assertEqual(state["fase"], "limpo")

    def test_revisando_com_head_novo_faz_review(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "s2", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = []
        engine = FakeEngine(['```json\n{"achados": []}\n```'])
        bot = self.bot(gh, engine)
        state = bot.store.pull_request(REPO, 12)
        state.update(ativa=True, head_sha="s2", reviewed_sha="s1", fase="revisando")
        bot.store.save_pull_request(state)
        bot.tick()
        state = bot.store.pull_request(REPO, 12)
        self.assertEqual(state["reviewed_sha"], "s2")
        self.assertEqual(state["fase"], "limpo")
        self.assertEqual(len(engine.prompts), 1)

    def test_dev_pede_review_e_revisor_nao(self):
        pr = {"number": 9, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        engine = FakeEngine(['{"achados": []}'])
        self.bot(FakeGitHub(issues=[pr], events=[labeled("bia", "ckbot:review")]), engine).tick()
        self.assertEqual(len(engine.prompts), 1)
        self.assertIn("merge", engine.prompts[0][0])
        gh = FakeGitHub(issues=[pr], events=[labeled("caio", "ckbot:review")])
        self.bot(gh, engine).tick()
        self.assertEqual(len(engine.prompts), 1)
        self.assertIn("dono** ou **dev", gh.posted[0])

    def merge_flow(self, author, reply, *more):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["Pronto para o merge." + FOOTER_WAIT, reply, *more])
        bot = self.bot(gh, engine)
        bot.tick()
        gh.pulls = [{"number": 12, "head": {"ref": "7-painel-de-clima"}, "base": {"ref": "main"}}]
        gh.comments_.append(comment(5, author, "pode mergear e gerar a tag"))
        bot.tick()
        return gh, bot

    def test_dono_manda_mergear_e_taguear(self):
        gh, bot = self.merge_flow("ana", '{"instrucoes": [{"tipo": "merge", "tag": "proxima", "autor": "ana"}]}')
        self.assertEqual(gh.merged, [12])
        self.assertEqual(gh.tagged, [("v0.1.11", "abc1234def")])
        steps = [b for b in gh.posted if "mergea" in b or "tag" in b]
        self.assertIn("mergeando a PR #12", steps[0])
        self.assertTrue(steps[0].startswith("🤖 **ck-release**"))
        self.assertIn("PR #12 mergeada (`abc1234`)", steps[1])
        self.assertIn("releases/tag/v0.1.11", gh.posted[-1])
        self.assertEqual(bot.store.issue(REPO, 7)["fase"], "pronto")
        self.assertIn("ckbot:pronto", gh.added)

    def test_dev_nao_manda_mergear(self):
        gh, bot = self.merge_flow("bia", '{"instrucoes": [{"tipo": "merge", "tag": "", "autor": "bia"}]}',
                                  "Sigo na fase." + FOOTER_WAIT)
        self.assertEqual(gh.merged, [])
        self.assertTrue(any("só o dono manda o ckbot mergear" in b for b in gh.posted))

    def test_pr_aberta_ganha_review_em_sessao_nova(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        gh.pulls = [{"number": 12, "head": {"ref": "7-painel-de-clima"}, "base": {"ref": "main"}}]
        engine = FakeEngine(["PR aberta." + FOOTER_WAIT, '{"instrucoes": []}', "Sigo." + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        bot.tick()
        self.assertEqual(gh.added.count("ckbot:review"), 1)
        self.assertIn("PR #12 está aberta", gh.posted[-1])
        gh.comments_.append(comment(6, "ana", "segue"))
        bot.tick()
        self.assertEqual(gh.added.count("ckbot:review"), 1)  # uma vez por PR
        # o review da label: sessão nova, mesmo com a issue tendo sessão
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        review = FakeEngine(['{"achados": []}'])
        self.bot(FakeGitHub(issues=[pr], events=[labeled("ckbot-app", "ckbot:review")]), review).tick()
        self.assertEqual(review.sessions, [("sessao-1", True)])  # sessão criada agora, nunca retomada

    def test_validacao_espera_o_review_e_abre_por_ele(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["Gate 2?" + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        issue = bot.store.issue(REPO, 7)
        issue.update(ativa=True, fase="validacao", pr=12)
        bot.store.save(issue)
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        with mock.patch.object(bot, "handle_review"):  # review na fila, ainda não rodou
            gh.issues = [ISSUE, pr]
            bot.tick()
            bot.tick()
        self.assertEqual(engine.prompts, [])
        self.assertEqual(sum("espera o review da PR #12" in b for b in gh.posted), 1)  # avisa uma vez
        gh.issues = [ISSUE]  # review acabou: tirou a label e comentou na PR
        gh.comments_.append(comment(9, "ana", "**ckbot** · review · `opus` · sessão `s`\n\n2 corrigidos, 1 refutado.\n\n<!-- ckbot-bot -->"))
        bot.tick()
        prompt = engine.prompts[0][0]
        self.assertIn("2 corrigidos, 1 refutado.", prompt)
        self.assertIn("o destaque é o REVIEW", prompt)
        self.assertIn("refutar-achados", prompt)  # quem refuta e corrige é a sessão da issue

    def test_achados_saem_separados_no_arquivo(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        reply = ('Revisei.\n{"achados": ['
                 '{"severidade": "alta", "arquivo": "a.py", "linha": 3, "titulo": "None quebra", "detalhe": "x"},'
                 '{"severidade": "baixa", "arquivo": "b.py", "linha": 9, "titulo": "nome", "detalhe": "y"},'
                 '{"severidade": "media", "arquivo": "fora/do/diff.py", "linha": 1, "titulo": "z", "detalhe": "w"}]}')
        bot = self.bot(gh, FakeEngine([reply]))
        bot.tick()
        self.assertEqual([(p, l) for p, l, _ in gh.inline], [("a.py", 3), ("b.py", 9)])  # um por achado
        self.assertTrue(any(b.startswith("`fora/do/diff.py:1`") for b in gh.posted))  # fora do diff: solto, com o caminho
        self.assertIn("3 achado(s)", gh.posted[-1])
        self.assertTrue(gh.inline[0][2].startswith("🤖 **ck-revisor** · sessão `sessao-1` · `deepseek"))
        self.assertIn("achado `alta`", gh.inline[0][2])
        self.assertNotIn("None quebra", gh.posted[-1])  # o resumo não junta os achados
        stored = bot.store.last_log(REPO, 12, "review")["achados"]
        self.assertEqual(stored[0]["url"], "https://x/a.py#3")

    def test_review_que_caiu_no_opencode_reconecta_na_mesma_sessao(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        engine = FakeEngine(['{"achados": []}'])
        bot = self.bot(gh, engine)
        bot.store.log(REPO, 12, "review_inicio", None, {"sessao": "caida", "modelo": "deepseek-v4.1-flash",
                                                        "esforco": "medium"})
        bot.tick()
        self.assertEqual(engine.sessions, [("caida", True)])
        self.assertIn("retomando a mesma sessão", gh.posted[0])

    def test_reinicia_na_hora_salvo_passo_no_claude(self):
        from ckbot.engines import Claude
        bot = self.bot(FakeGitHub(), FakeEngine([]))
        self.assertFalse(bot.must_wait())  # só OpenCode rodando: reinicia e reconecta depois
        Claude.active = 1
        try:
            self.assertTrue(bot.must_wait())  # `claude -p` morreria junto
        finally:
            Claude.active = 0

    def test_opencode_ocupado_nao_recebe_o_pedido_de_novo(self):
        from ckbot.engines import OpenCode
        oc = OpenCode("http://x", "u", None)
        oc.POLL_SECONDS = 0
        states = iter([True, True, False, False])  # ocupada ao reconectar, depois livre
        calls = []
        with mock.patch.object(oc, "_busy", side_effect=lambda s: next(states)), \
                mock.patch.object(oc, "_call", side_effect=lambda *a, **k: calls.append(a)), \
                mock.patch.object(oc, "_last_reply", return_value="feito"), mock.patch("time.sleep"):
            self.assertEqual(oc.run("faz", {}, "/w", "s1"), ("s1", "feito"))
        self.assertEqual(calls, [])  # nada de POST /prompt
        with mock.patch.object(oc, "_busy", side_effect=[False, True, False, False]), \
                mock.patch.object(oc, "_call", side_effect=lambda *a, **k: calls.append(a)), \
                mock.patch.object(oc, "_last_reply", return_value="ok"), mock.patch("time.sleep"):
            oc.run("faz", {}, "/w", "s1")
        self.assertEqual(calls, [("POST", "/session/s1/prompt", {"text": "faz"})])

    def test_review_de_novo_retoma_a_sessao_da_pr(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        engine = FakeEngine(['{"achados": []}', '{"achados": []}'])
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:review")])
        bot = self.bot(gh, engine)
        # review antigo no high: o effort do review agora é medium, então não retoma aquela sessão
        bot.store.log(REPO, 12, "review", None, {"sessao": "velha", "motor": "opencode",
                                                 "modelo": "deepseek-v4.1-flash", "esforco": "high"})
        bot.tick()
        bot.tick()  # label recolocada depois de commits novos
        self.assertEqual(engine.sessions, [("sessao-1", True), ("sessao-1", False)])
        self.assertIn("`deepseek-v4.1-flash (medium)`", gh.posted[0])
        self.assertIn("NÃO rode a suíte de testes inteira", engine.prompts[0][0])  # review é leitura
        self.assertIn("desde o commit `headsha`", engine.prompts[1][0])
        self.assertIn("só o que mudou", engine.prompts[1][0])
        # sessão antiga sumiu: refaz numa sessão nova
        engine.replies = [EngineError("HTTP 404"), '{"achados": []}']
        bot.tick()
        self.assertEqual(engine.sessions[-2:], [("sessao-1", False), ("sessao-2", True)])
        self.assertEqual(bot.store.last_log(REPO, 12, "review")["sessao"], "sessao-2")

    def test_reserva_de_vaga_para_review(self):
        d = data()
        d["paralelo"], d["reserva"] = 2, {"review": 1, "issue": 0}
        other = {**ISSUE, "number": 8}
        pr = {"number": 9, "title": "PR", "labels": ["ckbot:review"], "pull_request": {}}
        bot = self.bot(FakeGitHub(issues=[ISSUE, other, pr], events=[labeled("ana"), labeled("ana", "ckbot:review")]),
                       FakeEngine(["ok" + FOOTER_WAIT, '{"achados": []}', "ok" + FOOTER_WAIT]), d)
        with mock.patch.object(threading.Thread, "is_alive", return_value=True):
            bot.tick(wait=False)  # tudo "ainda roda": a 2ª issue não pega a vaga do review
        for t in bot.running.values():
            t.join()
        self.assertEqual(sorted(k[0] for k in bot.running), ["issue", "review"])

    def test_validacao_usa_os_achados_guardados(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["Gate 2?" + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        issue = bot.store.issue(REPO, 7)
        issue.update(ativa=True, fase="validacao", pr=12)
        bot.store.save(issue)
        bot.store.log(REPO, 12, "review", None, {"achados": [
            {"severidade": "alta", "arquivo": "a.py", "linha": 3, "titulo": "None quebra", "detalhe": "x", "url": "u"}]})
        bot.tick()
        self.assertIn("[alta] a.py:3 — None quebra: x (u)", engine.prompts[0][0])

    def test_caiu_no_meio_e_retoma_na_mesma_sessao(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["Voltei." + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        issue = bot.store.issue(REPO, 7)
        issue.update(ativa=True, fase="execucao", aguardando=False, sessoes={"execucao:deepseek-v4.1-flash": "ses_velha"})
        bot.store.save(issue)
        bot.store.log(REPO, 7, "passo_inicio", None, {"fase": "execucao", "sessao": "ses_velha"})  # e o bot caiu
        bot.tick()
        self.assertIn("caí no meio da fase `execucao`", gh.posted[0])
        self.assertIn("sessão `ses_velha`", gh.posted[0])
        self.assertEqual(engine.sessions, [("ses_velha", False)])  # retoma, não cria outra

    def test_commit_sai_no_nome_de_quem_pediu(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine(["Posso seguir?" + FOOTER_WAIT, '{"instrucoes": []}', "Feito." + FOOTER_WAIT])
        bot = self.bot(gh, engine)
        with mock.patch("ckbot.step.set_author") as author:
            bot.tick()
            author.assert_called_with("/tmp/wt", "Ana", "42+ana@users.noreply.github.com")  # quem ativou
            gh.comments_.append(comment(3, "bia", "pode seguir"))
            bot.tick()
            author.assert_called_with("/tmp/wt", "Bia", "42+bia@users.noreply.github.com")  # a dev que pediu
        self.assertIn("Pedido-por: @bia", engine.prompts[-1][0])
        self.assertIn("Ckbot: ck-triador · sessão sessao-1", engine.prompts[-1][0])
        self.assertIn("commits no nome de @bia", gh.posted[-2])

    def test_release_depois_do_merge_usa_a_pr_mergeada(self):
        gh, bot = self.merge_flow("ana", '{"instrucoes": [{"tipo": "release", "tag": "", "autor": "ana"}]}',
                                  "Sigo." + FOOTER_WAIT)
        self.assertEqual(gh.tagged, [])  # a PR #12 ainda está aberta: pede o merge antes
        self.assertTrue(any("ainda está aberta" in b for b in gh.posted))
        gh.pulls = []
        gh.merged_prs = [{"number": 12, "head": {"ref": "7-painel-de-clima"}, "merge_commit_sha": "merge999abc"}]
        engine = bot.engines["opencode"]
        engine.replies.append('{"instrucoes": [{"tipo": "release", "tag": "", "autor": "ana"}]}')
        gh.comments_.append(comment(6, "ana", "agora gera a release"))
        bot.tick()
        self.assertEqual(gh.merged, [])
        self.assertEqual(gh.tagged, [("v0.1.11", "merge999abc")])
        self.assertTrue(any("já está mergeada" in b for b in gh.posted))

    def test_dono_manda_fechar_a_issue(self):
        gh, bot = self.merge_flow("ana", '{"instrucoes": [{"tipo": "fechar", "autor": "ana"}]}')
        self.assertEqual(gh.closed, [7])
        self.assertFalse(bot.store.issue(REPO, 7)["ativa"])

    def test_pedido_que_o_bot_nao_sabe_vira_aviso(self):
        reply = '{"instrucoes": [], "pedido_desconhecido": "apaga a branch"}'
        gh, bot = self.merge_flow("ana", reply, "Sigo." + FOOTER_WAIT)
        self.assertTrue(any('Ainda não sei fazer isto: \"apaga a branch\"' in b for b in gh.posted))

    def test_versao_nova_nao_comeca_passo_novo(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        engine = FakeEngine([])
        bot = self.bot(gh, engine)
        bot.draining = True
        bot.tick()
        self.assertEqual(engine.prompts, [])  # espera reiniciar com o código novo

    def test_proxima_tag(self):
        from ckbot.runner import next_tag
        self.assertEqual(next_tag(["v1.2.9", "v1.10.0", "x"]), "v1.10.1")
        self.assertEqual(next_tag([]), "v0.1.0")


class LabelsTest(unittest.TestCase):
    def test_labels_do_repo_seguem_a_config(self):
        from ckbot.cli import bot_labels
        names = [n for n, _, _ in bot_labels({"label": "bot"})]
        self.assertEqual(names[:3], ["bot", "ckbot:review", "ckbot:aguardando"])
        self.assertIn("ckbot:babysit", names)
        self.assertIn("ckbot:triagem", names)

    def test_criar_label_que_ja_existe_nao_falha(self):
        from ckbot.github import GitHub, GitHubError
        gh = GitHub("t")
        with mock.patch.object(gh, "_call", side_effect=GitHubError("POST x: HTTP 422 b''")):
            self.assertFalse(gh.create_label("o/r", "ckbot", "5319e7", "liga"))
        with mock.patch.object(gh, "_call", side_effect=GitHubError("POST x: HTTP 403 b''")):
            with self.assertRaises(GitHubError):
                gh.create_label("o/r", "ckbot", "5319e7", "liga")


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

    def test_commit_local_nao_empurrado_aborta(self):
        import tempfile
        from pathlib import Path
        from ckbot import step
        def fake_run(cmd, **kwargs):
            if "status" in cmd:
                return mock.Mock(stdout="", stderr="", returncode=0)
            if "rev-parse" in cmd:
                return mock.Mock(stdout="local\n", stderr="", returncode=0)
            if "merge-base" in cmd:
                return mock.Mock(stdout="", stderr="", returncode=1)
            return mock.Mock(stdout="", stderr="", returncode=0)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / ".git" / "info").mkdir(parents=True)
            (base / ".git" / "info" / "exclude").write_text("")
            (base / ".ckbot" / "worktrees" / "pr-12").mkdir(parents=True)
            with mock.patch("subprocess.run", side_effect=fake_run):
                with self.assertRaises(RuntimeError):
                    step.ensure_pr_worktree({"caminho": folder}, 12, "x", "abc")

    def test_worktree_suja_aborta_sem_descartar(self):
        import tempfile
        from pathlib import Path
        from ckbot import step
        def fake_run(cmd, **kwargs):
            if "status" in cmd:
                return mock.Mock(stdout=" M x.py", stderr="", returncode=0)
            return mock.Mock(stdout="", stderr="", returncode=0)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / ".git" / "info").mkdir(parents=True)
            (base / ".git" / "info" / "exclude").write_text("")
            (base / ".ckbot" / "worktrees" / "pr-12").mkdir(parents=True)
            with mock.patch("subprocess.run", side_effect=fake_run):
                with self.assertRaises(RuntimeError):
                    step.ensure_pr_worktree({"caminho": folder}, 12, "x", "abc")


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

    def test_achados_malformados_nao_viram_lista_vazia(self):
        from ckbot import runner
        self.assertIsNone(runner.parse_findings('{"achados": ["texto"]}'))

    def test_remove_bloco_json_do_relatorio(self):
        from ckbot import runner
        text = 'Relatório\n```json\n{"achados": []}\n```\nfim'
        self.assertEqual(runner.strip_json_block(text), "Relatório\n\nfim")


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

    def test_status_mostra_pr_em_babysit(self):
        from ckbot import cli
        store = Store(":memory:")
        pr = store.pull_request(REPO, 12)
        pr.update(ativa=True, fase="corrigindo", head_sha="abc", rodadas=1)
        store.save_pull_request(pr)
        with mock.patch.object(cli, "Store", return_value=store), \
                mock.patch.object(cli, "config") as cfg:
            cfg.load.return_value = data()
            from io import StringIO
            import contextlib
            out = StringIO()
            with contextlib.redirect_stdout(out):
                cli.cmd_status(mock.Mock())
        self.assertIn("#12", out.getvalue())


@mock.patch("ckbot.step.set_author", lambda cwd, name, email: None)
class BabysitCycleTest(unittest.TestCase):
    def test_pronto_sai_quando_um_achado_novo_reabre_o_ciclo(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "s1", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = []
        engine = FakeEngine(['```json\n{"achados": []}\n```',
                             '```json\n{"achados": [{"severidade": "alta", "arquivo": "a.py", "linha": 3, '
                             '"titulo": "x", "detalhe": "y"}]}\n```'])
        bot = Bot(data(), Store(":memory:"), gh, {"opencode": engine}, "ckbot-app")
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            bot.tick()
            self.assertIn("ckbot:pronto", gh.added)
            pr["head"]["sha"] = "s2"  # commit novo: novo review, que acha um problema
            bot.tick()
        self.assertEqual(bot.store.pull_request(REPO, 12)["fase"], "corrigindo")
        self.assertIn("ckbot:pronto", gh.removed)

    def test_ciclo_label_review_fix_limpo(self):
        pr = {"number": 12, "title": "PR", "labels": ["ckbot:babysit"], "pull_request": {},
              "user": {"login": "ana"}, "head": {"ref": "x", "sha": "s1", "repo": {"full_name": REPO}}}
        gh = FakeGitHub(issues=[pr], events=[labeled("ana", "ckbot:babysit")])
        gh.threads = [{"id": "PRRT_1", "isResolved": False, "comments": {"nodes": [
            {"databaseId": 900, "body": "🤖 achado\n<!-- ckbot-bot -->", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"}]}}]
        engine = FakeEngine([
            '```json\n{"achados": [{"severidade": "alta", "arquivo": "a.py", "linha": 3, '
            '"titulo": "x", "detalhe": "y"}]}\n```',
            "corrigi",
            '```json\n{"achados": []}\n```',
        ])
        bot = Bot(data(), Store(":memory:"), gh, {"opencode": engine}, "ckbot-app")
        with mock.patch("ckbot.step.ensure_pr_worktree", return_value=("/tmp/pr-wt", "ckbot/pr-12")):
            bot.tick()      # review + achado
            self.assertEqual(bot.store.pull_request(REPO, 12)["fase"], "corrigindo")
            self.assertNotIn("ckbot:pronto", gh.added)  # com achado pendente, não está pronta
            bot.tick()      # fixer
            self.assertTrue(bot.store.pull_request(REPO, 12)["sessao"])
            gh.threads = [{"id": "PRRT_1", "isResolved": True, "comments": {"nodes": [
                {"databaseId": 900, "body": "🤖 achado\n<!-- ckbot-bot -->", "path": "a.py", "line": 3,
                 "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
                {"databaseId": 901, "body": "Fixed in abc1234.", "path": "a.py", "line": 3,
                 "author": {"login": "ana"}, "createdAt": "2026-12-03T12:01:00Z"}]}}]
            pr["head"]["sha"] = "s2"
            bot.tick()      # re-review limpo
        state = bot.store.pull_request(REPO, 12)
        self.assertEqual(state["fase"], "limpo")
        self.assertIn("ckbot:pronto", gh.added)  # o ciclo terminou limpo: pronta
        self.assertEqual(state["head_sha"], "s2")
        self.assertEqual(gh.merged, [])
        self.assertEqual(gh.tagged, [])


if __name__ == "__main__":
    unittest.main()
