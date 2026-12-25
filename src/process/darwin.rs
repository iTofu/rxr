//! What ps and lsof report, read from the kernel. macOS refuses to start ps, a
//! setuid program, inside any sandbox, so an agent's hook there cannot use it.

use std::collections::HashSet;
use std::ffi::{CStr, OsStr};
use std::fs;
use std::mem::{size_of, MaybeUninit};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;

// From <sys/proc_info.h> and <sys/proc.h>. The libc crate does not have these.
const PROC_UID_ONLY: u32 = 4;
const PROX_FDTYPE_VNODE: u32 = 1;
const PROC_PIDFDVNODEINFO: i32 = 1;
const SZOMB: u32 = 5;
const NODEV: u32 = u32::MAX;
const FWRITE: u32 = 2;

#[repr(C)]
struct FileInfo {
    openflags: u32,
    status: u32,
    offset: i64,
    kind: i32,
    guardflags: u32,
}

#[repr(C)]
struct VnodeFd {
    file: FileInfo,
    vnode: libc::vnode_info,
}

// SAFETY: T must be the plain C struct the kernel writes for this flavor.
unsafe fn pid_info<T>(pid: i32, flavor: i32) -> Option<T> {
    let mut info = MaybeUninit::<T>::uninit();
    let size = size_of::<T>() as i32;
    let written = libc::proc_pidinfo(pid, flavor, 0, info.as_mut_ptr().cast(), size);
    (written == size).then(|| info.assume_init())
}

// Unlike the full record, the short one is also available for root's processes.
fn short(pid: i32) -> Option<libc::proc_bsdshortinfo> {
    let info: libc::proc_bsdshortinfo = unsafe { pid_info(pid, libc::PROC_PIDT_SHORTBSDINFO) }?;
    (info.pbsi_status != SZOMB).then_some(info)
}

fn text(chars: &[libc::c_char]) -> String {
    let bytes: Vec<_> = chars
        .iter()
        .map(|c| *c as u8)
        .take_while(|b| *b != 0)
        .collect();
    String::from_utf8_lossy(&bytes).into_owned()
}

// The buffer holds argc, the executable's path, NUL padding, then the arguments.
fn split_arguments(data: &[u8]) -> Option<Vec<String>> {
    let (count, rest) = data.split_first_chunk::<4>()?;
    let count = usize::try_from(i32::from_ne_bytes(*count)).ok()?;
    let rest = &rest[rest.iter().position(|b| *b == 0)?..];
    let rest = &rest[rest.iter().position(|b| *b != 0)?..];
    let words = rest.split(|b| *b == 0).take(count);
    // Keep a row on one line and a word in one piece, as ps does with its escapes.
    Some(
        words
            .map(|word| String::from_utf8_lossy(word).replace(char::is_control, "?"))
            .collect(),
    )
}

fn arguments(pid: i32) -> Option<Vec<String>> {
    // kern.argmax. The pages a process does not need are never touched.
    let mut data = vec![0u8; 1 << 20];
    let mut size = data.len();
    let mut name = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid];
    let status = unsafe {
        libc::sysctl(
            name.as_mut_ptr(),
            name.len() as u32,
            data.as_mut_ptr().cast(),
            &mut size,
            std::ptr::null_mut(),
            0,
        )
    };
    if status != 0 {
        return None;
    }
    split_arguments(&data[..size]).filter(|words| !words.is_empty())
}

fn terminal(device: u32) -> String {
    if device == NODEV {
        return "??".into();
    }
    let name = unsafe { libc::devname(device as libc::dev_t, libc::S_IFCHR) };
    if name.is_null() {
        return "??".into();
    }
    let name = unsafe { CStr::from_ptr(name) };
    name.to_string_lossy().into_owned()
}

fn started(seconds: u64) -> Option<String> {
    let seconds = libc::time_t::try_from(seconds).ok()?;
    let mut time = MaybeUninit::<libc::tm>::uninit();
    let mut out = [0u8; 64];
    let length = unsafe {
        if libc::gmtime_r(&seconds, time.as_mut_ptr()).is_null() {
            return None;
        }
        // rxr-core never calls setlocale, so the names are English.
        libc::strftime(
            out.as_mut_ptr().cast(),
            out.len(),
            c"%a %b %e %H:%M:%S %Y".as_ptr(),
            time.as_ptr(),
        )
    };
    Some(String::from_utf8_lossy(&out[..length]).into_owned())
}

fn cell(pid: i32, column: &str) -> Option<String> {
    let full = || unsafe { pid_info::<libc::proc_bsdinfo>(pid, libc::PROC_PIDTBSDINFO) };
    match column {
        "pid=" => Some(pid.to_string()),
        "ppid=" => Some(short(pid)?.pbsi_ppid.to_string()),
        "tty=" => Some(terminal(full().map_or(NODEV, |info| info.e_tdev))),
        "lstart=" => started(full()?.pbi_start_tvsec),
        "comm=" => match arguments(pid) {
            Some(words) => words.into_iter().next(),
            None => Some(text(&short(pid)?.pbsi_comm)),
        },
        "args=" => match arguments(pid) {
            Some(words) => Some(words.join(" ")),
            None => Some(format!("({})", text(&short(pid)?.pbsi_comm))),
        },
        _ => None,
    }
}

/// The lines of `TZ=UTC ps -o <columns> -p <pids>`.
pub fn ps(pids: &[i32], columns: &str) -> String {
    let mut table = String::new();
    for &pid in pids.iter().filter(|pid| short(**pid).is_some()) {
        let cells: Option<Vec<_>> = columns.split(',').map(|name| cell(pid, name)).collect();
        // The process may exit between two questions.
        if let Some(cells) = cells {
            table.push_str(&cells.join(" "));
            table.push('\n');
        }
    }
    table
}

/// This user's processes whose executable name starts with `prefix`, like `lsof -c`.
pub fn named(prefix: &str) -> Vec<i32> {
    let user = unsafe { libc::geteuid() };
    let list = |pids: &mut [i32]| unsafe {
        let bytes = size_of_val(pids) as i32;
        let buffer = if pids.is_empty() {
            std::ptr::null_mut()
        } else {
            pids.as_mut_ptr().cast()
        };
        let written = libc::proc_listpids(PROC_UID_ONLY, user, buffer, bytes);
        usize::try_from(written).unwrap_or(0) / size_of::<i32>()
    };
    // The size the kernel asks for already has room for new processes.
    let mut pids = vec![0; list(&mut [])];
    let count = if pids.is_empty() { 0 } else { list(&mut pids) };
    pids.truncate(count);
    pids.retain(|&pid| {
        pid > 0 && short(pid).is_some_and(|info| text(&info.pbsi_comm).starts_with(prefix))
    });
    pids
}

pub fn cwd(pid: i32) -> Option<PathBuf> {
    let info: libc::proc_vnodepathinfo = unsafe { pid_info(pid, libc::PROC_PIDVNODEPATHINFO) }?;
    let bytes: Vec<_> = info
        .pvi_cdir
        .vip_path
        .as_flattened()
        .iter()
        .map(|c| *c as u8)
        .take_while(|b| *b != 0)
        .collect();
    (!bytes.is_empty()).then(|| PathBuf::from(OsStr::from_bytes(&bytes)))
}

fn descriptors(pid: i32) -> Vec<libc::proc_fdinfo> {
    let size = size_of::<libc::proc_fdinfo>();
    let list = |buffer: *mut libc::c_void, bytes: usize| {
        let written =
            unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDLISTFDS, 0, buffer, bytes as i32) };
        usize::try_from(written).unwrap_or(0) / size
    };
    // Leave room for files opened between the two calls.
    let room = list(std::ptr::null_mut(), 0) + 32;
    let mut found = Vec::<libc::proc_fdinfo>::with_capacity(room);
    let count = list(found.as_mut_ptr().cast(), room * size).min(room);
    // SAFETY: the kernel initialized this many entries.
    unsafe { found.set_len(count) };
    found
}

/// Processes named `program…` that have one of the files open.
pub fn holders(program: &str, paths: &[&PathBuf], writers_only: bool) -> HashSet<i32> {
    let files: HashSet<_> = paths
        .iter()
        .filter_map(|path| fs::metadata(path).ok())
        .map(|info| (info.dev() as u32, info.ino()))
        .collect();
    let holds = |pid: i32, fd: i32| {
        let mut info = MaybeUninit::<VnodeFd>::uninit();
        let size = size_of::<VnodeFd>() as i32;
        let written = unsafe {
            libc::proc_pidfdinfo(pid, fd, PROC_PIDFDVNODEINFO, info.as_mut_ptr().cast(), size)
        };
        if written != size {
            return false;
        }
        let info = unsafe { info.assume_init() };
        let stat = &info.vnode.vi_stat;
        files.contains(&(stat.vst_dev, stat.vst_ino))
            && (!writers_only || info.file.openflags & FWRITE != 0)
    };
    named(program)
        .into_iter()
        .filter(|&pid| {
            descriptors(pid)
                .iter()
                .any(|fd| fd.proc_fdtype == PROX_FDTYPE_VNODE && holds(pid, fd.proc_fd))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::File;
    use std::process::{Command, Stdio};

    #[test]
    fn matches_ps_for_this_process_and_its_ancestors() {
        let me = std::process::id() as i32;
        let parent = short(me).unwrap().pbsi_ppid as i32;
        for pid in [me, parent, 1] {
            for columns in ["ppid=", "tty=", "lstart=", "comm="] {
                // Of root's processes only the parent and the short name are public.
                if pid == 1 && columns != "ppid=" {
                    continue;
                }
                let out = Command::new("/bin/ps")
                    .env("TZ", "UTC")
                    .env("LC_ALL", "C")
                    .args(["-o", columns, "-p", &pid.to_string()])
                    .output();
                // ps cannot start when the tests themselves run in a sandbox.
                let Ok(out) = out else { return };
                let expected = String::from_utf8(out.stdout).unwrap();
                assert_eq!(
                    ps(&[pid], columns).trim(),
                    expected.trim(),
                    "{pid} {columns}"
                );
            }
        }
        assert_eq!(ps(&[me], "pid=").trim(), me.to_string());
        assert_eq!(ps(&[4_000_000], "pid=,comm="), "");
    }

    #[test]
    fn arguments_stay_on_one_line() {
        let mut data = 3i32.to_ne_bytes().to_vec();
        data.extend_from_slice(b"/opt/bin/codex\0\0\0\0codex\0two\nlines\0\0HOME=/private\0");
        assert_eq!(split_arguments(&data).unwrap(), ["codex", "two?lines", ""]);
        assert!(split_arguments(b"\x01\0").is_none());
        assert!(split_arguments(&1i32.to_ne_bytes()).is_none());
    }

    #[test]
    fn finds_open_files_by_mode_and_directory() {
        let dir = tempfile::Builder::new()
            .prefix("rxr 目录 [test]")
            .tempdir()
            .unwrap();
        let root = dir.path().canonicalize().unwrap();
        let [read, written, idle] = ["read", "written", "idle"].map(|name| root.join(name));
        for path in [&read, &written, &idle] {
            File::create(path).unwrap();
        }
        let mut child = Command::new("/bin/sleep")
            .arg("15")
            .current_dir(&root)
            .stdin(File::open(&read).unwrap())
            .stdout(File::create(&written).unwrap())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let pid = child.id() as i32;
        assert!(named("slee").contains(&pid));
        assert!(!named("sleepy").contains(&pid));
        assert_eq!(cwd(pid), Some(root));
        let only = HashSet::from([pid]);
        assert_eq!(holders("sleep", &[&read], false), only);
        assert_eq!(holders("sleep", &[&read], true), HashSet::new());
        assert_eq!(holders("sleep", &[&written], true), only);
        assert_eq!(holders("sleep", &[&idle], false), HashSet::new());
        assert_eq!(holders("codex", &[&read], false), HashSet::new());
        child.kill().unwrap();
        // An unreaped child is a zombie, which ps calls <defunct>.
        assert_eq!(unsafe { libc::kill(pid, 0) }, 0);
        while short(pid).is_some() {
            std::thread::yield_now();
        }
        assert_eq!(ps(&[pid], "pid=,comm="), "");
        child.wait().unwrap();
    }
}
