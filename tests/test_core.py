"""rxr-core, file level: records, merging, ordering, banner, seconds, i18n, resume, gc."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import (BLOCK_A, BLOCK_B, CORE, DEAD, NOWHERE, REAL_HOME, SID_A, SID_B, SID_C, TIME_RE,
                     Sandbox, epoch, load_core, row, stand_in, write_json)

T1, T2, T3, T4, T5 = (epoch('10:00:%02d' % s) for s in (1, 2, 3, 4, 5))


def lines_with(text, needle):
    return [ln for ln in text.splitlines() if needle in ln]


class Base(unittest.TestCase):
    lang = 'en_US.UTF-8'

    def setUp(self):
        self.sb = Sandbox(lang=self.lang)

    def tearDown(self):
        self.sb.cleanup()


# ---------------------------------------------------------------- records

class Records(Base):
    def test_reused_agent_pid_keeps_the_previous_shells_session(self):
        core = load_core(self.sb)
        self.sb.write_records([
            row('501.1', T1, kind='pi', sid=SID_A, state='run', spid=501, apid=601, cmd='pi'),
            row('502.2', T2, kind='pi', state='run', spid=502, cmd='pi'),
        ])
        core.record_start(self.sb.path(), 'pi', SID_B, 601, 502, '/w', '-')
        self.assertEqual([(r[0], r[6]) for r in self.sb.read_rows()], [('501.1', SID_A), ('502.2', SID_B)])

    def test_old_13_column_rows_read_as_once(self):
        self.sb.write_records([row('100.1', T1, cmd='ls'), row('100.2', T2, cmd='pwd')])
        before = self.sb.read_bytes()
        rc, out, err = self.sb.core('ui')
        self.assertEqual((rc, out), (0, ''), 'no agent session to prefill is not an error')
        self.assertIn('No agent session in this pane can be resumed', err)
        self.assertIn('ls', err)
        self.assertIn('pwd', err)
        self.assertNotIn('×', err)
        self.assertEqual(self.sb.read_bytes(), before, 'rxr must not rewrite the file')

    def test_read_merge_same_session(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='exit', cmd='claude'),
            row('100.2', T2, cmd='date'),
            row('100.3', T3, kind='claude', sid=SID_A, state='exit', cmd='claude --resume ' + SID_A),
        ])
        rc, out, err = self.sb.core('ui')
        self.assertEqual(rc, 0)
        rows = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertEqual(len(rows), 2, err)
        self.assertIn('session a1000000 ×2', rows[-1])
        self.assertIn('11-28 10:00:03', rows[-1], 'the newest row stands for the session')
        self.assertEqual(out, 'Z\trxr resume %s  # claude --resume %s\n' % (SID_A, SID_A))

    def test_typed_native_resume_counts_into_the_session(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='agy', sid=SID_B, state='exit', cmd='agy'),
            row('100.2', T2, cmd='agy --resume=' + SID_B),
        ])
        rc, out, err = self.sb.core('ui')
        self.assertIn('conversation b2000000 ×2', err)
        self.assertIn('agy --resume ' + SID_B, out)

    def test_same_command_same_dir_reads_as_one_row(self):
        self.sb.write_records([row('100.1', T1, cmd='git status', cwd='/tmp/w'),
                               row('100.2', T2, cmd='git status', cwd='/tmp/w'),
                               row('100.3', T3, cmd='git status', cwd='/tmp/w', code='1')])
        rc, out, err = self.sb.core('ui')
        rows = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertEqual(len(rows), 1, err)
        self.assertRegex(rows[0], r'^  1  11-28 10:00:03  command +exited +git status ×3  +/tmp/w$')

    def test_same_command_other_dir_stays_apart(self):
        self.sb.write_records([row('100.1', T1, cmd='make', cwd='/tmp/a'),
                               row('100.2', T2, cmd='make', cwd='/tmp/b'),
                               row('100.3', T3, cmd='make', cwd='/tmp/a')])
        rc, out, err = self.sb.core('ui')
        rows = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertEqual(len(rows), 2, err)
        self.assertIn('make ×2', rows[1])
        self.assertTrue(rows[1].endswith('/tmp/a'))
        self.assertNotIn('×', rows[0])

    def test_banner_counts_distinct_commands(self):
        self.sb.write_records([row('100.1', T1, cmd='x'), row('100.2', T2, cmd='y'),
                               row('100.3', T3, cmd='x', code='2'), row('100.4', T4, cmd='z'),
                               row('100.5', T5, cmd='w')])
        rc, out, err = self.sb.core('boot')
        body = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertEqual([re.split(r'  +', ln)[-1] for ln in body], ['x ×2', 'z', 'w'])
        self.assertIn('11-28 10:00:03  exit code 2', body[0], 'time and state of the newest run')

    def test_long_command_keeps_its_count(self):
        long = 'echo' + ' word' * 20
        self.sb.write_records([row('100.1', T1, cmd=long), row('100.2', T2, cmd=long)])
        rc, out, err = self.sb.core('ui')
        what = [ln for ln in err.splitlines() if TIME_RE.search(ln)][0]
        self.assertIn('…' + ' ×2', what)
        rc, out, err = self.sb.core('boot')
        self.assertIn('… ×2', err)

    def test_write_merge_and_n_column(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='exit', n=2),
            row('100.2', T2, cmd='date'),
            row('h%d.3' % DEAD, T3, kind='claude', sid=SID_A, state='run'),
        ])
        self.sb.core('boot')  # writes flag h, so the file is saved
        rows = self.sb.read_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(len(r) == 14 for r in rows))
        claude = [r for r in rows if r[5] == 'claude']
        self.assertEqual(len(claude), 1)
        self.assertEqual(claude[0][13], '3')
        self.assertEqual(claude[0][11], 'h')
        self.assertEqual([r[13] for r in rows if r[5] == 'cmd'], ['1'])

    def test_at_most_ten_rows(self):
        self.sb.transcript(SID_A)
        rows = [row('100.%d' % i, T1 - 100 + i, cmd='echo %d' % i) for i in range(11)]
        rows.append(row('h%d.9' % DEAD, T5, kind='claude', sid=SID_A, state='run'))
        self.sb.write_records(rows)
        self.sb.core('boot')
        saved = self.sb.read_rows()
        self.assertEqual(len(saved), 10)
        self.assertEqual(saved[-1][5], 'claude')
        self.assertEqual(saved[0][12], 'echo 2', 'the oldest rows go first')

    def test_codex_end_hook_marks_the_row(self):
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='codex', sid=SID_C, state='run', apid=DEAD)],
                              block=BLOCK_B)
        rc, out, _ = self.sb.core('hook', 'codex', 'end', block=None,
                                  stdin=json.dumps({'session_id': SID_C, 'reason': 'other'}))
        self.assertEqual((rc, out), (0, ''))
        r = self.sb.read_rows(BLOCK_B)[0]
        self.assertEqual((r[3], r[4]), ('unk', 'r:other'))
        self.assertGreaterEqual(int(r[2]), int(time.time()) - 60, 't1 is now, in seconds')

    def test_agy_hook_always_answers_json(self):
        rc, out, _ = self.sb.core('hook', 'agy', 'start', stdin='not json')
        self.assertEqual((rc, out), (0, '{}\n'))

    def test_hook_outside_an_agent_records_nothing(self):
        rc, out, _ = self.sb.core('hook', 'claude', 'start', stdin=json.dumps({'session_id': SID_A}))
        self.assertEqual((rc, out), (0, ''))
        self.assertFalse(os.path.exists(self.sb.path()))

    def test_hook_inside_tmux_or_screen_records_nothing(self):
        core = load_core(self.sb)
        core.STATE, core.CLAUDE = self.sb.state, os.path.join(self.sb.home, '.claude')
        apid = 4242
        write_json(os.path.join(core.CLAUDE, 'sessions', '%d.json' % apid),
                   {'sessionId': SID_A, 'kind': 'interactive', 'entrypoint': 'cli', 'cwd': '/tmp'})
        chain = [(apid, 'claude', '/x/claude'), (777, 'zsh', '/bin/zsh')]

        def hook(**env):
            with mock.patch.object(core, 'ancestors', return_value=chain), \
                    mock.patch.object(core.sys, 'stdin', io.StringIO(json.dumps({'session_id': SID_A}))), \
                    mock.patch.dict(os.environ, dict({'REX_BLOCK': BLOCK_A}, **env)):
                for k in ('TMUX', 'STY'):
                    if not env.get(k):
                        os.environ.pop(k, None)
                core._hook('claude', 'start')

        hook(TMUX='/tmp/tmux-1/default,1,0')
        hook(STY='1.ttys001.host')
        self.assertFalse(os.path.exists(self.sb.path()))
        hook()  # control: the same hook in the Rex pane itself is recorded
        self.assertEqual(self.sb.read_rows()[0][5:7], ['claude', SID_A])

    def test_hook_with_an_odd_block_id_records_nothing(self):
        core = load_core(self.sb)
        core.STATE, core.CLAUDE = self.sb.state, os.path.join(self.sb.home, '.claude')
        apid = 4242
        write_json(os.path.join(core.CLAUDE, 'sessions', '%d.json' % apid),
                   {'sessionId': SID_A, 'kind': 'interactive', 'entrypoint': 'cli', 'cwd': '/tmp'})
        chain = [(apid, 'claude', '/x/claude'), (777, 'zsh', '/bin/zsh')]
        for block in ('block:../escape', 'block:a.b', 'block:-x', 'block:', BLOCK_A):
            with mock.patch.object(core, 'ancestors', return_value=chain), \
                    mock.patch.object(core.sys, 'stdin', io.StringIO(json.dumps({'session_id': SID_A}))), \
                    mock.patch.dict(os.environ, {'REX_BLOCK': block}):
                os.environ.pop('TMUX', None)
                os.environ.pop('STY', None)
                core._hook('claude', 'start')
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, '..', 'escape')))
        self.assertEqual(sorted(os.listdir(self.sb.state)), ['.lock-' + BLOCK_A[6:], '.seen-claude', BLOCK_A[6:]],
                         'only the control')

    def test_split_only_on_newline_and_clean_control_characters(self):
        core = load_core(self.sb)
        core.STATE = self.sb.state
        self.sb.write_records([row('100.1', T1, cmd='echo a\u2028b\rc\x85d'), row('100.2', T2, cmd='ls')])
        entries = core.load(self.sb.path())
        self.assertEqual([e['cmd'] for e in entries], ['echo a\u2028b\rc\x85d', 'ls'])
        core.save(self.sb.path(), entries)
        data = self.sb.read_bytes().decode('utf-8')
        self.assertFalse(re.search('[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]', data), repr(data))
        self.assertEqual([r[12] for r in self.sb.read_rows()], ['echo a b c d', 'ls'])

    def test_terminal_escapes_are_not_printed(self):
        self.sb.transcript(SID_A)
        evil = '/tmp/x\x1b]52;c;x\x07y'
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='run', cwd=evil,
                                   lcwd=evil + '/sub', cmd='claude \x1b[2J\u202e')])
        for args in (('ui',), ('ui', '-a'), ('boot',)):
            rc, out, err = self.sb.core(*args)
            self.assertNotRegex(err, '[\x07\x1b\u202e]', args)
            self.assertIn('/tmp/x?]52;c;x?y', err, args)
        self.sb.write_records([row('100.1', T1, cmd='make', cwd=evil), row('100.2', T2, cmd='ls \x1b[2J')])
        rc, out, err = self.sb.core('boot')
        self.assertNotRegex(err, '[\x07\x1b]')
        self.assertIn('ls ?[2J', err)


# ---------------------------------------------------------------- ordering

class Ordering(Base):
    def numbers(self, err):
        return [int(ln.split()[0]) for ln in err.splitlines() if TIME_RE.search(ln)]

    def test_manual_resume_rechecks_opencode_after_prefill(self):
        import sqlite3
        sid = 'ses_0123456789abABCDEFGHIJKLMN'
        db = os.path.join(self.sb.root, 'opencode.db')
        env = {'OPENCODE_DB': db}
        con = sqlite3.connect(db)
        self.addCleanup(con.close)
        con.execute('create table session_v2 (id text primary key)')
        con.execute('insert into session_v2 values (?)', (sid,))
        con.commit()
        self.sb.write_records([row('100.1', T1, kind='opencode', sid=sid)])
        self.assertIn('Z\trxr resume ' + sid, self.sb.core('ui', env=env)[1])
        con.execute('delete from session_v2')
        con.commit()
        for arg in (sid, sid[:12]):
            with self.subTest(arg=arg):
                rc, out, err = self.sb.core('resume', arg, env=env)
                self.assertEqual((rc, out), (1, ''), err)
                self.assertIn(sid, err)
        con.execute('insert into session_v2 values (?)', (sid,))
        con.commit()
        rc, out, err = self.sb.core('resume', sid, env=env)
        self.assertEqual((rc, out), (0, 'X\t/tmp\topencode\t-s\t%s\n' % sid), err)

    def test_same_prefix_in_another_pane_keeps_the_selected_session(self):
        other = SID_A[:-1] + '2'
        self.sb.transcript(SID_A)
        self.sb.write_records([row('100.1', T1, kind='claude', sid=SID_A, state='run')])
        self.sb.write_records([row('200.1', T2, kind='claude', sid=other)], block=BLOCK_B)
        for args in (('ui',), ('ui', '1'), ('boot',)):
            with self.subTest(args=args):
                rc, out, err = self.sb.core(*args)
                self.assertEqual(rc, 0, err)
                self.assertIn('Z\trxr resume ' + SID_A, out)
                self.assertIn('session ' + SID_A, err)

    def test_deleted_opencode_session_is_listed_but_never_prefilled(self):
        import sqlite3
        sid = 'ses_0123456789abABCDEFGHIJKLMN'
        db = os.path.join(self.sb.root, 'opencode.db')
        env = {'OPENCODE_DB': db}
        con = sqlite3.connect(db)
        self.addCleanup(con.close)
        con.execute('create table session_v2 (id text primary key)')
        self.sb.transcript(SID_A)
        self.sb.write_records([row('100.1', T1, kind='claude', sid=SID_A),
                               row('100.2', T2, kind='opencode', cmd='opencode -s ' + sid)])
        before = self.sb.read_bytes()
        rc, out, err = self.sb.core('ui', env=env)
        self.assertEqual((rc, out), (0, 'Z\trxr resume %s  # claude --resume %s\n' % (SID_A, SID_A)))
        self.assertIn('a1000000', lines_with(err, '← prefilled')[0])
        self.assertIn(sid[:12], err)
        rc, out, err = self.sb.core('ui', '1', env=env)
        self.assertEqual((rc, out), (1, ''))
        self.assertNotIn('← prefilled', err)
        self.assertIn('Entry 1', err)
        con.execute('insert into session_v2 values (?)', (sid,))
        con.commit()
        for args in ((), ('1',)):
            rc, out, err = self.sb.core('ui', *args, env=env)
            self.assertEqual((rc, out), (0, 'Z\trxr resume %s  # opencode -s %s\n' % (sid, sid)))
        self.assertEqual(self.sb.read_bytes(), before)

    def test_oldest_on_top_newest_is_one(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='exit'),
            row('100.2', T2, cmd='ls'),
            row('100.3', T3, cmd='pwd'),
        ])
        rc, out, err = self.sb.core('ui')
        self.assertEqual(self.numbers(err), [3, 2, 1])
        last = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertIn('pwd', last[-1])
        self.assertIn('← prefilled', last[0])
        self.assertIn(SID_A, out)

    def test_pick_by_number(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='exit'),
            row('100.2', T2, cmd='ls'),
        ])
        rc, out, err = self.sb.core('ui', '1')
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('Entry 1 has no session ID', err)
        rc, out, err = self.sb.core('ui', '2')
        self.assertEqual(rc, 0)
        self.assertIn('rxr resume ' + SID_A, out)
        rc, out, err = self.sb.core('ui', '9')
        self.assertEqual(rc, 2)
        self.assertIn('there is no entry 9 (this pane has 2)', err)

    def test_mark_only_what_is_prefilled(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='exit'),
            row('100.2', T2, kind='opencode', state='run', cmd='opencode'),
        ])
        rc, out, err = self.sb.core('ui', '1')
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('Entry 1 has no session ID', err)
        self.assertNotIn('prefilled', err, 'nothing was prefilled, so no row says so')
        rc, out, err = self.sb.core('ui', '2')
        self.assertEqual(rc, 0)
        marked = [ln for ln in err.splitlines() if 'prefilled' in ln]
        self.assertEqual(len(marked), 1)
        self.assertIn('session a1000000', marked[0])

    def test_same_second_keeps_run_order(self):
        self.sb.write_records([row('100.1', T1, cmd='first'), row('100.2', T1, cmd='second')])
        rc, out, err = self.sb.core('ui')
        rows = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertTrue(rows[-1].lstrip().startswith('1') and 'second' in rows[-1])

    def test_all_panes_oldest_pane_first(self):
        self.sb.write_records([row('100.1', T3, cmd='newer')], block=BLOCK_A)
        self.sb.write_records([row('100.1', T1, cmd='older')], block=BLOCK_B)
        rc, out, err = self.sb.core('ui', '-a')
        self.assertEqual(rc, 0)
        self.assertLess(err.index('pane bbbbbbbb'), err.index('pane aaaaaaaa'))
        self.assertIn('cannot reach the Rex Server', err)
        self.assertIn('rxr resume <session ID>', err)

    def test_all_panes_show_unambiguous_session_ids(self):
        other = SID_A[:-1] + '2'
        self.sb.write_records([row('100.1', T1, kind='claude', sid=SID_A, n=2),
                               row('100.2', T2, kind='claude', sid=SID_B)])
        self.sb.write_records([row('200.1', T3, kind='claude', sid=other),
                               row('200.2', T4, kind='claude', sid=SID_B)], block=BLOCK_B)
        rc, out, err = self.sb.core('ui', '-a')
        self.assertEqual((rc, out), (0, ''))
        self.assertIn('session %s ×2' % SID_A, err)
        self.assertIn('session ' + other, err)
        self.assertEqual(err.count('session b2000000 '), 2, 'one session in two panes keeps its short ID')

    def test_empty_pane(self):
        rc, out, err = self.sb.core('ui')
        self.assertEqual((rc, out), (0, ''), 'nothing to show is not an error')
        self.assertIn('nothing recorded in this pane yet', err)
        rc, out, err = self.sb.core('ui', '-a')
        self.assertEqual((rc, out), (0, ''))
        self.assertIn('nothing recorded yet', err)
        rc, out, err = self.sb.core('ui', '1')
        self.assertEqual((rc, out), (2, ''), 'asking for an entry that is not there still is')
        self.assertIn('there is no entry 1 (this pane has 0)', err)


# ---------------------------------------------------------------- banner

class Banner(Base):
    def test_agent_interrupted_prefills_every_time_history_once(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([row('100.1', T1, cmd='ls'),
                               row('h%d.2' % DEAD, T2, t1=T5, kind='claude', sid=SID_A, state='run',
                                   cwd='/tmp/proj', lcwd='/tmp/proj/sub', cmd='claude')])
        line = 'rxr resume %s  # claude --resume %s' % (SID_A, SID_A)
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, 'H\t%s\nZ\t%s\n' % (line, line))
        self.assertIn('Claude Code  session a1000000  interrupted by restart  (last seen 11-28 10:00:05)', err)
        self.assertIn('Enter resumes', err)
        self.assertRegex(err, r'last in +/tmp/proj/sub')
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, 'Z\t%s\n' % line, 'second restart: prefill again, history already has it')

    def test_agent_exited_history_only(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([row('h%d.2' % DEAD, T2, kind='claude', sid=SID_A, state='exit')])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, 'H\trxr resume %s  # claude --resume %s\n' % (SID_A, SID_A))
        self.assertIn('exited normally  (11-28 10:00:02)', err)
        self.assertIn('press ↑', err)
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '')

    def test_agent_state_unknown_hint_only(self):
        os.makedirs(os.path.join(self.sb.home, '.gemini/antigravity-cli/conversations'))
        open(os.path.join(self.sb.home, '.gemini/antigravity-cli/conversations', SID_B + '.db'), 'w').close()
        self.sb.write_records([row('h%d.2' % DEAD, T2, kind='agy', sid=SID_B, state='unk')])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '')
        self.assertIn('agy  conversation b2000000  state unknown', err)
        self.assertIn('Not sure it was interrupted', err)

    def test_deleted_transcript_shows_nothing(self):
        self.sb.write_records([row('h%d.2' % DEAD, T2, kind='claude', sid=SID_A, state='run')])
        rc, out, err = self.sb.core('boot')
        self.assertEqual((out, err), ('', ''))

    def test_agent_without_id(self):
        self.sb.write_records([row('100.2', T2, kind='aider', state='run', cmd='aider --model x')])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '')
        self.assertIn('No session ID was recorded', err)

    def test_last_entry_a_command(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([
            row('h%d.1' % DEAD, T1 - 60, kind='claude', sid=SID_A, state='exit', n=2),
            row('100.1', T1, cmd='echo old'),
            row('100.2', T2, cmd='false', code='1', cwd='/tmp/a'),
            row('100.3', T3, cmd='curl -H "Authorization: Bearer abc" https://example.invalid'),
            row('100.4', T4, cmd='sleep 300', state='run'),
        ])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '', 'no prefill, no history line')
        self.assertIn('recent commands in this pane', err)
        self.assertIn('Earlier: Claude Code session a1000000 ×2 (exited); type rxr to see it', err)
        self.assertNotIn('echo old', err)
        body = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertEqual(len(body), 3)
        self.assertIn('exit code 1', body[0])
        self.assertIn('(in /tmp/a)', body[0])
        self.assertIn('curl [arguments hidden]', body[1])
        self.assertNotIn('Bearer', err)
        self.assertIn('interrupted by restart', body[2])
        self.assertIn('sleep 300', body[2])
        starts = {ln.index(TIME_RE.search(ln).group()) for ln in body}
        states = {re.search(r'(exit code 1|finished|interrupted by restart)', ln).start() for ln in body}
        cmds = {ln.index(w) for ln, w in zip(body, ('false', 'curl', 'sleep'))}
        self.assertEqual((len(starts), len(states), len(cmds)), (1, 1, 1), 'columns line up')

    def test_earlier_prefers_a_session_that_can_be_resumed(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([
            row('h%d.1' % DEAD, T1 - 60, kind='claude', sid=SID_A, state='run'),
            row('100.1', T1, kind='opencode', state='run', cmd='opencode'),
            row('100.2', T2, cmd='ls'),
        ])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '')
        self.assertIn('Earlier: Claude Code session a1000000 (interrupted); type rxr to see it', err)
        self.assertNotIn('opencode', err)

    def test_earlier_falls_back_to_an_agent_without_id(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1 - 60, kind='claude', sid=SID_A, state='run'),  # transcript deleted
            row('100.1', T1, kind='opencode', state='run', cmd='opencode'),
            row('100.2', T2, cmd='ls'),
        ])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '')
        self.assertIn('Earlier: opencode (interrupted); type rxr to see it', err)
        self.assertNotIn('a1000000', err)

    def test_agent_without_id_mentions_an_older_resumable_session(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='run'),
            row('100.2', T2, kind='opencode', state='run', cmd='opencode'),
        ])
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '', 'only the newest entry may be prefilled, and it has no ID')
        self.assertIn('No session ID was recorded', err)
        self.assertIn('Earlier: Claude Code session a1000000 (interrupted); type rxr to see it', err)

    def test_resumed_later_in_another_pane(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='run')], block=BLOCK_A)
        self.sb.write_records([row('h%d.2' % DEAD, T3, kind='claude', sid=SID_A, state='run')], block=BLOCK_B)
        rc, out, err = self.sb.core('boot')
        self.assertEqual(out, '')
        self.assertIn('was resumed later in pane bbbbbbbb', err)

    def test_rex_resume_line_shows_native_command(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([row('100.1', T1, kind='claude', sid=SID_A, state='exit',
                                   cmd='rxr resume %s  # claude --resume %s' % (SID_A, SID_A))])
        rc, out, err = self.sb.core('boot')
        self.assertRegex(err, r'command +claude --resume ' + SID_A)

    def test_no_block_no_banner(self):
        rc, out, err = self.sb.core('boot', block=None)
        self.assertEqual((rc, out, err), (0, '', ''))


# ---------------------------------------------------------------- seconds

class Seconds(Base):
    def test_same_minute_entries_differ(self):
        a, b = epoch('09:15:07'), epoch('09:15:48')
        self.sb.write_records([row('100.1', a, cmd='make'), row('100.2', b, cmd='make test')])
        rc, out, err = self.sb.core('ui')
        rows = [ln for ln in err.splitlines() if TIME_RE.search(ln)]
        self.assertIn('11-28 09:15:07', rows[0])
        self.assertIn('11-28 09:15:48', rows[1])

    def test_columns_line_up(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, epoch('23:59:59', '2026-11-27'), kind='claude', sid=SID_A, state='exit'),
            row('100.2', T1, cmd='ls'),
            row('100.3', T2, kind='aider', state='exit', cmd='aider'),
        ])
        rc, out, err = self.sb.core('ui')
        lines = [ln for ln in err.splitlines() if TIME_RE.search(ln) and not ln.lstrip().startswith('Last')]
        self.assertEqual(len(lines), 3)
        self.assertIn('11-27 23:59:59', lines[0], 'other days: same format')
        self.assertEqual(len({TIME_RE.search(ln).start() for ln in lines}), 1)
        head = [ln for ln in err.splitlines() if ln.strip().startswith('#')][0]
        for col in ('time', 'type', 'state', 'what', 'dir'):
            starts = {head.index(col)}
            self.assertEqual(len(starts), 1)
        self.assertEqual(head.index('time'), TIME_RE.search(lines[0]).start())
        what = head.index('what')
        self.assertEqual({ln[what:].split()[0] for ln in lines}, {'session', 'ls', 'aider'})

    def test_seen_line_and_banner_have_seconds(self):
        self.sb.write_records([row('100.1', T1, cmd='ls')])
        seen = os.path.join(self.sb.state, '.seen-claude')
        open(seen, 'w').close()
        os.utime(seen, (T4, T4))
        rc, out, err = self.sb.core('ui')
        self.assertIn('Last recorded: Claude 11-28 10:00:04 · agy never · Codex never', err)
        rc, out, err = self.sb.core('ui', '-a')
        self.assertIn('11-28 10:00:01', err)
        rc, out, err = self.sb.core('boot')
        self.assertIn('11-28 10:00:01', err)

    def test_help_shows_the_format(self):
        rc, out, err = self.sb.core('help')
        self.assertEqual(rc, 0)
        self.assertIn('MM-DD HH:MM:SS', err)
        self.assertRegex(err, TIME_RE)


# ---------------------------------------------------------------- i18n

class I18n(Base):
    def msg(self, **env):
        rc, out, err = self.sb.core('ui', env=dict({'LANG': None}, **env))
        return err

    def test_language_choice(self):
        en, zh = 'nothing recorded in this pane yet', '这个窗格还没有记录'
        self.assertIn(en, self.msg())
        self.assertIn(zh, self.msg(LANG='zh_CN.UTF-8'))
        self.assertIn(en, self.msg(LANG='zh_CN.UTF-8', LC_ALL='en_US.UTF-8'))
        self.assertIn(en, self.msg(LANG='zh_CN.UTF-8', LC_ALL='C'))
        self.assertIn(zh, self.msg(LANG='en_US.UTF-8', LC_ALL='', LC_MESSAGES='zh_TW.UTF-8'))
        self.assertIn(en, self.msg(LANG='en_US.UTF-8', LC_MESSAGES='en_GB.UTF-8', LC_ALL=''))
        self.assertIn(zh, self.msg(LANG='zh_CN.UTF-8', LC_MESSAGES=''))

    def test_chinese_banner_and_table(self):
        self.sb.transcript(SID_A)
        self.sb.write_records([row('100.1', T1, cmd='ls'),
                               row('h%d.2' % DEAD, T2, t1=T5, kind='claude', sid=SID_A, state='run')])
        env = {'LANG': 'zh_CN.UTF-8'}
        rc, out, err = self.sb.core('boot', env=env)
        self.assertIn('Claude Code  会话 a1000000  被重启打断  （最后记录 11-28 10:00:05）', err)
        self.assertIn('命令已经填好', err)
        rc, out, err = self.sb.core('ui', env=env)
        head = [ln for ln in err.splitlines() if ln.strip().startswith('#')][0]
        for col in ('时间', '类型', '状态', '内容', '目录'):
            self.assertIn(col, head)
        rows = [ln for ln in err.splitlines() if TIME_RE.search(ln) and '各家' not in ln]
        self.assertEqual(len({TIME_RE.search(ln).start() for ln in rows}), 1)
        self.assertIn('← 已预填', rows[-1])
        self.assertIn('各家最后记录：Claude 无记录', err)
        rc, out, err = self.sb.core('help', env=env)
        self.assertIn('接回 Rex 窗格里的 agent 会话', err)
        self.assertIn('MM-DD HH:MM:SS', err)

    def test_chinese_command_banner(self):
        self.sb.write_records([row('100.1', T1, cmd='make', state='sig', code='143')])
        rc, out, err = self.sb.core('boot', env={'LANG': 'zh_CN.UTF-8'})
        self.assertIn('这个窗格最近的命令', err)
        self.assertIn('被信号终止', err)

    def test_every_message_has_both_languages(self):
        core = load_core()
        for key, (en, zh) in core.MSG.items():
            self.assertTrue(en and zh, key)
            self.assertEqual(self.holes(en), self.holes(zh), key)
            self.assertFalse(any('一' <= ch <= '鿿' for ch in en), key)
        self.assertEqual(len(core.HELP), 2)
        self.assertEqual(self.holes(core.HELP[0]), self.holes(core.HELP[1]))

    def test_installer_messages_have_both_languages(self):
        import importlib.machinery
        import importlib.util
        from helpers import INSTALL
        loader = importlib.machinery.SourceFileLoader('rxr_install', INSTALL)
        spec = importlib.util.spec_from_loader('rxr_install', loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        for key, (en, zh) in mod.MSG.items():
            self.assertTrue(en and zh, key)
            self.assertEqual(self.holes(en), self.holes(zh), key)

    @staticmethod
    def holes(s):
        return sorted(re.findall(r'%(?:\(\w+\))?[sd]', s))


# ---------------------------------------------------------------- config

class Config(Base):
    def setUp(self):
        super().setUp()
        self.file = self.sb.config  # $XDG_CONFIG_HOME/rxr/config, inside the sandbox

    def write(self, text, path=None):
        path = path or self.file
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)

    def read(self, path=None):
        with open(path or self.file, encoding='utf-8') as f:
            return f.read()

    def ok(self, *args, **kw):
        rc, out, err = self.sb.core('config', *args, **kw)
        self.assertEqual(rc, 0, err)
        return out, err

    def test_missing_file(self):
        out, err = self.ok()
        self.assertEqual(out, 'lang = auto  (default; one of: auto | en | zh)\n'
                              'Config file: %s (not created yet)\n' % self.file)
        self.assertEqual(self.ok('get', 'lang')[0], 'auto\n')
        self.ok('unset', 'lang')
        self.assertFalse(os.path.exists(os.path.dirname(self.file)), 'nothing to remove: nothing created')

    def test_set_get_unset_round_trip(self):
        out, err = self.ok('set', 'lang', 'en')
        self.assertEqual(out, '', 'set prints nothing on stdout')
        self.assertIn('lang = en, saved in %s' % self.file, err)
        self.assertEqual(self.read(), 'lang = en\n')
        self.assertEqual(self.ok('get', 'lang')[0], 'en\n')
        self.assertIn('lang = en  (from the config file;', self.ok()[0])
        before = os.stat(self.file)
        self.assertIn('already says lang = en', self.ok('set', 'lang', 'en')[1])
        self.assertEqual(os.stat(self.file).st_ino, before.st_ino, 'no change, no write')
        self.assertIn('lang = zh，已写进 %s' % self.file, self.ok('set', 'lang', 'zh')[1],
                      'said in the language just chosen')
        self.assertEqual(self.read(), 'lang = zh\n')
        self.assertIn('lang removed from %s' % self.file, self.ok('unset', 'lang')[1])
        self.assertEqual(self.read(), '', 'the file stays, empty')
        self.assertEqual(self.ok('get', 'lang')[0], 'auto\n')
        self.assertIn('is not set', self.ok('unset', 'lang')[1])
        self.assertEqual(os.listdir(os.path.dirname(self.file)), ['config'], 'no temporary file left')

    def test_invalid_key_value_and_usage(self):
        for args, needle in ((('set', 'colour', 'x'), 'there is no setting colour; settings: lang'),
                             (('get', 'colour'), 'there is no setting colour'),
                             (('unset', 'colour'), 'there is no setting colour'),
                             (('set', 'lang', 'fr'), 'lang cannot be fr; one of: auto | en | zh'),
                             (('set', 'lang', 'ZH'), 'lang cannot be ZH'),
                             (('set', 'lang'), 'usage: rxr config'),
                             (('get',), 'usage: rxr config'),
                             (('frob', 'lang'), 'usage: rxr config'),
                             (('set', 'lang', 'zh', 'extra'), 'usage: rxr config')):
            rc, out, err = self.sb.core('config', *args)
            self.assertEqual(rc, 2, args)
            self.assertIn(needle, err, args)
            self.assertEqual(out, '', args)
        self.assertFalse(os.path.exists(os.path.dirname(self.file)), 'a refused set writes nothing')

    def test_comments_and_other_lines_are_kept(self):
        text = ('# my settings\n\nfuture = 1   # a key of a newer rxr\n'
                'lang=en   # was English\n  # indented comment\nlang = auto\n')
        self.write(text)
        os.chmod(self.file, 0o640)
        self.assertEqual(self.ok('get', 'lang')[0], 'auto\n', 'the last line of a key wins')
        self.ok('set', 'lang', 'zh')
        self.assertEqual(self.read(), '# my settings\n\nfuture = 1   # a key of a newer rxr\n'
                                      'lang = zh  # was English\n  # indented comment\n')
        self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o640, 'mode kept')
        self.ok('unset', 'lang')
        self.assertEqual(self.read(), '# my settings\n\nfuture = 1   # a key of a newer rxr\n  # indented comment\n')
        self.write('# no newline at the end')
        self.ok('set', 'lang', 'en')
        self.assertEqual(self.read(), '# no newline at the end\nlang = en\n')

    def test_bad_values_in_the_file_are_ignored(self):
        self.write('lang = fr\nlang\n= zh\n')
        self.assertEqual(self.ok('get', 'lang')[0], 'auto\n')
        self.write('lang = zh\nlang = fr\n')
        self.assertEqual(self.ok('get', 'lang')[0], 'zh\n', 'a bad later line does not undo a good one')

    def test_set_after_long_comments_takes_effect(self):
        comments = '# comment\n' * 6600
        self.write(comments)
        self.ok('set', 'lang', 'zh')
        self.assertEqual(self.read(), comments + 'lang = zh\n')
        self.assertEqual(self.ok('get', 'lang')[0], 'zh\n')

    def test_precedence_config_then_locale(self):
        en, zh = 'nothing recorded in this pane yet', '这个窗格还没有记录'

        def ui(**env):
            return self.sb.core('ui', env=env)[2]
        self.assertIn(en, ui(LANG='en_US.UTF-8'))
        self.assertIn(zh, ui(LANG='zh_CN.UTF-8'))
        self.write('lang = zh\n')
        self.assertIn(zh, ui(LANG='en_US.UTF-8'), 'config over locale')
        self.assertIn(zh, ui(LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8'))
        self.assertIn(zh, ui(LANG='en_US.UTF-8', RXR_LANG='en'), 'no environment override')
        self.write('lang = en\n')
        self.assertIn(en, ui(LANG='zh_CN.UTF-8'))
        self.write('lang = auto\n')
        self.assertIn(zh, ui(LANG='zh_CN.UTF-8'))
        self.assertIn(en, ui(LANG='en_US.UTF-8'))
        out, err = self.ok(env={'RXR_LANG': 'zh'})
        self.assertIn('lang = auto  (from the config file;', out)
        self.assertNotIn('RXR_', out + err)

    def test_xdg_config_home(self):
        xdg = os.path.join(self.sb.root, 'cfg')
        self.file = os.path.join(self.sb.home, '.config', 'rxr', 'config')  # where it is without XDG_CONFIG_HOME
        self.ok('set', 'lang', 'zh', env={'XDG_CONFIG_HOME': xdg})
        self.assertEqual(self.read(os.path.join(xdg, 'rxr', 'config')), 'lang = zh\n')
        self.assertFalse(os.path.exists(self.file))
        self.assertIn('这个窗格还没有记录', self.sb.core('ui', env={'XDG_CONFIG_HOME': xdg})[2])
        self.assertIn('nothing recorded', self.sb.core('ui')[2], 'another XDG_CONFIG_HOME, another file')
        self.ok('set', 'lang', 'en', env={'XDG_CONFIG_HOME': 'relative/dir'})
        self.assertEqual(self.read(), 'lang = en\n', 'a relative XDG_CONFIG_HOME is ignored: ~/.config')
        self.ok('set', 'lang', 'zh', env={'XDG_CONFIG_HOME': None})
        self.assertEqual(self.read(), 'lang = zh\n', 'unset: ~/.config')

    def test_write_goes_through_a_symlink(self):
        real = os.path.join(self.sb.root, 'dotfiles', 'rxr-config')
        self.write('# mine\n', real)
        os.makedirs(os.path.dirname(self.file))
        os.symlink(real, self.file)
        self.ok('set', 'lang', 'zh')
        self.assertTrue(os.path.islink(self.file), 'symlink kept')
        self.assertEqual(self.read(real), '# mine\nlang = zh\n')
        self.assertEqual(sorted(os.listdir(os.path.dirname(real))), ['rxr-config'])

    def test_unreadable_file_is_never_rewritten(self):
        os.makedirs(os.path.dirname(self.file))
        with open(self.file, 'wb') as f:
            f.write(b'# \xff\nlang = zh\n')
        self.assertEqual(self.ok('get', 'lang')[0], 'zh\n', 'reading is lenient')
        rc, out, err = self.sb.core('config', 'set', 'lang', 'en')
        self.assertEqual(rc, 1)
        self.assertIn('改不了 %s：UnicodeDecodeError' % self.file, err, 'the file still says zh')
        with open(self.file, 'rb') as f:
            self.assertEqual(f.read(), b'# \xff\nlang = zh\n')
        os.remove(self.file)
        os.makedirs(self.file)
        self.assertEqual(self.ok('get', 'lang')[0], 'auto\n', 'a directory reads as no file')
        rc, out, err = self.sb.core('config', 'set', 'lang', 'en')
        self.assertEqual(rc, 1)
        self.assertIn('IsADirectoryError', err)

    def test_banner_in_chinese_from_config_under_an_english_locale(self):
        self.write('lang = zh\n')
        self.sb.transcript(SID_A)
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='run')])
        rc, out, err = self.sb.core('boot', env={'LANG': 'en_US.UTF-8'})
        self.assertIn('Rex 重启前，这个窗格在跑', err)
        self.assertIn('命令已经填好', err)
        rc, out, err = self.sb.core('help', env={'LANG': 'en_US.UTF-8'})
        self.assertIn('设置在 %s' % self.file, err)

    def test_hook_works_with_any_config(self):
        os.makedirs(self.file)  # even an unusable config never stops a hook
        rc, out, err = self.sb.core('hook', 'agy', 'start', stdin='{}')
        self.assertEqual((rc, out, err), (0, '{}\n', ''))


# ---------------------------------------------------------------- resume

class Resume(Base):
    def test_newer_session_for_the_same_pid_supersedes_an_interrupted_one(self):
        core = load_core(self.sb)
        self.sb.write_records([row('501.1', T1, kind='pi', sid=SID_A, state='run', spid=501, apid=601)])
        self.sb.write_records([row('502.2', T2, kind='pi', sid=SID_B, state='run', spid=502, apid=601)],
                              block=BLOCK_B)
        with mock.patch.object(core, 'alive', return_value=True), \
                mock.patch.object(core, 'proc', return_value=(502, 'pi', 'pi')):
            self.assertEqual(core.running('pi', SID_A), [])
            self.assertEqual(core.running('pi', SID_B), [601])

    def test_extra_spaces_in_resume_still_claim_the_session(self):
        pid = os.getpid()
        self.sb.write_records([row('h100.1', T1, kind='pi', sid=SID_A),
                               row('%d.2' % pid, T2, state='run', spid=pid, cmd='rxr  resume ' + SID_A)])
        self.assertEqual(self.sb.core('resume', SID_A, env={'RXR_SPID': str(pid)})[0], 0)
        rc, out, err = self.sb.core('resume', SID_A, block=BLOCK_B)
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('already running', err)

    def test_usage_and_not_found(self):
        rc, out, err = self.sb.core('resume')
        self.assertEqual(rc, 2)
        self.assertIn('usage: rxr resume <session ID>', err)
        rc, out, err = self.sb.core('resume', SID_A)
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('not found', err)

    def test_ambiguous_prefix(self):
        other = SID_A[:-1] + '9'
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A),
                               row('h%d.2' % DEAD, T2, kind='claude', sid=other)])
        rc, out, err = self.sb.core('resume', SID_A[:8])
        self.assertEqual(rc, 2)
        self.assertIn('more than one session', err)

    def test_resume_goes_back_to_launch_dir(self):
        proj = os.path.join(self.sb.root, 'proj')
        os.makedirs(proj)
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, cwd=proj)])
        rc, out, err = self.sb.core('resume', SID_A[:8])
        self.assertEqual(rc, 0)
        self.assertEqual(out, 'X\t%s\tclaude\t--resume\t%s\n' % (proj, SID_A))
        self.assertIn('resuming Claude Code %s in' % SID_A, err)

    def claude_setup(self):
        """Launch dir `old`, a later dir `new`, `new/sub` a command cd'ed into; a writer of fake transcripts."""
        old, new = os.path.join(self.sb.root, 'old'), os.path.join(self.sb.root, 'new')
        sub = os.path.join(new, 'sub')
        os.makedirs(old)
        os.makedirs(sub)
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, cwd=old)])

        def transcript(records, project=None, base=None, mtime=None):
            d = os.path.join(base or os.path.join(self.sb.home, '.claude'), 'projects',
                             project or re.sub(r'[^A-Za-z0-9]', '-', new))
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, SID_A + '.jsonl')
            with open(p, 'w') as f:
                f.write('x' * 70000 + '\n')  # cut off by the 64 KB tail
                for r in records:
                    f.write(json.dumps(r) + '\n')
                f.write('{"type": "summary"}\nnot json\n')
            if mtime:
                os.utime(p, (mtime, mtime))
        return old, new, sub, transcript

    def where(self, **env):
        rc, out, err = self.sb.core('resume', SID_A, env=env)
        self.assertEqual(rc, 0, err)
        return out.split('\t')[1]

    def test_claude_resume_dir_from_project_cwd(self):
        """/cd moved the session: the last cwd matching the transcript's project wins over the launch dir."""
        old, new, sub, transcript = self.claude_setup()
        self.assertEqual(self.where(), old, 'no transcript: the recorded dir')
        transcript([{'type': 'user', 'cwd': old}, {'type': 'user', 'cwd': new}, {'type': 'user', 'cwd': sub}])
        self.assertEqual(self.where(), new, 'a subdirectory a command cd\'ed into is not the session dir')
        cfg = os.path.join(self.sb.root, 'cfg')
        transcript([{'type': 'user', 'cwd': new}], base=cfg)
        self.assertEqual(self.where(CLAUDE_CONFIG_DIR=cfg), new)

    def test_claude_resume_dir_from_relocated_record(self):
        old, new, sub, transcript = self.claude_setup()
        moved = os.path.join(self.sb.root, 'moved')
        os.makedirs(moved)
        transcript([{'type': 'user', 'cwd': new}, {'type': 'relocated', 'relocatedCwd': sub},
                    {'type': 'relocated', 'relocatedCwd': moved}, {'type': 'user', 'cwd': new}])
        self.assertEqual(self.where(), moved, 'the latest relocated record wins')
        transcript([{'type': 'user', 'cwd': new}, {'type': 'relocated', 'relocatedCwd': '/nonexistent/dir'}])
        self.assertEqual(self.where(), new, 'relocated to a dir that is gone: the project cwd')

    def test_claude_resume_dir_falls_back_to_recorded(self):
        old, new, sub, transcript = self.claude_setup()
        transcript([{'type': 'user', 'cwd': new}, {'type': 'user', 'cwd': sub}], project='-elsewhere')
        self.assertEqual(self.where(), old, 'no cwd of the project: the recorded dir, not the last cwd')
        shutil.rmtree(os.path.join(self.sb.home, '.claude', 'projects', '-elsewhere'))
        gone = os.path.join(self.sb.root, 'gone')
        transcript([{'type': 'user', 'cwd': gone}], project=re.sub(r'[^A-Za-z0-9]', '-', gone))
        self.assertEqual(self.where(), old, 'that dir is gone: the recorded one')

    def test_claude_resume_dir_from_newest_transcript(self):
        old, new, sub, transcript = self.claude_setup()
        other = os.path.join(self.sb.root, 'other')
        os.makedirs(other)
        transcript([{'type': 'user', 'cwd': new}], mtime=T1 + 100)
        transcript([{'type': 'user', 'cwd': other}], project=re.sub(r'[^A-Za-z0-9]', '-', other), mtime=T1)
        self.assertEqual(self.where(), new, 'the most recently modified transcript')
        transcript([{'type': 'user', 'cwd': other}], project=re.sub(r'[^A-Za-z0-9]', '-', other), mtime=T1 + 200)
        self.assertEqual(self.where(), other)

    def test_launch_dir_gone(self):
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='codex', sid=SID_C, cwd='/nonexistent/x')])
        rc, out, err = self.sb.core('resume', SID_C)
        self.assertEqual(out, 'X\t%s\tcodex\tresume\t%s\n' % (self.sb.home, SID_C))
        self.assertIn('launch directory no longer exists', err)

    def test_claim_folds_the_session_into_the_shell_row(self):
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='agy', sid=SID_B, state='exit', n=2),
            row('777.2', T2, state='run', spid=777, cmd='rxr resume ' + SID_B),
        ])
        rc, out, err = self.sb.core('resume', SID_B, env={'RXR_SPID': '777'})
        self.assertEqual(rc, 0)
        rows = self.sb.read_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][0], rows[0][5], rows[0][6], rows[0][13]), ('777.2', 'agy', SID_B, '3'))

    def test_refuses_a_running_session(self):
        p = subprocess.Popen(stand_in(os.path.join(self.sb.bin, 'claude')))
        try:
            sessions = os.path.join(self.sb.home, '.claude', 'sessions')
            os.makedirs(sessions)
            with open(os.path.join(sessions, '%d.json' % p.pid), 'w') as f:
                json.dump({'sessionId': SID_A, 'pid': p.pid}, f)
            self.sb.write_records([row('h%d.1' % p.pid, T1, kind='claude', sid=SID_A, state='run', apid=p.pid)])
            rc, out, err = self.sb.core('resume', SID_A, block=BLOCK_B)
            self.assertEqual((rc, out), (1, ''))
            self.assertIn('already running', err)
            self.assertIn('It is running in: pane aaaaaaaa', err)
            rc, out, err = self.sb.core('ui', block=BLOCK_A)
            self.assertIn('running', err)
        finally:
            p.kill()
            p.wait()


class CodexResume(Base):
    """A daemon holding the rollout is normal even after the last TUI disconnected."""
    DAEMON = 800

    def setUp(self):
        super().setUp()
        self.proj = os.path.join(self.sb.root, 'proj')
        os.makedirs(self.proj)
        self.sb.write_records([
            row('h%d.1' % DEAD, T1, kind='codex', sid=SID_C, state='run', apid=DEAD, cwd=self.proj, cmd='codex'),
            row('777.2', T2, state='run', spid=777, cmd='rxr resume ' + SID_C),
        ])

    def resume(self, holders, tuis=None):
        core = load_core(self.sb)
        processes = [(pid, True, words) for pid, words in (tuis or {}).items()]
        out, err = io.StringIO(), io.StringIO()
        env = {'RXR_SPID': '777', 'REX_BLOCK': BLOCK_A}
        with mock.patch.object(core, 'lsof_pids', return_value=holders), \
                mock.patch.object(core, 'is_codex_daemon', lambda p: p == self.DAEMON), \
                mock.patch.object(core, 'codex_clis', return_value=list(tuis or {})), \
                mock.patch.object(core, 'codex_processes', return_value=processes), \
                mock.patch.object(core, 'label_of', lambda b: 'pane ' + b[-1]), \
                mock.patch.object(core, 'all_panes', wraps=core.all_panes) as scans, \
                mock.patch.object(core.time, 'sleep', side_effect=lambda s: self.assertLess(s, 1)), \
                mock.patch.dict(os.environ, env), \
                mock.patch.object(sys, 'stdout', out), mock.patch.object(sys, 'stderr', err):
            rc = core.resume([SID_C])
        if rc == 0:
            self.assertEqual(scans.call_count, 1)
        return rc, out.getvalue(), err.getvalue()

    def assert_session_still_prefilled(self):
        rows = self.sb.read_rows()
        self.assertEqual([r[0] for r in rows], ['h%d.1' % DEAD], 'the refused resume left no row')
        rc, out, err = self.sb.core('boot')
        self.assertIn('Z\trxr resume ' + SID_C, out, 'the next shell still offers the session')

    def test_daemon_only_reconnects_immediately(self):
        rc, out, err = self.resume([self.DAEMON], {601: ['codex', 'resume', SID_A]})
        self.assertEqual((rc, out), (0, 'X\t%s\tcodex\tresume\t%s\n' % (self.proj, SID_C)))
        self.assertNotIn('waiting', err)
        self.assertEqual(self.sb.read_rows()[0][5:7], ['codex', SID_C])

    def test_idle_session_scans_panes_once(self):
        self.assertEqual(self.resume([])[0], 0)

    def test_independent_holder_is_refused(self):
        rc, out, err = self.resume([self.DAEMON, 601])
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('already running', err)
        self.assert_session_still_prefilled()

    def test_native_resume_in_an_unrecorded_terminal_is_refused(self):
        rc, out, err = self.resume([self.DAEMON], {601: ['codex', 'resume', SID_C]})
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('already running', err)
        self.assert_session_still_prefilled()

    def resuming_from_ps(self, *lines):
        core = load_core(self.sb)
        pids = [int(line.split()[0]) for line in lines]
        result = subprocess.CompletedProcess([], 0, stdout='\n'.join(lines))
        with mock.patch.object(core, 'codex_clis', return_value=pids), \
                mock.patch.object(core.subprocess, 'run', return_value=result), \
                mock.patch.object(core, 'cwds', return_value={601: self.proj}):
            return core.codex_resuming(SID_C)

    def test_remote_exec_does_not_hide_an_explicit_resume(self):
        self.assertEqual(self.resuming_from_ps('701 ?? codex exec --remote unix:///s hi',
                                               '601 ttys001 codex resume ' + SID_C), [601])

    def test_resume_as_an_option_value_is_not_the_subcommand(self):
        self.assertEqual(self.resuming_from_ps('601 ttys001 codex -C resume resume ' + SID_C), [601])

    def test_resume_with_spaces_in_cd(self):
        path = os.path.join(self.proj, 'my project')
        os.mkdir(path)
        os.mkdir(os.path.join(self.proj, 'my review'))
        os.mkdir(os.path.join(self.proj, 'my resume'))
        for args in ('-C ' + path, '--cd my project', '--cd=' + path, '-Cmy project',
                     '-C my review', '--cd my resume', '-C my project -m o3'):
            with self.subTest(args=args):
                line = '601 ttys001 codex %s resume --yolo %s' % (args, SID_C)
                self.assertEqual(self.resuming_from_ps(line), [601])

    def test_resume_in_a_prompt_or_batch_command_is_ignored(self):
        os.mkdir(os.path.join(self.proj, 'my project'))
        for args in ('explain resume', '-- resume', '-C . explain resume', '-C . exec resume',
                     '--cd my project explain resume', '-C my project exec resume',
                     'exec resume', 'e --remote unix:///s resume', 'review resume', '-p resume'):
            with self.subTest(args=args):
                self.assertEqual(self.resuming_from_ps('601 ttys001 codex %s %s' % (args, SID_C)), [])
        self.assertEqual(self.resuming_from_ps('601 ?? codex resume ' + SID_C), [])

    def test_tui_switched_to_another_session_after_resume(self):
        self.sb.write_records([row('502.2', T2, kind='codex', state='run', apid=601, sid=SID_B)],
                              block=BLOCK_B)
        self.assertEqual(self.resume([self.DAEMON], {601: ['codex', 'resume', SID_C]})[0], 0)

    def test_reading_codex_history_does_not_hold_a_session(self):
        core = load_core(self.sb)
        result = subprocess.CompletedProcess([], 0, stdout='p101\nf3\nar\np202\nf4\nar\nf5\nau\np303\nf8\naw\n')
        with mock.patch.object(core.subprocess, 'run', return_value=result) as run:
            self.assertEqual(core.lsof_pids('codex', [self.sb.path()]), [202, 303])
            self.assertEqual(core.lsof_pids('agy', [self.sb.path()]), [101, 202, 303])
        self.assertIn('-a', run.call_args[0][0])
        self.assertIn('agy', run.call_args[0][0])

    def test_a_typed_resume_elsewhere_is_refused_before_the_hook(self):
        self.sb.write_records([row('%d.3' % os.getpid(), T2, state='run', spid=os.getpid(),
                                   cmd='codex resume ' + SID_C)], block=BLOCK_B)
        rc, out, err = self.resume([self.DAEMON])
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('It is running in: pane b', err)
        self.assertEqual([r[0] for r in self.sb.read_rows()], ['h%d.1' % DEAD])

    def assert_parallel_resume(self, sid, arg):
        core = load_core(self.sb)
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='codex', sid=sid, cwd=self.proj)], block=BLOCK_B)

        def check_while_locked(*args):
            # The second process must finish before this one releases its resume lock.
            rc, out, err = self.sb.core('resume', arg, block=BLOCK_B)
            self.assertEqual((rc, out), (0, 'X\t%s\tcodex\tresume\t%s\n' % (self.proj, sid)), err)
            return []

        with mock.patch.object(core, 'running', side_effect=check_while_locked) as check, \
                mock.patch.object(sys, 'stdout', io.StringIO()), mock.patch.object(sys, 'stderr', io.StringIO()):
            self.assertEqual(core.resume([SID_C]), 0)
        check.assert_called_once()

    def test_different_prefix_can_resume_while_another_is_being_checked(self):
        self.assert_parallel_resume(SID_A, SID_A[:8])

    def test_full_ids_with_the_same_prefix_can_resume_in_parallel(self):
        other = SID_C[:-1] + '4'
        self.assert_parallel_resume(other, other)

    def test_prefix_must_still_identify_the_locked_session(self):
        core = load_core(self.sb)
        original = list(core.all_panes())
        self.sb.write_records([row('h%d.2' % DEAD, T2, kind='codex', sid=SID_C[:-1] + '4')], block=BLOCK_B)
        other = [(BLOCK_B, core.load(self.sb.path(BLOCK_B)))]
        for current, rc in ((original + other, 2), (other, 1)):
            with self.subTest(rc=rc), mock.patch.object(core, 'all_panes', side_effect=[original, current]), \
                    mock.patch.object(core, 'running') as running, mock.patch.object(sys, 'stderr', io.StringIO()):
                self.assertEqual(core.resume([SID_C[:8]]), rc)
                running.assert_not_called()

    def test_unavailable_pane_lock_never_rewrites_the_record_or_launches(self):
        core = load_core(self.sb)
        os.mkdir(core.lock_file(self.sb.path()))
        before = self.sb.read_bytes()
        rc, out, err = self.sb.core('resume', SID_C, env={'RXR_SPID': '777'})
        self.assertEqual((rc, out), (1, ''), err)
        self.assertIn('could not lock', err)
        self.assertEqual(self.sb.read_bytes(), before)

    def test_unavailable_resume_lock_refuses_without_claiming(self):
        os.mkdir(os.path.join(self.sb.state, '.lock-resume'))
        rc, out, err = self.sb.core('resume', SID_C, env={'RXR_SPID': '777'})
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('could not lock the session', err)
        self.assert_session_still_prefilled()

    def test_concurrent_prefix_and_full_id_claim_only_once(self):
        other = subprocess.Popen(['sleep', '30'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        callers = [(BLOCK_A, os.getpid(), SID_C), (BLOCK_B, other.pid, SID_C[:8])]
        procs = []
        for block, pid, arg in callers:
            self.sb.write_records([
                row('h%d.1' % DEAD, T1, kind='codex', sid=SID_C, state='exit', cwd=self.proj),
                row('%d.2' % pid, T2, state='run', spid=pid, cmd='rxr resume ' + arg),
            ], block=block)
        for block, pid, arg in callers:
            env = dict(self.sb.env, RXR_SPID=str(pid), REX_BLOCK=block)
            procs.append(subprocess.Popen([self.sb.core_bin, 'resume', arg], env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        result = [p.communicate(timeout=15) for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs), [0, 1], result)
        self.assertEqual(sum(out.startswith('X\t') for out, _ in result), 1)
        self.assertEqual(sum('already running' in err for _, err in result), 1)
        self.assertTrue(all(len(self.sb.read_rows(b)) == 1 for b, _, _ in callers))

    def test_ctrl_c_while_sending_the_launch_restores_the_previous_row(self):
        core = load_core(self.sb)
        before = self.sb.read_rows()[0]
        env = {'RXR_SPID': '777', 'REX_BLOCK': BLOCK_A}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, 'stderr', io.StringIO()), \
                mock.patch.object(sys.stdout, 'write', side_effect=KeyboardInterrupt):
            self.assertEqual(core.resume([SID_C]), 130)
        self.assertEqual([r[:13] for r in self.sb.read_rows()], [before])

    def test_ctrl_c_during_check(self):
        core = load_core(self.sb)
        env = {'RXR_SPID': '777', 'REX_BLOCK': BLOCK_A}
        with mock.patch.dict(os.environ, env), mock.patch.object(core, 'running', side_effect=KeyboardInterrupt), \
                mock.patch.object(sys, 'stderr', io.StringIO()) as err:
            self.assertEqual(core.resume([SID_C]), 130)
        self.assertIn('cancelled; nothing resumed', err.getvalue())
        self.assert_session_still_prefilled()

    def test_any_failed_resume_leaves_no_row(self):
        rc, out, err = self.sb.core('resume', 'deadbeef-not-a-session', env={'RXR_SPID': '777'})
        self.assertEqual(rc, 1)
        self.assert_session_still_prefilled()
        self.sb.write_records([row('777.2', T2, state='run', spid=777, cmd='rxr resume x')])
        self.sb.core('resume', 'x', env={'RXR_SPID': '778'})
        self.assertEqual(len(self.sb.read_rows()), 1, 'only the calling shell\'s row goes')


# ---------------------------------------------------------------- the pane's lock

LOCK_RACE = r'''
import importlib.machinery, importlib.util, sys, time
loader = importlib.machinery.SourceFileLoader('rxr_core', sys.argv[1])
core = importlib.util.module_from_spec(importlib.util.spec_from_loader('rxr_core', loader))
loader.exec_module(core)
i, go, unlocked = int(sys.argv[2]), float(sys.argv[3]), sys.argv[4] == '1'
real = core.load
def slow(path):  # widen the window between load and save
    entries = real(path)
    time.sleep(0.15)
    return entries
core.load = slow
if unlocked:
    import contextlib
    core.locked = lambda *a, **k: contextlib.nullcontext()
time.sleep(max(0, go - time.time()))
core.record_start(core.pane_file(sys.argv[5]), 'pi', '%08d-0000-4000-8000-000000000000' % i, 1000 + i, 777, '/w', '-')
'''


class Lock(Base):
    """Every load, change and save of a record holds the pane's lock (rxr.zsh takes it too)."""

    def race(self, n, unlocked=False):
        script = os.path.join(self.sb.root, 'race.py')
        with open(script, 'w') as f:
            f.write(LOCK_RACE)
        go = time.time() + 1.0
        procs = [subprocess.Popen([sys.executable, '-IB', script, CORE, str(i), str(go), '1' if unlocked else '0',
                                   BLOCK_A], env=self.sb.env) for i in range(n)]
        for p in procs:
            self.assertEqual(p.wait(timeout=30), 0)
        return self.sb.read_rows() if os.path.exists(self.sb.path()) else []

    def test_concurrent_writers_lose_nothing(self):
        self.assertEqual(sorted(int(r[8]) for r in self.race(5)), [1000, 1001, 1002, 1003, 1004])

    def test_without_the_lock_they_would(self):
        """Control: the same race with locked() taken out loses rows, so the test above sees the lock."""
        self.assertLess(len(self.race(5, unlocked=True)), 5)

    def test_a_lock_held_too_long_is_given_up(self):
        core = load_core(self.sb)
        core.LOCK_WAIT = 0.3
        lock = core.lock_file(self.sb.path())
        os.makedirs(self.sb.state)
        holder = subprocess.Popen([sys.executable, '-IBc', 'import fcntl, os, sys, time\n'
                                   'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n'
                                   'fcntl.lockf(fd, fcntl.LOCK_EX); print("held", flush=True); time.sleep(30)', lock],
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline(), 'held\n')
            t = time.monotonic()
            core.record_start(self.sb.path(), 'pi', SID_A, 1234, 777, '/w', '-')
            waited = time.monotonic() - t
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        self.assertGreaterEqual(waited, 0.3)
        self.assertLess(waited, 1.5)
        self.assertEqual([r[6] for r in self.sb.read_rows()], [SID_A], 'went on without the lock')
        self.assertEqual(stat_mode(lock), 0o600)

    def test_gc_takes_the_lock_file_with_the_record(self):
        core = load_core(self.sb)
        core.record_start(self.sb.path(), 'pi', SID_A, 1234, 777, '/w', '-')
        lock = core.lock_file(self.sb.path())
        self.assertTrue(os.path.exists(lock))
        os.makedirs(core.CLOSED, exist_ok=True)
        with open(os.path.join(core.CLOSED, BLOCK_A[6:]), 'w') as f:
            f.write('1\n')
        with mock.patch.object(core, 'rex_json', lambda *a: {'sessions': [{'session_id': 'S'}]} if a == ('ls',)
                               else {'blocks': [{'block_id': BLOCK_B}]}):
            core.gc()
        self.assertFalse(os.path.exists(self.sb.path()) or os.path.exists(lock))


def stat_mode(p):
    return os.stat(p).st_mode & 0o777


class TestEnvironment(unittest.TestCase):
    """The developer's environment never reaches the tests (helpers cuts it down)."""

    def test_core_paths_stay_out_of_the_real_home(self):
        self.assertTrue(set(os.environ) <= {'PATH', 'TMPDIR', 'HOME', 'TZ'}, sorted(os.environ))
        self.assertEqual(os.environ['HOME'], NOWHERE)
        core = load_core()
        for name in ('HOME', 'STATE', 'CLAUDE', 'AGY', 'COPILOT', 'PI', 'OPENCODE', 'CONFIG'):
            v = getattr(core, name)
            self.assertTrue(v.startswith(NOWHERE), (name, v))
            self.assertFalse(v == REAL_HOME or v.startswith(REAL_HOME + '/'), name)
        sb = Sandbox()
        try:
            core = load_core(sb)
            for name in ('HOME', 'STATE', 'CLAUDE', 'AGY', 'COPILOT', 'PI', 'OPENCODE', 'CONFIG'):
                self.assertTrue(getattr(core, name).startswith(sb.root + '/'), name)
        finally:
            sb.cleanup()


# ---------------------------------------------------------------- rex labels and gc

FAKE_REX = r'''#!%s -I
import json, sys
a = [x for x in sys.argv[1:] if not x.startswith('--') and x != '3s']
if a == ['ls']:
    print(json.dumps({'sessions': [{'session_id': 'S1', 'label': 'work'}]}))
elif a[:2] == ['session', 'inspect']:
    print(json.dumps({'windows': [{'label': 'api', 'layers': [{'layout': {'split': {
        'before': {'block_id': 'block:rxrtest-aaaaaaaa'}, 'after': {'block_id': 'block:rxrtest-cccccccc'}}}}]}]}))
elif a[:2] == ['block', 'ls']:
    print(json.dumps({'blocks': [{'block_id': 'block:rxrtest-aaaaaaaa'}]}))
else:
    sys.exit(1)
''' % sys.executable


class RexLayout(Base):
    def test_literal_state_path_for_cross_pane_lookup_and_gc(self):
        self.sb.fake('rex', FAKE_REX)
        root = os.path.join(self.sb.root, 'state[1]')
        env = {'XDG_STATE_HOME': root}
        self.sb.state = os.path.join(root, 'rxr')
        self.sb.transcript(SID_A)
        self.sb.write_records([row('100.1', T1, kind='claude', sid=SID_A, state='run')])
        self.sb.write_records([row('200.1', T2, kind='claude', sid=SID_A)], block=BLOCK_B)
        rc, out, err = self.sb.core('boot', env=env)
        self.assertEqual((rc, out), (0, ''), err)
        self.assertIn('was resumed later', err)
        rc, out, err = self.sb.core('ui', '-a', env=env)
        self.assertEqual(len(lines_with(err, 'session a1000000')), 2)
        self.assertEqual(self.sb.core('gc', env=env)[0], 0)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, '.closed', BLOCK_B[6:])))

    def test_pane_labels(self):
        self.sb.fake('rex', FAKE_REX)
        self.sb.write_records([row('100.1', T2, cmd='ls')], block=BLOCK_A)
        self.sb.write_records([row('100.1', T1, cmd='ls')], block=BLOCK_B)
        rc, out, err = self.sb.core('ui', '-a')
        self.assertIn('work / tab 1 "api" / pane 1 (this pane)  aaaaaaaa', err)
        self.assertIn('closed pane bbbbbbbb', err)
        rc, out, err = self.sb.core('ui', '-a', env={'LANG': 'zh_CN.UTF-8'})
        self.assertIn('work / 标签页 1「api」 / 窗格 1（就是这里）', err)

    def test_gc_keeps_live_and_recent_panes(self):
        self.sb.fake('rex', FAKE_REX)
        self.sb.write_records([row('100.1', T1)], block=BLOCK_A)
        self.sb.write_records([row('100.1', T1)], block=BLOCK_B)
        self.assertEqual(self.sb.core('gc')[0], 0)
        mark = os.path.join(self.sb.state, '.closed', 'rxrtest-bbbbbbbb')
        self.assertTrue(os.path.exists(mark))
        self.assertTrue(os.path.exists(self.sb.path(BLOCK_B)))
        with open(mark, 'w') as f:
            f.write('%d\n' % (time.time() - 91 * 86400))
        self.sb.core('gc')
        self.assertFalse(os.path.exists(self.sb.path(BLOCK_B)))
        self.assertFalse(os.path.exists(mark))
        self.assertTrue(os.path.exists(self.sb.path(BLOCK_A)))

    def test_only_pane_records_are_listed_and_collected(self):
        """The state directory holds more than records: install.py's manifest, *.tmp, .seen-*."""
        self.sb.fake('rex', FAKE_REX)
        self.sb.write_records([row('100.1', T1, cmd='ls')], block=BLOCK_A)
        self.sb.write_records([row('100.1', T1, cmd='ls')], block=BLOCK_B)
        stray = {'install-manifest.json': '{"created": [], "dirs": []}\n',
                 'notes.txt': row('100.1', T2, cmd='stray-command') + '\n',  # record-shaped, not a pane name
                 'rxrtest-aaaaaaaa.123.tmp': row('100.1', T2, cmd='half-written') + '\n',
                 '.seen-claude': ''}
        for name, text in stray.items():
            with open(os.path.join(self.sb.state, name), 'w') as f:
                f.write(text)
        closed = os.path.join(self.sb.state, '.closed')
        os.makedirs(closed)
        with open(os.path.join(closed, 'install-manifest.json'), 'w') as f:  # what gc used to leave
            f.write('%d\n' % (time.time() - 91 * 86400))

        rc, out, err = self.sb.core('ui', '-a')
        self.assertEqual(rc, 0, err)
        for needle in ('stray-command', 'half-written', 'manifest', 'notes'):
            self.assertNotIn(needle, err)
        self.assertEqual(len(lines_with(err, '── ')), 2, 'two panes')

        self.assertEqual(self.sb.core('gc')[0], 0)
        self.assertEqual(os.listdir(closed), ['rxrtest-bbbbbbbb'], 'a marker for the closed pane only')
        with open(os.path.join(closed, 'rxrtest-bbbbbbbb'), 'w') as f:
            f.write('%d\n' % (time.time() - 91 * 86400))
        self.sb.core('gc')
        self.assertFalse(os.path.exists(self.sb.path(BLOCK_B)))
        self.assertTrue(os.path.exists(self.sb.path(BLOCK_A)))
        self.assertEqual(os.listdir(closed), [])
        for name, text in stray.items():
            with open(os.path.join(self.sb.state, name)) as f:
                self.assertEqual(f.read(), text, name + ' survives gc')

    def test_gc_without_rex_deletes_nothing(self):
        self.sb.write_records([row('100.1', T1)], block=BLOCK_B)
        self.sb.core('gc')
        self.assertTrue(os.path.exists(self.sb.path(BLOCK_B)))
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, '.closed')))


# ---------------------------------------------------------------- interpreter

class Interpreter(Base):
    def test_core_runs_under_the_python_running_the_tests(self):
        """`make test PYTHON=/usr/bin/python3` tests rxr-core under that Python, not PATH's python3."""
        log = os.path.join(self.sb.root, 'ps.log')
        self.sb.fake('ps', '#!/bin/sh\n/bin/ps -o args= -p $PPID >> %s\nexec /bin/ps "$@"\n' % log)
        self.sb.core('hook', 'claude', 'start', stdin=json.dumps({'session_id': SID_A}))
        with open(log) as f:
            argv = f.readline().split()  # the rxr-core process: <python> -IB <rxr-core> hook ...
        self.assertEqual(argv[1:4], ['-IB', self.sb.core_bin, 'hook'])
        # argv[0]: sys.executable, or the binary Apple's /usr/bin/python3 re-executes as
        probe = subprocess.run([argv[0], '-I', '-c', 'import sys; print(sys.version)'],
                               capture_output=True, text=True, env=self.sb.env).stdout
        self.assertEqual(probe.strip(), sys.version)


# ---------------------------------------------------------------- codex pane

class CodexPane(Base):
    """codex start hook from the shared daemon (or under a codex): which TUI, which pane.
    Shells 501 / 502 are recorded in panes A / B; TUIs 60x and execs 70x run under them."""
    DAEMON = [(900, 'zsh', '/bin/zsh'), (800, 'codex', '/u/.codex/app-server-daemon/codex')]

    def setUp(self):
        super().setUp()
        self.a, self.b = os.path.join(self.sb.home, 'a'), os.path.join(self.sb.home, 'b')
        os.makedirs(self.a)
        os.makedirs(self.b)
        os.symlink(self.b, os.path.join(self.sb.home, 'b-link'))

    def start(self, procs, cwd, hook_chain=DAEMON, reports=None, status=None, wait=None):
        """procs: {pid: (tty, args, cwd)}; pid 60x / 70x runs under shell 50x. Starts
        from fresh records, so each call shows only where this one recorded."""
        self.sb.write_records([row('501.1', T1, spid=501)], block=BLOCK_A)
        self.sb.write_records([row('502.1', T1, spid=502, state='run', code='-', cmd='codex', n=2)], block=BLOCK_B)
        core = load_core(self.sb)
        core.STATE = self.sb.state
        if wait:
            core.wait_for_codex = wait
        table = dict(procs)
        table[800] = ('??', '/u/.codex/app-server-daemon/codex app-server', '/')

        def run(cmd, **_):
            out = ''
            if cmd[:2] == ['ps', '-A']:
                out = ''.join(' %d %s\n' % (p, t[1].split()[0]) for p, t in table.items())
            elif cmd[:3] == ['ps', '-o', 'pid=,tty=,lstart=']:
                out = ''.join('%d %s Fri Dec 18 10:00:00 2026\n' % (p, table[p][0])
                              for p in map(int, cmd[4].split(',')) if p in table)
            elif cmd[:3] == ['ps', '-o', 'pid=,tty=,args=']:
                out = ''.join('%d %s %s\n' % (p, table[p][0], table[p][1])
                              for p in map(int, cmd[4].split(',')) if p in table)
            elif cmd[0] == 'lsof':
                self.assertTrue({'-b', '-w'} <= set(cmd), 'lsof must not stat() the mount points')
                out = ''.join('p%d\nfcwd\nn%s\n' % (p, table[p][2])
                              for p in map(int, cmd[cmd.index('-p') + 1].split(',')) if p in table)
            elif 'program_resume_records' in cmd:
                block = cmd[cmd.index('-b') + 1]
                self.assertEqual(cmd[cmd.index('-s') + 1], block)
                out = json.dumps({'records': reports(block) if reports else []})
            elif 'program_status' in cmd:
                block = cmd[cmd.index('-b') + 1]
                self.assertEqual(cmd[cmd.index('-s') + 1], block)
                out = json.dumps({'records': status(block) if status else []})
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr='')

        def ancestors(pid):
            if pid == 900:
                return hook_chain
            return [(pid, 'codex', '/opt/bin/codex'), (500 + pid % 10, 'zsh', '/bin/zsh')]

        def worker(cmd, **kw):
            if 'events' in cmd:
                raise FileNotFoundError('exercise the fallback without an event stream')
            self.assertTrue(kw['start_new_session'])
            # macOS can deny getcwd() in Documents after the hook detaches.
            self.assertEqual(kw['cwd'], '/')
            with mock.patch.dict(os.environ), mock.patch.object(os, 'getcwd', side_effect=PermissionError):
                core.main(cmd[3:])

        self.elapsed = 0

        def sleep(seconds):
            self.elapsed += seconds
            self.assertLess(self.elapsed, 3000, 'stop when the matching TUI goes idle')

        stdin = io.StringIO(json.dumps({'session_id': SID_C, 'cwd': cwd}))
        with mock.patch.object(core.subprocess, 'run', run), \
                mock.patch.object(core.subprocess, 'Popen', worker), \
                mock.patch.object(core, 'alive', lambda pid: pid in table), \
                mock.patch.object(core.time, 'sleep', sleep), \
                mock.patch.object(core.time, 'monotonic', lambda: self.elapsed), \
                mock.patch.object(core, 'ancestors', ancestors), \
                mock.patch.object(core.os, 'getppid', return_value=900), \
                mock.patch.object(core.sys, 'platform', 'darwin'), \
                mock.patch.object(core.sys, 'stdin', stdin):
            core._hook('codex', 'start')
        got = [b for b in (BLOCK_A, BLOCK_B) for r in self.sb.read_rows(b) if r[5:7] == ['codex', SID_C]]
        return got[0] if len(got) == 1 else got or None

    def tui(self, cwd, args='/opt/bin/codex'):
        return ('ttys001', args, cwd)

    def test_exec_without_a_tty_is_ignored(self):
        self.assertIsNone(self.start({701: ('??', '/opt/bin/codex exec --json hi', self.a)}, self.a))

    def test_exec_with_a_tty_is_ignored(self):
        for args in ('/opt/bin/codex exec hi', '/opt/bin/codex -m o3 e hi', '/opt/bin/codex review'):
            self.assertIsNone(self.start({701: self.tui(self.a, args)}, self.a), args)

    def test_one_tui_and_execs_is_recorded(self):
        procs = {601: self.tui(self.a, '/opt/bin/codex -c k=v --yolo fix this'),
                 702: ('??', '/opt/bin/codex exec hi', self.b),
                 703: self.tui(self.b, '/opt/bin/codex -p work exec hi')}
        self.assertEqual(self.start(procs, self.a), BLOCK_A)

    def test_one_tui_elsewhere_is_skipped(self):
        """A remote-control session (started from ChatGPT) runs in the daemon with no
        local process: the only TUI does not own it unless it is in the session's dir."""
        self.assertIsNone(self.start({601: self.tui(self.a)}, self.b))
        self.assertEqual(self.start({601: self.tui(self.a)}, self.a), BLOCK_A, 'control')

    def test_a_remote_exec_leaves_daemon_sessions_unrecorded(self):
        for args in ('/opt/bin/codex exec --remote unix:///s hi', '/opt/bin/codex --remote=ws://h:1 e hi',
                     '/opt/bin/codex exec resume --last --remote unix:///s'):
            procs = {601: self.tui(self.a), 701: ('??', args, self.b)}
            self.assertIsNone(self.start(procs, self.a), args)
        procs = {601: self.tui(self.a, '/opt/bin/codex --remote unix:///s'),
                 701: ('??', '/opt/bin/codex exec hi', self.b)}
        self.assertEqual(self.start(procs, self.a), BLOCK_A, 'control: a remote TUI, a local exec')

    def test_resume_is_a_tui(self):
        self.assertEqual(self.start({602: self.tui(self.b, '/opt/bin/codex resume --last')}, self.b), BLOCK_B)

    def test_two_tuis_pick_the_one_in_the_session_dir(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.b)}
        self.assertEqual(self.start(procs, os.path.join(self.sb.home, 'b-link')), BLOCK_B)

    def test_two_tuis_in_the_same_dir_are_skipped(self):
        self.assertIsNone(self.start({601: self.tui(self.a), 602: self.tui(self.a)}, self.a))
        self.assertLessEqual(self.elapsed, 120)

    def test_same_dir_restart_prefills_the_session_when_the_worker_cannot_read_cwd(self):
        procs = {601: self.tui(self.b), 602: self.tui(self.b)}
        report = {'program': 'codex', 'owner': {'pid': 602, 'name': 'codex'},
                  'command': ['codex', 'resume', SID_C], 'chosen': True}

        def after_first_turn(block):
            return [report] if block == BLOCK_B and self.elapsed >= 18 else []

        self.assertEqual(self.start(procs, self.b, reports=after_first_turn), BLOCK_B)
        record, = self.sb.read_rows(BLOCK_B)
        self.assertEqual(record[0], '502.1')
        self.assertEqual(record[5:10], ['codex', SID_C, '502', '602', self.b])
        for command in ('boot', 'ui'):
            rc, out, err = self.sb.core(command, block=BLOCK_B)
            self.assertEqual(rc, 0, err)
            self.assertIn('Z\trxr resume ' + SID_C, out)

    def test_same_dir_first_report_after_a_38_minute_turn_survives_normal_exit(self):
        procs = {601: self.tui(self.b), 602: self.tui(self.b)}
        owner = {'pid': 602, 'name': 'codex'}

        def status(block):
            if block == BLOCK_A:
                return []
            state = 'blocked' if self.elapsed < 300 else 'working'
            if self.elapsed >= 2278:
                state = 'done'
            return [{'app': 'codex', 'state': state, 'owner': owner}]

        def reports(block):
            if block != BLOCK_B or self.elapsed < 2278:
                return []
            return [{'program': 'codex', 'owner': owner, 'command': ['codex', 'resume', SID_C], 'chosen': True}]

        self.assertEqual(self.start(procs, self.b, reports=reports, status=status), BLOCK_B)
        script = 'source "$1"; _rxr_finish 502.1 0'
        rc, _, err = self.sb.run(['/bin/zsh', '-fic', script, 'zsh', self.sb.zsh_src], block=BLOCK_B)
        self.assertEqual(rc, 0, err)
        record, = self.sb.read_rows(BLOCK_B)
        self.assertEqual(record[3:7], ['exit', '0', 'codex', SID_C])
        self.assertIn('Z\trxr resume ' + SID_C, self.sb.core('ui', block=BLOCK_B)[1])
        self.assertNotIn('Z\t', self.sb.core('boot', block=BLOCK_B)[1])

    def test_same_dir_status_cannot_identify_a_session_or_keep_a_stale_worker(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}

        def status(block):
            if block == BLOCK_A:
                return []
            pid = 602 if self.elapsed < 240 else 603
            return [{'app': 'codex', 'state': 'working', 'owner': {'pid': pid, 'name': 'codex'}}]

        self.assertIsNone(self.start(procs, self.a, status=status))
        self.assertGreaterEqual(self.elapsed, 240)
        self.assertLess(self.elapsed, 340)

    def test_same_dir_busy_pane_with_another_report_does_not_prolong_the_search(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        owner = {'pid': 601, 'name': 'codex'}
        other = {'program': 'codex', 'owner': owner, 'command': ['codex', 'resume', SID_A], 'chosen': True}

        def status(block):
            return [{'app': 'codex', 'owner': owner, 'state': 'working'}] if block == BLOCK_A else []

        self.assertIsNone(self.start(procs, self.a, reports=lambda b: [other] if b == BLOCK_A else [], status=status))
        self.assertLessEqual(self.elapsed, 120)

    def test_same_dir_waits_for_a_report_before_the_first_minute_is_up(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        owner = {'pid': 602, 'name': 'codex'}

        def status(block):
            return [{'app': 'codex', 'state': 'working', 'owner': owner}] if block == BLOCK_B else []

        def reports(block):
            if block == BLOCK_B and 18 <= self.elapsed < 20:
                return [{'program': 'codex', 'owner': owner, 'command': ['codex', 'resume', SID_C], 'chosen': True}]
            return []

        def wait(blocks, seconds):
            self.assertEqual(blocks, [BLOCK_B])
            self.assertLess(self.elapsed, 18)
            self.elapsed = min(self.elapsed + seconds, 18)

        self.assertEqual(self.start(procs, self.a, reports=reports, status=status, wait=wait), BLOCK_B)

    def test_resume_event_wakes_a_long_wait_and_closes_the_listener(self):
        core = load_core(self.sb)
        event = {'type': 'session_event', 'payload': {'event': {'type': 'block_event', 'payload': {
            'block_id': BLOCK_B, 'name': 'program_resume_changed'}}}}
        self.sb.fake('rex', '#!/bin/sh\necho \'%s\'\nexec sleep 10\n' % json.dumps(event))
        started = time.monotonic()
        with mock.patch.dict(os.environ, self.sb.env):
            core.wait_for_codex([BLOCK_B], 5)
        self.assertLess(time.monotonic() - started, 3)

    def test_same_dir_uses_the_session_reported_by_that_panes_tui(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        other = {'owner': {'pid': 601, 'name': 'codex'}, 'program': 'codex',
                 'command': ['/opt/bin/codex', 'resume', SID_A], 'chosen': True}
        target = dict(other, owner={'pid': 602, 'name': 'codex'}, command=['/opt/bin/codex', 'resume', SID_C])
        attempts = []

        def delayed(block):
            if block == BLOCK_A:
                return [other]
            attempts.append(block)
            return [target] if len(attempts) > 1 else []

        self.assertEqual(self.start(procs, self.a, reports=delayed), BLOCK_B)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, '.seen-codex')))
        for bad in (dict(target, owner=other['owner']), dict(target, source='detected'), dict(target, chosen=False),
                    dict(target, command=['codex', 'exec', SID_C]), dict(target, command='codex resume ' + SID_C)):
            self.assertIsNone(self.start(procs, self.a, reports=lambda b: [bad] if b == BLOCK_B else []))

    def test_same_dir_one_pane_times_out_but_the_other_matches(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}

        def reports(block):
            if block == BLOCK_A:
                raise subprocess.TimeoutExpired('rex', 1)
            return [{'program': 'codex', 'owner': {'pid': 602, 'name': 'codex'},
                     'command': ['codex', 'resume', SID_C], 'chosen': True}]

        self.assertEqual(self.start(procs, self.a, reports=reports), BLOCK_B)

    def test_same_dir_late_report_preserves_the_shells_new_command(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        rows = [row('502.1', T1, spid=502), row('502.2', T2, spid=502, state='run', code='-', cmd='sleep 30')]
        attempts = []

        def delayed(block):
            if block == BLOCK_A:
                return []
            attempts.append(block)
            if len(attempts) == 1:
                self.sb.write_records(rows, block)
                later = time.time() + 1
                os.utime(self.sb.path(block), (later, later))
                return []
            return [{'program': 'codex', 'owner': {'pid': 602, 'name': 'codex'},
                     'command': ['codex', 'resume', SID_C], 'chosen': True}]

        self.assertIsNone(self.start(procs, self.a, reports=delayed))
        self.assertGreater(len(attempts), 1)
        self.assertEqual(self.sb.read_rows(BLOCK_B), [r.split('\t') for r in rows])

    def test_same_dir_late_report_cannot_replace_a_new_session_in_the_same_tui(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        newer = row('502.1', T1, spid=502, apid=602, state='run', code='-', kind='codex', sid=SID_A)

        def delayed(block):
            if block != BLOCK_B or self.elapsed < 18:
                return []
            self.sb.write_records([newer], block)
            return [{'program': 'codex', 'owner': {'pid': 602, 'name': 'codex'},
                     'command': ['codex', 'resume', SID_C], 'chosen': True}]

        self.assertIsNone(self.start(procs, self.a, reports=delayed))
        self.assertEqual(self.sb.read_rows(BLOCK_B), [newer.split('\t')])

    def test_same_dir_conflicting_reports_are_skipped(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}

        def both(block):
            return [{'program': 'codex', 'owner': {'pid': 601 if block == BLOCK_A else 602, 'name': 'codex'},
                     'command': ['codex', 'resume', SID_C], 'chosen': True}]

        self.assertIsNone(self.start(procs, self.a, reports=both))

    def test_same_dir_ignores_a_report_from_a_live_pid_that_lost_its_tty(self):
        detached = list(self.tui(self.a))
        procs = {601: detached, 602: self.tui(self.a)}

        def reports(block):
            detached[0] = '??'  # PID 601 loses its terminal after the initial TUI scan.
            return [{'program': 'codex', 'owner': {'pid': 601 if block == BLOCK_A else 602, 'name': 'codex'},
                     'command': ['codex', 'resume', SID_C], 'chosen': True}]

        self.assertEqual(self.start(procs, self.a, reports=reports), BLOCK_B)

    def test_cd_is_the_tui_dir(self):
        for opt in ('-C %s', '-C%s', '-C=%s', '--cd %s', '--cd=%s'):
            for d in (self.b, '../b', '../b-link'):  # relative to the process's directory
                procs = {601: self.tui(self.a, '/opt/bin/codex -m o3 ' + opt % d)}
                self.assertEqual(self.start(procs, self.b), BLOCK_A, opt % d)
                self.assertIsNone(self.start(procs, self.a), 'not its process dir: ' + opt % d)

    def test_cd_with_spaces_uses_the_real_longer_directory(self):
        short = os.path.join(self.a, 'my')
        target = short + ' project'
        os.mkdir(short)
        os.mkdir(target)
        for args in ('-C my project', '--cd=' + target, '-Cmy project -m o3', '--cd my project resume ' + SID_C):
            with self.subTest(args=args):
                procs = {601: self.tui(self.a, '/opt/bin/codex ' + args)}
                self.assertEqual(self.start(procs, target), BLOCK_A)
                self.assertIsNone(self.start(procs, short))

    def test_cd_with_spaces_and_direct_launch_need_the_pane_report(self):
        target = os.path.join(self.a, 'my project')
        os.mkdir(target)
        procs = {601: self.tui(self.a, '/opt/bin/codex -C my project'), 602: self.tui(target)}
        report = {'program': 'codex', 'owner': {'pid': 601, 'name': 'codex'},
                  'command': ['codex', 'resume', SID_C], 'chosen': True}
        self.assertEqual(self.start(procs, target, reports=lambda b: [report] if b == BLOCK_A else []), BLOCK_A)
        self.assertIsNone(self.start(procs, target))

    def test_two_tuis_one_with_cd_to_the_session_dir(self):
        procs = {601: self.tui(self.a, '/opt/bin/codex --cd ' + self.b), 602: self.tui(self.a)}
        self.assertEqual(self.start(procs, self.b), BLOCK_A)
        self.assertEqual(self.start(procs, self.a), BLOCK_B)
        procs[602] = self.tui(self.b)
        self.assertIsNone(self.start(procs, self.b), 'both start sessions in b')

    def test_a_worktree_tui_never_matches(self):
        for opt in ('--worktree', '--worktree=x'):
            self.assertIsNone(self.start({601: self.tui(self.a, '/opt/bin/codex ' + opt)}, self.a), opt)
            procs = {601: self.tui(self.a, '/opt/bin/codex ' + opt), 602: self.tui(self.a)}
            self.assertEqual(self.start(procs, self.a), BLOCK_B, opt)

    def test_words_after_double_dash_are_the_prompt(self):
        procs = {601: self.tui(self.a, '/opt/bin/codex -- -C %s --worktree' % self.b)}
        self.assertEqual(self.start(procs, self.a), BLOCK_A)

    def test_a_codex_above_the_hook_wins(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        above = [(900, 'zsh', '/bin/zsh'), (602, 'codex', '/opt/bin/codex')]
        self.assertEqual(self.start(procs, self.a, above), BLOCK_B)

    def test_an_exec_above_the_hook_records_nothing(self):
        procs = {601: self.tui(self.a), 701: ('??', '/opt/bin/codex exec hi', self.a)}
        above = [(900, 'zsh', '/bin/zsh'), (701, 'codex', '/opt/bin/codex')]
        self.assertIsNone(self.start(procs, self.a, above))
        app = [(900, 'zsh', '/bin/zsh'), (650, 'codex', '/Applications/Codex.app/Contents/Resources/codex')]
        self.assertIsNone(self.start(procs, self.a, app), 'a session of the desktop app')
        self.assertEqual(self.start(procs, self.a), BLOCK_A, 'control: from the daemon')


# ---------------------------------------------------------------- hook log

class HookLog(Base):
    """A hook that gives up records nothing, raises nothing, and leaves one line in
    $STATE/.hook-log: the time and what went wrong, never the hook's data."""
    LINE = re.compile(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (.*)$')

    def setUp(self):
        super().setUp()
        self.core = load_core(self.sb)
        self.core.STATE = self.sb.state
        self.log = os.path.join(self.sb.state, '.hook-log')

    def notes(self):
        with open(self.log) as f:
            return [self.LINE.match(ln).group(1) for ln in f.read().splitlines()]

    def test_a_timeout_in_the_codex_hook_is_noted(self):
        core, cwd = self.core, os.path.join(self.sb.home, 'work')
        self.sb.write_records([row('501.1', T1, spid=501)], block=BLOCK_A)
        before = self.sb.read_bytes()
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == 'lsof':
                raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
            out = ' 601 /opt/bin/codex\n' if cmd[:2] == ['ps', '-A'] else '601 ttys001 /opt/bin/codex\n'
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr='')

        stdin = io.StringIO(json.dumps({'session_id': SID_C, 'cwd': cwd}))
        with mock.patch.object(core.subprocess, 'run', run), \
                mock.patch.object(core, 'ancestors', lambda pid: [(900, 'zsh', '/bin/zsh')]), \
                mock.patch.object(core.sys, 'platform', 'darwin'), \
                mock.patch.object(core.sys, 'stdin', stdin):
            self.assertEqual(core.hook('codex', 'start'), 0)
        self.assertEqual(calls[-1][0], 'lsof', 'the timeout came from lsof')
        self.assertEqual(self.notes(), ['hook codex start: TimeoutExpired'], 'no id, path or argv')
        self.assertEqual(self.sb.read_bytes(), before, 'nothing recorded')
        self.assertEqual(os.stat(self.log).st_mode & 0o777, 0o600)

    def test_a_ps_timeout_is_noted(self):
        core = self.core

        def run(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))

        with mock.patch.object(core.subprocess, 'run', run):
            self.assertIsNone(core.proc(12345))
        self.assertEqual(self.notes(), ['ps -o ppid=,comm=: TimeoutExpired'])

    def test_the_log_rotates_past_64_kb(self):
        os.makedirs(self.sb.state, mode=0o700, exist_ok=True)
        old = 'x' * 70 + '\n'
        with open(self.log, 'w') as f:
            f.write(old * 1000)
        self.core.note('one')
        self.core.note('two')
        self.assertEqual(self.notes(), ['one', 'two'])
        with open(self.log + '.old') as f:
            self.assertEqual(f.read(), old * 1000)
        self.assertFalse(self.core.PANE_RE.fullmatch('.hook-log.old'), 'never read as a record')

    def test_a_note_is_one_line(self):
        self.core.note('hook codex st\nart')
        self.assertEqual(self.notes(), ['hook codex st art'])

    def test_a_note_never_raises(self):
        blocker = os.path.join(self.sb.root, 'file')
        open(blocker, 'w').close()
        self.core.STATE = os.path.join(blocker, 'rxr')  # cannot be created
        self.core.note('x')
        self.assertFalse(os.path.exists(blocker + '/rxr'))
        self.core.STATE = self.sb.state
        self.core.note('bad \udcff byte')  # from argv, not UTF-8
        self.assertEqual(self.notes(), ['bad ? byte'])


# ---------------------------------------------------------------- lsof

class Lsof(unittest.TestCase):
    @unittest.skipUnless(shutil.which('lsof'), 'no lsof')
    def test_cwds_of_a_real_process(self):
        """-b -w leave the answer as it was, on this system's lsof."""
        core = load_core()
        d = os.path.realpath(tempfile.mkdtemp(prefix='rxr-test-cwd-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, d, True)
        p = subprocess.Popen(stand_in(os.path.join(d, 'agent')), cwd=d)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(core.cwds([p.pid]), {p.pid: d})


# ---------------------------------------------------------------- pure helpers

class Pure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = load_core()

    def test_native_resume(self):
        nr = self.core.native_resume
        yes = {
            'claude --resume %s' % SID_A: ('claude', SID_A),
            'claude -r %s' % SID_A: ('claude', SID_A),
            'FOO=1 env claude --resume=%s' % SID_A: ('claude', SID_A),
            'cd x && agy -r "%s"' % SID_B: ('agy', SID_B),
            'agy --conversation %s' % SID_B: ('agy', SID_B),
            'agy --conversation=%s' % SID_B: ('agy', SID_B),
            'codex resume --yolo %s' % SID_C: ('codex', SID_C),
            '/opt/x/bin/codex resume %s' % SID_C: ('codex', SID_C),
        }
        no = ['agy -c %s' % SID_B, 'claude --continue', 'codex resume --last',
              'claude --resume %s --fork-session' % SID_A, 'echo agy -r %s' % SID_B,
              'rxr resume %s' % SID_A, 'claude --resume notauuid', 'ls']
        for cmd, want in yes.items():
            self.assertEqual(nr(cmd), want, cmd)
        for cmd in no:
            self.assertIsNone(nr(cmd), cmd)
        self.assertEqual(nr('rxr resume %s  # claude --resume %s' % (SID_A, SID_A)), None,
                         'the comment of a resume line is not a command')

    def test_mask(self):
        m = self.core.mask
        self.assertEqual(m('ls -la'), 'ls -la')
        self.assertEqual(m('claude --resume %s' % SID_A), 'claude --resume %s' % SID_A)
        self.assertEqual(m('export GITHUB_TOKEN=x'), 'export [arguments hidden]')
        self.assertEqual(m('FOO=1 curl -u a:b https://x/' + 'A' * 24), 'curl [arguments hidden]')
        self.assertEqual(m('mysql --password=hunter2'), 'mysql [arguments hidden]')

    def test_mask_reads_stored_hidden_lines(self):
        self.assertEqual(self.core.mask('export [hidden]'), 'export [arguments hidden]')

    def test_program_of_argv(self):
        p = self.core.program
        self.assertEqual(p('node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js --resume x'), 'claude')
        self.assertEqual(p('/usr/bin/node --no-warnings /home/u/.npm-global/bin/claude'), 'claude')
        self.assertEqual(p('node /srv/app/server.js'), 'node')
        self.assertEqual(p('/home/u/.codex/app-server-daemon/codex app-server'), '/home/u/.codex/app-server-daemon/codex')
        self.assertEqual(p(''), '')

    def test_linux_process_names(self):
        core = self.core
        table = {'ppid=,comm=': {1: '10 node', 2: '10 2.1.170', 3: '10 zsh', 4: '10 /bin/zsh'},
                 'args=': {1: 'node /x/claude-code/cli.js', 2: '/home/u/.local/share/claude/versions/2.1.170',
                           3: '-zsh', 4: '/bin/zsh -i'}}
        calls = []

        def fake_ps(pid, col):
            calls.append((pid, col))
            return table[col][pid]

        with mock.patch.object(core, 'ps', fake_ps), mock.patch.object(core.sys, 'platform', 'linux'):
            self.assertEqual([core.agent_of(core.proc(i)[1]) for i in (1, 2, 3)], ['claude', 'claude', None])
            self.assertEqual(core.proc(3)[1], '-zsh')
        calls.clear()
        with mock.patch.object(core, 'ps', fake_ps), mock.patch.object(core.sys, 'platform', 'darwin'):
            self.assertEqual(core.proc(4), (10, 'zsh', '/bin/zsh'))
            self.assertEqual(core.proc(3), (10, 'zsh', 'zsh'))
            self.assertEqual(core.agent_of(core.proc(2)[1]), 'claude')
            self.assertEqual(core.agent_of(core.proc(1)[1]), 'claude', 'npm install on macOS')
        self.assertEqual([c for c in calls if c[1] == 'args='], [(1, 'args=')], 'macOS: argv only for node')

        ps_a = ' 10 /usr/local/bin/codex\n 11 /home/u/.codex/app-server-daemon/codex app-server\n 12 node /x/claude-code/cli.js\n'
        done = subprocess.CompletedProcess([], 0, stdout=ps_a, stderr='')
        with mock.patch.object(core.subprocess, 'run', return_value=done) as run, \
                mock.patch.object(core.sys, 'platform', 'linux'):
            self.assertEqual(core.codex_clis(), [10])
            self.assertIn('pid=,args=', run.call_args[0][0])

    def test_cmd_state_code_is_safe(self):
        text, _ = self.core.cmd_state({'state': 'exit', 'code': '1\033]0;x\007'})
        self.assertNotIn('\033', text)
        self.assertNotIn('\007', text)
        self.assertIn('exit code 1?]0;x?', text)

    def test_when_is_seconds(self):
        self.assertEqual(self.core.when(epoch('07:08:09')), '11-28 07:08:09')
        self.assertEqual(self.core.when('-'), '-')


if __name__ == '__main__':
    unittest.main()
