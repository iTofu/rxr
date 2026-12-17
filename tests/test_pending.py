"""Recovery after losing the worker between SessionStart and a Rex report."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import time
import unittest
from unittest import mock

from helpers import BLOCK_A, BLOCK_B, DEAD, SID_A, SID_B, Sandbox, load_core, row


class PendingSessions(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.core = core = load_core(self.sb)
        self.state = Path(self.sb.state)
        self.directory = self.state / '.pending'
        self.command = row('501.1', 42, state='run', spid=501, cmd='codex private-prompt')
        self.sb.write_records([self.command])
        execution = core.Execution(core.Pane(BLOCK_A, 501), DEAD, self.sb.home)
        digest = core.pending.snapshot(core.load(self.sb.path()), 501)
        self.candidate = core.Candidate(execution, 'ttys001 start1', digest)
        self.attempt = core.Pending(core.Session('codex', SID_A), time.time_ns(), (self.candidate,))

    def publish(self, attempt=None):
        attempt = attempt or self.attempt
        self.core.pending.publish(self.sb.state, attempt)
        return self.directory / self.core.pending.filename(attempt)

    @contextlib.contextmanager
    def live(self, *, identity=None, report=SID_A):
        c = self.core
        chain = [(DEAD, 'codex', '/bin/codex'), (501, 'zsh', '/bin/zsh')]
        with mock.patch.object(c, 'alive', return_value=True), \
                mock.patch.object(c, 'process_identities', return_value={DEAD: identity or self.candidate.process}), \
                mock.patch.object(c, 'codex_candidates', side_effect=lambda cwd, pids: pids), \
                mock.patch.object(c, 'ancestors', return_value=chain), \
                mock.patch.object(c, 'codex_report', return_value=report), \
                mock.patch.object(c, 'time', wraps=time) as clock:
            # subprocess.wait() can sleep while reaping ps. Only rxr's own retries matter.
            clock.sleep.side_effect = AssertionError('prompt must not wait')
            yield

    def test_spawn_failure_leaves_only_private_identity_evidence(self):
        c = self.core
        with mock.patch.object(c, 'resolve_codex', return_value=self.attempt) as resolve, \
                mock.patch.dict(c.AGENTS, codex=c.AGENTS['codex']._replace(resolve=resolve)), \
                mock.patch.object(c.sys, 'stdin', io.StringIO(json.dumps({'session_id': SID_A}))), \
                mock.patch.object(c.subprocess, 'Popen', side_effect=OSError('hidden')):
            self.assertEqual(c.hook('codex', 'start'), 0)
        path, = self.directory.iterdir()
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(c.attempts_for(SID_A), [self.attempt])
        self.assertNotIn('private-prompt', path.read_text())
        log = (self.state / '.hook-log').read_text()
        self.assertIn('OSError', log)
        self.assertNotIn(SID_A, log)
        self.assertNotIn(self.sb.home, log)
        self.assertNotIn('hidden', log)

    def test_failed_publication_cleans_temp_and_leaves_history(self):
        c = self.core
        with mock.patch.object(os, 'replace', side_effect=PermissionError), \
                mock.patch.object(c.subprocess, 'Popen') as spawn:
            with self.assertRaises(PermissionError):
                c.defer_codex(self.attempt)
        spawn.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])

    def test_new_core_retries_once_and_commits_only_on_full_evidence(self):
        path = self.publish()
        self.core = c = load_core(self.sb)
        with self.live(report=None):
            c.retry_pending(BLOCK_A)
        with self.live(report=SID_B):
            c.retry_pending(BLOCK_A)
        for process in ('ttys002 start1', 'ttys001 start2'):
            with self.live(identity=process):
                c.retry_pending(BLOCK_A)
        with self.live(), mock.patch.object(c, 'locked', return_value=contextlib.nullcontext(False)):
            c.retry_pending(BLOCK_A)
        with self.live(), mock.patch.object(c, 'shell_owner', return_value=(BLOCK_A, 'reused')):
            c.retry_pending(BLOCK_A)
        with self.live(), mock.patch.object(c, 'codex_candidates', return_value=[]):
            c.retry_pending(BLOCK_A)
        self.assertTrue(path.exists())
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])
        with self.live(), mock.patch.dict(os.environ, REX_BLOCK=BLOCK_A), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as out, mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(c.ui([]), 0)
            self.assertIn('Z\trxr resume ' + SID_A, out.getvalue())
        self.assertFalse(path.exists())
        self.assertEqual(self.sb.read_rows()[0][5:7], ['codex', SID_A])

    def test_crash_between_save_and_unlink_is_idempotent(self):
        path = self.publish()
        with self.live(), mock.patch.object(self.core.pending, 'discard', side_effect=OSError):
            self.core.retry_pending()
        before = self.sb.read_bytes()
        self.assertTrue(path.exists())
        newer = self.attempt._replace(started=self.attempt.started + 1)
        other = self.publish(newer)
        with self.live():
            self.core.codex_match(self.attempt)
        self.assertFalse(path.exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.sb.read_bytes(), before)
        self.assertEqual(self.sb.read_rows()[0][-1], '1')

    def test_newest_start_in_same_tui_wins_in_either_commit_order(self):
        c = self.core
        newer = self.attempt._replace(started=self.attempt.started + 1, session=c.Session('codex', SID_B))
        for order in ((self.attempt, newer), (newer, self.attempt)):
            self.sb.write_records([self.command])
            for attempt in order:
                self.publish(attempt)
            for attempt in order:
                with self.live(report=attempt.session.sid):
                    c.codex_match(attempt)
            entry, = self.sb.read_rows()
            self.assertEqual(entry[5:7], ['codex', SID_B])
            self.assertEqual(entry[-1], '1')

    def test_launch_without_persisted_shell_claim_keeps_evidence(self):
        path = self.publish()
        rc, out, err = self.sb.core('resume', SID_A, block=BLOCK_B)
        self.assertEqual(rc, 0, err)
        self.assertIn('X\t', out)
        self.assertTrue(path.exists())

    def test_repeated_id_advances_order_before_an_older_switch_commits(self):
        c = self.core
        middle = self.attempt._replace(started=self.attempt.started + 1, session=c.Session('codex', SID_B))
        newest = self.attempt._replace(started=self.attempt.started + 2)
        for attempt in (self.attempt, middle, newest):
            self.publish(attempt)
        for attempt in (self.attempt, newest, middle):
            with self.live(report=attempt.session.sid):
                c.codex_match(attempt)
        entry, = self.sb.read_rows()
        self.assertEqual(entry[5:7], ['codex', SID_A])
        self.assertEqual(entry[-1], '1')

    def test_consumed_attempt_cannot_commit_after_waiting_for_session_lock(self):
        c = self.core
        path = self.publish()

        @contextlib.contextmanager
        def concurrent_claim(sid):
            path.unlink()
            yield True

        with self.live(), mock.patch.object(c, 'session_lock', concurrent_claim):
            c.codex_match(self.attempt)
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])

    def test_missing_identity_of_live_client_never_allows_duplicate_resume(self):
        self.publish()
        c = self.core
        with self.live(), mock.patch.object(c, 'process_identities', return_value={}), \
                mock.patch.object(c, 'go') as go, mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(c._resume([SID_A]), 1)
            go.assert_not_called()

    def test_retry_probes_each_unreported_client_once(self):
        c = self.core
        for offset in range(10):
            self.publish(self.attempt._replace(started=self.attempt.started + offset))
        with self.live(report=None):
            c.retry_pending()
            c.codex_report.assert_called_once_with(BLOCK_A, DEAD)
            c.process_identities.assert_not_called()

    def test_direct_start_survives_pane_lock_timeout_and_recovers(self):
        c = self.core
        with self.live(), mock.patch.object(c.subprocess, 'Popen') as start, \
                mock.patch.object(c, 'locked', side_effect=[contextlib.nullcontext(True), contextlib.nullcontext(False)]):
            c.defer_codex(self.attempt._replace(direct=True))
        start.assert_called_once()
        self.assertEqual(self.sb.read_rows(), [self.command.split('\t')])
        self.assertEqual(c.attempts_for(SID_A), [self.attempt])
        with self.live():
            c.retry_pending()
        self.assertEqual(self.sb.read_rows()[0][6], SID_A)
        self.assertEqual(c.attempts_for(SID_A), [])

    def test_direct_start_advances_order_and_consumes_older_attempt(self):
        c = self.core
        old = self.publish()
        middle = self.attempt._replace(started=self.attempt.started + 1, session=c.Session('codex', SID_B))
        self.publish(middle)
        with self.live():
            c.defer_codex(self.attempt._replace(started=self.attempt.started + 2, direct=True))
        self.assertFalse(old.exists())
        with self.live(report=SID_B):
            c.codex_match(middle)
        self.assertEqual(self.sb.read_rows()[0][6], SID_A)

    def test_resumed_foreground_job_keeps_event_order_after_another_command(self):
        c = self.core
        self.sb.write_records([self.command, row('501.2', 43, spid=501, cmd='pwd')])
        candidate = self.candidate._replace(snapshot=c.pending.snapshot(c.load(self.sb.path()), 501))
        first = self.attempt._replace(candidates=(candidate,))
        second = first._replace(started=first.started + 1, session=c.Session('codex', SID_B))
        for attempt in (first, second):
            self.publish(attempt)
            with self.live(report=attempt.session.sid):
                c.codex_match(attempt)
        entries = self.sb.read_rows()
        self.assertEqual(entries[0][6], SID_B)
        self.assertEqual(entries[1][12], 'pwd')

    def test_interrupt_during_cleanup_keeps_the_persisted_claim(self):
        c = self.core
        path = self.publish()
        self.sb.write_records([row('501.2', 43, spid=501, state='run', cmd='rxr resume ' + SID_A)])

        def interrupt(attempts):
            path.unlink()
            raise KeyboardInterrupt

        fields = dict(kind='codex', sid=SID_A, cwd=self.sb.home, flags='-')
        with mock.patch.dict(os.environ, REX_BLOCK=BLOCK_A, RXR_SPID='501'), \
                mock.patch.object(c, 'consume_attempts', interrupt), self.assertRaises(KeyboardInterrupt):
            c.claim(fields, lambda: 0, [self.attempt])
        self.assertEqual(self.sb.read_rows()[0][6], SID_A)

    def test_start_arriving_during_resume_is_checked_before_launch(self):
        c = self.core
        stored = row('502.1', 42, kind='codex', sid=SID_A, spid=502, cmd='codex')
        self.sb.write_records([stored], BLOCK_B)

        def during_probe(*args):
            self.publish()
            return []

        with self.live(report=None), mock.patch.object(c, 'running', during_probe), \
                mock.patch.object(c, 'refuse') as refuse, mock.patch.object(c, 'go') as go:
            self.assertEqual(c._resume([SID_A]), 1)
            refuse.assert_called_once_with([DEAD])
            go.assert_not_called()

    def test_manual_resume_from_pending_only_with_original_directory_and_full_id(self):
        path = self.publish()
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
        path = self.publish()
        c = self.core
        with self.live(report=None), mock.patch.object(c, 'refuse') as refuse, mock.patch.object(c, 'go') as go:
            self.assertEqual(c._resume([SID_A]), 1)
            refuse.assert_called_once_with([DEAD])
            go.assert_not_called()
        self.assertTrue(path.exists())

    def test_malformed_evidence_and_gc_when_rex_is_down(self):
        path = self.publish()
        data = json.loads(path.read_text())
        for invalid in ({'block': 'block:../escape'}, {'shell': -1}, {'pid': True}, {'snapshot': ''}):
            candidate = dict(data['candidates'][0], **invalid)
            path.write_text(json.dumps(dict(data, candidates=[candidate])))
            self.assertEqual(self.core.attempts_for(SID_A), [])
        path.write_text('{')
        self.assertEqual(self.core.attempts_for(SID_A), [])
        os.utime(path, (1, 1))
        fresh = self.publish(self.attempt._replace(started=self.attempt.started + 1))
        self.assertEqual(self.sb.core('gc')[0], 0)
        self.assertFalse(path.exists())
        self.assertTrue(fresh.exists())

    def test_unmerged_legacy_owner_and_same_second_conflict(self):
        c = self.core
        self.sb.write_records([row('501.1', 42, spid=501), row('502.1', 43, spid=502, n=2)])
        self.assertEqual(len(c.load(self.sb.path())), 1)
        with self.live():
            self.assertEqual(list(c.codex_panes([DEAD], self.sb.home)), [self.candidate.execution])
            self.sb.write_records([row('501.2', 42, spid=501)], BLOCK_B)
            self.assertEqual(list(c.codex_panes([DEAD], self.sb.home)), [])
            with mock.patch.object(c, 'shell_owner', return_value=(BLOCK_A, 'active')):
                result, = c.codex_panes([DEAD], self.sb.home)
                self.assertEqual(result.pane, c.Pane(BLOCK_A, 501, 'active'))
            with mock.patch.object(c, 'shell_owner', return_value=('', '')):
                self.assertEqual(list(c.codex_panes([DEAD], self.sb.home)), [])
