use super::*;
type Client<'a> = (u32, &'a str, &'a str, &'a Path);
fn tui(slot: u32, dir: &Path) -> Client<'_> {
    (slot, "ttys001", "/opt/bin/codex", dir)
}

fn pair(dir: &Path) -> [Client<'_>; 2] {
    [tui(601, dir), tui(602, dir)]
}

#[derive(Default)]
struct Reports<'a> {
    a: Vec<Value>,
    b: Vec<Value>,
    delayed: bool,
    timeout: bool,
    pending: bool,
    parent: u32,
    before: Option<&'a dyn Fn()>,
}

struct Panes {
    sb: Sandbox,
    a: PathBuf,
    b: PathBuf,
    clients: [Running; 2],
}

impl Panes {
    fn new() -> Self {
        let sb = Sandbox::new();
        let a = sb.home.join("a");
        let b = sb.home.join("b");
        mkdir(&a);
        mkdir(&b);
        symlink(&b, sb.home.join("b-link")).unwrap();
        let clients = std::array::from_fn(|_| sb.command("/bin/sleep").arg("120").start());
        Self { sb, a, b, clients }
    }

    fn pid(&self, slot: u32) -> u32 {
        match slot {
            601 | 602 => self.clients[(slot - 601) as usize].pid(),
            _ => slot,
        }
    }

    fn report(&self, slot: u32, sid: &str) -> Value {
        json!({"program":"codex","owner":{"pid":self.pid(slot),"name":"codex"},"command":["/opt/bin/codex","resume",sid],"chosen":true})
    }

    fn probes(&self, clients: &[Client], parent: u32) {
        let mut ps = String::from(
            r#"#!/bin/sh
case "$1:$2:$4" in
 -A:*) cat "$HOME/table" ;;
 -o:pid=,tty=,args=:*) cat "$HOME/args" ;;
 -o:pid=,tty=,lstart=:*) cat "$HOME/identities" ;;
 -o:ppid=,comm=:501|-o:ppid=,comm=:502) echo "1 /bin/zsh" ;;
"#,
        );
        let mut table = String::new();
        let mut args = String::new();
        // The shells of the recorded panes are gone. Real processes may have their PIDs.
        let mut ids = String::from(
            "501 ttys001 Fri Dec 18 10:00:00 2026\n502 ttys001 Fri Dec 18 10:00:00 2026\n",
        );
        let mut dirs = String::new();
        for &(slot, tty, argv, cwd) in clients {
            let pid = self.pid(slot);
            table += &format!("{pid} {}\n", argv.split_whitespace().next().unwrap());
            args += &format!("{pid} {tty} {argv}\n");
            ids += &format!("{pid} {tty} Fri Dec 18 10:00:00 2026\n");
            dirs += &format!("p{pid}\nfcwd\nn{}\n", cwd.display());
            ps += &format!(
                " -o:ppid=,comm=:{pid}) echo '{} /opt/bin/codex' ;;\n",
                500 + slot % 10
            );
        }
        let parent = if parent == 0 { 800 } else { self.pid(parent) };
        ps += &format!(
            r#" -o:ppid=,comm=:800) echo '1 /u/.codex/app-server-daemon/codex' ;;
 -o:ppid=,comm=:650) echo '1 /Applications/Codex.app/Contents/Resources/codex' ;;
 -o:ppid=,comm=:*) echo '{parent} /bin/sh' ;;
esac
"#
        );
        for (name, contents) in [
            ("table", table),
            ("args", args),
            ("identities", ids),
            ("dirs", dirs),
        ] {
            write(self.sb.home.join(name), contents);
        }
        self.sb.fake("ps", ps);
        self.sb.fake(
            "lsof",
            "#!/bin/sh\n[ \"$1 $2\" = \"-b -w\" ] || exit 1\ncat \"$HOME/dirs\"\n",
        );
    }

    fn start(&self, clients: &[Client], cwd: &Path, reports: Reports, expected: Option<&str>) {
        let sb = &self.sb;
        sb.records(&[row!("501.1", T1, spid = 501)]);
        sb.pane(
            BLOCK_B,
            &[row!(
                "502.1",
                T1,
                spid = 502,
                state = "run",
                code = "-",
                cmd = "codex",
                n = 2
            )],
        );
        self.probes(clients, reports.parent);
        for (block, records) in [(BLOCK_A, reports.a), (BLOCK_B, reports.b)] {
            write_json(sb.home.join(block), json!({"records":records}));
        }
        let release = sb.home.join("release");
        let queried = sb.home.join("queried");
        remove(&release);
        remove(&queried);
        sb.fake(
            "rex",
            r###"#!/bin/sh
[ "$PWD" = / ] || exit 2
[ "$4 $5 $6 $8" = "block call -s -b" ] && [ "$7" = "$9" ] || exit 2
if [ "$9" = block:rxrtest-aaaaaaaa ] && [ "$TIMEOUT_A" = 1 ]; then exec sleep 5; fi
if [ "${10}" = program_resume_records ]; then
    if [ "$9" = block:rxrtest-bbbbbbbb ]; then echo "$PPID" >> "$HOME/queried"; fi
    if [ ! -e "$HOME/release" ]; then
        echo '{"records":[]}'
        exit
    fi
fi
cat "$HOME/$9"
"###,
        );
        if !reports.delayed && reports.before.is_none() {
            write(&release, "");
        }
        sb.core(&["hook", "codex", "start"])
            .env("TIMEOUT_A", if reports.timeout { "1" } else { "0" })
            .feed(&json!({"session_id":C,"cwd":cwd}).to_string())
            .quiet();
        let dir = sb.state.join(".pending");
        let attempts = pending_files(&dir);
        if reports.pending {
            assert_eq!(attempts.len(), 1);
        }
        if let Some(path) = attempts.first() {
            assert_eq!(attempts.len(), 1);
            wait_for(|| queried.metadata().is_ok_and(|m| m.len() > 0));
            if let Some(before) = reports.before {
                before();
            }
            write(&release, "");
            let worker = read(&queried).lines().next().unwrap().parse().unwrap();
            if reports.pending {
                wait_for(|| !alive(worker) || read(&queried).lines().count() >= 3);
                assert!(path.exists());
                remove(path);
            } else {
                wait_for(|| !path.exists());
            }
            wait_for(|| !alive(worker));
        }
        let hits: Vec<_> = [BLOCK_A, BLOCK_B]
            .into_iter()
            .flat_map(|block| {
                sb.read_rows(block)
                    .into_iter()
                    .filter(|r| r[5..7] == ["codex", C])
                    .map(move |_| block)
            })
            .collect();
        assert_eq!(
            hits,
            expected.into_iter().collect::<Vec<_>>(),
            "{clients:?}"
        );
    }

    fn check(&self, clients: &[Client], cwd: &Path, expected: Option<&str>) {
        self.start(clients, cwd, Reports::default(), expected);
    }

    fn delayed(&self) {
        self.start(
            &pair(&self.b),
            &self.b,
            Reports {
                delayed: true,
                b: vec![self.report(602, C)],
                ..Default::default()
            },
            Some(BLOCK_B),
        );
    }

    fn replace(&self, rows: &[String]) {
        let before = || self.sb.pane(BLOCK_B, rows);
        self.start(
            &pair(&self.a),
            &self.a,
            Reports {
                b: vec![self.report(602, C)],
                before: Some(&before),
                pending: true,
                ..Default::default()
            },
            None,
        );
        assert_eq!(read(self.sb.path(BLOCK_B)), rows.join("\n") + "\n");
    }
}

#[test]
fn exec_without_a_tty_is_ignored() {
    let p = Panes::new();
    p.check(
        &[(701, "??", "/opt/bin/codex exec --json hi", &p.a)],
        &p.a,
        None,
    );
}

#[test]
fn exec_with_a_tty_is_ignored() {
    let p = Panes::new();
    for args in ["exec hi", "-m o3 e hi", "review"] {
        p.check(
            &[(701, "ttys001", &format!("/opt/bin/codex {args}"), &p.a)],
            &p.a,
            None,
        );
    }
}

#[test]
fn one_tui_and_execs_is_recorded() {
    let p = Panes::new();
    p.check(
        &[
            (
                601,
                "ttys001",
                "/opt/bin/codex -c k=v --yolo fix this",
                &p.a,
            ),
            (702, "??", "/opt/bin/codex exec hi", &p.b),
            (703, "ttys001", "/opt/bin/codex -p work exec hi", &p.b),
        ],
        &p.a,
        Some(BLOCK_A),
    );
}

#[test]
fn one_tui_elsewhere_is_skipped() {
    let p = Panes::new();
    p.check(&[tui(601, &p.a)], &p.b, None);
    p.check(&[tui(601, &p.a)], &p.a, Some(BLOCK_A));
}

#[test]
fn a_remote_exec_leaves_daemon_sessions_unrecorded() {
    let p = Panes::new();
    for args in [
        "exec --remote unix:///s hi",
        "--remote=ws://h:1 e hi",
        "exec resume --last --remote unix:///s",
    ] {
        p.check(
            &[
                tui(601, &p.a),
                (701, "??", &format!("/opt/bin/codex {args}"), &p.b),
            ],
            &p.a,
            None,
        );
    }
    p.check(
        &[
            (601, "ttys001", "/opt/bin/codex --remote unix:///s", &p.a),
            (701, "??", "/opt/bin/codex exec hi", &p.b),
        ],
        &p.a,
        Some(BLOCK_A),
    );
}

#[test]
fn resume_is_a_tui() {
    let p = Panes::new();
    p.check(
        &[(602, "ttys001", "/opt/bin/codex resume --last", &p.b)],
        &p.b,
        Some(BLOCK_B),
    );
}

#[test]
fn two_tuis_pick_the_one_in_the_session_dir() {
    let p = Panes::new();
    p.check(
        &[tui(601, &p.a), tui(602, &p.b)],
        &p.sb.home.join("b-link"),
        Some(BLOCK_B),
    );
}

#[test]
fn two_tuis_in_the_same_dir_are_skipped() {
    let p = Panes::new();
    p.start(
        &pair(&p.a),
        &p.a,
        Reports {
            pending: true,
            ..Default::default()
        },
        None,
    );
}

#[test]
fn delayed_match_from_detached_worker_prefills_on_restart() {
    let p = Panes::new();
    p.delayed();
    let rows = p.sb.read_rows(BLOCK_B);
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][0], "502.1");
    assert_eq!(
        rows[0][5..10],
        [
            "codex",
            C,
            "502",
            &p.pid(602).to_string(),
            p.b.to_str().unwrap()
        ]
    );
    for cmd in ["boot", "ui"] {
        contains(
            &p.sb.core(&[cmd]).env("REX_BLOCK", BLOCK_B).ok().out,
            &format!("Z\trxr resume {C}"),
        );
    }
}

#[test]
fn delayed_first_turn_survives_normal_exit() {
    let p = Panes::new();
    p.delayed();
    p.sb.shell("source \"$RXR_ZSH\"; _rxr_finish 502.1 0")
        .env("REX_BLOCK", BLOCK_B)
        .ok();
    let rows = p.sb.read_rows(BLOCK_B);
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][3..7], ["exit", "0", "codex", C]);
    contains(
        &p.sb.core(&["ui"]).env("REX_BLOCK", BLOCK_B).ok().out,
        &format!("Z\trxr resume {C}"),
    );
    excludes(
        &p.sb.core(&["boot"]).env("REX_BLOCK", BLOCK_B).ok().out,
        "Z\t",
    );
}

#[test]
fn same_dir_uses_the_session_reported_by_that_panes_tui() {
    let p = Panes::new();
    p.start(
        &pair(&p.a),
        &p.a,
        Reports {
            a: vec![p.report(601, A)],
            b: vec![p.report(602, C)],
            delayed: true,
            ..Default::default()
        },
        Some(BLOCK_B),
    );
    assert!(p.sb.state.join(".seen-codex").is_file());
    for (key, value) in [
        ("owner", p.report(601, C)["owner"].clone()),
        ("source", json!("detected")),
        ("chosen", json!(false)),
        ("command", json!(["codex", "exec", C])),
        ("command", json!(format!("codex resume {C}"))),
    ] {
        let mut report = p.report(602, C);
        report[key] = value;
        p.start(
            &pair(&p.a),
            &p.a,
            Reports {
                b: vec![report],
                pending: true,
                ..Default::default()
            },
            None,
        );
    }
}

#[test]
fn same_dir_one_pane_times_out_but_the_other_matches() {
    let p = Panes::new();
    p.start(
        &pair(&p.a),
        &p.a,
        Reports {
            b: vec![p.report(602, C)],
            timeout: true,
            ..Default::default()
        },
        Some(BLOCK_B),
    );
}

#[test]
fn same_dir_late_report_preserves_the_shells_new_command() {
    let p = Panes::new();
    p.replace(&[
        row!("502.1", T1, spid = 502),
        row!(
            "502.2",
            T2,
            spid = 502,
            state = "run",
            code = "-",
            cmd = "sleep 30"
        ),
    ]);
}

#[test]
fn same_dir_late_report_cannot_replace_a_new_session_in_the_same_tui() {
    let p = Panes::new();
    p.replace(&[row!(
        "502.1",
        T1,
        spid = 502,
        apid = p.pid(602),
        state = "run",
        code = "-",
        kind = "codex",
        sid = A
    )]);
}

#[test]
fn same_dir_conflicting_reports_are_skipped() {
    let p = Panes::new();
    p.start(
        &pair(&p.a),
        &p.a,
        Reports {
            a: vec![p.report(601, C)],
            b: vec![p.report(602, C)],
            pending: true,
            ..Default::default()
        },
        None,
    );
}

#[test]
fn same_dir_ignores_a_report_from_a_live_pid_that_lost_its_tty() {
    let p = Panes::new();
    let detach = || p.probes(&[(601, "??", "/opt/bin/codex", &p.a), tui(602, &p.a)], 800);
    p.start(
        &pair(&p.a),
        &p.a,
        Reports {
            a: vec![p.report(601, C)],
            b: vec![p.report(602, C)],
            before: Some(&detach),
            ..Default::default()
        },
        Some(BLOCK_B),
    );
}

#[test]
fn cd_is_the_tui_dir() {
    let p = Panes::new();
    for opt in ["-C ", "-C", "-C=", "--cd ", "--cd="] {
        for dir in [p.b.to_str().unwrap(), "../b", "../b-link"] {
            let argv = format!("/opt/bin/codex -m o3 {opt}{dir}");
            let clients = [(601, "ttys001", argv.as_str(), p.a.as_path())];
            p.check(&clients, &p.b, Some(BLOCK_A));
            p.check(&clients, &p.a, None);
        }
    }
}

#[test]
fn cd_with_spaces_uses_the_real_longer_directory() {
    let p = Panes::new();
    let short = p.a.join("my");
    let target = p.a.join("my project");
    mkdir(&short);
    mkdir(&target);
    for args in [
        "-C my project",
        &format!("--cd={}", target.display()),
        "-Cmy project -m o3",
        &format!("--cd my project resume {C}"),
    ] {
        let argv = format!("/opt/bin/codex {args}");
        let clients = [(601, "ttys001", argv.as_str(), p.a.as_path())];
        p.check(&clients, &target, Some(BLOCK_A));
        p.check(&clients, &short, None);
    }
}

#[test]
fn cd_with_spaces_and_direct_launch_need_the_pane_report() {
    let p = Panes::new();
    let target = p.a.join("my project");
    mkdir(&target);
    let clients = [
        (
            601,
            "ttys001",
            "/opt/bin/codex -C my project",
            p.a.as_path(),
        ),
        tui(602, &target),
    ];
    p.start(
        &clients,
        &target,
        Reports {
            a: vec![p.report(601, C)],
            ..Default::default()
        },
        Some(BLOCK_A),
    );
    p.start(
        &clients,
        &target,
        Reports {
            pending: true,
            ..Default::default()
        },
        None,
    );
}

#[test]
fn two_tuis_one_with_cd_to_the_session_dir() {
    let p = Panes::new();
    let argv = format!("/opt/bin/codex --cd {}", p.b.display());
    let mut clients = [
        (601, "ttys001", argv.as_str(), p.a.as_path()),
        tui(602, &p.a),
    ];
    p.check(&clients, &p.b, Some(BLOCK_A));
    p.check(&clients, &p.a, Some(BLOCK_B));
    clients[1] = tui(602, &p.b);
    p.start(
        &clients,
        &p.b,
        Reports {
            pending: true,
            ..Default::default()
        },
        None,
    );
}

#[test]
fn a_worktree_tui_never_matches() {
    let p = Panes::new();
    for arg in ["--worktree", "--worktree=x"] {
        let argv = format!("/opt/bin/codex {arg}");
        let client = (601, "ttys001", argv.as_str(), p.a.as_path());
        p.check(&[client], &p.a, None);
        p.check(&[client, tui(602, &p.a)], &p.a, Some(BLOCK_B));
    }
}

#[test]
fn words_after_double_dash_are_the_prompt() {
    let p = Panes::new();
    p.check(
        &[(
            601,
            "ttys001",
            &format!("/opt/bin/codex -- -C {} --worktree", p.b.display()),
            &p.a,
        )],
        &p.a,
        Some(BLOCK_A),
    );
}

#[test]
fn a_codex_above_the_hook_wins() {
    let p = Panes::new();
    p.start(
        &pair(&p.a),
        &p.a,
        Reports {
            parent: 602,
            ..Default::default()
        },
        Some(BLOCK_B),
    );
}

#[test]
fn an_exec_above_the_hook_records_nothing() {
    let p = Panes::new();
    let clients = [tui(601, &p.a), (701, "??", "/opt/bin/codex exec hi", &p.a)];
    for parent in [701, 650] {
        p.start(
            &clients,
            &p.a,
            Reports {
                parent,
                ..Default::default()
            },
            None,
        );
    }
    p.check(&clients, &p.a, Some(BLOCK_A));
}

fn notes(sb: &Sandbox) -> Vec<String> {
    let stamp = Regex::new(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (.*)$").unwrap();
    read(sb.state.join(".hook-log"))
        .lines()
        .map(|l| stamp.captures(l).unwrap()[1].to_owned())
        .collect()
}

#[test]
fn a_timeout_in_the_codex_hook_is_noted() {
    let sb = Sandbox::new();
    sb.records(&[row!("501.1", T1, spid = 501)]);
    let before = sb.history();
    sb.fake(
        "ps",
        r###"#!/bin/sh
if [ "$1" = -A ]; then echo '601 /opt/bin/codex'
elif [ "$2" = pid=,tty=,args= ]; then echo '601 ttys001 /opt/bin/codex'
fi
"###,
    );
    sb.fake("lsof", "#!/bin/sh\nexec sleep 10\n");
    sb.core(&["hook", "codex", "start"])
        .feed(&json!({"session_id":C,"cwd":sb.home}).to_string())
        .quiet();
    assert_eq!(notes(&sb), ["hook codex start: TimeoutExpired"]);
    assert_eq!(sb.history(), before);
    assert_eq!(mode(sb.state.join(".hook-log")), 0o600);
}

#[test]
fn a_ps_timeout_is_noted() {
    let sb = Sandbox::new();
    sb.fake("ps", "#!/bin/sh\nexec sleep 10\n");
    sb.core(&["hook", "pi", "start"])
        .feed(&json!({"session_id":C}).to_string())
        .quiet();
    assert_eq!(notes(&sb), ["ps -o ppid=,comm=: TimeoutExpired"]);
}

#[test]
fn the_log_rotates_past_64_kb() {
    let sb = Sandbox::new();
    let old = ("x".repeat(70) + "\n").repeat(1000);
    write(sb.state.join(".hook-log"), &old);
    for _ in 0..2 {
        sb.core(&["hook", "codex", "start"]).feed("{").quiet();
    }
    assert_eq!(notes(&sb), ["hook codex start: JSONDecodeError"; 2]);
    assert_eq!(read(sb.state.join(".hook-log.old")), old);
    excludes(&sb.core(&["ui", "-a"]).ok().err, "xxxx");
}

#[test]
fn a_note_is_one_line() {
    let sb = Sandbox::new();
    sb.core(&["hook", "codex", "st\nart"]).feed("{").quiet();
    assert_eq!(notes(&sb), ["hook codex st art: JSONDecodeError"]);
}

#[test]
fn a_note_never_raises() {
    let sb = Sandbox::new();
    let blocker = sb.root.join("file");
    write(&blocker, "");
    sb.core(&["hook", "codex", "start"])
        .env("XDG_STATE_HOME", &blocker)
        .feed("{")
        .quiet();
    assert!(!blocker.join("rxr").exists());
}
