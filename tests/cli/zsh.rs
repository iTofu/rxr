use super::*;
use std::os::unix::process::CommandExt;
const RUN: &str = r#"
source "$RXR_ZSH"
for c rc in "$@"; do
  _rxr_preexec "$c" "$c" "$c"
  [[ -n $_rxr_cur ]] && _rxr_finish $_rxr_cur $rc
  _rxr_cur=
done
"#;
const PROBE: &str = r#"source "$RXR_ZSH"; print ${+_rxr_file}"#;

fn commands(sb: &Sandbox, args: &[&str]) -> Vec<Vec<String>> {
    sb.shell(RUN).args(args).ok();
    sb.rows()
}

fn column(rows: &[Vec<String>], i: usize) -> Vec<&str> {
    rows.iter().map(|r| r[i].as_str()).collect()
}

#[test]
fn keeps_the_newest_three_commands() {
    let sb = Sandbox::new();
    let rows = commands(
        &sb,
        &[
            "echo 0", "0", "echo 1", "0", "echo 2", "0", "echo 3", "0", "echo 4", "1",
        ],
    );
    assert_eq!(column(&rows, 12), ["echo 2", "echo 3", "echo 4"]);
    assert_eq!(rows[2][4], "1");
    for row in rows {
        assert_eq!(row.len(), 14);
        assert_eq!(row[13], "1");
        assert_eq!(row[3], "exit");
        assert!(row[1].parse::<u64>().unwrap().abs_diff(now()) < 60);
        matches(&row[0], r"^\d+\.\d+$");
    }
}

#[test]
fn same_command_same_dir_is_one_row() {
    let sb = Sandbox::new();
    let rows = commands(
        &sb,
        &["git status", "0", "git status", "1", "git status", "0"],
    );
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][12..], ["git status", "3"]);
    assert_eq!(rows[0][3..5], ["exit", "0"]);
}

#[test]
fn same_command_other_dir_stays_apart() {
    let sb = Sandbox::new();
    let a = sb.root.join("a");
    let b = sb.root.join("b");
    mkdir(&a);
    mkdir(&b);
    let script = RUN.replace(
        "  _rxr_preexec",
        "  [[ $c == 'cd '* ]] && { eval $c; continue }\n  _rxr_preexec",
    );
    let mut cmd = sb.shell(&script);
    for dir in [&a, &b, &a] {
        cmd.arg(format!("cd {}", dir.display()))
            .args(["0", "make", "0"]);
    }
    cmd.ok();
    let rows = sb.rows();
    assert_eq!(column(&rows, 9), [b.to_str().unwrap(), a.to_str().unwrap()]);
    assert_eq!(column(&rows, 13), ["1", "2"]);
}

#[test]
fn distinct_commands_capped_at_three() {
    let sb = Sandbox::new();
    let mut cmd = sb.shell(RUN);
    for letter in "abacda".chars() {
        cmd.arg(format!("echo {letter}")).arg("0");
    }
    cmd.ok();
    let rows = sb.rows();
    assert_eq!(column(&rows, 12), ["echo c", "echo d", "echo a"]);
    assert_eq!(column(&rows, 13), ["1", "1", "3"]);
}

#[test]
fn merge_is_literal_and_carries_old_counts() {
    let sb = Sandbox::new();
    sb.records(&[
        row!(
            "h1.1",
            100,
            spid = 1,
            cwd = sb.home.display(),
            cmd = "ls",
            n = 4
        ),
        row!("1.2", 101, spid = 1, cwd = sb.home.display(), cmd = "ls *"),
    ]);
    let rows = commands(&sb, &["ls", "0", "ls ?", "0"]);
    assert_eq!(column(&rows, 12), ["ls *", "ls", "ls ?"]);
    assert_eq!(rows[0].len(), 13);
    assert_eq!(rows[1][13], "5");
    assert_eq!(rows[2][13], "1");
}

#[test]
fn last_record_without_newline_survives_next_command() {
    let sb = Sandbox::new();
    let previous = row!("111.1", 100, cmd = "make", cwd = sb.home.display());
    write(sb.path(BLOCK_A), &previous);
    assert_eq!(commands(&sb, &["ls", "0"])[0].join("\t"), previous);
}

#[test]
fn at_most_ten_rows() {
    let sb = Sandbox::new();
    let mut cmd = sb.shell(RUN);
    for i in 0..12 {
        cmd.arg(format!("aider --n {i}")).arg("0");
    }
    cmd.ok();
    let rows = sb.rows();
    assert_eq!(rows.len(), 10);
    assert_eq!(rows[9][12], "aider --n 11");
    assert_eq!(column(&rows, 5), ["aider"; 10]);
}

#[test]
fn leading_space_and_rxr_are_not_recorded() {
    let sb = Sandbox::new();
    assert_eq!(
        column(
            &commands(
                &sb,
                &[" secret thing", "0", "rxr -a", "0", "rxr resume x", "0"]
            ),
            12
        ),
        ["rxr resume x"]
    );
}

#[test]
fn signal_is_recorded() {
    let sb = Sandbox::new();
    assert_eq!(
        commands(&sb, &["sleep 100", "143"])[0][3..5],
        ["sig", "143"]
    );
}

#[test]
fn state_dir_is_private_and_xdg() {
    let sb = Sandbox::new();
    sb.shell(RUN).ok();
    assert_eq!(mode(&sb.state), 0o700);
    assert!(sb.state.starts_with(sb.root.join("xdg")));
}

#[test]
fn relative_xdg_state_home_is_ignored() {
    let sb = Sandbox::new();
    sb.shell(RUN)
        .args(["ls", "0"])
        .env("XDG_STATE_HOME", "relative/dir")
        .ok();
    assert!(sb.home.join(".local/state/rxr/rxrtest-aaaaaaaa").is_file());
}

#[test]
fn only_interactive_rex_shells() {
    let sb = Sandbox::new();
    assert_eq!(
        sb.command("/bin/zsh")
            .args(["-fc", PROBE])
            .env("RXR_ZSH", &sb.zsh)
            .ok()
            .out,
        "0\n"
    );
    assert_eq!(sb.shell(PROBE).env_remove("REX_BLOCK").ok().out, "0\n");
    assert_eq!(sb.shell(PROBE).ok().out, "1\n");
}

#[test]
fn odd_block_id_is_not_a_pane() {
    let sb = Sandbox::new();
    for block in [
        "block:../escape",
        "block:a.b",
        "block:-x",
        "block:",
        "rxrtest-aaaaaaaa",
    ] {
        assert_eq!(sb.shell(PROBE).env("REX_BLOCK", block).ok().out, "0\n");
    }
    assert!(!sb.state.exists());
}

#[test]
fn runs_the_built_core_next_to_the_shell_script() {
    let sb = Sandbox::new();
    assert!(fs::read(CORE).unwrap() == fs::read(&sb.core).unwrap());
    assert_eq!(sb.core(&["version"]).ok().out, VERSION);
    sb.fake("rxr-core", "#!/bin/sh\nexit 42\n");
    let r = sb
        .shell(r#"source "$RXR_ZSH"; print -r -- $_rxr_bin; rxr --version"#)
        .env("PATH", &sb.bin)
        .ok();
    assert_eq!(r.out, format!("{}\n{VERSION}", sb.core.display()));
}

#[test]
fn core_keeps_the_name_of_a_symlinked_dir() {
    let sb = Sandbox::new();
    let link = sb.root.join("opt");
    symlink(sb.core.parent().unwrap(), &link).unwrap();
    let r = sb
        .shell(r#"source "$LINK/rxr.zsh"; print -r -- $_rxr_bin"#)
        .env("LINK", &link)
        .ok();
    assert_eq!(r.out.trim(), link.join("rxr-core").to_str().unwrap());
}

#[test]
fn setup_and_config_go_to_the_core() {
    let sb = Sandbox::new();
    let fake = sb.fake("fake-core", "#!/bin/sh\nprintf \"%s|\" \"$@\"; echo\n");
    let r = sb
        .shell(r#"source "$RXR_ZSH"; _rxr_bin=$FAKE; rxr setup --remove; rxr config get lang"#)
        .env("FAKE", fake)
        .ok();
    assert_eq!(r.out, "setup|--remove|\nconfig|get|lang|\n");
}

#[test]
fn rex_restore_wrapper() {
    let sb = Sandbox::new();
    let r = sb
        .command("/bin/zsh")
        .args([
            "-fic",
            r###"
source "$RXR_ZSH"
f=( "${(@ps:	:)$(<$_rxr_file)}" )
print -r -- "$f[4]|$f[8]|$f[13]|$$"
_rxr_boot_check
f=( "${(@ps:	:)$(<$_rxr_file)}" )
print -r -- "$f[4]|$f[5]"
"###,
            "rex-run",
            "/bin/zsh",
            "-zsh",
            "sleep",
            "1",
        ])
        .env("RXR_ZSH", &sb.zsh)
        .ok();
    let (one, two) = r.out.trim().split_once('\n').unwrap();
    let fields: Vec<_> = one.split('|').collect();
    assert_eq!(fields, ["run", fields[3], "sleep 1", fields[3]]);
    assert_eq!(two, "exit|-");
}

#[test]
fn secret_looking_line_is_stored_masked() {
    let sb = Sandbox::new();
    assert_eq!(
        commands(&sb, &["export API_TOKEN=abc123", "0"])[0][12],
        "export [hidden]"
    );
    excludes(&sb.history(), "abc123");
}

#[test]
fn masking_agrees_with_rxr_core() {
    let sb = Sandbox::new();
    let samples = [
        "ls -la",
        "git log --oneline",
        "claude --resume a1000000-0000-4000-8000-000000000001",
        "rxr resume a1000000-0000-4000-8000-000000000001",
        "export API_TOKEN=abc123",
        "FOO=1 curl -u a:b https://x/AAAAAAAAAAAAAAAAAAAAAAAA",
        "mysql --password=hunter2",
        "echo PassWord",
        "ssh-add ~/.ssh/id",
        "echo bbbbbbbbbbbbbbbbbbb",
        "opencode -s ses_0123456789abABCDEFGHIJKLMN",
        "rxr resume ses_0123456789abABCDEFGHIJKLMN  # opencode -s ses_0123456789abABCDEFGHIJKLMN",
        "curl ses_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "curl -H X:ses_Ab3Ab3Ab3Ab3Ab3Ab3Ab3Ab3Ab3Ab3",
        "curl AAAAAAAAAAAAAAAa1000000-0000-4000-8000-000000000001",
        "curl a1000000-0000-4000-8000-000000000001BBBBBBBBBB",
        "curl Xses_aaaaaaaaaaaaaaaaaaaaaaaaaa",
        "curl ses_aaaaaaaaaaaaaaaaaaaaaaaaaa_bbbbbbbbbbbbbbbbbbbbbbbbbb",
        "curl -H X:ses_0123456789abABCDEFGHIJKLMN",
        "x=ses_0123456789abABCDEFGHIJKLMN_y",
        "ses_0123456789abABCDEFGHIJKLMN-ses_0123456789abABCDEFGHIJKLMN",
        "echo a1000000-0000-4000-8000-000000000001,c3000000-0000-4000-8000-000000000003",
        "echo \"ses_0123456789abABCDEFGHIJKLMN\"",
        "ses_0123456789abABCDEFGHIJKLMNAAAAAAAAAAAAAAAAAAAA",
        "echo ses_0123456789abABCDEFGHIJKLMN ccccccccccccccccccc",
    ];
    let r = sb
        .shell(
            r###"
source "$RXR_ZSH"
local -a lines f
for c in "$@"; do
  _rxr_preexec "$c" "$c" "$c"
  lines=( "${(@f)$(<$_rxr_file)}" ); f=( "${(@ps:\t:)lines[-1]}" )
  print -r -- "$f[13]"
done
"###,
        )
        .args(samples)
        .ok();
    assert_eq!(r.out.lines().count(), samples.len());
    sb.transcript(C);
    for (cmd, stored) in samples.into_iter().zip(r.out.lines()) {
        sb.records(&[row!(
            "777.1",
            100,
            kind = "claude",
            sid = C,
            state = "unk",
            cmd = cmd
        )]);
        let boot = sb.core(&["boot"]).ok();
        assert_eq!(boot.out, "");
        let fields: Vec<_> = boot
            .err
            .lines()
            .filter_map(|l| l.strip_prefix("  command "))
            .map(str::trim_start)
            .collect();
        assert_eq!(fields.len(), 1);
        if let Some(program) = fields[0].strip_suffix(" [arguments hidden]") {
            assert_eq!(stored, format!("{program} [hidden]"));
        } else {
            assert_eq!(fields[0], cmd.split("  # ").last().unwrap());
            assert_eq!(stored, cmd);
        }
    }
}

#[test]
fn finish_waits_for_the_lock_rxr_core_holds() {
    let sb = Sandbox::new();
    sb.transcript(A);
    sb.records(&[row!("h5.1", 101, kind = "claude", sid = A, state = "run")]);
    contains(&sb.core(&["boot"]).ok().out, &format!("H\trxr resume {A}"));
    assert_eq!(mode(sb.pane_lock()), 0o600);
    let command = row!("777.1", 100, state = "run", spid = 777, cmd = "make");
    sb.records(std::slice::from_ref(&command));
    let guard = lock(sb.pane_lock(), None);
    let mut child = sb
        .shell(r#"source "$RXR_ZSH"; _rxr_finish 777.1 2"#)
        .start();
    child.still_waiting();
    sb.records(&[
        command,
        row!(
            "h5.1",
            101,
            kind = "pi",
            sid = A,
            state = "run",
            spid = 777,
            apid = 5,
            cmd = "make",
            n = 1
        ),
    ]);
    drop(guard);
    child.finish().check(0);
    let rows = sb.rows();
    assert_eq!(column(&rows, 0), ["777.1", "h5.1"]);
    assert_eq!(rows[0][3..5], ["exit", "2"]);
    assert_eq!(rows[1][3..5], ["run", "0"]);
    assert_eq!(mode(sb.pane_lock()), 0o600);
}

#[test]
fn a_stuck_lock_does_not_hang_the_prompt() {
    let sb = Sandbox::new();
    sb.records(&[row!("777.1", 100, state = "run", spid = 777, cmd = "make")]);
    let script = r#"zmodload zsh/system
: >> $1
zsystem flock $1
print held
zmodload zsh/zselect
zselect -t 3000"#;
    let mut holder = sb
        .command("/bin/zsh")
        .args(["-fc", script, "zsh"])
        .arg(sb.pane_lock())
        .start();
    assert_eq!(holder.line(), "held\n");
    let start = Instant::now();
    sb.shell(r#"source "$RXR_ZSH"; _rxr_finish 777.1 0"#).ok();
    assert!(start.elapsed() < Duration::from_secs(3));
    assert_eq!(sb.rows()[0][3], "exit");
}

#[test]
fn ctrl_c_in_rxr_resume_leaves_130() {
    let sb = Sandbox::new();
    sb.records(&[row!(
        format!("h{}.1", DEAD),
        100,
        kind = "codex",
        sid = C,
        state = "exit"
    )]);
    write(
        sb.home.join(format!(".codex/thread-writer-locks/{C}.lock")),
        "",
    );
    sb.fake(
        "lsof",
        "#!/bin/zsh -f\nzmodload zsh/zselect\n: > \"$HOME/checking\"\nzselect -t 1500\n",
    );
    let mut cmd=sb.shell(&format!(r#"source "$RXR_ZSH"; rxr resume {C}; print -r -- "rc=$?"; rxr resume deadbeef-none; print -r -- "rc=$?""#));
    cmd.process_group(0);
    let child = cmd.start();
    wait_for(|| sb.home.join("checking").exists());
    assert_eq!(unsafe { libc::killpg(child.pid() as i32, libc::SIGINT) }, 0);
    let r = child.finish();
    assert_eq!(r.out, "rc=130\nrc=1\n");
    contains(&r.err, "cancelled; nothing resumed");
    excludes(&r.err, "Traceback");
}

#[test]
fn agents_by_name() {
    let sb = Sandbox::new();
    let rows = commands(
        &sb,
        &[
            "copilot --model x",
            "0",
            "opencode",
            "0",
            "pi",
            "0",
            "/opt/x/pi -v",
            "0",
        ],
    );
    assert_eq!(column(&rows, 5), ["copilot", "opencode", "cmd", "cmd"]);
}

#[test]
fn history_ignore_is_not_recorded() {
    let sb = Sandbox::new();
    sb.shell(RUN)
        .args(["ls", "0", "cd /tmp", "0", "pwd", "0"])
        .env("HISTORY_IGNORE", "(ls|cd *)")
        .ok();
    assert_eq!(column(&sb.rows(), 12), ["pwd"]);
}

#[test]
fn control_characters_become_spaces() {
    let sb = Sandbox::new();
    let rows = commands(&sb, &["echo a\u{2028}b\rc\u{85}d\u{2029}e", "0"]);
    assert!(!sb
        .history()
        .contains(['\u{2028}', '\r', '\u{85}', '\u{2029}']));
    assert_eq!(column(&rows, 12), ["echo a b c d e"]);
}

#[test]
fn ctrl_z_status_is_this_systems() {
    let sb = Sandbox::new();
    let r = sb
        .shell(
            r###"
source "$RXR_ZSH"
_rxr_boot=0; _rxr_gc_maybe() { }
print -r -- $_rxr_tstp
_rxr_preexec vim vim vim
(exit $_rxr_tstp); _rxr_precmd
print -r -- ${_rxr_susp:+suspended}
"###,
        )
        .ok();
    assert_eq!(r.out, format!("{}\nsuspended\n", 128 + libc::SIGTSTP));
    assert_eq!(sb.rows()[0][3], "run");
}

#[test]
fn prefill_comment_only_with_interactivecomments() {
    let sb = Sandbox::new();
    let line = format!("rxr resume {A}  # claude --resume {A}");
    let fake = sb.fake(
        "fake-core",
        format!("#!/bin/sh\nprintf 'H\\t{line}\\nZ\\t{line}\\n'\n"),
    );
    for (ic, expected) in [("", format!("rxr resume {A}")), ("1", line)] {
        let r = sb
            .shell(
                r###"
source "$RXR_ZSH"
setopt extendedglob
[[ -n $IC ]] && setopt interactivecomments
_rxr_bin=$FAKE
_rxr_apply boot
read -z buf
print -r -- "Z=$buf"
print -r -- "H=$(fc -ln -1)"
rxr() { print -r -- "RAN $*" }
eval -- "$buf"
"###,
            )
            .env("FAKE", &fake)
            .env("IC", ic)
            .ok();
        assert_eq!(
            r.out,
            format!("Z={expected}\nH={expected}\nRAN resume {A}\n")
        );
    }
}

#[test]
fn inside_tmux_or_screen_does_nothing() {
    let sb = Sandbox::new();
    for var in ["TMUX", "STY"] {
        assert_eq!(
            sb.shell(r#"source "$RXR_ZSH"; print ${+_rxr_file} ${+functions[_rxr_preexec]}"#)
                .env(var, "screen")
                .ok()
                .out,
            "0 0\n"
        );
    }
    assert!(!sb.state.exists());
}

#[test]
fn state_dir_made_private() {
    let sb = Sandbox::new();
    mkdir(&sb.state);
    chmod(&sb.state, 0o755);
    sb.shell(r#"umask 000; source "$RXR_ZSH"; _rxr_preexec ls ls ls"#)
        .ok();
    assert_eq!(mode(&sb.state), 0o700);
    assert_eq!(mode(sb.path(BLOCK_A)), 0o600);
}

#[test]
fn gc_stamp_creates_the_dir() {
    let sb = Sandbox::new();
    sb.shell(r#"source "$RXR_ZSH"; _rxr_bin=/usr/bin/true; _rxr_dir=$_rxr_dir/sub; _rxr_gc_maybe"#)
        .ok();
    let sub = sb.state.join("sub");
    assert!(sub.join(".gc-day").is_file());
    assert_eq!(mode(sub), 0o700);
}

#[test]
fn empty_listing_exits_zero() {
    let sb = Sandbox::new();
    let r = sb
        .shell(r#"source "$RXR_ZSH"; rxr; print -r -- ui=$?; rxr -a; print -r -- all=$?"#)
        .ok();
    assert_eq!(r.out, "ui=0\nall=0\n");
    contains(&r.err, "nothing recorded in this pane yet");
    contains(&r.err, "nothing recorded yet");
}

#[test]
fn resume_without_id_prints_usage() {
    let sb = Sandbox::new();
    let r = sb
        .shell(r#"source "$RXR_ZSH"; rxr resume; print -r -- rc=$?"#)
        .ok();
    contains(&r.err, "usage: rxr resume <session ID>");
    assert_eq!(r.out, "rc=2\n");
}

#[test]
fn a_refused_resume_leaves_the_pane_as_it_was() {
    let sb = Sandbox::new();
    let before = row!(
        "h4000000.1",
        now() - 60,
        kind = "codex",
        sid = C,
        state = "run",
        apid = DEAD,
        cmd = "codex"
    );
    sb.records(std::slice::from_ref(&before));
    contains(&sb.shell(REFUSED).run().err, "not found");
    assert_eq!(sb.history(), before + "\t1\n");
}

#[test]
fn a_refused_resume_in_a_new_pane_leaves_no_blank_line() {
    let sb = Sandbox::new();
    contains(&sb.shell(REFUSED).run().err, "not found");
    assert_eq!(sb.history(), "");
    assert_eq!(
        sb.shell(r#"source "$RXR_ZSH"; _rxr_apply() { print -r -- called; }; _rxr_boot_check"#)
            .run()
            .out,
        ""
    );
}

#[test]
fn a_typed_copilot_resume_is_that_session() {
    let sb = Sandbox::new();
    let rows = commands(&sb, &[&format!("copilot --resume={A}"), "0"]);
    assert_eq!(rows[0][5..7], ["copilot", "-"]);
    let line = format!("rxr resume {A}  # copilot --resume={A}\n");
    let r = sb.core(&["ui", "1"]).ok();
    assert_eq!(r.out, format!("Z\t{line}"));
    contains(&r.err, "Copilot CLI");
    assert_eq!(sb.shell(r#"source "$RXR_ZSH"; setopt interactivecomments; rxr 1; read -z buf; print -r -- "$buf""#).ok().out,line);
}

#[test]
fn config_through_the_rxr_function() {
    let sb = Sandbox::new();
    let script = r#"source "$RXR_ZSH"
rxr config set lang zh
print -r -- set=$?
rxr config get lang
rxr
rxr config unset lang
rxr config get lang
rxr config set lang fr
print -r -- bad=$?"#;
    let r = sb.shell(script).ok();
    assert!(r.out.starts_with("set=0\nzh\n"));
    contains(&r.err, "rxr：这个窗格还没有记录");
    excludes(&r.err, "nothing recorded");
    contains(&r.out, "auto\nbad=2");
    contains(&r.err, "lang cannot be fr");
    assert_eq!(read(&sb.config), "");
}

const REFUSED: &str = r#"source "$RXR_ZSH"; _rxr_boot=0; _rxr_gc_maybe() { }; c="rxr resume deadbeef-gone"
_rxr_preexec "$c" "$c" "$c"; rxr resume deadbeef-gone; _rxr_precmd"#;

use crate::pty::Terminal;
const CHECK: &str = r#"
_rxr_gc_maybe() { }
_rxr_precmd
read -z buf
print -r -- "BUF=[$buf]"
"#;
const READ_BUF: &str = r#"read -z buf; print -r -- "BUF=[$buf]"
exit
"#;
const HOOKS: &str = r#"print -r -- "HOOKS=[${(j:,:)precmd_functions}|${(j:,:)preexec_functions}]"
"#;

fn restore(sb: &Sandbox, agent: &str, option: &str, sid: &str) {
    write(
        sb.home.join(".zshrc"),
        format!("unset HISTFILE\nsource {}\n", sb.zsh.display()),
    );
    let agent_path = sb.fake(agent, "#!/bin/sh\nexit 0\n");
    sb.records(&[row!(
        "h4000000.1",
        now() - 60,
        kind = agent,
        sid = sid,
        state = "run",
        apid = DEAD,
        cmd = agent
    )]);
    let control = sb
        .command("/bin/zsh")
        .args(["-ic", CHECK])
        .env("CHECK", CHECK)
        .run();
    contains(&control.err, "Before Rex restarted");
    contains(&control.out, &format!("BUF=[rxr resume {sid}]"));
    let r = sb
        .command("/bin/zsh")
        .args([
            "-ilc",
            r#"( "${@:3}" ); exec /bin/zsh -ic "$CHECK""#,
            "rex-run",
            "/bin/zsh",
            "-zsh",
        ])
        .arg(&agent_path)
        .args([option, sid])
        .env("CHECK", CHECK)
        .run();
    excludes(&r.err, "Before Rex restarted");
    contains(&r.out, "BUF=[]");
    let rows = sb.rows();
    let last = rows.last().unwrap();
    assert_eq!(last[3], "exit");
    assert_eq!(last[12], format!("{} {option} {sid}", agent_path.display()));
}

#[test]
fn claude() {
    let sb = Sandbox::new();
    sb.transcript(A);
    restore(&sb, "claude", "--resume", A);
}

#[test]
fn not_claude_specific() {
    let sb = Sandbox::new();
    restore(&sb, "codex", "resume", C);
}

fn restore_env(sb: &Sandbox, fallback: u32) {
    let job = r###"
typeset -ga rex_argv=(%s)
zmodload zsh/sched
rex_job() {
  # fired from the line editor instead (a precmd hook failed, and zsh skips scheduled events
  # at a prompt then): Rex gives the restore up, with no preexec, command or precmd
  if builtin zle 2>/dev/null; then
    rex_in_zle=1
    rex_finish 0 zle
    return
  fi
  sched +%d rex_fallback
  local f c="${(j: :)rex_argv}"
  for f in $preexec_functions; do $f "$c" "$c" "$c"; done
  "${rex_argv[@]}"
  rex_finish $? job
}
rex_fallback() { rex_finish $? fallback }
rex_finish() {
  local f i=0 hooks=$(( ! ${+rex_in_zle} ))
  print -r -- $2 >> $HOME/rex-job   # for the test: which way the job went
  for f in $zsh_scheduled_events; do
    (( ++i ))
    [[ $f == *:rex_fallback ]] && { sched -$i; break; }
  done
  unset rex_argv rex_in_zle
  if (( hooks )); then
    for f in $precmd_functions; do () { return $1 } $1; $f; done
    builtin zle && builtin zle .reset-prompt
  fi
  return $1
}
sched +0 rex_job
"###
    .replace("%s", &format!("claude --resume {A}"))
    .replace("%d", &fallback.to_string());
    write(
        sb.home.join(".zshenv"),
        format!("unsetopt global_rcs\n{job}"),
    );
}

fn init(sb: &Sandbox, options: &str) {
    write(
        sb.home.join(".zshrc"),
        format!(
            "unset HISTFILE\n{options}\nsource {}\n_rxr_gc_maybe() {{ }}\n",
            sb.zsh.display()
        ),
    );
    sb.fake("claude", "#!/bin/sh\nexit 0\n");
    sb.transcript(A);
    sb.records(&[row!(
        "h4000000.1",
        now() - 60,
        kind = "claude",
        sid = A,
        state = "run",
        apid = DEAD,
        cmd = "claude"
    )]);
}

fn interactive(sb: &Sandbox) -> Command {
    let mut cmd = sb.command("/bin/zsh");
    cmd.arg("-i").env("ZDOTDIR", &sb.home);
    cmd
}

fn terminal(sb: &Sandbox, extra: &str) -> Terminal {
    let rc = sb.home.join(".zshrc");
    let mut f = File::options().append(true).open(rc).unwrap();
    writeln!(f,"{extra}\nPS1='READY> '\n_t_buf() {{ print -r -- \"$BUFFER\" >> $HOME/buf }}; zle -N _t_buf; bindkey '^G' _t_buf").unwrap();
    Terminal::spawn(&mut interactive(sb), 40, 118).unwrap()
}

fn wait_file(sb: &Sandbox, t: &mut Terminal, name: &str) -> String {
    let file = sb.home.join(name);
    wait_for(|| {
        t.read(Duration::from_millis(50));
        file.metadata().is_ok_and(|m| m.len() > 0)
    });
    read(file)
}

fn line_after(sb: &Sandbox, t: &mut Terminal, cmd: &str, expected: &str) -> String {
    let start = t.output.len();
    t.send(cmd);
    t.expect(start, expected);
    let output = String::from_utf8_lossy(&t.output[start..]);
    let pos = output.find(expected).unwrap();
    t.expect(start + pos, "READY> ");
    t.send("\x07");
    wait_file(sb, t, "buf")
}

fn exit(mut t: Terminal) -> String {
    t.send("\x15exit\r");
    t.drain(15.);
    strip_ansi(&String::from_utf8_lossy(&t.output))
}

fn interrupted(sb: &Sandbox, fallback: u32, seconds: f64) -> Terminal {
    sb.fake("claude", "#!/bin/sh\necho AGENT-UP\nexec sleep 30\n");
    restore_env(sb, fallback);
    let mut t = terminal(sb, "");
    t.expect(0, "AGENT-UP");
    t.drain(seconds);
    t.send("\x03");
    t
}

fn closed(sb: &Sandbox, t: Terminal) {
    let rows = sb.rows();
    excludes(&exit(t), "Before Rex restarted");
    assert_eq!(rows[0][12], "claude");
    assert_eq!(rows[1][12], format!("claude --resume {A}"));
    assert_eq!(rows[1][3..5], ["exit", "130"]);
}

#[test]
fn restored_agent_gets_no_prefill() {
    let sb = Sandbox::new();
    init(&sb, "");
    restore_env(&sb, 1);
    let r = interactive(&sb).feed(READ_BUF);
    excludes(&r.err, "Before Rex restarted");
    contains(&r.out, "BUF=[]");
    let rows = sb.rows();
    let restored: Vec<_> = rows
        .iter()
        .filter(|r| r[12] == format!("claude --resume {A}"))
        .collect();
    assert_eq!(restored.len(), 1);
    assert_eq!(restored[0][3..5], ["exit", "0"]);
}

#[test]
fn no_restore_job_still_prefills() {
    let sb = Sandbox::new();
    init(&sb, "");
    let r = interactive(&sb).feed(READ_BUF);
    assert_eq!(r.err.matches("Before Rex restarted").count(), 1);
    contains(&r.out, &format!("BUF=[rxr resume {A}]"));
}

#[test]
fn enter_resumes_codex_with_only_the_shared_daemon() {
    let sb = Sandbox::new();
    init(&sb, "");
    let proj = sb.home.join("my project");
    mkdir(&proj);
    sb.records(&[row!(
        "h4000000.1",
        now() - 60,
        kind = "codex",
        sid = C,
        state = "run",
        apid = DEAD,
        cwd = proj.display(),
        cmd = "codex"
    )]);
    write(
        sb.home.join(format!(".codex/thread-writer-locks/{C}.lock")),
        "",
    );
    sb.fake(
        "lsof",
        r###"#!/bin/sh
case " $* " in
  *" -Fpa "*) printf 'p800\nf3\nau\n' ;;
  *" -t "*) echo 800 ;;
esac
"###,
    );
    sb.fake(
        "ps",
        r###"#!/bin/sh
daemon="$HOME/.codex/app-server-daemon/codex"
case "$*" in
  "-o ppid=,comm= -p 800") echo holder >> "$HOME/calls"; echo "1 $daemon" ;;
  -A*) echo "800 $daemon" ;;
esac
"###,
    );
    sb.fake(
        "codex",
        "#!/bin/sh\nprintf '%s\\n' \"$PWD\" \"$@\" >> \"$HOME/calls\"\n",
    );
    write(sb.home.join(".zshenv"), "unsetopt global_rcs\n");
    let mut t = terminal(&sb, "");
    t.expect(0, "READY> ");
    t.send("\x07");
    assert_eq!(wait_file(&sb, &mut t, "buf"), format!("rxr resume {C}\n"));
    let calls = sb.home.join("calls");
    assert!(!calls.exists());
    let start = t.output.len();
    t.send("\r");
    t.expect(start, "READY> ");
    excludes(&exit(t), "waiting up to");
    assert_eq!(
        read(calls),
        format!("holder\n{}\nresume\n{C}\n", proj.display())
    );
}

#[test]
fn restore_dropped_in_the_line_editor_still_prefills() {
    let sb = Sandbox::new();
    init(&sb, "");
    restore_env(&sb, 1);
    let mut t = terminal(
        &sb,
        "bad_hook() { : ${no_such_param?} }; precmd_functions+=(bad_hook)",
    );
    t.expect(0, "READY> ");
    assert_eq!(wait_file(&sb, &mut t, "rex-job"), "zle\n");
    assert_eq!(
        line_after(&sb, &mut t, "print -r -- ONE$((1))\r", "ONE1"),
        format!("rxr resume {A}\n")
    );
    assert_eq!(exit(t).matches("Before Rex restarted").count(), 1);
    assert_eq!(
        column(&sb.rows(), 12),
        ["claude", "print -r -- ONE$((1))", "exit"]
    );
}

#[test]
fn ctrl_c_on_a_restored_agent_then_the_fallback() {
    let sb = Sandbox::new();
    init(&sb, "");
    let mut t = interrupted(&sb, 1, 2.5);
    assert_eq!(wait_file(&sb, &mut t, "rex-job"), "fallback\n");
    assert_eq!(
        line_after(&sb, &mut t, "print -r -- ONE$((1))\r", "ONE1"),
        "\n"
    );
    closed(&sb, t);
}

#[test]
fn ctrl_c_on_a_restored_agent_then_a_command_before_the_fallback() {
    let sb = Sandbox::new();
    init(&sb, "");
    let mut t = interrupted(&sb, 5, 0.);
    t.expect(0, "READY> ");
    t.send("print -r -- ONE$((1))\r");
    t.expect(0, "ONE1");
    assert!(!sb.home.join("rex-job").exists());
    assert_eq!(wait_file(&sb, &mut t, "rex-job"), "fallback\n");
    assert_eq!(
        line_after(&sb, &mut t, "print -r -- TWO$((2))\r", "TWO2"),
        "\n"
    );
    closed(&sb, t);
}

#[test]
fn boot_prefills() {
    for xdg in [true, false] {
        let sb = Sandbox::with_xdg(xdg);
        init(&sb, "setopt nounset");
        let r = interactive(&sb).feed(&format!("{HOOKS}{READ_BUF}"));
        excludes(&r.err, "parameter not set");
        contains(&r.out, "HOOKS=[_rxr_precmd|_rxr_preexec]");
        contains(&r.err, "Before Rex restarted");
        contains(&r.out, &format!("BUF=[rxr resume {A}]"));
    }
}

#[test]
fn other_hooks_stay_and_rxr_precmd_comes_first() {
    let sb = Sandbox::new();
    let script = r###"setopt nounset; precmd_functions=(mine); preexec_functions=(mine2)
source "$RXR_ZSH"; source "$RXR_ZSH"; unset _rxr_file; source "$RXR_ZSH"
"###
    .to_owned()
        + HOOKS;
    assert_eq!(
        sb.shell(&script).ok().out,
        "HOOKS=[_rxr_precmd,mine|mine2,_rxr_preexec]\n"
    );
}

#[test]
fn without_langinfo() {
    let sb = Sandbox::new();
    let script = r###"zmodload -F zsh/datetime p:EPOCHSECONDS p:EPOCHREALTIME b:strftime
zmodload -F zsh/files b:zf_mv b:zf_chmod b:zf_mkdir
zmodload -F zsh/system b:sysopen b:zsystem
module_path=(); setopt nounset; source "$RXR_ZSH"
print -r -- "langinfo=${+langinfo} ctl=${#_rxr_ctl}"
"###
    .to_owned()
        + HOOKS;
    assert_eq!(
        sb.shell(&script).ok().out,
        "langinfo=0 ctl=4\nHOOKS=[_rxr_precmd|_rxr_preexec]\n"
    );
}

#[test]
fn a_briefly_held_lock_does_not_cost_the_prompt_a_second() {
    let sb = Sandbox::new();
    // zsh before 5.9 can only retry once a second.
    let version = sb.shell("print -r -- $ZSH_VERSION").ok().out;
    if version.starts_with("5.8") {
        return;
    }
    sb.records(&[row!("h5.1", T1)]);
    let guard = lock(sb.pane_lock(), None);
    let mut child = sb
        .shell(
            r#"zmodload zsh/mathfunc; source "$RXR_ZSH"; print ready; start=$EPOCHREALTIME; _rxr_lock
print -r -- "held=${+_rxr_lockfd}${_rxr_lockfd:+yes} ms=$(( int((EPOCHREALTIME - start) * 1000) ))""#,
        )
        .start();
    assert_eq!(child.line(), "ready\n");
    sleep(Duration::from_millis(100));
    drop(guard);
    let out = child.finish().check(0).out;
    contains(&out, "held=1yes");
    let ms: u64 = out.trim().rsplit('=').next().unwrap().parse().unwrap();
    assert!(ms < 700, "waited {ms} ms");
}
