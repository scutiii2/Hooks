"""Incremental, local-only search over the shared script headers."""
import json
import os
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import combinations, islice
from pathlib import Path
from stat import S_ISREG

from core.py.paths import ROOT
from core.py.runlog import log_run

POOL_DIR = Path(ROOT) / ".scripts"
EXTENSIONS = {".py", ".ps1", ".sh", ".js"}
FIELDS = ("purpose", "usage", "tags", "keywords")
HEADER_LINE = re.compile(
    r"(purpose|usage|tags|keywords)\s*:\s*(.+)", re.IGNORECASE,
)
BLOCK_COMMENTS = (("'''", "'''"), ('"""', '"""'), ("/*", "*/"), ("<#", "#>"))
WORD = re.compile(r"[^\W_]+")
STOP_WORDS = frozenset("""
    about add again all also and any are been before build but can change check code
    could does each file files find for from get had has have help here how into its just like
    make more most need new not now one only our out please project repo run script scripts
    see should some than that the their them then there these they this through
    tool tools use using want was were what when where which who why will with
    would work write you your
    dir directories directory folder folders list
""".split())
MARKERS = {
    "git": (".git",),
    "python": ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "uv.lock"),
    "pnpm": ("pnpm-lock.yaml", "pnpm-workspace.yaml"),
    "node": ("package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml"),
    "docker": ("Dockerfile", "Containerfile", "compose.yml", "compose.yaml",
               "docker-compose.yml", "docker-compose.yaml"),
}
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS scripts (
        name TEXT PRIMARY KEY, mtime INTEGER NOT NULL, size INTEGER NOT NULL,
        successes INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS script_text USING fts5(
        name, purpose, keywords, usage UNINDEXED, tags UNINDEXED,
        tokenize='porter unicode61', prefix='3 4'
    )""",
)
RANKED = """
    SELECT scripts.name, purpose, usage, tags, bm25(script_text, 2.0, 3.0, 4.0) AS rank
    FROM script_text JOIN scripts ON scripts.rowid = script_text.rowid
    WHERE script_text MATCH ?
    ORDER BY rank, (successes + 1.0) / (successes + failures + 2.0) DESC, scripts.name
"""


@dataclass(frozen=True)
class Match:
    name: str
    purpose: str
    usage: str
    path: Path
    score: float


def format_match(match: Match) -> str:
    return " ".join(f"{match.name} — {match.purpose} — {match.usage} [{match.path}]".splitlines())


def read_header(path: Path) -> dict[str, str]:
    """Read only the header, even when the script is large."""
    header = {}
    closing_marker = ""
    with path.open(encoding="utf-8-sig", errors="replace") as source:
        for line in islice(source, 15):
            content = line.strip()
            if not closing_marker:
                if content.startswith(("#", "//")):
                    content = content.lstrip("#/")
                else:
                    opening = next((pair for pair in BLOCK_COMMENTS if content.startswith(pair[0])), None)
                    if opening is None:
                        continue
                    prefix, closing_marker = opening
                    content = content[len(prefix):]
            if closing_marker and closing_marker in content:
                content = content.partition(closing_marker)[0]
                closing_marker = ""
            match = HEADER_LINE.fullmatch(content.lstrip("* ").strip())
            if match and (value := match[2].strip()):
                header.setdefault(match[1].lower(), value)
    return header


def search_words(text: str) -> list[str]:
    """Keep meaningful terms, with a bound on FTS query size."""
    words = (word.group().lower() for word in WORD.finditer(text[:16000]))
    return list(islice(dict.fromkeys(word for word in words
                                    if 3 <= len(word) <= 64 and word not in STOP_WORDS), 32))


def _query_groups(text: str) -> list[str]:
    path = Path(__file__).with_name("synonyms.json")
    aliases = json.loads(path.read_text(encoding="utf-8"))
    groups = {}
    for word, alternatives in aliases.items():
        terms = search_words(" ".join([word, *alternatives]))
        for term in terms:
            groups.setdefault(term, set()).update(terms)
    # Only normalized word tokens reach MATCH. Double quotes isolate FTS operators.
    return list(dict.fromkeys(
        "(" + " OR ".join(f'"{term}"*' for term in sorted(groups.get(word, {word}))) + ")"
        for word in search_words(text)
    ))


def _cwd_tags(cwd: Path) -> set[str]:
    ancestors = (cwd, *cwd.parents)
    root = next((folder for folder in ancestors if (folder / ".git").exists()), None)
    if root is None:
        markers = tuple(marker for kind, names in MARKERS.items() if kind != "git" for marker in names)
        root = next((folder for folder in ancestors if any((folder / m).is_file() for m in markers)), cwd)
    folders = ancestors[:ancestors.index(root) + 1]
    project = {root.name.casefold()} - MARKERS.keys()
    return {"any"} | project | {
        kind for kind, markers in MARKERS.items()
        if any((folder / marker).exists() for folder in folders for marker in markers)
    }


class ScriptStore:
    """Keep script contents on disk and index only header metadata."""

    def __init__(self, pool_dir: Path):
        self.pool_dir = pool_dir.resolve()
        self.index = self.pool_dir / "index.db"
        self.changed_names: set[str] = set()

    @contextmanager
    def _index_guard(self):
        # Serialize connections across hook processes so corrupt-file replacement
        # cannot race a connection still using the old file.
        with (self.pool_dir / ".index.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def _transaction(self, action):
        with closing(sqlite3.connect(self.index, timeout=0.05)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA:
                db.execute(statement)
            return action(db)

    def _run(self, operation, action, default):
        started = time.time()
        try:
            if self.pool_dir.is_dir():
                with self._index_guard():
                    try:
                        return self._transaction(action)
                    except sqlite3.DatabaseError as error:
                        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
                        if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                            raise
                        self.index.unlink(missing_ok=True)
                        self.index.with_name("index.db-journal").unlink(missing_ok=True)
                        result = self._transaction(action)
                        log_run("script_pool", {"event": operation, "outcome": "rebuilt_index"}, started)
                        return result
        except (OSError, sqlite3.Error) as error:
            log_run("script_pool", {"event": operation, "outcome": "error",
                                    "error": f"{type(error).__name__}: {error}"[:200]}, started)
        return default

    def _refresh(self, db: sqlite3.Connection) -> set[str]:
        known = {name: (rowid, mtime, size) for rowid, name, mtime, size in
                 db.execute("SELECT rowid, name, mtime, size FROM scripts")}
        changed = set()
        for file in self.pool_dir.iterdir():
            if file.suffix.lower() not in EXTENSIONS or file.is_symlink():
                continue
            try:
                stat = file.stat()
            except FileNotFoundError:
                continue
            if not S_ISREG(stat.st_mode):
                continue
            identity = (stat.st_mtime_ns, stat.st_size)
            previous = known.pop(file.name, None)
            if previous and previous[1:] == identity:
                continue
            try:
                header = read_header(file)
            except FileNotFoundError:
                if previous:
                    known[file.name] = previous
                continue
            rowid, = db.execute(
                """INSERT INTO scripts(name, mtime, size) VALUES (?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET mtime=excluded.mtime, size=excluded.size
                   RETURNING rowid""",
                (file.name, *identity),
            ).fetchone()
            db.execute("DELETE FROM script_text WHERE rowid = ?", (rowid,))
            if all(field in header for field in FIELDS):
                db.execute(
                    "INSERT INTO script_text(rowid, name, purpose, keywords, usage, tags) VALUES (?, ?, ?, ?, ?, ?)",
                    (rowid, file.stem, *(header[field] for field in ("purpose", "keywords", "usage", "tags"))),
                )
            changed.add(file.name)
        for name, (rowid, _, _) in known.items():
            db.execute("DELETE FROM script_text WHERE rowid = ?", (rowid,))
            db.execute("DELETE FROM scripts WHERE rowid = ?", (rowid,))
            changed.add(name)
        return changed

    def refresh(self) -> int:
        self.changed_names = self._run("refresh", self._refresh, set())
        return len(self.changed_names)

    def _matches(self, db, query, limit, *, tags=None, exclude=None, only=None) -> list[Match]:
        matches = []
        for name, purpose, usage, row_tags, rank in db.execute(RANKED, (query,)):
            if name == exclude or (only is not None and name not in only) or (tags is not None and tags.isdisjoint(
                    tag.strip().casefold() for tag in row_tags.split(","))):
                continue
            matches.append(Match(name, purpose, usage, self.pool_dir / name, -rank))
            if len(matches) == limit:
                break
        return matches

    def search(self, text: str, cwd: Path, limit: int = 3) -> list[Match]:
        if limit <= 0 or not self.pool_dir.is_dir() or not (groups := _query_groups(text)):
            return []
        tags = _cwd_tags(cwd.resolve())

        def lookup(db):
            self._refresh(db)
            only = None
            if len(groups) >= 4:  # a long prompt shares one word with almost anything: require two
                hits = Counter(name for group in groups for name, *_ in db.execute(RANKED, (group,)))
                only = {name for name, count in hits.items() if count >= 2}
            return self._matches(db, " OR ".join(groups), limit, tags=tags, only=only)

        return self._run("search", lookup, [])

    def similar(self, name: str, header: dict[str, str]) -> list[Match]:
        """Require two matching term groups for duplicate suggestions. Only the name and the keywords count:
        the purpose sentence shares filler words (list, read, only) with unrelated scripts."""
        groups = _query_groups(f"{Path(name).stem} {header['keywords']}")[:12]
        query = " OR ".join(f"({left} AND {right})" for left, right in combinations(groups, 2))
        if not query:
            return []

        def lookup(db):
            self._refresh(db)
            return self._matches(db, query, 3, exclude=name)

        return self._run("similar", lookup, [])

    def record(self, name: str, ok: bool) -> None:
        def update(db):
            self._refresh(db)
            db.execute(
                "UPDATE scripts SET successes = successes + ?, failures = failures + ? WHERE name = ?",
                (int(ok), int(not ok), name),
            )

        self._run("record", update, None)
