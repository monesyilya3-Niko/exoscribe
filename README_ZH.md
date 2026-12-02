# Exoscribe · 暮冬念春

[English](README.md) ｜ **中文**

[![CI](https://github.com/monesyilya3-Niko/exoscribe/actions/workflows/ci.yml/badge.svg)](https://github.com/monesyilya3-Niko/exoscribe/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) ![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white) ![Zero Deps](https://img.shields.io/badge/backend-stdlib--only-success) ![MCP](https://img.shields.io/badge/MCP-31%20tools%20%7C%205%20resources%20%7C%203%20prompts-10B981)

**面向长篇叙事工程的计算叙事学与 Agent 原生基础设施。**
*长篇叙事领域的确定性文体学 Linter、Schema 校验原语资产库、交互式终端工作台与零依赖 MCP 运行时。*

市面上绝大多数 AI 写作工具都在做“抽卡式生成”：输入模糊提示词，寄望模型随机吐出流畅段落，结果数章之后便人设失焦、伏笔断裂、充斥同质化“AI 腔”。Exoscribe（暮冬念春）致力于用可验证的叙事工程终结抽卡式写作——为严肃文学、网络小说、影视剧本、舞台戏剧与互动叙事提供工业级的确定性轨道。

系统构建在 **100% Python 3.10+ 标准库零依赖后端**之上，由四大专业工程板块构成，共享同一本地数据目录（优先读取 `EXOSCRIBE_DATA_DIR` / `NOVEL_LAB_DATA_DIR` / `%LOCALAPPDATA%\暮冬念春`）：

1. **叙事解构与原语引擎（`import`, `analyze`, `takeover`, `reports`, `assets`, `essence`）** — 基于 10 套正式 JSON Schema（`schema/`）的五阶段分层解构管线，将长篇文本沉淀为体裁物理隔离的叙事原语资产库；支持 **API Key 优先 / 无 Key 时由 Agent 直接接管五遍分析** 双模式闭环。
2. **确定性文体学 Linter 与审计引擎（`check`, `deslop`, `poison`, `constitution`, `tension`, `words`）** — 纯算法驱动的中英双语 `deslop` 去 AI 腔审计、十大毒点扫描、设定宪法禁语审查、`tension` 张力曲线建模与 4 层 12 维质检，彻底消除大模型自评盲区。
3. **Agent 原生 MCP 协议层与 CLI 运行时（`mcp`, `mcp-config`, `shell`, `capabilities`, `models`, `serve`, `stop`, `api`）** — 纯标准库 JSON-RPC 2.0 `stdio` MCP 服务器（**31 个工具 + 5 个可读资源 + 3 个工作流提示词**，支持按需懒拉起服务与 EOF 退出自动回收）、**30 条按四大板块组织的自发现 CLI 命令**（`exoscribe` 与 `novel` 双命令完全等价）、交互式 REPL 工作台（`exoscribe shell`）、一键 客户端配置生成器（`mcp-config`）以及完整本地 HTTP REST/SSE 接口。
4. **本地优先创作与出版中枢（`project`, `platform`, 桌面端工作台）** — 预编译本地桌面工作台（`http://127.0.0.1:8000/`），支持节奏可视化、双栏精校、多平台过稿诊断（起点 / 番茄 / 晋江 / 知乎 / Royal Road / Amazon KDP / Webnovel）及纯标准库 OpenXML `.docx` / EPUB 3.0 / Shunn 出版级导出。所有手稿与资产永不离开本地设备。

## 30 秒 MCP 极速接入（Claude Desktop / Cursor / Codex / Antigravity）

安装零依赖 CLI 包一次（`uv pip install -e packages/novel-cli` 或 `pip install -e packages/novel-cli`，同时注册 `exoscribe` 与 `novel` 命令），可直接一键生成或自动写入客户端配置：

```bash
# 查看可复制的 MCP 配置，或直接合并写入 Cursor / Claude 配置
exoscribe mcp-config --human
exoscribe mcp-config --client cursor --write ~/.cursor/mcp.json
```

```json
{
  "mcpServers": {
    "exoscribe": {
      "command": "exoscribe",
      "args": ["mcp"]
    }
  }
}
```

未安装时也可在仓库根目录直接运行（`exoscribe mcp` 与 `novel mcp` 在未启动桌面端时会自动按需拉起本地后端，会话结束后自动清理自启进程）：

```bash
PYTHONPATH=packages/novel-cli/src python -m novel_cli mcp
```

> **核心理念宪章**：[CORE_PHILOSOPHY.md](CORE_PHILOSOPHY.md) ｜ [English](CORE_PHILOSOPHY_EN.md) · **Agent API**：[docs/AGENT_API.md](docs/AGENT_API.md) · **CLI 与 MCP 手册**：[packages/novel-cli/README.md](packages/novel-cli/README.md) · **数据契约**：[schema/](schema/) · **创作者指南**：[docs/USER_GUIDE.md](docs/USER_GUIDE.md)

| 亮色首页 | 暗色写作台 |
|---|---|
| ![亮色首页](docs/screenshots/home-light.png) | ![暗色写作台](docs/screenshots/writing-dark.png) |

---

## 下载安装 / Installation

从 [Releases](https://github.com/monesyilya3-Niko/exoscribe/releases) 下载：

| 产物 | 适合 | 用法 |
|---|---|---|
| `novel-lab-Setup-<version>-win64.exe` | 普通用户（GitHub Release） | 双击安装（免管理员，内置 Python 运行时），从开始菜单/桌面快捷方式启动 |
| 本地绿色版构建（`python build/build_portable.py`） | 便携场景（本地打包） | 本地生成 `build/dist/novel-lab-portable-v<version>/` 后双击 `Start.bat`，或在已装 Python 3.10+ 环境直接运行 `Start.bat` |

GitHub Release 的 Windows 安装包已**内置 Python 运行时**，无需手动安装依赖；完全本地运行，不上传任何数据。

> ⚠️ 安装包**未做代码签名**，Windows SmartScreen 会提示“未知发布者”，需手动点击“更多信息 → 仍要运行”。

---

## 功能总览 / Features

| 模块 | 能力 |
|---|---|
| **叙事解构引擎** Narratology | TXT 全本 → 分层采样 → 量化 → 五遍扫描（或 Agent 接管闭环）→ 归一化 → 结构化原语资产 |
| **原语资产矩阵** Primitives | 声线卡 / 笔法卡 / 结构观测 / 商业观测 / 题材包 / 蒸馏资产 / 题材文风卡 / 桥段库 / 20 部神作精华库 |
| **创作中枢** Authoring Studio | 创作者全景大盘（四大板块入口 / 速率 / 情绪波形 / 爽点雷达）+ 细纲原子重排 + 人物卡树 + 双栏审校 |
| **文体审计与去 AI 味** Stylometry QA | 多维度纯算法诊断（假大空修辞、直白情绪喊话、极端程度词、口癖词、「让」字句、同构排比、设定宪法与毒点避雷） |
| **出版级导出** Export | Word (`.docx`) 纯标准库 OpenXML 构建 + Markdown + 纯文本 + EPUB 3.0 + Shunn 投稿格式 |
| **质检台** Quality Control | 单章检查（12 维百分制）+ 全书质检（6 类）+ QC 四层十二维 |
| **题材隔离** Genre Isolation | 不同题材的资产与配置严格隔离，聚合与注入全链路校验 |
| **多平台适配** Platform Fit | 起点 / 番茄 / 晋江 / 知乎 / Royal Road / Amazon KDP / Webnovel 合规体检与排版 |

---

## 快速开始 / Quick Start

### 方式一：绿色版（需要本机已装 Python 3.10+）

```bash
git clone https://github.com/monesyilya3-Niko/exoscribe.git
cd exoscribe
./Start.bat        # 双击亦可；自动探测 python 并启动 GUI
```

启动后浏览器自动打开 `http://127.0.0.1:8000/`。

### 方式二：Agent CLI、交互终端与 MCP 服务（`packages/novel-cli`）

```bash
pip install -e packages/novel-cli         # 注册 `exoscribe` 与 `novel` 双命令
exoscribe shell                           # 启动交互式终端工作台（自动拉起与退出清理）
exoscribe capabilities                    # 输出按四大板块分组的 30 条 CLI 与 MCP 能力清单
exoscribe models presets                  # 查看内置外部模型预设
exoscribe analyze <book_id>               # 智能拆书（有 Key 用 API，无 Key 转 Agent 接管）
exoscribe deslop --file chapter1.txt      # 中英双语确定性去 AI 味诊断
exoscribe mcp                             # 启动零依赖 MCP stdio 服务器（31 工具 / 5 资源 / 3 提示词）
```

> 详细命令、全局参数（`--auto-serve` / `EXOSCRIBE_*`）与 MCP 配置见 [packages/novel-cli/README.md](packages/novel-cli/README.md)。

### 方式三：离线引擎 CLI

```bash
python novel.py 状态                                        # 查看项目状态
python novel.py 拆书 book.txt --genre campus-redemption     # 拆一本新书
python novel.py 注入 voice.json                             # 资产生成写作 prompt
python novel.py 检查 chapter.txt --voice voice.json         # 章节质量检查
```

完整引擎子命令见 `python novel.py --help`（共 24 个子命令）。

### 方式四：GUI 桌面工作台

```bash
python -m gui.launch
```

左侧工作台导航与首页四宫格入口完整对齐四大板块：总览 / 叙事解构 / 创作中枢 / 文体审计 / 原语资产 / 高级工作流 / Agent 与运行时（含「Agent 接入（终端版）」状态模式芯片与免安装 MCP 配置一键复制）/ 设置 / 管理后台 / 文档与帮助。

---

## 架构 / Architecture

```
人类桌面 / Web  Vite + React + MUI + ECharts（预构建产物已入库，用户免装 Node）
Agent CLI / MCP packages/novel-cli（`exoscribe` / `novel`：30 条命令 + MCP 31 工具 / 5 资源 / 3 提示词）
  │  HTTP REST + SSE（端点数与实测基线见 AGENTS.md §7，明细见 docs/AGENT_API.md）
后端服务        packages/novel-desktop + packages/novel-core（http.server + sqlite3，零第三方依赖）
  │  同进程 engine_adapter
核心引擎        scripts/ 纯标准库脚本（pipeline / qc / distill / write / report …）
```

**四条项目铁律**（违反即视为 bug，CI 自动守护）：

1. **题材隔离** —— 聚合题材包时 `source_books` 的 genre 必须全一致，不一致 `sys.exit(1)`
2. **万字报告硬校验** —— 拆书报告 + 笔法分析合计 ≥ 10000 字符，不足阻断交付
3. **纯标准库** —— `scripts/`、`gui/` 与 `packages/novel-*` 后端源码零第三方依赖
4. **语料高准入** —— 单本 ≥ 300,000 字、≥ 60 章、均章 1,500 ~ 4,000 字

---

## 开发 / Development

```bash
python run_tests.py                    # 全量测试（当前基线见 AGENTS.md §7）
git config core.hooksPath .githooks    # 启用提交前自动测试
ruff check .                           # 代码风格（CI 强制）
```

开发规范、架构约束与贡献流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。
项目规约（AI 协作者必读）见 [AGENTS.md](AGENTS.md)。

---

## 安全模型 / Security Model

本应用设计为**仅本机使用**：服务硬绑定 `127.0.0.1`，无公网暴露；设置对外地址时必须同时配置 `EXOSCRIBE_TOKEN` 或 `NOVEL_LAB_TOKEN`。可选认证与密钥隔离模型见 [SECURITY.md](SECURITY.md)。

---

## 许可证 / License

[MIT](LICENSE) ｜ 本仓库不包含任何受版权保护的范文语料，`corpus/` 仅存在于本地。

---

## English

See [README.md](README.md) for the full English documentation.
