//! File ownership, backups, and publication of the runtime.
use super::{say, tilde, Action, Installer};
use crate::storage::{atomic, ensure_dir, home, now, state_dir};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs::{self, DirBuilder, File, OpenOptions, Permissions};
use std::io;
use std::mem::MaybeUninit;
use std::os::unix::fs::{symlink, DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

pub(super) const RUNTIME: [(&str, u32); 3] = [
    ("rxr.zsh", 0o644),
    ("rxr-opencode.ts", 0o644),
    ("rxr-core", 0o755),
];
const LEGACY: [&str; 3] = ["rxr_agents.py", "rxr_owners.py", "rxr_pending.py"];

pub(super) fn manifest_path() -> PathBuf {
    state_dir().join("install-manifest.json")
}

pub(super) fn timestamp() -> String {
    let seconds = now() as libc::time_t;
    let mut tm = MaybeUninit::<libc::tm>::uninit();
    // localtime_r initializes the supplied tm on success.
    if unsafe { libc::localtime_r(&seconds, tm.as_mut_ptr()) }.is_null() {
        return seconds.to_string();
    }
    let tm = unsafe { tm.assume_init() };
    format!(
        "{:04}{:02}{:02}-{:02}{:02}{:02}",
        tm.tm_year + 1900,
        tm.tm_mon + 1,
        tm.tm_mday,
        tm.tm_hour,
        tm.tm_min,
        tm.tm_sec
    )
}

pub(super) fn read_text(path: &Path) -> io::Result<Option<String>> {
    match fs::read_to_string(path) {
        Ok(text) if text.contains('\r') => Ok(Some(text.replace("\r\n", "\n").replace('\r', "\n"))),
        Ok(text) => Ok(Some(text)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn invalid() -> io::Error {
    io::ErrorKind::InvalidInput.into()
}

fn private_dir(path: &Path) -> io::Result<()> {
    fs::create_dir_all(path.parent().ok_or_else(invalid)?)?;
    ensure_dir(path)?;
    if fs::metadata(path)?.permissions().mode() & 0o077 != 0 {
        fs::set_permissions(path, Permissions::from_mode(0o700))?;
    }
    Ok(())
}

// Resolve links even when the destination or one of its parents is still missing.
fn resolve(path: &Path, links: u8) -> io::Result<PathBuf> {
    if links > 40 {
        return Err(io::Error::from_raw_os_error(libc::ELOOP));
    }
    match path.canonicalize() {
        Ok(real) => return Ok(real),
        Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let parent = path.parent().ok_or_else(invalid)?;
    if path.is_symlink() {
        return resolve(&parent.join(path.read_link()?), links + 1);
    }
    Ok(resolve(parent, links)?.join(path.file_name().ok_or_else(invalid)?))
}

#[derive(Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub(super) struct Manifest {
    pub created: BTreeSet<PathBuf>,
    dirs: BTreeSet<PathBuf>,
    pub keys: BTreeSet<PathBuf>,
    homes: BTreeMap<String, BTreeSet<PathBuf>>,
}

impl Manifest {
    pub(super) fn load() -> io::Result<Self> {
        let Some(raw) = read_text(&manifest_path())? else {
            return Ok(Self::default());
        };
        // A derived struct also accepts a JSON sequence. Only objects are manifests.
        if !raw.trim_start().starts_with('{') {
            return Err(invalid());
        }
        let mut manifest: Self = serde_json::from_str(&raw).map_err(|_| invalid())?;
        let mut paths = manifest
            .created
            .iter()
            .chain(&manifest.dirs)
            .chain(&manifest.keys)
            .chain(manifest.homes.values().flatten());
        if paths.any(|path| !path.is_absolute()) {
            return Err(invalid());
        }
        manifest.homes.retain(|_, dirs| !dirs.is_empty());
        Ok(manifest)
    }

    pub(super) fn save(&self) -> io::Result<()> {
        let path = manifest_path();
        if self == &Self::default() {
            return unlink(&path);
        }
        let mut bytes = serde_json::to_vec_pretty(self).map_err(|_| invalid())?;
        bytes.push(b'\n');
        private_dir(&state_dir())?;
        atomic(&path, &bytes, 0o600)
    }

    pub(super) fn remember(&mut self, agent: &str, dir: &Path) {
        self.homes
            .entry(agent.to_owned())
            .or_default()
            .insert(dir.to_owned());
    }

    pub(super) fn targets(&self, agent: &str, current: PathBuf, removing: bool) -> Vec<PathBuf> {
        if !removing {
            return vec![current];
        }
        let mut dirs = self.homes.get(agent).cloned().unwrap_or_default();
        // Older manifests only recorded individual files created by the installer.
        let name = match agent {
            "claude" => Some("settings.json"),
            "zsh" => Some(".zshrc"),
            _ => None,
        };
        if let Some(name) = name {
            dirs.extend(
                self.created
                    .iter()
                    .filter(|path| path.ends_with(name))
                    .filter_map(|path| path.parent().map(Path::to_owned)),
            );
        }
        if agent == "codex" {
            // Until 0.3.1 the hooks went here whatever CODEX_HOME said, unrecorded.
            dirs.insert(home().join(".codex"));
        }
        dirs.remove(&current);
        std::iter::once(current).chain(dirs).collect()
    }

    pub(super) fn mkdirs(&mut self, path: &Path, mode: u32) -> io::Result<()> {
        let missing: Vec<_> = path.ancestors().take_while(|p| !p.is_dir()).collect();
        for dir in missing.into_iter().rev() {
            DirBuilder::new().mode(mode).create(dir)?;
            self.dirs.insert(dir.to_owned());
        }
        Ok(())
    }
}

fn unlink(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

impl Installer {
    fn backup(&self, path: &Path, tag: &str) -> io::Result<()> {
        let mut source = match File::open(path) {
            Ok(file) => file,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(e),
        };
        let backups = state_dir().join(".backups");
        private_dir(&state_dir())?;
        private_dir(&backups)?;
        let base = format!("{tag}.{}", self.stamp);
        let mut dst = backups.join(&base);
        let mut n = 1;
        let mut file = loop {
            match OpenOptions::new()
                .create_new(true)
                .write(true)
                .mode(0o600)
                .open(&dst)
            {
                Ok(file) => break file,
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {
                    n += 1;
                    dst = backups.join(format!("{base}.{n}"));
                }
                Err(e) => return Err(e),
            }
        };
        if let Err(e) = file
            .set_permissions(Permissions::from_mode(0o600))
            .and_then(|_| io::copy(&mut source, &mut file))
        {
            let _ = fs::remove_file(&dst);
            return Err(e);
        }
        let copy = tilde(&dst);
        say(path, &tr!("backup: {copy}", "备份：{copy}"), "");
        Ok(())
    }

    /// Shared configs are edited through links, with the original mode preserved.
    pub(super) fn put(
        &mut self,
        path: &Path,
        data: &str,
        tag: &str,
        mode: u32,
        empty: bool,
    ) -> io::Result<bool> {
        let delete = empty && self.manifest.created.contains(path) && !path.is_symlink();
        if self.dry {
            return Ok(delete);
        }
        self.backup(path, tag)?;
        if delete {
            fs::remove_file(path)?;
            self.manifest.created.remove(path);
            return Ok(true);
        }
        let real = resolve(path, 0)?;
        let created = path.symlink_metadata().is_err();
        let mode = match real.metadata() {
            Ok(meta) => meta.permissions().mode() & 0o7777,
            Err(e) if e.kind() == io::ErrorKind::NotFound => mode,
            Err(e) => return Err(e),
        };
        self.manifest
            .mkdirs(real.parent().ok_or_else(invalid)?, 0o777)?;
        atomic(&real, data.as_bytes(), mode)?;
        if created {
            self.manifest.created.insert(path.to_owned());
        }
        Ok(false)
    }

    pub(super) fn remove_dirs(&mut self) {
        let mut dirs: Vec<_> = self.manifest.dirs.iter().cloned().collect();
        dirs.sort_by_key(|dir| std::cmp::Reverse(dir.components().count()));
        for dir in dirs {
            self.guard(&dir, |ctx| ctx.remove_empty(&dir, true));
        }
    }

    fn remove_empty(&self, dir: &Path, report: bool) -> io::Result<()> {
        if !dir.is_dir() || dir.is_symlink() || fs::read_dir(dir)?.next().is_some() {
            return Ok(());
        }
        if !self.dry {
            fs::remove_dir(dir)?;
        }
        if report {
            self.report(dir, Action::Delete, "");
        }
        Ok(())
    }
}

// Match json.dumps(path) used by the original TypeScript templates, including
// UTF-16 surrogate pairs for non-BMP characters in the installation path.
fn js_path(path: &Path) -> io::Result<String> {
    use std::fmt::Write;
    let json = serde_json::to_string(path).map_err(|_| invalid())?;
    let mut quoted = String::with_capacity(json.len());
    for unit in json.encode_utf16() {
        if unit < 127 {
            quoted.push(unit as u8 as char);
        } else {
            write!(quoted, "\\u{unit:04x}").unwrap();
        }
    }
    Ok(quoted)
}

enum Previous {
    Missing,
    File(Vec<u8>, u32),
    Link(PathBuf),
}

impl Previous {
    fn read(path: &Path) -> io::Result<Self> {
        let meta = match path.symlink_metadata() {
            Ok(meta) => meta,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Self::Missing),
            Err(e) => return Err(e),
        };
        if meta.is_symlink() {
            return Ok(Self::Link(path.read_link()?));
        }
        if !meta.is_file() {
            return Err(io::Error::from_raw_os_error(if meta.is_dir() {
                libc::EISDIR
            } else {
                libc::EINVAL
            }));
        }
        Ok(Self::File(
            fs::read(path)?,
            meta.permissions().mode() & 0o7777,
        ))
    }

    fn restore(self, path: &Path) -> io::Result<()> {
        match self {
            Self::Missing => unlink(path),
            Self::File(bytes, mode) => atomic(path, &bytes, mode),
            Self::Link(target) => {
                unlink(path)?;
                symlink(target, path)
            }
        }
    }
}

impl Installer {
    pub(super) fn plugin(&self, template: &str) -> io::Result<String> {
        let placeholder = "\"@RXR_CORE@\"";
        if !template.contains(placeholder) {
            return Err(invalid());
        }
        Ok(template.replace(placeholder, &js_path(&self.code.join("rxr-core"))?))
    }

    fn rendered(&self, name: &str) -> io::Result<Vec<u8>> {
        match name {
            "rxr.zsh" => Ok(include_bytes!("../rxr.zsh").to_vec()),
            "rxr-opencode.ts" => Ok(self
                .plugin(include_str!("../rxr-opencode.ts"))?
                .into_bytes()),
            "rxr-core" => fs::read(env::current_exe()?),
            _ => Err(invalid()),
        }
    }

    fn update_file(
        &mut self,
        path: &Path,
        name: &str,
        mode: Option<u32>,
    ) -> io::Result<(Action, Previous)> {
        let previous = Previous::read(path)?;
        let Some(mode) = mode else {
            if matches!(previous, Previous::Missing) {
                return Ok((Action::Absent, previous));
            }
            if !self.dry {
                fs::remove_file(path)?;
            }
            return Ok((Action::Remove, previous));
        };
        let bytes = self.rendered(name)?;
        let action = match &previous {
            Previous::Missing => Action::Add,
            Previous::File(old, perm) if old == &bytes && *perm == mode => Action::Present,
            _ => Action::Update,
        };
        if !self.dry && action != Action::Present {
            self.manifest
                .mkdirs(path.parent().ok_or_else(invalid)?, 0o755)?;
            atomic(path, &bytes, mode)?;
        }
        Ok((action, previous))
    }

    // Publish the binary last. Retire the old modules only once the replacement
    // is usable, so a failed upgrade can still start the previous Python core.
    pub(super) fn publish(&mut self, dest: &Path, build: bool) -> bool {
        let mut replaced: Vec<(PathBuf, Previous)> = Vec::new();
        let runtime = RUNTIME.map(|(name, mode)| (name, Some(mode)));
        for (name, mode) in runtime.into_iter().chain(LEGACY.map(|name| (name, None))) {
            let path = dest.join(name);
            let result = self.guard(&path, |ctx| ctx.update_file(&path, name, mode));
            let Some((action, old)) = result else {
                for (dst, old) in replaced.into_iter().rev() {
                    self.guard(&dst, |_| old.restore(&dst));
                }
                return false;
            };
            if !build && action != Action::Absent {
                self.report(&path, action, "");
            }
            if !self.dry && !matches!(action, Action::Present | Action::Absent) {
                replaced.push((path, old));
            }
        }
        true
    }

    pub(super) fn uninstall_code(&mut self) {
        let names = RUNTIME
            .into_iter()
            .rev()
            .map(|(name, _)| name)
            .chain(LEGACY);
        for name in names {
            let path = self.code.join(name);
            let result = self.guard(&path, |ctx| {
                if !path.try_exists()? && !path.is_symlink() {
                    if !LEGACY.contains(&name) {
                        ctx.report(&path, Action::Absent, "");
                    }
                    return Ok(());
                }
                if !ctx.dry {
                    fs::remove_file(&path)?;
                }
                ctx.report(&path, Action::Remove, "");
                Ok(())
            });
            if result.is_none() {
                return;
            }
        }
        let dir = self.code.clone();
        self.guard(&dir, |ctx| ctx.remove_empty(&dir, false));
    }
}
