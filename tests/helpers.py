"""Sandbox for the tests: a throwaway HOME / XDG tree and a clean environment.

Nothing here reads or writes the real HOME. Every subprocess gets an environment built
from scratch (no inherited HOME, ZDOTDIR, XDG_*, LANG, TMUX, ...), with a fake `rex` first
on PATH so the real Rex server is never asked anything.

The test process itself runs with an environment cut down to PATH and TMPDIR, and a HOME of
its own that does not exist (NOWHERE), so that nothing of the developer's (HOME, XDG_*,
CLAUDE_CONFIG_DIR, COPILOT_HOME, PI_CODING_AGENT_*, OPENCODE_*, REX_BLOCK, TMUX, LANG, ...)
reaches rxr-core loaded in-process (load_core) either.

Every Python subprocess runs the Python running the tests (`make test PYTHON=...`), never
whatever `python3` the PATH has: rxr-core and rxr.zsh run from a copy in the sandbox with
rxr-core pinned to it the way install.py pins it, install.py runs under it.
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(REPO, 'src', 'rxr-core')
INSTALL = os.path.join(REPO, 'install.py')
REAL_HOME = os.path.expanduser('~')
TIME_RE = re.compile(r'\b\d\d-\d\d \d\d:\d\d:\d\d\b')
ANSI = re.compile(r'\033\[[0-9;]*m')

# obviously fake ids: first 8 characters differ so the short forms differ too
SID_A = 'a1000000-0000-4000-8000-000000000001'
SID_B = 'b2000000-0000-4000-8000-000000000002'
SID_C = 'c3000000-0000-4000-8000-000000000003'
BLOCK_A = 'block:rxrtest-aaaaaaaa'
BLOCK_B = 'block:rxrtest-bbbbbbbb'
DEAD = 4000000  # above any macOS / Linux pid_max: never alive

FAKE_REX_FAIL = '#!/bin/sh\nexit 1\n'
_KEEP = ('PATH', 'TMPDIR')
_nowhere = os.path.realpath(tempfile.mkdtemp(prefix='rxr-test-nowhere-', dir='/tmp'))
atexit.register(shutil.rmtree, _nowhere, True)
NOWHERE = os.path.join(_nowhere, 'home')  # never created: whatever reads it finds nothing
_env = {k: os.environ[k] for k in _KEEP if k in os.environ}
os.environ.clear()
os.environ.update(_env, HOME=NOWHERE, TZ='UTC')  # TZ: expected times are computed in this process
time.tzset()


_install = None


def stand_in(path, seconds=30):
    """argv of a process that runs as `path` (an agent's name) and just waits. A link to zsh,
    not to sleep: a multi-call coreutils (uutils on Ubuntu 25.10+) picks its applet by argv[0]
    and exits at once as `claude` or `codex`. zselect waits without a child to leave behind."""
    os.symlink('/bin/zsh', path)
    return [path, '-fc', 'zmodload zsh/zselect && zselect -t %d' % (seconds * 100)]


def load_install():
    """Import install.py as a module (rendered() is how it pins rxr-core), without bytecode."""
    global _install
    if _install is None:
        import importlib.machinery
        import importlib.util
        sys.dont_write_bytecode = True
        loader = importlib.machinery.SourceFileLoader('rxr_install', INSTALL)
        _install = importlib.util.module_from_spec(importlib.util.spec_from_loader('rxr_install', loader))
        loader.exec_module(_install)
    return _install


def load_core(sb=None):
    """Import src/rxr-core as a module, without bytecode. Its paths (HOME, STATE, CLAUDE,
    COPILOT, PI, OPENCODE, ...) come from the sandbox sb's environment, or from NOWHERE."""
    import importlib.machinery
    import importlib.util
    from unittest import mock
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader('rxr_core', CORE)
    spec = importlib.util.spec_from_loader('rxr_core', loader)
    mod = importlib.util.module_from_spec(spec)
    env = dict(sb.env) if sb else {'HOME': NOWHERE, 'PATH': os.environ.get('PATH', ''), 'TZ': 'UTC'}
    with mock.patch.dict(os.environ, env, clear=True):
        loader.exec_module(mod)
    mod.ZH = False  # whatever the language of the test run: expected strings are English
    return mod


class Sandbox:
    def __init__(self, xdg=True, lang='en_US.UTF-8'):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix='rxr-test-', dir='/tmp'))
        self.home = os.path.join(self.root, 'home')
        self.bin = os.path.join(self.root, 'bin')
        os.makedirs(self.home)
        os.makedirs(self.bin)
        assert not self.home.startswith(REAL_HOME + '/') and self.home != REAL_HOME
        self.env = {
            'HOME': self.home,
            'PATH': self.bin + ':/usr/bin:/bin:/usr/sbin:/sbin',
            'TZ': 'UTC',
            'SHELL': '/bin/zsh',
            'TMPDIR': self.root + '/',
            'TERM': 'xterm-256color',
            'LANG': lang,
            'NO_COLOR': '1',
        }
        if xdg:
            self.env['XDG_DATA_HOME'] = os.path.join(self.root, 'xdg', 'data')
            self.env['XDG_STATE_HOME'] = os.path.join(self.root, 'xdg', 'state')
            self.env['XDG_CONFIG_HOME'] = os.path.join(self.root, 'xdg', 'config')
            self.state = os.path.join(self.env['XDG_STATE_HOME'], 'rxr')
            self.data = os.path.join(self.env['XDG_DATA_HOME'], 'rxr')
            self.config = os.path.join(self.env['XDG_CONFIG_HOME'], 'rxr', 'config')
        else:
            self.state = os.path.join(self.home, '.local', 'state', 'rxr')
            self.data = os.path.join(self.home, '.local', 'share', 'rxr')
            self.config = os.path.join(self.home, '.config', 'rxr', 'config')
        self.fake('rex', FAKE_REX_FAIL)
        self.code = os.path.join(self.root, 'code')  # src/, rxr-core pinned to this Python
        os.makedirs(self.code)
        for name, mode in load_install().FILES:
            p = os.path.join(self.code, name)
            with open(p, 'wb') as f:
                f.write(load_install().rendered(name, sys.executable))
            os.chmod(p, mode)
        self.core_bin = os.path.join(self.code, 'rxr-core')
        self.zsh_src = os.path.join(self.code, 'rxr.zsh')

    def fake(self, name, text):
        p = os.path.join(self.bin, name)
        with open(p, 'w') as f:
            f.write(text)
        os.chmod(p, 0o755)
        return p

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    # ------------------------------------------------------------ records

    def path(self, block=BLOCK_A):
        return os.path.join(self.state, block.removeprefix('block:'))

    def write_records(self, rows, block=BLOCK_A):
        os.makedirs(self.state, mode=0o700, exist_ok=True)
        with open(self.path(block), 'w', encoding='utf-8') as f:
            for r in rows:
                f.write(r + '\n')

    def read_rows(self, block=BLOCK_A):
        with open(self.path(block), encoding='utf-8') as f:
            return [line.split('\t') for line in f.read().splitlines()]

    def read_bytes(self, block=BLOCK_A):
        with open(self.path(block), 'rb') as f:
            return f.read()

    def transcript(self, sid):
        d = os.path.join(self.home, '.claude', 'projects', 'p')
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, sid + '.jsonl'), 'w').close()

    # ------------------------------------------------------------ running

    def run(self, args, block=BLOCK_A, stdin='', env=None, cwd=None):
        e = dict(self.env)
        if block:
            e['REX_BLOCK'] = block
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}
        p = subprocess.run(args, input=stdin, capture_output=True, text=True, env=e,
                           cwd=cwd or self.home, timeout=30)
        return p.returncode, p.stdout, ANSI.sub('', p.stderr)

    def core(self, *args, **kw):
        return self.run([self.core_bin] + list(args), **kw)

    def install(self, *args, **kw):
        return self.run([sys.executable, '-IB', INSTALL] + list(args), block=None, **kw)


def row(key, t0, kind='cmd', sid='-', state='exit', code='0', t1=None, spid=DEAD, apid='-',
        cwd='/tmp', lcwd='-', flags='-', cmd='true', n=None):
    """One record line; n=None writes the 13-column form rxr.zsh writes."""
    f = [key, str(t0), str(t1 if t1 is not None else t0), state, code, kind, sid, str(spid),
         str(apid), cwd, lcwd, flags, cmd]
    if n is not None:
        f.append(str(n))
    return '\t'.join(f)


def epoch(hms, day='2026-11-28'):
    """Local Unix time of a wall-clock time today-ish, so expected strings are known."""
    return int(time.mktime(time.strptime('%s %s' % (day, hms), '%Y-%m-%d %H:%M:%S')))


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
