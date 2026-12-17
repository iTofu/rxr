# Session ownership and recovery

A history merge can remove the last zsh row that identifies a live shell. A
detached Codex matcher can also disappear before Rex publishes its first ID.
Both failures lose evidence needed to resume a session.

## Ownership

An interactive zsh in Rex publishes a private marker keyed by its shell PID and
block and holds a POSIX lock for the shell's lifetime. A live lock takes priority
over historical rows. Failed or conflicting ownership checks fail closed. Older
shells still supply their newest shell-written TSV row. Shells inside tmux and
screen remain excluded. History keeps its current format and ten-row limit.
Use the unmerged 13/14-column rows only for absent markers. Equal newest times
across blocks are ambiguous. A stale marker suppresses this fallback.

A pane identifies a block and shell. An execution adds the interactive process
and a snapshot of the shell's command identities. A session identifies the agent
and full ID. Merging history changes presentation independently of shell ownership.

## Delayed Codex identification

Capture valid interactive candidates at SessionStart. Atomically persist the
full UUID, launch directory, start time and original execution identities in
private state. A single client can commit immediately. A process replaying
an attempt must verify a unique Rex report, even after a lock timeout. Exclude
raw hook payloads, terminal commands and prompts. A failed handoff leaves evidence for
recovery. The hook exits promptly and tolerates storage failures.

Rex events wake the matcher. A unique report must agree with the full ID, PID,
terminal, directory and original ownership. Under the pane lock compare the
execution snapshot again before attaching the ID. A later command or session
wins. Only a successful write consumes the evidence. Repeated attempts are
idempotent. Recheck outstanding evidence on demand without waiting for a turn.
If the original clients disappear, show unresolved IDs separately in `rxr -a`.
Explicit full-ID resume can recover these sessions. Never infer an owner from
a surviving candidate alone. Expire stale evidence during normal cleanup.

Each attempt has its own filename. Capture TTY and process start, shell
generation, block, PIDs and a digest of command identities. Revalidate on
replay. Take the full session's lock before its pane lock for both manual
claims and matcher commits. A changed snapshot prevents a late write. Two
starts from the same snapshot use the event time and a digest of the before
and after snapshots in the TSV flags field to settle either commit order.
A repeated ID also advances
that timestamp. Preserve unresolved evidence for explicit recovery. A repeated
commit of the same binding succeeds without incrementing the count. Remove
the processed attempt and superseded starts of that same ID. Retain evidence
on lock timeout or spawn failure.
After 90 days cleanup may discard old attempts. A storage failure is logged
without sensitive values and the hook returns success.

Show unassigned full IDs even with empty history. A known history entry
takes priority. Accept an exact pending UUID with its saved directory under
the usual resume lock, with the same duplicate checks and claim path. Guard
against live candidates that might still own this session. A confirmed start
or persisted claim supersedes older attempts for the same session. A manual
launch without a shell row retains its evidence until a confirmed start.
An interrupted handoff rolls back the claimed row.

## Agent boundaries

Use a static registry of the six resumable agents. Compose small callables for
hook resolution, session lookup and agent-specific activity checks. Common code
owns history, duplicate detection, locking and launch. Keep lookup's three
results (present, absent, unknown), native argv and prefill-only semantics.
Use adjacent modules loaded from the distribution directory under isolated
Python 3.9+, with the same source install, Homebrew and zsh entry points.
Verify isolated invocation in an unrelated directory, removal, partially
failed upgrades and compatibility with shells running the previous hooks.
Install the entry point last. Stop on a failed copy and restore earlier
module contents and modes so the previous entry point can run again.
