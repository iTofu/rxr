use super::*;
use sha2::{Digest, Sha256};

// Retain the exact whitespace of legacy snapshots for the ASCII test records.
fn snapshot(rows: &[String], shell: u32) -> String {
    let mut keys = vec![];
    for line in rows {
        let r: Vec<_> = line.split('\t').collect();
        if r[7] == shell.to_string() {
            keys.push(format!("[{:?}, {:?}, {:?}, {:?}]", r[0], r[3], r[8], r[6]));
        }
    }
    format!("{:x}", Sha256::digest(format!("[{}]", keys.join(", "))))
}

struct Attempt {
    sb: Sandbox,
    dir: PathBuf,
    original: String,
    started: u128,
    candidate: Value,
}

impl Attempt {
    fn new() -> Self {
        let sb = Sandbox::new();
        let dir = sb.state.join(".pending");
        let original = row!(
            "501.1",
            42,
            state = "run",
            spid = 501,
            cmd = "codex private-prompt"
        );
        sb.records(std::slice::from_ref(&original));
        let started = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let candidate = json!({
            "block": BLOCK_A, "shell": 501, "generation": "",
            "pid": process::id(), "process": "ttys001 start1",
            "snapshot": snapshot(std::slice::from_ref(&original), 501)
        });
        sb.fake(
            "ps",
            r#"#!/bin/sh
case "$2" in
    ppid=,comm=)
        case "$4" in
            "$CLIENT")
                if [ -n "$PUBLISH" ] && [ -f "$HOME/staged" ]; then
                    mv "$HOME/staged" "$PUBLISH"
                    echo '1 /bin/sh'
                else
                    echo '501 /bin/codex'
                fi ;;
            "$SECOND") echo '502 /bin/codex' ;;
            *) echo '1 /bin/zsh'; touch "$HOME/validated" ;;
        esac ;;
    pid=,tty=,args=)
        echo "$CLIENT $CLIENT_TTY /bin/codex private-prompt"
        if [ -n "$SECOND" ]; then echo "$SECOND ttys002 /bin/codex"; fi ;;
    pid=,tty=,lstart=)
        case ",$4," in *",$CLIENT,"*) touch "$HOME/identity-checked" ;; esac
        if [ -n "$NO_EXEC" ]; then chmod 600 "$NO_EXEC"; fi
        echo "$CLIENT $IDENTITY"
        if [ -n "$SECOND" ]; then echo "$SECOND ttys002 start2"; fi ;;
esac
"#,
        );
        sb.fake(
            "lsof",
            r#"#!/bin/sh
echo "p$CLIENT"
echo "n$CLIENT_DIR"
if [ -n "$SECOND" ]; then echo "p$SECOND"; echo "n$HOME"; fi
"#,
        );
        sb.fake("rex",r#"#!/bin/sh
[ "$4" = block ] && [ "$5" = call ] && [ "$7" = "$9" ] || exit 1
[ "$1" = --autostart=false ] && [ "${10}" = program_resume_records ] || exit 1
echo "$7" >> "$HOME/probes"
if [ "$7" = "$PANE_A" ]; then pid=$CLIENT; sid=$REPORT; else pid=$SECOND; sid=$REPORT_B; fi
if [ -n "$CHANGE_REPORT" ] && [ -f "$HOME/first" ]; then sid=$CHANGE_REPORT; fi
touch "$HOME/first"
if [ -z "$sid" ]; then echo '{"records":[]}'; exit 0; fi
printf '{"records":[{"owner":{"pid":%s,"name":"codex"},"program":"codex","chosen":true,"command":["codex","resume","%s"]}]}\n' "$pid" "$sid"
"#);
        Self {
            sb,
            dir,
            original,
            started,
            candidate,
        }
    }

    fn publish(&self, sid: &str, offset: u128) -> PathBuf {
        self.save(sid, offset, json!([self.candidate]))
    }

    fn save(&self, sid: &str, offset: u128, candidates: Value) -> PathBuf {
        let path = self
            .dir
            .join(format!("{}-{sid}.json", self.started + offset));
        write_json(&path, json!({"cwd":self.sb.home,"candidates":candidates}));
        path
    }

    fn cli(&self, args: &[&str]) -> Command {
        let mut cmd = self.sb.core(args);
        cmd.env("CLIENT", process::id().to_string())
            .env("IDENTITY", "ttys001 start1")
            .env("PANE_A", BLOCK_A)
            .env("CLIENT_TTY", "ttys001")
            .env("CLIENT_DIR", &self.sb.home);
        cmd
    }

    fn retry(&self) -> Command {
        let mut cmd = self.cli(&["ui"]);
        cmd.env("REPORT", A);
        cmd
    }

    fn commit(&self, sid: &str, offset: u128) {
        self.cli(&["codex-match", sid, &(self.started + offset).to_string()])
            .env("REPORT", sid)
            .run()
            .quiet();
    }

    fn hook(&self, env: &[(&str, &OsStr)]) {
        self.cli(&["hook", "codex", "start"])
            .envs(env.iter().copied())
            .feed(&json!({"session_id":A,"cwd":self.sb.home}).to_string())
            .quiet();
    }

    fn unchanged(&self) {
        assert_eq!(self.sb.history(), format!("{}\n", self.original));
    }

    fn only_file(&self) -> PathBuf {
        let files = names(&self.dir);
        assert_eq!(files.len(), 1);
        self.dir.join(&files[0])
    }
}

#[test]
fn spawn_failure_leaves_only_private_identity_evidence() {
    let mut p = Attempt::new();
    // This test revokes execute permission. Give it its own binary and keep
    // the writable descriptor in the copying process, outside the test runner.
    let private = p.sb.root.join("rxr-core");
    p.sb.command("/bin/cp").arg(CORE).arg(&private).ok();
    p.sb.core = private;
    let sb = &p.sb;
    mkdir(sb.pane_lock());
    p.hook(&[("NO_EXEC", sb.core.as_os_str())]);
    assert_eq!(mode(&sb.core), 0o600);
    let path = p.only_file();
    assert_eq!(mode(&p.dir), 0o700);
    assert_eq!(mode(&path), 0o600);
    assert!(path.to_str().unwrap().ends_with(&format!("-{A}.json")));
    assert_eq!(
        read_json(&path),
        json!({"cwd":sb.home,"candidates":[p.candidate]})
    );
    excludes(&read(path), "private-prompt");
    let log = read(sb.state.join(".hook-log"));
    contains(&log, "hook codex start: PermissionError");
    for private in [
        A,
        sb.home.to_str().unwrap(),
        sb.core.to_str().unwrap(),
        "private-prompt",
    ] {
        excludes(&log, private);
    }
}

#[test]
fn failed_publication_cleans_temp_and_leaves_history() {
    let p = Attempt::new();
    let sb = &p.sb;
    write(&p.dir, "");
    p.hook(&[]);
    assert_eq!(read(&p.dir), "");
    assert!(names(&sb.state).iter().all(|name| !name.ends_with(".tmp")));
    assert!(sb.state.join(".hook-log").exists());
    p.unchanged();
}

#[test]
fn new_core_retries_once_and_commits_only_on_full_evidence() {
    let p = Attempt::new();
    let sb = &p.sb;
    let path = p.publish(A, 0);
    for (key, val) in [
        ("REPORT", ""),
        ("REPORT", B),
        ("IDENTITY", "ttys002 start1"),
        ("IDENTITY", "ttys001 start2"),
        ("CLIENT_TTY", "??"),
        ("CLIENT_DIR", sb.root.to_str().unwrap()),
    ] {
        p.retry().env(key, val).ok();
    }
    remove(sb.home.join("first"));
    p.retry().env("CHANGE_REPORT", B).ok();
    let blocked = sb.session_lock();
    remove(&blocked);
    mkdir(&blocked);
    p.retry().ok();
    fs::remove_dir(blocked).unwrap();
    let marker = sb.state.join(".shell-501");
    write(&marker, "");
    chmod(&marker, 0o600);
    p.retry().ok();
    remove(marker);
    assert!(path.exists());
    p.unchanged();
    contains(&p.retry().ok().out, &format!("Z\trxr resume {A}"));
    assert!(!path.exists());
    assert_eq!(sb.rows()[0][5..7], ["codex", A]);
}

#[test]
fn two_clients_need_one_valid_report() {
    let p = Attempt::new();
    let sb = &p.sb;
    let other = sb.command("/bin/sleep").arg("30").start();
    let line = row!("502.1", 42, state = "run", spid = 502, cmd = "codex");
    sb.pane(BLOCK_B, std::slice::from_ref(&line));
    let second = json!({
        "block": BLOCK_B, "shell": 502, "generation": "",
        "pid": other.pid(), "process": "ttys002 start2",
        "snapshot": snapshot(std::slice::from_ref(&line), 502)
    });
    let path = p.save(A, 0, json!([p.candidate, second]));
    let mut cmd = p.retry();
    cmd.env("SECOND", other.pid().to_string())
        .env("REPORT_B", A)
        .ok();
    assert!(path.exists());
    p.unchanged();
    assert_eq!(read(sb.path(BLOCK_B)), line + "\n");
    cmd.env("REPORT", B).ok();
    assert!(!path.exists());
    assert_eq!(sb.read_rows(BLOCK_B)[0][5..7], ["codex", A]);
    p.unchanged();
}

#[test]
fn crash_between_save_and_unlink_is_idempotent() {
    let p = Attempt::new();
    let sb = &p.sb;
    let path = p.publish(A, 0);
    let saved = read(&path);
    p.retry().ok();
    let before = sb.history();
    write(&path, saved);
    let other = p.publish(A, 1);
    p.commit(A, 0);
    assert!(!path.exists() && other.exists());
    assert_eq!(sb.history(), before);
    assert_eq!(sb.rows()[0][13], "1");
}

#[test]
fn newest_start_in_same_tui_wins_in_either_commit_order() {
    let p = Attempt::new();
    let sb = &p.sb;
    for order in [[(A, 0), (B, 1)], [(B, 1), (A, 0)]] {
        sb.records(std::slice::from_ref(&p.original));
        p.publish(A, 0);
        p.publish(B, 1);
        for (id, offset) in order {
            p.commit(id, offset);
        }
        let rows = sb.rows();
        assert_eq!(rows.len(), 1);
        let r = &rows[0];
        assert_eq!(r[5..7], ["codex", B]);
        assert_eq!(r[13], "1");
        let after = snapshot(&[r.join("\t")], 501);
        let digest = Sha256::digest(format!(
            "{}{after}",
            p.candidate["snapshot"].as_str().unwrap()
        ));
        assert_eq!(r[11], format!("c{}:{digest:x}", p.started + 1));
    }
}

#[test]
fn launch_without_persisted_shell_claim_keeps_evidence() {
    let mut p = Attempt::new();
    p.candidate["pid"] = json!(DEAD);
    let path = p.publish(A, 0);
    contains(
        &p.cli(&["resume", A]).env("REX_BLOCK", BLOCK_B).ok().out,
        "X\t",
    );
    assert!(path.exists());
}

#[test]
fn repeated_id_advances_order_before_an_older_switch_commits() {
    let p = Attempt::new();
    let sb = &p.sb;
    p.publish(A, 0);
    p.publish(B, 1);
    p.publish(A, 2);
    for (sid, i) in [(A, 0), (A, 2), (B, 1)] {
        p.commit(sid, i);
    }
    let rows = sb.rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][5..7], ["codex", A]);
    assert!(rows[0][11].starts_with(&format!("c{}:", p.started + 2)));
    assert_eq!(rows[0][13], "1");
}

#[test]
fn consumed_attempt_cannot_commit_after_waiting_for_session_lock() {
    let p = Attempt::new();
    let sb = &p.sb;
    let path = p.publish(A, 0);
    let guard = lock(sb.session_lock(), Some(A));
    let worker = p.retry().start();
    wait_for(|| sb.home.join("validated").exists());
    remove(path);
    drop(guard);
    worker.finish().check(0);
    p.unchanged();
    assert_eq!(read(sb.home.join("probes")), format!("{BLOCK_A}\n"));
}

#[test]
fn missing_identity_of_live_client_never_allows_duplicate_resume() {
    let p = Attempt::new();
    p.publish(A, 0);
    let r = p.cli(&["resume", A]).env("IDENTITY", "").run().check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "Could not check the original Codex clients");
}

#[test]
fn retry_probes_each_unreported_client_once() {
    let p = Attempt::new();
    let sb = &p.sb;
    for i in 0..10 {
        p.publish(A, i);
    }
    p.cli(&["ui"]).env("REX_BLOCK", BLOCK_B).ok();
    let probes = sb.home.join("probes");
    assert!(!probes.exists());
    p.retry().env("REPORT", "").ok();
    assert_eq!(read(probes), format!("{BLOCK_A}\n"));
    assert!(!sb.home.join("identity-checked").exists());
}

#[test]
fn direct_start_survives_pane_lock_timeout_and_recovers() {
    let p = Attempt::new();
    let sb = &p.sb;
    let guard = lock(sb.pane_lock(), None);
    let start = Instant::now();
    p.hook(&[("REPORT", A.as_ref())]);
    assert!(start.elapsed() >= Duration::from_millis(1900));
    p.unchanged();
    let path = p.only_file();
    assert_eq!(read_json(&path)["candidates"], json!([p.candidate]));
    drop(guard);
    wait_for(|| !path.exists());
    assert_eq!(sb.rows()[0][6], A);
    assert!(read(sb.home.join("probes")).lines().count() >= 2);
}

#[test]
fn direct_start_advances_order_and_consumes_older_attempt() {
    let p = Attempt::new();
    let sb = &p.sb;
    let old = p.publish(A, 0);
    p.publish(B, 1);
    p.hook(&[]);
    assert!(!old.exists());
    p.commit(B, 1);
    assert_eq!(sb.rows()[0][6], A);
}

#[test]
fn resumed_foreground_job_keeps_event_order_after_another_command() {
    let mut p = Attempt::new();
    let sb = &p.sb;
    let rows = [
        p.original.clone(),
        row!("501.2", 43, spid = 501, cmd = "pwd"),
    ];
    sb.records(&rows);
    p.candidate["snapshot"] = json!(snapshot(&rows, 501));
    for (sid, i) in [(A, 0), (B, 1)] {
        p.publish(sid, i);
        p.commit(sid, i);
    }
    let rows = sb.rows();
    assert_eq!(rows[0][6], B);
    assert_eq!(rows[1][12], "pwd");
}

#[test]
fn interrupt_during_cleanup_keeps_the_persisted_claim() {
    let mut p = Attempt::new();
    let sb = &p.sb;
    p.candidate["pid"] = json!(DEAD);
    let first = p.publish(A, 0);
    let mut newest = first.clone();
    for i in 1..512 {
        newest = p.dir.join(format!("{}-{A}.json", p.started + i));
        fs::hard_link(&first, &newest).unwrap();
    }
    sb.records(&[row!(
        "501.2",
        43,
        spid = 501,
        state = "run",
        cmd = format!("rxr resume {A}")
    )]);
    let mut worker = p.cli(&["resume", A]).env("RXR_SPID", "501").start();
    assert!(worker.line().starts_with("X\t"));
    let deadline = Instant::now() + Duration::from_secs(5);
    while newest.exists() {
        assert!(Instant::now() < deadline);
        assert!(worker.0.try_wait().unwrap().is_none());
    }
    worker.signal(libc::SIGINT);
    worker.finish();
    assert_eq!(sb.rows()[0][5..7], ["codex", A]);
}

#[test]
fn start_arriving_during_resume_is_checked_before_launch() {
    let p = Attempt::new();
    let sb = &p.sb;
    sb.pane(
        BLOCK_B,
        &[row!(
            "502.1",
            42,
            kind = "codex",
            sid = A,
            spid = 502,
            cmd = "codex",
            state = "run",
            apid = process::id()
        )],
    );
    let path = p.publish(A, 0);
    fs::rename(&path, sb.home.join("staged")).unwrap();
    let r = p.cli(&["resume", A]).env("PUBLISH", &path).run().check(1);
    assert!(path.exists());
    assert_eq!(r.out, "");
    contains(&r.err, "already running");
}

#[test]
fn manual_resume_from_pending_only_with_original_directory_and_full_id() {
    let mut p = Attempt::new();
    let sb = &p.sb;
    p.candidate["pid"] = json!(DEAD);
    let path = p.publish(A, 0);
    remove(sb.path(BLOCK_A));
    let list = p.cli(&["ui", "-a"]).ok();
    assert_eq!(list.out, "");
    contains(&list.err, A);
    excludes(&p.cli(&["boot"]).ok().out, "Z\t");
    assert_ne!(p.cli(&["resume", &A[..8]]).run().code, 0);
    sb.pane(
        BLOCK_B,
        &[row!(
            "777.1",
            100,
            state = "run",
            spid = 777,
            cmd = format!("rxr resume {A}")
        )],
    );
    let r = p
        .cli(&["resume", A])
        .env("REX_BLOCK", BLOCK_B)
        .env("RXR_SPID", "777")
        .current_dir(&sb.root)
        .ok();
    assert_eq!(
        r.out,
        format!("X\t{}\tcodex\tresume\t{A}\n", sb.home.display())
    );
    assert_eq!(sb.read_rows(BLOCK_B)[0][5..7], ["codex", A]);
    assert!(!path.exists());
}

#[test]
fn live_unreported_client_blocks_duplicate_resume() {
    let p = Attempt::new();
    p.publish(A, 0);
    for report in ["", A] {
        let r = p.cli(&["resume", A]).env("REPORT", report).run().check(1);
        assert_eq!(r.out, "");
        contains(&r.err, "already running");
    }
    for (key, value) in [("REPORT", B), ("IDENTITY", "ttys001 different")] {
        p.cli(&["resume", A]).env(key, value).ok();
    }
}

#[test]
fn malformed_evidence_and_gc_when_rex_is_down() {
    let p = Attempt::new();
    let path = p.publish(A, 0);
    for (key, value) in [
        ("block", json!("block:../escape")),
        ("shell", json!(-1)),
        ("pid", json!(true)),
        ("snapshot", json!("")),
        ("process", json!("")),
        ("pid", json!(2147483648u64)),
        ("generation", Value::Null),
    ] {
        let mut bad = p.candidate.clone();
        bad[key] = value;
        p.save(A, 0, json!([p.candidate, bad]));
        excludes(&p.cli(&["ui", "-a"]).ok().err, A);
    }
    write(&path, "{");
    excludes(&p.cli(&["ui", "-a"]).ok().err, A);
    mtime(&path, 1);
    let fresh = p.publish(A, 1);
    let tmp = p.dir.join("x.tmp");
    let ignored = p.dir.join("unknown");
    for file in [&tmp, &ignored] {
        write(file, "");
        mtime(file, 1);
    }
    p.cli(&["gc"]).ok();
    assert!(!path.exists() && !tmp.exists() && ignored.exists() && fresh.exists());
}

#[test]
fn unmerged_legacy_owner_and_same_second_conflict() {
    let mut p = Attempt::new();
    let sb = &p.sb;
    sb.records(&[
        row!("501.1", 42, spid = 501),
        row!("502.1", 43, spid = 502, n = 2),
    ]);
    p.candidate["snapshot"] = json!(snapshot(&[], 501));
    let path = p.publish(A, 0);
    sb.pane(BLOCK_B, &[row!("501.2", 42, spid = 501)]);
    p.retry().ok();
    assert!(path.exists());
    assert_eq!(sb.rows().len(), 2);
    remove(sb.path(BLOCK_B));
    p.retry().ok();
    assert!(!path.exists());
    assert_eq!(sb.rows().last().unwrap()[5..7], ["codex", A]);
}
