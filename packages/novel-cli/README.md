# novel-cli · Agent 终端与 MCP 接口

**`novel-cli`** 是 **暮冬念春 / novel-lab** 的独立 Agent 命令行与 MCP 产品包：

- 100% Python 标准库，零第三方依赖；
- 不依赖桌面界面，也不直接耦合 `novel_core` / `novel_desktop` 内部代码；
- 与桌面端共用同一份本地数据目录，Agent 写入的大纲、章节、资产在桌面端刷新立即可见。

---

## 1. 服务发现、认证与隔离

按以下优先级确定数据目录（读取 `service.json` 与持久 Agent 令牌）：

1. `--data-dir <path>`
2. `NOVEL_LAB_DATA_DIR`（主环境变量，推荐）
3. `XUAN_DATA_DIR`（历史兼容变量）
4. 平台默认目录（Windows 为 `%LOCALAPPDATA%\暮冬念春`，macOS 为 `~/Library/Application Support/暮冬念春`，Linux 为 `~/.local/share/暮冬念春`）

连接目标按 `--base-url` > `<data_dir>/service.json` 解析；认证令牌按 `--token` > `NOVEL_LAB_TOKEN` > `service.json` 的 `token` 字段自动携带。

---

## 2. 命令总览（26 条顶层命令）

所有命令默认输出统一 JSON 信封 `{ok, data, error, meta}`（其中 `meta` 包含 `command` 与 `elapsed_ms`，`error` 包含 `kind`、`message` 与可选 `hint`；退出码单独由进程返回），可用 `--human` / `--text` 切换可读文本，或 `--quiet` 仅凭退出码判断。

### 服务与自发现

- `novel health` / `novel status` / `novel overview` / `novel doctor`
- `novel capabilities`：输出机器可读的 CLI 命令列表、MCP 工具清单与当前服务连接状态
- `novel serve [--detach] [--port PORT] [--host HOST]`：拉起常驻 HTTP 服务并等待 `service.json` 就绪（`--detach` 就绪后立即返回）
- `novel stop [--force]`：优雅停止由 `novel serve` 启动的服务；当检测到 `managed_by == "desktop"` 时默认拒绝停止，需显式 `--force`
- `novel api METHOD PATH [--body JSON/@file/-] [--query k=v]`：通用 HTTP 逃生口

### 拆书流水线与资产

- `novel books` / `novel assets [--kind K] [--limit N]`
- `novel import PATH [--batch-size N]`
- `novel book BOOK_ID` / `novel results BOOK_ID`
- `novel analyze BOOK_ID [--mode offline|start|full] [--genre SLUG] [--model ID] [--wait]`
- `novel reports [REPORT_ID] [--generate BOOK_ID --genre SLUG]`
- `novel asset KIND ASSET_ID`

### 质检、去 AI 味、毒点与创作诊断

> 以下诊断命令均支持 `--text <正文>`、`--file <路径>`、`--stdin`（自动识别 UTF-8-SIG / UTF-16 / GB18030 / GBK）：

- `novel check [--file PATH | --book-dir DIR] [--qc --wait] [--voice REF] [--genre-pack REF]`
- `novel deslop [--file PATH] [--lang auto|zh|en]`
- `novel poison [--file PATH]`
- `novel constitution [--file PATH] [--rules @rules.json] [--characters-forbidden @chars.json]`
- `novel tension [--file PATH] [--benchmark classic|fast|slow] [--segments 10]`
- `novel words [--file PATH] [--mode auto|zh|en]`

### 多平台合规、神作精华库与写作项目协同

- `novel platform list`
- `novel platform {check|diagnose|format} PLATFORM_ID [--file PATH] [--title TITLE] [--chapter-no N]`
- `novel essence stats`
- `novel essence books [--genre G] [--platform P]` / `novel essence book BOOK_ID`
- `novel essence assets [--book-id ID] [--category C] [--genre G] [--platform P] [--query Q]`
- `novel essence adopt ASSET_ID --project PROJ [--target-kind outline|character|note]`
- `novel essence adopt-book BOOK_ID --project PROJ`
- `novel project list|create|rename|delete|chapters|read|write|delete-chapter|export`
  - 示例：`novel project export 我的小说 --format docx --out out.docx`（支持 `txt`/`md`/`docx`/`epub`/`shunn`）

---

## 3. MCP stdio 服务器（16 个工具）

启动零依赖 MCP 服务器供 Claude Code / Cursor / Codex / Cline 等外部 Agent 原生接入（自动匹配 JSONL 与 `Content-Length` 帧）：

```bash
novel mcp
# 未安装包时可直接在仓库根目录运行：
PYTHONPATH=packages/novel-cli/src python -m novel_cli mcp
```

客户端 `mcpServers` 示例配置：

```json
{
  "mcpServers": {
    "novel-lab": {
      "command": "novel",
      "args": ["mcp"]
    }
  }
}
```

暴露工具：`novel_health`、`novel_books_list`、`novel_import_book`、`novel_analyze_offline`、`novel_book_results`、`novel_assets_list`、`novel_essence_search`、`novel_quality_check`、`novel_deslop`、`novel_poison_check`、`novel_constitution_check`、`novel_platform_diagnose`、`novel_tension_analysis`、`novel_writing_projects`、`novel_writing_save_chapter`、`novel_api_request`。

---

## 4. 退出码

| 退出码 | 含义 | Agent 处理 |
|---|---|---|
| `0` | 成功 | 读取 `data` |
| `1` | 运行时失败（HTTP 4xx/5xx、业务错误等） | 读取 `error.message` / `hint` |
| `2` | 用法 / 参数错误 | 修正命令参数后重试 |
| `3` | 服务未启动或不可达 | 先 `novel serve` 或请用户打开桌面端 |

---

## 5. 安装与开发运行

```bash
# Editable 安装（暴露 novel 命令）
pip install -e packages/novel-cli

# 免安装直接运行
PYTHONPATH=packages/novel-cli/src python -m novel_cli capabilities
```
