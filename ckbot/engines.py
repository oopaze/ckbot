"""Motores que rodam as skills: OpenCode (API HTTP) e Claude Code (CLI sem tela).

Os dois têm a mesma interface:
    start(title, cwd, model) -> sessão (id existe antes de rodar: aparece no aviso e sobrevive a uma queda)
    run(prompt, model, cwd, session=None, title="", fresh=False) -> (sessão, resposta)
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import threading
import uuid
import time
import urllib.error
import urllib.parse
import urllib.request


_ACTIVE_LOCK = threading.Lock()


class EngineError(RuntimeError):
    pass


class LimitReached(EngineError):
    """A assinatura do Claude bateu o limite de uso."""


class OpenCode:
    POLL_SECONDS = 20

    def __init__(self, url: str, user: str, password: str | None, timeout: int = 6 * 3600):
        self.url = url.rstrip("/")
        self.user = user or "opencode"
        self.password = password
        self.timeout = timeout

    def _call(self, method, path, body=None, query=None, timeout=60):
        url = self.url + "/api" + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.password:
            token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise EngineError(f"OpenCode {method} {path}: HTTP {error.code}") from error
        except urllib.error.URLError as error:
            raise ConnectionError(str(error)) from error
        if not raw.strip():
            return None
        payload = json.loads(raw)
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def ping(self) -> list:
        return self._call("GET", "/project") or []

    def new_session(self, title: str, directory: str, model: dict) -> str:
        # O modelo só pega na criação: sem agent "build" + model a sessão nasce no "plan" e fica muda.
        return self._call("POST", "/session", {
            "title": title,
            "location": {"directory": directory},
            "agent": "build",
            # no OpenCode o effort é a variant do modelo
            "model": {"id": model["id"], "providerID": model["provider"],
                      "variant": model.get("esforco") or model.get("variant")},
        })["id"]

    def _busy(self, session: str) -> bool:
        return session in (self._call("GET", "/session/active") or {})

    def _last_reply(self, session: str) -> str:
        found = self._call("GET", f"/session/{session}/message", query={"limit": 60, "order": "desc"}) or []
        replies = []
        for message in found:  # do mais novo para o mais antigo
            if message.get("type") == "user":
                break
            texts = [i.get("text") or "" for i in message.get("content") or [] if i.get("type") == "text"]
            replies.insert(0, "\n".join(t for t in texts if t.strip()))
        return "\n\n".join(r for r in replies if r)

    def start(self, title: str, cwd: str, model: dict) -> str:
        return self.new_session(title or "ckbot", cwd, model)

    def run(self, prompt, model, cwd, session=None, title="", fresh=False):
        if session is None:
            session = self.new_session(title or "ckbot", cwd, model)
        try:
            working = self._busy(session)
        except ConnectionError:
            working = False
        if not working:
            self._call("POST", f"/session/{session}/prompt", {"text": prompt}, timeout=120)
        # sessão ainda trabalhando (o ckbot reiniciou no meio do passo): espera a vez dela
        # terminar em vez de mandar o mesmo pedido de novo
        start, idle = time.monotonic(), 0
        time.sleep(5)  # o agente leva um instante para aparecer como ocupado
        while time.monotonic() - start < self.timeout:
            try:
                idle = 0 if self._busy(session) else idle + 1
            except ConnectionError:
                idle = 0
            if idle >= 2:  # duas leituras livres seguidas: a vez acabou
                return session, self._last_reply(session)
            time.sleep(self.POLL_SECONDS)
        raise EngineError(f"OpenCode: sessão {session} ainda ocupada depois de {self.timeout}s")


class Claude:
    """`claude -p` com a assinatura (CLAUDE_CODE_OAUTH_TOKEN) ou chave de API."""

    def __init__(self, mode: str, token: str | None, extra_args: list[str] | None = None,
                 timeout: int = 6 * 3600, binary: str = "claude"):
        self.mode = mode  # "assinatura" | "api"
        self.token = token
        self.extra_args = extra_args or ["--permission-mode", "acceptEdits"]
        self.timeout = timeout
        self.binary = binary

    def env(self) -> dict:
        env = dict(os.environ)
        if self.mode == "assinatura":
            if env.get("ANTHROPIC_API_KEY"):
                # Com a chave no ambiente o Claude Code cobra por token sem avisar.
                raise EngineError("ANTHROPIC_API_KEY está definida; tire do ambiente para usar a assinatura.")
            env["CLAUDE_CODE_OAUTH_TOKEN"] = self.token or ""
        else:
            env["ANTHROPIC_API_KEY"] = self.token or ""
        return env

    def start(self, title: str, cwd: str, model: dict) -> str:
        return str(uuid.uuid4())  # o `claude -p --session-id` aceita o id escolhido aqui

    active = 0  # `claude -p` rodando agora: são filhos do ckbot e morrem se ele reiniciar

    def run(self, prompt, model, cwd, session=None, title="", fresh=False):
        with _ACTIVE_LOCK:
            Claude.active += 1
        try:
            return self._run(prompt, model, cwd, session, fresh)
        finally:
            with _ACTIVE_LOCK:
                Claude.active -= 1

    def _run(self, prompt, model, cwd, session, fresh):
        command = [self.binary, "-p", prompt, "--output-format", "json", "--model", model["id"]]
        if model.get("esforco"):
            command += ["--effort", model["esforco"]]
        if session:
            command += ["--session-id" if fresh else "--resume", session]
        command += self.extra_args
        try:
            done = subprocess.run(command, cwd=cwd, env=self.env(), capture_output=True,
                                  text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as error:
            raise EngineError(f"Claude: passou de {self.timeout}s") from error
        try:
            payload = json.loads(done.stdout)
        except json.JSONDecodeError as error:
            raise EngineError(f"Claude: saída inesperada ({done.stderr[-300:]})") from error
        text = payload.get("result") or ""
        if payload.get("is_error"):
            if "limit" in text.lower():
                raise LimitReached(text)
            raise EngineError(f"Claude: {text[:300]}")
        return payload.get("session_id") or session, text


def claude_binary(data: dict) -> str | None:
    """Caminho do `claude`: o do config, o do PATH ou o do instalador oficial (~/.local/bin),
    que fica fora do PATH do systemd."""
    import shutil
    from pathlib import Path

    candidates = [data["claude"].get("binario"), shutil.which("claude"),
                  str(Path.home() / ".local" / "bin" / "claude")]
    return next((c for c in candidates if c and Path(c).exists()), None)


def build(data: dict, vault) -> dict:
    """Motores configurados: {"opencode": OpenCode, "claude": Claude}."""
    engines = {}
    oc = data["opencode"]
    if oc.get("modo") != "nenhum":  # instalação só com Claude (ex.: assinatura Max, sem OpenCode)
        engines["opencode"] = OpenCode(oc["url"], oc.get("usuario"), vault.get("opencode_senha"))
    cl = data["claude"]
    if cl.get("modo") in ("assinatura", "api"):
        token = vault.get("claude_token" if cl["modo"] == "assinatura" else "anthropic_api_key")
        engines["claude"] = Claude(cl["modo"], token, cl.get("argumentos"),
                                   binary=claude_binary(data) or "claude")
    return engines
