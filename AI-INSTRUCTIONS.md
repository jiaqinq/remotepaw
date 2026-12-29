# 远端机器操作指引（RemotePaw / 远程爪）

本机之外还有一台机器（下称 **B**），可以通过 `remotepaw` 命令操作。它和执行本地命令一样简单：
**一条命令发过去，输出实时回来，退出码原样返回。**

A 是 AI / CLI 所在电脑，B 是用户明确授权的可信远端。两边都需要 Python + RemotePaw；
只有 B 运行 `serve`，B 不需要 AI 客户端。命令/文件功能支持 Windows、Linux、macOS，桌面功能仅 Windows。
实际任务依赖需要装在 B，不能把 A 的工具链或文件系统当成 B 的。

**官方 v1.3.1 已发布：**[PyPI](https://pypi.org/project/remotepaw/1.3.1/) /
[GitHub Release](https://github.com/jiaqinq/remotepaw/releases/tag/v1.3.1)。本文描述 **v1.3.5**，
源码版本本身不是发行证明，发行状态以官方 [PyPI 项目](https://pypi.org/project/remotepaw/)和
[GitHub Releases](https://github.com/jiaqinq/remotepaw/releases)为准。
如获授权安装，按 README 在 A/B 各建独立 venv，推荐维护中的 Python 3.12/3.13，
激活后 `python -m pip install remotepaw`；最低兼容 3.8 不代表推荐已停止维护的解释器。
安装会联网，不得擅自执行。确认包内仓库身份为 `jiaqinq/remotepaw`，版本与发行、已审查源码一致。
源码是备用路径：可在 venv 中安装已审查提交，或用 `python remotepaw.py <子命令>` 运行单文件。
不要安装来历不明的同名包。先用 `remotepaw --version` / `remotepaw --help` 确认实际入口和版本；
新终端需激活同一环境或显式使用其可执行文件，不假定 AI 客户端继承终端 PATH。
不自动扫描、读取或修改 AI 客户端私有配置；MCP 接入由用户按客户端文档手动配置，不宣称未经验证的兼容性。

旧 `portal` CLI / `portal.py` 是 **deprecated compatibility aliases（已弃用兼容别名）**；
新操作使用 `remotepaw` / `remotepaw.py`。已有 **`~/.portal` 配置目录维持不变，不做自动迁移**。
不要为了改品牌而读取、输出或搬迁用户令牌，也不要读取本地 AI 客户端私有配置。

**授权与安全边界：**只操作用户明确授权的机器、账户和任务；不要把网络可达当作授权。
默认服务监听 `0.0.0.0` 且使用未加密 HTTP，只在可信局域网或加密 VPN/隧道内使用，
不可直接暴露公网，并用防火墙仅允许预期可信来源。令牌持有者能以服务账户执行任意命令、读写文件及操作桌面；
`--cwd` 不是沙箱，多客户端不隔离。配置中的令牌是明文，启动日志也可能包含令牌，不要公开。
未收到任务授权时，不要执行远端探测、GUI 自检或桌面操作。
登记时使用 `--token=VALUE`（带等号），包括随机令牌以 `-` 开头时；不要复用文档示例值。
`add` 会写本地配置并尝试读取远端信息，不是离线检查；必须先获明确授权。

> 如果你的工具列表里已经有 `remotepaw_exec` / `remotepaw_read` / `remotepaw_push` 这些工具，
> 说明走的是 MCP 通道，**直接用那些工具**，不用敲下面的命令。两者能力一一对应。
> 工具列表使用 `remotepaw_*`；旧 `portal_*` 仅作已弃用调用别名，不会重复列出。

多目标时优先显式传 `-t b`，也可使用 `REMOTEPAW_TARGET`；旧 `PORTAL_TARGET` 保留为 fallback。
临时 `host:port` 目标优先读 `REMOTEPAW_TOKEN`，旧 `PORTAL_TOKEN` 仅作 fallback；不要输出这些令牌变量。

---

## 什么时候该用 remotepaw

只要任务涉及「在 B 上」这件事，就用 remotepaw，**不要假设 B 的文件系统在本机**：

- 需要在 B 上跑构建、测试、安装依赖、启服务
- 需要看 B 上的文件、日志、目录结构
- 需要改 B 上的文件
- 需要确认 B 的环境（装了哪些工具、什么系统）
- 需要点某个只有界面的程序（截图 + 鼠标键盘）

不确定目标机器时，先向用户确认；确认已获授权的目标后，可用 `remotepaw -t b ping` 检查连通性，
用 `remotepaw -t b info` 查看系统和工具链。不要探测不明确的默认目标。

---

## 基本用法

下文任务示例不是首次连通检查；仅在独立、可丢弃测试目录使用合成数据或项目副本。
安装依赖/运行项目脚本可能联网、写文件及执行第三方代码，必须另外获得相应授权，不能整段盲跑。
首次验证只需按 README 完成显式 `-t b ping`、`echo` 与可选小文件往返。

```bash
remotepaw exec "命令"                      # 在 B 上执行，输出实时回显，退出码透传
remotepaw exec --cwd D:\app "git status"   # 指定工作目录
remotepaw exec --timeout 120 "npm test"    # 超时后尝试终止进程树（超时返回 124）
remotepaw exec --json "npm test"           # 输出打包成 JSON：{code, ms, stdout, stderr}
remotepaw exec --shell powershell "..."    # 需要 PowerShell 语法时
remotepaw exec --stdin - "..."             # 把本机 stdin 喂给远端命令
```

判断成功失败：**看退出码**，不要靠猜输出。非 0 就是失败。
只有收到有效的最终 `exit` 事件才能确认远端退出码。断流、响应损坏或 Ctrl+C 不证明命令成功、
失败或已停止；结果不明时先检查远端副作用，不要盲目重试。`--timeout` 触发尽力清理，
不保证逃逸子进程或服务崩溃后的进程都已退出。需要显式生命周期控制时使用 `job start` / `job stop`。

多行脚本直接传多行字符串即可：

```bash
remotepaw exec "echo 开始
npm install
npm test"
```

需要给远端命令喂输入时（`npm init`、`psql`、要确认的脚本），用 `--stdin`：

```bash
remotepaw exec --stdin ./seed.sql "psql -f -"
```

要跑一段多行的 Python/Node 程序，建议直接写进文件再喂进去，比塞进 `-c` 更稳：

```bash
remotepaw exec --stdin ./fix.py "python -"
```

---

## 文件操作（最容易搞错的地方）

**你本地的读写/编辑工具作用于 A 电脑，不是 B。** 想动 B 上的文件，只有这几条路：

下面的单引号适用于 PowerShell 与 POSIX shell；尤其在 bash/zsh 中，不要让反斜杠被本地 shell 吞掉。
本文其他 Windows 路径示例在 POSIX shell 中也应加单引号。

```bash
remotepaw ls 'D:\app'                     # 列目录
remotepaw read 'D:\app\src\main.js'       # 读文件（文本直接打印）
remotepaw read 'D:\app\a.log' -o ./a.log  # 二进制/大文件先存到本地
remotepaw tail 'D:\app\server.log'        # 看日志末尾（只读尾部 64KB，不怕大文件）
remotepaw tail 'D:\app\server.log' -f     # 实时跟随（自己会一直跑，注意别卡住）
remotepaw write ./local.js 'D:\app\src\main.js'   # 用本地文件覆盖远端
remotepaw push ./dist 'D:\app\dist'       # 上传文件或整个目录
remotepaw pull 'D:\app\logs' ./logs       # 把远端目录内容合并到本地 ./logs
```

`pull` 省略本地路径时使用服务端解析后的末级名称，与两端操作系统无关。
单文件可拉取到已有本地目录；目录则直接合并内容，不额外嵌套一层源目录。
同名文件可能被覆盖，先检查目标；远端根目录或本机不支持的文件名需显式指定本地目标路径。
传输示例仅用于独立、可丢弃测试目录内的合成文件/项目副本。目录解包不是事务操作，
权限或磁盘错误会留下部分文件，重试前检查目标；归档校验不是沙箱，默认排除也不是秘密扫描。

排查远端问题时，**先 `remotepaw tail` 看日志**，比 `remotepaw read` 把整个日志读回来更省事。

**修改 B 上文件的正确姿势**：
1. `remotepaw read` 或 `remotepaw pull` 拿到内容
2. 用你自己的编辑工具在**本地**改
3. `remotepaw write` 或 `remotepaw push` 推回去
4. 需要的话在 B 上重跑命令验证

不要试图用 `remotepaw exec "echo xxx > file"` 拼文件内容——转义会出错，用 `write`/`push`。

---

## 操作 GUI

必须是 B 上**专用、明确授权、已登录的 Windows 交互会话**，服务以该用户身份运行。
先准备可丢弃的测试应用/文档，不接触私有桌面内容或生产数据；无桌面的服务会话不能替代交互会话。

### 首选：按控件名字操作

目标应用暴露可访问性控件树时，优先按控件名字定位；并非所有按钮或输入框都可被 UIA 访问。
模式调用通常不依赖坐标；退回坐标时仍受窗口可见性、焦点和布局影响。

```bash
remotepaw ui tree --title "窗口标题的一部分"   # 先看结构，确认控件叫什么
remotepaw ui click "保存"                     # 按名字点
remotepaw ui set "文件名" "D:\out.txt"        # 给输入框填值
remotepaw ui read "状态栏"                     # 读控件上的文字
remotepaw ui find "导出" --type Button        # 只搜不点，确认存在
```

定位方式：`名字`（默认模糊匹配，`--exact` 精确）、`--id`（AutomationId）、
`--type`（Button/Edit/MenuItem/CheckBox…）、`--index`（第几个）。

点击是三级降级（UIA 模式 → MSAA 默认动作 → 坐标），所以大部分情况不用你操心。
`set` 报「不支持直接赋值」时，改成 `ui focus` 之后用 `type` 输入。

### 兜底：截图 + 坐标

没有控件树的界面（自绘 UI、游戏、远程桌面画面）才用这套：

```bash
remotepaw screen -o shot.png           # 截图存到本机，然后自己打开看
remotepaw win list                     # 有哪些窗口
remotepaw win focus "窗口标题的一部分"    # 操作前先聚焦，否则会点到别的窗口上
remotepaw mouse click 1240 86          # 点一下（--count 2 是双击）
remotepaw mouse scroll -3              # 向上滚 3 格
remotepaw key "ctrl+s"                 # 组合键：ctrl+s / alt+f4 / win+d / enter
remotepaw type "一段中文"               # 输入文字
```

坐标规则：
- 默认截图 1:1，图片上的 (x, y) 就是屏幕坐标。
- 加了 `--scale 0.5` 时，**屏幕坐标 = 图片坐标 ÷ 0.5**。
- `remotepaw screen` 会打印实际屏幕尺寸和缩放比，以那行输出为准。

**每次只做一个动作再确认**，比一口气点一串可靠得多。
这些操作会真的动那台机器的鼠标键盘、会抢焦点，不要在用户正用着的时候乱点。

---

## 长驻进程（dev server、watch 模式）

`remotepaw exec` 会一直等到进程退出，所以**不要**用它启动常驻服务。改用后台任务：

```bash
remotepaw job start --name dev --cwd D:\app "npm run dev"   # 返回任务 id
remotepaw job logs <id> -f          # 实时跟日志（Ctrl+C 只退出跟随，不会杀进程）
remotepaw job list                  # 看所有任务和状态
remotepaw job stop <id>             # 停掉
```

启动后先 `job logs <id>` 看一眼有没有报错，再继续下一步。

---

## 会话工作目录

```bash
remotepaw cd D:\app     # 之后所有 exec 默认在这个目录
remotepaw pwd
```

路径规则跟目标机器一致：B 是 Windows 就用 `D:\app`，B 是 Linux 就用 `/srv/app`。
**别把本机的路径直接套到 B 上。**

---

## 出错时怎么办

先运行不联网的 `remotepaw --version`。**v1.3.1 及更早的 doctor 会自动联系已配置目标**，不能用作离线检查；
即使刚从 PyPI 安装最新版，也要先确认实际版本。只有 v1.3.2 实现及后续才使用
`remotepaw doctor` / `remotepaw doctor --json` 作为本地诊断。
两者始终仅本地只读：不联网/DNS、不截图、不执行命令、不写配置/状态，不展示路径、目标名/地址、凭据。
缺配置或无目标是正常 `info`；格式错误为失败（exit 1）。每个文件有 1 MiB 诊断读取上限，超限 fail，
不重置文件；这不是运行时配置大小限制。JSON 为 `schema_version: 1`、`version`、`ok`、
`checks: [{id, status, message}]`，状态 `ok`/`info`/`fail`。
自 v1.3.3 起还包含本地 `install` 检查：比对已安装发行包元数据与运行代码版本；
源码运行未安装属正常 `info`，版本不一致为 fail。
自 v1.3.4 起，本地 `python` 检查对 3.12 及以上报告 `ok`，对 3.8–3.11 报告 `info`，
低于 3.8 报告 `fail`。该检查只比较版本号。
在 v1.3.5中，`remotepaw` 和 `portal-remote` 两个发行包并存或读取版本出错时，
`install` 报告 `fail`，退出码为 1。单独安装 `remotepaw` 自带的兼容命令 `portal` 不会触发混装提示。
检查成功不代表 B 健康或安全，不是远端健康检查或安全审计；远端连通性必须授权后显式 `-t b ping`。
不要为填 issue 运行 `selftest`（会执行命令，Windows 上会截图/读取控件树）、真实远端或 AI 应用。

| 现象 | 含义 | 处理 |
|---|---|---|
| 退出码 124 | 命令超时，已尝试清理进程 | 先检查远端状态，再考虑加大 `--timeout` 或改用 `job start` |
| 退出码 127 / 9009 | 命令不存在 | 用 `remotepaw -t b info` 看工具链，确认 B 上装了 |
| `连接被拒绝` | B 端没起或防火墙挡了 | 让用户在 B 上跑 `remotepaw serve` |
| `令牌不对 (401)` | 令牌不匹配 | 让用户核对 B 端打印的 token，重新 `remotepaw add` |
| `工作目录不存在` | `--cwd` 路径在 B 上不存在 | 用 `remotepaw ls` 确认真实路径 |

连不上时**不要反复重试**，向用户提供最小、脱敏错误摘要，让他检查 B 端。
分享任何输出前移除令牌、地址、用户名、私有路径；不粘贴完整配置、启动输出或完整日志。
本地新版 doctor 输出可选，仍需先检查脱敏。漏洞遵循[安全政策](https://github.com/jiaqinq/remotepaw/blob/main/SECURITY.md)私密报告。

---

## 一条原则

**在 B 上做的事，就通过 remotepaw 做；能一条命令解决，就别拆成三条。**
每次调用都有网络往返，批量操作（比如一次 push 整个目录）比逐个文件快得多。
