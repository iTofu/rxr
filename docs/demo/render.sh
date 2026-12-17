#!/bin/sh
# Render the README demo: render.sh  ->  $RXR_DEMO_DIR/out/rxr.{gif,mp4,webp}, frames/*.png.
# RXR_DEMO_DIR defaults to a fresh /tmp/rxr-demo.XXXXXX; a directory you name must not hold a
# previous render. vhs runs with a stripped environment: fake HOME / ZDOTDIR, no REX_BLOCK. The
# demo world is kept in $RXR_DEMO_DIR/root for inspection; stand-ins are reaped on exit. The rxr
# in frame is this checkout's src/rxr.zsh and target/release/rxr-core, not an installed copy.
#
# Needs (macOS, Homebrew):
#   vhs 0.12+ (with its ttyd and ffmpeg)   brew install vhs
#   starship 1.27+ (the prompt: its built-in gruvbox-rainbow preset, generated into the demo
#                   HOME; your own starship.toml is never read)   brew install starship
#   font "Maple Mono NF CN" (Nerd Font glyphs for the prompt, exact cell metrics)
#                   brew install --cask font-maple-mono-nf-cn
#   zsh-syntax-highlighting (green commands, gray comments on the command line; the copy you
#                   already have is used, from oh-my-zsh's custom or bundled plugins or
#                   Homebrew; only its script is read)   brew install zsh-syntax-highlighting
#   gif2webp, for the .webp copy (skipped with a note if missing)   brew install webp
# After vhs, keycap.py draws the Enter keycap into the .gif and .mp4 (see its docstring).
set -eu
[ $# -eq 0 ] || { echo 'usage: render.sh  (output dir: RXR_DEMO_DIR, default a new /tmp/rxr-demo.XXXXXX)' >&2; exit 2; }
case ${RXR_DEMO_DIR:-} in ''|/*) ;; *) RXR_DEMO_DIR=$PWD/$RXR_DEMO_DIR ;; esac   # before the cd
cd "$(dirname "$0")/../.."
command -v vhs >/dev/null || { echo 'render.sh: vhs not found (brew install vhs)' >&2; exit 1; }
STARSHIP=$(command -v starship) || { echo 'render.sh: starship not found (brew install starship)' >&2; exit 1; }
# Font: the tape uses "Maple Mono NF CN" (OFL-1.1, github.com/subframe7536/maple-font): exact cell
# metrics and the Nerd Font glyphs the prompt uses. If it is missing, the browser VHS drives
# silently falls back to another font and the prompt and rxr's tables no longer line up, so stop.
font_ok() {
  if command -v fc-list >/dev/null; then fc-list 'Maple Mono NF CN' family | grep -q . && return 0; fi
  for d in "$HOME/Library/Fonts" /Library/Fonts "${XDG_DATA_HOME:-$HOME/.local/share}/fonts" /usr/share/fonts /usr/local/share/fonts; do
    [ -n "$(find "$d" -name 'MapleMono-NF-CN-Regular.*' 2>/dev/null | head -n 1)" ] && return 0
  done
  return 1
}
font_ok || { echo 'render.sh: font "Maple Mono NF CN" not found (macOS: brew install --cask font-maple-mono-nf-cn)' >&2; exit 1; }
# Highlighter: the first zsh-syntax-highlighting script found (oh-my-zsh loads a custom plugin
# before its bundled one of the same name).
ZSH_HIGHLIGHT=
for f in "${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}/plugins/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh" \
  "${ZSH:-$HOME/.oh-my-zsh}/plugins/zsh-syntax-highlighting/zsh-syntax-highlighting.plugin.zsh" \
  /opt/homebrew/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh \
  /usr/local/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh \
  /usr/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh; do
  [ -r "$f" ] && { ZSH_HIGHLIGHT=$f; break; }
done
[ -n "$ZSH_HIGHLIGHT" ] || { echo 'render.sh: zsh-syntax-highlighting not found (brew install zsh-syntax-highlighting)' >&2; exit 1; }
make build
R=${RXR_DEMO_DIR:-$(mktemp -d /tmp/rxr-demo.XXXXXX)}
DEMO_ROOT=$R/root
OUT=$R/out/rxr
[ -e "$DEMO_ROOT" ] && { echo "render.sh: $DEMO_ROOT exists; remove it first" >&2; exit 1; }
mkdir -p "$DEMO_ROOT/vhs-home" "$DEMO_ROOT/vhs-zdot" "$R/out" "$R/frames"
TAPE=$DEMO_ROOT/rxr.tape
sed -e "s|@OUT@|$OUT|g" -e "s|@SHOTS@|$R/frames|g" docs/demo/rxr.tape > "$TAPE"
# Clock: the prompt shows the time (the preset's time segment) and rxr shows when things were
# recorded. The demo runs in a fixed-offset time zone (a POSIX TZ string, set only for the
# demo's processes; this machine's clock and zone are untouched) chosen so that local time reads
# 09:41:00 now, the keynote time. The take, init and seed included, lasts well under a minute,
# so every time in frame reads 09:41 and the first and last frames match (the loop seam).
DEMO_TZ=$(/usr/bin/python3 -IBc 'import time; o = (9 * 3600 + 41 * 60 - int(time.time())) % 86400
print("DEMO-%02d:%02d:%02d" % (o // 3600, o // 60 % 60, o % 60))')
cleanup() { /usr/bin/python3 -IB docs/demo/demo.py reap "$DEMO_ROOT/world" 2>/dev/null || :; }
trap cleanup EXIT
env -i PATH="$(dirname "$(command -v vhs)"):/usr/bin:/bin:/usr/sbin:/sbin" \
  HOME="$DEMO_ROOT/vhs-home" ZDOTDIR="$DEMO_ROOT/vhs-zdot" TERM=xterm-256color LANG=en_US.UTF-8 TZ="$DEMO_TZ" \
  DEMO_ROOT="$DEMO_ROOT" DEMO_STARSHIP="$STARSHIP" DEMO_ZSH_HIGHLIGHT="$ZSH_HIGHLIGHT" vhs "$TAPE"
# Every prompt of the take (the shells log when each is drawn) must have read 09:41.
LOG=$DEMO_ROOT/world/run/prompts.log
[ -s "$LOG" ] && ! grep -qv '^09:41:' "$LOG" || { echo "render.sh: a prompt was drawn outside 09:41 (see $LOG); render again" >&2; exit 1; }
/usr/bin/python3 -IB docs/demo/keycap.py "$OUT"
if command -v gif2webp >/dev/null; then
  gif2webp -quiet -m 6 -min_size "$OUT.gif" -o "$OUT.webp"
else
  echo 'render.sh: gif2webp not found, no .webp (brew install webp)' >&2
fi
echo "render.sh: $OUT.gif (the README uses docs/demo/rxr.gif: copy it there to update)"
