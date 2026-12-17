//! Shell markers are independent of the ten rows retained in pane history.

use crate::storage::valid_block;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

const OPEN_FLAGS: i32 = libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY;

#[derive(Debug, PartialEq)]
pub enum Owner {
    Missing,
    Unknown,
    Live { block: String, generation: String },
}

fn private_file(info: &Metadata) -> bool {
    info.is_file() && info.nlink() == 1 && info.uid() == unsafe { libc::geteuid() }
}

fn same_file(first: &Metadata, second: &Metadata) -> bool {
    first.dev() == second.dev() && first.ino() == second.ino()
}

fn owned(file: &File, pid: i32) -> bool {
    // A read query ignores the publisher's temporary shared lock. Only the
    // shell's whole-file write lock can establish ownership.
    let mut query: libc::flock = unsafe { std::mem::zeroed() };
    query.l_type = libc::F_RDLCK as _;
    query.l_whence = libc::SEEK_SET as _;
    let result = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETLK, &mut query) };
    result == 0
        && query.l_type == libc::F_WRLCK as libc::c_short
        && query.l_start == 0
        && query.l_len == 0
        && query.l_pid == pid
}

fn inspect(mut file: File, path: &Path, pid: i32) -> Option<Owner> {
    let info = file.metadata().ok()?;
    if !private_file(&info) || info.mode() & 0o7777 != 0o600 || info.len() > 4096 {
        return None;
    }
    let mut data = vec![0; info.len() as usize];
    file.read_exact(&mut data).ok()?;
    let block = std::str::from_utf8(&data).ok()?.strip_suffix('\n')?;
    if !valid_block(block) || !owned(&file, pid) {
        return None;
    }
    Some(Owner::Live {
        block: block.to_owned(),
        generation: current_generation(path, &info)?,
    })
}

fn current_generation(path: &Path, info: &Metadata) -> Option<String> {
    let current = fs::symlink_metadata(path).ok()?;
    if !same_file(info, &current)
        || info.ctime() != current.ctime()
        || info.ctime_nsec() != current.ctime_nsec()
    {
        return None;
    }
    let mtime_ns = i128::from(info.mtime()) * 1_000_000_000 + i128::from(info.mtime_nsec());
    Some(format!("{}.{}.{mtime_ns}", info.dev(), info.ino()))
}

pub fn shell_owner(state: &Path, pid: i32) -> Owner {
    if pid <= 0 {
        return Owner::Unknown;
    }
    let path = state.join(format!(".shell-{pid}"));
    match OpenOptions::new()
        .read(true)
        .custom_flags(OPEN_FLAGS)
        .open(&path)
    {
        Ok(file) => inspect(file, &path, pid).unwrap_or(Owner::Unknown),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Owner::Missing,
        Err(_) => Owner::Unknown,
    }
}

fn remove_stale(path: &Path) -> io::Result<()> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .custom_flags(OPEN_FLAGS)
        .open(path)?;
    let info = file.metadata()?;
    if !private_file(&info) {
        return Ok(());
    }
    remove_unlocked(path, &file, &info)
}

fn remove_unlocked(path: &Path, file: &File, info: &Metadata) -> io::Result<()> {
    // Exclude both readers and writers without ever resembling a live shell.
    let mut lock: libc::flock = unsafe { std::mem::zeroed() };
    lock.l_type = libc::F_WRLCK as _;
    lock.l_whence = libc::SEEK_SET as _;
    lock.l_len = 1;
    if unsafe { libc::fcntl(file.as_raw_fd(), libc::F_SETLK, &lock) } == 0
        && same_file(info, &fs::symlink_metadata(path)?)
    {
        fs::remove_file(path)?;
    }
    Ok(())
}

pub fn clean_owners(state: &Path) {
    let Ok(entries) = fs::read_dir(state) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(pid) = name.as_encoded_bytes().strip_prefix(b".shell-") else {
            continue;
        };
        if !pid.is_empty() && pid[0] != b'0' && pid.iter().all(u8::is_ascii_digit) {
            let _ = remove_stale(&entry.path());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::process::{Command, Stdio};

    #[test]
    fn replacement_between_open_and_lock_invalidates_reader_and_collector() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join(".shell-501");
        let old = File::create(&path).unwrap();
        let info = old.metadata().unwrap();
        let replacement = dir.path().join("marker.tmp");
        fs::write(&replacement, b"block:new\n").unwrap();
        fs::rename(replacement, &path).unwrap();

        assert!(current_generation(&path, &info).is_none());
        remove_unlocked(&path, &old, &info).unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"block:new\n");
    }

    #[test]
    fn only_the_named_writer_owns_a_marker_and_gc_waits_for_exit() {
        let dir = tempfile::tempdir().unwrap();
        let mut shell = Command::new("zsh")
            .args([
                "-fc",
                r#"
                zmodload zsh/system || exit 1
                umask 077
                print -r -- block:example > .shell-$$
                zsystem flock -t 0 -f fd .shell-$$ || exit 1
                print ready
                read -r line
            "#,
            ])
            .current_dir(dir.path())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let pid = shell.id() as i32;
        let ready = BufReader::new(shell.stdout.take().unwrap()).lines().next();
        assert_eq!(ready.unwrap().unwrap(), "ready");
        let marker = dir.path().join(format!(".shell-{pid}"));
        let wrong = dir.path().join(".shell-1");
        assert!(
            matches!(shell_owner(dir.path(), pid), Owner::Live { block, .. } if block == "block:example")
        );
        fs::rename(&marker, &wrong).unwrap();
        assert_eq!(shell_owner(dir.path(), 1), Owner::Unknown);
        assert_eq!(shell_owner(dir.path(), pid), Owner::Missing);
        clean_owners(dir.path());
        assert!(wrong.is_file());
        shell.wait().unwrap();
        clean_owners(dir.path());
        assert!(!wrong.exists());
    }
}
