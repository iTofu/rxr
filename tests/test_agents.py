"""Copilot CLI, Pi and opencode in rxr-core: how their reports become a pane's row (the
process tree, the filters, a new session in the same process), how a session is found
again, and what the banner and `rxr resume` offer. Nothing here runs the agents."""
import json
import os
from pathlib import Path
import shlex
import sqlite3
import unittest

from helpers import BLOCK_A, BLOCK_B, DEAD, SID_A, SID_B, Sandbox, epoch, row, write_json

T1, T2, T3 = (epoch('10:00:%02d' % s) for s in (1, 2, 3))
OC_A = 'ses_0123456789abABCDEFGHIJKLMN'  # opencode's shape: ses_ + 12 hex + 14 base62
OC_B = 'ses_fedcba987654ZYXWVUTSRQPONM'
OC_C = 'ses_112233445566aabbccddeeffGG'
SHELL = (777, 'zsh', '/bin/zsh')


class Base(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.home = Path(self.sb.home)
        self.pi = self.home / '.pi' / 'agent'
        self.opencode = Path(self.sb.env['XDG_DATA_HOME']) / 'opencode'
        self.sb.fake('ps', '#!/bin/sh\nexit 1\n')
        self.sb.fake('lsof', '#!/bin/sh\nexit 1\n')

    def report(self, agent, event, payload, table, parent, **kwargs):
        """The test runner is the real parent. Give it a synthetic parent in ps,
        then let the binary walk the entire table, including launcher children."""
        log = self.home / 'ps-calls'
        log.write_text('')
        script = [
            '#!/bin/sh',
            '[ "$1" = -o ] && [ "$3" = -p ] || exit 2',
            'if [ ! -s "$HOME/ps-calls" ] && [ "$4" = "%d" ] && [ "$2" = ppid=,comm= ]; then' % os.getpid(),
            '  echo "%d /bin/sh"' % parent,
            '  echo parent > "$HOME/ps-calls"',
            '  exit 0',
            'fi',
            'echo "$4 $2" >> "$HOME/ps-calls"',
            'case "$4:$2" in',
        ]
        for pid, (ppid, comm, tty, argv) in table.items():
            fields = {'ppid=,comm=': f'{ppid} {comm}', 'args=': argv, 'tty=,args=': f'{tty} {argv}'}
            for col, answer in fields.items():
                script.append(f"  {pid}:{col}) printf '%s\\n' {shlex.quote(answer)} ;;")
        script.extend(['  *) exit 1 ;;', 'esac'])
        self.sb.fake('ps', '\n'.join(script) + '\n')
        result = self.sb.core('hook', agent, event, stdin=json.dumps(payload), **kwargs)
        self.assertEqual(result, (0, '{}\n' if agent == 'agy' else '', ''))
        calls = []
        for line in log.read_text().splitlines():
            if line != 'parent':
                pid, col = line.split()
                calls.append((int(pid), col))
        return calls

    def hook(self, agent, event, payload, chain=(), args='/opt/homebrew/bin/copilot', tty='ttys001', **kwargs):
        table = {}
        parent = 1
        for pid, name, path in reversed(chain):
            table[pid] = (parent, path, tty, args if name == 'copilot' else path)
            parent = pid
        return self.report(agent, event, payload, table, parent, **kwargs)

    def rows(self, block=BLOCK_A):
        return self.sb.read_rows(block) if os.path.exists(self.sb.path(block)) else []

    def make_db(self, path, ids=(), table=True, v2_ids=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        try:
            if v2_ids is not None:
                con.execute('create table session_v2 (id text primary key, title text)')
                con.executemany('insert into session_v2 values (?, ?)', [(i, 'secret title') for i in v2_ids])
            if table:
                con.execute('create table session (id text primary key, title text)')
                con.executemany('insert into session values (?, ?)', [(i, 'secret title') for i in ids])
            elif v2_ids is None:
                con.execute('create table other (x)')
            con.commit()
        finally:
            con.close()


# ---------------------------------------------------------------- the process tree

PKG = '/Users/u/.copilot/pkg/1.0.117/copilot'  # what Copilot CLI's launcher runs
CASK = '/opt/homebrew/Caskroom/copilot-cli/1.0.114/copilot'
HOOK = '/bin/bash -c /Users/u/.local/share/rxr/rxr-core hook copilot start'


def tree(*parts):
    out = {}
    for p in parts:
        out.update(p)
    return out


LOGIN = {777: (700, '/bin/zsh', 'ttys001', '-zsh'), 700: (1, '/usr/bin/login', 'ttys001', 'login -pf u')}


class ProcessTree(Base):
    def run_hook(self, agent, table, parent, sid):
        return self.report(agent, 'start', {'session_id': sid, 'cwd': '/w'}, table, parent)

    def copilot_tree(self):
        """The pane's copilot TUI: launcher 12 (the shell's child) and its child 11, which
        runs the hooks of its sessions (bash 31)."""
        return tree(LOGIN, {12: (777, CASK, 'ttys001', 'copilot --model gpt-5'),
                              11: (12, PKG, 'ttys001', PKG + ' --model gpt-5'),
                              31: (11, '/bin/bash', 'ttys001', HOOK)})

    def test_a_launcher_and_its_child_are_one_agent(self):
        self.sb.write_records([row('777.1', T1, kind='copilot', state='run', spid=777, cmd='copilot --model gpt-5')])
        self.run_hook('copilot', self.copilot_tree(), 31, SID_A)
        r = self.rows()
        self.assertEqual([(x[0], x[6], x[7], x[8]) for x in r], [('777.1', SID_A, '777', '12')],
                         'the launcher, the process the shell started')

    def test_a_batch_run_the_tui_starts_is_not_the_tui(self):
        """The TUI runs `copilot -p` itself, as a direct child (of the same binary, or of the
        launcher with a child of its own): its session must not take the TUI's row."""
        batch = PKG + ' -p "summarize the diff" --allow-all-tools'
        variants = {
            'the same binary': {20: (11, PKG, 'ttys001', batch), 30: (20, '/bin/bash', 'ttys001', HOOK)},
            'the launcher': {20: (11, '/opt/homebrew/bin/copilot', 'ttys001', 'copilot -p "x" --allow-all-tools'),
                             21: (20, PKG, 'ttys001', batch), 30: (21, '/bin/bash', 'ttys001', HOOK)},
            'on no terminal': {20: (11, PKG, '??', PKG), 30: (20, '/bin/bash', '??', HOOK)}}
        for name, extra in variants.items():
            with self.subTest(name):
                self.sb.write_records([row('777.1', T1, kind='copilot', sid=SID_A, state='run', spid=777, apid=12,
                                           cmd='copilot --model gpt-5')])
                table = tree(self.copilot_tree(), extra)
                self.run_hook('copilot', table, 30, SID_B)
                self.assertEqual([(x[6], x[8]) for x in self.rows()], [(SID_A, '12')], 'the TUI keeps its session')
                self.run_hook('copilot', table, 31, SID_B)  # control: the TUI's own /new
                self.assertEqual([(x[6], x[8]) for x in self.rows()], [(SID_B, '12')])

    def test_an_npm_wrapper_and_its_binary_are_one_agent(self):
        bin_ = '/usr/local/lib/node_modules/opencode-ai/node_modules/opencode-darwin-arm64/bin/opencode'
        table = tree(LOGIN, {21: (777, '/opt/homebrew/bin/node', 'ttys001',
                                    'node /usr/local/lib/node_modules/opencode-ai/bin/opencode'),
                               20: (21, bin_, 'ttys001', bin_)})
        self.run_hook('opencode', table, 20, OC_A)  # the plugin runs rxr-core itself
        self.assertEqual([(x[5], x[6], x[7], x[8]) for x in self.rows()], [('opencode', OC_A, '777', '21')])

    def test_claude_in_claude_is_nested(self):
        """Not folded: a Claude TUI's own `claude -p` child is another session, nested."""
        v = '/Users/u/.local/share/claude/versions/2.1.170'
        table = tree(LOGIN, {50: (777, v, 'ttys001', 'claude'), 51: (50, v, 'ttys001', 'claude -p hi'),
                               52: (51, '/bin/sh', 'ttys001', 'sh -c rxr-core hook claude start')})
        write_json(self.home / '.claude' / 'sessions' / '51.json',
                   {'sessionId': SID_B, 'kind': 'interactive', 'entrypoint': 'cli', 'cwd': '/w'})
        self.run_hook('claude', table, 52, SID_B)
        self.assertEqual(self.rows(), [])

    def test_ancestors_is_a_plain_walk(self):
        table = tree(self.copilot_tree(), {40: (31, '/bin/zsh', 'ttys001', 'zsh')})
        calls = self.run_hook('copilot', table, 40, SID_A)
        self.assertEqual([p for p, col in calls if col == 'ppid=,comm='], [40, 31, 11, 12, 777, 700])
        self.assertEqual([p for p, col in calls if col == 'tty=,args='], [11, 12])

    def test_macos_node_with_a_path_reads_argv(self):
        node = '/opt/homebrew/opt/node/bin/node'
        argv = node + ' /opt/homebrew/Cellar/pi-coding-agent/1.6.0/libexec/bin/pi'
        calls = self.run_hook('pi', tree(LOGIN, {5: (777, node, 'ttys001', argv)}), 5, SID_A)
        self.assertEqual([p for p, col in calls if col == 'args='], [5])
        self.assertEqual(self.rows()[0][5:9], ['pi', SID_A, '777', '5'])


# ---------------------------------------------------------------- hooks

class CopilotHook(Base):
    CHAIN = [(10, 'bash', '/bin/bash'), (12, 'copilot', '/opt/homebrew/bin/copilot'), SHELL]

    def test_start_tags_the_shell_row(self):
        self.sb.write_records([row('777.1', T1, kind='copilot', state='run', spid=777, cmd='copilot')])
        self.hook('copilot', 'start', {'session_id': SID_A, 'cwd': '/w'}, self.CHAIN)
        r = self.rows()
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0][0], r[0][5], r[0][6], r[0][7], r[0][8], r[0][9]),
                         ('777.1', 'copilot', SID_A, '777', '12', '/w'))

    def test_non_interactive_runs_are_not_recorded(self):
        for args, tty in (('copilot -p hi --allow-all-tools', 'ttys001'), ('copilot --prompt=hi', 'ttys001'),
                          ('copilot --acp', 'ttys001'), ('copilot workflow run x', 'ttys001'),
                          ('copilot', '??'), ('node /usr/local/bin/copilot -p x', 'ttys001')):
            self.hook('copilot', 'start', {'session_id': SID_A, 'cwd': '/w'}, self.CHAIN, args=args, tty=tty)
            self.assertEqual(self.rows(), [], args)
        self.hook('copilot', 'start', {'session_id': SID_A, 'cwd': '/w'}, self.CHAIN,
                  args='copilot -i "fix -- -p" --model x')
        self.assertEqual(len(self.rows()), 1, 'control: -i is interactive')

    def test_argv_is_read_from_the_agent_not_its_child(self):
        calls = self.hook('copilot', 'start', {'session_id': SID_A}, self.CHAIN)
        self.assertEqual([p for p, col in calls if col == 'tty=,args='], [12])

    def test_subagent_and_odd_ids_are_ignored(self):
        self.hook('copilot', 'start', {'session_id': SID_A, 'agent_id': 'x'}, self.CHAIN)
        self.hook('copilot', 'start', {'session_id': '../../etc'}, self.CHAIN)
        self.hook('copilot', 'start', {'sessionId': SID_A}, self.CHAIN)
        self.assertEqual(self.rows(), [])

    def test_a_new_session_in_the_same_process_moves_the_row(self):
        self.hook('copilot', 'start', {'session_id': SID_A, 'cwd': '/w'}, self.CHAIN)
        self.hook('copilot', 'end', {'session_id': SID_A, 'reason': 'clear'}, ())
        r = self.rows()[0]
        self.assertEqual((r[3], r[6]), ('unk', SID_A), 'a row of its own: the end hook says unknown')
        self.hook('copilot', 'start', {'session_id': SID_B, 'cwd': '/w'}, self.CHAIN)
        r = self.rows()
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0][3], r[0][4], r[0][6]), ('run', '-', SID_B), 'running again, with the new id')

    def test_end_needs_no_process_tree(self):
        self.sb.write_records([row('777.1', T1, kind='copilot', sid=SID_A, state='run', spid=777, apid=12)])
        self.hook('copilot', 'end', {'session_id': SID_A}, ())
        r = self.rows()[0]
        self.assertEqual(r[3], 'run', 'a shell row: precmd gives its exit')
        self.assertGreater(int(r[2]), T1)


class PiHook(Base):
    CHAIN = [(50, 'pi', '/opt/homebrew/Cellar/pi-coding-agent/1.6.0/libexec/bin/pi'), SHELL]

    def test_start_and_session_change(self):
        self.sb.write_records([row('777.1', T1, kind='cmd', state='run', spid=777, cmd='pi')])
        self.hook('pi', 'start', {'session_id': SID_A, 'cwd': '/w'}, self.CHAIN)
        r = self.rows()
        self.assertEqual((len(r), r[0][5], r[0][6], r[0][8]), (1, 'pi', SID_A, '50'),
                         'a plain `pi` row becomes Pi once Pi reports')
        self.hook('pi', 'start', {'session_id': SID_B, 'cwd': '/w'}, self.CHAIN)  # /new
        r = self.rows()
        self.assertEqual((len(r), r[0][0], r[0][6]), (1, '777.1', SID_B))

    def test_a_pi_that_never_reports_stays_a_command(self):
        self.sb.write_records([row('777.1', T1, kind='cmd', state='run', spid=777, cmd='pi')])
        self.hook('claude', 'start', {'session_id': SID_A}, self.CHAIN)
        self.assertEqual(self.rows()[0][5:7], ['cmd', '-'], 'a pi process is no Claude')

    def test_no_pi_in_the_tree_records_nothing(self):
        self.hook('pi', 'start', {'session_id': SID_A}, [(60, 'python3', '/usr/bin/python3'), SHELL])
        self.assertEqual(self.rows(), [])

    def test_nested_in_another_agent_records_nothing(self):
        self.hook('pi', 'start', {'session_id': SID_A},
                  self.CHAIN[:1] + [(70, 'claude', '/x/claude'), SHELL])
        self.assertEqual(self.rows(), [])

    def test_end_after_pi_is_gone(self):
        self.hook('pi', 'start', {'session_id': SID_A, 'cwd': '/w'}, self.CHAIN)
        self.hook('pi', 'end', {'session_id': SID_A, 'cwd': '/w'}, ())
        r = self.rows()[0]
        self.assertEqual((r[3], r[4]), ('unk', 'r:-'))

    def test_outside_rex_or_inside_tmux(self):
        for kwargs in ({'env': {'TMUX': '/tmp/tmux-1/default,1,0'}}, {'env': {'STY': 'screen'}}, {'block': ''}):
            self.hook('pi', 'start', {'session_id': SID_A}, self.CHAIN, **kwargs)
            self.assertEqual(self.rows(), [])


class OpencodeHook(Base):
    CHAIN = [(80, 'opencode', '/opt/homebrew/Cellar/opencode/1.19.6/bin/opencode'), SHELL]

    def test_start_records_its_id(self):
        self.hook('opencode', 'start', {'session_id': OC_A, 'cwd': '/w'}, self.CHAIN)
        r = self.rows()[0]
        self.assertEqual((r[5], r[6], r[7], r[8], r[9], r[12]), ('opencode', OC_A, '777', '80', '/w', 'opencode'))
        self.assertTrue(os.path.exists(os.path.join(self.sb.state, '.seen-opencode')))

    def test_hot_reload_shell_owned_and_non_shell_owned(self):
        # Shell-owned entry (normal interactive run): end only updates t1 and keeps state='run';
        # immediate start within 60 s is deduped, leaving one running row with count 1.
        self.sb.write_records([row('777.1', T1, kind='opencode', state='run', spid=777, cmd='opencode')])
        self.hook('opencode', 'start', {'session_id': OC_A, 'cwd': '/w'}, self.CHAIN)
        self.hook('opencode', 'end', {'session_id': OC_A, 'cwd': '/w'}, self.CHAIN)
        self.hook('opencode', 'start', {'session_id': OC_A, 'cwd': '/w'}, self.CHAIN)
        rs = self.rows()
        self.assertEqual((len(rs), rs[0][0], rs[0][3], rs[0][6], rs[0][11]), (1, '777.1', 'run', OC_A, '-'))

        # Non-shell-owned entry (e.g. started with a leading space): end marks state='unk', and
        # the start right after it (a plugin hot reload) makes it running again.
        os.remove(self.sb.path(BLOCK_A))
        self.hook('opencode', 'start', {'session_id': OC_B, 'cwd': '/w'}, self.CHAIN)
        self.hook('opencode', 'end', {'session_id': OC_B, 'cwd': '/w'}, self.CHAIN)
        self.hook('opencode', 'start', {'session_id': OC_B, 'cwd': '/w'}, self.CHAIN)
        rs = self.rows()
        self.assertEqual((len(rs), rs[0][3], rs[0][6], rs[0][11]), (1, 'run', OC_B, '-'))


class AgyHook(Base):
    def test_a_turn_of_a_shell_row_writes_nothing(self):
        presence = self.home / '.gemini' / 'antigravity-cli' / 'presence'
        presence.mkdir(parents=True)
        (presence / (SID_B + '.lock')).touch()
        chain = [(80, 'agy', '/opt/bin/agy'), SHELL]
        data = {'conversationId': SID_B, 'workspacePaths': ['/w']}
        self.sb.write_records([row('777.1', T1, state='run', spid=777, cmd='agy')])
        self.hook('agy', 'start', data, chain)
        rs = self.rows()
        self.assertEqual((len(rs), rs[0][0], rs[0][3], rs[0][5], rs[0][6]), (1, '777.1', 'run', 'agy', SID_B))
        self.assertEqual(rs[0][7:10], ['777', '80', '/w'])
        # A repeated PreInvocation must not replace the TSV, even in the same second.
        before = self.sb.read_bytes()
        with open(self.sb.path(), 'rb') as original:
            self.hook('agy', 'turn', data, chain)
            self.assertEqual(os.fstat(original.fileno()).st_ino, os.stat(self.sb.path()).st_ino)
        self.assertEqual(self.sb.read_bytes(), before)


# ---------------------------------------------------------------- the agents' stores

class Stores(Base):
    def test_claude_config_path_is_literal(self):
        cfg = os.path.join(self.sb.root, 'Claude [work]')
        project = os.path.join(cfg, 'projects', '-old')
        os.makedirs(project)
        moved = self.sb.root
        with open(os.path.join(project, SID_A + '.jsonl'), 'w') as f:
            f.write(json.dumps({'type': 'relocated', 'relocatedCwd': moved}) + '\n')
        env = {'CLAUDE_CONFIG_DIR': cfg}
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='claude', sid=SID_A, state='run')])
        self.assertIn('Z\trxr resume ' + SID_A, self.sb.core('boot', env=env)[1])
        self.assertEqual(self.sb.core('resume', SID_A, env=env)[1].split('\t')[1], moved)

    def assert_lookup(self, kind, sid, present, **env):
        # Without pane records, only a positive lookup can identify the agent.
        rc, out, err = self.sb.core('resume', sid, block=None, env=env)
        if present:
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.split('\t')[2], kind)
        else:
            self.assertEqual((rc, out), (1, ''), err)
            self.assertIn('session %s not found' % sid, err)

    def test_copilot(self):
        self.assert_lookup('copilot', SID_A, False)
        (self.home / '.copilot' / 'session-state' / SID_A).mkdir(parents=True)
        self.assert_lookup('copilot', SID_A, True)
        custom = self.home / 'copilot [work]'
        self.assert_lookup('copilot', SID_A, False, COPILOT_HOME=str(custom))
        self.assert_lookup('copilot', SID_A, True, COPILOT_HOME='relative')

    def test_pi_default_layout(self):
        self.assert_lookup('pi', SID_A, False)
        directory = self.pi / 'sessions' / '--Users-x-proj--'
        directory.mkdir(parents=True)
        (directory / f'2026-11-28T10-00-00-000Z_{SID_A}.jsonl').touch()
        self.assert_lookup('pi', SID_A, True)
        self.assert_lookup('pi', SID_B, False)

    def test_pi_session_dir_from_env_or_settings(self):
        flat = self.home / 'flat [work]'
        flat.mkdir()
        (flat / f'2026-11-28T10-00-00-000Z_{SID_A}.jsonl').touch()
        self.assert_lookup('pi', SID_A, True, PI_CODING_AGENT_SESSION_DIR=str(flat))
        self.assert_lookup('pi', SID_A, False)
        write_json(self.pi / 'settings.json', {'sessionDir': str(flat), 'apiKey': 'x'})
        self.assert_lookup('pi', SID_A, True)
        write_json(self.home / 'other' / 'settings.json', {'sessionDir': '~/flat [work]'})
        self.assert_lookup('pi', SID_A, True, PI_CODING_AGENT_DIR='~/other')

    def test_codex_rollout_archive_and_writer_lock(self):
        base = self.home / '.codex'
        for directory, name in (('sessions/2026/12/18', f'rollout-test-{SID_A}.jsonl'),
                                ('archived_sessions', f'rollout-test-{SID_A}.jsonl'),
                                ('thread-writer-locks', SID_A + '.lock')):
            path = base / directory / name
            path.parent.mkdir(parents=True)
            path.touch()
            self.assert_lookup('codex', SID_A, True)
            self.assert_lookup('codex', SID_B, False)
            path.unlink()
            self.assert_lookup('codex', SID_A, False)

    def test_opencode(self):
        self.assert_lookup('opencode', OC_A, False)
        self.make_db(self.opencode / 'opencode.db', [OC_A])
        self.assert_lookup('opencode', OC_A, True)
        self.assert_lookup('opencode', OC_B, False)
        self.make_db(self.opencode / 'opencode-local.db', [OC_B])
        self.assert_lookup('opencode', OC_B, True)

    def test_opencode_v2_and_mixed_databases(self):
        # A migrated DB retains a stale session table. Only session_v2 counts.
        self.make_db(self.opencode / 'opencode.db', ids=[OC_A], v2_ids=[OC_B])
        self.assert_lookup('opencode', OC_A, False)
        self.assert_lookup('opencode', OC_B, True)
        self.make_db(self.opencode / 'opencode-beta.db', table=False, v2_ids=[OC_C])
        self.assert_lookup('opencode', OC_C, True)
        self.make_db(self.opencode / 'opencode-legacy.db', ids=[OC_A])
        self.assert_lookup('opencode', OC_A, True)

    def test_opencode_unreadable_is_unknown(self):
        self.make_db(self.opencode / 'opencode.db', table=False)
        self.assert_lookup('opencode', OC_A, False)
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='opencode', sid=OC_A, state='run')])
        self.assertIn('Z\trxr resume ' + OC_A, self.sb.core('boot')[1])
        # A readable negative result in another channel settles the question.
        self.make_db(self.opencode / 'opencode-local.db', ids=[OC_B])
        self.assertEqual(self.sb.core('boot'), (0, '', ''))

    def test_opencode_db_env(self):
        other = Path(self.sb.root) / 'o [work]' / 'my ?#%.db'
        self.make_db(other, [OC_A])
        self.make_db(self.opencode / 'opencode.db', [])
        self.assert_lookup('opencode', OC_A, True, OPENCODE_DB=str(other))
        self.make_db(self.opencode / 'rel.db', [OC_B])
        self.assert_lookup('opencode', OC_B, True, OPENCODE_DB='rel.db')
        self.assert_lookup('opencode', OC_B, False, OPENCODE_DB='missing.db')
        self.assertFalse((self.opencode / 'missing.db').exists())

    def test_opencode_memory_db_does_not_offer_a_disk_session(self):
        self.make_db(self.opencode / 'opencode.db', [OC_A])
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='opencode', sid=OC_A, state='run')])
        self.assertEqual(self.sb.core('boot', env={'OPENCODE_DB': ':memory:'}), (0, '', ''))

    def test_opencode_query_is_read_only_and_exact(self):
        db = self.opencode / 'opencode.db'
        self.make_db(db, ids=[OC_A], v2_ids=[OC_B])
        before = db.read_bytes(), db.stat().st_mtime_ns
        self.assert_lookup('opencode', OC_A, False)
        self.assert_lookup('opencode', OC_B, True)
        self.assert_lookup('opencode', OC_B[:-1], False)
        self.assertEqual((db.read_bytes(), db.stat().st_mtime_ns), before)
        self.assertEqual(list(self.opencode.iterdir()), [db])


# ---------------------------------------------------------------- banner and resume

class Offer(Base):
    """The banner and `rxr resume` for each new agent, run as the user would (rxr-core in
    the sandbox's HOME / XDG directories)."""

    def test_registered_agents_distinguish_missing_and_unknown_storage(self):
        commands = {
            'claude': f'claude --resume {SID_A}',
            'agy': f'agy --resume {SID_A}',
            'codex': f'codex resume {SID_A}',
            'copilot': f'copilot --resume={SID_A}',
            'pi': f'pi --session {SID_A}',
            'opencode': f'opencode -s {OC_A}',
        }
        for kind, command in commands.items():
            with self.subTest(kind):
                sid = OC_A if kind == 'opencode' else SID_A
                # A native command in a 13-column shell row supplies both kind and ID.
                self.sb.write_records([row('777.1', T1, state='run', cmd=command)])
                result = self.sb.core('boot')
                if kind != 'codex':
                    self.assertEqual(result, (0, '', ''))
                    self.store(kind, sid)
                    result = self.sb.core('boot')
                rc, out, err = result
                self.assertEqual(rc, 0, err)
                line = f'rxr resume {sid}  # {command}'
                self.assertEqual(out, f'H\t{line}\nZ\t{line}\n')
                self.assertEqual(self.rows()[0][5:7], [kind, sid])

    def store(self, kind, sid):
        if kind == 'claude':
            self.sb.transcript(sid)
        elif kind == 'agy':
            directory = self.home / '.gemini' / 'antigravity-cli' / 'conversations'
            directory.mkdir(parents=True)
            (directory / (sid + '.db')).touch()
        elif kind == 'copilot':
            (self.home / '.copilot' / 'session-state' / sid).mkdir(parents=True)
        elif kind == 'pi':
            directory = self.pi / 'sessions' / '--w--'
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f'2026-11-28T10-00-00-000Z_{sid}.jsonl').touch()
        elif kind == 'opencode':
            self.make_db(self.opencode / 'opencode.db', [sid])

    CASES = (('copilot', SID_A, 'Copilot CLI', ['copilot', '--resume=' + SID_A]),
             ('pi', SID_B, 'Pi', ['pi', '--session', SID_B]),
             ('opencode', OC_A, 'opencode', ['opencode', '-s', OC_A]))

    def test_interrupted_session_is_prefilled(self):
        for kind, sid, name, native in self.CASES:
            with self.subTest(kind):
                self.store(kind, sid)
                self.sb.write_records([row('h%d.2' % DEAD, T2, kind=kind, sid=sid, state='run', cwd='/w', cmd=kind)])
                line = 'rxr resume %s  # %s' % (sid, ' '.join(native))
                rc, out, err = self.sb.core('boot')
                self.assertEqual(out, 'H\t%s\nZ\t%s\n' % (line, line))
                self.assertIn('%s  session %s  interrupted by restart' % (name, sid[:12] if kind == 'opencode' else sid[:8]), err)

    def test_deleted_session_shows_nothing(self):
        for kind, sid, _, _ in self.CASES:
            with self.subTest(kind):
                self.sb.write_records([row('h%d.2' % DEAD, T2, kind=kind, sid=sid, state='run')], block=BLOCK_B)
                rc, out, err = self.sb.core('boot', block=BLOCK_B)
                self.assertEqual((out, err), ('', ''))

    def test_resume_runs_the_native_command_in_the_launch_dir(self):
        proj = os.path.join(self.sb.root, 'proj')
        os.makedirs(proj)
        for kind, sid, name, native in self.CASES:
            with self.subTest(kind):
                self.store(kind, sid)
                self.sb.write_records([row('h%d.1' % DEAD, T1, kind=kind, sid=sid, cwd=proj)])
                rc, out, err = self.sb.core('resume', sid[:10])
                self.assertEqual((rc, out), (0, '\t'.join(['X', proj] + native) + '\n'), err)
                self.assertIn('resuming %s %s in' % (name, sid), err)

    def test_resume_finds_a_session_only_the_agent_has(self):
        for kind, sid, _, native in self.CASES:
            with self.subTest(kind):
                self.store(kind, sid)
                rc, out, err = self.sb.core('resume', sid, block=None)
                self.assertEqual(rc, 0, err)
                self.assertEqual(out.split('\t')[2:], native[:-1] + [native[-1] + '\n'])

    def test_seen_line_names_every_agent(self):
        self.sb.write_records([row('100.1', T1, cmd='ls')])
        open(os.path.join(self.sb.state, '.seen-pi'), 'w').close()
        os.utime(os.path.join(self.sb.state, '.seen-pi'), (T3, T3))
        rc, out, err = self.sb.core('ui')
        self.assertIn('Last recorded: Claude never · agy never · Codex never · Copilot never · Pi 11-28 10:00:03'
                      ' · opencode never', err)


class Typed(Base):
    # what rxr.zsh writes for the typed line: Copilot CLI and opencode are in its _rxr_agents,
    # so their rows are named after the program; `pi` is not, so its row is a `cmd`
    TYPED = (('copilot', 'copilot', SID_A, 'copilot --resume=%s' % SID_A),
             ('opencode', 'opencode', OC_A, 'opencode -s %s' % OC_A),
             ('cmd', 'pi', SID_B, 'pi --session %s' % SID_B))

    def test_a_typed_resume_holds_its_session_at_once(self):
        """Pane B's shell runs a typed resume whose agent has not reported yet: the row is
        that session, so `rxr resume` in pane A refuses it at once and names pane B."""
        pid = os.getpid()  # the test process stands in for the live shell in B
        for shell_kind, kind, sid, cmd in self.TYPED:
            with self.subTest(kind):
                self.sb.write_records([row(f'{pid}.3', T2, kind=shell_kind, state='run',
                                           spid=pid, cmd=cmd)], block=BLOCK_B)
                rc, out, err = self.sb.core('resume', sid, env={'RXR_SPID': str(DEAD)})
                self.assertEqual((rc, out), (1, ''))
                self.assertIn('already running', err)
                self.assertIn('It is running in: pane bbbbbbbb', err)

    def test_a_typed_line_without_an_id_stays_as_it_is(self):
        for shell_kind, cmd in (('copilot', 'copilot'), ('copilot', 'copilot -p hi'), ('copilot', 'copilot --continue'),
                                ('opencode', 'opencode -c'), ('opencode', 'opencode -s %s --fork' % OC_A),
                                ('cmd', 'pi'), ('aider', 'aider --resume %s' % SID_A)):
            self.sb.write_records([row('777.1', T1, kind=shell_kind, state='run', spid=777, cmd=cmd)])
            rc, out, err = self.sb.core('ui', '1')
            self.assertEqual((rc, out), (1, ''), cmd)
            self.assertIn('has no session ID', err)
            name = {'copilot': 'Copilot CLI', 'cmd': 'command'}.get(shell_kind, shell_kind)
            self.assertIn(name, err)

    def test_the_agents_report_tags_the_typed_row(self):
        """The typed row already is the session; the report of the TUI that started from it
        adds the process, still one row counted once."""
        self.sb.write_records([row('777.1', T1, kind='copilot', state='run', spid=777, cmd='copilot --resume=' + SID_A)])
        self.hook('copilot', 'start', {'session_id': SID_A, 'cwd': '/w'}, CopilotHook.CHAIN)
        r = self.rows()
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0][0], r[0][5], r[0][6], r[0][8], r[0][13]), ('777.1', 'copilot', SID_A, '12', '1'))

    def displayed_command(self, cmd):
        # boot displays the full masked command, without the table's width limit.
        self.sb.write_records([row('777.1', T1, kind='codex', sid=SID_B, state='run', cmd=cmd)])
        rc, _, err = self.sb.core('boot')
        self.assertEqual(rc, 0, err)
        line, = [s for s in err.splitlines() if s.strip().startswith('command ')]
        return line.split(None, 1)[1]

    def test_an_opencode_id_is_not_a_secret(self):
        native = 'opencode -s ' + OC_A
        command = f'rxr resume {OC_A}  # {native}'
        self.assertEqual(self.displayed_command(native), native)
        self.assertEqual(self.displayed_command(command), native)
        self.assertEqual(self.displayed_command('env ' + command), 'env ' + command)
        self.assertEqual(self.displayed_command('curl ses_' + 'A' * 50), 'curl [arguments hidden]')

    def test_ids_are_whole_words(self):
        """ses_ + 26, or a UUID, is no id inside a longer run of letters and digits."""
        hidden = ['curl -H X:ses_' + 'Ab3' * 10, 'curl ' + 'A' * 15 + SID_A, 'curl %sBBBBBBBBBB' % SID_A,
                  'curl Xses_' + 'a' * 26, 'curl ses_%s_%s' % ('a' * 26, OC_B[4:])]
        shown = ['curl -H X:' + OC_A, 'opencode -s "%s"' % OC_A, 'x=%s_y' % OC_A, '%s-%s' % (OC_A, OC_B),
                 'claude --resume=%s' % SID_A, 'echo %s,%s' % (SID_A, SID_B)]
        for cmd in hidden:
            self.assertEqual(self.displayed_command(cmd), 'curl [arguments hidden]', cmd)
        for cmd in shown:
            self.assertEqual(self.displayed_command(cmd), cmd, cmd)


if __name__ == '__main__':
    unittest.main()
