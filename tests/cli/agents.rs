use super::*;
const OC_B: &str = "ses_fedcba987654ZYXWVUTSRQPONM";
const OC_C: &str = "ses_112233445566aabbccddeeffGG";
const PKG: &str = "/Users/u/.copilot/pkg/1.0.117/copilot";
const COPILOT: &str = "/opt/homebrew/bin/copilot";
const HOOK: &str = "/bin/bash -c /Users/u/.local/share/rxr/rxr-core hook copilot start";
const PI: &str = "/opt/homebrew/Cellar/pi-coding-agent/1.6.0/libexec/bin/pi";
const TTY: &str = "ttys001";
// PID, parent, executable, terminal, command line
type Proc<'a> = (u32, u32, &'a str, &'a str, &'a str);
const SHELL: Proc = (777, 1, "/bin/zsh", TTY, "/bin/zsh");
const LOGIN: [Proc; 2] = [
    (777, 700, "/bin/zsh", TTY, "-zsh"),
    (700, 1, "/usr/bin/login", TTY, "login -pf u"),
];
const PI_CHAIN: [Proc; 2] = [(50, 777, PI, TTY, PI), SHELL];

fn sandbox() -> Sandbox {
    let sb = Sandbox::new();
    for tool in ["ps", "lsof"] {
        sb.fake(tool, "#!/bin/sh\nexit 1\n");
    }
    sb
}

fn payload(sid: &str) -> Value {
    json!({"session_id":sid,"cwd":"/w"})
}

fn probes(sb: &Sandbox, table: &[Proc]) {
    let parent = table.first().map_or(1, |p| p.0);
    write(sb.home.join("ps-calls"), "");
    let mut script = format!(
        r#"#!/bin/sh
[ "$1" = -o ] && [ "$3" = -p ] || exit 2
if [ ! -s "$HOME/ps-calls" ] && [ "$4" = "{}" ] && [ "$2" = ppid=,comm= ]; then
 echo "{parent} /bin/sh"
 echo parent > "$HOME/ps-calls"
 exit 0
fi
echo "$4 $2" >> "$HOME/ps-calls"
case "$4:$2" in
"#,
        process::id()
    );
    for (pid, ppid, path, tty, argv) in table {
        for (col, val) in [
            ("ppid=,comm=", format!("{ppid} {path}")),
            ("args=", argv.to_string()),
            ("tty=,args=", format!("{tty} {argv}")),
        ] {
            script += &format!(
                " {pid}:{col}) printf '%s\\n' '{}' ;;\n",
                val.replace('\'', "'\\''")
            );
        }
    }
    sb.fake("ps", script + " *) exit 1 ;;\nesac\n");
}

fn calls(sb: &Sandbox, col: &str) -> Vec<u32> {
    read(sb.home.join("ps-calls"))
        .lines()
        .filter_map(|l| l.strip_suffix(&format!(" {col}")))
        .map(|pid| pid.parse().unwrap())
        .collect()
}

fn hook(sb: &Sandbox, agent: &str, event: &str, data: Value, table: &[Proc]) {
    probes(sb, table);
    let r = sb
        .core(&["hook", agent, event])
        .feed(&data.to_string())
        .check(0);
    assert_eq!(r.out, if agent == "agy" { "{}\n" } else { "" });
    assert_eq!(r.err, "");
}

fn start(sb: &Sandbox, agent: &str, sid: &str, table: &[Proc]) {
    hook(sb, agent, "start", payload(sid), table);
}

fn launcher(sb: &Sandbox, sid: &str, extra: &[Proc]) {
    let args = format!("{PKG} --model gpt-5");
    let chain = [
        (31, 11, "/bin/bash", TTY, HOOK),
        (11, 12, PKG, TTY, &args),
        (
            12,
            777,
            "/opt/homebrew/Caskroom/copilot-cli/1.0.114/copilot",
            TTY,
            "copilot --model gpt-5",
        ),
    ];
    start(sb, "copilot", sid, &[extra, &chain, &LOGIN].concat());
}

fn report_copilot(sb: &Sandbox, data: Value, args: &str, tty: &str) {
    hook(
        sb,
        "copilot",
        "start",
        data,
        &[
            (10, 12, "/bin/bash", tty, "/bin/bash"),
            (12, 777, COPILOT, tty, args),
            SHELL,
        ],
    );
}

fn only(sb: &Sandbox) -> Vec<String> {
    let mut rows = sb.rows();
    assert_eq!(rows.len(), 1);
    rows.pop().unwrap()
}

#[test]
fn a_launcher_and_its_child_are_one_agent() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "copilot",
        state = "run",
        spid = 777,
        cmd = "copilot --model gpt-5"
    )]);
    launcher(&sb, A, &[]);
    let r = only(&sb);
    assert_eq!(r[0], "777.1");
    assert_eq!(r[6..9], [A, "777", "12"]);
}

#[test]
fn a_batch_run_the_tui_starts_is_not_the_tui() {
    let sb = sandbox();
    let batch = format!("{PKG} -p \"summarize the diff\" --allow-all-tools");
    for extra in [
        vec![
            (30, 20, "/bin/bash", TTY, HOOK),
            (20, 11, PKG, TTY, batch.as_str()),
        ],
        vec![
            (30, 21, "/bin/bash", TTY, HOOK),
            (21, 20, PKG, TTY, &batch),
            (20, 11, COPILOT, TTY, "copilot -p \"x\" --allow-all-tools"),
        ],
        vec![(30, 20, "/bin/bash", "??", HOOK), (20, 11, PKG, "??", PKG)],
    ] {
        sb.records(&[row!(
            "777.1",
            T1,
            kind = "copilot",
            sid = A,
            state = "run",
            spid = 777,
            apid = 12,
            cmd = "copilot --model gpt-5"
        )]);
        launcher(&sb, B, &extra);
        assert_eq!(only(&sb)[6..9], [A, "777", "12"]);
        launcher(&sb, B, &[]);
        assert_eq!(only(&sb)[6..9], [B, "777", "12"]);
    }
}

#[test]
fn an_npm_wrapper_and_its_binary_are_one_agent() {
    let sb = sandbox();
    let bin =
        "/usr/local/lib/node_modules/opencode-ai/node_modules/opencode-darwin-arm64/bin/opencode";
    start(
        &sb,
        "opencode",
        OC,
        &[
            (20, 21, bin, TTY, bin),
            (
                21,
                777,
                "/opt/homebrew/bin/node",
                TTY,
                "node /usr/local/lib/node_modules/opencode-ai/bin/opencode",
            ),
            LOGIN[0],
            LOGIN[1],
        ],
    );
    assert_eq!(only(&sb)[5..9], ["opencode", OC, "777", "21"]);
}

#[test]
fn claude_in_claude_is_nested() {
    let sb = sandbox();
    let v = "/Users/u/.local/share/claude/versions/2.1.170";
    write_json(
        sb.home.join(".claude/sessions/51.json"),
        json!({"sessionId":B,"kind":"interactive","entrypoint":"cli","cwd":"/w"}),
    );
    start(
        &sb,
        "claude",
        B,
        &[
            (52, 51, "/bin/sh", TTY, "sh -c rxr-core hook claude start"),
            (51, 50, v, TTY, "claude -p hi"),
            (50, 777, v, TTY, "claude"),
            LOGIN[0],
            LOGIN[1],
        ],
    );
    assert!(!sb.path(BLOCK_A).exists());
}

#[test]
fn ancestors_is_a_plain_walk() {
    let sb = sandbox();
    launcher(&sb, A, &[(40, 31, "/bin/zsh", TTY, "zsh")]);
    assert_eq!(calls(&sb, "ppid=,comm="), [40, 31, 11, 12, 777, 700]);
    assert_eq!(calls(&sb, "tty=,args="), [11, 12]);
}

#[test]
fn macos_node_with_a_path_reads_argv() {
    let sb = sandbox();
    let node = "/opt/homebrew/opt/node/bin/node";
    start(
        &sb,
        "pi",
        A,
        &[
            (5, 777, node, TTY, &format!("{node} {PI}")),
            LOGIN[0],
            LOGIN[1],
        ],
    );
    assert_eq!(calls(&sb, "args="), [5]);
    assert_eq!(only(&sb)[5..9], ["pi", A, "777", "5"]);
}

#[test]
fn start_tags_the_shell_row() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "copilot",
        state = "run",
        spid = 777,
        cmd = "copilot"
    )]);
    report_copilot(&sb, payload(A), COPILOT, TTY);
    let r = only(&sb);
    assert_eq!(r[0], "777.1");
    assert_eq!(r[5..10], ["copilot", A, "777", "12", "/w"]);
}

#[test]
fn non_interactive_runs_are_not_recorded() {
    let sb = sandbox();
    for args in [
        "copilot -p hi --allow-all-tools",
        "copilot --prompt=hi",
        "copilot --acp",
        "copilot workflow run x",
        "copilot",
        "node /usr/local/bin/copilot -p x",
    ] {
        report_copilot(
            &sb,
            payload(A),
            args,
            if args == "copilot" { "??" } else { TTY },
        );
        assert!(!sb.path(BLOCK_A).exists(), "{args}");
    }
    report_copilot(&sb, payload(A), "copilot -i \"fix -- -p\" --model x", TTY);
    assert_eq!(sb.rows().len(), 1);
}

#[test]
fn argv_is_read_from_the_agent_not_its_child() {
    let sb = sandbox();
    report_copilot(&sb, json!({"session_id":A}), COPILOT, TTY);
    assert_eq!(calls(&sb, "tty=,args="), [12]);
}

#[test]
fn subagent_and_odd_ids_are_ignored() {
    let sb = sandbox();
    for data in [
        json!({"session_id":A,"agent_id":"x"}),
        json!({"session_id":"../../etc"}),
        json!({"sessionId":A}),
    ] {
        report_copilot(&sb, data, COPILOT, TTY);
        assert!(!sb.path(BLOCK_A).exists());
    }
}

#[test]
fn a_new_session_in_the_same_process_moves_the_row() {
    let sb = sandbox();
    report_copilot(&sb, payload(A), COPILOT, TTY);
    hook(
        &sb,
        "copilot",
        "end",
        json!({"session_id":A,"reason":"clear"}),
        &[],
    );
    let row = only(&sb);
    assert_eq!(row[3], "unk");
    assert_eq!(row[6], A);
    report_copilot(&sb, payload(B), COPILOT, TTY);
    assert_eq!(only(&sb)[3..7], ["run", "-", "copilot", B]);
}

#[test]
fn end_needs_no_process_tree() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "copilot",
        sid = A,
        state = "run",
        spid = 777,
        apid = 12
    )]);
    hook(&sb, "copilot", "end", json!({"session_id":A}), &[]);
    let r = only(&sb);
    assert_eq!(r[3], "run");
    assert!(r[2].parse::<u64>().unwrap() > T1);
}

#[test]
fn start_and_session_change() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "cmd",
        state = "run",
        spid = 777,
        cmd = "pi"
    )]);
    start(&sb, "pi", A, &PI_CHAIN);
    assert_eq!(only(&sb)[5..9], ["pi", A, "777", "50"]);
    start(&sb, "pi", B, &PI_CHAIN);
    let r = only(&sb);
    assert_eq!(r[0], "777.1");
    assert_eq!(r[6], B);
}

#[test]
fn a_pi_that_never_reports_stays_a_command() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "cmd",
        state = "run",
        spid = 777,
        cmd = "pi"
    )]);
    hook(&sb, "claude", "start", json!({"session_id":A}), &PI_CHAIN);
    assert_eq!(only(&sb)[5..7], ["cmd", "-"]);
}

#[test]
fn no_pi_in_the_tree_records_nothing() {
    let sb = sandbox();
    start(
        &sb,
        "pi",
        A,
        &[
            (60, 777, "/usr/bin/python3", TTY, "/usr/bin/python3"),
            SHELL,
        ],
    );
    assert!(!sb.path(BLOCK_A).exists());
}

#[test]
fn nested_in_another_agent_records_nothing() {
    let sb = sandbox();
    start(
        &sb,
        "pi",
        A,
        &[
            (50, 70, PI, TTY, PI),
            (70, 777, "/x/claude", TTY, "/x/claude"),
            SHELL,
        ],
    );
    assert!(!sb.path(BLOCK_A).exists());
}

#[test]
fn end_after_pi_is_gone() {
    let sb = sandbox();
    start(&sb, "pi", A, &PI_CHAIN);
    hook(&sb, "pi", "end", payload(A), &[]);
    assert_eq!(only(&sb)[3..5], ["unk", "r:-"]);
}

#[test]
fn outside_rex_or_inside_tmux() {
    let sb = sandbox();
    for (key, value) in [
        ("TMUX", "/tmp/tmux-1/default,1,0"),
        ("STY", "screen"),
        ("REX_BLOCK", ""),
    ] {
        probes(&sb, &PI_CHAIN);
        sb.core(&["hook", "pi", "start"])
            .env(key, value)
            .feed(&payload(A).to_string())
            .quiet();
        assert!(!sb.path(BLOCK_A).exists());
    }
}

#[test]
fn start_records_its_id() {
    let sb = sandbox();
    start(&sb, "opencode", OC, &OC_CHAIN);
    let r = only(&sb);
    assert_eq!(r[5..10], ["opencode", OC, "777", "80", "/w"]);
    assert_eq!(r[12], "opencode");
    assert!(sb.state.join(".seen-opencode").exists());
}

#[test]
fn hot_reload_shell_owned_and_non_shell_owned() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "opencode",
        state = "run",
        spid = 777,
        cmd = "opencode"
    )]);
    for id in [OC, OC_B] {
        for event in ["start", "end", "start"] {
            hook(&sb, "opencode", event, payload(id), &OC_CHAIN);
        }
        let r = only(&sb);
        if id == OC {
            assert_eq!(r[0], "777.1");
        }
        assert_eq!(r[3], "run");
        assert_eq!(r[6], id);
        assert_eq!(r[11], "-");
        remove(sb.path(BLOCK_A));
    }
}

#[test]
fn a_turn_of_a_shell_row_writes_nothing() {
    let sb = sandbox();
    write(
        sb.home
            .join(format!(".gemini/antigravity-cli/presence/{B}.lock")),
        "",
    );
    let chain = [(80, 777, "/opt/bin/agy", TTY, "/opt/bin/agy"), SHELL];
    let report = |event: &str| {
        hook(
            &sb,
            "agy",
            event,
            json!({"conversationId":B,"workspacePaths":["/w"]}),
            &chain,
        )
    };
    sb.records(&[row!("777.1", T1, state = "run", spid = 777, cmd = "agy")]);
    report("start");
    let r = only(&sb);
    assert_eq!(r[0], "777.1");
    assert_eq!(r[3], "run");
    assert_eq!(r[5..10], ["agy", B, "777", "80", "/w"]);
    let before = sb.history();
    let original = File::open(sb.path(BLOCK_A)).unwrap();
    report("turn");
    assert_eq!(
        original.metadata().unwrap().ino(),
        sb.path(BLOCK_A).metadata().unwrap().ino()
    );
    assert_eq!(sb.history(), before);
}

const OPENCODE: &str = "/opt/homebrew/Cellar/opencode/1.19.6/bin/opencode";
const OC_CHAIN: [Proc; 2] = [(80, 777, OPENCODE, TTY, OPENCODE), SHELL];

fn oc_dir(sb: &Sandbox) -> PathBuf {
    sb.data.with_file_name("opencode")
}

fn database(path: PathBuf, legacy: Option<&[&str]>, v2: Option<&[&str]>) {
    mkdir(path.parent().unwrap());
    let db = rusqlite::Connection::open(path).unwrap();
    if legacy.is_none() && v2.is_none() {
        db.execute("create table other (x)", []).unwrap();
    }
    for (table, entries) in [("session", legacy), ("session_v2", v2)] {
        let Some(ids) = entries else { continue };
        db.execute(
            &format!("create table {table} (id text primary key, title text)"),
            [],
        )
        .unwrap();
        for id in ids {
            db.execute(
                &format!("insert into {table} values (?, 'secret title')"),
                [id],
            )
            .unwrap();
        }
    }
}

fn lookup_env(sb: &Sandbox, agent: &str, id: &str, expected: bool, env: &[(&str, &str)]) {
    let r = sb
        .core(&["resume", id])
        .env_remove("REX_BLOCK")
        .envs(env.iter().copied())
        .run();
    if expected {
        assert_eq!(r.check(0).out.split('\t').nth(2).unwrap(), agent);
    } else {
        let r = r.check(1);
        assert_eq!(r.out, "");
        contains(&r.err, &format!("session {id} not found"));
    }
}

fn lookup(sb: &Sandbox, agent: &str, id: &str, expected: bool) {
    lookup_env(sb, agent, id, expected, &[]);
}

fn store(sb: &Sandbox, kind: &str, sid: &str) {
    match kind {
        "claude" => sb.transcript(sid),
        "agy" => write(
            sb.home
                .join(format!(".gemini/antigravity-cli/conversations/{sid}.db")),
            "",
        ),
        "copilot" => mkdir(sb.home.join(".copilot/session-state").join(sid)),
        "pi" => write(
            sb.home.join(format!(
                ".pi/agent/sessions/--w--/2026-11-28T10-00-00-000Z_{sid}.jsonl"
            )),
            "",
        ),
        "opencode" => database(oc_dir(sb).join("opencode.db"), Some(&[sid]), None),
        _ => panic!("unexpected agent {kind}"),
    }
}

fn cases() -> [(&'static str, &'static str, &'static str, String); 3] {
    [
        ("copilot", A, "Copilot CLI", format!("copilot --resume={A}")),
        ("pi", B, "Pi", format!("pi --session {B}")),
        ("opencode", OC, "opencode", format!("opencode -s {OC}")),
    ]
}

fn displayed(sb: &Sandbox, cmd: &str) -> String {
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "codex",
        sid = B,
        state = "run",
        cmd = cmd
    )]);
    let err = sb.core(&["boot"]).ok().err;
    let mut lines = err
        .lines()
        .filter_map(|l| l.trim_start().strip_prefix("command "));
    let text = lines.next().unwrap().trim_start();
    assert!(lines.next().is_none());
    text.into()
}

#[test]
fn claude_config_path_is_literal() {
    let sb = sandbox();
    let cfg = sb.root.join("Claude [work]");
    write(
        cfg.join(format!("projects/-old/{A}.jsonl")),
        json!({"type":"relocated","relocatedCwd":sb.root}).to_string() + "\n",
    );
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "claude",
        sid = A,
        state = "run"
    )]);
    contains(
        &sb.core(&["boot"]).env("CLAUDE_CONFIG_DIR", &cfg).ok().out,
        &format!("Z\trxr resume {A}"),
    );
    assert_eq!(
        sb.core(&["resume", A])
            .env("CLAUDE_CONFIG_DIR", cfg)
            .ok()
            .out
            .split('\t')
            .nth(1)
            .unwrap(),
        sb.root.to_str().unwrap()
    );
}

#[test]
fn copilot() {
    let sb = sandbox();
    lookup(&sb, "copilot", A, false);
    store(&sb, "copilot", A);
    lookup(&sb, "copilot", A, true);
    lookup_env(
        &sb,
        "copilot",
        A,
        false,
        &[(
            "COPILOT_HOME",
            sb.home.join("copilot [work]").to_str().unwrap(),
        )],
    );
    lookup_env(&sb, "copilot", A, true, &[("COPILOT_HOME", "relative")]);
}

#[test]
fn pi_default_layout() {
    let sb = sandbox();
    lookup(&sb, "pi", A, false);
    write(
        sb.home.join(format!(
            ".pi/agent/sessions/--Users-x-proj--/2026-11-28T10-00-00-000Z_{A}.jsonl"
        )),
        "",
    );
    lookup(&sb, "pi", A, true);
    lookup(&sb, "pi", B, false);
}

#[test]
fn pi_session_dir_from_env_or_settings() {
    let sb = sandbox();
    let flat = sb.home.join("flat [work]");
    write(flat.join(format!("2026-11-28T10-00-00-000Z_{A}.jsonl")), "");
    lookup_env(
        &sb,
        "pi",
        A,
        true,
        &[("PI_CODING_AGENT_SESSION_DIR", flat.to_str().unwrap())],
    );
    lookup(&sb, "pi", A, false);
    write_json(
        sb.home.join(".pi/agent/settings.json"),
        json!({"sessionDir":flat,"apiKey":"x"}),
    );
    lookup(&sb, "pi", A, true);
    write_json(
        sb.home.join("other/settings.json"),
        json!({"sessionDir":"~/flat [work]"}),
    );
    lookup_env(&sb, "pi", A, true, &[("PI_CODING_AGENT_DIR", "~/other")]);
}

#[test]
fn codex_rollout_archive_and_writer_lock() {
    let sb = sandbox();
    for name in [
        format!("sessions/2026/12/18/rollout-test-{A}.jsonl"),
        format!("archived_sessions/rollout-test-{A}.jsonl"),
        format!("thread-writer-locks/{A}.lock"),
    ] {
        let p = sb.home.join(".codex").join(name);
        write(&p, "");
        lookup(&sb, "codex", A, true);
        lookup(&sb, "codex", B, false);
        remove(p);
        lookup(&sb, "codex", A, false);
    }
}

#[test]
fn opencode() {
    let sb = sandbox();
    lookup(&sb, "opencode", OC, false);
    store(&sb, "opencode", OC);
    lookup(&sb, "opencode", OC, true);
    lookup(&sb, "opencode", OC_B, false);
    database(oc_dir(&sb).join("opencode-local.db"), Some(&[OC_B]), None);
    lookup(&sb, "opencode", OC_B, true);
}

#[test]
fn opencode_v2_and_mixed_databases() {
    let sb = sandbox();
    let dir = oc_dir(&sb);
    database(dir.join("opencode.db"), Some(&[OC]), Some(&[OC_B]));
    lookup(&sb, "opencode", OC, false);
    lookup(&sb, "opencode", OC_B, true);
    database(dir.join("opencode-beta.db"), None, Some(&[OC_C]));
    lookup(&sb, "opencode", OC_C, true);
    database(dir.join("opencode-legacy.db"), Some(&[OC]), None);
    lookup(&sb, "opencode", OC, true);
}

#[test]
fn opencode_unreadable_is_unknown() {
    let sb = sandbox();
    let dir = oc_dir(&sb);
    database(dir.join("opencode.db"), None, None);
    lookup(&sb, "opencode", OC, false);
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "opencode",
        sid = OC,
        state = "run"
    )]);
    contains(&sb.core(&["boot"]).ok().out, &format!("Z\trxr resume {OC}"));
    database(dir.join("opencode-local.db"), Some(&[OC_B]), None);
    sb.core(&["boot"]).run().quiet();
}

#[test]
fn opencode_db_env() {
    let sb = sandbox();
    let other = sb.root.join("o [work]/my ?#%.db");
    database(other.clone(), Some(&[OC]), None);
    let dir = oc_dir(&sb);
    database(dir.join("opencode.db"), Some(&[]), None);
    lookup_env(
        &sb,
        "opencode",
        OC,
        true,
        &[("OPENCODE_DB", other.to_str().unwrap())],
    );
    database(dir.join("rel.db"), Some(&[OC_B]), None);
    lookup_env(&sb, "opencode", OC_B, true, &[("OPENCODE_DB", "rel.db")]);
    lookup_env(
        &sb,
        "opencode",
        OC_B,
        false,
        &[("OPENCODE_DB", "missing.db")],
    );
    assert!(!dir.join("missing.db").exists());
}

#[test]
fn opencode_memory_db_does_not_offer_a_disk_session() {
    let sb = sandbox();
    store(&sb, "opencode", OC);
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "opencode",
        sid = OC,
        state = "run"
    )]);
    sb.core(&["boot"])
        .env("OPENCODE_DB", ":memory:")
        .run()
        .quiet();
}

#[test]
fn opencode_query_is_read_only_and_exact() {
    let sb = sandbox();
    let dir = oc_dir(&sb);
    let db = dir.join("opencode.db");
    database(db.clone(), Some(&[OC]), Some(&[OC_B]));
    let snapshot = || {
        (
            fs::read(&db).unwrap(),
            db.metadata().unwrap().modified().unwrap(),
        )
    };
    let before = snapshot();
    lookup(&sb, "opencode", OC, false);
    lookup(&sb, "opencode", OC_B, true);
    lookup(&sb, "opencode", &OC_B[..OC_B.len() - 1], false);
    assert_eq!(snapshot(), before);
    assert_eq!(names(dir), ["opencode.db"]);
}

#[test]
fn registered_agents_distinguish_missing_and_unknown_storage() {
    let sb = sandbox();
    for (kind, sid, command) in [
        ("claude", A, format!("claude --resume {A}")),
        ("agy", A, format!("agy --resume {A}")),
        ("codex", A, format!("codex resume {A}")),
        ("copilot", A, format!("copilot --resume={A}")),
        ("pi", A, format!("pi --session {A}")),
        ("opencode", OC, format!("opencode -s {OC}")),
    ] {
        sb.records(&[row!("777.1", T1, state = "run", cmd = command)]);
        if kind != "codex" {
            sb.core(&["boot"]).run().quiet();
            store(&sb, kind, sid);
        }
        let line = format!("rxr resume {sid}  # {command}\n");
        assert_eq!(sb.core(&["boot"]).ok().out, format!("H\t{line}Z\t{line}"));
        assert_eq!(only(&sb)[5..7], [kind, sid]);
    }
}

#[test]
fn interrupted_session_is_prefilled() {
    let sb = sandbox();
    for (kind, sid, name, native) in cases() {
        store(&sb, kind, sid);
        sb.records(&[row!(
            format!("h{}.2", DEAD),
            T2,
            kind = kind,
            sid = sid,
            state = "run",
            cwd = "/w",
            cmd = kind
        )]);
        let line = format!("rxr resume {sid}  # {native}\n");
        let r = sb.core(&["boot"]).ok();
        assert_eq!(r.out, format!("H\t{line}Z\t{line}"));
        let short = if kind == "opencode" {
            &sid[..12]
        } else {
            &sid[..8]
        };
        contains(
            &r.err,
            &format!("{name}  session {short}  interrupted by restart"),
        );
    }
}

#[test]
fn deleted_session_shows_nothing() {
    let sb = sandbox();
    for (kind, sid, _, _) in cases() {
        sb.pane(
            BLOCK_B,
            &[row!(
                format!("h{}.2", DEAD),
                T2,
                kind = kind,
                sid = sid,
                state = "run"
            )],
        );
        sb.core(&["boot"]).env("REX_BLOCK", BLOCK_B).run().quiet();
    }
}

#[test]
fn resume_runs_the_native_command_in_the_launch_dir() {
    let sb = sandbox();
    let proj = sb.root.join("proj");
    mkdir(&proj);
    for (kind, sid, name, native) in cases() {
        store(&sb, kind, sid);
        sb.records(&[row!(
            format!("h{}.1", DEAD),
            T1,
            kind = kind,
            sid = sid,
            cwd = proj.display()
        )]);
        let r = sb.core(&["resume", &sid[..10]]).ok();
        assert_eq!(
            r.out,
            format!("X\t{}\t{}\n", proj.display(), native.replace(' ', "\t"))
        );
        contains(&r.err, &format!("resuming {name} {sid} in"));
    }
}

#[test]
fn resume_finds_a_session_only_the_agent_has() {
    let sb = sandbox();
    for (kind, sid, _, native) in cases() {
        store(&sb, kind, sid);
        let out = sb.core(&["resume", sid]).env_remove("REX_BLOCK").ok().out;
        assert_eq!(
            out.splitn(3, '\t').nth(2).unwrap(),
            native.replace(' ', "\t") + "\n"
        );
    }
}

#[test]
fn seen_line_names_every_agent() {
    let sb = sandbox();
    sb.records(&[row!("100.1", T1, cmd = "ls")]);
    let p = sb.state.join(".seen-pi");
    write(&p, "");
    mtime(p, T3);
    contains(&sb.core(&["ui"]).ok().err,"Last recorded: Claude never · agy never · Codex never · Copilot never · Pi 11-28 10:00:03 · opencode never");
}

#[test]
fn a_typed_resume_holds_its_session_at_once() {
    let sb = sandbox();
    let pid = process::id();
    for (kind, sid, _, cmd) in cases() {
        let shell_kind = if kind == "pi" { "cmd" } else { kind };
        sb.pane(
            BLOCK_B,
            &[row!(
                format!("{pid}.3"),
                T2,
                kind = shell_kind,
                state = "run",
                spid = pid,
                cmd = cmd
            )],
        );
        let r = sb
            .core(&["resume", sid])
            .env("RXR_SPID", DEAD.to_string())
            .run()
            .check(1);
        assert_eq!(r.out, "");
        contains(&r.err, "already running");
        contains(&r.err, "It is running in: pane bbbbbbbb");
    }
}

#[test]
fn a_typed_line_without_an_id_stays_as_it_is() {
    let sb = sandbox();
    for (shell_kind, cmd) in [
        ("copilot", "copilot"),
        ("copilot", "copilot -p hi"),
        ("copilot", "copilot --continue"),
        ("opencode", "opencode -c"),
        ("opencode", &format!("opencode -s {OC} --fork")),
        ("cmd", "pi"),
        ("aider", &format!("aider --resume {A}")),
    ] {
        sb.records(&[row!(
            "777.1",
            T1,
            kind = shell_kind,
            state = "run",
            spid = 777,
            cmd = cmd
        )]);
        let r = sb.core(&["ui", "1"]).run().check(1);
        assert_eq!(r.out, "");
        contains(&r.err, "has no session ID");
        contains(
            &r.err,
            match shell_kind {
                "copilot" => "Copilot CLI",
                "cmd" => "command",
                other => other,
            },
        );
    }
}

#[test]
fn the_agents_report_tags_the_typed_row() {
    let sb = sandbox();
    sb.records(&[row!(
        "777.1",
        T1,
        kind = "copilot",
        state = "run",
        spid = 777,
        cmd = format!("copilot --resume={}", A)
    )]);
    report_copilot(&sb, payload(A), COPILOT, TTY);
    let r = only(&sb);
    assert_eq!(r[0], "777.1");
    assert_eq!(r[5..9], ["copilot", A, "777", "12"]);
    assert_eq!(r[13], "1");
}

#[test]
fn an_opencode_id_is_not_a_secret() {
    let sb = sandbox();
    let native = format!("opencode -s {OC}");
    let command = format!("rxr resume {OC}  # {native}");
    assert_eq!(displayed(&sb, &native), native);
    assert_eq!(displayed(&sb, &command), native);
    let env = format!("env {command}");
    assert_eq!(displayed(&sb, &env), env);
    assert_eq!(
        displayed(&sb, &format!("curl ses_{}", "A".repeat(50))),
        "curl [arguments hidden]"
    );
}

#[test]
fn ids_are_whole_words() {
    let sb = sandbox();
    for cmd in [
        format!("curl -H X:ses_{}", "Ab3".repeat(10)),
        format!("curl {}{A}", "A".repeat(15)),
        format!("curl {A}BBBBBBBBBB"),
        format!("curl Xses_{}", "a".repeat(26)),
        format!("curl ses_{}_{}", "a".repeat(26), &OC_B[4..]),
    ] {
        assert_eq!(displayed(&sb, &cmd), "curl [arguments hidden]");
    }
    for cmd in [
        format!("curl -H X:{OC}"),
        format!("opencode -s \"{OC}\""),
        format!("x={OC}_y"),
        format!("{OC}-{OC_B}"),
        format!("claude --resume={A}"),
        format!("echo {A},{B}"),
    ] {
        assert_eq!(displayed(&sb, &cmd), cmd);
    }
}

// Sandboxed agents run their hooks inside the sandbox, where macOS refuses to start ps.
#[cfg(target_os = "macos")]
#[test]
fn a_sandboxed_agent_is_recorded() {
    let sb = Sandbox::new();
    let sandbox = |program: &str| {
        let mut cmd = sb.command("/usr/bin/sandbox-exec");
        cmd.args(["-p", "(version 1)(allow default)", program]);
        cmd
    };
    // A sandbox cannot start another one.
    if sandbox("/usr/bin/true").run().code != 0 {
        return;
    }
    assert_ne!(sandbox("/bin/ps").run().code, 0);
    symlink("/bin/zsh", sb.bin.join("pi")).unwrap();
    write(sb.home.join("payload"), payload(A).to_string());
    // Leave the test's own process tree: it may itself run under an agent.
    let agent = r#"zmodload zsh/system
while (( sysparams[ppid] != 1 )) { sleep 0.01 }
"$0" hook pi start < payload
: > reported"#;
    let detach = r#"sandbox-exec -p "(version 1)(allow default)" "$0" -fc "$1" "$2" &"#;
    sb.command("/bin/sh")
        .args(["-c", detach])
        .arg(sb.bin.join("pi"))
        .arg(agent)
        .arg(&sb.core)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .unwrap();
    wait_for(|| sb.home.join("reported").exists());
    let rows = sb.rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][5..7], ["pi", A]);
    assert!(!sb.state.join(".hook-log").exists());
}
