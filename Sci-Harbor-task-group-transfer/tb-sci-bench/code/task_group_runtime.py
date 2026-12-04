"""Verify transfer context using the installed Harbor parser before model spend."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

try:
    import tomllib
except ImportError:
    import tomli as tomllib


def sha(data):
    return hashlib.sha256(data).hexdigest()


def lock_protocol(path, protocol):
    """Publish complete control settings atomically across concurrent workers."""
    data = json.dumps(protocol, sort_keys=True, ensure_ascii=False, indent=2).encode() + b"\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        f.write(data)
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError(f"solver settings differ from the locked protocol in {path}")
    finally:
        temporary.unlink()
    return sha(data)


def check_instruction(task_class, original, effective, archive, delivery):
    original_text = task_class(original).instruction.rstrip()
    if not original_text:
        raise ValueError("no single-task instruction was rendered by this Harbor installation")
    if delivery == "none":
        if effective != original or (archive / "SKILL.md").exists():
            raise ValueError("unexpected extra input for the baseline")
        return task_class(original).instruction

    skill_path = archive / "SKILL.md"
    if delivery == "extra-instruction-path":
        rendered = task_class(original, extra_instruction_paths=[skill_path]).instruction
    elif delivery == "instruction-copy":
        rendered = task_class(effective).instruction
    else:
        raise ValueError(f"unknown context delivery: {delivery}")
    if not rendered.startswith(original_text) or (
        rendered[len(original_text):].strip() != skill_path.read_text(encoding="utf-8").strip()
    ):
        raise ValueError("installed Harbor did not render exactly the public task followed by the frozen skill")
    return rendered


def main(argv):
    from harbor.models.task.task import Task

    original, effective, archive = (Path(value).resolve() for value in argv[:3])
    delivery, protocol_file, agent, model, effort, harbor_version, endpoint = argv[3:]
    instruction = check_instruction(Task, original, effective, archive, delivery)
    manifest_path = archive / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    toml_data = (original / "task.toml").read_bytes()
    config = tomllib.loads(toml_data.decode("utf-8"))
    if config["verifier"].get("environment_mode") != "separate":
        raise ValueError("group trials require the reviewed separate verifier")
    timeout = config["agent"].get("timeout_sec")
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("the task must declare a positive solver timeout")
    # Hash endpoint addresses and the full TOML so secrets and private paths
    # are unnecessary in the comparison receipt. Only public settings are printed.
    protocol = {
        "pack_sha256": manifest["sha256"],
        "task_toml_sha256": sha(toml_data),
        "harbor_version": harbor_version.strip(),
        "agent": agent,
        "model": model,
        "effort": effort,
        "endpoint_sha256": sha(endpoint.encode()),
        "agent_timeout_sec": timeout,
        "setup_multiplier": os.environ.get("SETUP_MULT") or "3",
        "build_multiplier": os.environ.get("BUILD_MULT") or "4",
        "runtime_env_sha256": sha(json.dumps({
            key: os.environ.get(key) for key in (
                "BASE_IMAGE", "HARBOR_STATIC_NO_NETWORK", "PIP_INDEX_URL", "PIP_TRUSTED_HOST",
                "JUDGE_MODEL", "JUDGE_BASE_URL", "JUDGE_API_PROTOCOL", "JUDGE_VOTES", "JUDGE_CONCURRENCY",
            )
        }, sort_keys=True).encode()),
    }
    manifest.update(
        solver_protocol=protocol,
        solver_protocol_sha256=lock_protocol(Path(protocol_file), protocol),
        context_delivery=delivery,
        solver_instruction_sha256=sha(instruction.encode()),
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
