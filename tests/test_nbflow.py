import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ckbot import nbflow
from ckbot.github import BOT_MARK
from ckbot.runner import Bot
from ckbot.store import Store
from test_ckbot import REPO, FakeGitHub, comment, data, labeled

UNIT = {"issues": [7], "severity": "high", "effort": "M", "score": 18, "files": ["a.py"], "depends_on": [],
        "windows": False, "status": "queued", "pr": None, "review_rounds": 0,
        "route": {"plan": {"model": "opus", "effort": "medium"}, "fix": {"model": "sonnet", "effort": "high"},
                  "review": {"model": "sonnet", "effort": "high"}}}


class FakeNb:
    """Simula o nb.py do plugin numa pasta temporária (o que o ckbot lê de volta)."""

    def __init__(self, root: Path):
        self.root, self.calls = root, []
        (root / ".nb-powers").mkdir(parents=True, exist_ok=True)

    def units(self):
        path = self.root / ".nb-powers" / "units.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def __call__(self, repo, *args):
        self.calls.append(args)
        state = self.root / ".nb-powers"
        if args[0] == "init":
            (state / "config.json").write_text("{}")
        elif args[0] == "fetch":
            (state / "issues.json").write_text(json.dumps([{"number": 7, "title": "Backups fail"}]))
        elif args[0] == "routes":
            return json.dumps({"phases": {"triage": {"model": "sonnet", "effort": "low"},
                                          "sieve": {"model": "sonnet", "effort": "high"},
                                          "recheck": {"model": "opus", "effort": "high"}}})
        elif args[0] == "batches":
            (state / "batches").mkdir(exist_ok=True)
            if args[1] != "recheck":
                (state / "batches" / f"{args[1]}-001.json").write_text("{}")
        elif args[0] == "units":
            (state / "units.json").write_text(json.dumps({"7": UNIT}))
            (state / "sieve.json").write_text(json.dumps({"9": {"verdict": "SKIP", "class": "noise",
                                                                 "reason": "already fixed", "duplicate_of": None}}))
        elif args[0] == "report":
            return "| Unit | Issues |\n|---|---|\n| 7 | #7 |"
        elif args[0] == "queue":
            units = self.units()
            out = [{"unit": uid, **u} for uid, u in units.items() if u["status"] == "queued"]
            for uid in units:
                units[uid]["status"] = "in_progress" if units[uid]["status"] == "queued" else units[uid]["status"]
            (state / "units.json").write_text(json.dumps(units))
            return json.dumps(out)
        elif args[0] == "unit":
            units = self.units()
            if "--status" in args:
                units[args[1]]["status"] = args[args.index("--status") + 1]
            if "--pr" in args:
                units[args[1]]["pr"] = int(args[args.index("--pr") + 1])
            (state / "units.json").write_text(json.dumps(units))
        return ""


class Engine:
    def __init__(self):
        self.prompts = []

    def start(self, title, cwd, model):
        return f"s{len(self.prompts)}"

    def run(self, prompt, model, cwd, session=None, title="", fresh=False):
        self.prompts.append((prompt, model["id"], model.get("esforco")))
        return session, "ok"


class NbFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = data()
        self.data["repos"][REPO].update(perfil="autopilot", caminho=str(self.root))
        self.data["opencode"]["modo"] = "nenhum"
        self.data["paralelo"] = 3
        self.engine = Engine()
        self.fake = FakeNb(self.root)
        patches = [
            mock.patch.object(nbflow.NbFlow, "nb", lambda flow, repo, *a: self.fake(repo, *a)),
            mock.patch("ckbot.step.ensure_worktree", lambda cfg, n, t: (str(self.root / "wt"), f"{n}-backups-fail")),
            mock.patch("ckbot.step.set_author", lambda *a: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def bot(self, gh):
        return Bot(self.data, Store(":memory:"), gh, {"claude": self.engine}, "josh")

    def test_solve_label_prepares_with_the_right_skills_and_models(self):
        issue = {"number": 7, "title": "Backups fail", "body": "", "labels": ["nb: solve"]}
        gh = FakeGitHub(issues=[issue], events=[labeled("ana", "nb: solve")])
        self.bot(gh).tick()
        skills = [(p.split(".")[0], m, e) for p, m, e in self.engine.prompts[:2]]
        self.assertEqual(skills, [("Use the nb-triage skill", "sonnet", "low"),
                                  ("Use the nb-sieve skill", "sonnet", "high")])
        self.assertIn(("fetch", "--numbers", "7"), self.fake.calls)
        self.assertIn("preparing: triage", gh.posted[0])           # inglês: perfil autopilot
        self.assertIn("ready to work, in this order", gh.posted[1])
        self.assertIn("#9 — noise: already fixed", gh.posted[2])  # proposta para fechar, sem fechar
        self.assertIn("nb: solve", gh.removed)
        self.assertTrue(all("in English" in p for p, _, _ in self.engine.prompts))

    def test_batch_scope_comes_from_the_issue_body(self):
        self.assertEqual(nbflow.scope_from("Batch for launch\nsearch: label:P0\n"), ["--search", "label:P0"])
        self.assertEqual(nbflow.scope_from("numbers: 12, 13"), ["--numbers", "12, 13"])
        self.assertEqual(nbflow.scope_from("all of them"), [])

    def test_unit_is_planned_fixed_and_handed_to_babysit(self):
        (self.root / ".nb-powers" / "units.json").write_text(json.dumps({"7": UNIT}))
        (self.root / ".nb-powers" / "issues.json").write_text(json.dumps([{"number": 7, "title": "Backups fail"}]))
        gh = FakeGitHub(issues=[], events=[])
        gh.pulls = [{"number": 12, "head": {"ref": "7-backups-fail"}, "base": {"ref": "main"}}]
        self.bot(gh).tick()
        (plan, plan_model, plan_effort), (fix, fix_model, fix_effort) = self.engine.prompts[:2]
        self.assertTrue(plan.startswith("Use the nb-plan skill"))
        self.assertEqual((plan_model, plan_effort, fix_model, fix_effort), ("opus", "medium", "sonnet", "high"))
        self.assertIn("branch 7-backups-fail", fix)
        self.assertEqual(self.fake.units()["7"]["status"], "review")
        self.assertEqual(self.fake.units()["7"]["pr"], 12)
        self.assertIn("ckbot:babysit", gh.added)

    def test_clean_babysit_makes_it_ready_and_a_dev_merges_without_tag(self):
        unit = {**UNIT, "status": "review", "pr": 12}
        (self.root / ".nb-powers" / "units.json").write_text(json.dumps({"7": unit}))
        gh = FakeGitHub(issues=[], events=[])
        gh.pulls = [{"number": 12, "head": {"ref": "7-backups-fail"}, "base": {"ref": "main"}}]
        bot = self.bot(gh)
        state = bot.store.pull_request(REPO, 12)
        state.update(fase="limpo")  # o babysit terminou limpo (o estado ativo depende da label na PR)
        bot.store.save_pull_request(state)
        bot.tick()
        self.assertIn("nb: reviewed", gh.added)
        self.assertIn('Done. PR #12 is reviewed and ready. To accept it, reply "merge it" here.', gh.posted[-1])
        # o "pronto" do próprio bot cita "merge it" e não pode disparar o merge
        gh.comments_.append(comment(1, "josh", gh.posted[-1] + f"\n\n{BOT_MARK}"))
        bot.tick()
        self.assertEqual(gh.merged, [])
        gh.comments_.append(comment(2, "bia", "merge it"))         # dev, permitido no autopilot
        bot.tick()
        self.assertEqual(gh.merged, [12])
        self.assertEqual(gh.tagged, [])
        self.assertEqual(self.fake.units()["7"]["status"], "merged")

    def test_dont_merge_it_is_not_a_yes(self):
        self.assertTrue(nbflow.wants_merge("merge it please"))
        self.assertFalse(nbflow.wants_merge("don't merge it yet"))


if __name__ == "__main__":
    unittest.main()
