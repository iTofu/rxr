use super::*;
const SOURCE: &str = r#"source "$RXR_ZSH""#;
const WAIT: &str = "print -r -- $$; read -r";

fn sandbox() -> Sandbox {
    let sb = Sandbox::new();
    sb.fake(
        "ps",
        r#"#!/bin/sh
case "$2" in
    ppid=,comm=)
        if [ "$4" = "$CLIENT" ]; then echo "$OWNER /bin/codex"; else echo "1 /bin/zsh"; fi ;;
    pid=,tty=,args=) echo "$CLIENT ttys001 /bin/codex" ;;
    pid=,tty=,lstart=) echo "$CLIENT ttys001 start1" ;;
esac
"#,
    );
    sb
}

fn start(sb: &Sandbox, script: &str) -> Running {
    sb.shell(&format!("{script}\n{WAIT}")).start()
}

fn advance(child: &mut Running) -> u32 {
    child.send("\n");
    child.line().trim().parse::<u32>().unwrap()
}

fn stop(mut child: Running) {
    child.send("\n");
    child.finish().quiet();
}

fn marker(sb: &Sandbox, pid: u32) -> PathBuf {
    sb.state.join(format!(".shell-{pid}"))
}

// An absent marker permits the legacy fallback to B. A rejected one must
// prevent a match in either pane. A valid marker takes precedence over B.
#[derive(Debug, PartialEq)]
enum Owner {
    Absent,
    Rejected,
    Live(String),
}

fn generation(file: &Path) -> String {
    let meta = file.metadata().unwrap();
    let nanos = meta
        .modified()
        .unwrap()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    format!("{}.{}.{nanos}", meta.dev(), meta.ino())
}

fn owner(sb: &Sandbox, pid: u32) -> Owner {
    let old = sb.path(BLOCK_A);
    let before = fs::read(&old).ok();
    sb.pane(BLOCK_B, &[row!("1.1", 9_999_999_999u64, spid = pid)]);
    sb.core(&["hook", "codex", "start"])
        .env("CLIENT", process::id().to_string())
        .env("OWNER", pid.to_string())
        .feed(&json!({"session_id":A,"cwd":sb.home}).to_string())
        .quiet();
    let hits: Vec<_> = [BLOCK_A, BLOCK_B]
        .into_iter()
        .filter(|block| sb.path(block).exists())
        .flat_map(|block| {
            sb.read_rows(block)
                .into_iter()
                .filter(|r| r[6] == A)
                .map(move |_| block)
        })
        .collect();
    if let Some(data) = before {
        write(&old, data);
    } else {
        remove(old);
    }
    remove(sb.path(BLOCK_B));
    match hits.as_slice() {
        [BLOCK_B] => Owner::Absent,
        [] => Owner::Rejected,
        [BLOCK_A] => Owner::Live(generation(&marker(sb, pid))),
        _ => panic!("{hits:?}"),
    }
}

fn live(sb: &Sandbox, pid: u32) -> String {
    let Owner::Live(id) = owner(sb, pid) else {
        panic!("missing owner of {pid}")
    };
    assert!(!id.is_empty());
    id
}

fn gc(sb: &Sandbox) {
    sb.core(&["gc"]).run().quiet();
}

#[test]
fn private_once_until_exec_and_stale_after_exit() {
    let sb = sandbox();
    let script = format!(
        "setopt nounset
umask 000
{SOURCE}
{WAIT}
REX_BLOCK={BLOCK_B}
{SOURCE}
{WAIT}
REX_BLOCK={BLOCK_A}
exec /bin/zsh -fic '{SOURCE}; {WAIT}'"
    );
    let mut child = start(&sb, &script);
    let pid = child.pid();
    assert_eq!(child.line().trim(), pid.to_string());
    let path = marker(&sb, pid);
    assert_eq!(names(&sb.state), [format!(".shell-{pid}")]);
    assert_eq!(mode(&path), 0o600);
    assert_eq!(read(&path), format!("{BLOCK_A}\n"));
    let first = live(&sb, pid);
    assert_eq!(advance(&mut child), pid);
    assert_eq!(live(&sb, pid), first);
    assert_eq!(advance(&mut child), pid);
    assert_ne!(live(&sb, pid), first);
    stop(child);
    assert_eq!(owner(&sb, pid), Owner::Rejected);
    gc(&sb);
    assert_eq!(owner(&sb, pid), Owner::Absent);
}

#[test]
fn exec_releases_lock_and_closes_descriptor_even_while_pid_lives() {
    let sb = sandbox();
    let mut child = start(
        &sb,
        &format!(
            r#"{SOURCE}
exec /bin/zsh -fc '
for fd in /dev/fd/*(N); do
  [[ $fd -ef $1 ]] && exit 1
done
{WAIT}
' zsh "$_rxr_dir/.shell-$$""#
        ),
    );
    let pid = child.pid();
    assert_eq!(child.line().trim(), pid.to_string());
    assert_eq!(owner(&sb, pid), Owner::Rejected);
    gc(&sb);
    assert!(!marker(&sb, pid).exists());
    stop(child);
}

#[test]
fn nested_shell_merges_away_parents_only_history_row() {
    let sb = sandbox();
    let run = format!("{SOURCE}; _rxr_boot=0; _rxr_preexec ls ls ls; _rxr_finish $_rxr_cur 0");
    let mut proc = start(&sb, &format!("{run}\n/bin/zsh -fic '{run}; {WAIT}'"));
    let child = proc.line().trim().parse::<u32>().unwrap();
    assert_ne!(child, proc.pid());
    assert_eq!(sb.rows().len(), 1);
    assert_eq!(sb.rows()[0][7], child.to_string());
    let parent = live(&sb, proc.pid());
    live(&sb, child);
    let pid = advance(&mut proc);
    assert_eq!(pid, proc.pid());
    gc(&sb);
    assert_eq!(live(&sb, pid), parent);
    assert_eq!(owner(&sb, child), Owner::Absent);
    stop(proc);
}

#[test]
fn guards_and_missing_state() {
    let sb = sandbox();
    gc(&sb);
    assert!(!sb.state.exists());
    for (flags, block, extra) in [
        ("-fc", BLOCK_A, ""),
        ("-fic", "", ""),
        ("-fic", "block:../bad", ""),
        ("-fic", BLOCK_A, "TMUX"),
        ("-fic", BLOCK_A, "STY"),
    ] {
        let mut cmd = sb.command("/bin/zsh");
        cmd.args([flags, SOURCE]).env("RXR_ZSH", &sb.zsh);
        if block.is_empty() {
            cmd.env_remove("REX_BLOCK");
        } else {
            cmd.env("REX_BLOCK", block);
        }
        if !extra.is_empty() {
            cmd.env(extra, "x");
        }
        cmd.run().quiet();
        assert!(!sb.state.exists());
    }
}

#[test]
fn failure_is_quiet_and_history_still_works() {
    let sb = sandbox();
    mkdir(&sb.state);
    sb.shell(&format!(
        r#"setopt nounset errexit
marker=$XDG_STATE_HOME/rxr/.shell-$$
zmodload -F zsh/files b:zf_mkdir
zf_mkdir $marker
{SOURCE}
_rxr_boot=0
_rxr_preexec ls ls ls"#
    ))
    .run()
    .quiet();
    assert_eq!(sb.rows()[0][12], "ls");
    assert!(names(&sb.state).iter().all(|n| !n.ends_with(".tmp")));
}

#[test]
fn missing_marker_builtin_keeps_existing_hooks() {
    let sb = sandbox();
    let r = sb
        .shell(
            r###"
zmodload() {
  [[ " $* " != *" b:zf_rm "* ]] || return 1
  builtin zmodload "$@"
}
source "$RXR_ZSH"
print -r -- ${+functions[_rxr_preexec]} ${+functions[rxr]}
"###,
        )
        .ok();
    assert_eq!(r.out, "1 1\n");
    assert_eq!(r.err, "");
    assert!(!sb.state.exists() || names(&sb.state).iter().all(|n| !n.starts_with(".shell-")));
}

#[test]
fn bad_block_permissions_wrong_lock_owner_and_symlink_fail_closed() {
    let sb = sandbox();
    let mut child = start(&sb, SOURCE);
    let pid = child.line().trim().parse::<u32>().unwrap();
    let path = marker(&sb, pid);
    chmod(&path, 0o644);
    assert_eq!(owner(&sb, pid), Owner::Rejected);
    chmod(&path, 0o600);
    write(&path, "block:../bad\n");
    assert_eq!(owner(&sb, pid), Owner::Rejected);
    write(&path, format!("{BLOCK_A}\n"));
    let alias = sb.state.join("alias");
    fs::hard_link(&path, &alias).unwrap();
    assert_eq!(owner(&sb, pid), Owner::Rejected);
    remove(alias);
    let dead = marker(&sb, DEAD);
    fs::rename(&path, &dead).unwrap();
    symlink(&dead, &path).unwrap();
    for id in [pid, DEAD] {
        assert_eq!(owner(&sb, id), Owner::Rejected);
    }
    gc(&sb);
    assert!(path.is_symlink() && dead.exists());
    stop(child);
}

#[test]
fn replaced_marker_invalidates_the_original_pending_generation() {
    let sb = sandbox();
    let mut child = start(
        &sb,
        &format!("{SOURCE}; {WAIT}; exec /bin/zsh -fic '{SOURCE}; {WAIT}'"),
    );
    let pid = child.line().trim().parse::<u32>().unwrap();
    let first = live(&sb, pid);
    let client = process::id();
    let mut candidate = json!({
        "block": BLOCK_A, "shell": pid, "generation": first,
        "pid": client, "process": "ttys001 start1",
        "snapshot": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
    });
    let path = sb.state.join(format!(".pending/42-{A}.json"));
    sb.fake(
        "lsof",
        format!("#!/bin/sh\necho p{client}\necho \"n$HOME\"\n"),
    );
    let report = json!({"owner":{"pid":client,"name":"codex"},"program":"codex","chosen":true,"command":["codex","resume",A]});
    sb.fake(
        "rex",
        format!("#!/bin/sh\necho '{}'\n", json!({"records":[report]})),
    );
    assert_eq!(advance(&mut child), pid);
    for expected in [false, true] {
        write_json(&path, json!({"cwd":sb.home,"candidates":[candidate]}));
        sb.core(&["ui"])
            .env("CLIENT", client.to_string())
            .env("OWNER", pid.to_string())
            .ok();
        assert_ne!(path.exists(), expected);
        assert_eq!(sb.path(BLOCK_A).exists(), expected);
        if !expected {
            candidate["generation"] = json!(live(&sb, pid));
            assert_ne!(candidate["generation"], first);
        }
    }
    stop(child);
}

#[test]
fn cleanup_opened_old_inode_before_shell_published() {
    let sb = sandbox();
    mkdir(&sb.state);
    let mut child = start(&sb, &format!("{WAIT}; {SOURCE}"));
    let pid = child.line().trim().parse::<u32>().unwrap();
    let path = marker(&sb, pid);
    write(&path, "");
    chmod(&path, 0o600);
    let old = File::options().read(true).write(true).open(&path).unwrap();
    assert_eq!(advance(&mut child), pid);
    assert_ne!(
        old.metadata().unwrap().ino(),
        path.metadata().unwrap().ino()
    );
    try_lock(&old, Some(0), true).unwrap();
    gc(&sb);
    live(&sb, pid);
    stop(child);
}

#[test]
fn both_inodes_locked_at_rename() {
    let sb = sandbox();
    mkdir(&sb.state);
    let mut child = start(
        &sb,
        &format!("{WAIT}\nzf_mv() {{\n{WAIT}\nbuiltin zf_mv \"$@\"\n}}\n{SOURCE}"),
    );
    let pid = child.line().trim().parse::<u32>().unwrap();
    let path = marker(&sb, pid);
    write(&path, format!("{BLOCK_B}\n"));
    chmod(&path, 0o600);
    assert_eq!(advance(&mut child), pid);
    assert_eq!(owner(&sb, pid), Owner::Rejected);
    gc(&sb);
    assert_eq!(read(&path), format!("{BLOCK_B}\n"));
    let tmp: Vec<_> = names(&sb.state)
        .into_iter()
        .filter(|n| n.starts_with(&format!(".shell-{pid}.")) && n.ends_with(".tmp"))
        .collect();
    assert_eq!(tmp.len(), 1);
    let file = File::open(sb.state.join(&tmp[0])).unwrap();
    assert!(matches!(
        try_lock(&file, None, false).unwrap_err().raw_os_error(),
        Some(libc::EAGAIN | libc::EACCES)
    ));
    assert_eq!(advance(&mut child), pid);
    assert_eq!(
        file.metadata().unwrap().ino(),
        path.metadata().unwrap().ino()
    );
    live(&sb, pid);
    stop(child);
}
