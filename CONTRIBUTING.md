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

rxr is Python 3.9+ (standard library only), zsh, and two small TypeScript files — an extension for Pi and a plugin for opencode — loaded directly by those agents. There are no dependencies to install and no build step.

### Running tests

Core requirements: Python 3.9+, `zsh`, `make`, `ps`, and `lsof` (plus the `en_US.UTF-8` locale on Linux).

```sh
make test
```

`make test` runs Python and zsh syntax checks, executes the test suite, and prints a summary line. Pass `PYTHON` to run with a specific interpreter:

```sh
make test PYTHON=/usr/bin/python3
```

Two test files depend on optional tools and are skipped when missing:

- `tests/test_tmux.py` needs `tmux` (kills a `tmux` pane to simulate a Rex Server restart).
- `tests/test_plugins.py` needs Node.js 22.18+ or 23.6+ (a release that runs TypeScript directly).

Each test runs in temporary `HOME` and XDG directories with a stub `rex` and a private `tmux` socket, leaving your real home directory untouched. CI runs the suite on macOS and Linux under Python 3.9, the latest 3.x, and macOS's `/usr/bin/python3`.

### Trying changes on your machine

Preview what a local install will touch before writing anything:

```sh
make dry-run
```

`make install` copies the scripts to `~/.local/share/rxr/`, adds one line to `~/.zshrc`, sets up the hook, extension, or plugin for each installed agent, and saves backups of modified configs in `~/.local/state/rxr/.backups/`. Open a new Rex shell afterwards to test your changes, and verify restart or hook changes with both `tests/test_tmux.py` and a real Rex Server restart. Run `make uninstall` to remove the local install again.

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

- Register the agent in `AGENTS` in `src/rxr-core`. Supply its name, native argv, resume flags, a resolver and a session lookup. Add a running detector only for evidence beyond pane history. See the contracts in `src/rxr_agents.py` and preserve the distinction between missing and unknown sessions.
- Update process detection and hook handling as needed. Keep history updates, locks and launch in the common code.
- `install.py`: register the hook, extension, or plugin in `configs()`, plus a file under `src/` if the agent needs one.
- Tests: add coverage in `tests/test_agents.py`, `tests/test_install.py`, and `tests/test_plugins.py` (when adding an extension or plugin), then verify with `tests/test_tmux.py` and a real Rex Server restart.
- Docs: update the agent tables in both `README.md` and `README.zh-CN.md`.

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
