"""Shared functions for the lab-notebook system (hooks and tools/lb.py).

Standard library only. Python >= 3.11 (tomllib) or an installed `tomli`.

Schema note: the entry schema is English (keys `date`, `author`, `discarded`, `corrected`,
`verdict`, `retrospective`; values `open|closed|discarded`, `confirmed|refuted|...`). Files
written under the former German schema are still read: `parse_frontmatter` maps the German
keys and values to the English ones, and `section_content` accepts either heading spelling.
Ledger records (results.tsv, provenance.json, events.jsonl, state.json, trace files) keep their
original German field names and event-kind tokens because those files are append-only; the
English meaning of every field is documented in docs/REFERENCE.md.

Configuration: English section and key names are canonical (`[paths] notebook`, `[protection]
protected`, ...). A configuration written with the former German names (`[pfade] laborbuch`,
`[schutz] geschuetzt`, ...) is mapped on load by `normalize_config`.

Layout: a notebook created by this version uses English directory and file names (`entries/`,
`_templates/`, `summary.qmd`, ...). A notebook with a `_vorlagen/` directory is a legacy
(German) notebook and keeps its names (`eintraege/`, `zusammenfassung.qmd`, ...), see `LB`.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import difflib
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

try:  # Python 3.11+
    import tomllib  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

ENTRY_FILE = "entry.qmd"
REPORT_FILE = "report.qmd"     # frozen copy of a report (lb.py report add), one directory per report
STATUS_VALUES = {"open", "closed", "discarded"}
VERDICT_VALUES = {"", "confirmed", "refuted", "undecided", "not-applicable"}
# Mandatory level-2 headings of an entry: (English prefix, German prefix), in the required order.
# The checker matches by prefix, case-insensitively, and accepts either spelling.
REQUIRED_SECTIONS = [
    ("Why", "Warum"),
    ("Hypothesis", "Hypothese"),
    ("Method", "Methode"),
    ("Result", "Ergebnis"),
    ("Verification", "Verifikation"),
    ("Interpretation", "Interpretation"),
    ("Consequences", "Konsequenzen"),
    ("Failed attempts", "Fehlgeschlagene Versuche"),
    ("Deviations from plan", "Abweichungen vom Plan"),
]
# Full canonical headings (used when a German heading is rewritten to English).
SECTION_HEADINGS = [
    ("Why", "Warum"),
    ("Hypothesis / Expectation", "Hypothese / Erwartung"),
    ("Method", "Methode"),
    ("Result", "Ergebnis"),
    ("Verification", "Verifikation"),
    ("Interpretation", "Interpretation"),
    ("Consequences and next steps", "Konsequenzen und nächste Schritte"),
    ("Failed attempts", "Fehlgeschlagene Versuche"),
    ("Deviations from plan", "Abweichungen vom Plan"),
]
# Frontmatter keys: German -> English (English is canonical; English wins if both are present).
FRONTMATTER_KEY_MAP = {
    "datum": "date",
    "autor": "author",
    "verworfen": "discarded",
    "korrigiert": "corrected",
    "urteil": "verdict",
    "retrospektiv": "retrospective",
}
STATUS_MAP = {"offen": "open", "abgeschlossen": "closed", "verworfen": "discarded"}
AUTHOR_MAP = {"mensch": "human"}
VERDICT_MAP = {"bestaetigt": "confirmed", "widerlegt": "refuted", "unentschieden": "undecided",
               "nicht-anwendbar": "not-applicable"}
# Event kinds (`art` in events.jsonl) keep their German tokens; this gives the English label
# shown to a human next to the token, e.g. "lauf (run)".
EVENT_KIND_LABELS = {
    "schutzverletzung": "protection violation",
    "lauf": "run",
    "code": "code change",
    "abweichung": "deviation",
    "plan-aenderung": "plan change",
    "test": "test",
    "test-wechsel": "test status change",
    "build": "build",
    "build-fehler": "build error",
    "stop-limit": "stop limit",
}
ID_RE = re.compile(r"\b([ER]-\d{4,})\b")

# Configuration: former German section/key names -> English (canonical). Unknown keys pass through.
CONFIG_SECTION_MAP = {"pfade": "paths", "buch": "book", "schutz": "protection", "relevanz": "relevance",
                      "lauf": "run", "pruefung": "check"}
CONFIG_KEY_MAP = {
    "paths": {"laborbuch": "notebook", "archiv": "archive"},
    "book": {"titel": "title", "autor": "author"},
    "protection": {"geschuetzt": "protected", "nur_anhaengen": "append_only"},
    "relevance": {"physik": "code", "kommentar_praefix": "comment_prefixes", "abweichung": "deviation",
                  "test_befehle": "test_commands", "test_fehler_muster": "test_failure_pattern",
                  "build_befehle": "build_commands", "lauf_befehle": "run_commands"},
    "run": {"hypothese_commit_pflicht": "require_committed_hypothesis", "dirty_erlaubt": "allow_dirty",
            "compiler_befehl": "compiler_command", "umgebungsvariablen": "env_vars", "min_frei_gb": "min_free_gb"},
    "check": {"stop_pruefung": "stop_check", "max_stop_blockaden": "max_stop_blocks"},
    "trace": {"max_zeichen": "max_chars", "ohne_antwort": "omit_response",
              "transkripte_archivieren": "archive_transcripts"},
}
CONFIG_VALUE_MAP = {("check", "render"): {"aus": "off"},
                    ("check", "stop_check"): {"immer": "always", "nur-session": "session-only"}}
CONFIG_NAMES = ("labbook.toml", "laborbuch.toml")   # first match in .claude/ wins


def normalize_config(cfg: dict) -> dict:
    """Configuration with English section/key names and values; German names are mapped,
    and if both spellings are present the English one wins."""
    out: dict = {}
    for sec, body in cfg.items():
        en_sec = CONFIG_SECTION_MAP.get(sec, sec)
        if not isinstance(body, dict):
            out.setdefault(en_sec, body)
            continue
        target = out.setdefault(en_sec, {})
        keymap = CONFIG_KEY_MAP.get(en_sec, {})
        for k, v in body.items():
            en_k = keymap.get(k, k)
            if en_k in target and en_k != k:
                continue  # English spelling already present
            target[en_k] = CONFIG_VALUE_MAP.get((en_sec, en_k), {}).get(v, v) if isinstance(v, str) else v
    return out


# --------------------------------------------------------------------------- Compatibility helpers

def normalize_status(value) -> str:
    """Map a German status value to the English one; other values pass through unchanged."""
    s = str(value or "").strip()
    return STATUS_MAP.get(s, s)


def normalize_verdict(value) -> str:
    """Map a German verdict value to the English one; other values pass through unchanged."""
    s = str(value or "").strip()
    return VERDICT_MAP.get(s, s)


def normalize_author(value) -> str:
    """Map a German author value (`mensch`) to the English one; others pass through unchanged."""
    s = str(value or "").strip()
    return AUTHOR_MAP.get(s, s)


def normalize_frontmatter(data: dict) -> dict:
    """Return the frontmatter with English keys and English status/author/verdict values.
    German keys are renamed; if both spellings are present the English one wins."""
    out = dict(data)
    for de, en in FRONTMATTER_KEY_MAP.items():
        if de in out:
            if en not in out:
                out[en] = out[de]
            del out[de]
    if "status" in out:
        out["status"] = normalize_status(out["status"])
    if "author" in out:
        out["author"] = normalize_author(out["author"])
    if "verdict" in out:
        out["verdict"] = normalize_verdict(out["verdict"])
    return out


def section_prefixes(prefix: str) -> tuple[str, ...]:
    """All accepted spellings of a required-section prefix (English and German)."""
    p = prefix.lower()
    for en, de in REQUIRED_SECTIONS:
        if p in (en.lower(), de.lower()):
            return (en, de)
    return (prefix,)


def event_label(kind: str) -> str:
    """Event kind as shown to a human: the ledger token plus an English label, e.g. `lauf (run)`."""
    lab = EVENT_KIND_LABELS.get(kind)
    return f"{kind} ({lab})" if lab and lab != kind else kind


# --------------------------------------------------------------------------- Paths, configuration

def config_path(root: Path) -> Path | None:
    for name in CONFIG_NAMES:
        if (root / ".claude" / name).exists():
            return root / ".claude" / name
    return None


def repo_root(start: Path | None = None) -> Path:
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env and config_path(Path(env)):
        return Path(env).resolve()
    p = (start or Path.cwd()).resolve()
    for cand in [p, *p.parents]:
        if config_path(cand):
            return cand
    raise SystemExit("Lab notebook: .claude/labbook.toml not found (run install.sh first)")


def load_config(root: Path) -> dict:
    with open(config_path(root), "rb") as f:
        return normalize_config(tomllib.load(f))


class LB:
    """Bundles the paths and configuration of one repository.

    `legacy` is true for a notebook created with the former German layout (it has `_vorlagen/`);
    such a notebook keeps its directory and file names so that its history stays valid."""

    def __init__(self, root: Path | None = None):
        self.root = root or repo_root()
        self.config_file = config_path(self.root)
        self.cfg = load_config(self.root)
        self.dir = self.root / self.cfg.get("paths", {}).get("notebook", "labbook")
        self.legacy = (self.dir / "_vorlagen").is_dir()
        L = self.legacy
        self.templates_dir = self.dir / ("_vorlagen" if L else "_templates")
        self.generated_dir = self.dir / ("_generiert" if L else "_generated")
        self.overview_file = self.generated_dir / ("uebersicht.md" if L else "overview.md")
        self.book_dir = "_buch" if L else "_book"          # relative to the notebook, Quarto output-dir
        self.book_profile = "buch" if L else "book"        # Quarto profile -> _quarto-<profile>.yml
        self.conventions = self.dir / ("konventionen.qmd" if L else "conventions.qmd")
        self.summary_name = "zusammenfassung.qmd" if L else "summary.qmd"
        self.state_dir = self.dir / "_state"
        self.trace_dir = self.dir / "_trace"
        self.runs_dir = self.dir / "runs"
        self.entries_dir = self.dir / ("eintraege" if L else "entries")
        self.sessions_dir = self.dir / "sessions"
        self.reports_dir = self.dir / ("berichte" if L else "reports")   # created by the first `report add`
        self.results = self.dir / "results.tsv"
        self.events_file = self.state_dir / "events.jsonl"
        self.error_log = self.state_dir / ("hook-fehler.log" if L else "hook-errors.log")
        self.unresolved_file = self.state_dir / ("UNERLEDIGT.md" if L else "UNRESOLVED.md")
        self.archive_dir = self.root / self.cfg.get("paths", {}).get("archive", ".labbook-archive")
        for d in (self.state_dir, self.trace_dir, self.runs_dir, self.entries_dir, self.sessions_dir):
            d.mkdir(parents=True, exist_ok=True)

    def rel(self, p: str | Path) -> str:
        pp = Path(p)
        if not pp.is_absolute():
            pp = self.root / pp
        try:
            return pp.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return pp.as_posix()


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def today() -> str:
    return dt.date.today().isoformat()


# --------------------------------------------------------------------------- Glob patterns

def glob_to_regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif c == "*":
            out += "[^/]*"
            i += 1
        elif c == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(c)
            i += 1
    return re.compile("^" + out + "$")


def matches_any(rel: str, patterns: list[str]) -> bool:
    return any(glob_to_regex(p).match(rel) for p in patterns)


def literal_prefix(pattern: str) -> str:
    m = re.search(r"[*?\[]", pattern)
    return pattern[: m.start()] if m else pattern


# --------------------------------------------------------------------------- Locks and state

@contextlib.contextmanager
def locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load_state(lb: LB) -> dict:
    p = lb.state_dir / "state.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError:
            pass
    return {}


def save_state(lb: LB, state: dict) -> None:
    p = lb.state_dir / "state.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False))
    tmp.replace(p)


@contextlib.contextmanager
def state_tx(lb: LB):
    with locked(lb.state_dir / "state.json"):
        st = load_state(lb)
        yield st
        save_state(lb, st)


# --------------------------------------------------------------------------- Events

def read_events(lb: LB) -> list[dict]:
    if not lb.events_file.exists():
        return []
    out = []
    for line in lb.events_file.read_text().splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def next_id(existing: list[str], prefix: str) -> str:
    nums = [int(x.split("-")[1]) for x in existing if x.startswith(prefix + "-")]
    return f"{prefix}-{(max(nums) + 1) if nums else 1:04d}"


def add_event(lb: LB, art: str, detail: str, session: str = "", schluessel: str = "",
              dedupe_open: bool = True) -> str | None:
    """Create an event. With dedupe_open no new event is created while an open event with
    the same key exists. Returns the new ID or None. (Record fields `id, zeit, session, art,
    detail, schluessel` are the ledger format and stay as they are.)"""
    with locked(lb.events_file):
        events = read_events(lb)
        if dedupe_open and schluessel:
            refs = referenced_ids(lb)
            for e in events:
                if e.get("schluessel") == schluessel and not is_documented(e, refs):
                    return None
        eid = next_id([e["id"] for e in events], "E")
        rec = {"id": eid, "zeit": now_iso(), "session": session, "art": art,
               "detail": detail, "schluessel": schluessel}
        with open(lb.events_file, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return eid


def is_documented(event: dict, refs: set[str]) -> bool:
    if event["id"] in refs:
        return True
    m = ID_RE.search(event.get("detail", ""))
    return bool(event.get("art") == "lauf" and m and m.group(1) in refs)


def open_events(lb: LB) -> list[dict]:
    refs = referenced_ids(lb)
    return [e for e in read_events(lb) if not is_documented(e, refs)]


# --------------------------------------------------------------------------- Frontmatter (YAML subset)

def _scalar(v: str):
    v = v.strip()
    if v in ("", "~", "null"):
        return ""
    if v == "[]":
        return []
    if v == "{}":
        return {}
    if v.startswith("[") and v.endswith("]"):
        return [_scalar(x) for x in _split_flow(v[1:-1]) if x.strip()]
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    return v


def _split_flow(s: str) -> list[str]:
    parts, cur, q = [], "", None
    for ch in s:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            cur += ch
        elif ch == ",":
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def _strip_comment(line: str) -> str:
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


def parse_frontmatter(text: str) -> tuple[dict, str, bool]:
    """Return (data, body, ok). Supports scalar values, flow lists, block lists and
    one-level block mappings -- enough for the lab-notebook fields. The returned dict uses
    the English schema: German keys and status/author/verdict values are mapped."""
    if not text.startswith("---"):
        return {}, text, False
    lines = text.splitlines()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text, False
    data: dict = {}
    key = None
    for raw in lines[1:end]:
        line = _strip_comment(raw)
        if not line.strip():
            continue
        if not line[0].isspace():
            m = re.match(r"^([A-Za-z0-9_\-]+):\s*(.*)$", line)
            if not m:
                continue
            key, val = m.group(1), m.group(2)
            data[key] = _scalar(val) if val.strip() else None
        elif key is not None:
            s = line.strip()
            if s.startswith("- "):
                if not isinstance(data[key], list):
                    data[key] = []
                data[key].append(_scalar(s[2:]))
            else:
                m = re.match(r"^([^:]+):\s*(.*)$", s)
                if m:
                    if not isinstance(data[key], dict):
                        data[key] = {}
                    data[key][_scalar(m.group(1))] = _scalar(m.group(2))
    for k, v in data.items():
        if v is None:
            data[k] = ""
    return normalize_frontmatter(data), "\n".join(lines[end + 1:]), True


def sections(body: str) -> dict[str, str]:
    out, cur, buf = {}, None, []
    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*(\{.*\})?\s*$", line)
        if m and not line.startswith("###"):
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1).strip(), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def section_content(secs: dict[str, str], prefix: str | tuple[str, ...]) -> str | None:
    """Content of the first section whose heading starts with one of the accepted prefixes.
    `prefix` may be a single string (an English or German required-section prefix resolves to
    both spellings) or a tuple of prefixes."""
    prefixes = prefix if isinstance(prefix, tuple) else section_prefixes(prefix)
    for pre in prefixes:
        for k, v in secs.items():
            if k.lower().startswith(pre.lower()):
                return v
    return None


def is_empty_section(text: str | None) -> bool:
    if text is None:
        return True
    t = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    return t == ""


def qmd_documents(lb: LB) -> list[Path]:
    return sorted([*lb.entries_dir.glob("*/*.qmd"), *lb.sessions_dir.glob("*/*.qmd")])


def template(lb: LB, name: str) -> Path:
    """A template file by its English name; a legacy notebook stores some under German names."""
    legacy_names = {"entry.qmd": "eintrag.qmd", "summary.qmd": "zusammenfassung.qmd"}
    p = lb.templates_dir / name
    if not p.exists() and name in legacy_names:
        p = lb.templates_dir / legacy_names[name]
    return p


def referenced_ids(lb: LB) -> set[str]:
    refs: set[str] = set()
    for p in qmd_documents(lb):
        fm, _, ok = parse_frontmatter(p.read_text(errors="replace"))
        if not ok:
            continue
        for key in ("events", "runs"):
            v = fm.get(key)
            if isinstance(v, list):
                refs.update(str(x) for x in v)
        v = fm.get("discarded")
        if isinstance(v, dict):
            refs.update(str(k) for k, why in v.items() if str(why).strip())
    return refs


# --------------------------------------------------------------------------- Git

def git(lb: LB, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=lb.root, capture_output=True, text=True, check=check)


def _git_ctx(lb: LB, rel: str) -> tuple[Path, str]:
    """Repository and path for a project-relative file: the notebook directory when it is a repository of
    its own (a nested clone ignored by the project), otherwise the project repository. Lets the notebook
    live in a separate repository shared by all code branches and machines (split of 2026-09-22)."""
    book_rel = lb.dir.relative_to(lb.root).as_posix()
    if (lb.dir / ".git").exists() and (rel == book_rel or rel.startswith(book_rel + "/")):
        return lb.dir, ("." if rel == book_rel else rel[len(book_rel) + 1:])
    return lb.root, rel


def git_head_content(lb: LB, rel: str) -> str | None:
    cwd, path = _git_ctx(lb, rel)
    r = subprocess.run(["git", "show", f"HEAD:{path}"], cwd=cwd, capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def git_is_tracked_clean(lb: LB, rel: str) -> bool:
    cwd, path = _git_ctx(lb, rel)
    if subprocess.run(["git", "ls-files", "--error-unmatch", path], cwd=cwd, capture_output=True).returncode != 0:
        return False
    return subprocess.run(["git", "diff", "--quiet", "HEAD", "--", path], cwd=cwd, capture_output=True).returncode == 0


def git_history(lb: LB, rel: str) -> list[tuple[str, str]]:
    """(commit, author time ISO) of every commit that touched the file, oldest first."""
    cwd, path = _git_ctx(lb, rel)
    r = subprocess.run(["git", "log", "--reverse", "--format=%H %aI", "--", path], cwd=cwd,
                       capture_output=True, text=True)
    return [tuple(l.split(" ", 1)) for l in r.stdout.splitlines() if " " in l] if r.returncode == 0 else []


def git_show(lb: LB, rel: str, rev: str) -> str | None:
    cwd, path = _git_ctx(lb, rel)
    r = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=cwd, capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


# --------------------------------------------------------------------------- Entry timestamps

def parse_iso(value) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None


def entry_times(lb: LB, path: Path, fm: dict) -> tuple[str, str, bool]:
    """(opened, closed, from_git) of a document. The frontmatter fields `opened`/`closed` are used when
    present; documents written before these fields existed get the time of their first commit and of
    the first commit in which they were closed (from_git = True)."""
    opened, closed = str(fm.get("opened") or ""), str(fm.get("closed") or "")
    is_closed = normalize_status(fm.get("status")) == "closed"
    from_git = False
    if not opened or (is_closed and not closed):
        rel = lb.rel(path)
        hist = git_history(lb, rel)
        if not opened and hist:
            opened, from_git = hist[0][1], True
        if is_closed and not closed:
            for rev, when in hist:
                old, _, ok = parse_frontmatter(git_show(lb, rel, rev) or "")
                if ok and normalize_status(old.get("status")) == "closed":
                    closed, from_git = when, True
                    break
    return opened, closed, from_git


# --------------------------------------------------------------------------- Normalisation for the relevance check

def normalize_code(text: str, comment_prefixes: list[str]) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line
        for pref in comment_prefixes:
            idx = _comment_index(s, pref)
            if idx is not None:
                s = s[:idx]
        s = re.sub(r"\s+", " ", s).strip()
        if s:
            out.append(s)
    return out


def _comment_index(line: str, pref: str) -> int | None:
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif line.startswith(pref, i):
            return i
    return None


def diff_stat(old: str, new: str) -> tuple[int, int]:
    plus = minus = 0
    for l in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if l.startswith("+") and not l.startswith("+++"):
            plus += 1
        elif l.startswith("-") and not l.startswith("---"):
            minus += 1
    return plus, minus


# --------------------------------------------------------------------------- Trace

def trace_path(lb: LB, session_id: str) -> Path:
    with state_tx(lb) as st:
        mp = st.setdefault("trace_dateien", {})
        if session_id not in mp:
            mp[session_id] = f"{today()}_{session_id[:8] or 'ohne-id'}.jsonl"
        name = mp[session_id]
    return lb.trace_dir / name


def truncate_value(v, limit: int):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    if len(s) <= limit:
        return v
    return {"gekuerzt": s[:limit], "laenge": len(s), "sha256": hashlib.sha256(s.encode()).hexdigest()}


def rotate_trace(lb: LB, session_id: str, p: Path) -> Path:
    """Start the next part file of a session trace: <stem>.jsonl -> <stem>_p2.jsonl -> <stem>_p3.jsonl ...
    GitHub refuses files over 100 MB; a long session's trace crossed that on 2026-10-20 (session 6cd2aea8,
    107 MB) and blocked every push of the notebook. The mapping is updated under the state lock and only if
    it still points at `p`, so concurrent hook processes rotate once."""
    with state_tx(lb) as st:
        mp = st.setdefault("trace_dateien", {})
        if mp.get(session_id) != p.name:
            return lb.trace_dir / mp[session_id]
        m = re.fullmatch(r"(.*?)(?:_p(\d+))?\.jsonl", p.name)
        mp[session_id] = f"{m.group(1)}_p{int(m.group(2) or 1) + 1}.jsonl"
        return lb.trace_dir / mp[session_id]


def append_trace(lb: LB, payload: dict) -> None:
    tcfg = lb.cfg.get("trace", {})
    limit = int(tcfg.get("max_chars", 4000))
    no_resp = payload.get("tool_name") in tcfg.get("omit_response", ["Read", "Grep", "Glob"])
    rec = {"ts": now_iso()}
    for k, v in payload.items():
        if k == "tool_response" and no_resp:
            s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            rec[k] = {"weggelassen": True, "laenge": len(s), "sha256": hashlib.sha256(s.encode()).hexdigest()}
        elif k in ("tool_response", "tool_input", "error", "last_assistant_message"):
            rec[k] = truncate_value(v, limit)
        elif k != "transcript_path":
            rec[k] = v
    sid = payload.get("session_id", "")
    p = trace_path(lb, sid)
    # [trace] rotate_mb (default 50): a session trace larger than this starts a new part file
    rotate_bytes = int(float(tcfg.get("rotate_mb", tcfg.get("rotieren_mb", 50))) * 1e6)
    if p.exists() and p.stat().st_size >= rotate_bytes:
        p = rotate_trace(lb, sid, p)
    with locked(p):
        with open(p, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def archive_transcript(lb: LB, payload: dict) -> Path | None:
    src = payload.get("transcript_path")
    if not src or not Path(src).exists():
        return None
    lb.archive_dir.mkdir(parents=True, exist_ok=True)
    dst = lb.archive_dir / f"{today()}_{payload.get('session_id', 'unbekannt')}.jsonl.gz"
    with open(src, "rb") as fi, gzip.open(dst, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    return dst


# --------------------------------------------------------------------------- Protection

def protected_patterns(lb: LB) -> list[str]:
    return list(lb.cfg.get("protection", {}).get("protected", []))


def append_only_patterns(lb: LB) -> list[str]:
    return list(lb.cfg.get("protection", {}).get("append_only", []))


def expand_patterns(lb: LB, patterns: list[str]) -> list[str]:
    found = []
    for pat in patterns:
        rx = glob_to_regex(pat)
        base = lb.root / (literal_prefix(pat).rsplit("/", 1)[0] if "/" in literal_prefix(pat) else "")
        if not base.exists():
            continue
        cands = [base] if base.is_file() else base.rglob("*")
        for p in cands:
            if p.is_file() and not p.name.endswith(".lock"):
                rel = p.relative_to(lb.root).as_posix()
                if rx.match(rel):
                    found.append(rel)
    return sorted(set(found))


def manifest_path(lb: LB) -> Path:
    """The manifest sits next to the configuration: labbook.sha256 or (legacy) laborbuch.sha256."""
    return lb.config_file.with_suffix(".sha256")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(lb: LB) -> int:
    ao = append_only_patterns(lb)
    files = [f for f in expand_patterns(lb, protected_patterns(lb)) if not matches_any(f, ao)
             and f != manifest_path(lb).relative_to(lb.root).as_posix()
             and "__pycache__" not in f]          # bytecode differs by Python version between machines
    manifest_path(lb).write_text("".join(f"{sha256_file(lb.root / f)}  {f}\n" for f in files))
    return len(files)


def verify_manifest(lb: LB) -> list[str]:
    mp = manifest_path(lb)
    if not mp.exists():
        return ["Protection manifest missing (human: `python3 tools/lb.py protect`)."]
    probs = []
    listed = set()
    for line in mp.read_text().splitlines():
        if not line.strip():
            continue
        h, rel = line.split("  ", 1)
        listed.add(rel)
        p = lb.root / rel
        if not p.exists():
            probs.append(f"Protected file missing: {rel}")
        elif sha256_file(p) != h:
            probs.append(f"Protected file modified: {rel}")
    return probs


def verify_append_only(lb: LB) -> list[str]:
    probs = []
    for rel in expand_patterns(lb, append_only_patterns(lb)):
        head = git_head_content(lb, rel)
        if head is None:
            continue
        cur = (lb.root / rel).read_text(errors="replace")
        if not cur.startswith(head):
            probs.append(f"Append-only file modified after the fact (not just extended): {rel}")
    return probs


def canonical_document(text: str) -> str:
    """Document text with the schema surface rewritten to English: German frontmatter keys and
    status/author/verdict values, and the German mandatory `## ` headings (a trailing `{#...}`
    label is kept). Everything else is returned byte for byte. Used so that a closed entry that
    was only migrated from the German schema to the English one compares as unchanged."""
    if not text.startswith("---"):
        return text
    lines = text.splitlines(keepends=True)
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return text
    value_maps = {"status": STATUS_MAP, "author": AUTHOR_MAP, "verdict": VERDICT_MAP}
    for i in range(1, end):
        m = re.match(r"^([A-Za-z0-9_\-]+):(\s*)(.*?)(\s*)$", lines[i].rstrip("\r\n"))
        if not m:
            continue
        key = FRONTMATTER_KEY_MAP.get(m.group(1), m.group(1))
        val = value_maps.get(key, {}).get(m.group(3).strip('"\''), m.group(3))
        nl = lines[i][len(lines[i].rstrip("\r\n")):]
        lines[i] = f"{key}:{m.group(2)}{val}{m.group(4)}{nl}"
    for i in range(end + 1, len(lines)):
        m = re.match(r"^(##\s+)(.+?)(\s*\{.*\})?\s*$", lines[i].rstrip("\r\n"))
        if not m or lines[i].startswith("###"):
            continue
        for en, de in SECTION_HEADINGS:
            if m.group(2) == de:
                nl = lines[i][len(lines[i].rstrip("\r\n")):]
                lines[i] = f"{m.group(1)}{en}{m.group(3) or ''}{nl}"
                break
    return "".join(lines)


def verify_closed_entries(lb: LB) -> list[str]:
    """A document whose HEAD version is closed (status `closed`, or `abgeschlossen` under the
    former schema) must not change in the working copy. Both versions are compared after
    `canonical_document`, so a pure schema migration of a closed entry is not a violation."""
    probs = []
    for p in qmd_documents(lb):
        rel = lb.rel(p)
        head = git_head_content(lb, rel)
        if head is None:
            continue
        fm, _, ok = parse_frontmatter(head)
        if not ok or normalize_status(fm.get("status")) != "closed":
            continue
        strip = lambda t: "\n".join(l for l in canonical_document(t).splitlines()
                                    if not l.startswith("reviewed_by:"))
        if strip(head) != strip(p.read_text(errors="replace")):
            probs.append(f"Closed document modified: {rel} (correct it in a new entry with `corrected:`)")
    return probs


# --------------------------------------------------------------------------- Lint rules for entry text

FIG_EXT_RE = re.compile(r"!\[[^\]]*\]\(\s*(fig/[^)\s]*\.(?:pdf|png|svg|jpg))(?:\s+[^)]*)?\)", re.I)
FIG_EXT_OPTOUT = "lint: allow-extension"
TEX_SWITCH_RE = re.compile(r"\\(?:rm|bf|it|sl|sc|tt)(?![A-Za-z@])")
_MATH_RE = re.compile(r"\$\$(.+?)\$\$|\\\[(.+?)\\\]|\\\((.+?)\\\)"
                      r"|(?<![\\$])\$(?![\s$])((?:[^$\\\n]|\\.)+?)(?<![\s\\])\$(?!\d)", re.S)


def lint_figure_extensions(body: str) -> list[str]:
    """Targets of `![..](fig/x.ext)` with an explicit image extension (not in code, no opt-out comment on the line)."""
    out = []
    in_fence = False
    for line in body.splitlines():
        if re.match(r"\s*(```|~~~)", line):
            in_fence = not in_fence
            continue
        if in_fence or FIG_EXT_OPTOUT in line:
            continue
        line = re.sub(r"`[^`\n]*`", "", line)
        out += [m.group(1) for m in FIG_EXT_RE.finditer(line)]
    return out


def lint_tex_switches(body: str) -> list[str]:
    """Undefined two-letter font switches (\\rm \\bf \\it \\sl \\sc \\tt) in inline/display math and in raw LaTeX
    blocks; ordinary code blocks, inline code and HTML comments are ignored."""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    regions: list[str] = []
    kept: list[str] = []
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"\s*(```+|~~~+)\s*(\{=latex\}|\{=tex\})?", lines[i])
        if m:
            fence, raw = m.group(1), m.group(2)
            i += 1
            block = []
            while i < len(lines) and not lines[i].strip().startswith(fence):
                block.append(lines[i])
                i += 1
            if raw:
                regions.append("\n".join(block))
        else:
            kept.append(lines[i])
        i += 1
    text = re.sub(r"`[^`\n]*`", "", "\n".join(kept))
    for m in _MATH_RE.finditer(text):
        regions.append(next(g for g in m.groups() if g is not None))
    found = []
    for r in regions:
        found += TEX_SWITCH_RE.findall(r)
    return sorted(set(found))


def lint_entry_text(rel: str, body: str) -> list[str]:
    probs = [f"{rel}: figure reference carries an explicit extension ({t}); write fig/<name> without extension so "
             f"Quarto picks png for HTML and pdf for PDF (default-image-extension). "
             f"Genuine PDF-only embeds: add `<!-- {FIG_EXT_OPTOUT} -->` on the same line."
             for t in lint_figure_extensions(body)]
    probs += [f"{rel}: TeX font switch {t} in math is undefined in the notebook LaTeX class (xelatex/scrartcl with "
              f"unicode-math?): use \\mathrm{{…}}, \\mathbf{{…}}, \\mathit{{…}}." for t in lint_tex_switches(body)]
    return probs


def lint_applies(lb: "LB", entry_id: str) -> bool:
    """Grandfathering: with `[check] lint_since = "YYYY-MM-DD"` (or `lb.py check --since DATE`) the lint rules
    only apply to entries whose directory name starts with a date >= that date."""
    since = str(lb.cfg.get("check", {}).get("lint_since", "") or "")
    return not since or entry_id[:10] >= since


# --------------------------------------------------------------------------- Errata
# errata.tsv: append-only ledger of statements in (usually closed) documents that later turned out to be wrong,
# overstated, unsupported or superseded. A closed document is never edited; the erratum is shown wherever the
# document is read (book banner, read hook, citation check). A status change is a new row with the same id.

ERRATA_HEADER = ["time", "erratum", "entry", "statement", "kind", "correction", "evidence", "status", "by"]
ERRATA_KINDS = ("wrong", "overstated", "unsupported", "superseded")
ERRATA_STATUS = ("open", "confirmed", "withdrawn")


def errata_file(lb: LB) -> Path:
    return lb.dir / "errata.tsv"


def read_errata(lb: LB) -> dict[str, dict]:
    """Current state of every erratum: the first row gives the content; a later row with the same id is a status
    change and sets only `status`, `by` and `status_note` (its `evidence` column carries the reason of the
    confirmation or withdrawal; it never replaces the evidence of the erratum itself)."""
    p = errata_file(lb)
    out: dict[str, dict] = {}
    if not p.exists():
        return out
    lines = p.read_text(errors="replace").splitlines()
    if not lines:
        return out
    head = lines[0].split("\t")
    for ln in lines[1:]:
        if not ln.strip():
            continue
        row = dict(zip(head, ln.split("\t")))
        eid = row.get("erratum", "")
        if not eid:
            continue
        if eid in out:
            for k in ("status", "by"):
                if row.get(k):
                    out[eid][k] = row[k]
            if row.get("evidence"):
                out[eid]["status_note"] = row["evidence"]
        else:
            out[eid] = row
    return out


def errata_for_entry(lb: LB, entry_id: str) -> list[dict]:
    return [r for r in read_errata(lb).values()
            if r.get("entry") == entry_id and r.get("status") != "withdrawn"]


def errata_notice(lb: LB, entry_id: str) -> str:
    """Plain-text notice for an entry with errata ('' if none)."""
    rows = errata_for_entry(lb, entry_id)
    if not rows:
        return ""
    parts = [f"{r['erratum']} [{r.get('status', 'open')}, {r.get('kind', '')}] "
             f"\"{r.get('statement', '')}\" -> see {r.get('correction', '') or 'no correction yet'}"
             f" (evidence: {r.get('evidence', '')}"
             + (f"; {r.get('status', '')} by {r.get('by', '')}: {r['status_note']}" if r.get("status_note") else "")
             + ")"
             for r in sorted(rows, key=lambda r: r["erratum"])]
    return (f"ERRATA for {entry_id}: this document contains statements that were later found to be wrong or "
            f"overstated. Read them together with the correction: " + "; ".join(parts))


def run_entry(lb: LB, rid: str) -> str:
    """Entry id a run belongs to (from its provenance), '' if unknown."""
    pv = lb.runs_dir / rid / "provenance.json"
    try:
        d = json.loads(pv.read_text())
    except (OSError, ValueError):
        return ""
    return str(d.get("entry") or d.get("eintrag") or "")


def report_documents(lb: LB) -> list[Path]:
    """The frozen report copies of the notebook (`lb.py report add`), oldest first."""
    return sorted(lb.reports_dir.glob(f"*/{REPORT_FILE}")) if lb.reports_dir.is_dir() else []


def reports_for_entry(lb: LB, entry_id: str) -> list[tuple[str, str]]:
    """(report id, title) of every report that names the entry in its `entries` list."""
    out = []
    for p in report_documents(lb):
        fm, _, ok = parse_frontmatter(p.read_text(errors="replace"))
        if ok and entry_id in (fm.get("entries") or []):
            out.append((p.parent.name, str(fm.get("title") or p.parent.name)))
    return out


def verify_reports(lb: LB) -> list[str]:
    """Reports are frozen copies: a committed report must not change in the working copy (a later version is added
    as a new report with `replaces`), and the entries and the report it names must exist. Reports are not rendered
    or linted by the check (they are not written under the entry rules); they appear in the book only."""
    probs = []
    ids = {p.parent.name for p in report_documents(lb)}
    for p in report_documents(lb):
        rel = lb.rel(p)
        text = p.read_text(errors="replace")
        fm, _, ok = parse_frontmatter(text)
        if not ok:
            probs.append(f"{rel}: frontmatter missing or not terminated (---).")
            continue
        head = git_head_content(lb, rel)
        if head is not None and head != text:
            probs.append(f"Report modified: {rel} (reports are frozen; add the new version with "
                         f"`lb.py report add --replaces {p.parent.name}`)")
        for e in fm.get("entries") or []:
            if not (lb.entries_dir / str(e)).is_dir():
                probs.append(f"{rel}: entry `{e}` named in `entries` does not exist.")
        rep = str(fm.get("replaces") or "")
        if rep and rep not in ids:
            probs.append(f"{rel}: report `{rep}` named in `replaces` does not exist.")
    return probs


def verify_errata(lb: LB) -> list[str]:
    """(1) every erratum names an existing entry; (2) a closed correction entry (`corrected: X`) has an erratum
    on X that names it as the correction; (3) an open document that cites a result of a run whose entry carries
    an erratum must mention the erratum id (so a corrected number does not travel on silently)."""
    probs: list[str] = []
    er = read_errata(lb)
    for r in er.values():
        if r.get("status") == "withdrawn":
            continue
        if not (lb.entries_dir / r.get("entry", "")).is_dir():
            probs.append(f"errata.tsv: {r['erratum']} names unknown entry {r.get('entry')!r}.")
    for p in qmd_documents(lb):
        fm, body, ok = parse_frontmatter(p.read_text(errors="replace"))
        if not ok:
            continue
        me = p.parent.name
        target = str(fm.get("corrected") or "").strip()
        status = normalize_status(fm.get("status"))
        if target and status == "closed":
            if not any(r.get("entry") == target and r.get("correction") == me and r.get("status") != "withdrawn"
                       for r in er.values()):
                probs.append(f"{lb.rel(p)}: corrects {target} but errata.tsv has no erratum on {target} naming "
                             f"{me} as correction (lb.py erratum add --entry {target} --correction {me} ...).")
        if status == "closed":
            continue
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
        for rid in set(re.findall(r"\{\{<\s*(?:result|ergebnis)\s+(R-\d+)", body)):
            src = run_entry(lb, rid)
            if not src or src == me:
                continue
            for r in errata_for_entry(lb, src):
                if r["erratum"] not in body:
                    probs.append(f"{lb.rel(p)}: cites {rid} of entry {src}, which carries erratum {r['erratum']} "
                                 f"({r.get('kind', '')}: \"{r.get('statement', '')[:80]}\"); mention {r['erratum']} "
                                 f"in the text or cite the corrected value.")
    return probs


# --------------------------------------------------------------------------- Checking entries

def check_document(lb: LB, path: Path, all_labels: dict[str, str]) -> list[str]:
    rel = lb.rel(path)
    text = path.read_text(errors="replace")
    fm, body, ok = parse_frontmatter(text)
    probs: list[str] = []
    if not ok:
        return [f"{rel}: frontmatter missing or not terminated (---)."]
    is_entry = path.name == ENTRY_FILE and path.parent.parent == lb.entries_dir
    if not fm.get("title"):
        probs.append(f"{rel}: field `title` missing.")
    status = normalize_status(fm.get("status", ""))
    if status not in STATUS_VALUES:
        probs.append(f"{rel}: `status` must be open|closed|discarded (is: {status!r}).")
    if is_entry:
        if fm.get("id") != path.parent.name:
            probs.append(f"{rel}: `id` ({fm.get('id')!r}) must equal the directory name.")
        verdict = normalize_verdict(fm.get("verdict", ""))
        if verdict not in VERDICT_VALUES:
            probs.append(f"{rel}: `verdict` invalid ({fm.get('verdict')!r}).")
        secs = sections(body)
        for name, name_de in REQUIRED_SECTIONS:
            content = section_content(secs, (name, name_de))
            if content is None:
                probs.append(f"{rel}: section `## {name}` missing.")
            elif status == "closed" and is_empty_section(content):
                probs.append(f"{rel}: section `## {name}` is empty (mandatory for a closed entry; use 'none' if so).")
        if status == "closed" and not verdict:
            probs.append(f"{rel}: a closed entry needs a `verdict`.")
        # timestamps (entries created since 0.2 carry `opened`; older ones get their times from git)
        if "opened" in fm:
            t_open = parse_iso(fm.get("opened"))
            if t_open is None:
                probs.append(f"{rel}: `opened` is not an ISO timestamp ({fm.get('opened')!r}).")
            if status == "closed":
                t_close = parse_iso(fm.get("closed"))
                if t_close is None:
                    probs.append(f"{rel}: a closed entry needs a `closed` timestamp "
                                 f"(close it with `lb.py close {path.parent.name}`).")
                elif t_open is not None and (t_close.tzinfo is None) == (t_open.tzinfo is None) and t_close < t_open:
                    probs.append(f"{rel}: `closed` lies before `opened`.")
    for key in ("runs",):
        for rid in fm.get(key) or []:
            if not (lb.runs_dir / str(rid) / "provenance.json").exists():
                probs.append(f"{rel}: run {rid} has no provenance.json.")
    v = fm.get("discarded")
    if isinstance(v, dict):
        for k, why in v.items():
            if not str(why).strip():
                probs.append(f"{rel}: `discarded: {k}` without a reason.")
    if is_entry and lint_applies(lb, path.parent.name):
        probs.extend(lint_entry_text(rel, body))
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    for rid in set(re.findall(r"\{\{<\s*(?:prov|run-param|result|lauf-param|ergebnis)\s+(R-\d+)", body)):
        if not (lb.runs_dir / rid / "provenance.json").exists():
            probs.append(f"{rel}: shortcode refers to unknown run {rid}.")
    for m in re.finditer(r"!\[[^\]]*\]\(([^)\s]+)\)", body):
        target = m.group(1)
        if re.match(r"^[a-z]+://", target):
            continue
        base = path.parent / target
        if not (base.exists() or base.with_suffix(".pdf").exists() or base.with_suffix(".png").exists()):
            probs.append(f"{rel}: figure missing: {target}")
        elif not (base.suffix or (base.with_suffix(".pdf").exists() and base.with_suffix(".png").exists())):
            probs.append(f"{rel}: figure {target} needs .pdf and .png (for PDF and HTML).")
    for lab in re.findall(r"\{#((?:fig|eq|tbl|sec)-[A-Za-z0-9_\-]+)", body):
        if lab in all_labels and all_labels[lab] != rel:
            probs.append(f"{rel}: label `{lab}` duplicated (also in {all_labels[lab]}); prefix it with the entry slug.")
        all_labels.setdefault(lab, rel)
    return probs


def render_check(lb: LB, path: Path, fmt: str) -> str | None:
    if fmt == "off":
        return None
    out = path.with_suffix("." + ("pdf" if fmt == "pdf" else "html"))
    if out.exists():
        out.unlink()
    r = subprocess.run(["quarto", "render", str(path), "--to", fmt, "--quiet"], cwd=lb.dir,
                       capture_output=True, text=True, timeout=600)
    if r.returncode == 0 and out.exists():
        return None
    msg = ""
    log = path.with_suffix(".log")
    if log.exists():
        errs = [l for l in log.read_text(errors="replace").splitlines() if l.startswith("!")]
        msg = " | ".join(errs[:3])
    if not msg:
        msg = (r.stderr or r.stdout).strip().splitlines()[-3:] if (r.stderr or r.stdout) else ["unknown error"]
        msg = " | ".join(msg)
    return f"{lb.rel(path)}: rendering to {fmt} failed: {msg}"


def render_key(lb: LB, path: Path, fmt: str) -> str:
    """Content key of a rendered document (render cache, 2026-10-21): SHA-256 over everything that reaches the
    output — the document text, the files it references (figures incl. their .pdf/.png twins, data files), the
    ledger rows of the runs it cites, the shortcode filter, the Quarto configuration, the output format and the
    Quarto version. Replaces the mtime key: a `git pull` or a frontmatter edit that leaves the content unchanged no
    longer forces a re-render, while a changed figure or ledger row does."""
    h = hashlib.sha256()

    def add(tag: str, data: bytes) -> None:
        h.update(tag.encode()); h.update(b"\0"); h.update(data); h.update(b"\0")

    text = path.read_text(errors="replace")
    add("doc", text.encode())
    add("fmt", fmt.encode())
    body = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    refs: set[Path] = set()
    for m in re.finditer(r"!\[[^\]]*\]\(([^)\s]+)\)", body):
        t = m.group(1)
        if re.match(r"^[a-z]+://", t):
            continue
        base = path.parent / t
        refs.update([base, base.with_suffix(".pdf"), base.with_suffix(".png")])
    for m in re.finditer(r"\{\{<\s*include\s+([^\s>]+)", body):
        refs.add(path.parent / m.group(1))
    for f in sorted(refs):
        if f.is_file():
            add("ref:" + f.name, f.read_bytes())
    runs = set(re.findall(r"\{\{<\s*(?:prov|run-param|result|lauf-param|ergebnis)\s+(R-\d+)", body))
    if runs and lb.results.exists():
        for line in lb.results.read_text(errors="replace").splitlines():
            f = line.split("\t")
            if len(f) > 1 and f[1] in runs:
                add("ledger", line.encode())
        for rid in sorted(runs):
            prov = lb.runs_dir / rid / "provenance.json"
            if prov.exists():
                add("prov:" + rid, prov.read_bytes())
    for extra in sorted([*lb.dir.glob("_extensions/*/*.lua"), *lb.dir.glob("_extensions/*/_extension.yml"),
                         lb.dir / "_quarto.yml"]):
        if extra.is_file():
            add("cfg:" + lb.rel(extra), extra.read_bytes())
    add("quarto", (shutil.which("quarto") or "") .encode() + b":" + _quarto_version().encode())
    return h.hexdigest()


_QUARTO_VERSION: str | None = None


def _quarto_version() -> str:
    global _QUARTO_VERSION
    if _QUARTO_VERSION is None:
        try:
            r = subprocess.run(["quarto", "--version"], capture_output=True, text=True, timeout=30)
            _QUARTO_VERSION = (r.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            _QUARTO_VERSION = "unknown"
    return _QUARTO_VERSION


def full_check(lb: LB, only_changed: bool = True, render: bool = True) -> list[str]:
    """All checks. only_changed: only documents whose render key changed since the last successful check are
    checked for content and by rendering (render cache: the key covers the text, referenced files, cited ledger
    rows, filter, configuration and Quarto version; a touched but unchanged file is not re-rendered)."""
    probs: list[str] = []
    st = load_state(lb)
    last_ok = st.get("pruefung_ok", {})
    labels: dict[str, str] = {}
    fmt = lb.cfg.get("check", {}).get("render", "pdf")
    passed = {}
    for p in qmd_documents(lb):
        rel = lb.rel(p)
        key = render_key(lb, p, fmt)
        out = p.with_suffix("." + ("pdf" if fmt == "pdf" else "html"))
        changed = last_ok.get(rel) != key or (fmt != "off" and not out.exists())
        doc_probs = check_document(lb, p, labels)
        if doc_probs:
            if changed or not only_changed:
                probs.extend(doc_probs)
            continue
        if render and (changed or not only_changed):
            err = render_check(lb, p, fmt)
            if err:
                probs.append(err)
                continue
        passed[rel] = key
    for e in open_events(lb):
        probs.append(f"Event {e['id']} ({event_label(e['art'])}: {e['detail']}) is not documented.")
    probs.extend(verify_manifest(lb))
    probs.extend(verify_append_only(lb))
    probs.extend(verify_closed_entries(lb))
    probs.extend(verify_errata(lb))
    probs.extend(verify_reports(lb))
    with state_tx(lb) as st2:
        st2.setdefault("pruefung_ok", {}).update(passed)
    return probs
