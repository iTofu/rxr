"""rxr-core, file level: records, merging, ordering, banner, seconds, i18n, resume, gc."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
import time
import unittest

from helpers import (BLOCK_A, BLOCK_B, DEAD, NOWHERE, REAL_HOME, SID_A, SID_B, SID_C, TIME_RE,
                     Sandbox, epoch, row, stand_in, write_json)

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
        self.sb.fake('ps', '#!/bin/sh\ncase "$4" in\n'
                           '  601) echo "502 /bin/pi" ;;\n'
                           '  502) echo "1 /bin/zsh" ;;\n'
                           '  *) echo "601 /bin/sh" ;;\nesac\n')
        self.sb.write_records([
            row('501.1', T1, kind='pi', sid=SID_A, state='run', spid=501, apid=601, cmd='pi'),
            row('502.2', T2, kind='pi', state='run', spid=502, cmd='pi'),
        ])
        self.sb.core('hook', 'pi', 'start', stdin=json.dumps(dict(session_id=SID_B, cwd='/w')))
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

    def claude_hook(self, block=BLOCK_A, **env):
        self.sb.fake('ps', '#!/bin/sh\ncase "$4" in\n'
                           '  4242) echo "777 /x/claude" ;;\n'
                           '  777) echo "1 /bin/zsh" ;;\n'
                           '  *) echo "4242 /bin/sh" ;;\nesac\n')
        write_json(os.path.join(self.sb.home, '.claude/sessions/4242.json'),
                   dict(sessionId=SID_A, kind='interactive', entrypoint='cli', cwd='/tmp'))
        rc, _, err = self.sb.core('hook', 'claude', 'start', block=block,
                                  stdin=json.dumps(dict(session_id=SID_A)), env=env)
        self.assertEqual(rc, 0, err)

    def test_hook_inside_tmux_or_screen_records_nothing(self):
        self.claude_hook(TMUX='/tmp/tmux-1/default,1,0')
        self.claude_hook(STY='1.ttys001.host')
        self.assertFalse(os.path.exists(self.sb.path()))
        self.claude_hook()
        self.assertEqual(self.sb.read_rows()[0][5:7], ['claude', SID_A])

    def test_hook_with_an_odd_block_id_records_nothing(self):
        for block in ('block:../escape', 'block:a.b', 'block:-x', 'block:', BLOCK_A):
            self.claude_hook(block)
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, '..', 'escape')))
        self.assertEqual(sorted(os.listdir(self.sb.state)), ['.lock-' + BLOCK_A[6:], '.seen-claude', BLOCK_A[6:]])

    def test_split_only_on_newline_and_clean_control_characters(self):
        self.sb.write_records([row('100.1', T1, cmd='echo a\u2028b\rc\x85d'),
                               row('100.2', T2, kind='codex', sid=SID_A, cmd='codex', state='run')])
        self.assertEqual(self.sb.core('boot')[0], 0)
        data = self.sb.read_bytes().decode('utf-8')
        self.assertFalse(re.search('[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]', data), repr(data))
        self.assertEqual([r[12] for r in self.sb.read_rows()], ['echo a b c d', 'codex'])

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
    def test_malformed_session_id_is_never_sent_to_the_shell(self):
        for sid in ('invalid id', '12345678; echo unexpected', '../12345678'):
            self.sb.write_records([row('100.1', T1, kind='codex', sid=sid, state='run')])
            for command in ('boot', 'ui'):
                rc, out, err = self.sb.core(command)
                self.assertEqual((rc, out), (0, ''), err)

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

    def test_help_documents_the_same_commands_in_both_languages(self):
        for locale in ['en_US', 'zh_CN']:
            help_text = self.sb.core('help', env={'LANG': locale})[2]
            for action in ['rxr -a', 'rxr resume', 'rxr config', 'MM-DD HH:MM:SS']:
                self.assertIn(action, help_text)

    def test_installer_messages_have_both_languages(self):
        for locale, word in [('en_US', 'would'), ('zh_CN', '演习')]:
            rc, out, err = self.sb.install('--dry-run', env={'LANG': locale})
            self.assertEqual(rc, 0, err)
            self.assertIn(word, out + err)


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
        pid = os.getpid()
        self.sb.fake('ps', '#!/bin/sh\necho "502 /bin/pi"\n')
        self.sb.write_records([row('501.1', T1, kind='pi', sid=SID_A, state='run', spid=501, apid=pid)])
        self.sb.write_records([row('502.2', T2, kind='pi', sid=SID_B, state='run', spid=502, apid=pid)],
                              block=BLOCK_B)
        self.assertEqual(self.sb.core('resume', SID_A)[0], 0)
        rc, out, err = self.sb.core('resume', SID_B)
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('already running', err)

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


class TestEnvironment(unittest.TestCase):
    """The developer's environment never reaches the tests (helpers cuts it down)."""

    def test_core_paths_stay_out_of_the_real_home(self):
        self.assertTrue(set(os.environ) <= {'PATH', 'TMPDIR', 'HOME', 'TZ'}, sorted(os.environ))
        self.assertEqual(os.environ['HOME'], NOWHERE)
        sb = Sandbox()
        try:
            for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
                self.assertTrue(sb.env[name].startswith(sb.root + '/'), name)
                self.assertFalse(sb.env[name].startswith(REAL_HOME + '/'), name)
            self.assertEqual(sb.core('config', 'set', 'lang', 'zh')[0], 0)
            self.assertTrue(Path(sb.config).exists())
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
    def test_gc_removes_only_expired_temporary_writes(self):
        self.sb.fake('rex', FAKE_REX)
        self.sb.write_records([row('100.1', T1)])
        state = Path(self.sb.state)
        expired = ['.rxr-test123.tmp', 'rxrtest-aaaaaaaa.123.tmp']
        kept = ['.other.tmp', '.rxr-recent.tmp']
        for name in expired + kept:
            path = state / name
            path.touch()
            if name != '.rxr-recent.tmp':
                os.utime(path, (1, 1))
        self.assertEqual(self.sb.core('gc')[0], 0)
        self.assertCountEqual([p.name for p in state.glob('*.tmp')], kept)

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
        """The state directory holds more than records: the install manifest, *.tmp, .seen-*."""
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


class NativeBinary(Base):
    def test_core_needs_no_python_on_path(self):
        rc, out, err = self.sb.core('version', env={'PATH': self.sb.bin})
        self.assertEqual((rc, out, err), (0, 'rxr 0.3.0\n', ''))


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
        self.pending = Path(self.sb.state) / '.pending'
        self.clients = {}
        for slot in (601, 602):
            child = subprocess.Popen(['sleep', '120'])
            self.addCleanup(child.wait)
            self.addCleanup(child.terminate)
            self.clients[slot] = child.pid

    def probes(self, procs, hook_chain):
        # The Rust core checks real PID liveness. Map the two fixture TUIs to
        # live child processes, but serve their metadata from a controlled table.
        ps = ['#!/bin/sh', 'case "$1:$2:$4" in',
              '  -A:*) cat "$HOME/table" ;;',
              '  -o:pid=,tty=,args=:*) cat "$HOME/args" ;;',
              '  -o:pid=,tty=,lstart=:*) cat "$HOME/identities" ;;',
              '  -o:ppid=,comm=:501|-o:ppid=,comm=:502) echo "1 /bin/zsh" ;;']
        table, args, identities, directories = [], [], [], []
        for slot, (tty, argv, cwd) in procs.items():
            pid = self.clients.get(slot, slot)
            table.append(f'{pid} {argv.split()[0]}')
            args.append(f'{pid} {tty} {argv}')
            identities.append(f'{pid} {tty} Fri Dec 18 10:00:00 2026')
            directories.extend([f'p{pid}', 'fcwd', f'n{cwd}'])
            ps.append(f'  -o:ppid=,comm=:{pid}) echo "{500 + slot % 10} /opt/bin/codex" ;;')
        _, _, path = hook_chain[-1]
        parent = self.clients.get(hook_chain[-1][0], hook_chain[-1][0])
        if parent not in self.clients.values():
            ps.append(f'  -o:ppid=,comm=:{parent}) echo "1 {path}" ;;')
        ps.extend([f'  -o:ppid=,comm=:*) echo "{parent} /bin/sh" ;;', 'esac'])
        for name, rows in [('table', table), ('args', args), ('identities', identities), ('dirs', directories)]:
            Path(self.sb.home, name).write_text('\n'.join(rows) + '\n')
        self.sb.fake('ps', '\n'.join(ps) + '\n')
        self.sb.fake('lsof', '#!/bin/sh\n[ "$1 $2" = "-b -w" ] || exit 1\ncat "$HOME/dirs"\n')

    def report(self, slot, sid=SID_C, **fields):
        record = dict(program='codex', owner=dict(pid=self.clients[slot], name='codex'),
                      command=['/opt/bin/codex', 'resume', sid], chosen=True)
        record.update(fields)
        return record

    def start(self, procs, cwd, hook_chain=DAEMON, reports=None, before_report=None,
              delayed=False, timeout_a=False, expect_pending=False):
        self.sb.write_records([row('501.1', T1, spid=501)], block=BLOCK_A)
        self.sb.write_records([row('502.1', T1, spid=502, state='run', code='-', cmd='codex', n=2)], block=BLOCK_B)
        self.probes(procs, hook_chain)
        records = reports or {}
        for block in (BLOCK_A, BLOCK_B):
            write_json(os.path.join(self.sb.home, block), dict(records=records.get(block, [])))
        ready = Path(self.sb.home, 'release')
        queried = Path(self.sb.home, 'queried')
        ready.unlink(missing_ok=True)
        queried.unlink(missing_ok=True)
        # A detached worker must use the persisted working directory and
        # address each original Rex pane explicitly. Pause it before the reply.
        self.sb.fake('rex', r'''#!/bin/sh
[ "$PWD" = / ] || exit 2
[ "$4 $5 $6 $8" = "block call -s -b" ] && [ "$7" = "$9" ] || exit 2
if [ "$9" = block:rxrtest-aaaaaaaa ] && [ "$TIMEOUT_A" = 1 ]; then exec sleep 5; fi
if [ "${10}" = program_resume_records ]; then
    if [ "$9" = block:rxrtest-bbbbbbbb ]; then echo "$PPID" >> "$HOME/queried"; fi
    if [ ! -e "$HOME/release" ]; then
        echo '{"records":[]}'
        exit
    fi
fi
cat "$HOME/$9"
''')
        if not delayed and not before_report:
            ready.touch()
        result = self.sb.core('hook', 'codex', 'start', stdin=json.dumps(dict(session_id=SID_C, cwd=cwd)),
                              env={'TIMEOUT_A': '1' if timeout_a else '0'})
        self.assertEqual(result, (0, '', ''))
        attempts = list(self.pending.glob('*.json'))
        if expect_pending:
            self.assertTrue(attempts, 'ambiguous clients must leave recoverable evidence')
        if attempts:
            self.assertEqual(len(attempts), 1)
            self.wait_for(lambda: queried.exists() and queried.stat().st_size)
            if before_report:
                before_report()
            ready.touch()
            worker = int(queried.read_text().splitlines()[0])
            if expect_pending:
                self.wait_for(lambda: not self.worker_alive(worker) or len(queried.read_text().splitlines()) >= 3)
                self.assertTrue(attempts[0].exists())
            else:
                self.wait_for(lambda: not attempts[0].exists())
            # An ambiguous result is deliberately still pending. Remove the
            # test fixture to let an unmatched detached worker finish promptly.
            attempts[0].unlink(missing_ok=True)
            self.wait_for(lambda: not self.worker_alive(worker))
        got = [b for b in (BLOCK_A, BLOCK_B) for r in self.sb.read_rows(b) if r[5:7] == ['codex', SID_C]]
        return got[0] if len(got) == 1 else got or None

    @staticmethod
    def worker_alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def wait_for(self, condition):
        end = time.monotonic() + 8
        while not condition():
            if time.monotonic() >= end:
                self.fail('timed out waiting for Codex worker')
            time.sleep(.02)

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
        self.assertIsNone(self.start({601: self.tui(self.a), 602: self.tui(self.a)}, self.a,
                                     expect_pending=True))

    def test_delayed_match_from_detached_worker_prefills_on_restart(self):
        procs = {601: self.tui(self.b), 602: self.tui(self.b)}
        self.assertEqual(self.start(procs, self.b, reports={BLOCK_B: [self.report(602)]},
                                    delayed=True), BLOCK_B)
        record, = self.sb.read_rows(BLOCK_B)
        self.assertEqual(record[0], '502.1')
        self.assertEqual(record[5:10], ['codex', SID_C, '502', str(self.clients[602]), self.b])
        for command in ('boot', 'ui'):
            rc, out, err = self.sb.core(command, block=BLOCK_B)
            self.assertEqual(rc, 0, err)
            self.assertIn('Z\trxr resume ' + SID_C, out)

    def test_delayed_first_turn_survives_normal_exit(self):
        procs = {601: self.tui(self.b), 602: self.tui(self.b)}
        self.assertEqual(self.start(procs, self.b, reports={BLOCK_B: [self.report(602)]},
                                    delayed=True), BLOCK_B)
        script = 'source "$1"; _rxr_finish 502.1 0'
        rc, _, err = self.sb.run(['/bin/zsh', '-fic', script, 'zsh', self.sb.zsh_src], block=BLOCK_B)
        self.assertEqual(rc, 0, err)
        record, = self.sb.read_rows(BLOCK_B)
        self.assertEqual(record[3:7], ['exit', '0', 'codex', SID_C])
        self.assertIn('Z\trxr resume ' + SID_C, self.sb.core('ui', block=BLOCK_B)[1])
        self.assertNotIn('Z\t', self.sb.core('boot', block=BLOCK_B)[1])

    def test_same_dir_uses_the_session_reported_by_that_panes_tui(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        reports = {BLOCK_A: [self.report(601, SID_A)], BLOCK_B: [self.report(602)]}
        self.assertEqual(self.start(procs, self.a, reports=reports, delayed=True), BLOCK_B)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, '.seen-codex')))
        for bad in (self.report(601), self.report(602, source='detected'), self.report(602, chosen=False),
                    self.report(602, command=['codex', 'exec', SID_C]),
                    self.report(602, command='codex resume ' + SID_C)):
            with self.subTest(bad=bad):
                self.assertIsNone(self.start(procs, self.a, reports={BLOCK_B: [bad]}, expect_pending=True))

    def test_same_dir_one_pane_times_out_but_the_other_matches(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        self.assertEqual(self.start(procs, self.a, reports={BLOCK_B: [self.report(602)]},
                                    timeout_a=True), BLOCK_B)

    def test_same_dir_late_report_preserves_the_shells_new_command(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        rows = [row('502.1', T1, spid=502), row('502.2', T2, spid=502, state='run', code='-', cmd='sleep 30')]
        self.assertIsNone(self.start(procs, self.a, reports={BLOCK_B: [self.report(602)]},
                                     before_report=lambda: self.sb.write_records(rows, BLOCK_B),
                                     expect_pending=True))
        self.assertEqual(self.sb.read_rows(BLOCK_B), [r.split('\t') for r in rows])

    def test_same_dir_late_report_cannot_replace_a_new_session_in_the_same_tui(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        newer = row('502.1', T1, spid=502, apid=self.clients[602], state='run', code='-', kind='codex', sid=SID_A)
        self.assertIsNone(self.start(procs, self.a, reports={BLOCK_B: [self.report(602)]},
                                     before_report=lambda: self.sb.write_records([newer], BLOCK_B),
                                     expect_pending=True))
        self.assertEqual(self.sb.read_rows(BLOCK_B), [newer.split('\t')])

    def test_same_dir_conflicting_reports_are_skipped(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        reports = {BLOCK_A: [self.report(601)], BLOCK_B: [self.report(602)]}
        self.assertIsNone(self.start(procs, self.a, reports=reports, expect_pending=True))

    def test_same_dir_ignores_a_report_from_a_live_pid_that_lost_its_tty(self):
        procs = {601: self.tui(self.a), 602: self.tui(self.a)}
        reports = {BLOCK_A: [self.report(601)], BLOCK_B: [self.report(602)]}

        def detach():
            procs[601] = ('??', '/opt/bin/codex', self.a)
            self.probes(procs, self.DAEMON)

        self.assertEqual(self.start(procs, self.a, reports=reports, before_report=detach), BLOCK_B)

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
        self.assertEqual(self.start(procs, target, reports={BLOCK_A: [self.report(601)]}), BLOCK_A)
        self.assertIsNone(self.start(procs, target, expect_pending=True))

    def test_two_tuis_one_with_cd_to_the_session_dir(self):
        procs = {601: self.tui(self.a, '/opt/bin/codex --cd ' + self.b), 602: self.tui(self.a)}
        self.assertEqual(self.start(procs, self.b), BLOCK_A)
        self.assertEqual(self.start(procs, self.a), BLOCK_B)
        procs[602] = self.tui(self.b)
        self.assertIsNone(self.start(procs, self.b, expect_pending=True), 'both start sessions in b')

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
        self.log = os.path.join(self.sb.state, '.hook-log')

    def notes(self):
        with open(self.log) as f:
            return [self.LINE.match(ln).group(1) for ln in f.read().splitlines()]

    def test_a_timeout_in_the_codex_hook_is_noted(self):
        self.sb.write_records([row('501.1', T1, spid=501)])
        before = self.sb.read_bytes()
        self.sb.fake('ps', '''#!/bin/sh
if [ "$1" = -A ]; then echo '601 /opt/bin/codex'
elif [ "$2" = pid=,tty=,args= ]; then echo '601 ttys001 /opt/bin/codex'
fi
''')
        self.sb.fake('lsof', '#!/bin/sh\nexec sleep 10\n')
        payload = json.dumps(dict(session_id=SID_C, cwd=self.sb.home))
        self.assertEqual(self.sb.core('hook', 'codex', 'start', stdin=payload), (0, '', ''))
        self.assertEqual(self.notes(), ['hook codex start: TimeoutExpired'])
        self.assertEqual(self.sb.read_bytes(), before)
        self.assertEqual(os.stat(self.log).st_mode & 0o777, 0o600)

    def test_a_ps_timeout_is_noted(self):
        self.sb.fake('ps', '#!/bin/sh\nexec sleep 10\n')
        payload = json.dumps(dict(session_id=SID_C))
        self.assertEqual(self.sb.core('hook', 'pi', 'start', stdin=payload), (0, '', ''))
        self.assertEqual(self.notes(), ['ps -o ppid=,comm=: TimeoutExpired'])

    def test_the_log_rotates_past_64_kb(self):
        os.makedirs(self.sb.state, mode=0o700, exist_ok=True)
        old = ('x' * 70 + '\n') * 1000
        Path(self.log).write_text(old)
        for _ in range(2):
            self.sb.core('hook', 'codex', 'start', stdin='{')
        self.assertEqual(self.notes(), ['hook codex start: JSONDecodeError'] * 2)
        self.assertEqual(Path(self.log + '.old').read_text(), old)
        self.assertNotIn('xxxx', self.sb.core('ui', '-a')[2])

    def test_a_note_is_one_line(self):
        self.sb.core('hook', 'codex', 'st\nart', stdin='{')
        self.assertEqual(self.notes(), ['hook codex st art: JSONDecodeError'])

    def test_a_note_never_raises(self):
        blocker = Path(self.sb.root, 'file')
        blocker.touch()
        env = {'XDG_STATE_HOME': str(blocker)}
        self.assertEqual(self.sb.core('hook', 'codex', 'start', stdin='{', env=env), (0, '', ''))
        self.assertFalse((blocker / 'rxr').exists())


if __name__ == '__main__':
    unittest.main()
