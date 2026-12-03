import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from ckbot import cleanup


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        origin, self.base = self.tmp / "origin.git", self.tmp / "clone"
        sh(self.tmp, "git", "init", "-q", "--bare", "-b", "main", str(origin))
        sh(self.tmp, "git", "clone", "-q", str(origin), str(self.base))
        for key, value in (("user.name", "t"), ("user.email", "t@t")):
            sh(self.base, "git", "config", key, value)
        (self.base / "a.txt").write_text("a")
        sh(self.base, "git", "add", ".")
        sh(self.base, "git", "commit", "-q", "-m", "a")
        sh(self.base, "git", "push", "-q", "origin", "main")
        self.trees = self.base / ".ckbot" / "worktrees"

    def tree(self, name):
        path = self.trees / name
        sh(self.base, "git", "worktree", "add", "-q", "-b", name, str(path), "origin/main")
        return path

    def test_so_apaga_worktree_limpa_no_github_e_que_ninguem_usa(self):
        self.tree("7-entregue")                                 # limpa e no GitHub: some
        (self.tree("8-sujo") / "a.txt").write_text("mexido")    # mudança local: fica
        local = self.tree("9-local")
        (local / "b.txt").write_text("b")
        sh(local, "git", "add", ".")
        sh(local, "git", "commit", "-q", "-m", "b")             # commit fora do GitHub: fica
        self.tree("10-ativa")                                   # issue ativa: fica
        self.tree("pr-11")                                      # PR que acabou: some
        removed, kept = cleanup.sweep_ckbot(self.base, {10}, cwds=set(), idle=0)
        self.assertEqual(removed, ["7-entregue", "pr-11"])
        self.assertEqual(kept, ["8-sujo (mudança local)", "9-local (commit fora do GitHub)"])
        self.assertEqual(sorted(p.name for p in self.trees.iterdir()), ["10-ativa", "8-sujo", "9-local"])
        # mexida há pouco (acabou de ser criada) não sai, mesmo sem ninguém pedir
        self.tree("12-nova")
        self.assertNotIn("12-nova", cleanup.sweep_ckbot(self.base, set(), cwds=set())[0])

    def test_copia_abandonada_com_trabalho_perde_so_o_node_modules(self):
        agents = self.tmp / "opencode"
        clean = self.tree("x-limpa")
        dirty = self.tree("y-suja")
        (dirty / "a.txt").write_text("trabalho")
        (dirty / ".gitignore").write_text("node_modules/\n")
        (dirty / "node_modules" / "lib").mkdir(parents=True)
        agents.mkdir()
        for path in (clean, dirty):
            os.rename(path, agents / path.name)
            sh(self.base, "git", "worktree", "repair", str(agents / path.name))
        removed, kept = cleanup.sweep_abandoned([str(agents / "*")], cwds=set(), idle=0)
        self.assertEqual(removed, [str(agents / "x-limpa")])
        self.assertTrue((agents / "y-suja" / "a.txt").exists())
        self.assertFalse((agents / "y-suja" / "node_modules").exists())
        self.assertIn("mudança local", kept[0])


if __name__ == "__main__":
    unittest.main()
