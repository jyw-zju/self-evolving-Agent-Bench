"""Tool-free persistent Codex app-server session for the blinded calibration.

Each Session starts a new thread in a fresh private home and sends the caller's
text to the OpenAI model service. Run it on a trusted host with a private local
temporary filesystem, a trusted Codex executable on PATH, and the operator's
own ChatGPT file-based login. A configured loopback proxy must also be trusted.
The CLI authenticates using a temporary copy of the short-lived login fields.
Session cleanup deletes the copy on normal exit and handled errors. A killed
interpreter or a power loss can leave the temporary directory behind.
"""
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlparse


VERSIONS = {"codex-cli 0.173.0-alpha.4.1", "codex-cli 0.174.0-alpha.17"}
DISABLED = ("shell_tool", "unified_exec", "code_mode", "code_mode_host", "browser_use",
            "browser_use_external", "computer_use", "image_generation", "multi_agent",
            "multi_agent_v2", "apps", "plugins", "hooks", "memories", "goals", "sleep_tool",
            "skill_search", "tool_suggest")
TEXT_ITEMS = {"agentMessage", "userMessage", "reasoning"}


def error_type(error):
    text = json.dumps(error, ensure_ascii=True).lower()
    for kind, words in [
        ("quota", ("usage limit", "usage_limit", "quota", "rate limit", "rate_limit", "429")),
        ("authentication", ("unauthorized", "authentication", "401", "forbidden")),
        ("network", ("disconnected", "stream ended", "network", "connect", "proxy", "websocket")),
        ("model_selection", ("model_not_found", "unknown model", "unsupported model"))]:
        if any(word in text for word in words):
            return kind
    code = error.get("code") if isinstance(error, dict) else None
    return "rpc_error" + ("_" + str(code) if type(code) is int else "")


def copy_temporary_login(dest):
    """Write the CLI's minimum login fields inside a private session directory."""
    src = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"
    auth = json.loads(src.read_bytes())
    tokens = auth.get("tokens") or {}
    if auth.get("auth_mode") != "chatgpt" or not all(tokens.get(k) for k in ("id_token", "access_token", "account_id")):
        raise RuntimeError("expected a current local ChatGPT login")
    expiry = json.loads(base64.urlsafe_b64decode(tokens["access_token"].split(".")[1] + "==="))["exp"]
    if expiry < time.time() + 600:
        raise RuntimeError("local access token expires too soon")
    payload = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh": auth.get("last_refresh"),
               "tokens": {**{k: tokens[k] for k in ("id_token", "access_token", "account_id")}, "refresh_token": ""}}
    fd = os.open(dest / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(payload, stream)


class Session:
    def __init__(self, model="gpt-6.2-sol", effort="medium", *, development_model=False):
        if (not development_model and model != "gpt-6.2-sol") or effort != "medium":
            raise ValueError("model and effort are fixed by this calibration")
        self.model, self.effort = model, effort
        self.proc = self.temp = self.thread_id = None
        self.previous_usage = {}
        self.index = 0
        self.request_id = 0
        self.inbox = queue.Queue()
        self.preflight = None
        self.closed = False
        self.failed = False

    def __enter__(self):
        if self.temp or self.closed:
            raise RuntimeError("Session is single use")
        # These Windows Python releases added access-control support for mkdir(0700).
        if os.name == "nt" and (sys.version_info < (3, 11, 10)
                               or (3, 12) <= sys.version_info < (3, 12, 4)):
            raise RuntimeError("private session directories require Windows Python 3.11.10, 3.12.4, or newer")
        self.temp = tempfile.TemporaryDirectory(prefix="sci-abc-")
        try:
            base = Path(self.temp.name).resolve()
            self.home, self.cwd = base / "codex-home", base / "empty"
            self.home.mkdir(mode=0o700)
            self.cwd.mkdir(mode=0o700)
            exe = shutil.which("codex")
            if not exe:
                raise RuntimeError("Codex executable missing")
            env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if k in os.environ}
            for var in ("APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR", "USERPROFILE", "HOME"):
                env[var] = str(base / "profile")
            (base / "profile").mkdir(mode=0o700)
            env.update(CODEX_HOME=str(self.home), TERM="dumb", LANG="C.UTF-8")
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                value = os.environ.get(name)
                if value:
                    parsed = urlparse(value)
                    if parsed.hostname not in ("localhost", "127.0.0.1", "::1") or parsed.username or parsed.password:
                        raise RuntimeError("unsupported local network route")
                    env[name] = value
            env["NO_PROXY"] = "localhost,127.0.0.1,::1"
            process_args = dict(cwd=self.cwd, env=env, text=True, encoding="utf-8",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.version = subprocess.run([exe, "--version"], timeout=12, capture_output=True,
                                          check=True, **process_args).stdout.strip()
            if self.version not in VERSIONS:
                raise RuntimeError("unexpected Codex CLI version: " + self.version)
            copy_temporary_login(self.home)
            cmd = [exe, "--no-daemon", "app-server", "--stdio"]
            for feature in DISABLED:
                cmd += ["--disable", feature]
            cmd += ["-c", 'web_search="disabled"', "-c", "tools.update_plan.enabled=false",
                    "-c", "project_doc_max_bytes=0", "-c", "mcp_servers={}"]
            self.proc = subprocess.Popen(cmd, **process_args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=1)
            threading.Thread(target=self._pump, daemon=True).start()
            self.deadline = time.monotonic() + 70
            initial = self._request("initialize", {"clientInfo": {"name": "local-blind-calibration", "version": "1"},
                                            "capabilities": {"experimentalApi": True}})
            if Path(initial["codexHome"]).resolve() != self.home:
                raise RuntimeError("app-server used unexpected home")
            self._send("initialized", {})
            account = self._request("account/read", {"refreshToken": False})["account"]
            if not account or account.get("type") != "chatgpt":
                raise RuntimeError("local ChatGPT login unavailable")
            mcp = self._request("mcpServerStatus/list", {})
            if mcp.get("data") or mcp.get("nextCursor"):
                raise RuntimeError("unexpected active connectors")
            response = self._request("thread/start", {
                "model": self.model, "modelProvider": "openai", "allowProviderModelFallback": False,
                "cwd": str(self.cwd), "ephemeral": True, "environments": [], "dynamicTools": [],
                "selectedCapabilityRoots": [], "sandbox": "read-only", "approvalPolicy": "never",
                "runtimeWorkspaceRoots": [str(self.cwd)], "config": {"model_reasoning_effort": self.effort}})
            thread = response["thread"]
            if (response["model"] != self.model or response["modelProvider"] != "openai"
                    or response["sandbox"].get("type") != "readOnly" or response["sandbox"].get("networkAccess") is not False
                    or response["approvalPolicy"] != "never" or response.get("instructionSources")
                    or response.get("reasoningEffort") != self.effort or thread.get("turns") or not thread.get("ephemeral")
                    or any(Path(k).resolve() != self.cwd for k in response.get("runtimeWorkspaceRoots", []))):
                raise RuntimeError("model, thread isolation, or inherited instructions differ from preflight")
            self.thread_id = thread["id"]
            self.preflight = {"cli": self.version, "auth_type": "chatgpt", "model": self.model, "model_provider": "openai",
                              "effort": self.effort, "ephemeral": True, "thread_id": self.thread_id, "history_turns": 0,
                              "thread_environments": [], "turn_environments": [], "dynamic_tools": [], "mcp_servers": [],
                              "instruction_sources": [], "native_tools_disabled": list(DISABLED), "network_access": False,
                              "read_only": True, "provider_fallback_allowed": False, "refresh_token_copied": False}
            return self
        except BaseException:
            self.close()
            raise

    def _pump(self):
        try:
            for line in self.proc.stdout:
                self.inbox.put(json.loads(line))
        except (ValueError, OSError, UnicodeError):
            pass
        finally:
            self.inbox.put(None)

    def _send(self, method, params, ident=None):
        message = {"method": method, "params": params}
        if ident is not None:
            message["id"] = ident
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _recv(self):
        delay = self.deadline - time.monotonic()
        if delay <= 0:
            raise TimeoutError("session operation exceeded its deadline")
        try:
            event = self.inbox.get(timeout=delay)
        except queue.Empty:
            raise TimeoutError("session operation exceeded its deadline") from None
        if event is None:
            raise RuntimeError("model transport ended unexpectedly")
        if "id" in event and "method" in event:
            raise RuntimeError("unexpected server tool or approval request")
        if event.get("method") == "model/rerouted":
            raise RuntimeError("unexpected model rerouting")
        if event.get("method") == "error" and not event.get("params", {}).get("willRetry", False):
            raise RuntimeError("Codex turn failed: " + error_type(event.get("params", {}).get("error")))
        return event

    def _request(self, method, params):
        self.request_id += 1
        self._send(method, params, self.request_id)
        while True:
            msg = self._recv()
            if msg.get("id") == self.request_id:
                if "error" in msg:
                    raise RuntimeError(f"{method}: " + error_type(msg["error"]))
                return msg["result"]

    def turn(self, prompt, timeout=300):
        if not self.thread_id or self.closed or self.failed or not prompt or timeout <= 0:
            raise ValueError("invalid session state, prompt, or deadline")
        try:
            return self._turn(prompt, timeout)
        except BaseException:
            self.failed = True
            raise

    def _turn(self, prompt, timeout):
        begin = time.monotonic()
        self.deadline = begin + timeout
        self.index += 1
        self.request_id += 1
        self._send("turn/start", {"threadId": self.thread_id, "model": self.model, "effort": self.effort,
                   "environments": [], "input": [{"type": "text", "text": prompt}]}, self.request_id)
        turn_id, final, total = None, [], None
        events, items = Counter(), set()
        while True:
            msg = self._recv()
            if msg.get("id") == self.request_id and "error" in msg:
                raise RuntimeError("turn/start: " + error_type(msg["error"]))
            name, params = msg.get("method"), msg.get("params", {})
            if not name or params.get("threadId") != self.thread_id:
                continue
            events[name] += 1
            if name in ("item/started", "item/completed"):
                item = params["item"]
                if item["type"] not in TEXT_ITEMS:
                    raise RuntimeError("rejected native action " + item["type"])
                items.add(item["type"])
                if name == "item/completed" and item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
                    final.append(item["text"])
            if name == "thread/tokenUsage/updated":
                total = params["tokenUsage"]["total"]
            if name in ("turn/started", "turn/completed"):
                info = params["turn"]
                if turn_id and turn_id != info["id"]:
                    raise RuntimeError("unexpected extra turn")
                turn_id = info["id"]
                if any(item["type"] not in TEXT_ITEMS for item in info.get("items", [])):
                    raise RuntimeError("unexpected non-text action")
                if name == "turn/completed":
                    if info["status"] != "completed":
                        raise RuntimeError("model turn failed: " + error_type(info.get("error")))
                    break
        if not final or not final[-1].strip():
            raise RuntimeError("no final text")
        delta = None
        if total is not None:
            delta = {key: value - self.previous_usage.get(key, 0) for key, value in total.items()
                     if isinstance(value, int)}
            if any(n < 0 for n in delta.values()):
                raise RuntimeError("usage counters decreased")
            self.previous_usage = total
        return {"text": final[-1], "usage": delta, "usage_basis": "difference of server thread cumulative counts",
                "thread_usage_total": total, "thread_id": self.thread_id, "turn_id": turn_id,
                "model": self.model, "elapsed_seconds": round(time.monotonic() - begin, 3),
                "audit": {**self.preflight, "turn_index": self.index, "native_tool_calls": 0,
                          "observed_items": sorted(items), "event_counts": dict(events),
                          "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}}

    def close(self):
        if self.closed:
            return
        try:
            if self.proc:
                try:
                    self.proc.stdin.close()
                except BrokenPipeError:
                    pass
                try:
                    self.proc.wait(timeout=7)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=8)
                self.proc.stdout.close()
        finally:
            if self.temp:
                try:
                    (Path(self.temp.name) / "codex-home/auth.json").unlink(missing_ok=True)
                finally:
                    self.temp.cleanup()
            self.closed = True

    def __exit__(self, *exception):
        self.close()
