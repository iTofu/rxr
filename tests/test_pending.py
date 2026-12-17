"""Recover original Codex attempts through the CLI using isolated process tables."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import time
import unittest
import zlib

from helpers import BLOCK_A, BLOCK_B, DEAD, SID_A, SID_B, Sandbox, row


def snapshot(lines, shell):
    """Match the original Python writer, including the default JSON spacing."""
    rows = [line.split('\t') for line in lines]
    keys = [(r[0], r[3], r[8], r[6]) for r in rows if r[7] == str(shell)]
    return hashlib.sha256(json.dumps(keys).encode()).hexdigest()


class PendingSessions(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.state = Path(self.sb.state)
        self.directory = self.state / '.pending'
        self.home = Path(self.sb.home)
        self.command = row('501.1', 42, state='run', spid=501, cmd='codex private-prompt')
        self.sb.write_records([self.command])
        self.started = time.time_ns()
        self.candidate = dict(block=BLOCK_A, shell=501, generation='', pid=os.getpid(),
                              process='ttys001 start1', snapshot=snapshot([self.command], 501))
        # The test process is a live PID. All process descriptions are synthetic.
        self.sb.env.update(CLIENT=str(os.getpid()), IDENTITY='ttys001 start1', PANE_A=BLOCK_A,
                           CLIENT_TTY='ttys001', CLIENT_DIR=self.sb.home)
        self.sb.fake('ps', '''#!/bin/sh
case "$2" in
    ppid=,comm=)
        case "$4" in
            "$CLIENT")
                if [ -n "$PUBLISH" ] && [ -f "$HOME/staged" ]; then
                    mv "$HOME/staged" "$PUBLISH"
                    echo '1 /bin/sh'
                else
                    echo '501 /bin/codex'
                fi ;;
            "$SECOND") echo '502 /bin/codex' ;;
            *) echo '1 /bin/zsh'; touch "$HOME/validated" ;;
        esac ;;
    pid=,tty=,args=)
        echo "$CLIENT $CLIENT_TTY /bin/codex private-prompt"
        if [ -n "$SECOND" ]; then echo "$SECOND ttys002 /bin/codex"; fi ;;
    pid=,tty=,lstart=)
        touch "$HOME/identity-checked"
        if [ -n "$NO_EXEC" ]; then chmod 600 "$NO_EXEC"; fi
        echo "$CLIENT $IDENTITY"
        if [ -n "$SECOND" ]; then echo "$SECOND ttys002 start2"; fi ;;
esac
''')
        self.sb.fake('lsof', '''#!/bin/sh
echo "p$CLIENT"
echo "n$CLIENT_DIR"
if [ -n "$SECOND" ]; then echo "p$SECOND"; echo "n$HOME"; fi
''')
        self.sb.fake('rex', '''#!/bin/sh
[ "$4" = block ] && [ "$5" = call ] && [ "$7" = "$9" ] || exit 1
[ "$1" = --autostart=false ] && [ "${10}" = program_resume_records ] || exit 1
echo "$7" >> "$HOME/probes"
if [ "$7" = "$PANE_A" ]; then pid=$CLIENT; sid=$REPORT; else pid=$SECOND; sid=$REPORT_B; fi
if [ -n "$CHANGE_REPORT" ] && [ -f "$HOME/first" ]; then sid=$CHANGE_REPORT; fi
touch "$HOME/first"
if [ -z "$sid" ]; then echo '{"records":[]}'; exit 0; fi
printf '{"records":[{"owner":{"pid":%s,"name":"codex"},"program":"codex","chosen":true,"command":["codex","resume","%s"]}]}\\n' "$pid" "$sid"
''')

    def publish(self, sid=SID_A, offset=0, candidates=None):
        self.directory.mkdir(mode=0o700, exist_ok=True)
        path = self.directory / f'{self.started + offset}-{sid}.json'
        data = dict(cwd=self.sb.home, candidates=[self.candidate] if candidates is None else candidates)
        path.write_text(json.dumps(data))
        return path

    def retry(self, report=SID_A, **env):
        rc, out, err = self.sb.core('ui', env=dict(REPORT=report, **env))
        self.assertEqual(rc, 0, err)
        return out

    def match(self, sid, offset):
        result = self.sb.core('codex-match', sid, str(self.started + offset), env={'REPORT': sid})
        self.assertEqual(result, (0, '', ''))

    def hook(self, **env):
        data = json.dumps(dict(session_id=SID_A, cwd=self.sb.home))
        try:
            result = self.sb.core('hook', 'codex', 'start', stdin=data, env=env)
            self.assertEqual(result, (0, '', ''))
        finally:
            if 'NO_EXEC' in env:
                os.chmod(self.sb.core_bin, 0o755)

    def start_cli(self, *args, **env):
        proc = subprocess.Popen([self.sb.core_bin, *args], text=True, cwd=self.sb.home,
                                env=dict(self.sb.env, REX_BLOCK=BLOCK_A, **env),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)

    def wait_until(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline, 'waiting for the test subprocess')
            time.sleep(0.002)

    def test_spawn_failure_leaves_only_private_identity_evidence(self):
        # Deny the pane lock. Remove execute permission from only the sandbox
        # copy after the hook starts so the worker cannot spawn.
        (self.state / ('.lock-' + BLOCK_A[6:])).mkdir()
        self.hook(NO_EXEC=self.sb.core_bin)
        path, = self.directory.iterdir()
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertTrue(path.name.endswith(f'-{SID_A}.json'))
        self.assertEqual(json.loads(path.read_text()), dict(cwd=self.sb.home, candidates=[self.candidate]))
        self.assertNotIn('private-prompt', path.read_text())
        log = (self.state / '.hook-log').read_text()
        self.assertIn('hook codex start: PermissionError', log)
        for private in (SID_A, self.sb.home, self.sb.core_bin, 'private-prompt'):
            self.assertNotIn(private, log)

    def test_failed_publication_cleans_temp_and_leaves_history(self):
        self.directory.touch()
        self.hook()
        self.assertEqual(self.directory.read_bytes(), b'')
        self.assertFalse(list(self.state.rglob('*.tmp')))
        self.assertTrue((self.state / '.hook-log').exists())
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])

    def test_new_core_retries_once_and_commits_only_on_full_evidence(self):
        path = self.publish()
        self.retry('')
        self.retry(SID_B)
        for identity in ('ttys002 start1', 'ttys001 start2'):
            self.retry(IDENTITY=identity)
        self.retry(CLIENT_TTY='??')
        self.retry(CLIENT_DIR=self.sb.root)
        (self.home / 'first').unlink(missing_ok=True)
        self.retry(CHANGE_REPORT=SID_B)
        blocked = self.state / '.lock-resume'
        blocked.unlink(missing_ok=True)
        blocked.mkdir()
        self.retry()
        blocked.rmdir()
        marker = self.state / '.shell-501'
        marker.touch(mode=0o600)
        self.retry()
        marker.unlink()
        self.assertTrue(path.exists())
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])
        self.assertIn('Z\trxr resume ' + SID_A, self.retry())
        self.assertFalse(path.exists())
        self.assertEqual(self.sb.read_rows()[0][5:7], ['codex', SID_A])

    def test_two_clients_need_one_valid_report(self):
        other = subprocess.Popen(['/bin/sleep', '30'], env=self.sb.env)
        self.addCleanup(self.stop, other)
        line = row('502.1', 42, state='run', spid=502, cmd='codex')
        self.sb.write_records([line], BLOCK_B)
        second = dict(self.candidate, block=BLOCK_B, pid=other.pid, shell=502,
                      process='ttys002 start2', snapshot=snapshot([line], 502))
        path = self.publish(candidates=[self.candidate, second])
        self.retry(SECOND=str(other.pid), REPORT_B=SID_A)
        self.assertTrue(path.exists())
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])
        self.assertEqual(self.sb.read_rows(BLOCK_B), [line.split('\t')])
        self.retry(SID_B, SECOND=str(other.pid), REPORT_B=SID_A)
        self.assertFalse(path.exists())
        self.assertEqual(self.sb.read_rows(BLOCK_B)[0][5:7], ['codex', SID_A])
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])

    def test_crash_between_save_and_unlink_is_idempotent(self):
        path = self.publish()
        saved = path.read_bytes()
        self.retry()
        before = self.sb.read_bytes()
        path.write_bytes(saved)
        other = self.publish(offset=1)
        self.match(SID_A, 0)
        self.assertFalse(path.exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.sb.read_bytes(), before)
        self.assertEqual(self.sb.read_rows()[0][-1], '1')

    def test_newest_start_in_same_tui_wins_in_either_commit_order(self):
        attempts = [(SID_A, 0), (SID_B, 1)]
        for order in (attempts, attempts[::-1]):
            self.sb.write_records([self.command])
            for attempt in attempts:
                self.publish(*attempt)
            for attempt in order:
                self.match(*attempt)
            entry, = self.sb.read_rows()
            self.assertEqual(entry[5:7], ['codex', SID_B])
            self.assertEqual(entry[-1], '1')
            after = snapshot(['\t'.join(entry)], 501)
            digest = hashlib.sha256((self.candidate['snapshot'] + after).encode()).hexdigest()
            self.assertEqual(entry[11], f'c{self.started + 1}:{digest}')

    def test_launch_without_persisted_shell_claim_keeps_evidence(self):
        path = self.publish(candidates=[dict(self.candidate, pid=DEAD)])
        rc, out, err = self.sb.core('resume', SID_A, block=BLOCK_B)
        self.assertEqual(rc, 0, err)
        self.assertIn('X\t', out)
        self.assertTrue(path.exists())

    def test_repeated_id_advances_order_before_an_older_switch_commits(self):
        self.publish()
        self.publish(SID_B, 1)
        self.publish(SID_A, 2)
        for attempt in ((SID_A, 0), (SID_A, 2), (SID_B, 1)):
            self.match(*attempt)
        entry, = self.sb.read_rows()
        self.assertEqual(entry[5:7], ['codex', SID_A])
        self.assertTrue(entry[11].startswith(f'c{self.started + 2}:'))
        self.assertEqual(entry[-1], '1')

    def test_consumed_attempt_cannot_commit_after_waiting_for_session_lock(self):
        path = self.publish()
        with (self.state / '.lock-resume').open('a+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX, 1, zlib.crc32(SID_A.encode()))
            worker = self.start_cli('ui', REPORT=SID_A)
            self.wait_until((self.home / 'validated').exists)
            path.unlink()
        _, err = worker.communicate(timeout=5)
        self.assertEqual(worker.returncode, 0, err)
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])
        self.assertEqual((self.home / 'probes').read_text().splitlines(), [BLOCK_A])

    def test_missing_identity_of_live_client_never_allows_duplicate_resume(self):
        self.publish()
        rc, out, err = self.sb.core('resume', SID_A, env={'IDENTITY': ''})
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('Could not check the original Codex clients', err)

    def test_retry_probes_each_unreported_client_once(self):
        for offset in range(10):
            self.publish(offset=offset)
        self.sb.core('ui', block=BLOCK_B)
        self.assertFalse((self.home / 'probes').exists())
        self.retry('')
        self.assertEqual((self.home / 'probes').read_text().splitlines(), [BLOCK_A])
        self.assertFalse((self.home / 'identity-checked').exists())

    def test_direct_start_survives_pane_lock_timeout_and_recovers(self):
        with (self.state / ('.lock-' + BLOCK_A[6:])).open('a+b') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            before = time.monotonic()
            self.hook(REPORT=SID_A)
            self.assertGreaterEqual(time.monotonic() - before, 1.9)
            self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])
            path, = self.directory.iterdir()
            self.assertEqual(json.loads(path.read_text())['candidates'], [self.candidate])
        self.wait_until(lambda: not path.exists())
        self.assertEqual(self.sb.read_rows()[0][6], SID_A)
        self.assertGreaterEqual(len((self.home / 'probes').read_text().splitlines()), 2)

    def test_direct_start_advances_order_and_consumes_older_attempt(self):
        old = self.publish()
        self.publish(SID_B, 1)
        self.hook()
        self.assertFalse(old.exists())
        self.match(SID_B, 1)
        self.assertEqual(self.sb.read_rows()[0][6], SID_A)

    def test_resumed_foreground_job_keeps_event_order_after_another_command(self):
        lines = [self.command, row('501.2', 43, spid=501, cmd='pwd')]
        self.sb.write_records(lines)
        self.candidate['snapshot'] = snapshot(lines, 501)
        for attempt in ((SID_A, 0), (SID_B, 1)):
            self.publish(*attempt)
            self.match(*attempt)
        entries = self.sb.read_rows()
        self.assertEqual(entries[0][6], SID_B)
        self.assertEqual(entries[1][12], 'pwd')

    def test_interrupt_during_cleanup_keeps_the_persisted_claim(self):
        # Signal after the first unlink, with a backlog of older attempts.
        self.candidate['pid'] = DEAD
        first = self.publish()
        for offset in range(1, 512):
            newest = self.directory / f'{self.started + offset}-{SID_A}.json'
            os.link(first, newest)
        self.sb.write_records([row('501.2', 43, spid=501, state='run', cmd='rxr resume ' + SID_A)])
        worker = self.start_cli('resume', SID_A, RXR_SPID='501')
        self.assertTrue(worker.stdout.readline().startswith('X\t'))
        deadline = time.monotonic() + 5
        while newest.exists() and time.monotonic() < deadline:
            self.assertIsNone(worker.poll())
        self.assertFalse(newest.exists())
        worker.send_signal(signal.SIGINT)
        worker.communicate(timeout=5)
        self.assertEqual(self.sb.read_rows()[0][5:7], ['codex', SID_A])

    def test_start_arriving_during_resume_is_checked_before_launch(self):
        stored = row('502.1', 42, kind='codex', sid=SID_A, spid=502, cmd='codex',
                     state='run', apid=os.getpid())
        self.sb.write_records([stored], BLOCK_B)
        path = self.publish()
        path.rename(self.home / 'staged')
        rc, out, err = self.sb.core('resume', SID_A, env={'PUBLISH': str(path)})
        self.assertTrue(path.exists())
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('already running', err)

    def test_manual_resume_from_pending_only_with_original_directory_and_full_id(self):
        path = self.publish(candidates=[dict(self.candidate, pid=DEAD)])
        os.unlink(self.sb.path())
        rc, out, err = self.sb.core('ui', '-a')
        self.assertEqual((rc, out), (0, ''), err)
        self.assertIn(SID_A, err)
        self.assertNotIn('Z\t', self.sb.core('boot')[1])
        self.assertNotEqual(self.sb.core('resume', SID_A[:8])[0], 0)
        self.sb.write_records([row('777.1', 100, state='run', spid=777, cmd='rxr resume ' + SID_A)], BLOCK_B)
        rc, out, err = self.sb.core('resume', SID_A, block=BLOCK_B, env={'RXR_SPID': '777'}, cwd=self.sb.root)
        self.assertEqual((rc, out), (0, 'X\t%s\tcodex\tresume\t%s\n' % (self.sb.home, SID_A)), err)
        self.assertEqual(self.sb.read_rows(BLOCK_B)[0][5:7], ['codex', SID_A])
        self.assertFalse(path.exists())

    def test_live_unreported_client_blocks_duplicate_resume(self):
        self.publish()
        for report in ('', SID_A):
            rc, out, err = self.sb.core('resume', SID_A, env={'REPORT': report})
            self.assertEqual((rc, out), (1, ''))
            self.assertIn('already running', err)
        for env in ({'REPORT': SID_B}, {'IDENTITY': 'ttys001 different'}):
            self.assertEqual(self.sb.core('resume', SID_A, env=env)[0], 0)

    def test_malformed_evidence_and_gc_when_rex_is_down(self):
        path = self.publish()
        for invalid in ({'block': 'block:../escape'}, {'shell': -1}, {'pid': True}, {'snapshot': ''},
                        {'process': ''}, {'pid': 2**31}, {'generation': None}):
            self.publish(candidates=[self.candidate, dict(self.candidate, **invalid)])
            self.assertNotIn(SID_A, self.sb.core('ui', '-a')[2])
        path.write_text('{')
        self.assertNotIn(SID_A, self.sb.core('ui', '-a')[2])
        os.utime(path, (1, 1))
        fresh = self.publish(offset=1)
        tmp, ignored = self.directory / 'x.tmp', self.directory / 'unknown'
        for entry in (tmp, ignored):
            entry.touch()
            os.utime(entry, (1, 1))
        self.assertEqual(self.sb.core('gc')[0], 0)
        self.assertFalse(path.exists())
        self.assertFalse(tmp.exists())
        self.assertTrue(ignored.exists())
        self.assertTrue(fresh.exists())

    def test_unmerged_legacy_owner_and_same_second_conflict(self):
        self.sb.write_records([row('501.1', 42, spid=501), row('502.1', 43, spid=502, n=2)])
        self.candidate['snapshot'] = snapshot([], 501)
        path = self.publish()
        self.sb.write_records([row('501.2', 42, spid=501)], BLOCK_B)
        self.retry()
        self.assertTrue(path.exists())
        self.assertEqual(len(self.sb.read_rows()), 2)
        os.unlink(self.sb.path(BLOCK_B))
        self.retry()
        self.assertFalse(path.exists())
        self.assertEqual(self.sb.read_rows()[-1][5:7], ['codex', SID_A])
