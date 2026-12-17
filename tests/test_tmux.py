"""End to end in an isolated tmux server: install into a fake HOME, run a fake Claude in a
pane, "restart" by killing the pane, and look at what the new shell shows.

The tmux server gets its own socket (-L, under the sandbox's TMUX_TMPDIR), no config file,
and an environment built from scratch. Being a daemon, it also keeps the process ancestry of
the panes free of the agent that may be running these tests.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import unittest

from helpers import BLOCK_A, BLOCK_B, SID_A, TIME_RE, Sandbox

TMUX = shutil.which('tmux')
PROMPT = 'rxr-test$ '
# the shells here run without interactivecomments, so rxr.zsh drops the '# claude ...' comment
RESUME_LINE = 'rxr resume %s' % SID_A

FAKE_CLAUDE = r'''
sid=$1
mkdir -p $HOME/.claude/sessions $HOME/.claude/projects/p
print -r -- '{"sessionId":"'$sid'","pid":'$$',"kind":"interactive","entrypoint":"cli","cwd":"'$PWD'"}' >| $HOME/.claude/sessions/$$.json
: >| $HOME/.claude/projects/p/$sid.jsonl
print -r -- '{"session_id":"'$sid'","cwd":"'$PWD'"}' | %(start)s
print -r -- FAKE-CLAUDE-READY
read -r line
print -r -- '{"session_id":"'$sid'","cwd":"'$PWD'","reason":"prompt_input_exit"}' | %(end)s
rm -f $HOME/.claude/sessions/$$.json
print -r -- FAKE-CLAUDE-DONE
'''


@unittest.skipUnless(TMUX, 'tmux not installed')
class Tmux(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sb = cls.sb = Sandbox()
        try:
            with open(os.path.join(sb.home, '.zshenv'), 'w') as f:
                # nothing from /etc/zsh*: Ubuntu's zshrc runs compinit, which stops at a prompt
                f.write('unsetopt GLOBAL_RCS\n')
            with open(os.path.join(sb.home, '.zshrc'), 'w') as f:
                # history in memory only: each shell's own lines show what rxr added
                f.write("PS1='%s'\nunsetopt beep\nunset HISTFILE\n" % PROMPT)
            os.makedirs(os.path.join(sb.home, '.claude'))
            rc, out, err = sb.install()
            assert rc == 0, err
            with open(os.path.join(sb.home, '.claude', 'settings.json')) as f:
                hooks = json.load(f)['hooks']
            cmd = {ev: hooks[ev][-1]['hooks'][0]['command'] for ev in ('SessionStart', 'SessionEnd')}
            cls.fake = os.path.join(sb.root, 'fc.zsh')
            with open(cls.fake, 'w') as f:
                f.write(FAKE_CLAUDE % {'start': cmd['SessionStart'], 'end': cmd['SessionEnd']})
            os.symlink('/bin/zsh', os.path.join(sb.bin, 'claude'))
            cls.sock = 'rxrtest-%d-%s' % (os.getpid(), secrets.token_hex(3))
            cls.tenv = dict(sb.env, TMUX_TMPDIR=sb.root)
            # the server is a daemon: if this process dies before tearDownClass (killed,
            # interrupted), the idle pane sees it go and stops the server (its parent)
            cls.tmux('new-session', '-d', '-s', 't', '-x', '200', '-y', '50', '-n', 'idle',
                     'while kill -0 %d 2>/dev/null; do sleep 1; done; kill $PPID' % os.getpid())
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            if getattr(cls, 'sock', None):
                subprocess.run([TMUX, '-L', cls.sock, 'kill-server'], env=cls.tenv,
                               capture_output=True, timeout=10)
        finally:
            cls.sb.cleanup()  # the socket lives in the sandbox too

    @classmethod
    def tmux(cls, *args):
        p = subprocess.run([TMUX, '-L', cls.sock, '-f', '/dev/null'] + list(args), env=cls.tenv,
                           capture_output=True, text=True, timeout=10)
        if p.returncode != 0:
            raise AssertionError('tmux %s: %s' % (args[0], p.stderr.strip()))
        return p.stdout

    # ------------------------------------------------------------ pane helpers

    def open(self, name, block):
        # without TMUX: rxr.zsh ignores a REX_BLOCK inherited into tmux, and here tmux
        # stands in for Rex itself
        self.tmux('new-window', '-d', '-t', 't', '-n', name, '-e', 'REX_BLOCK=' + block,
                  '-c', self.sb.home, '/usr/bin/env', '-u', 'TMUX', '/bin/zsh', '-i')
        self.wait(name, lambda s: PROMPT.strip() in s)

    def close(self, name):
        """Reopen a restored pane only after its previous shell has exited."""
        shell = int(self.tmux('display', '-p', '-t', 't:' + name, '#{pane_pid}'))
        self.tmux('kill-window', '-t', 't:' + name)
        # kill-window returns before zsh necessarily processes SIGHUP. A live
        # previous shell tells the next prompt it is a nested shell.
        self.wait_dead(shell)

    def screen(self, name):
        return self.tmux('capture-pane', '-p', '-J', '-t', 't:' + name)

    @staticmethod
    def prompt_line(screen):
        """Inspect the same capture that wait() returns to the caller."""
        lines = [ln for ln in screen.splitlines() if ln.startswith(PROMPT.strip())]
        return lines[-1][len(PROMPT):] if lines else None

    def wait(self, name, pred, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.screen(name)
            if pred(s):
                return s
            time.sleep(0.1)
        self.fail('timeout in window %s; screen:\n%s' % (name, self.screen(name)))

    def type(self, name, text, enter=True):
        self.tmux('send-keys', '-t', 't:' + name, '-l', text)
        if enter:
            self.tmux('send-keys', '-t', 't:' + name, 'Enter')

    def key(self, name, key):
        self.tmux('send-keys', '-t', 't:' + name, key)

    def history(self, name, tag):
        """Lines of the shell's history equal to the resume line (typed with a leading
        space, which rxr does not record)."""
        out = os.path.join(self.sb.root, 'hist-%s.txt' % tag)
        self.type(name, ' print -rl -- "${(@v)history}" >| %s; print -r -- HIST-DONE-%s' % (out, tag))
        self.wait(name, lambda s: ('\nHIST-DONE-%s' % tag) in s)
        with open(out, encoding='utf-8') as f:
            return [ln for ln in f.read().splitlines() if ln == RESUME_LINE]

    def wait_dead(self, pid, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail('pid %d survived the pane' % pid)

    # ------------------------------------------------------------ the story

    def test_restart_story(self):
        sb = self.sb
        # 1. a Claude session in pane A is recorded by the installed hook
        self.open('a', BLOCK_A)
        shell = int(self.tmux('display', '-p', '-t', 't:a', '#{pane_pid}'))
        self.type('a', 'claude -f %s %s' % (self.fake, SID_A))
        self.wait('a', lambda s: '\nFAKE-CLAUDE-READY' in s)
        rows = sb.read_rows(BLOCK_A)
        self.assertEqual(len(rows), 1)
        key, t0, _, state, _, kind, sid, spid, apid = rows[0][:9]
        self.assertEqual((kind, sid, state, spid), ('claude', SID_A, 'run', str(shell)))
        claude = int(apid)

        # 2. resuming it from pane B is refused: it is still running in A
        self.open('b', BLOCK_B)
        self.type('b', 'rxr resume ' + SID_A[:8])
        s = self.wait('b', lambda s: 'It is running in:' in s)
        self.assertIn('already running', s)
        self.assertIn('It is running in: pane aaaaaaaa', s)

        # 3. restart: banner, prefill, one history line
        self.close('a')
        self.wait_dead(claude)
        self.open('a', BLOCK_A)
        s = self.wait('a', lambda s: RESUME_LINE in (self.prompt_line(s) or ''))
        self.assertIn('Before Rex restarted, this pane was running', s)
        self.assertIn('Claude Code  session a1000000  interrupted by restart  (last seen ', s)
        self.assertRegex(s, r'\(last seen \d\d-\d\d \d\d:\d\d:\d\d\)')
        self.key('a', 'C-c')
        self.wait('a', lambda s: self.prompt_line(s) == '')
        self.assertEqual(len(self.history('a', 1)), 1)

        # 4. second restart: prefilled again, history not written twice
        self.close('a')
        self.open('a', BLOCK_A)
        self.wait('a', lambda s: RESUME_LINE in (self.prompt_line(s) or ''))
        self.key('a', 'C-c')
        self.wait('a', lambda s: self.prompt_line(s) == '')
        self.assertEqual(self.history('a', 2), [])

        # 5. `rxr` lists and prefills; Enter resumes (the fake claude can't, and exits 1)
        self.type('a', 'rxr')
        s = self.wait('a', lambda s: RESUME_LINE in (self.prompt_line(s) or ''))
        self.assertIn('← prefilled', s)
        self.assertRegex(s, r'1  \d\d-\d\d \d\d:\d\d:\d\d  Claude Code  interrupted')
        self.key('a', 'Enter')
        self.wait('a', lambda s: 'rxr: resuming Claude Code %s' % SID_A in s and self.prompt_line(s) == '')
        rows = sb.read_rows(BLOCK_A)
        mine = [r for r in rows if r[5] == 'claude']
        self.assertEqual(len(mine), 1, rows)
        self.assertTrue(mine[0][12].startswith('rxr resume '))
        self.assertEqual(mine[0][13], '2', 'the resumed run counts into the same row')
        self.key('a', 'C-l')
        self.type('a', 'rxr')
        s = self.wait('a', lambda s: '×2' in s and self.prompt_line(s) == RESUME_LINE)
        self.assertIn('session a1000000 ×2', s)
        self.key('a', 'C-c')
        self.wait('a', lambda s: self.prompt_line(s) == '')

        # 6. last entry a plain command: list commands, no prefill
        for cmd in ('true', 'true', 'false'):
            self.type('a', cmd)
        self.type('a', 'sleep 300')
        self.wait('a', lambda s: sum(1 for r in sb.read_rows(BLOCK_A) if r[12] == 'sleep 300') == 1)
        self.close('a')
        self.open('a', BLOCK_A)
        s = self.wait('a', lambda s: 'sleep 300' in s)
        self.assertIn('recent commands in this pane', s)
        self.assertIn('Earlier: Claude Code session a1000000 ×2 (exited); type rxr to see it', s)
        body = [ln for ln in s.splitlines() if TIME_RE.search(ln)]
        self.assertEqual([re.split(r'  +', ln)[-1] for ln in body[:2]], ['true ×2', 'false'])
        self.assertIn('interrupted by restart', body[2])
        time.sleep(0.5)
        self.assertEqual(self.prompt_line(self.screen('a')), '', 'nothing prefilled after a plain command')
        self.assertEqual(self.history('a', 3), [])

        # 7. normal exit: the end hook marks the session exited
        self.type('a', 'claude -f %s %s' % (self.fake, SID_A))
        self.wait('a', lambda s: s.count('FAKE-CLAUDE-READY') >= 1)
        self.type('a', 'exit')
        self.wait('a', lambda s: '\nFAKE-CLAUDE-DONE' in s)
        self.close('a')
        self.open('a', BLOCK_A)
        self.wait('a', lambda s: 'exited normally' in s and self.prompt_line(s) == '')
        self.assertEqual(len(self.history('a', 4)), 1, 'a new run of the session: its resume line goes to history again')


if __name__ == '__main__':
    unittest.main()
