import unittest

from ckbot import babysit
from ckbot.github import BOT_MARK


def thread(id_, body, resolved=False, comments=None, path="a.py", line=3):
    comment_id = 100 + int(id_.rsplit("_", 1)[-1]) if id_.startswith("PRRT_") else 1
    return {"id": id_, "isResolved": resolved,
            "comments": {"nodes": comments or [
                {"databaseId": comment_id, "body": body, "path": path, "line": line,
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

    def test_nota_resolvida_nao_fica_pendente(self):
        existing = [babysit.new_finding("thread:PRRT_1", "humano", "PRRT_1", 1, "a.py", 3,
                                        "baixa", "x", "y")]
        comments = [
            {"databaseId": 1, "body": "humano", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
            {"databaseId": 2, "body": "Note: decidido.", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:01:00Z"},
        ]
        merged = babysit.merge_threads(existing, [thread("PRRT_1", "humano", True, comments)])
        self.assertEqual(merged[0]["status"], "resolvido")

    def test_ultima_palavra_humana_reabre_a_thread(self):
        existing = [babysit.new_finding("thread:PRRT_1", "ckbot", "PRRT_1", 1, "a.py", 3,
                                        "alta", "x", "y")]
        comments = [
            {"databaseId": 1, "body": "achado", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:00:00Z"},
            {"databaseId": 2, "body": "Fixed in abc.", "path": "a.py", "line": 3,
             "author": {"login": "ana"}, "createdAt": "2026-12-03T12:01:00Z"},
            {"databaseId": 3, "body": "Ainda quebra no caso X.", "path": "a.py", "line": 3,
             "author": {"login": "bia"}, "createdAt": "2026-12-03T12:02:00Z"},
        ]
        merged = babysit.merge_threads(existing, [thread("PRRT_1", "achado", False, comments)])
        self.assertEqual(merged[0]["status"], "pendente")
        self.assertEqual(merged[0]["ultimo_autor"], "humano")

    def test_comentario_geral_resolve_achado_sem_thread(self):
        finding = babysit.new_finding("ckbot:1", "ckbot", None, 1, "a.py", 3, "alta", "x", "y")
        comments = [{"id": 2, "body": "Re: alta on x — Fixed in abc1234.", "html_url": "u"}]
        merged = babysit.merge_general_comments([finding], comments)
        self.assertEqual(merged[0]["status"], "corrigido")
        self.assertEqual(merged[0]["decisao"], "fix")

    def test_ledger_e_prompt(self):
        pr = {"repo": "dono/repo", "number": 12, "head_sha": "abc", "rodadas": 1, "achados": []}
        self.assertIn("# PR #12", babysit.ledger_text(pr))
        prompt = babysit.build_fixer_prompt(pr, "renato", "dono/repo", "/tmp/wt", "branch", "x", "feat/x")
        self.assertNotIn("babysit-pr", prompt)  # skill que nunca existiu
        self.assertIn("`refutar-achados`", prompt)
        self.assertIn("O padrão é NÃO mudar código", prompt)
        self.assertIn("mesmo sendo real e estando no diff", prompt)
        self.assertIn("não faça merge", prompt)
        self.assertIn("git push origin HEAD:feat/x", prompt)


if __name__ == "__main__":
    unittest.main()
