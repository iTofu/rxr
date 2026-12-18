use super::*;
use std::os::fd::FromRawFd;

struct Session {
    sb: Sandbox,
    proj: PathBuf,
    history: String,
    command: String,
}

impl Session {
    fn new() -> Self {
        let sb = Sandbox::new();
        let proj = sb.root.join("proj");
        mkdir(&proj);
        sb.fake(
            "ps",
            r#"#!/bin/sh
case "$1 $2" in
  "-A -o") printf '601 /bin/codex\n701 /bin/codex\n' ;;
  "-o ppid=,comm=")
    if [ "$4" = 800 ]; then echo '1 /app-server-daemon/codex'
    else echo '1 /bin/codex'; fi ;;
  "-o pid=,tty=,args=") printf '%s\n' "$TEST_TUIS" ;;
  "-o tty=") echo ttys001 ;;
esac
"#,
        );
        sb.fake(
            "lsof",
            r#"#!/bin/sh
case " $* " in
  *" -d cwd "*) printf 'p601\nn%s\n' "$TEST_PROJECT" ;;
  *" -a -c codex "*) printf '%s\n' "$TEST_HOLDERS" ;;
  *" -a -c agy "*) printf '%s\n' "$TEST_HOLDERS" ;;
esac
"#,
        );
        write(
            sb.home.join(format!(".codex/thread-writer-locks/{C}.lock")),
            "",
        );
        let history = row!(
            "h4000000.1",
            1,
            kind = "codex",
            sid = C,
            state = "run",
            apid = DEAD,
            cwd = proj.display(),
            cmd = "codex"
        );
        let command = row!(
            "777.2",
            2,
            state = "run",
            spid = 777,
            cmd = format!("rxr resume {C}")
        );
        sb.records(&[history.clone(), command.clone()]);
        Self {
            sb,
            proj,
            history,
            command,
        }
    }

    fn resume(&self) -> Command {
        let mut cmd = self.sb.core(&["resume", C]);
        cmd.env("TEST_PROJECT", &self.proj)
            .env("RXR_SPID", "777")
            .env("TEST_HOLDERS", "p800\nau");
        cmd
    }

    fn tui(&self, args: &str) -> Output {
        self.resume()
            .env("TEST_TUIS", format!("601 ttys001 codex {args} {C}"))
            .run()
    }

    fn prefilled(&self) {
        self.only_history();
        contains(
            &self.sb.core(&["boot"]).ok().out,
            &format!("Z\trxr resume {C}"),
        );
    }

    fn only_history(&self) {
        let rows = self.sb.rows();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0][..13].join("\t"), self.history);
    }

    fn paused(&self) -> Running {
        self.sb.fake(
            "lsof",
            r#"#!/bin/sh
: > "$HOME/checking"
while [ ! -f "$HOME/release" ] && [ -d "$HOME" ]; do sleep 0.02; done
"#,
        );
        let child = self.resume().start();
        wait_for(|| self.sb.home.join("checking").exists());
        child
    }

    fn release(&self) {
        write(self.sb.home.join("release"), "");
    }

    fn parallel(&self, sid: &str, arg: &str) {
        self.sb.pane(
            BLOCK_B,
            &[row!(
                "h1.1",
                1,
                kind = "codex",
                sid = sid,
                cwd = self.proj.display()
            )],
        );
        let mut first = self.paused();
        let f = File::options()
            .read(true)
            .write(true)
            .open(self.sb.session_lock())
            .unwrap();
        assert!(matches!(
            try_lock(&f, Some(crc32fast::hash(C.as_bytes())), true)
                .unwrap_err()
                .raw_os_error(),
            Some(libc::EAGAIN | libc::EACCES)
        ));
        let r = self
            .sb
            .core(&["resume", arg])
            .env("REX_BLOCK", BLOCK_B)
            .ok();
        assert_eq!(r.out, self.launch(sid));
        assert!(first.0.try_wait().unwrap().is_none());
        self.release();
        first.finish().check(0);
    }

    fn launch(&self, sid: &str) -> String {
        format!("X\t{}\tcodex\tresume\t{sid}\n", self.proj.display())
    }

    fn publish(&self) -> PathBuf {
        let path = self.sb.state.join(format!(".pending/123-{C}.json"));
        write_json(
            &path,
            json!({
                "cwd": self.proj,
                "candidates": [{
                    "block": BLOCK_B, "shell": 777, "generation": "",
                    "pid": process::id(), "process": "ttys001 start",
                    "snapshot": "0".repeat(64)
                }]
            }),
        );
        path
    }

    fn blocked(&self, child: Running, attempt: PathBuf) {
        let result = child.finish().check(1);
        assert_eq!(result.out, "");
        contains(&result.err, "Could not check the original Codex clients");
        assert!(attempt.exists());
        self.only_history();
    }

    fn cancel(&self, child: Running) {
        child.signal(libc::SIGINT);
        let result = child.finish().check(130);
        assert_eq!(result.out, "");
        contains(&result.err, "cancelled; nothing resumed");
        self.prefilled();
    }
}

fn refused(r: Output) {
    let r = r.check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "already running");
}

// Saturate stdout before launch so cancellation must interrupt write itself.
fn full_pipe() -> (File, File) {
    let mut fds = [0; 2];
    assert_eq!(unsafe { libc::pipe(fds.as_mut_ptr()) }, 0);
    let (reader, mut writer) = unsafe { (File::from_raw_fd(fds[0]), File::from_raw_fd(fds[1])) };
    for fd in fds {
        assert_eq!(
            unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) },
            0
        );
    }
    let flags = |mode: i32| assert_eq!(unsafe { libc::fcntl(fds[1], libc::F_SETFL, mode) }, 0);
    flags(libc::O_NONBLOCK);
    for size in [4096, 1] {
        let buf = vec![0; size];
        loop {
            if let Err(e) = writer.write_all(&buf) {
                assert_eq!(e.kind(), std::io::ErrorKind::WouldBlock);
                break;
            }
        }
    }
    flags(0);
    (reader, writer)
}

#[test]
fn daemon_only_reconnects_immediately() {
    let s = Session::new();
    let sb = &s.sb;
    let r = s
        .resume()
        .env("TEST_TUIS", format!("601 ttys001 codex resume {A}"))
        .ok();
    assert_eq!(r.out, s.launch(C));
    excludes(&r.err, "waiting");
    let rows = sb.rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][0], "777.2");
    assert_eq!(rows[0][5..7], ["codex", C]);
    assert_eq!(rows[0][13], "2");
}

#[test]
fn idle_session_only_consults_history_after_locking() {
    let s = Session::new();
    let sb = &s.sb;
    sb.records(&[s.history.clone(), row!("h2.2", 2, kind = "pi", sid = C)]);
    sb.fake("ps", "#!/bin/sh\n: > \"$HOME/scanned\"\n");
    let guard = lock(sb.session_lock(), None);
    let mut child = sb.core(&["resume", C]).start();
    child.still_waiting();
    sb.records(std::slice::from_ref(&s.history));
    drop(guard);
    assert_eq!(child.finish().check(0).out, s.launch(C));
    assert!(!sb.home.join("scanned").exists());
}

#[test]
fn independent_holder_is_refused() {
    let s = Session::new();
    refused(s.resume().env("TEST_HOLDERS", "p800\nau\np601\naw").run());
    s.prefilled();
}

#[test]
fn native_resume_in_an_unrecorded_terminal_is_refused() {
    let s = Session::new();
    let result = s.tui("resume");
    contains(&result.err, "pid 601, tty ttys001");
    refused(result);
    s.prefilled();
}

#[test]
fn remote_exec_does_not_hide_an_explicit_resume() {
    let s = Session::new();
    refused(
        s.resume()
            .env(
                "TEST_TUIS",
                format!("701 ?? codex exec --remote unix:///s hi\n601 ttys001 codex resume {C}"),
            )
            .run(),
    );
}

#[test]
fn resume_as_an_option_value_is_not_the_subcommand() {
    let s = Session::new();
    refused(s.tui("-C resume resume"));
}

#[test]
fn resume_with_spaces_in_cd() {
    let s = Session::new();
    for dir in ["my project", "my review", "my resume"] {
        mkdir(s.proj.join(dir));
    }
    let dir = s.proj.join("my project");
    let path = dir.display();
    for args in [
        &format!("-C {path}")[..],
        "--cd my project",
        &format!("--cd={path}"),
        "-Cmy project",
        "-C my review",
        "--cd my resume",
        "-C my project -m o3",
    ] {
        refused(s.tui(&format!("{args} resume --yolo")));
    }
}

#[test]
fn resume_in_a_prompt_or_batch_command_is_ignored() {
    let s = Session::new();
    mkdir(s.proj.join("my project"));
    for args in [
        "explain resume",
        "-- resume",
        "-C . explain resume",
        "-C . exec resume",
        "--cd my project explain resume",
        "-C my project exec resume",
        "exec resume",
        "e --remote unix:///s resume",
        "review resume",
        "-p resume",
    ] {
        s.tui(args).check(0);
    }
    s.resume()
        .env("TEST_TUIS", format!("601 ?? codex resume {C}"))
        .ok();
}

#[test]
fn tui_switched_to_another_session_after_resume() {
    let s = Session::new();
    let sb = &s.sb;
    sb.pane(
        BLOCK_B,
        &[row!(
            "502.2",
            2,
            kind = "codex",
            state = "run",
            apid = 601,
            sid = B
        )],
    );
    s.tui("resume").check(0);
}

#[test]
fn reading_codex_history_does_not_hold_a_session() {
    let s = Session::new();
    let sb = &s.sb;
    s.resume().env("TEST_HOLDERS", "p101\nf3\nar").ok();
    let r = s
        .resume()
        .env(
            "TEST_HOLDERS",
            "p101\nf3\nar\np202\nf4\nar\nf5\nau\np303\nf8\naw",
        )
        .run();
    excludes(&r.err, "pid 101");
    contains(&r.err, "pid 202");
    contains(&r.err, "pid 303");
    refused(r);
    write(
        sb.home
            .join(format!(".gemini/antigravity-cli/presence/{B}.lock")),
        "",
    );
    sb.records(&[row!("h1.1", 1, kind = "agy", sid = B)]);
    refused(
        sb.core(&["resume", B])
            .env("TEST_HOLDERS", "p101\nf3\nar")
            .run(),
    );
}

#[test]
fn a_typed_resume_elsewhere_is_refused_before_the_hook() {
    let s = Session::new();
    let sb = &s.sb;
    let pid = process::id();
    sb.pane(
        BLOCK_B,
        &[row!(
            format!("{pid}.3"),
            2,
            state = "run",
            spid = pid,
            cmd = format!("codex resume {C}")
        )],
    );
    let r = s.resume().run();
    contains(&r.err, "It is running in: pane bbbbbbbb");
    refused(r);
    s.only_history();
}

#[test]
fn different_prefix_can_resume_while_another_is_being_checked() {
    let s = Session::new();
    s.parallel(A, &A[..8]);
}

#[test]
fn full_ids_with_the_same_prefix_can_resume_in_parallel() {
    let s = Session::new();
    let id = format!("{}4", &C[..35]);
    s.parallel(&id, &id);
}

#[test]
fn prefix_must_still_identify_the_locked_session() {
    let s = Session::new();
    let sb = &s.sb;
    let other = row!("h2.2", 2, kind = "codex", sid = format!("{}4", &C[..35]));
    for (rows, code, msg) in [
        (
            vec![s.history.clone(), other.clone()],
            2,
            "more than one session",
        ),
        (vec![other], 1, "could not lock"),
    ] {
        sb.records(std::slice::from_ref(&s.history));
        let guard = lock(sb.session_lock(), None);
        let mut child = sb.core(&["resume", &C[..8]]).start();
        child.still_waiting();
        sb.records(&rows);
        drop(guard);
        let r = child.finish().check(code);
        assert_eq!(r.out, "");
        contains(&r.err, msg);
    }
}

#[test]
fn unavailable_pane_lock_never_rewrites_the_record_or_launches() {
    let s = Session::new();
    let sb = &s.sb;
    mkdir(sb.pane_lock());
    let before = sb.history();
    let r = s.resume().run().check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "could not lock");
    assert_eq!(sb.history(), before);
}

#[test]
fn unavailable_resume_lock_refuses_without_claiming() {
    let s = Session::new();
    let sb = &s.sb;
    mkdir(sb.session_lock());
    let r = s.resume().run().check(1);
    assert_eq!(r.out, "");
    contains(&r.err, "could not lock the session");
    s.prefilled();
}

#[test]
fn concurrent_prefix_and_full_id_claim_only_once() {
    let s = Session::new();
    let sb = &s.sb;
    let other = sb.command("/bin/sleep").arg("30").start();
    let callers = [(BLOCK_A, process::id(), C), (BLOCK_B, other.pid(), &C[..8])];
    for (block, pid, arg) in callers {
        sb.pane(
            block,
            &[
                s.history.clone(),
                row!(
                    format!("{pid}.2"),
                    2,
                    state = "run",
                    spid = pid,
                    cmd = format!("rxr resume {arg}")
                ),
            ],
        );
    }
    let guard = lock(sb.session_lock(), None);
    let children = callers.map(|(block, pid, arg)| {
        sb.core(&["resume", arg])
            .env("REX_BLOCK", block)
            .env("RXR_SPID", pid.to_string())
            .start()
    });
    drop(guard);
    let mut results = children.map(Running::finish);
    results.sort_by_key(|r| r.code);
    let [winner, loser] = results;
    assert!(winner.check(0).out.starts_with("X\t"));
    refused(loser);
    for (block, _, _) in callers {
        assert_eq!(sb.read_rows(block).len(), 1);
    }
}

#[test]
fn ctrl_c_while_sending_the_launch_restores_the_previous_row() {
    let s = Session::new();
    let sb = &s.sb;
    let (_reader, writer) = full_pipe();
    let child = Running(
        s.resume()
            .stdout(writer)
            .stderr(Stdio::piped())
            .stdin(Stdio::null())
            .spawn()
            .unwrap(),
    );
    wait_for(|| sb.rows()[0][0] == "777.2");
    s.cancel(child);
}

#[test]
fn ctrl_c_during_check() {
    let s = Session::new();
    s.cancel(s.paused());
}

#[test]
fn ctrl_c_interrupts_the_legacy_whole_file_lock_wait() {
    let s = Session::new();
    let sb = &s.sb;
    let guard = lock(sb.session_lock(), None);
    let mut child = s.resume().start();
    child.still_waiting();
    child.signal(libc::SIGINT);
    let start = Instant::now();
    assert_eq!(child.finish().check(130).out, "");
    assert!(start.elapsed() < Duration::from_secs(2));
    drop(guard);
    s.prefilled();
}

#[test]
fn start_published_during_probe_with_unknown_identity_blocks_launch() {
    let s = Session::new();
    let child = s.paused();
    let path = s.publish();
    s.release();
    s.blocked(child, path);
}

#[test]
fn start_published_during_pane_lock_wait_preserves_history_and_evidence() {
    let s = Session::new();
    let sb = &s.sb;
    let guard = lock(sb.pane_lock(), None);
    let mut child = s.paused();
    s.release();
    child.still_waiting();
    let path = s.publish();
    drop(guard);
    s.blocked(child, path);
}

#[test]
fn any_failed_resume_leaves_no_row() {
    let s = Session::new();
    let sb = &s.sb;
    assert_eq!(
        sb.core(&["resume", "deadbeef-not-a-session"])
            .env("RXR_SPID", "777")
            .run()
            .check(1)
            .out,
        ""
    );
    s.prefilled();
    sb.records(std::slice::from_ref(&s.command));
    sb.core(&["resume", "x"])
        .env("RXR_SPID", "778")
        .run()
        .check(1);
    assert_eq!(sb.history(), s.command + "\n");
}

fn writers() -> Sandbox {
    let sb = Sandbox::new();
    sb.fake(
        "ps",
        r#"#!/bin/sh
case "$4" in
  "$TEST_PID") echo '4000100 /bin/pi' ;;
  4000100) : > "$HOME/ready-$TEST_PID"; echo '1 /bin/zsh' ;;
  *) echo "$TEST_PID /bin/helper" ;;
esac
"#,
    );
    sb
}

fn writer(sb: &Sandbox, pid: u32, sid: &str) -> Running {
    let mut child = sb
        .core(&["hook", "pi", "start"])
        .env("TEST_PID", pid.to_string())
        .start();
    child.send(&json!({"session_id":sid,"cwd":"/w"}).to_string());
    child.0.stdin.take();
    child
}

#[test]
fn concurrent_writers_lose_nothing() {
    let sb = writers();
    let guard = lock(sb.pane_lock(), None);
    let expected: Vec<_> = (0..5)
        .map(|i| (1000 + i, format!("{i:08}-0000-4000-8000-000000000000")))
        .collect();
    let mut children: Vec<_> = expected
        .iter()
        .map(|(pid, sid)| writer(&sb, *pid, sid))
        .collect();
    wait_for(|| {
        expected
            .iter()
            .all(|(pid, _)| sb.home.join(format!("ready-{pid}")).exists())
    });
    assert!(children
        .iter_mut()
        .all(|c| c.0.try_wait().unwrap().is_none()));
    drop(guard);
    for child in children {
        child.finish().quiet();
    }
    let rows = sb.rows();
    assert_eq!(rows.len(), expected.len());
    for (pid, sid) in expected {
        assert!(rows.iter().any(|r| r[8] == pid.to_string() && r[6] == sid));
    }
}

#[test]
fn writer_waits_for_lock_before_reading() {
    let sb = writers();
    let guard = lock(sb.pane_lock(), None);
    let mut child = writer(&sb, 1234, A);
    wait_for(|| sb.home.join("ready-1234").exists());
    child.still_waiting();
    assert!(!sb.path(BLOCK_A).exists());
    sb.records(&[row!("h1.1", 1, kind = "pi", sid = B)]);
    drop(guard);
    child.finish().quiet();
    assert_eq!(
        sb.rows().iter().map(|r| r[6].as_str()).collect::<Vec<_>>(),
        [B, A]
    );
}

#[test]
fn a_lock_held_too_long_is_given_up() {
    let sb = writers();
    let _guard = lock(sb.pane_lock(), None);
    let start = Instant::now();
    writer(&sb, 1234, A).finish().quiet();
    assert!(start.elapsed() >= Duration::from_millis(1900));
    assert_eq!(sb.rows().len(), 1);
    assert_eq!(sb.rows()[0][6], A);
    assert_eq!(mode(sb.pane_lock()), 0o600);
}

#[test]
fn gc_takes_the_lock_file_with_the_record() {
    let sb = writers();
    writer(&sb, 1234, A).finish().quiet();
    assert!(sb.path(BLOCK_A).is_file());
    assert_eq!(mode(sb.pane_lock()), 0o600);
    let mark = sb.state.join(".closed/rxrtest-aaaaaaaa");
    write(&mark, "1\n");
    sb.fake(
        "rex",
        r###"#!/bin/sh
case " $* " in
  *" block ls "*) echo '{"blocks":[{"block_id":"%s"}]}' ;;
  *" ls "*) echo '{"sessions":[{"session_id":"S"}]}' ;;
  *) exit 1 ;;
esac
"###
        .replace("%s", BLOCK_B),
    );
    sb.core(&["gc"]).run().quiet();
    assert!(!sb.path(BLOCK_A).exists() && !sb.pane_lock().exists() && !mark.exists());
}
