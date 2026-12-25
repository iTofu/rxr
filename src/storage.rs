//! The on-disk protocol is shared with rxr.zsh and shells opened before upgrade.
use crate::agents::{agent, native_resume};
use std::env;
use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const MAX: usize = 10;
pub const TEMP_PREFIX: &str = ".rxr-";
const LOCK_WAIT: Duration = Duration::from_secs(2);

pub fn home() -> PathBuf {
    env::var_os("HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .unwrap_or_else(|| PathBuf::from("/nonexistent"))
}

pub fn xdg(var: &str, default: &str) -> PathBuf {
    env::var_os(var)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .unwrap_or_else(|| home().join(default))
}

pub fn state_dir() -> PathBuf {
    xdg("XDG_STATE_HOME", ".local/state").join("rxr")
}

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

fn identifier(s: &str) -> bool {
    s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

pub fn valid_sid(s: &str) -> bool {
    (8..=81).contains(&s.len()) && identifier(s)
}

pub fn valid_uuid(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_hexdigit(),
        })
}

pub fn valid_block(s: &str) -> bool {
    s.strip_prefix("block:").is_some_and(identifier)
}

pub fn local_block() -> Option<String> {
    if ["TMUX", "STY"]
        .iter()
        .any(|k| env::var_os(k).is_some_and(|v| !v.is_empty()))
    {
        return None;
    }
    env::var("REX_BLOCK").ok().filter(|s| valid_block(s))
}

pub fn pane_file(block: &str) -> PathBuf {
    debug_assert!(valid_block(block));
    state_dir().join(block.trim_start_matches("block:"))
}

pub fn ensure_dir(path: &Path) -> io::Result<()> {
    fs::DirBuilder::new()
        .mode(0o700)
        .recursive(true)
        .create(path)
}

pub fn atomic(path: &Path, data: &[u8], mode: u32) -> io::Result<()> {
    let parent = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    ensure_dir(parent)?;
    let mut tmp = tempfile::Builder::new()
        .prefix(TEMP_PREFIX)
        .suffix(".tmp")
        .tempfile_in(parent)?;
    tmp.write_all(data)?;
    tmp.as_file()
        .set_permissions(Permissions::from_mode(mode))?;
    // sync_all() also flushes the drive's own cache on macOS (F_FULLFSYNC), which takes
    // milliseconds while a prompt or an agent waits. The old file survives either way.
    // SAFETY: the descriptor stays open for the call.
    if unsafe { libc::fsync(tmp.as_raw_fd()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    tmp.persist(path).map_err(|e| e.error)?;
    Ok(())
}

// zsystem flock uses POSIX record locks. BSD flock on the same pathname
// would not exclude zsh writers on Linux. Keep this file open for the guard.
fn lock(path: &Path, byte: Option<u32>, wait: Duration) -> Option<File> {
    ensure_dir(path.parent()?).ok()?;
    let guard = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(path)
        .ok()?;
    // SAFETY: the platform's flock is a plain C struct. Zero also initializes
    // its reserved fields, then we provide the range and type for F_SETLK.
    let mut request: libc::flock = unsafe { std::mem::zeroed() };
    request.l_type = libc::F_WRLCK as _;
    request.l_whence = libc::SEEK_SET as _;
    request.l_start = byte.unwrap_or(0).into();
    request.l_len = if byte.is_some() { 1 } else { 0 };
    let deadline = Instant::now() + wait;
    loop {
        // SAFETY: guard and request are both alive throughout this syscall.
        if unsafe { libc::fcntl(guard.as_raw_fd(), libc::F_SETLK, &request) } == 0 {
            return Some(guard);
        }
        let code = io::Error::last_os_error().raw_os_error();
        if !matches!(code, Some(libc::EACCES | libc::EAGAIN | libc::EINTR)) {
            return None;
        }
        let left = deadline.checked_duration_since(Instant::now())?;
        std::thread::sleep(left.min(Duration::from_millis(20)));
    }
}

pub fn lock_pane(path: &Path) -> Option<File> {
    let name = path.file_name()?.to_str()?;
    lock(
        &path.with_file_name(format!(".lock-{name}")),
        None,
        LOCK_WAIT,
    )
}

pub fn lock_session_for(sid: &str, wait: Duration) -> Option<File> {
    // Compatible with Python's zlib.crc32 and older whole-file guards.
    lock(
        &state_dir().join(".lock-resume"),
        Some(crc32fast::hash(sid.as_bytes())),
        wait,
    )
}

pub fn lock_session(sid: &str) -> Option<File> {
    lock_session_for(sid, LOCK_WAIT)
}

pub fn clean(value: &str) -> String {
    if value.is_empty() {
        return "-".into();
    }
    value.replace(
        |c: char| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}'),
        " ",
    )
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Row {
    pub key: String,
    pub t0: u64,
    pub t1: u64,
    pub state: String,
    pub code: String,
    pub kind: String,
    pub sid: String,
    pub spid: String,
    pub apid: String,
    pub cwd: String,
    pub lcwd: String,
    pub flags: String,
    pub cmd: String,
    pub n: u64,
}

impl Row {
    pub fn has_id(&self) -> bool {
        valid_sid(&self.sid) && agent(&self.kind).is_some()
    }

    pub fn shell_owned(&self) -> bool {
        self.key.as_bytes().first().is_some_and(u8::is_ascii_digit)
    }

    fn parse(line: &str) -> Option<Self> {
        let mut parts: Vec<_> = line.split('\t').collect();
        if parts.len() < 13 {
            return None;
        }
        let count = parts.last()?;
        let n =
            if parts.len() > 13 && !count.is_empty() && count.bytes().all(|c| c.is_ascii_digit()) {
                parts.pop()?.parse().unwrap_or(1)
            } else {
                1
            };
        let cmd = parts[12..].join("\t");
        let mut row = Self {
            key: parts[0].into(),
            t0: parts[1].parse().unwrap_or_default(),
            t1: parts[2].parse().unwrap_or_default(),
            state: parts[3].into(),
            code: parts[4].into(),
            kind: parts[5].into(),
            sid: parts[6].into(),
            spid: parts[7].into(),
            apid: parts[8].into(),
            cwd: parts[9].into(),
            lcwd: parts[10].into(),
            flags: parts[11].into(),
            cmd,
            n: n.max(1),
        };
        if row.sid == "-" {
            if let Some((kind, id)) = native_resume(&row.cmd) {
                row.kind = kind;
                row.sid = id;
            }
        }
        Some(row)
    }

    fn encode(&self, output: &mut Vec<u8>) -> io::Result<()> {
        let fields = [
            &self.key,
            &self.t0.to_string(),
            &self.t1.to_string(),
            &self.state,
            &self.code,
            &self.kind,
            &self.sid,
            &self.spid,
            &self.apid,
            &self.cwd,
            &self.lcwd,
            &self.flags,
            &self.cmd,
        ];
        for field in fields {
            write!(output, "{}\t", clean(field))?;
        }
        writeln!(output, "{}", self.n.max(1))
    }

    fn same_entry(&self, other: &Self) -> bool {
        if self.kind == "cmd" {
            return other.kind == "cmd" && self.cwd == other.cwd && self.cmd == other.cmd;
        }
        self.has_id() && self.kind == other.kind && self.sid == other.sid
    }
}

pub type Panes = Vec<(String, Vec<Row>)>;

pub fn raw_rows(path: &Path) -> Vec<Row> {
    let Ok(bytes) = fs::read(path) else {
        return vec![];
    };
    String::from_utf8_lossy(&bytes)
        .split('\n')
        .filter_map(Row::parse)
        .collect()
}

fn merge(rows: Vec<Row>) -> Vec<Row> {
    // Preserve file order even for old histories with out-of-order timestamps.
    let mut unique: Vec<Row> = Vec::with_capacity(rows.len());
    for mut row in rows {
        if let Some(index) = unique.iter().position(|r| r.same_entry(&row)) {
            if unique[index].t0 > row.t0 {
                unique[index].n = unique[index].n.saturating_add(row.n);
                continue;
            }
            row.n = row.n.saturating_add(unique.remove(index).n);
        }
        unique.push(row);
    }
    unique
}

pub fn load(path: &Path) -> Vec<Row> {
    merge(raw_rows(path))
}

pub fn fold_into(rows: &mut Vec<Row>, index: usize, prior_count: u64) {
    let mut count = prior_count.max(1);
    let mut target = index;
    for i in (0..rows.len()).rev() {
        if i != target && rows[i].has_id() && rows[i].same_entry(&rows[target]) {
            count = count.saturating_add(rows.remove(i).n.max(1));
            if i < target {
                target -= 1;
            }
        }
    }
    rows[target].n = count;
}

pub fn save(path: &Path, rows: &[Row]) -> io::Result<()> {
    let mut ordered: Vec<_> = rows.iter().collect();
    ordered.sort_by_key(|r| r.t0);
    let mut bytes = vec![];
    for row in &ordered[ordered.len().saturating_sub(MAX)..] {
        row.encode(&mut bytes)?;
    }
    atomic(path, &bytes, 0o600)
}

pub fn all_panes(unmerged: bool) -> Panes {
    let Ok(files) = fs::read_dir(state_dir()) else {
        return vec![];
    };
    let files: Vec<_> = files
        .flatten()
        .filter(|file| file.file_type().is_ok_and(|ty| ty.is_file()))
        .filter_map(|file| {
            let name = file.file_name();
            let name = name.to_str().filter(|s| identifier(s))?;
            Some((format!("block:{name}"), file.path()))
        })
        .collect();
    let read = if unmerged { raw_rows } else { load };
    // Closed panes stay for 90 days, so there can be thousands of these small files.
    // Opening them is the slow part.
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get().min(8));
    let size = files.len().div_ceil(threads).max(64);
    let scan = |part: &[(String, PathBuf)]| -> Panes {
        part.iter()
            .map(|(block, path)| (block.clone(), read(path)))
            .collect()
    };
    if files.len() <= size {
        return scan(&files);
    }
    std::thread::scope(|scope| {
        let parts: Vec<_> = files
            .chunks(size)
            .map(|part| scope.spawn(|| scan(part)))
            .collect();
        parts
            .into_iter()
            .flat_map(|part| part.join().expect("reading history cannot panic"))
            .collect()
    })
}
