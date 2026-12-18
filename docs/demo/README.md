# README demo

`rxr.gif` at the top of the README is rendered from this directory. It shows one pane: an agent is working, the Rex server restarts (simulated), the new shell shows what was running and fills in the resume command, Enter brings the session back, and plain `rxr` lists the pane's history. It loops.

Everything in frame is fake data produced by the real `src/rxr.zsh` and `target/release/rxr-core` of this checkout, not an installed rxr. The agents are labelled stand-ins (`agent.zsh`), `rex` is a stub, and every shell runs under `env -i` with HOME and the XDG dirs inside the work dir, so your own shell config, agents and Rex are never touched.

| File | What it does |
| --- | --- |
| `render.sh` | Checks the prerequisites, runs vhs on the tape, checks the clock, adds the keycap |
| `rxr.tape` | The [VHS](https://github.com/charmbracelet/vhs) script: window, theme (Rex's `merino-dark`), pacing |
| `demo.rs` | Creates the demo environment, runs the `rex` stub and drives the simulated restart |
| `agent.zsh`, `tool.zsh`, `zshrc` | Shell fixtures for the demo agents, commands and prompt |
| `keycap.rs` | Draws the Enter keycap over the frame where Enter is pressed |

## Prerequisites

The render script runs `make build` and `cargo build --release --locked --example demo` using the [source build tools](../../CONTRIBUTING.md).

macOS with Homebrew:

```sh
brew install vhs starship zsh-syntax-highlighting
brew install --cask font-maple-mono-nf-cn
brew install webp   # optional: the .webp copy
```

- vhs 0.12 or later; it brings ttyd and ffmpeg, which `keycap.rs` also uses.
- starship 1.27 or later. The prompt is its built-in `gruvbox-rainbow` preset, generated into the demo HOME; your own `starship.toml` is not read.
- The font "Maple Mono NF CN". Without it the browser vhs drives falls back to another font and the columns no longer line up, so `render.sh` stops.
- zsh-syntax-highlighting: an existing copy is used (oh-my-zsh custom or bundled plugin, or Homebrew). Only its script is read.

## Run

From the repository root:

```sh
docs/demo/render.sh
```

The take, setup included, runs well under a minute; the GIF is about 28 seconds. The prompt clock reads 09:41 throughout: the demo's processes run in a time zone chosen for that, and the machine's clock is untouched. If a prompt was drawn outside 09:41 anyway (a take that crossed a minute), `render.sh` says so; render again.

## Output

Everything goes to a new `/tmp/rxr-demo.XXXXXX`, or to `RXR_DEMO_DIR` if set (it must not hold a previous render):

- `out/rxr.gif`, `out/rxr.mp4`, `out/rxr.webp`: the demo
- `frames/*.png`: stills of each beat, for review
- `root/`: the demo world, kept for inspection

To update the README, copy `out/rxr.gif` over `docs/demo/rxr.gif`.
