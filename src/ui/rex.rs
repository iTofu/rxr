use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::Path;
use std::sync::LazyLock;
use std::time::{Duration, SystemTime};

use regex::Regex;
use serde_json::Value;

use crate::hooks;
use crate::process::rex_json;
use crate::storage::{all_panes, ensure_dir, now, pane_file, state_dir, valid_block, TEMP_PREFIX};

use super::safe;

fn walk_layout<'a>(node: &'a Value, blocks: &mut Vec<&'a str>) {
    if let Some(block) = node["block_id"].as_str().filter(|id| !id.is_empty()) {
        blocks.push(block);
    }
    for side in ["before", "after"] {
        let child = &node["split"][side];
        if !child.is_null() {
            walk_layout(child, blocks);
        }
    }
}

fn tab_name(index: usize, window: &Value) -> String {
    static DEFAULT: LazyLock<Regex> = LazyLock::new(|| Regex::new("^Window [0-9a-f]{8}$").unwrap());
    let mut tab = format_tr!("tab {index}", "标签页 {index}");
    let name = window["label"].as_str().unwrap_or_default();
    if !name.is_empty() && !DEFAULT.is_match(name) {
        tab.push_str(&format_tr!(" \"{name}\"", "「{name}」"));
    }
    tab
}

fn read_labels() -> Option<HashMap<String, String>> {
    let mut labels = HashMap::new();
    let listing = rex_json(&["ls"])?;
    for session in listing["sessions"].as_array()? {
        let id = session["session_id"].as_str()?;
        let name = session["label"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or("?");
        let info = rex_json(&["session", "inspect", id])?;
        for (i, window) in info["windows"].as_array()?.iter().enumerate() {
            let mut blocks = Vec::new();
            for layer in window["layers"].as_array().into_iter().flatten() {
                walk_layout(&layer["layout"], &mut blocks);
            }
            let tab = tab_name(i + 1, window);
            for (j, block) in blocks.iter().enumerate() {
                let mut label = format!("{name} / {tab}");
                if blocks.len() > 1 {
                    let n = j + 1;
                    label.push_str(&format_tr!(" / pane {n}", " / 窗格 {n}"));
                }
                labels.insert((*block).to_owned(), safe(&label));
            }
        }
    }
    Some(labels)
}

pub(super) fn pane_labels() -> &'static HashMap<String, String> {
    static LABELS: LazyLock<HashMap<String, String>> =
        LazyLock::new(|| read_labels().unwrap_or_default());
    &LABELS
}

pub(super) fn short_block(block: &str) -> String {
    let name = block.strip_prefix("block:").unwrap_or(block);
    let start = name
        .char_indices()
        .rev()
        .nth(7)
        .map_or(0, |(index, _)| index);
    safe(&name[start..])
}

pub fn label_of(block: &str) -> String {
    let labels = pane_labels();
    if let Some(label) = labels.get(block) {
        return label.clone();
    }
    let short = short_block(block);
    if labels.is_empty() {
        format_tr!("pane {short}", "窗格 {short}")
    } else {
        format_tr!("closed pane {short}", "已关闭的窗格 {short}")
    }
}

const KEEP_CLOSED: u64 = 90 * 86400;

pub fn gc() -> i32 {
    hooks::gc(KEEP_CLOSED);
    // A partial inventory is not evidence that a pane has closed.
    let Some(live) = live_blocks().filter(|blocks| !blocks.is_empty()) else {
        return 0;
    };
    i32::from(clean_panes(&live).is_err())
}

fn live_blocks() -> Option<HashSet<String>> {
    let mut live = HashSet::new();
    let listing = rex_json(&["ls"])?;
    for session in listing["sessions"].as_array()? {
        let id = session["session_id"].as_str()?;
        let info = rex_json(&["block", "ls", "-s", id])?;
        for block in info["blocks"].as_array()? {
            let id = block["block_id"].as_str().filter(|id| valid_block(id))?;
            live.insert(id.to_owned());
        }
    }
    Some(live)
}

fn remove(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

fn clean_panes(live: &HashSet<String>) -> io::Result<()> {
    let state = state_dir();
    let closed = state.join(".closed");
    ensure_dir(&closed)?;
    let stamp = now();
    for (block, _) in all_panes(false) {
        let name = block.trim_start_matches("block:");
        let mark = closed.join(name);
        if live.contains(&block) {
            remove(&mark)?;
            continue;
        }
        if !mark.exists() {
            writeln!(File::create_new(&mark)?, "{stamp}")?;
            continue;
        }
        let text = fs::read_to_string(&mark)?;
        let since = text.trim().parse().unwrap_or(stamp);
        if stamp.saturating_sub(since) >= KEEP_CLOSED {
            remove(&pane_file(&block))?;
            remove(&mark)?;
            remove(&state.join(format!(".lock-{name}")))?;
        }
    }

    for item in fs::read_dir(&closed)? {
        let item = item?;
        let name = item.file_name();
        let text = name.to_string_lossy();
        if text.starts_with('.') {
            continue;
        }
        if !valid_block(&format!("block:{text}")) || !state.join(&name).is_file() {
            remove(&item.path())?;
        }
    }
    let current = SystemTime::now();
    for item in fs::read_dir(state)? {
        let item = item?;
        let name = item.file_name();
        let name = name.to_string_lossy();
        if !name.ends_with(".tmp") || (name.starts_with('.') && !name.starts_with(TEMP_PREFIX)) {
            continue;
        }
        let Ok(modified) = item.metadata().and_then(|m| m.modified()) else {
            continue;
        };
        if current.duration_since(modified).unwrap_or_default() > Duration::from_secs(3600) {
            remove(&item.path())?;
        }
    }
    Ok(())
}
