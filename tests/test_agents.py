"""Copilot CLI, Pi and opencode in rxr-core: how their reports become a pane's row (the
process tree, the filters, a new session in the same process), how a session is found
again, and what the banner and `rxr resume` offer. Nothing here runs the agents."""
import io
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

from helpers import BLOCK_A, BLOCK_B, DEAD, SID_A, SID_B, Sandbox, epoch, load_core, row, write_json

T1, T2, T3 = (epoch('10:00:%02d' % s) for s in (1, 2, 3))
OC_A = 'ses_0123456789abABCDEFGHIJKLMN'  # opencode's shape: ses_ + 12 hex + 14 base62
OC_B = 'ses_fedcba987654ZYXWVUTSRQPONM'
OC_C = 'ses_112233445566aabbccddeeffGG'
SHELL = (777, 'zsh', '/bin/zsh')


class Base(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.core = load_core(self.sb)
        c = self.core
        c.STATE = self.sb.state
        c.COPILOT = os.path.join(self.sb.home, '.copilot')
        c.PI = os.path.join(self.sb.home, '.pi', 'agent')
        c.OPENCODE = os.path.join(self.sb.env['XDG_DATA_HOME'], 'opencode')

    def tearDown(self):
        self.sb.cleanup()

    def hook(self, agent, event, payload, chain=(), args='/opt/homebrew/bin/copilot', tty='ttys001', block=BLOCK_A):
        """core._hook in-process, the agent's process tree and ps faked."""
        c = self.core
        calls = []

        def fake_ps(pid, col):
            calls.append((pid, col))
            return '%s %s' % (tty, args) if col == 'tty=,args=' else ''

        with mock.patch.object(c, 'ancestors', return_value=list(chain)), \
                mock.patch.object(c, 'ps', fake_ps), \
                mock.patch.object(c.sys, 'stdin', io.StringIO(json.dumps(payload))), \
                mock.patch.dict(os.environ, {'REX_BLOCK': block}):
            for k in ('TMUX', 'STY'):
                os.environ.pop(k, None)
            c._hook(agent, event)
        return calls

    def rows(self, block=BLOCK_A):
        return self.sb.read_rows(block) if os.path.exists(self.sb.path(block)) else []


class AgentContracts(Base):
    def test_every_registered_agent_round_trips_and_distinguishes_unknown_storage(self):
        core = self.core
        self.assertEqual(set(core.AGENTS), {'claude', 'codex', 'agy', 'copilot', 'pi', 'opencode'})
        for kind, agent in core.AGENTS.items():
            with self.subTest(kind):
                sid = OC_A if kind == 'opencode' else SID_A
                command = ' '.join(core.native_argv(kind, sid))
                self.assertEqual(core.native_resume(command), (kind, sid))
                self.assertEqual(core.resume_line(kind, sid), 'rxr resume %s  # %s' % (sid, command))
                self.assertIs(core.stored(kind, sid), None if kind == 'codex' else False)
                for value in (True, False, None):
                    with mock.patch.dict(core.AGENTS, {kind: agent._replace(lookup=lambda sid: value)}):
                        self.assertIs(core.transcript_exists(kind, sid), value is not False)


# ---------------------------------------------------------------- the process tree

class Procs:
    """A process table the way macOS ps prints it: pid -> (ppid, comm, tty, args). Fakes
    ps() only, so proc(), program(), ancestors() and copilot_tui() all run for real."""
    def __init__(self, table):
        self.table = table

    def ps(self, pid, col):
        p = self.table.get(int(pid))
        if not p:
            return ''
        ppid, comm, tty, args = p
        return {'ppid=,comm=': '%d %s' % (ppid, comm), 'args=': args, 'tty=,args=': '%s %s' % (tty, args)}[col]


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
        """core._hook as the agent runs it from pid parent, with only ps faked."""
        c = self.core
        with mock.patch.object(c, 'ps', Procs(table).ps), \
                mock.patch.object(c.os, 'getppid', return_value=parent), \
                mock.patch.object(c.sys, 'platform', 'darwin'), \
                mock.patch.object(c.sys, 'stdin', io.StringIO(json.dumps({'session_id': sid, 'cwd': '/w'}))), \
                mock.patch.dict(os.environ, {'REX_BLOCK': BLOCK_A}):
            c._hook(agent, 'start')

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
        write_json(os.path.join(self.core.CLAUDE, 'sessions', '51.json'),
                   {'sessionId': SID_B, 'kind': 'interactive', 'entrypoint': 'cli', 'cwd': '/w'})
        self.run_hook('claude', table, 52, SID_B)
        self.assertEqual(self.rows(), [])

    def test_ancestors_is_a_plain_walk(self):
        table = tree(self.copilot_tree(), {40: (31, '/bin/zsh', 'ttys001', 'zsh')})
        with mock.patch.object(self.core, 'ps', Procs(table).ps), mock.patch.object(self.core.sys, 'platform', 'darwin'):
            self.assertEqual([p for p, _, _ in self.core.ancestors(40)], [40, 31, 11, 12, 777, 700])

    def test_node_agents_by_script(self):
        p = self.core.program
        self.assertEqual(p('/opt/homebrew/opt/node/bin/node /opt/homebrew/Cellar/pi-coding-agent/1.6.0/libexec/bin/pi'), 'pi')
        self.assertEqual(p('node /usr/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js'), 'pi')
        self.assertEqual(p('node /usr/local/lib/node_modules/opencode-ai/bin/opencode -s x'), 'opencode')
        self.assertEqual(p('node /usr/local/bin/copilot'), 'copilot')
        self.assertEqual(p('node /usr/local/lib/node_modules/@github/copilot/index.js'), 'copilot')
        self.assertEqual(p('node /srv/pipeline/server.js'), 'node')
        self.assertEqual(p('/usr/local/bin/pi'), '/usr/local/bin/pi', 'not node: argv says nothing more')

    def test_node_options_and_package_paths(self):
        p = self.core.program
        yes = {'node --require /x/preload.js /usr/local/lib/node_modules/@github/copilot/index.js': 'copilot',
               'node -r ./pre.js -- /x/node_modules/@earendil-works/pi-coding-agent/dist/cli.js': 'pi',
               'node --no-warnings --max-old-space-size=4096 /x/claude-code/cli.js -c': 'claude',
               'node --import=tsx /x/node_modules/opencode-ai/bin/opencode': 'opencode',
               '/opt/homebrew/bin/node --title copilot-cli /x/@github/copilot/index.js': 'copilot'}
        no = ['node --require /x/claude-code/hook.js /srv/app.js', 'node -r /x/@github/copilot/index.js /srv/app.js',
              'node /usr/local/lib/node_modules/@github/copilot-language-server/dist/language-server.js --stdio',
              'node /x/node_modules/@opencode-ai/sdk/dist/server.js', 'node /x/claude-code-router/cli.js',
              'node /x/my-pi-coding-agent-fork/cli.js', 'node -e require("/x/claude-code/cli.js")',
              'node --print /x/claude-code/cli.js', 'node --inspect']
        for args, want in yes.items():
            self.assertEqual(p(args), want, args)
        for args in no:
            self.assertEqual(p(args), args.split()[0], args)

    def test_copilot_under_node_options(self):
        c = self.core
        for args, tui in (('node --no-warnings /x/@github/copilot/index.js login', False),
                          ('node --no-warnings /x/@github/copilot/index.js -p hi', False),
                          ('node -e 1', False),
                          ('node --no-warnings /x/@github/copilot/index.js --model x', True)):
            with mock.patch.object(c, 'ps', lambda pid, col: 'ttys001 ' + args):
                self.assertIs(c.copilot_tui(5), tui, args)

    def test_macos_node_with_a_path_reads_argv(self):
        c = self.core
        table = {'ppid=,comm=': '10 /opt/homebrew/opt/node/bin/node',
                 'args=': '/opt/homebrew/opt/node/bin/node /opt/homebrew/Cellar/pi-coding-agent/1.6.0/libexec/bin/pi'}
        with mock.patch.object(c, 'ps', lambda pid, col: table[col]), mock.patch.object(c.sys, 'platform', 'darwin'):
            self.assertEqual(c.proc(5)[:2], (10, 'pi'))
            self.assertEqual(c.agent_of(c.proc(5)[1]), 'pi')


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
        with mock.patch.dict(os.environ, {'TMUX': '/tmp/tmux-1/default,1,0'}):
            c = self.core
            with mock.patch.object(c, 'ancestors', return_value=self.CHAIN), \
                    mock.patch.object(c.sys, 'stdin', io.StringIO(json.dumps({'session_id': SID_A}))), \
                    mock.patch.dict(os.environ, {'REX_BLOCK': BLOCK_A}):
                c._hook('pi', 'start')
        self.hook('pi', 'start', {'session_id': SID_A}, self.CHAIN, block='')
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
        # agy's PreInvocation fires every turn; on a row the shell owns (state 'run', not the
        # 'unk' agy's own rows get) the repeat is still nothing new
        c, path = self.core, self.sb.path(BLOCK_A)
        self.sb.write_records([row('777.1', T1, state='run', spid=777, cmd='agy')])
        self.assertTrue(c._record_start(path, c.load(path), 'agy', SID_B, 80, 777, '/w', '/w', None))
        self.assertFalse(c._record_start(path, c.load(path), 'agy', SID_B, 80, 777, '/w', '/w', None))
        rs = self.rows()
        self.assertEqual((len(rs), rs[0][0], rs[0][3], rs[0][5], rs[0][6]), (1, '777.1', 'run', 'agy', SID_B))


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

    def make_db(self, path, ids=(), table=True, v2_ids=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        con = sqlite3.connect(path)
        if v2_ids is not None:
            con.execute('create table session_v2 (id text primary key, title text)')
            con.executemany('insert into session_v2 values (?, ?)', [(i, 'secret title') for i in v2_ids])
        if table:
            con.execute('create table session (id text primary key, title text)')
            con.executemany('insert into session values (?, ?)', [(i, 'secret title') for i in ids])
        elif v2_ids is None:
            con.execute('create table other (x)')
        con.commit()
        con.close()

    def test_copilot(self):
        self.assertIs(self.core.stored('copilot', SID_A), False)
        os.makedirs(os.path.join(self.core.COPILOT, 'session-state', SID_A))
        self.assertIs(self.core.stored('copilot', SID_A), True)

    def test_pi_default_layout(self):
        c = self.core
        self.assertIs(c.stored('pi', SID_A), False)
        d = os.path.join(c.PI, 'sessions', '--Users-x-proj--')
        os.makedirs(d)
        open(os.path.join(d, '2026-11-28T10-00-00-000Z_%s.jsonl' % SID_A), 'w').close()
        self.assertIs(c.stored('pi', SID_A), True)
        self.assertIs(c.stored('pi', SID_B), False)

    def test_pi_session_dir_from_env_or_settings(self):
        c = self.core
        flat = os.path.join(self.sb.root, 'flat')
        os.makedirs(flat)
        open(os.path.join(flat, '2026-11-28T10-00-00-000Z_%s.jsonl' % SID_A), 'w').close()
        with mock.patch.dict(os.environ, {'PI_CODING_AGENT_SESSION_DIR': flat}):
            self.assertIs(c.stored('pi', SID_A), True)
        with mock.patch.dict(os.environ, {}):
            os.environ.pop('PI_CODING_AGENT_SESSION_DIR', None)
            self.assertIs(c.stored('pi', SID_A), False)
            write_json(os.path.join(c.PI, 'settings.json'), {'sessionDir': flat, 'apiKey': 'x'})
            self.assertIs(c.stored('pi', SID_A), True)

    def test_opencode(self):
        c = self.core
        self.assertIs(c.stored('opencode', OC_A), False, 'no database: nothing stored')
        self.make_db(os.path.join(c.OPENCODE, 'opencode.db'), [OC_A])
        self.assertIs(c.stored('opencode', OC_A), True)
        self.assertIs(c.stored('opencode', OC_B), False)
        self.make_db(os.path.join(c.OPENCODE, 'opencode-local.db'), [OC_B])
        self.assertIs(c.stored('opencode', OC_B), True, 'a channel database counts too')

    def test_opencode_v2_and_mixed_databases(self):
        c = self.core
        # Migrated DB keeps legacy `session` alongside `session_v2`: only `session_v2` counts.
        self.make_db(os.path.join(c.OPENCODE, 'opencode.db'), ids=[OC_A], table=True, v2_ids=[OC_B])
        self.assertIs(c.stored('opencode', OC_A), False, 'stale v1 session row ignored when session_v2 exists')
        self.assertIs(c.stored('opencode', OC_B), True)
        # Pure v2 channel DB (session_v2 only) and pure v1 channel DB (session only) together.
        self.make_db(os.path.join(c.OPENCODE, 'opencode-beta.db'), table=False, v2_ids=[OC_C])
        self.assertIs(c.stored('opencode', OC_C), True)
        self.make_db(os.path.join(c.OPENCODE, 'opencode-legacy.db'), ids=[OC_A], table=True)
        self.assertIs(c.stored('opencode', OC_A), True, 'v1-only channel DB still falls back to session')

    def test_opencode_unreadable_is_unknown(self):
        c = self.core
        self.make_db(os.path.join(c.OPENCODE, 'opencode.db'), table=False)
        self.assertIsNone(c.stored('opencode', OC_A))
        self.assertTrue(c.transcript_exists('opencode', OC_A), 'unknown: still offered')

    def test_opencode_db_env(self):
        c = self.core
        other = os.path.join(self.sb.root, 'o', 'my.db')
        self.make_db(other, [OC_A])
        self.make_db(os.path.join(c.OPENCODE, 'opencode.db'), [])
        with mock.patch.dict(os.environ, {'OPENCODE_DB': other}):
            self.assertIs(c.stored('opencode', OC_A), True)
        self.make_db(os.path.join(c.OPENCODE, 'rel.db'), [OC_B])
        with mock.patch.dict(os.environ, {'OPENCODE_DB': 'rel.db'}):
            self.assertIs(c.stored('opencode', OC_B), True, 'relative: in the data directory')

    def test_opencode_memory_db_does_not_offer_a_disk_session(self):
        self.make_db(os.path.join(self.core.OPENCODE, 'opencode.db'), [OC_A])
        self.sb.write_records([row('h%d.1' % DEAD, T1, kind='opencode', sid=OC_A, state='run')])
        self.assertEqual(self.sb.core('boot', env={'OPENCODE_DB': ':memory:'}), (0, '', ''))

    def test_opencode_query_is_read_only_and_exact(self):
        c = self.core
        db = os.path.join(c.OPENCODE, 'opencode.db')
        self.make_db(db, [OC_A])
        probe = "select name from sqlite_master where type = 'table' and name in ('session_v2', 'session')"
        seen = []
        real = sqlite3.connect

        class Spy:
            def __init__(self, con):
                self.con = con

            def execute(self, sql, params=()):
                seen.append((sql, params))
                return self.con.execute(sql, params)

            def close(self):
                self.con.close()

        def connect(database, **kw):
            seen.append((database, kw.get('uri')))
            return Spy(real(database, **kw))
        with mock.patch.object(sqlite3, 'connect', connect):
            self.assertIs(c.stored('opencode', OC_A), True)
        self.assertEqual(seen, [('file:%s?mode=ro' % db, True), (probe, ()),
                                ('select 1 from session where id = ?', (OC_A,))])
        con = real('file:%s?mode=ro' % db, uri=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):  # mode=ro really is read-only
                con.execute('insert into session values (?, ?)', ('x', 'y'))
        finally:
            con.close()

        os.remove(db)
        self.make_db(db, ids=[OC_A], table=True, v2_ids=[OC_B])
        seen.clear()
        with mock.patch.object(sqlite3, 'connect', connect):
            self.assertIs(c.stored('opencode', OC_B), True)
        self.assertEqual(seen, [('file:%s?mode=ro' % db, True), (probe, ()),
                                ('select 1 from session_v2 where id = ?', (OC_B,))])


# ---------------------------------------------------------------- banner and resume

class Offer(Base):
    """The banner and `rxr resume` for each new agent, run as the user would (rxr-core in
    the sandbox's HOME / XDG directories)."""

    def store(self, kind, sid):
        h = self.sb.home
        if kind == 'copilot':
            os.makedirs(os.path.join(h, '.copilot', 'session-state', sid))
        elif kind == 'pi':
            d = os.path.join(h, '.pi', 'agent', 'sessions', '--w--')
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, '2026-11-28T10-00-00-000Z_%s.jsonl' % sid), 'w').close()
        else:
            path = os.path.join(self.sb.env['XDG_DATA_HOME'], 'opencode', 'opencode.db')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            con = sqlite3.connect(path)
            con.execute('create table if not exists session (id text primary key)')
            con.execute('insert into session values (?)', (sid,))
            con.commit()
            con.close()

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
    def test_typed_resume_commands(self):
        nr = self.core.native_resume
        yes = {'copilot --resume %s' % SID_A: ('copilot', SID_A),
               'copilot --resume=%s --yolo' % SID_A: ('copilot', SID_A),
               'copilot -r %s' % SID_A: ('copilot', SID_A),
               'pi --session %s' % SID_B: ('pi', SID_B),
               'opencode -s %s' % OC_A: ('opencode', OC_A),
               'opencode --session=%s' % OC_A: ('opencode', OC_A)}
        no = ['copilot --resume', 'copilot --continue', 'pi --session 0193', 'pi --fork %s' % SID_B,
              'opencode -s %s --fork' % OC_A, 'opencode -c', 'pi -c']
        for cmd, want in yes.items():
            self.assertEqual(nr(cmd), want, cmd)
        for cmd in no:
            self.assertIsNone(nr(cmd), cmd)

    # what rxr.zsh writes for the typed line: Copilot CLI and opencode are in its _rxr_agents,
    # so their rows are named after the program; `pi` is not, so its row is a `cmd`
    TYPED = (('copilot', 'copilot', SID_A, 'copilot --resume=%s' % SID_A),
             ('opencode', 'opencode', OC_A, 'opencode -s %s' % OC_A),
             ('cmd', 'pi', SID_B, 'pi --session %s' % SID_B))

    def test_a_typed_resume_holds_its_session_at_once(self):
        """Pane B's shell runs a typed resume whose agent has not reported yet: the row is
        that session, so `rxr resume` in pane A refuses it at once and names pane B."""
        c = self.core
        other = subprocess.Popen(['sleep', '30'])  # pane B's shell: alive
        try:
            for shell_kind, kind, sid, cmd in self.TYPED:
                with self.subTest(kind):
                    self.sb.write_records([row('%d.3' % other.pid, T2, kind=shell_kind, state='run',
                                               spid=other.pid, cmd=cmd)], block=BLOCK_B)
                    e = c.load(self.sb.path(BLOCK_B))[0]
                    self.assertEqual((e['kind'], e['sid']), (kind, sid))
                    self.assertEqual(c.running(kind, sid), [other.pid])
                    err = io.StringIO()
                    with mock.patch.object(c, 'label_of', lambda b: 'pane ' + b[-1]), \
                            mock.patch.dict(os.environ, {'RXR_SPID': '777', 'REX_BLOCK': BLOCK_A}), \
                            mock.patch.object(sys, 'stdout', io.StringIO()) as out, \
                            mock.patch.object(sys, 'stderr', err):
                        rc = c.resume([sid])
                    self.assertEqual((rc, out.getvalue()), (1, ''))
                    self.assertIn('already running', err.getvalue())
                    self.assertIn('It is running in: pane b', err.getvalue())
        finally:
            other.kill()
            other.wait()

    def test_a_typed_line_without_an_id_stays_as_it_is(self):
        for shell_kind, cmd in (('copilot', 'copilot'), ('copilot', 'copilot -p hi'), ('copilot', 'copilot --continue'),
                                ('opencode', 'opencode -c'), ('opencode', 'opencode -s %s --fork' % OC_A),
                                ('cmd', 'pi'), ('aider', 'aider --resume %s' % SID_A)):
            self.sb.write_records([row('777.1', T1, kind=shell_kind, state='run', spid=777, cmd=cmd)])
            e = self.core.load(self.sb.path())[0]
            self.assertEqual((e['kind'], e['sid']), (shell_kind, '-'), cmd)

    def test_the_agents_report_tags_the_typed_row(self):
        """The typed row already is the session; the report of the TUI that started from it
        adds the process, still one row counted once."""
        self.sb.write_records([row('777.1', T1, kind='copilot', state='run', spid=777, cmd='copilot --resume=' + SID_A)])
        self.hook('copilot', 'start', {'session_id': SID_A, 'cwd': '/w'}, CopilotHook.CHAIN)
        r = self.rows()
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0][0], r[0][5], r[0][6], r[0][8], r[0][13]), ('777.1', 'copilot', SID_A, '12', '1'))

    def test_an_opencode_id_is_not_a_secret(self):
        m = self.core.mask
        self.assertEqual(m('opencode -s ' + OC_A), 'opencode -s ' + OC_A)
        self.assertEqual(m('rxr resume %s  # opencode -s %s' % (OC_A, OC_A)), 'rxr resume %s  # opencode -s %s' % (OC_A, OC_A))
        self.assertEqual(m('curl ses_' + 'A' * 50), 'curl [arguments hidden]', 'a longer run is still one')

    def test_ids_are_whole_words(self):
        """ses_ + 26, or a UUID, is no id inside a longer run of letters and digits."""
        m = self.core.mask
        hidden = ['curl -H X:ses_' + 'Ab3' * 10, 'curl ' + 'A' * 15 + SID_A, 'curl %sBBBBBBBBBB' % SID_A,
                  'curl Xses_' + 'a' * 26, 'curl ses_%s_%s' % ('a' * 26, OC_B[4:])]
        shown = ['curl -H X:' + OC_A, 'opencode -s "%s"' % OC_A, 'x=%s_y' % OC_A, '%s-%s' % (OC_A, OC_B),
                 'claude --resume=%s' % SID_A, 'echo %s,%s' % (SID_A, SID_B)]
        for cmd in hidden:
            self.assertEqual(m(cmd), 'curl [arguments hidden]', cmd)
        for cmd in shown:
            self.assertEqual(m(cmd), cmd, cmd)


if __name__ == '__main__':
    unittest.main()
