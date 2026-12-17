"""Sandbox for the tests: a throwaway HOME / XDG tree and a clean environment.

Nothing here reads or writes the real HOME. Every subprocess gets an environment built
from scratch (no inherited HOME, ZDOTDIR, XDG_*, LANG, TMUX, ...), with a fake `rex` first
on PATH so the real Rex server is never asked anything.

The test process itself has an empty home. Shells use a private copy of the
built executable and zsh integration. Each test may override its own tools.
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(REPO, 'target', 'release', 'rxr-core')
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


def stand_in(path, seconds=30):
    """argv of a process that runs as `path` (an agent's name) and just waits. A link to zsh,
    not to sleep: a multi-call coreutils (uutils on Ubuntu 25.10+) picks its applet by argv[0]
    and exits at once as `claude` or `codex`. zselect waits without a child to leave behind."""
    os.symlink('/bin/zsh', path)
    return [path, '-fc', 'zmodload zsh/zselect && zselect -t %d' % (seconds * 100)]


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
        self.code = os.path.join(self.root, 'code')
        os.makedirs(self.code)
        self.core_bin = shutil.copy2(CORE, self.code)
        self.zsh_src = shutil.copy2(os.path.join(REPO, 'src', 'rxr.zsh'), self.code)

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
        return self.run([CORE, 'install'] + list(args), block=None, **kw)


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
