//! Resolve and claim a session before handing its native command to rxr.zsh.

mod activity;
mod interrupt;

use std::collections::BTreeSet;
use std::env;
use std::fs::File;
use std::io::{self, IsTerminal, Write};
use std::path::Path;
use std::time::{Duration, Instant};

use crate::agents::{agent, claude_cwd, full_id, native_argv, stored, AGENTS};
use crate::hooks::pending_clients;
use crate::pending::{consume, outstanding, Pending};
use crate::storage::{
    all_panes, fold_into, load, lock_pane, lock_session_for, pane_file, save, valid_block,
    valid_sid, valid_uuid, Panes, Row,
};
use crate::ui::{safe, tilde, zh};
use activity::{location, running};
use interrupt::{interrupted, Sigint};

#[derive(Debug)]
struct Session {
    kind: String,
    sid: String,
    cwd: String,
}

#[derive(Debug)]
enum Failure {
    Usage,
    Ambiguous,
    Missing,
    OpencodeMissing(String),
    Locked,
    Pending,
    Running(BTreeSet<i32>),
    Cancelled,
    Io(io::Error),
}

type Result<T> = std::result::Result<T, Failure>;

impl From<io::Error> for Failure {
    fn from(err: io::Error) -> Self {
        Self::Io(err)
    }
}

fn check_interrupt() -> Result<()> {
    if interrupted() {
        return Err(Failure::Cancelled);
    }
    Ok(())
}

fn find_session(arg: &str, panes: &Panes, attempts: &[Pending]) -> Result<Session> {
    let mut newest: Option<&Row> = None;
    for row in panes.iter().flat_map(|(_, rows)| rows) {
        if !row.has_id() || !(row.sid == arg || (arg.len() >= 8 && row.sid.starts_with(arg))) {
            continue;
        }
        if let Some(previous) = newest {
            if previous.kind != row.kind || previous.sid != row.sid {
                return Err(Failure::Ambiguous);
            }
            if previous.t0 >= row.t0 {
                continue;
            }
        }
        newest = Some(row);
    }
    if let Some(row) = newest {
        return Ok(Session {
            kind: row.kind.clone(),
            sid: row.sid.clone(),
            cwd: row.cwd.clone(),
        });
    }
    if !valid_sid(arg) {
        return Err(Failure::Missing);
    }
    let kind = AGENTS
        .iter()
        .map(|a| a.kind)
        .find(|kind| stored(kind, arg) == Some(true));
    if matches!(kind, None | Some("codex")) {
        if let Some(attempt) = attempts.first().filter(|a| a.sid == arg) {
            return Ok(Session {
                kind: "codex".into(),
                sid: arg.into(),
                cwd: attempt.cwd.clone(),
            });
        }
    }
    Ok(Session {
        kind: kind.ok_or(Failure::Missing)?.into(),
        sid: arg.into(),
        cwd: "-".into(),
    })
}

fn session_lock(sid: &str) -> Result<File> {
    // Check Ctrl-C between bounded waits. An open error returns immediately.
    let deadline = Instant::now() + Duration::from_secs(15);
    loop {
        check_interrupt()?;
        let start = Instant::now();
        let wait = deadline
            .saturating_duration_since(start)
            .min(Duration::from_millis(100));
        if let Some(lock) = lock_session_for(sid, wait) {
            return Ok(lock);
        }
        if start.elapsed() < wait || Instant::now() >= deadline {
            return Err(Failure::Locked);
        }
    }
}

pub fn resume(args: &[String]) -> i32 {
    let _signal = match Sigint::install() {
        Ok(signal) => signal,
        Err(err) => return report(Failure::Io(err), ""),
    };
    let result = try_resume(args);
    let Err(err) = check_interrupt().and(result) else {
        return 0;
    };
    // Release the session lock before asking Rex for labels or cleaning up.
    let status = report(err, args.first().map(String::as_str).unwrap_or_default());
    let _ = claim(None, &[]);
    status
}

fn try_resume(args: &[String]) -> Result<()> {
    let arg = args.first().ok_or(Failure::Usage)?;
    let target = if full_id(arg) {
        arg.clone()
    } else {
        find_session(arg, &all_panes(false), &[])?.sid
    };
    // Workers and manual claims always take the session lock before the pane lock.
    let _session_lock = session_lock(&target)?;
    check_interrupt()?;
    let attempts = if valid_uuid(&target) {
        outstanding(Some(&target))
    } else {
        Vec::new()
    };
    let panes = all_panes(false);
    let session = find_session(arg, &panes, &attempts)?;
    if session.sid != target {
        return Err(Failure::Locked); // The prefix changed while we waited.
    }
    check_interrupt()?;
    let mut pids = running(&session.kind, &target, &panes);
    check_interrupt()?;
    // SessionStart can publish even after timing out on the lock we hold.
    let attempts = if session.kind == "codex" {
        outstanding(Some(&target))
    } else {
        Vec::new()
    };
    if !attempts.is_empty() {
        pids.extend(pending_clients(&attempts).map_err(|_| Failure::Pending)?);
    }
    if !pids.is_empty() {
        return Err(Failure::Running(pids));
    }
    check_interrupt()?;
    go(session, &attempts)
}

fn go(mut session: Session, attempts: &[Pending]) -> Result<()> {
    if session.kind == "opencode" && stored("opencode", &session.sid) == Some(false) {
        return Err(Failure::OpencodeMissing(session.sid));
    }
    if session.kind == "claude" {
        if let Some(cwd) = claude_cwd(&session.sid).filter(|s| !s.is_empty()) {
            session.cwd = cwd;
        }
    }
    let recorded = !session.cwd.is_empty() && session.cwd != "-";
    if !recorded || !Path::new(&session.cwd).is_dir() {
        session.cwd = env::current_dir()?.to_string_lossy().into_owned();
        let dir = tilde(&session.cwd);
        if recorded {
            gray(
                &format!("rxr: the launch directory no longer exists; resuming in the current directory: {dir}"),
                &format!("rxr：启动目录已不存在，在当前目录接回：{dir}"),
            );
        } else {
            gray(
                &format!("rxr: no launch directory was recorded; resuming in the current directory: {dir}"),
                &format!("rxr：没有记到启动目录，就在当前目录接回：{dir}"),
            );
        }
    }
    check_interrupt()?;
    claim(Some(&session), attempts)
}

fn launch(session: &Session, attempts: &[Pending]) -> Result<()> {
    check_interrupt()?;
    // A hook can also time out during the client checks or pane lock wait.
    // Never consume or launch past an attempt we haven't checked.
    if session.kind == "codex" {
        let current = outstanding(Some(&session.sid));
        if !current
            .iter()
            .map(|a| a.started)
            .eq(attempts.iter().map(|a| a.started))
        {
            return Err(Failure::Pending);
        }
    }
    let name = agent(&session.kind).ok_or(Failure::Missing)?.name;
    let sid = safe(&session.sid);
    let dir = tilde(&session.cwd);
    let argv = native_argv(&session.kind, &session.sid);
    gray(
        &format!("rxr: resuming {name} {sid} in {dir}"),
        &format!("rxr：在 {dir} 接回 {name} {sid}"),
    );
    // write_fmt and write_all retry EINTR, which would hang on a full shell pipe.
    let line = format!("X\t{}\t{}\n", session.cwd, argv.join("\t"));
    let mut data = line.as_bytes();
    let mut out = io::stdout().lock();
    while !data.is_empty() {
        check_interrupt()?;
        let sent = out.write(data)?;
        if sent == 0 {
            return Err(io::Error::from(io::ErrorKind::WriteZero).into());
        }
        data = &data[sent..];
    }
    out.flush()?;
    check_interrupt()
}

fn shell_row(rows: &[Row], spid: &str) -> Option<usize> {
    rows.iter()
        .enumerate()
        .filter(|(_, r)| {
            r.shell_owned()
                && r.kind == "cmd"
                && r.state == "run"
                && r.spid == spid
                && r.apid == "-"
                && r.cmd.split_whitespace().take(2).eq(["rxr", "resume"])
        })
        .max_by_key(|(_, row)| row.t0)
        .map(|(index, _)| index)
}

fn claim(session: Option<&Session>, attempts: &[Pending]) -> Result<()> {
    // Without a persistent shell row the original pending files remain authoritative.
    let send = || session.map_or(Ok(()), |s| launch(s, attempts));
    let spid = env::var("RXR_SPID").unwrap_or_default();
    let block = env::var("REX_BLOCK").unwrap_or_default();
    if spid.is_empty() || !spid.bytes().all(|b| b.is_ascii_digit()) || !valid_block(&block) {
        return send();
    }
    let path = pane_file(&block);
    let _pane_lock = lock_pane(&path).ok_or(Failure::Locked)?;
    let mut rows = load(&path);
    let Some(index) = shell_row(&rows, &spid) else {
        return send();
    };
    let Some(session) = session else {
        rows.remove(index);
        return Ok(save(&path, &rows)?);
    };
    check_interrupt()?;
    let mut previous = rows.clone();
    previous.remove(index);
    let row = &mut rows[index];
    row.kind.clone_from(&session.kind);
    row.sid.clone_from(&session.sid);
    row.cwd.clone_from(&session.cwd);
    row.flags = "-".into();
    fold_into(&mut rows, index, 1);
    save(&path, &rows)?;
    if let Err(err) = send() {
        // Restore folded history before releasing the pane lock.
        save(&path, &previous)?;
        return Err(err);
    }
    // From this point on, an interruption must retain the durable claim.
    consume(attempts);
    Ok(())
}

fn colored(code: u8, text: &str) {
    if io::stderr().is_terminal() && env::var_os("NO_COLOR").unwrap_or_default().is_empty() {
        eprintln!("\x1b[{code}m{text}\x1b[0m");
    } else {
        eprintln!("{text}");
    }
}

fn gray(en: &str, cn: &str) {
    colored(90, if zh() { cn } else { en });
}

fn refuse(pids: BTreeSet<i32>) {
    colored(
        31,
        if zh() {
            "✗ 这个会话已经在运行，没有重复接回。"
        } else {
            "✗ This session is already running; not resuming it twice."
        },
    );
    let panes = all_panes(false);
    for pid in pids {
        let place = location(pid, &panes);
        gray(
            &format!("  It is running in: {place}"),
            &format!("  原窗格是：{place}"),
        );
    }
}

fn report(err: Failure, arg: &str) -> i32 {
    let arg = safe(arg);
    match (err, zh()) {
        (Failure::Cancelled, _) => {
            eprintln!();
            gray("rxr: cancelled; nothing resumed.", "rxr：已取消，没有接回。");
            return 130;
        }
        (Failure::Usage, chinese) => {
            eprintln!("{}", if chinese { "用法：rxr resume <会话 ID>" } else { "usage: rxr resume <session ID>" });
            return 2;
        }
        (Failure::Ambiguous, chinese) => {
            if chinese {
                eprintln!("rxr：{arg} 对应不止一个会话，请写完整 ID。");
            } else {
                eprintln!("rxr: {arg} matches more than one session; give the full ID.");
            }
            return 2;
        }
        (Failure::Missing, true) => eprintln!("rxr：找不到会话 {arg}（rxr 的记录里没有，Claude Code / agy / Codex / Copilot CLI / Pi / opencode 的会话存储里也没有）。"),
        (Failure::Missing, false) => eprintln!("rxr: session {arg} not found (not in rxr records, nor in the session stores of Claude Code / agy / Codex / Copilot CLI / Pi / opencode)."),
        (Failure::OpencodeMissing(sid), true) => eprintln!("rxr：在 opencode 数据库中找不到会话 {}。", safe(&sid)),
        (Failure::OpencodeMissing(sid), false) => eprintln!("rxr: session {} was not found in the opencode database.", safe(&sid)),
        (Failure::Locked, true) => eprintln!("rxr：无法锁定要接回的会话，请重试。"),
        (Failure::Locked, false) => eprintln!("rxr: could not lock the session for resume. Try again."),
        (Failure::Pending, true) => eprintln!("暂时无法核对原来的 Codex 进程，请重试 rxr resume。"),
        (Failure::Pending, false) => eprintln!("Could not check the original Codex clients. Retry rxr resume."),
        (Failure::Running(pids), _) => refuse(pids),
        (Failure::Io(err), _) => eprintln!("rxr: {err}"),
    }
    1
}
