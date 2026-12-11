"""Read a pseudonymous operator identifier from the installed Codex CLI."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading


def login_digest():
    exe = os.environ.get("EXPERIMENT_CODEX") or shutil.which("codex")
    if not exe:
        raise RuntimeError("Codex executable missing")
    with tempfile.TemporaryDirectory(prefix="account-check-") as cwd:
        env = dict(os.environ)
        if os.name == "posix":
            from pathlib import Path
            env = {"PATH": os.environ["PATH"], "HOME": str(Path.home()), "CODEX_HOME": str(Path.home()/".codex"), "TERM":"dumb", "LANG":"C.UTF-8"}
        process = subprocess.Popen([exe, "app-server", "--stdio"], cwd=cwd,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
        limit = threading.Timer(40, process.kill)
        limit.start()
        def rpc(method, params, ident=None):
            request = {"method": method, "params": params}
            if ident is not None:
                request["id"] = ident
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            if ident is not None:
                for line in process.stdout:
                    message = json.loads(line)
                    if message.get("id") == ident:
                        if "error" in message:
                            error = message["error"]
                            code = error.get("code")
                            tags = [x for x in ("experimental", "unsupported", "invalid", "login", "credential", "unauthorized", "authentication", "not found", "refresh", "permission", "account", "expired", "token","timeout","email","identity","session","plan","parse","decode","access","keyring","keychain","profil","user","required","service","connect","signed","unavailable","missing","workspace","config") if x in str(error.get("message", "")).lower()]
                            raise RuntimeError("CLI refused " + method + " " + str(code) + " " + ",".join(tags))
                        return message["result"]
                raise RuntimeError("No CLI reply for " + method)
        try:
            rpc("initialize", {"clientInfo": {"name": "evolab-account-comparison", "version": "1"}, "capabilities": {"experimentalApi": True}}, 1)
            rpc("initialized", {})
            account = rpc("account/read", {"refreshToken": False}, 2).get("account") or {}
            if account.get("type") != "chatgpt" or not account.get("email"):
                raise RuntimeError("Current CLI has no identifiable ChatGPT login")
            return hashlib.sha256(account["email"].strip().lower().encode()).hexdigest()
        finally:
            process.kill()
            process.wait()
            limit.cancel()


if __name__ == "__main__":
    if "--status" in sys.argv:
        if login_digest():
            print("ChatGPT account identifiable via CLI")
    else:
        print(login_digest())
