# Mercury 工程设计图

本图对应 2026-11-30 本地开发版本。彩色终端采用 TypeScript 和 Ink，编码执行通过 Python 运行时，计划预览也可在 TypeScript 查询循环中独立运行。

## 组件与执行边界

```mermaid
flowchart LR
    User["用户 · PowerShell"] --> Ink["TypeScript / Ink CLI<br/>输入、审批、进度、取消"]
    Ink --> TS["TypeScript 计划预览<br/>查询引擎和只读工具"]
    Ink <-->|"结构化事件与输入管道"| Py["Python 编码运行时<br/>会话和任务调度"]
    Py --> Engine["查询循环<br/>上下文预算、终止判断"]
    Engine <--> Provider["模型适配器<br/>DeepSeek、兼容 API、显式 Ollama"]
    Engine --> Registry["工具契约和注册表<br/>完整请求、参数校验"]
    Registry --> Gate["权限执行链<br/>模式、策略、审批、Hooks"]
    Gate --> Workspace["Git 工作区 / worktree<br/>文件、搜索、diff、宿主机命令"]
    Gate --> Extensions["可选扩展<br/>技能、MCP、子任务"]
    Gate --> Sandbox["任务级 WSL / Bubblewrap<br/>安装 wheel、断网导入验证"]
    Workspace --> Receipt["工具回执<br/>状态、路径、退出码"]
    Extensions --> Receipt
    Sandbox --> Receipt
    Receipt --> Engine
    Engine --> History["会话存储<br/>SQLite 原始历史与恢复检查点"]
    TS --> PreviewHistory["预览历史<br/>独立 JSON"]
```

`src/entrypoints/cli.tsx` 负责启动或桥接运行时，`src/ink/App.tsx` 负责终端界面。Python 的入口是 `mercury/cli/main.py`。查询编排在 `mercury/query/engine.py` 和 `mercury/query/loop.py`，权限调度在 `mercury/services/tools/orchestration.py`，任务沙盒在 `mercury/services/dependency_sandbox.py`。

## 查询、重试与收尾

```mermaid
flowchart TD
    Input["新任务或继续会话"] --> Context["组装当前任务、历史和工作区约定"]
    Context --> Model["请求模型"]
    Model --> Cut{"模型输出是否截断"}
    Cut -->|是| Retry["有界重试<br/>必要时缩小单次编辑"]
    Retry --> Context
    Cut -->|否| Type{"响应类型"}
    Type -->|工具请求| Validate["解析完整请求并校验参数"]
    Validate --> Permissions["检查模式、策略、范围和审批"]
    Permissions --> Evidence["执行或记录拒绝，保存工具回执"]
    Evidence --> Context
    Type -->|格式错误| Format["反馈协议错误，要求重发"]
    Format --> Context
    Type -->|最终答复| Done{"实现证据、待办和所需验证是否齐备"}
    Done -->|齐备或普通问答| Finish["返回答复"]
    Done -->|证据不足且可继续| Context
    Done -->|预算耗尽或确认阻塞| Stop["记录原因并返回结果"]
    UserStop["用户取消"] --> Stop
```

- 工具执行前写入检查点。恢复时对执行状态不明的操作先核对工作区。
- Git worktree 隔离改动。WSL 沙盒对依赖工具提供单独的文件系统视图，首次使用时创建空间，任务结束后回收。宿主机命令与文件写入仍受权限链约束。
- 工具名、结果和等待状态在界面中可见。流式草稿不会再次写入最终对话记录。

[对应开发日志](../development/2026-11-30.md)
