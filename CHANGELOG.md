# Changelog

## 0.3.2 - 2026-12-25

- On macOS, sessions of agents that run in a sandbox are now recorded. macOS
  refuses to start `ps` there, so rxr could not tell which pane they were in.
  rxr now asks the kernel and no longer runs `ps` or `lsof` on macOS.
- After a reboot, a pane still gets its banner and prefilled command when another
  process has taken the old shell's PID. A reused PID also no longer makes
  `rxr resume` report the session as already running.
- The prompt no longer stalls for a full second when an agent's hook is updating
  the pane's record at that moment (zsh 5.9 and later).
- `rxr`, `rxr resume`, the restart banner and the agent hooks respond faster,
  most of all with a long history. On a busy Mac with records of 1,800 panes,
  the median Codex hook went from 338 ms to 12 ms, the check before
  `codex resume` from 120 ms to 36 ms, and the one before `claude --resume`
  from 53 ms to 30 ms.
- Codex sessions and hooks under `$CODEX_HOME` are supported.

After `brew upgrade rxr`, run `rxr setup`. For a source install, run
`make install`. Open a new shell to load the updated zsh integration.

## 0.3.1 - 2026-12-18

- A shell with `errexit` enabled now finishes loading rxr when the state
  directory already has private permissions.
- The CLI tests, benchmark driver, demo tools and Homebrew archive check now
  run in Rust. Only the optional benchmark against the historical v0.2.0
  executable requires Python.
- CI now runs the full test suite and native benchmark workloads on Debian 13
  in addition to Ubuntu and macOS.
- **Source install change.** The `install.py` wrapper has been removed.
  Use `make install`, `make dry-run` or `make uninstall`. For other installer
  arguments, use `cargo run --release --locked -- install ...`.
- To upgrade from a checkout, run `make install`. For Homebrew, run
  `brew upgrade rxr` and `rxr setup`. Open a new shell to load the updated
  zsh integration.

## 0.3.0 - 2026-12-18

- The core and installer now ship as a native Rust executable. Source builds
  require Rust 1.80+ with Cargo and a C compiler. The installed hooks and
  resume commands run without Python.
- Upgrade a source install with `make install`. Existing shell hooks, pane
  history, pending Codex IDs and configuration continue to work. The installer
  removes the old Python modules after publishing the new executable.
- On Homebrew, run `rxr setup` after `brew upgrade rxr`. Open a new shell to
  load the updated integration.

The [measurements and raw samples](https://github.com/iTofu/rxr/blob/v0.3.0/docs/benchmarks/2026-12-18-rust.md)
cover startup, recovery and session lookup on Apple silicon.

## 0.2.0 - 2026-12-18

- Interactive Rex shells now identify their panes independently of command
  history. Even when an older command is merged or removed, a live shell can
  still identify a Codex session. Existing 13- and 14-column histories work.
- rxr saves the Codex ID and original candidates before binding a session.
  A lock timeout or a lost background matcher leaves a recoverable ID.
  History views can retry interrupted matches. Run `rxr -a` to see unassigned IDs and use
  `rxr resume <full session ID>` to recover one explicitly.
- Six agents now share a registry for session lookup, process checks and native
  resume commands. The installer ships the Python modules alongside the core.

After upgrading, open a new Rex shell to enable its lifetime marker. Existing
shells use the previous history-based lookup until they exit.

## 0.1.3 - 2026-12-18

- Codex sessions in the same directory can report their ID after a long first
  turn. rxr now listens for resume events and rechecks while Rex shows a
  candidate working or waiting for input. It verifies the process, pane and
  session again before updating history.
- The background matcher receives the directory from the hook. This fixes
  matching on macOS when the detached process cannot read its working directory.

## 0.1.2 - 2026-12-16

- When only the shared Codex server holds a session open, rxr calls `codex resume`
  directly. Previously, rxr waited up to 90 seconds for the server to release it.
  For terminals sharing a directory, rxr matches the PID and session ID in Rex's
  OSC 7577 reports. Directory matching handles spaces in `-C` and `--cd` paths.
- Lists and restart banners show full IDs when different sessions across panes
  share a short ID. Prefilled commands use the full ID.
- Different sessions can resume concurrently. A full ID and its prefix share
  the same lock. rxr rechecks the prefix under that lock and stops if a required
  lock is unavailable. Full IDs normally need one pane scan. Open-file checks
  target the relevant agent. PID reuse across shells preserves the earlier session.
  Duplicate checks use the newest record for each agent and PID.
- Ctrl-C during resume handoff restores the previous entries. Interrupting a Rex
  restore and immediately typing a command now records the restore's exit status.
  zsh also keeps the final record when its trailing newline is missing.
- Confirmed missing opencode sessions stay listed. rxr skips them during prefill
  and checks again before launch. An unreadable database alone leaves the result
  unknown. `OPENCODE_DB=:memory:` skips disk lookup.
- Uninstall checks current and recorded Claude Code and zsh directories after
  `CLAUDE_CONFIG_DIR` or `ZDOTDIR` changes. Older manifests identify previous
  directories only for `settings.json` or `.zshrc` files the installer created.
  An unreadable or invalid manifest stops installation and removal.
- Claude and rxr state directory names containing glob characters are treated
  literally. Settings after long comment blocks now take effect.
- Pi and opencode terminate a hook that exceeds 3 seconds and wait for it to
  exit before sending the next report.

After `brew upgrade rxr`, run `rxr setup`. For a source install, rerun `make install`
after updating the clone. Existing shells use the updated `rxr-core` on the next
call. Open a new shell to load the zsh hooks and restart Pi and opencode to load
their updated plugins.

## 0.1.1 - 2026-12-04

- Fixed: after Rex 1.0 or later restored an agent session in a pane, rxr's banner and
  `rxr resume` prefill for that same session appeared once the restored agent exited. Rex 1.0
  runs the restored command from a job scheduled after the shell's first prompt hook, which rxr
  took for a pane whose agent had been interrupted. rxr now waits for that job before checking.
  When the job gives the restore up (Rex does when another prompt hook fails at that first
  prompt), the first command typed brings the banner, and the prefill comes at the next prompt.
- Fixed: with `setopt nounset` in `~/.zshrc` before rxr's line, loading rxr stopped at
  "parameter not set" (`XDG_STATE_HOME` when it is not set, or `precmd_functions` when no other
  prompt hook was there yet), so the pane recorded nothing and no banner appeared after a restart.

## 0.1.0 - 2026-11-30

First release.

- rxr remembers, per Rex pane (`REX_BLOCK`), the agent sessions that ran in it and its last few
  shell commands. After a Rex Server restart, the first prompt of each pane's new shell says what
  was there and, for an interrupted agent session, prefills `rxr resume <ID>  # <native command>`.
  Nothing is ever run without the user pressing Enter.
- Claude Code, Codex, Antigravity CLI (`agy`), Copilot CLI, Pi and opencode (1.x and 2.x) are
  recorded with their session IDs, reported by the hooks, extension or plugin the installer adds to
  each agent's own config. Their sessions can be resumed. A new session in the same process (`/new`,
  `/clear`, `/resume`, `/fork`) moves the pane's entry to it.
- Other agent CLIs rxr knows (`aider`, `gemini`, `goose`, `amp`, `crush`, `cursor-agent`, `droid`,
  `kimi`, `qwen`) are recorded by name, without a session ID: the banner shows their command and
  directory and prefills nothing. Any other command is recorded as a plain command.
- What the pane did last decides the banner:
  - an interrupted agent session: its resume command is prefilled (on every restart) and added to
    history once;
  - an agent that exited: the resume command goes to history once;
  - an agent in an unknown state: a hint only;
  - an agent without a session ID: its command and directory, and one line for an older session
    that can be resumed, if any; nothing prefilled;
  - a plain command: the last 3 commands, and one line for an earlier agent session; nothing
    prefilled, nothing added to history.
- `rxr`, `rxr N`, `rxr -a`: lists read oldest on top, newest (#1) right above the prompt. The same
  session, or the same command line in the same directory, takes one row with a `×N` count. Times
  are local, to the second (`MM-DD HH:MM:SS`).
- `rxr resume <ID>` (a unique prefix of 8 or more characters is enough) refuses a session that is
  already running and says where it runs; otherwise it goes back to the session's launch directory
  and runs the agent's own resume command. A Claude Code session moved with `/cd` resumes where it
  is now. A full ID rxr never recorded is looked up in the agents' own session stores.
- For about a minute after a Codex TUI is gone, Codex's shared background process still holds its
  session; `rxr resume` waits for it, up to 90 seconds (Ctrl-C cancels). Of two shells that resume
  the same session at the same time, only one goes ahead. A refused or cancelled resume leaves no
  entry.
- Typed resumes (`claude --resume`, `codex resume`, `agy --resume`, `copilot --resume`,
  `pi --session`, `opencode -s`) count as that session right away, so `rxr resume` in another pane
  refuses it at once.
- Works next to Rex's own restore: a pane Rex restores through its `rex-run` wrapper shell gets no
  banner, and `rxr resume` refuses a session Rex has already brought back.
- Privacy: records stay on this machine and rxr makes no network requests. Commands that start
  with a space or match `$HISTORY_IGNORE` are not recorded; a command that looks like it holds a
  secret is stored as `<program> [hidden]`. The state directory is `0700`, its record files `0600`.
- Inside tmux or screen started from a Rex pane, nothing is recorded or shown.
- English by default, Chinese when the locale says `zh`. Settings live in
  `$XDG_CONFIG_HOME/rxr/config`, changed with `rxr config get|set|unset`; the only key is
  `lang` = `auto` | `en` | `zh`.
- Install with Homebrew (`brew install iTofu/tap/rxr`, then `rxr setup`) or from a clone
  (`make install`). `rxr setup` writes the `~/.zshrc` line and the hook entries, pointing at
  `$(brew --prefix)/opt/rxr/libexec/`, so they survive `brew upgrade rxr`; run `rxr setup` again
  after each upgrade, and `rxr setup --remove` before `brew uninstall rxr`. Both ways are safe to
  run again, preview with `--dry-run`, back up a config file before changing it, and add or remove
  only rxr's own entries. Codex hooks need a one-time approval in Codex's `/hooks`.
- Needs zsh in Rex panes, Python 3.9+, the `rex` CLI, `ps` and `lsof`. Tested on macOS; Linux
  should work but has had less testing.
- Known limitations: a Codex session is recorded only when exactly one interactive Codex TUI starts
  sessions in its directory (never for a TUI started with `--worktree`). For Copilot CLI, Pi and
  opencode, the already-running check relies on rxr's own records, so a session open outside Rex
  can be resumed a second time.
