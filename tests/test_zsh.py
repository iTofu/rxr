"""rxr.zsh without a terminal: preexec / finish write the record the way rxr-core reads it."""
import fcntl
import filecmp
import os
import pty
import select
import signal
import stat
import subprocess
import time
import unittest

from helpers import ANSI, BLOCK_A, CORE, DEAD, SID_A, SID_C, Sandbox, row

OC = 'ses_0123456789abABCDEFGHIJKLMN'  # an opencode session id

RUN = '''
source "$RXR_ZSH"
for c rc in "$@"; do
  _rxr_preexec "$c" "$c" "$c"
  [[ -n $_rxr_cur ]] && _rxr_finish $_rxr_cur $rc
  _rxr_cur=
done
'''


class Zsh(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.cleanup()

    def zsh(self, script, *args, interactive=True, **kw):
        flags = '-fic' if interactive else '-fc'
        return self.sb.run(['/bin/zsh', flags, script, 'zsh'] + list(args),
                           env=dict({'RXR_ZSH': self.sb.zsh_src}, **kw.pop('env', {})), **kw)

    def test_keeps_the_newest_three_commands(self):
        args = []
        for i in range(5):
            args += ['echo %d' % i, '0']
        args[-1] = '1'
        rc, out, err = self.zsh(RUN, *args)
        self.assertEqual(rc, 0, err)
        rows = self.sb.read_rows()
        self.assertEqual([r[12] for r in rows], ['echo 2', 'echo 3', 'echo 4'])
        self.assertTrue(all(len(r) == 14 and r[13] == '1' for r in rows))
        self.assertEqual([r[3] for r in rows], ['exit'] * 3)
        self.assertEqual(rows[-1][4], '1')
        now = int(time.time())
        for r in rows:
            self.assertTrue(r[1].isdigit() and abs(int(r[1]) - now) < 60, 'whole seconds')
            self.assertRegex(r[0], r'^\d+\.\d+$')

    def test_same_command_same_dir_is_one_row(self):
        self.zsh(RUN, 'git status', '0', 'git status', '1', 'git status', '0')
        rows = self.sb.read_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][12], rows[0][13], rows[0][3], rows[0][4]), ('git status', '3', 'exit', '0'))

    def test_same_command_other_dir_stays_apart(self):
        a, b = os.path.join(self.sb.root, 'a'), os.path.join(self.sb.root, 'b')
        os.makedirs(a)
        os.makedirs(b)
        script = RUN.replace('  _rxr_preexec', "  [[ $c == 'cd '* ]] && { eval $c; continue }\n  _rxr_preexec")
        self.zsh(script, 'cd ' + a, '0', 'make', '0', 'cd ' + b, '0', 'make', '0', 'cd ' + a, '0', 'make', '0')
        rows = self.sb.read_rows()
        self.assertEqual([(r[9], r[13]) for r in rows], [(b, '1'), (a, '2')])

    def test_distinct_commands_capped_at_three(self):
        self.zsh(RUN, *[x for c in 'abacda' for x in ('echo ' + c, '0')])
        rows = self.sb.read_rows()
        self.assertEqual([(r[12], r[13]) for r in rows], [('echo c', '1'), ('echo d', '1'), ('echo a', '3')])

    def test_merge_is_literal_and_carries_old_counts(self):
        self.sb.write_records(['\t'.join(['h1.1', '100', '100', 'exit', '0', 'cmd', '-', '1', '-', self.sb.home,
                                           '-', '-', 'ls', '4']),
                               '\t'.join(['1.2', '101', '101', 'exit', '0', 'cmd', '-', '1', '-', self.sb.home,
                                           '-', '-', 'ls *'])])
        self.zsh(RUN, 'ls', '0', 'ls ?', '0')
        rows = self.sb.read_rows()
        self.assertEqual([(r[12], r[13:]) for r in rows], [('ls *', []), ('ls', ['5']), ('ls ?', ['1'])])

    def test_last_record_without_newline_survives_next_command(self):
        previous = row('111.1', 100, cmd='make', cwd=self.sb.home)
        os.makedirs(self.sb.state)
        with open(self.sb.path(), 'w') as f:
            f.write(previous)
        self.zsh(RUN, 'ls', '0')
        self.assertEqual(self.sb.read_rows()[0], previous.split('\t'))

    def test_at_most_ten_rows(self):
        args = []
        for i in range(12):
            args += ['aider --n %d' % i, '0']
        self.zsh(RUN, *args)
        rows = self.sb.read_rows()
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[-1][12], 'aider --n 11')
        self.assertEqual({r[5] for r in rows}, {'aider'})

    def test_leading_space_and_rxr_are_not_recorded(self):
        self.zsh(RUN, ' secret thing', '0', 'rxr -a', '0', 'rxr resume x', '0')
        rows = self.sb.read_rows()
        self.assertEqual([r[12] for r in rows], ['rxr resume x'])

    def test_signal_is_recorded(self):
        self.zsh(RUN, 'sleep 100', '143')
        self.assertEqual(self.sb.read_rows()[0][3:5], ['sig', '143'])

    def test_state_dir_is_private_and_xdg(self):
        self.zsh(RUN)
        st = os.stat(self.sb.state)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)
        self.assertTrue(self.sb.state.startswith(self.sb.root + '/xdg/'))

    def test_relative_xdg_state_home_is_ignored(self):
        self.zsh(RUN, 'ls', '0', env={'XDG_STATE_HOME': 'relative/dir'})
        self.assertTrue(os.path.isfile(os.path.join(self.sb.home, '.local/state/rxr', BLOCK_A[6:])))

    def test_only_interactive_rex_shells(self):
        rc, out, err = self.zsh('source "$RXR_ZSH"; print ${+_rxr_file}', interactive=False)
        self.assertEqual(out.strip(), '0')
        rc, out, err = self.zsh('source "$RXR_ZSH"; print ${+_rxr_file}', block=None)
        self.assertEqual(out.strip(), '0')
        rc, out, err = self.zsh('source "$RXR_ZSH"; print ${+_rxr_file}')
        self.assertEqual(out.strip(), '1')

    def test_odd_block_id_is_not_a_pane(self):
        for block in ('block:../escape', 'block:a.b', 'block:-x', 'block:', 'rxrtest-aaaaaaaa'):
            rc, out, err = self.zsh('source "$RXR_ZSH"; print ${+_rxr_file}', block=block)
            self.assertEqual(out.strip(), '0', block)
        self.assertFalse(os.path.exists(self.sb.state))

    def test_runs_the_built_core_next_to_the_shell_script(self):
        self.assertTrue(filecmp.cmp(CORE, self.sb.core_bin, shallow=False))
        rc, version, err = self.sb.core('version')
        self.assertEqual(rc, 0, err)
        self.assertRegex(version, r'^rxr \d+\.\d+\.\d+')
        self.sb.fake('rxr-core', '#!/bin/sh\nexit 42\n')
        rc, out, err = self.zsh('source "$RXR_ZSH"; print -r -- $_rxr_bin; rxr --version',
                                env={'PATH': self.sb.bin})
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, self.sb.core_bin + '\n' + version)

    def test_core_keeps_the_name_of_a_symlinked_dir(self):
        """Sourced through Homebrew's opt/rxr symlink, rxr-core is named through it too:
        `brew upgrade` deletes the directory the symlink pointed to, not the symlink."""
        link = os.path.join(self.sb.root, 'opt')
        os.symlink(self.sb.code, link)
        rc, out, err = self.zsh('source "$LINK/rxr.zsh"; print -r -- $_rxr_bin', env={'LINK': link})
        self.assertEqual(out.strip(), os.path.join(link, 'rxr-core'), err)

    def test_setup_and_config_go_to_the_core(self):
        fake = self.sb.fake('fake-core', '#!/bin/sh\nprintf "%s|" "$@"; echo\n')
        rc, out, err = self.zsh('source "$RXR_ZSH"; _rxr_bin=$FAKE; rxr setup --remove; rxr config get lang',
                                env={'FAKE': fake})
        self.assertEqual(out.splitlines(), ['setup|--remove|', 'config|get|lang|'], err)

    def test_rex_restore_wrapper(self):
        script = '''
source "$RXR_ZSH"
f=( "${(@ps:\t:)$(<$_rxr_file)}" )
print -r -- "$f[4]|$f[8]|$f[13]|$$"
_rxr_boot_check
f=( "${(@ps:\t:)$(<$_rxr_file)}" )
print -r -- "$f[4]|$f[5]"
'''
        rc, out, err = self.sb.run(['/bin/zsh', '-fic', script, 'rex-run', '/bin/zsh', '-zsh', 'sleep', '1'],
                                   env={'RXR_ZSH': self.sb.zsh_src})
        first, second = out.strip().split('\n')
        state, spid, cmd, pid = first.split('|')
        self.assertEqual((state, cmd, spid), ('run', 'sleep 1', pid))
        self.assertEqual(second, 'exit|-', 'the exec\'d shell closes what the wrapper ran')

    def test_secret_looking_line_is_stored_masked(self):
        self.zsh(RUN, 'export API_TOKEN=abc123', '0')
        self.assertEqual(self.sb.read_rows()[0][12], 'export [hidden]')
        self.assertNotIn(b'abc123', self.sb.read_bytes())

    def test_masking_agrees_with_rxr_core(self):
        samples = ['ls -la', 'git log --oneline', 'claude --resume ' + SID_A, 'rxr resume ' + SID_A,
                   'export API_TOKEN=abc123', 'FOO=1 curl -u a:b https://x/' + 'A' * 24,
                   'mysql --password=hunter2', 'echo PassWord', 'ssh-add ~/.ssh/id', 'echo ' + 'b' * 19,
                   'opencode -s ' + OC, 'rxr resume %s  # opencode -s %s' % (OC, OC), 'curl ses_' + 'A' * 50,
                   'curl -H X:ses_' + 'Ab3' * 10, 'curl ' + 'A' * 15 + SID_A, 'curl %sBBBBBBBBBB' % SID_A,
                   'curl Xses_' + 'a' * 26, 'curl ses_%s_%s' % ('a' * 26, 'b' * 26), 'curl -H X:' + OC,
                   'x=%s_y' % OC, '%s-%s' % (OC, OC), 'echo %s,%s' % (SID_A, SID_C), 'echo "%s"' % OC,
                   OC + 'AAAAAAAAAAAAAAAAAAAA', 'echo ' + OC + ' ' + 'c' * 19]
        script = r'''
source "$RXR_ZSH"
local -a lines f
for c in "$@"; do
  _rxr_preexec "$c" "$c" "$c"
  lines=( "${(@f)$(<$_rxr_file)}" ); f=( "${(@ps:\t:)lines[-1]}" )
  print -r -- "$f[13]"
done
'''
        rc, out, err = self.zsh(script, *samples)
        self.assertEqual(rc, 0, err)
        stored = out.splitlines()
        self.assertEqual(len(stored), len(samples), err)
        # Feed the original, unmasked text to the full-width command field of
        # an agent banner. A known ID prevents native resume detection.
        self.sb.transcript(SID_C)
        for cmd, got in zip(samples, stored):
            with self.subTest(cmd=cmd):
                self.sb.write_records([row('777.1', 100, kind='claude', sid=SID_C, state='unk', cmd=cmd)])
                rc, out, err = self.sb.core('boot')
                self.assertEqual((rc, out), (0, ''), err)
                fields = [line.split(None, 1)[1] for line in err.splitlines() if line.startswith('  command ')]
                self.assertEqual(len(fields), 1, err)
                shown = fields[0]
                if shown.endswith(' [arguments hidden]'):
                    self.assertEqual(got, shown.removesuffix(' [arguments hidden]') + ' [hidden]')
                else:
                    self.assertEqual(shown, cmd.split('  # ', 1)[-1])
                    self.assertEqual(got, cmd)

    def test_finish_waits_for_the_lock_rxr_core_holds(self):
        """rxr-core holds the pane's lock for a load, change and save; precmd's finish waits
        for it instead of writing in between and having its exit status undone."""
        import threading
        # Let the Rust writer create the lock, then hold the same POSIX lock
        # across a controlled read/write interval while the shell finishes.
        self.sb.transcript(SID_A)
        self.sb.write_records([row('h5.1', 101, kind='claude', sid=SID_A, state='run')])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(rc, 0, err)
        self.assertIn('H\trxr resume ' + SID_A, out)
        lock = os.path.join(self.sb.state, '.lock-' + BLOCK_A[6:])
        self.sb.write_records([row('777.1', 100, state='run', spid=777, cmd='make')])
        done = []
        script = 'source "$RXR_ZSH"; _rxr_finish 777.1 2'
        with open(lock, 'r+b') as guard:
            fcntl.lockf(guard, fcntl.LOCK_EX)
            entries = self.sb.read_bytes().decode().splitlines()
            th = threading.Thread(target=lambda: done.append(self.zsh(script)))
            th.start()
            time.sleep(0.5)  # zsh waits meanwhile
            self.assertEqual(done, [], 'still waiting for the lock')
            entries.append(row('h5.1', 101, kind='pi', sid=SID_A, state='run', spid=777, apid=5, cmd='make', n=1))
            self.sb.write_records(entries)
        th.join(10)
        self.assertFalse(th.is_alive())
        self.assertEqual(done[0][0], 0, done[0][2])
        rows = self.sb.read_rows()
        self.assertEqual([(r[0], r[3], r[4]) for r in rows], [('777.1', 'exit', '2'), ('h5.1', 'run', '0')],
                         'both changes are there')
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)

    def test_a_stuck_lock_does_not_hang_the_prompt(self):
        self.sb.write_records([row('777.1', 100, state='run', spid=777, cmd='make')])
        lock = os.path.join(self.sb.state, '.lock-' + BLOCK_A[6:])
        h = subprocess.Popen(['/bin/zsh', '-fc', 'zmodload zsh/system; : >> $1; zsystem flock $1; print held; sleep 30',
                              'zsh', lock], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(h.stdout.readline(), 'held\n')
            t = time.monotonic()
            rc, out, err = self.zsh('source "$RXR_ZSH"; _rxr_finish 777.1 0')
            waited = time.monotonic() - t
        finally:
            h.kill()
            h.wait()
            h.stdout.close()
        self.assertEqual(rc, 0, err)
        self.assertLess(waited, 3)
        self.assertEqual(self.sb.read_rows()[0][3], 'exit', 'written without the lock after a second')

    def test_ctrl_c_in_rxr_resume_leaves_130(self):
        """Ctrl-C during the holder check returns 130 through the shell function."""
        self.sb.write_records([row('h%d.1' % DEAD, 100, kind='codex', sid=SID_C, state='exit')])
        locks = os.path.join(self.sb.home, '.codex', 'thread-writer-locks')
        os.makedirs(locks)
        open(os.path.join(locks, SID_C + '.lock'), 'w').close()
        self.sb.fake('lsof', '#!/bin/zsh -f\nzmodload zsh/zselect\n: > "$HOME/checking"\nzselect -t 1500\n')
        script = ('source "$RXR_ZSH"; rxr resume %s; print -r -- "rc=$?"; rxr resume deadbeef-none; '
                  'print -r -- "rc=$?"' % SID_C)
        env = dict(self.sb.env, REX_BLOCK=BLOCK_A, RXR_ZSH=self.sb.zsh_src)
        p = subprocess.Popen(['/bin/zsh', '-fic', script], env=env, cwd=self.sb.home, text=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True)
        try:
            deadline = time.monotonic() + 5
            while not os.path.exists(os.path.join(self.sb.home, 'checking')):
                self.assertLess(time.monotonic(), deadline, 'did not reach the holder check')
                time.sleep(0.02)
            os.killpg(p.pid, signal.SIGINT)
            out, err = p.communicate(timeout=20)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
        self.assertEqual(out.splitlines(), ['rc=130', 'rc=1'], err)
        self.assertIn('cancelled; nothing resumed', err)
        self.assertNotIn('Traceback', err)

    def test_agents_by_name(self):
        rc, out, err = self.zsh(RUN, 'copilot --model x', '0', 'opencode', '0', 'pi', '0', '/opt/x/pi -v', '0')
        self.assertEqual(rc, 0, err)
        self.assertEqual([r[5] for r in self.sb.read_rows()][-3:], ['opencode', 'cmd', 'cmd'],
                         'pi is a plain command until Pi itself reports')
        self.assertEqual(self.sb.read_rows()[0][5], 'copilot')

    def test_history_ignore_is_not_recorded(self):
        self.zsh(RUN, 'ls', '0', 'cd /tmp', '0', 'pwd', '0', env={'HISTORY_IGNORE': '(ls|cd *)'})
        self.assertEqual([r[12] for r in self.sb.read_rows()], ['pwd'])

    def test_control_characters_become_spaces(self):
        self.zsh(RUN, 'echo a\u2028b\rc\u0085d\u2029e', '0')
        data = self.sb.read_bytes()
        for bad in ('\u2028', '\r', '\u0085', '\u2029'):
            self.assertNotIn(bad.encode(), data)
        rows = self.sb.read_rows()
        self.assertEqual((len(rows), rows[0][12]), (1, 'echo a b c d e'))

    def test_ctrl_z_status_is_this_systems(self):
        script = '''
source "$RXR_ZSH"
_rxr_boot=0; _rxr_gc_maybe() { }
print -r -- $_rxr_tstp
_rxr_preexec vim vim vim
(exit $_rxr_tstp); _rxr_precmd
print -r -- ${_rxr_susp:+suspended}
'''
        rc, out, err = self.zsh(script)
        self.assertEqual(out.split(), [str(128 + signal.SIGTSTP), 'suspended'], err)
        self.assertEqual(self.sb.read_rows()[0][3], 'run', 'a stopped job is still running')

    def test_prefill_comment_only_with_interactivecomments(self):
        line = 'rxr resume %s  # claude --resume %s' % (SID_A, SID_A)
        fake = self.sb.fake('fake-core', '#!/bin/sh\nprintf "H\\t%s\\nZ\\t%s\\n"\n' % (line, line))
        script = '''
source "$RXR_ZSH"
setopt extendedglob
[[ -n $IC ]] && setopt interactivecomments
_rxr_bin=$FAKE
_rxr_apply boot
read -z buf
print -r -- "Z=$buf"
print -r -- "H=$(fc -ln -1)"
rxr() { print -r -- "RAN $*" }
eval -- "$buf"
'''
        rc, out, err = self.zsh(script, env={'FAKE': fake})
        self.assertEqual(out.splitlines(), ['Z=rxr resume ' + SID_A, 'H=rxr resume ' + SID_A,
                                            'RAN resume ' + SID_A], err)
        rc, out, err = self.zsh(script, env={'FAKE': fake, 'IC': '1'})
        self.assertEqual(out.splitlines(), ['Z=' + line, 'H=' + line, 'RAN resume ' + SID_A], err)

    def test_inside_tmux_or_screen_does_nothing(self):
        probe = 'source "$RXR_ZSH"; print ${+_rxr_file} ${+functions[_rxr_preexec]}'
        for env in ({'TMUX': '/tmp/tmux-1/default,1,0'}, {'STY': '1.ttys001.host'}):
            rc, out, err = self.zsh(probe, env=env)
            self.assertEqual(out.split(), ['0', '0'], env)
        self.assertFalse(os.path.exists(self.sb.state))

    def test_state_dir_made_private(self):
        os.makedirs(self.sb.state)
        os.chmod(self.sb.state, 0o755)
        self.zsh('umask 000; source "$RXR_ZSH"; _rxr_preexec ls ls ls')
        self.assertEqual(stat.S_IMODE(os.stat(self.sb.state).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.sb.path()).st_mode), 0o600)

    def test_gc_stamp_creates_the_dir(self):
        self.zsh('source "$RXR_ZSH"; _rxr_bin=/usr/bin/true; _rxr_dir=$_rxr_dir/sub; _rxr_gc_maybe')
        sub = os.path.join(self.sb.state, 'sub')
        self.assertTrue(os.path.isfile(os.path.join(sub, '.gc-day')))
        self.assertEqual(stat.S_IMODE(os.stat(sub).st_mode), 0o700)

    def test_empty_listing_exits_zero(self):
        rc, out, err = self.zsh('source "$RXR_ZSH"; rxr; print -r -- ui=$?; rxr -a; print -r -- all=$?')
        self.assertEqual(out.split(), ['ui=0', 'all=0'])
        self.assertIn('nothing recorded in this pane yet', err)
        self.assertIn('nothing recorded yet', err)

    def test_resume_without_id_prints_usage(self):
        rc, out, err = self.zsh('source "$RXR_ZSH"; rxr resume; print -r -- rc=$?')
        self.assertIn('usage: rxr resume <session ID>', err)
        self.assertEqual(out.strip(), 'rc=2')

    def test_a_refused_resume_leaves_the_pane_as_it_was(self):
        """A typed (or prefilled) `rxr resume` that does not resume: no row stands in front
        of the session the banner offered, whatever precmd records afterwards."""
        before = row('h%d.1' % DEAD, int(time.time()) - 60, kind='codex', sid=SID_C, state='run',
                     apid=DEAD, cmd='codex')
        self.sb.write_records([before])
        script = ('source "$RXR_ZSH"; _rxr_boot=0; _rxr_gc_maybe() { }; c="rxr resume deadbeef-gone"\n'
                  '_rxr_preexec "$c" "$c" "$c"; rxr resume deadbeef-gone; _rxr_precmd')
        rc, out, err = self.zsh(script)
        self.assertIn('not found', err)
        self.assertEqual(self.sb.read_rows(), [before.split('\t') + ['1']])

    def test_a_refused_resume_in_a_new_pane_leaves_no_blank_line(self):
        """The refused `rxr resume` was the pane's only row: the file is left empty, not
        rewritten with a blank line, and the next shell's first prompt has nothing to show."""
        script = ('source "$RXR_ZSH"; _rxr_boot=0; _rxr_gc_maybe() { }; c="rxr resume deadbeef-gone"\n'
                  '_rxr_preexec "$c" "$c" "$c"; rxr resume deadbeef-gone; _rxr_precmd')
        rc, out, err = self.zsh(script)
        self.assertIn('not found', err)
        self.assertEqual(self.sb.read_bytes(), b'')
        rc, out, err = self.zsh('source "$RXR_ZSH"; _rxr_apply() { print -r -- called; }; _rxr_boot_check')
        self.assertEqual(out, '')

    def test_a_typed_copilot_resume_is_that_session(self):
        rc, out, err = self.zsh(RUN, 'copilot --resume=' + SID_A, '0')
        r = self.sb.read_rows()[0]
        self.assertEqual((r[5], r[6]), ('copilot', '-'), 'the shell names it after the program')
        line = 'rxr resume %s  # copilot --resume=%s' % (SID_A, SID_A)
        rc, out, err = self.sb.core('ui', '1')
        self.assertEqual((rc, out), (0, 'Z\t' + line + '\n'), err)
        self.assertIn('Copilot CLI', err)
        rc, out, err = self.zsh('source "$RXR_ZSH"; setopt interactivecomments; rxr 1; read -z buf; print -r -- "$buf"')
        self.assertEqual((rc, out), (0, line + '\n'), err)

    def test_config_through_the_rxr_function(self):
        script = ('source "$RXR_ZSH"; rxr config set lang zh; print -r -- set=$?; rxr config get lang; '
                  'rxr; rxr config unset lang; rxr config get lang; rxr config set lang fr; print -r -- bad=$?')
        rc, out, err = self.zsh(script, env={'LANG': 'en_US.UTF-8'})
        self.assertEqual(out.split('\n')[:2], ['set=0', 'zh'])
        self.assertIn('rxr：这个窗格还没有记录', err, 'rxr itself speaks Chinese under an English locale')
        self.assertNotIn('nothing recorded', err)
        self.assertIn('auto\nbad=2', out)
        self.assertIn('lang cannot be fr', err)
        with open(self.sb.config) as f:
            self.assertEqual(f.read(), '')


# Rex's own restore (preview.25+): zsh -ilc '<script>' rex-run <shell> <argv0> <command...>
# runs the agent's resume command, then execs a shell with the same pid. With rxr.zsh
# sourced from .zshrc, as installed, that shell's first prompt must stay quiet.
REX_SCRIPT = '( "${@:3}" ); exec /bin/zsh -ic "$CHECK"'
CHECK = '''
_rxr_gc_maybe() { }
_rxr_precmd
read -z buf
print -r -- "BUF=[$buf]"
'''


class RexRestore(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        with open(os.path.join(self.sb.home, '.zshrc'), 'w') as f:
            f.write('unset HISTFILE\nsource %s\n' % self.sb.zsh_src)

    def tearDown(self):
        self.sb.cleanup()

    def check(self, kind, sid, argv):
        if kind == 'claude':
            self.sb.transcript(sid)
        self.sb.write_records([row('h%d.1' % DEAD, int(time.time()) - 60, kind=kind, sid=sid, state='run',
                                   apid=DEAD, cmd=kind)])
        env = {'CHECK': CHECK}
        # control: a new shell in the pane (Rex restored only the pane) shows banner and prefill
        rc, out, err = self.sb.run(['/bin/zsh', '-ic', CHECK], env=env)
        self.assertIn('Before Rex restarted', err)
        self.assertIn('BUF=[rxr resume %s]' % sid, out)
        # Rex restored the agent itself: nothing
        rc, out, err = self.sb.run(['/bin/zsh', '-ilc', REX_SCRIPT, 'rex-run', '/bin/zsh', '-zsh'] + argv,
                                   env=env)
        self.assertNotIn('Before Rex restarted', err)
        self.assertIn('BUF=[]', out)
        last = self.sb.read_rows()[-1]
        self.assertEqual((last[3], last[12]), ('exit', ' '.join(argv)), 'the wrapper recorded its command')

    def test_claude(self):
        claude = self.sb.fake('claude', '#!/bin/sh\nexit 0\n')
        self.check('claude', SID_A, [claude, '--resume', SID_A])

    def test_not_claude_specific(self):
        codex = self.sb.fake('codex', '#!/bin/sh\nexit 0\n')
        self.check('codex', SID_C, [codex, 'resume', SID_C])


# Rex 1.0+: a plain interactive login zsh whose ZDOTDIR's .zshenv sets rex_argv and schedules
# a `sched +0` job. zsh runs precmd before scheduled events, so the first precmd comes before
# the job; the job then schedules a fallback a second later, calls preexec_functions, runs the
# command, and finishes: drops the fallback, unsets rex_argv and calls precmd_functions with
# the command's exit status. A command killed by SIGINT (Ctrl-C) makes zsh abandon the rest of
# the job, and no precmd follows at that prompt; the fallback then finishes instead, at a later
# prompt or from the line editor, whichever comes first.
def rex10_zshenv(argv, fallback=1):
    return '''
typeset -ga rex_argv=(%s)
zmodload zsh/sched
rex_job() {
  # fired from the line editor instead (a precmd hook failed, and zsh skips scheduled events
  # at a prompt then): Rex gives the restore up, with no preexec, command or precmd
  if builtin zle 2>/dev/null; then
    rex_in_zle=1
    rex_finish 0 zle
    return
  fi
  sched +%d rex_fallback
  local f c="${(j: :)rex_argv}"
  for f in $preexec_functions; do $f "$c" "$c" "$c"; done
  "${rex_argv[@]}"
  rex_finish $? job
}
rex_fallback() { rex_finish $? fallback }
rex_finish() {
  local f i=0 hooks=$(( ! ${+rex_in_zle} ))
  print -r -- $2 >> $HOME/rex-job   # for the test: which way the job went
  for f in $zsh_scheduled_events; do
    (( ++i ))
    [[ $f == *:rex_fallback ]] && { sched -$i; break; }
  done
  unset rex_argv rex_in_zle
  if (( hooks )); then
    for f in $precmd_functions; do () { return $1 } $1; $f; done
    builtin zle && builtin zle .reset-prompt
  fi
  return $1
}
sched +0 rex_job
''' % (argv, fallback)
READ_BUF = 'read -z buf; print -r -- "BUF=[$buf]"\nexit\n'


class Term:
    """An interactive zsh on a terminal of its own, so that its line editor runs: what is
    typed goes in as keys, and everything the shell writes comes back on one stream."""

    def __init__(self, sb, env):
        e = dict(sb.env, REX_BLOCK=BLOCK_A, **env)
        self.pid, self.fd = pty.fork()
        if self.pid == 0:  # the child: a session of its own, with the terminal as its own
            try:
                os.chdir(sb.home)
                os.execve('/bin/zsh', ['zsh', '-i'], e)
            finally:
                os._exit(127)
        self.out = b''

    def read(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return None
        try:
            data = os.read(self.fd, 4096)
        except OSError:  # Linux: EIO once the shell is gone
            data = b''
        self.out += data
        return data

    def expect(self, text, count=1, timeout=15, since=0):
        deadline = time.monotonic() + timeout
        while self.out[since:].count(text.encode()) < count:
            left = deadline - time.monotonic()
            if left <= 0 or self.read(left) == b'':
                raise AssertionError('no %r (x%d) in %r' % (text, count, self.out))

    def type(self, keys):
        os.write(self.fd, keys.encode())

    def wait(self, seconds):
        """Keep reading for this long."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and self.read(deadline - time.monotonic()) != b'':
            pass

    def close(self):
        if self.fd is None:
            return
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and self.read(deadline - time.monotonic()):
            pass
        os.close(self.fd)
        self.fd = None
        if os.waitpid(self.pid, os.WNOHANG) == (0, 0):
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)


class Rex10Restore(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)   # after the shell on a terminal is closed
        with open(os.path.join(self.sb.home, '.zshrc'), 'w') as f:
            f.write('unset HISTFILE\nsource %s\n_rxr_gc_maybe() { }\n' % self.sb.zsh_src)
        self.sb.fake('claude', '#!/bin/sh\nexit 0\n')
        self.sb.transcript(SID_A)
        self.sb.write_records([row('h%d.1' % DEAD, int(time.time()) - 60, kind='claude', sid=SID_A,
                                   state='run', apid=DEAD, cmd='claude')])

    def test_restored_agent_gets_no_prefill(self):
        with open(os.path.join(self.sb.home, '.zshenv'), 'w') as f:
            f.write(rex10_zshenv('claude --resume ' + SID_A))
        rc, out, err = self.sb.run(['/bin/zsh', '-i'], stdin=READ_BUF, env={'ZDOTDIR': self.sb.home})
        self.assertNotIn('Before Rex restarted', err)
        self.assertIn('BUF=[]', out)
        rows = [r for r in self.sb.read_rows() if r[12] == 'claude --resume ' + SID_A]
        self.assertEqual([r[3:5] for r in rows], [['exit', '0']], 'the restored run is recorded and closed')

    def test_no_restore_job_still_prefills(self):
        rc, out, err = self.sb.run(['/bin/zsh', '-i'], stdin=READ_BUF, env={'ZDOTDIR': self.sb.home})
        self.assertEqual(err.count('Before Rex restarted'), 1, err)
        self.assertIn('BUF=[rxr resume %s]' % SID_A, out)

    def write_zshenv(self, fallback=1):
        with open(os.path.join(self.sb.home, '.zshenv'), 'w') as f:
            # no /etc/zsh/zshrc: Debian's runs compinit, which asks a question on a terminal
            f.write('unsetopt global_rcs\n' + rex10_zshenv('claude --resume ' + SID_A, fallback))

    def term(self, zshrc=''):
        """The shell on a terminal; ^G there writes what is in the line to ~/buf."""
        with open(os.path.join(self.sb.home, '.zshrc'), 'a') as f:
            f.write(zshrc + "PS1='READY> '\n"
                    "_t_buf() { print -r -- \"$BUFFER\" >> $HOME/buf }; zle -N _t_buf; bindkey '^G' _t_buf\n")
        self.t = Term(self.sb, {'ZDOTDIR': self.sb.home})
        self.addCleanup(self.t.close)
        return self.t

    def wait_for(self, name):
        path = os.path.join(self.sb.home, name)
        deadline = time.monotonic() + 15
        while not os.path.exists(path) and time.monotonic() < deadline:
            self.t.read(0.1)
        with open(path) as f:
            return f.read()

    def line_at_next_prompt(self, cmd, out):
        """Run cmd; at the prompt after it, what is in the line (a prefill comes there)."""
        t = self.t
        t.type(cmd + '\r')
        t.expect(out)
        t.expect('READY> ', since=t.out.index(out.encode()))
        t.type('\x07')  # ^G
        return self.wait_for('buf')

    def exit(self):
        """Leave the shell; everything it wrote, without colours."""
        self.t.type('\x15exit\r')
        self.t.close()
        return ANSI.sub('', self.t.out.decode(errors='replace'))

    def test_enter_resumes_codex_with_only_the_shared_daemon(self):
        proj = os.path.join(self.sb.home, 'my project')
        os.mkdir(proj)
        self.sb.write_records([row('h%d.1' % DEAD, int(time.time()) - 60, kind='codex', sid=SID_C,
                                   state='run', apid=DEAD, cwd=proj, cmd='codex')])
        locks = os.path.join(self.sb.home, '.codex', 'thread-writer-locks')
        os.makedirs(locks)
        open(os.path.join(locks, SID_C + '.lock'), 'w').close()
        self.sb.fake('lsof', r'''#!/bin/sh
case " $* " in
  *" -Fpa "*) printf 'p800\nf3\nau\n' ;;
  *" -t "*) echo 800 ;;
esac
''')
        self.sb.fake('ps', '''#!/bin/sh
daemon="$HOME/.codex/app-server-daemon/codex"
case "$*" in
  "-o ppid=,comm= -p 800") echo holder >> "$HOME/calls"; echo "1 $daemon" ;;
  -A*) echo "800 $daemon" ;;
esac
''')
        self.sb.fake('codex', '#!/bin/sh\nprintf "%s\\n" "$PWD" "$@" >> "$HOME/calls"\n')
        with open(os.path.join(self.sb.home, '.zshenv'), 'w') as f:
            f.write('unsetopt global_rcs\n')
        t = self.term()
        t.expect('READY> ')
        t.type('\x07')
        self.assertEqual(self.wait_for('buf'), 'rxr resume %s\n' % SID_C, t.out)
        self.assertFalse(os.path.exists(os.path.join(self.sb.home, 'calls')))
        start = len(t.out)
        t.type('\r')
        t.expect('READY> ', since=start)
        self.assertNotIn('waiting up to', self.exit())
        with open(os.path.join(self.sb.home, 'calls')) as f:
            self.assertEqual(f.read().splitlines(), ['holder', proj, 'resume', SID_C])

    def test_restore_dropped_in_the_line_editor_still_prefills(self):
        """A precmd hook of the user's fails at the first prompt: zsh skips scheduled events,
        Rex's job fires later from the line editor and gives the restore up, and never calls
        precmd. The user's first command does the check, before its own row is written."""
        self.write_zshenv()
        t = self.term("bad_hook() { : ${no_such_param?} }; precmd_functions+=(bad_hook)\n")
        t.expect('READY> ')
        self.assertEqual(self.wait_for('rex-job'), 'zle\n', 'the job went the line editor\'s way')
        self.assertEqual(self.line_at_next_prompt('print -r -- ONE$((1))', 'ONE1'),
                         'rxr resume %s\n' % SID_A, t.out)
        out = self.exit()
        self.assertEqual(out.count('Before Rex restarted'), 1, out)
        rows = self.sb.read_rows()
        self.assertEqual([r[12] for r in rows], ['claude', 'print -r -- ONE$((1))', 'exit'],
                         'nothing restored: the first command typed is the first row of this shell')

    # Rex restores the agent and the user stops it with Ctrl-C: the agent dies of SIGINT, zsh
    # abandons the rest of Rex's job, and Rex's fallback finishes it, before the user's first
    # command or after it. Either way the pane stays quiet: no banner, nothing prefilled.
    def ctrl_c(self, fallback, wait):
        self.sb.fake('claude', '#!/bin/sh\necho AGENT-UP\nexec sleep 30\n')
        self.write_zshenv(fallback)
        t = self.term()
        t.expect('AGENT-UP')
        t.wait(wait)
        t.type('\x03')  # SIGINT to the terminal's foreground job: the agent
        return t

    def assert_quiet(self):
        # The exit command itself may push the restored run out of the last three.
        rows = self.sb.read_rows()
        out = self.exit()
        self.assertNotIn('Before Rex restarted', out)
        self.assertEqual([r[12] for r in rows][:2], ['claude', 'claude --resume ' + SID_A],
                         'the restored run is recorded')
        self.assertEqual(rows[1][3:5], ['exit', '130'], 'and closed with its status')

    def test_ctrl_c_on_a_restored_agent_then_the_fallback(self):
        t = self.ctrl_c(fallback=1, wait=2.5)   # the fallback is due by the time Ctrl-C is in
        self.assertEqual(self.wait_for('rex-job'), 'fallback\n', 'the fallback finished the job')
        self.assertEqual(self.line_at_next_prompt('print -r -- ONE$((1))', 'ONE1'), '\n', t.out)
        self.assert_quiet()

    def test_ctrl_c_on_a_restored_agent_then_a_command_before_the_fallback(self):
        t = self.ctrl_c(fallback=5, wait=0)
        t.expect('READY> ')
        t.type('print -r -- ONE$((1))\r')
        t.expect('ONE1')
        self.assertFalse(os.path.exists(os.path.join(self.sb.home, 'rex-job')),
                         'the command ran before the fallback')
        self.assertEqual(self.wait_for('rex-job'), 'fallback\n', 'the fallback finished the job')
        self.assertEqual(self.line_at_next_prompt('print -r -- TWO$((2))', 'TWO2'), '\n', t.out)
        self.assert_quiet()


# A .zshrc with `setopt nounset` before the line the installer adds: an unset parameter read at
# source time aborts the rest of rxr.zsh, and the pane goes unrecorded.
HOOKS = 'print -r -- "HOOKS=[${(j:,:)precmd_functions}|${(j:,:)preexec_functions}]"\n'


class NoUnset(unittest.TestCase):
    def test_boot_prefills(self):
        for xdg in (True, False):  # without XDG_STATE_HOME, as on most Macs
            with self.subTest(xdg=xdg):
                sb = Sandbox(xdg=xdg)
                self.addCleanup(sb.cleanup)
                with open(os.path.join(sb.home, '.zshrc'), 'w') as f:
                    f.write('unset HISTFILE\nsetopt nounset\nsource %s\n_rxr_gc_maybe() { }\n' % sb.zsh_src)
                sb.transcript(SID_A)
                sb.write_records([row('h%d.1' % DEAD, int(time.time()) - 60, kind='claude', sid=SID_A,
                                      state='run', apid=DEAD, cmd='claude')])
                rc, out, err = sb.run(['/bin/zsh', '-i'], stdin=HOOKS + READ_BUF, env={'ZDOTDIR': sb.home})
                self.assertNotIn('parameter not set', err)
                self.assertIn('HOOKS=[_rxr_precmd|_rxr_preexec]', out)
                self.assertIn('Before Rex restarted', err)
                self.assertIn('BUF=[rxr resume %s]' % SID_A, out)

    def test_other_hooks_stay_and_rxr_precmd_comes_first(self):
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        # sourced again, and again after the guard is gone: still one of each
        script = ('setopt nounset; precmd_functions=(mine); preexec_functions=(mine2)\n'
                  'source "$RXR_ZSH"; source "$RXR_ZSH"; unset _rxr_file; source "$RXR_ZSH"\n' + HOOKS)
        rc, out, err = sb.run(['/bin/zsh', '-fic', script], env={'RXR_ZSH': sb.zsh_src})
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, 'HOOKS=[_rxr_precmd,mine|mine2,_rxr_preexec]\n', err)

    def test_without_langinfo(self):
        """zsh/langinfo, loaded with 2>/dev/null, is optional: without it there is no
        $langinfo, and only the ASCII control characters are taken out."""
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        script = ('zmodload -F zsh/datetime p:EPOCHSECONDS p:EPOCHREALTIME b:strftime\n'
                  'zmodload -F zsh/files b:zf_mv b:zf_chmod b:zf_mkdir\n'
                  'zmodload -F zsh/system b:sysopen b:zsystem\n'
                  'module_path=(); setopt nounset; source "$RXR_ZSH"\n'
                  'print -r -- "langinfo=${+langinfo} ctl=${#_rxr_ctl}"\n' + HOOKS)
        rc, out, err = sb.run(['/bin/zsh', '-fic', script], env={'RXR_ZSH': sb.zsh_src})
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, 'langinfo=0 ctl=4\nHOOKS=[_rxr_precmd|_rxr_preexec]\n', err)


if __name__ == '__main__':
    unittest.main()
