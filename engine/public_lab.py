"""An ephemeral read-only view of a single case's public documents and tables.

Pass a trusted, static public directory containing text documents and CSVs.
Public entries must be ordinary files and directories without symbolic links
or directory junctions. Keep the files unchanged for the lifetime of the lab.
Each CSV stem names one SQLite table and must be unique irrespective of case.
The standard-library sqlite3 build must support JSON table functions.
"""
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import sqlite3
import time


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_public(path):
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue


def ranks(values):
    order = sorted(range(len(values)), key=values.__getitem__)
    result = [0.0] * len(order)
    begin = 0
    while begin < len(order):
        end = begin + 1
        while end < len(order) and values[order[end]] == values[order[begin]]:
            end += 1
        for i in order[begin:end]:
            result[i] = (begin + end + 1) / 2
        begin = end
    return result


class Correlation:
    rank = False

    def __init__(self):
        self.pairs = []

    def step(self, x, y):
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            self.pairs.append((x, y))

    def finalize(self):
        if len(self.pairs) < 2:
            return None
        a, b = zip(*self.pairs)
        if self.rank:
            a, b = ranks(a), ranks(b)
        u, v = sum(a) / len(a), sum(b) / len(b)
        den = math.sqrt(sum((x-u)**2 for x in a) * sum((y-v)**2 for y in b))
        return sum((x-u)*(y-v) for x, y in zip(a, b)) / den if den else None


class Spearman(Correlation):
    rank = True


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def is_numeric(cells):
    cells = [x for x in cells if x not in ("", "NA", "NaN")]
    if not cells:
        return False
    try:
        return all(math.isfinite(float(x)) for x in cells)
    except ValueError:
        return False


def reject_public_link(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Public entries cannot be symbolic links or directory junctions.")


def public_files(root):
    """Validate the complete file list before opening any case data."""
    pending = [root]
    files = []
    while pending:
        for path in pending.pop().iterdir():
            reject_public_link(path)
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                files.append(path)
    return sorted(files)


class Lab:
    def __init__(self, public):
        public_dir = Path(public)
        root = public_dir.resolve(strict=True)
        if not root.is_dir() or (public_dir.parent.resolve() / public_dir.name) != root:
            raise ValueError("Expected a public directory without a directory link.")
        files = public_files(root)
        self.db = sqlite3.connect(":memory:")
        # Builds without extension-loading support already prohibit extensions.
        if hasattr(self.db, "enable_load_extension"):
            self.db.enable_load_extension(False)
        self.docs, self.tables, self.files = {}, {}, {}
        for p in files:
            name = p.relative_to(root).as_posix()
            self.files[name] = p
            if p.suffix.lower() != ".csv":
                self.docs[name] = read_public(p)
                continue
            reader = csv.reader(io.StringIO(read_public(p), newline=""))
            raw_cols = next(reader)
            rows = [row for row in reader if row and any(row)]
            if any(len(row) != len(raw_cols) for row in rows):
                raise ValueError("Invalid CSV row in " + name)
            cols, seen = [], set()
            for i, raw in enumerate(raw_cols):
                col = raw or f"col_{i+1}"
                while col.casefold() in seen:
                    col += "_2"
                seen.add(col.casefold())
                cols.append(col)
            types = [is_numeric([r[i] for r in rows]) for i in range(len(cols))]
            schema = ", ".join(quoted(c) + (" REAL" if numeric else " TEXT") for c, numeric in zip(cols, types))
            self.db.execute(f"CREATE TABLE {quoted(p.stem)} ({schema})")
            placeholders = ",".join("?" for _ in cols)
            self.db.executemany(f"INSERT INTO {quoted(p.stem)} VALUES ({placeholders})",
                [[None if v in ("", "NA", "NaN") else v for v in r] for r in rows])
            self.tables[p.stem] = {"file": name, "rows": len(rows), "columns": cols}
            if raw_cols != cols:
                self.tables[p.stem]["original_to_sql"] = list(zip(raw_cols, cols))
        self.db.commit()
        self.db.create_aggregate("corr", 2, Correlation)
        self.db.create_aggregate("spearman", 2, Spearman)
        for func in ("json_each", "json_tree"):
            self.db.execute(f"SELECT value FROM {func}('[1]')").fetchall()
        self.db.execute("PRAGMA trusted_schema=OFF")
        self.db.execute("PRAGMA query_only=ON")
        self.db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        self.db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2_000_000)
        allowed = {s.casefold() for s in self.tables} | {"json_each", "json_tree"}
        def authorize(op, name, arg, db, source):
            if op in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if op == sqlite3.SQLITE_READ and str(name).casefold() in allowed and db in ("main", None):
                return sqlite3.SQLITE_OK
            # SQLite marks count(*) on some materialized query-local CTEs as a
            # column-free read without a database. The schema itself stays private.
            if op == sqlite3.SQLITE_READ and db is None and arg == "" and not str(name).casefold().startswith("sqlite_"):
                return sqlite3.SQLITE_OK
            if op == sqlite3.SQLITE_FUNCTION and str(arg).lower() not in {"load_extension","readfile","writefile"}:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        self.db.set_authorizer(authorize)
        assert self.query("SELECT sum(value) FROM json_each('[1,2]')")["rows"] == [(3,)]
        assert self.query("WITH t(x,y) AS (VALUES(2,7),(1,1),(2,7)) SELECT spearman(x,y) FROM t")["rows"][0][0] > 0.9999

    def query(self, sql):
        if not isinstance(sql, str) or len(sql) > 60000:
            raise ValueError("One read-only SQLite query required.")
        end = time.monotonic() + 10
        self.db.set_progress_handler(lambda: int(time.monotonic() > end), 1000)
        cursor = self.db.execute(sql)
        rows = cursor.fetchmany(81)
        result = {"columns":[d[0] for d in cursor.description], "rows": rows[:80], "truncated": len(rows)>80}
        if len(json.dumps(result)) > 40000:
            raise ValueError("Result preview exceeds 40000 characters; aggregate or paginate.")
        return result

    def read_lines(self, name, start):
        if name not in self.files or type(start) is not int or start < 1:
            raise ValueError("Use a listed public filename and 1-based line.")
        path = self.files[name]
        reject_public_link(path)
        lines = read_public(path).splitlines()
        return {"line":start,"total_lines":len(lines),"text":"\n".join(lines[start-1:start+39])[:32000]}

    def close(self):
        self.db.close()
