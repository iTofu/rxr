# Changelog

## Unreleased

- When only Codex's shared app-server holds a session open, `rxr resume` skips the
  previous wait of up to 90 seconds before calling `codex resume`. It still checks
  for a live terminal or an independent process holding the session.
- When several Codex terminals use the same directory, rxr records the session
  only if the PID and session ID in Rex's OSC 7577 reports match exactly one pane.
- With a full session ID, `rxr resume` normally scans pane records once. With a
  short prefix, rxr resolves it first, then verifies under the session lock that
  it still uniquely identifies the same session. rxr limits open-file checks to
  the relevant agent and lets unrelated sessions resume concurrently.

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
