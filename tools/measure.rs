//! Run the workloads used for the v0.3.0 comparison against a native build
//! or the historical Python release. All fixture work stays outside the timer.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::env;
use std::fs::{self, File};
use std::io::{self, Read, Seek, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::path::{Path, PathBuf};
use std::process::{self, Command, ExitStatus};
use std::time::Instant;
use tempfile::{tempfile, NamedTempFile};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const REPO: &str = env!("CARGO_MANIFEST_DIR");
const BASE: &str = "bc373e10856f7e3e95776e0d29fb03ca00489a20";
const SID: &str = "a1000000-0000-4000-8000-000000000001";
const BLOCK: &str = "block:rxrbench000";
const WARMUPS: usize = 3;
const CASES: [&str; 8] = [
    "version",
    "history",
    "restart",
    "list_20x10",
    "codex_start",
    "resume",
    "unassigned",
    "manual_resume",
];
const USAGE: &str = "usage: measure [--binary PATH | --baseline] [--samples N] --output PATH
Defaults to target/release/rxr-core and 30 samples. --baseline runs Python v0.2.0.";

struct Options {
    binary: Option<PathBuf>,
    output: PathBuf,
    samples: usize,
}

fn options() -> Result<Options> {
    let mut args = env::args_os().skip(1);
    let mut binary = None;
    let mut output = None;
    let mut baseline = false;
    let mut samples = 30usize;
    while let Some(flag) = args.next() {
        match flag.to_str() {
            Some("--help" | "-h") => {
                println!("{USAGE}");
                process::exit(0);
            }
            Some("--baseline") if binary.is_none() => baseline = true,
            Some("--binary") if !baseline => {
                binary = Some(PathBuf::from(args.next().ok_or(USAGE)?))
            }
            Some("--samples") => {
                samples = args.next().ok_or(USAGE)?.to_str().ok_or(USAGE)?.parse()?
            }
            Some("--output") => output = Some(PathBuf::from(args.next().ok_or(USAGE)?)),
            _ => return Err(USAGE.into()),
        }
    }
    if samples == 0 || samples > usize::MAX - WARMUPS {
        return Err(USAGE.into());
    }
    if !baseline && binary.is_none() {
        binary = Some(Path::new(REPO).join("target/release/rxr-core"));
    }
    Ok(Options {
        binary,
        output: output.ok_or(USAGE)?,
        samples,
    })
}

fn capture(cmd: &mut Command) -> Result<String> {
    let output = cmd.output()?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned().into());
    }
    Ok(String::from_utf8(output.stdout)?.trim().into())
}

fn digest(path: &Path) -> Result<String> {
    Ok(format!("{:x}", Sha256::digest(fs::read(path)?)))
}

fn target(root: &Path, binary: Option<&Path>) -> Result<(Command, String, Value)> {
    if let Some(path) = binary {
        let path = path.canonicalize()?;
        return Ok((Command::new(&path), digest(&path)?, Value::Null));
    }
    // Pin the commit before executing code from an old tag.
    let git = |args: &[&str]| {
        let mut cmd = Command::new("git");
        cmd.args(["-C", REPO]).args(args);
        cmd
    };
    if capture(&mut git(&["rev-parse", "v0.2.0^{commit}"]))? != BASE {
        return Err("unexpected v0.2.0 commit".into());
    }
    let src = root.join("src");
    fs::create_dir(&src)?;
    for name in [
        "rxr-core",
        "rxr_pending.py",
        "rxr_agents.py",
        "rxr_owners.py",
    ] {
        let blob = git(&["show", &format!("{BASE}:src/{name}")]).output()?;
        if !blob.status.success() {
            return Err(format!("cannot extract {name}").into());
        }
        fs::write(src.join(name), blob.stdout)?;
    }
    let python = env::var_os("RXR_BASELINE_PYTHON").unwrap_or_else(|| "/usr/bin/python3".into());
    let version = capture(Command::new(&python).args(["-IB", "--version"]))?;
    let mut cmd = Command::new(python);
    cmd.arg("-IB").arg(src.join("rxr-core"));
    Ok((
        cmd,
        BASE.into(),
        json!(version.trim_start_matches("Python ")),
    ))
}

struct Fixture {
    root: PathBuf,
    state: PathBuf,
    pane: PathBuf,
    pending: PathBuf,
}

impl Fixture {
    fn new(root: PathBuf, cmd: &mut Command) -> Result<Self> {
        let bin = root.join("bin");
        fs::create_dir(&bin)?;
        let pid = process::id();
        let ps = format!(
            r#"case "$2" in
    ppid=,comm=)
        case "$4" in
            {pid}) echo '4000000 /bin/codex' ;;
            4000000) echo '1 /bin/zsh' ;;
        esac ;;
    args=)
        case "$4" in
            4000000) echo '/bin/zsh' ;;
            *) echo '/bin/codex' ;;
        esac ;;
    pid=,tty=,args=) echo '{pid} ttys000 codex' ;;
    pid=,tty=,lstart=) echo '{pid} ttys000 Fri Dec 18 00:00:00 2026' ;;
esac"#
        );
        for (tool, body) in [
            ("ps", ps.as_str()),
            ("rex", r#"echo '{"sessions":[],"records":[]}'"#),
            ("lsof", "exit 1"),
        ] {
            let path = bin.join(tool);
            fs::write(&path, format!("#!/bin/sh\n{body}\n"))?;
            fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
        }
        let state = root.join("state/rxr");
        let pending = state.join(".pending");
        fs::create_dir_all(&pending)?;
        fs::set_permissions(&pending, fs::Permissions::from_mode(0o700))?;
        cmd.current_dir(&root)
            .env_clear()
            .env("HOME", &root)
            .env("XDG_STATE_HOME", root.join("state"))
            .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
            .env("REX_BLOCK", BLOCK)
            .env("RXR_SPID", "4000000")
            // Use the stand-ins for ps and lsof on macOS too.
            .env("RXR_PROCESS_TOOLS", "1")
            .env("TMPDIR", &root)
            .env("LANG", "en_US.UTF-8")
            .env("TZ", "UTC")
            .env("NO_COLOR", "1")
            .env("SHELL", "/bin/zsh");
        let pane = state.join(&BLOCK[6..]);
        Ok(Self {
            root,
            state,
            pane,
            pending,
        })
    }

    fn line(&self, index: u32, kind: &str, id: &str, command: &str, status: &str) -> String {
        let time = 1_700_000_000 + index;
        let cwd = self.root.display();
        format!(
            "4000000.{index}\t{time}\t1700001000\t{status}\t-\t{kind}\t{id}\t4000000\t-\t{cwd}\t-\t-\t{command}\t1\n"
        )
    }

    fn prepare(&self, case: &str, cmd: &mut Command) -> Result<String> {
        for file in fs::read_dir(&self.state)? {
            let file = file?;
            if file.file_name().to_string_lossy().starts_with("rxrbench") {
                fs::remove_file(file.path())?;
            }
        }
        for file in fs::read_dir(&self.pending)? {
            let file = file?;
            if file.path().extension().is_some_and(|e| e == "json") {
                fs::remove_file(file.path())?;
            }
        }
        let claim = self.line(100, "cmd", "-", &format!("rxr resume {SID}"), "run");
        match case {
            "version" => {
                cmd.arg("--version");
            }
            "unassigned" | "manual_resume" => {
                let candidate = json!({
                    "block": BLOCK, "shell": 4000000, "pid": 4000001,
                    "process": "gone", "generation": "", "snapshot": "0".repeat(64)
                });
                let path = self.pending.join(format!("1700000000000000000-{SID}.json"));
                fs::write(
                    path,
                    json!({"cwd":self.root,"candidates":[candidate]}).to_string(),
                )?;
                if case == "manual_resume" {
                    fs::write(&self.pane, claim)?;
                    cmd.args(["resume", SID]);
                } else {
                    cmd.args(["ui", "-a"]);
                }
            }
            "codex_start" => {
                fs::write(&self.pane, self.line(10, "cmd", "-", "codex", "run"))?;
                cmd.args(["hook", "codex", "start"]);
                return Ok(json!({"session_id":SID,"cwd":self.root}).to_string());
            }
            _ => {
                let history: String = (0..9)
                    .map(|i| self.line(i, "cmd", "-", &format!("echo {i}"), "exit"))
                    .collect();
                let mut rows =
                    format!("{}{}", history, self.line(10, "codex", SID, "codex", "run"));
                match case {
                    "history" => {
                        cmd.arg("ui");
                    }
                    "restart" => {
                        cmd.arg("boot");
                    }
                    "resume" => {
                        rows += &claim;
                        cmd.args(["resume", SID]);
                    }
                    "list_20x10" => {
                        for i in 1..20 {
                            let id = format!("{i:08x}{}", &SID[8..]);
                            let last = self.line(10 + i, "codex", &id, "codex", "run");
                            fs::write(
                                self.state.join(format!("rxrbench{i:03}")),
                                format!("{history}{last}"),
                            )?;
                        }
                        cmd.args(["ui", "-a"]);
                    }
                    _ => unreachable!(),
                }
                fs::write(&self.pane, rows)?;
            }
        }
        Ok(String::new())
    }

    fn verify(&self, case: &str, out: &str, err: &str) -> Result<()> {
        let valid = match case {
            "version" => out.starts_with("rxr "),
            "history" | "restart" => {
                out.contains(&format!("Z\trxr resume {SID}  # codex resume {SID}"))
                    && (case != "restart" || err.contains("interrupted by restart"))
            }
            "list_20x10" => {
                err.matches("Codex").count() >= 20 && err.matches("echo 0").count() == 20
            }
            "unassigned" => err.contains(SID) && out.is_empty(),
            "codex_start" | "resume" | "manual_resume" => {
                let rows = fs::read_to_string(&self.pane)?;
                let fields: Vec<_> = rows
                    .lines()
                    .last()
                    .unwrap_or_default()
                    .split('\t')
                    .collect();
                let mut empty = true;
                for file in fs::read_dir(&self.pending)? {
                    if file?.path().extension().is_some_and(|e| e == "json") {
                        empty = false;
                    }
                }
                let claimed = empty && fields.get(5..7) == Some(&["codex", SID][..]);
                if case == "codex_start" {
                    claimed
                        && fields.get(7..9) == Some(&["4000000", &process::id().to_string()][..])
                } else {
                    claimed
                        && out.trim() == format!("X\t{}\tcodex\tresume\t{SID}", self.root.display())
                }
            }
            _ => unreachable!(),
        };
        if !valid {
            return Err(format!("unexpected {case} output: {out:.150} {err:.180}").into());
        }
        Ok(())
    }
}

fn contents(mut file: File) -> io::Result<String> {
    file.rewind()?;
    let mut text = String::new();
    file.read_to_string(&mut text)?;
    Ok(text)
}

fn micros(t: libc::timeval) -> f64 {
    t.tv_sec as f64 * 1e6 + t.tv_usec as f64
}

fn rounded(n: f64) -> f64 {
    (n * 1000.).round() / 1000.
}

type Sample = [f64; 3];
fn invocation(base: &Command) -> Command {
    let mut cmd = Command::new(base.get_program());
    cmd.args(base.get_args())
        .env_clear()
        .current_dir(base.get_current_dir().unwrap());
    for (key, val) in base.get_envs() {
        if let Some(val) = val {
            cmd.env(key, val);
        }
    }
    cmd
}

fn sample(fixture: &Fixture, base: &Command, case: &str) -> Result<Sample> {
    let mut cmd = invocation(base);
    let data = fixture.prepare(case, &mut cmd)?;
    let (mut input, out, err) = (tempfile()?, tempfile()?, tempfile()?);
    input.write_all(data.as_bytes())?;
    input.rewind()?;
    cmd.stdin(input)
        .stdout(out.try_clone()?)
        .stderr(err.try_clone()?);
    // The alarm belongs to the child and survives exec. A timeout fails this
    // sample without polling or charging a timer thread to the result.
    unsafe {
        cmd.pre_exec(|| {
            libc::alarm(15);
            Ok(())
        });
    }
    let mut usage: libc::rusage = unsafe { std::mem::zeroed() };
    let mut status = 0;
    let start = Instant::now();
    let mut child = cmd.spawn()?;
    loop {
        // wait4 collects this process's counters, not the driver's accumulated total.
        if unsafe { libc::wait4(child.id() as i32, &mut status, 0, &mut usage) } >= 0 {
            break;
        }
        let e = io::Error::last_os_error();
        if e.kind() != io::ErrorKind::Interrupted {
            let _ = child.kill();
            let _ = child.wait();
            return Err(e.into());
        }
    }
    let wall = start.elapsed().as_secs_f64() * 1000.;
    let status = ExitStatus::from_raw(status);
    let stderr = contents(err)?;
    if !status.success() {
        return Err(format!("{case}: {status}: {stderr:.300}").into());
    }
    fixture.verify(case, &contents(out)?, &stderr)?;
    let cpu = (micros(usage.ru_utime) + micros(usage.ru_stime)) / 1000.;
    let rss = usage.ru_maxrss as f64
        / if cfg!(target_os = "macos") {
            1048576.
        } else {
            1024.
        };
    Ok([rounded(wall), rounded(cpu), rounded(rss)])
}

fn summary(rows: &[Sample]) -> Value {
    let sorted = |index: usize| {
        let mut data: Vec<_> = rows.iter().map(|r| r[index]).collect();
        data.sort_by(f64::total_cmp);
        data
    };
    let n = rows.len();
    let median = |data: &[f64]| (data[(n - 1) / 2] + data[n / 2]) / 2.;
    let wall = sorted(0);
    // Nearest rank for the 95th percentile, using a zero-based index.
    let p95 = n - n / 20 - 1;
    json!({
        "wall_ms": median(&wall), "p95_ms": wall[p95],
        "cpu_ms": median(&sorted(1)), "peak_mib": median(&sorted(2))
    })
}

fn main() -> Result<()> {
    let opts = options()?;
    let temp = tempfile::Builder::new().prefix("rxr-measure-").tempdir()?;
    let root = temp.path().canonicalize()?;
    let (mut cmd, identity, python) = target(&root, opts.binary.as_deref())?;
    let fixture = Fixture::new(root, &mut cmd)?;
    let version = capture(invocation(&cmd).arg("--version"))?;
    let mut samples: BTreeMap<_, Vec<Sample>> = CASES.into_iter().map(|c| (c, vec![])).collect();
    for round in 0..opts.samples + WARMUPS {
        for case in CASES {
            let row = sample(&fixture, &cmd, case)?;
            if round >= WARMUPS {
                samples.get_mut(case).unwrap().push(row);
            }
        }
    }

    let summaries: BTreeMap<_, _> = samples
        .iter()
        .map(|(name, rows)| (name, summary(rows)))
        .collect();
    let uname = |arg: &str| capture(Command::new("uname").arg(arg));
    let report = json!({
        "version": version, "identity": identity,
        "os": uname("-s")?, "release": uname("-r")?, "arch": uname("-m")?,
        "python": python, "warmups": WARMUPS,
        "driver_sha256": digest(&env::current_exe()?)?,
        "columns": ["wall_ms", "cpu_ms", "peak_mib"],
        "samples": samples, "summary": summaries
    });
    let parent = opts
        .output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut file = NamedTempFile::new_in(parent)?;
    serde_json::to_writer_pretty(&mut file, &report)?;
    writeln!(file)?;
    file.persist(opts.output)?;
    println!(
        "{version} {} {}",
        opts.samples,
        serde_json::to_string_pretty(&summaries)?
    );
    Ok(())
}
