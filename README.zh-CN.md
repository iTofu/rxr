# rxr

[Rex](https://www.superlogical.com/) 服务端重启后的按窗格会话历史与接回命令预填工具——绝不自动执行。

[English](README.md) | 中文

![rxr 在 Rex 窗格里：agent 正在工作，Rex 服务端重启，新 shell 预填好接回命令，回车接回会话](docs/demo/rxr.gif)

Rex 服务端重启后（Restart Server、服务端更新、崩溃或 Mac 重启），窗格和布局会回来，但里面原本在跑的程序不会。新 shell 出第一个提示符时，rxr 会说明这里之前在跑什么：如果是被打断的 **Claude Code、Codex、Antigravity CLI（`agy`）、Copilot CLI、Pi 或 opencode** 会话，就把接回命令预填到命令行；如果窗格最后跑的是普通命令，就只列出最近 3 条、不预填。rxr 自己不执行任何命令——命令摆在那里，回车由你来按。

与 [Rex 自带的恢复](https://www.superlogical.com/rex/docs/features/session-restore) 互补：覆盖还没上报 OSC 7577 的 agent、按窗格保留历史，且自动跳过 Rex 已经恢复的窗格。*（只重启 Rex App 客户端不会结束你的 shell，也就没有什么要恢复的。）*

```sh
brew install iTofu/tap/rxr
rxr setup   # 可先预览改动：rxr setup --dry-run
```
*Rex 窗格里需要用 **zsh**，并且 `rex` 命令要在 `PATH` 里。[完整安装](#安装) · [卸载](#卸载)*

## 效果

Rex 服务端重启时这个窗格正在跑 Claude Code（会话 ID 在这里做了截短）：

```text
── Rex 重启前，这个窗格在跑 ────────────────────────────────
  Claude Code  会话 3f2a9c1e  被重启打断  （最后记录 11-28 14:40:12）
  原命令  claude
  目录    ~/code/app
  最后在  ~/code/app/src
  命令已经填好，回车接回；不想接回就按 Ctrl-C 清掉。看更多：rxr
$ rxr resume 3f2a9c1e-…  # claude --resume 3f2a9c1e-…
```

窗格最后跑的是普通命令。这时什么都不预填，更早的 agent 会话只提一行：

```text
── Rex 重启前，这个窗格最近的命令 ──────────────────────────
  更早还有 Claude Code 会话 3f2a9c1e ×2（被打断），敲 rxr 查看
  目录    ~/code/app
  11-28 16:03:20  已结束      npm run build
  11-28 16:04:47  已结束      git status ×2
  11-28 16:05:31  被重启打断  npm run dev
$
```

`rxr` 列出这个窗格跑过的东西。最新的一条在最下面、紧挨着提示符，编号是 1：

```text
$ rxr
  #  时间            类型         状态    内容              目录
  4  11-28 13:16:40  命令         已退出  git pull          ~/code/app
  3  11-28 13:18:22  Claude Code  已退出  会话 8b71d04a     ~/code/app
  2  11-28 13:33:05  命令         已退出  npm test ×3       ~/code/app
  1  11-28 13:35:51  Claude Code  被打断  会话 3f2a9c1e ×2  ~/code/app  ← 已预填
  各家最后记录：Claude 11-28 13:35:51 · agy 无记录 · Codex 无记录 · Copilot 无记录 · Pi 无记录 · opencode 无记录
$ rxr resume 3f2a9c1e-…  # claude --resume 3f2a9c1e-…
```

正常退出的会话也会留在列表里。即使中间跑过其他命令，在同一窗格敲 `rxr` 就能预填最近一条可接回的会话命令，按回车即可接回。

## rxr 记什么

| 窗格里跑的 | 记成 | 服务端重启后 |
| --- | --- | --- |
| Claude Code、Codex、Antigravity CLI、Copilot CLI、Pi、opencode | 对应的 agent，带会话 ID | 提示里说明会话被打断，并预填接回命令。 |
| rxr 认得的其他 agent CLI：`aider`、`gemini`、`goose`、`amp`、`crush`、`cursor-agent`、`droid`、`kimi`、`qwen` | 对应的 agent，只记名字，没有会话 ID | 提示里说明它被打断，并列出原命令和目录。不预填。 |
| 其他任何命令 | 普通命令 | 提示里列出最近 3 条，被打断的会标出来。从不预填。 |

按命令的第一个词判断，所以 `npx opencode` 算普通命令。agent 报上自己的会话后（第一行），不管当初敲的是什么，这条记录都变成那个会话。`opencode` 和 `copilot` 也按名字认：没报上会话的运行（比如 `copilot -p`）按第二行记。`pi` 不按名字认，因为别的程序也可能叫 `pi`：要等 Pi 报上会话，才算 Pi。

## 行为

- **只预填，不执行。** 接回命令放到命令行上，同时写进 shell 历史（只写一次）。有的工具会替你把接回命令敲好并直接运行；rxr 停在回车之前。重启之后你未必还想接回那个会话，而误跑一条命令的代价比多按一个键大。
- **按窗格最后做的事决定提示内容。**
  - 被打断的 agent 会话：预填接回命令，每次重启都填。
  - 正常退出的 agent：接回命令只写进历史，按 ↑ 能翻到。
  - 判断不了是不是被打断的 agent：只给提示。
  - 没有会话 ID 的 agent：列出原命令和目录；窗格里有更早、能接回的会话时，再提一行。什么都不预填。
  - 普通命令：列出最近 3 条命令，更早的 agent 会话只提一行（有能接回的就提能接回的），什么都不预填。

  会话后来已经在别的窗格接回过，就不再预填；agent 自己已经删掉的会话，不显示提示。
- **重复的合成一行。** 同一个会话，或者同一目录下同一条命令，只占一行，后面用 `×N` 标次数。
- **新的在下面。** 列表和终端一样，旧的在上、新的紧挨着提示符，第 1 条是最新的。时间是本地时间，精确到秒（`MM-DD HH:MM:SS`）。
- **避免重复接回。** 不同会话可以同时接回。两个 shell 接回同一会话时，即使一个用前缀、另一个用完整 ID，`rxr resume` 也会在同一把锁下检查会话是否已在运行。拿不到所需的锁就停止接回。检查会话或向 shell 传递启动命令时按 Ctrl-C 会恢复原有记录并返回 130。遇到进程号复用时，rxr 取同一 agent、同一 PID 的最新记录判断会话是否在运行。
- **Codex 重连。** 只有共享后台进程持有会话时，rxr 直接调用 `codex resume`。此前，rxr 会等待后台进程释放会话，最长等 90 秒。rxr 会检查已记录的终端、显式按 ID 接回的终端和独立写入会话的进程。仅通过共享后台连接、又缺少终端记录的客户端可能无法识别。Copilot CLI、Pi 和 opencode 的检查只依赖 rxr 自己的记录。
- **手敲的接回也算。** 在提示符下直接敲的 `claude -r` / `--resume <ID>`、`codex resume <ID>`、`agy -r` / `--resume` / `--conversation <ID>`、`copilot -r` / `--resume <ID>`、`pi --session <ID>`、`opencode -s` / `--session <ID>` 会被马上认作对应的会话，agent 还没报上来也一样：别的窗格里的 `rxr resume` 会当场拒绝。
- **tmux、screen 里不管。** 从 Rex 窗格里启动的 tmux 或 screen 会继承这个窗格的 ID，用在它们自己的窗格上是错的，所以 rxr 在里面什么都不记，也什么都不显示。
- **语言。** 默认英文；`LC_ALL`、`LC_MESSAGES`、`LANG` 里第一个非空的以 `zh` 开头时用中文。用 `rxr config set lang en` 或 `zh` 可以无视系统语言直接指定（见[设置](#设置)），重启提示、`rxr` 和安装器都照这个来。设了 `NO_COLOR` 或 stderr 不是终端时不输出颜色。

## 环境要求

- [Rex](https://www.superlogical.com/rex/docs/installation)，并且 `rex` 命令在 `PATH` 里。rxr 用它显示 `rxr -a` 里的窗格名称，以及每天清理已关闭窗格的记录。
- Rex 窗格里的 shell 是 zsh。
- Linux 上需要 `ps` 和 `lsof`（用来判断会话是否还在运行）。macOS 上 rxr 直接向系统查询，不需要它们。
- 从源码安装需要 Rust 1.80+、Cargo、`make` 和 C 编译器（用来编译内置的 SQLite）。
- CI 覆盖 macOS、Ubuntu 和 Debian 13 容器。真实 Rex Server 重启接回在 macOS 上验收。
- 要记 agent 会话，得装了下面任意一个 agent。rxr 往各家自己的配置里加 hook：

| Agent | 配置文件 | Hook 事件 |
| --- | --- | --- |
| [Claude Code](https://claude.com/product/claude-code) | `~/.claude/settings.json`（设了 `CLAUDE_CONFIG_DIR` 时是 `$CLAUDE_CONFIG_DIR/settings.json`） | `SessionStart`、`SessionEnd` |
| [Codex](https://github.com/openai/codex) | `~/.codex/hooks.json`（设了 `CODEX_HOME` 时是 `$CODEX_HOME/hooks.json`） | `SessionStart`、`SessionEnd` |
| [Antigravity CLI](https://antigravity.google/cli) | `~/.gemini/config/hooks.json` | `SessionStart`、`PreInvocation` |
| [Copilot CLI](https://github.com/github/copilot-cli) | `~/.copilot/hooks/rxr.json`（设了 `COPILOT_HOME` 时在它下面），rxr 自己的 hook 文件 | `SessionStart`、`SessionEnd` |
| [Pi](https://github.com/earendil-works/pi) | `~/.pi/agent/extensions/rxr.ts`（设了 `PI_CODING_AGENT_DIR` 时在它下面），rxr 自己的扩展 | `session_start`、`session_shutdown` |
| [opencode](https://opencode.ai) | `$OPENCODE_CONFIG_DIR`（否则即 `$XDG_CONFIG_HOME/opencode`，默认 `~/.config/opencode`）：`plugins/rxr/tui.ts`（rxr 自己的文件，由 2.x 自动发现），以及 1.x 使用的 `tui.json`（只有 `tui.jsonc` 时改它）中指向 `~/.local/share/rxr/rxr-opencode.ts`（Homebrew 装的是 `$(brew --prefix)/opt/rxr/libexec/rxr-opencode.ts`）的 `plugin` 条目 | 界面上显示的会话，以及退出 |

某个 agent 的目录（`~/.claude`、`~/.codex`、`~/.gemini/antigravity-cli`、`~/.copilot`、`~/.pi/agent`、`~/.config/opencode`）不存在时，安装器会跳过它。装好那个 agent 之后再跑一遍安装（或 `rxr setup`）即可。

Codex 在你批准之前不会执行新加的 hook：装完后打开 Codex，运行 `/hooks`，批准 rxr 的条目。每次安装器改动了 Codex 的 hook，都会提醒你这一步。

Codex 使用共享后台进程时，rxr 按工作目录查找交互式终端，也支持 `-C` 和 `--cd` 指定的含空格目录。多个终端匹配时，rxr 在后台向 Rex 查询 `program_resume_records`。新会话可能到首轮结束才上报。只要 Rex 显示候选进程仍在工作或等待用户确认，且该进程尚未上报会话，rxr 就继续等待恢复事件并定期复查。只有 OSC 7577 上报的进程号和会话 ID 能唯一确定窗格时才记录。接回命令由 rxr 根据 ID 生成。

找到交互式终端后，rxr 会先把完整会话 ID、启动目录和候选进程的身份信息暂存到私有目录 `$XDG_STATE_HOME/rxr/.pending/`（默认 `~/.local/state/rxr/.pending/`）。只有一个候选时通常会立即确认归属。如果获取锁超时或匹配进程提前退出，查看窗格历史或运行 `rxr -a` 时会重新核对原来的客户端。客户端已经退出或上报冲突时，`rxr -a` 会单独列出待确认的 ID。可以用 `rxr resume <完整会话 ID>` 手动接回。自动预填需要先确认会话归属。

旧版 Codex 或 Rex 可能缺少这项上报。`--worktree` 启动的共享终端也可能无法按目录定位。若列表里只有普通命令，可以在原目录执行 `rxr resume <完整会话 ID>`。直接敲的 `codex resume <ID>` 也能从命令行识别。

Copilot CLI、Pi、opencode：

- Copilot CLI：只记终端上的交互界面；`copilot -p` / `--prompt`、`--acp` 和各个子命令不记。Copilot CLI 跑起来是一个启动进程加一个同名子进程，rxr 记的是启动进程，也就是 shell 启动的那个。
- Pi：扩展只报 Pi 的交互界面、并且会话会保存的情况；`--print`、`--mode json` / `rpc`、`--no-session` 都不报。用 `--session-dir` 存的会话，只有 `PI_CODING_AGENT_SESSION_DIR` 或 Pi 的 `sessionDir` 设置指向同一个目录时才找得到，`pi --session <ID>` 也一样。Pi 1.7.0 起还会自己告诉终端怎么接回（OSC 7577）；rxr 和它的配合方式与和 Rex 自带恢复的一样（见下文）。
- **opencode** 1.x 和 2.x 仅支持通过 `opencode` 命令启动。TUI 插件每秒检查一次当前活动的根会话，查看子 agent 时也记录所属的根会话。迁移后，2.x 加载 `plugins/rxr/tui.ts`，会忽略 `cli.json` 中残留的 `rxr-opencode.ts` 条目。
- **opencode 会话缺失时**，列表仍保留历史记录。通过只读查询确认会话缺失后，`rxr` 会跳过它，`rxr N` 会提示该条目对应的会话已缺失。由于 opencode 2.x 可能用缺失的 ID 新建会话，`rxr resume` 会在启动前再次检查。数据库无法读取时，查询结果为未知。设置 `OPENCODE_DB=:memory:` 时，rxr 会跳过磁盘查询。
- 同一个进程里的 `/new`、`/clear`、`/resume` 这类命令，会把窗格的记录挪到新会话上。

## 安装

### Homebrew

```sh
brew install iTofu/tap/rxr
rxr setup
```

Homebrew 把运行文件放在 `$(brew --prefix)/opt/rxr/libexec/` 下。`rxr setup` 用这个固定路径往 `~/.zshrc` 里加一行，给已安装的 agent 配好 hook，并把 Pi 扩展和 opencode 2.x 插件分别复制到各自的目录里。想先预览，用 `rxr setup --dry-run`。重复运行不会再改动任何东西。在 Rex 窗格里新开一个 shell 就开始记录。

> **之前用 `make install` 装过？** 先在仓库里运行一次 `make uninstall`，再新开一个 shell（或者把上面的命令换成 `command rxr setup`）：已经打开的 shell 里加载的 `rxr` 函数属于旧的安装，不认识 `setup`。两种安装方式同一时间只用一种；它们把自己写过什么记在同一个文件里，所以任何一种的卸载都会把另一种写的 hook 和 `~/.zshrc` 那一行一起撤掉。

### 从源码安装

核心和安装器编译成同一个 Rust 原生可执行文件 `rxr-core`。它内置 SQLite，用来以只读方式检查 opencode 会话。

```sh
git clone https://github.com/iTofu/rxr
cd rxr
make install
```

`make install` 先运行 `cargo build --release --locked`，再调用 `target/release/rxr-core install`。想先看看会改哪些地方，用 `make dry-run`。它也会编译 `rxr-core`，调用安装器时加上 `--dry-run`。

- 安装器把 `rxr-core`、`rxr.zsh` 和 opencode 1.x 插件 `rxr-opencode.ts` 复制到 `~/.local/share/rxr/`（即 `$XDG_DATA_HOME/rxr`）。
- 在 `~/.zshrc`（设了 `ZDOTDIR` 时是 `$ZDOTDIR/.zshrc`，环境变量或 `~/.zshenv` 里设的都算）末尾加一行以 `# rxr` 结尾的配置，只在 Rex 窗格里的交互式 shell 中加载 `rxr.zsh`。
- 加上前面表格里的 hook 条目。Claude Code 和 Codex 只加 rxr 自己的 handler，你自己的 handler 原样保留，在同一个分组里也不动。Antigravity CLI 则单独加一个名为 `rxr` 的分组。opencode 会写入 `plugins/rxr/tui.ts`（供 2.x 自动发现，不碰 `cli.json`），并在 `tui.json(c)` 的 `plugin` 末尾加一项（保持你的插件顺序；如果已有 `cli.json` 且没有 `tui.json` / `tui.jsonc`，则跳过创建 `tui.json`）。Copilot CLI 的 hook 文件、Pi 的扩展和 opencode 的 `plugins/rxr/tui.ts` 都是 rxr 自己的文件，整个写入（里面写着装好的 `rxr-core` 的路径）。同名但不是 rxr 写的文件不会被改动。

重复运行没有副作用。改配置文件之前，会先复制一份到 `~/.local/state/rxr/.backups/`，并打印备份的路径。改过的 JSON 文件会按两个空格缩进写回；键、值和它们的顺序不变。输出里只有文件名和键名，不打印文件内容。不是合法 JSON、或者结构和预期不符的配置文件不会被改动。

在 Rex 窗格里新开一个 shell 就开始记录。

### 升级

用 Homebrew 升级后，再跑一遍 `rxr setup`。它会更新 hook，也会更新 Pi 扩展和 opencode 2.x 插件在各自目录里的副本。

```sh
brew upgrade rxr && rxr setup
```

Codex 的 hook 命令未变时，原有授权继续有效。

从源码安装的用户在仓库目录中运行以下命令。

```sh
git pull && make install
```

`make install` 可以直接覆盖从源码安装的旧版，包括 Python 版。原来调用 `python3 install.py` 的脚本，请按用途改为 `make install`、`make dry-run` 或 `make uninstall`。安装器会在原路径替换 `rxr-core`，清理旧的 Python 模块。窗格历史、待确认的 Codex 会话记录、设置和备份都保留在原处。

升级后，在 Rex 窗格中新开一个 shell 来加载新版 zsh hook。已打开的 shell 下次调用时就会用到新版 `rxr-core`。重启 Pi 和 opencode 后，各自的新版插件生效。

## 用法

```text
rxr               列出本窗格的记录，预填最近一条可接回的 agent 会话命令
rxr N             若第 N 条记录可接回，预填其命令（1 是最新的一条）
rxr -a            列出所有窗格的记录，包括已经关掉的（保留 90 天）
rxr resume <ID>   检查会话是否已在运行，若可接回，
                  就回到启动目录执行 agent 自己的接回命令
                  （claude --resume / codex resume / agy --resume / copilot --resume= / pi --session / opencode -s）
rxr config        列出设置：当前值，以及它来自配置文件还是默认值
rxr config get 键 | set 键 值 | unset 键
                  读取或修改设置
rxr setup         Homebrew 安装用：加上 agent 的 hook 和 ~/.zshrc 那一行（加 --remove 是撤掉它们）
rxr -h            显示这段说明
rxr -V            显示版本号
```

- `rxr resume` 接受至少 8 位且唯一的 ID 前缀。列表和重启提示通常显示前 8 位，opencode 显示前 12 位。rxr 会跨窗格检查短 ID。不同会话的短 ID 冲突时，即使只查看当前窗格，也会显示完整 ID。给出未记录的完整 ID 时，rxr 会查找各个受支持的 agent 的会话存储。
- agent 在启动时的目录里运行，你当前 shell 的目录不变。用 `/cd` 换过目录的 Claude Code 会话，会在它现在所在的目录接回，这个目录从 Claude Code 自己的会话记录里读。目录已经不存在时，rxr 会说明，并改在当前目录接回。
- 预填的那一行（以及写进历史的那一行）只有在 zsh 开了 `interactivecomments` 选项时才是 `rxr resume <ID>  # <原生命令>`。没开的话，zsh 会把注释当成命令的一部分，所以只填 `rxr resume <ID>`。
- 列表下方的「各家最后记录」显示各个 agent 的 hook 最近一次成功写入会话记录的时间。Codex 长期显示「无记录」时，可在 `/hooks` 中检查授权。
- 退出码：没东西可列、没东西可预填时是 0；参数不对（没有这一条、ID 前缀对应多个会话、没有这个设置）是 2；接不回（没有会话 ID、找不到、已经在运行），或者 `rxr config set` / `unset` 写不进配置文件，是 1；`rxr resume` 被 Ctrl-C 取消是 130。

## 设置

设置放在 `~/.config/rxr/config`（即 `$XDG_CONFIG_HOME/rxr/config`）：每行一个 `键 = 值`，`#` 之后是注释。可以用 `rxr config` 改，也可以直接编辑这个文件。

```sh
rxr config                 # lang = auto（默认值；可选：auto | en | zh）
rxr config set lang zh     # 不管系统语言是什么，都用中文
rxr config get lang        # zh
rxr config unset lang      # 恢复默认
```

| 键 | 可选值 | 默认 |
| --- | --- | --- |
| `lang` | `auto`（跟随系统语言）、`en`、`zh` | `auto` |

文件里没设、或者设成 rxr 不认识的值的键，取默认值。`rxr config set` 会拒绝不认识的键和值；它在原位置替换这个键的那一行，其他行和注释原样保留。写入是原子的，目录不存在时会自动创建。

## 工作原理

- `rxr.zsh` 注册了 zsh 的 `preexec` 和 `precmd`。命令开始前，把它记为「运行中」写进窗格的记录；提示符回来时，补上退出码。
- agent 的 hook 调用 `rxr-core hook <agent> <start|end>`，记录交互式会话的 ID、进程和启动目录。rxr 跳过子 agent 和批处理任务。核心会把 hook 异常发生的时间和错误类型写入 `.hook-log`。Pi 和 opencode 的上报进程运行超过 3 秒时，插件会终止该进程，等它退出后再发送下一条上报。
- Rex 用 `REX_BLOCK` 标识窗格。每个窗格的记录保存在 `~/.local/state/rxr/<窗格 ID>`（即 `$XDG_STATE_HOME/rxr`），最多 10 条。普通命令保留最新 3 条和仍在运行的命令。日常记录写入等锁超时后可以继续，接回会话时必须取得所需的锁。
- 新 shell 出第一个提示符时，如果写下这个窗格最后一条记录的 shell 已经不在了，rxr 就当作发生了重启，显示上面的提示。Mac 重启后，别的进程可能占用那个 shell 的 PID，所以 rxr 还会拿进程的启动时间和这条记录核对。
- 新开的 Rex 交互式 shell 在运行期间会持有私有文件 `.shell-<进程号>` 的锁。即使最后一条命令已被合并或淘汰，rxr 依然能定位窗格。对升级前打开的 shell，rxr 读取原始历史行来判断归属。
- 每天一次，`rxr-core gc` 向 Rex 查询哪些窗格还在。已关闭窗格的记录，在 rxr 第一次发现它关闭的 90 天后删除。连不上 Rex 时保留窗格历史。每日清理还会移除失效的 shell 标记以及超过 90 天的待确认记录，这两项可以离线完成。

每条记录包含：开始时间和最后更新时间、状态、退出码、agent 名或 `cmd`、会话 ID、shell 和 agent 的进程号、启动目录（Claude Code 还有最后所在目录）、敲下的命令原文（最多 300 个字符），以及重复次数。

**隐私。** 记录只留在本机，rxr 不发任何网络请求。记录目录只有你自己能访问（`700`），每个记录文件是 `600`。以空格开头的命令不记，不管 `HIST_IGNORE_SPACE` 开没开；匹配 `$HISTORY_IGNORE` 的命令也不记。看起来含密钥的命令存成 `<程序名> [hidden]`，写到磁盘上的只有程序名。「看起来含密钥」指命令里任何位置出现 `token`、`key`、`secret`、`password`、`passwd`、`auth`、`bearer`（不分大小写，所以 `--author` 也算），或者有一串 20 个以上、不属于 UUID 或 opencode 会话 ID 的字母数字（ID 要单独成段才算，嵌在更长的一串字母数字里不算）。用空格开头启动的 agent，hook 照样会按会话 ID 记下它，只是不记命令行。

## 和 Rex 自带的恢复一起用

Rex 可以根据 agent 通过带签名的 OSC 7577 上报的命令恢复窗格，是否自动执行取决于 Rex 的信任规则。Claude Code 通过 `rex skill setup` 安装的 hook 上报，Pi 从 1.7.0 起支持上报，Codex CLI 0.177.4 也会在满足条件时为已保存的本地会话上报。即使 Rex 需要你确认恢复命令，rxr 仍能用上报的进程号和会话 ID 匹配窗格。rxr 为各窗格保留历史，在需要手动接回时预填命令，由你按回车执行。

Rex 1.0 及以后在新 shell 中定时运行恢复命令，更早的版本使用 `rex-run`。rxr 会记录这两种恢复命令，并跳过该窗格的提示。若按 Ctrl-C 中断 Rex 恢复的 agent 后立即输入下一条命令，rxr 会先记下上一条命令的退出状态。

## 卸载

Homebrew 装的：

```sh
rxr setup --remove
brew uninstall rxr
```

`rxr setup --remove` 撤掉 `rxr setup` 加上的东西，规则和下面一样。运行文件由 `brew uninstall` 删除。想先预览，用 `rxr setup --remove --dry-run`。

从源码装的：

```sh
make uninstall
```

想先预览卸载会改哪些地方，先运行 `make build`，再运行 `target/release/rxr-core install uninstall --dry-run`。

- `make uninstall` 会删掉安装时复制过去的三个运行文件、`~/.zshrc` 里那一行、rxr 自己的 hook handler 和 opencode 的 `plugin` 条目，以及 rxr 自己的文件（Copilot CLI 的 `hooks/rxr.json`、Pi 的 `extensions/rxr.ts`、opencode 的 `plugins/rxr/tui.ts`）。由安装新建、删完变空的配置文件和目录也会一并删掉。
- 卸载时，rxr 会检查 Claude Code、Codex、zsh、Copilot CLI、Pi 和 opencode 的当前目录及安装清单记录的旧目录。修改 `CLAUDE_CONFIG_DIR`、`CODEX_HOME` 或 `ZDOTDIR` 后，请在新环境中重新运行 `rxr setup` 或 `make install`。对 0.1.2 之前的安装，只有安装器当时新建了 `settings.json` 或 `.zshrc`，才能从旧清单找回对应目录。若原文件早已存在且旧目录未被记录，请检查其中是否还留有 rxr 条目。
- 安装清单无法读取或格式错误时，安装、设置和卸载会停止，修复清单后可重试。卸载会跳过并列出其他工具写入的同名文件。安装前已有的 opencode `plugin` 列表即使清空也会保留。
- 某个配置文件清理不了（比如不是合法的 JSON）时，卸载会列出它、保留复制过去的文件并以失败退出。自己删掉其中 rxr 的条目，再运行一次卸载。
- 记录和配置备份留在 `~/.local/state/rxr/`，卸载时会打印它们的位置；不想要就自己删掉这个目录。
- 设置文件 `~/.config/rxr/config` 是你自己的，卸载不会动它，并会在输出里说明。

## 参与贡献

`make test` 通过 `cargo test --release --locked` 运行 Rust 单元测试和黑盒测试。重启测试用 `tmux`，插件测试用 Node.js。

欢迎反馈 bug、提交修复，或为更多 agent CLI 添加支持，详见 [CONTRIBUTING.md](CONTRIBUTING.md)（英文）。

## 许可证

MIT，见 [LICENSE](LICENSE)。
