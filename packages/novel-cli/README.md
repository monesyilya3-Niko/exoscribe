# novel-cli · Exoscribe Agent 终端与 MCP 运行时

**`novel-cli`** 是 **Exoscribe（暮冬念春）** 的独立 Agent 命令行与 MCP 产品包，安装后同时提供完全等价的双命令入口 **`exoscribe`** 与 **`novel`**：

- 100% Python 标准库，零第三方依赖；
- 不依赖桌面界面，也不直接耦合 `novel_core` / `novel_desktop` 内部代码；
- 与桌面端共用同一份本地数据目录，Agent 写入的大纲、章节、资产在桌面端刷新立即可见。

---

## 1. 服务发现、认证与隔离

按以下优先级确定数据目录（读取 `service.json` 与持久 Agent 令牌）：

1. `--data-dir <path>`
2. `EXOSCRIBE_DATA_DIR`（新版主环境变量）
3. `NOVEL_LAB_DATA_DIR`（历史主变量，完全兼容）
4. `XUAN_DATA_DIR`（历史兼容变量）
5. 平台默认目录（Windows 为 `%LOCALAPPDATA%\暮冬念春`，macOS 为 `~/Library/Application Support/暮冬念春`，Linux 为 `~/.local/share/暮冬念春`）

连接目标按 `--base-url` > `<data_dir>/service.json` 解析；认证令牌按 `--token` > `EXOSCRIBE_TOKEN` > `NOVEL_LAB_TOKEN` > `service.json` 的 `token` 字段自动携带。
附加全局 `--auto-serve`（或设 `EXOSCRIBE_AUTO_SERVE=1` / `NOVEL_LAB_AUTO_SERVE=1`）时，若服务尚未运行会自动在后台拉起本地后端；`mcp` 与 `shell` 默认自动懒拉起并在退出时自动回收自启进程（可用 `--no-auto-serve` / `--keep-alive` 控制）。

---

## 2. 命令总览（30 条顶层命令，按四大专业板块分组）

所有命令默认输出统一 JSON 信封 `{ok, data, error, meta}`（其中 `meta` 包含 `command` 与 `elapsed_ms`，`error` 包含 `kind`、`message` 与可选 `hint`；退出码单独由进程返回），可用 `--human` / `--text` 切换可读文本，或 `--quiet` 仅凭退出码判断。

### 双模式智能执行策略（API Key 优先，无 Key 自动由 Agent 直接接管）

- **有可用 API Key（`any_model_ready == true`）**：`exoscribe analyze <book_id>`、`exoscribe project generate ...`（默认 `--mode auto`）及对应 MCP 工具自动调用配置的外部 LLM API 执行全自动拆书与改写循环，返回 `execution_mode: "api_key"`；若运行中遇到 401/402/403 或余额不足熔断，也会自动降级返还接管任务包。
- **无可用 API Key（`any_model_ready == false`）**：自动切换 `execution_mode: "agent_direct"`，不报“缺少 API Key”中断流程——直接完成离线采样与量化指标，并生成含上下文规范的 Prompt 任务包，由当前 Agent 亲自推理后通过 `exoscribe takeover submit` / `exoscribe project write` 写回共用数据库。

### 板块一 · 叙事解构与原语（`narratology`，10 条）

- `import PATH [--batch-size N]`：导入小说 TXT/MD 进入拆书流水线
- `books` / `book BOOK_ID`：列出书库或查询单书章节索引
- `analyze BOOK_ID [--mode auto|offline|start|full] [--genre SLUG] [--model ID] [--wait] [--include-prompt]`：双模式智能拆书
- `takeover status|get|submit|finish BOOK_ID ...`：无 API Key 时由 Agent 直接完成五遍拆书（拉取下一 Pass Prompt 包 → 提交 JSON → 纯离线组装资产卡与万字双报告）
- `results BOOK_ID`：读取书籍拆书组装资产与评分结果
- `reports [REPORT_ID] [--generate BOOK_ID --genre SLUG]`：列出/读取/生成万字拆书与笔法双报告
- `assets [--kind K] [--limit N]` / `asset KIND ASSET_ID`：检索与读取结构化原语资产卡
- `essence stats|books|book|assets|adopt|adopt-book ...`：检索 20 部传世神作精华库并一键反哺写作项目

### 板块二 · 确定性文体学审计（`qa`，6 条）

> 以下诊断命令均支持 `--text <正文>`、`--file <路径>`、`--stdin`（自动识别 UTF-8-SIG / UTF-16 / GB18030 / GBK）：

- `check [--file PATH | --book-dir DIR] [--qc --wait] [--voice REF] [--genre-pack REF]`：单章 12 维 / 全书 6 类 / 四层 12 维 QC 质检
- `deslop [--file PATH] [--lang auto|zh|en]`：中英双语去 AI 味纯算法诊断
- `poison [--file PATH]`：十大核心毒点避雷扫描
- `constitution [--file PATH] [--rules @rules.json] [--characters-forbidden @chars.json]`：小说设定宪法与角色声线禁语审查
- `tension [--file PATH] [--benchmark classic|fast|slow] [--segments 10]`：章节情绪张力波形分析与标杆对比
- `words [--file PATH] [--mode auto|zh|en]`：中英双语精确字词统计

### 板块三 · Agent 协议与运行时（`agent_runtime`，12 条）

- `mcp [--no-auto-serve] [--keep-alive]`：启动零依赖 MCP stdio 服务器（支持 tools / resources / prompts）
- `mcp-config [--client generic|claude|cursor|antigravity|windsurf|codex|claude-cli] [--name NAME] [--prefer-python] [--write PATH]`：一键生成并可选原子合并写入客户端 MCP 配置
- `shell [--no-auto-serve] [--keep-alive]`：启动交互式终端工作台 REPL（默认人类可读输出与自动服务回收）
- `capabilities`：输出按四大板块分类的机器可读 CLI 命令、MCP 工具/资源/提示词与实时连接状态
- `models [list|presets|add|delete|set-key|test]`：查看内置模型预设与 API Key 状态、基于 `--preset` 或 `--endpoint` + `--model-name` 增删外部模型、设置密钥与测通
- `serve [--detach] [--port PORT] [--host HOST]` / `stop [--force]`：启停常驻 HTTP 服务
- `health` / `status` / `overview` / `doctor`：探活、系统状态、总览与环境自检
- `api METHOD PATH [--body JSON/@file/-] [--query k=v]`：通用 HTTP 逃生口

### 板块四 · 创作协同与出版导出（`authoring`，2 条）

- `project list|create|rename|delete|chapters|read|write|delete-chapter|inject|generate|export`
  - 示例：`exoscribe project inject --voice voice:书名 --project 我的小说 --chapter-no 1`
  - 示例：`exoscribe project generate 我的小说 1 --voice voice:书名 --task "开篇冲突"`（有 Key 用 API，无 Key 转 Agent 直接撰稿）
  - 示例：`exoscribe project export 我的小说 --format docx --out out.docx`（支持 `txt`/`md`/`docx`/`epub`/`shunn`）
- `platform list|check|diagnose|format ...`：支持起点 / 番茄 / 晋江 / 知乎 / Royal Road / Amazon KDP / Webnovel 的合规体检与排版

---

## 3. MCP stdio 服务器（31 工具 / 5 资源 / 3 资源模板 / 3 提示词）

启动零依赖 MCP 服务器供 Claude Code / Cursor / Codex / Antigravity / Cline 等外部 Agent 原生接入（自动匹配 JSONL 与 `Content-Length` 帧；支持 `logging/setLevel` 与 `notifications/cancelled`）：

```bash
exoscribe mcp                              # 或 novel mcp
# 未安装包时可直接在仓库根目录运行：
PYTHONPATH=packages/novel-cli/src python -m novel_cli mcp
```

一键生成客户端配置（默认 `--name exoscribe`，可选 `--write <path>`）：

```bash
exoscribe mcp-config --human
exoscribe mcp-config --client codex --human
exoscribe mcp-config --client claude-cli --human
exoscribe mcp-config --client cursor --write ~/.cursor/mcp.json
```

### 暴露能力清单

- **31 个 Tools**：`novel_health`、`novel_books_list`、`novel_import_book`、`novel_analyze_offline`、`novel_book_results`、`novel_assets_list`、`novel_essence_search`、`novel_quality_check`、`novel_deslop`、`novel_poison_check`、`novel_constitution_check`、`novel_platform_diagnose`、`novel_tension_analysis`、`novel_writing_projects`、`novel_writing_save_chapter`、`novel_api_request`、`novel_models_status`、`novel_analyze`、`novel_takeover_get`、`novel_takeover_submit`、`novel_reports_generate`、`novel_writing_inject`、`novel_writing_generate`、`novel_takeover_status`、`novel_writing_chapters`、`novel_writing_read_chapter`、`novel_writing_export`、`novel_words_count`、`novel_book_info`、`novel_asset_get`、`novel_writing_create_project`。
- **5 个 Resources（`resources/list` / `resources/read`）**：`novel://status`、`novel://models`、`novel://books`、`novel://projects`、`novel://capabilities`（支持离线读取）。
- **3 个 Resource Templates（`resources/templates/list` / `resources/read`）**：`novel://book/{book_id}`、`novel://project/{project}/chapters`、`novel://asset/{kind}/{asset_id}`。
- **3 个 Prompts（`prompts/list` / `prompts/get`）**：`dissect_book`、`write_chapter`、`polish_chapter`。

---

## 4. 退出码

| 退出码 | 含义 | Agent 处理 |
|---|---|---|
| `0` | 成功 | 读取 `data` |
| `1` | 运行时失败（HTTP 4xx/5xx、业务错误等） | 读取 `error.message` / `hint` |
| `2` | 用法 / 参数错误 | 修正命令参数后重试 |
| `3` | 服务未启动或不可达 | 使用 `--auto-serve`、执行 `exoscribe serve` 或开启桌面端 |

---

## 5. 安装与开发运行

```bash
# Editable 安装（同时注册 exoscribe 与 novel 命令）
uv pip install -e packages/novel-cli
# 或
pip install -e packages/novel-cli

# 免安装直接运行
PYTHONPATH=packages/novel-cli/src python -m novel_cli capabilities
```
