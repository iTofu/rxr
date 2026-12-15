"""src/rxr-pi.ts and src/rxr-opencode.ts under node, with a fake Pi / opencode API around
them and a fake rxr-core that logs what it is told. Skipped without a node that runs
TypeScript (type stripping, node 22.18+ / 23.6+). Pi (jiti) and opencode (bun) load the
same files their own way: that part is for the live test."""
import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import BLOCK_A, SID_A, SID_B, SID_C, Sandbox, load_install

NODE = shutil.which('node')


def node_runs_ts():
    if not NODE:
        return False
    try:
        out = subprocess.run([NODE, '--version'], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    m = re.match(r'v(\d+)\.(\d+)', out)
    v = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return v >= (23, 6) or (22, 18) <= v < (23, 0)


FAKE_CORE = '''#!/bin/sh
{ printf '%s\\n' "$*"; cat; printf '\\n'; } >> "$RXR_TEST_LOG"
'''

PI = '''
const mod = await import(process.argv[2]);
const on = {};
mod.default({ on: (ev, fn) => { on[ev] = fn; } });
if (!on.session_start) { console.log("NO-HANDLERS"); process.exit(0); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ctx = (mode, file, sid) => ({
  mode, sessionManager: { getSessionFile: () => file, getSessionId: () => sid, getCwd: () => "/w" } });
on.session_start({ reason: "startup" }, ctx("print", "/f", "%(a)s"));
on.session_start({ reason: "startup" }, ctx("tui", undefined, "%(a)s"));
on.session_start({ reason: "startup" }, ctx("tui", "/f", "%(a)s"));
await wait(500);
await on.session_shutdown({ reason: "new" }, ctx("tui", "/f", "%(a)s"));
on.session_start({ reason: "new" }, ctx("tui", "/f", "%(b)s"));
await wait(500);
await on.session_shutdown({ reason: "quit" }, ctx("tui", "/f", "%(b)s"));
console.log("DONE");
''' % {'a': SID_A, 'b': SID_B}

OPENCODE = '''
const mod = await import(process.argv[2]);
const p = mod.default;
if (p.id !== "rxr" || typeof p.tui !== "function" || typeof p.setup !== "function" || "server" in p) {
  throw new Error("not a dual-mode TUI plugin");
}
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let current = { name: "home" };
const sessions = { ses_child: { parentID: "ses_parent" }, ses_parent: {} };
const disposers = [];
const api = {
  route: { get current() { return current; } },
  state: { session: { get: (id) => sessions[id] } },
  lifecycle: { onDispose: (fn) => { disposers.push(fn); return () => {}; } },
};
await p.tui(api);
await wait(1400);
current = { name: "session", params: { sessionID: "ses_child" } };
await wait(1400);
current = { name: "session", params: { sessionID: "ses_parent" } };
await wait(1400);
current = { name: "session", params: { sessionID: "ses_other" } };
await wait(1400);
for (const d of disposers) await d();
console.log("DONE");
'''

OPENCODE_V2 = '''
const mod = await import(process.argv[2]);
const p = mod.default;
if (p.id !== "rxr" || typeof p.setup !== "function" || "server" in p) throw new Error("not a v2 TUI plugin");
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let current = { type: "home" };
const roots = { ses_child: "ses_parent", ses_parent: "ses_parent", ses_other: "ses_other" };
const sessions = { ses_parent: { location: { directory: "/proj/a" } } }; // ses_other absent -> process.cwd()
const dispose = await p.setup({
  ui: { router: { current: () => current } },
  data: { session: { root: (id) => roots[id] ?? id, get: (id) => sessions[id] } },
});
await wait(1400);
current = { type: "session", sessionID: "ses_child" };
await wait(1400);
current = { type: "session", sessionID: "ses_parent" };
await wait(1400);
current = { type: "session", sessionID: "ses_other" };
await wait(1400);
if (typeof dispose === "function") await dispose();
console.log("DONE");
'''

# logs when each report begins and ends: reports must never overlap
SLOW_CORE = '''#!/bin/sh
in=$(cat)
printf 'begin %s %s\\n' "$3" "$in" >> "$RXR_TEST_LOG"
sleep 0.3
printf 'done %s\\n' "$3" >> "$RXR_TEST_LOG"
'''

TIMEOUT_CORE = '''#!/bin/sh
cat >/dev/null
if [ "$3" = start ]; then sleep 0.4; fi
printf '%s\\n' "$3" >> "$RXR_TEST_LOG"
'''

# Pi's and opencode's APIs of another shape: nothing may throw, nothing is reported
PI_ODD = '''
const mod = await import(process.argv[2]);
mod.default({});  // no pi.on
mod.default({ on: () => { throw new Error("changed"); } });
const on = {};
mod.default({ on: (ev, fn) => { on[ev] = fn; } });
on.session_start({}, {});  // no sessionManager
on.session_start({}, { mode: "tui", sessionManager: {} });
on.session_start({}, { mode: "tui", sessionManager: { getSessionFile: () => { throw new Error("x"); } } });
on.session_start({}, { mode: "tui", sessionManager: { getSessionFile: () => "/f", getSessionId: () => 42, getCwd: () => "/w" } });
await on.session_shutdown(undefined, undefined);
await on.session_shutdown({ reason: "quit" }, {});
await new Promise((r) => setTimeout(r, 300));
console.log("DONE");
'''

OPENCODE_ODD = '''
const mod = await import(process.argv[2]);
const p = mod.default;
const realSetInterval = globalThis.setInterval;
let timers = 0;
globalThis.setInterval = (...a) => { timers++; return realSetInterval(...a); };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
await p.tui({});  // no lifecycle: never starts looking
await p.tui({ route: { current: { name: "session", params: { sessionID: "ses_x" } } } });
await p.tui({ lifecycle: {}, route: { current: { name: "session", params: { sessionID: "ses_x" } } } });
if (timers !== 0) throw new Error("started looking without a way to stop");
const disposers = [];
const lifecycle = { onDispose: (fn) => { disposers.push(fn); } };
await p.tui({ lifecycle });  // no route, no state
await p.tui({ lifecycle, route: { get current() { throw new Error("changed"); } } });
await p.tui({ lifecycle, route: { current: { name: "session", params: { sessionID: "ses_y" } } } });  // no state
await wait(1500);  // the timers run: none may throw
for (const d of disposers) await d();
console.log("DONE");
'''

OPENCODE_V2_ODD = '''
const mod = await import(process.argv[2]);
const p = mod.default;
const realSetInterval = globalThis.setInterval;
let timers = 0;
globalThis.setInterval = (...a) => { timers++; return realSetInterval(...a); };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
await p.setup(undefined);
await p.setup({});
await p.setup({ ui: {} });
await p.setup({ ui: { router: {} } });
if (timers !== 0) throw new Error("started looking without a router");
const disposers = [];
for (const ctx of [
  { ui: { router: { current: () => { throw new Error("changed"); } } } },
  { ui: { router: { current: () => ({ type: "session", sessionID: 42 }) } } },
]) {
  const d = await p.setup(ctx);
  if (typeof d === "function") disposers.push(d);
}
await wait(1500);
for (const d of disposers) await d();
console.log("DONE");
'''

OPENCODE_V2_FALLBACK = '''
const mod = await import(process.argv[2]);
const d = await mod.default.setup({
  ui: { router: { current: () => ({ type: "session", sessionID: "ses_fb" }) } },
  data: { session: { root: () => { throw new Error("no root"); }, get: () => undefined } },
});
await new Promise((r) => setTimeout(r, 300));
if (typeof d === "function") await d();
console.log("DONE");
'''

OPENCODE_V2_ORDER = '''
const mod = await import(process.argv[2]);
const t0 = Date.now();
const d = await mod.default.setup({
  ui: { router: { current: () => ({ type: "session", sessionID: "ses_a" }) } },
  data: { session: { root: (id) => id, get: () => ({ location: { directory: "/proj/v2" } }) } },
});
const elapsed = Date.now() - t0;
if (elapsed >= 200) throw new Error("setup awaited report: " + elapsed + "ms");
await new Promise((r) => setTimeout(r, 100));
if (typeof d === "function") await d();  // while the start report runs
console.log("DONE");
'''

PI_ORDER = '''
const mod = await import(process.argv[2]);
const on = {};
mod.default({ on: (ev, fn) => { on[ev] = fn; } });
const ctx = (sid) => ({ mode: "tui", sessionManager: { getSessionFile: () => "/f", getSessionId: () => sid, getCwd: () => "/w" } });
on.session_start({}, ctx("%(a)s"));  // sent at once
on.session_start({}, ctx("%(b)s"));  // outdated before its turn: skipped
on.session_start({}, ctx("%(c)s"));  // the newest: sent after the first
await new Promise((r) => setTimeout(r, 100));
await on.session_shutdown({ reason: "quit" }, ctx("%(c)s"));  // waits for the one in flight
console.log("DONE");
''' % {'a': SID_A, 'b': SID_B, 'c': SID_C}

OPENCODE_ORDER = '''
const mod = await import(process.argv[2]);
const disposers = [];
let current = { name: "session", params: { sessionID: "ses_a" } };
await mod.default.tui({ route: { get current() { return current; } }, state: { session: { get: () => ({}) } },
  lifecycle: { onDispose: (fn) => { disposers.push(fn); } } });
await new Promise((r) => setTimeout(r, 100));
for (const d of disposers) await d();  // while the start report runs
console.log("DONE");
'''


@unittest.skipUnless(node_runs_ts(), 'needs a node that runs TypeScript')
class Plugins(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()
        self.log = os.path.join(self.sb.root, 'log')
        self.core = self.sb.fake('fake-core', FAKE_CORE)

    def tearDown(self):
        self.sb.cleanup()

    def run_with(self, src, harness, core=None, block=BLOCK_A):
        with open(os.path.join(load_install().SRC, src), 'rb') as f:
            data = f.read()
        self.assertIn(load_install().CORE_PATH, data)
        ts = os.path.join(self.sb.root, src)
        with open(ts, 'wb') as f:
            f.write(data.replace(load_install().CORE_PATH, json.dumps(core or self.core).encode()))
        js = os.path.join(self.sb.root, 'harness.mjs')
        with open(js, 'w') as f:
            f.write(harness)
        env = {'RXR_TEST_LOG': self.log, 'REX_BLOCK': block}
        rc, out, err = self.sb.run([NODE, js, ts], block=None, env=env)
        self.assertEqual((rc, out.strip()), (0, 'DONE'), err)

    def reports(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            parts = f.read().split('\n')
        return [(parts[i], json.loads(parts[i + 1])) for i in range(0, len(parts) - 1, 2) if parts[i]]

    def test_pi_reports_the_interactive_session(self):
        self.run_with('rxr-pi.ts', PI)
        self.assertEqual(self.reports(), [
            ('hook pi start', {'session_id': SID_A, 'cwd': '/w'}),
            ('hook pi start', {'session_id': SID_B, 'cwd': '/w'}),
            ('hook pi end', {'session_id': SID_B, 'cwd': '/w'})])

    def test_opencode_reports_the_session_shown(self):
        self.run_with('rxr-opencode.ts', OPENCODE)
        cwd = self.sb.home  # the harness runs there: the TUI's directory
        self.assertEqual(self.reports(), [
            ('hook opencode start', {'session_id': 'ses_parent', 'cwd': cwd}),
            ('hook opencode start', {'session_id': 'ses_other', 'cwd': cwd}),
            ('hook opencode end', {'session_id': 'ses_other', 'cwd': cwd})])

    def test_opencode_v2_reports_the_session_shown_and_cwd(self):
        self.run_with('rxr-opencode.ts', OPENCODE_V2)
        cwd = self.sb.home  # ses_other has get() -> undefined, falls back to process.cwd()
        self.assertEqual(self.reports(), [
            ('hook opencode start', {'session_id': 'ses_parent', 'cwd': '/proj/a'}),
            ('hook opencode start', {'session_id': 'ses_other', 'cwd': cwd}),
            ('hook opencode end', {'session_id': 'ses_other', 'cwd': cwd})])

    def test_opencode_v2_falls_back_when_data_session_missing_or_throws(self):
        self.run_with('rxr-opencode.ts', OPENCODE_V2_FALLBACK)
        cwd = self.sb.home
        self.assertEqual(self.reports(), [
            ('hook opencode start', {'session_id': 'ses_fb', 'cwd': cwd}),
            ('hook opencode end', {'session_id': 'ses_fb', 'cwd': cwd})])

    def test_nothing_outside_rex(self):
        self.run_with('rxr-pi.ts', PI.replace('console.log("NO-HANDLERS")', 'console.log("DONE")'), block='')
        self.run_with('rxr-opencode.ts', OPENCODE, block='')
        self.run_with('rxr-opencode.ts', OPENCODE_V2, block='')
        self.assertEqual(self.reports(), [])

    def lines(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def test_an_api_of_another_shape_never_throws(self):
        self.run_with('rxr-pi.ts', PI_ODD)
        self.run_with('rxr-opencode.ts', OPENCODE_ODD)
        self.run_with('rxr-opencode.ts', OPENCODE_V2_ODD)
        self.assertEqual(self.reports(), [])

    def test_pi_reports_one_at_a_time_newest_last(self):
        self.run_with('rxr-pi.ts', PI_ORDER, core=self.sb.fake('slow-core', SLOW_CORE))
        a, c = (json.dumps({'session_id': x, 'cwd': '/w'}, separators=(',', ':')) for x in (SID_A, SID_C))
        self.assertEqual(self.lines(), ['begin start ' + a, 'done start', 'begin start ' + c, 'done start',
                                        'begin end ' + c, 'done end'])

    def test_opencode_end_waits_for_the_start_in_flight(self):
        self.run_with('rxr-opencode.ts', OPENCODE_ORDER, core=self.sb.fake('slow-core', SLOW_CORE))
        self.assertEqual([x.split(' ', 2)[:2] for x in self.lines()],
                         [['begin', 'start'], ['done', 'start'], ['begin', 'end'], ['done', 'end']])

    def test_timed_out_start_cannot_write_after_end(self):
        timeout_first = '''
const schedule = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => {
  if (ms !== 3000) return schedule(fn, ms, ...args);
  globalThis.setTimeout = schedule;
  return schedule(fn, 0, ...args);
};
'''
        core = self.sb.fake('timeout-core', TIMEOUT_CORE)
        for src, harness, expected in [('rxr-pi.ts', PI_ORDER, ['start', 'end']),
                                       ('rxr-opencode.ts', OPENCODE_ORDER, ['end'])]:
            with self.subTest(src):
                self.log = os.path.join(self.sb.root, src + '.log')
                self.run_with(src, timeout_first + harness, core=core)
                self.assertEqual(self.lines(), expected)

    def test_opencode_v2_setup_does_not_await_report_and_cleanup_waits(self):
        self.run_with('rxr-opencode.ts', OPENCODE_V2_ORDER, core=self.sb.fake('slow-core', SLOW_CORE))
        self.assertEqual([x.split(' ', 2)[:2] for x in self.lines()],
                         [['begin', 'start'], ['done', 'start'], ['begin', 'end'], ['done', 'end']])

    def test_a_missing_rxr_core_never_gets_in_the_way(self):
        gone = os.path.join(self.sb.root, 'no-such-core')
        self.run_with('rxr-pi.ts', PI, core=gone)
        self.run_with('rxr-opencode.ts', OPENCODE, core=gone)
        self.run_with('rxr-opencode.ts', OPENCODE_V2, core=gone)


if __name__ == '__main__':
    unittest.main()
