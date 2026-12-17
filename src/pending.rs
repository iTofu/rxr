//! Private, immutable evidence captured at Codex SessionStart.

use crate::storage::{atomic, state_dir, valid_block, valid_uuid, Row};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fmt::Write;
use std::fs::{self, OpenOptions};
use std::io::{self, BufReader};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Candidate {
    pub block: String,
    pub shell: i32,
    pub generation: String,
    pub pid: i32,
    pub process: String,
    pub snapshot: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Pending {
    // The filename is the sole source of the ID and the event order.
    #[serde(skip)]
    pub sid: String,
    #[serde(skip)]
    pub started: u64,
    pub cwd: String,
    pub candidates: Vec<Candidate>,
}

// Match json.dumps(..., ensure_ascii=True), including its UTF-16 surrogate pairs.
fn quoted(out: &mut String, field: &str) {
    let escaped = serde_json::to_string(field).expect("serializing a string cannot fail");
    for unit in escaped.encode_utf16() {
        if unit < 0x7f {
            out.push(unit as u8 as char);
        } else {
            let _ = write!(out, "\\u{unit:04x}");
        }
    }
}

pub fn snapshot(rows: &[Row], shell: i32) -> String {
    let shell = shell.to_string();
    let mut data = String::from("[");
    for row in rows.iter().filter(|r| r.spid == shell) {
        if data.len() > 1 {
            data.push_str(", ");
        }
        data.push('[');
        for (i, field) in [&row.key, &row.state, &row.apid, &row.sid]
            .iter()
            .enumerate()
        {
            if i > 0 {
                data.push_str(", ");
            }
            quoted(&mut data, field);
        }
        data.push(']');
    }
    data.push(']');
    format!("{:x}", Sha256::digest(data.as_bytes()))
}

pub fn transition(before: &str, after: &str) -> String {
    let mut hash = Sha256::new();
    hash.update(before.as_bytes());
    hash.update(after.as_bytes());
    format!("{:x}", hash.finalize())
}

pub fn valid_digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn valid(attempt: &Pending) -> bool {
    attempt.cwd.starts_with('/')
        && !attempt.cwd.bytes().any(|b| b.is_ascii_control())
        && !attempt.candidates.is_empty()
        && attempt.candidates.iter().all(|c| {
            valid_block(&c.block)
                && c.pid > 1
                && c.shell > 1
                && !c.process.is_empty()
                && valid_digest(&c.snapshot)
        })
}

fn path(sid: &str, started: u64) -> PathBuf {
    state_dir()
        .join(".pending")
        .join(format!("{started}-{sid}.json"))
}

pub fn publish(attempt: &Pending) -> io::Result<()> {
    let data = serde_json::to_vec(attempt)?;
    atomic(&path(&attempt.sid, attempt.started), &data, 0o600)
}

pub fn exists(attempt: &Pending) -> bool {
    path(&attempt.sid, attempt.started).is_file()
}

pub fn consume(attempts: &[Pending]) {
    for attempt in attempts {
        let _ = fs::remove_file(path(&attempt.sid, attempt.started));
    }
}

fn decode(file: &Path) -> Option<Pending> {
    let input = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(file)
        .ok()?;
    if !input.metadata().ok()?.is_file() {
        return None;
    }
    let attempt = serde_json::from_reader(BufReader::new(input)).ok()?;
    valid(&attempt).then_some(attempt)
}

pub fn read_attempt(sid: &str, started: u64) -> Option<Pending> {
    if !valid_uuid(sid) {
        return None;
    }
    let mut attempt = decode(&path(sid, started))?;
    attempt.sid = sid.to_owned();
    attempt.started = started;
    Some(attempt)
}

pub fn outstanding(sid: Option<&str>) -> Vec<Pending> {
    let Ok(entries) = fs::read_dir(state_dir().join(".pending")) else {
        return Vec::new();
    };
    let mut names: Vec<_> = entries.flatten().map(|e| e.file_name()).collect();
    names.sort_unstable_by(|a, b| b.cmp(a));
    names
        .iter()
        .filter_map(|name| {
            let (stamp, id) = name.to_str()?.strip_suffix(".json")?.split_once('-')?;
            if sid.is_some_and(|s| s != id)
                || stamp.starts_with('0')
                || !stamp.bytes().all(|b| b.is_ascii_digit())
            {
                return None;
            }
            read_attempt(id, stamp.parse().ok()?)
        })
        .collect()
}

pub fn expire(age: u64) {
    let Ok(entries) = fs::read_dir(state_dir().join(".pending")) else {
        return;
    };
    let now = SystemTime::now();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let limit = match name.as_encoded_bytes() {
            bytes if bytes.ends_with(b".tmp") => 3600,
            bytes if bytes.ends_with(b".json") => age,
            _ => continue,
        };
        let Ok(modified) = entry.metadata().and_then(|m| m.modified()) else {
            continue;
        };
        if now
            .duration_since(modified)
            .is_ok_and(|d| d > Duration::from_secs(limit))
        {
            let _ = fs::remove_file(entry.path());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn digests_match_python_json_bytes() {
        let mut row = Row {
            key: "501.1".into(),
            spid: "501".into(),
            state: "run".into(),
            apid: "-".into(),
            sid: "-".into(),
            ..Row::default()
        };
        let before = snapshot(&[row.clone()], 501);
        assert_eq!(
            before,
            "959e33ba69656e1f88a873d1e724dfb25f5fc52bf27e6dc1fe345a27ddd48789"
        );
        row.flags = "h".into();
        row.t1 = 99;
        let second = Row {
            key: "键😀\x7f\n\"\\".into(),
            apid: "602".into(),
            sid: "test_123".into(),
            ..row.clone()
        };
        let rows = [row, Row::default(), second];
        let after = snapshot(&rows, 501);
        assert_eq!(
            after,
            "419b2735478ad5bbdc2703a47e7dc751426229db67e1d6270fd506366b90247c"
        );
        assert_eq!(
            transition(&before, &after),
            "e0ae466ecf8362c90ed1005ed9a4c1229e696736f22bdb6461d0d97337b7a41b"
        );
    }
}
