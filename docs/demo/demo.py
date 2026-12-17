#!/usr/bin/python3 -IB
"""Demo world for rxr's README recording: the real rxr.zsh / rxr-core, fake everything else.

  demo.py init  ROOT              fake HOME, XDG dirs, agent stand-ins, a fake `rex`
  demo.py seed  ROOT              record two background panes, then "restart" them (SIGHUP)
  demo.py pane  ROOT NAME [--restart-after S] [--once]
                                  be a Rex pane: run an rxr shell in the pane's dir; when the
                                  shell dies of SIGHUP, print a caption and start a new one
  demo.py capture ROOT            drive the visible pane in a pty, print what the screen shows
  demo.py reap  ROOT              end any stand-in agent still running

Isolation: every shell runs under `env -i` with HOME / XDG_* / ZDOTDIR inside ROOT, PATH =
ROOT/bin + system dirs (no Homebrew, no version managers, so no real claude / codex / agy can
be found), a fake REX_BLOCK, and python3 -IB (no __pycache__). The stand-ins do only what rxr
can observe of an agent: a process named claude / codex / agy under the pane's shell, the
session files rxr checks, and a call to `rxr-core hook ...` with a hook payload.
The pane process detaches from its parent (double fork), so rxr's "nested inside another
agent" check never sees whatever launched the demo (an agent's shell, for instance).
"""
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import time
import uuid

REPO = os.environ.get('RXR_REPO') or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CORE = os.path.join(REPO, 'target', 'release', 'rxr-core')

# name: (tab, project dir under ~, agents whose session ids the pane gets)
PANES = {
    'webapp': ('webapp', 'code/webapp', ['claude']),
    'api':    ('api', 'code/api', ['codex']),
    'docs':   ('docs', 'code/docs', ['agy']),
}

STAND_IN = r'''#!@LIB@/@AGENT@ -f
# Demo stand-in for @AGENT@: a process with that name, the files rxr looks at, and the hook
# call the real agent would make. It never shows an agent UI.
emulate -L zsh
setopt extendedglob
agent=@AGENT@ sid= resume=
case $agent in
  (claude) [[ $1 == (-r|--resume) ]] && { sid=$2 resume=1 } || sid=$DEMO_CLAUDE_SID ;;
  (codex)  [[ $1 == resume ]] && { sid=$2 resume=1 } || sid=$DEMO_CODEX_SID ;;
  (agy)    [[ $1 == (-r|--resume|--conversation) ]] && { sid=$2 resume=1 } || sid=$DEMO_AGY_SID ;;
esac
hook() { print -r -- "$2" | "$DEMO_RXR_CORE" hook $agent $1 >/dev/null 2>&1 }
case $agent in
  (claude)
    proj=${PWD//[^A-Za-z0-9]/-}
    mkdir -p $HOME/.claude/sessions $HOME/.claude/projects/$proj
    : >> $HOME/.claude/projects/$proj/$sid.jsonl
    print -r -- '{"pid":'$$',"sessionId":"'$sid'","kind":"interactive","entrypoint":"cli","cwd":"'$PWD'"}' \
      > $HOME/.claude/sessions/$$.json
    hook start '{"session_id":"'$sid'","cwd":"'$PWD'","hook_event_name":"SessionStart"}' ;;
  (agy)
    a=$HOME/.gemini/antigravity-cli
    mkdir -p $a/presence $a/conversations
    : >> $a/presence/$sid.lock; : >> $a/conversations/$sid.db
    hook start '{"conversationId":"'$sid'","cwd":"'$PWD'"}' ;;
  (codex)
    hook start '{"session_id":"'$sid'","cwd":"'$PWD'","hook_event_name":"SessionStart"}' ;;
esac
case $agent in   # what rxr calls them, and what it calls their session ids
  (claude) name='Claude Code' idw=session ;;
  (codex)  name=Codex idw=session ;;
  (agy)    name=agy idw=conversation ;;
esac
# A small, generic mock screen, labelled as a stand-in in its own title. Not any agent's UI.
title="demo agent · stand-in for $name" ask='> add a health check endpoint'
rd='• Reading src/server.ts' ed='• Editing src/routes/health.ts' work='Working…' back='↻ resumed, picking up where it left off'
zmodload zsh/datetime
t0=$EPOCHREALTIME W=58 e=
C=$'\e[34m' D=$'\e[90m' G=$'\e[32m' Y=$'\e[33m' N=$'\e[0m'
row() {   # row TEXT [STYLE]: one box row, padded by display width
  printf '%s│%s %s%s%s%*s%s│%s\n' $C $N "$2" "$1" $N $(( W - 1 - ${(m)#1} )) '' $C $N
}
put() {   # put K TEXT [STYLE]: rewrite the box row K lines above the cursor
  print -rn -- $'\e['$1$'A\r'; row "$2" "$3"; (( $1 > 1 )) && print -rn -- $'\e['$(( $1 - 1 ))'B'
}
upto() { while (( EPOCHREALTIME - t0 < $1 )); do sleep 0.05; done }
spin() {  # spin UNTIL: a spinner on row 3 until UNTIL seconds after start
  local -a f=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏); local i=0 s
  while (( EPOCHREALTIME - t0 < $1 )); do
    s=$(( EPOCHREALTIME - t0 )); s=${s%%.*}
    put 3 "${f[i % 10 + 1]} $work ${s}s" $Y; (( i++ )); sleep 0.1
  done
}
trap 'print -rn -- $'"'"'\e[?25h'"'" EXIT
print -rn -- $'\e[?25l'
fill=$(( W - 3 - ${(m)#title} ))
printf '%s╭─ %s%s%s %s╮%s\n' $C $N "$title" $C ${(l:fill::─:)e} $N
for _ in 1 2 3 4 5 6 7; do row ''; done
printf '%s╰%s╯%s\n' $C ${(l:W::─:)e} $N
print -r -- "  $D$idw ${sid[1,8]}…$N"
if [[ -n $resume ]]; then             # the earlier conversation is back, then a note
  put 8 "$ask" $D; put 6 "$rd" $D; put 5 "$ed" $D
  upto 0.4; put 3 "$back" $G
  upto ${DEMO_RESUME_HOLD:-${DEMO_EXIT_AFTER:-2.2}}
else                                  # the first lines are filler: they come in quickly,
  upto 0.3; put 8 "$ask"              # ~0.35 s apart; the "Working…" line after them is
  upto 0.65; put 6 "$rd" $D           # what holds (until DEMO_RESTART_AFTER, rxr.tape's
  upto 1.0; put 5 "$ed" $D            # --restart-after), and gives time to glance above
  upto 1.35
  spin ${DEMO_RESTART_AFTER:-${DEMO_EXIT_AFTER:-4}}
fi
if [[ -n $DEMO_RESTART_AFTER ]]; then      # the Rex server goes away: the pane's shell is hung up
  trap - EXIT   # the pane goes dark: leave the cursor hidden
  : > $DEMO_HUP_FILE; kill -HUP $PPID; sleep 0.5; exit 0
fi
if [[ -n $DEMO_EXIT_AFTER || -n $resume ]]; then   # the user quits the agent
  [[ $agent == claude ]] && { hook end '{"session_id":"'$sid'","reason":"prompt_input_exit"}'; rm -f $HOME/.claude/sessions/$$.json }
  exit 0
fi
put 3 "⠿ $work" $Y
while :; do sleep 60; done
'''

TOOL = r'''#!/bin/zsh -f
# Demo stand-in for @TOOL@: one line of plausible output; `npm run dev` keeps running.
# Anything else git is asked (the prompt's branch / status lookups) goes to the real git, which
# sees only the demo HOME's gitconfig (GIT_CONFIG_NOSYSTEM, fake HOME / XDG_CONFIG_HOME).
case "@TOOL@ $*" in
  ("npm run dev")  print 'dev server on http://localhost:5173'; while :; do sleep 60; done ;;
  ("npm test")     print '42 passing' ;;
  ("git pull")     print 'Already up to date.' ;;
  ("git status")   print 'nothing to commit, working tree clean' ;;
  ("node --version"|"node -v") print v22.11.0 ;;
  (git\ *)         exec /usr/bin/git "$@" ;;
  (*)              print "[demo stand-in for @TOOL@]" ;;
esac
'''

REX = r'''#!/usr/bin/python3 -IB
# Demo stand-in for the rex CLI: answers the three queries rxr makes, from ROOT/rex.json.
import json, sys
w = json.load(open('@ROOT@/rex.json'))
a = [x for x in sys.argv[1:] if not x.startswith('--') and x not in ('3s',)]
if a[:1] == ['ls']:
    print(json.dumps({'sessions': [{'session_id': 's1', 'label': w['session']}]}))
elif a[:2] == ['session', 'inspect']:
    print(json.dumps({'windows': w['windows']}))
elif a[:2] == ['block', 'ls']:
    print(json.dumps({'blocks': [{'block_id': b} for b in w['blocks']]}))
else:
    sys.exit(1)
'''

CAPTION = [   # a title card on the emptied pane: (line, style) pairs, centred
    ('⟳  Rex server restarts', '1;31'), ("(simulated: the pane's shell is hung up)", '0;90'),
]
ZSHENV = 'unsetopt GLOBAL_RCS\n'  # no /etc/zshrc etc.
ZSHRC = r'''setopt interactivecomments
setopt no_hup   # a simulated restart hangs up the shell; no "jobs SIGHUPed" warning in frame
HISTFILE=$HOME/.zsh_history HISTSIZE=200 SAVEHIST=200
eval "$(starship init zsh)"   # the demo HOME's config: preset gruvbox-rainbow, prompt ends in ❯
source $DEMO_RXR_ZSH
if [[ -n $DEMO_SHOW_CURSOR ]]; then   # the restored pane: the title card hid the cursor
  _demo_cursor() {   # once, right after rxr's banner and with no delay, as the prompt is drawn
    precmd_functions=(${precmd_functions:#_demo_cursor})
    print -rn -- $'\e[?25h'
  }
  precmd_functions+=(_demo_cursor)
  unset DEMO_SHOW_CURSOR
fi
_demo_clock() { print -rP -- '%D{%H:%M:%S}' >> $DEMO_PROMPT_LOG }   # render.sh checks: all 09:41
precmd_functions+=(_demo_clock)
_demo_gap() { print }   # a blank line before each prompt, but not when Ctrl-L redraws it
precmd_functions+=(_demo_gap)
# Syntax highlighting as in a typical interactive zsh: zsh-syntax-highlighting from where it is
# installed (render.sh finds it), sourced last so it wraps every widget, with its default styles,
# as in Rex: commands green, arguments plain, `# ...` comments (rxr's prefilled native command)
# black + bold, which Rex and VHS both draw in bright black, the theme's gray.
[[ -r $DEMO_ZSH_HIGHLIGHT ]] && source $DEMO_ZSH_HIGHLIGHT
'''


def paths(root):
    home = os.path.join(root, 'home')
    return {'home': home, 'bin': os.path.join(root, 'bin'), 'lib': os.path.join(root, 'lib'),
            'zdot': os.path.join(root, 'zdot'), 'run': os.path.join(root, 'run'),
            'state': os.path.join(home, '.local/state'), 'config': os.path.join(home, '.config'),
            'data': os.path.join(home, '.local/share')}


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)
    os.chmod(path, mode)


def init(root):
    root = os.path.realpath(root)
    p = paths(root)
    if os.path.exists(os.path.join(root, 'world.json')):
        sys.exit('demo: %s already holds a demo world; use a fresh directory' % root)
    for d in ('bin', 'lib', 'zdot', 'run', 'state', 'config', 'data'):
        os.makedirs(p[d], exist_ok=True)
    world = {'panes': {}}
    for name, (tab, rel, agents) in PANES.items():
        os.makedirs(os.path.join(p['home'], rel), exist_ok=True)
        world['panes'][name] = {'block': 'block:' + str(uuid.uuid4()), 'dir': os.path.join(p['home'], rel),
                                'sids': {a: str(uuid.uuid4()) for a in agents}}
    write(os.path.join(root, 'world.json'), json.dumps(world, indent=1))
    tabs = []
    for name, (tab, _, _) in PANES.items():
        if tab not in tabs:
            tabs.append(tab)
    windows = []
    for tab in tabs:
        blocks = [{'block_id': world['panes'][n]['block']} for n, v in PANES.items() if v[0] == tab]
        layout = blocks[0] if len(blocks) == 1 else {'split': {'before': blocks[0], 'after': blocks[1]}}
        windows.append({'label': tab, 'layers': [{'layout': layout}]})
    write(os.path.join(root, 'rex.json'), json.dumps(
        {'session': 'work', 'windows': windows, 'blocks': [v['block'] for v in world['panes'].values()]}))
    for agent in ('claude', 'codex', 'agy'):
        os.symlink('/bin/zsh', os.path.join(p['lib'], agent))  # so `ps -o comm` says claude / codex / agy
        write(os.path.join(p['bin'], agent), STAND_IN.replace('@LIB@', p['lib']).replace('@AGENT@', agent), 0o755)
    for tool in ('npm', 'git', 'node'):
        write(os.path.join(p['bin'], tool), TOOL.replace('@TOOL@', tool), 0o755)
    write(os.path.join(p['bin'], 'rex'), REX.replace('@ROOT@', root), 0o755)
    prompt_setup(root, p, world)
    write(os.path.join(p['zdot'], '.zshenv'), ZSHENV)
    write(os.path.join(p['zdot'], '.zshrc'), ZSHRC)
    # rxr speaks English whatever the locale; and today's gc stamp, so no background gc runs
    # mid-recording
    subprocess.run([CORE, 'install', 'build', p['lib'], p['lib']], env=pane_env(root, world, 'webapp'), check=True)
    subprocess.run([CORE, 'config', 'set', 'lang', 'en'],
                   env=pane_env(root, world, 'webapp'), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    write(os.path.join(p['state'], 'rxr', '.gc-day'), time.strftime('%Y%m%d') + '\n')
    os.chmod(os.path.join(p['state'], 'rxr'), 0o700)
    print('demo world in %s' % root)


DEMO_USER = 'dev'
STARSHIP_TOP = '''command_timeout = 3000
add_newline = false   # the .zshrc prints the blank line instead, so a cleared screen starts on row 1
'''
GITCONFIG = '''[user]
\tname = dev
\temail = dev@example.com
[init]
\tdefaultBranch = main
[commit]
\tgpgsign = false
'''


def prompt_setup(root, p, world):
    """The prompt the demo shows: starship's built-in gruvbox-rainbow preset, ending in ❯, over
    project dirs that are git repos on main (webapp is a Node project, for the version segment)."""
    star = os.environ.get('DEMO_STARSHIP', '')
    if not (star and os.access(star, os.X_OK)):
        sys.exit('demo: starship not found (set DEMO_STARSHIP; render.sh does)')
    os.symlink(star, os.path.join(p['bin'], 'starship'))
    env = pane_env(root, world, 'webapp')
    conf = env['STARSHIP_CONFIG']
    subprocess.run([star, 'preset', 'gruvbox-rainbow', '-o', conf], env=env, check=True)
    with open(conf) as f:
        text = f.read()
    text = re.sub(r"(?m)^(success|error)_symbol = '\[[^\]]*\]", lambda m: "%s_symbol = '[❯]" % m.group(1), text)
    if text.count("_symbol = '[❯]") != 2:
        sys.exit('demo: starship preset changed shape; cannot set the ❯ prompt character')
    # the preset's olive green is dim on this background: the theme's bright green instead
    text, n = re.subn(r"(?m)^success_symbol = '\[❯\]\(bold fg:color_green\)'$", "success_symbol = '[❯](bold fg:#56d364)'", text)
    if n != 1:
        sys.exit('demo: starship preset changed shape; cannot recolour the ❯ prompt character')
    # starship's username comes from the account database, not $USER: show the demo name instead
    text, n = re.subn(r"(?m)^format = '\[\$user \]\(\$style\)'$", "format = '[%s ]($style)'" % DEMO_USER, text)
    if n != 1:
        sys.exit('demo: starship preset changed shape; cannot set the demo user name')
    write(conf, STARSHIP_TOP + text)
    write(os.path.join(p['home'], '.gitconfig'), GITCONFIG)
    git = ['/usr/bin/git', '-c', 'core.hooksPath=/dev/null']
    for d in sorted({v['dir'] for v in world['panes'].values()}):
        if d.endswith('/webapp'):
            write(os.path.join(d, 'package.json'), '{"name": "webapp", "private": true, "scripts": {"dev": "vite", "test": "vitest"}}\n')
        write(os.path.join(d, 'README.md'), '# %s\n' % os.path.basename(d))
        for cmd in (['init', '-q', '-b', 'main'], ['add', '-A'], ['commit', '-q', '-m', 'Initial commit']):
            subprocess.run(git + cmd, cwd=d, env=env, check=True, stdout=subprocess.DEVNULL)


def pane_env(root, world, name, extra=None):
    p = paths(root)
    pane = world['panes'][name]
    env = {
        'HOME': p['home'], 'PATH': p['bin'] + ':/usr/bin:/bin:/usr/sbin:/sbin',
        'TERM': os.environ.get('TERM', 'xterm-256color'), 'LANG': 'en_US.UTF-8',
        'XDG_STATE_HOME': p['state'], 'XDG_CONFIG_HOME': p['config'], 'XDG_DATA_HOME': p['data'],
        'ZDOTDIR': p['zdot'], 'REX_BLOCK': pane['block'], 'SHELL': '/bin/zsh', 'USER': DEMO_USER, 'LOGNAME': DEMO_USER,
        'STARSHIP_CONFIG': os.path.join(p['config'], 'starship.toml'),
        'STARSHIP_CACHE': os.path.join(p['home'], '.cache', 'starship'),
        'GIT_CONFIG_NOSYSTEM': '1',
        'DEMO_HUP_FILE': os.path.join(p['run'], name + '.hup'),
        'DEMO_PROMPT_LOG': os.path.join(p['run'], 'prompts.log'),
        'DEMO_RXR_ZSH': os.path.join(p['lib'], 'rxr.zsh'), 'DEMO_RXR_CORE': os.path.join(p['lib'], 'rxr-core'),
    }
    if 'TZ' in os.environ:   # render.sh's demo time zone: the clock reads 09:41
        env['TZ'] = os.environ['TZ']
    if 'DEMO_ZSH_HIGHLIGHT' in os.environ:   # render.sh: zsh-syntax-highlighting's script
        env['DEMO_ZSH_HIGHLIGHT'] = os.environ['DEMO_ZSH_HIGHLIGHT']
    if 'COLORTERM' in os.environ:
        env['COLORTERM'] = os.environ['COLORTERM']
    for agent, sid in pane['sids'].items():
        env['DEMO_%s_SID' % agent.upper()] = sid
    env.update(extra or {})
    return env


def load_world(root):
    with open(os.path.join(root, 'world.json')) as f:
        return json.load(f)


def detach():
    """Double fork: the caller waits for the grandchild, whose parent becomes launchd."""
    r, w = os.pipe()
    child = os.fork()
    if child:
        os.close(w)
        os.waitpid(child, 0)
        data = b''
        while True:
            chunk = os.read(r, 64)
            if not chunk:
                break
            data += chunk
        os._exit(int(data or b'1'))
    os.close(r)
    if os.fork():
        os._exit(0)
    return w


def pane(root, name, restart_after=None, once=False):
    root = os.path.realpath(root)
    world = load_world(root)
    w = detach()
    pidfile = os.path.join(paths(root)['run'], name + '.pid')
    extra = {'DEMO_RESTART_AFTER': restart_after} if restart_after else {}
    cwd = world['panes'][name]['dir']
    relay = False
    rc = 0
    while True:
        env = pane_env(root, world, name, extra)
        if relay:
            rc = relayed_shell(env, cwd, pidfile)
        else:
            sh = subprocess.Popen(['/bin/zsh', '-i'], env=env, cwd=cwd)
            write(pidfile, '%d\n' % sh.pid)
            rc = sh.wait()
        hup = os.path.join(paths(root)['run'], name + '.hup')
        hung = os.path.exists(hup)  # zsh exits 1 after a SIGHUP, so the stand-in leaves a mark
        if hung:
            os.remove(hup)
        signal.signal(signal.SIGTTOU, signal.SIG_IGN)
        try:
            os.tcsetpgrp(0, os.getpgrp())  # take the terminal back from the dead shell's job
        except OSError:
            pass
        if not hung or once:
            break
        title_card(CAPTION)
        # the restored pane: banner and prefilled prompt arrive together, as in a real restore
        # (only the cursor, hidden by the title card, is shown again); the resumed stand-in
        # stays up for the payoff hold
        extra = {'DEMO_SHOW_CURSOR': '1', 'DEMO_RESUME_HOLD': '5.4'}
        relay = True
    os.write(w, b'%d' % (0 if rc == 0 or hung else 1))
    os._exit(0)


# The turn, paced so it registers: the pane goes dark and stays dark for a beat (the cut), the
# title card holds long enough to read twice, then a shorter dark beat before the new shell.
# The card must stay shorter than the hero hold in rxr.tape (keycap.py finds Enter by the
# longest still stretch).
CARD_DARK_BEFORE, CARD_HOLD, CARD_DARK_AFTER = 0.8, 4.0, 0.5


def title_card(lines):
    """The pane goes dark (the agent is gone), then a centred caption, then dark again."""
    out = sys.stdout
    out.write('\033[?25l\033[H\033[2J')
    out.flush()
    time.sleep(CARD_DARK_BEFORE)
    cols, rows = os.get_terminal_size(1)
    top = max(1, (rows - len(lines)) // 2)
    for i, (text, style) in enumerate(lines):
        col = max(1, (cols - len(text)) // 2 + 1)
        out.write('\033[%d;%dH\033[%sm%s\033[0m' % (top + i, col, style, text))
    out.flush()
    time.sleep(CARD_HOLD)
    out.write('\033[H\033[2J')
    out.flush()
    time.sleep(CARD_DARK_AFTER)


def relayed_shell(env, cwd, pidfile):
    """The restored pane's shell, behind a plain pty relay that drops one thing: the blank line
    rxr's banner starts with, so on the cleared pane the banner sits on the first row instead of
    under an empty one. Everything else passes through unchanged."""
    import fcntl, termios, tty
    size = fcntl.ioctl(1, termios.TIOCGWINSZ, b'\0' * 8)
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, size)
        os.chdir(cwd)
        os.execve('/bin/zsh', ['/bin/zsh', '-i'], env)
    write(pidfile, '%d\n' % pid)
    saved = termios.tcgetattr(0)
    tty.setraw(0)
    head, lead = b'', True
    try:
        while True:
            r, _, _ = select.select([0, fd], [], [])
            if 0 in r:
                try:
                    data = os.read(0, 4096)
                except OSError:
                    break
                if not data:
                    break
                os.write(fd, data)
            if fd in r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                if lead:
                    head += data
                    if b'\n' not in head:
                        continue
                    i = head.index(b'\n')
                    before = head[:i]
                    # zsh's PROMPT_SP mark (an inverse %, spaces, CRs) may come first: harmless
                    bare = re.sub(rb'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]|\x1b[=>78]', b'', before)
                    if not bare.strip(b'% \r'):
                        head = before + head[i + 1:]   # the line feed only: the CR before it stays
                    data, head, lead = head, b'', False
                os.write(1, data)
    finally:
        try:
            termios.tcsetattr(0, termios.TCSADRAIN, saved)
        except termios.error:
            pass
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


# ---------------------------------------------------------------- pty driver

class Term:
    """A pane wrapper in a pty, typed into like a person would."""

    def __init__(self, root, name, *flags):
        self.out = b''
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execv('/usr/bin/python3', ['/usr/bin/python3', '-IB', os.path.abspath(__file__), 'pane', os.path.realpath(root), name] + list(flags))
        import fcntl, struct, termios
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 118, 0, 0))

    def read(self, secs):
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], max(0, end - time.time()))
            if not r:
                break
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.out += chunk

    def wait_for(self, pattern, secs=15):
        end = time.time() + secs
        while time.time() < end:
            if re.search(pattern, self.out):
                return True
            self.read(0.2)
        return False

    def type(self, text, enter=True):
        for ch in text:
            os.write(self.fd, ch.encode())
            time.sleep(0.03)
        if enter:
            os.write(self.fd, b'\r')

    def mark(self):
        self.out = b''

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


PROMPT = rb'\xe2\x9d\xaf'  # ❯


def seed(root):
    """Two more panes that were busy when the Rex server went away. Plain timing, real hooks."""
    root = os.path.realpath(root)
    world = load_world(root)
    run = paths(root)['run']
    script = {
        'docs': ['agy'],
        'api': ['codex resume ' + world['panes']['api']['sids']['codex']],
    }
    for name, cmds in script.items():
        term = Term(root, name, '--once')
        term.wait_for(PROMPT)
        for cmd in cmds:
            term.mark()
            term.type(cmd)
            time.sleep(1.2 if cmd != 'claude' else 2.0)
            term.read(0.3)
        with open(os.path.join(run, name + '.pid')) as f:
            os.kill(int(f.read()), signal.SIGHUP)   # the restart: the shell first, so no precmd
        term.read(0.5)
        term.close()                                # then the pty: its job is hung up too
        os.waitpid(term.pid, 0)
    reap(root)
    print('seeded')


def reap(root):
    """Backstop: end every stand-in still running (agents under ROOT/lib, tools such as the
    `npm run dev` loop under ROOT/bin, which survives the hang-up) and their `sleep` children."""
    p = paths(os.path.realpath(root))
    prefixes = (p['lib'] + '/', p['bin'] + '/')
    out = subprocess.run(['ps', '-A', '-o', 'pid=,ppid=,args='], capture_output=True, text=True).stdout
    procs = []
    for line in out.splitlines():
        pid, ppid, args = (line.split(None, 2) + ['', ''])[:3]
        procs.append((int(pid), int(ppid), args))
    doomed = {pid for pid, _, args in procs if any(t.startswith(prefixes) for t in args.split()[:3])}
    doomed |= {pid for pid, ppid, args in procs if ppid in doomed and args.split()[:1] in (['sleep'], ['/bin/sleep'])}
    for pid in doomed:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    return len(doomed)


def clean(raw):
    """Screen text of pty output: colors and cursor moves out, CR / BS applied per line."""
    s = raw.decode('utf-8', 'replace')
    s = re.sub(r'\x1b\][^\x07]*\x07', '', s)            # OSC
    s = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', s)        # CSI
    s = re.sub(r'\x1b[=>]', '', s)
    lines = []
    for line in s.replace('\r\n', '\n').split('\n'):
        buf = []
        for part in line.split('\r'):
            cur = []
            for ch in part:
                if ch == '\b':
                    cur = cur[:-1]
                elif ch >= ' ':
                    cur.append(ch)
            seg = ''.join(cur)
            buf = list(seg) + buf[len(seg):]
        lines.append(''.join(buf).rstrip())
    return '\n'.join(lines)


def capture(root):
    root = os.path.realpath(root)
    term = Term(root, 'webapp', '--restart-after', '2')
    term.wait_for(PROMPT)
    show = []
    term.mark()
    term.type('claude')
    term.wait_for(rb'Before Rex restarted', 15)
    term.read(1.5)
    show.append(('after the restart: banner + prefilled line', term.out))
    term.mark()
    os.write(term.fd, b'\x03')        # Ctrl-C: clear the prefilled line
    term.read(0.5)
    term.type('rxr')
    term.read(2.0)
    show.append(('rxr', term.out))
    term.mark()
    os.write(term.fd, b'\r')          # Enter on what rxr prefilled
    term.read(3.0)
    show.append(('Enter on the prefilled line', term.out))
    term.mark()
    term.type('rxr -a')
    term.read(3.0)
    show.append(('rxr -a', term.out))
    os.write(term.fd, b'exit\r')
    term.read(0.5)
    term.close()
    os.waitpid(term.pid, 0)
    reap(root)
    for title, raw in show:
        print('===== %s =====' % title)
        print(clean(raw).strip('\n'))
        print()


def main(argv):
    if len(argv) >= 2 and argv[0] == 'init':
        return init(argv[1])
    if len(argv) >= 2 and argv[0] == 'seed':
        return seed(argv[1])
    if len(argv) >= 3 and argv[0] == 'pane':
        flags = argv[3:]
        ra = flags[flags.index('--restart-after') + 1] if '--restart-after' in flags else None
        return pane(argv[1], argv[2], ra, '--once' in flags)
    if len(argv) >= 2 and argv[0] == 'reap':
        print('reaped %d' % reap(argv[1]))
        return
    if len(argv) >= 2 and argv[0] == 'capture':
        return capture(argv[1])
    sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
