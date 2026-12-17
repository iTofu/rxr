"""Run the same black-box workloads against the signed Python tag or a native binary.

Each invocation gets a fresh child, synthetic pane histories and fixed external
command responses. Only measurements from successful assertions are retained.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import signal
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BASE = 'v0.2.0'
BLOCK = 'block:rxrbench000'
SID = 'a1000000-0000-4000-8000-000000000001'
SHELL_PID = 4000000
SCENARIOS = ('version', 'history', 'restart', 'list_20x10', 'codex_start',
             'resume', 'unassigned', 'manual_resume')
WARMUPS = 3


def python_core(root):
    def git(*args):
        return subprocess.check_output(['git', '-C', ROOT, *args])

    commit = git('rev-parse', BASE + '^{commit}').decode().strip()
    code = root / 'src'
    code.mkdir()
    for name in ('rxr-core', 'rxr_pending.py', 'rxr_agents.py', 'rxr_owners.py'):
        (code / name).write_bytes(git('show', BASE + ':src/' + name))
    return [sys.executable, '-IB', str(code / 'rxr-core')], commit


def executable(path, contents):
    path.write_text('#!/bin/sh\n' + contents)
    path.chmod(0o700)


def fixture(root):
    tools = root / 'bin'
    tools.mkdir()
    # Make the driver stand in for a live Codex TUI. No real process scan.
    executable(tools / 'ps', f'''case "$2" in
    ppid=,comm=)
        case "$4" in
            {os.getpid()}) echo '{SHELL_PID} /bin/codex' ;;
            {SHELL_PID}) echo '1 /bin/zsh' ;;
        esac ;;
    args=)
        case "$4" in
            {SHELL_PID}) echo '/bin/zsh' ;;
            *) echo '/bin/codex' ;;
        esac ;;
    pid=,tty=,args=) echo '{os.getpid()} ttys000 codex' ;;
    pid=,tty=,lstart=) echo '{os.getpid()} ttys000 Fri Dec 18 00:00:00 2026' ;;
esac
''')
    executable(tools / 'rex', "echo '{\"sessions\":[],\"records\":[]}'\n")
    executable(tools / 'lsof', 'exit 1\n')
    state = root / 'state' / 'rxr'
    (state / '.pending').mkdir(parents=True, mode=0o700)
    env = dict(HOME=str(root), XDG_STATE_HOME=str(root / 'state'),
               PATH=f'{tools}:/usr/bin:/bin', REX_BLOCK=BLOCK, RXR_SPID=str(SHELL_PID), TMPDIR=str(root),
               LANG='en_US.UTF-8', TZ='UTC', NO_COLOR='1', SHELL='/bin/zsh')
    return env, state


def line(index, root, kind='cmd', sid='-', command='pwd', status='exit'):
    fields = [f'{SHELL_PID}.{index}', str(1700000000 + index), '1700001000', status,
              '-', kind, sid, str(SHELL_PID), '-', str(root), '-', '-', command, '1']
    return '\t'.join(fields) + '\n'


def prepare(root, state, case):
    for path in state.glob('rxrbench*'):
        path.unlink()
    pane = state / BLOCK[6:]
    entry = line(10, root, 'codex', SID, 'codex', 'run')
    history = ''.join(line(i, root, command=f'echo {i}') for i in range(9))
    if case == 'version':
        return ['--version'], ''
    if case in ('manual_resume', 'resume'):
        pane.write_text(line(100, root, command='rxr resume ' + SID, status='run'))
    if case in ('manual_resume', 'unassigned'):
        pending = state / '.pending' / f'1700000000000000000-{SID}.json'
        candidate = dict(block=BLOCK, shell=SHELL_PID, pid=SHELL_PID + 1,
                         process='gone', generation='', snapshot='0' * 64)
        pending.write_text(json.dumps(dict(cwd=str(root), candidates=[candidate])))
        return (['ui', '-a'] if case == 'unassigned' else ['resume', SID]), ''
    if case == 'codex_start':
        pane.write_text(line(10, root, command='codex', status='run'))
        return ['hook', 'codex', 'start'], json.dumps(dict(session_id=SID, cwd=str(root)))
    pane.write_text(history + entry + (pane.read_text() if case == 'resume' else ''))
    if case == 'list_20x10':
        for i in range(1, 20):
            other = state / f'rxrbench{i:03}'
            other.write_text(history + line(10 + i, root, 'codex', f'{i:08x}' + SID[8:], 'codex', 'run'))
        return ['ui', '-a'], ''
    return dict(history=['ui'], restart=['boot'], resume=['resume', SID])[case], ''


def verify(root, state, case, stdout, stderr):
    if case == 'version':
        assert stdout.startswith('rxr ')
    elif case in ('history', 'restart'):
        assert f'Z\trxr resume {SID}  # codex resume {SID}' in stdout
        if case == 'restart':
            assert 'interrupted by restart' in stderr
    elif case == 'list_20x10':
        assert stderr.count('Codex') >= 20 and stderr.count('echo 0') == 20
    elif case == 'codex_start':
        fields = (state / BLOCK[6:]).read_text().strip().split('\t')
        assert fields[5:9] == ['codex', SID, str(SHELL_PID), str(os.getpid())]
        assert not list((state / '.pending').glob('*.json'))
    elif case == 'unassigned':
        assert SID in stderr and not stdout
    else:
        assert stdout.strip() == f'X\t{root}\tcodex\tresume\t{SID}'
        assert (state / BLOCK[6:]).read_text().splitlines()[-1].split('\t')[5:7] == ['codex', SID]
        assert not list((state / '.pending').glob('*.json'))


def timeout(*_):
    raise TimeoutError('core exceeded 15 seconds')


def sample(core, env, root, state, case):
    args, payload = prepare(root, state, case)
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        stdin.write(payload.encode())
        stdin.seek(0)
        start = time.perf_counter_ns()
        with subprocess.Popen(core + args, stdin=stdin, stdout=out, stderr=err,
                              cwd=root, env=env) as child:
            signal.alarm(15)
            try:
                _, status, usage = os.wait4(child.pid, 0)
            except TimeoutError:
                child.kill()
                raise
            finally:
                signal.alarm(0)
            elapsed = time.perf_counter_ns() - start
            child.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read().decode(), err.read().decode()
        if child.returncode:
            raise RuntimeError((case, child.returncode, stderr[:300]))
        try:
            verify(root, state, case, stdout, stderr)
        except AssertionError as exc:
            raise AssertionError((case, stdout[:150], stderr[:180])) from exc
    rss = usage.ru_maxrss / (1024 ** 2 if sys.platform == 'darwin' else 1024)
    return [round(elapsed / 1e6, 3), round(1000 * (usage.ru_utime + usage.ru_stime), 3),
            round(rss, 3)]


def summarize(samples):
    result = {}
    for name, rows in samples.items():
        wall, cpu, rss = zip(*rows)
        p95 = sorted(wall)[math.ceil(.95 * len(wall)) - 1]
        result[name] = dict(wall_ms=statistics.median(wall), p95_ms=p95,
                            cpu_ms=statistics.median(cpu), peak_mib=statistics.median(rss))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, help='native binary, defaults to Python v0.2.0')
    parser.add_argument('--samples', type=int, default=30)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or args.samples < 1:
        parser.error('enable assertions and request at least one sample')
    signal.signal(signal.SIGALRM, timeout)
    samples = {case: [] for case in SCENARIOS}
    with tempfile.TemporaryDirectory(prefix='rxr-measure-') as tmp:
        root = Path(tmp).resolve()
        env, state = fixture(root)
        if args.binary:
            binary = args.binary.resolve()
            core = [str(binary)]
            identity = hashlib.sha256(binary.read_bytes()).hexdigest()
        else:
            core, identity = python_core(root)
        version = subprocess.check_output(core + ['--version'], env=env, cwd=root, text=True).strip()
        for iteration in range(args.samples + WARMUPS):
            for case in SCENARIOS:
                result = sample(core, env, root, state, case)
                if iteration >= WARMUPS:
                    samples[case].append(result)
    report = dict(version=version, identity=identity, os=platform.system(), release=platform.release(),
                  arch=platform.machine(), python=platform.python_version(), warmups=WARMUPS,
                  driver_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  columns=['wall_ms', 'cpu_ms', 'peak_mib'], samples=samples, summary=summarize(samples))
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(version, args.samples, json.dumps(report['summary'], indent=2))


if __name__ == '__main__':
    main()
