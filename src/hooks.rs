//! Agent lifecycle hooks. Hook failures must never interrupt an agent.

mod codex;
mod rex;

pub use codex::{codex_match, pending_clients, retry_pending};

use crate::agents::{agent, agy_dir, claude_dir};
use crate::owners::{self, Owner};
use crate::pending::{self, Candidate};
use crate::process::{agent_of, alive, ancestors, copilot_tui};
use crate::storage::{
    all_panes, clean, ensure_dir, fold_into, load, local_block, lock_pane, now, pane_file, save,
    state_dir, valid_sid, Row, MAX,
};
use serde_json::Value;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::time::SystemTime;

pub fn gc(age: u64) {
    owners::clean_owners(&state_dir());
    pending::expire(age);
}

pub(crate) fn note(what: &str) {
    let _ = write_note(what);
}

fn write_note(what: &str) -> io::Result<()> {
    let state = state_dir();
    ensure_dir(&state)?;
    let path = state.join(".hook-log");
    if path
        .metadata()
        .is_ok_and(|m| m.is_file() && m.len() > 1 << 16)
    {
        fs::rename(&path, state.join(".hook-log.old"))?;
    }
    let mut log = OpenOptions::new()
        .append(true)
        .create(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let seconds = now() as libc::time_t;
    let mut time: libc::tm = unsafe { std::mem::zeroed() };
    if unsafe { libc::localtime_r(&seconds, &mut time) }.is_null() {
        return Err(io::Error::last_os_error());
    }
    let line = format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02} {}\n",
        time.tm_year + 1900,
        time.tm_mon + 1,
        time.tm_mday,
        time.tm_hour,
        time.tm_min,
        time.tm_sec,
        clean(what)
    );
    log.write_all(line.as_bytes())
}

fn error_name(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::TimedOut => "TimeoutExpired",
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        io::ErrorKind::InvalidData => "JSONDecodeError",
        _ => "OSError",
    }
}

pub fn hook(agent: &str, event: &str) -> i32 {
    if agent == "agy" {
        let mut stdout = io::stdout().lock();
        let _ = stdout.write_all(b"{}\n");
        let _ = stdout.flush();
    }
    if let Err(error) = handle_hook(agent, event) {
        note(&format!("hook {agent} {event}: {}", error_name(&error)));
    }
    0
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn handle_hook(kind: &str, event: &str) -> io::Result<()> {
    if agent(kind).is_none() {
        return Ok(());
    }
    let mut input = Vec::new();
    io::stdin().lock().take(1 << 20).read_to_end(&mut input)?;
    if input.is_empty() {
        return Ok(());
    }
    let data: Value = serde_json::from_slice(&input).map_err(|_| io::ErrorKind::InvalidData)?;
    if !data.is_object() || truthy(&data["agent_id"]) {
        return Ok(());
    }
    let field = if kind == "agy" {
        "conversationId"
    } else {
        "session_id"
    };
    let Some(sid) = data[field].as_str().filter(|id| valid_sid(id)) else {
        return Ok(());
    };
    let mut cwd = data["cwd"].as_str().unwrap_or_default();
    if kind == "agy" {
        if !agy_dir()
            .join("presence")
            .join(format!("{sid}.lock"))
            .exists()
        {
            return Ok(());
        }
        if cwd.is_empty() {
            cwd = data["workspacePaths"][0].as_str().unwrap_or_default();
        }
    }
    let lcwd = if kind == "claude" && !cwd.is_empty() {
        cwd
    } else {
        "-"
    };
    if event == "end" {
        let reason = data["reason"].as_str().unwrap_or_default();
        return record_end(kind, sid, reason, lcwd);
    }
    if kind == "codex" {
        return codex::start(sid, cwd);
    }
    let Some(block) = local_block() else {
        return Ok(());
    };
    let Some((apid, spid)) = resolve_local(kind) else {
        return Ok(());
    };
    let launch = if kind == "claude" {
        let Some(dir) = claude_launch(apid, sid) else {
            return Ok(());
        };
        Some(dir)
    } else {
        None
    };
    let cwd = launch
        .as_deref()
        .filter(|dir| !dir.is_empty())
        .unwrap_or(cwd);
    let start = Start {
        kind,
        sid,
        apid,
        spid,
        cwd,
        lcwd,
    };
    record_start(&block, &start, None)?;
    Ok(())
}

fn resolve_local(kind: &str) -> Option<(i32, String)> {
    let chain = ancestors(unsafe { libc::getppid() });
    let first = chain
        .iter()
        .position(|(_, name, _)| agent_of(name) == Some(kind))?;
    let mut top = first;
    if matches!(kind, "copilot" | "opencode") {
        while chain
            .get(top + 1)
            .is_some_and(|(_, name, _)| agent_of(name) == Some(kind))
        {
            top += 1;
        }
    }
    if chain[top + 1..]
        .iter()
        .any(|(_, name, _)| agent_of(name).is_some())
    {
        return None;
    }
    // A TUI can itself launch a separate noninteractive Copilot run.
    if kind == "copilot"
        && !chain[first..=top]
            .iter()
            .all(|(pid, _, _)| copilot_tui(*pid))
    {
        return None;
    }
    let shell = chain
        .get(top + 1)
        .map_or_else(|| "-".to_owned(), |p| p.0.to_string());
    Some((chain[top].0, shell))
}

fn claude_launch(pid: i32, sid: &str) -> Option<String> {
    let path = claude_dir().join("sessions").join(format!("{pid}.json"));
    let info: Value = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    if info["kind"] != "interactive" || info["entrypoint"] != "cli" || info["sessionId"] != sid {
        return None;
    }
    Some(info["cwd"].as_str().unwrap_or_default().to_owned())
}

fn last_codex_block(sid: &str) -> Option<String> {
    all_panes(false)
        .into_iter()
        .filter_map(|(block, rows)| {
            let time = rows
                .iter()
                .filter(|r| r.kind == "codex" && r.sid == sid)
                .map(|r| r.t0)
                .max()?;
            Some((time, block))
        })
        .max()
        .map(|(_, block)| block)
}

fn record_end(kind: &str, sid: &str, reason: &str, lcwd: &str) -> io::Result<()> {
    if kind == "claude" && matches!(reason, "clear" | "resume") {
        return Ok(());
    }
    let block = if kind == "codex" {
        last_codex_block(sid)
    } else {
        local_block()
    };
    let Some(block) = block else { return Ok(()) };
    let path = pane_file(&block);
    let _lock = lock_pane(&path);
    let mut rows = load(&path);
    let Some(row) = rows
        .iter_mut()
        .filter(|r| r.kind == kind && r.sid == sid)
        .max_by_key(|r| r.t0)
    else {
        return Ok(());
    };
    row.t1 = now();
    if kind == "claude" {
        row.lcwd = lcwd.to_owned();
    }
    // precmd supplies the state and exit code for shell-owned rows.
    if !row.shell_owned() {
        let reason: String = reason
            .chars()
            .filter(|c| c.is_ascii_lowercase() || *c == '_')
            .take(30)
            .collect();
        row.code = format!("r:{}", if reason.is_empty() { "-" } else { &reason });
        if kind != "claude" {
            row.state = "unk".into();
        } else if matches!(reason.as_str(), "prompt_input_exit" | "logout") {
            row.state = "exit".into();
        }
    }
    save(&path, &rows)
}

struct Start<'a> {
    kind: &'a str,
    sid: &'a str,
    apid: i32,
    spid: String,
    cwd: &'a str,
    lcwd: &'a str,
}

fn previous_binding(flags: &str) -> Option<(u128, &str)> {
    let (stamp, digest) = flags.strip_prefix('c')?.split_once(':')?;
    let digest = digest.strip_suffix('h').unwrap_or(digest);
    if stamp.len() > 20
        || !stamp.bytes().all(|b| b.is_ascii_digit())
        || !pending::valid_digest(digest)
    {
        return None;
    }
    Some((stamp.parse().ok()?, digest))
}

fn can_bind(rows: &[Row], candidate: &Candidate, started: u64) -> bool {
    let digest = pending::snapshot(rows, candidate.shell);
    let unchanged = digest == candidate.snapshot;
    let spid = candidate.shell.to_string();
    let apid = candidate.pid.to_string();
    let previous = rows
        .iter()
        .filter(|r| r.spid == spid && r.apid == apid && r.kind == "codex" && r.state == "run")
        .max_by_key(|r| r.t0)
        .and_then(|r| previous_binding(&r.flags));
    let Some((time, transition)) = previous else {
        return unchanged;
    };
    // Concurrent starts can advance only the exact write made from their shared snapshot.
    time < u128::from(started)
        && (unchanged || transition == pending::transition(&candidate.snapshot, &digest))
}

fn record_start(
    block: &str,
    start: &Start,
    binding: Option<(&Candidate, u64)>,
) -> io::Result<bool> {
    let path = pane_file(block);
    let lock = lock_pane(&path);
    if start.kind == "codex" && lock.is_none() {
        return Ok(false);
    }
    let mut rows = load(&path);
    if let Some((candidate, started)) = binding {
        if !alive(candidate.pid) {
            return Ok(false);
        }
        if !candidate.generation.is_empty() {
            let owner = owners::shell_owner(&state_dir(), candidate.shell);
            if !matches!(owner, Owner::Live { block, generation }
                if block == candidate.block && generation == candidate.generation)
            {
                return Ok(false);
            }
        }
        if !can_bind(&rows, candidate, started) {
            let apid = start.apid.to_string();
            return Ok(rows.iter().any(|r| {
                r.spid == start.spid && r.apid == apid && r.kind == start.kind && r.sid == start.sid
            }));
        }
    }
    if !apply_start(&mut rows, start, binding, now()) {
        return Ok(true);
    }
    save(&path, &rows)?;
    drop(lock);
    let seen = state_dir().join(format!(".seen-{}", start.kind));
    let file = OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(seen)?;
    file.set_modified(SystemTime::now())?;
    Ok(true)
}

fn latest_index(rows: &[Row], predicate: impl Fn(&Row) -> bool) -> Option<usize> {
    rows.iter()
        .enumerate()
        .filter(|(_, r)| predicate(r))
        .max_by_key(|(_, r)| r.t0)
        .map(|(i, _)| i)
}

fn apply_start(
    rows: &mut Vec<Row>,
    start: &Start,
    binding: Option<(&Candidate, u64)>,
    time: u64,
) -> bool {
    let state = if start.kind == "agy" { "unk" } else { "run" };
    let apid = start.apid.to_string();
    let current = latest_index(rows, |r| {
        r.apid == apid
            && r.spid == start.spid
            && r.kind == start.kind
            && matches!(r.state.as_str(), "run" | "unk")
    });
    let repeated = binding.is_none()
        && current.is_some_and(|i| {
            let r = &rows[i];
            r.sid == start.sid
                && time.saturating_sub(r.t1) < 60
                && r.lcwd == clean(start.lcwd)
                && (r.shell_owned() || r.state == state)
        });
    if repeated {
        return false;
    }
    let claim = current.or_else(|| {
        latest_index(rows, |r| {
            r.shell_owned() && r.state == "run" && r.spid == start.spid && r.apid == "-"
        })
    });
    let index = claim.unwrap_or_else(|| {
        rows.push(Row {
            key: format!("h{apid}.{time}"),
            t0: time,
            spid: start.spid.clone(),
            cmd: start.kind.to_owned(),
            ..Row::default()
        });
        rows.len() - 1
    });
    let row = &mut rows[index];
    if !row.shell_owned() {
        row.state = state.into();
        row.code = "-".into();
    }
    let prior_count = if row.kind == start.kind && row.sid == start.sid {
        row.n.max(1)
    } else {
        row.flags = "-".into();
        1
    };
    row.kind = start.kind.to_owned();
    row.sid = start.sid.to_owned();
    row.apid = apid;
    if !start.cwd.is_empty() {
        row.cwd = start.cwd.to_owned();
    }
    row.lcwd = start.lcwd.to_owned();
    row.t1 = time;
    fold_into(rows, index, prior_count);
    if let Some((candidate, started)) = binding {
        // Preserve the Python writer's pre-save order and history limit.
        let after = pending::snapshot(&rows[rows.len().saturating_sub(MAX)..], candidate.shell);
        let transition = pending::transition(&candidate.snapshot, &after);
        if let Some(row) = rows
            .iter_mut()
            .find(|r| r.kind == start.kind && r.sid == start.sid)
        {
            let history = if row.flags.contains('h') { "h" } else { "" };
            row.flags = format!("c{started}:{transition}{history}");
        }
    }
    true
}
