# Mercury 工程设计图

本图对应 2026-11-30 本地开发版本。彩色终端采用 TypeScript 和 Ink，编码执行通过 Python 运行时，计划预览也可在 TypeScript 查询循环中独立运行。

## 组件与执行边界

![Mercury 组件与执行边界](mercury-components.png)

`src/entrypoints/cli.tsx` 负责启动或桥接运行时，`src/ink/App.tsx` 负责终端界面。Python 的入口是 `mercury/cli/main.py`。查询编排在 `mercury/query/engine.py` 和 `mercury/query/loop.py`，权限调度在 `mercury/services/tools/orchestration.py`，任务沙盒在 `mercury/services/dependency_sandbox.py`。

## 查询、重试与收尾

![Mercury 查询、重试与收尾流程](mercury-query-flow.png)

- 工具执行前写入检查点。恢复时对执行状态不明的操作先核对工作区。
- Git worktree 隔离改动。WSL 沙盒对依赖工具提供单独的文件系统视图，首次使用时创建空间，任务结束后回收。宿主机命令与文件写入仍受权限链约束。
- 工具名、结果和等待状态在界面中可见。流式草稿不会再次写入最终对话记录。

[对应开发日志](../development/2026-11-30.md)
