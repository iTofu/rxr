# rxr: remember what runs in this Rex pane; after a Rex Server restart, the
# first prompt of the new shell says what it was.  See `rxr -h`.
#
# Sourced from ~/.zshrc (the line the installer adds), only for interactive shells
# in a Rex pane.  preexec / precmd use zsh builtins only (zsh/datetime, sysopen and
# zsystem flock of zsh/system, and the zf_mv / zf_chmod / zf_mkdir / zf_rm builtins of zsh/files,
# nothing else of that module).  The record format is shared with src/storage.rs.

# Inside tmux / screen, REX_BLOCK is only inherited (the server started from a Rex pane):
# those panes are not that Rex pane, so neither record nor show anything there.
[[ -o interactive && -n ${REX_BLOCK-} && -z ${TMUX-} && -z ${STY-} ]] || return 0
# the record file is named after the block id: only the shape accepted by storage::valid_block
[[ $REX_BLOCK == block:[0-9A-Za-z]* && ${REX_BLOCK#block:} != *[^0-9A-Za-z_-]* ]] || return 0
(( ${+_rxr_file} )) && return 0
zmodload -F zsh/datetime p:EPOCHSECONDS p:EPOCHREALTIME b:strftime 2>/dev/null || return 0
zmodload -F zsh/files b:zf_mv b:zf_chmod b:zf_mkdir 2>/dev/null || return 0
zmodload -F zsh/system b:sysopen 2>/dev/null || return 0
zmodload -F zsh/system b:zsystem 2>/dev/null     # the pane's lock; without it, no lock
zmodload -F zsh/langinfo p:langinfo 2>/dev/null

# $XDG_STATE_HOME/rxr; a relative XDG_STATE_HOME is ignored, as the spec says
typeset -g _rxr_dir=${${${XDG_STATE_HOME-}:#[^/]*}:-$HOME/.local/state}/rxr
typeset -g _rxr_file=$_rxr_dir/${REX_BLOCK#block:}
typeset -g _rxr_lockf=$_rxr_dir/.lock-${REX_BLOCK#block:}   # shared with storage::lock_pane
typeset -g _rxr_lockfd=
# zsh 5.9 can retry a taken lock sooner than once a second: rxr-core holds it for a few
# milliseconds, and the prompt should not wait out the rest
typeset -ga _rxr_lockwait=(-t 1)
[[ $ZSH_VERSION == (5.<9->|<6->.)* ]] && _rxr_lockwait+=(-i 0.01)
# :a, not :A: through Homebrew's opt/rxr symlink, so `brew upgrade` (which deletes the old
# version's directory) does not pull rxr-core away from a shell that is already open
typeset -g _rxr_bin=${${(%):-%x}:a:h}/rxr-core
typeset -g _rxr_cur=      # key of the entry the running command belongs to
typeset -g _rxr_susp=     # key of the last job suspended with Ctrl-Z
typeset -g _rxr_boot=1
typeset -g _rxr_gcday=
typeset -ga _rxr_lines
# exit status of a job stopped by Ctrl-Z: 128 + SIGTSTP ($signals[1] is EXIT, signal 0),
# 146 on macOS, 148 on Linux
typeset -gi _rxr_tstp=$(( 127 + ${signals[(Ie)TSTP]} ))
# control characters become spaces, as clean() in rxr-core does; a bracket range, so
# use it as [${~_rxr_ctl}].  \u2028 etc. exist only in a UTF-8 locale.
typeset -g _rxr_ctl=$'\x01-\x1f\x7f'
(( ${+langinfo} )) && [[ $langinfo[CODESET] == UTF-8 ]] && _rxr_ctl+=$'\u0085\u2028\u2029'

_rxr_mkdir() {
  [[ -d $_rxr_dir ]] || zf_mkdir -p -m 700 $_rxr_dir 2>/dev/null
}
() {
  emulate -L zsh
  _rxr_mkdir || return
  local -a wide=( $_rxr_dir(N^f-077) )             # readable by group / others: make it private
  (( $#wide )) && zf_chmod 700 $_rxr_dir 2>/dev/null
} || :  # a private directory already needs no change, even under errexit

# History can lose this shell's last row. Publish its block once, independently of history.
() {
  emulate -L zsh
  (( ! ZSH_SUBSHELL && ${+builtins[zsystem]} )) || return
  zmodload -F zsh/files b:zf_rm || return
  local marker=$_rxr_dir/.shell-$$ fd written= owner= old=
  local tmp=$marker.$EPOCHREALTIME.tmp
  sysopen -w -o creat,excl,cloexec -m 600 -u fd $tmp || return
  {
    print -r -u $fd -- "$REX_BLOCK" && written=1
    exec {fd}>&-                    # closing any fd for the inode would drop a POSIX lock
    [[ -n $written ]] && zf_chmod 600 $tmp || return
    zsystem flock -t 0 -f owner $tmp || return

    # Only this PID can publish here. Exclude clean_owners from its final check
    # through unlink, even when it already has the old inode open.
    [[ ! -L $marker && ( -f $marker || ! -e $marker ) ]] || return
    if [[ -e $marker ]]; then
      zsystem flock -r -t 0.1 -f old $marker || [[ ! -e $marker ]] || return
    fi
    zf_mv -f $tmp $marker || return
    tmp= owner=                     # leave the lock open until exit or exec (no -e)
  } always {
    [[ -z $old ]] || zsystem flock -u $old
    [[ -z $owner ]] || zsystem flock -u $owner
    [[ -z $tmp ]] || zf_rm -f $tmp
  }
} 2>/dev/null || :

# Agents worth listing by name until (or without) their own report of a session id. Not
# `pi`: other programs have that name too, so a pane's `pi` is Pi only once Pi reports it.
typeset -ga _rxr_agents=(aider gemini opencode goose amp crush cursor-agent droid kimi qwen copilot)

# Take the pane's lock around a read, change and write of the record, so that rxr-core
# (an agent hook) and this shell never undo each other's change.  At most a second's wait,
# then go on without it: a lost update beats a prompt that hangs.
_rxr_lock() {
  emulate -L zsh
  local fd
  _rxr_lockfd=
  (( ${+builtins[zsystem]} )) || return 0
  if [[ ! -e $_rxr_lockf ]]; then                   # zsystem flock opens, never creates
    _rxr_mkdir && sysopen -w -o creat -m 600 -u fd $_rxr_lockf 2>/dev/null && exec {fd}>&-
  fi
  zsystem flock $_rxr_lockwait -f _rxr_lockfd $_rxr_lockf 2>/dev/null || _rxr_lockfd=
  return 0
}
_rxr_unlock() {
  [[ -n $_rxr_lockfd ]] && zsystem flock -u $_rxr_lockfd 2>/dev/null
  _rxr_lockfd=
}

_rxr_read() {
  emulate -L zsh
  _rxr_lines=()
  [[ -r $_rxr_file ]] || return 1
  local line
  while IFS= read -r line || [[ -n $line ]]; do _rxr_lines+=("$line"); done < $_rxr_file
  return 0
}

_rxr_write() {
  emulate -L zsh
  _rxr_mkdir || return 1
  local tmp=$_rxr_file.$$.tmp fd ok=
  # created 0600 (a umask only takes bits away): never readable by others, not even briefly
  sysopen -w -o creat,trunc -m 600 -u fd $tmp 2>/dev/null || return 1
  print -rl -u $fd -- "$@" && ok=1
  exec {fd}>&-
  [[ -n $ok ]] && zf_chmod 600 $tmp && zf_mv -f $tmp $_rxr_file
}

_rxr_preexec() {
  local rc=$?
  emulate -L zsh -o extendedglob
  # Ctrl-C can leave Rex's restore without a precmd until its fallback fires.
  # If the user types first, finish the restore before replacing its key.
  if [[ -n $_rxr_cur ]] && (( ${#rex_argv} )); then
    _rxr_finish $_rxr_cur $rc
    _rxr_cur=
  fi
  _rxr_boot_once                                    # before this command's row is written
  local typed=$1 w first
  [[ $typed == ' '* ]] && { _rxr_cur=; return; }    # HIST_IGNORE_SPACE: not recorded either
  [[ -n ${HISTORY_IGNORE-} && $typed == ${~HISTORY_IGNORE} ]] && { _rxr_cur=; return; }
  local -a words=( ${(z)3} )
  for w in $words; do                               # skip VAR=x, command, exec, ...
    [[ $w == [[:alpha:]_][[:alnum:]_]#=* || $w == (command|builtin|exec|noglob|nocorrect|time|nohup|env) ]] || { first=$w; break; }
  done
  case $first in
    (fg|%*) _rxr_cur=$_rxr_susp; return ;;          # back to the suspended job
    (bg|jobs|disown) _rxr_cur=; return ;;
    (rxr) [[ ${words[2]-} == resume ]] || { _rxr_cur=; return; } ;;
  esac
  local kind=cmd now=$EPOCHSECONDS key=$$.${EPOCHREALTIME/./} line
  (( ${_rxr_agents[(Ie)${first:t}]} )) && kind=${first:t}
  local cmd=$typed dir=${PWD//[${~_rxr_ctl}]/ }
  # a line that looks like it holds a secret is stored as its program only: the same test
  # as in ui::mask, exempting whole session IDs from the long-token check
  # ID_RE: not part of a longer run of letters and digits (the padding stands for the ends)
  local hex='[0-9A-Fa-f]' bare=" $cmd "
  local id="(${hex}(#c8)-${hex}(#c4)-${hex}(#c4)-${hex}(#c4)-${hex}(#c12)|ses_[0-9A-Za-z](#c26))"
  while [[ $bare == (#b)(*[^0-9A-Za-z_])${~id}([^0-9A-Za-z]*) ]]; do
    bare=$match[1]$match[3]
  done
  if [[ $cmd == (#i)*(token|key|secret|password|passwd|auth|bearer)* || $bare == *[A-Za-z0-9](#c20,)* ]]; then
    cmd="${first:t} [hidden]"
  fi
  cmd=${cmd//[${~_rxr_ctl}]/ }
  (( $#cmd > 300 )) && cmd=${cmd[1,300]}…
  _rxr_lock
  { _rxr_add } always { _rxr_unlock }
}

_rxr_add() {   # the rest of _rxr_preexec, under the lock: its locals are visible here
  _rxr_read
  local -a rest keep f
  local -i ncmd=0 n=0 times=1
  for line in $_rxr_lines; do
    f=( "${(@ps:\t:)line}" )
    # the same command line in the same directory: one row, the newest, counting all runs
    if [[ $kind == cmd && $f[6] == cmd && $f[13] == "$cmd" && $f[10] == "$dir" ]]; then
      if [[ $f[14] == <1-> ]]; then (( times += f[14] )); else (( times++ )); fi
      continue
    fi
    rest+=("$line")
    [[ $f[6] == cmd ]] && (( ++ncmd ))
  done
  for line in $rest; do
    f=( "${(@ps:\t:)line}" )
    # plain commands: keep the newest 2 (3 with this one), and older ones a live shell still runs
    if [[ $f[6] == cmd ]] && (( ++n <= ncmd - 2 )); then
      [[ $f[4] == run ]] || continue
      [[ $f[8] == $$ ]] || { [[ $f[8] == <-> ]] && kill -0 $f[8] 2>/dev/null } || continue
    fi
    keep+=("$line")
  done
  keep+=("$key"$'\t'"$now"$'\t'"$now"$'\trun\t-\t'"$kind"$'\t-\t'"$$"$'\t-\t'"$dir"$'\t-\t-\t'"$cmd"$'\t'$times)
  (( $#keep > 10 )) && keep=( "${(@)keep[-10,-1]}" )
  _rxr_write "${(@)keep}" && _rxr_cur=$key
}

_rxr_finish() {   # $1 = key, $2 = exit status
  _rxr_lock
  { _rxr_finish1 "$@" } always { _rxr_unlock }
}

_rxr_finish1() {
  emulate -L zsh
  local st=exit line hit=
  case $2 in (129|137|143) st=sig ;; esac          # SIGHUP / SIGKILL / SIGTERM: interrupted
  _rxr_read || return
  local -a out f
  for line in $_rxr_lines; do
    f=( "${(@ps:\t:)line}" )
    if [[ $f[1] == $1 && $f[4] == run ]]; then
      f[3]=$EPOCHSECONDS f[4]=$st f[5]=$2 hit=1
      line=${(pj:\t:)f}
    fi
    out+=("$line")
  done
  # nothing to change (a refused `rxr resume` took its row away): leave the file alone
  [[ -n $hit ]] && _rxr_write "${(@)out}"
}

_rxr_precmd() {
  local rc=$?
  emulate -L zsh
  if [[ -n $_rxr_cur ]]; then
    if (( rc == _rxr_tstp )); then                 # Ctrl-Z: still running
      _rxr_susp=$_rxr_cur
    else
      _rxr_finish $_rxr_cur $rc
      [[ $_rxr_susp == $_rxr_cur ]] && _rxr_susp=
    fi
    _rxr_cur=
  fi
  _rxr_boot_once
  _rxr_gc_maybe
}

# The boot check, once: at the first prompt, unless Rex 1.0+ is still to run its restore job
# (rex_argv set). Then whichever comes first does it: the job's own precmd call, or, when the
# job gave the restore up (see below), preexec of the first command typed.
_rxr_boot_once() {
  emulate -L zsh
  (( _rxr_boot && ! ${#rex_argv} )) || return 0
  _rxr_boot=0
  _rxr_boot_check
}

# A new shell in a pane with a record. rxr-core tells whether the shell that wrote the last
# entry is gone: then Rex Server restarted (or the Mac did) and restored this pane. A live
# PID alone proves nothing, since after a reboot another process often has it.
_rxr_boot_check() {
  emulate -L zsh
  [[ -s $_rxr_file ]] || return 0
  local -x RXR_SPID=$$
  _rxr_apply boot
}

_rxr_apply() {
  emulate -L zsh
  local out line text
  out=$("$_rxr_bin" "$@")
  local rc=$?
  for line in ${(f)out}; do
    text=${line#?$'\t'}
    # "rxr resume ID  # claude --resume ID": without interactivecomments the comment is
    # part of the command (with extendedglob, Enter gives "bad pattern: #"), so drop it
    [[ -o interactivecomments ]] || text=${text%%  \#*}
    case $line in
      (H$'\t'*) print -rs -- "$text" ;;
      (Z$'\t'*) print -rz -- "$text" ;;
    esac
  done
  return $rc
}

_rxr_gc_maybe() {
  emulate -L zsh
  local today stamp=$_rxr_dir/.gc-day d=
  strftime -s today %Y%m%d $EPOCHSECONDS
  [[ $today == $_rxr_gcday ]] && return
  _rxr_gcday=$today
  [[ -r $stamp ]] && IFS= read -r d < $stamp
  [[ $d == $today ]] && return
  _rxr_mkdir && print -r -- $today >| $stamp || return
  "$_rxr_bin" gc >/dev/null 2>&1 </dev/null &!
}

rxr() {
  case ${1-} in
    (resume) _rxr_resume "${@:2}" ;;
    (config|setup) "$_rxr_bin" "$@" ;;
    (-h|--help|help) "$_rxr_bin" help ;;
    (-V|--version) "$_rxr_bin" version ;;
    (*) _rxr_apply ui "$@" ;;
  esac
}

_rxr_resume() {
  emulate -L zsh -o localtraps
  local out
  # Ctrl-C during the resume checks: rxr-core tidies up and exits 130, but
  # SIGINT would also abort this function with status 2; return its 130 instead
  trap 'return 130' INT
  out=$(RXR_SPID=$$ "$_rxr_bin" resume "$@") || return
  trap - INT                                        # the agent below handles its own Ctrl-C
  local -a a=( "${(@ps:\t:)out}" )
  [[ $a[1] == X && -n $a[3] ]] || return 1
  ( builtin cd -q -- "$a[2]" && exec "${(@)a[3,-1]}" )
}

autoload -Uz add-zsh-hook
add-zsh-hook preexec _rxr_preexec
typeset -ga precmd_functions          # read below: unset, an error under nounset
precmd_functions=(_rxr_precmd ${precmd_functions:#_rxr_precmd})   # first, to see the real $?

# How Rex restores a command. Either way the restored run is this pid's row by the time the
# boot check runs, so it stays quiet (see _rxr_boot_check):
# - Rex 1.0+: a login zsh whose .zshenv sets rex_argv and schedules a `sched +0` job; the job
#   calls preexec_functions, runs the command, unsets rex_argv and calls precmd_functions.
#   _rxr_precmd leaves the boot check for that call. When a precmd hook fails at the first
#   prompt, zsh skips scheduled events there; the job then fires from the line editor, unsets
#   rex_argv without running anything or calling a hook, and the first command typed does
#   the check: nothing was restored, so the banner and the prefill are due.
# - Before 1.0: zsh -ilc '<script>' rex-run <shell> <argv0> <command...> runs the command in a
#   subshell, then execs a login zsh with this same pid. It never prompts, so record the
#   command here, as preexec would: the agent hook then tags this entry.
if [[ -n ${ZSH_EXECUTION_STRING-} && ${ZSH_ARGZERO-} == rex-run ]] && (( $# >= 3 )); then
  _rxr_boot=0                         # the shell it execs does the check
  () { local c="${(j: :)@}"; _rxr_preexec "$c" "$c" "$c"; } "${(@)argv[3,-1]}"
fi
