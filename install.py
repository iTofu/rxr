#!/usr/bin/env -S python3 -IB
"""Install or uninstall rxr.

  install.py [--python PATH] [--dry-run]
                                     copy rxr into $XDG_DATA_HOME/rxr, add the ~/.zshrc line
                                     and the hook entries of Claude Code, Codex and agy (each
                                     agent only when it is installed)
  install.py uninstall [--dry-run]   remove exactly those again (records, backups and the
                                     settings in $XDG_CONFIG_HOME/rxr are kept)

The installed rxr-core names its interpreter in its first line: PATH (as given, symlinks
not followed), default the Python running install.py. Hooks run in a project's directory,
where `python3` may be a version manager's shim that fails there.

Idempotent. Before a config file is changed it is copied to $XDG_STATE_HOME/rxr/.backups/.
A config file or directory that install created and uninstall leaves empty is deleted again.
Uninstall keeps the code while a config file it could not clean may still point to it.
Output names files and keys only, never the content of a config file.
"""
import copy
import functools
import importlib.machinery
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser('~')
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src')
FILES = (('rxr-core', 0o755), ('rxr.zsh', 0o644))
MARK = '  # rxr'
GROUP = 'rxr'  # name of our group in agy's hooks.json


def xdg(var, default):
    v = os.environ.get(var, '')
    return v if v.startswith('/') else os.path.join(HOME, default)


DATA = os.path.join(xdg('XDG_DATA_HOME', '.local/share'), 'rxr')
STATE = os.path.join(xdg('XDG_STATE_HOME', '.local/state'), 'rxr')
BIN = os.path.join(DATA, 'rxr-core')
BACKUPS = os.path.join(STATE, '.backups')
MANIFEST = os.path.join(STATE, 'install-manifest.json')  # config files and directories install created
CLAUDE_DIR = os.environ.get('CLAUDE_CONFIG_DIR', '')  # as rxr-core reads it
CLAUDE_DIR = CLAUDE_DIR if CLAUDE_DIR.startswith('/') else os.path.join(HOME, '.claude')
CLAUDE = os.path.join(CLAUDE_DIR, 'settings.json')
CODEX = os.path.join(HOME, '.codex', 'hooks.json')
AGY = os.path.join(HOME, '.gemini', 'config', 'hooks.json')
CONFIG = os.path.join(xdg('XDG_CONFIG_HOME', '.config'), 'rxr', 'config')  # the user's settings: never touched


def load_core():
    """src/rxr-core as a module, or None: install.py picks its language the way rxr does."""
    try:
        loader = importlib.machinery.SourceFileLoader('rxr_core', os.path.join(SRC, 'rxr-core'))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('rxr_core', loader))
        loader.exec_module(mod)
        return mod
    except Exception:
        return None  # missing (reported later) or unreadable: English


core = load_core()
ZH = bool(core and core.ZH)
MSG = {
    'added': ('added', '已添加'),
    'would_add': ('would add', '将添加'),
    'present': ('already present', '已存在'),
    'updated': ('updated', '已更新'),
    'would_update': ('would update', '将更新'),
    'removed': ('removed', '已删除'),
    'would_remove': ('would remove', '将删除'),
    'absent': ('not present', '本来就没有'),
    'skip_missing': ('skipped: %s not found', '跳过：没有 %s'),
    'bad_json': ('skipped: not valid JSON, left untouched', '跳过：不是合法的 JSON，没有改动'),
    'bad_shape': ('skipped: unexpected structure at key %s, left untouched', '跳过：键 %s 的结构不对，没有改动'),
    'not_ours': ('skipped: not a file rxr wrote, left untouched', '跳过：不是 rxr 写的文件，没有改动'),
    'backup': ('backup: %s', '备份：%s'),
    'dry': ('dry run: nothing was changed', '演习：什么都没改'),
    'codex_trust': ('Codex: open Codex, run /hooks and approve the rxr entries; until then Codex ignores them.',
                    'Codex：打开 Codex 运行 /hooks，批准 rxr 的条目；批准之前 Codex 不会执行它们。'),
    'kept_state': ('records kept: %s (delete it yourself if you want them gone)',
                   '记录保留在 %s（不想要就自己删掉）'),
    'kept_config': ('settings kept: %s (your own file; uninstall never touches it)',
                    '设置保留在 %s（这是你自己的文件，卸载不会动它）'),
    'new_shell': ('Open a new shell in a Rex pane to start recording.', '在 Rex 窗格里新开一个 shell 就开始记录。'),
    'usage': ('usage: install.py [--python PATH] [--dry-run] | install.py uninstall [--dry-run]',
              '用法：install.py [--python 路径] [--dry-run] | install.py uninstall [--dry-run]'),
    'bad_python': ('install.py: cannot use %s as the interpreter: not an executable Python, or its path has whitespace',
                   'install.py：不能用 %s 当解释器：不是可执行的 Python，或者路径里有空白字符'),
    'old_python_at': ('install.py: rxr needs Python 3.9 or newer, %s is %s',
                      'install.py：rxr 需要 Python 3.9 或更新版本，%s 是 %s'),
    'missing_src': ('install.py: %s is missing next to install.py', 'install.py：install.py 旁边缺少 %s'),
    'old_python': ('install.py: rxr needs Python 3.9 or newer, this is %s', 'install.py：rxr 需要 Python 3.9 或更新版本，当前是 %s'),
    'failed': ('failed: %s', '失败：%s'),
    'some_failed': ('install.py: some targets failed, see above', 'install.py：有目标失败，见上面'),
    'deleted': ('deleted: created by install, now empty', '已删除：由安装创建，现在是空的'),
    'would_delete': ('would delete: created by install, would be empty', '将删除：由安装创建，删完会是空的'),
    'kept_backups': ('backups kept: %s (%d files)', '备份保留在 %s（%d 个文件）'),
    'manual': ('needs manual cleanup: remove the rxr entries yourself, then run uninstall again',
               '需要手动清理：自己删掉其中 rxr 的条目，再运行一次卸载'),
    'kept_code': ('%s kept: the targets above may still point to it', '%s 保留：上面的目标可能还指向它'),
}


def t(key, *args):
    s = MSG[key][1 if ZH else 0]
    return s % args if args else s


def tilde(p):
    """~ for HOME, also as its real path: write() records the directories it makes by that."""
    for h in (HOME, os.path.realpath(HOME)):
        if p == h or p.startswith(h + '/'):
            return '~' + p[len(h):]
    return p


def say(path, what, detail=''):
    print('%-40s %s%s' % (tilde(path), what, ('  ' + detail) if detail else ''))


# ---------------------------------------------------------------- files

def private_dir(path):
    """mkdir -p; the parents get the usual mode, the leaf 0700 (narrowed if it already exists wider)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    if os.stat(path).st_mode & 0o077:
        os.chmod(path, 0o700)


def atomic(path, data, mode):
    """Write bytes to path through a temporary file next to it; no temporary file is left behind."""
    tmp = '%s.rxr-%d.tmp' % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


def why(e):
    """An error without content: class and strerror only (str() of a decode error quotes the bytes)."""
    if isinstance(e, OSError) and e.strerror:
        return '%s: %s' % (type(e).__name__, e.strerror)
    return type(e).__name__


class Ctx:
    def __init__(self, dry, python=None):
        self.dry = dry
        self.python = python or sys.executable  # the interpreter rxr-core is pinned to
        self.failed = False
        self.bad = []  # targets that failed or were skipped: rxr entries may be left in them
        self.stamp = time.strftime('%Y%m%d-%H%M%S')
        self.created, self.dirs = self.load_manifest()
        self.saved = self.state()

    def guard(self, path, fn, *args):
        """Run one target; an OSError / ValueError is reported by path and the next target goes on."""
        try:
            return fn(self, *args)
        except (OSError, ValueError) as e:
            self.failed = True
            self.bad.append(path)
            print('%-40s %s' % (tilde(path), t('failed', why(e))), file=sys.stderr)
            return None

    def load_manifest(self):
        """(config files, directories) install created."""
        def paths(v):
            return {p for p in v if isinstance(p, str) and p.startswith('/')} if isinstance(v, list) else set()
        try:
            with open(MANIFEST, encoding='utf-8') as f:
                d = json.load(f)
            return paths(d.get('created')), paths(d.get('dirs'))
        except (OSError, ValueError, AttributeError, TypeError):
            return set(), set()

    def state(self):
        return copy.deepcopy((self.created, self.dirs))

    def save_manifest(self):
        if self.dry or self.state() == self.saved:
            return
        if not self.created and not self.dirs:
            if os.path.lexists(MANIFEST):
                os.remove(MANIFEST)
        else:
            private_dir(STATE)
            data = json.dumps({'created': sorted(self.created), 'dirs': sorted(self.dirs)}, indent=2) + '\n'
            atomic(MANIFEST, data.encode('utf-8'), 0o600)
        self.saved = self.state()

    def clear(self):
        """Uninstall went through: nothing of install's is left to remember."""
        self.created, self.dirs = set(), set()

    def mkdirs(self, d, mode=0o777):
        """mkdir -p that records each directory it creates, so uninstall can remove it again."""
        if os.path.isdir(d):
            return
        self.mkdirs(os.path.dirname(d), mode)
        os.mkdir(d, mode)
        self.dirs.add(d)

    def backup(self, path, tag):
        if self.dry or not os.path.exists(path):
            return
        private_dir(STATE)
        private_dir(BACKUPS)
        dst = os.path.join(BACKUPS, '%s.%s' % (tag, self.stamp))
        n = 1
        while os.path.exists(dst):
            n += 1
            dst = os.path.join(BACKUPS, '%s.%s.%d' % (tag, self.stamp, n))
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(path, 'rb') as src, os.fdopen(fd, 'wb') as out:
            os.fchmod(out.fileno(), 0o600)
            shutil.copyfileobj(src, out)
        say(path, t('backup', tilde(dst)))

    def write(self, path, text, tag, mode=0o600):
        """Atomic write through symlinks, keeping the file's mode; backs the old file up first.
        Output names path as given; the file written is the one it resolves to."""
        if not os.path.lexists(path):
            self.created.add(path)
        self.backup(path, tag)  # reads through the symlink, prints path
        real = os.path.realpath(path)
        if os.path.exists(real):
            mode = os.stat(real).st_mode & 0o7777
        self.mkdirs(os.path.dirname(real))
        atomic(real, text.encode('utf-8'), mode)

    def put(self, path, text, tag, mode=0o600, empty=False):
        """write(), except that a file install created and that is now empty is deleted.
        Returns True when the file is (or, on a dry run, would be) deleted."""
        drop = empty and path in self.created and not os.path.islink(path)
        if self.dry:
            return drop
        if not drop:
            self.write(path, text, tag, mode)
            return False
        self.backup(path, tag)
        os.remove(path)
        self.created.discard(path)
        return True


def read_text(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        return None


# ---------------------------------------------------------------- code

def install_code(ctx):
    for name, mode in FILES:
        if not os.path.isfile(os.path.join(SRC, name)):
            print(t('missing_src', 'src/' + name), file=sys.stderr)
            return False
    for name, mode in FILES:
        ctx.guard(os.path.join(DATA, name), copy_file, name, mode)
    return True


def rendered(name, python):
    """The bytes install puts at DATA/name: the file in src/, except that rxr-core's first
    line names python (as given) in place of `/usr/bin/env -S python3`, keeping the flags."""
    with open(os.path.join(SRC, name), 'rb') as f:
        data = f.read()
    if name != 'rxr-core':
        return data
    first, nl, rest = data.partition(b'\n')
    words = first[2:].split() if first.startswith(b'#!') else []
    at = [i for i, w in enumerate(words) if os.path.basename(w).startswith(b'python')]
    if not at:
        raise ValueError('no python in the first line of src/rxr-core')
    return b' '.join([b'#!' + os.fsencode(python)] + words[at[0] + 1:]) + nl + rest


def copy_file(ctx, name, mode):
    dst = os.path.join(DATA, name)
    new = rendered(name, ctx.python)
    try:
        with open(dst, 'rb') as f:
            same = f.read() == new and (os.stat(dst).st_mode & 0o777) == mode
        verb = 'present' if same else ('would_update' if ctx.dry else 'updated')
    except FileNotFoundError:
        same, verb = False, 'would_add' if ctx.dry else 'added'
    if not same and not ctx.dry:
        ctx.mkdirs(DATA, 0o755)
        atomic(dst, new, mode)
    say(dst, t(verb), '#!' + ctx.python if name == 'rxr-core' else '')


def uninstall_code(ctx):
    for name, _ in FILES:
        ctx.guard(os.path.join(DATA, name), remove_file, os.path.join(DATA, name))
    if not ctx.dry and os.path.isdir(DATA) and not os.listdir(DATA):
        ctx.guard(DATA, lambda _, d: os.rmdir(d), DATA)


def remove_dirs(ctx):
    """rmdir the directories install created, deepest first, each only if it is empty now."""
    for d in sorted(ctx.dirs, key=lambda p: p.count('/'), reverse=True):
        ctx.guard(d, rmdir_empty, d)


def rmdir_empty(ctx, d):
    if os.path.isdir(d) and not os.path.islink(d) and not os.listdir(d):
        if not ctx.dry:
            os.rmdir(d)
        say(d, t('would_delete' if ctx.dry else 'deleted'))


def remove_file(ctx, dst):
    if not os.path.exists(dst):
        return say(dst, t('absent'))
    if not ctx.dry:
        os.remove(dst)
    say(dst, t('would_remove' if ctx.dry else 'removed'))


# ---------------------------------------------------------------- ~/.zshrc

@functools.lru_cache(maxsize=None)
def zshrc_path():
    """${ZDOTDIR:-$HOME}/.zshrc, with ZDOTDIR from the environment or else from what zsh's .zshenv sets."""
    return os.path.join(zdotdir(), '.zshrc')


def zdotdir():
    v = os.environ.get('ZDOTDIR', '')
    if v.startswith('/'):
        return v
    zsh = shutil.which('zsh')
    if not zsh:
        return HOME
    env = {k: x for k, x in os.environ.items() if k != 'ZDOTDIR'}
    env['HOME'] = HOME
    try:
        out = subprocess.run([zsh, '-c', 'print -r -- ${ZDOTDIR:-}'], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return HOME
    v = out.decode('utf-8', 'replace').rstrip('\n').split('\n')[-1]  # last line: .zshenv may print too
    return v if v.startswith('/') else HOME


def zshrc_line():
    f = shlex.quote(os.path.join(DATA, 'rxr.zsh'))
    return '[[ -o interactive && -n ${REX_BLOCK-} && -r %s ]] && source %s%s' % (f, f, MARK)


def is_ours(line):
    return line.endswith(MARK) and 'rxr.zsh' in line


def zshrc(ctx, add):
    path = zshrc_path()
    raw = read_text(path)
    lines = (raw or '').split('\n')
    have = [ln for ln in lines if is_ours(ln)]
    want = zshrc_line()
    keep = [ln for ln in lines if not is_ours(ln)]
    text = '\n'.join(keep)
    if add:
        if have == [want]:
            return say(path, t('present'), 'rxr')
        if text and not text.endswith('\n'):
            text += '\n'
        text += want + '\n'
        verb = ('would_update' if ctx.dry else 'updated') if have else ('would_add' if ctx.dry else 'added')
    else:
        if not have:
            return say(path, t('absent'), 'rxr')
        verb = 'would_remove' if ctx.dry else 'removed'
    deleted = ctx.put(path, text, 'zshrc', 0o644, empty=not add and not text.strip())
    say(path, t(verb), 'rxr')
    if deleted:
        say(path, t('would_delete' if ctx.dry else 'deleted'))


# ---------------------------------------------------------------- hook configs

def hook_cmd(agent, event):
    return '%s hook %s %s' % (shlex.quote(BIN), agent, event)


def ours(h, key='command'):
    """A handler rxr added: `<…>/rxr-core hook <agent> <event>`, wherever rxr lived then.
    A command that is not a string (a number, null, a list) is someone else's."""
    cmd = h.get(key) if isinstance(h, dict) else None
    if not isinstance(cmd, str):
        return None
    try:
        w = shlex.split(cmd)
    except ValueError:
        return None
    if len(w) == 4 and os.path.basename(w[0]) == 'rxr-core' and w[1] == 'hook':
        return w[2], w[3]
    return None


def groups_of(groups):
    """(group, handler list) of each well-formed group of one event."""
    for g in groups:
        hs = g.get('hooks') if isinstance(g, dict) else None
        if isinstance(hs, list):
            yield g, hs


def drop(groups, pred):
    """Remove the handlers pred matches, wherever they sit; a group this leaves without
    handlers goes too, a group that was empty already stays. Returns (groups, changed)."""
    emptied, changed = set(), False
    for g, hs in groups_of(groups):
        left = [h for h in hs if not pred(h)]
        if len(left) != len(hs):
            g['hooks'], changed = left, True
            if not left:
                emptied.add(id(g))
    return [g for g in groups if id(g) not in emptied], changed


def claude_like(agent, events):
    """Claude Code and Codex share a shape: {"hooks": {Event: [{"hooks": [handler]}]}}.
    Our unit is one handler, not a group: the user may keep handlers of their own next to it."""
    def handler(name):
        # Codex clamps SessionEnd hooks to 3 s
        timeout = 3 if (agent, name) == ('codex', 'end') else 5
        return {'type': 'command', 'command': hook_cmd(agent, name), 'timeout': timeout}

    def add(d, log):
        hooks = d.setdefault('hooks', {})
        if not isinstance(hooks, dict):
            raise Shape('hooks')
        for ev, name in events:
            groups = hooks.setdefault(ev, [])
            if not isinstance(groups, list):
                raise Shape('hooks.' + ev)
            want = handler(name)
            found = [(hs, i) for _, hs in groups_of(groups) for i, h in enumerate(hs) if ours(h) == (agent, name)]
            if [hs[i] for hs, i in found] == [want]:
                log.append(('present', 'hooks.' + ev))
            elif found:
                hs, i = found[0]
                hs[i] = want  # same slot: the group's other handlers and the other groups stay put
                hooks[ev] = drop(groups, lambda h: h is not want and ours(h) == (agent, name))[0]
                log.append(('update', 'hooks.' + ev))
            else:
                groups.append({'hooks': [want]})  # at the end: Codex trusts entries by position
                log.append(('add', 'hooks.' + ev))
        return d

    def remove(d, log):
        hooks = d.get('hooks')
        if not isinstance(hooks, dict):
            return d
        for ev in list(hooks):
            if not isinstance(hooks[ev], list):
                continue
            keep, changed = drop(hooks[ev], lambda h: ours(h) is not None)
            if changed:
                log.append(('remove', 'hooks.' + ev))
                hooks[ev] = keep
                if not keep:
                    del hooks[ev]
        if log and not hooks:
            del d['hooks']
        return d
    return add, remove


def agy_ops():
    """agy's hooks.json: {group name: {Event: [handler]}}; ours is one group."""
    want = {'SessionStart': [{'type': 'command', 'command': hook_cmd('agy', 'start'), 'timeout': 5}],
            'PreInvocation': [{'type': 'command', 'command': hook_cmd('agy', 'start'), 'timeout': 5}]}

    def add(d, log):
        if d.get(GROUP) == want:
            log.append(('present', GROUP))
        else:
            log.append(('update' if GROUP in d else 'add', GROUP))
            d[GROUP] = copy.deepcopy(want)
        return d

    def remove(d, log):
        if GROUP in d:
            del d[GROUP]
            log.append(('remove', GROUP))
        return d
    return add, remove


class Shape(Exception):
    pass


VERBS = {('add', False): 'added', ('add', True): 'would_add', ('update', False): 'updated',
         ('update', True): 'would_update', ('remove', False): 'removed', ('remove', True): 'would_remove',
         ('present', False): 'present', ('present', True): 'present'}


def skip(ctx, path, msg):
    say(path, msg)
    ctx.bad.append(path)
    return []


def edit_json(ctx, path, tag, home_dir, fn, removing):
    """Apply fn to the JSON file; returns the list of (action, key) it logged.
    Uninstall goes by the file alone: the agent may be gone while its config still holds our entry."""
    if not removing and not os.path.isdir(home_dir):
        say(path, t('skip_missing', tilde(home_dir)))
        return []
    raw = read_text(path)
    if raw is None and removing:
        say(path, t('absent'))
        return []
    try:
        before = json.loads(raw) if raw is not None and raw.strip() else {}
    except ValueError:
        return skip(ctx, path, t('bad_json'))
    if not isinstance(before, dict):
        return skip(ctx, path, t('bad_shape', '/'))
    log = []
    try:
        after = fn(copy.deepcopy(before), log)
    except Shape as e:
        return skip(ctx, path, t('bad_shape', str(e)))
    if removing and not log:
        say(path, t('absent'))
        return []
    for action, key in log:
        say(path, t(VERBS[action, ctx.dry]), key)
    if after != before:
        nl = '\n' if raw is None or raw.endswith('\n') else ''
        empty = removing and after in ({}, {'hooks': {}})
        if ctx.put(path, json.dumps(after, indent=2, ensure_ascii=False) + nl, tag, empty=empty):
            say(path, t('would_delete' if ctx.dry else 'deleted'))
    return log


def configs(ctx, removing):
    """(agent, path, apply): apply(ctx, removing) adds or removes rxr's part of path and
    returns the list of (action, key) it logged. Each agent only where it is installed: its
    own directory (the last argument) exists."""
    def json_target(path, tag, home_dir, ops):
        add, rm = ops
        return lambda ctx, removing: edit_json(ctx, path, tag, home_dir, rm if removing else add, removing)

    events = (('SessionStart', 'start'), ('SessionEnd', 'end'))
    out = [('claude', CLAUDE, json_target(CLAUDE, 'claude-settings.json', os.path.dirname(CLAUDE),
                                          claude_like('claude', events))),
           ('codex', CODEX, json_target(CODEX, 'codex-hooks.json', os.path.dirname(CODEX),
                                        claude_like('codex', events))),
           ('agy', AGY, json_target(AGY, 'agy-hooks.json', os.path.join(HOME, '.gemini', 'antigravity-cli'),
                                    agy_ops()))]
    return out


# ---------------------------------------------------------------- main

def python_ok():
    return sys.version_info >= (3, 9)  # rxr-core uses str.removeprefix


def interpreter(arg):
    """The Python to pin rxr-core to: arg as given (a bare name looked up on PATH), or this
    one. Symlinks are not followed: macOS's /usr/bin/python3 is a stable name, the file
    behind it moves with Xcode updates. None after saying why it can't be used."""
    if arg is None:
        path = sys.executable
    else:
        path = os.path.abspath(arg) if '/' in arg else shutil.which(arg)
    if not path or re.search(r'\s', path) or not os.path.isfile(path) or not os.access(path, os.X_OK):
        print(t('bad_python', arg if arg is not None else repr(path)), file=sys.stderr)
        return None
    try:
        out = subprocess.run([path, '-I', '-c', 'import sys; print("%d.%d" % sys.version_info[:2])'],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        out = ''
    m = re.fullmatch(r'(\d+)\.(\d+)\n?', out)
    if not m:
        print(t('bad_python', path), file=sys.stderr)
        return None
    if (int(m.group(1)), int(m.group(2))) < (3, 9):
        print(t('old_python_at', path, '%s.%s' % m.groups()), file=sys.stderr)
        return None
    return path


def kept(ctx):
    n = len(os.listdir(BACKUPS)) if os.path.isdir(BACKUPS) else 0
    if n:
        print(t('kept_backups', tilde(BACKUPS) + '/', n))
    if os.path.isdir(STATE):
        print(t('kept_state', tilde(STATE) + '/'))
    if os.path.lexists(CONFIG):
        print(t('kept_config', tilde(CONFIG)))


def uninstall(ctx):
    for _, path, apply in configs(ctx, True):
        ctx.guard(path, apply, True)
    ctx.guard(zshrc_path(), zshrc, False)
    if ctx.bad:  # an entry may be left that runs rxr-core: keep the code until it is gone
        ctx.failed = True
        for p in ctx.bad:
            print('%-40s %s' % (tilde(p), t('manual')), file=sys.stderr)
        print(t('kept_code', tilde(DATA) + '/'), file=sys.stderr)
    else:
        uninstall_code(ctx)
        remove_dirs(ctx)
    if not ctx.failed:
        ctx.clear()  # a failed target keeps its entry for the next try
    ctx.guard(MANIFEST, Ctx.save_manifest)
    kept(ctx)


def install(ctx):
    if not install_code(ctx):
        return False
    ctx.guard(zshrc_path(), zshrc, True)
    codex_changed = False
    for agent, path, apply in configs(ctx, False):
        log = ctx.guard(path, apply, False) or []
        if agent == 'codex' and any(a != 'present' for a, _ in log):
            codex_changed = True
    ctx.guard(MANIFEST, Ctx.save_manifest)
    if codex_changed:
        print(t('codex_trust'))
    if not ctx.dry and not ctx.failed:
        print(t('new_shell'))
    return True


def parse(argv):
    """(command, dry, --python value or None), or None for a bad command line."""
    dry, python, rest = False, None, []
    args = iter(argv)
    for a in args:
        if a == '--dry-run':
            dry = True
        elif a == '--python':
            python = next(args, None)
            if python is None:
                return None
        elif a.startswith('--python='):
            python = a[len('--python='):]
        else:
            rest.append(a)
    if rest not in ([], ['install'], ['uninstall']) or (rest == ['uninstall'] and python is not None):
        return None
    return (rest or ['install'])[0], dry, python


def main(argv):
    if argv[:1] in (['-h'], ['--help']):
        print(__doc__.strip())
        return 0
    parsed = parse(argv)
    if not parsed:
        print(t('usage'), file=sys.stderr)
        return 2
    cmd, dry, python = parsed
    if cmd == 'install':
        if not python_ok():
            print(t('old_python', '%d.%d' % sys.version_info[:2]), file=sys.stderr)
            return 1
        python = interpreter(python)
        if not python:
            return 1
    ctx = Ctx(dry, python)
    if cmd == 'uninstall':
        uninstall(ctx)
    elif not install(ctx):
        return 1
    if dry:
        print(t('dry'))
    if ctx.failed:
        print(t('some_failed'), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
