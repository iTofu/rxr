//! Shell startup line, shared JSON configs, and rxr-owned agent files.
use super::files::read_text;
use super::{say, t, tilde, Action, Installer};
use crate::agents::{agy_dir, claude_dir, codex_home};
use crate::process;
use crate::storage::{atomic, home, xdg};
use serde_json::{json, Map, Value};
use std::env;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

const MARK: &str = "  # rxr";
const EVENTS: [(&str, &str); 2] = [("SessionStart", "start"), ("SessionEnd", "end")];
type Object = Map<String, Value>;
type Log = Vec<(Action, String)>;

fn zdotdir() -> PathBuf {
    if let Some(dir) = env::var_os("ZDOTDIR")
        .map(PathBuf::from)
        .filter(|dir| dir.is_absolute())
    {
        return dir;
    }
    // .zshenv may assign ZDOTDIR and may also print its own lines.
    let args = ["-u", "ZDOTDIR", "zsh", "-c", "print -r -- ${ZDOTDIR:-}"];
    if let Ok(out) = process::run("/usr/bin/env", &args, Duration::from_secs(5)) {
        let stdout = String::from_utf8_lossy(&out.stdout);
        if let Some(dir) = stdout
            .trim_end_matches('\n')
            .rsplit('\n')
            .next()
            .filter(|line| line.starts_with('/'))
        {
            return PathBuf::from(dir);
        }
    }
    home()
}

fn quote(path: &Path) -> String {
    let text = path.to_string_lossy();
    if text
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
    {
        return text.into_owned();
    }
    format!("'{}'", text.replace('\'', "'\"'\"'"))
}

// Match the four shell words written by older installers, including quoted
// paths. Never evaluate substitutions or run a command found in a config.
fn handler_id(handler: &Value, key: &str) -> Option<(String, String)> {
    let command = handler.get(key)?.as_str()?;
    let mut chars = command.chars().peekable();
    let mut words = [String::new(), String::new(), String::new(), String::new()];
    for word in &mut words {
        while chars.next_if(|c| " \t\r\n".contains(*c)).is_some() {}
        chars.peek()?;
        let mut quote = None;
        while let Some(ch) = chars.next() {
            match (quote, ch) {
                (None, ' ' | '\t' | '\r' | '\n') => break,
                (None, '\'' | '"') => quote = Some(ch),
                (Some(q), _) if ch == q => quote = None,
                (None, '\\') => word.push(chars.next()?),
                (Some('"'), '\\') => {
                    let escaped = chars.next()?;
                    if !matches!(escaped, '\\' | '"') {
                        word.push('\\');
                    }
                    word.push(escaped);
                }
                _ => word.push(ch),
            }
        }
        if quote.is_some() {
            return None;
        }
    }
    let [exe, hook, agent, event] = words;
    if exe.rsplit('/').next() != Some("rxr-core")
        || hook != "hook"
        || chars.any(|c| !" \t\r\n".contains(c))
    {
        return None;
    }
    Some((agent, event))
}

fn command(code: &Path, agent: &str, name: &str) -> String {
    format!("{} hook {agent} {name}", quote(&code.join("rxr-core")))
}

fn handler(code: &Path, agent: &str, name: &str) -> Value {
    let timeout = if (agent, name) == ("codex", "end") {
        3
    } else {
        5
    };
    json!({"type": "command", "command": command(code, agent, name), "timeout": timeout})
}

// Replace the first matching entry in place and drop duplicates. Codex keys
// trust by position, and opencode loads plugins in list order.
fn keep_first(item: &mut Value, want: &Value, found: &mut Option<Action>) -> bool {
    if found.is_some() {
        *found = Some(Action::Update);
        return false;
    }
    *found = Some(if item == want {
        Action::Present
    } else {
        *item = want.clone();
        Action::Update
    });
    true
}

fn edit_groups(groups: &mut Vec<Value>, mut keep: impl FnMut(&mut Value) -> bool) {
    groups.retain_mut(|group| {
        let Some(handlers) = group.get_mut("hooks").and_then(Value::as_array_mut) else {
            return true;
        };
        let was_empty = handlers.is_empty();
        handlers.retain_mut(&mut keep);
        was_empty || !handlers.is_empty()
    });
}

fn add_hooks(root: &mut Object, code: &Path, agent: &str) -> Result<Log, String> {
    let hooks = root
        .entry("hooks")
        .or_insert_with(|| json!({}))
        .as_object_mut()
        .ok_or("hooks")?;
    let mut log = Vec::new();
    for (event, name) in EVENTS {
        let key = format!("hooks.{event}");
        let groups = hooks
            .entry(event)
            .or_insert_with(|| json!([]))
            .as_array_mut()
            .ok_or_else(|| key.clone())?;
        let want = handler(code, agent, name);
        let mut action = None;
        edit_groups(groups, |h| match handler_id(h, "command") {
            Some((a, e)) if a == agent && e == name => keep_first(h, &want, &mut action),
            _ => true,
        });
        let action = action.unwrap_or_else(|| {
            groups.push(json!({"hooks": [want]}));
            Action::Add
        });
        log.push((action, key));
    }
    Ok(log)
}

fn remove_hooks(root: &mut Object) -> Log {
    let mut log = Vec::new();
    let Some(hooks) = root.get_mut("hooks").and_then(Value::as_object_mut) else {
        return log;
    };
    hooks.retain(|event, value| {
        let Some(groups) = value.as_array_mut() else {
            return true;
        };
        let mut changed = false;
        edit_groups(groups, |handler| {
            let ours = handler_id(handler, "command").is_some();
            changed |= ours;
            !ours
        });
        if changed {
            log.push((Action::Remove, format!("hooks.{event}")));
        }
        !changed || !groups.is_empty()
    });
    if !log.is_empty() && hooks.is_empty() {
        root.shift_remove("hooks");
    }
    log
}

fn agy(root: &mut Object, code: &Path, removing: bool) -> Log {
    let action = if removing {
        if root.shift_remove("rxr").is_none() {
            return vec![];
        }
        Action::Remove
    } else {
        let start = handler(code, "agy", "start");
        let want = json!({"SessionStart": [start], "PreInvocation": [start]});
        match root.insert("rxr".into(), want) {
            None => Action::Add,
            Some(old) if old == root["rxr"] => Action::Present,
            _ => Action::Update,
        }
    };
    vec![(action, "rxr".into())]
}

fn copilot(code: &Path) -> String {
    let mut hooks = Object::new();
    for (event, name) in EVENTS {
        hooks.insert(
            event.into(),
            json!([{
                "type": "command", "bash": command(code, "copilot", name), "timeoutSec": 5
            }]),
        );
    }
    serde_json::to_string_pretty(&json!({"version": 1, "hooks": hooks})).unwrap() + "\n"
}

fn copilot_mine(raw: &str) -> bool {
    let Ok(config) = serde_json::from_str::<Value>(raw) else {
        return false;
    };
    let Some(hooks) = config.get("hooks").and_then(Value::as_object) else {
        return false;
    };
    let mut any = false;
    for event in hooks.values() {
        let Some(handlers) = event.as_array() else {
            return false;
        };
        if handlers.iter().any(|h| handler_id(h, "bash").is_none()) {
            return false;
        }
        any |= !handlers.is_empty();
    }
    any
}

fn pi_dir() -> PathBuf {
    let dir = env::var_os("PI_CODING_AGENT_DIR")
        .map(PathBuf::from)
        .unwrap_or_default();
    if dir.is_absolute() {
        return dir;
    }
    if let Ok(rest) = dir.strip_prefix("~") {
        return home().join(rest);
    }
    home().join(".pi/agent")
}

fn opencode_dir() -> PathBuf {
    env::var_os("OPENCODE_CONFIG_DIR")
        .map(PathBuf::from)
        .filter(|dir| dir.is_absolute())
        .unwrap_or_else(|| xdg("XDG_CONFIG_HOME", ".config").join("opencode"))
}

fn our_plugin(item: &Value) -> bool {
    let spec = item.get(0).unwrap_or(item);
    spec.as_str().and_then(|s| s.rsplit('/').next()) == Some("rxr-opencode.ts")
}

fn opencode(
    root: &mut Object,
    code: &Path,
    removing: bool,
    created_key: bool,
) -> Result<Log, String> {
    let action = if removing {
        let Some(plugins) = root.get_mut("plugin").and_then(Value::as_array_mut) else {
            return Ok(vec![]);
        };
        let before = plugins.len();
        plugins.retain(|item| !our_plugin(item));
        if plugins.len() == before {
            return Ok(vec![]);
        }
        if plugins.is_empty() && created_key {
            root.shift_remove("plugin");
        }
        Action::Remove
    } else {
        let plugins = root
            .entry("plugin")
            .or_insert_with(|| json!([]))
            .as_array_mut()
            .ok_or("plugin")?;
        let want = Value::String(code.join("rxr-opencode.ts").to_string_lossy().into_owned());
        let mut action = None;
        plugins.retain_mut(|item| !our_plugin(item) || keep_first(item, &want, &mut action));
        action.unwrap_or_else(|| {
            plugins.push(want);
            Action::Add
        })
    };
    Ok(vec![(action, "plugin".into())])
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Target {
    Codex,
    Agy,
    Claude,
    Copilot,
    Pi,
    Opencode,
    Tui,
}

impl Target {
    fn agent(self) -> &'static str {
        match self {
            Self::Codex => "codex",
            Self::Agy => "agy",
            Self::Claude => "claude",
            Self::Copilot => "copilot",
            Self::Pi => "pi",
            Self::Opencode | Self::Tui => "opencode",
        }
    }

    fn path(self, dir: &Path, removing: bool) -> Option<PathBuf> {
        let name = match self {
            Self::Codex => "hooks.json",
            Self::Agy => return Some(home().join(".gemini/config/hooks.json")),
            Self::Claude => "settings.json",
            Self::Copilot => "hooks/rxr.json",
            Self::Pi => "extensions/rxr.ts",
            Self::Opencode => "plugins/rxr/tui.ts",
            Self::Tui => {
                if !removing && !dir.is_dir() {
                    return None;
                }
                if dir.join("tui.json").symlink_metadata().is_ok() {
                    "tui.json"
                } else if dir.join("tui.jsonc").is_file() {
                    "tui.jsonc"
                } else if !removing && dir.join("cli.json").symlink_metadata().is_ok() {
                    // A pure 2.x install discovers plugins/rxr/tui.ts automatically.
                    return None;
                } else {
                    "tui.json"
                }
            }
        };
        Some(dir.join(name))
    }
}

impl Installer {
    pub(super) fn zshrc(&mut self) {
        for dir in self.manifest.targets("zsh", zdotdir(), self.removing) {
            let path = dir.join(".zshrc");
            self.guard(&path, |ctx| ctx.edit_zshrc(&path, &dir));
        }
    }

    fn edit_zshrc(&mut self, path: &Path, dir: &Path) -> io::Result<()> {
        let raw = read_text(path)?.unwrap_or_default();
        let script = quote(&self.code.join("rxr.zsh"));
        let want = format!(
            "[[ -o interactive && -n ${{REX_BLOCK-}} && -r {script} ]] && source {script}{MARK}"
        );
        let (ours, keep): (Vec<_>, Vec<_>) = raw
            .split('\n')
            .partition(|line| line.ends_with(MARK) && line.contains("rxr.zsh"));
        let mut text = keep.join("\n");
        let action = if self.removing {
            if ours.is_empty() {
                self.report(path, Action::Absent, "rxr");
                return Ok(());
            }
            Action::Remove
        } else {
            if ours == [want.as_str()] {
                self.manifest.remember("zsh", dir);
                self.report(path, Action::Present, "rxr");
                return Ok(());
            }
            if !text.is_empty() && !text.ends_with('\n') {
                text.push('\n');
            }
            text.push_str(&want);
            text.push('\n');
            if ours.is_empty() {
                Action::Add
            } else {
                Action::Update
            }
        };
        let deleted = self.put(
            path,
            &text,
            "zshrc",
            0o644,
            self.removing && text.trim().is_empty(),
        )?;
        if !self.removing {
            self.manifest.remember("zsh", dir);
        }
        self.report(path, action, "rxr");
        if deleted {
            self.report(path, Action::Delete, "");
        }
        Ok(())
    }

    /// Returns whether the Codex hooks need the user's approval.
    pub(super) fn configs(&mut self) -> bool {
        let mut codex_changed = false;
        for (target, current) in [
            (Target::Codex, codex_home()),
            (Target::Agy, agy_dir()),
            (Target::Claude, claude_dir()),
            (Target::Copilot, xdg("COPILOT_HOME", ".copilot")),
            (Target::Pi, pi_dir()),
            (Target::Opencode, opencode_dir()),
        ] {
            for dir in self
                .manifest
                .targets(target.agent(), current, self.removing)
            {
                let changed = self.target(target, &dir);
                codex_changed |= changed && target == Target::Codex;
                if target == Target::Opencode {
                    self.target(Target::Tui, &dir);
                }
            }
        }
        codex_changed
    }

    fn target(&mut self, target: Target, dir: &Path) -> bool {
        let Some(path) = target.path(dir, self.removing) else {
            return false;
        };
        if !self.removing && !dir.is_dir() {
            let home = tilde(dir);
            say(
                &path,
                &tr!("skipped: {home} not found", "跳过：没有 {home}"),
                "",
            );
            return false;
        }
        let action = self.guard(&path, |ctx| match target {
            Target::Copilot | Target::Pi | Target::Opencode => ctx.own_file(target, &path),
            _ => ctx.edit_json(target, &path),
        });
        let Some(action) = action.flatten() else {
            return false;
        };
        // agy has no setting for its directory, so uninstall always finds it.
        if !self.removing && target != Target::Agy {
            self.manifest.remember(target.agent(), dir);
        }
        action != Action::Present
    }

    fn own_file(&mut self, target: Target, path: &Path) -> io::Result<Option<Action>> {
        let raw = read_text(path)?;
        if let Some(raw) = &raw {
            let ours = match target {
                Target::Copilot => copilot_mine(raw),
                _ => raw.starts_with("// rxr:"),
            };
            if !ours {
                say(
                    path,
                    t(
                        "skipped: not a file rxr wrote, left untouched",
                        "跳过：不是 rxr 写的文件，没有改动",
                    ),
                    "",
                );
                return Ok(None);
            }
        }
        if self.removing {
            if raw.is_none() {
                self.report(path, Action::Absent, "");
                return Ok(None);
            }
            if !self.dry {
                fs::remove_file(path)?;
                self.manifest.created.remove(path);
            }
            self.report(path, Action::Remove, "");
            return Ok(Some(Action::Remove));
        }
        let want = match target {
            Target::Copilot => copilot(&self.code),
            Target::Pi => self.plugin(include_str!("../rxr-pi.ts"))?,
            Target::Opencode => self.plugin(include_str!("../rxr-opencode.ts"))?,
            _ => unreachable!(),
        };
        let action = match raw {
            None => Action::Add,
            Some(text) if text == want => Action::Present,
            _ => Action::Update,
        };
        if !self.dry && action != Action::Present {
            self.manifest.mkdirs(path.parent().unwrap(), 0o777)?;
            atomic(path, want.as_bytes(), 0o644)?;
            if action == Action::Add {
                self.manifest.created.insert(path.to_owned());
            }
        }
        self.report(path, action, "");
        Ok(Some(action))
    }

    fn skip(&mut self, path: &Path, key: Option<&str>) -> io::Result<Option<Action>> {
        let what = match key {
            None => t(
                "skipped: not valid JSON, left untouched",
                "跳过：不是合法的 JSON，没有改动",
            )
            .into(),
            Some(key) => tr!(
                "skipped: unexpected structure at key {key}, left untouched",
                "跳过：键 {key} 的结构不对，没有改动"
            ),
        };
        say(path, &what, "");
        self.bad.push(path.to_owned());
        Ok(None)
    }

    fn edit_json(&mut self, target: Target, path: &Path) -> io::Result<Option<Action>> {
        let raw = read_text(path)?;
        if self.removing && raw.is_none() {
            self.report(path, Action::Absent, "");
            return Ok(None);
        }
        let mut root = match raw.as_deref() {
            Some(text) if !text.trim().is_empty() => match serde_json::from_str(text) {
                Ok(Value::Object(object)) => object,
                Ok(_) => return self.skip(path, Some("/")),
                Err(_) => return self.skip(path, None),
            },
            _ => Object::new(),
        };
        let new_key = target == Target::Tui && !self.removing && !root.contains_key("plugin");
        let (tag, result) = match target {
            Target::Claude | Target::Codex => {
                let tag = if target == Target::Claude {
                    "claude-settings.json"
                } else {
                    "codex-hooks.json"
                };
                let changes = if self.removing {
                    Ok(remove_hooks(&mut root))
                } else {
                    add_hooks(&mut root, &self.code, target.agent())
                };
                (tag, changes)
            }
            Target::Agy => (
                "agy-hooks.json",
                Ok(agy(&mut root, &self.code, self.removing)),
            ),
            Target::Tui => (
                "opencode-tui.json",
                opencode(
                    &mut root,
                    &self.code,
                    self.removing,
                    self.manifest.keys.contains(path),
                ),
            ),
            _ => unreachable!(),
        };
        let log = match result {
            Ok(log) => log,
            Err(key) => return self.skip(path, Some(&key)),
        };
        if log.is_empty() {
            self.report(path, Action::Absent, "");
            return Ok(None);
        }
        for (action, key) in &log {
            self.report(path, *action, key);
        }
        let Some(&(action, _)) = log.iter().find(|(a, _)| *a != Action::Present) else {
            return Ok(Some(Action::Present));
        };
        let empty = root.is_empty()
            || (root.len() == 1
                && root
                    .get("hooks")
                    .and_then(Value::as_object)
                    .is_some_and(Object::is_empty));
        let mut text = serde_json::to_string_pretty(&root)?;
        if raw.as_ref().map_or(true, |raw| raw.ends_with('\n')) {
            text.push('\n');
        }
        if self.put(path, &text, tag, 0o600, self.removing && empty)? {
            self.report(path, Action::Delete, "");
        }
        if new_key {
            self.manifest.keys.insert(path.to_owned());
        }
        Ok(Some(action))
    }
}
