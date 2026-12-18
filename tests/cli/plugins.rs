use super::*;
const FAKE_CORE: &str = r###"#!/bin/sh
{ printf '%s\n' "$*"; cat; printf '\n'; } >> "$RXR_TEST_LOG"
"###;
const PI: &str = r###"
const mod = await import(process.argv[2]);
const on = {};
mod.default({ on: (ev, fn) => { on[ev] = fn; } });
if (!on.session_start) { console.log("NO-HANDLERS"); process.exit(0); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ctx = (mode, file, sid) => ({
  mode, sessionManager: { getSessionFile: () => file, getSessionId: () => sid, getCwd: () => "/w" } });
on.session_start({ reason: "startup" }, ctx("print", "/f", "@A@"));
on.session_start({ reason: "startup" }, ctx("tui", undefined, "@A@"));
on.session_start({ reason: "startup" }, ctx("tui", "/f", "@A@"));
await wait(500);
await on.session_shutdown({ reason: "new" }, ctx("tui", "/f", "@A@"));
on.session_start({ reason: "new" }, ctx("tui", "/f", "@B@"));
await wait(500);
await on.session_shutdown({ reason: "quit" }, ctx("tui", "/f", "@B@"));
console.log("DONE");
"###;
const OPENCODE: &str = r###"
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
"###;
const OPENCODE_V2: &str = r###"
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
"###;
const SLOW_CORE: &str = r###"#!/bin/sh
in=$(cat)
printf 'begin %s %s\n' "$3" "$in" >> "$RXR_TEST_LOG"
sleep 0.3
printf 'done %s\n' "$3" >> "$RXR_TEST_LOG"
"###;
const TIMEOUT_CORE: &str = r###"#!/bin/sh
cat >/dev/null
if [ "$3" = start ]; then sleep 0.4; fi
printf '%s\n' "$3" >> "$RXR_TEST_LOG"
"###;
const PI_ODD: &str = r###"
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
"###;
const OPENCODE_ODD: &str = r###"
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
"###;
const OPENCODE_V2_ODD: &str = r###"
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
"###;
const OPENCODE_V2_FALLBACK: &str = r###"
const mod = await import(process.argv[2]);
const d = await mod.default.setup({
  ui: { router: { current: () => ({ type: "session", sessionID: "ses_fb" }) } },
  data: { session: { root: () => { throw new Error("no root"); }, get: () => undefined } },
});
await new Promise((r) => setTimeout(r, 300));
if (typeof d === "function") await d();
console.log("DONE");
"###;
const OPENCODE_V2_ORDER: &str = r###"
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
"###;
const PI_ORDER: &str = r###"
const mod = await import(process.argv[2]);
const on = {};
mod.default({ on: (ev, fn) => { on[ev] = fn; } });
const ctx = (sid) => ({ mode: "tui", sessionManager: { getSessionFile: () => "/f", getSessionId: () => sid, getCwd: () => "/w" } });
on.session_start({}, ctx("@A@"));  // sent at once
on.session_start({}, ctx("@B@"));  // outdated before its turn: skipped
on.session_start({}, ctx("@C@"));  // the newest: sent after the first
await new Promise((r) => setTimeout(r, 100));
await on.session_shutdown({ reason: "quit" }, ctx("@C@"));  // waits for the one in flight
console.log("DONE");
"###;
const OPENCODE_ORDER: &str = r###"
const mod = await import(process.argv[2]);
const disposers = [];
let current = { name: "session", params: { sessionID: "ses_a" } };
await mod.default.tui({ route: { get current() { return current; } }, state: { session: { get: () => ({}) } },
  lifecycle: { onDispose: (fn) => { disposers.push(fn); } } });
await new Promise((r) => setTimeout(r, 100));
for (const d of disposers) await d();  // while the start report runs
console.log("DONE");
"###;
const TIMEOUT_FIRST: &str = r###"
const schedule = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => {
  if (ms !== 3000) return schedule(fn, ms, ...args);
  globalThis.setTimeout = schedule;
  return schedule(fn, 0, ...args);
};
"###;

const PI_SRC: &str = "rxr-pi.ts";
const OC_SRC: &str = "rxr-opencode.ts";

struct Plugin {
    sb: Sandbox,
    node: PathBuf,
    core: PathBuf,
    log: PathBuf,
}

impl Plugin {
    fn new() -> Option<Self> {
        let sb = Sandbox::new();
        let node = executable("node")?;
        let version = sb.command(&node).arg("--version").ok().out;
        let mut parts = version
            .trim_start_matches('v')
            .split('.')
            .map(|s| s.parse::<u32>().unwrap());
        let v = (parts.next().unwrap(), parts.next().unwrap());
        if v < (23, 6) && !((22, 18)..(23, 0)).contains(&v) {
            return None;
        }
        let core = sb.fake("fake-core", FAKE_CORE);
        let log = sb.root.join("log");
        Some(Self {
            sb,
            node,
            core,
            log,
        })
    }

    fn run(&self, src: &str, script: &str, block: &str) {
        let data = read(Path::new(REPO).join("src").join(src));
        let marker = "\"@RXR_CORE@\"";
        contains(&data, marker);
        let ts = self.sb.root.join(src);
        write(&ts, data.replace(marker, &json!(self.core).to_string()));
        let js = self.sb.root.join("harness.mjs");
        write(
            &js,
            script.replace("@A@", A).replace("@B@", B).replace("@C@", C),
        );
        let r = self
            .sb
            .command(&self.node)
            .arg(js)
            .arg(ts)
            .env("RXR_TEST_LOG", &self.log)
            .env("REX_BLOCK", block)
            .ok();
        assert_eq!(r.out.trim(), "DONE", "{}", r.err);
    }

    fn reports(&self, agent: &str, expected: &[(&str, &str, &Path)]) {
        let log = if self.log.exists() {
            read(&self.log)
        } else {
            String::new()
        };
        let mut lines = log.lines();
        for &(action, sid, cwd) in expected {
            assert_eq!(lines.next().unwrap(), format!("hook {agent} {action}"));
            assert_eq!(
                serde_json::from_str::<Value>(lines.next().unwrap()).unwrap(),
                json!({"session_id":sid,"cwd":cwd})
            );
        }
        assert_eq!(lines.next(), None);
    }

    fn ordered(&self, harness: &str) {
        write(&self.core, SLOW_CORE);
        self.run(OC_SRC, harness, BLOCK_A);
        let log = read(&self.log);
        let events: Vec<_> = log
            .lines()
            .map(|l| l.split_whitespace().take(2).collect::<Vec<_>>().join(" "))
            .collect();
        assert_eq!(
            events,
            ["begin start", "done start", "begin end", "done end"]
        );
    }
}

#[test]
fn pi_reports_the_interactive_session() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.run(PI_SRC, PI, BLOCK_A);
    let cwd = Path::new("/w");
    p.reports(
        "pi",
        &[("start", A, cwd), ("start", B, cwd), ("end", B, cwd)],
    );
}

#[test]
fn opencode_reports_the_session_shown() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.run(OC_SRC, OPENCODE, BLOCK_A);
    let cwd = &p.sb.home;
    p.reports(
        "opencode",
        &[
            ("start", "ses_parent", cwd),
            ("start", "ses_other", cwd),
            ("end", "ses_other", cwd),
        ],
    );
}

#[test]
fn opencode_v2_reports_the_session_shown_and_cwd() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.run(OC_SRC, OPENCODE_V2, BLOCK_A);
    let cwd = &p.sb.home;
    p.reports(
        "opencode",
        &[
            ("start", "ses_parent", Path::new("/proj/a")),
            ("start", "ses_other", cwd),
            ("end", "ses_other", cwd),
        ],
    );
}

#[test]
fn opencode_v2_falls_back_when_data_session_missing_or_throws() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.run(OC_SRC, OPENCODE_V2_FALLBACK, BLOCK_A);
    let cwd = &p.sb.home;
    p.reports(
        "opencode",
        &[("start", "ses_fb", cwd), ("end", "ses_fb", cwd)],
    );
}

#[test]
fn nothing_outside_rex() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.run(PI_SRC, &PI.replace("NO-HANDLERS", "DONE"), "");
    p.run(OC_SRC, OPENCODE, "");
    p.run(OC_SRC, OPENCODE_V2, "");
    p.reports("", &[]);
}

#[test]
fn an_api_of_another_shape_never_throws() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.run(PI_SRC, PI_ODD, BLOCK_A);
    p.run(OC_SRC, OPENCODE_ODD, BLOCK_A);
    p.run(OC_SRC, OPENCODE_V2_ODD, BLOCK_A);
    p.reports("", &[]);
}

#[test]
fn pi_reports_one_at_a_time_newest_last() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    write(&p.core, SLOW_CORE);
    p.run(PI_SRC, PI_ORDER, BLOCK_A);
    let data = |sid: &str| json!({"session_id":sid,"cwd":"/w"});
    let (a, c) = (data(A), data(C));
    assert_eq!(
        read(&p.log),
        format!(
            "begin start {a}\ndone start\nbegin start {c}\ndone start\nbegin end {c}\ndone end\n"
        )
    );
}

#[test]
fn opencode_end_waits_for_the_start_in_flight() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.ordered(OPENCODE_ORDER);
}

#[test]
fn timed_out_start_cannot_write_after_end() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    write(&p.core, TIMEOUT_CORE);
    for (src, script, expected) in [
        (PI_SRC, PI_ORDER, "start\nend\n"),
        (OC_SRC, OPENCODE_ORDER, "end\n"),
    ] {
        remove(&p.log);
        p.run(src, &format!("{TIMEOUT_FIRST}{script}"), BLOCK_A);
        assert_eq!(read(&p.log), expected);
    }
}

#[test]
fn opencode_v2_setup_does_not_await_report_and_cleanup_waits() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    p.ordered(OPENCODE_V2_ORDER);
}

#[test]
fn a_missing_rxr_core_never_gets_in_the_way() {
    let Some(p) = Plugin::new() else {
        return missing_tool("Node.js with TypeScript support");
    };
    remove(&p.core);
    p.run(PI_SRC, PI, BLOCK_A);
    p.run(OC_SRC, OPENCODE, BLOCK_A);
    p.run(OC_SRC, OPENCODE_V2, BLOCK_A);
}
