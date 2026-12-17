"""Agent contracts and read-only session stores. All roots come from the caller."""
import glob
import json
import os
import re
from typing import NamedTuple, Optional, Protocol, Union


class Session(NamedTuple):
    kind: str
    sid: str


class Pane(NamedTuple):
    block: str
    shell: Union[int, str]
    generation: str = ''


class Execution(NamedTuple):
    pane: Pane
    pid: int
    cwd: Optional[str]


class Candidate(NamedTuple):
    execution: Execution
    process: str  # terminal and process start from ps
    snapshot: str  # digest of the shell's execution identities


class Pending(NamedTuple):
    session: Session
    started: int
    candidates: tuple[Candidate, ...]
    direct: bool = False  # only the original hook can confirm a single client immediately


class SessionResolver(Protocol):
    def __call__(self, session: Session, cwd: Optional[str]) -> Optional[Union[Execution, Pending]]: ...


class SessionLookup(Protocol):
    def __call__(self, sid: str) -> Optional[bool]:
        """True for present, False for missing, None for unavailable or inconclusive."""
        ...


class Activity(NamedTuple):
    writers: set[int]
    resuming: set[int]  # argv can be stale after switching sessions


class RunningDetector(Protocol):
    def __call__(self, sid: str) -> Activity: ...


class Agent(NamedTuple):
    name: str
    short: str
    native: tuple[str, ...]
    flags: tuple[str, ...]
    resolve: SessionResolver
    lookup: SessionLookup
    detect: Optional[RunningDetector] = None
    launcher: bool = False
    check_before_launch: bool = False


def read_fields(path, keys):
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: d.get(k) for k in keys} if isinstance(d, dict) else {}


def claude_transcripts(root, sid):
    return glob.glob(os.path.join(glob.escape(root), 'projects', '*', glob.escape(sid) + '.jsonl'))


def latest_file(paths):
    def mtime(p):
        try:
            return os.stat(p).st_mtime
        except OSError:
            return -1
    return max(paths, key=mtime, default=None)


def claude_cwd(root, sid):
    """Where a Claude session is now, or None. `/cd` (Claude Code 2.1.169+) moves the
    transcript to the new project and changes the session's directory, so the launch dir rxr
    recorded can be stale. Read from the tail of the newest transcript: the target of the last
    `relocated` record, else the last cwd whose project is the transcript's (not a
    subdirectory a command cd'ed into). Only a directory that exists counts."""
    path = latest_file(claude_transcripts(root, sid))
    if not path:
        return None
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 65536))
            tail = f.read().decode('utf-8', 'replace').split('\n')
    except OSError:
        return None
    project = os.path.basename(os.path.dirname(path))
    moved, same = [], []
    for line in tail:
        try:
            d = json.loads(line)
        except ValueError:
            continue  # also the first, cut line of the tail
        if not isinstance(d, dict):
            continue
        if d.get('type') == 'relocated' and isinstance(d.get('relocatedCwd'), str):
            moved.append(d['relocatedCwd'])
        cwd = d.get('cwd')
        if isinstance(cwd, str) and re.sub(r'[^A-Za-z0-9]', '-', cwd) == project:
            same.append(cwd)
    for x in moved[-1:] + same[-1:]:
        if x.startswith('/') and os.path.isdir(x):
            return x
    return None


def pi_files(root, sid):
    """Pi's session files of sid: <sessions>/--<cwd>--/<time>_<sid>.jsonl, or flat in a
    session directory chosen by PI_CODING_AGENT_SESSION_DIR or the sessionDir setting."""
    roots = [os.path.join(root, 'sessions')]
    for d in (os.environ.get('PI_CODING_AGENT_SESSION_DIR'),
              read_fields(os.path.join(root, 'settings.json'), ('sessionDir',)).get('sessionDir')):
        if isinstance(d, str) and d[:1] in ('/', '~'):
            roots.append(os.path.expanduser(d))
    name = '*_%s.jsonl' % glob.escape(sid)
    return [p for r in roots for p in glob.glob(os.path.join(glob.escape(r), name))
            + glob.glob(os.path.join(glob.escape(r), '*', name))]


def opencode_dbs(root):
    """opencode's databases: $OPENCODE_DB, else opencode.db and the per-channel
    opencode-<channel>.db of its data directory (opencode 1.x and 2.x)."""
    db = os.environ.get('OPENCODE_DB', '')
    if db == ':memory:':
        return []  # no session survives the process
    if db:
        return [db if db.startswith('/') else os.path.join(root, db)]
    return glob.glob(os.path.join(glob.escape(root), 'opencode*.db'))


def opencode_has(root, sid):
    """Two exact read-only queries per database: which of session_v2 (opencode 2.x) and
    session (1.x) exist, then whether the session's row is in session_v2 when there, else in
    session. Nothing else is read. False without any database, None when none of them can be
    read."""
    import sqlite3
    from urllib.parse import quote
    answers = []
    for db in opencode_dbs(root):
        if not os.path.isfile(db):
            continue
        try:
            con = sqlite3.connect('file:%s?mode=ro' % quote(db, safe='/'), uri=True, timeout=1)
            try:
                tables = {r[0] for r in con.execute(
                    "select name from sqlite_master where type = 'table' and name in ('session_v2', 'session')"
                )}
                table = 'session_v2' if 'session_v2' in tables else ('session' if 'session' in tables else None)
                if table is None:
                    answers.append(None)
                else:
                    answers.append(con.execute('select 1 from %s where id = ?' % table, (sid,)).fetchone() is not None)
            finally:
                con.close()
        except sqlite3.Error:
            answers.append(None)
    if True in answers:
        return True
    return False if False in answers or not answers else None


def codex_files(home, sid):
    base = os.path.join(glob.escape(home), '.codex')
    pat = 'rollout-*-%s.jsonl' % glob.escape(sid)
    files = glob.glob(os.path.join(base, 'sessions', '*', '*', '*', pat))
    files += glob.glob(os.path.join(base, 'archived_sessions', pat))
    lock = os.path.join(home, '.codex', 'thread-writer-locks', sid + '.lock')
    return files + ([lock] if os.path.exists(lock) else [])
