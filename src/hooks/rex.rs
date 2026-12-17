//! Rex reports are evidence. Events only wake the matcher for a fresh read.

use super::truthy;
use crate::pending::Candidate;
use crate::process::{alive, run};
use crate::storage::valid_uuid;
use serde_json::Value;
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::os::unix::process::CommandExt;
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const OPTIONS: [&str; 3] = ["--autostart=false", "--timeout", "3s"];
const EVENT: &[u8] = b"program_resume_changed";

fn records(block: &str, method: &str) -> Option<Value> {
    let mut args = OPTIONS.to_vec();
    args.extend(["block", "call", "-s", block, "-b", block, method]);
    let out = run("rex", &args, Duration::from_secs(1)).ok()?;
    if !out.status.success() {
        return None;
    }
    serde_json::from_slice(&out.stdout).ok()
}

fn owned_by(item: &Value, pid: i32) -> bool {
    item["owner"]["pid"] == pid && item["owner"]["name"] == "codex"
}

fn reported_id(item: &Value, pid: i32) -> Option<&str> {
    if !owned_by(item, pid)
        || item["chosen"] != true
        || item["program"] != "codex"
        || truthy(&item["source"])
    {
        return None;
    }
    // Extract the UUID only. Rex commands may contain unrelated private arguments.
    let command = item["command"].as_array()?;
    let [program, verb, sid, ..] = command.as_slice() else {
        return None;
    };
    if program.as_str()?.rsplit('/').next()? != "codex" || verb != "resume" {
        return None;
    }
    sid.as_str().filter(|s| valid_uuid(s))
}

pub(super) fn report(candidate: &Candidate) -> Option<String> {
    let data = records(&candidate.block, "program_resume_records")?;
    data["records"]
        .as_array()?
        .iter()
        .find_map(|item| reported_id(item, candidate.pid))
        .map(str::to_owned)
}

pub(super) fn busy(candidate: &Candidate) -> bool {
    if !alive(candidate.pid) {
        return false;
    }
    let Some(data) = records(&candidate.block, "program_status") else {
        return false;
    };
    data["records"].as_array().is_some_and(|items| {
        items.iter().any(|item| {
            owned_by(item, candidate.pid)
                && item["app"] == "codex"
                && matches!(item["state"].as_str(), Some("working" | "blocked"))
        })
    })
}

struct Listener {
    child: Child,
    tail: Vec<u8>,
}

impl Listener {
    fn open(block: &str) -> io::Result<Self> {
        Self::spawn(
            Command::new("rex")
                .args(OPTIONS)
                .args(["events", "-s", block, "--json"]),
        )
    }

    fn spawn(command: &mut Command) -> io::Result<Self> {
        let child = command
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .process_group(0)
            .spawn()?;
        Ok(Self {
            child,
            tail: Vec::new(),
        })
    }

    fn read_event(&mut self, pipe: &mut libc::pollfd) -> bool {
        if pipe.revents == 0 {
            return false;
        }
        let mut buf = [0; 16_384];
        let stdout = self.child.stdout.as_mut().expect("piped stdout");
        match stdout.read(&mut buf) {
            Err(err) if err.kind() == io::ErrorKind::Interrupted => return false,
            Ok(0) | Err(_) => {
                pipe.fd = -1;
                return false;
            }
            Ok(n) => self.tail.extend_from_slice(&buf[..n]),
        }
        if self.tail.windows(EVENT.len()).any(|w| w == EVENT) {
            return true;
        }
        // A marker may straddle two reads.
        self.tail
            .drain(..self.tail.len().saturating_sub(EVENT.len() - 1));
        false
    }
}

impl Drop for Listener {
    fn drop(&mut self) {
        // Each listener leads its own group. Reap only after stopping the stream.
        unsafe { libc::killpg(self.child.id() as i32, libc::SIGKILL) };
        let _ = self.child.wait();
    }
}

pub(super) fn wait(blocks: &[&str], delay: Duration) {
    let deadline = Instant::now() + delay;
    let listeners = blocks
        .iter()
        .filter_map(|b| Listener::open(b).ok())
        .collect();
    wait_on(listeners, deadline);
}

fn wait_on(mut listeners: Vec<Listener>, deadline: Instant) {
    let mut pipes: Vec<_> = listeners
        .iter()
        .map(|stream| libc::pollfd {
            fd: stream
                .child
                .stdout
                .as_ref()
                .expect("piped stdout")
                .as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        })
        .collect();
    while pipes.iter().any(|p| p.fd >= 0) && Instant::now() < deadline {
        let millis = deadline
            .saturating_duration_since(Instant::now())
            .as_millis()
            .max(1);
        let result = unsafe { libc::poll(pipes.as_mut_ptr(), pipes.len() as _, millis as i32) };
        if result < 0 {
            if io::Error::last_os_error().kind() == io::ErrorKind::Interrupted {
                continue;
            }
            break;
        }
        if listeners
            .iter_mut()
            .zip(&mut pipes)
            .any(|(stream, pipe)| stream.read_event(pipe))
        {
            return;
        }
    }
    drop(listeners);
    thread::sleep(deadline.saturating_duration_since(Instant::now()));
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn split_event_wakes_a_long_wait_and_reaps_all_listeners() {
        let idle = Listener::spawn(Command::new("/bin/sh").args(["-c", "exec sleep 10"])).unwrap();
        let event = Listener::spawn(Command::new("/bin/sh").args([
            "-c",
            "printf program_res; sleep 0.05; printf ume_changed; exec sleep 10",
        ]))
        .unwrap();
        let pids = [idle.child.id(), event.child.id()];
        let start = Instant::now();
        wait_on(vec![idle, event], start + Duration::from_secs(5));
        assert!(start.elapsed() < Duration::from_secs(3));
        for pid in pids {
            let result = unsafe { libc::waitpid(pid as i32, std::ptr::null_mut(), libc::WNOHANG) };
            assert_eq!(result, -1);
            assert_eq!(
                io::Error::last_os_error().raw_os_error(),
                Some(libc::ECHILD)
            );
        }
    }

    #[test]
    fn disconnected_stream_still_observes_the_retry_delay() {
        let closed = Listener::spawn(Command::new("/bin/sh").args(["-c", "exit 1"])).unwrap();
        let deadline = Instant::now() + Duration::from_millis(50);
        wait_on(vec![closed], deadline);
        assert!(Instant::now() >= deadline);
    }

    #[test]
    fn only_chosen_native_resume_of_this_client_identifies_a_session() {
        let sid = "b2000000-0000-4000-8000-000000000002";
        let mut item = json!({
            "owner": {"pid": 602, "name": "codex"}, "program": "codex",
            "command": ["/opt/bin/codex", "resume", sid], "chosen": true
        });
        assert_eq!(reported_id(&item, 602), Some(sid));
        assert_eq!(reported_id(&item, 601), None);
        item["source"] = json!("detected");
        assert_eq!(reported_id(&item, 602), None);
        item["source"] = Value::Null;
        item["command"][1] = json!("exec");
        assert_eq!(reported_id(&item, 602), None);
    }
}
