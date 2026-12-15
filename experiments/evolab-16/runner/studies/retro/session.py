"""Text-only local ChatGPT session. Reuse the user's original logged-in Codex home.

The trusted host uses the CLI's existing login. The solver has no native tools,
capability roots, active connectors, writable workspace, or inherited chat.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

PRIOR_ENGINE = Path(__file__).with_name("vendor")
sys.path.insert(0, str(PRIOR_ENGINE))
import local_model as transport


class Session(transport.Session):
    def __init__(self):
        super().__init__("gpt-5.6-luna", "medium", development_model=True)

    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="retro-abc-empty-")
        self.cwd = Path(self.temp.name).resolve()
        self.home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
        exe = shutil.which("codex")
        if not exe:
            self.close()
            raise RuntimeError("Codex CLI missing")
        try:
            args = dict(cwd=self.cwd, encoding="utf-8", text=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.version = subprocess.run([exe, "--version"], timeout=15, capture_output=True,
                                          check=True, **args).stdout.strip()
            if self.version not in transport.VERSIONS:
                raise RuntimeError("Unexpected CLI version: " + self.version)
            cmd = [exe, "--no-daemon", "app-server", "--stdio"]
            for feature in transport.DISABLED:
                cmd.extend(["--disable", feature])
            cmd.extend(["-c", 'web_search="disabled"', "-c", "tools.update_plan.enabled=false",
                        "-c", "project_doc_max_bytes=0", "-c", 'developer_instructions=""',
                        "-c", 'model_provider="openai"'])
            config = self.home / "config.toml"
            providers = {}
            if config.exists():
                providers = tomllib.loads(config.read_text(encoding="utf-8-sig")).get("mcp_servers", {})
                for name in providers:
                    if not all(c.isalnum() or c in "-_" for c in name):
                        raise ValueError("Invalid connector config key")
                    cmd.extend(["-c", f"mcp_servers.{name}.enabled=false"])
            self.proc = subprocess.Popen(cmd, **args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=1)
            threading.Thread(target=self._pump, daemon=True).start()
            self.deadline = time.monotonic() + 80
            initial = self._request("initialize", {"clientInfo":{"name":"retro-abc-pilot","version":"1"},
                                                  "capabilities":{"experimentalApi":True}})
            if Path(initial["codexHome"]).resolve() != self.home:
                raise RuntimeError("Unexpected login home")
            self._send("initialized", {})
            acct = self._request("account/read", {"refreshToken": False})["account"]
            if not acct or acct.get("type") != "chatgpt":
                raise RuntimeError("Existing ChatGPT login unavailable")
            mcp = self._request("mcpServerStatus/list", {})
            if mcp.get("nextCursor") or any(item.get("name") not in providers or item.get("tools")
                                            or item.get("resources") or item.get("resourceTemplates")
                                            for item in mcp.get("data", [])):
                raise RuntimeError("Unexpected connector entries: " + str([(item.get("name"), len(item.get("tools", {})),
                                   len(item.get("resources", [])),len(item.get("resourceTemplates", [])))
                                   for item in mcp.get("data", [])]))
            state = self._request("thread/start", {
                "model":self.model,"modelProvider":"openai","allowProviderModelFallback":False,
                "cwd":str(self.cwd),"ephemeral":True,"environments":[],"dynamicTools":[],
                "selectedCapabilityRoots":[],"sandbox":"read-only","approvalPolicy":"never",
                "runtimeWorkspaceRoots":[str(self.cwd)],"config":{"model_reasoning_effort":self.effort}})
            thread = state["thread"]
            checks = {"model":state.get("model")==self.model, "provider":state.get("modelProvider")=="openai",
                      "read_only":state.get("sandbox",{}).get("type")=="readOnly",
                      "network_disabled":state.get("sandbox",{}).get("networkAccess") is False,
                      "ephemeral":bool(thread.get("ephemeral")), "no_history":not thread.get("turns"),
                      "no_instruction_sources":not state.get("instructionSources"),
                      "no_approvals":state.get("approvalPolicy")=="never","effort":state.get("reasoningEffort")==self.effort,
                      "empty_root":all(Path(x).resolve()==self.cwd for x in state.get("runtimeWorkspaceRoots",[]))}
            if not all(checks.values()):
                raise RuntimeError("Unexpected session configuration: " + str([k for k,v in checks.items() if not v]))
            self.thread_id = thread["id"]
            self.preflight = {"model":self.model,"effort":self.effort,"cli":self.version,"checks":checks,
                              "auth_type":"chatgpt","credentials_copied":False,"active_mcp":[],
                              "disabled_mcp_entries":[item.get("name") for item in mcp.get("data", [])],
                              "dynamic_tools":[],"disabled":list(transport.DISABLED),"thread_id":self.thread_id}
            return self
        except BaseException:
            self.close()
            raise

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
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
                self.proc.stdout.close()
        finally:
            if self.temp:
                self.temp.cleanup()
            self.closed = True
