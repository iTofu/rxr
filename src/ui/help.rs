use std::env;
use std::path::{Path, PathBuf};

use crate::storage::state_dir;

use super::{config::config_path, tilde, zh};

pub fn help() {
    // Retain the path used to start rxr, including Homebrew's opt symlink.
    let invoked = env::args_os().next().map(PathBuf::from).unwrap_or_default();
    let executable = if invoked.components().count() > 1 {
        std::path::absolute(&invoked).unwrap_or(invoked)
    } else {
        env::current_exe().unwrap_or(invoked)
    };
    let code = tilde(
        &executable
            .parent()
            .unwrap_or(Path::new("/"))
            .to_string_lossy(),
    ) + "/";
    let state = tilde(&state_dir().to_string_lossy()) + "/";
    let config = tilde(&config_path().to_string_lossy());
    if zh() {
        eprintln!(
            r#"rxr — 接回 Rex 窗格里的 agent 会话（Claude Code / agy / Codex / Copilot CLI / Pi / opencode）

  rxr               列出这个窗格的记录，并把最新一条 agent 会话的接回命令预填到命令行
  rxr N             预填第 N 条（1 是最新的一条）
  rxr -a            列出所有窗格的记录，包括已经关掉的（保留 90 天）
  rxr resume <ID>   接回会话：先查它是不是已经在别处运行，在运行就拒绝；
                    否则回到启动时的目录，执行 agent 自己的接回命令
                    （claude --resume / codex resume / agy --resume / copilot --resume= / pi --session / opencode -s）
  rxr config        列出设置：当前值，以及它来自配置文件还是默认值
  rxr config get 键 | set 键 值 | unset 键
                    读取或修改设置；目前只有一个：lang = auto（跟随系统语言）| en | zh
  rxr setup         Homebrew 安装用：加上 agent 的 hook 和 ~/.zshrc 那一行（加 --remove 是撤掉它们）
  rxr -h            显示这段说明
列表和终端一样旧的在上、新的在下，最新的一条（#1）紧挨着提示符。
同一个会话在一个窗格里跑过多次只占一行，后面的「×N」是次数。
时间是本地时间，格式 MM-DD HH:MM:SS，例如 11-28 16:33:21。

Rex Server 意外重启后，新 shell 的第一个提示符上方会按这个窗格最后跑的是什么来提示：
  最后是 agent，被打断 → 预填接回命令（每次重启都填），并写进历史（只写一次）
  最后是 agent，已退出 → 只写进历史；状态不明 → 只提示
  最后是普通命令       → 列出最近的 3 条命令（旧在上、新在下），更早的 agent 会话只提一行，
                         不预填、不写历史；看起来含密钥的命令只显示程序名
直接敲的 claude --resume / agy -r / agy --resume / agy --conversation / codex resume / copilot --resume /
pi --session / opencode -s <ID> 也会被认出来，不用等 agent 自己报上会话。
记录在 {state}，脚本在 {code}，设置在 {config}。"#
        );
    } else {
        eprintln!(
            r#"rxr — resume the agent sessions of Rex panes (Claude Code / agy / Codex / Copilot CLI / Pi / opencode)

  rxr               list this pane's entries and prefill the resume command of its newest agent session
  rxr N             prefill entry N (1 is the newest)
  rxr -a            list the entries of all panes, closed ones included (kept for 90 days)
  rxr resume <ID>   resume a session: refuse if it is already running somewhere else;
                    otherwise go back to its launch directory and run the agent's own resume command
                    (claude --resume / codex resume / agy --resume / copilot --resume= / pi --session / opencode -s)
  rxr config        list the settings: value, and whether it comes from the config file or is the default
  rxr config get KEY | set KEY VALUE | unset KEY
                    read or change a setting; the only one so far: lang = auto (follow the locale) | en | zh
  rxr setup         Homebrew install: add the agent hooks and the ~/.zshrc line (--remove: take them out again)
  rxr -h            show this help
Lists read like a terminal: oldest on top, newest at the bottom; the newest (#1) sits right above the prompt.
A session run several times in one pane takes one row; "×N" after it is the count.
Times are local, MM-DD HH:MM:SS, e.g. 11-28 16:33:21.

After an unexpected Rex Server restart, the first prompt of the new shell says what the pane ran last:
  an agent, interrupted  → prefill the resume command (on every restart) and add it to history (once)
  an agent, exited       → only add it to history; state unknown → only a hint
  a plain command        → list the last 3 commands (oldest on top), with one line for an earlier agent
                           session; nothing prefilled, nothing added to history; commands that look like
                           they hold a secret show only the program name
Typed claude --resume / agy -r / agy --resume / agy --conversation / codex resume / copilot --resume /
pi --session / opencode -s <ID> are recognized as well, without waiting for the agent to report its session.
Records: {state}   Scripts: {code}   Settings: {config}"#
        );
    }
}
