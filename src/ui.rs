use std::collections::{HashMap, HashSet};
use std::env;
use std::fs;
use std::io::{self, IsTerminal};
use std::mem::MaybeUninit;
use std::sync::LazyLock;
use std::time::UNIX_EPOCH;

use regex::Regex;
use unicode_width::UnicodeWidthChar;

use crate::agents::{agent, native_argv, stored, words_of, AGENTS};
use crate::process::{agent_of, proc_info, same_process};
use crate::storage::{all_panes, home, load, pane_file, state_dir, valid_block, Panes, Row};
use crate::{hooks, pending};

static CHINESE: LazyLock<bool> = LazyLock::new(zh);

fn tr(en: &'static str, cn: &'static str) -> &'static str {
    if *CHINESE {
        cn
    } else {
        en
    }
}

// Keep both sets of placeholders checked by the compiler.
macro_rules! format_tr {
    ($en:literal, $cn:literal $(,)?) => {
        if *crate::ui::CHINESE {
            format!($cn)
        } else {
            format!($en)
        }
    };
}

mod boot;
mod config;
mod help;
mod rex;
#[cfg(test)]
mod tests;

pub use boot::boot;
pub use config::{config, zh};
pub use help::help;
pub use rex::{gc, label_of};

const GRAY: u8 = 90;
const RED: u8 = 31;
const GREEN: u8 = 32;
const YELLOW: u8 = 33;

fn color(code: u8, text: &str) -> String {
    static ENABLED: LazyLock<bool> = LazyLock::new(|| {
        io::stderr().is_terminal() && env::var_os("NO_COLOR").unwrap_or_default().is_empty()
    });
    if *ENABLED {
        format!("\x1b[{code}m{text}\x1b[0m")
    } else {
        text.to_owned()
    }
}

fn width(text: &str) -> usize {
    static SGR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\x1b\[[0-9;]*m").unwrap());
    // The original tables count each code point, including combining marks.
    SGR.replace_all(text, "")
        .chars()
        .map(|c| c.width().unwrap_or(1).max(1))
        .sum()
}

fn pad(text: &str, columns: usize) -> String {
    format!("{text}{}", " ".repeat(columns.saturating_sub(width(text))))
}

pub fn safe(text: &str) -> String {
    static UNSAFE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{Cc}\p{Cf}]").unwrap());
    UNSAFE.replace_all(text, "?").into_owned()
}

pub fn tilde(path: &str) -> String {
    if path.is_empty() || path == "-" {
        return "-".into();
    }
    let home = home();
    match path.strip_prefix(home.to_string_lossy().as_ref()) {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => safe(&format!("~{rest}")),
        _ => safe(path),
    }
}

pub fn when(ts: u64) -> String {
    let Ok(seconds) = libc::time_t::try_from(ts) else {
        return "-".into();
    };
    let mut local = MaybeUninit::<libc::tm>::uninit();
    // SAFETY: localtime_r writes to our own tm and initializes it on success.
    if seconds == 0 || unsafe { libc::localtime_r(&seconds, local.as_mut_ptr()) }.is_null() {
        return "-".into();
    }
    let time = unsafe { local.assume_init() };
    format!(
        "{:02}-{:02} {:02}:{:02}:{:02}",
        time.tm_mon + 1,
        time.tm_mday,
        time.tm_hour,
        time.tm_min,
        time.tm_sec
    )
}

pub fn short_id(sid: &str) -> String {
    let length = if sid.starts_with("ses_") { 12 } else { 8 };
    sid.chars().take(length).collect()
}

fn name_of(kind: &str) -> String {
    match agent(kind) {
        Some(a) => a.name.to_owned(),
        None => safe(kind),
    }
}

fn noun(kind: &str) -> &'static str {
    if kind == "agy" {
        tr("conversation", "对话")
    } else {
        tr("session", "会话")
    }
}

// Even a single-pane list must disambiguate prefixes against every pane.
fn display_ids(panes: &Panes) -> HashMap<String, String> {
    let mut groups = HashMap::<String, HashSet<&str>>::new();
    for (_, rows) in panes {
        for row in rows.iter().filter(|r| r.has_id()) {
            groups
                .entry(short_id(&row.sid))
                .or_default()
                .insert(&row.sid);
        }
    }
    let mut ids = HashMap::new();
    for (prefix, group) in groups {
        let unique = group.len() == 1;
        for sid in group {
            ids.insert(
                sid.to_owned(),
                if unique {
                    prefix.clone()
                } else {
                    sid.to_owned()
                },
            );
        }
    }
    ids
}

fn resume_line(row: &Row) -> String {
    let command = native_argv(&row.kind, &row.sid).join(" ");
    format!("rxr resume {}  # {command}", row.sid)
}

fn display_cmd(row: &Row) -> String {
    let mut cmd = row.cmd.as_str();
    if cmd.starts_with("rxr resume") {
        if let Some((_, native)) = cmd.split_once('#') {
            if !native.trim().is_empty() {
                cmd = native.trim();
            }
        }
    }
    safe(&mask(cmd))
}

fn mask(cmd: &str) -> String {
    static SECRET: LazyLock<Regex> =
        LazyLock::new(|| Regex::new("(?i)token|key|secret|password|passwd|auth|bearer").unwrap());
    if let Some(program) = cmd.strip_suffix(" [hidden]").filter(|s| !s.contains(' ')) {
        return format_tr!("{program} [arguments hidden]", "{program} [参数已隐去]");
    }
    if SECRET.is_match(cmd) || has_long_run(cmd) {
        let words = words_of(cmd);
        let program = words
            .first()
            .and_then(|s| s.rsplit('/').next())
            .unwrap_or("");
        return format_tr!("{program} [arguments hidden]", "{program} [参数已隐去]");
    }
    cmd.to_owned()
}

fn has_long_run(cmd: &str) -> bool {
    static LONG: LazyLock<Regex> = LazyLock::new(|| Regex::new("[A-Za-z0-9]{20,}").unwrap());
    static ID: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|ses_[0-9A-Za-z]{26}")
            .unwrap()
    });
    if !LONG.is_match(cmd) {
        return false;
    }
    // Only a whole ID is exempt. The left boundary also excludes an underscore.
    let bytes = cmd.as_bytes();
    let mut rest = String::new();
    let mut start = 0;
    for id in ID.find_iter(cmd) {
        if id.start() > 0
            && (bytes[id.start() - 1].is_ascii_alphanumeric() || bytes[id.start() - 1] == b'_')
        {
            continue;
        }
        if bytes.get(id.end()).is_some_and(u8::is_ascii_alphanumeric) {
            continue;
        }
        rest.push_str(&cmd[start..id.start()]);
        start = id.end();
    }
    rest.push_str(&cmd[start..]);
    LONG.is_match(&rest)
}

fn times(row: &Row) -> String {
    if row.n > 1 {
        format!(" ×{}", row.n)
    } else {
        String::new()
    }
}

fn clipped_cmd(row: &Row, limit: usize) -> String {
    let mut cmd = display_cmd(row);
    let suffix = times(row);
    let available = limit.saturating_sub(suffix.chars().count());
    if cmd.chars().count() > available {
        cmd = cmd.chars().take(available.saturating_sub(1)).collect();
        cmd.push('…');
    }
    cmd + &suffix
}

fn running_agent(row: &Row) -> bool {
    let Ok(pid) = row.apid.parse() else {
        return false;
    };
    if !same_process(pid, row.t1) {
        return false;
    }
    proc_info(pid).is_some_and(|(_, base, _)| {
        agent(&row.kind).is_none() || agent_of(&base) == Some(row.kind.as_str())
    })
}

fn state_label(row: &Row) -> (&'static str, u8) {
    let state = row.state.as_str();
    if matches!(state, "run" | "unk") && row.kind != "cmd" && running_agent(row) {
        return (tr("running", "运行中"), YELLOW);
    }
    if state == "run"
        && row.apid == "-"
        && row.spid.parse().is_ok_and(|pid| same_process(pid, row.t0))
    {
        return (tr("running", "运行中"), YELLOW);
    }
    match state {
        "run" | "sig" => (tr("interrupted", "被打断"), RED),
        "exit" => (tr("exited", "已退出"), GREEN),
        _ => (tr("state unknown", "状态不明"), GRAY),
    }
}

fn transcript_exists(row: &Row) -> bool {
    stored(&row.kind, &row.sid) != Some(false)
}

fn can_prefill(row: &Row) -> bool {
    // opencode 2.x may create a new session when given a deleted ID.
    row.has_id() && (row.kind != "opencode" || transcript_exists(row))
}

fn current_pane() -> Option<(String, Vec<Row>)> {
    let block = env::var("REX_BLOCK").ok().filter(|s| valid_block(s))?;
    hooks::retry_pending(Some(&block));
    let mut entries = load(&pane_file(&block));
    // Stable sort: file order is run order for entries from the same second.
    entries.sort_by_key(|row| row.t0);
    Some((block, entries))
}

pub fn ui(args: &[String]) -> i32 {
    if args.first().is_some_and(|arg| arg == "-a") {
        hooks::retry_pending(None);
        show_all();
        return 0;
    }
    let (_, entries) = current_pane().unwrap_or_default();
    if entries.is_empty() && args.is_empty() {
        eprintln!(
            "{}",
            tr(
                "rxr: nothing recorded in this pane yet. All panes: rxr -a",
                "rxr：这个窗格还没有记录。看所有窗格：rxr -a"
            )
        );
        return 0;
    }

    // Keep rows in display order, numbering from the bottom.
    let count = entries.len();
    let requested = if let Some(arg) = args.first() {
        let n = arg.trim().parse::<usize>().unwrap_or(0);
        if !(1..=count).contains(&n) {
            eprintln!(
                "{}",
                format_tr!(
                    "rxr: there is no entry {arg} (this pane has {count})",
                    "rxr：没有第 {arg} 条（这个窗格有 {count} 条）"
                )
            );
            return 2;
        }
        Some(count - n)
    } else {
        None
    };
    let pick = match requested {
        Some(i) => can_prefill(&entries[i]).then_some(i),
        None => entries.iter().rposition(can_prefill),
    };
    let ids = if entries.iter().any(Row::has_id) {
        display_ids(&all_panes(false))
    } else {
        HashMap::new()
    };
    print_table(&entries, &ids, pick);
    eprintln!("  {}", color(GRAY, &seen_line()));
    if let Some(i) = pick {
        println!("Z\t{}", resume_line(&entries[i]));
    } else if let Some(i) = requested {
        let n = count - i;
        let error = if entries[i].has_id() {
            format_tr!(
                "Entry {n} was not found in the opencode database.",
                "在 opencode 数据库中找不到第 {n} 条会话。"
            )
        } else {
            format_tr!(
                "Entry {n} has no session ID; it cannot be resumed.",
                "第 {n} 条没有会话 ID，接不回。"
            )
        };
        eprintln!("{error}");
        return 1;
    } else {
        eprintln!(
            "{}",
            tr(
                "No agent session in this pane can be resumed.",
                "这个窗格没有能接回的 agent 会话。"
            )
        );
    }
    0
}

fn table_row(number: usize, row: &Row, ids: &HashMap<String, String>) -> [String; 6] {
    let kind = if row.kind == "cmd" {
        tr("command", "命令").to_owned()
    } else {
        color(YELLOW, &name_of(&row.kind))
    };
    let (state, code) = state_label(row);
    let what = if row.has_id() {
        let sid = ids.get(&row.sid).unwrap_or(&row.sid);
        format!("{} {}{}", noun(&row.kind), safe(sid), times(row))
    } else {
        clipped_cmd(row, 40)
    };
    [
        number.to_string(),
        when(row.t0),
        kind,
        color(code, state),
        what,
        tilde(&row.cwd),
    ]
}

fn print_table(entries: &[Row], ids: &HashMap<String, String>, mark: Option<usize>) {
    let header = [
        "#",
        tr("time", "时间"),
        tr("type", "类型"),
        tr("state", "状态"),
        tr("what", "内容"),
        tr("dir", "目录"),
    ];
    let mut widths = header.map(width);
    let mut rows = Vec::with_capacity(entries.len());
    for (index, entry) in entries.iter().enumerate() {
        let row = table_row(entries.len() - index, entry, ids);
        for (size, cell) in widths.iter_mut().zip(&row) {
            *size = (*size).max(width(cell));
        }
        rows.push(row);
    }

    let line = |cells: [&str; 6]| {
        let mut text = String::from("  ");
        for i in 0..5 {
            text.push_str(&pad(cells[i], widths[i]));
            text.push_str("  ");
        }
        text.push_str(cells[5]);
        text
    };
    eprintln!("{}", color(GRAY, &line(header)));
    for (index, row) in rows.iter().enumerate() {
        let mut text = line(row.each_ref().map(String::as_str));
        if mark == Some(index) {
            text.push_str(&color(GRAY, tr("  ← prefilled", "  ← 已预填")));
        }
        eprintln!("{text}");
    }
}

fn seen_line() -> String {
    let state = state_dir();
    let mut parts = Vec::new();
    for a in AGENTS {
        let short = a.short;
        let path = state.join(format!(".seen-{}", a.kind));
        let part = match fs::metadata(path).and_then(|m| m.modified()) {
            Ok(time) => format!(
                "{short} {}",
                when(
                    time.duration_since(UNIX_EPOCH)
                        .unwrap_or_default()
                        .as_secs()
                )
            ),
            Err(_) => format_tr!("{short} never", "{short} 无记录"),
        };
        parts.push(part);
    }
    format!(
        "{}{}",
        tr("Last recorded: ", "各家最后记录："),
        parts.join(" · ")
    )
}

fn show_all() {
    let mut panes = all_panes(false);
    panes.retain(|(_, rows)| !rows.is_empty());
    for (_, rows) in &mut panes {
        rows.sort_by_key(|row| row.t0);
    }
    panes.sort_by_key(|(_, rows)| rows.last().unwrap().t0);

    // Pending attempts arrive newest first. Only the first cwd for each
    // unassigned session belongs in this list.
    let mut known: HashSet<_> = panes
        .iter()
        .flat_map(|(_, rows)| rows)
        .filter(|row| row.kind == "codex")
        .map(|row| row.sid.clone())
        .collect();
    let mut unassigned = pending::outstanding(None);
    unassigned.retain(|attempt| known.insert(attempt.sid.clone()));

    if panes.is_empty() && unassigned.is_empty() {
        eprintln!(
            "{}",
            tr("rxr: nothing recorded yet.", "rxr：还没有任何记录。")
        );
        return;
    }
    let here = env::var("REX_BLOCK").unwrap_or_default();
    let ids = display_ids(&panes);
    for (block, rows) in &panes {
        let mut head = label_of(block);
        if rex::pane_labels().contains_key(block) {
            if block == &here {
                head.push_str(tr(" (this pane)", "（就是这里）"));
            }
            head.push_str("  ");
            head.push_str(&rex::short_block(block));
        }
        eprintln!("{}", color(GRAY, &format!("── {head}")));
        print_table(rows, &ids, None);
        eprintln!();
    }
    if !unassigned.is_empty() {
        eprintln!(
            "{}",
            color(
                YELLOW,
                tr(
                    "Codex sessions awaiting pane identification · use the full ID with rxr resume",
                    "待确认窗格的 Codex 会话 · 使用 rxr resume 和完整 ID 接回"
                )
            )
        );
        for attempt in unassigned {
            eprintln!("  {}  {}", attempt.sid, tilde(&attempt.cwd));
        }
        eprintln!();
    }
    if !panes.is_empty() && rex::pane_labels().is_empty() {
        eprintln!(
            "{}",
            color(
                GRAY,
                tr(
                    "(cannot reach the Rex Server, so pane names are not shown)",
                    "（连不上 Rex Server，窗格名称显示不出来）"
                )
            )
        );
    }
    eprintln!("  {}", color(GRAY, &seen_line()));
    eprintln!(
        "  {}",
        color(
            GRAY,
            tr(
                "To resume one: rxr resume <session ID> (the part of the ID shown is enough)",
                "接回其中一条：rxr resume <会话 ID>（ID 写列表里显示的那几位就够）"
            )
        )
    );
}
