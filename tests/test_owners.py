"""Real shell lifetime locks and concurrent replacement of PID markers."""
import fcntl
import importlib.util
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import unittest
from unittest import mock

from helpers import BLOCK_A, BLOCK_B, DEAD, REPO, Sandbox


spec = importlib.util.spec_from_file_location('rxr_owners', Path(REPO) / 'src/rxr_owners.py')
owners = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owners)

SOURCE = 'source "$RXR_ZSH"'
WAIT = 'print -r -- $$; read -r'


class Owners(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.state = Path(self.sb.state)
        self.env = dict(self.sb.env, REX_BLOCK=BLOCK_A, RXR_ZSH=self.sb.zsh_src)

    def marker(self, pid):
        return self.state / ('.shell-%d' % pid)

    def start(self, script=SOURCE):
        proc = subprocess.Popen(['/bin/zsh', '-fic', script + '\n' + WAIT], cwd=self.sb.home,
                                env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc):
        if proc.stdout.closed:
            return
        try:
            _, err = proc.communicate('\n', timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        self.assertEqual((proc.returncode, err), (0, ''))

    def ready(self, proc, advance=False):
        if advance:
            proc.stdin.write('\n')
            proc.stdin.flush()
        self.assertTrue(select.select([proc.stdout], [], [], 5)[0], 'waiting for zsh')
        line = proc.stdout.readline()
        self.assertTrue(line.strip().isdigit(), line)
        return int(line)

    def test_private_once_until_exec_and_stale_after_exit(self):
        proc = self.start(f'''
setopt nounset
umask 000
{SOURCE}
{WAIT}
REX_BLOCK={BLOCK_B}
{SOURCE}
{WAIT}
REX_BLOCK={BLOCK_A}
exec /bin/zsh -fic '{SOURCE}; {WAIT}'
''')
        pid = self.ready(proc)
        self.assertEqual(pid, proc.pid)
        marker = self.marker(pid)
        self.assertEqual(list(self.state.iterdir()), [marker])
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        self.assertEqual(marker.read_bytes(), (BLOCK_A + '\n').encode())
        first = owners.shell_owner(self.state, pid)
        self.assertEqual(first[0], BLOCK_A)
        self.assertTrue(first[1])
        self.assertEqual(self.ready(proc, advance=True), pid)
        self.assertEqual(owners.shell_owner(self.state, str(pid)), first)
        self.assertEqual(self.ready(proc, advance=True), pid)
        second = owners.shell_owner(self.state, pid)
        self.assertEqual(second[0], BLOCK_A)
        self.assertNotEqual(first[1], second[1])
        self.assertEqual(proc.communicate('\n', timeout=5), ('', ''))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        owners.clean_owners(self.state)
        self.assertIsNone(owners.shell_owner(self.state, pid))

    def test_exec_releases_lock_and_closes_descriptor_even_while_pid_lives(self):
        self.env['PYTHON'] = sys.executable
        proc = self.start(f'''
{SOURCE}
exec "$PYTHON" -IB -c '
import os, sys
marker = os.stat(sys.argv[1])
for fd in os.listdir("/dev/fd"):
    try:
        info = os.fstat(int(fd))
    except OSError:
        continue
    assert not os.path.samestat(marker, info)
print(os.getpid(), flush=True)
input()
' "$_rxr_dir/.shell-$$"
''')
        self.assertEqual(self.ready(proc), proc.pid)
        self.assertEqual(owners.shell_owner(self.state, proc.pid), ('', ''))
        owners.clean_owners(self.state)
        self.assertFalse(self.marker(proc.pid).exists())

    def test_nested_shell_merges_away_parents_only_history_row(self):
        run = f'{SOURCE}; _rxr_boot=0; _rxr_preexec ls ls ls; _rxr_finish $_rxr_cur 0'
        proc = self.start(f"{run}\n/bin/zsh -fic '{run}; {WAIT}'")
        child = self.ready(proc)
        self.assertNotEqual(child, proc.pid)
        self.assertEqual([row[7] for row in self.sb.read_rows()], [str(child)])
        parent = owners.shell_owner(self.state, proc.pid)
        self.assertEqual(parent[0], BLOCK_A)
        self.assertEqual(owners.shell_owner(self.state, child)[0], BLOCK_A)
        self.assertEqual(self.ready(proc, advance=True), proc.pid)
        owners.clean_owners(self.state)
        self.assertEqual(owners.shell_owner(self.state, proc.pid), parent)
        self.assertIsNone(owners.shell_owner(self.state, child))

    def test_guards_and_missing_state(self):
        self.assertIsNone(owners.shell_owner(self.state, DEAD))
        owners.clean_owners(self.state)
        for flags, block, extra in [('-fc', BLOCK_A, {}), ('-fic', None, {}),
                                    ('-fic', 'block:../bad', {}), ('-fic', BLOCK_A, {'TMUX': 'x'}),
                                    ('-fic', BLOCK_A, {'STY': 'x'})]:
            with self.subTest(flags=flags, block=block, extra=extra):
                result = self.sb.run(['/bin/zsh', flags, SOURCE], block=block,
                                     env=dict(extra, RXR_ZSH=self.sb.zsh_src))
                self.assertEqual(result, (0, '', ''))
                self.assertFalse(self.state.exists())

    def test_failure_is_quiet_and_history_still_works(self):
        self.state.mkdir(parents=True)
        script = f'''
setopt nounset errexit
marker=$XDG_STATE_HOME/rxr/.shell-$$
zmodload -F zsh/files b:zf_mkdir
zf_mkdir $marker
{SOURCE}
_rxr_boot=0
_rxr_preexec ls ls ls
'''
        result = self.sb.run(['/bin/zsh', '-fic', script], env=self.env)
        self.assertEqual(result, (0, '', ''))
        self.assertEqual(self.sb.read_rows()[0][12], 'ls')
        self.assertFalse(list(self.state.rglob('*.tmp')))

    def test_missing_marker_builtin_keeps_existing_hooks(self):
        script = '''
zmodload() {
  [[ " $* " != *" b:zf_rm "* ]] || return 1
  builtin zmodload "$@"
}
source "$RXR_ZSH"
print -r -- ${+functions[_rxr_preexec]} ${+functions[rxr]}
'''
        result = self.sb.run(['/bin/zsh', '-fic', script], env=self.env)
        self.assertEqual(result, (0, '1 1\n', ''))
        self.assertFalse(list(self.state.glob('.shell-*')))

    def test_bad_block_permissions_wrong_lock_owner_and_symlink_fail_closed(self):
        proc = self.start()
        pid = self.ready(proc)
        marker = self.marker(pid)
        with mock.patch.object(fcntl, 'fcntl', side_effect=OSError):
            self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        marker.chmod(0o644)
        self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        marker.chmod(0o600)
        marker.write_bytes(b'block:../bad\n')
        self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        marker.write_bytes((BLOCK_A + '\n').encode())
        marker.rename(self.marker(DEAD))
        marker.symlink_to(self.marker(DEAD))
        self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        self.assertEqual(owners.shell_owner(self.state, DEAD), ('', ''))
        owners.clean_owners(self.state)
        self.assertTrue(marker.is_symlink())
        self.assertTrue(self.marker(DEAD).exists())

    def test_replacement_during_lookup_cannot_return_old_generation_or_legacy(self):
        proc = self.start(f"{SOURCE}; {WAIT}; exec /bin/zsh -fic '{SOURCE}; {WAIT}'")
        pid = self.ready(proc)
        get_lock = fcntl.fcntl

        def replace_after_query(*args):
            result = get_lock(*args)
            self.assertEqual(self.ready(proc, advance=True), pid)
            return result

        with mock.patch.object(fcntl, 'fcntl', replace_after_query):
            self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        self.assertEqual(owners.shell_owner(self.state, pid)[0], BLOCK_A)

    def test_cleanup_opened_old_inode_before_shell_published(self):
        self.state.mkdir(parents=True)
        proc = self.start(f'{WAIT}; {SOURCE}')
        pid = self.ready(proc)
        marker = self.marker(pid)
        marker.touch(mode=0o600)
        lock = fcntl.lockf

        def publish_before_lock(*args):
            self.assertEqual(self.ready(proc, advance=True), pid)
            return lock(*args)

        with mock.patch.object(fcntl, 'lockf', publish_before_lock):
            owners.clean_owners(self.state)
        self.assertEqual(owners.shell_owner(self.state, pid)[0], BLOCK_A)

    def test_both_inodes_locked_at_rename(self):
        self.state.mkdir(parents=True)
        proc = self.start(f'''
{WAIT}
zf_mv() {{
  {WAIT}
  builtin zf_mv "$@"
}}
{SOURCE}
''')
        pid = self.ready(proc)
        marker = self.marker(pid)
        marker.touch(mode=0o600)
        marker.write_text(BLOCK_B + '\n')
        self.assertEqual(self.ready(proc, advance=True), pid)
        self.assertEqual(owners.shell_owner(self.state, pid), ('', ''))
        owners.clean_owners(self.state)
        self.assertEqual(marker.read_text(), BLOCK_B + '\n')
        tmp, = self.state.glob(marker.name + '.*.tmp')
        with tmp.open('rb') as stream:
            self.assertTrue(owners._owned(stream.fileno(), str(pid)))
            self.assertEqual(self.ready(proc, advance=True), pid)
            self.assertTrue(os.path.samestat(os.fstat(stream.fileno()), marker.stat()))
        self.assertEqual(owners.shell_owner(self.state, pid)[0], BLOCK_A)


if __name__ == '__main__':
    unittest.main()
