"""Check original development inputs against the case's frozen SHA-256 manifest."""
import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["0012", "0092", "0105", "0107", "0279"])
    parser.add_argument("public", type=Path, help="directory containing the original public files")
    args = parser.parse_args()
    manifest = Path(__file__).resolve().parent / args.case / "C" / "input-sha256.json"
    expected = json.loads(manifest.read_text(encoding="utf-8"))
    failures = 0
    for name, digest in expected.items():
        source = args.public / name
        if not source.is_file():
            state = "missing"
        else:
            with source.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            state = "OK" if actual == digest else "changed"
        print(state, name)
        failures += state != "OK"
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
