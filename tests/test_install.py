"""install.py on a fake HOME: idempotent, --dry-run, backups, exact uninstall, no config content in output."""
import glob
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import unittest

from helpers import CORE, INSTALL, REPO, Sandbox, write_json

CANARY = 'canary-value-7f3e'  # stands in for anything secret inside a config file
MODULES = ('rxr_agents.py', 'rxr_owners.py', 'rxr_pending.py')
RUNTIME = ('rxr-core', 'rxr-opencode.ts', 'rxr.zsh', *MODULES)

CLAUDE = {'env': {'SOME_TOKEN': CANARY}, 'hooks': {
    'SessionStart': [{'matcher': 'startup', 'hooks': [{'type': 'command', 'command': 'echo other ' + CANARY}]}],
    'Stop': [{'hooks': [{'type': 'command', 'command': 'true'}]}]}, 'model': 'x'}
CODEX = {'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'rex __internal x'}]}]}}
AGY = {'other-tool': {'SessionStart': [{'type': 'command', 'command': 'echo ' + CANARY}]}}
ZSHRC = "export PS1='$ '\nalias k=%s\n" % CANARY


class Install(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(xdg=False)
        h = self.sb.home
        self.files = {
            'claude': os.path.join(h, '.claude', 'settings.json'),
            'codex': os.path.join(h, '.codex', 'hooks.json'),
            'agy': os.path.join(h, '.gemini', 'config', 'hooks.json'),
            'zshrc': os.path.join(h, '.zshrc'),
        }
        write_json(self.files['claude'], CLAUDE)
        write_json(self.files['codex'], CODEX)
        write_json(self.files['agy'], AGY)
        os.makedirs(os.path.join(h, '.gemini', 'antigravity-cli'))
        with open(self.files['zshrc'], 'w') as f:
            f.write(ZSHRC)
        os.chmod(self.files['codex'], 0o640)
        self.original = self.snapshot()

    def tearDown(self):
        self.sb.cleanup()

    def snapshot(self):
        out = {}
        for k, p in self.files.items():
            with open(p, 'rb') as f:
                out[k] = (f.read(), stat.S_IMODE(os.stat(p).st_mode))
        return out

    def json(self, key):
        with open(self.files[key], encoding='utf-8') as f:
            return json.load(f)

    def backups(self):
        return sorted(glob.glob(os.path.join(self.sb.state, '.backups', '*')))

    def install(self, *args):
        rc, out, err = self.sb.install(*args)
        self.assertEqual(rc, 0, err)
        self.assertNotIn(CANARY, out + err, 'config content must never be printed')
        return out

    def test_dry_run_changes_nothing(self):
        out = self.install('--dry-run')
        self.assertIn('would add', out)
        self.assertIn('dry run', out)
        self.assertEqual(self.snapshot(), self.original)
        self.assertFalse(os.path.exists(self.sb.data))
        self.assertFalse(os.path.exists(self.sb.state))

    def test_isolated_core_has_its_modules_after_install_and_build(self):
        dest = os.path.join(self.sb.root, 'build')
        out = self.install()
        self.install('build', dest, dest)
        for name in MODULES:
            self.assertLess(out.index(name), out.index('rxr-core'))
            with open(os.path.join(self.sb.home, name), 'w') as f:
                f.write('raise RuntimeError("loaded from the project")\n')
        for code in (self.sb.data, dest):
            files = tree(code)
            for name in MODULES:
                with open(os.path.join(REPO, 'src', name), 'rb') as f:
                    self.assertEqual(files[name], (f.read(), 0o644), name)
            rc, out, err = self.sb.run([os.path.join(code, 'rxr-core'), 'version'],
                                       env={'PYTHONPATH': self.sb.home})
            self.assertEqual(rc, 0, err)
            self.assertTrue(out.startswith('rxr '), out)

    def test_failed_module_copy_stops_before_core_and_config(self):
        dest = os.path.join(self.sb.root, 'build')
        for code, args in ((dest, ('build', dest, dest)), (self.sb.data, ())):
            with self.subTest(code=code):
                blocked = os.path.join(code, 'rxr_pending.py')
                os.makedirs(blocked)
                rc, out, err = self.sb.install(*args)
                self.assertEqual(rc, 1, (out, err))
                self.assertIn('rxr_pending.py', err)
                self.assertFalse(os.path.lexists(os.path.join(code, 'rxr-core')))
                self.assertEqual(self.snapshot(), self.original)
                os.rmdir(blocked)
                self.install(*args)
                self.assertTrue(os.path.isfile(os.path.join(code, 'rxr-core')))

    def test_partial_upgrade_keeps_previous_core(self):
        os.makedirs(os.path.join(self.sb.data, 'rxr-opencode.ts'))
        core = os.path.join(self.sb.data, 'rxr-core')
        with open(core, 'wb') as f:
            f.write(b'previous core\n')
        rc, out, err = self.sb.install()
        self.assertEqual(rc, 1, (out, err))
        self.assertIn('rxr-opencode.ts', err)
        with open(core, 'rb') as f:
            self.assertEqual(f.read(), b'previous core\n')
        self.assertEqual(self.snapshot(), self.original)

    def test_failed_upgrade_restores_the_previous_modules_and_entry_point(self):
        self.install()
        module = os.path.join(self.sb.data, 'rxr_agents.py')
        with open(module, 'ab') as stream:
            stream.write(b'\n# installed version\n')
        blocked = os.path.join(self.sb.data, 'rxr-opencode.ts')
        os.unlink(blocked)
        os.mkdir(blocked)
        previous = tree(self.sb.data)
        rc, _, err = self.sb.install()
        self.assertEqual(rc, 1, err)
        self.assertEqual(tree(self.sb.data), previous)
        core = os.path.join(self.sb.data, 'rxr-core')
        self.assertEqual(self.sb.run([core, 'version'])[0], 0)

    def test_install_is_idempotent_and_uninstall_exact(self):
        out = self.install()
        self.assertIn('run /hooks and approve', out, 'tell the user to approve the Codex hooks')
        bin_ = os.path.join(self.sb.data, 'rxr-core')
        self.assertEqual(stat.S_IMODE(os.stat(bin_).st_mode), 0o755)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.data, 'rxr.zsh')))

        claude = self.json('claude')
        self.assertEqual(claude['env'], CLAUDE['env'])
        self.assertEqual(claude['hooks']['Stop'], CLAUDE['hooks']['Stop'])
        ss = claude['hooks']['SessionStart']
        self.assertEqual(ss[0], CLAUDE['hooks']['SessionStart'][0], 'existing entries stay in place')
        self.assertEqual(ss[1]['hooks'][0]['command'], '%s hook claude start' % bin_)
        self.assertEqual(claude['hooks']['SessionEnd'][0]['hooks'][0]['command'], '%s hook claude end' % bin_)

        codex = self.json('codex')
        self.assertEqual(codex['hooks']['SessionStart'][0], CODEX['hooks']['SessionStart'][0])
        self.assertEqual(codex['hooks']['SessionStart'][1]['hooks'][0]['command'], '%s hook codex start' % bin_)
        self.assertEqual(codex['hooks']['SessionEnd'][0]['hooks'][0]['timeout'], 3)
        self.assertEqual(stat.S_IMODE(os.stat(self.files['codex']).st_mode), 0o640, 'file mode kept')

        agy = self.json('agy')
        self.assertEqual(agy['other-tool'], AGY['other-tool'])
        self.assertEqual(sorted(agy['rxr']), ['PreInvocation', 'SessionStart'])

        with open(self.files['zshrc']) as f:
            zshrc = f.read()
        self.assertTrue(zshrc.startswith(ZSHRC))
        self.assertTrue(zshrc.rstrip('\n').endswith('  # rxr'))
        self.assertEqual(zshrc.count('# rxr'), 1)

        backups = self.backups()
        self.assertEqual(len(backups), 4)
        for b in backups:
            self.assertEqual(stat.S_IMODE(os.stat(b).st_mode), 0o600)
        with open([b for b in backups if 'codex' in b][0], 'rb') as f:
            self.assertEqual(f.read(), self.original['codex'][0])

        installed = self.snapshot()
        out = self.install()
        self.assertNotIn('added', out)
        self.assertNotIn('updated', out)
        self.assertNotIn('approve', out, 'nothing new to approve')
        self.assertEqual(self.snapshot(), installed)
        self.assertEqual(len(self.backups()), 4, 'no change, no backup')

        out = self.install('uninstall', '--dry-run')
        self.assertIn('would remove', out)
        self.assertEqual(self.snapshot(), installed)

        out = self.install('uninstall')
        self.assertIn('removed', out)
        self.assertEqual(self.snapshot(), self.original, 'uninstall removes exactly what install added')
        self.assertFalse(os.path.exists(self.sb.data))

        out = self.install('uninstall')
        self.assertNotIn('removed', out)
        self.assertEqual(self.snapshot(), self.original)

    def test_moved_install_replaces_in_place(self):
        self.install()
        codex_before = self.json('codex')
        rc, out, err = self.sb.install(env={'XDG_DATA_HOME': os.path.join(self.sb.root, 'elsewhere')})
        self.assertIn('updated', out)
        codex = self.json('codex')
        self.assertEqual(len(codex['hooks']['SessionStart']), len(codex_before['hooks']['SessionStart']))
        self.assertIn('/elsewhere/rxr/rxr-core hook codex start', codex['hooks']['SessionStart'][1]['hooks'][0]['command'])
        with open(self.files['zshrc']) as f:
            self.assertEqual(f.read().count('# rxr'), 1)

    def test_missing_agents_are_skipped(self):
        sb = Sandbox(xdg=False)
        try:
            rc, out, err = sb.install()
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.count('skipped'), 6)
            for d in ('.claude', '.codex', '.gemini', '.copilot', '.pi', '.config/opencode'):
                self.assertFalse(os.path.exists(os.path.join(sb.home, d)))
            self.assertTrue(os.path.exists(os.path.join(sb.home, '.zshrc')))
        finally:
            sb.cleanup()

    def test_invalid_json_is_left_alone(self):
        with open(self.files['codex'], 'w') as f:
            f.write('{not json ' + CANARY)
        out = self.install()
        self.assertIn('not valid JSON', out)
        with open(self.files['codex']) as f:
            self.assertEqual(f.read(), '{not json ' + CANARY)

    def test_symlinked_zshrc_and_zdotdir(self):
        zdot = os.path.join(self.sb.root, 'zdot')
        os.makedirs(os.path.join(zdot, 'real'))
        target = os.path.join(zdot, 'real', 'zshrc')
        with open(target, 'w') as f:
            f.write(ZSHRC)
        os.symlink(target, os.path.join(zdot, '.zshrc'))
        rc, out, err = self.sb.install(env={'ZDOTDIR': zdot})
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.islink(os.path.join(zdot, '.zshrc')), 'symlink kept')
        with open(target) as f:
            self.assertIn('# rxr', f.read())
        with open(self.files['zshrc']) as f:
            self.assertEqual(f.read(), ZSHRC, 'ZDOTDIR wins over HOME')

    def commands(self, key):
        with open(self.files[key], encoding='utf-8') as f:
            return f.read().count('rxr-core')

    def test_user_handler_sharing_our_group_survives(self):
        user = {'type': 'command', 'command': 'echo mine'}
        self.install()
        claude = self.json('claude')
        claude['hooks']['SessionStart'][1]['hooks'].append(user)  # the user's handler, in our group
        claude['hooks']['SessionEnd'][0]['hooks'].insert(0, dict(user))
        write_json(self.files['claude'], claude)

        out = self.install()
        self.assertNotIn('updated', out)
        self.assertEqual(self.json('claude'), claude, 'reinstall keeps the mixed group as it is')

        rc, out, err = self.sb.install(env={'XDG_DATA_HOME': os.path.join(self.sb.root, 'elsewhere')})
        self.assertEqual(rc, 0, err)
        moved = self.json('claude')
        group = moved['hooks']['SessionStart'][1]['hooks']
        self.assertEqual(len(moved['hooks']['SessionStart']), 2)
        self.assertIn('/elsewhere/rxr/rxr-core hook claude start', group[0]['command'])
        self.assertEqual(group[1], user, 'user handler kept, in its place')
        self.assertEqual(moved['hooks']['SessionEnd'][0]['hooks'][0], user)
        self.assertIn('/elsewhere/', moved['hooks']['SessionEnd'][0]['hooks'][1]['command'])

        self.install('uninstall')
        after = self.json('claude')
        self.assertEqual(after['hooks']['SessionStart'],
                         [CLAUDE['hooks']['SessionStart'][0], {'hooks': [user]}])
        self.assertEqual(after['hooks']['SessionEnd'], [{'hooks': [user]}])
        self.assertEqual(self.commands('claude'), 0, 'no dangling rxr handler')
        self.assertEqual(self.commands('codex'), 0)

    def test_our_handler_inside_a_user_group_is_updated_in_place(self):
        claude = json.loads(json.dumps(CLAUDE))
        claude['hooks']['SessionStart'][0]['hooks'].append(
            {'type': 'command', 'command': '/old/place/rxr-core hook claude start'})
        write_json(self.files['claude'], claude)
        self.install()
        ss = self.json('claude')['hooks']['SessionStart']
        self.assertEqual(len(ss), 1, 'no second group added')
        self.assertEqual(ss[0]['matcher'], 'startup')
        self.assertEqual(ss[0]['hooks'][0], CLAUDE['hooks']['SessionStart'][0]['hooks'][0])
        self.assertEqual(ss[0]['hooks'][1]['command'], '%s hook claude start' % os.path.join(self.sb.data, 'rxr-core'))
        self.install('uninstall')
        self.assertEqual(self.json('claude')['hooks']['SessionStart'], CLAUDE['hooks']['SessionStart'])

    def test_handlers_whose_command_is_not_a_string_are_not_ours(self):
        odd = [{'type': 'command', 'command': 42}, {'type': 'command', 'command': None},
               {'type': 'command', 'command': ['rxr-core', 'hook', 'claude', 'start']}, {'type': 'command'}]
        for key in ('claude', 'codex'):
            d = self.json(key)
            d['hooks']['SessionStart'].append({'hooks': [dict(h) for h in odd]})
            d['hooks']['SessionEnd'] = [{'hooks': [dict(h) for h in odd]}]
            write_json(self.files[key], d)
        self.original = self.snapshot()
        self.install()
        for key in ('claude', 'codex'):
            hooks = self.json(key)['hooks']
            self.assertEqual(hooks['SessionStart'][-2]['hooks'], odd, key + ': left as they are')
            self.assertEqual(hooks['SessionEnd'][0]['hooks'], odd, key)
            self.assertEqual(len(hooks['SessionEnd']), 2, key + ': ours added next to them')
        self.assertNotIn('would', self.install('--dry-run'), 'and they do not count as ours next time')
        self.install('uninstall')
        self.assertEqual(self.snapshot(), self.original)

    def test_state_and_backup_permissions(self):
        self.install()
        backups = os.path.join(self.sb.state, '.backups')
        self.assertEqual(stat.S_IMODE(os.stat(self.sb.state).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(backups).st_mode), 0o700)
        self.assertNotEqual(stat.S_IMODE(os.stat(os.path.dirname(self.sb.state)).st_mode), 0o700,
                            'parents are created normally')
        os.chmod(self.sb.state, 0o755)
        os.chmod(backups, 0o755)
        out = self.install('uninstall')
        self.assertEqual(stat.S_IMODE(os.stat(self.sb.state).st_mode), 0o700, 'narrowed again')
        self.assertEqual(stat.S_IMODE(os.stat(backups).st_mode), 0o700)
        for b in self.backups():
            self.assertEqual(stat.S_IMODE(os.stat(b).st_mode), 0o600)
        self.assertIn('backups kept: ~/.local/state/rxr/.backups/ (%d files)' % len(self.backups()), out)
        self.assertEqual(len(self.backups()), 8, 'uninstall leaves the backups')

    def test_old_python_is_refused(self):
        import contextlib
        import importlib.machinery
        import importlib.util
        import io
        import sys
        from unittest import mock
        from helpers import INSTALL
        sys.dont_write_bytecode = True
        with mock.patch.dict(os.environ, self.sb.env, clear=True):
            loader = importlib.machinery.SourceFileLoader('rxr_install', INSTALL)
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('rxr_install', loader))
            loader.exec_module(mod)
            self.assertTrue(mod.python_ok())
            mod.python_ok = lambda: False
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = mod.main([])
        self.assertEqual(rc, 1)
        self.assertIn('Python 3.9 or newer', err.getvalue())
        self.assertFalse(os.path.exists(self.sb.data))
        self.assertFalse(os.path.exists(self.sb.state))
        self.assertEqual(self.snapshot(), self.original)

    def test_failed_target_is_reported_and_others_go_on(self):
        with open(self.files['claude'], 'wb') as f:
            f.write(b'{"x": "\xff' + CANARY.encode() + b'"}')
        os.remove(self.files['codex'])
        os.makedirs(self.files['codex'])  # reading it raises IsADirectoryError
        rc, out, err = self.sb.install()
        self.assertEqual(rc, 1)
        self.assertNotIn(CANARY, out + err)
        self.assertIn('~/.claude/settings.json', err)
        self.assertIn('failed: UnicodeDecodeError', err)
        self.assertIn('~/.codex/hooks.json', err)
        self.assertIn('failed: IsADirectoryError', err)
        self.assertIn('rxr', self.json('agy'), 'agy still installed')
        with open(self.files['zshrc']) as f:
            self.assertIn('# rxr', f.read(), 'zshrc still installed')
        self.assertTrue(os.path.isfile(os.path.join(self.sb.data, 'rxr-core')))
        with open(self.files['claude'], 'rb') as f:
            self.assertIn(b'\xff', f.read(), 'failed file untouched')

    @unittest.skipUnless(shutil.which('zsh'), 'needs zsh')
    def test_zdotdir_from_zshenv(self):
        with open(os.path.join(self.sb.home, '.zshenv'), 'w') as f:
            f.write('ZDOTDIR=$HOME/zd\n')
        self.install()
        with open(os.path.join(self.sb.home, 'zd', '.zshrc')) as f:
            self.assertIn('# rxr', f.read())
        with open(self.files['zshrc']) as f:
            self.assertEqual(f.read(), ZSHRC, '$HOME/.zshrc is not the rc file here')

    def test_uninstall_deletes_files_install_created(self):
        sb = Sandbox(xdg=False)
        try:
            h = sb.home
            for d in ('.claude', '.codex', os.path.join('.gemini', 'antigravity-cli')):
                os.makedirs(os.path.join(h, d))
            write_json(os.path.join(h, '.codex', 'hooks.json'), {})  # the user's own, empty: stays
            made = [os.path.join(h, '.claude', 'settings.json'), os.path.join(h, '.gemini', 'config', 'hooks.json'),
                    os.path.join(h, '.zshrc')]
            manifest = os.path.join(sb.state, 'install-manifest.json')

            def run(*a):
                rc, out, err = sb.install(*a)
                self.assertEqual(rc, 0, err)
                return out

            run()
            self.assertTrue(all(os.path.isfile(p) for p in made))
            with open(manifest) as f:
                self.assertEqual(sorted(json.load(f)['created']), sorted(made))
            self.assertIn('would delete', run('uninstall', '--dry-run'))
            self.assertTrue(all(os.path.isfile(p) for p in made))
            self.assertIn('deleted', run('uninstall'))
            self.assertFalse(any(os.path.exists(p) for p in made))
            self.assertFalse(os.path.exists(manifest))
            with open(os.path.join(h, '.codex', 'hooks.json')) as f:
                self.assertEqual(json.load(f), {})

            run()  # the user then adds content of their own: those files stay
            with open(made[0]) as f:
                d = json.load(f)
            d['model'] = 'x'
            write_json(made[0], d)
            with open(made[2], 'a') as f:
                f.write('alias k=ls\n')
            run('uninstall')
            with open(made[0]) as f:
                self.assertEqual(json.load(f), {'model': 'x'})
            with open(made[2]) as f:
                self.assertEqual(f.read(), 'alias k=ls\n')
            self.assertFalse(os.path.exists(made[1]))
        finally:
            sb.cleanup()

    def test_home_behind_a_symlink_prints_tilde(self):
        """HOME a symlink (macOS /tmp, a dotfiles manager): a directory install made is
        remembered by its real path, and uninstall still names it ~/..."""
        link = os.path.join(self.sb.root, 'home-link')
        os.symlink(self.sb.home, link)
        made = os.path.dirname(self.files['agy'])
        shutil.rmtree(made)  # install creates ~/.gemini/config, uninstall deletes it again
        rc, out, err = self.sb.install(env={'HOME': link})
        self.assertEqual(rc, 0, err)
        with open(os.path.join(self.sb.state, 'install-manifest.json')) as f:
            self.assertIn(made, json.load(f)['dirs'])  # by its real path, unlike ~/.local
        rc, out, err = self.sb.install('uninstall', env={'HOME': link})
        self.assertEqual(rc, 0, err)
        deleted = [ln.split()[0] for ln in out.splitlines() if 'deleted' in ln]
        self.assertTrue(deleted, out)
        self.assertEqual([p for p in deleted if not p.startswith('~/')], [], out)

    def test_claude_config_dir(self):
        cfg = os.path.join(self.sb.root, 'claude-cfg')
        os.makedirs(cfg)
        env = {'CLAUDE_CONFIG_DIR': cfg}
        rc, out, err = self.sb.install(env=env)
        self.assertEqual(rc, 0, err)
        with open(os.path.join(cfg, 'settings.json')) as f:
            self.assertIn('hook claude start', f.read())
        self.assertEqual(self.snapshot()['claude'], self.original['claude'], '~/.claude is not the config dir here')
        rc, out, err = self.sb.install('uninstall', env=env)
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(os.path.join(cfg, 'settings.json')), 'created by install, now empty')
        self.assertTrue(os.path.isdir(cfg), 'the user\'s config dir stays')

    def test_uninstall_after_claude_config_dir_and_zdotdir_change(self):
        custom = os.path.join(self.sb.root, 'custom')
        settings = os.path.join(custom, 'settings.json')
        rcfile = os.path.join(custom, '.zshrc')
        write_json(settings, CLAUDE)
        with open(rcfile, 'w') as f:
            f.write(ZSHRC)
        rc, _, err = self.sb.install(env={'CLAUDE_CONFIG_DIR': custom, 'ZDOTDIR': custom})
        self.assertEqual(rc, 0, err)
        self.install()  # upgrade with the default paths
        self.install('uninstall')
        with open(settings) as f:
            self.assertEqual(json.load(f), CLAUDE)
        with open(rcfile) as f:
            self.assertEqual(f.read(), ZSHRC)
        self.assertEqual(self.snapshot(), self.original)

    def test_uninstall_finds_custom_files_created_by_an_older_install(self):
        custom = os.path.join(self.sb.root, 'custom')
        os.makedirs(custom)
        rc, _, err = self.sb.install(env={'CLAUDE_CONFIG_DIR': custom, 'ZDOTDIR': custom})
        self.assertEqual(rc, 0, err)
        manifest = os.path.join(self.sb.state, 'install-manifest.json')
        with open(manifest) as f:
            old = json.load(f)
        old.pop('homes', None)
        write_json(manifest, old)
        self.install('uninstall')
        self.assertEqual(os.listdir(custom), [])

    def test_broken_manifest_stops_changes_until_repaired(self):
        self.install()
        manifest = os.path.join(self.sb.state, 'install-manifest.json')
        with open(manifest) as f:
            saved = json.load(f)
        with open(manifest, 'w') as f:
            f.write('{"created": ["' + CANARY)
        before = tree(self.sb.home)
        for args in ((), ('uninstall',)):
            rc, out, err = self.sb.install(*args)
            self.assertEqual(rc, 1)
            self.assertIn('install-manifest.json', err)
            self.assertNotIn(CANARY, out + err)
            self.assertEqual(tree(self.sb.home), before)
        write_json(manifest, saved)
        self.install('uninstall')
        self.assertEqual(self.snapshot(), self.original)

    def test_symlinked_config_prints_the_path_given(self):
        real = os.path.join(self.sb.root, 'dotfiles', 'claude-settings.json')
        os.makedirs(os.path.dirname(real))
        os.replace(self.files['claude'], real)
        os.symlink(real, self.files['claude'])
        out = self.install()
        backup = [ln for ln in out.splitlines() if 'backup:' in ln and 'claude' in ln]
        self.assertEqual(len(backup), 1, out)
        self.assertTrue(backup[0].startswith('~/.claude/settings.json '), backup[0])
        self.assertNotIn('dotfiles', out)
        self.assertTrue(os.path.islink(self.files['claude']), 'symlink kept')
        with open(real) as f:
            self.assertIn('hook claude start', f.read(), 'the real file is written')
        with open([b for b in self.backups() if 'claude' in b][0], 'rb') as f:
            self.assertEqual(f.read(), self.original['claude'][0], 'the real file is backed up')

    def test_uninstall_removes_empty_dirs_install_created(self):
        sb = Sandbox(xdg=False)
        try:
            os.makedirs(os.path.join(sb.home, '.gemini', 'antigravity-cli'))
            zdot = os.path.join(sb.home, 'zd', 'deep')
            env = {'ZDOTDIR': zdot}
            rc, out, err = sb.install(env=env)
            self.assertEqual(rc, 0, err)
            with open(os.path.join(sb.state, 'install-manifest.json')) as f:
                dirs = json.load(f)['dirs']
            for d in (os.path.join(sb.home, '.gemini', 'config'), zdot, os.path.dirname(zdot), sb.data):
                self.assertIn(d, dirs)
            self.assertNotIn(os.path.join(sb.home, '.gemini'), dirs, 'existed before')
            keep = os.path.join(sb.home, 'zd', 'mine')
            with open(keep, 'w') as f:
                f.write('x')
            rc, out, err = sb.install('uninstall', env=env)
            self.assertEqual(rc, 0, err)
            self.assertFalse(os.path.exists(os.path.join(sb.home, '.gemini', 'config')))
            self.assertFalse(os.path.exists(zdot))
            self.assertTrue(os.path.isfile(keep), 'a dir holding a file of the user stays, and the file')
            self.assertTrue(os.path.isdir(os.path.join(sb.home, '.gemini', 'antigravity-cli')))
            self.assertFalse(os.path.exists(os.path.join(sb.home, '.local', 'share')))
            self.assertTrue(os.path.isdir(sb.state), 'records stay')
            self.assertFalse(os.path.exists(os.path.join(sb.state, 'install-manifest.json')))
        finally:
            sb.cleanup()

    def test_uninstall_keeps_code_while_a_target_is_unclean(self):
        self.install()
        bad = '{"hooks": {"SessionStart": [{"hooks": [{"command": "%s hook claude start"}]}]}, %s' % (
            os.path.join(self.sb.data, 'rxr-core'), CANARY)
        with open(self.files['claude'], 'w') as f:
            f.write(bad)
        rc, out, err = self.sb.install('uninstall')
        self.assertEqual(rc, 1)
        self.assertNotIn(CANARY, out + err)
        self.assertIn('not valid JSON', out)
        self.assertIn('~/.claude/settings.json', err)
        self.assertIn('needs manual cleanup', err)
        self.assertIn('~/.local/share/rxr/ kept', err)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.data, 'rxr-core')), 'code kept')
        self.assertTrue(os.path.isfile(os.path.join(self.sb.data, 'rxr.zsh')))
        self.assertEqual(self.snapshot()['codex'], self.original['codex'], 'clean targets are cleaned')
        with open(self.files['claude']) as f:
            self.assertEqual(f.read(), bad, 'unclean file untouched')

        write_json(self.files['claude'], CLAUDE)  # the user cleaned it by hand
        self.install('uninstall')
        self.assertFalse(os.path.exists(self.sb.data), 'now the code goes')

    def test_chinese_output(self):
        rc, out, err = self.sb.install('--dry-run', env={'LANG': 'zh_CN.UTF-8'})
        self.assertIn('将添加', out)
        self.assertIn('演习', out)

    def test_language_from_the_config_file(self):
        os.makedirs(os.path.dirname(self.sb.config))
        with open(self.sb.config, 'w') as f:
            f.write('lang = zh\n')
        rc, out, err = self.sb.install('--dry-run', env={'LANG': 'en_US.UTF-8'})
        self.assertIn('将添加', out)
        empty = os.path.join(self.sb.root, 'empty-config')
        rc, out, err = self.sb.install('--dry-run', env={'LANG': 'en_US.UTF-8', 'XDG_CONFIG_HOME': empty})
        self.assertIn('would add', out, 'another XDG_CONFIG_HOME: no setting, the locale')

    def test_uninstall_keeps_the_config_file(self):
        cfg = self.sb.config
        self.install()
        rc, out, err = self.sb.run([os.path.join(self.sb.data, 'rxr-core'), 'config', 'set', 'lang', 'en'])
        self.assertEqual(rc, 0, err)
        out = self.install('uninstall')
        self.assertIn('settings kept: ~/.config/rxr/config', out)
        with open(cfg) as f:
            self.assertEqual(f.read(), 'lang = en\n')
        self.assertEqual(self.snapshot(), self.original)
        os.remove(cfg)
        self.assertNotIn('settings kept', self.install('uninstall'), 'no file, nothing to say')

    # ------------------------------------------------------------ interpreter pin

    def first_line(self):
        with open(os.path.join(self.sb.data, 'rxr-core'), 'rb') as f:
            return f.read().split(b'\n', 1)

    @unittest.skipUnless(os.access('/usr/bin/python3', os.X_OK), 'needs /usr/bin/python3')
    def test_python_pin(self):
        with open(CORE, 'rb') as f:
            src_first, src_rest = f.read().split(b'\n', 1)
        self.assertEqual(src_first, b'#!/usr/bin/env -S python3 -IB')
        out = self.install('--python', '/usr/bin/python3')
        self.assertIn('#!/usr/bin/python3', out)
        self.assertEqual(self.first_line(), [b'#!/usr/bin/python3 -IB', src_rest], 'only the first line differs')
        installed = self.snapshot()

        for args in (('--python', '/usr/bin/python3'), ('--python=/usr/bin/python3', '--dry-run')):
            out = self.install(*args)
            self.assertNotIn('add', out.replace('already', ''), 'same interpreter: nothing to do')
            self.assertNotIn('update', out)
        self.assertEqual(self.snapshot(), installed)

        link = os.path.join(self.sb.root, 'pins', 'python3')  # a symlink is pinned as given, never resolved
        os.makedirs(os.path.dirname(link))
        os.symlink('/usr/bin/python3', link)  # keeps the name: /usr/bin/python3 dispatches on it
        out = self.install('--python', link, '--dry-run')
        self.assertEqual([ln.split()[0] for ln in out.splitlines() if 'would' in ln], ['~/.local/share/rxr/rxr-core'])
        out = self.install('--python', link)
        self.assertEqual(self.first_line()[0], b'#!' + link.encode() + b' -IB')
        self.assertEqual([ln.split()[0] for ln in out.splitlines() if 'updated' in ln], ['~/.local/share/rxr/rxr-core'])
        self.assertEqual(self.snapshot(), installed, 'hook commands and ~/.zshrc do not change')
        rc, out, err = self.sb.run([os.path.join(self.sb.data, 'rxr-core'), 'version'])
        self.assertEqual((rc, out), (0, 'rxr 0.2.0\n'), err)

    def test_python_default_is_the_running_interpreter(self):
        rc, out, err = self.sb.run([sys.executable, '-IB', os.path.join(REPO, 'install.py')], block=None)
        self.assertEqual(rc, 0, err)
        probe = subprocess.run([sys.executable, '-IB', '-c', 'import sys; print(sys.executable)'],
                               capture_output=True, text=True, env=self.sb.env).stdout.strip()
        self.assertEqual(self.first_line()[0], ('#!%s -IB' % probe).encode())

    def test_pinned_core_ignores_python3_on_path(self):
        """A project whose version manager names a Python that is not installed: `python3` on PATH fails there."""
        self.sb.fake('python3', '#!/bin/sh\necho "shim: version 3.0.1 is not installed" >&2\nexit 127\n')
        rc, out, err = self.sb.run([CORE, 'version'])
        self.assertNotEqual(rc, 0, 'the env shebang hits the broken python3')
        rc, out, err = self.sb.run([sys.executable, '-IB', os.path.join(REPO, 'install.py'),
                                    '--python', sys.executable], block=None)
        self.assertEqual(rc, 0, err)
        rc, out, err = self.sb.run([os.path.join(self.sb.data, 'rxr-core'), 'version'])
        self.assertEqual((rc, out), (0, 'rxr 0.2.0\n'), err)
        rc, out, err = self.sb.run([os.path.join(self.sb.data, 'rxr-core'), 'hook', 'agy', 'start'], stdin='{}')
        self.assertEqual((rc, out), (0, '{}\n'), err)

    def test_bad_python_is_refused(self):
        not_exec = os.path.join(self.sb.root, 'python-not-exec')
        with open(not_exec, 'w') as f:
            f.write('#!/bin/sh\n')
        old = self.sb.fake('python3.8', '#!/bin/sh\necho 3.8\n')
        junk = self.sb.fake('not-python', '#!/bin/sh\necho hello\n')
        spaced = os.path.join(self.sb.root, 'a dir', 'python3')
        os.makedirs(os.path.dirname(spaced))
        os.symlink(sys.executable, spaced)
        for arg, needle in ((not_exec, 'cannot use'), (os.path.join(self.sb.root, 'nope'), 'cannot use'),
                            ('no-such-python-xyz', 'cannot use'), (junk, 'cannot use'), (spaced, 'cannot use'),
                            (old, 'needs Python 3.9 or newer, %s is 3.8' % old), ('', 'cannot use')):
            rc, out, err = self.sb.install('--python', arg)
            self.assertEqual(rc, 1, arg)
            self.assertIn(needle, err, arg)
            self.assertEqual(out, '', arg)
        rc, out, err = self.sb.install('--python', 'python3.8', '--dry-run')  # a bare name: looked up on PATH
        self.assertIn('%s is 3.8' % old, err)
        self.assertEqual(self.snapshot(), self.original)
        self.assertFalse(os.path.exists(self.sb.data))
        self.assertFalse(os.path.exists(self.sb.state))
        for args in (('--python',), ('uninstall', '--python', sys.executable)):
            rc, out, err = self.sb.install(*args)
            self.assertEqual(rc, 2, args)
            self.assertIn('usage', err)

    @unittest.skipUnless(shutil.which('make'), 'needs make')
    def test_makefile_pins_only_a_given_python(self):
        def plan(*args, env=None):
            e = {k: v for k, v in self.sb.env.items()}
            e.update(env or {})
            return subprocess.run(['make', '-s', '-n', '-C', REPO] + list(args), capture_output=True,
                                  text=True, env=e).stdout
        self.assertNotIn('--python', plan('install'))
        self.assertIn("python3 -B install.py \n", plan('install'))
        self.assertIn("/usr/bin/python3 -B install.py --python '/usr/bin/python3'", plan('install', 'PYTHON=/usr/bin/python3'))
        self.assertIn("--python '/opt/py' --dry-run", plan('dry-run', env={'PYTHON': '/opt/py'}))
        self.assertNotIn('--python', plan('uninstall', 'PYTHON=/usr/bin/python3'))

    def test_bad_arguments(self):
        rc, out, err = self.sb.install('frobnicate')
        self.assertEqual(rc, 2)
        self.assertIn('usage', err)
        rc, out, err = self.sb.install('--help')
        self.assertEqual(rc, 0)
        self.assertIn('uninstall', out)
        self.assertFalse(os.path.exists(self.sb.data))


class NewAgents(unittest.TestCase):
    """Copilot CLI's hook file, Pi's extension, opencode's TUI plugin: each only where the
    agent is installed, merged without touching the user's own entries, removed exactly."""
    TUI = {'$schema': 'https://opencode.ai/tui.json', 'theme': 'x',
           'plugin': ['oc-plugin-a', ['/home/u/mine.ts', {'k': CANARY}]]}

    def setUp(self):
        self.sb = Sandbox(xdg=False)
        h = self.sb.home
        for d in ('.copilot', '.pi/agent', '.config/opencode'):
            os.makedirs(os.path.join(h, d))
        self.copilot = os.path.join(h, '.copilot', 'hooks', 'rxr.json')
        self.pi = os.path.join(h, '.pi', 'agent', 'extensions', 'rxr.ts')
        self.tui = os.path.join(h, '.config', 'opencode', 'tui.json')
        self.oc_v2 = os.path.join(h, '.config', 'opencode', 'plugins', 'rxr', 'tui.ts')
        self.plugin = os.path.join(self.sb.data, 'rxr-opencode.ts')
        self.bin = os.path.join(self.sb.data, 'rxr-core')
        write_json(self.tui, self.TUI)
        with open(self.tui, 'rb') as f:
            self.tui_bytes = f.read()

    def tearDown(self):
        self.sb.cleanup()

    def install(self, *args, env=None):
        rc, out, err = self.sb.install(*args, env=env)
        self.assertEqual(rc, 0, err)
        self.assertNotIn(CANARY, out + err, 'config content must never be printed')
        return out

    def read(self, p):
        with open(p, encoding='utf-8') as f:
            return f.read()

    def test_install_idempotent_uninstall_takes_back_its_entries(self):
        """tui.json comes back byte for byte here because it is already in the form install
        writes (json.dumps, two-space indent); see test_a_json_file_is_rewritten_in_one_form."""
        out = self.install('--dry-run')
        self.assertFalse(os.path.exists(self.copilot) or os.path.exists(self.pi) or os.path.exists(self.oc_v2))
        self.assertEqual(self.read(self.tui).encode(), self.tui_bytes)
        self.assertEqual(out.count('would add'), len(RUNTIME) + 5, out)  # plus zshrc, copilot, pi, v2 plugin, tui.json

        self.install()
        hooks = json.loads(self.read(self.copilot))
        self.assertEqual(hooks, {'version': 1, 'hooks': {
            'SessionStart': [{'type': 'command', 'bash': '%s hook copilot start' % self.bin, 'timeoutSec': 5}],
            'SessionEnd': [{'type': 'command', 'bash': '%s hook copilot end' % self.bin, 'timeoutSec': 5}]}})
        ext = self.read(self.pi)
        self.assertTrue(ext.startswith('// rxr:'))
        self.assertIn('const RXR_CORE = %s;' % json.dumps(self.bin), ext)
        self.assertNotIn('@RXR_CORE@', ext)
        self.assertIn('const RXR_CORE = %s;' % json.dumps(self.bin), self.read(self.plugin))
        v2 = self.read(self.oc_v2)
        self.assertTrue(v2.startswith('// rxr:'))
        self.assertEqual(v2, self.read(self.plugin))
        tui = json.loads(self.read(self.tui))
        self.assertEqual(tui['plugin'], self.TUI['plugin'] + [self.plugin], 'appended, the user\'s stay first')
        self.assertEqual({k: v for k, v in tui.items() if k != 'plugin'},
                         {k: v for k, v in self.TUI.items() if k != 'plugin'})

        snap = {p: self.read(p) for p in (self.copilot, self.pi, self.oc_v2, self.tui, self.plugin)}
        out = self.install()
        self.assertNotIn('added', out)
        self.assertNotIn('updated', out)
        self.assertEqual({p: self.read(p) for p in snap}, snap)

        out = self.install('uninstall', '--dry-run')
        self.assertTrue(os.path.exists(self.copilot) and os.path.exists(self.pi) and os.path.exists(self.oc_v2))
        out = self.install('uninstall')
        self.assertFalse(os.path.exists(self.copilot))
        self.assertFalse(os.path.exists(os.path.dirname(self.copilot)), 'hooks/ was created by install')
        self.assertFalse(os.path.exists(self.pi))
        self.assertFalse(os.path.exists(os.path.dirname(self.pi)))
        self.assertTrue(os.path.isdir(os.path.join(self.sb.home, '.pi', 'agent')))
        self.assertFalse(os.path.exists(self.oc_v2))
        self.assertFalse(os.path.exists(os.path.dirname(self.oc_v2)), 'plugins/rxr/ was created by install')
        self.assertFalse(os.path.exists(os.path.dirname(os.path.dirname(self.oc_v2))), 'plugins/ was created by install')
        self.assertTrue(os.path.isdir(os.path.join(self.sb.home, '.config', 'opencode')))
        with open(self.tui, 'rb') as f:
            self.assertEqual(f.read(), self.tui_bytes, 'tui.json as before')
        self.assertFalse(os.path.exists(self.sb.data))

    def test_a_json_file_is_rewritten_in_one_form(self):
        """Install and uninstall write a JSON config back as json.dumps(indent=2) does: the
        same keys, values and order, but not the user's own spacing."""
        compact = json.dumps(self.TUI, separators=(',', ':'))
        with open(self.tui, 'w') as f:
            f.write(compact)
        self.install()
        self.install('uninstall')
        after = self.read(self.tui)
        self.assertEqual(json.loads(after), self.TUI)
        self.assertEqual(list(json.loads(after)), list(self.TUI), 'key order kept')
        self.assertEqual(after, json.dumps(self.TUI, indent=2), 'reformatted; no newline was added')

    def test_an_explicit_empty_plugin_list_stays(self):
        write_json(self.tui, {'theme': 'x', 'plugin': []})
        with open(self.tui, 'rb') as f:
            before = f.read()
        self.install()
        self.assertEqual(json.loads(self.read(self.tui))['plugin'], [self.plugin])
        self.install('uninstall')
        with open(self.tui, 'rb') as f:
            self.assertEqual(f.read(), before, 'the user\'s "plugin": [] is theirs')
        write_json(self.tui, {'theme': 'x'})
        self.install()
        self.install('uninstall')
        self.assertEqual(json.loads(self.read(self.tui)), {'theme': 'x'}, 'a key install added goes again')

    def test_existing_dirs_and_other_files_stay(self):
        other = os.path.join(self.sb.home, '.copilot', 'hooks', 'mine.json')
        write_json(other, {'version': 1, 'hooks': {'sessionStart': [{'bash': 'echo ' + CANARY}]}})
        theirs = os.path.join(self.sb.home, '.pi', 'agent', 'extensions', 'theirs.ts')
        os.makedirs(os.path.dirname(theirs))
        open(theirs, 'w').close()
        self.install()
        self.install('uninstall')
        self.assertTrue(os.path.isfile(other) and os.path.isfile(theirs))

    def test_a_file_rxr_did_not_write_is_left_alone(self):
        os.makedirs(os.path.dirname(self.pi))
        with open(self.pi, 'w') as f:
            f.write('export default () => {} // ' + CANARY)
        os.makedirs(os.path.dirname(self.oc_v2))
        with open(self.oc_v2, 'w') as f:
            f.write('export default { id: "mine", setup() {} } // ' + CANARY)
        rc, out, err = self.sb.install()
        self.assertNotIn(CANARY, out + err)
        self.assertEqual(len([ln for ln in out.splitlines() if 'not a file rxr wrote' in ln]), 2, out)
        self.assertIn(CANARY, self.read(self.pi))
        self.assertIn(CANARY, self.read(self.oc_v2))
        foreign = os.path.join(os.path.dirname(self.copilot), 'rxr.json')
        write_json(foreign, {'version': 1, 'hooks': {'sessionStart': [{'bash': 'echo ' + CANARY}]}})
        rc, out, err = self.sb.install('uninstall')
        self.assertEqual((rc, err), (0, ''), 'nothing of rxr in them: no reason to fail')
        self.assertNotIn(CANARY, out)
        self.assertEqual(len([ln for ln in out.splitlines() if 'not a file rxr wrote' in ln]), 3, out)
        self.assertIn(CANARY, self.read(self.pi))
        self.assertIn(CANARY, self.read(self.oc_v2))
        self.assertIn(CANARY, self.read(foreign))
        self.assertFalse(os.path.exists(self.sb.data), 'the code goes')

    def test_a_moved_install_is_followed(self):
        self.install()
        env = {'XDG_DATA_HOME': os.path.join(self.sb.root, 'elsewhere')}
        out = self.install(env=env)
        moved = os.path.join(self.sb.root, 'elsewhere', 'rxr')
        self.assertEqual(json.loads(self.read(self.tui))['plugin'],
                         self.TUI['plugin'] + [os.path.join(moved, 'rxr-opencode.ts')], 'same slot, one entry')
        self.assertIn(json.dumps(os.path.join(moved, 'rxr-core')), self.read(self.oc_v2))
        self.assertIn(json.dumps(os.path.join(moved, 'rxr-core')), self.read(self.pi))
        self.assertIn(os.path.join(moved, 'rxr-core') + ' hook copilot start', self.read(self.copilot))

    def test_missing_agents_are_skipped_quietly(self):
        sb = Sandbox(xdg=False)
        try:
            rc, out, err = sb.install()
            self.assertEqual((rc, err), (0, ''))
            for d in ('.copilot', '.pi', '.config/opencode'):
                self.assertFalse(os.path.exists(os.path.join(sb.home, d)))
        finally:
            sb.cleanup()

    def test_agent_dirs_from_the_environment(self):
        """COPILOT_HOME, PI_CODING_AGENT_DIR and OPENCODE_CONFIG_DIR at install; uninstall
        finds them in the manifest even when its environment no longer says so."""
        sb = Sandbox(xdg=False)
        try:
            cop, pi, oc = (os.path.join(sb.root, d) for d in ('cop', 'pi-agent', 'oc'))
            for d in (cop, pi, oc):
                os.makedirs(d)
            write_json(os.path.join(oc, 'tui.json'), {'theme': 'x'})
            env = {'COPILOT_HOME': cop, 'PI_CODING_AGENT_DIR': pi, 'OPENCODE_CONFIG_DIR': oc}
            rc, out, err = sb.install(env=env)
            self.assertEqual(rc, 0, err)
            self.assertTrue(os.path.isfile(os.path.join(cop, 'hooks', 'rxr.json')))
            self.assertTrue(os.path.isfile(os.path.join(pi, 'extensions', 'rxr.ts')))
            self.assertTrue(os.path.isfile(os.path.join(oc, 'plugins', 'rxr', 'tui.ts')))
            with open(os.path.join(oc, 'tui.json')) as f:
                self.assertEqual(json.load(f)['plugin'], [os.path.join(sb.data, 'rxr-opencode.ts')])
            self.assertFalse(os.path.exists(os.path.join(sb.home, '.config', 'opencode')))
            with open(os.path.join(sb.state, 'install-manifest.json')) as f:
                self.assertEqual(json.load(f)['homes'], {'copilot': [cop], 'pi': [pi], 'opencode': [oc],
                                                         'zsh': [sb.home]})
            rc, out, err = sb.install('uninstall', env={'OPENCODE_CONFIG_DIR': os.path.join(sb.root, 'other-oc')})
            self.assertEqual(rc, 0, err)
            self.assertFalse(os.path.exists(os.path.join(cop, 'hooks')))
            self.assertFalse(os.path.exists(os.path.join(pi, 'extensions')))
            self.assertFalse(os.path.exists(os.path.join(oc, 'plugins')))
            with open(os.path.join(oc, 'tui.json')) as f:
                self.assertEqual(json.load(f), {'theme': 'x'})
            self.assertFalse(os.path.exists(sb.data))
            self.assertFalse(os.path.exists(os.path.join(sb.state, 'install-manifest.json')))
        finally:
            sb.cleanup()

    def test_tui_jsonc(self):
        os.remove(self.tui)
        jsonc = self.tui + 'c'
        write_json(jsonc, {'theme': 'x'})
        self.install()
        self.assertFalse(os.path.exists(self.tui), 'the only config file is the one edited')
        self.assertEqual(json.loads(self.read(jsonc))['plugin'], [self.plugin])
        with open(jsonc, 'w') as f:
            f.write('{\n  // a comment ' + CANARY + '\n  "theme": "x"\n}\n')
        rc, out, err = self.sb.install()
        self.assertIn('not valid JSON', out)
        self.assertNotIn(CANARY, out + err)
        self.assertIn('// a comment', self.read(jsonc), 'left alone')

    def test_uninstall_deletes_a_tui_json_install_created(self):
        os.remove(self.tui)
        self.install()
        self.assertEqual(json.loads(self.read(self.tui)), {'plugin': [self.plugin]})
        self.assertTrue(os.path.isfile(self.oc_v2))
        self.install('uninstall')
        self.assertFalse(os.path.exists(self.tui))
        self.assertFalse(os.path.exists(self.oc_v2))

    def test_opencode_v2_with_cli_json_and_tui_jsonc(self):
        """Migrated v2 layout (cli.json + tui.jsonc): installs plugins/rxr/tui.ts and keeps
        tui.jsonc updated without touching cli.json; uninstall cleans both."""
        os.remove(self.tui)
        oc = os.path.dirname(self.tui)
        cli = os.path.join(oc, 'cli.json')
        jsonc = self.tui + 'c'
        cli_raw = '{\n  // user comment\n  "theme": "opencode"\n}\n'
        with open(cli, 'w') as f:
            f.write(cli_raw)
        write_json(jsonc, {'plugin': ['./herdr-tui-session.js']})

        self.install()
        self.assertEqual(self.read(cli), cli_raw, 'cli.json is never touched')
        self.assertTrue(os.path.isfile(self.oc_v2))
        self.assertEqual(json.loads(self.read(jsonc))['plugin'], ['./herdr-tui-session.js', self.plugin])
        self.assertFalse(os.path.exists(self.tui))

        out = self.install()  # idempotent
        self.assertNotIn('added', out)
        self.assertNotIn('updated', out)

        self.install('uninstall')
        self.assertEqual(self.read(cli), cli_raw, 'cli.json stays untouched on uninstall')
        self.assertFalse(os.path.exists(self.oc_v2))
        self.assertFalse(os.path.exists(os.path.join(oc, 'plugins')))
        self.assertEqual(json.loads(self.read(jsonc)), {'plugin': ['./herdr-tui-session.js']})

    def test_opencode_pure_v2_skips_creating_tui_json_but_uninstall_cleans_any(self):
        """Pure v2 layout (cli.json only): install writes plugins/rxr/tui.ts and creates no
        tui.json; uninstall always cleans tui.json(c) if one exists."""
        os.remove(self.tui)
        oc = os.path.dirname(self.tui)
        cli = os.path.join(oc, 'cli.json')
        cli_raw = '{"theme": "opencode"}\n'
        with open(cli, 'w') as f:
            f.write(cli_raw)

        self.install()
        self.assertTrue(os.path.isfile(self.oc_v2))
        self.assertFalse(os.path.exists(self.tui), 'pure v2 does not create an unused tui.json')
        self.assertEqual(self.read(cli), cli_raw)

        # Even when cli.json is present, uninstall is not gated and cleans any tui.json entry.
        write_json(self.tui, {'plugin': ['other', self.plugin]})
        self.install('uninstall')
        self.assertFalse(os.path.exists(self.oc_v2))
        self.assertFalse(os.path.exists(os.path.join(oc, 'plugins')))
        self.assertEqual(json.loads(self.read(self.tui)), {'plugin': ['other']})
        self.assertEqual(self.read(cli), cli_raw)

    def test_opencode_existing_plugins_dir_kept_on_uninstall(self):
        """Uninstall deletes plugins/rxr/, and only deletes plugins/ if install created it."""
        plugins_dir = os.path.join(os.path.dirname(self.tui), 'plugins')
        os.makedirs(plugins_dir)
        self.install()
        self.assertTrue(os.path.isfile(self.oc_v2))
        self.install('uninstall')
        self.assertFalse(os.path.exists(self.oc_v2))
        self.assertFalse(os.path.exists(os.path.dirname(self.oc_v2)), 'plugins/rxr/ was created by install')
        self.assertTrue(os.path.isdir(plugins_dir), 'pre-existing plugins/ stays even when empty')


TUI = {'$schema': 'https://opencode.ai/tui.json', 'plugin': ['oc-plugin-a']}
AGENT_DIRS = ('.claude', '.codex', '.gemini/antigravity-cli', '.copilot', '.pi/agent', '.config/opencode')


def tree(root, skip=()):
    """{path under root: (bytes, mode)} of every file and symlink below root, but skip's subtrees."""
    out = {}
    for d, dirs, files in os.walk(root):
        rel = os.path.relpath(d, root)
        dirs[:] = [x for x in dirs if os.path.normpath(os.path.join(rel, x)) not in skip]
        for name in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            p = os.path.join(d, name)
            if os.path.islink(p):
                out[os.path.relpath(p, root)] = ('-> ' + os.readlink(p), None)
            else:
                with open(p, 'rb') as f:
                    out[os.path.relpath(p, root)] = (f.read(), stat.S_IMODE(os.stat(p).st_mode))
        out.update({os.path.relpath(os.path.join(d, x), root) + '/': (b'', None) for x in dirs})
    return out


def home_with_agents(sb):
    """Every agent installed, each with a config of the user's own where it has one."""
    h = sb.home
    for d in AGENT_DIRS:
        os.makedirs(os.path.join(h, d), exist_ok=True)
    write_json(os.path.join(h, '.claude', 'settings.json'), CLAUDE)
    write_json(os.path.join(h, '.codex', 'hooks.json'), CODEX)
    write_json(os.path.join(h, '.gemini', 'config', 'hooks.json'), AGY)
    write_json(os.path.join(h, '.config', 'opencode', 'tui.json'), TUI)
    with open(os.path.join(h, '.zshrc'), 'w') as f:
        f.write(ZSHRC)


def entries(sb):
    """What an install wrote into the agents' configs and ~/.zshrc, read back."""
    h = sb.home

    def load(*p):
        with open(os.path.join(h, *p), encoding='utf-8') as f:
            return json.load(f) if p[-1].endswith('.json') else f.read()
    claude, codex = load('.claude', 'settings.json'), load('.codex', 'hooks.json')
    return {
        'claude': [claude['hooks'][ev][-1]['hooks'] for ev in ('SessionStart', 'SessionEnd')],
        'codex': [codex['hooks'][ev][-1]['hooks'] for ev in ('SessionStart', 'SessionEnd')],
        'agy': load('.gemini', 'config', 'hooks.json')['rxr'],
        'copilot': load('.copilot', 'hooks', 'rxr.json'),
        'pi': load('.pi', 'agent', 'extensions', 'rxr.ts'),
        'opencode2': load('.config', 'opencode', 'plugins', 'rxr', 'tui.ts'),
        'opencode1': load('.config', 'opencode', 'tui.json')['plugin'],
        'zshrc': load('.zshrc').rstrip('\n').split('\n')[-1],
    }


def expected(code):
    """The entries above for code running from the directory code, spelled out by hand: what
    users' configs hold and Codex's /hooks approval is keyed on."""
    core = code + '/rxr-core'
    cmd = {'type': 'command', 'command': core + ' hook %s %s'}
    return {
        'claude': [[dict(cmd, command=core + ' hook claude start', timeout=5)],
                   [dict(cmd, command=core + ' hook claude end', timeout=5)]],
        'codex': [[dict(cmd, command=core + ' hook codex start', timeout=5)],
                  [dict(cmd, command=core + ' hook codex end', timeout=3)]],
        'agy': {ev: [dict(cmd, command=core + ' hook agy start', timeout=5)] for ev in ('SessionStart', 'PreInvocation')},
        'copilot': {'version': 1, 'hooks': {
            'SessionStart': [{'type': 'command', 'bash': core + ' hook copilot start', 'timeoutSec': 5}],
            'SessionEnd': [{'type': 'command', 'bash': core + ' hook copilot end', 'timeoutSec': 5}]}},
        'pi': 'const RXR_CORE = "%s";' % core,
        'opencode2': 'const RXR_CORE = "%s";' % core,
        'opencode1': TUI['plugin'] + [code + '/rxr-opencode.ts'],
        'zshrc': '[[ -o interactive && -n ${REX_BLOCK-} && -r %s/rxr.zsh ]] && source %s/rxr.zsh  # rxr' % (code, code),
    }


class MakeInstallUnchanged(unittest.TestCase):
    """make install writes exactly what it wrote before `rxr setup` existed, byte for byte:
    the paths in ~/.local/share/rxr, the hook commands (Codex's /hooks approval is keyed on
    them), the plugins and the ~/.zshrc line."""

    def test_make_install_entries_are_unchanged(self):
        sb = Sandbox(xdg=False)
        try:
            home_with_agents(sb)
            rc, out, err = sb.install()
            self.assertEqual(rc, 0, err)
            code = sb.home + '/.local/share/rxr'
            got, want = entries(sb), expected(code)
            for k in ('pi', 'opencode2'):
                self.assertIn(want.pop(k), got.pop(k), k)
            self.assertEqual(got, want)
            with open(os.path.join(code, 'rxr-opencode.ts'), encoding='utf-8') as f:
                self.assertEqual(f.read(), entries(sb)['opencode2'], 'opencode 1.x loads the same plugin')
            self.assertCountEqual(os.listdir(code), RUNTIME)
        finally:
            sb.cleanup()


class Setup(unittest.TestCase):
    """`rxr setup` of a Homebrew install, laid out the way the formula does it: install.py
    build writes the code into a versioned keg (Cellar/rxr/<version>/libexec) reached
    through opt/rxr, a symlink that brew moves on upgrade. Setup names opt/, never the keg,
    copies nothing, and --remove takes back exactly what it added, leaving the code."""

    def setUp(self):
        self.sb = Sandbox(xdg=False)
        home_with_agents(self.sb)
        self.prefix = os.path.join(self.sb.root, 'brew')
        self.opt = os.path.join(self.prefix, 'opt', 'rxr', 'libexec')
        self.core = os.path.join(self.opt, 'rxr-core')
        self.brew_install('0.1.0')
        self.original = tree(self.sb.home)

    def tearDown(self):
        self.sb.cleanup()

    def brew_install(self, version):
        """brew install / upgrade: a new keg, opt/rxr pointed at it, the old keg deleted."""
        keg = os.path.join(self.prefix, 'Cellar', 'rxr', version)
        lib = os.path.join(keg, 'libexec')
        os.makedirs(lib)
        shutil.copy2(INSTALL, lib)
        shutil.copytree(os.path.join(REPO, 'src'), os.path.join(lib, 'src'),
                        ignore=shutil.ignore_patterns('__pycache__'))
        rc, out, err = self.sb.run([sys.executable, '-IB', os.path.join(lib, 'install.py'), 'build',
                                    lib, self.opt, '--python', sys.executable], block=None)
        self.assertEqual((rc, out, err), (0, '', ''))
        link = os.path.dirname(self.opt)
        old = os.path.realpath(link) if os.path.islink(link) else None
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(keg, link + '.new')
        os.replace(link + '.new', link)
        if old:
            shutil.rmtree(old)
        self.keg = keg

    def setup_(self, *args, rc=0):
        got, out, err = self.sb.run([self.core, 'setup'] + list(args), block=None)
        self.assertEqual(got, rc, err)
        self.assertNotIn(CANARY, out + err, 'config content must never be printed')
        return out + err

    def test_build_renders_for_the_stable_name(self):
        lib = os.path.join(self.keg, 'libexec')
        with open(os.path.join(lib, 'rxr-core'), 'rb') as f:
            self.assertEqual(f.readline(), ('#!%s -IB\n' % sys.executable).encode())
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(lib, 'rxr-core')).st_mode), 0o755)
        with open(os.path.join(lib, 'rxr-opencode.ts'), encoding='utf-8') as f:
            self.assertIn('const RXR_CORE = %s;' % json.dumps(self.core), f.read())
        with open(os.path.join(lib, 'rxr.zsh'), 'rb') as f, open(os.path.join(REPO, 'src', 'rxr.zsh'), 'rb') as g:
            self.assertEqual(f.read(), g.read())

    def test_setup_names_the_stable_dir_and_copies_nothing(self):
        out = self.setup_()
        self.assertIn('run /hooks and approve', out)
        got, want = entries(self.sb), expected(self.opt)
        for k in ('pi', 'opencode2'):
            self.assertIn(want.pop(k), got.pop(k), k)
        self.assertEqual(got, want)
        with open(os.path.join(self.opt, 'rxr-opencode.ts'), encoding='utf-8') as f:
            self.assertEqual(f.read(), entries(self.sb)['opencode2'], 'opencode 1.x loads the same plugin')
        for p, (data, _) in tree(self.sb.home).items():
            self.assertNotIn(b'Cellar', data, p)
        self.assertFalse(os.path.exists(self.sb.data), 'nothing copied to ~/.local/share/rxr')
        self.assertTrue(entries(self.sb)['zshrc'].startswith('[[ -o interactive'))
        with open(os.path.join(self.sb.home, '.zshrc')) as f:
            self.assertTrue(f.read().startswith(ZSHRC), "the user's lines stay")

    def test_setup_twice_changes_nothing(self):
        self.setup_()
        once = tree(self.sb.home)
        out = self.setup_()
        for word in ('added', 'updated', 'approve', 'backup'):
            self.assertNotIn(word, out)
        self.assertEqual(tree(self.sb.home), once)
        out = self.setup_('--dry-run')
        self.assertNotIn('would', out)
        self.assertEqual(tree(self.sb.home), once)

    def test_upgrade_keeps_every_entry_and_the_hooks_run(self):
        self.setup_()
        before = tree(self.sb.home)
        self.brew_install('0.2.0')
        self.assertFalse(os.path.exists(os.path.join(self.prefix, 'Cellar', 'rxr', '0.1.0')))
        with open(os.path.join(self.sb.home, '.codex', 'hooks.json')) as f:
            cmd = shlex.split(json.load(f)['hooks']['SessionStart'][-1]['hooks'][0]['command'])
        rc, out, err = self.sb.run(cmd, stdin='{}')
        self.assertEqual(rc, 0, err)
        out = self.setup_()  # what the README says to run after brew upgrade
        for word in ('added', 'updated', 'approve', 'backup'):
            self.assertNotIn(word, out)
        self.assertEqual(tree(self.sb.home), before, 'Codex keeps its /hooks approval')

    def test_setup_remove_takes_back_exactly_its_entries(self):
        self.setup_()
        added = tree(self.sb.home)
        out = self.setup_('--remove', '--dry-run')
        self.assertIn('would remove', out)
        self.assertEqual(tree(self.sb.home), added)
        out = self.setup_('--remove')
        self.assertIn('removed', out)
        self.assertNotIn('libexec', out, 'the code is not ours to keep or remove')
        self.assertEqual(sorted(os.listdir(os.path.join(self.sb.home, '.local'))), ['state'])
        self.assertEqual(tree(self.sb.home, skip=('.local',)), self.original,
                         'everything but the backups and records in ~/.local/state is as before')
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, 'install-manifest.json')))
        self.assertCountEqual(os.listdir(self.opt), ('install.py', 'src', *RUNTIME))
        out = self.setup_('--remove')
        self.assertNotIn('removed', out)
        self.assertEqual(tree(self.sb.home, skip=('.local',)), self.original)

    def test_setup_takes_over_a_make_install_in_place(self):
        """Without make uninstall first: the entries move to the stable dir, each in its slot."""
        self.sb.install()
        codex = os.path.join(self.sb.home, '.codex', 'hooks.json')
        with open(codex) as f:
            groups = len(json.load(f)['hooks']['SessionStart'])
        self.setup_()
        with open(codex) as f:
            self.assertEqual(len(json.load(f)['hooks']['SessionStart']), groups)
        got = entries(self.sb)
        self.assertEqual(got['codex'], expected(self.opt)['codex'])
        self.assertEqual(got['zshrc'], expected(self.opt)['zshrc'])
        with open(os.path.join(self.sb.home, '.zshrc')) as f:
            self.assertEqual(f.read().count('# rxr'), 1)

    def test_no_setup_in_a_make_install(self):
        self.sb.install()
        installed = tree(self.sb.home)
        rc, out, err = self.sb.run([os.path.join(self.sb.data, 'rxr-core'), 'setup'], block=None)
        self.assertEqual(rc, 2)
        self.assertIn('make install', err)
        self.assertIn('command rxr setup', err, 'a shell opened before brew install runs the old rxr')
        self.assertEqual(tree(self.sb.home), installed)

    def test_no_setup_from_the_keg(self):
        """Hooks naming Cellar/rxr/<version> would stop working at the next brew upgrade."""
        rc, out, err = self.sb.run([os.path.join(self.keg, 'libexec', 'rxr-core'), 'setup'], block=None)
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('run `%s setup`' % self.core, err)
        self.assertEqual(tree(self.sb.home), self.original)

    def test_setup_usage(self):
        rc, out, err = self.sb.run([self.core, 'setup', '--bogus'], block=None)
        self.assertEqual((rc, out, err), (2, '', 'usage: rxr setup [--remove] [--dry-run]\n'))
        self.assertEqual(tree(self.sb.home), self.original)

    def test_help_names_the_stable_dir(self):
        rc, out, err = self.sb.run([self.core, 'help'], block=None)
        self.assertEqual(rc, 0, err)
        self.assertIn('Scripts: %s/ ' % self.opt, err)
        self.assertNotIn('Cellar', err)

    def test_setup_needs_the_built_code(self):
        rc, out, err = self.sb.run([sys.executable, '-IB', INSTALL, 'setup'], block=None)
        self.assertEqual(rc, 1)
        self.assertIn('is missing', err)
        self.assertIn('make install', err)
        self.assertEqual(tree(self.sb.home), self.original)

    def test_setup_rejects_a_missing_built_module(self):
        os.remove(os.path.join(self.opt, 'rxr_owners.py'))
        script = os.path.join(self.opt, 'install.py')
        rc, out, err = self.sb.run([sys.executable, '-IB', script, 'setup'], block=None)
        self.assertEqual(rc, 1, (out, err))
        self.assertIn('rxr_owners.py', err)
        self.assertEqual(tree(self.sb.home), self.original)

    def test_bad_arguments(self):
        for args in (['--remove'], ['uninstall', '--remove'], ['setup', '--python', sys.executable],
                     ['setup', 'x'], ['build', 'rel', self.opt], ['build', self.opt], ['build', self.opt, self.opt, '--dry-run']):
            rc, out, err = self.sb.install(*args)
            self.assertEqual(rc, 2, args)
            self.assertIn('usage', err)
        self.assertEqual(tree(self.sb.home), self.original)


if __name__ == '__main__':
    unittest.main()
