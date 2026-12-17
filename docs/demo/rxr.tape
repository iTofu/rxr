# rxr README demo (docs/demo/rxr.gif). Rendered by render.sh, which fills in @OUT@ / @SHOTS@ and strips the environment (no REX_BLOCK, no rc files, fake HOME).
# Everything in frame is fake data produced by the real src/rxr.zsh and target/release/rxr-core;
# see demo.py for the isolation rules.

Output "@OUT@.gif"
Output "@OUT@.mp4"

Set Shell "zsh"
# Font: Maple Mono NF CN (render.sh checks it is installed), 0.6 em per cell. VHS defaults to
# LetterSpacing 1 (one extra px per cell); with 0, xterm.js rounds the cell down to 9 px at
# size 16, which the geometry below assumes.
Set FontSize 16
Set LetterSpacing 0
Set FontFamily "Maple Mono NF CN"
# Look: Rex's "merino-dark" theme, a window with a title bar on a dark margin. The terminal is
# Width - 2 * (Margin + Padding) = 1224 px wide: 136 cells of 9 px, of which the terminal gets
# about 133 columns (at 1152 px it got 125). The widest line is the `rxr` footer listing all
# six agents: 126 columns; the prefilled resume line needs 2 + 103.
# Height - 2 * (Margin + Padding) - WindowBarSize = 452 px: 20 rows of ~22.3 px at
# LineHeight 1.0, what the fullest screen needs: the resumed agent under the banner
# (19 rows and the cursor's). LineHeight 1.0 is the tightest VHS takes (below 1 the recording
# fails) and the closest to Rex, whose rows are ~2.3 cell widths tall (here ~2.5; 1.1 gave 2.7).
Set Width 1336
Set Height 604
Set Padding 24
Set Margin 32
Set MarginFill "#1b1f27"
Set WindowBar Colorful
Set WindowBarSize 40
Set BorderRadius 10
Set LineHeight 1.0
Set Theme { "name": "Merino Dark", "background": "#0d1117", "foreground": "#e6edf3", "cursor": "#2f81f7", "selection": "#e6edf3", "black": "#484f58", "red": "#ff7b72", "green": "#3fb950", "yellow": "#d29922", "blue": "#58a6ff", "magenta": "#bc8cff", "cyan": "#39c5cf", "white": "#b1bac4", "brightBlack": "#6e7681", "brightRed": "#ffa198", "brightGreen": "#56d364", "brightYellow": "#e3b341", "brightBlue": "#79c0ff", "brightMagenta": "#d2a8ff", "brightCyan": "#56d4dd", "brightWhite": "#ffffff" }
Set TypingSpeed 70ms
Set CursorBlink false

# Pacing, as a director would cut it (seconds are approximate):
#   setup  ~6.5 s  an agent is busy in this pane, paced for a first-time viewer: the prompt,
#                  `claude` typed at a readable speed, then the stand-in's first lines, filler,
#                  quickly (~0.3 s in, ~0.35 s apart; demo.py's stand-in sets these), and the
#                  last one, "Working… Ns" ticking, held ~3.2 s (--restart-after below): the
#                  state the restart cuts away from, so it has to register
#   turn   ~5.5 s  the pane goes dark for a beat (the cut), a title card says the Rex server
#                  restarts (simulated) and holds ~4 s, a shorter dark beat, the new shell
#                  (demo.py's title_card sets these)
#   hero   ~5 s    rxr's banner and, in the same moment, the prompt with `rxr resume …` already
#                  filled in (as in a real restore); nothing moves: the longest still in the film,
#                  longer than the title card (keycap.py relies on that)
#   Enter          one keystroke
#   payoff ~3 s    the agent is back where it was; hold
#   epilogue ~7.5 s plain `rxr`: this pane's list, the agents footer, `rxr resume …` filled in
#                  again; hold (shorter than the hero, keycap.py relies on that); Ctrl-C clears
#                  the line, Ctrl-L the screen: back to the opening frame, so the loop seam is
#                  a non-event

# ---- off camera: build the fake world, record two background panes, become pane 1
Hide
Type@2ms "/usr/bin/python3 -IB docs/demo/demo.py init $DEMO_ROOT/world && /usr/bin/python3 -IB docs/demo/demo.py seed $DEMO_ROOT/world && clear && exec /usr/bin/python3 -IB docs/demo/demo.py pane $DEMO_ROOT/world webapp --restart-after 4.6"
Enter
Wait+Screen@90s /❯/
Sleep 300ms
Ctrl+L
Sleep 500ms
Show

# ---- 1. setup: an agent session runs in this pane (a labelled stand-in, generic mock screen)
Sleep 800ms
Type@110ms "claude"
Sleep 450ms
Enter
Wait+Screen@10s /• Editing src/
Sleep 1.2s
Screenshot "@SHOTS@/01-setup.png"

# ---- 2. the turn: the Rex server restarts (simulated); the pane goes dark, a title card
Wait+Screen@10s /Rex server restarts/
Sleep 800ms
Screenshot "@SHOTS@/02-turn.png"

# ---- 3. hero: the new shell shows what ran here and, at once, the prompt with the resume
#         command already filled in (rxr typed it, not us); hold still
Wait+Screen@20s /# claude --resume/
Sleep 300ms
Screenshot "@SHOTS@/03-banner.png"
Sleep 2.5s
Screenshot "@SHOTS@/04-hero.png"
Sleep 2.6s

# ---- 4. one keystroke (keycap.py later draws an Enter keycap here: in ~0.3 s before, pressed on
#         the first payoff frame, gone before the green line)
Enter

# ---- 5. payoff: the session is back, earlier lines and all; hold
Wait+Screen@10s /↻ resumed/
Sleep 1.4s
Screenshot "@SHOTS@/05-payoff.png"
Sleep 1.8s

# ---- cut (off camera: the stand-in exits, DEMO_RESUME_HOLD after it started; the screen is
#      cleared)
Hide
Sleep 1.8s
Ctrl+L
Sleep 500ms
Show

# ---- 6. epilogue: plain `rxr` lists this pane and fills in the resume command again; then
#         Ctrl-C (clears the line, as the banner says) and Ctrl-L, back to the opening frame
Sleep 500ms
Type "rxr"
Sleep 350ms
Enter
Wait+Screen@10s /# claude --resume/
Sleep 1.5s
Screenshot "@SHOTS@/06-epilogue.png"
Sleep 3.3s
Ctrl+C
Sleep 400ms
Ctrl+L
Sleep 600ms
Screenshot "@SHOTS@/07-loop-end.png"
Sleep 500ms
