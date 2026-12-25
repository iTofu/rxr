use super::*;
use rusqlite::Connection;

fn claude_hook(sb: &Sandbox) -> Command {
    sb.fake(
        "ps",
        r#"#!/bin/sh
case "$4" in
  4242) echo "777 /x/claude" ;;
  777) echo "1 /bin/zsh" ;;
  *) echo "4242 /bin/sh" ;;
esac
"#,
    );
    write_json(
        sb.home.join(".claude/sessions/4242.json"),
        json!({"sessionId":A,"kind":"interactive","entrypoint":"cli","cwd":"/tmp"}),
    );
    sb.core(&["hook", "claude", "start"])
}

fn opencode_db(sb: &Sandbox) -> Connection {
    let db = Connection::open(sb.root.join("opencode.db")).unwrap();
    db.execute("create table session_v2 (id text primary key)", [])
        .unwrap();
    db
}

fn overlap() -> String {
    format!("{}2", &A[..35])
}

#[test]
fn reused_agent_pid_keeps_the_previous_shells_session() {
    let sb = Sandbox::new();
    sb.fake(
        "ps",
        r###"#!/bin/sh
case "$4" in
  601) echo "502 /bin/pi" ;;
  502) echo "1 /bin/zsh" ;;
  *) echo "601 /bin/sh" ;;
esac
"###,
    );
    sb.records(&[
        row!(
            "501.1",
            T1,
            kind = "pi",
            sid = A,
            state = "run",
            spid = 501,
            apid = 601,
            cmd = "pi"
        ),
        row!(
            "502.2",
            T2,
            kind = "pi",
            state = "run",
            spid = 502,
            cmd = "pi"
        ),
    ]);
    sb.core(&["hook", "pi", "start"])
        .feed(&json!({"session_id":B,"cwd":"/w"}).to_string())
        .check(0);
    let rows = sb.rows();
    assert_eq!(
        rows.iter()
            .map(|r| (r[0].as_str(), r[6].as_str()))
            .collect::<Vec<_>>(),
        [("501.1", A), ("502.2", B)]
    );
}

#[test]
fn old_13_column_rows_read_as_once() {
    let sb = Sandbox::new();
    sb.records(&[
        row!("100.1", T1, cmd = "ls"),
        row!("100.2", T2, cmd = "pwd"),
    ]);
    let before = sb.history();
    let ui = sb.core(&["ui"]).ok();
    assert_eq!(ui.out, "");
    for text in ["No agent session in this pane can be resumed", "ls", "pwd"] {
        contains(&ui.err, text);
    }
    excludes(&ui.err, "×");
    assert_eq!(sb.history(), before);
}

#[test]
fn read_merge_same_session() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "claude",
            sid = A,
            state = "exit",
            cmd = "claude"
        ),
        row!("100.2", T2, cmd = "date"),
        row!(
            "100.3",
            T3,
            kind = "claude",
            sid = A,
            state = "exit",
            cmd = format!("claude --resume {}", A)
        ),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    assert_eq!(rows.len(), 2);
    contains(rows[1], "session a1000000 ×2");
    contains(rows[1], "11-28 10:00:03");
    assert_eq!(
        ui.out,
        format!("Z\trxr resume {A}  # claude --resume {A}\n")
    );
}

#[test]
fn typed_native_resume_counts_into_the_session() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "agy",
            sid = B,
            state = "exit",
            cmd = "agy"
        ),
        row!("100.2", T2, cmd = format!("agy --resume={}", B)),
    ]);
    let ui = sb.core(&["ui"]).ok();
    contains(&ui.err, "conversation b2000000 ×2");
    contains(&ui.out, &format!("agy --resume {B}"));
}

#[test]
fn same_command_same_dir_reads_as_one_row() {
    let sb = Sandbox::new();
    sb.records(&[
        row!("100.1", T1, cmd = "git status", cwd = "/tmp/w"),
        row!("100.2", T2, cmd = "git status", cwd = "/tmp/w"),
        row!("100.3", T3, cmd = "git status", cwd = "/tmp/w", code = "1"),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    assert_eq!(rows.len(), 1);
    matches(
        rows[0],
        r"^  1  11-28 10:00:03  command +exited +git status ×3  +/tmp/w$",
    );
}

#[test]
fn same_command_other_dir_stays_apart() {
    let sb = Sandbox::new();
    sb.records(&[
        row!("100.1", T1, cmd = "make", cwd = "/tmp/a"),
        row!("100.2", T2, cmd = "make", cwd = "/tmp/b"),
        row!("100.3", T3, cmd = "make", cwd = "/tmp/a"),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    assert_eq!(rows.len(), 2);
    contains(rows[1], "make ×2");
    assert!(rows[1].ends_with("/tmp/a"));
    excludes(rows[0], "×");
}

#[test]
fn banner_counts_distinct_commands() {
    let sb = Sandbox::new();
    sb.records(&[
        row!("100.1", T1, cmd = "x"),
        row!("100.2", T2, cmd = "y"),
        row!("100.3", T3, cmd = "x", code = "2"),
        row!("100.4", T4, cmd = "z"),
        row!("100.5", T5, cmd = "w"),
    ]);
    let boot = sb.core(&["boot"]).ok();
    let rows = lines(&boot.err);
    assert_eq!(
        rows.iter()
            .map(|l| l.rsplit("  ").next().unwrap())
            .collect::<Vec<_>>(),
        ["x ×2", "z", "w"]
    );
    contains(rows[0], "11-28 10:00:03  exit code 2");
}

#[test]
fn long_command_keeps_its_count() {
    let sb = Sandbox::new();
    let long = format!("echo{}", " word".repeat(20));
    sb.records(&[row!("100.1", T1, cmd = long), row!("100.2", T2, cmd = long)]);
    for command in ["ui", "boot"] {
        contains(&sb.core(&[command]).ok().err, "… ×2");
    }
}

#[test]
fn write_merge_and_n_column() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "claude",
            sid = A,
            state = "exit",
            n = 2
        ),
        row!("100.2", T2, cmd = "date"),
        row!(
            format!("h{}.3", DEAD),
            T3,
            kind = "claude",
            sid = A,
            state = "run"
        ),
    ]);
    sb.core(&["boot"]).ok();
    let rows = sb.rows();
    assert_eq!(rows.len(), 2);
    assert!(rows.iter().all(|r| r.len() == 14));
    assert_eq!(rows[0][5], "cmd");
    assert_eq!(rows[0][13], "1");
    assert_eq!(rows[1][5], "claude");
    assert_eq!(rows[1][13], "3");
    assert_eq!(rows[1][11], "h");
}

#[test]
fn at_most_ten_rows() {
    let sb = Sandbox::new();
    sb.transcript(A);
    let mut rows: Vec<_> = (0..11)
        .map(|i| row!(format!("100.{i}"), T1 - 100 + i, cmd = format!("echo {i}")))
        .collect();
    rows.push(row!(
        "h4000000.9",
        T5,
        kind = "claude",
        sid = A,
        state = "run"
    ));
    sb.records(&rows);
    sb.core(&["boot"]).ok();
    let saved = sb.rows();
    assert_eq!(saved.len(), 10);
    assert_eq!(saved[9][5], "claude");
    assert_eq!(saved[0][12], "echo 2");
}

#[test]
fn codex_end_hook_marks_the_row() {
    let sb = Sandbox::new();
    sb.pane(
        BLOCK_B,
        &[row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "codex",
            sid = C,
            state = "run",
            apid = DEAD
        )],
    );
    let result = sb
        .core(&["hook", "codex", "end"])
        .env_remove("REX_BLOCK")
        .feed(&json!({"session_id":C,"reason":"other"}).to_string())
        .check(0);
    assert_eq!(result.out, "");
    let row = &sb.read_rows(BLOCK_B)[0];
    assert_eq!(row[3..5], ["unk", "r:other"]);
    assert!(row[2].parse::<u64>().unwrap() >= now() - 60);
}

#[test]
fn agy_hook_always_answers_json() {
    let sb = Sandbox::new();
    assert_eq!(
        sb.core(&["hook", "agy", "start"])
            .feed("not json")
            .check(0)
            .out,
        "{}\n"
    );
}

#[test]
fn hook_outside_an_agent_records_nothing() {
    let sb = Sandbox::new();
    assert_eq!(
        sb.core(&["hook", "claude", "start"])
            .feed(&json!({"session_id":A}).to_string())
            .check(0)
            .out,
        ""
    );
    assert!(!sb.path(BLOCK_A).exists());
}

#[test]
fn hook_inside_tmux_or_screen_records_nothing() {
    let sb = Sandbox::new();
    let payload = json!({"session_id":A}).to_string();
    for key in ["TMUX", "STY"] {
        claude_hook(&sb).env(key, "1").feed(&payload).check(0);
    }
    assert!(!sb.path(BLOCK_A).exists());
    claude_hook(&sb).feed(&payload).check(0);
    assert_eq!(sb.rows()[0][5..7], ["claude", A]);
}

#[test]
fn hook_with_an_odd_block_id_records_nothing() {
    let sb = Sandbox::new();
    for block in [
        "block:../escape",
        "block:a.b",
        "block:-x",
        "block:",
        BLOCK_A,
    ] {
        claude_hook(&sb)
            .env("REX_BLOCK", block)
            .feed(&json!({"session_id":A}).to_string())
            .check(0);
    }
    assert!(!sb.state.join("../escape").exists());
    assert_eq!(
        names(&sb.state),
        [".lock-rxrtest-aaaaaaaa", ".seen-claude", "rxrtest-aaaaaaaa"]
    );
}

#[test]
fn split_only_on_newline_and_clean_control_characters() {
    let sb = Sandbox::new();
    sb.records(&[
        row!("100.1", T1, cmd = "echo a\u{2028}b\rc\u{85}d"),
        row!(
            "100.2",
            T2,
            kind = "codex",
            sid = A,
            cmd = "codex",
            state = "run"
        ),
    ]);
    sb.core(&["boot"]).ok();
    assert!(!Regex::new(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
        .unwrap()
        .is_match(&sb.history()));
    let rows = sb.rows();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0][12], "echo a b c d");
    assert_eq!(rows[1][12], "codex");
}

#[test]
fn terminal_escapes_are_not_printed() {
    let sb = Sandbox::new();
    sb.transcript(A);
    let evil = "/tmp/x\x1b]52;c;x\x07y";
    sb.records(&[row!(
        "h4000000.1",
        T1,
        kind = "claude",
        sid = A,
        state = "run",
        cwd = evil,
        lcwd = format!("{evil}/sub"),
        cmd = "claude \x1b[2J\u{202e}"
    )]);
    for args in [&["ui"][..], &["ui", "-a"], &["boot"]] {
        let err = sb.core(args).ok().err;
        assert!(!err.contains(['\x07', '\x1b', '\u{202e}']));
        contains(&err, "/tmp/x?]52;c;x?y");
    }
    sb.records(&[
        row!("100.1", T1, cmd = "make", cwd = evil),
        row!("100.2", T2, cmd = "ls \x1b[2J"),
    ]);
    let err = sb.core(&["boot"]).ok().err;
    assert!(!err.contains(['\x07', '\x1b']));
    contains(&err, "ls ?[2J");
}

#[test]
fn manual_resume_rechecks_opencode_after_prefill() {
    let sb = Sandbox::new();
    let sid = OC;
    let db = opencode_db(&sb);
    let path = sb.root.join("opencode.db");
    db.execute("insert into session_v2 values (?)", [sid])
        .unwrap();
    sb.records(&[row!("100.1", T1, kind = "opencode", sid = sid)]);
    contains(
        &sb.core(&["ui"]).env("OPENCODE_DB", &path).ok().out,
        &format!("Z\trxr resume {sid}"),
    );
    db.execute("delete from session_v2", []).unwrap();
    for id in [sid, &sid[..12]] {
        let r = sb
            .core(&["resume", id])
            .env("OPENCODE_DB", &path)
            .run()
            .check(1);
        assert_eq!(r.out, "");
        contains(&r.err, sid);
    }
    db.execute("insert into session_v2 values (?)", [sid])
        .unwrap();
    assert_eq!(
        sb.core(&["resume", sid]).env("OPENCODE_DB", path).ok().out,
        format!("X\t/tmp\topencode\t-s\t{sid}\n")
    );
}

#[test]
fn same_prefix_in_another_pane_keeps_the_selected_session() {
    let sb = Sandbox::new();
    let other = overlap();
    sb.transcript(A);
    sb.records(&[row!("100.1", T1, kind = "claude", sid = A, state = "run")]);
    sb.pane(BLOCK_B, &[row!("200.1", T2, kind = "claude", sid = other)]);
    for args in [&["ui"][..], &["ui", "1"], &["boot"]] {
        let r = sb.core(args).ok();
        contains(&r.out, &format!("Z\trxr resume {A}"));
        contains(&r.err, &format!("session {A}"));
    }
}

#[test]
fn deleted_opencode_session_is_listed_but_never_prefilled() {
    let sb = Sandbox::new();
    let sid = OC;
    let db = opencode_db(&sb);
    sb.transcript(A);
    sb.records(&[
        row!("100.1", T1, kind = "claude", sid = A),
        row!(
            "100.2",
            T2,
            kind = "opencode",
            cmd = format!("opencode -s {}", sid)
        ),
    ]);
    let before = sb.history();
    let ui = |args: &[&str]| {
        sb.core(args)
            .env("OPENCODE_DB", sb.root.join("opencode.db"))
            .run()
    };
    let r = ui(&["ui"]).check(0);
    assert_eq!(r.out, format!("Z\trxr resume {A}  # claude --resume {A}\n"));
    contains(
        r.err.lines().find(|l| l.contains("← prefilled")).unwrap(),
        "a1000000",
    );
    contains(&r.err, &sid[..12]);
    let r = ui(&["ui", "1"]).check(1);
    assert_eq!(r.out, "");
    excludes(&r.err, "← prefilled");
    contains(&r.err, "Entry 1");
    db.execute("insert into session_v2 values (?)", [sid])
        .unwrap();
    for args in [&["ui"][..], &["ui", "1"]] {
        assert_eq!(
            ui(args).check(0).out,
            format!("Z\trxr resume {sid}  # opencode -s {sid}\n")
        );
    }
    assert_eq!(sb.history(), before);
}

#[test]
fn oldest_on_top_newest_is_one() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "claude",
            sid = A,
            state = "exit"
        ),
        row!("100.2", T2, cmd = "ls"),
        row!("100.3", T3, cmd = "pwd"),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    assert_eq!(
        rows.iter()
            .map(|l| l.split_whitespace().next().unwrap())
            .collect::<Vec<_>>(),
        ["3", "2", "1"]
    );
    contains(rows[2], "pwd");
    contains(rows[0], "← prefilled");
    contains(&ui.out, A);
}

#[test]
fn pick_by_number() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "claude",
            sid = A,
            state = "exit"
        ),
        row!("100.2", T2, cmd = "ls"),
    ]);
    let r = sb.core(&["ui", "1"]).run().check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "Entry 1 has no session ID");
    contains(&sb.core(&["ui", "2"]).ok().out, &format!("rxr resume {A}"));
    contains(
        &sb.core(&["ui", "9"]).run().check(2).err,
        "there is no entry 9 (this pane has 2)",
    );
}

#[test]
fn mark_only_what_is_prefilled() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "claude",
            sid = A,
            state = "exit"
        ),
        row!(
            "100.2",
            T2,
            kind = "opencode",
            state = "run",
            cmd = "opencode"
        ),
    ]);
    let r = sb.core(&["ui", "1"]).run().check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "Entry 1 has no session ID");
    excludes(&r.err, "prefilled");
    let second = sb.core(&["ui", "2"]).ok();
    let marked: Vec<_> = second
        .err
        .lines()
        .filter(|l| l.contains("prefilled"))
        .collect();
    assert_eq!(marked.len(), 1);
    contains(marked[0], "session a1000000");
}

#[test]
fn same_second_keeps_run_order() {
    let sb = Sandbox::new();
    sb.records(&[
        row!("100.1", T1, cmd = "first"),
        row!("100.2", T1, cmd = "second"),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    let last = rows.last().unwrap();
    assert!(last.trim_start().starts_with('1'));
    contains(last, "second");
}

#[test]
fn all_panes_oldest_pane_first() {
    let sb = Sandbox::new();
    sb.records(&[row!("100.1", T3, cmd = "newer")]);
    sb.pane(BLOCK_B, &[row!("100.1", T1, cmd = "older")]);
    let err = sb.core(&["ui", "-a"]).ok().err;
    assert!(err.find("pane bbbbbbbb").unwrap() < err.find("pane aaaaaaaa").unwrap());
    contains(&err, "cannot reach the Rex Server");
    contains(&err, "rxr resume <session ID>");
}

#[test]
fn all_panes_show_unambiguous_session_ids() {
    let sb = Sandbox::new();
    let other = overlap();
    sb.records(&[
        row!("100.1", T1, kind = "claude", sid = A, n = 2),
        row!("100.2", T2, kind = "claude", sid = B),
    ]);
    sb.pane(
        BLOCK_B,
        &[
            row!("200.1", T3, kind = "claude", sid = other),
            row!("200.2", T4, kind = "claude", sid = B),
        ],
    );
    let ui = sb.core(&["ui", "-a"]).ok();
    assert_eq!(ui.out, "");
    contains(&ui.err, &format!("session {A} ×2"));
    contains(&ui.err, &format!("session {other}"));
    assert_eq!(ui.err.matches("session b2000000 ").count(), 2);
}

#[test]
fn empty_pane() {
    let sb = Sandbox::new();
    for (args, status, msg) in [
        (&["ui"][..], 0, "nothing recorded in this pane yet"),
        (&["ui", "-a"], 0, "nothing recorded yet"),
        (&["ui", "1"], 2, "there is no entry 1 (this pane has 0)"),
    ] {
        let r = sb.core(args).run().check(status);
        assert_eq!(r.out, "");
        contains(&r.err, msg);
    }
}

#[test]
fn malformed_session_id_is_never_sent_to_the_shell() {
    let sb = Sandbox::new();
    for sid in ["invalid id", "12345678; echo unexpected", "../12345678"] {
        sb.records(&[row!("100.1", T1, kind = "codex", sid = sid, state = "run")]);
        for cmd in ["boot", "ui"] {
            assert_eq!(sb.core(&[cmd]).ok().out, "");
        }
    }
}

#[test]
fn agent_interrupted_prefills_every_time_history_once() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[
        row!("100.1", T1, cmd = "ls"),
        row!(
            format!("h{}.2", DEAD),
            T2,
            t1 = T5,
            kind = "claude",
            sid = A,
            state = "run",
            cwd = "/tmp/proj",
            lcwd = "/tmp/proj/sub",
            cmd = "claude"
        ),
    ]);
    let line = format!("rxr resume {A}  # claude --resume {A}\n");
    let r = sb.core(&["boot"]).ok();
    assert_eq!(r.out, format!("H\t{line}Z\t{line}"));
    contains(
        &r.err,
        "Claude Code  session a1000000  interrupted by restart  (last seen 11-28 10:00:05)",
    );
    contains(&r.err, "Enter resumes");
    matches(&r.err, "last in +/tmp/proj/sub");
    assert_eq!(sb.core(&["boot"]).ok().out, format!("Z\t{line}"));
}

#[test]
fn agent_exited_history_only() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[row!(
        format!("h{}.2", DEAD),
        T2,
        kind = "claude",
        sid = A,
        state = "exit"
    )]);
    let r = sb.core(&["boot"]).ok();
    assert_eq!(r.out, format!("H\trxr resume {A}  # claude --resume {A}\n"));
    contains(&r.err, "exited normally  (11-28 10:00:02)");
    contains(&r.err, "press ↑");
    assert_eq!(sb.core(&["boot"]).ok().out, "");
}

#[test]
fn agent_state_unknown_hint_only() {
    let sb = Sandbox::new();
    write(
        sb.home
            .join(format!(".gemini/antigravity-cli/conversations/{B}.db")),
        "",
    );
    sb.records(&[row!(
        format!("h{}.2", DEAD),
        T2,
        kind = "agy",
        sid = B,
        state = "unk"
    )]);
    let err = boot_without_prefill(&sb);
    contains(&err, "agy  conversation b2000000  state unknown");
    contains(&err, "Not sure it was interrupted");
}

#[test]
fn deleted_transcript_shows_nothing() {
    let sb = Sandbox::new();
    sb.records(&[row!(
        format!("h{}.2", DEAD),
        T2,
        kind = "claude",
        sid = A,
        state = "run"
    )]);
    sb.core(&["boot"]).run().quiet();
}

#[test]
fn agent_without_id() {
    let sb = Sandbox::new();
    sb.records(&[row!(
        "100.2",
        T2,
        kind = "aider",
        state = "run",
        cmd = "aider --model x"
    )]);
    contains(&boot_without_prefill(&sb), "No session ID was recorded");
}

#[test]
fn last_entry_a_command() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1 - 60,
            kind = "claude",
            sid = A,
            state = "exit",
            n = 2
        ),
        row!("100.1", T1, cmd = "echo old"),
        row!("100.2", T2, cmd = "false", code = "1", cwd = "/tmp/a"),
        row!(
            "100.3",
            T3,
            cmd = "curl -H \"Authorization: Bearer abc\" https://example.invalid"
        ),
        row!("100.4", T4, cmd = "sleep 300", state = "run"),
    ]);
    let err = boot_without_prefill(&sb);
    contains(&err, "recent commands in this pane");
    contains(
        &err,
        "Earlier: Claude Code session a1000000 ×2 (exited); type rxr to see it",
    );
    excludes(&err, "echo old");
    excludes(&err, "Bearer");
    let body = lines(&err);
    assert_eq!(body.len(), 3);
    contains(body[0], "(in /tmp/a)");
    contains(body[1], "curl [arguments hidden]");
    contains(body[2], "sleep 300");
    for (i, (state, cmd)) in [
        ("exit code 1", "false"),
        ("finished", "curl"),
        ("interrupted by restart", "sleep"),
    ]
    .iter()
    .enumerate()
    {
        assert_eq!(
            body[i].find(state).unwrap(),
            body[0].find("exit code 1").unwrap()
        );
        assert_eq!(body[i].find(cmd).unwrap(), body[0].find("false").unwrap());
        assert_eq!(
            body[i].find("11-28").unwrap(),
            body[0].find("11-28").unwrap()
        );
    }
}

#[test]
fn earlier_prefers_a_session_that_can_be_resumed() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1 - 60,
            kind = "claude",
            sid = A,
            state = "run"
        ),
        row!(
            "100.1",
            T1,
            kind = "opencode",
            state = "run",
            cmd = "opencode"
        ),
        row!("100.2", T2, cmd = "ls"),
    ]);
    let err = boot_without_prefill(&sb);
    contains(
        &err,
        "Earlier: Claude Code session a1000000 (interrupted); type rxr to see it",
    );
    excludes(&err, "opencode");
}

#[test]
fn earlier_falls_back_to_an_agent_without_id() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1 - 60,
            kind = "claude",
            sid = A,
            state = "run"
        ),
        row!(
            "100.1",
            T1,
            kind = "opencode",
            state = "run",
            cmd = "opencode"
        ),
        row!("100.2", T2, cmd = "ls"),
    ]);
    let err = boot_without_prefill(&sb);
    contains(&err, "Earlier: opencode (interrupted); type rxr to see it");
    excludes(&err, "a1000000");
}

#[test]
fn agent_without_id_mentions_an_older_resumable_session() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "claude",
            sid = A,
            state = "run"
        ),
        row!(
            "100.2",
            T2,
            kind = "opencode",
            state = "run",
            cmd = "opencode"
        ),
    ]);
    let err = boot_without_prefill(&sb);
    contains(&err, "No session ID was recorded");
    contains(
        &err,
        "Earlier: Claude Code session a1000000 (interrupted); type rxr to see it",
    );
}

#[test]
fn resumed_later_in_another_pane() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "claude",
        sid = A,
        state = "run"
    )]);
    sb.pane(
        BLOCK_B,
        &[row!(
            format!("h{}.2", DEAD),
            T3,
            kind = "claude",
            sid = A,
            state = "run"
        )],
    );
    contains(
        &boot_without_prefill(&sb),
        "was resumed later in pane bbbbbbbb",
    );
}

#[test]
fn rex_resume_line_shows_native_command() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[row!(
        "100.1",
        T1,
        kind = "claude",
        sid = A,
        state = "exit",
        cmd = format!("rxr resume {}  # claude --resume {}", A, A)
    )]);
    matches(
        &sb.core(&["boot"]).ok().err,
        &format!("command +claude --resume {A}"),
    );
}

#[test]
fn no_block_no_banner() {
    let sb = Sandbox::new();
    sb.core(&["boot"]).env_remove("REX_BLOCK").run().quiet();
}

#[test]
fn same_minute_entries_differ() {
    let sb = Sandbox::new();
    let (a, b) = (T1 - 2694, T1 - 2653);
    sb.records(&[
        row!("100.1", a, cmd = "make"),
        row!("100.2", b, cmd = "make test"),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    contains(rows[0], "11-28 09:15:07");
    contains(rows[1], "11-28 09:15:48");
}

#[test]
fn columns_line_up() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1 - 36002,
            kind = "claude",
            sid = A,
            state = "exit"
        ),
        row!("100.2", T1, cmd = "ls"),
        row!("100.3", T2, kind = "aider", state = "exit", cmd = "aider"),
    ]);
    let ui = sb.core(&["ui"]).ok();
    let rows = lines(&ui.err);
    assert_eq!(rows.len(), 3);
    contains(rows[0], "11-27 23:59:59");
    let header = ui
        .err
        .lines()
        .find(|l| l.trim_start().starts_with('#'))
        .unwrap();
    for col in ["time", "type", "state", "what", "dir"] {
        contains(header, col);
    }
    let stamp = Regex::new(TIME).unwrap();
    for (line, what) in rows.iter().zip(["session", "ls", "aider"]) {
        assert_eq!(
            header.find("time").unwrap(),
            stamp.find(line).unwrap().start()
        );
        assert!(line[header.find("what").unwrap()..].starts_with(what));
    }
}

#[test]
fn seen_line_and_banner_have_seconds() {
    let sb = Sandbox::new();
    sb.records(&[row!("100.1", T1, cmd = "ls")]);
    let p = sb.state.join(".seen-claude");
    write(&p, "");
    mtime(p, T4);
    contains(
        &sb.core(&["ui"]).ok().err,
        "Last recorded: Claude 11-28 10:00:04 · agy never · Codex never",
    );
    for args in [&["ui", "-a"][..], &["boot"]] {
        contains(&sb.core(args).ok().err, "11-28 10:00:01");
    }
}

#[test]
fn help_shows_the_format() {
    let sb = Sandbox::new();
    let err = sb.core(&["help"]).ok().err;
    contains(&err, "MM-DD HH:MM:SS");
    matches(&err, TIME);
}

#[test]
fn language_choice() {
    let sb = Sandbox::new();
    for (lang, all, messages, expected) in [
        ("", "", "", EN),
        ("zh_CN.UTF-8", "", "", ZH),
        ("zh_CN.UTF-8", "en_US.UTF-8", "", EN),
        ("zh_CN.UTF-8", "C", "", EN),
        ("en_US.UTF-8", "", "zh_TW.UTF-8", ZH),
        ("en_US.UTF-8", "", "en_GB.UTF-8", EN),
        ("zh_CN.UTF-8", "", "", ZH),
    ] {
        let mut cmd = sb.core(&["ui"]);
        if lang.is_empty() {
            cmd.env_remove("LANG");
        } else {
            cmd.env("LANG", lang);
        }
        contains(
            &cmd.env("LC_ALL", all).env("LC_MESSAGES", messages).ok().err,
            expected,
        );
    }
}

#[test]
fn chinese_banner_and_table() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[
        row!("100.1", T1, cmd = "ls"),
        row!(
            format!("h{}.2", DEAD),
            T2,
            t1 = T5,
            kind = "claude",
            sid = A,
            state = "run"
        ),
    ]);
    let zh = |cmd: &str| sb.core(&[cmd]).env("LANG", "zh_CN.UTF-8").ok().err;
    let boot = zh("boot");
    contains(
        &boot,
        "Claude Code  会话 a1000000  被重启打断  （最后记录 11-28 10:00:05）",
    );
    contains(&boot, "命令已经填好");
    let ui = zh("ui");
    let header = ui
        .lines()
        .find(|l| l.trim_start().starts_with('#'))
        .unwrap();
    for col in ["时间", "类型", "状态", "内容", "目录"] {
        contains(header, col);
    }
    let rows = lines(&ui);
    assert_eq!(rows[0].find("11-28"), rows[1].find("11-28"));
    contains(rows[1], "← 已预填");
    contains(&ui, "各家最后记录：Claude 无记录");
    let help = zh("help");
    contains(&help, "接回 Rex 窗格里的 agent 会话");
    contains(&help, "MM-DD HH:MM:SS");
}

#[test]
fn chinese_command_banner() {
    let sb = Sandbox::new();
    sb.records(&[row!("100.1", T1, cmd = "make", state = "sig", code = "143")]);
    let boot = sb.core(&["boot"]).env("LANG", "zh_CN.UTF-8").ok();
    contains(&boot.err, "这个窗格最近的命令");
    contains(&boot.err, "被信号终止");
}

#[test]
fn help_documents_the_same_commands_in_both_languages() {
    let sb = Sandbox::new();
    for lang in ["en_US", "zh_CN"] {
        let help = sb.core(&["help"]).env("LANG", lang).ok();
        for word in ["rxr -a", "rxr resume", "rxr config", "MM-DD HH:MM:SS"] {
            contains(&help.err, word);
        }
    }
}

#[test]
fn installer_messages_have_both_languages() {
    let sb = Sandbox::new();
    for (lang, word) in [("en_US", "would"), ("zh_CN", "演习")] {
        let r = sb.install(&["--dry-run"]).env("LANG", lang).ok();
        contains(&(r.out + &r.err), word);
    }
}

const EN: &str = "nothing recorded in this pane yet";
const ZH: &str = "这个窗格还没有记录";

fn boot_without_prefill(sb: &Sandbox) -> String {
    let r = sb.core(&["boot"]).ok();
    assert_eq!(r.out, "");
    r.err
}

impl Sandbox {
    fn config(&self, args: &[&str]) -> Command {
        let mut cmd = self.core(&["config"]);
        cmd.args(args);
        cmd
    }
}

#[test]
fn missing_file() {
    let sb = Sandbox::new();
    assert_eq!(
        sb.config(&[]).ok().out,
        format!(
            "lang = auto  (default; one of: auto | en | zh)\nConfig file: {} (not created yet)\n",
            sb.config.display()
        )
    );
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "auto\n");
    sb.config(&["unset", "lang"]).ok();
    assert!(!sb.config.parent().unwrap().exists());
}

#[test]
fn set_get_unset_round_trip() {
    let sb = Sandbox::new();
    let path = sb.config.display();
    let r = sb.config(&["set", "lang", "en"]).ok();
    assert_eq!(r.out, "");
    contains(&r.err, &format!("lang = en, saved in {path}"));
    assert_eq!(read(&sb.config), "lang = en\n");
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "en\n");
    contains(
        &sb.config(&[]).ok().out,
        "lang = en  (from the config file;",
    );
    let inode = sb.config.metadata().unwrap().ino();
    contains(
        &sb.config(&["set", "lang", "en"]).ok().err,
        "already says lang = en",
    );
    assert_eq!(inode, sb.config.metadata().unwrap().ino());
    contains(
        &sb.config(&["set", "lang", "zh"]).ok().err,
        &format!("lang = zh，已写进 {path}"),
    );
    assert_eq!(read(&sb.config), "lang = zh\n");
    contains(
        &sb.config(&["unset", "lang"]).ok().err,
        &format!("lang removed from {path}"),
    );
    assert_eq!(read(&sb.config), "");
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "auto\n");
    contains(&sb.config(&["unset", "lang"]).ok().err, "is not set");
    assert_eq!(names(sb.config.parent().unwrap()), ["config"]);
}

#[test]
fn invalid_key_value_and_usage() {
    let sb = Sandbox::new();
    for (args, expected) in [
        ("set colour x", "there is no setting colour; settings: lang"),
        ("get colour", "there is no setting colour"),
        ("unset colour", "there is no setting colour"),
        ("set lang fr", "lang cannot be fr; one of: auto | en | zh"),
        ("set lang ZH", "lang cannot be ZH"),
        ("set lang", "usage: rxr config"),
        ("get", "usage: rxr config"),
        ("frob lang", "usage: rxr config"),
        ("set lang zh extra", "usage: rxr config"),
    ] {
        let r = sb
            .config(&args.split_whitespace().collect::<Vec<_>>())
            .run()
            .check(2);
        assert_eq!(r.out, "");
        contains(&r.err, expected);
    }
    assert!(!sb.config.parent().unwrap().exists());
}

#[test]
fn comments_and_other_lines_are_kept() {
    let sb = Sandbox::new();
    write(
        &sb.config,
        r###"# my settings

future = 1   # a key of a newer rxr
lang=en   # was English
  # indented comment
lang = auto
"###,
    );
    chmod(&sb.config, 0o640);
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "auto\n");
    sb.config(&["set", "lang", "zh"]).ok();
    assert_eq!(read(&sb.config),"# my settings\n\nfuture = 1   # a key of a newer rxr\nlang = zh  # was English\n  # indented comment\n");
    assert_eq!(mode(&sb.config), 0o640);
    sb.config(&["unset", "lang"]).ok();
    assert_eq!(
        read(&sb.config),
        "# my settings\n\nfuture = 1   # a key of a newer rxr\n  # indented comment\n"
    );
    write(&sb.config, "# no newline at the end");
    sb.config(&["set", "lang", "en"]).ok();
    assert_eq!(read(&sb.config), "# no newline at the end\nlang = en\n");
}

#[test]
fn bad_values_in_the_file_are_ignored() {
    let sb = Sandbox::new();
    for (data, expected) in [
        ("lang = fr\nlang\n= zh\n", "auto\n"),
        ("lang = zh\nlang = fr\n", "zh\n"),
    ] {
        write(&sb.config, data);
        assert_eq!(sb.config(&["get", "lang"]).ok().out, expected);
    }
}

#[test]
fn set_after_long_comments_takes_effect() {
    let sb = Sandbox::new();
    let comments = "# comment\n".repeat(6600);
    write(&sb.config, &comments);
    sb.config(&["set", "lang", "zh"]).ok();
    assert_eq!(read(&sb.config), comments + "lang = zh\n");
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "zh\n");
}

#[test]
fn precedence_config_then_locale() {
    let sb = Sandbox::new();
    let ui = |lang: &str| {
        let mut cmd = sb.core(&["ui"]);
        cmd.env("LANG", lang);
        cmd
    };
    for (setting, en, zh) in [
        ("", EN, ZH),
        ("zh", ZH, ZH),
        ("en", EN, EN),
        ("auto", EN, ZH),
    ] {
        if !setting.is_empty() {
            write(&sb.config, format!("lang = {setting}\n"));
        }
        contains(&ui("en_US.UTF-8").ok().err, en);
        contains(&ui("zh_CN.UTF-8").ok().err, zh);
        contains(&ui("en_US.UTF-8").env("LC_ALL", "en_US.UTF-8").ok().err, en);
        contains(&ui("en_US.UTF-8").env("RXR_LANG", "en").ok().err, en);
    }
    let r = sb.config(&[]).env("RXR_LANG", "zh").ok();
    contains(&r.out, "lang = auto  (from the config file;");
    excludes(&(r.out + &r.err), "RXR_");
}

#[test]
fn xdg_config_home() {
    let sb = Sandbox::new();
    let xdg = sb.root.join("cfg");
    let default = sb.home.join(".config/rxr/config");
    sb.config(&["set", "lang", "zh"])
        .env("XDG_CONFIG_HOME", &xdg)
        .ok();
    assert_eq!(read(xdg.join("rxr/config")), "lang = zh\n");
    assert!(!default.exists());
    contains(&sb.core(&["ui"]).env("XDG_CONFIG_HOME", xdg).ok().err, ZH);
    contains(&sb.core(&["ui"]).ok().err, EN);
    sb.config(&["set", "lang", "en"])
        .env("XDG_CONFIG_HOME", "relative/dir")
        .ok();
    assert_eq!(read(&default), "lang = en\n");
    sb.config(&["set", "lang", "zh"])
        .env_remove("XDG_CONFIG_HOME")
        .ok();
    assert_eq!(read(default), "lang = zh\n");
}

#[test]
fn write_goes_through_a_symlink() {
    let sb = Sandbox::new();
    let real = sb.root.join("dotfiles/rxr-config");
    write(&real, "# mine\n");
    mkdir(sb.config.parent().unwrap());
    symlink(&real, &sb.config).unwrap();
    sb.config(&["set", "lang", "zh"]).ok();
    assert!(sb.config.is_symlink());
    assert_eq!(read(&real), "# mine\nlang = zh\n");
    assert_eq!(names(real.parent().unwrap()), ["rxr-config"]);
}

#[test]
fn unreadable_file_is_never_rewritten() {
    let sb = Sandbox::new();
    let bad = b"# \xff\nlang = zh\n";
    write(&sb.config, bad);
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "zh\n");
    let set = || sb.config(&["set", "lang", "en"]).run().check(1).err;
    contains(
        &set(),
        &format!("改不了 {}：UnicodeDecodeError", sb.config.display()),
    );
    assert_eq!(fs::read(&sb.config).unwrap(), bad);
    remove(&sb.config);
    mkdir(&sb.config);
    assert_eq!(sb.config(&["get", "lang"]).ok().out, "auto\n");
    contains(&set(), "IsADirectoryError");
}

#[test]
fn banner_in_chinese_from_config_under_an_english_locale() {
    let sb = Sandbox::new();
    write(&sb.config, "lang = zh\n");
    sb.transcript(A);
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "claude",
        sid = A,
        state = "run"
    )]);
    let boot = sb.core(&["boot"]).ok();
    contains(&boot.err, "Rex 重启前，这个窗格在跑");
    contains(&boot.err, "命令已经填好");
    contains(
        &sb.core(&["help"]).ok().err,
        &format!("设置在 {}", sb.config.display()),
    );
}

#[test]
fn hook_works_with_any_config() {
    let sb = Sandbox::new();
    mkdir(&sb.config);
    let r = sb.core(&["hook", "agy", "start"]).feed("{}").check(0);
    assert_eq!(r.out, "{}\n");
    assert_eq!(r.err, "");
}

#[test]
fn newer_session_for_the_same_pid_supersedes_an_interrupted_one() {
    let sb = Sandbox::new();
    let pid = process::id();
    sb.fake("ps", "#!/bin/sh\necho '502 /bin/pi'\n");
    sb.records(&[row!(
        "501.1",
        T1,
        kind = "pi",
        sid = A,
        state = "run",
        spid = 501,
        apid = pid
    )]);
    sb.pane(
        BLOCK_B,
        &[row!(
            "502.2",
            T2,
            kind = "pi",
            sid = B,
            state = "run",
            spid = 502,
            apid = pid
        )],
    );
    sb.core(&["resume", A]).ok();
    refused(sb.core(&["resume", B]).run());
}

#[test]
fn extra_spaces_in_resume_still_claim_the_session() {
    let sb = Sandbox::new();
    let pid = process::id();
    sb.records(&[
        row!("h100.1", T1, kind = "pi", sid = A),
        row!(
            format!("{}.2", pid),
            now(),
            state = "run",
            spid = pid,
            cmd = format!("rxr  resume {}", A)
        ),
    ]);
    sb.core(&["resume", A])
        .env("RXR_SPID", pid.to_string())
        .ok();
    refused(sb.core(&["resume", A]).env("REX_BLOCK", BLOCK_B).run());
}

#[test]
fn usage_and_not_found() {
    let sb = Sandbox::new();
    contains(
        &sb.core(&["resume"]).run().check(2).err,
        "usage: rxr resume <session ID>",
    );
    let r = sb.core(&["resume", A]).run().check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "not found");
}

#[test]
fn ambiguous_prefix() {
    let sb = Sandbox::new();
    let other = overlap();
    sb.records(&[
        row!(format!("h{}.1", DEAD), T1, kind = "claude", sid = A),
        row!(format!("h{}.2", DEAD), T2, kind = "claude", sid = other),
    ]);
    contains(
        &sb.core(&["resume", &A[..8]]).run().check(2).err,
        "more than one session",
    );
}

#[test]
fn resume_goes_back_to_launch_dir() {
    let sb = Sandbox::new();
    let proj = sb.root.join("proj");
    mkdir(&proj);
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "claude",
        sid = A,
        cwd = proj.display()
    )]);
    let r = sb.core(&["resume", &A[..8]]).ok();
    assert_eq!(
        r.out,
        format!("X\t{}\tclaude\t--resume\t{A}\n", proj.display())
    );
    contains(&r.err, &format!("resuming Claude Code {A} in"));
}

fn refused(r: Output) {
    let r = r.check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "already running");
}

fn claude_dirs(sb: &Sandbox) -> (PathBuf, PathBuf, PathBuf) {
    let old = sb.root.join("old");
    let new = sb.root.join("new");
    let sub = new.join("sub");
    mkdir(&old);
    mkdir(&sub);
    sb.records(&[row!(
        "h4000000.1",
        T1,
        kind = "claude",
        sid = A,
        cwd = old.display()
    )]);
    (old, new, sub)
}

fn transcript(base: &Path, project: &Path, records: Value) -> PathBuf {
    let name = Regex::new("[^A-Za-z0-9]")
        .unwrap()
        .replace_all(project.to_str().unwrap(), "-");
    let file = base
        .join("projects")
        .join(name.as_ref())
        .join(format!("{A}.jsonl"));
    let mut text = "x".repeat(70000) + "\n";
    for item in records.as_array().unwrap() {
        text += &format!("{item}\n");
    }
    write(&file, text + "{\"type\":\"summary\"}\nnot json\n");
    file
}

fn launch(mut cmd: Command) -> PathBuf {
    PathBuf::from(cmd.ok().out.split('\t').nth(1).unwrap())
}

#[test]
fn claude_resume_dir_from_project_cwd() {
    let sb = Sandbox::new();
    let (old, new, sub) = claude_dirs(&sb);
    let base = sb.home.join(".claude");
    let resume = || sb.core(&["resume", A]);
    assert_eq!(launch(resume()), old);
    transcript(
        &base,
        &new,
        json!([{"type":"user","cwd":old},{"type":"user","cwd":new},{"type":"user","cwd":sub}]),
    );
    assert_eq!(launch(resume()), new);
    let cfg = sb.root.join("cfg");
    transcript(&cfg, &new, json!([{"type":"user","cwd":new}]));
    let mut cmd = resume();
    cmd.env("CLAUDE_CONFIG_DIR", cfg);
    assert_eq!(launch(cmd), new);
}

#[test]
fn claude_resume_dir_from_relocated_record() {
    let sb = Sandbox::new();
    let (_, new, sub) = claude_dirs(&sb);
    let base = sb.home.join(".claude");
    let resume = || sb.core(&["resume", A]);
    let moved = sb.root.join("moved");
    mkdir(&moved);
    transcript(
        &base,
        &new,
        json!([
            {"type":"user", "cwd":new},
            {"type":"relocated", "relocatedCwd":sub},
            {"type":"relocated", "relocatedCwd":moved},
            {"type":"user", "cwd":new}
        ]),
    );
    assert_eq!(launch(resume()), moved);
    transcript(
        &base,
        &new,
        json!([{"type":"user","cwd":new},{"type":"relocated","relocatedCwd":"/nonexistent/dir"}]),
    );
    assert_eq!(launch(resume()), new);
}

#[test]
fn claude_resume_dir_falls_back_to_recorded() {
    let sb = Sandbox::new();
    let (old, new, sub) = claude_dirs(&sb);
    let base = sb.home.join(".claude");
    let resume = || sb.core(&["resume", A]);
    let file = transcript(
        &base,
        Path::new("/elsewhere"),
        json!([{"type":"user","cwd":new},{"type":"user","cwd":sub}]),
    );
    assert_eq!(launch(resume()), old);
    remove(file);
    let gone = sb.root.join("gone");
    transcript(&base, &gone, json!([{"type":"user","cwd":gone}]));
    assert_eq!(launch(resume()), old);
}

#[test]
fn claude_resume_dir_from_newest_transcript() {
    let sb = Sandbox::new();
    let (_, new, _) = claude_dirs(&sb);
    let base = sb.home.join(".claude");
    let resume = || sb.core(&["resume", A]);
    let other = sb.root.join("other");
    mkdir(&other);
    let file = |dir: &Path| transcript(&base, dir, json!([{"type":"user","cwd":dir}]));
    mtime(file(&new), T1 + 100);
    mtime(file(&other), T1);
    assert_eq!(launch(resume()), new);
    mtime(file(&other), T1 + 200);
    assert_eq!(launch(resume()), other);
}

#[test]
fn launch_dir_gone() {
    let sb = Sandbox::new();
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        T1,
        kind = "codex",
        sid = C,
        cwd = "/nonexistent/x"
    )]);
    let r = sb.core(&["resume", C]).ok();
    assert_eq!(
        r.out,
        format!("X\t{}\tcodex\tresume\t{C}\n", sb.home.display())
    );
    contains(&r.err, "launch directory no longer exists");
}

#[test]
fn claim_folds_the_session_into_the_shell_row() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            format!("h{}.1", DEAD),
            T1,
            kind = "agy",
            sid = B,
            state = "exit",
            n = 2
        ),
        row!(
            "777.2",
            T2,
            state = "run",
            spid = 777,
            cmd = format!("rxr resume {}", B)
        ),
    ]);
    sb.core(&["resume", B]).env("RXR_SPID", "777").ok();
    let rows = sb.rows();
    assert_eq!(rows.len(), 1);
    let r = &rows[0];
    assert_eq!(
        [&r[0], &r[5], &r[6], &r[13]].map(String::as_str),
        ["777.2", "agy", B, "3"]
    );
}

#[test]
fn refuses_a_running_session() {
    let sb = Sandbox::new();
    let p = sb.stand_in("claude");
    write_json(
        sb.home.join(format!(".claude/sessions/{}.json", p.pid())),
        json!({"sessionId":A,"pid":p.pid()}),
    );
    sb.records(&[row!(
        format!("h{}.1", p.pid()),
        now(),
        kind = "claude",
        sid = A,
        state = "run",
        apid = p.pid()
    )]);
    let r = sb.core(&["resume", A]).env("REX_BLOCK", BLOCK_B).run();
    contains(&r.err, "It is running in: pane aaaaaaaa");
    refused(r);
    contains(&sb.core(&["ui"]).ok().err, "running");
}

#[test]
fn a_pid_reused_after_a_reboot_is_not_the_old_shell_or_agent() {
    let sb = Sandbox::new();
    sb.transcript(A);
    // Both processes started long after the rows were written.
    let shell = sb.command("/bin/sleep").arg("60").start();
    let agent = sb.stand_in("claude");
    let session = row!(
        format!("{}.1", shell.pid()),
        T1,
        kind = "claude",
        sid = A,
        state = "run",
        code = "-",
        spid = shell.pid(),
        apid = agent.pid()
    );
    sb.records(&[session]);
    let boot = sb.core(&["boot"]).ok();
    contains(&boot.err, "interrupted by restart");
    contains(&boot.out, &format!("Z\trxr resume {A}"));
    contains(&sb.core(&["ui"]).ok().err, "interrupted");
    sb.core(&["resume", A]).env("REX_BLOCK", BLOCK_B).ok();
    // The same holds for a resume that was typed but never reported.
    sb.records(&[row!(
        format!("{}.1", shell.pid()),
        T1,
        state = "run",
        code = "-",
        spid = shell.pid(),
        cmd = format!("claude --resume {A}")
    )]);
    sb.core(&["resume", A]).env("REX_BLOCK", BLOCK_B).ok();
}

#[test]
fn boot_is_quiet_while_the_last_shell_lives() {
    let sb = Sandbox::new();
    sb.transcript(A);
    let shell = sb.command("/bin/sleep").arg("60").start();
    let rows = [row!(
        format!("{}.1", shell.pid()),
        now(),
        kind = "claude",
        sid = A,
        state = "run",
        code = "-",
        spid = shell.pid(),
        n = 1
    )];
    sb.records(&rows);
    let before = sb.history();
    // A nested shell leaves the running entry alone.
    sb.core(&["boot"]).env("RXR_SPID", "777").run().quiet();
    assert_eq!(sb.history(), before);
    // After exec the same PID is a new shell, and the entry is over.
    sb.core(&["boot"])
        .env("RXR_SPID", shell.pid().to_string())
        .run()
        .quiet();
    assert_eq!(sb.rows()[0][3..5], ["exit", "-"]);
}

#[test]
fn reads_every_one_of_many_panes() {
    let sb = Sandbox::new();
    for i in 0..700 {
        let sid = format!("{i:08}-0000-4000-8000-000000000001");
        let row = row!("h4000000.1", T1 + i, kind = "claude", sid = sid);
        sb.pane(&format!("block:many-{i}"), &[row]);
    }
    let list = sb.core(&["ui", "-a"]).ok().err;
    assert_eq!(lines(&list).len(), 700);
    for i in [0, 63, 64, 350, 699] {
        contains(&list, &format!("session {i:08} "));
        sb.core(&["resume", &format!("{i:08}")]).ok();
    }
}

#[test]
fn core_paths_stay_out_of_the_real_home() {
    let sb = Sandbox::new();
    let env = sb.command("/usr/bin/env").ok().out;
    for var in ["HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"] {
        let value = env
            .lines()
            .find_map(|l| l.strip_prefix(&format!("{var}=")))
            .unwrap();
        assert!(Path::new(value).starts_with(&sb.root));
        if let Some(home) = std::env::var_os("HOME") {
            assert!(!Path::new(value).starts_with(home));
        }
    }
    for line in env.lines() {
        assert!(matches!(
            line.split('=').next().unwrap(),
            "HOME"
                | "XDG_CONFIG_HOME"
                | "XDG_STATE_HOME"
                | "XDG_DATA_HOME"
                | "TERM"
                | "LANG"
                | "TZ"
                | "SHELL"
                | "PATH"
                | "NO_COLOR"
                | "REX_BLOCK"
                | "TMPDIR"
        ));
    }
    sb.config(&["set", "lang", "zh"]).ok();
    assert!(sb.config.exists());
}

const REX: &str = r#"#!/bin/sh
case " $* " in
 *" session inspect "*) echo '{"windows":[{"label":"api","layers":[{"layout":{"split":{"before":{"block_id":"block:rxrtest-aaaaaaaa"},"after":{"block_id":"block:rxrtest-cccccccc"}}}}]}]}' ;;
 *" block ls "*) echo '{"blocks":[{"block_id":"block:rxrtest-aaaaaaaa"}]}' ;;
 *" ls "*) echo '{"sessions":[{"session_id":"S1","label":"work"}]}' ;;
 *) exit 1 ;;
esac
"#;
#[test]
fn gc_removes_only_expired_temporary_writes() {
    let sb = Sandbox::new();
    sb.fake("rex", REX);
    sb.records(&[row!("100.1", T1)]);
    for file in [
        ".rxr-test123.tmp",
        "rxrtest-aaaaaaaa.123.tmp",
        ".other.tmp",
        ".rxr-recent.tmp",
    ] {
        let p = sb.state.join(file);
        write(&p, "");
        if file != ".rxr-recent.tmp" {
            mtime(p, 1);
        }
    }
    sb.core(&["gc"]).ok();
    assert_eq!(
        names(&sb.state)
            .into_iter()
            .filter(|s| s.ends_with(".tmp"))
            .collect::<Vec<_>>(),
        [".other.tmp", ".rxr-recent.tmp"]
    );
}

#[test]
fn literal_state_path_for_cross_pane_lookup_and_gc() {
    let mut sb = Sandbox::new();
    sb.fake("rex", REX);
    sb.state = sb.root.join("state[1]/rxr");
    sb.transcript(A);
    sb.records(&[row!("100.1", T1, kind = "claude", sid = A, state = "run")]);
    sb.pane(BLOCK_B, &[row!("200.1", T2, kind = "claude", sid = A)]);
    contains(&boot_without_prefill(&sb), "was resumed later");
    assert_eq!(
        sb.core(&["ui", "-a"])
            .ok()
            .err
            .matches("session a1000000")
            .count(),
        2
    );
    sb.core(&["gc"]).ok();
    assert!(sb.state.join(".closed/rxrtest-bbbbbbbb").is_file());
}

#[test]
fn pane_labels() {
    let sb = Sandbox::new();
    sb.fake("rex", REX);
    sb.records(&[row!("100.1", T2, cmd = "ls")]);
    sb.pane(BLOCK_B, &[row!("100.1", T1, cmd = "ls")]);
    let err = sb.core(&["ui", "-a"]).ok().err;
    contains(&err, "work / tab 1 \"api\" / pane 1 (this pane)  aaaaaaaa");
    contains(&err, "closed pane bbbbbbbb");
    contains(
        &sb.core(&["ui", "-a"]).env("LANG", "zh_CN.UTF-8").ok().err,
        "work / 标签页 1「api」 / 窗格 1（就是这里）",
    );
}

#[test]
fn gc_keeps_live_and_recent_panes() {
    let sb = Sandbox::new();
    sb.fake("rex", REX);
    sb.records(&[row!("100.1", T1)]);
    sb.pane(BLOCK_B, &[row!("100.1", T1)]);
    sb.core(&["gc"]).ok();
    let mark = sb.state.join(".closed/rxrtest-bbbbbbbb");
    assert!(mark.exists() && sb.path(BLOCK_B).exists());
    write(&mark, "1\n");
    sb.core(&["gc"]).ok();
    assert!(!mark.exists() && !sb.path(BLOCK_B).exists());
    assert!(sb.path(BLOCK_A).exists());
}

#[test]
fn only_pane_records_are_listed_and_collected() {
    let sb = Sandbox::new();
    sb.fake("rex", REX);
    sb.records(&[row!("100.1", T1, cmd = "ls")]);
    sb.pane(BLOCK_B, &[row!("100.1", T1, cmd = "ls")]);
    let stray = [
        (
            "install-manifest.json",
            "{\"created\": [], \"dirs\": []}\n".to_owned(),
        ),
        ("notes.txt", row!("100.1", T2, cmd = "stray-command") + "\n"),
        (
            "rxrtest-aaaaaaaa.123.tmp",
            row!("100.1", T2, cmd = "half-written") + "\n",
        ),
        (".seen-claude", String::new()),
    ];
    for (name, data) in &stray {
        write(sb.state.join(name), data);
    }
    let closed = sb.state.join(".closed");
    write(closed.join("install-manifest.json"), "1\n");
    let err = sb.core(&["ui", "-a"]).ok().err;
    for needle in ["stray-command", "half-written", "manifest", "notes"] {
        excludes(&err, needle);
    }
    assert_eq!(err.matches("── ").count(), 2);
    sb.core(&["gc"]).ok();
    assert_eq!(names(&closed), ["rxrtest-bbbbbbbb"]);
    write(closed.join("rxrtest-bbbbbbbb"), "1\n");
    sb.core(&["gc"]).ok();
    assert!(sb.path(BLOCK_A).exists() && !sb.path(BLOCK_B).exists());
    assert!(names(closed).is_empty());
    for (name, data) in stray {
        assert_eq!(read(sb.state.join(name)), data);
    }
}

#[test]
fn gc_without_rex_deletes_nothing() {
    let sb = Sandbox::new();
    sb.pane(BLOCK_B, &[row!("100.1", T1)]);
    sb.core(&["gc"]).ok();
    assert!(sb.path(BLOCK_B).exists());
    assert!(!sb.state.join(".closed").exists());
}

#[test]
fn core_needs_no_python_on_path() {
    let sb = Sandbox::new();
    let r = sb.core(&["version"]).env("PATH", &sb.bin).ok();
    assert_eq!(r.out, VERSION);
    assert_eq!(r.err, "");
}
