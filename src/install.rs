//! Installer shared by `rxr-core install` and Homebrew's `rxr setup`.
use crate::storage::{home, state_dir, xdg};
use std::env;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use self::files::{manifest_path, Manifest, RUNTIME};

static CHINESE: LazyLock<bool> = LazyLock::new(crate::ui::zh);

fn t(en: &'static str, zh: &'static str) -> &'static str {
    if *CHINESE {
        zh
    } else {
        en
    }
}

macro_rules! tr {
    ($en:literal, $zh:literal) => {
        if *crate::install::CHINESE {
            format!($zh)
        } else {
            format!($en)
        }
    };
}

mod config;
mod files;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Action {
    Add,
    Update,
    Present,
    Remove,
    Delete,
    Absent,
}

impl Action {
    fn text(self, dry: bool) -> &'static str {
        match (self, dry) {
            (Self::Add, false) => t("added", "已添加"),
            (Self::Add, true) => t("would add", "将添加"),
            (Self::Update, false) => t("updated", "已更新"),
            (Self::Update, true) => t("would update", "将更新"),
            (Self::Present, _) => t("already present", "已存在"),
            (Self::Remove, false) => t("removed", "已删除"),
            (Self::Remove, true) => t("would remove", "将删除"),
            (Self::Delete, false) => t(
                "deleted: created by install, now empty",
                "已删除：由安装创建，现在是空的",
            ),
            (Self::Delete, true) => t(
                "would delete: created by install, would be empty",
                "将删除：由安装创建，删完会是空的",
            ),
            (Self::Absent, _) => t("not present", "本来就没有"),
        }
    }
}

fn tilde(path: &Path) -> String {
    let root = home();
    if let Ok(rest) = path.strip_prefix(&root) {
        return Path::new("~").join(rest).display().to_string();
    }
    // Created directories are recorded by their physical paths.
    if let Ok(real) = root.canonicalize() {
        if let Ok(rest) = path.strip_prefix(real) {
            return Path::new("~").join(rest).display().to_string();
        }
    }
    path.display().to_string()
}

fn say(path: &Path, what: &str, detail: &str) {
    let gap = if detail.is_empty() { "" } else { "  " };
    println!("{:<40} {what}{gap}{detail}", tilde(path));
}

fn failure(path: &Path, err: io::Error) {
    // Decode errors and JSON parse errors must never quote configuration contents.
    let class = match err.raw_os_error() {
        Some(libc::EISDIR) => "IsADirectoryError",
        Some(libc::ENOTDIR) => "NotADirectoryError",
        Some(libc::EACCES | libc::EPERM) => "PermissionError",
        Some(libc::ENOENT) => "FileNotFoundError",
        Some(libc::EEXIST) => "FileExistsError",
        None if err.kind() == io::ErrorKind::InvalidData => "UnicodeDecodeError",
        None if err.kind() == io::ErrorKind::InvalidInput => "ValueError",
        _ => "OSError",
    };
    let why = if let Some(number) = err.raw_os_error() {
        let description = io::Error::from_raw_os_error(number).to_string();
        let message = description.split(" (os error ").next().unwrap_or_default();
        format!("{class}: {message}")
    } else {
        class.to_owned()
    };
    eprintln!(
        "{:<40} {}",
        tilde(path),
        tr!("failed: {why}", "失败：{why}")
    );
}

struct Installer {
    code: PathBuf,
    dry: bool,
    removing: bool,
    failed: bool,
    bad: Vec<PathBuf>,
    manifest: Manifest,
    stamp: String,
}

impl Installer {
    fn new(code: PathBuf, dry: bool, removing: bool, manifest: Manifest) -> Self {
        Self {
            code,
            dry,
            removing,
            failed: false,
            bad: Vec::new(),
            manifest,
            stamp: files::timestamp(),
        }
    }

    fn report(&self, path: &Path, action: Action, detail: &str) {
        say(path, action.text(self.dry), detail);
    }

    fn guard<T>(
        &mut self,
        path: &Path,
        apply: impl FnOnce(&mut Self) -> io::Result<T>,
    ) -> Option<T> {
        match apply(self) {
            Ok(value) => Some(value),
            Err(err) => {
                self.failed = true;
                self.bad.push(path.to_owned());
                failure(path, err);
                None
            }
        }
    }

    fn uninstall(&mut self, package: bool) {
        self.configs();
        self.zshrc();
        if self.bad.is_empty() {
            if !package {
                self.uninstall_code();
            }
            self.remove_dirs();
        } else {
            // A skipped file may still contain a live reference to the executable.
            self.failed = true;
            for path in &self.bad {
                eprintln!("{:<40} {}", tilde(path), t(
                    "needs manual cleanup: remove the rxr entries yourself, then run uninstall again",
                    "需要手动清理：自己删掉其中 rxr 的条目，再运行一次卸载",
                ));
            }
            if !package {
                let code = tilde(&self.code);
                eprintln!(
                    "{}",
                    tr!(
                        "{code}/ kept: the targets above may still point to it",
                        "{code}/ 保留：上面的目标可能还指向它"
                    )
                );
            }
        }
        if !self.failed {
            self.manifest = Manifest::default();
        }
    }

    fn kept(&mut self) {
        let state = state_dir();
        let backups = state.join(".backups");
        if backups.is_dir() {
            let count = self
                .guard(&backups, |_| fs::read_dir(&backups).map(Iterator::count))
                .unwrap_or(0);
            if count > 0 {
                let dir = tilde(&backups);
                println!(
                    "{}",
                    tr!(
                        "backups kept: {dir}/ ({count} files)",
                        "备份保留在 {dir}/（{count} 个文件）"
                    )
                );
            }
        }
        if state.is_dir() {
            let dir = tilde(&state);
            println!(
                "{}",
                tr!(
                    "records kept: {dir}/ (delete it yourself if you want them gone)",
                    "记录保留在 {dir}/（不想要就自己删掉）"
                )
            );
        }
        let config = xdg("XDG_CONFIG_HOME", ".config").join("rxr/config");
        if config.symlink_metadata().is_ok() {
            let path = tilde(&config);
            println!(
                "{}",
                tr!(
                    "settings kept: {path} (your own file; uninstall never touches it)",
                    "设置保留在 {path}（这是你自己的文件，卸载不会动它）"
                )
            );
        }
    }

    fn run(mut self, package: bool) -> i32 {
        let saved = self.manifest.clone();
        let mut codex_changed = false;
        if self.removing {
            self.uninstall(package);
        } else {
            if !package && !self.publish(&self.code.clone(), false) {
                return 1;
            }
            self.zshrc();
            codex_changed = self.configs();
        }
        if !self.dry && self.manifest != saved {
            self.guard(&manifest_path(), |ctx| ctx.manifest.save());
        }
        if self.removing {
            self.kept();
        } else {
            if codex_changed {
                println!("{}", t(
                    "Codex: open Codex, run /hooks and approve the rxr entries; until then Codex ignores them.",
                    "Codex：打开 Codex 运行 /hooks，批准 rxr 的条目；批准之前 Codex 不会执行它们。",
                ));
            }
            if !self.dry && !self.failed {
                println!(
                    "{}",
                    t(
                        "Open a new shell in a Rex pane to start recording.",
                        "在 Rex 窗格里新开一个 shell 就开始记录。"
                    )
                );
            }
        }
        if self.dry {
            println!("{}", t("dry run: nothing was changed", "演习：什么都没改"));
        }
        if self.failed {
            eprintln!(
                "{}",
                t(
                    "rxr-core install: some targets failed, see above",
                    "rxr-core install：有目标失败，见上面"
                )
            );
        }
        i32::from(self.failed)
    }
}

fn run(code: PathBuf, dry: bool, removing: bool, package: bool) -> i32 {
    match Manifest::load() {
        Ok(manifest) => Installer::new(code, dry, removing, manifest).run(package),
        Err(error) => {
            failure(&manifest_path(), error);
            1
        }
    }
}

fn executable() -> io::Result<PathBuf> {
    // current_exe() may resolve Homebrew's opt symlink to a versioned keg.
    match env::args_os().next().map(PathBuf::from) {
        Some(path) if path.is_absolute() => Ok(path),
        _ => env::current_exe(),
    }
}

fn setup_package(dry: bool, remove: bool, via_install: bool) -> i32 {
    let exe = match executable() {
        Ok(path) => path,
        Err(error) => {
            failure(Path::new("rxr-core"), error);
            return 1;
        }
    };
    let here = exe.parent().unwrap_or(Path::new("/"));
    let code = tilde(here);
    if let Some((prefix, keg)) = here.to_string_lossy().split_once("/Cellar/") {
        let mut parts = keg.split('/');
        let formula = parts.next().unwrap_or("rxr");
        let opt = PathBuf::from(format!("{prefix}/opt/{formula}"))
            .join(parts.skip(1).collect::<PathBuf>())
            .join("rxr-core");
        let opt = tilde(&opt);
        eprintln!("{}", tr!(
            "rxr: run `{opt} setup` (or just `rxr setup`), not the copy in {code}/: the hooks must name the path that stays the same across `brew upgrade`",
            "rxr：请运行 `{opt} setup`（或者直接 `rxr setup`），不要用 {code}/ 里的这份：hook 里要写的是 `brew upgrade` 之后也不变的路径"
        ));
        return 2;
    }
    if !via_install && !here.ends_with("opt/rxr/libexec") {
        eprintln!("{}", tr!(
            "rxr: `rxr setup` is for a Homebrew install, and {code}/ is outside opt/rxr/libexec. To update an install from a clone, run make install there again. If you just installed rxr with Homebrew, this shell still runs the old install: open a new shell, or run `command rxr setup`",
            "rxr：`rxr setup` 只用于 Homebrew 安装，{code}/ 在 opt/rxr/libexec 之外。从源码装的，请回到仓库再运行一次 make install。刚用 Homebrew 装好的，这个 shell 还在用旧的安装：新开一个 shell，或者运行 `command rxr setup`"
        ));
        return 2;
    }
    for (name, _) in RUNTIME {
        let path = here.join(name);
        if !path.is_file() {
            let missing = tilde(&path);
            eprintln!("{}", tr!(
                "rxr-core: {missing} is missing: setup points the hooks at the code a package installed next to rxr-core (from a clone, run make install)",
                "rxr-core：缺少 {missing}：setup 让 hook 指向软件包装在 rxr-core 旁边的代码（从源码装请运行 make install）"
            ));
            return 1;
        }
    }
    run(here.to_owned(), dry, remove, true)
}

pub fn setup(args: &[String]) -> i32 {
    if args
        .iter()
        .any(|a| !matches!(a.as_str(), "--dry-run" | "--remove"))
    {
        eprintln!(
            "{}",
            t(
                "usage: rxr setup [--remove] [--dry-run]",
                "用法：rxr setup [--remove] [--dry-run]"
            )
        );
        return 2;
    }
    setup_package(
        args.iter().any(|a| a == "--dry-run"),
        args.iter().any(|a| a == "--remove"),
        false,
    )
}

fn usage() -> i32 {
    eprintln!("{}", t(
        "usage: rxr-core install [--dry-run] | rxr-core install uninstall [--dry-run] | rxr-core install build DEST CODE | rxr-core install setup [--remove] [--dry-run]",
        "用法：rxr-core install [--dry-run] | rxr-core install uninstall [--dry-run] | rxr-core install build 目标目录 运行目录 | rxr-core install setup [--remove] [--dry-run]",
    ));
    2
}

pub fn install(args: &[String]) -> i32 {
    if matches!(args.first().map(String::as_str), Some("-h" | "--help")) {
        println!("Install or uninstall rxr.

  rxr-core install [--dry-run]              install into $XDG_DATA_HOME/rxr and configure zsh and installed agents
  rxr-core install uninstall [--dry-run]    remove rxr, keeping records, backups and settings
  rxr-core install build DEST CODE          write the runtime into DEST for use from CODE
  rxr-core install setup [--remove] [--dry-run]
                                           manage hooks for a packaged runtime

Changed configuration files are backed up in $XDG_STATE_HOME/rxr/.backups/.");
        return 0;
    }

    let mut dry = false;
    let mut remove = false;
    let mut python = false;
    let mut words = Vec::new();
    let mut iter = args.iter().map(String::as_str);
    while let Some(arg) = iter.next() {
        match arg {
            "--dry-run" => dry = true,
            "--remove" => remove = true,
            // Legacy make and Homebrew callers may still supply an interpreter.
            "--python" => {
                // A missing operand must never swallow --dry-run or --remove.
                if !iter
                    .next()
                    .is_some_and(|arg| !arg.is_empty() && !arg.starts_with("--"))
                {
                    return usage();
                }
                python = true;
            }
            "--python=" => return usage(),
            a if a.starts_with("--python=") => python = true,
            _ => words.push(arg),
        }
    }
    let data = xdg("XDG_DATA_HOME", ".local/share").join("rxr");
    match words.as_slice() {
        [] | ["install"] if !remove => run(data, dry, false, false),
        ["uninstall"] if !remove && !python => run(data, dry, true, false),
        ["setup"] if !python => setup_package(dry, remove, true),
        ["build", dest, code]
            if !dry
                && !remove
                && Path::new(dest).is_absolute()
                && Path::new(code).is_absolute() =>
        {
            let mut installer =
                Installer::new(PathBuf::from(code), false, false, Manifest::default());
            i32::from(!installer.publish(Path::new(dest), true))
        }
        _ => usage(),
    }
}
