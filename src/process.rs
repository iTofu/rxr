use crate::agents::agent;
use crate::storage::valid_uuid;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::env;
use std::ffi::CString;
use std::io::{self, Read};
use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::time::{Duration, Instant};

#[cfg(target_os = "macos")]
mod darwin;

const PROBE_TIMEOUT: Duration = Duration::from_secs(3);

// RXR_PROCESS_TOOLS=1 runs ps and lsof on macOS too, as on other systems. The
// tests describe process tables with stand-ins for both.
#[cfg(target_os = "macos")]
fn native() -> bool {
    env::var_os("RXR_PROCESS_TOOLS").is_none()
}

pub fn run(program: &str, args: &[&str], timeout: Duration) -> io::Result<Output> {
    capture(Command::new(program).args(args), timeout)
}

fn capture(command: &mut Command, timeout: Duration) -> io::Result<Output> {
    let mut path = env::var_os("PATH").unwrap_or_default();
    path.push(":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin");
    let mut child = command
        .env("PATH", path)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0)
        .spawn()?;
    let result = collect_output(&mut child, timeout);
    if result.is_err() {
        // The leader stays unreaped until both pipes close. Its PID is reserved
        // even if a grandchild inherited a pipe and the leader already exited.
        unsafe { libc::killpg(child.id() as i32, libc::SIGKILL) };
        let _ = child.wait();
    }
    result
}

fn pipe(fd: RawFd) -> libc::pollfd {
    libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    }
}

fn read_ready(fd: &mut libc::pollfd, reader: &mut impl Read, out: &mut Vec<u8>) -> io::Result<()> {
    if fd.revents == 0 {
        return Ok(());
    }
    let mut buf = [0; 16384];
    match reader.read(&mut buf) {
        Ok(0) => fd.fd = -1,
        Ok(n) => out.extend_from_slice(&buf[..n]),
        Err(err) if err.kind() == io::ErrorKind::Interrupted => {}
        Err(err) => return Err(err),
    }
    Ok(())
}

fn collect_output(child: &mut Child, timeout: Duration) -> io::Result<Output> {
    let start = Instant::now();
    let mut out = child.stdout.take().expect("piped stdout");
    let mut err = child.stderr.take().expect("piped stderr");
    let mut pipes = [pipe(out.as_raw_fd()), pipe(err.as_raw_fd())];
    let mut stdout = Vec::new();
    let mut stderr = Vec::new();
    loop {
        let remaining = timeout.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        if pipes.iter().all(|p| p.fd == -1) {
            if let Some(status) = child.try_wait()? {
                return Ok(Output {
                    status,
                    stdout,
                    stderr,
                });
            }
            // The child may close both descriptors before exiting.
            std::thread::sleep(remaining.min(Duration::from_millis(1)));
            continue;
        }
        let millis = remaining.as_millis().clamp(1, i32::MAX as u128) as i32;
        // Both read ends have a single reader. One read per ready descriptor
        // drains both streams fairly and rechecks the deadline under heavy output.
        let ready = unsafe { libc::poll(pipes.as_mut_ptr(), pipes.len() as _, millis) };
        if ready < 0 {
            return Err(io::Error::last_os_error());
        }
        read_ready(&mut pipes[0], &mut out, &mut stdout)?;
        read_ready(&mut pipes[1], &mut err, &mut stderr)?;
    }
}

pub fn rex_json(args: &[&str]) -> Option<Value> {
    let mut command = Command::new("rex");
    command
        .args(["--autostart=false", "--timeout", "3s"])
        .args(args)
        .arg("--json");
    let result = capture(&mut command, Duration::from_secs(8)).ok()?;
    if !result.status.success() {
        return None;
    }
    serde_json::from_slice(&result.stdout).ok()
}

fn diagnostic(what: &str, error: &io::Error) {
    let name = match error.kind() {
        io::ErrorKind::TimedOut => "TimeoutExpired",
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        _ => "OSError",
    };
    crate::hooks::note(&format!("{what}: {name}"));
}

fn codex_probe(command: &mut Command, timeout: Duration) -> String {
    // ps and lsof can return partial matches with a nonzero exit status.
    match capture(command, timeout) {
        Ok(result) => String::from_utf8_lossy(&result.stdout).into_owned(),
        Err(error) => {
            if env::args_os().skip(1).eq(["hook", "codex", "start"]) {
                diagnostic("hook codex start", &error);
            }
            String::new()
        }
    }
}

pub fn ps(pid: i32, col: &str) -> String {
    #[cfg(target_os = "macos")]
    if native() {
        return darwin::ps(&[pid], col).trim().to_owned();
    }
    match run("ps", &["-o", col, "-p", &pid.to_string()], PROBE_TIMEOUT) {
        Ok(result) => String::from_utf8_lossy(&result.stdout).trim().to_owned(),
        Err(error) => {
            diagnostic(&format!("ps -o {col}"), &error);
            String::new()
        }
    }
}

fn basename(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or_default()
}

pub fn proc_info(pid: i32) -> Option<(i32, String, String)> {
    let info = ps(pid, "ppid=,comm=");
    parse_proc(&info, cfg!(target_os = "macos"), || ps(pid, "args="))
}

fn parse_proc(
    info: &str,
    darwin: bool,
    argv: impl FnOnce() -> String,
) -> Option<(i32, String, String)> {
    let (parent, comm) = info.split_once(char::is_whitespace)?;
    let mut path = comm.trim().to_owned();
    // Linux comm is a truncated name. On macOS it is normally the whole
    // executable path and only Node needs a second lookup for its script.
    if basename(&path) == "node" || (!darwin && !path.contains('/')) {
        let args = argv();
        let name = program(&args);
        if !name.is_empty() {
            path = name.to_owned();
        }
    }
    Some((parent.parse().ok()?, basename(&path).to_owned(), path))
}

pub fn ancestors(mut pid: i32) -> Vec<(i32, String, String)> {
    let mut chain = Vec::new();
    while pid > 1 && chain.len() < 40 {
        let Some((parent, base, path)) = proc_info(pid) else {
            break;
        };
        chain.push((pid, base, path));
        pid = parent;
    }
    chain
}

pub fn alive(pid: i32) -> bool {
    if pid <= 1 {
        return false;
    }
    // Signal zero only checks existence and permission.
    unsafe {
        libc::kill(pid, 0) == 0 || io::Error::last_os_error().raw_os_error() == Some(libc::EPERM)
    }
}

const NODE_VALUE_OPTS: &[&str] = &[
    "-r",
    "--require",
    "--import",
    "--loader",
    "--experimental-loader",
    "-C",
    "--conditions",
    "--env-file",
    "--env-file-if-exists",
    "--input-type",
    "--inspect-port",
    "--debug-port",
    "--title",
    "--watch-path",
    "--disable-warning",
    "--redirect-warnings",
    "--icu-data-dir",
    "--openssl-config",
    "--localstorage-file",
    "--experimental-config-file",
    "--test-reporter",
    "--test-reporter-destination",
    "--test-name-pattern",
    "--test-skip-pattern",
    "--secure-heap",
    "--secure-heap-min",
    "--stack-trace-limit",
    "--unhandled-rejections",
    "--diagnostic-dir",
    "--report-directory",
    "--report-filename",
    "--report-signal",
    "--cpu-prof-dir",
    "--heap-prof-dir",
    "--heapsnapshot-signal",
    "--dns-result-order",
    "--max-http-header-size",
    "--tls-cipher-list",
    "--tls-keylog",
    "--use-largepages",
    "--trace-event-categories",
    "--trace-event-file-pattern",
    "--policy-integrity",
    "--experimental-policy",
    "--permission-audit",
];

fn flag(word: &str) -> &str {
    word.split_once('=').map_or(word, |(name, _)| name)
}

// Return the script and leave the iterator at its arguments.
fn node_script<'a>(words: &mut impl Iterator<Item = &'a str>) -> Option<&'a str> {
    while let Some(word) = words.next() {
        if word == "--" {
            return words.next();
        }
        if matches!(flag(word), "-e" | "--eval" | "-p" | "--print") {
            return None;
        }
        if !word.starts_with('-') {
            return Some(word);
        }
        if NODE_VALUE_OPTS.contains(&word) {
            words.next()?;
        }
    }
    None
}

fn program(args: &str) -> &str {
    let mut words = args.split_whitespace();
    let binary = words.next().unwrap_or_default();
    if basename(binary) != "node" {
        return binary;
    }
    let Some(script) = node_script(&mut words) else {
        return binary;
    };
    let path = format!("/{script}/");
    for (kind, package) in [
        ("claude", "/claude-code/"),
        ("pi", "/pi-coding-agent/"),
        ("opencode", "/opencode-ai/"),
        ("copilot", "/@github/copilot/"),
    ] {
        if basename(script) == kind || path.contains(package) {
            return kind;
        }
    }
    binary
}

pub fn agent_of(comm: &str) -> Option<&'static str> {
    if let Some(entry) = agent(comm) {
        return Some(entry.kind);
    }
    // Claude's native executable can be named after its version.
    let mut parts = comm.split('.');
    let numeric = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit());
    ((0..3).all(|_| parts.next().is_some_and(numeric)) && parts.next().is_none())
        .then_some("claude")
}

fn has_tty(tty: &str) -> bool {
    !matches!(tty, "?" | "??" | "-")
}

pub fn copilot_tui(pid: i32) -> bool {
    copilot_interactive(&ps(pid, "tty=,args="))
}

fn copilot_interactive(line: &str) -> bool {
    const SUBCOMMANDS: &[&str] = &[
        "app",
        "login",
        "help",
        "init",
        "config",
        "update",
        "version",
        "workflow",
        "sessions",
        "memories",
        "plugin",
        "mcp",
        "skill",
        "instruction",
        "lsp",
        "sandbox",
        "completion",
    ];
    let mut words = line.split_whitespace();
    let (Some(tty), Some(binary)) = (words.next(), words.next()) else {
        return false;
    };
    if !has_tty(tty) || (basename(binary) == "node" && node_script(&mut words).is_none()) {
        return false;
    }
    let mut args = words.peekable();
    if args.peek().is_some_and(|word| SUBCOMMANDS.contains(word)) {
        return false;
    }
    !args
        .take_while(|word| *word != "--")
        .any(|word| matches!(flag(word), "-p" | "--prompt" | "--acp"))
}

pub fn codex_role(path: &str) -> &'static str {
    if path.contains("/app-server-daemon/") {
        "daemon"
    } else if path.starts_with("/Applications/") {
        "app"
    } else {
        "cli"
    }
}

pub fn codex_clis() -> Vec<i32> {
    #[cfg(target_os = "macos")]
    if native() {
        return cli_pids(&darwin::ps(&darwin::named("codex"), "pid=,comm="), true);
    }
    let darwin = cfg!(target_os = "macos");
    let table = codex_probe(&mut cli_command(darwin), Duration::from_secs(5));
    cli_pids(&table, darwin)
}

fn cli_command(darwin: bool) -> Command {
    let cols = if darwin { "pid=,comm=" } else { "pid=,args=" };
    let mut command = Command::new("ps");
    command.args(["-A", "-o", cols]);
    command
}

fn cli_pids(table: &str, darwin: bool) -> Vec<i32> {
    table
        .lines()
        .filter_map(|line| {
            let (pid, comm) = line.trim().split_once(char::is_whitespace)?;
            let path = if darwin {
                comm.trim_start()
            } else {
                program(comm)
            };
            if basename(path) == "codex" && codex_role(path) == "cli" {
                pid.parse().ok()
            } else {
                None
            }
        })
        .collect()
}

// Codex CLI subcommands that never open a TUI, and options taking the next word.
const CODEX_BATCH: &[&str] = &[
    "exec",
    "e",
    "review",
    "login",
    "logout",
    "mcp",
    "mcp-server",
    "plugin",
    "app-server",
    "remote-control",
    "app",
    "completion",
    "update",
    "doctor",
    "sandbox",
    "debug",
    "apply",
    "a",
    "queue",
    "archive",
    "unarchive",
    "delete",
    "migrate-rollouts",
    "migrate-nfs-db",
    "cloud",
    "cloud-tasks",
    "exec-server",
    "features",
    "tcp-tunnel",
    "git-credential",
    "execpolicy",
    "responses-api-proxy",
    "help",
];
const CODEX_VALUE_OPTS: &[&str] = &[
    "-c",
    "--config",
    "--enable",
    "--disable",
    "--remote",
    "--remote-auth-token-env",
    "-i",
    "--image",
    "-m",
    "--model",
    "--local-provider",
    "-p",
    "--profile",
    "-s",
    "--sandbox",
    "-a",
    "--ask-for-approval",
    "-C",
    "--cd",
    "--add-dir",
];

fn cd_option(word: &str) -> bool {
    word == "--cd" || word.starts_with("-C") || word.starts_with("--cd=")
}

// ps drops quotes. Extend the first word only to an existing directory ending
// before an option, resume, a UUID, or the end of the command.
fn cd_end(words: &[String], mut i: usize, option: &str, cwd: &str) -> (usize, PathBuf) {
    let value = if matches!(option, "-C" | "--cd") {
        let Some(value) = words.get(i) else {
            return (i, PathBuf::from(cwd));
        };
        i += 1;
        value.as_str()
    } else if let Some(value) = option.strip_prefix("--cd=") {
        value
    } else {
        let value = &option[2..];
        value.strip_prefix('=').unwrap_or(value)
    };
    let path = Path::new(cwd).join(value);
    if !path.is_absolute() {
        return (i, path);
    }
    let mut candidate = path.clone();
    for (index, part) in words.iter().enumerate().skip(i) {
        candidate.as_mut_os_string().push(" ");
        candidate.as_mut_os_string().push(part);
        let end = index + 1;
        if let Some(next) = words.get(end) {
            if !next.is_empty() && next != "resume" && !next.starts_with('-') && !valid_uuid(next) {
                continue;
            }
        }
        if candidate.is_dir() {
            return (end, candidate);
        }
    }
    (i, path)
}

pub fn codex_positionals(words: &[String], cwd: Option<&str>) -> Vec<String> {
    let mut args = Vec::new();
    let mut i = 1;
    while let Some(word) = words.get(i) {
        if word == "--" {
            break;
        }
        i += 1;
        if !word.starts_with('-') {
            args.push(word.clone());
        } else if let Some(dir) = cwd.filter(|_| cd_option(word)) {
            i = cd_end(words, i, word, dir).0;
        } else if CODEX_VALUE_OPTS.contains(&word.as_str()) {
            i += 1;
        }
    }
    args
}

fn realpath(path: &Path) -> String {
    path.canonicalize()
        .unwrap_or_else(|_| path.to_owned())
        .to_string_lossy()
        .into_owned()
}

pub fn codex_dir(words: &[String], cwd: Option<&str>) -> Option<String> {
    let cwd = cwd.filter(|path| !path.is_empty())?;
    let mut dir = PathBuf::from(cwd);
    let mut i = 1;
    while let Some(word) = words.get(i) {
        if word == "--" {
            break;
        }
        if flag(word) == "--worktree" {
            return None;
        }
        i += 1;
        if cd_option(word) {
            (i, dir) = cd_end(words, i, word, cwd);
        }
    }
    Some(realpath(&dir))
}

fn pid_list(pids: &[i32]) -> String {
    pids.iter()
        .map(i32::to_string)
        .collect::<Vec<_>>()
        .join(",")
}

/// Lines of PID, terminal and command line.
pub fn command_lines(pids: &[i32]) -> String {
    const COLUMNS: &str = "pid=,tty=,args=";
    if pids.is_empty() {
        return String::new();
    }
    #[cfg(target_os = "macos")]
    if native() {
        return darwin::ps(pids, COLUMNS);
    }
    codex_probe(
        Command::new("ps").args(["-o", COLUMNS, "-p", &pid_list(pids)]),
        PROBE_TIMEOUT,
    )
}

pub fn codex_tuis(pids: &[i32]) -> HashMap<i32, Vec<String>> {
    parse_tuis(&command_lines(pids))
}

fn parse_tuis(table: &str) -> HashMap<i32, Vec<String>> {
    let mut tuis = HashMap::new();
    for line in table.lines() {
        let mut fields = line.split_whitespace();
        let Some(pid) = fields.next().and_then(|s| s.parse().ok()) else {
            continue;
        };
        let Some(tty) = fields.next() else {
            continue;
        };
        let words: Vec<_> = fields.map(str::to_owned).collect();
        if words.is_empty() {
            continue;
        }
        let args = codex_positionals(&words, None);
        let sub = args.first().map_or("", String::as_str);
        // Even a terminal-less remote exec can own the shared server's hook.
        if matches!(sub, "exec" | "e") && words.iter().any(|w| flag(w) == "--remote") {
            return HashMap::new();
        }
        if has_tty(tty) && !CODEX_BATCH.contains(&sub) {
            tuis.insert(pid, words);
        }
    }
    tuis
}

pub fn process_identities(pids: &[i32]) -> HashMap<i32, String> {
    if pids.is_empty() {
        return HashMap::new();
    }
    #[cfg(target_os = "macos")]
    if native() {
        return parse_identities(&darwin::ps(pids, IDENTITY));
    }
    parse_identities(&codex_probe(&mut identity_command(pids), PROBE_TIMEOUT))
}

const IDENTITY: &str = "pid=,tty=,lstart=";

// Seconds since the epoch, from the UTC start time that ends an identity.
fn start_time(identity: &str) -> Option<u64> {
    let (_, date) = identity.split_once(' ')?;
    let date = CString::new(date).ok()?;
    // SAFETY: strptime fills the zeroed tm from two NUL-terminated strings.
    let seconds = unsafe {
        let mut time: libc::tm = std::mem::zeroed();
        if libc::strptime(date.as_ptr(), c"%a %b %d %H:%M:%S %Y".as_ptr(), &mut time).is_null() {
            return None;
        }
        libc::timegm(&mut time)
    };
    u64::try_from(seconds).ok()
}

/// Whether this can still be the process that was here at `time`. After a reboot
/// another one often has the same PID.
pub fn same_process(pid: i32, time: u64) -> bool {
    // Linux derives the start time from the boot time, which moves when the clock is set.
    // Taking a live process for a dead one is the worse mistake: allow a minute.
    const SLACK: u64 = 60;
    // Not alive(): a process we may not signal is not the user's shell or agent.
    pid > 1
        && unsafe { libc::kill(pid, 0) } == 0
        && process_identities(&[pid])
            .get(&pid)
            .and_then(|identity| start_time(identity))
            .map_or(true, |start| start <= time.saturating_add(SLACK))
}

fn identity_command(pids: &[i32]) -> Command {
    // Keep persisted identities stable across time zones and locales. No argv.
    let mut command = Command::new("ps");
    command
        .env("LC_ALL", "C")
        .env("TZ", "UTC")
        .args(["-o", IDENTITY, "-p", &pid_list(pids)]);
    command
}

fn parse_identities(table: &str) -> HashMap<i32, String> {
    table
        .lines()
        .filter_map(|line| {
            let mut fields = line.split_whitespace();
            let pid = fields.next()?.parse().ok()?;
            let identity = fields.collect::<Vec<_>>();
            (identity.len() >= 2).then(|| (pid, identity.join(" ")))
        })
        .collect()
}

pub fn cwds(pids: &[i32]) -> HashMap<i32, String> {
    if pids.is_empty() {
        return HashMap::new();
    }
    #[cfg(target_os = "macos")]
    if native() {
        return pids
            .iter()
            .filter_map(|&pid| Some((pid, realpath(&darwin::cwd(pid)?))))
            .collect();
    }
    let fields = codex_probe(&mut cwd_command(pids), PROBE_TIMEOUT);
    let mut dirs = HashMap::new();
    let mut current = None;
    for line in fields.lines() {
        if let Some(pid) = line.strip_prefix('p') {
            current = pid.parse().ok().filter(|&id| id > 0);
        } else if let (Some(pid), Some(name)) = (current, line.strip_prefix('n')) {
            dirs.insert(pid, realpath(Path::new(name)));
        }
    }
    dirs
}

fn cwd_command(pids: &[i32]) -> Command {
    // Avoid stat on sleeping or unreachable mounts and the Linux stat warning
    // that lsof otherwise appends to the path.
    let mut command = Command::new("lsof");
    command.args(["-b", "-w", "-a", "-d", "cwd", "-p", &pid_list(pids), "-Fn"]);
    command
}

pub fn lsof_pids(program: &str, paths: &[PathBuf]) -> HashSet<i32> {
    let paths: Vec<_> = paths.iter().filter(|path| path.exists()).collect();
    if paths.is_empty() {
        return HashSet::new();
    }
    // A Codex reader may just be browsing history. Any agy handle counts.
    let writers_only = program == "codex";
    #[cfg(target_os = "macos")]
    if native() {
        return darwin::holders(program, &paths, writers_only);
    }
    let Ok(output) = capture(
        &mut holder_command(program, &paths),
        Duration::from_secs(10),
    ) else {
        return HashSet::new();
    };
    holders(&String::from_utf8_lossy(&output.stdout), writers_only)
}

fn holder_command(program: &str, paths: &[&PathBuf]) -> Command {
    // -a intersects the command and the file selectors.
    let mut command = Command::new("lsof");
    command
        .args(["-nP", "-Fpa", "-a", "-c", program, "--"])
        .args(paths);
    command
}

fn holders(fields: &str, writers_only: bool) -> HashSet<i32> {
    let mut pids = HashSet::new();
    let mut current = None;
    for line in fields.lines() {
        if let Some(pid) = line.strip_prefix('p') {
            current = pid.parse().ok().filter(|&id| id > 0);
        } else if let Some(pid) = current {
            if line.starts_with('a') && !(writers_only && line == "ar") {
                pids.insert(pid);
            }
        }
    }
    pids
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::symlink;

    const SID: &str = "c3000000-0000-4000-8000-000000000003";

    #[test]
    fn program_of_argv() {
        for (args, expected) in [
            ("node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js --resume x", "claude"),
            ("/usr/bin/node --no-warnings /home/u/.npm-global/bin/claude", "claude"),
            ("node /srv/app/server.js", "node"),
            ("/home/u/.codex/app-server-daemon/codex app-server", "/home/u/.codex/app-server-daemon/codex"),
            ("/opt/homebrew/opt/node/bin/node /opt/homebrew/Cellar/pi-coding-agent/1.6.0/libexec/bin/pi", "pi"),
            ("node /usr/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js", "pi"),
            ("node /usr/local/lib/node_modules/opencode-ai/bin/opencode -s x", "opencode"),
            ("node /usr/local/bin/copilot", "copilot"),
            ("node /usr/local/lib/node_modules/@github/copilot/index.js", "copilot"),
            ("node /srv/pipeline/server.js", "node"),
            ("/usr/local/bin/pi", "/usr/local/bin/pi"),
            ("", ""),
        ] {
            assert_eq!(program(args), expected, "{args}");
        }
    }

    #[test]
    fn node_options_and_package_paths() {
        for (args, expected) in [
            (
                "node --require /x/preload.js /usr/local/lib/node_modules/@github/copilot/index.js",
                "copilot",
            ),
            (
                "node -r ./pre.js -- /x/node_modules/@earendil-works/pi-coding-agent/dist/cli.js",
                "pi",
            ),
            (
                "node --no-warnings --max-old-space-size=4096 /x/claude-code/cli.js -c",
                "claude",
            ),
            (
                "node --import=tsx /x/node_modules/opencode-ai/bin/opencode",
                "opencode",
            ),
            (
                "/opt/homebrew/bin/node --title copilot-cli /x/@github/copilot/index.js",
                "copilot",
            ),
        ] {
            assert_eq!(program(args), expected, "{args}");
        }
        for args in [
            "node --require /x/claude-code/hook.js /srv/app.js",
            "node -r /x/@github/copilot/index.js /srv/app.js",
            "node /usr/local/lib/node_modules/@github/copilot-language-server/dist/language-server.js --stdio",
            "node /x/node_modules/@opencode-ai/sdk/dist/server.js",
            "node /x/claude-code-router/cli.js",
            "node /x/my-pi-coding-agent-fork/cli.js",
            r#"node -e require("/x/claude-code/cli.js")"#,
            "node --print /x/claude-code/cli.js",
            "node --eval=code /x/claude-code/cli.js",
            "node --inspect",
        ] {
            assert_eq!(program(args), "node", "{args}");
        }
    }

    #[test]
    fn copilot_under_node_options() {
        for (args, interactive) in [
            (
                "node --no-warnings /x/@github/copilot/index.js login",
                false,
            ),
            (
                "node --no-warnings /x/@github/copilot/index.js -p hi",
                false,
            ),
            ("node -e 1", false),
            (
                "node --no-warnings /x/@github/copilot/index.js --model x",
                true,
            ),
            ("copilot -- --acp", true),
            ("copilot --prompt=hi", false),
        ] {
            assert_eq!(
                copilot_interactive(&format!("ttys001 {args}")),
                interactive,
                "{args}"
            );
        }
        for line in ["?? copilot", "? copilot", "- copilot", "ttys001", ""] {
            assert!(!copilot_interactive(line));
        }
    }

    #[test]
    fn linux_and_macos_process_names() {
        let node = || "node /x/claude-code/cli.js".to_owned();
        let version = "/home/u/.local/share/claude/versions/2.1.170";
        let no_argv = || panic!("unexpected argv lookup");
        let linux = parse_proc("10 2.1.170", false, || version.to_owned()).unwrap();
        assert_eq!(agent_of(&linux.1), Some("claude"));
        assert_eq!(linux.2, version);
        let shell = parse_proc("10 zsh", false, || "-zsh".into()).unwrap();
        assert_eq!(shell.1, "-zsh");
        assert_eq!(agent_of(&shell.1), None);
        for darwin in [false, true] {
            let npm = parse_proc("10 node", darwin, node).unwrap();
            assert_eq!(agent_of(&npm.1), Some("claude"));
        }
        assert_eq!(
            parse_proc("10 /bin/zsh", true, no_argv).unwrap(),
            (10, "zsh".into(), "/bin/zsh".into())
        );
        assert_eq!(parse_proc("10 zsh", true, no_argv).unwrap().1, "zsh");
        assert_eq!(
            agent_of(&parse_proc("10 2.1.170", true, no_argv).unwrap().1),
            Some("claude")
        );
        for name in ["2.1", "2.1.", "2.1.170-beta", "2.1.170.3"] {
            assert_eq!(agent_of(name), None);
        }
        let linux = " 10 /usr/local/bin/codex\n 11 /home/u/.codex/app-server-daemon/codex app-server\n 12 node /x/claude-code/cli.js\n";
        assert_eq!(cli_pids(linux, false), [10]);
        assert_eq!(
            cli_command(false).get_args().collect::<Vec<_>>(),
            ["-A", "-o", "pid=,args="]
        );
        let mac = " 10 /my tools/bin/codex\n 11 /Applications/Codex.app/Contents/Resources/codex\n";
        assert_eq!(cli_pids(mac, true), [10]);
        assert_eq!(
            cli_command(true).get_args().collect::<Vec<_>>(),
            ["-A", "-o", "pid=,comm="]
        );
    }

    #[test]
    fn codex_tuis_exclude_batch_and_remote_exec_prevents_attribution() {
        let table = "601 ttys001 codex -c k=v --yolo fix this\n602 pts/1 codex resume --last\n\
                     701 ?? codex exec --json hi\n702 ttys003 codex -m o3 e hi\n703 ? codex\n\
                     704 ttys004 codex review\n705 - codex\n706 ttys005 codex -p work exec hi\n";
        let tuis = parse_tuis(table);
        assert_eq!(tuis.len(), 2);
        assert_eq!(tuis[&601], ["codex", "-c", "k=v", "--yolo", "fix", "this"]);
        assert_eq!(tuis[&602], ["codex", "resume", "--last"]);
        for remote in [
            "exec --remote unix:///s hi",
            "--remote=ws://h:1 e hi",
            "exec resume --last --remote unix:///s",
        ] {
            assert!(parse_tuis(&format!("{table}707 ?? codex {remote}\n")).is_empty());
        }
        assert_eq!(parse_tuis("601 ttys001 codex --remote unix:///s").len(), 1);
    }

    fn words(line: &str) -> Vec<String> {
        line.split_whitespace().map(str::to_owned).collect()
    }

    #[test]
    fn codex_directory_and_resume_arguments_follow_ps_word_boundaries() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().canonicalize().unwrap();
        let cwd = root.to_str().unwrap();
        for dir in ["my", "my project", "my review", "my resume"] {
            fs::create_dir(root.join(dir)).unwrap();
        }
        symlink("my project", root.join("link")).unwrap();
        for opt in [
            "-C my project",
            "-Cmy project",
            "-C=my project",
            "--cd my project",
            "--cd=my project",
            "-C link",
            "-C my/../link",
        ] {
            let argv = words(&format!("codex {opt} -m o3 resume --yolo {SID}"));
            assert_eq!(
                codex_dir(&argv, Some(cwd)),
                Some(format!("{cwd}/my project")),
                "{opt}"
            );
            assert_eq!(
                codex_positionals(&argv, Some(cwd)),
                ["resume", SID],
                "{opt}"
            );
        }
        for dir in ["my review", "my resume", "resume"] {
            let argv = words(&format!("codex -C {dir} resume {SID}"));
            assert_eq!(codex_positionals(&argv, Some(cwd)), ["resume", SID]);
        }
        for prefix in [
            "explain",
            "--",
            "-C . explain",
            "-C . exec",
            "--cd my project explain",
            "-C my project exec",
            "exec",
            "e --remote unix:///s",
            "review",
            "-p",
        ] {
            let argv = words(&format!("codex {prefix} resume {SID}"));
            assert_ne!(
                codex_positionals(&argv, Some(cwd)),
                ["resume", SID],
                "{prefix}"
            );
        }
        assert_eq!(codex_dir(&words("codex --worktree=x"), Some(cwd)), None);
        assert_eq!(codex_dir(&words("codex --worktree"), Some(cwd)), None);
        assert_eq!(
            codex_dir(&words("codex -- -C my --worktree"), Some(cwd)).as_deref(),
            Some(cwd)
        );
        assert_eq!(codex_dir(&words("codex"), None), None);
    }

    #[test]
    fn lsof_readers_do_not_hold_codex_history() {
        let fields = "p101\nf3\nar\np202\nf4\nar\nf5\nau\np303\nf8\naw\n";
        assert_eq!(holders(fields, true), HashSet::from([202, 303]));
        assert_eq!(holders(fields, false), HashSet::from([101, 202, 303]));
        let file = PathBuf::from("/tmp/agent [work].lock");
        let command = holder_command("agy", &[&file]);
        assert_eq!(
            command.get_args().collect::<Vec<_>>(),
            [
                "-nP",
                "-Fpa",
                "-a",
                "-c",
                "agy",
                "--",
                "/tmp/agent [work].lock"
            ]
        );
    }

    #[test]
    fn process_identity_has_only_tty_and_utc_start_time() {
        let command = identity_command(&[601, 602]);
        assert_eq!(
            command.get_args().collect::<Vec<_>>(),
            ["-o", "pid=,tty=,lstart=", "-p", "601,602"]
        );
        let vars: HashMap<_, _> = command.get_envs().collect();
        assert_eq!(
            vars[std::ffi::OsStr::new("LC_ALL")],
            Some(std::ffi::OsStr::new("C"))
        );
        assert_eq!(
            vars[std::ffi::OsStr::new("TZ")],
            Some(std::ffi::OsStr::new("UTC"))
        );
        let identities = parse_identities(
            " 601  ttys001  Fri Dec  4 10:00:00 2026\n 602 pts/1 Fri Dec 18 10:00:01 2026\n 603 ??\n"
        );
        assert_eq!(identities.len(), 2);
        assert_eq!(identities[&601], "ttys001 Fri Dec 4 10:00:00 2026");
        assert_eq!(identities[&602], "pts/1 Fri Dec 18 10:00:01 2026");
    }

    #[test]
    fn a_reused_pid_is_not_the_same_process() {
        assert_eq!(
            start_time("ttys001 Fri Dec 4 10:00:00 2026"),
            Some(1_796_378_400)
        );
        assert_eq!(start_time("?? garbage"), None);
        let now = crate::storage::now();
        let mut child = Command::new("/bin/sleep").arg("15").spawn().unwrap();
        let pid = child.id() as i32;
        assert!(same_process(pid, now));
        assert!(same_process(pid, now + 3600));
        assert!(!same_process(pid, now - 3600));
        child.kill().unwrap();
        child.wait().unwrap();
        assert!(!same_process(pid, now));
        assert!(!same_process(1, now));
    }

    #[test]
    fn lsof_cwd_of_real_child() {
        let command = cwd_command(&[12, 34]);
        assert_eq!(
            command.get_args().collect::<Vec<_>>(),
            ["-b", "-w", "-a", "-d", "cwd", "-p", "12,34", "-Fn"]
        );
        let dir = tempfile::Builder::new()
            .prefix("rxr cwd [test]")
            .tempdir()
            .unwrap();
        let cwd = dir.path().canonicalize().unwrap();
        let mut child = Command::new("/bin/sleep")
            .arg("15")
            .current_dir(&cwd)
            .spawn()
            .unwrap();
        let pid = child.id() as i32;
        let found = cwds(&[pid]);
        let _ = child.kill();
        child.wait().unwrap();
        assert_eq!(
            found,
            HashMap::from([(pid, cwd.to_string_lossy().into_owned())])
        );
        assert!(!alive(pid));
    }

    #[test]
    fn capture_drains_both_pipes_even_on_nonzero_exit() {
        let script = "head -c 262144 /dev/zero; head -c 262144 /dev/zero >&2; exit 7";
        let output = run("/bin/sh", &["-c", script], PROBE_TIMEOUT).unwrap();
        assert_eq!(output.status.code(), Some(7));
        assert_eq!(output.stdout.len(), 262144);
        assert_eq!(output.stderr.len(), 262144);
    }

    #[test]
    fn timeout_reaps_the_leader_and_stops_inherited_pipe_writers() {
        let dir = tempfile::tempdir().unwrap();
        let script = r#"echo $$ > leader; (sleep 1; echo leaked > marker) & exit 0"#;
        let mut command = Command::new("/bin/sh");
        command.current_dir(dir.path()).args(["-c", script]);
        let timeout = Duration::from_millis(200);
        let error = capture(&mut command, timeout).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        let leader = fs::read_to_string(dir.path().join("leader")).unwrap();
        assert!(!alive(leader.trim().parse().unwrap()));
        let closed = "exec >/dev/null 2>&1; exec /bin/sleep 10";
        let error = run("/bin/sh", &["-c", closed], timeout).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        std::thread::sleep(Duration::from_secs(1));
        assert!(!dir.path().join("marker").exists());
    }
}
