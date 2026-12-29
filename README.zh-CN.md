# RemotePaw（远程爪）

**让你的 AI，操作另一台电脑。**

RemotePaw 为 AI Agent 提供远程 shell、文件传输和 Windows 桌面控制
（**remote shell, file transfer and Windows desktop control for AI agents**）。
支持 **CLI + MCP**，使用 **Python standard library（Python 标准库）**，无第三方运行时依赖。
让 A 电脑上的 AI（Codex / Claude Code / Cursor / 任意会跑 shell 的 Agent）操作 B 电脑。

**官方发行：**[PyPI](https://pypi.org/project/remotepaw/) ·
[GitHub Releases](https://github.com/jiaqinq/remotepaw/releases)。
本文描述 **v1.3.5**。安装前请在官方链接核对可用版本。
从[安装](#安装)开始，再完成 [A → B 最小闭环](#一ab-最小闭环)。

![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-blue)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/jiaqinq/remotepaw/blob/main/LICENSE)

[English](https://github.com/jiaqinq/remotepaw/blob/main/README.md) · 简体中文

```
A 电脑（AI 所在）                        B 电脑（远端）
AI Agent                                python remotepaw.py serve
  └─ remotepaw exec "npm test"  ───────►   └─ cmd / sh（实际执行）
                               HTTP + 令牌 / 流式 NDJSON
                               ◄───────   实时输出 + 退出码
```

一句话：**B 跑一个守护进程，A 用一条命令远程执行并实时拿到输出**。因为 AI 本来就会调 shell，
所以它「天然」就会用这个工具，不需要额外适配。

单文件、纯标准库（Python 3.8+），B 端不需要装任何依赖。

## 安装

### 推荐：独立虚拟环境 + 官方 PyPI

**A 和 B 都安装**。推荐维护中的 **Python 3.12 或 3.13**；最低兼容 3.8 不等于推荐安装已停止维护的 Python。
无第三方运行时依赖。下文 `python` 指你选定的解释器，部分系统需写作 `python3`。

**Windows PowerShell：**

```powershell
python -m venv .venv-remotepaw
.\.venv-remotepaw\Scripts\Activate.ps1
python -m pip install remotepaw
remotepaw --version
```

**Linux / macOS（sh/bash/zsh）：**

```sh
python3 -m venv .venv-remotepaw
. .venv-remotepaw/bin/activate
python -m pip install remotepaw
remotepaw --version
```

若 PowerShell 阻止激活，不要放宽整机执行策略：改用
`.\.venv-remotepaw\Scripts\python.exe -m pip install remotepaw`，后续将 `remotepaw` 替换为
`.\.venv-remotepaw\Scripts\remotepaw.exe`。新终端需重新激活环境或直接调用环境内可执行文件。
安装会访问包索引。

**来源核验仍需保留：**v1.3.1 已正式发布，核对官方
[PyPI 发行页](https://pypi.org/project/remotepaw/1.3.1/) 与
[GitHub Release](https://github.com/jiaqinq/remotepaw/releases/tag/v1.3.1)，确认包内仓库链接指向
`jiaqinq/remotepaw`，版本与发行记录、已审查源码一致。同名包本身不是身份证明。
上面未固定版本的安装命令获取可用发行包，依赖本文功能前先核对实际安装版本。

### 备用：已审查源码

需要使用源码修订时，先审查选定提交，再在同样的独立环境中安装：

```bash
git clone https://github.com/jiaqinq/remotepaw
cd remotepaw
python -m pip install .
```

或者把已审查的 `remotepaw.py` 单文件拷到相应电脑，用 `python remotepaw.py <子命令>`。
审查选定提交，并核对其报告的实际版本。

### 旧名称与兼容性

项目已从 portal / portal-remote 更名为 **RemotePaw（远程爪）**，仓库为 `jiaqinq/remotepaw`。
PyPI 包名和主 CLI 均为 `remotepaw`，源码主模块为 `remotepaw.py`；**v1.3.1 已在 PyPI 正式发布**。
旧 `portal` CLI 和 `portal.py` 作为 **deprecated compatibility aliases（已弃用兼容别名）** 保留；
新命令和单文件部署请使用新名称。

已有配置目录 **`~/.portal` 保持不变**，两个入口共用其中的 `config.json`、`server_token` 等文件，
**不做自动迁移**，也无需手动更名配置目录。避免与提供同名命令或模块的其他软件混装。

先检查命令能否启动（不会联系远端）：

```bash
remotepaw --version
remotepaw --help
# 未安装时：python remotepaw.py --version
```

`remotepaw selftest` 是可选的集成测试，不是只读体检：它会启动本机回环服务、执行命令、
创建临时文件；Windows 上还会截图、枚举窗口和控件树。只应在已获授权的专用测试桌面运行。

---

## 一、A/B 最小闭环

**启动前先确认：**默认监听所有 IPv4 网卡（`0.0.0.0`），传输为未加密 HTTP。只在可信局域网
或加密 VPN/隧道内使用，并用防火墙限制来源；不要直接映射公网端口。`--cwd` 不是文件访问沙箱。
下文地址和令牌仅为示例，实际应使用服务新生成的随机令牌，不能复用示例值。
详见[安全政策](https://github.com/jiaqinq/remotepaw/blob/main/SECURITY.md)。

| 电脑 | 需要什么 |
|---|---|
| **A：AI / CLI 所在电脑** | Python + RemotePaw、到 B 的授权网络通路、B 的令牌。首次验证不需要 AI 客户端，也不需要在 A 启动服务。 |
| **B：已授权的可信目标** | Python + RemotePaw，普通用户运行的 `serve`。不需要 AI 客户端或 SSH 服务。Windows、Linux、macOS 可执行命令/传文件；桌面控制仅 Windows。实际任务需要的工具链必须装在 B 上。 |

### 1. B：在新的空测试目录启动

激活 B 的虚拟环境。在可丢弃的位置创建一个**全新空目录**；若名称已存在，换名后再继续。
下面的命令可用于 PowerShell 或 POSIX shell：

```sh
mkdir remotepaw-demo
remotepaw serve --cwd remotepaw-demo
```

保持服务终端打开。启动输出含地址和随机令牌，例如登记命令：

```bash
remotepaw add b 192.168.1.20:8765 --token=7fK2mQ9xLpA3vN8sR4tYuE1b
```

请替换成 B 实际生成的命令，并确认地址可从 A 访问；启动输出不要公开。
始终使用 `--token=VALUE`（带等号），包括令牌以 `-` 开头时。

> Windows 可能弹出防火墙提示。只允许目标**专用网络**中的可信来源，不要为了连通而开放公用网络。

### 2. A：显式选择 B，先做无破坏验证

激活 A 的虚拟环境，只登记明确授权的 B。`add` 会写入 A 的目标配置并尝试读取远端系统信息；
登记成功本身不代表连接成功，继续显式 `ping`：

```bash
remotepaw add b 192.168.1.20:8765 --token=7fK2mQ9xLpA3vN8sR4tYuE1b
remotepaw -t b ping
remotepaw -t b exec "echo hello-remotepaw"
remotepaw -t b ls .
```

预期 ping 成功、回显 `hello-remotepaw` 且退出码为 0、列出空测试目录。
这里不执行项目测试、不安装任务依赖、不传私有文件、不操作 GUI；兼容 B 默认的 Windows `cmd` 或 POSIX `sh`。
后文路径属于 B；A 使用 POSIX shell 时，Windows 路径应加单引号。
演示结束在 B 按 Ctrl+C 停止服务；不要据此认定先前启动的任务进程也已停止。

### 3. 可选：一个合成小文件往返

保持 B 演示服务运行。在 A 创建**全新空目录**（已存在就停下并换名），确认 B 的 `remotepaw-demo`
仍为空、未另外设置该目标的会话工作目录。激活 A 的环境后，PowerShell / POSIX shell 均可运行：

```sh
mkdir remotepaw-transfer-demo
cd remotepaw-transfer-demo
python -c "from pathlib import Path; Path('hello.txt').write_bytes(b'hello-remotepaw')"
remotepaw -t b push hello.txt hello-from-a.txt
remotepaw -t b read hello-from-a.txt
remotepaw -t b pull hello-from-a.txt hello-back.txt
python -c "from pathlib import Path; print(Path('hello.txt').read_bytes() == Path('hello-back.txt').read_bytes())"
```

预期 `read` 返回 `hello-remotepaw`，字节比较输出 `True`。仅写入两端新目录内的上述测试文件，不碰项目。
传输可能覆盖同名文件，先检查两端，失败后不要盲重跑。结束服务后可自行清理这两个可丢弃目录，
首次验证不需要任何删除命令。

### 4. 再交给 A 上的 AI

人工闭环通过后，再按[AI 接入](#三让-ai-真正原生地用起来)给出明确的目标与授权任务。
输出边跑边返回，退出码原样透传。

只有收到有效的最终 `exit` 事件，客户端才确认执行结果。连接中断或响应损坏会报错，
不会再默认为成功。结果未知时，先检查远端状态再决定是否重试——命令可能已产生副作用。
Ctrl+C 只表示本机中断连接，不能确认远端进程已停止；需要服务端时间限制时使用
`--timeout`，需要明确启动/停止的任务使用 `job start` / `job stop`。

> 激活虚拟环境后已能使用 `remotepaw`；无需把源码目录加入全局 PATH。旧 `portal.cmd` 仅作兼容入口。

Windows 的 `autostart install` 是可选的当前用户**登录后自启动**，不是无人登录时的系统服务，
也不是首次验证必需步骤。它保留 `portal-serve.cmd` 文件名以兼容旧安装，避免双份启动项。
仅在明确授权持久化启动后使用；无交互桌面时不能保证 GUI 可用。

---

## 二、命令速查

| 命令 | 作用 |
|---|---|
| `remotepaw exec "命令"` | 在 B 上执行，流式输出，退出码透传 |
| `remotepaw exec --cwd D:\app "git status"` | 指定工作目录执行 |
| `remotepaw exec --timeout 30 "npm test"` | 服务端超时后尝试终止进程树（超时返回码 124） |
| `remotepaw exec --shell powershell "..."` | 用 PowerShell 执行（脚本走临时 .ps1，仍需按 shell 规则组织参数） |
| `remotepaw exec --stdin - "..."` | 把本机输入喂给远端命令（也支持 `--stdin 文件`） |
| `remotepaw exec --json "..."` | 把 stdout/stderr/退出码打包成 JSON，方便程序解析 |
| `remotepaw sh` | 进入逐条执行的命令 REPL，`cd` 可切换目录；不是交互 TTY |
| `remotepaw cd D:\app` / `remotepaw pwd` | 维护会话工作目录（后续 exec 默认用它） |
| `remotepaw push ./dist D:\app\dist` | 上传文件/目录（目录自动打包，跳过 node_modules/.git） |
| `remotepaw pull D:\app\logs ./logs` | 下载文件/目录 |
| `remotepaw read D:\app\a.txt` | 直接看远端文本文件 |
| `remotepaw tail D:\app\server.log -f` | 看日志，`-f` 实时跟随（只读尾部 64KB，不怕大文件） |
| `remotepaw write ./local.txt D:\app\a.txt` | 覆盖写入远端文件 |
| `remotepaw ls D:\app` | 列目录 |
| `remotepaw screen -o shot.png` | **截 B 的屏幕**（`--region x,y,w,h` 截一块，`--scale 0.5` 缩小） |
| `remotepaw ui tree` | **打印控件树**（比坐标稳，窗口移动也不怕） |
| `remotepaw ui click "保存"` | 按名字点控件（优先走 UIA，失败才退回坐标） |
| `remotepaw ui set "文件名" "out.txt"` | 给输入框填值 |
| `remotepaw ui read "状态栏"` | 读控件上的文本 |
| `remotepaw record -o demo.gif` | 录一段屏幕 GIF（`--seconds 5 --fps 2`） |
| `remotepaw mouse move X Y` / `click` / `scroll` | 操作鼠标（坐标是屏幕物理像素） |
| `remotepaw key "ctrl+s"` | 发组合键（`alt+f4`、`win+d`、`enter` 都行） |
| `remotepaw type "一段文字"` | 输入文本，中文也没问题 |
| `remotepaw win list` / `remotepaw win focus "微信"` | 列窗口 / 把窗口切到前台 |
| `remotepaw job start "npm run dev"` | **后台**跑（dev server 这类不返回的命令） |
| `remotepaw job logs <id> -f` | 实时跟日志 |
| `remotepaw job list` / `remotepaw job stop <id>` | 列出 / 停掉 |
| `remotepaw ping` / `remotepaw info` | 连通性 / B 的系统信息（含可用工具链） |
| `remotepaw doctor` / `remotepaw doctor --json` | v1.3.2 起仅本地只读检查；先查版本，旧版会联网，详见排错段 |
| `remotepaw selftest` | 可选本机集成测试；会执行命令并在 Windows 上截图/读取控件树，仅限专用测试桌面 |
| `remotepaw mcp` | 以 MCP 服务器模式运行，给支持 MCP 的 Agent 当原生工具 |
| `remotepaw autostart install` | Windows 当前用户登录后自启动（不是系统服务） |
| `remotepaw targets` / `remotepaw use b` / `remotepaw rm b` | 目标管理 |

### 文件传输的明确约定

- 单文件 `pull` 与 `read -o` 按字节保存，保留 UTF-8 BOM 和原始 LF/CRLF 换行，不因 Windows 文本模式而改写内容。
- CLI/MCP `pull` 省略本地路径时，取服务端解析后的末级文件/目录名，兼容 Windows 与 POSIX 跨系统传输。
  单文件指定**已有本地目录**时按原文件名存入；目录传输则把**内容直接合并到**指定本地路径，不再额外嵌套一层源目录。
  同名文件可能被覆盖，操作前先检查目标。单文件的本地父目录需要自行创建；以本地路径分隔符结尾时必须是已有目录。
  拉取远端根目录、或原名在本机不合法时，请显式指定本地路径。
- 目录传输保留空目录；CLI、MCP 使用一致的默认排除规则，跳过常见构建目录及 `.DS_Store`。
  CLI 的 `push --all` / `pull --all` 可取消这些排除；这不是凭据扫描器，传输前仍需自己检查源目录。
- 目录传输只支持普通文件与目录。符号链接、硬链接、设备文件、FIFO 等会明确报错，不会悄悄略过或跟随。
  归档路径必须是相对路径，不能含 `..` 路径分量、反斜杠或冒号（含盘符、备用数据流写法）。
  写入目标文件前先验证完整 gzip 校验和与尾部，损坏或截断的归档不会被当作成功解包。
- 文件无法读取或目录扫描失败时，整次传输返回失败，不再漏传后仍显示成功。
  解包**不是事务操作**：磁盘满、权限错误等仍可能留下已写入的部分文件，重试前先检查目标。
  归档检查不是文件系统沙箱，也不能防住其他进程在解包期间并发修改目标路径。

以名为 `b` 的 Windows 远端为例，下面可在 PowerShell 或 POSIX shell 使用（先自行创建 `downloads`）：

```sh
remotepaw -t b pull 'C:\work\report.txt'                 # 存为 ./report.txt
remotepaw -t b pull 'C:\work\report.txt' downloads/      # 存入已有目录，原名不变
remotepaw -t b pull 'C:\work\project' ./snapshot        # 把内容直接合并到 ./snapshot
```

`-t b` 可以写在子命令**前面或后面**，都一样：

```bash
remotepaw -t b exec "ls"
remotepaw exec -t b "ls"
```

多目标时可以用环境变量固定：`export REMOTEPAW_TARGET=b`。
旧 `PORTAL_TARGET` 仅作兼容 fallback；新变量已设置时优先使用新变量。
临时 `host:port` 目标优先使用 `REMOTEPAW_TOKEN`，旧 `PORTAL_TOKEN` 作为 fallback。
这两个令牌变量都属于敏感凭据，不要打印或公开。

---

## 三、让 AI 真正「原生」地用起来

这是整个工具的关键一步。AI 不知道有这个工具，就不会用。

**把 [AI 使用指南](https://github.com/jiaqinq/remotepaw/blob/main/AI-INSTRUCTIONS.md) 中适合项目的内容，加入 A 电脑上项目的 Agent 指令文件**
（例如 `AGENTS.md` / `CLAUDE.md` / `.cursorrules`，取决于客户端）。指南可从仓库获取，
pip 安装的 wheel 不附带该文档。先审查指令与权限，不必读取或改动其他用户的配置。
之后 AI 就会自己判断「这条命令该在 B 上跑」，然后调用 `remotepaw exec`。

配合 `remotepaw cd` 设定会话目录，AI 后面所有命令都会自动在 B 的项目目录里执行，体验就非常接近「AI 就坐在 B 前面」。

> 更省事的做法：直接跟 AI 说「B 那台机器用 `remotepaw` 操作，用法看 AI-INSTRUCTIONS.md」，
> 它自己会去读文件。

### 更彻底的方式：MCP

如果 A 上的 Agent 支持 MCP（Claude Code、Codex、Claude Desktop 都支持），可以让 remotepaw 直接变成
它的**原生工具**——AI 不用绕 shell，而是像调内置工具一样调 `remotepaw_exec`、`remotepaw_read`：

```bash
remotepaw mcp          # 以 MCP 服务器模式运行（stdio）
```

MCP 接入是可选的；安装 RemotePaw 不会修改 AI 客户端设置。
传输使用标准输入输出上的 UTF-8、逐行 JSON，诊断信息只写到 stderr。
当前协商的协议版本为 **MCP `2024-11-05`**，不会直接照抄客户端请求的未知或未来版本；
客户端必须支持返回的版本才能继续（见[版本协商说明](https://modelcontextprotocol.io/specification/2024-11-05/basic/lifecycle)）。
格式错误的消息会返回 JSON-RPC 错误，不会因此结束会话；批量请求按顺序处理，通知消息不执行工具。

如需接入，可手动注册到客户端里；以下仅为配置示例，不表示已测试所有客户端/版本兼容性，
具体格式以客户端当前文档为准。不会自动扫描或修改任何 AI 客户端配置。
`command` 应指向 **A 上虚拟环境可执行文件的绝对路径**，避免 GUI 客户端不继承终端 PATH。
下面以 Windows 安装为例，替换示例路径；POSIX 可用环境内的 `bin/remotepaw`。
先以同一系统用户登记 B，不要在 MCP 配置里填写令牌。

```jsonc
// Claude Code 的 .mcp.json / Claude Desktop 的 claude_desktop_config.json
{
  "mcpServers": {
    "remotepaw": {
      "command": "C:\\tools\\.venv-remotepaw\\Scripts\\remotepaw.exe",
      "args": ["-t", "b", "mcp"]
    }
  }
}
```

```toml
# Codex 的 ~/.codex/config.toml
[mcp_servers.remotepaw]
command = "C:\\tools\\.venv-remotepaw\\Scripts\\remotepaw.exe"
args = ["-t", "b", "mcp"]
```

暴露的工具：`remotepaw_exec`、`remotepaw_read`、`remotepaw_write`、`remotepaw_ls`、`remotepaw_push`、
`remotepaw_pull`、`remotepaw_job_start`、`remotepaw_job_logs`、`remotepaw_job_stop`、`remotepaw_info`、
`remotepaw_screenshot`、`remotepaw_ui`、`remotepaw_mouse`、`remotepaw_keyboard`、`remotepaw_windows`。

工具列表只列出 `remotepaw_*` 新名称。旧 `portal_*` 调用仍作为已弃用兼容别名接受，
但不会在工具列表中重复展示。

其中 `remotepaw_screenshot` 直接返回图片内容（不是文件路径），AI 拿到就能「看」；
`remotepaw_ui` 是操作 GUI 的首选（按控件名字点，不依赖坐标）；
`remotepaw_exec` 如果客户端带了 `progressToken`，会把输出边跑边推成进度通知，长构建不用干等。

两种方式不冲突：CLI 适合任何 Agent，MCP 适合支持它的 Agent，共用同一份配置和令牌。

---

## 四、典型场景

以下不是首次连通检查。仅在用户明确授权后，在**独立、可丢弃的测试目录**中使用合成文件或项目副本，
不要指向生产目录或私有数据；先检查目标，避免覆盖已有文件。`npm install` 等会联网、写文件并可能执行
项目脚本，必须另行确认项目可信及网络/执行授权；GUI 示例也需要专用授权桌面，不能整段盲跑。

### 场景 1：在没装 Codex 的机器上测项目

```bash
# A 上：把代码推过去
remotepaw push ./myproject D:\test\myproject

# B 上装依赖、跑测试（AI 自己会做）
remotepaw exec --cwd D:\test\myproject "npm install"
remotepaw exec --cwd D:\test\myproject "npm test"

# 测试产物拉回来
remotepaw pull D:\test\myproject\coverage ./coverage
```

### 场景 2：B 上跑 dev server，A 上看日志

```bash
remotepaw job start --name dev --cwd D:\test\myproject "npm run dev"
remotepaw job logs <id> -f          # 实时看
remotepaw job stop <id>             # 收工
```

### 场景 3：AI 自己修 B 上的问题

AI 发现测试挂了 → `remotepaw read` 看日志 → 本地改代码 → `remotepaw push` 推单个文件 → 重跑测试。
仅在已确认的任务范围内自动化；遇到未知执行结果、覆盖风险或额外权限需求时应暂停并确认。

### 场景 4：让 AI 直接点 GUI

有些操作没有命令行，比如某个只有界面的工具要导出数据。**先看控件树，别急着算坐标**：

```bash
remotepaw ui tree --title "数据工具"        # 找到「导出」按钮，确认它叫这个名字
remotepaw ui click "导出"                   # 按名字点，稳
remotepaw ui set "文件名" "D:\out.csv"      # 弹窗出来后填路径
remotepaw ui click "确定"
```

如果目标程序没有控件树（自绘界面），才退回截图 + 坐标：

```bash
remotepaw screen -o before.png          # AI 看图，找到按钮在 (1240, 86)
remotepaw mouse click 1240 86
remotepaw screen -o after.png           # 再截一张确认
```

---

## 五、桌面操作（像人一样点）

仅限 **B 的专用、明确授权、已登录 Windows 交互会话**，服务以该用户身份运行。
先准备可丢弃的测试应用/文档；以下操作会改变真实焦点与输入，不可在他人正在使用的桌面尝试，
也不能假定服务会话能操作桌面。截图、窗口标题及控件树也可能包含隐私，不要公开。

### 优先用控件树

目标应用暴露可访问性控件树时，可以按控件名字定位并触发受支持的操作。
UIA 模式调用通常不依赖坐标；降级到坐标点击时，仍受窗口可见性、焦点和屏幕布局影响：

```bash
remotepaw ui tree                    # 打印当前前台窗口的控件树
remotepaw ui tree --title "微信"      # 指定窗口
```

输出长这样，带缩进、类型、位置：

```
# 微信   共 11 个控件
[Window] 微信   @-89,64 905x830
  [Pane] MMUIRenderSubWindowHW   @-89,64 905x830
  [Group]
    [ToolBar]   @632,64 184x32
      [Button] 置顶   @640,64 44x32
      [Button] 最小化   @684,64 44x32
```

然后就能按名字操作：

```bash
remotepaw ui click "最小化"            # 点按钮（优先走 UIA Invoke，不移动鼠标）
remotepaw ui set "文件名" "out.txt"    # 给输入框填值
remotepaw ui read "状态栏"             # 读控件上的文字
remotepaw ui find "保存" --type Button # 只搜不点，先看看有没有
remotepaw ui patterns "最小化"          # 诊断：这个控件支持哪些操作
```

定位方式有四种，按需组合：
`名字`（默认模糊匹配，`--exact` 精确）、`--id`（AutomationId）、`--type`（Button/Edit/MenuItem…）、
`--index`（匹配到多个时取第几个）。

点击的实现是**三级降级**，越靠前越稳：

1. `InvokePattern` / `SelectionItemPattern` / `TogglePattern` —— 标准 UIA，直接触发，不动鼠标；
2. `LegacyIAccessible.DoDefaultAction` —— 老式控件（WinForms/MFC）走 MSAA 桥接；
3. 都不支持才退回「按控件中心坐标点一下」，点之前会先把窗口切到前台。

### 坐标点击作为兜底

有些界面（游戏、自绘 UI、远程桌面里的画面）没有控件树，那就退回看图点：

```bash
remotepaw screen -o shot.png        # 截屏，存到本机
remotepaw win focus "数据工具"       # 先把窗口切到前台
remotepaw mouse click 960 540       # 在 (960,540) 点一下
remotepaw key "ctrl+s"              # 保存
remotepaw type "你好，这是自动输入的"  # 输入文字
```

坐标说明：`screen` 会打印实际屏幕尺寸，坐标就用这个像素值。
加了 `--scale 0.5` 时图片是缩小的，坐标换算为「图片坐标 ÷ 0.5」。

### 录屏

```bash
remotepaw record -o demo.gif --seconds 5 --fps 2 --scale 0.5
```

自己算调色板（中位切分）+ 自己写 LZW，不依赖 Pillow/ffmpeg。输出大小取决于画面内容、
分辨率、缩放和帧率，没有固定的大小保证。
适合把 AI 的一串操作录下来给人回看。

### 实现说明

- 截图走 GDI 的 `BitBlt` + 自己写的 PNG 编码器；耗时取决于硬件、分辨率、画面和网络，
  不承诺固定延迟。
- 键鼠走 `SendInput`，文本用 `KEYEVENTF_UNICODE`，中文不受键盘布局影响。
- 控件树走 Windows 自带的 UI Automation（`.NET UIAutomationClient`）。因为 UIA 元素对象不能跨进程
  持有，每次调用都是「现定位 + 现操作」一趟完成，元素句柄不会失效。

限制：
- 只能操作 **Windows**，且 remotepaw 必须以**当前登录用户**、在有交互桌面的会话里运行
  （服务/计划任务那种无桌面会话里 `SendInput` 会失败，会明确报错）。
- 控件树的质量取决于程序和版本；Chromium（Chrome/Edge/VSCode）、WPF、UWP、Qt 可能暴露有用的树；
  自绘 UI 和游戏基本没有控件，只能用坐标。
- 截图不含鼠标指针。
- 键鼠注入是「真的在操作那台机器」，脚本跑起来会抢焦点，别在有人的时候乱点。

## 六、安全须知（请务必读）

- **令牌是唯一凭证**，B 端首次启动会生成并存在 `~/.portal/server_token`，之后重启复用。别外传。
  请使用自动生成的令牌；服务端要求至少 16 位、无空白的可打印 ASCII 字符（`!` 到 `~`）。
  原有含中文、空白或控制字符的自定义令牌需要更换；格式无效时会在连接或启动前停止，错误信息不回显令牌值。
  自动生成的 URL-safe 令牌使用 `--token=令牌`（带等号），以免开头的 `-` 被误认为选项；启动提示已使用该形式。
  自定义令牌若含 shell 特殊字符，请运行不带 `--token` 的 `remotepaw add b IP:端口`，
  再在令牌输入提示后粘贴，不要把令牌拼入 shell 命令；该输入提示不隐藏内容。
- 默认监听 `0.0.0.0`，**只建议在可信局域网 / VPN 内使用**。这个工具的定位是「自己的机器之间互通」，不是公网服务。
- 要跨公网，**不要直接把端口暴露出去**，用一层加密隧道：
  - [Tailscale](https://tailscale.com/)（最省事，装完就是一个虚拟局域网）
  - WireGuard
  - `ssh -L` 本地端口转发
- 需要的话可以只监听内网 IP：`python remotepaw.py serve --host 192.168.1.20`
- 令牌校验用常量时间比较；但**传输本身没有 TLS 加密，也无内置限流**，不可信网络必须套加密隧道。
- 服务以启动它的用户权限执行任意命令、读写文件；不要以管理员/root 运行。`--cwd` 只是起始目录，
  不是隔离边界；多客户端共享同一账户、令牌与桌面，没有多用户权限隔离。
- A 端令牌明文保存在 `~/.portal/config.json`；B 端启动输出也会打印令牌。保护文件权限、
  备份、终端历史和日志，不要提交或公开。状态写入使用私有临时文件并原子替换，POSIX 文件仅所有者可访问；
  不会自动收紧已有目录权限。Windows 应保护状态目录的 ACL，原子替换不保留文件单独设置的 ACL。
  避免共享同一状态目录的并发配置修改、令牌轮换或多服务启动；原子写入不是跨进程锁。
  客户端配置无法读取或格式损坏时会停止命令，不再默默清空已登记目标，请先备份并修复。
- 若令牌泄露，停止服务，安全删除或替换已保存令牌，重启生成新令牌，并重新登记所有客户端；
  不要继续传旧的显式 `--token`。轮换不会证明旧命令已经停止，需另行检查。
- 未认证的 `/health` 会返回状态、版本、主机名和系统类别，不是只有版本号。
- 漏洞请使用[GitHub 私密报告](https://github.com/jiaqinq/remotepaw/security/advisories/new)，
  不要公开提交令牌或漏洞利用细节；详见[安全政策](https://github.com/jiaqinq/remotepaw/blob/main/SECURITY.md)。

---

## 七、常见问题

**先确认版本，再做本地检查**

`remotepaw --version` / `remotepaw --help` 不联系远端。
**v1.3.1 及更早版本的 `doctor` 会自动联系已配置目标**，不可当作离线检查，也没有以下 JSON 合约。
即使用 PyPI 安装了当时最新版，也要先核对实际版本。以下是 **v1.3.2 起的行为**，
仅在已安装该实现或后续版本时运行这些诊断命令；发行可用性请核对官方链接：

```bash
remotepaw doctor
remotepaw doctor --json
```

两者始终**仅本地只读**：不联网、不做 DNS 查询、不截图、不执行命令、不写配置或状态；
不展示路径、目标名/地址、凭据。缺失配置或没有目标是正常 `info`，不是故障；配置格式错误返回失败，退出码 1。
每个被检查文件有 **1 MiB 诊断读取上限**；超限 fail，但不重置文件。这不是运行时配置大小限制。
退出码 0 只代表没有失败的本地检查，**不是远端健康检查，也不是安全审计**。
JSON 字段为 `schema_version: 1`、`version`、`ok`、`checks`；`checks` 是
`{id, status, message}` 对象数组，`status` 为 `ok` / `info` / `fail`。
自 v1.3.3 起报告还包含 `install` 检查，比对已安装发行包元数据与正在运行的代码；
源码方式运行且未安装发行包属正常 `info`，版本不一致则 fail。
自 v1.3.4 起，`python` 检查对 3.12 及以上报告 `ok`，对 3.8–3.11 报告 `info`，
低于 3.8 报告 `fail`。这里只比较版本号，实际测试范围见 CI 矩阵。

在 **v1.3.5** 中，如果同一环境同时装有 `remotepaw` 和旧发行包 `portal-remote`，
即使版本相同，`install` 也会报告 `fail`。建议新建虚拟环境，只安装 `remotepaw`。
该包自带的兼容命令 `portal` 仍可使用。若读取相关发行包版本时出错，诊断仍会输出完整报告，
将 `install` 标为 `fail` 并返回退出码 1，隐藏路径和异常详情。

**A 连不上 B**

本地 doctor 不验证远端连通性或令牌是否被服务端接受。确认目标及任务已获授权后，显式运行：

```bash
remotepaw -t b ping
```

排查顺序：
1. B 上 `remotepaw serve` 是否仍在运行？
2. 登记的地址/端口是否正确，可信 LAN / 加密 VPN 路由是否可达？
3. 防火墙是否只允许所需可信来源？不要为了修连接而开放公用网络或公网端口。
4. 401 时私下核对令牌；不要粘贴启动输出。若改端口，B 用 `--port 8899`，A 同步重新登记。

非敏感问题请使用 issue 模板，提供版本、A/B 系统、合成数据的最小复现及简短脱敏预期/实际输出。
本地 v1.3.2 doctor 脱敏输出可选，分享前仍需检查；删除令牌、地址、用户名、私有路径。
不要粘贴完整配置、启动输出或完整日志；漏洞按[安全政策](https://github.com/jiaqinq/remotepaw/blob/main/SECURITY.md)私密报告。

**中文乱码**
单行命令走 `chcp 65001` + UTF-8 解码；多行脚本会把中文抽成环境变量、文件保持纯 ASCII，绕开 cmd 的代码页坑。
如果 B 上有特殊工具仍然乱码，试 `remotepaw serve --encoding gbk`（或在 exec 时换 `--shell powershell`）。

**命令一直不返回**
加 `--timeout 60`；或者本来就是个常驻进程，改用 `remotepaw job start`。

**多行命令**
直接传多行字符串就行，工具会自动落成临时 `.bat` 执行（`cmd /c` 只认第一行，这个坑已经处理了）：

```bash
remotepaw exec "echo 第一步
npm install
npm test"
```

**`python -c "多行程序"` 报 `'for' was unexpected at this time`**
这是 cmd 的老毛病：它按行解析，会把引号里的多行程序拆成几条命令。
remotepaw 检测到「引号跨行」会自动改用 PowerShell 执行，正常情况你不用管。
如果你显式写了 `--shell cmd`，它会直接告诉你这个限制并给出替代方案。
另一种更稳的写法是把脚本喂给 `python -`：

```bash
remotepaw exec --stdin script.py "python -"
```

**B 是 Linux / macOS**
同一份 `remotepaw.py` 直接跑，默认用 `/bin/sh`，路径换成 POSIX 风格即可。

---

## 八、设计取舍（想改代码的话看这里）

| 决定 | 原因 |
|---|---|
| 单文件 + 纯标准库 | 拷过去就能跑，不用在目标机上装环境 |
| HTTP + NDJSON 流式 | 构建/测试输出边跑边回；`Connection: close` 天然给出 EOF 边界，不用处理 chunked |
| 客户端维护会话 cwd | 每次 exec 都是新进程，靠客户端记住目录比在服务端维持长连接 shell 可靠得多 |
| 多行命令落 `.bat` + 中文抽成环境变量 | cmd 解析批处理文件的代码页在不同机器上不一致，非 ASCII 会导致行偏移错乱（实测踩过） |
| 后台任务用轮询增量日志 | 比长连接简单，断线也不丢状态 |
| MCP 与 CLI 共用一套 RPC | 两条入口同一份逻辑，不会出现「CLI 能用 MCP 不能用」 |
| 截图走 GDI `BitBlt` + 自写 PNG 编码 | 不需要为截图拉起 PowerShell，且不依赖 .NET；延迟因环境而异 |
| 文本输入用 `KEYEVENTF_UNICODE` | 中文/emoji 不受键盘布局影响，也不用做剪贴板粘贴 |
| 引号跨行时自动切 PowerShell | cmd 按行解析必然拆坏，PS 能把跨行引号当一个参数传下去 |
| 控件树走 UIA，优先使用模式调用 | 减少坐标依赖；可查询控件状态与文本，支持程度取决于应用 |
| 点击三级降级（Invoke → Legacy → 坐标） | 标准控件走模式调用最稳，老控件走 MSAA，实在没有才点坐标 |
| GIF 自己编码（中位切分 + LZW） | 不为了录屏引入 Pillow/ffmpeg；大小随内容和参数变化 |

已知边界：
- `exec` 的 stdin 需要显式 `--stdin` 才喂（默认是空的，避免命令意外卡住等输入）。
- 后台任务记录只存在内存里，B 端重启后会丢。正常退出会尝试清理任务；崩溃或强制结束
  可能留下进程，重试前要检查实际状态。
- 目录传输走 tar.gz 打包，单个请求体上限 256MB；超大目录建议分目录推。
- 客户端令牌明文存在 `~/.portal/config.json`，要像私钥一样保密，但不要假定工具提供了
  SSH 的权限校验或加密传输。
- 桌面操作只能 Windows；截图不含鼠标指针；无交互桌面（服务/计划任务会话）里用不了。
- 控件树支持取决于具体程序和版本，自绘 UI 和游戏可能需要坐标操作。
- 内置 `autostart` 仅支持 Windows 登录后启动；Linux/macOS 如需常驻请自行管理用户服务。

## 九、开发与贡献

```bash
git clone https://github.com/jiaqinq/remotepaw
cd remotepaw
python -m pip install -e ".[dev]"
python -B -m unittest discover -s tests -v
python remotepaw.py --version
```

测试使用回环网络和临时文件，不应联系已配置的真实远端。不要在活跃用户桌面运行 GUI 自检。
提交修改、打包验证与发布前检查见[贡献指南（含中文摘要）](https://github.com/jiaqinq/remotepaw/blob/main/CONTRIBUTING.md)。
正式发布需要版本/标签一致、测试通过，以及维护者在 GitHub/PyPI 配置的 Trusted Publisher
与对应发布环境。环境审批/保护规则需单独配置，不能假定已经启用；本地旧构建产物不能直接当成当前版本发布。

## 许可证

MIT，见 [LICENSE](https://github.com/jiaqinq/remotepaw/blob/main/LICENSE)。
