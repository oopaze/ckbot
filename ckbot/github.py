"""Cliente mínimo da API REST do GitHub (urllib), só o que o bot usa."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
# Marca escondida em todo comentário do bot: com token pessoal, o bot comenta pela conta do dono
# e o login não basta para separar o que é dele do que é do dono.
BOT_MARK = "<!-- ckbot-bot -->"


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str, api: str = API):
        self.token = token
        self.api = api.rstrip("/")

    def _call(self, method: str, path: str, body=None, query=None):
        url = self.api + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ckbot",
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404 and method == "DELETE":
                return None  # label que já não está lá
            raise GitHubError(f"{method} {path}: HTTP {error.code} {error.read()[:200]!r}") from error
        return json.loads(raw) if raw.strip() else None

    def _pages(self, path: str, query=None) -> list:
        items, page = [], 1
        while True:
            batch = self._call("GET", path, query={**(query or {}), "per_page": 100, "page": page})
            items.extend(batch or [])
            if not batch or len(batch) < 100:
                return items
            page += 1

    # Leitura
    def whoami(self) -> str:
        return self._call("GET", "/user")["login"]

    def user(self, login: str) -> dict:
        return self._call("GET", f"/users/{login}")

    def repo(self, repo: str) -> dict:
        return self._call("GET", f"/repos/{repo}")

    def labeled(self, repo: str, label: str) -> list[dict]:
        """Issues e PRs abertas com a label (a API de issues devolve as duas)."""
        return self._pages(f"/repos/{repo}/issues", {"state": "open", "labels": label})

    def issue(self, repo: str, number: int) -> dict:
        return self._call("GET", f"/repos/{repo}/issues/{number}")

    def comments(self, repo: str, number: int, after_id: int = 0) -> list[dict]:
        """Comentários da issue/PR com id maior que `after_id`, do mais antigo ao mais novo."""
        return [c for c in self._pages(f"/repos/{repo}/issues/{number}/comments") if c["id"] > after_id]

    def events(self, repo: str, number: int) -> list[dict]:
        return self._pages(f"/repos/{repo}/issues/{number}/events")

    # Escrita
    def comment(self, repo: str, number: int, body: str) -> dict:
        return self._call("POST", f"/repos/{repo}/issues/{number}/comments", {"body": f"{body}\n\n{BOT_MARK}"})

    def add_labels(self, repo: str, number: int, labels: list[str]) -> None:
        self._call("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": labels})

    def create_label(self, repo: str, name: str, color: str, description: str) -> bool:
        """Cria a label no repositório; False se ela já existia."""
        try:
            self._call("POST", f"/repos/{repo}/labels",
                       {"name": name, "color": color, "description": description})
        except GitHubError as error:
            if "HTTP 422" in str(error):  # já existe
                return False
            raise
        return True

    def delete_label(self, repo: str, name: str) -> None:
        """Apaga a label do repositório (some de todas as issues); 404 é ignorado."""
        self._call("DELETE", f"/repos/{repo}/labels/{urllib.parse.quote(name, safe='')}")

    def pr_for_issue(self, repo: str, number: int) -> dict | None:
        """PR aberta da issue: a branch do ckbot é `{número}-{slug}`."""
        for pr in self._pages(f"/repos/{repo}/pulls", {"state": "open"}):
            if pr["head"]["ref"].startswith(f"{number}-"):
                return pr
        return None

    def merged_pr_for_issue(self, repo: str, number: int) -> dict | None:
        """PR já mergeada da issue (a mais recente)."""
        for pr in self._pages(f"/repos/{repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"}):
            if pr["head"]["ref"].startswith(f"{number}-") and pr.get("merged_at"):
                return pr
        return None

    def branch_sha(self, repo: str, branch: str) -> str:
        return self._call("GET", f"/repos/{repo}/branches/{urllib.parse.quote(branch, safe='')}")["commit"]["sha"]

    def close_issue(self, repo: str, number: int) -> None:
        self._call("PATCH", f"/repos/{repo}/issues/{number}", {"state": "closed", "state_reason": "completed"})

    def pr(self, repo: str, number: int) -> dict:
        return self._call("GET", f"/repos/{repo}/pulls/{number}")

    def review_comment(self, repo: str, number: int, sha: str, path: str, line: int, body: str) -> dict:
        """Comentário preso a arquivo e linha da PR; devolve id e link."""
        return self._call("POST", f"/repos/{repo}/pulls/{number}/comments", {
            "body": f"{body}\n\n{BOT_MARK}", "commit_id": sha, "path": path, "line": line, "side": "RIGHT",
        })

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

    def merge_pr(self, repo: str, number: int, method: str = "merge") -> str:
        """Mergeia a PR e devolve o SHA do merge."""
        return self._call("PUT", f"/repos/{repo}/pulls/{number}/merge", {"merge_method": method})["sha"]

    def tags(self, repo: str) -> list[str]:
        return [t["name"] for t in self._pages(f"/repos/{repo}/tags")]

    def create_tag(self, repo: str, tag: str, sha: str) -> None:
        self._call("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/tags/{tag}", "sha": sha})

    def create_release(self, repo: str, tag: str) -> str:
        """Release da tag com as notas geradas pelo GitHub; devolve o link."""
        return self._call("POST", f"/repos/{repo}/releases",
                          {"tag_name": tag, "name": tag, "generate_release_notes": True})["html_url"]

    def remove_label(self, repo: str, number: int, label: str) -> None:
        self._call("DELETE", f"/repos/{repo}/issues/{number}/labels/{urllib.parse.quote(label, safe='')}")
