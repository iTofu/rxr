//! Standalone so formula-only CI can check the published archive without
//! building the runtime and bundled SQLite.
use std::error::Error;
use std::fs;
use std::io::Write;
use std::process::{Command, Stdio};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn field<'a>(formula: &'a str, key: &str) -> Result<&'a str> {
    let mut lines = formula.lines().map(str::trim).filter_map(|line| {
        line.strip_prefix(key)
            .filter(|rest| !rest.starts_with(|ch: char| ch.is_ascii_alphanumeric() || ch == '_'))
    });
    let value = lines.next().ok_or_else(|| format!("missing {key}"))?;
    if lines.next().is_some() || !value.starts_with([' ', '\t']) {
        return Err(format!("expected one {key} declaration").into());
    }
    value
        .trim()
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .ok_or_else(|| format!("invalid {key} declaration").into())
}

fn main() -> Result<()> {
    let formula = fs::read_to_string("packaging/homebrew/Formula/rxr.rb")?;
    let tag = field(&formula, "url")?
        .strip_prefix("https://github.com/iTofu/rxr/archive/refs/tags/v")
        .and_then(|s| s.strip_suffix(".tar.gz"))
        .ok_or("invalid source URL")?;
    if tag.split('.').count() != 3
        || tag
            .split('.')
            .any(|part| part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()))
    {
        return Err("invalid release version".into());
    }
    let expected = field(&formula, "sha256")?;
    if expected.len() != 64
        || !expected
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
    {
        return Err("invalid sha256".into());
    }
    let url = format!("https://codeload.github.com/iTofu/rxr/tar.gz/refs/tags/v{tag}");
    let archive = Command::new("curl")
        .args([
            "--disable",
            "--fail",
            "--silent",
            "--show-error",
            "--retry",
            "2",
            "--max-time",
            "45",
            &url,
        ])
        .output()?;
    if !archive.status.success() {
        return Err(String::from_utf8_lossy(&archive.stderr).into_owned().into());
    }
    if archive.stdout.is_empty() {
        return Err("empty source archive".into());
    }
    let mut hash = Command::new("shasum")
        .args(["-a", "256"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let sent = hash.stdin.take().unwrap().write_all(&archive.stdout);
    let result = hash.wait_with_output()?;
    sent?;
    if !result.status.success() {
        return Err("shasum failed".into());
    }
    let output = String::from_utf8(result.stdout)?;
    let actual = output.split_whitespace().next().ok_or("no digest")?;
    if actual != expected {
        return Err(format!("v{tag} SHA-256 mismatch: expected {expected}, got {actual}").into());
    }
    println!("v{tag} SHA-256 verified: {actual}");
    Ok(())
}
