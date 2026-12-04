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
*需要 Rex 窗格使用 **zsh**、Python 3.9+ 及 `PATH` 里的 `rex` 命令（在 macOS 上测试过；Linux 应该也能用，但测得少）。[完整安装](#安装) · [卸载](#卸载)*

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

列表里不只有被重启打断的会话，自己正常退出的也会留着。过一会儿想在同一个窗格里接回最近那个，就算中间又跑过别的命令，直接敲 `rxr` 就行。它会把最新一条 agent 会话的接回命令预填好，回车即可，不用自己去翻会话 ID。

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
- **不会重复接回。** 会话已经在运行时，`rxr resume` 会拒绝，并告诉你它在哪里运行。有一个例外：Codex 界面（TUI）没了以后（比如 Rex 刚重启），Codex 共用的后台进程还会占着这个会话一分钟左右。这时 `rxr resume` 会等它放开，最多等 90 秒（Ctrl-C 取消），然后接回。等完还占着的话，这个会话可能在别处的 Codex 里开着，`rxr resume` 会拒绝。两个 shell 同时接回同一个会话，只有一个会接回，另一个拒绝。被拒绝或取消的接回不留记录，所以窗格下次的提示照样会提供这个会话。Copilot CLI、Pi、opencode 的这项检查只靠 rxr 自己的记录：在 Rex 以外的终端里、或者在 rxr 没记到的进程里开着的会话，还是可能被再接回一次。
- **手敲的接回也算。** 在提示符下直接敲的 `claude -r` / `--resume <ID>`、`codex resume <ID>`、`agy -r` / `--resume` / `--conversation <ID>`、`copilot -r` / `--resume <ID>`、`pi --session <ID>`、`opencode -s` / `--session <ID>` 会被马上认作对应的会话，agent 还没报上来也一样：别的窗格里的 `rxr resume` 会当场拒绝。
- **tmux、screen 里不管。** 从 Rex 窗格里启动的 tmux 或 screen 会继承这个窗格的 ID，用在它们自己的窗格上是错的，所以 rxr 在里面什么都不记，也什么都不显示。
- **语言。** 默认英文；`LC_ALL`、`LC_MESSAGES`、`LANG` 里第一个非空的以 `zh` 开头时用中文。用 `rxr config set lang en` 或 `zh` 可以无视系统语言直接指定（见[设置](#设置)），重启提示、`rxr` 和安装脚本都照这个来。设了 `NO_COLOR` 或 stderr 不是终端时不输出颜色。

## 环境要求

- [Rex](https://www.superlogical.com/rex/docs/installation)，并且 `rex` 命令在 `PATH` 里。rxr 用它显示 `rxr -a` 里的窗格名称，以及每天清理已关闭窗格的记录。
- Rex 窗格里的 shell 是 zsh。
- Python 3.9 或更新版本。版本更低时安装脚本会拒绝安装。Homebrew 装的用 macOS 自带的 `/usr/bin/python3`（Linux 上用 Homebrew 的 Python）。
- `ps` 和 `lsof`（用来判断会话是否还在运行）。
- 在 macOS 上测试过。Linux 应该也能用，但测得少。
- 要记 agent 会话，得装了下面任意一个 agent。rxr 往各家自己的配置里加 hook：

| Agent | 配置文件 | Hook 事件 |
| --- | --- | --- |
| [Claude Code](https://claude.com/product/claude-code) | `~/.claude/settings.json`（设了 `CLAUDE_CONFIG_DIR` 时是 `$CLAUDE_CONFIG_DIR/settings.json`） | `SessionStart`、`SessionEnd` |
| [Codex](https://github.com/openai/codex) | `~/.codex/hooks.json` | `SessionStart`、`SessionEnd` |
| [Antigravity CLI](https://antigravity.google/cli) | `~/.gemini/config/hooks.json` | `SessionStart`、`PreInvocation` |
| [Copilot CLI](https://github.com/github/copilot-cli) | `~/.copilot/hooks/rxr.json`（设了 `COPILOT_HOME` 时在它下面），rxr 自己的 hook 文件 | `SessionStart`、`SessionEnd` |
| [Pi](https://github.com/earendil-works/pi) | `~/.pi/agent/extensions/rxr.ts`（设了 `PI_CODING_AGENT_DIR` 时在它下面），rxr 自己的扩展 | `session_start`、`session_shutdown` |
| [opencode](https://opencode.ai) | `$OPENCODE_CONFIG_DIR`（否则即 `$XDG_CONFIG_HOME/opencode`，默认 `~/.config/opencode`）：`plugins/rxr/tui.ts`（rxr 自己的文件，由 2.x 自动发现），以及 1.x 使用的 `tui.json`（只有 `tui.jsonc` 时改它）中指向 `~/.local/share/rxr/rxr-opencode.ts`（Homebrew 装的是 `$(brew --prefix)/opt/rxr/libexec/rxr-opencode.ts`）的 `plugin` 条目 | 界面上显示的会话，以及退出 |

某个 agent 的目录（`~/.claude`、`~/.codex`、`~/.gemini/antigravity-cli`、`~/.copilot`、`~/.pi/agent`、`~/.config/opencode`）不存在时，安装脚本会跳过它。装好那个 agent 之后再跑一遍安装（或 `rxr setup`）即可。

Codex 在你批准之前不会执行新加的 hook：装完后打开 Codex，运行 `/hooks`，批准 rxr 的条目。每次安装脚本改动了 Codex 的 hook，都会提醒你这一步。

已知限制：Codex 在一个共用的后台进程里跑会话，rxr 只能通过正在运行的 Codex 界面（TUI）找到所在的窗格：在终端上运行、并且在会话所在目录开会话的那个界面（`codex exec` 这类非交互运行不算）。界面的目录是它的 `-C` / `--cd` 目录，没有就是它的工作目录。即使只开着一个界面，目录也要对得上，因为从 ChatGPT 远程发起的会话也跑在这个后台进程里。没有界面对得上，或者不止一个对得上（两个界面在同一个目录），rxr 分不清会话属于哪个窗格，就不记它。用 `--worktree` 启动的界面永远对不上，因为 rxr 不知道它的目录。在提示符下直接敲的 `codex resume <ID>` 仍然会按命令行记下来。

Copilot CLI、Pi、opencode：

- Copilot CLI：只记终端上的交互界面；`copilot -p` / `--prompt`、`--acp` 和各个子命令不记。Copilot CLI 跑起来是一个启动进程加一个同名子进程，rxr 记的是启动进程，也就是 shell 启动的那个。
- Pi：扩展只报 Pi 的交互界面、并且会话会保存的情况；`--print`、`--mode json` / `rpc`、`--no-session` 都不报。用 `--session-dir` 存的会话，只有 `PI_CODING_AGENT_SESSION_DIR` 或 Pi 的 `sessionDir` 设置指向同一个目录时才找得到，`pi --session <ID>` 也一样。Pi 1.7.0 起还会自己告诉终端怎么接回（OSC 7577）；rxr 和它的配合方式与和 Rex 自带恢复的一样（见下文）。
- opencode：支持 opencode 1.x 和 2.x（使用各自的 TUI 插件；服务端插件不行，它不在窗格里运行）。只支持 `opencode` 命令（不支持 `opencode2` 和 `opencode2-node`）。插件每秒看一次界面上显示的是哪个会话（子 agent 的会话会归并到它所属的根会话；2.x 里一个 TUI 打开多个标签页时，只记录当前活动的那个根会话）。预填之前，rxr 会只读确认会话还在 opencode 的数据库里（存在 `session_v2` 表时查 `select 1 from session_v2 where id = ?`，否则查 `select 1 from session where id = ?`，别的都不读）；2.x 中给 `-s <ID>` 传入不存在的 ID 时，会在发出第一条 prompt 时用该 ID 创建新会话。若 opencode 2.x 曾把旧的 `tui.json` 迁移到 `cli.json`，`cli.json` 里可能会留有一条无害的失效 `rxr-opencode.ts` 路径条目，2.x 实际加载的是 `plugins/rxr/tui.ts`；卸载之后它也无害：2.x 把它当作不支持的插件，不弹提示，也不列进插件列表。
- 同一个进程里的 `/new`、`/clear`、`/resume` 这类命令，会把窗格的记录挪到新会话上。

## 安装

### Homebrew

```sh
brew install iTofu/tap/rxr
rxr setup
```

Homebrew 不能往你的主目录里写东西，所以 `~/.zshrc` 那一行和各个 hook 条目由 `rxr setup` 来加。它做的事和下面的安装脚本一样，只是不复制脚本：脚本留在 Homebrew 放的位置，写进配置的路径都是 `$(brew --prefix)/opt/rxr/libexec/`，这个路径不随版本变化。想先预览，用 `rxr setup --dry-run`。重复运行不会再改动任何东西。在 Rex 窗格里新开一个 shell 就开始记录。

> **之前用 `make install` 装过？** 先在仓库里运行一次 `make uninstall`，再新开一个 shell（或者把上面的命令换成 `command rxr setup`）：已经打开的 shell 里加载的 `rxr` 函数属于旧的安装，不认识 `setup`。两种安装方式同一时间只用一种；它们把自己写过什么记在同一个文件里，所以任何一种的卸载都会把另一种写的 hook 和 `~/.zshrc` 那一行一起撤掉。

### 从源码安装

不想添加 tap 的话：

```sh
git clone https://github.com/iTofu/rxr
cd rxr
make install          # 或者：python3 install.py
```

想先看看会改哪些地方，用 `make dry-run`（即 `python3 install.py --dry-run`）。

安装脚本做这几件事：

- 把 `rxr-core`、`rxr.zsh` 和 opencode 1.x 插件 `rxr-opencode.ts` 复制到 `~/.local/share/rxr/`（即 `$XDG_DATA_HOME/rxr`）；
- 在 `~/.zshrc`（设了 `ZDOTDIR` 时是 `$ZDOTDIR/.zshrc`，环境变量或 `~/.zshenv` 里设的都算）末尾加一行以 `# rxr` 结尾的配置，只在 Rex 窗格里的交互式 shell 中加载 `rxr.zsh`；
- 加上前面表格里的 hook 条目。Claude Code 和 Codex 只加 rxr 自己的 handler，你自己的 handler 原样保留，在同一个分组里也不动。Antigravity CLI 则单独加一个名为 `rxr` 的分组。opencode 会写入 `plugins/rxr/tui.ts`（供 2.x 自动发现，不碰 `cli.json`），并在 `tui.json(c)` 的 `plugin` 末尾加一项（保持你的插件顺序；如果已有 `cli.json` 且没有 `tui.json` / `tui.jsonc`，则跳过创建 `tui.json`）。Copilot CLI 的 hook 文件、Pi 的扩展和 opencode 的 `plugins/rxr/tui.ts` 都是 rxr 自己的文件，整个写入（里面写着装好的 `rxr-core` 的路径）。同名但不是 rxr 写的文件不会被改动。

重复运行没有副作用。改配置文件之前，会先复制一份到 `~/.local/state/rxr/.backups/`，并打印备份的路径。改过的 JSON 文件会按两个空格缩进写回；键、值和它们的顺序不变。输出里只有文件名和键名，不打印文件内容。不是合法 JSON、或者结构和预期不符的配置文件不会被改动。

装好的 `rxr-core` 在第一行写明用哪个 Python：默认是运行安装脚本的那个，也可以用 `make install PYTHON=/usr/bin/python3`（即 `python3 install.py --python /usr/bin/python3`）指定。路径按原样写入，不解析符号链接。hook 在你项目的目录里运行，那里的 `python3` 可能是版本管理工具的 shim，指向一个没装的版本；写死解释器后，hook 在那里也照常工作。

在 Rex 窗格里新开一个 shell 就开始记录。

### 升级

Homebrew 装的：

```sh
brew upgrade rxr && rxr setup
```

hook 条目和 `~/.zshrc` 那一行指向的路径没变，所以都原样保留，Codex 也不会让你重新批准它的 hook。新版本改了 rxr 自己的插件文件（Pi 的扩展、opencode 的插件）时，`rxr setup` 会更新它们，别的都不动。

从源码装的：

```sh
cd rxr
git pull && make install
```

之前用 `PYTHON=` 指定过解释器的，这次也要带上；不带的话，`rxr-core` 会改用运行安装脚本的那个 `python3`。

哪种方式都一样，装完新开一个 shell。

## 用法

```text
rxr               列出这个窗格的记录，并把最新一条 agent 会话的接回命令预填到命令行
rxr N             预填第 N 条（1 是最新的一条）
rxr -a            列出所有窗格的记录，包括已经关掉的（保留 90 天）
rxr resume <ID>   接回会话：先查它是不是已经在别处运行，在运行就拒绝；
                  否则回到启动时的目录，执行 agent 自己的接回命令
                  （claude --resume / codex resume / agy --resume / copilot --resume= / pi --session / opencode -s）
rxr config        列出设置：当前值，以及它来自配置文件还是默认值
rxr config get 键 | set 键 值 | unset 键
                  读取或修改设置
rxr setup         Homebrew 安装用：加上 agent 的 hook 和 ~/.zshrc 那一行（加 --remove 是撤掉它们）
rxr -h            显示这段说明
rxr -V            显示版本号
```

- `rxr resume` 的 ID 可以只写开头 8 位或更多，前提是在记录里只对应一个会话。列表里显示 ID 的前 8 位（opencode 的 ID 以 `ses_` 和时间开头，显示前 12 位）。如果给的是完整 ID、而 rxr 没记过它，会去 Claude Code、Codex、Antigravity CLI、Copilot CLI、Pi、opencode 各自的会话存储里找。
- agent 在启动时的目录里运行，你当前 shell 的目录不变。用 `/cd` 换过目录的 Claude Code 会话，会在它现在所在的目录接回，这个目录从 Claude Code 自己的会话记录里读。目录已经不存在时，rxr 会说明，并改在当前目录接回。
- 预填的那一行（以及写进历史的那一行）只有在 zsh 开了 `interactivecomments` 选项时才是 `rxr resume <ID>  # <原生命令>`。没开的话，zsh 会把注释当成命令的一部分，所以只填 `rxr resume <ID>`。
- 列表下方的「各家最后记录」是每个 agent 的 hook 最后一次触发的时间。显示「无记录」说明 hook 还没跑过；Codex 的话先去 `/hooks` 看看。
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
- agent 的 hook（以及 Pi 的扩展、opencode 的插件）调用 `rxr-core hook <agent> <start|end>`，给对应条目补上会话 ID、agent 进程和启动目录。只记交互式会话，子 agent 和 `claude -p`、`copilot -p` 这类非交互运行会被跳过。hook 中途放弃时（比如 `ps` 或 `lsof` 超过 3 秒没返回），什么都不记，只在记录目录的 `.hook-log` 里加一行：时间和错误类型，不含会话的任何信息。
- 窗格靠 Rex 的 `REX_BLOCK` 区分。每个窗格一个小文件 `~/.local/state/rxr/<窗格 ID>`（即 `$XDG_STATE_HOME/rxr`），最多 10 条。普通命令只留最新的 3 条，外加仍在运行的。shell 和 hook 轮流写这个文件，靠旁边的锁文件（`.lock-<窗格 ID>`）排队；等了一两秒还拿不到锁的，照样写。
- 新 shell 出第一个提示符时，如果写下这个窗格最后一条记录的 shell 已经不在了，rxr 就当作发生了重启，显示上面的提示。
- 每天一次，`rxr-core gc` 向 Rex 查询哪些窗格还在。已关闭窗格的记录，在 rxr 第一次发现它关闭的 90 天后删除。连不上 Rex 时什么都不删。

每条记录包含：开始时间和最后更新时间、状态、退出码、agent 名或 `cmd`、会话 ID、shell 和 agent 的进程号、启动目录（Claude Code 还有最后所在目录）、敲下的命令原文（最多 300 个字符），以及重复次数。

**隐私。** 记录只留在本机，rxr 不发任何网络请求。记录目录只有你自己能访问（`700`），每个记录文件是 `600`。以空格开头的命令不记，不管 `HIST_IGNORE_SPACE` 开没开；匹配 `$HISTORY_IGNORE` 的命令也不记。看起来含密钥的命令存成 `<程序名> [hidden]`，写到磁盘上的只有程序名。「看起来含密钥」指命令里任何位置出现 `token`、`key`、`secret`、`password`、`passwd`、`auth`、`bearer`（不分大小写，所以 `--author` 也算），或者有一串 20 个以上、不属于 UUID 或 opencode 会话 ID 的字母数字（ID 要单独成段才算，嵌在更长的一串字母数字里不算）。用空格开头启动的 agent，hook 照样会按会话 ID 记下它，只是不记命令行（Codex 要求这个窗格的 shell 之前记过别的命令）。

## 和 Rex 自带的恢复一起用

Agent 用带签名的 OSC 7577 转义序列告诉 Rex 怎么接回自己时，Rex 会自己恢复它，用那条接回命令重新启动。目前 Claude Code 通过 `rex skill setup` 装的 hook 上报，Pi 从 1.7.0 起自己上报；Codex、Antigravity CLI、Copilot CLI、opencode 都不上报。rxr 负责兜底其余部分：不上报的 agent（rxr 按会话 ID 接回）、普通命令，以及自带恢复没接回来的会话。和 Rex 的恢复不同，rxr 从不替你执行命令，只把它预填到命令行，并且按窗格保留历史记录。

两者互不干扰。Rex 恢复窗格时，在窗格的新 shell 里运行恢复命令：Rex 1.0 及以后由这个 shell 里排定的任务运行，更早的版本通过一个包装 shell（`rex-run`）运行。rxr 两种都认得，会记下被恢复的命令，并且不在那个窗格显示提示。如果对 Rex 已经恢复的会话运行 `rxr resume`，rxr 会发现它在运行并拒绝。

## 卸载

Homebrew 装的：

```sh
rxr setup --remove
brew uninstall rxr
```

`rxr setup --remove` 撤掉 `rxr setup` 加上的东西，规则和下面一样；脚本留给 `brew uninstall` 去删。想先预览，用 `rxr setup --remove --dry-run`。

从源码装的：

```sh
make uninstall        # 或者：python3 install.py uninstall
```

想先预览，用 `python3 install.py uninstall --dry-run`。

- 只删安装时加上的东西：复制过去的文件、`~/.zshrc` 里那一行、rxr 自己的 hook handler 和 opencode 的 `plugin` 条目，以及 rxr 自己的文件（Copilot CLI 的 `hooks/rxr.json`、Pi 的 `extensions/rxr.ts`、opencode 的 `plugins/rxr/tui.ts`）。由安装新建、删完变空的配置文件和目录也会一并删掉。
- 安装时写过的 Copilot CLI、Pi、opencode 目录都会清理，哪怕之后 `COPILOT_HOME`、`PI_CODING_AGENT_DIR`、`OPENCODE_CONFIG_DIR` 变了。不是 rxr 写的 `hooks/rxr.json`、`extensions/rxr.ts`、`plugins/rxr/tui.ts` 不会被改动，输出里会注明。安装前就有的 opencode `plugin` 列表会保留，删完是空的也一样。
- 某个配置文件清理不了（比如不是合法的 JSON）时，卸载会列出它、保留复制过去的文件并以失败退出。自己删掉其中 rxr 的条目，再运行一次卸载。
- 记录和配置备份留在 `~/.local/state/rxr/`，卸载时会打印它们的位置；不想要就自己删掉这个目录。
- 设置文件 `~/.config/rxr/config` 是你自己的，卸载不会动它，并会在输出里说明。

## 参与贡献

欢迎反馈 bug、提交修复，或为更多 agent CLI 添加支持，详见 [CONTRIBUTING.md](CONTRIBUTING.md)（英文）。

## 许可证

MIT，见 [LICENSE](LICENSE)。
