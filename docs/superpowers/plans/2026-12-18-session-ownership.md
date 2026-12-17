# Session ownership implementation plan

**Goal** Recover an interactive session even if history is folded or the matcher is interrupted.

**Architecture** Keep the TSV reader and writer. Pair each live shell with a locked marker and persist unresolved Codex events separately. Dispatch the six agents through an immutable description and small capability protocols.

**Stack** Python 3.9+ standard library, zsh builtins, Rex.

## Chunk 1 — State and agent boundaries

- [x] In `src/rxr.zsh` and `src/rxr_owners.py`, publish a private PID marker atomically, with a shell-lifetime lock and a unique generation. Read only live markers. Test real zsh exit, nested shells, stale markers, history removal and cleanup in `tests/test_owners.py`. Use the old TSV lookup when a marker is absent.
- [x] In `src/rxr_agents.py` and `src/rxr-core`, replace parallel metadata maps with one registry. Use typed callbacks for hook routing, tri-state lookup and optional extra PID detection. Test every native command round trip and lookup contract in `tests/test_agents.py`.
- [x] In `src/rxr_pending.py`, persist a validated session and its candidate execution identities before spawning. Test private writes, malformed state, expiry, interrupted workers, retries and concurrent changes in `tests/test_pending.py`. In `src/rxr-core`, consume a pending event after a validated, locked write. Exercise boot, list and manual recovery with missing or conflicting reports.
- [x] Include new modules before the entry point in `install.py`, check source syntax in `Makefile`, test standalone source and Homebrew installs under isolated Python in `tests/test_install.py`. Keep hook paths stable.
- [x] Update both READMEs, CONTRIBUTING and CHANGELOG for the new state files, fallback and agent registration. Validate `make test PYTHON=/usr/bin/python3` with all optional suites, `git diff --check`, isolated installation, upgrade and recovery. Review the implementation for stale evidence and compatibility before publication.

## Release sequence

Publish the delayed-report fix as 0.1.3 first. Ship the state and agent changes
as 0.2.0 after local and hosted checks. Verify the signed tags, source archive
digests, both Homebrew formulae and installed runtime.

## Acceptance checks for chunk 1

- [x] Verify `codex_panes` in `src/rxr-core` consults locked PID/block markers before unmerged legacy TSV, rejects conflicts and keeps the ten-row history cap.
- [x] Validate the persisted field whitelist, spawn and storage failures, PID start, TTY, directory, UUID, original shell generation and lock-time snapshot. Check that `record_start` reports success only on a committed or already identical binding.
- [x] Verify one-shot recovery on demand, no inference from a surviving client, empty-history listing, exact-ID manual resume under the usual claim lock, cleanup and expiry.
- [x] Exercise install failure before entry replacement and check that the common history, lock and launch code preserves prefill-only behavior.
