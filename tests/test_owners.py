"""Real shell lifetime locks and concurrent replacement of PID markers."""
import fcntl
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import unittest
from helpers import BLOCK_A, BLOCK_B, DEAD, SID_A, Sandbox, row

SOURCE = 'source "$RXR_ZSH"'
WAIT = 'print -r -- $$; read -r'


class Owners(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self.state = Path(self.sb.state)
        self.env = dict(self.sb.env, REX_BLOCK=BLOCK_A, RXR_ZSH=self.sb.zsh_src)
        self.sb.fake('ps', '''#!/bin/sh
case "$2" in
    ppid=,comm=)
        if [ "$4" = "$CLIENT" ]; then echo "$OWNER /bin/codex"; else echo "1 /bin/zsh"; fi ;;
    pid=,tty=,args=) echo "$CLIENT ttys001 /bin/codex" ;;
    pid=,tty=,lstart=) echo "$CLIENT ttys001 start1" ;;
esac
''')

    def marker(self, pid):
        return self.state / ('.shell-%d' % pid)

    def gc(self):
        self.assertEqual(self.sb.core('gc'), (0, '', ''))

    def owner(self, pid):
        """A legacy row in B distinguishes an absent marker from a rejected one."""
        old = Path(self.sb.path())
        before = old.read_bytes() if old.exists() else None
        self.sb.write_records([row('1.1', 9_999_999_999, spid=pid)], BLOCK_B)
        payload = json.dumps({'session_id': SID_A, 'cwd': self.sb.home})
        env = dict(CLIENT=str(os.getpid()), OWNER=str(pid))
        self.assertEqual(self.sb.core('hook', 'codex', 'start', stdin=payload, env=env), (0, '', ''))
        hits = [b for b in (BLOCK_A, BLOCK_B) if Path(self.sb.path(b)).exists()
                for r in self.sb.read_rows(b) if r[6] == SID_A]
        if before is None:
            old.unlink(missing_ok=True)
        else:
            old.write_bytes(before)
        Path(self.sb.path(BLOCK_B)).unlink()
        if hits == [BLOCK_B]:
            return None
        if not hits:
            return '', ''
        self.assertEqual(hits, [BLOCK_A])
        info = self.marker(pid).stat()
        return BLOCK_A, f'{info.st_dev}.{info.st_ino}.{info.st_mtime_ns}'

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
        first = self.owner(pid)
        self.assertEqual(first[0], BLOCK_A)
        self.assertTrue(first[1])
        self.assertEqual(self.ready(proc, advance=True), pid)
        self.assertEqual(self.owner(pid), first)
        self.assertEqual(self.ready(proc, advance=True), pid)
        second = self.owner(pid)
        self.assertEqual(second[0], BLOCK_A)
        self.assertNotEqual(first[1], second[1])
        self.assertEqual(proc.communicate('\n', timeout=5), ('', ''))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.owner(pid), ('', ''))
        self.gc()
        self.assertIsNone(self.owner(pid))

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
        self.assertEqual(self.owner(proc.pid), ('', ''))
        self.gc()
        self.assertFalse(self.marker(proc.pid).exists())

    def test_nested_shell_merges_away_parents_only_history_row(self):
        run = f'{SOURCE}; _rxr_boot=0; _rxr_preexec ls ls ls; _rxr_finish $_rxr_cur 0'
        proc = self.start(f"{run}\n/bin/zsh -fic '{run}; {WAIT}'")
        child = self.ready(proc)
        self.assertNotEqual(child, proc.pid)
        self.assertEqual([row[7] for row in self.sb.read_rows()], [str(child)])
        parent = self.owner(proc.pid)
        self.assertEqual(parent[0], BLOCK_A)
        self.assertEqual(self.owner(child)[0], BLOCK_A)
        self.assertEqual(self.ready(proc, advance=True), proc.pid)
        self.gc()
        self.assertEqual(self.owner(proc.pid), parent)
        self.assertIsNone(self.owner(child))

    def test_guards_and_missing_state(self):
        self.gc()
        self.assertFalse(self.state.exists())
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
        marker.chmod(0o644)
        self.assertEqual(self.owner(pid), ('', ''))
        marker.chmod(0o600)
        marker.write_bytes(b'block:../bad\n')
        self.assertEqual(self.owner(pid), ('', ''))
        marker.write_bytes((BLOCK_A + '\n').encode())
        os.link(marker, self.state / 'alias')
        self.assertEqual(self.owner(pid), ('', ''))
        (self.state / 'alias').unlink()
        marker.rename(self.marker(DEAD))
        marker.symlink_to(self.marker(DEAD))
        self.assertEqual(self.owner(pid), ('', ''))
        self.assertEqual(self.owner(DEAD), ('', ''))
        self.gc()
        self.assertTrue(marker.is_symlink())
        self.assertTrue(self.marker(DEAD).exists())

    def test_replaced_marker_invalidates_the_original_pending_generation(self):
        proc = self.start(f"{SOURCE}; {WAIT}; exec /bin/zsh -fic '{SOURCE}; {WAIT}'")
        pid = self.ready(proc)
        generation = self.owner(pid)[1]
        client = os.getpid()
        candidate = dict(block=BLOCK_A, shell=pid, generation=generation, pid=client,
                         process='ttys001 start1',
                         snapshot='4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945')
        directory = self.state / '.pending'
        directory.mkdir(exist_ok=True)
        path = directory / f'42-{SID_A}.json'
        self.sb.fake('lsof', f'#!/bin/sh\necho p{client}\necho "n$HOME"\n')
        report = dict(owner=dict(pid=client, name='codex'), program='codex', chosen=True,
                      command=['codex', 'resume', SID_A])
        self.sb.fake('rex', "#!/bin/sh\necho '%s'\n" % json.dumps(dict(records=[report])))
        self.assertEqual(self.ready(proc, advance=True), pid)
        for expected in (False, True):
            path.write_text(json.dumps(dict(cwd=self.sb.home, candidates=[candidate])))
            env = dict(CLIENT=str(client), OWNER=str(pid))
            self.assertEqual(self.sb.core('ui', env=env)[0], 0)
            self.assertEqual(path.exists(), not expected)
            self.assertEqual(Path(self.sb.path()).exists(), expected)
            if not expected:
                candidate['generation'] = self.owner(pid)[1]
                self.assertNotEqual(candidate['generation'], generation)

    def test_cleanup_opened_old_inode_before_shell_published(self):
        self.state.mkdir(parents=True)
        proc = self.start(f'{WAIT}; {SOURCE}')
        pid = self.ready(proc)
        marker = self.marker(pid)
        marker.touch(mode=0o600)
        with marker.open('r+b') as old:
            self.assertEqual(self.ready(proc, advance=True), pid)
            self.assertFalse(os.path.samestat(os.fstat(old.fileno()), marker.stat()))
            fcntl.lockf(old, fcntl.LOCK_EX | fcntl.LOCK_NB, 1)
            self.gc()
        self.assertEqual(self.owner(pid)[0], BLOCK_A)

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
        self.assertEqual(self.owner(pid), ('', ''))
        self.gc()
        self.assertEqual(marker.read_text(), BLOCK_B + '\n')
        tmp, = self.state.glob(marker.name + '.*.tmp')
        with tmp.open('rb') as stream:
            with self.assertRaises(BlockingIOError):
                fcntl.lockf(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            self.assertEqual(self.ready(proc, advance=True), pid)
            self.assertTrue(os.path.samestat(os.fstat(stream.fileno()), marker.stat()))
        self.assertEqual(self.owner(pid)[0], BLOCK_A)


if __name__ == '__main__':
    unittest.main()
