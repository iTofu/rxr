//! Black-box tests use the Cargo-built binary and an isolated HOME per test.
//! Only tool discovery uses the developer's PATH. The child processes always
//! get a fresh environment with a fake rex first, even under tmux.
use regex::Regex;
use serde_json::{json, Value};
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{symlink, DirBuilderExt, MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{self, Child, Command, Stdio};
use std::thread::sleep;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tempfile::TempDir;

const CORE: &str = env!("CARGO_BIN_EXE_rxr-core");
const REPO: &str = env!("CARGO_MANIFEST_DIR");
const VERSION: &str = concat!("rxr ", env!("CARGO_PKG_VERSION"), "\n");
const A: &str = "a1000000-0000-4000-8000-000000000001";
const B: &str = "b2000000-0000-4000-8000-000000000002";
const C: &str = "c3000000-0000-4000-8000-000000000003";
const BLOCK_A: &str = "block:rxrtest-aaaaaaaa";
const BLOCK_B: &str = "block:rxrtest-bbbbbbbb";
const DEAD: u32 = 4_000_000;
const OC: &str = "ses_0123456789abABCDEFGHIJKLMN";
// 2026-11-28 10:00:01 UTC
const T1: u64 = 1_795_860_001;
const T2: u64 = T1 + 1;
const T3: u64 = T1 + 2;
const T4: u64 = T1 + 3;
const T5: u64 = T1 + 4;
const TIME: &str = r"\b\d\d-\d\d \d\d:\d\d:\d\d\b";

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

fn mkdir(p: impl AsRef<Path>) {
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(p)
        .unwrap();
}

fn write(p: impl AsRef<Path>, data: impl AsRef<[u8]>) {
    let p = p.as_ref();
    mkdir(p.parent().unwrap());
    fs::write(p, data).unwrap();
}

fn read(p: impl AsRef<Path>) -> String {
    fs::read_to_string(p).unwrap()
}

fn read_json(p: impl AsRef<Path>) -> Value {
    serde_json::from_str(&read(p)).unwrap()
}

fn write_json(p: impl AsRef<Path>, v: Value) {
    write(p, serde_json::to_string_pretty(&v).unwrap() + "\n");
}

fn chmod(p: impl AsRef<Path>, mode: u32) {
    fs::set_permissions(p, fs::Permissions::from_mode(mode)).unwrap();
}

fn mode(p: impl AsRef<Path>) -> u32 {
    fs::metadata(p).unwrap().mode() & 0o777
}

fn mtime(p: impl AsRef<Path>, time: u64) {
    File::open(p)
        .unwrap()
        .set_modified(UNIX_EPOCH + Duration::from_secs(time))
        .unwrap();
}

fn names(p: impl AsRef<Path>) -> Vec<String> {
    let mut files: Vec<_> = fs::read_dir(p)
        .unwrap()
        .map(|entry| entry.unwrap().file_name().into_string().unwrap())
        .collect();
    files.sort();
    files
}

fn remove(p: impl AsRef<Path>) {
    if let Err(e) = fs::remove_file(p) {
        assert_eq!(e.kind(), std::io::ErrorKind::NotFound, "{e}");
    }
}

fn executable(name: &str) -> Option<PathBuf> {
    std::env::split_paths(&std::env::var_os("PATH")?)
        .map(|dir| dir.join(name))
        .find(|path| path.is_file() && mode(path) & 0o111 != 0)
}

fn lines(s: &str) -> Vec<&str> {
    let stamp = Regex::new(TIME).unwrap();
    s.lines().filter(|l| stamp.is_match(l)).collect()
}

#[track_caller]
fn contains(s: &str, needle: &str) {
    assert!(s.contains(needle), "missing {needle:?} in {s:?}");
}

#[track_caller]
fn excludes(s: &str, needle: &str) {
    assert!(!s.contains(needle), "found {needle:?} in {s:?}");
}

#[track_caller]
fn matches(s: &str, pattern: &str) {
    assert!(
        Regex::new(pattern).unwrap().is_match(s),
        "{pattern:?} did not match {s:?}"
    );
}

// Construct the actual interchange format independently of the reader. Omitting
// n writes the 13-column form used by older shells.
macro_rules! row {
    ($key:expr, $time:expr $(, $field:ident = $value:expr)* $(,)?) => {{
        let start = ($time).to_string();
        let mut fields = vec![
            ($key).to_string(), start.clone(), start, "exit".into(), "0".into(),
            "cmd".into(), "-".into(), DEAD.to_string(), "-".into(), "/tmp".into(),
            "-".into(), "-".into(), "true".into(), String::new(),
        ];
        $(fields[Column::$field as usize] = ($value).to_string();)*
        if fields[13].is_empty() {
            fields.pop();
        }
        fields.join("\t")
    }};
}

#[allow(non_camel_case_types)]
enum Column {
    t1 = 2,
    state,
    code,
    kind,
    sid,
    spid,
    apid,
    cwd,
    lcwd,
    cmd = 12,
    n,
}

struct Sandbox {
    _temp: TempDir,
    root: PathBuf,
    home: PathBuf,
    bin: PathBuf,
    state: PathBuf,
    data: PathBuf,
    config: PathBuf,
    core: PathBuf,
    zsh: PathBuf,
    xdg: bool,
}

impl Sandbox {
    fn new() -> Self {
        Self::with_xdg(true)
    }

    fn with_xdg(xdg: bool) -> Self {
        let temp = tempfile::Builder::new()
            .prefix("rxr-test-")
            .tempdir_in("/tmp")
            .unwrap();
        let root = temp.path().canonicalize().unwrap();
        let home = root.join("home");
        let bin = root.join("bin");
        let code = root.join("code");
        mkdir(&home);
        mkdir(&bin);
        mkdir(&code);
        let (state, data, config) = if xdg {
            (
                root.join("xdg/state/rxr"),
                root.join("xdg/data/rxr"),
                root.join("xdg/config/rxr/config"),
            )
        } else {
            (
                home.join(".local/state/rxr"),
                home.join(".local/share/rxr"),
                home.join(".config/rxr/config"),
            )
        };
        let core = code.join("rxr-core");
        let zsh = code.join("rxr.zsh");
        // Another test can fork while a copy is open for writing. Linux can
        // then reject exec with ETXTBSY until that child closes the descriptor.
        symlink(CORE, &core).unwrap();
        fs::copy(Path::new(REPO).join("src/rxr.zsh"), &zsh).unwrap();
        let sb = Self {
            _temp: temp,
            root,
            home,
            bin,
            state,
            data,
            config,
            core,
            zsh,
            xdg,
        };
        sb.fake("rex", "#!/bin/sh\nexit 1\n");
        sb
    }

    fn fake(&self, name: &str, script: impl AsRef<[u8]>) -> PathBuf {
        let p = self.bin.join(name);
        write(&p, script);
        chmod(&p, 0o755);
        p
    }

    fn path(&self, block: &str) -> PathBuf {
        self.state.join(block.strip_prefix("block:").unwrap())
    }

    fn records(&self, rows: &[String]) {
        self.pane(BLOCK_A, rows)
    }

    fn pane(&self, block: &str, rows: &[String]) {
        let mut body = String::new();
        for row in rows {
            body.push_str(row);
            body.push('\n');
        }
        write(self.path(block), body);
    }

    fn rows(&self) -> Vec<Vec<String>> {
        self.read_rows(BLOCK_A)
    }

    fn read_rows(&self, block: &str) -> Vec<Vec<String>> {
        read(self.path(block))
            .lines()
            .map(|l| l.split('\t').map(str::to_owned).collect())
            .collect()
    }

    fn history(&self) -> String {
        read(self.path(BLOCK_A))
    }

    fn transcript(&self, sid: &str) {
        write(
            self.home.join(format!(".claude/projects/p/{sid}.jsonl")),
            "",
        );
    }

    fn command(&self, program: impl AsRef<OsStr>) -> Command {
        let mut cmd = Command::new(program);
        cmd.env_clear()
            .current_dir(&self.home)
            .env("HOME", &self.home)
            .env(
                "PATH",
                format!("{}:/usr/bin:/bin:/usr/sbin:/sbin", self.bin.display()),
            )
            .env("TZ", "UTC")
            .env("SHELL", "/bin/zsh")
            .env("TMPDIR", format!("{}/", self.root.display()))
            .env("TERM", "xterm-256color")
            .env("LANG", "en_US.UTF-8")
            .env("NO_COLOR", "1")
            .env("REX_BLOCK", BLOCK_A);
        if ["ps", "lsof"]
            .iter()
            .any(|tool| self.bin.join(tool).exists())
        {
            // macOS asks the kernel instead unless told to run these.
            cmd.env("RXR_PROCESS_TOOLS", "1");
        }
        if self.xdg {
            cmd.env("XDG_STATE_HOME", self.state.parent().unwrap())
                .env("XDG_DATA_HOME", self.data.parent().unwrap())
                .env(
                    "XDG_CONFIG_HOME",
                    self.config.parent().unwrap().parent().unwrap(),
                );
        }
        cmd
    }

    fn core(&self, args: &[&str]) -> Command {
        let mut cmd = self.command(&self.core);
        cmd.args(args);
        cmd
    }

    fn install(&self, args: &[&str]) -> Command {
        let mut cmd = self.command(CORE);
        cmd.env_remove("REX_BLOCK").arg("install").args(args);
        cmd
    }

    fn shell(&self, script: &str) -> Command {
        let mut cmd = self.command("/bin/zsh");
        cmd.env("RXR_ZSH", &self.zsh).args(["-fic", script, "zsh"]);
        cmd
    }

    fn stand_in(&self, name: &str) -> Running {
        let p = self.bin.join(name);
        symlink("/bin/zsh", &p).unwrap();
        self.command(p)
            .args(["-fc", "zmodload zsh/zselect && zselect -t 12000"])
            .start()
    }
}

#[derive(Debug)]
struct Output {
    code: i32,
    out: String,
    err: String,
}

impl Output {
    #[track_caller]
    fn check(self, code: i32) -> Self {
        assert_eq!(self.code, code, "{self:?}");
        self
    }

    #[track_caller]
    fn quiet(self) {
        let result = self.check(0);
        assert_eq!(result.out, "");
        assert_eq!(result.err, "");
    }
}

fn strip_ansi(s: &str) -> String {
    Regex::new("\x1b\\[[0-9;]*m")
        .unwrap()
        .replace_all(s, "")
        .into_owned()
}

struct Running(Child);
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

impl Running {
    fn pid(&self) -> u32 {
        self.0.id()
    }

    fn send(&mut self, data: &str) {
        self.0
            .stdin
            .as_mut()
            .unwrap()
            .write_all(data.as_bytes())
            .unwrap();
    }

    fn signal(&self, sig: i32) {
        assert_eq!(unsafe { libc::kill(self.pid() as i32, sig) }, 0);
    }

    fn finish(mut self) -> Output {
        self.0.stdin.take();
        let deadline = Instant::now() + Duration::from_secs(30);
        let read_pipe = |mut pipe: Box<dyn Read + Send>| {
            std::thread::spawn(move || {
                let mut buf = String::new();
                pipe.read_to_string(&mut buf).unwrap();
                buf
            })
        };
        let stdout = self.0.stdout.take().map(|p| read_pipe(Box::new(p)));
        let stderr = self.0.stderr.take().map(|p| read_pipe(Box::new(p)));
        let status = loop {
            if let Some(status) = self.0.try_wait().unwrap() {
                break status;
            }
            assert!(
                Instant::now() < deadline,
                "process {} timed out",
                self.pid()
            );
            sleep(Duration::from_millis(2));
        };
        let out = stdout.map(|t| t.join().unwrap()).unwrap_or_default();
        let err = stderr.map(|t| t.join().unwrap()).unwrap_or_default();
        Output {
            code: status.code().unwrap_or(-1),
            out,
            err: strip_ansi(&err),
        }
    }
}

trait Run {
    fn start(&mut self) -> Running;
    fn feed(&mut self, input: &str) -> Output;
    #[track_caller]
    fn ok(&mut self) -> Output {
        self.run().check(0)
    }

    fn run(&mut self) -> Output {
        self.feed("")
    }
}

impl Run for Command {
    fn start(&mut self) -> Running {
        Running(
            self.stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap_or_else(|e| panic!("{self:?}: {e}")),
        )
    }

    fn feed(&mut self, input: &str) -> Output {
        let mut child = self.start();
        if !input.is_empty() {
            child.send(input);
        }
        child.finish()
    }
}

#[track_caller]
fn wait_for(mut ready: impl FnMut() -> bool) {
    let end = Instant::now() + Duration::from_secs(15);
    while !ready() {
        assert!(Instant::now() < end, "timeout");
        sleep(Duration::from_millis(20));
    }
}

fn alive(pid: u32) -> bool {
    unsafe { libc::kill(pid as i32, 0) == 0 }
}

fn pending_files(dir: &Path) -> Vec<PathBuf> {
    if !dir.exists() {
        return vec![];
    }
    names(dir)
        .iter()
        .filter(|f| f.ends_with(".json"))
        .map(|f| dir.join(f))
        .collect()
}

impl Sandbox {
    fn session_lock(&self) -> PathBuf {
        self.state.join(".lock-resume")
    }

    fn pane_lock(&self) -> PathBuf {
        self.state.join(".lock-rxrtest-aaaaaaaa")
    }
}

fn try_lock(file: &File, byte: Option<u32>, exclusive: bool) -> std::io::Result<()> {
    // POSIX record locks match zsystem flock and the historical lockf protocol.
    let mut request: libc::flock = unsafe { std::mem::zeroed() };
    request.l_type = if exclusive {
        libc::F_WRLCK
    } else {
        libc::F_RDLCK
    } as _;
    request.l_whence = libc::SEEK_SET as _;
    request.l_start = byte.unwrap_or(0).into();
    request.l_len = if byte.is_some() { 1 } else { 0 };
    if unsafe { libc::fcntl(file.as_raw_fd(), libc::F_SETLK, &request) } == 0 {
        Ok(())
    } else {
        Err(std::io::Error::last_os_error())
    }
}

fn lock(path: PathBuf, sid: Option<&str>) -> File {
    use std::os::unix::fs::OpenOptionsExt;
    mkdir(path.parent().unwrap());
    let f = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(path)
        .unwrap();
    try_lock(&f, sid.map(|s| crc32fast::hash(s.as_bytes())), true).unwrap();
    f
}

impl Running {
    fn line(&mut self) -> String {
        use std::io::BufRead;
        let pipe = self.0.stdout.as_mut().unwrap();
        let mut poll = libc::pollfd {
            fd: pipe.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        assert!(
            unsafe { libc::poll(&mut poll, 1, 5000) } > 0,
            "timed out reading child"
        );
        let mut line = String::new();
        std::io::BufReader::new(pipe).read_line(&mut line).unwrap();
        line
    }

    fn still_waiting(&mut self) {
        sleep(Duration::from_millis(250));
        assert!(self.0.try_wait().unwrap().is_none());
    }
}

fn missing_tool(tool: &str) {
    assert!(std::env::var_os("CI").is_none(), "CI requires {tool}");
    eprintln!("skipped: missing {tool}");
}

#[path = "cli/agents.rs"]
mod agents;
#[path = "cli/codex.rs"]
mod codex;
#[path = "cli/core.rs"]
mod core;
#[path = "cli/install.rs"]
mod install;
#[path = "cli/owners.rs"]
mod owners;
#[path = "cli/pending.rs"]
mod pending;
#[path = "cli/plugins.rs"]
mod plugins;
#[path = "../tools/pty.rs"]
mod pty;
#[path = "cli/resume.rs"]
mod resume;
#[path = "cli/tmux.rs"]
mod tmux;
#[path = "cli/zsh.rs"]
mod zsh;
