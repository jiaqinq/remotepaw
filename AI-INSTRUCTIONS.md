# 远端机器操作指引（portal）

本机之外还有一台机器（下称 **B**），可以通过 `portal` 命令操作。它和执行本地命令一样简单：
**一条命令发过去，输出实时回来，退出码原样返回。**

`portal` 已加入 PATH；如果你的环境里没有，用 `python portal.py <子命令>`。

> 如果你的工具列表里已经有 `portal_exec` / `portal_read` / `portal_push` 这些工具，
> 说明走的是 MCP 通道，**直接用那些工具**，不用敲下面的命令。两者能力一一对应。

---

## 什么时候该用 portal

只要任务涉及「在 B 上」这件事，就用 portal，**不要假设 B 的文件系统在本机**：

- 需要在 B 上跑构建、测试、安装依赖、启服务
- 需要看 B 上的文件、日志、目录结构
- 需要改 B 上的文件
- 需要确认 B 的环境（装了哪些工具、什么系统）
- 需要点某个只有界面的程序（截图 + 鼠标键盘）

不确定目标机器时，先跑一次 `portal ping` 看是否在线、系统是什么。

---

## 基本用法

```bash
portal exec "命令"                      # 在 B 上执行，输出实时回显，退出码透传
portal exec --cwd D:\app "git status"   # 指定工作目录
portal exec --timeout 120 "npm test"    # 超时强杀（超时返回 124）
portal exec --json "npm test"           # 输出打包成 JSON：{code, ms, stdout, stderr}
portal exec --shell powershell "..."    # 需要 PowerShell 语法时
portal exec --stdin - "..."             # 把本机 stdin 喂给远端命令
```

判断成功失败：**看退出码**，不要靠猜输出。非 0 就是失败。

多行脚本直接传多行字符串即可：

```bash
portal exec "echo 开始
npm install
npm test"
```

需要给远端命令喂输入时（`npm init`、`psql`、要确认的脚本），用 `--stdin`：

```bash
portal exec --stdin ./seed.sql "psql -f -"
```

要跑一段多行的 Python/Node 程序，建议直接写进文件再喂进去，比塞进 `-c` 更稳：

```bash
portal exec --stdin ./fix.py "python -"
```

---

## 文件操作（最容易搞错的地方）

**你本地的读写/编辑工具作用于 A 电脑，不是 B。** 想动 B 上的文件，只有这几条路：

```bash
portal ls D:\app                     # 列目录
portal read D:\app\src\main.js       # 读文件（文本直接打印）
portal read D:\app\a.log -o ./a.log  # 二进制/大文件先存到本地
portal tail D:\app\server.log        # 看日志末尾（只读尾部 64KB，不怕大文件）
portal tail D:\app\server.log -f     # 实时跟随（自己会一直跑，注意别卡住）
portal write ./local.js D:\app\src\main.js   # 用本地文件覆盖远端
portal push ./dist D:\app\dist       # 上传文件或整个目录
portal pull D:\app\logs ./logs       # 下载文件或整个目录
```

排查远端问题时，**先 `portal tail` 看日志**，比 `portal read` 把整个日志读回来更省事。

**修改 B 上文件的正确姿势**：
1. `portal read` 或 `portal pull` 拿到内容
2. 用你自己的编辑工具在**本地**改
3. `portal write` 或 `portal push` 推回去
4. 需要的话在 B 上重跑命令验证

不要试图用 `portal exec "echo xxx > file"` 拼文件内容——转义会出错，用 `write`/`push`。

---

## 操作 GUI

### 首选：按控件名字操作

界面上的按钮、输入框在系统里都是控件，能按名字定位——**不要靠坐标，窗口一动就错**。

```bash
portal ui tree --title "窗口标题的一部分"   # 先看结构，确认控件叫什么
portal ui click "保存"                     # 按名字点
portal ui set "文件名" "D:\out.txt"        # 给输入框填值
portal ui read "状态栏"                     # 读控件上的文字
portal ui find "导出" --type Button        # 只搜不点，确认存在
```

定位方式：`名字`（默认模糊匹配，`--exact` 精确）、`--id`（AutomationId）、
`--type`（Button/Edit/MenuItem/CheckBox…）、`--index`（第几个）。

点击是三级降级（UIA 模式 → MSAA 默认动作 → 坐标），所以大部分情况不用你操心。
`set` 报「不支持直接赋值」时，改成 `ui focus` 之后用 `type` 输入。

### 兜底：截图 + 坐标

没有控件树的界面（自绘 UI、游戏、远程桌面画面）才用这套：

```bash
portal screen -o shot.png           # 截图存到本机，然后自己打开看
portal win list                     # 有哪些窗口
portal win focus "窗口标题的一部分"    # 操作前先聚焦，否则会点到别的窗口上
portal mouse click 1240 86          # 点一下（--count 2 是双击）
portal mouse scroll -3              # 向上滚 3 格
portal key "ctrl+s"                 # 组合键：ctrl+s / alt+f4 / win+d / enter
portal type "一段中文"               # 输入文字
```

坐标规则：
- 默认截图 1:1，图片上的 (x, y) 就是屏幕坐标。
- 加了 `--scale 0.5` 时，**屏幕坐标 = 图片坐标 ÷ 0.5**。
- `portal screen` 会打印实际屏幕尺寸和缩放比，以那行输出为准。

**每次只做一个动作再确认**，比一口气点一串可靠得多。
这些操作会真的动那台机器的鼠标键盘、会抢焦点，不要在用户正用着的时候乱点。

---

## 长驻进程（dev server、watch 模式）

`portal exec` 会一直等到进程退出，所以**不要**用它启动常驻服务。改用后台任务：

```bash
portal job start --name dev --cwd D:\app "npm run dev"   # 返回任务 id
portal job logs <id> -f          # 实时跟日志（Ctrl+C 只退出跟随，不会杀进程）
portal job list                  # 看所有任务和状态
portal job stop <id>             # 停掉
```

启动后先 `job logs <id>` 看一眼有没有报错，再继续下一步。

---

## 会话工作目录

```bash
portal cd D:\app     # 之后所有 exec 默认在这个目录
portal pwd
```

路径规则跟目标机器一致：B 是 Windows 就用 `D:\app`，B 是 Linux 就用 `/srv/app`。
**别把本机的路径直接套到 B 上。**

---

## 出错时怎么办

| 现象 | 含义 | 处理 |
|---|---|---|
| 退出码 124 | 命令超时被强杀 | 加大 `--timeout`，或改用 `job start` |
| 退出码 127 / 9009 | 命令不存在 | 先 `portal ping` 看工具链，确认 B 上装了 |
| `连接被拒绝` | B 端没起或防火墙挡了 | 让用户在 B 上跑 `portal serve` |
| `令牌不对 (401)` | 令牌不匹配 | 让用户核对 B 端打印的 token，重新 `portal add` |
| `工作目录不存在` | `--cwd` 路径在 B 上不存在 | 用 `portal ls` 确认真实路径 |

连不上时**不要反复重试**，把错误原文告诉用户，让他检查 B 端。

---

## 一条原则

**在 B 上做的事，就通过 portal 做；能一条命令解决，就别拆成三条。**
每次调用都有网络往返，批量操作（比如一次 push 整个目录）比逐个文件快得多。
