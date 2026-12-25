use std::env;
use std::io;

use crate::process::same_process;
use crate::storage::{all_panes, load, lock_pane, now, pane_file, save, valid_block, Row};

use super::{
    clipped_cmd, color, current_pane, display_cmd, display_ids, label_of, name_of, noun, pad,
    resume_line, safe, tilde, times, tr, transcript_exists, when, width, GRAY, GREEN, RED, YELLOW,
};

pub fn boot() -> i32 {
    if still_open() {
        return 0;
    }
    let Some((block, entries)) = current_pane() else {
        return 0;
    };
    let Some(last) = entries.last() else {
        return 0;
    };
    if last.kind == "cmd" {
        boot_commands(&block, &entries, &last.cwd);
        return 0;
    }
    if last.has_id() && !transcript_exists(last) {
        return 0;
    }

    let (shown, later) = banner_session(&block, last);
    agent_header(last, &shown);
    if !last.has_id() {
        eprintln!(
            "{}",
            color(
                GRAY,
                tr(
                    "  No session ID was recorded, so it cannot be resumed; the command is above",
                    "  没记到会话 ID，接不回；原命令在上面"
                )
            )
        );
        if let Some(older) = resumable(&entries) {
            earlier(&block, older);
        }
        return 0;
    }
    if let Some(label) = later {
        let subject = noun(&last.kind);
        eprintln!(
            "{}",
            color(
                GRAY,
                &format_tr!(
                    "  This {subject} was resumed later in {label}; nothing prefilled here",
                    "  这个{subject}后来在 {label} 接回过，这里不再预填"
                )
            )
        );
        return 0;
    }
    if last.state == "unk" {
        eprintln!(
            "{}",
            color(
                GRAY,
                tr(
                    "  Not sure it was interrupted, so nothing is prefilled; type rxr to resume",
                    "  不确定它是不是被打断的，所以没有预填；要接回就敲 rxr"
                )
            )
        );
        return 0;
    }

    let prefill = last.state != "exit";
    let hint = if prefill {
        tr(
            "  The resume command is filled in: Enter resumes, Ctrl-C clears it. More: rxr",
            "  命令已经填好，回车接回；不想接回就按 Ctrl-C 清掉。看更多：rxr",
        )
    } else {
        tr(
            "  To resume, press ↑ to find the resume command",
            "  想接回的话，按 ↑ 能翻到接回命令",
        )
    };
    eprintln!("{}", color(GRAY, hint));
    let line = resume_line(last);
    if !last.flags.contains('h') {
        if mark_history(&block, last).is_err() {
            return 1;
        }
        println!("H\t{line}");
    }
    if prefill {
        println!("Z\t{line}");
    }
    0
}

/// The shell of the pane's last entry is still there, so nothing was interrupted: this is a
/// nested shell, or the same shell after `exec zsh` or a restore by Rex.
fn still_open() -> bool {
    let Some(block) = env::var("REX_BLOCK").ok().filter(|s| valid_block(s)) else {
        return false;
    };
    let path = pane_file(&block);
    let rows = load(&path);
    // The last of the rows from the newest second is the one that ran last.
    let Some(last) = rows.iter().max_by_key(|row| row.t0) else {
        return false;
    };
    let shell = last.spid.parse();
    if !shell.is_ok_and(|pid| same_process(pid, last.t0)) {
        return false;
    }
    if last.shell_owned() && last.state == "run" && env::var("RXR_SPID").as_ref() == Ok(&last.spid)
    {
        // exec replaced the shell before its precmd could finish this command.
        let _lock = lock_pane(&path);
        let mut rows = load(&path);
        if let Some(row) = rows
            .iter_mut()
            .find(|r| r.key == last.key && r.state == "run")
        {
            row.t1 = now();
            row.state = "exit".into();
            row.code = "-".into();
            let _ = save(&path, &rows);
        }
    }
    true
}

fn mark_history(block: &str, last: &Row) -> io::Result<()> {
    let path = pane_file(block);
    let _lock = lock_pane(&path);
    // A hook may have replaced the row or added a Codex binding during the lookup.
    let mut fresh = load(&path);
    for row in &mut fresh {
        if row.key == last.key && row.sid == last.sid && !row.flags.contains('h') {
            row.flags.retain(|c| c != '-');
            row.flags.push('h');
        }
    }
    save(&path, &fresh)
}

fn banner_session(block: &str, row: &Row) -> (String, Option<String>) {
    if !row.has_id() {
        return (String::new(), None);
    }
    // Resolve the prefix and the newest owner from the same snapshot.
    let panes = all_panes(false);
    let ids = display_ids(&panes);
    let shown = safe(ids.get(&row.sid).unwrap_or(&row.sid));
    let mut latest = block;
    let mut start = row.t0;
    for (pane, entries) in &panes {
        for entry in entries {
            if entry.kind == row.kind && entry.sid == row.sid && entry.t0 > start {
                latest = pane;
                start = entry.t0;
            }
        }
    }
    (shown, (latest != block).then(|| label_of(latest)))
}

fn rule(title: &str) {
    let bar = "─".repeat(60usize.saturating_sub(width(title)).max(4));
    eprintln!("\n{}", color(GRAY, &format!("{title}{bar}")));
}

fn agent_header(row: &Row, shown: &str) {
    rule(tr(
        "── Before Rex restarted, this pane was running ",
        "── Rex 重启前，这个窗格在跑 ",
    ));
    let mut head = format!("  {}  ", color(YELLOW, &name_of(&row.kind)));
    if row.has_id() {
        head.push_str(&format!("{} {shown}  ", noun(&row.kind)));
    }
    let (state, code) = match row.state.as_str() {
        "exit" => (tr("exited normally", "已正常退出"), GREEN),
        "unk" => (tr("state unknown", "状态不明"), GRAY),
        _ => (tr("interrupted by restart", "被重启打断"), RED),
    };
    let stamp = when(row.t1);
    let at = if row.state == "exit" {
        format_tr!("({stamp})", "（{stamp}）")
    } else {
        format_tr!("(last seen {stamp})", "（最后记录 {stamp}）")
    };
    eprintln!("{head}{}  {}", color(code, state), color(GRAY, &at));

    let command = tr("command", "原命令");
    let dir = tr("dir", "目录");
    let last = tr("last in", "最后在");
    let columns = width(command).max(width(dir)).max(width(last)) + 2;
    eprintln!("  {}{}", pad(command, columns), display_cmd(row));
    eprintln!("  {}{}", pad(dir, columns), tilde(&row.cwd));
    if row.kind == "claude" && row.lcwd != "-" && row.lcwd != row.cwd {
        eprintln!("  {}{}", pad(last, columns), tilde(&row.lcwd));
    }
}

fn resumable(entries: &[Row]) -> Option<&Row> {
    entries
        .iter()
        .rev()
        .find(|row| row.has_id() && transcript_exists(row))
}

fn earlier(block: &str, row: &Row) {
    let mut what = name_of(&row.kind);
    let (shown, later) = banner_session(block, row);
    if row.has_id() {
        what.push_str(&format!(" {} {shown}{}", noun(&row.kind), times(row)));
    }
    let state = match later {
        Some(label) => format_tr!("resumed later in {label}", "后来在 {label} 接回过"),
        None => match row.state.as_str() {
            "exit" => tr("exited", "已退出"),
            "unk" => tr("state unknown", "状态不明"),
            _ => tr("interrupted", "被打断"),
        }
        .to_owned(),
    };
    eprintln!(
        "{}",
        color(
            GRAY,
            &format_tr!(
                "  Earlier: {what} ({state}); type rxr to see it",
                "  更早还有 {what}（{state}），敲 rxr 查看"
            )
        )
    );
}

fn boot_commands(block: &str, entries: &[Row], here: &str) {
    rule(tr(
        "── Before Rex restarted, recent commands in this pane ",
        "── Rex 重启前，这个窗格最近的命令 ",
    ));
    let older = resumable(entries).or_else(|| {
        entries
            .iter()
            .rev()
            .find(|row| row.kind != "cmd" && !row.has_id())
    });
    if let Some(row) = older {
        earlier(block, row);
    }
    let dir = tr("dir", "目录");
    eprintln!("  {dir}    {}", tilde(here));

    let mut commands = Vec::new();
    let mut time_width = 0;
    let mut state_width = 0;
    for row in entries.iter().rev().filter(|row| row.kind == "cmd").take(3) {
        let time = when(row.t0);
        let (state, code) = command_state(row);
        time_width = time_width.max(width(&time));
        state_width = state_width.max(width(&state));
        commands.push((row, time, state, code));
    }
    for (row, time, state, code) in commands.into_iter().rev() {
        let mut cmd = clipped_cmd(row, 70);
        if row.cwd != here {
            let other = tilde(&row.cwd);
            cmd.push_str(&color(
                GRAY,
                &format_tr!("  (in {other})", "  （在 {other}）"),
            ));
        }
        eprintln!(
            "  {}  {}  {cmd}",
            pad(&time, time_width),
            color(code, &pad(&state, state_width))
        );
    }
}

fn command_state(row: &Row) -> (String, u8) {
    match row.state.as_str() {
        "run" => (tr("interrupted by restart", "被重启打断").to_owned(), RED),
        "sig" => (tr("killed by a signal", "被信号终止").to_owned(), RED),
        _ if matches!(row.code.as_str(), "0" | "-") => (tr("finished", "已结束").to_owned(), GRAY),
        _ => {
            let code = safe(&row.code);
            (format_tr!("exit code {code}", "退出码 {code}"), GRAY)
        }
    }
}

#[test]
fn cmd_state_code_is_safe() {
    let row = Row {
        state: "exit".into(),
        code: "1\x1b]0;x\x07".into(),
        ..Row::default()
    };
    let (text, color) = command_state(&row);
    assert_eq!(text, tr("exit code 1?]0;x?", "退出码 1?]0;x?"));
    assert_eq!(color, GRAY);
}
