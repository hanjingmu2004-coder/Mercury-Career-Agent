# Mercury Career Agent — v0.2

English-only career intelligence frontend. The product experience uses a pinned Canvas, reversible scroll-linked ASCII transitions, a procedural cratered Mercury surface, monochrome dithering and a bundled bitmap-style font. The workspace includes 15 navigable views with local browser persistence.

## 运行

```powershell
cd D:\005_programs\Mercury-Career-Agent
npm run dev
```

Open http://localhost:5173 or double-click `index.html` to preview without a server. If the port is occupied, set `$env:PORT=5182` before running `npm run dev`.

## 当前能力

- 岗位记录、投递状态、招聘链接
- 简历编辑、保存与文本导出
- 模拟面试题与回答记录
- 成长任务清单与进度总览
- 浏览器本地存储，不依赖外部服务

## 后续接口

Live AI model calls, automated job discovery, and AI interview scoring require backend integrations. The local assistant and feedback prompts are explicitly labeled. Place an appropriate Mercury surface image at `assets/mercury.jpg` to override the procedural texture. The original v0.1 interface is retained as `legacy.html`.
