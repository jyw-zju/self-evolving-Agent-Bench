"""Restore only versioned source code. Never authenticate, grade or start a job."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parent
UPSTREAM = "studies/trajectory/method_sources/sources.json"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def checked_path(root, key):
    item = PurePosixPath(key)
    if (not item.parts or item.is_absolute() or ".." in item.parts
            or "\\" in key or ":" in key or item.as_posix() != key):
        raise ValueError(f"Invalid release path {key!r}")
    path = root.joinpath(*item.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Path outside release directory {key!r}")
    return path


def restore(blob, info):
    # Windows checkouts can normalize LF/CRLF. Some historical locks also cover
    # the extra final blank line or the absence of a final newline.
    raw = blob.replace(b"\r\n", b"\n")
    delta = info.get("newline_adjust", 0)
    if delta not in (-1, 0, 1) or (delta and not raw.endswith(b"\n")):
        raise ValueError("Invalid line ending metadata")
    if delta:
        raw = raw + b"\n" if delta == 1 else raw[:-1]
    if info.get("crlf"):
        raw = raw.replace(b"\n", b"\r\n")
    if sha256(raw) != info["sha256"]:
        raise ValueError("File digest differs from release.json")
    return raw


def sources():
    lock = json.loads((ROOT / "release.json").read_bytes())
    files = {}
    for key, entry in lock["files"].items():
        path = checked_path(ROOT, key)
        try:
            data = restore(path.read_bytes(), entry)
        except ValueError as exc:
            raise ValueError(f"{key} - {exc}") from exc
        if key.endswith(".py"):
            compile(data, key, "exec")
        elif key == UPSTREAM:
            json.loads(data)
        else:
            raise ValueError(f"Unexpected source {key}")
        files[key] = data
    used = {key for group in lock["layout"].values() for key in group.values()}
    if set(files) != used:
        raise ValueError("Source manifest and target layouts disagree")
    return files, lock["layout"]


def upstream(folder, manifest):
    """Optional local CLIN, ACE and DC files. No downloads and no imports."""
    payload = {}
    for name, entry in json.loads(manifest).items():
        path = checked_path(folder, name)
        raw = path.read_bytes()
        if sha256(raw) != entry["sha256"]:
            raise ValueError(f"Wrong upstream revision or bytes for {name}")
        payload[name] = raw
    return payload


def prepare(destination, method_sources=None):
    root = destination.expanduser().resolve()
    if root.is_relative_to(ROOT.parents[2]):
        raise ValueError("Choose a new directory outside this repository")
    if root.exists():
        raise FileExistsError(f"Refusing to overwrite {root}")
    files, layout = sources()
    extra = {} if method_sources is None else upstream(method_sources, files[UPSTREAM])
    payload = {}
    for version, mapping in layout.items():
        prefix = checked_path(root, version)
        for path, src in mapping.items():
            target = checked_path(prefix, path)
            payload[target] = files[src]
            if src == UPSTREAM:
                for name, data in extra.items():
                    payload[checked_path(target.parent, name)] = data
    root.mkdir(parents=True, exist_ok=False)
    for path, content in payload.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(content)
        if path.read_bytes() != content:
            raise OSError(f"Write verification failed for {path}")
    return len(layout), len(payload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="A new directory outside the checkout")
    parser.add_argument("--method-sources", type=Path, help="Local copy matching method_sources/sources.json")
    args = parser.parse_args()
    versions, count = prepare(args.destination, args.method_sources)
    print(f"Prepared {versions} source layouts ({count} files). No tasks, answers or model calls.")
