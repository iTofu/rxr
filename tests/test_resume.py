"""Exercise the Rust CLI with private records, real POSIX locks and fake probes."""
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import time
import unittest
import zlib

from helpers import BLOCK_A, BLOCK_B, DEAD, SID_A, SID_B, SID_C, Sandbox, row, write_json


class Base(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.state = Path(self.sb.state)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.pane_lock = self.state / ('.lock-' + BLOCK_A[6:])
        self.session_lock = self.state / '.lock-resume'

    def spawn(self, *args, block=BLOCK_A, stdout=subprocess.PIPE, **env):
        child = subprocess.Popen([self.sb.core_bin, *args], cwd=self.sb.home, text=True,
                                 env=dict(self.sb.env, REX_BLOCK=block, **env),
                                 stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.PIPE)
        self.addCleanup(self.reap, child)
        return child

    @staticmethod
    def reap(child):
        if child.poll() is None:
            child.kill()
        child.wait()
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream:
                stream.close()

    @staticmethod
    def result(child, timeout=5):
        out, err = child.communicate(timeout=timeout)
        return child.returncode, out, err

    def wait_for(self, ready, message):
        deadline = time.monotonic() + 5
        while not ready():
            self.assertLess(time.monotonic(), deadline, message)
            time.sleep(0.01)


CODEX_PS = r'''#!/bin/sh
case "$1 $2" in
  "-A -o") printf '601 /bin/codex\n701 /bin/codex\n' ;;
  "-o ppid=,comm=")
    if [ "$4" = 800 ]; then echo '1 /app-server-daemon/codex'
    else echo '1 /bin/codex'; fi ;;
  "-o pid=,tty=,args=") printf '%s\n' "$TEST_TUIS" ;;
  "-o tty=") echo ttys001 ;;
esac
'''

CODEX_LSOF = r'''#!/bin/sh
case " $* " in
  *" -d cwd "*) printf 'p601\nn%s\n' "$TEST_PROJECT" ;;
  *" -a -c codex "*) printf '%s\n' "$TEST_HOLDERS" ;;
  *" -a -c agy "*) printf '%s\n' "$TEST_HOLDERS" ;;
esac
'''


class CodexResume(Base):
    def setUp(self):
        super().setUp()
        self.proj = os.path.join(self.sb.root, 'proj')
        os.mkdir(self.proj)
        self.sb.fake('ps', CODEX_PS)
        self.sb.fake('lsof', CODEX_LSOF)
        self.sb.env['TEST_PROJECT'] = self.proj
        writer = Path(self.sb.home, '.codex', 'thread-writer-locks', SID_C + '.lock')
        writer.parent.mkdir(parents=True)
        writer.touch()
        self.history = row('h%d.1' % DEAD, 1, kind='codex', sid=SID_C, state='run',
                           apid=DEAD, cwd=self.proj, cmd='codex')
        self.command = row('777.2', 2, state='run', spid=777, cmd='rxr resume ' + SID_C)
        self.sb.write_records([self.history, self.command])

    def resume(self, holders='p800\nau', tuis=''):
        return self.sb.core('resume', SID_C, env={'RXR_SPID': '777', 'TEST_HOLDERS': holders,
                                                   'TEST_TUIS': tuis})

    def assert_refused(self, result):
        rc, out, err = result
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('already running', err)

    def assert_prefilled(self):
        self.assertEqual([r[:13] for r in self.sb.read_rows()], [self.history.split('\t')])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(rc, 0, err)
        self.assertIn('Z\trxr resume ' + SID_C, out)

    def test_daemon_only_reconnects_immediately(self):
        rc, out, err = self.resume(tuis='601 ttys001 codex resume ' + SID_A)
        self.assertEqual((rc, out), (0, 'X\t%s\tcodex\tresume\t%s\n' % (self.proj, SID_C)), err)
        self.assertNotIn('waiting', err)
        entry, = self.sb.read_rows()
        self.assertEqual((entry[0], entry[5:7], entry[13]), ('777.2', ['codex', SID_C], '2'))

    def test_idle_session_only_consults_history_after_locking(self):
        # A speculative lookup before locking would fail on this temporary conflict.
        conflict = row('h2.2', 2, kind='pi', sid=SID_C)
        self.sb.write_records([self.history, conflict])
        self.sb.fake('ps', '#!/bin/sh\n: > "$HOME/scanned"\n')
        with self.session_lock.open('a+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            child = self.spawn('resume', SID_C)
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=0.25)
            self.sb.write_records([self.history])
        rc, out, err = self.result(child)
        self.assertEqual((rc, out), (0, 'X\t%s\tcodex\tresume\t%s\n' % (self.proj, SID_C)), err)
        self.assertFalse(Path(self.sb.home, 'scanned').exists())

    def test_independent_holder_is_refused(self):
        self.assert_refused(self.resume(holders='p800\nau\np601\naw'))
        self.assert_prefilled()

    def test_native_resume_in_an_unrecorded_terminal_is_refused(self):
        result = self.resume(tuis='601 ttys001 codex resume ' + SID_C)
        self.assert_refused(result)
        self.assertIn('pid 601, tty ttys001', result[2])
        self.assert_prefilled()

    def test_remote_exec_does_not_hide_an_explicit_resume(self):
        tuis = '701 ?? codex exec --remote unix:///s hi\n601 ttys001 codex resume ' + SID_C
        self.assert_refused(self.resume(tuis=tuis))

    def test_resume_as_an_option_value_is_not_the_subcommand(self):
        self.assert_refused(self.resume(tuis='601 ttys001 codex -C resume resume ' + SID_C))

    def test_resume_with_spaces_in_cd(self):
        for directory in ('my project', 'my review', 'my resume'):
            os.mkdir(os.path.join(self.proj, directory))
        path = os.path.join(self.proj, 'my project')
        for args in ('-C ' + path, '--cd my project', '--cd=' + path, '-Cmy project',
                     '-C my review', '--cd my resume', '-C my project -m o3'):
            with self.subTest(args=args):
                self.assert_refused(self.resume(tuis='601 ttys001 codex %s resume --yolo %s' % (args, SID_C)))

    def test_resume_in_a_prompt_or_batch_command_is_ignored(self):
        os.mkdir(os.path.join(self.proj, 'my project'))
        for args in ('explain resume', '-- resume', '-C . explain resume', '-C . exec resume',
                     '--cd my project explain resume', '-C my project exec resume',
                     'exec resume', 'e --remote unix:///s resume', 'review resume', '-p resume'):
            with self.subTest(args=args):
                result = self.resume(tuis='601 ttys001 codex %s %s' % (args, SID_C))
                self.assertEqual(result[0], 0, result)
        self.assertEqual(self.resume(tuis='601 ?? codex resume ' + SID_C)[0], 0)

    def test_tui_switched_to_another_session_after_resume(self):
        self.sb.write_records([row('502.2', 2, kind='codex', state='run', apid=601, sid=SID_B)], BLOCK_B)
        self.assertEqual(self.resume(tuis='601 ttys001 codex resume ' + SID_C)[0], 0)

    def test_reading_codex_history_does_not_hold_a_session(self):
        self.assertEqual(self.resume(holders='p101\nf3\nar')[0], 0)
        result = self.resume(holders='p101\nf3\nar\np202\nf4\nar\nf5\nau\np303\nf8\naw')
        self.assert_refused(result)
        self.assertNotIn('pid 101', result[2])
        self.assertIn('pid 202', result[2])
        self.assertIn('pid 303', result[2])
        presence = Path(self.sb.home, '.gemini', 'antigravity-cli', 'presence', SID_B + '.lock')
        presence.parent.mkdir(parents=True)
        presence.touch()
        self.sb.write_records([row('h1.1', 1, kind='agy', sid=SID_B)])
        self.assert_refused(self.sb.core('resume', SID_B, env={'TEST_HOLDERS': 'p101\nf3\nar'}))

    def test_a_typed_resume_elsewhere_is_refused_before_the_hook(self):
        pid = os.getpid()
        self.sb.write_records([row('%d.3' % pid, 2, state='run', spid=pid, cmd='codex resume ' + SID_C)], BLOCK_B)
        result = self.resume()
        self.assert_refused(result)
        self.assertIn('It is running in: pane bbbbbbbb', result[2])
        self.assertEqual([r[0] for r in self.sb.read_rows()], ['h%d.1' % DEAD])

    def paused_probe(self):
        self.sb.fake('lsof', '''#!/bin/sh
: > "$HOME/checking"
while [ ! -f "$HOME/release" ] && [ -d "$HOME" ]; do sleep 0.02; done
''')
        child = self.spawn('resume', SID_C, RXR_SPID='777')
        self.addCleanup(Path(self.sb.home, 'release').touch)
        self.wait_for(Path(self.sb.home, 'checking').exists, 'did not reach lsof')
        return child

    def assert_parallel_resume(self, sid, arg):
        self.sb.write_records([row('h1.1', 1, kind='codex', sid=sid, cwd=self.proj)], BLOCK_B)
        first = self.paused_probe()
        # The full ID must occupy exactly the byte older Python versions lock.
        with self.session_lock.open('r+b') as lock:
            with self.assertRaises((BlockingIOError, PermissionError)):
                fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, zlib.crc32(SID_C.encode()))
        second = self.spawn('resume', arg, block=BLOCK_B)
        rc, out, err = self.result(second)
        self.assertEqual((rc, out), (0, 'X\t%s\tcodex\tresume\t%s\n' % (self.proj, sid)), err)
        self.assertIsNone(first.poll())
        Path(self.sb.home, 'release').touch()
        self.assertEqual(self.result(first)[0], 0)

    def test_different_prefix_can_resume_while_another_is_being_checked(self):
        self.assert_parallel_resume(SID_A, SID_A[:8])

    def test_full_ids_with_the_same_prefix_can_resume_in_parallel(self):
        other = SID_C[:-1] + '4'
        self.assert_parallel_resume(other, other)

    def test_prefix_must_still_identify_the_locked_session(self):
        other = row('h2.2', 2, kind='codex', sid=SID_C[:-1] + '4')
        for updated, expected in (([self.history, other], 2), ([other], 1)):
            with self.subTest(expected=expected):
                self.sb.write_records([self.history])
                with self.session_lock.open('a+b') as lock:
                    fcntl.lockf(lock, fcntl.LOCK_EX)
                    child = self.spawn('resume', SID_C[:8])
                    with self.assertRaises(subprocess.TimeoutExpired):
                        child.wait(timeout=0.25)
                    self.sb.write_records(updated)
                rc, out, err = self.result(child)
                self.assertEqual((rc, out), (expected, ''), err)
                self.assertIn('more than one session' if expected == 2 else 'could not lock', err)

    def test_unavailable_pane_lock_never_rewrites_the_record_or_launches(self):
        self.pane_lock.mkdir()
        before = self.sb.read_bytes()
        rc, out, err = self.resume()
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('could not lock', err)
        self.assertEqual(self.sb.read_bytes(), before)

    def test_unavailable_resume_lock_refuses_without_claiming(self):
        self.session_lock.mkdir()
        rc, out, err = self.resume()
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('could not lock the session', err)
        self.assert_prefilled()

    def test_concurrent_prefix_and_full_id_claim_only_once(self):
        other = subprocess.Popen(['sleep', '30'], env=self.sb.env, cwd=self.sb.home)
        self.addCleanup(self.reap, other)
        callers = [(BLOCK_A, os.getpid(), SID_C), (BLOCK_B, other.pid, SID_C[:8])]
        for block, pid, arg in callers:
            self.sb.write_records([self.history, row('%d.2' % pid, 2, state='run', spid=pid,
                                                     cmd='rxr resume ' + arg)], block)
        with self.session_lock.open('a+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            children = [self.spawn('resume', arg, block=block, RXR_SPID=str(pid)) for block, pid, arg in callers]
        results = [self.result(child) for child in children]
        self.assertEqual(sorted(rc for rc, _, _ in results), [0, 1], results)
        self.assertEqual(sum(out.startswith('X\t') for _, out, _ in results), 1)
        self.assertEqual(sum('already running' in err for _, _, err in results), 1)
        self.assertTrue(all(len(self.sb.read_rows(block)) == 1 for block, _, _ in callers))

    def test_ctrl_c_while_sending_the_launch_restores_the_previous_row(self):
        # Fill the shell's pipe so the claim is visible but the handoff cannot complete.
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        os.set_blocking(writer, False)
        with self.assertRaises(BlockingIOError):
            while True:
                os.write(writer, b'x' * 4096)
        os.set_blocking(writer, True)
        child = self.spawn('resume', SID_C, RXR_SPID='777', stdout=writer)
        self.wait_for(lambda: self.sb.read_rows()[0][0] == '777.2', 'claim was never persisted')
        child.send_signal(signal.SIGINT)
        # The shell has stopped reading, so cancellation must unblock write itself.
        rc, _, err = self.result(child)
        self.assertEqual(rc, 130, err)
        self.assertIn('cancelled; nothing resumed', err)
        self.assert_prefilled()

    def test_ctrl_c_during_check(self):
        child = self.paused_probe()
        child.send_signal(signal.SIGINT)
        rc, out, err = self.result(child)
        self.assertEqual((rc, out), (130, ''), err)
        self.assertIn('cancelled; nothing resumed', err)
        self.assert_prefilled()

    def test_ctrl_c_interrupts_the_legacy_whole_file_lock_wait(self):
        with self.session_lock.open('a+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            child = self.spawn('resume', SID_C, RXR_SPID='777')
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=0.25)
            child.send_signal(signal.SIGINT)
            rc, out, err = self.result(child, timeout=2)
            self.assertEqual((rc, out), (130, ''), err)
        self.assert_prefilled()

    def publish_attempt(self):
        attempt = self.state / '.pending' / ('123-%s.json' % SID_C)
        write_json(attempt, {'cwd': self.proj, 'candidates': [
            dict(block=BLOCK_B, shell=777, generation='', pid=os.getpid(),
                 process='ttys001 start', snapshot='0' * 64)]})
        return attempt

    def test_start_published_during_probe_with_unknown_identity_blocks_launch(self):
        child = self.paused_probe()
        attempt = self.publish_attempt()
        Path(self.sb.home, 'release').touch()
        rc, out, err = self.result(child)
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('Could not check the original Codex clients', err)
        self.assertTrue(attempt.exists())
        self.assertEqual([r[0] for r in self.sb.read_rows()], ['h%d.1' % DEAD])

    def test_start_published_during_pane_lock_wait_preserves_history_and_evidence(self):
        with self.pane_lock.open('a+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            child = self.paused_probe()
            Path(self.sb.home, 'release').touch()
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=0.2)
            attempt = self.publish_attempt()
        rc, out, err = self.result(child)
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('Could not check the original Codex clients', err)
        self.assertTrue(attempt.exists())
        self.assertEqual([r[:13] for r in self.sb.read_rows()], [self.history.split('\t')])

    def test_any_failed_resume_leaves_no_row(self):
        rc, out, err = self.sb.core('resume', 'deadbeef-not-a-session', env={'RXR_SPID': '777'})
        self.assertEqual((rc, out), (1, ''), err)
        self.assert_prefilled()
        self.sb.write_records([self.command])
        self.sb.core('resume', 'x', env={'RXR_SPID': '778'})
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])


class Lock(Base):
    """The hook and zsh share the pane lock for the entire read-modify-write."""

    def setUp(self):
        super().setUp()
        # Present a different Pi parent for every CLI, with a common shell.
        self.sb.fake('ps', '''#!/bin/sh
case "$4" in
  "$TEST_PID") echo '4000100 /bin/pi' ;;
  4000100) : > "$HOME/ready-$TEST_PID"; echo '1 /bin/zsh' ;;
  *) echo "$TEST_PID /bin/helper" ;;
esac
''')

    def writer(self, pid, sid):
        child = self.spawn('hook', 'pi', 'start', TEST_PID=str(pid))
        json.dump({'session_id': sid, 'cwd': '/w'}, child.stdin)
        child.stdin.close()
        child.stdin = None
        return child

    def test_concurrent_writers_lose_nothing(self):
        expected = {str(1000 + i): '%08d-0000-4000-8000-000000000000' % i for i in range(5)}
        self.pane_lock.touch(mode=0o600)
        with self.pane_lock.open('r+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            writers = [self.writer(pid, sid) for pid, sid in expected.items()]
            self.wait_for(lambda: all(Path(self.sb.home, 'ready-' + pid).exists() for pid in expected),
                          'writers did not finish resolving their process trees')
            self.assertTrue(all(child.poll() is None for child in writers))
        for child in writers:
            self.assertEqual(self.result(child), (0, '', ''))
        rows = self.sb.read_rows()
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({r[8]: r[6] for r in rows}, expected)

    def test_writer_waits_for_lock_before_reading(self):
        # Control for the race above. An unlocked load would lose the row
        # written by the previous lock holder, even with a locked save.
        self.pane_lock.touch(mode=0o600)
        with self.pane_lock.open('r+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            child = self.writer(1234, SID_A)
            self.wait_for(Path(self.sb.home, 'ready-1234').exists, 'writer did not reach the pane')
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=0.2)
            self.assertFalse(Path(self.sb.path()).exists())
            self.sb.write_records([row('h1.1', 1, kind='pi', sid=SID_B)])
        self.assertEqual(self.result(child), (0, '', ''))
        self.assertEqual([r[6] for r in self.sb.read_rows()], [SID_B, SID_A])

    def test_a_lock_held_too_long_is_given_up(self):
        self.pane_lock.touch(mode=0o600)
        with self.pane_lock.open('r+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            start = time.monotonic()
            self.assertEqual(self.result(self.writer(1234, SID_A), timeout=8), (0, '', ''))
            self.assertGreaterEqual(time.monotonic() - start, 1.9)
            self.assertEqual([r[6] for r in self.sb.read_rows()], [SID_A])
        self.assertEqual(stat.S_IMODE(self.pane_lock.stat().st_mode), 0o600)

    def test_gc_takes_the_lock_file_with_the_record(self):
        self.assertEqual(self.result(self.writer(1234, SID_A)), (0, '', ''))
        self.assertTrue(Path(self.sb.path()).is_file())
        self.assertEqual(stat.S_IMODE(self.pane_lock.stat().st_mode), 0o600)
        mark = self.state / '.closed' / BLOCK_A[6:]
        mark.parent.mkdir()
        mark.write_text('1\n')
        self.sb.fake('rex', '''#!/bin/sh
case " $* " in
  *" block ls "*) echo '{"blocks":[{"block_id":"%s"}]}' ;;
  *" ls "*) echo '{"sessions":[{"session_id":"S"}]}' ;;
  *) exit 1 ;;
esac
''' % BLOCK_B)
        self.assertEqual(self.sb.core('gc'), (0, '', ''))
        self.assertFalse(Path(self.sb.path()).exists())
        self.assertFalse(self.pane_lock.exists())
        self.assertFalse(mark.exists())
