use super::*;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
const CANARY: &str = "canary-value-7f3e";
const LEGACY: [&str; 3] = ["rxr_agents.py", "rxr_owners.py", "rxr_pending.py"];
const RC: &str = "export PS1='$ '\nalias k=canary-value-7f3e\n";
const CLAUDE: &str = ".claude/settings.json";
const CODEX: &str = ".codex/hooks.json";
const AGY: &str = ".gemini/config/hooks.json";
const COPILOT: &str = ".copilot/hooks/rxr.json";
const PI: &str = ".pi/agent/extensions/rxr.ts";
const TUI: &str = ".config/opencode/tui.json";
const PLUGIN: &str = ".config/opencode/plugins/rxr/tui.ts";
const ZSH: &str = ".zshrc";

fn claude() -> Value {
    json!({
        "env": {"SOME_TOKEN": CANARY},
        "hooks": {
            "SessionStart": [{
                "matcher": "startup",
                "hooks": [{"type": "command", "command": format!("echo other {CANARY}")}]
            }],
            "Stop": [{"hooks": [{"type": "command", "command": "true"}]}]
        },
        "model": "x"
    })
}

fn codex() -> Value {
    json!({"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"rex __internal x"}]}]}})
}

fn agy() -> Value {
    json!({"other-tool":{"SessionStart":[{"type":"command","command":format!("echo {CANARY}")}]}})
}

fn tui() -> Value {
    json!({"$schema":"https://opencode.ai/tui.json","theme":"x","plugin":["oc-plugin-a",["/home/u/mine.ts",{"k":CANARY}]]})
}

fn configured() -> Sandbox {
    let sb = Sandbox::with_xdg(false);
    for (path, val) in [(CLAUDE, claude()), (CODEX, codex()), (AGY, agy())] {
        write_json(sb.home.join(path), val);
    }
    mkdir(sb.home.join(".gemini/antigravity-cli"));
    write(sb.home.join(ZSH), RC);
    chmod(sb.home.join(CODEX), 0o640);
    sb
}

fn plugins() -> Sandbox {
    let sb = Sandbox::with_xdg(false);
    mkdir(sb.home.join(".copilot"));
    mkdir(sb.home.join(".pi/agent"));
    write_json(sb.home.join(TUI), tui());
    sb
}

fn all_agents() -> Sandbox {
    let sb = configured();
    mkdir(sb.home.join(".copilot"));
    mkdir(sb.home.join(".pi/agent"));
    write_json(
        sb.home.join(TUI),
        json!({"$schema":"https://opencode.ai/tui.json","plugin":["oc-plugin-a"]}),
    );
    sb
}

fn checked(r: Output, code: i32) -> Output {
    excludes(&r.out, CANARY);
    excludes(&r.err, CANARY);
    r.check(code)
}

impl Sandbox {
    fn apply(&self, args: &[&str]) -> String {
        checked(self.install(args).run(), 0).out
    }

    fn add(&self) -> String {
        self.apply(&[])
    }

    fn uninstall(&self) -> String {
        self.apply(&["uninstall"])
    }

    fn config_json(&self, path: &str) -> Value {
        read_json(self.home.join(path))
    }

    fn snapshot(&self) -> [(Vec<u8>, u32); 4] {
        [CLAUDE, CODEX, AGY, ZSH].map(|name| {
            let p = self.home.join(name);
            (fs::read(&p).unwrap(), mode(p))
        })
    }

    fn manifest(&self) -> PathBuf {
        self.state.join("install-manifest.json")
    }

    fn backups(&self) -> Vec<PathBuf> {
        let d = self.state.join(".backups");
        names(&d).into_iter().map(|n| d.join(n)).collect()
    }

    fn backup(&self, agent: &str) -> Vec<u8> {
        fs::read(
            self.backups()
                .into_iter()
                .find(|p| p.file_name().unwrap().to_str().unwrap().contains(agent))
                .unwrap(),
        )
        .unwrap()
    }

    fn moved(&self) -> String {
        checked(
            self.install(&[])
                .env("XDG_DATA_HOME", self.root.join("elsewhere"))
                .run(),
            0,
        )
        .out
    }

    fn build(&self, dest: &Path, stable: &Path) -> Command {
        let mut cmd = self.install(&["build"]);
        cmd.arg(dest).arg(stable);
        cmd
    }

    fn legacy(&self) {
        write(self.data.join("rxr-core"), "#!/missing/python3 -IB\n");
        write(self.data.join("rxr.zsh"), "# previous release\n");
        write(
            self.data.join("rxr-opencode.ts"),
            "// rxr: previous release\n",
        );
        for name in LEGACY {
            write(self.data.join(name), "# previous release\n");
        }
    }
}
// Hash file contents so a failed equality assertion never prints a binary image.
type Tree = BTreeMap<PathBuf, (u32, String)>;
fn tree(root: &Path) -> Tree {
    fn visit(root: &Path, dir: &Path, result: &mut Tree) {
        for name in names(dir) {
            let p = dir.join(name);
            let rel = p.strip_prefix(root).unwrap().to_owned();
            if p.is_symlink() {
                result.insert(
                    rel,
                    (0, format!("-> {}", fs::read_link(&p).unwrap().display())),
                );
            } else if p.is_dir() {
                result.insert(rel, (0, String::new()));
                visit(root, &p, result);
            } else {
                result.insert(
                    rel,
                    (
                        mode(&p),
                        format!("{:x}", Sha256::digest(fs::read(p).unwrap())),
                    ),
                );
            }
        }
    }
    let mut result = Tree::new();
    if root.exists() {
        visit(root, root, &mut result);
    }
    result
}

fn runtime(dir: &Path, stable: &Path) {
    assert_eq!(names(dir), ["rxr-core", "rxr-opencode.ts", "rxr.zsh"]);
    for (name, perm) in [
        ("rxr-core", 0o755),
        ("rxr.zsh", 0o644),
        ("rxr-opencode.ts", 0o644),
    ] {
        assert_eq!(mode(dir.join(name)), perm);
    }
    assert!(fs::read(dir.join("rxr-core")).unwrap() == fs::read(CORE).unwrap());
    assert_eq!(read(dir.join("rxr.zsh")), include_str!("../../src/rxr.zsh"));
    let plugin = include_str!("../../src/rxr-opencode.ts").replace(
        "\"@RXR_CORE@\"",
        &json!(stable.join("rxr-core")).to_string(),
    );
    assert_eq!(read(dir.join("rxr-opencode.ts")), plugin);
}

fn unchanged(out: &str) {
    for word in ["added", "updated", "approve"] {
        excludes(out, word);
    }
}

fn version(sb: &Sandbox, core: &Path) {
    let r = sb.command(core).arg("version").ok();
    assert_eq!(r.out, VERSION);
    assert_eq!(r.err, "");
}

#[test]
fn dry_run_changes_nothing() {
    let sb = configured();
    let original = sb.snapshot();
    let out = sb.apply(&["--dry-run"]);
    contains(&out, "would add");
    contains(&out, "dry run");
    assert_eq!(sb.snapshot(), original);
    assert!(!sb.data.exists() && !sb.state.exists());
}

#[test]
fn install_and_build_publish_the_binary_last() {
    let sb = configured();
    let dest = sb.root.join("build");
    let out = sb.add();
    sb.build(&dest, &dest).run().quiet();
    for name in ["rxr.zsh", "rxr-opencode.ts"] {
        assert!(out.find(name).unwrap() < out.find("rxr-core").unwrap());
    }
    for dir in [&sb.data, &dest] {
        runtime(dir, dir);
    }
}

#[test]
fn failed_plugin_copy_stops_before_core_and_config() {
    let sb = configured();
    let original = sb.snapshot();
    let dest = sb.root.join("build");
    for dir in [&dest, &sb.data] {
        let mut cmd = if dir == &dest {
            sb.build(dir, dir)
        } else {
            sb.install(&[])
        };
        let blocked = dir.join("rxr-opencode.ts");
        mkdir(&blocked);
        let before = tree(dir);
        contains(&cmd.run().check(1).err, "rxr-opencode.ts");
        assert!(!dir.join("rxr-core").exists());
        assert_eq!(tree(dir), before);
        assert_eq!(sb.snapshot(), original);
        assert!(!sb.state.exists());
        fs::remove_dir(blocked).unwrap();
        cmd.ok();
        runtime(dir, dir);
    }
}

#[test]
fn partial_upgrade_keeps_previous_core() {
    let sb = configured();
    let original = sb.snapshot();
    mkdir(sb.data.join("rxr-opencode.ts"));
    write(sb.data.join("rxr-core"), "previous core\n");
    let before = tree(&sb.data);
    contains(&sb.install(&[]).run().check(1).err, "rxr-opencode.ts");
    assert_eq!(tree(&sb.data), before);
    assert_eq!(sb.snapshot(), original);
}

#[test]
fn failed_upgrade_restores_the_previous_script_and_entry_point() {
    let sb = configured();
    sb.add();
    let script = sb.data.join("rxr.zsh");
    write(&script, "# previous version\n");
    chmod(script, 0o600);
    let blocked = sb.data.join("rxr-opencode.ts");
    remove(&blocked);
    mkdir(blocked);
    let before = tree(&sb.home);
    contains(&sb.install(&[]).run().check(1).err, "rxr-opencode.ts");
    assert_eq!(tree(&sb.home), before);
    version(&sb, &sb.data.join("rxr-core"));
}

#[test]
fn install_is_idempotent_and_uninstall_exact() {
    let sb = configured();
    let original = sb.snapshot();
    contains(&sb.add(), "run /hooks and approve");
    runtime(&sb.data, &sb.data);
    let core = sb.data.join("rxr-core");
    let c = sb.config_json(CLAUDE);
    assert_eq!(c["env"], claude()["env"]);
    assert_eq!(c["hooks"]["Stop"], claude()["hooks"]["Stop"]);
    for (agent, file, value) in [("claude", CLAUDE, claude()), ("codex", CODEX, codex())] {
        let hooks = &sb.config_json(file)["hooks"];
        assert_eq!(hooks["SessionStart"][0], value["hooks"]["SessionStart"][0]);
        assert_eq!(
            hooks["SessionStart"][1]["hooks"][0]["command"],
            format!("{} hook {agent} start", core.display())
        );
        assert_eq!(
            hooks["SessionEnd"][0]["hooks"][0]["command"],
            format!("{} hook {agent} end", core.display())
        );
    }
    assert_eq!(
        sb.config_json(CODEX)["hooks"]["SessionEnd"][0]["hooks"][0]["timeout"],
        3
    );
    assert_eq!(mode(sb.home.join(CODEX)), 0o640);
    let agy_conf = sb.config_json(AGY);
    assert_eq!(agy_conf["other-tool"], agy()["other-tool"]);
    let hooks = agy_conf["rxr"].as_object().unwrap();
    assert_eq!(hooks.len(), 2);
    assert!(hooks.contains_key("SessionStart") && hooks.contains_key("PreInvocation"));
    let rc = read(sb.home.join(ZSH));
    assert!(rc.starts_with(RC) && rc.trim_end().ends_with("  # rxr"));
    assert_eq!(rc.matches("# rxr").count(), 1);
    assert_eq!(sb.backups().len(), 4);
    for file in sb.backups() {
        assert_eq!(mode(file), 0o600);
    }
    assert_eq!(sb.backup("codex"), original[1].0);
    let installed = sb.snapshot();
    unchanged(&sb.add());
    assert_eq!(sb.snapshot(), installed);
    assert_eq!(sb.backups().len(), 4);
    contains(&sb.apply(&["uninstall", "--dry-run"]), "would remove");
    assert_eq!(sb.snapshot(), installed);
    contains(&sb.uninstall(), "removed");
    assert_eq!(sb.snapshot(), original);
    assert!(!sb.data.exists());
    excludes(&sb.uninstall(), "removed");
    assert_eq!(sb.snapshot(), original);
}

#[test]
fn moved_install_replaces_in_place() {
    let sb = configured();
    sb.add();
    let before = sb.config_json(CODEX);
    contains(&sb.moved(), "updated");
    let after = sb.config_json(CODEX);
    let groups = &after["hooks"]["SessionStart"];
    assert_eq!(
        groups.as_array().unwrap().len(),
        before["hooks"]["SessionStart"].as_array().unwrap().len()
    );
    contains(
        groups[1]["hooks"][0]["command"].as_str().unwrap(),
        "/elsewhere/rxr/rxr-core hook codex start",
    );
    assert_eq!(read(sb.home.join(ZSH)).matches("# rxr").count(), 1);
}

#[test]
fn missing_agents_are_skipped() {
    let sb = Sandbox::with_xdg(false);
    let out = sb.add();
    assert_eq!(out.matches("skipped").count(), 6);
    for name in [
        ".claude",
        ".codex",
        ".gemini",
        ".copilot",
        ".pi",
        ".config/opencode",
    ] {
        assert!(!sb.home.join(name).exists());
    }
    assert!(sb.home.join(ZSH).is_file());
}

#[test]
fn invalid_json_is_left_alone() {
    let sb = configured();
    let bad = format!("{{not json {CANARY}");
    write(sb.home.join(CODEX), &bad);
    contains(&sb.add(), "not valid JSON");
    assert_eq!(read(sb.home.join(CODEX)), bad);
}

#[test]
fn symlinked_zshrc_and_zdotdir() {
    let sb = configured();
    let zdot = sb.root.join("zdot");
    let target = zdot.join("real/zshrc");
    write(&target, RC);
    let rc = zdot.join(ZSH);
    symlink(&target, &rc).unwrap();
    sb.install(&[]).env("ZDOTDIR", zdot).ok();
    assert!(rc.is_symlink());
    contains(&read(target), "# rxr");
    assert_eq!(read(sb.home.join(ZSH)), RC);
}

#[test]
fn user_handler_sharing_our_group_survives() {
    let sb = configured();
    let user = json!({"type":"command","command":"echo mine"});
    sb.add();
    let mut c = sb.config_json(CLAUDE);
    c["hooks"]["SessionStart"][1]["hooks"]
        .as_array_mut()
        .unwrap()
        .push(user.clone());
    c["hooks"]["SessionEnd"][0]["hooks"]
        .as_array_mut()
        .unwrap()
        .insert(0, user.clone());
    write_json(sb.home.join(CLAUDE), c.clone());
    excludes(&sb.add(), "updated");
    assert_eq!(sb.config_json(CLAUDE), c);
    sb.moved();
    let moved = sb.config_json(CLAUDE);
    let hooks = &moved["hooks"];
    assert_eq!(hooks["SessionStart"].as_array().unwrap().len(), 2);
    let group = &hooks["SessionStart"][1]["hooks"];
    contains(
        group[0]["command"].as_str().unwrap(),
        "/elsewhere/rxr/rxr-core hook claude start",
    );
    assert_eq!(group[1], user);
    let end = &hooks["SessionEnd"][0]["hooks"];
    assert_eq!(end[0], user);
    contains(end[1]["command"].as_str().unwrap(), "/elsewhere/");
    sb.uninstall();
    let after = sb.config_json(CLAUDE);
    assert_eq!(
        after["hooks"]["SessionStart"],
        json!([claude()["hooks"]["SessionStart"][0],{"hooks":[user]}])
    );
    assert_eq!(after["hooks"]["SessionEnd"], json!([{"hooks":[user]}]));
    for file in [CLAUDE, CODEX] {
        excludes(&read(sb.home.join(file)), "rxr-core");
    }
}

#[test]
fn our_handler_inside_a_user_group_is_updated_in_place() {
    let sb = configured();
    let mut c = claude();
    c["hooks"]["SessionStart"][0]["hooks"]
        .as_array_mut()
        .unwrap()
        .push(json!({"type":"command","command":"/old/place/rxr-core hook claude start"}));
    write_json(sb.home.join(CLAUDE), c);
    sb.add();
    let groups = &sb.config_json(CLAUDE)["hooks"]["SessionStart"];
    assert_eq!(groups.as_array().unwrap().len(), 1);
    assert_eq!(groups[0]["matcher"], "startup");
    assert_eq!(
        groups[0]["hooks"][0],
        claude()["hooks"]["SessionStart"][0]["hooks"][0]
    );
    assert_eq!(
        groups[0]["hooks"][1]["command"],
        format!("{}/rxr-core hook claude start", sb.data.display())
    );
    sb.uninstall();
    assert_eq!(
        sb.config_json(CLAUDE)["hooks"]["SessionStart"],
        claude()["hooks"]["SessionStart"]
    );
}

#[test]
fn handlers_whose_command_is_not_a_string_are_not_ours() {
    let sb = configured();
    let odd = json!([
        {"type": "command", "command": 42},
        {"type": "command", "command": null},
        {"type": "command", "command": ["rxr-core", "hook", "claude", "start"]},
        {"type": "command"}
    ]);
    for file in [CLAUDE, CODEX] {
        let mut data = sb.config_json(file);
        data["hooks"]["SessionStart"]
            .as_array_mut()
            .unwrap()
            .push(json!({"hooks":odd}));
        data["hooks"]["SessionEnd"] = json!([{"hooks":odd}]);
        write_json(sb.home.join(file), data);
    }
    let before = sb.snapshot();
    sb.add();
    for file in [CLAUDE, CODEX] {
        let hooks = &sb.config_json(file)["hooks"];
        assert_eq!(hooks["SessionStart"][1]["hooks"], odd);
        assert_eq!(hooks["SessionEnd"][0]["hooks"], odd);
        assert_eq!(hooks["SessionEnd"].as_array().unwrap().len(), 2);
    }
    excludes(&sb.apply(&["--dry-run"]), "would");
    sb.uninstall();
    assert_eq!(sb.snapshot(), before);
}

#[test]
fn state_and_backup_permissions() {
    let sb = configured();
    sb.add();
    let backups = sb.state.join(".backups");
    assert_ne!(mode(sb.state.parent().unwrap()), 0o700);
    for path in [&sb.state, &backups] {
        assert_eq!(mode(path), 0o700);
        chmod(path, 0o755);
    }
    let out = sb.uninstall();
    assert_eq!(mode(&sb.state), 0o700);
    assert_eq!(mode(backups), 0o700);
    assert_eq!(sb.backups().len(), 8);
    for p in sb.backups() {
        assert_eq!(mode(p), 0o600);
    }
    contains(&out, "backups kept: ~/.local/state/rxr/.backups/ (8 files)");
}

#[test]
fn failed_target_is_reported_and_others_go_on() {
    let sb = configured();
    let bad = [b"{\"x\": \"\xff".as_slice(), CANARY.as_bytes(), b"\"}"].concat();
    write(sb.home.join(CLAUDE), &bad);
    remove(sb.home.join(CODEX));
    mkdir(sb.home.join(CODEX));
    let err = checked(sb.install(&[]).run(), 1).err;
    for word in [
        "~/.claude/settings.json",
        "failed: UnicodeDecodeError",
        "~/.codex/hooks.json",
        "failed: IsADirectoryError",
    ] {
        contains(&err, word);
    }
    assert!(sb.config_json(AGY).get("rxr").is_some());
    contains(&read(sb.home.join(ZSH)), "# rxr");
    assert!(sb.data.join("rxr-core").is_file());
    assert_eq!(fs::read(sb.home.join(CLAUDE)).unwrap(), bad);
}

#[test]
fn zdotdir_from_zshenv() {
    let sb = configured();
    write(sb.home.join(".zshenv"), "ZDOTDIR=$HOME/zd\n");
    sb.add();
    contains(&read(sb.home.join("zd/.zshrc")), "# rxr");
    assert_eq!(read(sb.home.join(ZSH)), RC);
}

#[test]
fn uninstall_deletes_files_install_created() {
    let sb = Sandbox::with_xdg(false);
    for name in [".claude", ".codex", ".gemini/antigravity-cli"] {
        mkdir(sb.home.join(name));
    }
    write_json(sb.home.join(CODEX), json!({}));
    let made = [CLAUDE, AGY, ZSH].map(|p| sb.home.join(p));
    sb.add();
    assert!(made.iter().all(|p| p.is_file()));
    let mut actual: Vec<PathBuf> =
        serde_json::from_value(read_json(sb.manifest())["created"].clone()).unwrap();
    actual.sort();
    let mut expected = made.clone();
    expected.sort();
    assert_eq!(actual, expected);
    contains(&sb.apply(&["uninstall", "--dry-run"]), "would delete");
    assert!(made.iter().all(|p| p.is_file()));
    contains(&sb.uninstall(), "deleted");
    assert!(made.iter().all(|p| !p.exists()));
    assert!(!sb.manifest().exists());
    assert_eq!(sb.config_json(CODEX), json!({}));
    sb.add();
    let mut c = sb.config_json(CLAUDE);
    c["model"] = json!("x");
    write_json(&made[0], c);
    write(&made[2], read(&made[2]) + "alias k=ls\n");
    sb.uninstall();
    assert_eq!(sb.config_json(CLAUDE), json!({"model":"x"}));
    assert_eq!(read(&made[2]), "alias k=ls\n");
    assert!(!made[1].exists());
}

#[test]
fn home_behind_a_symlink_prints_tilde() {
    let sb = configured();
    let link = sb.root.join("home-link");
    symlink(&sb.home, &link).unwrap();
    let made = sb.home.join(".gemini/config");
    fs::remove_dir_all(&made).unwrap();
    sb.install(&[]).env("HOME", &link).ok();
    assert!(read_json(sb.manifest())["dirs"]
        .as_array()
        .unwrap()
        .contains(&json!(made)));
    let r = sb.install(&["uninstall"]).env("HOME", link).ok();
    let deleted: Vec<_> = r.out.lines().filter(|l| l.contains("deleted")).collect();
    assert!(!deleted.is_empty());
    assert!(deleted.iter().all(|l| l.trim_start().starts_with("~/")));
}

#[test]
fn claude_config_dir() {
    let sb = configured();
    let cfg = sb.root.join("claude-cfg");
    mkdir(&cfg);
    let before = sb.snapshot();
    sb.install(&[]).env("CLAUDE_CONFIG_DIR", &cfg).ok();
    contains(&read(cfg.join("settings.json")), "hook claude start");
    assert_eq!(sb.snapshot()[0], before[0]);
    sb.install(&["uninstall"])
        .env("CLAUDE_CONFIG_DIR", &cfg)
        .ok();
    assert!(!cfg.join("settings.json").exists());
    assert!(cfg.is_dir());
}

#[test]
fn uninstall_after_claude_config_dir_and_zdotdir_change() {
    let sb = configured();
    let original = sb.snapshot();
    let custom = sb.root.join("custom");
    let settings = custom.join("settings.json");
    let rc = custom.join(ZSH);
    write_json(&settings, claude());
    write(&rc, RC);
    sb.install(&[])
        .env("CLAUDE_CONFIG_DIR", &custom)
        .env("ZDOTDIR", &custom)
        .ok();
    sb.add();
    sb.uninstall();
    assert_eq!(read_json(settings), claude());
    assert_eq!(read(rc), RC);
    assert_eq!(sb.snapshot(), original);
}

#[test]
fn uninstall_finds_custom_files_created_by_an_older_install() {
    let sb = configured();
    let custom = sb.root.join("custom");
    mkdir(&custom);
    sb.install(&[])
        .env("CLAUDE_CONFIG_DIR", &custom)
        .env("ZDOTDIR", &custom)
        .ok();
    let mut old = read_json(sb.manifest());
    old.as_object_mut().unwrap().remove("homes");
    write_json(sb.manifest(), old);
    sb.uninstall();
    assert!(names(custom).is_empty());
}

#[test]
fn broken_manifest_stops_changes_until_repaired() {
    let sb = configured();
    let original = sb.snapshot();
    sb.add();
    let saved = read_json(sb.manifest());
    write(sb.manifest(), format!("{{\"created\": [\"{CANARY}"));
    let before = tree(&sb.home);
    for args in [&[][..], &["uninstall"]] {
        contains(
            &checked(sb.install(args).run(), 1).err,
            "install-manifest.json",
        );
        assert_eq!(tree(&sb.home), before);
    }
    write_json(sb.manifest(), saved);
    sb.uninstall();
    assert_eq!(sb.snapshot(), original);
}

#[test]
fn symlinked_config_prints_the_path_given() {
    let sb = configured();
    let original = sb.snapshot();
    let real = sb.root.join("dotfiles/claude-settings.json");
    mkdir(real.parent().unwrap());
    let link = sb.home.join(CLAUDE);
    fs::rename(&link, &real).unwrap();
    symlink(&real, &link).unwrap();
    let out = sb.add();
    let backups: Vec<_> = out
        .lines()
        .filter(|l| l.contains("backup:") && l.contains("claude"))
        .collect();
    assert_eq!(backups.len(), 1);
    assert!(backups[0].starts_with("~/.claude/settings.json "));
    excludes(&out, "dotfiles");
    assert!(link.is_symlink());
    contains(&read(real), "hook claude start");
    assert_eq!(sb.backup("claude"), original[0].0);
}

#[test]
fn uninstall_removes_empty_dirs_install_created() {
    let sb = Sandbox::with_xdg(false);
    let agy = sb.home.join(".gemini/antigravity-cli");
    mkdir(&agy);
    let zd = sb.home.join("zd/deep");
    sb.install(&[]).env("ZDOTDIR", &zd).ok();
    let manifest = read_json(sb.manifest());
    let dirs = manifest["dirs"].as_array().unwrap();
    for path in [
        sb.home.join(".gemini/config"),
        zd.clone(),
        sb.home.join("zd"),
        sb.data.clone(),
    ] {
        assert!(dirs.contains(&json!(path)));
    }
    assert!(!dirs.contains(&json!(sb.home.join(".gemini"))));
    let keep = sb.home.join("zd/mine");
    write(&keep, "x");
    sb.install(&["uninstall"]).env("ZDOTDIR", &zd).ok();
    assert!(!sb.home.join(".gemini/config").exists() && !zd.exists());
    assert!(keep.is_file() && agy.is_dir());
    assert!(!sb.home.join(".local/share").exists());
    assert!(sb.state.is_dir() && !sb.manifest().exists());
}

#[test]
fn uninstall_keeps_code_while_a_target_is_unclean() {
    let sb = configured();
    let original = sb.snapshot();
    sb.add();
    let bad = format!("{{\"hooks\": {}, {CANARY}", sb.config_json(CLAUDE)["hooks"]);
    write(sb.home.join(CLAUDE), &bad);
    let r = checked(sb.install(&["uninstall"]).run(), 1);
    contains(&r.out, "not valid JSON");
    for text in [
        "~/.claude/settings.json",
        "needs manual cleanup",
        "~/.local/share/rxr/ kept",
    ] {
        contains(&r.err, text);
    }
    assert!(sb.data.join("rxr-core").is_file() && sb.data.join("rxr.zsh").is_file());
    assert_eq!(sb.snapshot()[1], original[1]);
    assert_eq!(read(sb.home.join(CLAUDE)), bad);
    write_json(sb.home.join(CLAUDE), claude());
    sb.uninstall();
    assert!(!sb.data.exists());
}

#[test]
fn chinese_output() {
    let sb = configured();
    let out = sb
        .install(&["--dry-run"])
        .env("LANG", "zh_CN.UTF-8")
        .ok()
        .out;
    contains(&out, "将添加");
    contains(&out, "演习");
}

#[test]
fn language_from_the_config_file() {
    let sb = configured();
    write(&sb.config, "lang = zh\n");
    contains(&sb.apply(&["--dry-run"]), "将添加");
    contains(
        &sb.install(&["--dry-run"])
            .env("XDG_CONFIG_HOME", sb.root.join("empty-config"))
            .ok()
            .out,
        "would add",
    );
}

#[test]
fn uninstall_keeps_the_config_file() {
    let sb = configured();
    let original = sb.snapshot();
    sb.add();
    sb.command(sb.data.join("rxr-core"))
        .args(["config", "set", "lang", "en"])
        .ok();
    contains(&sb.uninstall(), "settings kept: ~/.config/rxr/config");
    assert_eq!(read(&sb.config), "lang = en\n");
    assert_eq!(sb.snapshot(), original);
    remove(&sb.config);
    excludes(&sb.uninstall(), "settings kept");
}

#[test]
fn install_build_hooks_and_uninstall_without_python() {
    let sb = configured();
    let original = sb.snapshot();
    for name in LEGACY {
        write(sb.home.join(name), "invalid module\n");
    }
    let isolated = |mut cmd: Command| {
        cmd.env("PATH", &sb.bin).env("PYTHONPATH", &sb.home);
        cmd
    };
    let dest = sb.root.join("build");
    isolated(sb.install(&[])).ok();
    isolated(sb.build(&dest, &dest)).ok();
    for core in [
        PathBuf::from(CORE),
        sb.data.join("rxr-core"),
        dest.join("rxr-core"),
    ] {
        assert!(!fs::read(&core).unwrap().starts_with(b"#!"));
        let r = isolated(sb.command(&core)).arg("version").ok();
        assert_eq!(r.out, VERSION);
        assert_eq!(r.err, "");
        assert_eq!(
            isolated(sb.command(core))
                .args(["hook", "agy", "start"])
                .feed("{}")
                .check(0)
                .out,
            "{}\n"
        );
    }
    isolated(sb.install(&["uninstall"])).ok();
    assert!(!sb.data.exists());
    assert_eq!(sb.snapshot(), original);
}

#[test]
fn broken_python_shims_are_never_invoked() {
    let sb = configured();
    for name in ["python", "python3"] {
        sb.fake(
            name,
            "#!/bin/sh\necho \"$0\" >> \"$HOME/shim.log\"\nexit 127\n",
        );
    }
    sb.add();
    let config = sb.config_json(AGY);
    let cmd = config["rxr"]["SessionStart"][0]["command"]
        .as_str()
        .unwrap();
    let r = sb.command("/bin/sh").args(["-c", cmd]).feed("{}").check(0);
    assert_eq!(r.out, "{}\n");
    assert_eq!(r.err, "");
    sb.uninstall();
    assert!(!sb.home.join("shim.log").exists());
}

#[test]
fn upgrade_replaces_only_the_old_entry_point() {
    let sb = configured();
    sb.add();
    let installed = tree(&sb.home);
    let core = sb.data.join("rxr-core");
    write(&core, "#!/missing/python3 -IB\n");
    let before = tree(&sb.home);
    for (args, verb) in [(&["--dry-run"][..], "would"), (&[], "updated")] {
        let out = sb.apply(args);
        let paths: Vec<_> = out
            .lines()
            .filter(|l| l.contains(verb))
            .map(|l| l.split_whitespace().next().unwrap())
            .collect();
        assert_eq!(paths, ["~/.local/share/rxr/rxr-core"]);
        if !args.is_empty() {
            assert_eq!(tree(&sb.home), before);
        } else {
            excludes(&out, "approve");
            assert_eq!(tree(&sb.home), installed);
        }
    }
    version(&sb, &core);
    for args in [&[][..], &["--dry-run"]] {
        let out = sb.apply(args);
        excludes(&out.replace("already", ""), "add");
        excludes(&out, "update");
        assert_eq!(tree(&sb.home), installed);
    }
}

#[test]
fn failed_legacy_cleanup_restores_the_old_runtime_then_upgrade_retries() {
    let sb = configured();
    sb.add();
    let installed = tree(&sb.home);
    sb.legacy();
    let blocked = sb.data.join("rxr_pending.py");
    remove(&blocked);
    mkdir(&blocked);
    let previous = tree(&sb.home);
    contains(&sb.install(&[]).run().check(1).err, "rxr_pending.py");
    assert_eq!(tree(&sb.home), previous);
    fs::remove_dir(&blocked).unwrap();
    write(&blocked, "# previous release\n");
    let before = tree(&sb.home);
    let out = sb.apply(&["--dry-run"]);
    let mut removed: Vec<_> = out
        .lines()
        .filter(|l| l.contains("would remove"))
        .map(|l| {
            l.split_whitespace()
                .next()
                .unwrap()
                .rsplit('/')
                .next()
                .unwrap()
        })
        .collect();
    removed.sort();
    assert_eq!(removed, LEGACY);
    assert_eq!(tree(&sb.home), before);
    excludes(&sb.add(), "approve");
    assert_eq!(tree(&sb.home), installed);
    version(&sb, &sb.data.join("rxr-core"));
}

#[test]
fn uninstall_removes_legacy_python_files_and_keeps_user_files() {
    let sb = configured();
    let original = sb.snapshot();
    sb.add();
    sb.legacy();
    let mine = sb.data.join("mine.py");
    write(&mine, "# user file\n");
    chmod(&mine, 0o600);
    let before = tree(&sb.home);
    sb.apply(&["uninstall", "--dry-run"]);
    assert_eq!(tree(&sb.home), before);
    sb.uninstall();
    assert_eq!(names(&sb.data), ["mine.py"]);
    assert_eq!(mode(&mine), 0o600);
    assert_eq!(read(mine), "# user file\n");
    assert_eq!(sb.snapshot(), original);
}

#[test]
fn legacy_python_options_do_not_probe_or_pin_an_interpreter() {
    let sb = configured();
    let shim = sb.fake(
        "python3",
        "#!/bin/sh\necho called >> \"$HOME/shim.log\"\nexit 127\n",
    );
    sb.install(&["--python"]).arg(&shim).ok();
    runtime(&sb.data, &sb.data);
    let installed = tree(&sb.home);
    excludes(&sb.apply(&["--python=python3", "--dry-run"]), "would");
    assert_eq!(tree(&sb.home), installed);
    let dest = sb.root.join("build");
    sb.build(&dest, &dest).arg("--python").arg(shim).ok();
    runtime(&dest, &dest);
    assert!(!sb.home.join("shim.log").exists());
}

#[test]
fn invalid_python_options_are_rejected_before_writing() {
    let sb = configured();
    let original = sb.snapshot();
    for args in [
        &["--python"][..],
        &["uninstall", "--python", "python3"],
        &["setup", "--python=python3"],
    ] {
        let r = sb.install(args).run().check(2);
        assert_eq!(r.out, "");
        contains(&r.err, "usage");
    }
    assert_eq!(sb.snapshot(), original);
    assert!(!sb.data.exists() && !sb.state.exists());
}

#[test]
fn makefile_builds_and_runs_the_release_installer() {
    let sb = configured();
    for (target, suffix) in [
        ("install", ""),
        ("dry-run", " --dry-run"),
        ("uninstall", " uninstall"),
    ] {
        let r = sb
            .command("make")
            .env_remove("REX_BLOCK")
            .args([
                "-s",
                "-n",
                "-B",
                "-C",
                REPO,
                target,
                "PYTHON=/missing/python",
            ])
            .ok();
        excludes(&r.out.to_lowercase(), "python");
        excludes(&r.out, "install.py");
        contains(&r.out, "cargo build --release --locked");
        assert_eq!(
            r.out.lines().last().unwrap(),
            format!("target/release/rxr-core install{suffix}")
        );
    }
}

#[test]
fn bad_arguments() {
    let sb = configured();
    contains(&sb.install(&["frobnicate"]).run().check(2).err, "usage");
    contains(&sb.apply(&["--help"]), "uninstall");
    assert!(!sb.data.exists());
}

fn copilot(code: &Path) -> Value {
    let cmd = |event: &str| {
        json!({
            "type": "command",
            "bash": format!("{}/rxr-core hook copilot {event}", code.display()),
            "timeoutSec": 5
        })
    };
    json!({"version":1,"hooks":{"SessionStart":[cmd("start")],"SessionEnd":[cmd("end")]}})
}

fn check_plugins(sb: &Sandbox, code: &Path) {
    assert_eq!(sb.config_json(COPILOT), copilot(code));
    let rendered = read(code.join("rxr-opencode.ts"));
    for name in [PI, PLUGIN] {
        let script = read(sb.home.join(name));
        assert!(script.starts_with("// rxr:"));
        contains(
            &script,
            &format!("const RXR_CORE = {};", json!(code.join("rxr-core"))),
        );
        excludes(&script, "@RXR_CORE@");
        if name == PLUGIN {
            assert_eq!(script, rendered);
        }
    }
}

fn append_plugin(mut data: Value, dir: &Path) -> Value {
    data["plugin"]
        .as_array_mut()
        .unwrap()
        .push(json!(dir.join("rxr-opencode.ts")));
    data
}

fn foreign() -> Value {
    json!({"version":1,"hooks":{"sessionStart":[{"bash":format!("echo {CANARY}")}]}})
}

#[test]
fn install_idempotent_uninstall_takes_back_its_entries() {
    let sb = plugins();
    let original = read(sb.home.join(TUI));
    let dry = sb.apply(&["--dry-run"]);
    for file in [COPILOT, PI, PLUGIN] {
        assert!(!sb.home.join(file).exists());
    }
    assert_eq!(read(sb.home.join(TUI)), original);
    assert_eq!(dry.matches("would add").count(), 8);
    sb.add();
    check_plugins(&sb, &sb.data);
    assert_eq!(sb.config_json(TUI), append_plugin(tui(), &sb.data));
    let before = tree(&sb.home);
    unchanged(&sb.add());
    assert_eq!(tree(&sb.home), before);
    sb.apply(&["uninstall", "--dry-run"]);
    assert_eq!(tree(&sb.home), before);
    sb.uninstall();
    for file in [COPILOT, PI, PLUGIN] {
        assert!(!sb.home.join(file).parent().unwrap().exists());
    }
    assert!(sb.home.join(".pi/agent").is_dir());
    assert!(!sb.home.join(".config/opencode/plugins").exists());
    assert_eq!(read(sb.home.join(TUI)), original);
    assert!(!sb.data.exists());
}

#[test]
fn a_json_file_is_rewritten_in_one_form() {
    let sb = plugins();
    let file = sb.home.join(TUI);
    write(&file, tui().to_string());
    sb.add();
    sb.uninstall();
    assert_eq!(read(file), serde_json::to_string_pretty(&tui()).unwrap());
}

#[test]
fn an_explicit_empty_plugin_list_stays() {
    let sb = plugins();
    let file = sb.home.join(TUI);
    write_json(&file, json!({"theme":"x","plugin":[]}));
    let before = read(&file);
    sb.add();
    assert_eq!(
        sb.config_json(TUI)["plugin"],
        json!([sb.data.join("rxr-opencode.ts")])
    );
    sb.uninstall();
    assert_eq!(read(&file), before);
    write_json(&file, json!({"theme":"x"}));
    sb.add();
    sb.uninstall();
    assert_eq!(read_json(file), json!({"theme":"x"}));
}

#[test]
fn existing_dirs_and_other_files_stay() {
    let sb = plugins();
    let other = sb.home.join(COPILOT).with_file_name("mine.json");
    write_json(&other, foreign());
    let theirs = sb.home.join(PI).with_file_name("theirs.ts");
    write(&theirs, "");
    sb.add();
    sb.uninstall();
    assert!(other.is_file() && theirs.is_file());
}

#[test]
fn a_file_rxr_did_not_write_is_left_alone() {
    let sb = plugins();
    write(
        sb.home.join(PI),
        format!("export default () => {{}} // {CANARY}"),
    );
    write(
        sb.home.join(PLUGIN),
        format!("export default {{ id: \"mine\", setup() {{}} }} // {CANARY}"),
    );
    let r = sb.install(&[]).run();
    excludes(&r.out, CANARY);
    excludes(&r.err, CANARY);
    assert_eq!(r.out.matches("not a file rxr wrote").count(), 2);
    for name in [PI, PLUGIN] {
        contains(&read(sb.home.join(name)), CANARY);
    }
    write_json(sb.home.join(COPILOT), foreign());
    let r = checked(sb.install(&["uninstall"]).run(), 0);
    assert_eq!(r.err, "");
    assert_eq!(r.out.matches("not a file rxr wrote").count(), 3);
    for name in [PI, PLUGIN, COPILOT] {
        contains(&read(sb.home.join(name)), CANARY);
    }
    assert!(!sb.data.exists());
}

#[test]
fn a_moved_install_is_followed() {
    let sb = plugins();
    sb.add();
    sb.moved();
    let moved = sb.root.join("elsewhere/rxr");
    assert_eq!(sb.config_json(TUI), append_plugin(tui(), &moved));
    check_plugins(&sb, &moved);
}

#[test]
fn missing_agents_are_skipped_quietly() {
    let sb = Sandbox::with_xdg(false);
    assert_eq!(sb.install(&[]).ok().err, "");
    for name in [".copilot", ".pi", ".config/opencode"] {
        assert!(!sb.home.join(name).exists());
    }
}

#[test]
fn agent_dirs_from_the_environment() {
    let sb = Sandbox::with_xdg(false);
    let [codex, cop, pi, oc] = ["codex", "cop", "pi-agent", "oc"].map(|n| sb.root.join(n));
    mkdir(&codex);
    mkdir(&cop);
    mkdir(&pi);
    write_json(oc.join("tui.json"), json!({"theme":"x"}));
    let r = sb
        .install(&[])
        .env("CODEX_HOME", &codex)
        .env("COPILOT_HOME", &cop)
        .env("PI_CODING_AGENT_DIR", &pi)
        .env("OPENCODE_CONFIG_DIR", &oc)
        .ok();
    contains(&r.out, "run /hooks and approve");
    contains(&read(codex.join("hooks.json")), "hook codex start");
    assert!(!sb.home.join(".codex").exists());
    assert!(
        cop.join("hooks/rxr.json").is_file()
            && pi.join("extensions/rxr.ts").is_file()
            && oc.join("plugins/rxr/tui.ts").is_file()
    );
    assert_eq!(
        read_json(oc.join("tui.json"))["plugin"],
        json!([sb.data.join("rxr-opencode.ts")])
    );
    assert!(!sb.home.join(".config/opencode").exists());
    assert_eq!(
        read_json(sb.manifest())["homes"],
        json!({"codex":[codex],"copilot":[cop],"pi":[pi],"opencode":[oc],"zsh":[sb.home]})
    );
    sb.install(&["uninstall"])
        .env("OPENCODE_CONFIG_DIR", sb.root.join("other-oc"))
        .ok();
    assert!(
        !codex.join("hooks.json").exists()
            && !cop.join("hooks").exists()
            && !pi.join("extensions").exists()
            && !oc.join("plugins").exists()
    );
    assert_eq!(read_json(oc.join("tui.json")), json!({"theme":"x"}));
    assert!(!sb.data.exists() && !sb.manifest().exists());
}

#[test]
fn uninstall_cleans_the_default_codex_dir_when_codex_home_is_set() {
    let sb = Sandbox::with_xdg(false);
    let custom = sb.root.join("codex");
    let old = sb.home.join(".codex/hooks.json");
    mkdir(&custom);
    mkdir(old.parent().unwrap());
    // 0.3.1 ignored CODEX_HOME and did not record the directory.
    sb.install(&[]).ok();
    let mut manifest = read_json(sb.manifest());
    manifest["homes"].as_object_mut().unwrap().remove("codex");
    write_json(sb.manifest(), manifest);
    sb.install(&[]).env("CODEX_HOME", &custom).ok();
    contains(&read(&old), "hook codex start");
    sb.install(&["uninstall"]).env("CODEX_HOME", &custom).ok();
    assert!(!old.exists() && !custom.join("hooks.json").exists());
}

#[test]
fn tui_jsonc() {
    let sb = plugins();
    let file = sb.home.join(TUI);
    remove(&file);
    let jsonc = file.with_extension("jsonc");
    write_json(&jsonc, json!({"theme":"x"}));
    sb.add();
    assert!(!file.exists());
    assert_eq!(
        read_json(&jsonc)["plugin"],
        json!([sb.data.join("rxr-opencode.ts")])
    );
    write(
        &jsonc,
        format!("{{\n  // a comment {CANARY}\n  \"theme\": \"x\"\n}}\n"),
    );
    let r = sb.install(&[]).run();
    contains(&r.out, "not valid JSON");
    excludes(&r.out, CANARY);
    excludes(&r.err, CANARY);
    contains(&read(jsonc), "// a comment");
}

#[test]
fn uninstall_deletes_a_tui_json_install_created() {
    let sb = plugins();
    remove(sb.home.join(TUI));
    sb.add();
    assert_eq!(
        sb.config_json(TUI),
        json!({"plugin":[sb.data.join("rxr-opencode.ts")]})
    );
    assert!(sb.home.join(PLUGIN).is_file());
    sb.uninstall();
    assert!(!sb.home.join(TUI).exists() && !sb.home.join(PLUGIN).exists());
}

#[test]
fn opencode_v2_with_cli_json_and_tui_jsonc() {
    let sb = plugins();
    let file = sb.home.join(TUI);
    remove(&file);
    let cli = file.with_file_name("cli.json");
    let jsonc = file.with_extension("jsonc");
    let raw = "{\n  // user comment\n  \"theme\": \"opencode\"\n}\n";
    write(&cli, raw);
    let orig = json!({"plugin":["./herdr-tui-session.js"]});
    write_json(&jsonc, orig.clone());
    sb.add();
    assert_eq!(read(&cli), raw);
    assert!(sb.home.join(PLUGIN).is_file());
    assert_eq!(read_json(&jsonc), append_plugin(orig.clone(), &sb.data));
    assert!(!file.exists());
    unchanged(&sb.add());
    sb.uninstall();
    assert_eq!(read(cli), raw);
    assert!(!file.with_file_name("plugins").exists());
    assert_eq!(read_json(jsonc), orig);
}

#[test]
fn opencode_pure_v2_skips_creating_tui_json_but_uninstall_cleans_any() {
    let sb = plugins();
    let file = sb.home.join(TUI);
    remove(&file);
    let cli = file.with_file_name("cli.json");
    let raw = "{\"theme\": \"opencode\"}\n";
    write(&cli, raw);
    sb.add();
    assert!(sb.home.join(PLUGIN).is_file() && !file.exists());
    assert_eq!(read(&cli), raw);
    write_json(
        &file,
        json!({"plugin":["other",sb.data.join("rxr-opencode.ts")]}),
    );
    sb.uninstall();
    assert!(!file.with_file_name("plugins").exists());
    assert_eq!(read_json(file), json!({"plugin":["other"]}));
    assert_eq!(read(cli), raw);
}

#[test]
fn opencode_existing_plugins_dir_kept_on_uninstall() {
    let sb = plugins();
    let dir = sb.home.join(".config/opencode/plugins");
    mkdir(&dir);
    sb.add();
    assert!(sb.home.join(PLUGIN).is_file());
    sb.uninstall();
    assert!(!dir.join("rxr").exists());
    assert!(dir.is_dir());
}

fn entries(sb: &Sandbox, code: &Path) {
    let core = code.join("rxr-core");
    let command = |agent: &str, event: &str, timeout: u32| {
        json!({
            "type": "command",
            "command": format!("{} hook {agent} {event}", core.display()),
            "timeout": timeout
        })
    };
    for (file, name, timeout) in [(CLAUDE, "claude", 5), (CODEX, "codex", 3)] {
        let hooks = &sb.config_json(file)["hooks"];
        for (ev, event, seconds) in [("SessionStart", "start", 5), ("SessionEnd", "end", timeout)] {
            assert_eq!(
                hooks[ev].as_array().unwrap().last().unwrap()["hooks"],
                json!([command(name, event, seconds)])
            );
        }
    }
    let agy = command("agy", "start", 5);
    assert_eq!(
        sb.config_json(AGY)["rxr"],
        json!({"SessionStart":[agy],"PreInvocation":[agy]})
    );
    check_plugins(sb, code);
    assert_eq!(
        sb.config_json(TUI)["plugin"],
        json!(["oc-plugin-a", code.join("rxr-opencode.ts")])
    );
    let rc = read(sb.home.join(ZSH));
    assert!(rc.starts_with(RC));
    assert_eq!(rc.matches("# rxr").count(), 1);
    let zsh = code.join("rxr.zsh");
    let path = zsh.display();
    assert_eq!(
        rc.lines().last().unwrap(),
        format!("[[ -o interactive && -n ${{REX_BLOCK-}} && -r {path} ]] && source {path}  # rxr")
    );
}

#[test]
fn make_install_entries_are_unchanged() {
    let sb = all_agents();
    sb.add();
    entries(&sb, &sb.data);
    runtime(&sb.data, &sb.data);
}

mod brew {
    use super::*;
    struct Brew {
        sb: Sandbox,
        opt: PathBuf,
        core: PathBuf,
        original: Tree,
    }

    impl Brew {
        fn new() -> Self {
            let sb = all_agents();
            let original = tree(&sb.home);
            let opt = sb.root.join("brew/opt/rxr/libexec");
            let core = opt.join("rxr-core");
            let brew = Self {
                sb,
                opt,
                core,
                original,
            };
            brew.upgrade("0.1.0");
            brew
        }

        fn keg(&self, version: &str) -> PathBuf {
            self.sb.root.join("brew/Cellar/rxr").join(version)
        }

        fn upgrade(&self, version: &str) {
            let keg = self.keg(version);
            self.sb.build(&keg.join("libexec"), &self.opt).run().quiet();
            let link = self.opt.parent().unwrap();
            let old = fs::read_link(link).ok();
            mkdir(link.parent().unwrap());
            let next = link.with_extension("new");
            symlink(&keg, &next).unwrap();
            fs::rename(next, link).unwrap();
            if let Some(old) = old {
                assert!(old.starts_with(self.sb.root.join("brew/Cellar/rxr")));
                fs::remove_dir_all(old).unwrap();
            }
        }

        fn setup(&self, args: &[&str], code: i32) -> String {
            let r = checked(
                self.sb
                    .command(&self.core)
                    .env_remove("REX_BLOCK")
                    .arg("setup")
                    .args(args)
                    .run(),
                code,
            );
            if code != 0 {
                assert_eq!(r.out, "");
            }
            r.out + &r.err
        }

        fn add(&self) -> String {
            self.setup(&[], 0)
        }

        fn clean(&self) {
            let mut after = tree(&self.sb.home);
            after.retain(|p, _| !p.starts_with(".local"));
            assert_eq!(after, self.original);
        }
    }

    #[test]
    fn build_renders_for_the_stable_name() {
        let b = Brew::new();
        let lib = b.keg("0.1.0").join("libexec");
        runtime(&lib, &b.opt);
        contains(
            &read(lib.join("rxr-opencode.ts")),
            &format!("const RXR_CORE = {};", json!(b.core)),
        );
    }

    #[test]
    fn setup_names_the_stable_dir_and_copies_nothing() {
        let b = Brew::new();
        let sb = &b.sb;
        contains(&b.add(), "run /hooks and approve");
        entries(sb, &b.opt);
        for path in tree(&sb.home).keys() {
            let path = sb.home.join(path);
            if path.is_file() {
                excludes(&read(path), "Cellar");
            }
        }
        assert!(!sb.data.exists());
    }

    #[test]
    fn setup_twice_changes_nothing() {
        let b = Brew::new();
        let sb = &b.sb;
        b.add();
        let once = tree(&sb.home);
        let out = b.add();
        unchanged(&out);
        excludes(&out, "backup");
        assert_eq!(tree(&sb.home), once);
        excludes(&b.setup(&["--dry-run"], 0), "would");
        assert_eq!(tree(&sb.home), once);
    }

    #[test]
    fn upgrade_keeps_every_entry_and_the_hooks_run() {
        let b = Brew::new();
        let sb = &b.sb;
        b.add();
        let before = tree(&sb.home);
        b.upgrade("0.2.0");
        assert!(!b.keg("0.1.0").exists());
        let config = sb.config_json(CODEX);
        let cmd = config["hooks"]["SessionStart"]
            .as_array()
            .unwrap()
            .last()
            .unwrap()["hooks"][0]["command"]
            .as_str()
            .unwrap();
        sb.command("/bin/sh").args(["-c", cmd]).feed("{}").check(0);
        let out = b.add();
        unchanged(&out);
        excludes(&out, "backup");
        assert_eq!(tree(&sb.home), before);
    }

    #[test]
    fn setup_remove_takes_back_exactly_its_entries() {
        let b = Brew::new();
        let sb = &b.sb;
        b.add();
        let added = tree(&sb.home);
        contains(&b.setup(&["--remove", "--dry-run"], 0), "would remove");
        assert_eq!(tree(&sb.home), added);
        let out = b.setup(&["--remove"], 0);
        contains(&out, "removed");
        excludes(&out, "libexec");
        assert_eq!(names(sb.home.join(".local")), ["state"]);
        b.clean();
        assert!(!sb.manifest().exists());
        runtime(&b.opt, &b.opt);
        excludes(&b.setup(&["--remove"], 0), "removed");
        b.clean();
    }

    #[test]
    fn setup_takes_over_a_make_install_in_place() {
        let b = Brew::new();
        let sb = &b.sb;
        sb.add();
        let groups = || {
            sb.config_json(CODEX)["hooks"]["SessionStart"]
                .as_array()
                .unwrap()
                .len()
        };
        let count = groups();
        b.add();
        assert_eq!(groups(), count);
        entries(sb, &b.opt);
    }

    #[test]
    fn no_setup_in_a_make_install() {
        let b = Brew::new();
        let sb = &b.sb;
        sb.add();
        let installed = tree(&sb.home);
        let r = sb
            .command(sb.data.join("rxr-core"))
            .env_remove("REX_BLOCK")
            .arg("setup")
            .run()
            .check(2);
        contains(&r.err, "make install");
        contains(&r.err, "command rxr setup");
        assert_eq!(tree(&sb.home), installed);
    }

    #[test]
    fn no_setup_from_the_keg() {
        let b = Brew::new();
        let sb = &b.sb;
        let r = sb
            .command(b.keg("0.1.0").join("libexec/rxr-core"))
            .env_remove("REX_BLOCK")
            .arg("setup")
            .run()
            .check(2);
        assert_eq!(r.out, "");
        contains(&r.err, &format!("run `{} setup`", b.core.display()));
        assert_eq!(tree(&sb.home), b.original);
    }

    #[test]
    fn setup_usage() {
        let b = Brew::new();
        let sb = &b.sb;
        for args in [&["--bogus"][..], &["--python", "python3"], &["x"]] {
            assert_eq!(
                b.setup(args, 2),
                "usage: rxr setup [--remove] [--dry-run]\n"
            );
        }
        assert_eq!(tree(&sb.home), b.original);
    }

    #[test]
    fn help_names_the_stable_dir() {
        let b = Brew::new();
        let sb = &b.sb;
        let err = sb
            .command(&b.core)
            .env_remove("REX_BLOCK")
            .arg("help")
            .ok()
            .err;
        contains(&err, &format!("Scripts: {}/ ", b.opt.display()));
        excludes(&err, "Cellar");
    }

    #[test]
    fn setup_needs_the_built_zsh_script() {
        let b = Brew::new();
        let sb = &b.sb;
        remove(b.opt.join("rxr.zsh"));
        let err = b.setup(&[], 1);
        for word in ["rxr.zsh", "is missing", "make install"] {
            contains(&err, word);
        }
        assert_eq!(tree(&sb.home), b.original);
    }

    #[test]
    fn setup_rejects_a_missing_built_plugin() {
        let b = Brew::new();
        let sb = &b.sb;
        remove(b.opt.join("rxr-opencode.ts"));
        let err = b.setup(&[], 1);
        contains(&err, "rxr-opencode.ts");
        contains(&err, "is missing");
        assert_eq!(tree(&sb.home), b.original);
    }

    #[test]
    fn bad_arguments() {
        let b = Brew::new();
        let sb = &b.sb;
        let opt = b.opt.to_str().unwrap();
        for args in [
            &["--remove"][..],
            &["uninstall", "--remove"],
            &["setup", "--python", "python3"],
            &["setup", "x"],
            &["build", "rel", opt],
            &["build", opt, "rel"],
            &["build", opt],
            &["build", opt, opt, "--dry-run"],
        ] {
            contains(&sb.install(args).run().check(2).err, "usage");
        }
        assert_eq!(tree(&sb.home), b.original);
    }
}
