"""Private, immutable attempts to identify a Codex session's pane."""
import contextlib
import hashlib
import json
import os
import re
import tempfile
import time

from rxr_agents import Candidate, Execution, Pane, Pending, Session


def snapshot(rows, shell):
    """Only changes to the execution matter. Banner flags and timestamps can change."""
    keys = [(e['key'], e['state'], str(e['apid']), e['sid']) for e in rows if str(e['spid']) == str(shell)]
    return hashlib.sha256(json.dumps(keys).encode()).hexdigest()


def transition(before, after):
    """Allow another start from the same snapshot only while this write is intact."""
    return hashlib.sha256((before + after).encode()).hexdigest()


def filename(attempt):
    return '%d-%s.json' % (attempt.started, attempt.session.sid)


def publish(state, attempt):
    directory = os.path.join(state, '.pending')
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, filename(attempt))
    rows = []
    for execution, process, digest in attempt.candidates:
        pane = execution.pane
        rows.append(dict(block=pane.block, shell=pane.shell, generation=pane.generation,
                         pid=execution.pid, process=process, snapshot=digest))
    data = dict(cwd=attempt.candidates[0].execution.cwd, candidates=rows)
    fd, tmp = tempfile.mkstemp(dir=directory, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def exists(state, attempt):
    return os.path.isfile(os.path.join(state, '.pending', filename(attempt)))


def discard(state, attempt):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(state, '.pending', filename(attempt)))


def decode_candidate(row, cwd):
    block, shell, generation = row['block'], row['shell'], row['generation']
    pid, process, digest = row['pid'], row['process'], row['snapshot']
    if not re.fullmatch(r'block:[0-9A-Za-z][0-9A-Za-z_-]*', block):
        raise ValueError('invalid block')
    if any(type(p) is not int or not 1 < p < 2**31 for p in (pid, shell)):
        raise ValueError('invalid process')
    if not isinstance(generation, str) or not isinstance(process, str) or not process:
        raise ValueError('invalid identity')
    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('invalid snapshot')
    return Candidate(Execution(Pane(block, shell, generation), pid, cwd), process, digest)


def read_attempt(state, sid, started):
    path = os.path.join(state, '.pending', '%d-%s.json' % (started, sid))
    try:
        with open(path, encoding='utf-8') as stream:
            data = json.load(stream)
        cwd = data['cwd']
        if not isinstance(cwd, str) or not cwd.startswith('/') or re.search(r'[\x00-\x1f\x7f]', cwd):
            return
        candidates = tuple(decode_candidate(row, cwd) for row in data['candidates'])
        if candidates:
            return Pending(Session('codex', sid), started, candidates)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return  # An interrupted or malformed file cannot supply a binding.


def outstanding(state, uuid_pattern, only=None):
    directory = os.path.join(state, '.pending')
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in sorted(names, reverse=True):
        stamp, _, sid = name.removesuffix('.json').partition('-')
        if only and sid != only:
            continue
        if name.endswith('.json') and re.fullmatch(r'[1-9][0-9]{0,19}', stamp) and uuid_pattern.fullmatch(sid):
            attempt = read_attempt(state, sid, int(stamp))
            if attempt:
                yield attempt


def expire(state, age):
    directory = os.path.join(state, '.pending')
    with contextlib.suppress(OSError):
        now = time.time()
        for name in os.listdir(directory):
            path = os.path.join(directory, name)
            limit = 3600 if name.endswith('.tmp') else age
            with contextlib.suppress(OSError):
                if name.endswith(('.tmp', '.json')) and now - os.stat(path).st_mtime > limit:
                    os.unlink(path)
