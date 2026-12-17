mod agents;
mod hooks;
mod install;
mod owners;
mod pending;
mod process;
mod resume;
mod storage;
mod ui;

fn main() -> std::process::ExitCode {
    let argv: Vec<_> = std::env::args_os()
        .skip(1)
        .map(|word| word.to_string_lossy().into_owned())
        .collect();
    let (cmd, args) = match argv.split_first() {
        Some((cmd, args)) => (cmd.as_str(), args),
        None => ("help", &[][..]),
    };
    let status = match cmd {
        "hook" if args.len() == 2 => hooks::hook(&args[0], &args[1]),
        "codex-match" => hooks::codex_match(args),
        "boot" => ui::boot(),
        "ui" => ui::ui(args),
        "resume" => resume::resume(args),
        "config" => ui::config(args),
        "setup" => install::setup(args),
        "install" => install::install(args),
        "gc" => ui::gc(),
        "version" | "-V" | "--version" => {
            println!("rxr {}", env!("CARGO_PKG_VERSION"));
            0
        }
        other => {
            ui::help();
            if matches!(other, "help" | "-h" | "--help") {
                0
            } else {
                2
            }
        }
    };
    std::process::ExitCode::from(status as u8)
}
