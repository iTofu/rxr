#!/usr/bin/env -S python3 -IB
"""Install or uninstall rxr.

  install.py [--python PATH] [--dry-run]
                                     copy rxr into $XDG_DATA_HOME/rxr, add the ~/.zshrc line
                                     and the hook entries of Claude Code, Codex and agy, the
                                     hook file of Copilot CLI, the extension of Pi and the
                                     plugin of opencode (each agent only when it is installed)
  install.py uninstall [--dry-run]   remove exactly those again (records, backups and the
                                     settings in $XDG_CONFIG_HOME/rxr are kept)
  install.py build DEST CODE [--python PATH]
                                     for a package (Homebrew): write rxr-core, its Python modules,
                                     rxr.zsh and rxr-opencode.ts into DEST to run from CODE, the
                                     same directory under a name that stays across versions
  install.py setup [--remove] [--dry-run]
                                     `rxr setup` of such a package: the code is next to this
                                     install.py, named as it was run; add (remove) the ~/.zshrc
                                     line, hooks and plugins pointing there, copy nothing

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
HERE = os.path.dirname(os.path.abspath(__file__))  # symlinks not followed: Homebrew's opt/rxr/...
SRC = os.path.join(HERE, 'src')
# Both install and build publish rxr-core last, after all its adjacent files are in place.
FILES = (
    ('rxr_agents.py', 0o644),
    ('rxr_owners.py', 0o644),
    ('rxr_pending.py', 0o644),
    ('rxr.zsh', 0o644),
    ('rxr-opencode.ts', 0o644),
    ('rxr-core', 0o755),
)
CORE_PATH = b'"@RXR_CORE@"'  # in src/*.ts: becomes the installed rxr-core's path
MARK = '  # rxr'
GROUP = 'rxr'  # name of our group in agy's hooks.json


def xdg(var, default):
    v = os.environ.get(var, '')
    return v if v.startswith('/') else os.path.join(HOME, default)


DATA = os.path.join(xdg('XDG_DATA_HOME', '.local/share'), 'rxr')
STATE = os.path.join(xdg('XDG_STATE_HOME', '.local/state'), 'rxr')
BIN = os.path.join(DATA, 'rxr-core')
BACKUPS = os.path.join(STATE, '.backups')
# what install created (config files, directories, opencode's "plugin" key) and the agent
# directories it wrote to, so uninstall finds them whatever the environment says then
MANIFEST = os.path.join(STATE, 'install-manifest.json')
CLAUDE_DIR = os.environ.get('CLAUDE_CONFIG_DIR', '')  # as rxr-core reads it
CLAUDE_DIR = CLAUDE_DIR if CLAUDE_DIR.startswith('/') else os.path.join(HOME, '.claude')
CODEX = os.path.join(HOME, '.codex', 'hooks.json')
AGY = os.path.join(HOME, '.gemini', 'config', 'hooks.json')
COPILOT_DIR = os.environ.get('COPILOT_HOME', '')  # as rxr-core reads them
COPILOT_DIR = COPILOT_DIR if COPILOT_DIR.startswith('/') else os.path.join(HOME, '.copilot')
PI_DIR = os.environ.get('PI_CODING_AGENT_DIR', '')
PI_DIR = os.path.expanduser(PI_DIR) if PI_DIR[:1] in ('/', '~') else os.path.join(HOME, '.pi', 'agent')
OPENCODE_DIR = os.environ.get('OPENCODE_CONFIG_DIR', '')
OPENCODE_DIR = OPENCODE_DIR if OPENCODE_DIR.startswith('/') else os.path.join(xdg('XDG_CONFIG_HOME', '.config'), 'opencode')
# in those directories: Copilot CLI's hooks/rxr.json, Pi's extensions/rxr.ts (src/rxr-pi.ts,
# rendered) and opencode 2.x's plugins/rxr/tui.ts (src/rxr-opencode.ts, rendered) are all
# rxr's; opencode 1.x's tui.json (opencode_tui()) gets one "plugin" entry unless this is a
# pure 2.x config dir (cli.json present and no tui.json/tui.jsonc)
HOMES = {'claude': CLAUDE_DIR, 'copilot': COPILOT_DIR, 'pi': PI_DIR, 'opencode': OPENCODE_DIR}
PLUGIN = os.path.join(DATA, 'rxr-opencode.ts')  # what opencode 1.x's tui.json lists
CONFIG = os.path.join(xdg('XDG_CONFIG_HOME', '.config'), 'rxr', 'config')  # the user's settings: never touched


def use_code(d):
    """Name d as the directory the code runs from, in place of DATA: what the ~/.zshrc line,
    the hooks and the plugins point to (build and setup; make install keeps DATA)."""
    global DATA, BIN, PLUGIN
    DATA, BIN, PLUGIN = d, os.path.join(d, 'rxr-core'), os.path.join(d, 'rxr-opencode.ts')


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
    'usage': ('usage: install.py [--python PATH] [--dry-run] | install.py uninstall [--dry-run]'
              ' | install.py build DEST CODE [--python PATH] | install.py setup [--remove] [--dry-run]',
              '用法：install.py [--python 路径] [--dry-run] | install.py uninstall [--dry-run]'
              ' | install.py build 目标目录 运行目录 [--python 路径] | install.py setup [--remove] [--dry-run]'),
    'missing_code': ('install.py: %s is missing: setup points the hooks at the code a package installed'
                     ' next to install.py (from a clone, run make install)',
                     'install.py：缺少 %s：setup 让 hook 指向软件包装在 install.py 旁边的代码（从源码装请运行 make install）'),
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
        self.created, self.dirs, self.keys, self.homes = self.load_manifest()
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
        """(config files, directories, files whose opencode "plugin" key install created)
        install created, and {agent: directories} it wrote to."""
        def paths(v):
            if not isinstance(v, list) or not all(isinstance(p, str) and p.startswith('/') for p in v):
                raise ValueError
            return set(v)

        try:
            with open(MANIFEST, encoding='utf-8') as f:
                d = json.load(f)
        except FileNotFoundError:
            d = {}
        if not isinstance(d, dict) or not isinstance(d.get('homes', {}), dict):
            raise ValueError
        homes = {a: paths(v) for a, v in d.get('homes', {}).items()}
        return paths(d.get('created', [])), paths(d.get('dirs', [])), paths(d.get('keys', [])), homes

    def targets(self, agent, current, removing):
        if not removing:
            return [current]
        homes = set(self.homes.get(agent, ()))
        # Older manifests only recorded Claude and zsh files that install created.
        name = {'claude': 'settings.json', 'zsh': '.zshrc'}.get(agent)
        if name:
            homes.update(os.path.dirname(p) for p in self.created if os.path.basename(p) == name)
        return [current] + sorted(homes - {current})

    def state(self):
        return copy.deepcopy((self.created, self.dirs, self.keys, self.homes))

    def save_manifest(self):
        if self.dry or self.state() == self.saved:
            return
        homes = {a: sorted(v) for a, v in self.homes.items() if v}
        if not self.created and not self.dirs and not self.keys and not homes:
            if os.path.lexists(MANIFEST):
                os.remove(MANIFEST)
        else:
            private_dir(STATE)
            data = json.dumps({'created': sorted(self.created), 'dirs': sorted(self.dirs),
                               'keys': sorted(self.keys), 'homes': homes}, indent=2) + '\n'
            atomic(MANIFEST, data.encode('utf-8'), 0o600)
        self.saved = self.state()

    def clear(self):
        """Uninstall went through: nothing of install's is left to remember."""
        self.created, self.dirs, self.keys = set(), set(), set()
        self.homes = {}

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

def sources_present():
    for name, _ in FILES:
        if not os.path.isfile(os.path.join(SRC, name)):
            print(t('missing_src', 'src/' + name), file=sys.stderr)
            return False
    return True


def install_code(ctx):
    previous = {}
    for name, mode in FILES:
        ctx.guard(os.path.join(DATA, name), copy_file, name, mode, previous)
        if ctx.failed:
            for dst, original in reversed(previous.items()):
                ctx.guard(dst, restore_file, dst, original)
            return False
    return True


def restore_file(ctx, dst, original):
    """Roll back the files already replaced if a later dependency failed."""
    if original is None:
        os.unlink(dst)
    else:
        atomic(dst, *original)


def rendered(name, python):
    """The bytes install puts at DATA/name: the file in src/, except that rxr-core's first
    line names python (as given) in place of `/usr/bin/env -S python3`, keeping the flags,
    and that the Pi extension and the opencode plugin name the installed rxr-core."""
    with open(os.path.join(SRC, name), 'rb') as f:
        data = f.read()
    if name.endswith('.ts'):
        if CORE_PATH not in data:
            raise ValueError('no rxr-core placeholder in src/' + name)
        return data.replace(CORE_PATH, json.dumps(BIN).encode('utf-8'))
    if name != 'rxr-core':
        return data
    first, nl, rest = data.partition(b'\n')
    words = first[2:].split() if first.startswith(b'#!') else []
    at = [i for i, w in enumerate(words) if os.path.basename(w).startswith(b'python')]
    if not at:
        raise ValueError('no python in the first line of src/rxr-core')
    return b' '.join([b'#!' + os.fsencode(python)] + words[at[0] + 1:]) + nl + rest


def copy_file(ctx, name, mode, previous):
    dst = os.path.join(DATA, name)
    new = rendered(name, ctx.python)
    original = None
    try:
        with open(dst, 'rb') as f:
            original = f.read(), os.fstat(f.fileno()).st_mode & 0o777
        same = original == (new, mode)
        verb = 'present' if same else ('would_update' if ctx.dry else 'updated')
    except FileNotFoundError:
        same, verb = False, 'would_add' if ctx.dry else 'added'
    if not same and not ctx.dry:
        ctx.mkdirs(DATA, 0o755)
        atomic(dst, new, mode)
        previous[dst] = original
    say(dst, t(verb), '#!' + ctx.python if name == 'rxr-core' else '')


def uninstall_code(ctx):
    for name, _ in reversed(FILES):
        ctx.guard(os.path.join(DATA, name), remove_file, os.path.join(DATA, name))
        if ctx.failed:
            return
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


def zshrc(ctx, path, add):
    raw = read_text(path)
    lines = (raw or '').split('\n')
    have = [ln for ln in lines if is_ours(ln)]
    want = zshrc_line()
    keep = [ln for ln in lines if not is_ours(ln)]
    text = '\n'.join(keep)
    if add:
        ctx.homes.setdefault('zsh', set()).add(os.path.dirname(path))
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


def copilot_hooks():
    """Copilot CLI's hook file, all rxr's. The Claude Code event names make Copilot send
    Claude Code's field names (session_id, cwd)."""
    hooks = {ev: [{'type': 'command', 'bash': hook_cmd('copilot', name), 'timeoutSec': 5}]
             for ev, name in (('SessionStart', 'start'), ('SessionEnd', 'end'))}
    return json.dumps({'version': 1, 'hooks': hooks}, indent=2) + '\n'


def copilot_mine(raw):
    """A hook file some rxr wrote: every handler in it is one of ours."""
    try:
        hooks = json.loads(raw).get('hooks')
        hs = [h for v in hooks.values() for h in v]
    except (ValueError, AttributeError, TypeError):
        return False
    return bool(hs) and all(ours(h, 'bash') for h in hs)


def pi_extension():
    return rendered('rxr-pi.ts', None).decode('utf-8')


def rxr_ts_mine(raw):  # Pi's extension and opencode's plugin both open with this line
    return raw.startswith('// rxr:')


def opencode_plugin():
    return rendered('rxr-opencode.ts', None).decode('utf-8')


def opencode_v1_tui_needed(home):
    """On install, touch tui.json(c) unless this is a pure opencode 2.x directory
    (cli.json exists and neither tui.json nor tui.jsonc exists)."""
    if os.path.lexists(os.path.join(home, 'tui.json')) or os.path.isfile(os.path.join(home, 'tui.jsonc')):
        return True
    return not os.path.lexists(os.path.join(home, 'cli.json'))


def opencode_tui(home):
    """opencode's own tui.json, or its tui.jsonc when that is the only one (read as plain
    JSON: one with comments is left alone)."""
    path = os.path.join(home, 'tui.json')
    alt = os.path.join(home, 'tui.jsonc')
    return alt if not os.path.lexists(path) and os.path.isfile(alt) else path


def opencode_ops(ctx, path):
    """tui.json's "plugin" list: ours is the entry naming rxr-opencode.ts (as a path or a
    file: URL, alone or as [spec, options]), wherever rxr lived then. A "plugin" key that
    only install added goes again with our entry; the user's own, even an empty one, stays."""
    def mine(item):
        spec = item[0] if isinstance(item, list) and item else item
        return isinstance(spec, str) and os.path.basename(spec) == 'rxr-opencode.ts'

    def add(d, log):
        if 'plugin' not in d:
            ctx.keys.add(path)
        plugins = d.setdefault('plugin', [])
        if not isinstance(plugins, list):
            raise Shape('plugin')
        found = [i for i, x in enumerate(plugins) if mine(x)]
        if [plugins[i] for i in found] == [PLUGIN]:
            log.append(('present', 'plugin'))
        elif found:
            plugins[found[0]] = PLUGIN  # same slot: the order of the user's plugins stays
            d['plugin'] = [x for i, x in enumerate(plugins) if i == found[0] or not mine(x)]
            log.append(('update', 'plugin'))
        else:
            plugins.append(PLUGIN)
            log.append(('add', 'plugin'))
        return d

    def remove(d, log):
        plugins = d.get('plugin')
        if not isinstance(plugins, list):
            return d
        keep = [x for x in plugins if not mine(x)]
        if len(keep) != len(plugins):
            log.append(('remove', 'plugin'))
            if keep or path not in ctx.keys:
                d['plugin'] = keep
            else:
                del d['plugin']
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


def own_file(ctx, path, home_dir, text, mine, removing):
    """A file that is all rxr's (Copilot CLI's hook file, Pi's extension, opencode 2.x's
    plugins/rxr/tui.ts): written whole, deleted on uninstall. One that rxr did not write (mine says so) is left alone."""
    if not removing and not os.path.isdir(home_dir):
        say(path, t('skip_missing', tilde(home_dir)))
        return []
    raw = read_text(path)
    if raw is not None and not mine(raw):
        say(path, t('not_ours'))  # not rxr's, so nothing in it runs rxr: no reason to fail
        return []
    if removing:
        if raw is None:
            say(path, t('absent'))
            return []
        if not ctx.dry:
            os.remove(path)
            ctx.created.discard(path)
        say(path, t('would_remove' if ctx.dry else 'removed'))
        return [('remove', '')]
    if raw == text:
        say(path, t('present'))
        return [('present', '')]
    action = 'update' if raw is not None else 'add'
    if not ctx.dry:
        if raw is None:
            ctx.created.add(path)
        ctx.mkdirs(os.path.dirname(path))
        atomic(path, text.encode('utf-8'), 0o644)
    say(path, t(VERBS[action, ctx.dry]))
    return [(action, '')]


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
    own directory (the last argument) exists. Uninstall also checks directories
    recorded by earlier installs."""
    def json_target(path, tag, home_dir, ops):
        add, rm = ops
        return lambda ctx, removing: edit_json(ctx, path, tag, home_dir, rm if removing else add, removing)

    def own_target(path, home_dir, text, mine):
        return lambda ctx, removing: own_file(ctx, path, home_dir, text() if not removing else '', mine, removing)

    def remembered(agent, home, apply):
        def run(ctx, removing):
            log = apply(ctx, removing)
            if log and not removing:
                ctx.homes.setdefault(agent, set()).add(home)
            return log
        return run

    events = (('SessionStart', 'start'), ('SessionEnd', 'end'))
    out = [('codex', CODEX, json_target(CODEX, 'codex-hooks.json', os.path.dirname(CODEX),
                                        claude_like('codex', events))),
           ('agy', AGY, json_target(AGY, 'agy-hooks.json', os.path.join(HOME, '.gemini', 'antigravity-cli'),
                                    agy_ops()))]
    for agent, now in HOMES.items():
        for home in ctx.targets(agent, now, removing):
            if agent == 'claude':
                path = os.path.join(home, 'settings.json')
                apply = json_target(path, 'claude-settings.json', home, claude_like('claude', events))
                out.append((agent, path, remembered(agent, home, apply)))
            elif agent == 'copilot':
                path = os.path.join(home, 'hooks', 'rxr.json')
                apply = own_target(path, home, copilot_hooks, copilot_mine)
                out.append((agent, path, remembered(agent, home, apply)))
            elif agent == 'pi':
                path = os.path.join(home, 'extensions', 'rxr.ts')
                apply = own_target(path, home, pi_extension, rxr_ts_mine)
                out.append((agent, path, remembered(agent, home, apply)))
            else:
                v2_path = os.path.join(home, 'plugins', 'rxr', 'tui.ts')
                v2_apply = own_target(v2_path, home, opencode_plugin, rxr_ts_mine)
                out.append((agent, v2_path, remembered(agent, home, v2_apply)))
                if removing or (os.path.isdir(home) and opencode_v1_tui_needed(home)):
                    path = opencode_tui(home)
                    apply = json_target(path, 'opencode-tui.json', home, opencode_ops(ctx, path))
                    out.append((agent, path, remembered(agent, home, apply)))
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


def uninstall(ctx, keep_code=False):
    """keep_code: setup --remove, the code is the package's to remove."""
    for _, path, apply in configs(ctx, True):
        ctx.guard(path, apply, True)
    for home in ctx.targets('zsh', os.path.dirname(zshrc_path()), True):
        path = os.path.join(home, '.zshrc')
        ctx.guard(path, zshrc, path, False)
    if ctx.bad:  # an entry may be left that runs rxr-core: keep the code until it is gone
        ctx.failed = True
        for p in ctx.bad:
            print('%-40s %s' % (tilde(p), t('manual')), file=sys.stderr)
        if not keep_code:
            print(t('kept_code', tilde(DATA) + '/'), file=sys.stderr)
    else:
        if not keep_code:
            uninstall_code(ctx)
        remove_dirs(ctx)
    if not ctx.failed:
        ctx.clear()  # a failed target keeps its entry for the next try
    ctx.guard(MANIFEST, Ctx.save_manifest)
    kept(ctx)


def install(ctx, copy=True):
    """copy=False: setup, the code is already where DATA says."""
    if copy and not install_code(ctx):
        return False
    ctx.guard(zshrc_path(), zshrc, zshrc_path(), True)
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


def code_present():
    """setup: the files build wrote are in DATA; else say which one is missing."""
    for name, _ in FILES:
        if not os.path.isfile(os.path.join(DATA, name)):
            print(t('missing_code', tilde(os.path.join(DATA, name))), file=sys.stderr)
            return False
    return True


def build(dest, code, python):
    """Write the files rxr runs from into dest, as they will run from code: rxr-core names
    python in its first line, rxr-opencode.ts names code/rxr-core."""
    use_code(code)
    for name, mode in FILES:
        try:
            data = rendered(name, python)
            os.makedirs(dest, exist_ok=True)
            atomic(os.path.join(dest, name), data, mode)
        except (OSError, ValueError) as e:
            print('%-40s %s' % (tilde(os.path.join(dest, name)), t('failed', why(e))), file=sys.stderr)
            return 1
    return 0


# the words after each command: build DEST CODE
WORDS = {'install': 0, 'uninstall': 0, 'build': 2, 'setup': 0}


def parse(argv):
    """(command, dry, --python value or None, words, --remove), or None for a bad command line."""
    dry, remove, python, rest = False, False, None, []
    args = iter(argv)
    for a in args:
        if a == '--dry-run':
            dry = True
        elif a == '--remove':
            remove = True
        elif a == '--python':
            python = next(args, None)
            if python is None:
                return None
        elif a.startswith('--python='):
            python = a[len('--python='):]
        else:
            rest.append(a)
    cmd, words = (rest[0], rest[1:]) if rest else ('install', [])
    if WORDS.get(cmd) != len(words) or (remove and cmd != 'setup'):
        return None
    if python is not None and cmd not in ('install', 'build'):
        return None
    if cmd == 'build' and (dry or not all(w.startswith('/') for w in words)):
        return None
    return cmd, dry, python, words, remove


def main(argv):
    if argv[:1] in (['-h'], ['--help']):
        print(__doc__.strip())
        return 0
    parsed = parse(argv)
    if not parsed:
        print(t('usage'), file=sys.stderr)
        return 2
    cmd, dry, python, words, remove = parsed
    if cmd in ('install', 'build', 'setup') and not python_ok():
        print(t('old_python', '%d.%d' % sys.version_info[:2]), file=sys.stderr)
        return 1
    if cmd in ('install', 'build'):
        python = interpreter(python)
        if not python or not sources_present():
            return 1
    if cmd == 'build':
        return build(words[0], words[1], python)
    if cmd == 'setup':
        use_code(HERE)
        if not code_present():
            return 1
    try:
        ctx = Ctx(dry, python)
    except (OSError, ValueError) as e:
        print('%-40s %s' % (tilde(MANIFEST), t('failed', why(e))), file=sys.stderr)
        return 1
    if cmd == 'uninstall' or remove:
        uninstall(ctx, keep_code=cmd == 'setup')
    elif not install(ctx, copy=cmd == 'install'):
        return 1
    if dry:
        print(t('dry'))
    if ctx.failed:
        print(t('some_failed'), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
