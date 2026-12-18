//! Record real rxr behavior in a disposable set of panes. The fake agents and
//! shell hooks run with private HOME, XDG, ZDOTDIR, PATH and session IDs.
mod keycap;
#[path = "../../tools/pty.rs"]
mod pty;
use pty::Terminal;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::env;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread::sleep;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const PANES: [(&str, &str); 3] = [("webapp", "claude"), ("api", "codex"), ("docs", "agy")];
const GIT_CONFIG: &str = r#"[user]
	name = dev
	email = dev@example.com
[init]
	defaultBranch = main
[commit]
	gpgsign = false
"#;
const STARSHIP_TOP: &str = r#"command_timeout = 3000
add_newline = false   # the .zshrc prints the blank line instead, so a cleared screen starts on row 1
"#;

fn checked(cmd: &mut Command) -> Result<()> {
    let status = cmd.status()?;
    if !status.success() {
        return Err(format!("{}: {status}", cmd.get_program().to_string_lossy()).into());
    }
    Ok(())
}

fn uuid() -> Result<String> {
    let mut bytes = [0u8; 16];
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    let id = format!("{:032x}", u128::from_be_bytes(bytes));
    Ok(format!(
        "{}-{}-{}-{}-{}",
        &id[..8],
        &id[8..12],
        &id[12..16],
        &id[16..20],
        &id[20..]
    ))
}

fn executable(path: PathBuf, text: String) -> Result<()> {
    fs::write(&path, text)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o755))?;
    Ok(())
}

fn rex(root: &Path, args: &[String]) -> Result<()> {
    let world: Value = serde_json::from_slice(&fs::read(root.join("rex.json"))?)?;
    let words: Vec<_> = args
        .iter()
        .map(String::as_str)
        .filter(|s| !s.starts_with("--") && *s != "3s")
        .collect();
    let reply = match words.as_slice() {
        ["ls", ..] => json!({"sessions":[{"session_id":"s1","label":world["session"]}]}),
        ["session", "inspect", ..] => json!({"windows":world["windows"]}),
        ["block", "ls", ..] => {
            json!({"blocks":world["blocks"].as_array().unwrap().iter().map(|id|json!({"block_id":id})).collect::<Vec<_>>()})
        }
        _ => return Err("unsupported demo query".into()),
    };
    println!("{reply}");
    Ok(())
}

struct World {
    root: PathBuf,
    panes: Value,
}

impl World {
    fn load(path: &str) -> Result<Self> {
        let root = Path::new(path).canonicalize()?;
        let world: Value = serde_json::from_slice(&fs::read(root.join("world.json"))?)?;
        Ok(Self {
            root,
            panes: world["panes"].clone(),
        })
    }

    fn init(path: &str) -> Result<()> {
        let root = Path::new(path);
        fs::create_dir_all(root)?;
        let root = root.canonicalize()?;
        if fs::read_dir(&root)?.next().is_some() {
            return Err("use a fresh demo directory".into());
        }
        for dir in [
            "bin",
            "lib",
            "zdot",
            "run",
            "home/.local/state/rxr",
            "home/.config",
            "home/.local/share",
        ] {
            fs::create_dir_all(root.join(dir))?;
        }
        let mut panes = json!({});
        let mut windows = vec![];
        let mut blocks = vec![];
        for (name, agent) in PANES {
            let dir = root.join("home/code").join(name);
            fs::create_dir_all(&dir)?;
            let block = format!("block:{}", uuid()?);
            panes[name] = json!({"block":block,"dir":dir,"sids":{(agent):uuid()?}});
            windows.push(json!({"label":name,"layers":[{"layout":{"block_id":block}}]}));
            blocks.push(block);
            symlink("/bin/zsh", root.join("lib").join(agent))?;
            let script = include_str!("agent.zsh")
                .replace("@LIB@", root.join("lib").to_str().unwrap())
                .replace("@AGENT@", agent);
            executable(root.join("bin").join(agent), script)?;
        }
        for tool in ["git", "npm", "node"] {
            executable(
                root.join("bin").join(tool),
                include_str!("tool.zsh").replace("@TOOL@", tool),
            )?;
        }
        symlink(env::current_exe()?, root.join("bin/rex"))?;
        fs::write(root.join("world.json"), json!({"panes":panes}).to_string())?;
        fs::write(
            root.join("rex.json"),
            json!({"session":"work","windows":windows,"blocks":blocks}).to_string(),
        )?;
        fs::write(root.join("zdot/.zshenv"), "unsetopt GLOBAL_RCS\n")?;
        fs::write(root.join("zdot/.zshrc"), include_str!("zshrc"))?;
        let world = Self { root, panes };
        world.setup()
    }

    fn command(&self, name: &str, program: &Path) -> Command {
        let root = &self.root;
        let home = root.join("home");
        let pane = &self.panes[name];
        let mut cmd = Command::new(program);
        cmd.env_clear()
            .current_dir(pane["dir"].as_str().unwrap())
            .env("HOME", &home)
            .env(
                "PATH",
                format!("{}/bin:/usr/bin:/bin:/usr/sbin:/sbin", root.display()),
            )
            .env(
                "TERM",
                env::var("TERM").unwrap_or_else(|_| "xterm-256color".into()),
            )
            .env("LANG", "en_US.UTF-8")
            .env("XDG_STATE_HOME", home.join(".local/state"))
            .env("XDG_CONFIG_HOME", home.join(".config"))
            .env("XDG_DATA_HOME", home.join(".local/share"))
            .env("ZDOTDIR", root.join("zdot"))
            .env("REX_BLOCK", pane["block"].as_str().unwrap())
            .env("SHELL", "/bin/zsh")
            .env("USER", "dev")
            .env("LOGNAME", "dev")
            .env("STARSHIP_CONFIG", home.join(".config/starship.toml"))
            .env("STARSHIP_CACHE", home.join(".cache/starship"))
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("DEMO_HUP_FILE", root.join(format!("run/{name}.hup")))
            .env("DEMO_PROMPT_LOG", root.join("run/prompts.log"))
            .env("DEMO_RXR_ZSH", root.join("lib/rxr.zsh"))
            .env("DEMO_RXR_CORE", root.join("lib/rxr-core"))
            .env("DEMO_WORLD", root);
        for key in ["TZ", "COLORTERM", "DEMO_ZSH_HIGHLIGHT"] {
            if let Some(value) = env::var_os(key) {
                cmd.env(key, value);
            }
        }
        for (agent, sid) in pane["sids"].as_object().unwrap() {
            cmd.env(
                format!("DEMO_{}_SID", agent.to_uppercase()),
                sid.as_str().unwrap(),
            );
        }
        cmd
    }

    fn setup(&self) -> Result<()> {
        let home = self.root.join("home");
        let star = PathBuf::from(env::var_os("DEMO_STARSHIP").ok_or("set DEMO_STARSHIP")?);
        symlink(&star, self.root.join("bin/starship"))?;
        let config = home.join(".config/starship.toml");
        checked(
            self.command("webapp", &star)
                .args(["preset", "gruvbox-rainbow", "-o"])
                .arg(&config),
        )?;
        let text = fs::read_to_string(&config)?;
        let prompt = Regex::new(r"(?m)^(success|error)_symbol = '\[[^\]]*\]")?;
        let text = prompt.replace_all(&text, "${1}_symbol = '[❯]");
        let text = text
            .replace(
                "success_symbol = '[❯](bold fg:color_green)'",
                "success_symbol = '[❯](bold fg:#56d364)'",
            )
            .replace("format = '[$user ]($style)'", "format = '[dev ]($style)'");
        if text.matches("_symbol = '[❯]").count() != 2
            || !text.contains("success_symbol = '[❯](bold fg:#56d364)'")
            || !text.contains("format = '[dev ]($style)'")
        {
            return Err("unexpected starship preset".into());
        }
        fs::write(config, format!("{STARSHIP_TOP}{text}"))?;
        fs::write(home.join(".gitconfig"), GIT_CONFIG)?;
        for (name, _) in PANES {
            let dir = home.join("code").join(name);
            if name == "webapp" {
                fs::write(dir.join("package.json"),"{\"name\":\"webapp\",\"private\":true,\"scripts\":{\"dev\":\"vite\",\"test\":\"vitest\"}}\n")?;
            }
            fs::write(dir.join("README.md"), format!("# {name}\n"))?;
            for args in [
                &["init", "-q", "-b", "main"][..],
                &["add", "-A"],
                &["commit", "-q", "-m", "Initial commit"],
            ] {
                checked(
                    self.command(name, Path::new("/usr/bin/git"))
                        .args(["-c", "core.hooksPath=/dev/null"])
                        .args(args)
                        .stdout(Stdio::null()),
                )?;
            }
        }
        let core = env::var_os("RXR_REPO")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")))
            .join("target/release/rxr-core");
        let lib = self.root.join("lib");
        checked(
            self.command("webapp", &core)
                .args(["install", "build"])
                .arg(&lib)
                .arg(&lib),
        )?;
        checked(
            self.command("webapp", &core)
                .args(["config", "set", "lang", "en"])
                .stdout(Stdio::null())
                .stderr(Stdio::null()),
        )?;
        let state = home.join(".local/state/rxr");
        fs::set_permissions(&state, fs::Permissions::from_mode(0o700))?;
        let date = self
            .command("webapp", Path::new("/bin/date"))
            .arg("+%Y%m%d")
            .output()?;
        if !date.status.success() {
            return Err("demo clock failed".into());
        }
        fs::write(state.join(".gc-day"), date.stdout)?;
        println!("demo world in {}", self.root.display());
        Ok(())
    }
}

// Keep the terminal and wait for the exit code while letting the pane's
// process tree be reparented. An ancestor agent would suppress the hooks.
fn detach(args: &[String]) -> Result<()> {
    // Keep a copy of the pty on fd 3. The background shell sends only
    // its status to stdout, so the caller waits for the whole pane.
    let result = Command::new("/bin/sh")
        .args([
            "-c",
            r#"exec 3<&0
( "$@" <&3 >&3 3<&-; echo $? ) &
"#,
            "demo",
        ])
        .arg(env::current_exe()?)
        .arg("attached")
        .args(args)
        .stdin(Stdio::inherit())
        .stderr(Stdio::inherit())
        .stdout(Stdio::piped())
        .output()?;
    if !result.status.success() || result.stdout != b"0\n" {
        return Err("demo pane exited unsuccessfully".into());
    }
    Ok(())
}

fn size() -> io::Result<libc::winsize> {
    let mut size = unsafe { std::mem::zeroed::<libc::winsize>() };
    if unsafe { libc::ioctl(1, libc::TIOCGWINSZ as _, &mut size) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(size)
}

fn pause(seconds: f64) {
    sleep(Duration::from_secs_f64(seconds));
}

fn title_card() -> Result<()> {
    let size = size()?;
    let lines = [
        ("⟳  Rex server restarts", "1;31"),
        ("(simulated: the pane's shell is hung up)", "0;90"),
    ];
    print!("\x1b[?25l\x1b[H\x1b[2J");
    io::stdout().flush()?;
    pause(0.8);
    let top = (usize::from(size.ws_row).saturating_sub(lines.len()) / 2).max(1);
    for (i, (text, style)) in lines.iter().enumerate() {
        let col = usize::from(size.ws_col).saturating_sub(text.chars().count()) / 2 + 1;
        print!("\x1b[{};{col}H\x1b[{style}m{text}\x1b[0m", top + i);
    }
    io::stdout().flush()?;
    pause(4.0);
    print!("\x1b[H\x1b[2J");
    io::stdout().flush()?;
    pause(0.5);
    Ok(())
}

struct RawMode(libc::termios);
impl RawMode {
    fn new() -> io::Result<Self> {
        // Save the terminal settings so all exits from the relay restore them.
        unsafe {
            let mut saved = std::mem::zeroed();
            if libc::tcgetattr(0, &mut saved) < 0 {
                return Err(io::Error::last_os_error());
            }
            let mut raw = saved;
            libc::cfmakeraw(&mut raw);
            if libc::tcsetattr(0, libc::TCSADRAIN, &raw) < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(Self(saved))
        }
    }
}

impl Drop for RawMode {
    fn drop(&mut self) {
        unsafe {
            libc::tcsetattr(0, libc::TCSADRAIN, &self.0);
        }
    }
}

// Drop the banner's first blank line on the freshly cleared screen.
fn relay(cmd: &mut Command, pidfile: &Path) -> Result<()> {
    let size = size()?;
    let mut term = Terminal::spawn(cmd, size.ws_row, size.ws_col)?;
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    fs::write(pidfile, format!("{}\n", term.child.id()))?;
    let _raw = RawMode::new()?;
    let mut lead = true;
    let codes = regex::bytes::Regex::new(
        r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]|\x1b[=>78]",
    )?;
    let mut polls = [0, term.master.as_raw_fd()].map(|fd| libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    });
    let mut stdin = io::stdin().lock();
    let mut stdout = io::stdout().lock();
    loop {
        if unsafe { libc::poll(polls.as_mut_ptr(), 2, -1) } < 0 {
            let e = io::Error::last_os_error();
            if e.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            return Err(e.into());
        }
        if polls[0].revents != 0 {
            let mut buf = [0; 4096];
            let n = stdin.read(&mut buf)?;
            if n == 0 {
                break;
            }
            term.master.write_all(&buf[..n])?;
        }
        if polls[1].revents == 0 {
            continue;
        }
        if !term.read(Duration::ZERO) {
            break;
        }
        if lead {
            let Some(end) = term.output.iter().position(|b| *b == b'\n') else {
                continue;
            };
            let bare = codes.replace_all(&term.output[..end], &b""[..]);
            if bare.iter().all(|b| b"% \r".contains(b)) {
                term.output.remove(end);
            }
            lead = false;
        }
        stdout.write_all(&term.output)?;
        stdout.flush()?;
        term.output.clear();
    }
    Ok(())
}

impl World {
    fn pane(&self, name: &str, flags: &[String]) -> Result<()> {
        if self.panes.get(name).is_none() {
            return Err("unknown pane".into());
        }
        let pidfile = self.root.join(format!("run/{name}.pid"));
        let mut cmd = self.command(name, Path::new("/bin/zsh"));
        cmd.arg("-i");
        if let Some(index) = flags.iter().position(|a| a == "--restart-after") {
            let delay = flags.get(index + 1).ok_or("missing restart delay")?;
            let _: f64 = delay.parse()?;
            cmd.env("DEMO_RESTART_AFTER", delay);
        }
        let mut child = cmd.spawn()?;
        fs::write(&pidfile, format!("{}\n", child.id()))?;
        let status = child.wait()?;
        let hup = self.root.join(format!("run/{name}.hup"));
        if !hup.exists() {
            return if status.success() {
                Ok(())
            } else {
                Err(format!("shell exited with {status}").into())
            };
        }
        fs::remove_file(hup)?;
        if flags.iter().any(|s| s == "--once") {
            return Ok(());
        }
        // Reclaim the foreground after the interrupted job's shell has gone.
        unsafe {
            libc::signal(libc::SIGTTOU, libc::SIG_IGN);
            libc::tcsetpgrp(0, libc::getpgrp());
        }
        title_card()?;
        cmd.env_remove("DEMO_RESTART_AFTER")
            .env("DEMO_SHOW_CURSOR", "1")
            .env("DEMO_RESUME_HOLD", "5.4");
        relay(&mut cmd, &pidfile)
    }

    fn terminal(&self, name: &str, flags: &[&str]) -> Result<Terminal> {
        let mut term = Terminal::spawn(
            Command::new(env::current_exe()?)
                .env("TERM", "xterm-256color")
                .arg("pane")
                .arg(&self.root)
                .arg(name)
                .args(flags),
            40,
            118,
        )?;
        term.expect(0, "❯");
        term.output.clear();
        Ok(term)
    }

    fn seed(&self) -> Result<()> {
        let id = self.panes["api"]["sids"]["codex"].as_str().unwrap();
        for (name, line) in [("docs", "agy"), ("api", &format!("codex resume {id}"))] {
            let mut term = self.terminal(name, &["--once"])?;
            type_line(&mut term, line);
            term.drain(1.5);
            let pid: i32 = fs::read_to_string(self.root.join(format!("run/{name}.pid")))?
                .trim()
                .parse()?;
            if pid <= 1 || unsafe { libc::kill(pid, libc::SIGHUP) } < 0 {
                return Err("demo pane already exited".into());
            }
            term.drain(0.5);
        }
        self.reap()?;
        println!("seeded");
        Ok(())
    }

    fn reap(&self) -> Result<()> {
        // Limit cleanup to this world's tools and their direct sleep children.
        let prefixes = ["lib", "bin"].map(|d| format!("{}/{d}/", self.root.display()));
        let output = Command::new("ps")
            .args(["-A", "-o", "pid=,ppid=,args="])
            .output()?;
        if !output.status.success() {
            return Err("could not inspect demo processes".into());
        }
        let table = String::from_utf8_lossy(&output.stdout);
        let mut stand_ins = HashSet::new();
        let mut children = vec![];
        for line in table.lines() {
            let mut fields = line.split_whitespace();
            let Some(pid) = fields.next().and_then(|s| s.parse::<i32>().ok()) else {
                continue;
            };
            let Some(ppid) = fields.next().and_then(|s| s.parse::<i32>().ok()) else {
                continue;
            };
            if pid <= 1 {
                continue;
            }
            if matches!(fields.clone().next(), Some("sleep" | "/bin/sleep")) {
                children.push((pid, ppid));
            }
            if fields
                .take(3)
                .any(|s| prefixes.iter().any(|p| s.starts_with(p)))
            {
                stand_ins.insert(pid);
            }
        }
        for (pid, ppid) in children {
            if stand_ins.contains(&ppid) {
                stand_ins.insert(pid);
            }
        }
        for pid in stand_ins {
            unsafe {
                libc::kill(pid, libc::SIGTERM);
            }
        }
        Ok(())
    }

    fn capture(&self) -> Result<()> {
        let mut term = self.terminal("webapp", &["--restart-after", "2"])?;
        type_line(&mut term, "claude");
        term.expect(0, "Before Rex restarted");
        term.drain(1.5);
        show("after the restart: banner + prefilled line", &mut term);
        term.send("\x03");
        term.drain(0.5);
        type_line(&mut term, "rxr");
        term.drain(2.);
        show("rxr", &mut term);
        term.send("\r");
        term.expect(0, "↻ resumed");
        term.drain(5.7);
        show("Enter on the prefilled line", &mut term);
        type_line(&mut term, "rxr -a");
        term.drain(3.);
        show("rxr -a", &mut term);
        term.send("\x15exit\r");
        term.drain(1.);
        drop(term);
        self.reap()
    }
}

fn type_line(term: &mut Terminal, line: &str) {
    for ch in line.chars() {
        term.send(&ch.to_string());
        pause(0.03);
    }
    term.send("\r");
}

fn show(title: &str, term: &mut Terminal) {
    let escapes = Regex::new(r"\x1b\][^\x07]*\x07|\x1b\[[0-9;?]*[A-Za-z]|\x1b[=>]").unwrap();
    let data = String::from_utf8_lossy(&term.output);
    let text = escapes.replace_all(&data, "").replace("\r\n", "\n");
    println!("===== {title} =====");
    for line in text.lines() {
        let mut buf = vec![];
        let mut cursor: usize = 0;
        for ch in line.chars() {
            match ch {
                '\r' => cursor = 0,
                '\x08' => cursor = cursor.saturating_sub(1),
                c if c >= ' ' => {
                    if cursor == buf.len() {
                        buf.push(c);
                    } else {
                        buf[cursor] = c;
                    }
                    cursor += 1;
                }
                _ => {}
            }
        }
        println!("{}", buf.into_iter().collect::<String>().trim_end());
    }
    term.output.clear();
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args().collect();
    if Path::new(&args[0]).file_name().is_some_and(|s| s == "rex") {
        return rex(Path::new(&env::var("DEMO_WORLD")?), &args[1..]);
    }
    match &args[1..]{
 [cmd] if cmd=="clock"=>{let now=SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs()%86400;let offset=(86400+9*3600+41*60-now)%86400;
 println!("DEMO-{:02}:{:02}:{:02}",offset/3600,offset/60%60,offset%60);Ok(())}
 [cmd,base] if cmd=="keycap"=>keycap::render(base),
 [cmd,root] if cmd=="init"=>World::init(root),
 [cmd,root] if cmd=="seed"=>World::load(root)?.seed(),
 [cmd,root] if cmd=="reap"=>World::load(root)?.reap(),
 [cmd,root] if cmd=="capture"=>World::load(root)?.capture(),
 [cmd,_,_,..] if cmd=="pane"=>detach(&args[2..]),
 [cmd,root,name,flags @ ..] if cmd=="attached"=>World::load(root)?.pane(name,flags),
 _=>Err("usage: demo init|seed|capture|reap ROOT | pane ROOT NAME [--once] [--restart-after SECONDS] | keycap BASE | clock".into())
 }
}
