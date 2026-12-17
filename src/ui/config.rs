use std::env;
use std::fs;
use std::io::{self, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

use crate::storage::xdg;

use super::{safe, tilde, tr};

const LANGUAGES: [&str; 3] = ["auto", "en", "zh"];

pub(super) fn config_path() -> PathBuf {
    xdg("XDG_CONFIG_HOME", ".config").join("rxr/config")
}

fn lang_line(line: &str) -> Option<&str> {
    let line = line.split_once('#').map_or(line, |(body, _)| body);
    let (key, value) = line.split_once('=')?;
    (key.trim() == "lang").then(|| value.trim())
}

fn language() -> Option<&'static str> {
    let data = fs::read(config_path()).ok()?;
    // Invalid values do not override an earlier valid setting.
    let text = String::from_utf8_lossy(&data);
    text.rsplit(['\n', '\r'])
        .filter_map(lang_line)
        .find_map(|value| LANGUAGES.into_iter().find(|&lang| lang == value))
}

pub fn zh() -> bool {
    match language() {
        Some("zh") => true,
        Some("en") => false,
        _ => ["LC_ALL", "LC_MESSAGES", "LANG"]
            .into_iter()
            .filter_map(env::var_os)
            .find(|locale| !locale.is_empty())
            .is_some_and(|locale| locale.as_encoded_bytes().starts_with(b"zh")),
    }
}

pub fn config(args: &[String]) -> i32 {
    let path = config_path();
    let file = tilde(&path.to_string_lossy());
    let values = LANGUAGES.join(" | ");
    let (key, value) = match args {
        [] => {
            let key = "lang";
            let setting = language();
            let value = setting.unwrap_or("auto");
            let src = if setting.is_some() {
                tr("from the config file", "来自配置文件")
            } else {
                tr("default", "默认值")
            };
            println!(
                "{}",
                format_tr!(
                    "{key} = {value}  ({src}; one of: {values})",
                    "{key} = {value}（{src}；可选：{values}）"
                )
            );
            let location = if path.is_file() {
                format_tr!("Config file: {file}", "配置文件：{file}")
            } else {
                format_tr!(
                    "Config file: {file} (not created yet)",
                    "配置文件：{file}（还没有创建）"
                )
            };
            println!("{location}");
            return 0;
        }
        [op, key] if op == "get" || op == "unset" => (key, None),
        [op, key, value] if op == "set" => (key, Some(value.as_str())),
        _ => {
            eprintln!(
                "{}",
                tr(
                    "usage: rxr config [get KEY | set KEY VALUE | unset KEY]",
                    "用法：rxr config [get 键 | set 键 值 | unset 键]"
                )
            );
            return 2;
        }
    };
    if key != "lang" {
        let key = safe(key);
        let keys = "lang";
        eprintln!(
            "{}",
            format_tr!(
                "rxr: there is no setting {key}; settings: {keys}",
                "rxr：没有 {key} 这个设置；可用的设置：{keys}"
            )
        );
        return 2;
    }
    if args[0] == "get" {
        println!("{}", language().unwrap_or("auto"));
        return 0;
    }
    if let Some(value) = value {
        if !LANGUAGES.contains(&value) {
            let value = safe(value);
            eprintln!(
                "{}",
                format_tr!(
                    "rxr: {key} cannot be {value}; one of: {values}",
                    "rxr：{key} 不能设为 {value}；可选：{values}"
                )
            );
            return 2;
        }
    }
    let changed = match write_config(&path, value) {
        Ok(changed) => changed,
        Err(error) => {
            let why = why(error);
            eprintln!(
                "{}",
                format_tr!(
                    "rxr: could not change {file}: {why}",
                    "rxr：改不了 {file}：{why}"
                )
            );
            return 1;
        }
    };
    // Resolve the message language only after the new setting is visible.
    let message = match (value, changed) {
        (Some(value), true) => format_tr!(
            "rxr: {key} = {value}, saved in {file}",
            "rxr：{key} = {value}，已写进 {file}"
        ),
        (Some(value), false) => format_tr!(
            "rxr: {file} already says {key} = {value}",
            "rxr：{file} 里本来就是 {key} = {value}"
        ),
        (None, true) => format_tr!(
            "rxr: {key} removed from {file}",
            "rxr：已从 {file} 删掉 {key}"
        ),
        (None, false) => format_tr!(
            "rxr: {key} is not set in {file}",
            "rxr：{file} 里没有设置 {key}"
        ),
    };
    eprintln!("{message}");
    0
}

fn config_text(text: &str, mut value: Option<&str>) -> String {
    let mut out = Vec::new();
    for line in text.split('\n') {
        if lang_line(line).is_none() {
            out.push(line.to_owned());
        } else if let Some(lang) = value.take() {
            // Preserve only the first assignment's comment and position.
            let mut setting = format!("lang = {lang}");
            if let Some((_, note)) = line.split_once('#') {
                setting.push_str("  #");
                setting.push_str(note);
            }
            out.push(setting);
        }
    }
    if let Some(lang) = value {
        if out.last().is_some_and(String::is_empty) {
            out.pop();
        }
        out.push(format!("lang = {lang}"));
        out.push(String::new());
    }
    out.join("\n")
}

fn target_path(path: &Path) -> io::Result<PathBuf> {
    // canonicalize needs an existing target. A dotfiles link may precede it.
    let mut target = path.to_owned();
    while target.is_symlink() {
        let link = fs::read_link(&target)?;
        target.pop();
        target.push(link);
    }
    Ok(target)
}

fn write_config(path: &Path, value: Option<&str>) -> io::Result<bool> {
    // Only reads are lossy. Never rewrite a file we could not decode.
    let (text, permissions) = match fs::read_to_string(path) {
        Ok(text) => (
            text.replace("\r\n", "\n").replace('\r', "\n"),
            Some(fs::metadata(path)?.permissions()),
        ),
        Err(e) if e.kind() == io::ErrorKind::NotFound => (String::new(), None),
        Err(e) => return Err(e),
    };
    let updated = config_text(&text, value);
    if updated == text {
        return Ok(false);
    }

    let target = target_path(path)?;
    let parent = target.parent().unwrap();
    fs::create_dir_all(parent)?;
    // New files follow the caller's umask. Existing modes survive replacement.
    let mut temp = tempfile::Builder::new()
        .permissions(fs::Permissions::from_mode(0o666))
        .tempfile_in(parent)?;
    temp.write_all(updated.as_bytes())?;
    if let Some(permissions) = permissions {
        temp.as_file().set_permissions(permissions)?;
    }
    temp.persist(target)?;
    Ok(true)
}

fn why(error: io::Error) -> String {
    // Report only the error class and OS message, never file contents.
    if error.kind() == io::ErrorKind::InvalidData {
        return "UnicodeDecodeError".into();
    }
    let class = match error.raw_os_error() {
        Some(libc::EISDIR) => "IsADirectoryError",
        Some(libc::ENOTDIR) => "NotADirectoryError",
        Some(libc::ENOENT) => "FileNotFoundError",
        Some(libc::EEXIST) => "FileExistsError",
        Some(libc::EPERM | libc::EACCES) => "PermissionError",
        _ => "OSError",
    };
    let description = error.to_string();
    let reason = description.split(" (os error ").next().unwrap_or_default();
    format!("{class}: {reason}")
}
