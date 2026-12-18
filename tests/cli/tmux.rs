//! Real zsh prompts and hooks in a private tmux server. Wait on the same
//! capture used by the assertions, including after the old zsh exits.
use super::*;
const PROMPT: &str = "rxr-test$";
const FAKE: &str = r###"
sid=$1
mkdir -p $HOME/.claude/sessions $HOME/.claude/projects/p
print -r -- '{"sessionId":"'$sid'","pid":'$$',"kind":"interactive","entrypoint":"cli","cwd":"'$PWD'"}' >| $HOME/.claude/sessions/$$.json
: >| $HOME/.claude/projects/p/$sid.jsonl
print -r -- '{"session_id":"'$sid'","cwd":"'$PWD'"}' | %(start)s
print -r -- FAKE-CLAUDE-READY
read -r line
print -r -- '{"session_id":"'$sid'","cwd":"'$PWD'","reason":"prompt_input_exit"}' | %(end)s
rm -f $HOME/.claude/sessions/$$.json
print -r -- FAKE-CLAUDE-DONE
"###;

struct Server {
    sb: Sandbox,
    tmux: PathBuf,
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.command(&["kill-server"]).output();
    }
}

impl Server {
    fn command(&self, args: &[&str]) -> Command {
        let mut cmd = self.sb.command(&self.tmux);
        cmd.env_remove("REX_BLOCK")
            .env("TMUX_TMPDIR", &self.sb.root)
            .args(["-L", "rxr-test", "-f", "/dev/null"])
            .args(args);
        cmd
    }

    fn run(&self, args: &[&str]) -> String {
        self.command(args).ok().out
    }

    fn new(tmux: PathBuf) -> Self {
        let sb = Sandbox::new();
        write(sb.home.join(".zshenv"), "unsetopt GLOBAL_RCS\n");
        write(
            sb.home.join(".zshrc"),
            format!("PS1='{PROMPT} '\nunsetopt beep\nunset HISTFILE\n"),
        );
        mkdir(sb.home.join(".claude"));
        sb.install(&[]).ok();
        let settings = read_json(sb.home.join(".claude/settings.json"));
        let handler = |name: &str| {
            settings["hooks"][name].as_array().unwrap().last().unwrap()["hooks"][0]["command"]
                .as_str()
                .unwrap()
        };
        write(
            sb.root.join("fc.zsh"),
            FAKE.replace("%(start)s", handler("SessionStart"))
                .replace("%(end)s", handler("SessionEnd")),
        );
        symlink("/bin/zsh", sb.bin.join("claude")).unwrap();
        let server = Self { sb, tmux };
        server.run(&[
            "new-session",
            "-d",
            "-s",
            "t",
            "-x",
            "200",
            "-y",
            "50",
            "-n",
            "idle",
            &format!(
                "while kill -0 {} 2>/dev/null; do sleep 1; done; kill $PPID",
                process::id()
            ),
        ]);
        server
    }

    fn screen(&self, name: &str) -> String {
        self.run(&["capture-pane", "-p", "-J", "-t", name])
    }

    fn wait(&self, name: &str, ready: impl Fn(&str) -> bool) -> String {
        let end = Instant::now() + Duration::from_secs(20);
        loop {
            let screen = self.screen(name);
            if ready(&screen) {
                return screen;
            }
            assert!(Instant::now() < end, "timeout in {name}\n{screen}");
            sleep(Duration::from_millis(100));
        }
    }

    fn open(&self, name: &str, block: &str) {
        self.run(&[
            "new-window",
            "-d",
            "-t",
            "t",
            "-n",
            name,
            "-e",
            &format!("REX_BLOCK={block}"),
            "-c",
            self.sb.home.to_str().unwrap(),
            "/usr/bin/env",
            "-u",
            "TMUX",
            "/bin/zsh",
            "-i",
        ]);
        self.wait(&format!("t:{name}"), |s| s.contains(PROMPT));
    }

    fn shell(&self) -> u32 {
        self.run(&["display", "-p", "-t", "t:a", "#{pane_pid}"])
            .trim()
            .parse()
            .unwrap()
    }

    fn close(&self) {
        let shell = self.shell();
        self.run(&["kill-window", "-t", "t:a"]);
        wait_for(|| !alive(shell));
    }

    fn enter(&self, name: &str, line: &str) {
        self.run(&["send-keys", "-t", name, "-l", line]);
        self.run(&["send-keys", "-t", name, "Enter"]);
    }

    fn key(&self, key: &str) {
        self.run(&["send-keys", "-t", "t:a", key]);
    }

    fn clear(&self) {
        self.key("C-c");
        self.wait("t:a", |s| prompt(s) == Some(""));
    }

    fn history(&self, tag: u32) -> usize {
        let file = self.sb.root.join(format!("hist-{tag}.txt"));
        self.enter(
            "t:a",
            &format!(
                " print -rl -- \"${{(@v)history}}\" >| {}; print -r -- HIST-DONE-{tag}",
                file.display()
            ),
        );
        self.wait("t:a", |s| s.contains(&format!("\nHIST-DONE-{tag}")));
        let line = format!("rxr resume {A}");
        read(file).lines().filter(|s| *s == line).count()
    }
}

fn prompt(screen: &str) -> Option<&str> {
    screen
        .lines()
        .rev()
        .find_map(|l| l.strip_prefix(PROMPT))
        .map(str::trim_start)
}

#[test]
fn restart_story() {
    let Some(tmux) = executable("tmux") else {
        return missing_tool("tmux");
    };
    let server = Server::new(tmux);
    let sb = &server.sb;
    let fake = format!("claude -f {}/fc.zsh {A}", sb.root.display());
    let resume = format!("rxr resume {A}");
    let filled = |s: &str| prompt(s) == Some(resume.as_str());
    server.open("a", BLOCK_A);
    let shell = server.shell();
    server.enter("t:a", &fake);
    server.wait("t:a", |s| s.contains("\nFAKE-CLAUDE-READY"));
    let rows = sb.rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][3], "run");
    assert_eq!(rows[0][5..8], ["claude", A, &shell.to_string()]);
    let agent = rows[0][8].parse().unwrap();
    server.open("b", BLOCK_B);
    server.enter("t:b", &format!("rxr resume {}", &A[..8]));
    let screen = server.wait("t:b", |s| s.contains("It is running in:"));
    contains(&screen, "already running");
    contains(&screen, "It is running in: pane aaaaaaaa");
    server.close();
    wait_for(|| !alive(agent));
    for (tag, expected) in [(1, 1), (2, 0)] {
        server.open("a", BLOCK_A);
        let screen = server.wait("t:a", filled);
        contains(&screen, "Before Rex restarted, this pane was running");
        contains(
            &screen,
            "Claude Code  session a1000000  interrupted by restart  (last seen ",
        );
        matches(&screen, &format!(r"\(last seen {TIME}\)"));
        server.clear();
        assert_eq!(server.history(tag), expected);
        if tag == 1 {
            server.close();
        }
    }
    server.enter("t:a", "rxr");
    let screen = server.wait("t:a", filled);
    contains(&screen, "← prefilled");
    matches(&screen, &format!("1  {TIME}  Claude Code  interrupted"));
    server.key("Enter");
    server.wait("t:a", |s| {
        s.contains(&format!("rxr: resuming Claude Code {A}")) && prompt(s) == Some("")
    });
    let rows = sb.rows();
    let mine: Vec<_> = rows.iter().filter(|r| r[5] == "claude").collect();
    assert_eq!(mine.len(), 1);
    assert!(mine[0][12].starts_with("rxr resume "));
    assert_eq!(mine[0][13], "2");
    server.key("C-l");
    server.enter("t:a", "rxr");
    let screen = server.wait("t:a", |s| s.contains("×2") && filled(s));
    contains(&screen, "session a1000000 ×2");
    server.clear();

    for cmd in ["true", "true", "false", "sleep 300"] {
        server.enter("t:a", cmd);
    }
    wait_for(|| sb.rows().iter().filter(|r| r[12] == "sleep 300").count() == 1);
    server.close();
    server.open("a", BLOCK_A);
    let screen = server.wait("t:a", |s| s.contains("sleep 300"));
    contains(&screen, "recent commands in this pane");
    contains(
        &screen,
        "Earlier: Claude Code session a1000000 ×2 (exited); type rxr to see it",
    );
    let body = lines(&screen);
    assert!(body[0].trim_end().ends_with("true ×2"));
    assert!(body[1].trim_end().ends_with("false"));
    contains(body[2], "interrupted by restart");
    sleep(Duration::from_millis(500));
    assert_eq!(prompt(&server.screen("t:a")), Some(""));
    assert_eq!(server.history(3), 0);

    server.enter("t:a", &fake);
    server.wait("t:a", |s| s.contains("\nFAKE-CLAUDE-READY"));
    server.enter("t:a", "exit");
    server.wait("t:a", |s| s.contains("\nFAKE-CLAUDE-DONE"));
    server.close();
    server.open("a", BLOCK_A);
    server.wait("t:a", |s| {
        s.contains("exited normally") && prompt(s) == Some("")
    });
    assert_eq!(server.history(4), 1);
}
