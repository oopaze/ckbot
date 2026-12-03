"""Estado do ckbot em SQLite: issues acompanhadas e log de ações."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

DB_FILE = Path(
    os.environ.get("CKBOT_DB", Path.home() / ".local" / "share" / "ckbot" / "ckbot.db")
)

SCHEMA = """
create table if not exists issues (
  repo text not null,
  number integer not null,
  ativa integer not null default 0,
  fase text not null default 'triagem',
  aguardando integer not null default 0,
  ultimo_comentario integer not null default 0,
  sessoes text not null default '{}',
  modelos text not null default '{}',
  esforcos text not null default '{}',
  pr integer,
  pedido_por text,
  atualizada real not null,
  primary key (repo, number)
);
create table if not exists log (
  quando real not null,
  repo text not null,
  number integer not null,
  evento text not null,
  quem text,
  detalhe text
);
create table if not exists pull_requests (
  repo text not null,
  number integer not null,
  ativa integer not null default 1,
  fase text not null default 'aguardando_review',
  head_sha text,
  reviewed_sha text,
  review_falhou text,
  sessao text,
  modelo text,
  rodadas integer not null default 0,
  falhas integer not null default 0,
  autor text,
  pedido_por text,
  achados text not null default '[]',
  atualizada real not null,
  primary key (repo, number)
);
"""


class Store:
    def __init__(self, path: Path | str = DB_FILE):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # várias threads (uma por issue) usam a mesma conexão: liberada e serializada pelo lock
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.RLock()
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {row["name"] for row in self.db.execute("pragma table_info(issues)")}
        if "esforcos" not in columns:  # banco criado antes do effort
            self.db.execute("alter table issues add column esforcos text not null default '{}'")
        if "pedido_por" not in columns:  # banco criado antes do autor dos commits
            self.db.execute("alter table issues add column pedido_por text")
        pr_columns = {row["name"] for row in self.db.execute("pragma table_info(pull_requests)")}
        if "review_falhou" not in pr_columns:
            self.db.execute("alter table pull_requests add column review_falhou text")
        if "pedido_por" not in pr_columns:
            self.db.execute("alter table pull_requests add column pedido_por text")

    def issue(self, repo: str, number: int) -> dict:
        with self.lock:
            row = self.db.execute(
                "select * from issues where repo = ? and number = ?", (repo, number)
            ).fetchone()
            if row is None:
                return {
                    "repo": repo, "number": number, "ativa": False, "fase": "triagem",
                    "aguardando": False, "ultimo_comentario": 0, "sessoes": {}, "modelos": {},
                    "esforcos": {}, "pr": None, "pedido_por": None,
                }
            data = dict(row)
            data["ativa"] = bool(data["ativa"])
            data["aguardando"] = bool(data["aguardando"])
            data["sessoes"] = json.loads(data["sessoes"])
            data["modelos"] = json.loads(data["modelos"])
            data["esforcos"] = json.loads(data["esforcos"])
            return data

    def save(self, issue: dict) -> None:
        with self.lock:
            self.db.execute(
                """insert into issues (repo, number, ativa, fase, aguardando, ultimo_comentario,
                     sessoes, modelos, esforcos, pr, pedido_por, atualizada)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   on conflict (repo, number) do update set
                     ativa = excluded.ativa, fase = excluded.fase, aguardando = excluded.aguardando,
                     ultimo_comentario = excluded.ultimo_comentario, sessoes = excluded.sessoes,
                     modelos = excluded.modelos, esforcos = excluded.esforcos, pr = excluded.pr,
                     pedido_por = excluded.pedido_por, atualizada = excluded.atualizada""",
                (
                    issue["repo"], issue["number"], int(issue["ativa"]), issue["fase"],
                    int(issue["aguardando"]), issue["ultimo_comentario"],
                    json.dumps(issue["sessoes"]), json.dumps(issue["modelos"]),
                    json.dumps(issue.get("esforcos") or {}), issue.get("pr"), issue.get("pedido_por"),
                    time.time(),
                ),
            )
            self.db.commit()

    def active(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("select repo, number from issues where ativa = 1").fetchall()
            return [self.issue(row["repo"], row["number"]) for row in rows]

    def issue_for_pr(self, repo: str, pr: int) -> int | None:
        with self.lock:
            row = self.db.execute("select number from issues where repo = ? and pr = ?", (repo, pr)).fetchone()
            return row["number"] if row else None

    def pull_request(self, repo: str, number: int) -> dict:
        with self.lock:
            row = self.db.execute(
                "select * from pull_requests where repo = ? and number = ?", (repo, number)
            ).fetchone()
            if row is None:
                return {
                    "repo": repo, "number": number, "ativa": False, "fase": "aguardando_review",
                    "head_sha": None, "reviewed_sha": None, "review_falhou": None,
                    "sessao": None, "modelo": None,
                    "rodadas": 0, "falhas": 0, "autor": None, "pedido_por": None, "achados": [],
                }
            data = dict(row)
            data["ativa"] = bool(data["ativa"])
            data["achados"] = json.loads(data["achados"] or "[]")
            return data

    def save_pull_request(self, pr: dict) -> None:
        with self.lock:
            self.db.execute(
                """insert into pull_requests (repo, number, ativa, fase, head_sha, reviewed_sha,
                     review_falhou, sessao, modelo, rodadas, falhas, autor, pedido_por, achados, atualizada)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   on conflict (repo, number) do update set
                     ativa = excluded.ativa, fase = excluded.fase, head_sha = excluded.head_sha,
                     reviewed_sha = excluded.reviewed_sha, review_falhou = excluded.review_falhou,
                     sessao = excluded.sessao,
                     modelo = excluded.modelo, rodadas = excluded.rodadas, falhas = excluded.falhas,
                     autor = excluded.autor, pedido_por = excluded.pedido_por,
                     achados = excluded.achados, atualizada = excluded.atualizada""",
                (pr["repo"], pr["number"], int(pr["ativa"]), pr["fase"], pr.get("head_sha"),
                 pr.get("reviewed_sha"), pr.get("review_falhou"), pr.get("sessao"), pr.get("modelo"),
                 int(pr.get("rodadas", 0)),
                 int(pr.get("falhas", 0)), pr.get("autor"), pr.get("pedido_por"),
                 json.dumps(pr.get("achados") or [], ensure_ascii=False), time.time()),
            )
            self.db.commit()

    def active_pull_requests(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("select repo, number from pull_requests where ativa = 1").fetchall()
            return [self.pull_request(row["repo"], row["number"]) for row in rows]

    def last_event(self, repo: str, number: int, eventos: tuple) -> tuple[str, float, dict] | None:
        """(evento, quando, detalhe) do mais recente entre `eventos`."""
        with self.lock:
            marks = ", ".join("?" * len(eventos))
            row = self.db.execute(
                f"select evento, quando, detalhe from log where repo = ? and number = ? and evento in ({marks}) "
                "order by quando desc limit 1", (repo, number, *eventos)).fetchone()
            return (row["evento"], row["quando"], json.loads(row["detalhe"] or "{}")) if row else None

    def last_log(self, repo: str, number: int, evento: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "select detalhe from log where repo = ? and number = ? and evento = ? order by quando desc limit 1",
                (repo, number, evento)).fetchone()
            return json.loads(row["detalhe"] or "{}") if row else None

    def logged(self, repo: str, number: int, evento: str, detalhe=None) -> bool:
        with self.lock:
            return self.db.execute(
                "select 1 from log where repo = ? and number = ? and evento = ? and detalhe is ?",
                (repo, number, evento, None if detalhe is None else json.dumps(detalhe, ensure_ascii=False)),
            ).fetchone() is not None

    def log(self, repo: str, number: int, evento: str, quem: str | None = None, detalhe=None):
        with self.lock:
            self.db.execute(
                "insert into log values (?, ?, ?, ?, ?, ?)",
                (time.time(), repo, number, evento, quem,
                 None if detalhe is None else json.dumps(detalhe, ensure_ascii=False)),
            )
            self.db.commit()
