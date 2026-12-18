#!@LIB@/@AGENT@ -f
# Demo stand-in for @AGENT@: a process with that name, the files rxr looks at, and the hook
# call the real agent would make. It never shows an agent UI.
emulate -L zsh
setopt extendedglob
agent=@AGENT@ sid= resume=
case $agent in
  (claude) [[ $1 == (-r|--resume) ]] && { sid=$2 resume=1 } || sid=$DEMO_CLAUDE_SID ;;
  (codex)  [[ $1 == resume ]] && { sid=$2 resume=1 } || sid=$DEMO_CODEX_SID ;;
  (agy)    [[ $1 == (-r|--resume|--conversation) ]] && { sid=$2 resume=1 } || sid=$DEMO_AGY_SID ;;
esac
hook() { print -r -- "$2" | "$DEMO_RXR_CORE" hook $agent $1 >/dev/null 2>&1 }
case $agent in
  (claude)
    proj=${PWD//[^A-Za-z0-9]/-}
    mkdir -p $HOME/.claude/sessions $HOME/.claude/projects/$proj
    : >> $HOME/.claude/projects/$proj/$sid.jsonl
    print -r -- '{"pid":'$$',"sessionId":"'$sid'","kind":"interactive","entrypoint":"cli","cwd":"'$PWD'"}' \
      > $HOME/.claude/sessions/$$.json
    hook start '{"session_id":"'$sid'","cwd":"'$PWD'","hook_event_name":"SessionStart"}' ;;
  (agy)
    a=$HOME/.gemini/antigravity-cli
    mkdir -p $a/presence $a/conversations
    : >> $a/presence/$sid.lock; : >> $a/conversations/$sid.db
    hook start '{"conversationId":"'$sid'","cwd":"'$PWD'"}' ;;
  (codex)
    hook start '{"session_id":"'$sid'","cwd":"'$PWD'","hook_event_name":"SessionStart"}' ;;
esac
case $agent in   # what rxr calls them, and what it calls their session ids
  (claude) name='Claude Code' idw=session ;;
  (codex)  name=Codex idw=session ;;
  (agy)    name=agy idw=conversation ;;
esac
# A small, generic mock screen, labelled as a stand-in in its own title. Not any agent's UI.
title="demo agent · stand-in for $name" ask='> add a health check endpoint'
rd='• Reading src/server.ts' ed='• Editing src/routes/health.ts' work='Working…' back='↻ resumed, picking up where it left off'
zmodload zsh/datetime
t0=$EPOCHREALTIME W=58 e=
C=$'\e[34m' D=$'\e[90m' G=$'\e[32m' Y=$'\e[33m' N=$'\e[0m'
row() {   # row TEXT [STYLE]: one box row, padded by display width
  printf '%s│%s %s%s%s%*s%s│%s\n' $C $N "$2" "$1" $N $(( W - 1 - ${(m)#1} )) '' $C $N
}
put() {   # put K TEXT [STYLE]: rewrite the box row K lines above the cursor
  print -rn -- $'\e['$1$'A\r'; row "$2" "$3"; (( $1 > 1 )) && print -rn -- $'\e['$(( $1 - 1 ))'B'
}
upto() { while (( EPOCHREALTIME - t0 < $1 )); do sleep 0.05; done }
spin() {  # spin UNTIL: a spinner on row 3 until UNTIL seconds after start
  local -a f=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏); local i=0 s
  while (( EPOCHREALTIME - t0 < $1 )); do
    s=$(( EPOCHREALTIME - t0 )); s=${s%%.*}
    put 3 "${f[i % 10 + 1]} $work ${s}s" $Y; (( i++ )); sleep 0.1
  done
}
trap 'print -rn -- $'"'"'\e[?25h'"'" EXIT
print -rn -- $'\e[?25l'
fill=$(( W - 3 - ${(m)#title} ))
printf '%s╭─ %s%s%s %s╮%s\n' $C $N "$title" $C ${(l:fill::─:)e} $N
for _ in 1 2 3 4 5 6 7; do row ''; done
printf '%s╰%s╯%s\n' $C ${(l:W::─:)e} $N
print -r -- "  $D$idw ${sid[1,8]}…$N"
if [[ -n $resume ]]; then             # the earlier conversation is back, then a note
  put 8 "$ask" $D; put 6 "$rd" $D; put 5 "$ed" $D
  upto 0.4; put 3 "$back" $G
  upto ${DEMO_RESUME_HOLD:-${DEMO_EXIT_AFTER:-2.2}}
else                                  # the first lines are filler: they come in quickly,
  upto 0.3; put 8 "$ask"              # ~0.35 s apart; the "Working…" line after them is
  upto 0.65; put 6 "$rd" $D           # what holds (until DEMO_RESTART_AFTER, rxr.tape's
  upto 1.0; put 5 "$ed" $D            # --restart-after), and gives time to glance above
  upto 1.35
  spin ${DEMO_RESTART_AFTER:-${DEMO_EXIT_AFTER:-4}}
fi
if [[ -n $DEMO_RESTART_AFTER ]]; then      # the Rex server goes away: the pane's shell is hung up
  trap - EXIT   # the pane goes dark: leave the cursor hidden
  : > $DEMO_HUP_FILE; kill -HUP $PPID; sleep 0.5; exit 0
fi
if [[ -n $DEMO_EXIT_AFTER || -n $resume ]]; then   # the user quits the agent
  [[ $agent == claude ]] && { hook end '{"session_id":"'$sid'","reason":"prompt_input_exit"}'; rm -f $HOME/.claude/sessions/$$.json }
  exit 0
fi
put 3 "⠿ $work" $Y
while :; do sleep 60; done
