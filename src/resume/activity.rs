use std::collections::{BTreeSet, HashMap, HashSet};
use std::env;
use std::fs;
use std::time::Duration;

use crate::agents::{agy_dir, claude_dir, codex_files};
use crate::process::{
    agent_of, alive, codex_clis, codex_positionals, codex_role, cwds, lsof_pids, proc_info, ps, run,
};
use crate::storage::{Panes, Row};
use crate::ui::{label_of, safe, zh};

fn live_agent(pid: i32, kind: &str) -> bool {
    alive(pid) && proc_info(pid).is_some_and(|(_, base, _)| agent_of(&base) == Some(kind))
}

fn claude_pid(path: &std::path::Path, sid: &str) -> Option<i32> {
    let data = fs::read(path).ok()?;
    let info: serde_json::Value = serde_json::from_slice(&data).ok()?;
    if info.get("sessionId")?.as_str()? != sid {
        return None;
    }
    let pid = info.get("pid")?;
    let pid = match pid.as_str() {
        Some(s) => s.parse().ok()?,
        None => i32::try_from(pid.as_i64()?).ok()?,
    };
    live_agent(pid, "claude").then_some(pid)
}

fn claude_activity(sid: &str) -> HashSet<i32> {
    let Ok(files) = fs::read_dir(claude_dir().join("sessions")) else {
        return HashSet::new();
    };
    files
        .flatten()
        .filter(|file| {
            let name = file.file_name();
            let name = name.to_string_lossy();
            !name.starts_with('.') && name.ends_with(".json")
        })
        .filter_map(|file| claude_pid(&file.path(), sid))
        .collect()
}

fn resumes(words: &[String], sid: &str, cwd: Option<&str>) -> bool {
    let args = codex_positionals(words, cwd);
    matches!(args.as_slice(), [sub, id, ..] if sub == "resume" && id == sid)
}

fn codex_resuming(sid: &str) -> HashSet<i32> {
    let pids = codex_clis();
    if pids.is_empty() {
        return HashSet::new();
    }
    // Unlike hook attribution, a remote exec must not hide a resume in another TTY.
    let list = pids
        .iter()
        .map(i32::to_string)
        .collect::<Vec<_>>()
        .join(",");
    let Ok(output) = run(
        "ps",
        &["-o", "pid=,tty=,args=", "-p", &list],
        Duration::from_secs(3),
    ) else {
        return HashSet::new();
    };
    let mut matches = HashSet::new();
    let mut ambiguous = Vec::new();
    for line in String::from_utf8_lossy(&output.stdout).lines() {
        let mut fields = line.split_whitespace();
        let Some(pid) = fields.next().and_then(|s| s.parse::<i32>().ok()) else {
            continue;
        };
        if matches!(fields.next(), None | Some("?" | "??" | "-")) {
            continue;
        }
        let words: Vec<_> = fields.map(str::to_owned).collect();
        if !words.iter().any(|w| w == "resume") || !words.iter().any(|w| w == sid) {
            continue;
        }
        if resumes(&words, sid, None) {
            matches.insert(pid);
        } else if words
            .iter()
            .any(|w| w == "--cd" || w.starts_with("-C") || w.starts_with("--cd="))
        {
            ambiguous.push((pid, words));
        }
    }
    // ps strips quotes, so a directory containing spaces can look like a subcommand.
    if !ambiguous.is_empty() {
        let pids: Vec<_> = ambiguous.iter().map(|(pid, _)| *pid).collect();
        let dirs = cwds(&pids);
        for (pid, words) in ambiguous {
            let cwd = dirs.get(&pid).map(String::as_str).unwrap_or("");
            if resumes(&words, sid, Some(cwd)) {
                matches.insert(pid);
            }
        }
    }
    matches
}

fn codex_activity(sid: &str) -> (HashSet<i32>, HashSet<i32>) {
    let mut holders = lsof_pids("codex", &codex_files(sid));
    if holders.is_empty() {
        return (holders, HashSet::new());
    }
    // A shared daemon can cache a disconnected session. Independent writers block it.
    holders
        .retain(|&pid| !proc_info(pid).is_some_and(|(_, _, path)| codex_role(&path) == "daemon"));
    let resumed = if holders.is_empty() {
        codex_resuming(sid)
    } else {
        HashSet::new()
    };
    (holders, resumed)
}

pub(super) fn running(kind: &str, sid: &str, panes: &Panes) -> BTreeSet<i32> {
    let (mut pids, mut resumed) = match kind {
        "claude" => (claude_activity(sid), HashSet::new()),
        "codex" => codex_activity(sid),
        "agy" => {
            let path = agy_dir().join("presence").join(format!("{sid}.lock"));
            (lsof_pids("agy", &[path]), HashSet::new())
        }
        _ => (HashSet::new(), HashSet::new()),
    };
    let me = env::var("RXR_SPID").unwrap_or_default();
    let mut latest: HashMap<i32, &Row> = HashMap::new();
    for row in panes
        .iter()
        .flat_map(|(_, rows)| rows)
        .filter(|r| r.kind == kind)
    {
        if let Ok(pid) = row.apid.parse::<i32>() {
            let current = latest.entry(pid).or_insert(row);
            if row.t0 > current.t0 {
                *current = row;
            }
        } else if row.apid == "-"
            && row.sid == sid
            && row.shell_owned()
            && row.state == "run"
            && row.spid != me
        {
            // Another shell claimed the session before the agent could report it.
            if let Some(pid) = row.spid.parse().ok().filter(|&pid| alive(pid)) {
                pids.insert(pid);
            }
        }
    }
    for (pid, row) in latest {
        if row.sid != sid {
            if row.state == "run" {
                resumed.remove(&pid); // argv is stale after /new or /resume.
            }
        } else if matches!(row.state.as_str(), "run" | "unk") && live_agent(pid, kind) {
            pids.insert(pid);
        }
    }
    pids.into_iter().chain(resumed).collect()
}

fn newest_block(panes: &Panes, matches: impl Fn(&Row) -> bool) -> Option<&str> {
    let mut best = None;
    for (block, rows) in panes {
        for row in rows {
            if matches(row) && best.map_or(true, |(_, time)| row.t0 > time) {
                best = Some((block.as_str(), row.t0));
            }
        }
    }
    best.map(|(block, _)| block)
}

pub(super) fn location(pid: i32, panes: &Panes) -> String {
    let process = proc_info(pid);
    let id = pid.to_string();
    let shell = |spid: &str| {
        newest_block(panes, |r| {
            r.shell_owned() && r.state == "run" && r.spid == spid
        })
    };
    let block = newest_block(panes, |r| r.apid == id)
        .or_else(|| shell(&id))
        .or_else(|| shell(&process.as_ref()?.0.to_string()));
    if let Some(block) = block {
        return label_of(block);
    }
    if let Some((_, _, path)) = process {
        if let Some(app) = path.strip_prefix("/Applications/") {
            let name = app.split('/').next().unwrap_or_default();
            let name = safe(name.strip_suffix(".app").unwrap_or(name));
            return if zh() {
                format!("{name}（pid {pid}）")
            } else {
                format!("{name} (pid {pid})")
            };
        }
    }
    let tty = ps(pid, "tty=");
    let tty = safe(if tty.is_empty() { "?" } else { &tty });
    if zh() {
        format!("不在 rxr 的记录里（pid {pid}，终端 {tty}）")
    } else {
        format!("not in rxr records (pid {pid}, tty {tty})")
    }
}
