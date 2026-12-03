import ast
import copy
import unittest
from pathlib import Path
from unittest import mock

from ckbot import access, config, engines, nbflow, orchestrator, texts
from ckbot import babysit
from ckbot.runner import BLOCKED, DOING, LOOKING, ONLY_BABYSITTERS, ONLY_OWNER, ONLY_REVIEWERS, STALLED, Bot
from ckbot.store import Store
from test_ckbot import ISSUE, REPO, FakeEngine, FakeGitHub, comment, data, labeled

FOOTER_WAIT = '\n<!-- ckbot: {"fase": "triagem", "proxima": "brainstorm", "aguardando": true} -->'


def autopilot():
    d = data()
    d["repos"][REPO]["perfil"] = "autopilot"
    return d


class Profiles(unittest.TestCase):
    def test_default_is_dev_powers_and_unchanged(self):
        p = config.profile(data(), REPO)
        self.assertEqual((p["nome"], p["idioma"], p["fluxo"], p["merge_por"], p["tag_no_merge"]),
                         ("dev-powers", "pt-BR", "fases", ["dono"], True))
        self.assertEqual(config.harness(data(), REPO, "review"), "revisar-pr")

    def test_autopilot_and_overrides(self):
        d = autopilot()
        p = config.profile(d, REPO)
        self.assertEqual((p["idioma"], p["fluxo"], p["plugin_fluxo"]), ("en", "nb", "nb-powers"))
        self.assertEqual(config.harness(d, REPO, "review"), "nb-review")
        d["repos"][REPO]["harness"] = {"review": "custom-review"}  # o repo vence o perfil
        self.assertEqual(config.harness(d, REPO, "review"), "custom-review")
        d["perfis"] = {"autopilot": {"tag_no_merge": True}}         # o config ajusta o perfil
        self.assertTrue(config.profile(d, REPO)["tag_no_merge"])

    def test_merge_by_dev_only_where_the_profile_says(self):
        self.assertFalse(access.can(data(), REPO, "bia", "merge"))
        self.assertTrue(access.can(autopilot(), REPO, "bia", "merge"))
        self.assertFalse(access.can(autopilot(), REPO, "caio", "merge"))  # revisor nunca

    def test_engines_without_opencode(self):
        d = data()
        d["opencode"]["modo"] = "nenhum"
        vault = mock.Mock(get=lambda key: None)
        self.assertNotIn("opencode", engines.build(d, vault))
        self.assertIn("opencode", engines.build(data(), vault))


class Language(unittest.TestCase):
    def test_every_github_text_has_an_english_version(self):
        root = Path(__file__).parent.parent / "ckbot"
        used = {ONLY_OWNER, ONLY_REVIEWERS, ONLY_BABYSITTERS, LOOKING, BLOCKED, STALLED, *DOING.values(),
                nbflow.PREPARING, nbflow.PREPARED, nbflow.NOT_WORTH, nbflow.NO_PR, nbflow.STOPPED, nbflow.READY}
        for name in ("runner.py", "orchestrator.py"):
            for node in ast.walk(ast.parse((root / name).read_text())):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                called = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                args = node.args[1:] if called == "t" else node.args if called == "say" else []
                todo = list(args[:1])
                while todo:  # o texto, ou os dois lados de um `a if c else b` (nunca a condição)
                    arg = todo.pop()
                    if isinstance(arg, ast.IfExp):
                        todo += [arg.body, arg.orelse]
                    elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        used.add(arg.value)
        missing = sorted(u for u in used if u not in texts.EN)
        self.assertEqual(missing, [])

    def test_portuguese_profile_is_untouched_and_english_profile_translates(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        with mock.patch("ckbot.step.ensure_worktree", lambda *a: ("/tmp/wt", "7-x")), \
                mock.patch("ckbot.step.set_author", lambda *a: None):
            Bot(data(), Store(":memory:"), gh, {"opencode": FakeEngine(["ok" + FOOTER_WAIT])}, "ckbot-app").tick()
            self.assertIn("vi a label e já estou olhando", gh.posted[0])
            gh_en = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
            engine = FakeEngine(["ok" + FOOTER_WAIT])
            Bot(autopilot(), Store(":memory:"), gh_en, {"opencode": engine}, "ckbot-app").tick()
        self.assertIn("I saw the label and I'm on it", gh_en.posted[0])
        self.assertIn("starting phase `triagem`", gh_en.posted[1])
        self.assertIn("in English", engine.prompts[0][0])  # o modelo também escreve em inglês

    def test_orchestrator_notes_follow_the_profile(self):
        raw = {"instrucoes": [{"tipo": "merge", "tag": "", "autor": "caio"}]}
        _, notes = orchestrator.validate(raw, autopilot(), REPO, "triagem", {"opencode"})
        self.assertEqual(notes, ["@caio: your role cannot ask ckbot to merge."])


class BabysitByProfile(unittest.TestCase):
    def test_no_round_limit_by_default(self):
        self.assertIsNone(config.profile(data(), REPO)["babysit_rodadas"])
        self.assertIsNone(config.profile(autopilot(), REPO)["babysit_rodadas"])

    def test_fixer_refutes_with_the_profile_skills_and_language(self):
        pr = {"repo": REPO, "number": 12, "head_sha": "abc", "rodadas": 0, "achados": []}
        d = autopilot()
        prompt = babysit.build_fixer_prompt(
            pr, "josh", REPO, "/tmp/wt", "b", "x", "feat/x", skill=config.harness(d, REPO, "babysit"),
            refute=config.harness(d, REPO, "refutar"), report="English")
        self.assertIn("`nb-refute`", prompt)
        self.assertNotIn("babysit-pr", prompt)
        self.assertIn("Not adding:", prompt)
        self.assertIn("relatório curto em English", prompt)


class TagSwitch(unittest.TestCase):
    def test_autopilot_merges_without_tag(self):
        gh = FakeGitHub(issues=[ISSUE], events=[labeled("ana")])
        gh.pulls = [{"number": 12, "head": {"ref": "7-painel-de-clima"}, "base": {"ref": "main"}}]
        bot = Bot(autopilot(), Store(":memory:"), gh, {"opencode": FakeEngine([])}, "ckbot-app")
        self.assertTrue(bot.merge_and_tag(REPO, 7, "proxima"))
        self.assertEqual(gh.merged, [12])
        self.assertEqual(gh.tagged, [])
        self.assertIn("tags are turned off", gh.posted[-1])


if __name__ == "__main__":
    unittest.main()
