# Mercury Coding Agent

Mercury 是面向本地 Git 仓库的 Python 终端编程助手。它可以定位源码、分析问题、提出文件改动，并在你确认后执行修改与验证命令。

模型循环、工作区工具和操作确认的组织方式参考了 [Claude Code CLI 结构](https://gitee.com/xiaomacoltai/claude-code-source)。

## 启动

需要 Python 3.10+ 和 Git。通过 npm 启动时还需要 Node.js 18+。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm run dev
```

Python 和 TypeScript 入口默认通过 DeepSeek Chat Completions 使用 `deepseek-flash`，密钥从当前进程的 `DEEPSEEK_API_KEY` 读取。

```powershell
$env:DEEPSEEK_API_KEY = [pscredential]::new('DeepSeek', (Read-Host 'DeepSeek API key' -AsSecureString)).GetNetworkCredential().Password
npm run start:ts -- --act --color
```

本地测试可在单独的 PowerShell 窗口设置 `$env:MERCURY_LLM_PROVIDER = 'ollama'`，默认测试模型为 `qwen3:8b`。其他兼容端点可显式配置如下。

```powershell
$env:MERCURY_LLM_PROVIDER = 'compatible'
$env:MERCURY_LLM_API_KEY = '<your API key>'
$env:MERCURY_LLM_URL = 'https://api.openai.com/v1/chat/completions'
$env:MERCURY_LLM_MODEL = 'gpt-4o-mini'
```

配置远程模型时，任务文本和工具结果会发送到该端点。仓库搜索遵循 Git 忽略规则，直接读取已知路径时请留意仓库中的敏感文件。

## 使用

桌面工作台用 `npm run desktop` 启动，浏览器访问终端打印的本机地址。每个新会话从独立的空 Git 工作区开始，文件保存在 `data/desktop-projects/<项目 ID>/`。资源管理器只展示该项目生成的文件，代码预览和文件引用也按当前项目读取。可通过 `MERCURY_DESKTOP_PORT` 修改端口。模型沿用 CLI 的 DeepSeek 或显式 Ollama 配置。

「项目会话」会列出当前浏览器和本机保存的项目。项目索引存放在 `data/desktop-project-index/`。重启或换端口后仍可重新打开项目，并恢复该项目最近保存的编程会话。旧版共用 Mercury 源码仓库的会话仍留在原位置。

在项目视图发起新会话的首个任务后，Mercury 自动用只读工具起草规格，校验通过后保存并显示在左侧资源管理器。文件路径为 `specs/<目录名>/requirements.md`、`design.md` 和 `tasks.md`。编码会话保存后会自动按顺序执行待办，也可在「规格与任务」中编辑文档和逐项重跑。任务以实际验证命令的成功回执为依据，自动更新 Markdown 复选框。工具执行仍遵循工作区权限。拒绝、取消、失败或缺少验证回执时会暂停队列，剩余任务可重新安排。本地执行状态保存在规格目录的 `.run-state.json`。

长任务遇到模型上下文限制时，运行时会用更小的上下文重新请求，优先保留当前任务、待办和已确认的工具回执。大型写入请求只保留状态与路径等证据，原始记录仍在会话库中。对话区实时显示规格进度和 Agent 待办，每轮完成后可展开对应回复下的执行轨迹。

```powershell
npm run dev -- --workspace 'D:\path\to\repo'
npm run dev -- --plan '分析这个仓库的测试组织，给出重构计划'
npm run dev -- --sessions
npm run dev -- --export-session latest
npm run dev -- --resume latest '根据上次的分析复查 Git diff'
.\.venv\Scripts\python.exe -m mercury --workspace 'D:\path\to\repo' '修复失败的单元测试'
```

省略任务会进入交互会话。输入 `/help` 查看命令和当前模式，`/sessions` 列出会话，`/resume <ID 或 latest>` 在当前终端恢复会话。`/id` 查看 ID，`/tasks` 查看任务清单，`/reset` 开始新会话，`/quit` 退出。

交互中可输入 `/mode` 查看模式，`/mode plan` 切换到只读，或用 `/mode act` 经确认进入编码模式。切换会保存到当前会话，并在启用 `--audit-log` 时记录。切回只读会停止仍在运行的可写子任务，保留其 worktree，并按计划模式重新连接已配置的 MCP 服务。恢复会话时沿用保存的模式，在只读模式中恢复编码会话需要确认。

- **仓库约定**。根目录约定适用于整个工作区。通过 `--scope <目录>` 显式加载某个子树的约定，或者在路径类工具定位到文件后加载其祖先目录的约定。较近目录优先，同目录中 `AGENTS.md` 优先于 `CLAUDE.md`。首次写入涉及新约定时，Agent 会先收到约定，再提出编辑。约定与技能共享每次推理最多 1,800 个预算单位，默认按 UTF-8 字节保守计数，并按可用窗口进一步缩减。
- **会话恢复**。对话与工具反馈保存在本地 `~/.mercury/sessions.db`。使用 `--resume <ID>` 或 `--resume latest` 恢复同一工作区的会话。用 `--no-save` 关闭该次写入，或用 `MERCURY_SESSION_DB` 指定数据库位置。数据库可能含有源码片段和命令输出。
- **上下文压缩**。当前任务和近期交互优先进入模型上下文，结构化摘要按剩余预算保留历史目标与约束、路径、确认结果、退出码和待办。用 `--export-session <ID 或 latest>` 查看原始会话 JSON。
- **中断恢复**。会话在发起工具请求、即将执行以及收到回执时保存检查点。恢复时区分仅提出请求、执行结果未知和已确认结果。执行结果未知的命令即使在允许列表里，重试也需重新确认。
- **流式响应**。终端默认逐步显示模型正文，可用 `--stream` 或 `--no-stream` 调整。工具请求在接收完整后才会处理。交互会话中可按 Ctrl+C 中断生成，检查已有改动后继续。

- **读代码**。文件列表用 `nextOffset` 翻页。搜索返回路径、行和列，下页使用 `nextCursor`。只读计划模式可查看已跟踪文件的暂存或未暂存 Git diff，下页使用 `nextOffset` 和 `snapshot`，并附带变更块行范围。
- **改代码**。可以一次预览和确认最多八个现有文件的改动。编辑时可传入 `read_file` 返回的 `snapshot`，用于发现读取后发生的变化。批准后会重新核对文件内容和工作区路径。批量失败回执分别列出已恢复、需要复查和未写入的路径。
- **验证**。根据用户确认的参数运行测试、构建或 Git 命令，返回退出状态和输出。命令以当前用户权限从工作目录启动。非交互会话默认拒绝需要即时确认的操作。

可以通过 `--command-policy <路径>` 为本次启动的工作区应用一份可信的 JSON 命令策略。示例为 `{"allow":[["git","status","--short"]],"deny":[["git","push"]]}`。按完整参数数组匹配，拒绝规则优先，其余命令仍需确认。允许项可在非交互模式运行。

需要减少逐次文件审批时，可在可信策略中加入 `{"allow_worktree_writes":["scripts/doctor.js","package.json"]}`，然后执行 `npm run start:ts -- --act --color --worktree <新目录> --command-policy <策略路径>`。该策略只在新建的 Git worktree 中生效，按完整相对路径匹配，批量编辑须全部命中。建议审阅 worktree 的 diff 后再接纳。Worktree 隔离 Git 改动，命令仍在宿主机执行。

Windows 上可用 `npm run start:ts -- --act --color --dependency-sandbox` 启用 Python 依赖沙盒。也可设置用户环境变量 `MERCURY_DEPENDENCY_SANDBOX=1`，使新终端默认启用。单次启动可用 `--no-dependency-sandbox` 覆盖。默认 WSL 发行版需要 Python、pip 和 Bubblewrap（`bwrap` 或 `~/.local/bin/mercury-bwrap`）。每轮任务首次调用依赖工具时分配独立沙盒，同一轮可自动安装 PyPI wheel 并断网验证导入。任务结束后清理依赖目录。仓库编辑和宿主机命令仍走原权限流程。

在编码模式中，执行层会核对文件改动和验证回执。规格队列只评估当前选中的任务，历史改动可通过重新验证纳入本次成果。内置进展 Hook 根据工具请求和结果识别重复操作，出现新证据时重置停滞计数。环境变量 `MERCURY_STALL_LIMIT` 可调整允许的连续无进展次数，默认 8。默认没有整轮固定工具步数，显式设定步数的子任务仍使用其独立额度。工具权限与审批照常执行。

规格任务在反复检查同一证据或尝试未经验收就结束时，会进入验证阶段。此阶段要求执行相关验证或提交仍需的改动。验证失败后可以重新读取文件定位问题。

工具请求格式错误时，Mercury 会用非流式请求恢复下一步。DeepSeek 使用 JSON 输出模式；恢复出的请求仍经过参数校验、工作区约束和审批。停滞恢复优先处理尚未落地的实现，只有本轮已有改动且没有未完成的文件操作时，执行层才会用项目现有的 npm 测试脚本兜底。

对于「本地跑起来」等启动请求，Mercury 会区分环境检查和启动结果。独立 HTML 可以通过 `open_html_preview` 请求本地浏览器打开，已有 HTTP 服务可用 `check_local_service` 核对回环地址上的实际状态。短命令可凭识别出的项目入口和退出码确认。探测和启动沿用审批，版本和语法检查不能作为启动回执。

可以用 `--worktree <新路径>` 从当前仓库的 `HEAD` 创建一个独立工作区，并在其中运行任务。它使用 detached HEAD，退出后保留。继续使用时传入 `--workspace <该路径>`。

用 `npm start -- --list-skills` 列出工作区本地技能。发现目录为 `.mercury/skills/<名称>/SKILL.md` 和 `.claude/skills/<名称>/SKILL.md`，同名时 Mercury 目录优先。用 `--skill <名称或 SKILL.md 路径>` 为本次运行显式加载一份技能。工作区内的已选技能可分页读取自身 `references/` 下的 UTF-8 文本，工作区外的显式技能文件仅加载正文。操作权限由运行模式和命令策略决定。

```powershell
npm start -- --list-skills
npm start -- --plan --scope src/api --skill review "审阅 API 改动"
```

在交互终端用 `/skills` 发现技能，`/skill <名称>` 切换，`/skill --clear` 停用。切换会立即更新模型指令与可读引用目录。交互选择仅用于当前会话，恢复或重置会话时沿用本次启动的 `--skill` 配置。`/status` 在本地显示当前模式、会话、技能、模型、上下文预算及工具数量。

### 本地 Hooks 和诊断

用 `--hooks <JSON 路径>` 显式加载本次运行的可信钩子配置。用 `--audit-log <日志路径>` 追加 JSONL 诊断记录，两者也可独立使用。下面的配置会阻止新建文件。

```json
{"hooks":[{"id":"protect_create","event":"pre_tool","tool":"create_file","action":"deny"}]}
```

```powershell
npm start -- --hooks .\hooks.json --audit-log .\events.jsonl --plan "检查当前仓库"
Get-Content .\events.jsonl | ConvertFrom-Json | Where-Object { $_.event -eq 'tool_decision' }
```

- 可用事件包括 `session_start`、`pre_tool`、`post_tool` 和 `task_end`。同一事件的钩子按配置顺序运行，工具事件可用 `tool` 精确匹配。前置钩子在工具通过模式和审批检查后运行，第一个失败会阻止该次工具执行。后置钩子在工具回执已记录之后运行。
- `action: "command"` 接受完整的 `argv` 和以秒为单位的 `timeout`，默认 5 秒。命令通过现有命令策略或用户确认授权。退出码 0 表示通过，前置命令的退出码 2 表示拒绝。前置超时或失败会阻止当前操作，会话仍可继续。计划模式跳过所有命令钩子。
- 命令钩子从标准输入接收一条 JSON 元数据事件，输出丢弃。诊断记录包含阶段、工具、状态、原因、退出码和关联 ID，省略工具参数、源码、任务正文和模型密钥。命令获授权后以当前用户权限执行。取消处理中断的钩子会单独记账，任务取消后跳过结束钩子。

### 本地 MCP（stdio）

通过 `--mcp-config <JSON 路径>` 显式启用可信本地服务。服务以工作区为当前目录启动，使用当前用户权限。启动遵循命令策略中的显式拒绝，工具调用按完整参数确认。

```json
{"servers":{"docs":{"argv":["python","mcp_docs.py"],"timeout":5,"plan_tools":["lookup"]}}}
```

```powershell
npm start -- --mcp-config .\mcp.json --plan "用文档服务查询 API 签名"
```

交互中输入 `/mcp` 查看服务状态和发现的工具数量。用 `/mcp reconnect` 按本次启动时的配置重新连接，保留当前模式和工具审批规则。

- 服务的 `lookup` 在 Mercury 中显示为 `mcp__docs__lookup`。不同服务可提供同名工具，同一服务的重复定义会导致该服务的发现失败。
- 计划模式只启动设置了 `plan_tools` 的服务，且只允许调用列表内的工具。服务声明的 `readOnlyHint` 等属性不会授予权限。工具描述和返回内容是外部数据。
- 第一版实现基于 `initialize` 的协议，支持协商 `2025-11-25`、`2025-06-18`、`2025-03-26` 和 `2024-11-05`。启动或协议失败只影响对应服务，调用超时或断开后同次运行不自动重试。退出时关闭 stdin 并回收直接子进程。工具目录、消息和模型输入均有大小上限。支持文本和结构化工具结果，图片等非文本载荷不进入模型上下文。 [MCP stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) · [生命周期](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) · [工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

### 子任务委派

`--subtasks` 启用只读委派。主 Agent 可用 `start_subtask` 启动调查，使用 `subtask_output` 等待或读取结论，用 `stop_subtask` 取消。每个子任务有独立进程、上下文和步数预算，只提供文件列表、搜索、读取和 Git diff，返回简短结论与实际工具定位的文件行号。

```powershell
npm start -- --subtasks --plan "委派一个只读子任务定位相关测试"
npm start -- --write-subtasks --act "在独立工作区委派修改、验证并给我审阅 diff"
```

`--write-subtasks` 在编码模式下提供以下工作流：

1. `start_write_subtask` 经确认后，从主工作区的 Git `HEAD` 创建 detached worktree。起始工作区基于已提交内容，子任务仅有工作区文本编辑工具。
2. `test_subtask` 通过既有命令策略或确认，在隔离 worktree 中运行精确的测试参数。结果关联测试时的补丁快照。如果测试本身改变了补丁，结果不再关联该快照。
3. `review_subtask` 分页返回 diff 和匹配的测试结果。`apply_subtask` 用审阅过的快照请求再次确认。批准后重新核对补丁，交给 Git 检查冲突并应用至主工作区。

启用会话保存时，主会话保存子任务 ID、结论、worktree 路径及与补丁快照关联的测试结果。退出会停止运行中的任务并标记为中断。恢复同一会话后用 `/subtasks` 查看记录，可用 `npm start -- --write-subtasks --resume latest` 继续审阅已完成的可写任务。恢复后必须重新查看 diff，再批准接纳。记录中断的任务仍可查看状态及 worktree 路径。

可写 worktree 保留供人工检查。接纳流程支持不超过 128 KiB 的普通 UTF-8 文本补丁。Git worktree 隔离文件版本，已授权的测试命令仍以当前用户权限运行。

## 结构

### TypeScript 迁移预览

`src/` 是独立的 TypeScript CLI 预览，采用 Node.js、Ink 和 Zod。查询循环、工具契约、配置验证、Ollama / Chat Completions 适配、历史和任务清单分别由独立模块负责。仓库工具目前为只读，交互中可按 Esc 取消。默认 `npm start` 继续使用现有 Python CLI。

```powershell
npm ci
npm run build:ts
npm run start:ts
npm run start:ts -- --act
npm run start:ts -- --plan "Read package.json and report its name"
npm run start:ts -- --plan --save-session "Locate the query engine"
npm run start:ts -- --resume $sessionId "Continue the review"
npm run test:ts
```

TypeScript 入口位于 `src/entrypoints/cli.tsx`，查询引擎是 `src/QueryEngine.ts`，工具契约、目录和实现分别在 `src/Tool.ts`、`src/tools.ts` 与 `src/tools/`。

彩色终端运行时可继续输入，按 Enter 将补充提示加入下一轮队列。Esc 或 Ctrl+C 停止当前轮，之后按顺序处理队列。编码模式在流式输出或工具边界响应停止请求，已开始的工具可能先完成并记录结果。审批时按 N 或 Enter 拒绝该操作，按 Esc 则停止整轮。

在彩色终端输入 `/act`，可在当前工作区启动新的 Python 编码会话。TypeScript 计划会话可用原会话 ID 恢复。直接启动编码模式时，把 `--act` 放在首位。运行 `npm run start:ts -- --act --help` 查看命令策略、技能、MCP、Hooks 和子任务选项。文件修改与命令执行沿用编码运行时的权限检查和审批。

`/history` 显示当前会话，`/usage` 显示模型服务报告的 token 用量。`--save-session` 保存最近 20 个已完成轮次，默认路径为 `~/.mercury/ts-sessions`，可用 `MERCURY_TS_SESSION_DIR` 覆盖。恢复前将终端打印的 Session ID 赋给 `$sessionId`。任务清单和 token 计数目前跟随进程。

参考快照 `c38addd` 的 `tools/` 实际包含 40 个工具目录。TypeScript 预览已对应 `FileReadTool`、`GlobTool`、`GrepTool`、`TaskCreateTool`、`TaskGetTool`、`TaskListTool`、`TaskUpdateTool`，另有 Mercury 的 `ListFilesTool`。其余工具按领域迁移：

| 领域 | 参考工具待迁移 |
| --- | --- |
| 编辑、命令与工作区 | FileEditTool、FileWriteTool、NotebookEditTool、BashTool、PowerShellTool、REPLTool、LSPTool、EnterWorktreeTool、ExitWorktreeTool |
| 权限、交互与配置 | EnterPlanModeTool、ExitPlanModeTool、AskUserQuestionTool、ConfigTool、BriefTool、SyntheticOutputTool |
| 子任务与协调 | AgentTool、TaskOutputTool、TaskStopTool、TodoWriteTool、TeamCreateTool、TeamDeleteTool、SendMessageTool、SleepTool |
| 扩展、网络与调度 | MCPTool、ListMcpResourcesTool、ReadMcpResourceTool、McpAuthTool、SkillTool、ToolSearchTool、WebFetchTool、WebSearchTool、RemoteTriggerTool、ScheduleCronTool |

Python 包按参考工程的职责划分。Mercury 产品页位于 `frontend/index.html`，可通过 `python -m http.server 8080 --bind 127.0.0.1 --directory frontend` 本地预览。`npm start` 启动 Coding Agent CLI。

- [终端入口](mercury/cli/main.py) 负责交互、参数和确认。
- [会话引擎](mercury/query/engine.py) 对应参考仓库的 `QueryEngine.ts`，管理会话历史、模式、检查点和生命周期。[单轮查询循环](mercury/query/loop.py) 对应 `query.ts`，负责上下文投影、模型输出和工具反馈。
- [工作区工具](mercury/tools/workspace.py) 管理文件访问、改动预览和命令执行。
- [工具契约](mercury/tools/contracts.py) 对应 `Tool.ts`，定义请求、结果和工具描述。[工具目录](mercury/tools/registry.py) 对应 `tools.ts`，按权限模式和预算生成目录。[工具执行层](mercury/services/tools/orchestration.py) 对应 `services/tools/toolOrchestration.ts`，负责参数校验、权限检查、执行和审计。
- [模型适配器](mercury/services/models/adapter.py) 共享 Ollama 与 Chat Completions 配置。
- [会话存储](mercury/services/sessions/store.py) 按工作区管理本地对话。
- [MCP 客户端](mercury/services/mcp/client.py)、[任务管理](mercury/tasks/manager.py) 和 [生命周期钩子](mercury/hooks/runtime.py) 各自管理连接、子任务和审计事件。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm run check
npm test
npm run test:frontend
```
