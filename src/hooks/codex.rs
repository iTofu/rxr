//! Codex runs hooks in a shared daemon. Its environment cannot identify a pane.

use super::{error_name, note, record_start, rex, Start};
use crate::owners::{shell_owner, Owner};
use crate::pending::{self, Candidate, Pending};
use crate::process::{
    agent_of, alive, ancestors, codex_clis, codex_dir, codex_role, codex_tuis, cwds,
    process_identities,
};
use crate::storage::{all_panes, load, lock_session, pane_file, state_dir, valid_uuid};
use std::collections::{HashMap, HashSet};
use std::env;
use std::fs;
use std::io;
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

struct Execution {
    block: String,
    shell: i32,
    generation: String,
    pid: i32,
}

fn legacy_owners() -> HashMap<i32, (u64, Option<String>)> {
    let mut owners = HashMap::new();
    // A merge can hide a live shell's only claim. Equal times in different
    // blocks are ambiguous, even if one of the blocks has more rows.
    for (block, rows) in all_panes(true) {
        for row in rows.iter().filter(|r| r.shell_owned()) {
            let Ok(pid) = row.spid.parse() else { continue };
            let (time, owner) = owners.entry(pid).or_insert((0, None));
            if row.t0 > *time {
                *time = row.t0;
                *owner = Some(block.clone());
            } else if row.t0 == *time && owner.as_ref() != Some(&block) {
                *owner = None;
            }
        }
    }
    owners
}

fn panes(tuis: &[i32]) -> Vec<Execution> {
    let state = state_dir();
    let mut legacy = None;
    let mut found = Vec::new();
    for &pid in tuis {
        let chain = ancestors(pid);
        let Some(((_, base, path), parents)) = chain.split_first() else {
            continue;
        };
        if base != "codex" || codex_role(path) != "cli" {
            continue;
        }
        for (shell, name, _) in parents {
            if agent_of(name).is_some() || matches!(name.as_str(), "tmux" | "screen") {
                break;
            }
            if name.trim_start_matches('-') != "zsh" {
                continue;
            }
            let (block, generation) = match shell_owner(&state, *shell) {
                Owner::Live { block, generation } => (block, generation),
                Owner::Unknown => break,
                Owner::Missing => match legacy.get_or_insert_with(legacy_owners).get(shell) {
                    Some((_, Some(block))) => (block.clone(), String::new()),
                    Some((_, None)) => break,
                    None => continue,
                },
            };
            found.push(Execution {
                block,
                shell: *shell,
                generation,
                pid,
            });
            break;
        }
    }
    found
}

fn in_directory(pids: &[i32], cwd: &str) -> Vec<i32> {
    if cwd.is_empty() || pids.is_empty() {
        return Vec::new();
    }
    let tuis = codex_tuis(pids);
    let dirs = cwds(&tuis.keys().copied().collect::<Vec<_>>());
    pids.iter()
        .copied()
        .filter(|pid| {
            let Some(words) = tuis.get(pid) else {
                return false;
            };
            codex_dir(words, dirs.get(pid).map(String::as_str)).as_deref() == Some(cwd)
        })
        .collect()
}

fn clients(cwd: &str) -> Vec<i32> {
    for (pid, base, path) in ancestors(unsafe { libc::getppid() }) {
        if base != "codex" {
            continue;
        }
        match codex_role(&path) {
            "daemon" => break,
            "cli" if codex_tuis(&[pid]).contains_key(&pid) => return vec![pid],
            _ => return Vec::new(),
        }
    }
    in_directory(&codex_clis(), cwd)
}

fn capture(
    execution: Execution,
    process: &str,
    started: SystemTime,
) -> io::Result<Option<Candidate>> {
    let path = pane_file(&execution.block);
    let rows = load(&path);
    match fs::metadata(path) {
        Ok(info) if info.modified()? > started => return Ok(None),
        Ok(_) => (),
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            if execution.generation.is_empty() {
                return Ok(None);
            }
        }
        Err(e) => return Err(e),
    }
    Ok(Some(Candidate {
        block: execution.block,
        shell: execution.shell,
        generation: execution.generation,
        pid: execution.pid,
        process: process.to_owned(),
        snapshot: pending::snapshot(&rows, execution.shell),
    }))
}

pub(super) fn start(sid: &str, cwd: &str) -> io::Result<()> {
    let started = SystemTime::now();
    let directory = fs::canonicalize(cwd).unwrap_or_else(|_| Path::new(cwd).to_owned());
    let directory = directory.to_string_lossy();
    let tuis = clients(&directory);
    if tuis.is_empty() {
        return Ok(());
    }
    if !valid_uuid(sid) || cwd.is_empty() {
        // Embedded clients can omit the directory or supply a nonstandard ID.
        if tuis.len() == 1 {
            if let Some(execution) = panes(&tuis).first() {
                let start = Start {
                    kind: "codex",
                    sid,
                    apid: execution.pid,
                    spid: execution.shell.to_string(),
                    cwd,
                    lcwd: "-",
                };
                record_start(&execution.block, &start, None)?;
            }
        }
        return Ok(());
    }
    let identities = process_identities(&tuis);
    let mut candidates = Vec::new();
    for execution in panes(&tuis) {
        let Some(identity) = identities.get(&execution.pid).filter(|s| !s.is_empty()) else {
            continue;
        };
        if let Some(candidate) = capture(execution, identity, started)? {
            candidates.push(candidate);
        }
    }
    if candidates.is_empty() {
        return Ok(());
    }
    let attempt = Pending {
        sid: sid.to_owned(),
        started: started
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos() as u64,
        cwd: directory.into_owned(),
        candidates,
    };
    // Only the initial scan can establish that a client was uncontested.
    // Publish even on a lock timeout so a subsequent retry can recover it.
    let lock = lock_session(sid);
    pending::publish(&attempt)?;
    if lock.is_some() && tuis.len() == 1 && bind(&attempt, &attempt.candidates[0])? {
        return Ok(());
    }
    drop(lock);
    spawn_worker(&attempt)
}

fn spawn_worker(attempt: &Pending) -> io::Result<()> {
    let mut command = Command::new(env::current_exe()?);
    command
        .arg("codex-match")
        .arg(&attempt.sid)
        .arg(attempt.started.to_string())
        .current_dir("/")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(target_os = "macos")]
    {
        let mut path = env::var_os("PATH").unwrap_or_default();
        path.push(":/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS");
        command.env("PATH", path);
    }
    // setsid is async-signal-safe. The hook exits before the TUI can publish
    // its first report, so the worker must outlive the hook and its terminal.
    unsafe {
        command.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    command.spawn()?;
    Ok(())
}

fn bind(attempt: &Pending, candidate: &Candidate) -> io::Result<bool> {
    let start = Start {
        kind: "codex",
        sid: &attempt.sid,
        apid: candidate.pid,
        spid: candidate.shell.to_string(),
        cwd: &attempt.cwd,
        lcwd: "-",
    };
    if !record_start(&candidate.block, &start, Some((candidate, attempt.started)))? {
        return Ok(false);
    }
    let mut superseded = pending::outstanding(Some(&attempt.sid));
    superseded.retain(|other| other.started <= attempt.started);
    pending::consume(&superseded);
    Ok(true)
}

fn matching_executions<'a>(cwd: &str, mut hits: Vec<&'a Candidate>) -> Vec<&'a Candidate> {
    hits.retain(|c| alive(c.pid));
    if hits.is_empty() {
        return hits;
    }
    let ids = process_identities(&hits.iter().map(|c| c.pid).collect::<Vec<_>>());
    hits.retain(|c| ids.get(&c.pid) == Some(&c.process));
    let tuis = in_directory(&hits.iter().map(|c| c.pid).collect::<Vec<_>>(), cwd);
    let current = panes(&tuis);
    hits.retain(|c| {
        current.iter().any(|e| {
            e.pid == c.pid
                && e.shell == c.shell
                && e.block == c.block
                && e.generation == c.generation
        })
    });
    hits
}

// Return true once the worker should stop, including a conflicting result.
fn check(attempt: &Pending, reports: &[Option<String>]) -> io::Result<bool> {
    if !pending::exists(attempt) {
        return Ok(true);
    }
    let hits = attempt
        .candidates
        .iter()
        .zip(reports)
        .filter(|(_, id)| id.as_ref() == Some(&attempt.sid))
        .map(|(candidate, _)| candidate)
        .collect::<HashSet<_>>();
    if hits.is_empty() {
        return Ok(false);
    }
    let matches = matching_executions(&attempt.cwd, hits.into_iter().collect());
    if let [candidate] = matches.as_slice() {
        // A concurrent resume may have consumed the evidence while we waited.
        let Some(_lock) = lock_session(&attempt.sid) else {
            return Ok(true);
        };
        if pending::exists(attempt) && rex::report(candidate).as_ref() == Some(&attempt.sid) {
            bind(attempt, candidate)?;
        }
    }
    Ok(!matches.is_empty())
}

// Reuse even a negative probe during one list request, never for confirmation.
pub fn retry_pending(block: Option<&str>) {
    let mut cache = HashMap::new();
    for attempt in pending::outstanding(None) {
        if block.is_some_and(|b| {
            !attempt
                .candidates
                .iter()
                .any(|c| c.block == b && alive(c.pid))
        }) {
            continue;
        }
        let reports: Vec<_> = attempt
            .candidates
            .iter()
            .map(|c| {
                if !alive(c.pid) {
                    return None;
                }
                cache
                    .entry((c.block.clone(), c.pid))
                    .or_insert_with(|| rex::report(c))
                    .clone()
            })
            .collect();
        if let Err(error) = check(&attempt, &reports) {
            note(&format!("hook codex retry: {}", error_name(&error)));
        }
    }
}

pub fn pending_clients(attempts: &[Pending]) -> io::Result<HashSet<i32>> {
    let mut clients = HashSet::new();
    let Some(first) = attempts.first() else {
        return Ok(clients);
    };
    let candidates: HashSet<_> = attempts
        .iter()
        .flat_map(|a| &a.candidates)
        .filter(|c| alive(c.pid))
        .collect();
    let pids: HashSet<_> = candidates.iter().map(|c| c.pid).collect();
    let ids = process_identities(&pids.into_iter().collect::<Vec<_>>());
    for candidate in candidates {
        let Some(identity) = ids.get(&candidate.pid).filter(|s| !s.is_empty()) else {
            return Err(io::Error::other("cannot verify live client"));
        };
        if identity != &candidate.process {
            continue;
        }
        let reported = rex::report(candidate);
        if reported.is_none() || reported.as_ref() == Some(&first.sid) {
            clients.insert(candidate.pid);
        }
    }
    Ok(clients)
}

pub fn codex_match(args: &[String]) -> i32 {
    let [sid, stamp] = args else { return 0 };
    if !stamp.bytes().all(|b| b.is_ascii_digit()) {
        return 0;
    }
    let Ok(started) = stamp.parse() else { return 0 };
    if let Some(attempt) = pending::read_attempt(sid, started) {
        if let Err(error) = wait_for_report(&attempt) {
            note(&format!("hook codex match: {}", error_name(&error)));
        }
    }
    0
}

#[derive(Default)]
struct Schedule {
    step: usize,
    final_check: bool,
}

impl Schedule {
    fn delay(&mut self, elapsed: Duration, busy: bool) -> Duration {
        const MILLIS: &[u64] = &[
            200, 500, 1000, 2000, 4000, 8000, 8000, 15000, 15000, 30000, 30000,
        ];
        let short = MILLIS.get(self.step).copied().map(Duration::from_millis);
        self.step += 1;
        if busy {
            return short.unwrap_or(Duration::from_secs(60));
        }
        if let Some(delay) = short.filter(|d| elapsed + *d < Duration::from_secs(120)) {
            return delay;
        }
        // Status may go idle just before the first resume record is published.
        self.final_check = true;
        Duration::from_secs(1)
    }
}

fn busy_blocks<'a>(
    candidates: &'a [Candidate],
    reports: &[Option<String>],
    busy: impl Fn(&Candidate) -> bool,
) -> Vec<&'a str> {
    candidates
        .iter()
        .zip(reports)
        .filter(|(c, report)| report.is_none() && busy(c))
        .map(|(c, _)| c.block.as_str())
        .collect()
}

fn wait_for_report(attempt: &Pending) -> io::Result<()> {
    let start = Instant::now();
    let mut schedule = Schedule::default();
    loop {
        let reports: Vec<_> = attempt.candidates.iter().map(rex::report).collect();
        if check(attempt, &reports)? || schedule.final_check {
            return Ok(());
        }
        let busy = busy_blocks(&attempt.candidates, &reports, rex::busy);
        let delay = schedule.delay(start.elapsed(), !busy.is_empty());
        if busy.is_empty() {
            thread::sleep(delay);
        } else {
            rex::wait(&busy, delay);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn candidates() -> [Candidate; 2] {
        [601, 602].map(|pid| Candidate {
            block: format!("block:{pid}"),
            shell: pid - 100,
            generation: String::new(),
            pid,
            process: "ttys001 start".into(),
            snapshot: pending::snapshot(&[], pid - 100),
        })
    }

    #[test]
    fn busy_first_turn_can_publish_after_38_minutes() {
        let clients = candidates();
        let mut clock = Duration::ZERO;
        let mut schedule = Schedule::default();
        let turn = Duration::from_secs(2278);
        let mut delays = Vec::new();
        while clock < turn {
            let blocks = busy_blocks(&clients, &[None, None], |c| c.pid == 602);
            assert_eq!(blocks, ["block:602"]);
            let delay = schedule.delay(clock, !blocks.is_empty());
            assert!(!schedule.final_check);
            assert!(delay <= Duration::from_secs(60));
            delays.push(delay.as_millis());
            clock += delay;
        }
        assert_eq!(
            &delays[..12],
            &[200, 500, 1000, 2000, 4000, 8000, 8000, 15000, 15000, 30000, 30000, 60000]
        );
        assert!(clock < turn + Duration::from_secs(60));
        // The matching owner just went idle. Allow one last late report.
        assert_eq!(schedule.delay(clock, false), Duration::from_secs(1));
        assert!(schedule.final_check);
    }

    #[test]
    fn busy_with_a_different_report_does_not_extend_the_search() {
        let clients = candidates();
        let mut clock = Duration::ZERO;
        let mut schedule = Schedule::default();
        while !schedule.final_check {
            let reports = [Some("a1000000-0000-4000-8000-000000000001".into()), None];
            let blocks = busy_blocks(&clients, &reports, |c| {
                assert_eq!(
                    c.pid, 602,
                    "the reported client must not keep the worker busy"
                );
                false
            });
            assert!(blocks.is_empty());
            clock += schedule.delay(clock, !blocks.is_empty());
            assert!(clock <= Duration::from_secs(120));
        }
        assert_eq!(clock, Duration::from_millis(114700));
    }

    #[test]
    fn status_from_a_replacement_pid_cannot_keep_the_worker_alive() {
        let clients = candidates();
        let mut clock = Duration::ZERO;
        let mut schedule = Schedule::default();
        while !schedule.final_check {
            let owner = if clock.as_secs() < 240 { 602 } else { 603 };
            let blocks = busy_blocks(&clients, &[None, None], |c| c.pid == owner);
            clock += schedule.delay(clock, !blocks.is_empty());
            assert!(clock < Duration::from_secs(340));
        }
        assert!(clock >= Duration::from_secs(240));
    }
}
