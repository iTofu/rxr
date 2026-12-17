# Contributing to rxr

Bug reports, fixes, and support for additional agent CLIs are welcome. rxr has one maintainer, so for anything larger than a small fix, open an issue first to check the approach.

## Reporting a bug

Open an issue at <https://github.com/iTofu/rxr/issues> and include:

- **Versions**: rxr (`rxr -V`), Rex, your OS and version, and the agent name and version if a session was involved.
- **Install method**: Homebrew (`brew install iTofu/tap/rxr` and `rxr setup`) or `make install` from a clone.
- **What happened**: what the pane showed after the Rex Server restart, and what you expected instead.
- **Hook log** (when a session was not recorded): the contents of `~/.local/state/rxr/.hook-log` (or `$XDG_STATE_HOME/rxr/.hook-log` if `XDG_STATE_HOME` is set). When a hook fails, it logs the time, a short note on what failed, and the error type — never session IDs, paths, or command lines.

Banners and `rxr` lists display session IDs, command lines, paths, and pane names. Redact anything you do not want public before posting.

## Local development

In v0.3.0, the core and installer compile into one native Rust binary, `rxr-core`. You'll need Rust 1.80+ with Cargo, `make` and a C compiler for the SQLite bundled with `rusqlite`. Pi and opencode load their TypeScript files directly.

`make build` runs `cargo build --release --locked` with the dependencies in `Cargo.lock`. You can run the resulting binary straight from the clone.

```sh
make build
target/release/rxr-core -V
```

### Source layout

| Files under `src/` | What they do |
| --- | --- |
| `main.rs` | Dispatches the `rxr-core` commands. |
| `rxr.zsh` | Records shell commands and exit status, prefills the prompt and runs the resume command on Enter. |
| `storage.rs`, `owners.rs` | Read and write pane history, manage pane and session locks, and identify live shells by their markers. |
| `agents.rs`, `process.rs` | Define agent commands, look up saved sessions and identify running processes. |
| `hooks.rs`, `hooks/`, `pending.rs` | Handle agent reports, match Codex sessions to Rex panes and save pending matches for retry. |
| `resume.rs`, `resume/` | Resolve IDs, check for a live session and hand the native command to zsh. |
| `ui.rs`, `ui/` | Show the restart banner, history and help, manage settings and clean up old records. |
| `install.rs`, `install/` | Install the runtime, configure zsh and agents, and track changes for removal. |
| `rxr-pi.ts`, `rxr-opencode.ts` | Provide the Pi extension and opencode TUI plugin. The installer fills in the path to `rxr-core`. |

### Running tests

The black-box suite needs Python 3.9+, `zsh`, `ps` and `lsof`, plus the `en_US.UTF-8` locale on Linux.

```sh
make test
```

`make test` builds the release binary, checks the syntax of `src/rxr.zsh`, runs the Rust unit tests with `cargo test --release --locked`, then runs `tests/run.py` against the built binary. Set `PYTHON` to choose the interpreter for the black-box tests.

```sh
make test PYTHON=/usr/bin/python3
```

To compare the release binary against the Python baseline, follow the
[benchmark instructions](docs/benchmarks/2026-12-18-rust.md#reproduction).

For full coverage, install both of these tools. The suite skips the corresponding tests when a tool is missing.

- `tests/test_tmux.py` needs `tmux` (kills a `tmux` pane to simulate a Rex Server restart).
- `tests/test_plugins.py` needs Node.js 22.x from 22.18, or 23.6 and later, to run TypeScript directly.

The black-box tests use temporary `HOME` and XDG directories and a stub `rex`. The restart tests run a separate `tmux` server on a private socket.

CI runs `make test` in five environments. Each Python entry below is a separate job.

| Runner | Python |
| --- | --- |
| `macos-latest` | 3.9, latest 3.x, system `/usr/bin/python3` |
| `ubuntu-24.04` | 3.9 |
| `ubuntu-latest` | latest 3.x |

### Trying changes on your machine

```sh
make dry-run
```

`make dry-run` builds the binary and previews the changes. `make install` copies `rxr-core`, `rxr.zsh` and `rxr-opencode.ts` to `~/.local/share/rxr/`, adds one line to `~/.zshrc` and configures each installed agent. Pi and opencode 2.x load copies of the extension and plugin from their own directories. The installer backs up modified configs in `~/.local/state/rxr/.backups/`.

Run `make install` again to update a source install in place, including an older Python install. The native binary uses the same paths and reads the existing pane history and pending Codex records. Open a new Rex shell to load zsh changes and restart Pi or opencode to reload their plugins. Verify restart or hook changes with both `tests/test_tmux.py` and a real Rex Server restart. Run `make uninstall` to remove the local install again.

Keep only one install method active at a time. If you use the Homebrew install (`rxr setup`), remove it before installing from a clone:

```sh
rxr setup --remove
make install
```

To switch back to Homebrew, run `make uninstall`, open a new shell, and run `rxr setup`.

## Design rules

Any change must preserve these invariants:

- **Prefill only**: rxr puts the resume command at the prompt and never runs a command on its own.
- **Interactive sessions only**: skip sub-agents and non-interactive runs (such as `claude -p`).
- **Hooks fail quietly**: on any error, a hook must not disrupt the agent — record nothing and append one line to `.hook-log`.

## Adding an agent CLI

Agent support has two tiers:

### Name-only

rxr recognizes the command name and shows its command line and directory after a restart, without prefilling a resume command.

- Add the command name to `_rxr_agents` in `src/rxr.zsh`.
- Update the "What rxr records" table in both `README.md` and `README.zh-CN.md`.

### Resumable

A hook, extension, or plugin reports the session ID so rxr can prefill the agent's resume command. Claude Code, Codex, Antigravity CLI (`agy`), Copilot CLI, Pi, and opencode work this way.

- Register the agent in `AGENTS` in `src/agents.rs`. Supply its command name, display names, native resume arguments, flags and session lookup. Return `Some(false)` for a confirmed missing session and `None` when its status is unknown.
- Update process detection in `src/process.rs` and hook handling in `src/hooks.rs` as needed. Add a check in `src/resume/activity.rs` only if the agent provides evidence beyond pane history. Keep history updates, locks and launch in the common code.
- Add the agent's hook, extension or plugin to `Target` and `configs()` in `src/install/config.rs`. Put any new TypeScript template under `src/`.
- Cover the Rust logic with unit tests and the installed behavior in `tests/test_agents.py` and `tests/test_install.py`. For an extension or plugin, also update `tests/test_plugins.py`. Verify with `tests/test_tmux.py` and a real Rex Server restart.
- Update the agent tables in both `README.md` and `README.zh-CN.md`.

## Pull requests

- Keep each PR to one change, and make sure `make test` passes (with `tmux` and Node available when changing restart logic, extensions, or plugins).
- Write lowercase commit messages in `type(scope): summary` form (scope optional), matching `git log`:

  ```text
  fix(codex): record Codex sessions on machines with slow mounts, and log hooks that give up
  feat: record Copilot CLI, Pi and opencode sessions so their panes resume after a Rex restart too
  ci: run the tests on macOS and Linux under Python 3.9, the latest 3.x and macOS's own python3
  ```

- For user-visible changes, add an entry under `## Unreleased` at the top of `CHANGELOG.md`. Create the `## Unreleased` heading if it is not there yet; version and date are added at release.
- Update both `README.md` and `README.zh-CN.md` whenever behavior documented in the README changes.
