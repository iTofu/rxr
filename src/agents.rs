use crate::storage::{home, valid_sid, valid_uuid, xdg};
use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;
use serde_json::Value;
use std::env;
use std::ffi::{CStr, CString, OsStr};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::time::Duration;

pub struct Agent {
    pub kind: &'static str,
    pub name: &'static str,
    pub short: &'static str,
    native: &'static [&'static str],
    flags: &'static [&'static str],
    lookup: fn(&str) -> Option<bool>,
}

// This is also the display order and the search order for a full ID.
pub static AGENTS: &[Agent] = &[
    Agent {
        kind: "claude",
        name: "Claude Code",
        short: "Claude",
        native: &["--resume", "{}"],
        flags: &["-r", "--resume"],
        lookup: |sid| Some(!claude_transcripts(sid).is_empty()),
    },
    Agent {
        kind: "agy",
        name: "agy",
        short: "agy",
        native: &["--resume", "{}"],
        flags: &["-r", "--resume", "--conversation"],
        lookup: |sid| {
            Some(
                agy_dir()
                    .join("conversations")
                    .join(format!("{sid}.db"))
                    .exists(),
            )
        },
    },
    Agent {
        kind: "codex",
        name: "Codex",
        short: "Codex",
        native: &["resume", "{}"],
        flags: &[],
        lookup: |sid| (!codex_files(sid).is_empty()).then_some(true),
    },
    Agent {
        kind: "copilot",
        name: "Copilot CLI",
        short: "Copilot",
        native: &["--resume={}"],
        flags: &["-r", "--resume"],
        lookup: |sid| {
            Some(
                xdg("COPILOT_HOME", ".copilot")
                    .join("session-state")
                    .join(sid)
                    .is_dir(),
            )
        },
    },
    Agent {
        kind: "pi",
        name: "Pi",
        short: "Pi",
        native: &["--session", "{}"],
        flags: &["--session"],
        lookup: |sid| Some(pi_has(sid)),
    },
    Agent {
        kind: "opencode",
        name: "opencode",
        short: "opencode",
        native: &["-s", "{}"],
        flags: &["-s", "--session"],
        lookup: opencode_has,
    },
];

pub fn agent(kind: &str) -> Option<&'static Agent> {
    AGENTS.iter().find(|entry| entry.kind == kind)
}

pub fn native_argv(kind: &str, sid: &str) -> Vec<String> {
    let Some(entry) = agent(kind) else {
        return Vec::new();
    };
    let mut args = vec![kind.to_owned()];
    args.extend(entry.native.iter().map(|word| word.replace("{}", sid)));
    args
}

fn assignment(word: &str) -> bool {
    let Some((name, _)) = word.split_once('=') else {
        return false;
    };
    let mut bytes = name.bytes();
    matches!(bytes.next(), Some(b'a'..=b'z' | b'A'..=b'Z' | b'_'))
        && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub fn words_of(cmd: &str) -> Vec<&str> {
    const PREFIX: &[&str] = &[
        "command",
        "builtin",
        "exec",
        "noglob",
        "nocorrect",
        "time",
        "nohup",
        "env",
    ];
    cmd.split_whitespace()
        .skip_while(|word| PREFIX.contains(word) || assignment(word))
        .collect()
}

fn resume_id<'a>(entry: &Agent, args: &[&'a str]) -> Option<&'a str> {
    if entry.kind == "codex" {
        let start = args.iter().position(|word| *word == "resume")? + 1;
        return args[start..].iter().copied().find(|word| valid_uuid(word));
    }
    if args.contains(&"--fork-session") || args.contains(&"--fork") {
        return None;
    }
    for (i, word) in args.iter().enumerate() {
        let (flag, value) = match word.split_once('=') {
            Some((flag, value)) => (flag, Some(value)),
            None => (*word, args.get(i + 1).copied()),
        };
        if entry.flags.contains(&flag) {
            return value.filter(|id| full_id(id));
        }
    }
    None
}

pub fn full_id(id: &str) -> bool {
    valid_uuid(id)
        || id
            .strip_prefix("ses_")
            .is_some_and(|rest| rest.len() == 26 && rest.bytes().all(|b| b.is_ascii_alphanumeric()))
}

pub fn native_resume(cmd: &str) -> Option<(String, String)> {
    let line = cmd.split_once(" #").map_or(cmd, |(line, _)| line);
    let parts = line
        .rsplit(';')
        .flat_map(|part| part.rsplit("||"))
        .flat_map(|part| part.rsplit("&&"));
    for part in parts {
        let mut words = words_of(part);
        for word in &mut words {
            *word = word.trim_matches(['\'', '"']);
        }
        let Some((program, args)) = words.split_first() else {
            continue;
        };
        let Some(entry) = agent(program.rsplit('/').next()?) else {
            continue;
        };
        // Only the last agent command counts, even when it starts a new session.
        let sid = resume_id(entry, args)?;
        return Some((entry.kind.to_owned(), sid.to_owned()));
    }
    None
}

pub fn stored(kind: &str, sid: &str) -> Option<bool> {
    if !valid_sid(sid) {
        return None;
    }
    (agent(kind)?.lookup)(sid)
}

pub fn agy_dir() -> PathBuf {
    home().join(".gemini/antigravity-cli")
}

pub fn claude_dir() -> PathBuf {
    xdg("CLAUDE_CONFIG_DIR", ".claude")
}

pub fn codex_home() -> PathBuf {
    xdg("CODEX_HOME", ".codex")
}

// Like a single '*' in glob: skip dotfiles, keep the root literal.
fn children(root: &Path) -> impl Iterator<Item = PathBuf> {
    fs::read_dir(root)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|entry| !entry.file_name().as_encoded_bytes().starts_with(b"."))
        .map(|entry| entry.path())
}

pub fn claude_transcripts(sid: &str) -> Vec<PathBuf> {
    if !valid_sid(sid) {
        return Vec::new();
    }
    let name = format!("{sid}.jsonl");
    children(&claude_dir().join("projects"))
        .map(|dir| dir.join(&name))
        .filter(|path| path.symlink_metadata().is_ok())
        .collect()
}

pub fn claude_cwd(sid: &str) -> Option<String> {
    // Python's max keeps the first file on an mtime tie, Rust's keeps the last.
    let newest = claude_transcripts(sid)
        .into_iter()
        .rev()
        .max_by_key(|path| path.metadata().and_then(|m| m.modified()).ok())?;
    transcript_cwd(&newest)
}

fn transcript_cwd(path: &Path) -> Option<String> {
    let project = path.parent()?.file_name()?.to_str()?;
    let mut file = File::open(path).ok()?;
    let start = file.metadata().ok()?.len().saturating_sub(65536);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut tail = Vec::new();
    file.take(65536).read_to_end(&mut tail).ok()?;

    // A relocation wins over a matching project cwd. A command in a subdirectory
    // can also write a cwd, so the last cwd alone is insufficient.
    let mut moved = None;
    let mut same = None;
    for line in String::from_utf8_lossy(&tail).lines() {
        let Ok(record) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        if record["type"] == "relocated" {
            if let Some(dir) = record["relocatedCwd"].as_str() {
                moved = Some(dir.to_owned());
            }
        }
        if let Some(dir) = record["cwd"].as_str() {
            let encoded = dir
                .chars()
                .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' });
            if encoded.eq(project.chars()) {
                same = Some(dir.to_owned());
            }
        }
    }
    moved
        .into_iter()
        .chain(same)
        .find(|dir| dir.starts_with('/') && Path::new(dir).is_dir())
}

pub fn codex_files(sid: &str) -> Vec<PathBuf> {
    if !valid_sid(sid) {
        return Vec::new();
    }
    let base = codex_home();
    let days = children(&base.join("sessions"))
        .flat_map(|year| children(&year))
        .flat_map(|month| children(&month));
    let suffix = format!("-{sid}.jsonl");
    let mut files: Vec<_> = days
        .chain([base.join("archived_sessions")])
        .flat_map(|dir| children(&dir))
        .filter(|file| {
            file.file_name()
                .and_then(|name| name.as_encoded_bytes().strip_prefix(b"rollout-"))
                .is_some_and(|rest| rest.ends_with(suffix.as_bytes()))
        })
        .collect();
    let lock = base.join("thread-writer-locks").join(format!("{sid}.lock"));
    if lock.exists() {
        files.push(lock);
    }
    files
}

// Pi accepts ~user in both its environment and settings.json.
fn named_home(name: &[u8]) -> Option<PathBuf> {
    let name = CString::new(name).ok()?;
    let mut entry = std::mem::MaybeUninit::<libc::passwd>::uninit();
    let mut result = std::ptr::null_mut();
    let mut buffer = vec![0u8; 4096];
    loop {
        // SAFETY: getpwnam_r writes the entry and its strings into our buffers.
        // Copy the directory while the backing buffer is still alive.
        let status = unsafe {
            libc::getpwnam_r(
                name.as_ptr(),
                entry.as_mut_ptr(),
                buffer.as_mut_ptr().cast(),
                buffer.len(),
                &mut result,
            )
        };
        if status == libc::ERANGE {
            buffer.resize(buffer.len() * 2, 0);
            continue;
        }
        if status != 0 || result.is_null() {
            return None;
        }
        let ptr = unsafe { (*result).pw_dir };
        if ptr.is_null() {
            return None;
        }
        let dir = unsafe { CStr::from_ptr(ptr) };
        return Some(PathBuf::from(OsStr::from_bytes(dir.to_bytes())));
    }
}

fn pi_path(path: &Path) -> Option<PathBuf> {
    if path.is_absolute() {
        return Some(path.to_owned());
    }
    let mut parts = path.iter();
    let user = parts.next()?.as_bytes().strip_prefix(b"~")?;
    if user.is_empty() {
        return Some(home().join(parts.as_path()));
    }
    // expanduser leaves an unknown account's path literal.
    Some(match named_home(user) {
        Some(root) => root.join(parts.as_path()),
        None => path.to_owned(),
    })
}

fn pi_has(sid: &str) -> bool {
    #[derive(Deserialize)]
    struct Settings {
        #[serde(rename = "sessionDir")]
        session_dir: PathBuf,
    }

    let base = env::var_os("PI_CODING_AGENT_DIR")
        .and_then(|path| pi_path(Path::new(&path)))
        .unwrap_or_else(|| home().join(".pi/agent"));
    let configured = fs::read(base.join("settings.json"))
        .ok()
        .and_then(|data| serde_json::from_slice::<Settings>(&data).ok())
        .and_then(|settings| pi_path(&settings.session_dir));
    let custom =
        env::var_os("PI_CODING_AGENT_SESSION_DIR").and_then(|path| pi_path(Path::new(&path)));
    let suffix = format!("_{sid}.jsonl");
    let matches = |p: &Path| {
        p.file_name()
            .is_some_and(|name| name.as_encoded_bytes().ends_with(suffix.as_bytes()))
    };
    [Some(base.join("sessions")), custom, configured]
        .into_iter()
        .flatten()
        .flat_map(|root| children(&root))
        .any(|path| {
            matches(&path) || (path.is_dir() && children(&path).any(|child| matches(&child)))
        })
}

fn opencode_dbs() -> Vec<PathBuf> {
    let root = xdg("XDG_DATA_HOME", ".local/share").join("opencode");
    if let Some(db) = env::var_os("OPENCODE_DB").filter(|db| !db.is_empty()) {
        if db == ":memory:" {
            return Vec::new();
        }
        return vec![root.join(db)];
    }
    children(&root)
        .filter(|path| {
            path.file_name().is_some_and(|name| {
                let bytes = name.as_encoded_bytes();
                bytes.starts_with(b"opencode") && bytes.ends_with(b".db")
            })
        })
        .collect()
}

fn opencode_connection(path: &Path) -> Option<Connection> {
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).ok()?;
    db.busy_timeout(Duration::from_secs(1)).ok()?;
    Some(db)
}

fn opencode_query(db: &Connection, sid: &str) -> Option<bool> {
    let mut tables = db.prepare(
        "select name from sqlite_master where type = 'table' and name in ('session_v2', 'session')"
    ).ok()?;
    let names = tables.query_map([], |row| row.get::<_, String>(0)).ok()?;
    let mut query = None;
    for name in names {
        if name.ok()? == "session_v2" {
            // A migrated database may retain stale rows in the old table.
            query = Some("select 1 from session_v2 where id = ?");
            break;
        }
        query = Some("select 1 from session where id = ?");
    }
    let mut lookup = db.prepare(query?).ok()?;
    lookup.exists([sid]).ok()
}

fn opencode_has(sid: &str) -> Option<bool> {
    let mut found_db = false;
    let mut readable = false;
    for db in opencode_dbs().iter().filter(|path| path.is_file()) {
        found_db = true;
        match opencode_connection(db).and_then(|conn| opencode_query(&conn, sid)) {
            Some(true) => return Some(true),
            Some(false) => readable = true,
            None => {}
        }
    }
    // With no on-disk store the session is absent. All stores failing is unknown.
    (!found_db || readable).then_some(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    const UUID: &str = "a1000000-0000-4000-8000-000000000001";
    const OC: &str = "ses_0123456789abABCDEFGHIJKLMN";

    #[test]
    fn pi_paths_expand_only_absolute_and_home_paths() {
        assert_eq!(pi_path(Path::new("relative")), None);
        assert_eq!(
            pi_path(Path::new("~/dir [a]")),
            Some(home().join("dir [a]"))
        );
        let named = pi_path(Path::new("~root/dir [a]")).unwrap();
        assert!(named.is_absolute() && named.ends_with("dir [a]"));
        let raw = Path::new(OsStr::from_bytes(b"/tmp/\xff/path"));
        assert_eq!(pi_path(raw).as_deref(), Some(raw));
    }

    #[test]
    fn registered_agents_round_trip_in_lookup_order() {
        let kinds: Vec<_> = AGENTS.iter().map(|a| a.kind).collect();
        assert_eq!(
            kinds,
            ["claude", "agy", "codex", "copilot", "pi", "opencode"]
        );
        for (kind, sid, native) in [
            ("claude", UUID, "claude --resume {}"),
            ("agy", UUID, "agy --resume {}"),
            ("codex", UUID, "codex resume {}"),
            ("copilot", UUID, "copilot --resume={}"),
            ("pi", UUID, "pi --session {}"),
            ("opencode", OC, "opencode -s {}"),
        ] {
            let cmd = native_argv(kind, sid).join(" ");
            assert_eq!(cmd, native.replace("{}", sid));
            assert_eq!(native_resume(&cmd), Some((kind.to_owned(), sid.to_owned())));
            assert_eq!(native_resume(&format!("rxr resume {sid}  # {cmd}")), None);
        }
    }

    #[test]
    fn native_resume_accepts_complete_ids_and_shell_prefixes() {
        for (cmd, kind, sid) in [
            ("claude --resume {}", "claude", UUID),
            ("claude -r {}", "claude", UUID),
            ("FOO=1 env claude --resume={}", "claude", UUID),
            ("cd x && agy -r \"{}\"", "agy", UUID),
            ("agy --conversation {}", "agy", UUID),
            ("agy --conversation={}", "agy", UUID),
            ("codex resume --yolo {}", "codex", UUID),
            ("/opt/x/bin/codex resume {}", "codex", UUID),
            ("copilot --resume {}", "copilot", UUID),
            ("copilot --resume={} --yolo", "copilot", UUID),
            ("copilot -r {}", "copilot", UUID),
            ("pi --session {}", "pi", UUID),
            ("opencode -s {}", "opencode", OC),
            ("opencode --session={}", "opencode", OC),
            (
                "false || env _X=1 exec '/bin/pi' --session '{}'; true",
                "pi",
                UUID,
            ),
        ] {
            let line = cmd.replace("{}", sid);
            assert_eq!(
                native_resume(&line),
                Some((kind.to_owned(), sid.to_owned())),
                "{line}"
            );
        }
        assert_eq!(
            words_of("command builtin exec noglob nocorrect time nohup env x_1=2 curl -u a:b"),
            ["curl", "-u", "a:b"]
        );
        assert_eq!(words_of("9x=1 env pi"), ["9x=1", "env", "pi"]);
    }

    #[test]
    fn native_resume_ignores_comments_forks_and_partial_ids() {
        for line in [
            "agy -c {}",
            "claude --continue",
            "codex resume --last",
            "claude --resume {} --fork-session",
            "echo agy -r {}",
            "rxr resume {}",
            "claude --resume notauuid",
            "ls",
            "rxr resume {}  # claude --resume {}",
            "copilot --resume",
            "copilot --continue",
            "pi --session 0193",
            "pi --fork {}",
            "opencode -c",
            "pi -c",
            "claude -r {} && pi",
            "aider --resume {}",
            "claude --resume {}x",
            "copilot --resume= --resume {}",
            "claude --resume --resume {}",
        ] {
            assert_eq!(native_resume(&line.replace("{}", UUID)), None, "{line}");
        }
        for line in [
            "opencode -s {} --fork",
            "opencode -s {}a",
            "codex resume {}",
        ] {
            assert_eq!(native_resume(&line.replace("{}", OC)), None, "{line}");
        }
    }

    #[test]
    fn typed_rows_without_an_id_keep_the_shell_kind() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("pane");
        for (kind, cmd) in [
            ("copilot", "copilot"),
            ("copilot", "copilot -p hi"),
            ("copilot", "copilot --continue"),
            ("opencode", "opencode -c"),
            (
                "opencode",
                "opencode -s ses_0123456789abABCDEFGHIJKLMN --fork",
            ),
            ("cmd", "pi"),
            (
                "aider",
                "aider --resume a1000000-0000-4000-8000-000000000001",
            ),
        ] {
            let line = format!("777.1\t1\t1\trun\t-\t{kind}\t-\t777\t-\t/tmp\t-\t-\t{cmd}\n");
            fs::write(&path, line).unwrap();
            let rows = crate::storage::load(&path);
            assert_eq!(rows.len(), 1);
            assert_eq!((&*rows[0].kind, &*rows[0].sid), (kind, "-"), "{cmd}");
        }
    }

    #[test]
    fn opencode_reads_only_schema_and_id_using_the_read_only_connection() {
        use rusqlite::ffi;
        use std::ffi::{c_void, CStr};

        unsafe extern "C" fn record(
            _: u32,
            data: *mut c_void,
            _: *mut c_void,
            sql: *mut c_void,
        ) -> i32 {
            // SQLITE_TRACE_STMT supplies the unexpanded SQL as a C string.
            let statements = unsafe { &mut *data.cast::<Vec<String>>() };
            let text = unsafe { CStr::from_ptr(sql.cast()) };
            statements.push(text.to_string_lossy().into_owned());
            0
        }

        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("opencode [test]?.db");
        let writer = Connection::open(&file).unwrap();
        for table in ["session", "session_v2"] {
            writer
                .execute(
                    &format!("create table {table}(id text primary key, title text)"),
                    [],
                )
                .unwrap();
            writer
                .execute(&format!("insert into {table} values (?, 'private')"), [OC])
                .unwrap();
            let mut seen: Vec<String> = Vec::new();
            let db = opencode_connection(&file).unwrap();
            assert!(db.is_readonly(rusqlite::MAIN_DB).unwrap());
            // The connection and its synchronous callback are dropped before seen.
            let rc = unsafe {
                ffi::sqlite3_trace_v2(
                    db.handle(),
                    ffi::SQLITE_TRACE_STMT as u32,
                    Some(record),
                    (&mut seen as *mut Vec<String>).cast(),
                )
            };
            assert_eq!(rc, ffi::SQLITE_OK);
            assert_eq!(opencode_query(&db, OC), Some(true));
            drop(db);
            assert_eq!(seen, [
                "select name from sqlite_master where type = 'table' and name in ('session_v2', 'session')".to_owned(),
                format!("select 1 from {table} where id = ?"),
            ]);
        }
    }
}
