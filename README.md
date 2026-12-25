# rxr

Per-pane session history and prefilled resume commands for [Rex](https://www.superlogical.com/) server restarts — never auto-runs.

English | [中文](README.zh-CN.md)

![rxr in a Rex pane: an agent is working, the Rex server restarts, the new shell fills in the resume command, Enter brings the session back](docs/demo/rxr.gif)

When the Rex server restarts (Restart Server, a server update, a crash, or a Mac reboot), your panes and layout come back, but the programs in them do not. On the first prompt back, rxr shows what was running: for an interrupted **Claude Code, Codex, Antigravity CLI (`agy`), Copilot CLI, Pi, or opencode** session, it prefills the resume command; when a pane's last activity was plain shell commands, it lists the last 3 without prefilling. rxr never runs anything by itself — you read the command and press Enter.

Works alongside [Rex's built-in restore](https://www.superlogical.com/rex/docs/features/session-restore): covers agents that don't report OSC 7577 yet, keeps per-pane history, and stays quiet in panes Rex already restored. *(Restarting only the Rex app client keeps your shells alive, so there is nothing to restore.)*

```sh
brew install iTofu/tap/rxr
rxr setup   # preview first with: rxr setup --dry-run
```
*Requires **zsh** in Rex panes and `rex` on `PATH`. [Full install](#install) · [Uninstall](#uninstall)*

## What it looks like

A pane that was running Claude Code when the Rex server restarted (session IDs shortened here):

```text
── Before Rex restarted, this pane was running ─────────────
  Claude Code  session 3f2a9c1e  interrupted by restart  (last seen 11-28 14:40:12)
  command  claude
  dir      ~/code/app
  last in  ~/code/app/src
  The resume command is filled in: Enter resumes, Ctrl-C clears it. More: rxr
$ rxr resume 3f2a9c1e-…  # claude --resume 3f2a9c1e-…
```

A pane whose last activity was plain commands. Nothing is pre-filled; an older agent session gets one line:

```text
── Before Rex restarted, recent commands in this pane ──────
  Earlier: Claude Code session 3f2a9c1e ×2 (interrupted); type rxr to see it
  dir    ~/code/app
  11-28 16:03:20  finished                npm run build
  11-28 16:04:47  finished                git status ×2
  11-28 16:05:31  interrupted by restart  npm run dev
$
```

`rxr` lists what this pane ran. The newest entry is at the bottom, right above the prompt, and is number 1:

```text
$ rxr
  #  time            type         state        what                 dir
  4  11-28 13:16:40  command      exited       git pull             ~/code/app
  3  11-28 13:18:22  Claude Code  exited       session 8b71d04a     ~/code/app
  2  11-28 13:33:05  command      exited       npm test ×3          ~/code/app
  1  11-28 13:35:51  Claude Code  interrupted  session 3f2a9c1e ×2  ~/code/app  ← prefilled
  Last recorded: Claude 11-28 13:35:51 · agy never · Codex never · Copilot never · Pi never · opencode never
$ rxr resume 3f2a9c1e-…  # claude --resume 3f2a9c1e-…
```

Sessions you quit on purpose also stay in the list. Type `rxr` in the same pane to prefill the latest available session, even after running other commands. Press Enter to resume.

## What rxr records

| What ran in the pane | Recorded as | After a server restart |
| --- | --- | --- |
| Claude Code, Codex, Antigravity CLI, Copilot CLI, Pi, opencode | the agent, with its session ID | The banner says the session was interrupted and the resume command is prefilled. |
| Other agent CLIs rxr knows: `aider`, `gemini`, `goose`, `amp`, `crush`, `cursor-agent`, `droid`, `kimi`, `qwen` | the agent, by name, without a session ID | The banner says it was interrupted and shows its command and directory. Nothing is prefilled. |
| Any other command | a plain command | The banner lists the last 3, interrupted ones marked. Never prefilled. |

The command's first word decides, so `npx opencode` counts as a plain command. An agent that reports its session (the first row) turns the entry into that session whatever was typed. `opencode` and `copilot` are known by name too: a run of theirs that reports no session, such as `copilot -p`, is recorded as in the second row. `pi` is not known by name, since other programs are called `pi` too: it counts as Pi once Pi reports its session.

## Behavior

- **Pre-fill, never run.** The resume command goes onto the command line (and once into shell history). Some tools type the resume command and run it for you. rxr stops before Enter: after a restart you may not want the old session back, and running a command by accident costs more than pressing one key.
- **What the pane did last decides the banner.**
  - An interrupted agent session: its resume command is pre-filled, on every restart.
  - An agent that exited normally: the resume command only goes into history (press ↑).
  - An agent rxr can't tell was interrupted: a hint only.
  - An agent without a session ID: its command and directory, plus one line for an older session that can be resumed, if the pane has one; nothing is pre-filled.
  - A plain command: the last 3 commands, plus one line for an earlier agent session (one that can be resumed, if there is one); nothing is pre-filled.

  Nothing is pre-filled for a session that was resumed later in another pane, and there is no banner for a session the agent has since deleted.
- **Repeats collapse.** The same session, or the same command line in the same directory, takes one row with a `×N` count.
- **Newest at the bottom.** Lists read like a terminal: oldest on top, newest right above the prompt. Entry 1 is the newest. Times are local and shown to the second (`MM-DD HH:MM:SS`).
- **Avoiding duplicate resumes.** Different sessions can resume concurrently. For the same session, `rxr resume` checks for a live owner under a lock, even when one shell uses a prefix and another uses the full ID. It stops if it cannot get a required lock. Ctrl-C during the check or handoff restores the previous history and returns 130. If an agent reuses a PID, rxr checks the newest record for that agent and PID.
- **Codex resume.** When only the shared Codex server holds the session, rxr calls `codex resume` directly. Previously, rxr waited up to 90 seconds for the server to release the session. rxr checks recorded terminals, explicit resumes by ID and independent writers. It may miss a client connected through the shared server without a terminal record. For Copilot CLI, Pi and opencode, the check relies on rxr's own records.
- **Typed resumes count.** `claude -r` / `--resume <ID>`, `codex resume <ID>`, `agy -r` / `--resume` / `--conversation <ID>`, `copilot -r` / `--resume <ID>`, `pi --session <ID>` and `opencode -s` / `--session <ID>` typed at the prompt are recognized as that session right away, before the agent reports it: `rxr resume` in another pane refuses it at once.
- **Not inside tmux or screen.** A tmux or screen session started from a Rex pane inherits that pane's ID, which would be wrong for its own panes, so rxr records nothing and shows nothing there.
- **Language.** English by default, Chinese when the first non-empty one of `LC_ALL`, `LC_MESSAGES`, `LANG` starts with `zh`. `rxr config set lang en` or `zh` overrides the locale (see [Configuration](#configuration)); the banner, `rxr` and the installer all follow it. Colors are off when `NO_COLOR` is set or stderr is not a terminal.

## Requirements

- [Rex](https://www.superlogical.com/rex/docs/installation), with the `rex` CLI on `PATH`. rxr uses it for pane names in `rxr -a` and for the daily cleanup of closed panes.
- zsh as the shell in your Rex panes.
- On Linux, `ps` and `lsof` (used to check whether a session is still running). On macOS rxr asks the system directly.
- Building from source requires Rust 1.80+ with Cargo, `make` and a C compiler for the bundled SQLite.
- CI covers macOS, Ubuntu and a Debian 13 container. Live Rex Server restart testing runs on macOS.
- For agent sessions, any of the supported agents. rxr adds a hook to each agent's own config:

| Agent | Config file | Hook events |
| --- | --- | --- |
| [Claude Code](https://claude.com/product/claude-code) | `~/.claude/settings.json` (`$CLAUDE_CONFIG_DIR/settings.json` when set) | `SessionStart`, `SessionEnd` |
| [Codex](https://github.com/openai/codex) | `~/.codex/hooks.json` (`$CODEX_HOME/hooks.json` when set) | `SessionStart`, `SessionEnd` |
| [Antigravity CLI](https://antigravity.google/cli) | `~/.gemini/config/hooks.json` | `SessionStart`, `PreInvocation` |
| [Copilot CLI](https://github.com/github/copilot-cli) | `~/.copilot/hooks/rxr.json` (under `$COPILOT_HOME` when set), a hook file of rxr's own | `SessionStart`, `SessionEnd` |
| [Pi](https://github.com/earendil-works/pi) | `~/.pi/agent/extensions/rxr.ts` (under `$PI_CODING_AGENT_DIR` when set), an extension of rxr's own | `session_start`, `session_shutdown` |
| [opencode](https://opencode.ai) | `$OPENCODE_CONFIG_DIR` (else `$XDG_CONFIG_HOME/opencode`, default `~/.config/opencode`): `plugins/rxr/tui.ts` (rxr's own file, auto-discovered by 2.x) and, for 1.x, an entry in `tui.json` (`tui.jsonc` when that is the only one) pointing at `~/.local/share/rxr/rxr-opencode.ts` (with Homebrew, `$(brew --prefix)/opt/rxr/libexec/rxr-opencode.ts`) | the session the TUI shows, and its exit |

The installer skips an agent whose directory (`~/.claude`, `~/.codex`, `~/.gemini/antigravity-cli`, `~/.copilot`, `~/.pi/agent`, `~/.config/opencode`) does not exist. Run it (or `rxr setup`) again after installing that agent.

Codex ignores new hooks until you approve them: after installing, open Codex, run `/hooks`, and approve the rxr entries. The installer reminds you whenever it changes the Codex hooks.

When Codex runs through a shared server, rxr matches interactive terminals by working directory, including `-C` and `--cd` paths with spaces. If several terminals match, rxr queries Rex's `program_resume_records` in the background. A new session may first report when its first turn ends. While Rex shows a candidate process working or waiting for input without a resume record, rxr listens for resume events and periodically checks again. It records the session only when the PID and session ID in the OSC 7577 reports identify a single pane. rxr builds the resume command from the ID.

When it identifies interactive candidates, rxr saves the full session ID, launch directory and candidate identities in a private file under `$XDG_STATE_HOME/rxr/.pending/` (default `~/.local/state/rxr/.pending/`). A single match normally commits immediately. If a lock times out or the matcher exits early, opening the pane history or running `rxr -a` retries the match against the original clients. When the clients are gone or the reports conflict, `rxr -a` lists the unassigned IDs separately. Use `rxr resume <full session ID>` to choose one explicitly. A pending ID alone never triggers prefill.

Older versions of Codex or Rex may lack these reports. A shared TUI started with `--worktree` may also be hard to locate by directory. If you see only a plain command, run `rxr resume <full session ID>` in the original directory. rxr also recognizes a typed `codex resume <ID>` from the command line.

Copilot CLI, Pi and opencode:

- Copilot CLI: only its interactive UI on a terminal is recorded; `copilot -p` / `--prompt`, `--acp` and its subcommands are not. Copilot CLI runs as a launcher and a child of the same name; rxr records the launcher, the process your shell started.
- Pi: the extension reports only Pi's interactive UI with a saved session, not `--print`, `--mode json` / `rpc` or `--no-session`. A session kept with `--session-dir` is found only when the same directory is set in `PI_CODING_AGENT_SESSION_DIR` or Pi's `sessionDir` setting, and `pi --session <ID>` finds it only that way too. Pi 1.7.0 and later also tell the terminal how to resume themselves (OSC 7577); rxr works alongside that the same way as with Rex's own restore (see below).
- **opencode** 1.x and 2.x work with rxr through the `opencode` command only. Its TUI plugin checks the active root session once a second, including when you view a sub-agent. After migration, 2.x loads `plugins/rxr/tui.ts` and ignores any old `rxr-opencode.ts` entry in `cli.json`.
- **Missing opencode sessions** stay in the list. When a read-only database check confirms a session is missing, `rxr` skips it and `rxr N` reports the missing entry. `rxr resume` checks again before launch because opencode 2.x can create a new session with a missing ID. An unreadable database alone leaves the result unknown. `OPENCODE_DB=:memory:` disables disk lookup.
- `/new`, `/clear`, `/resume` and the like in the same process move the pane's entry to the new session.

## Install

### Homebrew

```sh
brew install iTofu/tap/rxr
rxr setup
```

Homebrew keeps the runtime files under `$(brew --prefix)/opt/rxr/libexec/`. `rxr setup` adds the `~/.zshrc` line and configures the installed agents using that stable path. It copies the Pi extension and the opencode 2.x plugin into the agents' own directories. Preview the changes with `rxr setup --dry-run`. Running it again changes nothing. Open a new shell in a Rex pane to start recording.

> **Coming from `make install`?** Run `make uninstall` in the clone first, then open a new shell (or type `command rxr setup` above): the `rxr` function an open shell already loaded belongs to the old install and doesn't know `setup`. Use one install method at a time. Both keep their record of what they wrote in the same file, so either one's uninstall also takes out the hooks and the `~/.zshrc` line the other wrote.

### From a clone

The core and installer share one native Rust executable, `rxr-core`. It includes SQLite for read-only checks of opencode sessions.

```sh
git clone https://github.com/iTofu/rxr
cd rxr
make install
```

`make install` runs `cargo build --release --locked`, then calls `target/release/rxr-core install`. To preview the changes first, run `make dry-run`. It also builds `rxr-core` and passes `--dry-run` to the installer.

- The installer copies `rxr-core`, `rxr.zsh` and the opencode 1.x plugin `rxr-opencode.ts` to `~/.local/share/rxr/` (`$XDG_DATA_HOME/rxr`).
- It appends one line ending in `# rxr` to `~/.zshrc` (`$ZDOTDIR/.zshrc` when `ZDOTDIR` is set in the environment or by `~/.zshenv`). The line sources `rxr.zsh` in interactive shells inside a Rex pane.
- It adds the hook entries listed above. For Claude Code and Codex it adds only its own handlers. Yours stay as they are, even in the same group. For Antigravity CLI it adds a group of its own named `rxr`. For opencode it writes `plugins/rxr/tui.ts` (auto-discovered by 2.x, without touching `cli.json`) and appends one entry to the `plugin` list in `tui.json(c)`, keeping your plugins' order. It skips creating `tui.json` when `cli.json` exists and neither `tui.json` nor `tui.jsonc` does. Copilot CLI's hook file, Pi's extension and opencode's `plugins/rxr/tui.ts` are files of rxr's own, written whole (with the path of the installed `rxr-core` in them). A file of that name that rxr did not write is left alone.

It is safe to run again. Before changing a config file it copies it to `~/.local/state/rxr/.backups/` and prints the copy's path. A JSON file it changes is written back with two-space indentation; its keys and values, and their order, stay as they were. Its output names files and keys, never their content. A config file that is not valid JSON, or not shaped as expected, is left untouched.

Open a new shell in a Rex pane to start recording.

### Upgrade

After a Homebrew upgrade, run `rxr setup` to refresh the hooks and the copies of the Pi extension and opencode 2.x plugin.

```sh
brew upgrade rxr && rxr setup
```

If the Codex hook commands stay the same, your existing approval still applies.

For a source install, run these commands in your clone.

```sh
git pull && make install
```

`make install` upgrades a source install in place, including the Python version. If your scripts call `python3 install.py`, switch to `make install`, `make dry-run` or `make uninstall`. It replaces `rxr-core` at the same path and removes the old Python modules. Your pane history, pending Codex records, settings and backups stay where they are.

Open a new shell in Rex to load the updated zsh hooks. Existing shells pick up the new `rxr-core` on the next call. Restart Pi and opencode to load their updated plugins.

## Usage

```text
rxr               list this pane's entries and prefill the newest available agent session
rxr N             prefill entry N if available (1 is the newest)
rxr -a            list the entries of all panes, closed ones included (kept for 90 days)
rxr resume <ID>   check whether the session is already running
                  and run the agent's resume command in the launch directory if available
                  (claude --resume / codex resume / agy --resume / copilot --resume= / pi --session / opencode -s)
rxr config        list the settings: value, and whether it comes from the config file or is the default
rxr config get KEY | set KEY VALUE | unset KEY
                  read or change a setting
rxr setup         Homebrew install: add the agent hooks and the ~/.zshrc line (--remove: take them out again)
rxr -h            show this help
rxr -V            print the version
```

- `rxr resume` accepts a unique prefix of at least 8 characters. Lists and restart banners normally show 8 characters (12 for opencode). When different session IDs share a short ID across any panes, rxr shows the full IDs even in a single pane. For an unrecorded full ID, rxr searches the supported agents' session stores.
- The agent runs in its launch directory; your shell's current directory does not change. A Claude Code session moved with `/cd` resumes in the directory it is in now, read from Claude Code's own transcript of the session. If the directory is gone, rxr says so and uses the current directory.
- The pre-filled line (and the history line) is `rxr resume <ID>  # <native command>` only when zsh's `interactivecomments` option is set. Without it, zsh would take the comment as part of the command, so the line is just `rxr resume <ID>`.
- `Last recorded` shows the last time each agent's hook successfully wrote a session record. For Codex, check `/hooks` if it keeps showing `never`.
- Exit status: 0 when there is nothing to list or prefill; 2 for a bad argument (no such entry, an ambiguous ID prefix, an unknown setting); 1 when the entry or session can't be resumed (no session ID, not found, already running), or when `rxr config set` / `unset` can't write the config file; 130 when you cancel `rxr resume` with Ctrl-C.

## Configuration

Settings live in `~/.config/rxr/config` (`$XDG_CONFIG_HOME/rxr/config`): one `key = value` per line; `#` starts a comment. Change them with `rxr config`, or edit the file by hand.

```sh
rxr config                 # lang = auto  (default; one of: auto | en | zh)
rxr config set lang zh     # Chinese, whatever the locale says
rxr config get lang        # zh
rxr config unset lang      # back to the default
```

| Key | Values | Default |
| --- | --- | --- |
| `lang` | `auto` (follow the locale), `en`, `zh` | `auto` |

A key the file does not set, or sets to a value rxr doesn't know, has its default. `rxr config set` refuses unknown keys and values. It replaces the key's line in place and keeps your other lines and comments. The file is written atomically, and its directory is created if needed.

## How it works

- `rxr.zsh` adds a zsh `preexec` and `precmd` hook. Before a command runs, it is written to the pane's record as running; when the prompt comes back, its exit status is filled in.
- Agent hooks call `rxr-core hook <agent> <start|end>` to record the session ID, process and launch directory for interactive sessions. Sub-agents and batch jobs are skipped. The core logs hook exceptions in `.hook-log` with the time and error type. Pi and opencode stop a hook process after 3 seconds and wait for it to exit before sending the next report.
- Rex's `REX_BLOCK` identifies the pane. Its record in `~/.local/state/rxr/<pane id>` (`$XDG_STATE_HOME/rxr`) holds up to 10 entries, including the newest 3 plain commands and any still running. Ordinary shell and hook updates can proceed after a short lock timeout. A resume requires the lock.
- On the first prompt of a new shell, if the shell that wrote the pane's last entry is gone, rxr treats it as a restart and prints the banner. After a reboot, another process can have that shell's PID, so rxr also compares its start time with the entry.
- Each new interactive Rex shell holds a lock on a private `.shell-<pid>` file. This identifies the pane even if its last command drops out of history. For shells opened before the upgrade rxr reads the original shell rows.
- Once a day, `rxr-core gc` asks Rex which panes still exist. The record of a closed pane is deleted 90 days after rxr first sees it closed. Pane history cleanup requires a reachable Rex server. The same daily run removes stale shell markers and expires pending IDs after 90 days, even offline.

What an entry stores: start and last-update time, state, exit status, agent or `cmd`, session ID, shell and agent process IDs, launch directory (and Claude Code's last directory), the command line as typed (up to 300 characters) and a repeat count.

**Privacy.** Records stay on this machine; rxr makes no network requests. The state directory is private (`700`) and each record file is `600`. Commands that start with a space are not recorded, whatever your `HIST_IGNORE_SPACE` setting is, and neither are commands that match `$HISTORY_IGNORE`. A command that looks like it holds a secret is stored as `<program> [hidden]`: only the program name is written to disk. "Looks like" means it contains `token`, `key`, `secret`, `password`, `passwd`, `auth` or `bearer` anywhere, in any case (so `--author` counts), or a run of 20 or more letters and digits outside a UUID or an opencode session ID (an ID counts only on its own, not as part of a longer run of letters and digits). An agent started with a leading space is still recorded by its hook, under its session ID, without the command line.

## Working with Rex's built-in restore

Rex can restore commands that agents report through signed OSC 7577 sequences. Rex's trust rules determine whether a command runs automatically. Claude Code reports through hooks installed by `rex skill setup`, Pi reports from 1.7.0 onward, and Codex CLI 0.177.4 reports eligible saved local sessions. rxr can use the reported PID and session ID to identify a pane even when Rex requires confirmation to run the command. rxr keeps per-pane history and prefills commands for you to run by pressing Enter.

Rex 1.0 and later run restore commands as scheduled jobs in the new shell. Earlier versions use `rex-run`. rxr records both and suppresses its banner in that pane. If you interrupt a restored agent with Ctrl-C and type another command immediately, rxr records the interrupted command's exit status first.

## Uninstall

With Homebrew:

```sh
rxr setup --remove
brew uninstall rxr
```

`rxr setup --remove` takes out what `rxr setup` added, the same way as below, and leaves the runtime files for `brew uninstall`. Preview it with `rxr setup --remove --dry-run`.

From a clone:

```sh
make uninstall
```

To preview removal, run `make build` followed by `target/release/rxr-core install uninstall --dry-run`.

- `make uninstall` removes the three runtime files, the `~/.zshrc` line, rxr's own hook handlers and opencode `plugin` entry, and rxr's own files (Copilot CLI's `hooks/rxr.json`, Pi's `extensions/rxr.ts`, opencode's `plugins/rxr/tui.ts`). A config file or directory the installer created and that is now empty is deleted.
- Uninstall checks the current directories and those saved in the install manifest for Claude Code, Codex, zsh, Copilot CLI, Pi and opencode. After changing `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `ZDOTDIR`, rerun `rxr setup` or `make install` in the new environment. For installs before 0.1.2, rxr can recover an old Claude or zsh directory from the manifest only if it created `settings.json` or `.zshrc` there. Check pre-existing files in unrecorded directories for leftover rxr entries.
- An unreadable or invalid install manifest stops setup, installation and removal until repaired. Uninstall leaves files owned by others in place and reports them. It preserves a pre-existing opencode `plugin` list even if it ends up empty.
- If a config file can't be cleaned (for example, it is not valid JSON), uninstall names it, keeps the copied files and exits with an error. Remove rxr's entries from it yourself and run uninstall again.
- Your records and config backups stay in `~/.local/state/rxr/`, and uninstall prints where they are; delete that directory yourself if you want them gone.
- Your settings file `~/.config/rxr/config` is never touched; uninstall says so.

## Contributing

`make test` runs the Rust unit and black-box tests with `cargo test --release --locked`. The restart tests use `tmux` and the plugin tests use Node.js.

Bug reports, fixes, and support for more agent CLIs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
