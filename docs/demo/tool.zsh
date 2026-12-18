#!/bin/zsh -f
# Demo stand-in for @TOOL@: one line of plausible output; `npm run dev` keeps running.
# Anything else git is asked (the prompt's branch / status lookups) goes to the real git, which
# sees only the demo HOME's gitconfig (GIT_CONFIG_NOSYSTEM, fake HOME / XDG_CONFIG_HOME).
case "@TOOL@ $*" in
  ("npm run dev")  print 'dev server on http://localhost:5173'; while :; do sleep 60; done ;;
  ("npm test")     print '42 passing' ;;
  ("git pull")     print 'Already up to date.' ;;
  ("git status")   print 'nothing to commit, working tree clean' ;;
  ("node --version"|"node -v") print v22.11.0 ;;
  (git\ *)         exec /usr/bin/git "$@" ;;
  (*)              print "[demo stand-in for @TOOL@]" ;;
esac
