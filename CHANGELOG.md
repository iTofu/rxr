# Changelog

## Unreleased

- Homebrew: `brew install iTofu/tap/rxr`, then `rxr setup` adds the `~/.zshrc` line, the hook
  entries and rxr's plugin files, which Homebrew's install step can't write to your home. They
  point at `$(brew --prefix)/opt/rxr/libexec/`, which stays the same across versions, so after
  `brew upgrade rxr` they keep working and Codex doesn't ask to approve its hooks again.
  Started from the versioned `Cellar/` directory instead, it stops and names the `opt/` path.
  `rxr setup` is safe to run again (and should be, after each upgrade); `rxr setup --remove` takes out what it added before
  `brew uninstall rxr`, and leaves the scripts to Homebrew. Underneath are two new installer
  commands: `install.py build DEST CODE` (the formula's build step) and `install.py setup
  [--remove]`. The formula draft is `packaging/homebrew/Formula/rxr.rb`. `make install` and
  `make uninstall` write and remove exactly what they did before.
- `rxr.zsh` names `rxr-core` through the path it was sourced from, without resolving symlinks,
  so a shell that is already open keeps working after `brew upgrade` deletes the old version.
- Copilot CLI, Pi and opencode (1.x and 2.x): their sessions are recorded with their
  IDs, and an interrupted one gets `copilot --resume=<ID>`, `pi --session <ID>` or
  `opencode -s <ID>` prefilled. The installer adds, for each agent that is installed, Copilot
  CLI's hook file `~/.copilot/hooks/rxr.json`, Pi's extension `~/.pi/agent/extensions/rxr.ts`,
  or opencode's TUI plugin (`plugins/rxr/tui.ts` for 2.x auto-discovery without touching
  `cli.json`, and an entry in `tui.json(c)`'s `plugin` list for `~/.local/share/rxr/rxr-opencode.ts`
  for 1.x unless it is a pure 2.x directory, under `$OPENCODE_CONFIG_DIR` when set); uninstall takes
  them back, from the directories install wrote to whatever the environment says then. It keeps a
  `plugin` list that was there before (even an empty one), and skips a `hooks/rxr.json`,
  `extensions/rxr.ts` or `plugins/rxr/tui.ts` that rxr did not write, with a note. The Claude Code,
  Codex and agy hook entries are unchanged. Non-interactive runs (`copilot -p`, `--acp`, Pi's print,
  json and rpc modes, `--no-session`) are not recorded. Before a session is offered, rxr checks that
  the agent still has it: Copilot CLI's session directory, Pi's session file, or opencode's database
  (read-only `session_v2` check when present, falling back to `session` for 1.x).
- A new session in the same agent process (`/new`, `/clear`, `/resume`, `/fork`) moves the pane's
  entry to it for every agent, and an entry the agent's hook had marked "state unknown" is running
  again. So is one whose session reports its start again right after its end, as opencode 2.x does
  when it reloads its plugins. Before, only Claude Code's entries followed the new ID.
- An agent that runs as a launcher and a child of the same name (Copilot CLI; opencode installed
  with npm) is recorded as the launcher, the process the pane's shell started. A `copilot -p` that
  the TUI runs itself is not the TUI. For other agents a same-name parent is a nested run, as before.
- Agents run by `node` are recognized by their script on macOS too, where `ps` shows node with
  its path: Pi, and npm installs of Claude Code, opencode and Copilot CLI. The script is the first
  word that is not an option or an option's value (`node --require x script`), and a package counts
  only as whole directories (`@github/copilot`, not `@github/copilot-language-server`).
- A typed `pi` is a plain command until Pi reports its session: other programs are called `pi` too.
- Typed `copilot -r` / `--resume <ID>`, `pi --session <ID>` and `opencode -s` / `--session <ID>`
  count as that session right away, before the agent reports it, so `rxr resume` in another pane
  refuses it at once. An opencode session ID (`ses_…`) is not taken for a secret.
- A refused `rxr resume` in a pane with nothing else recorded leaves the pane's record empty
  instead of rewriting it with a blank line.
- `rxr resume <ID>` also finds a session rxr never recorded in Copilot CLI's, Pi's and opencode's
  own stores. Lists show 12 characters of an opencode ID: its first 8 are the same for a while.
- An agent's end hook no longer needs the agent to be alive: Pi's and opencode's report can
  outlive them.
- `rxr resume <ID>` waits instead of refusing when the only holder of a Codex session is Codex's
  shared background process, which keeps a session for about a minute after its TUI is gone (say,
  right after a Rex restart, when the prefilled resume line is run). It polls every second for up to
  90 seconds under one status line, then resumes; Ctrl-C cancels (exit status 130). A session running
  in a TUI or agent is still refused at once. A hold that outlasts the wait is refused too, saying the
  session may be open in Codex somewhere else.
- Two shells that run `rxr resume` on the same session at the same time no longer both resume it:
  the second sees the first one's claim and refuses. A session another pane's shell is running
  (`rxr resume`, or a typed `codex resume <ID>` whose TUI has not reported yet) is refused at once,
  without the 90-second wait for Codex's background process.
- The shell and the agent hooks no longer undo each other's changes to a pane's record: each write
  takes the pane's lock file (`.lock-<pane id>`, next to the record) and goes on without it after a
  second or two. Pi's and opencode's reports go one at a time, so a quick `/new` can't end with the
  pane on the older session.
- A session ID inside a longer run of letters and digits no longer keeps a command from being hidden
  as a likely secret: a UUID counts only on its own, and so does an opencode ID (`X:ses_` and 30
  characters is hidden, say).
- A refused or cancelled `rxr resume` leaves no entry. Before, it became the pane's newest command,
  so the next banner listed commands instead of prefilling the interrupted session.

## 0.1.0 - 2026-11-28

First release.

- Records, per Rex pane (`REX_BLOCK`), the agent sessions it runs (Claude Code, Codex and Antigravity
  CLI (`agy`)) and its recent shell commands: agent hooks plus zsh `preexec` / `precmd`, one small file per pane, at most
  10 entries, kept for 90 days after the pane closes.
- After a Rex Server restart, the first prompt of the pane's new shell says what ran last:
  - an interrupted agent: its resume command is prefilled (on every restart) and added to history once;
  - an agent that exited: the resume command goes to history once;
  - an agent in an unknown state: a hint only;
  - an agent without a session ID: its command and directory, and one gray line for an older
    session that can be resumed, if any; nothing prefilled;
  - a plain command: the last 3 commands, oldest on top, and one gray line for an earlier agent
    session (one that can be resumed, if there is one); nothing prefilled, nothing added to history.
  Nothing is ever run without the user pressing Enter.
- `rxr`, `rxr N`, `rxr -a`: lists read oldest on top, newest (#1) right above the prompt. An empty
  list, or nothing to prefill, exits 0; a bad argument or an entry that can't be resumed does not.
- `rxr resume <ID>`: refuses to resume a session that is already running and says where it runs;
  otherwise goes back to the launch directory and runs the agent's own resume command.
- The same session, or the same command line in the same directory, takes one row per pane with a
  `×N` count.
- Typed `claude --resume`, `agy -r` / `--resume` / `--conversation`, `codex resume <ID>` are
  recognized as sessions right away.
- Times are shown to the second: `MM-DD HH:MM:SS`.
- Privacy: commands that start with a space or match `$HISTORY_IGNORE` are not recorded; a command
  that looks like it holds a secret is stored as `<program> [hidden]`; the state directory is `0700`,
  its record files `0600`; no network requests.
- Inside tmux or screen started from a Rex pane (inherited `REX_BLOCK`), nothing is recorded or shown.
- `rxr resume` of a Claude Code session moved with `/cd` runs in the directory the session is in now,
  read from Claude Code's transcript.
- The prefilled and history line carries a `# <native command>` comment only when zsh's
  `interactivecomments` is set.
- Codex sessions are matched to a pane through the Codex TUI that runs them: the only interactive one
  (`codex exec` and the like don't count) that starts its sessions in the session's directory (its
  `-C` / `--cd`, else its working directory), even when it is the only TUI open, since sessions started
  remotely from ChatGPT share the same background process. Known limitation: when no TUI or more than
  one matches, or the TUI was started with `--worktree`, the session is not recorded.
- Works next to Rex's own Claude restore (its `rex-run` wrapper shell is recognized).
- English by default, Chinese when `LC_ALL` / `LC_MESSAGES` / `LANG` says `zh`.
- Settings in `$XDG_CONFIG_HOME/rxr/config` (`key = value`, `#` comments), changed with `rxr config`,
  `rxr config get|set|unset KEY [VALUE]`. The only key so far is `lang` = `auto` | `en` | `zh`; it wins
  over the locale, and rxr, its banner and the installer all follow it. `set` refuses unknown keys and
  values, rewrites the file atomically and keeps its other lines and comments.
- `install.py` (`make install`, `make uninstall`, `make dry-run`; `--dry-run` previews either):
  idempotent; needs Python 3.9+; adds and removes only its own hook handlers, leaving the user's
  handlers alone; backs configs up under the state directory before editing them and prints where;
  never prints their content; respects `ZDOTDIR` and `CLAUDE_CONFIG_DIR`. Uninstall keeps the scripts
  and exits with an error while a config file it could not clean may still hold rxr's entry, and never
  touches the settings file. Codex hooks are left for the user to approve once in `/hooks`.
- The installed `rxr-core` is pinned to a Python in its first line: the one running the installer, or
  `install.py --python PATH` (`make install PYTHON=PATH`), taken as written, symlinks not followed.
  Hooks then work in a project whose `python3` shim names a version that is not installed. The hook
  commands in the agents' configs stay the same.
