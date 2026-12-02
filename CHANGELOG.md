# Changelog

本文件记录面向用户的显著变更。版本发布由 `.github/workflows/release.yml` 驱动：推送 `v*` tag 即从 Conventional Commits 自动生成发布说明。

## [1.4.0] - 2026-12-01（双产品协同升级：Agent CLI / MCP + 桌面端体验强化）

本版在三包单仓架构（`novel-core` / `novel-desktop` / `novel-cli`）基础上，全面打通 **Agent 版终端/MCP 接口** 与 **人类桌面/Web 工作台** 的全业务闭环与生命周期协同。

### Added — Agent 版（`novel-cli`）全业务命令面与零依赖 MCP 服务

- **全业务 CLI 命令扩展（9 → 26 条顶层命令）**：
  - `capabilities`：机器可读自发现清单，一次返回全部 CLI 命令与 MCP 工具目录及当前服务连接状态。
  - 拆书流水线：`import`、`book`、`analyze`（支持 `offline`/`start`/`full` 与 `--wait`）、`results`、`reports`（支持列举/读取/`--generate`）、`asset`。
  - 质检与创作诊断：`check`（单章/全书/四层十二维 `--qc --wait`）、`deslop`、`poison`、`constitution`、`tension`、`words`（均支持 `--text` / `--file` / `--stdin` 及 UTF-16/UTF-8-BOM/GB18030/GBK 自动解码）。
  - 多平台与精华库：`platform`（`list`/`check`/`diagnose`/`format`）、`essence`（`stats`/`books`/`book`/`assets`/`adopt`/`adopt-book`）。
  - 写作项目协同：`project`（`list`/`create`/`rename`/`delete`/`chapters`/`read`/`write`/`delete-chapter`/`export`），其中 `export --out` 支持将 `txt`、`md`、`shunn` 及 Base64 编码的 `docx`、`epub` 直接落盘为目标文件。
  - `api --body` 支持内联 JSON、`@file.json` 与 `-`（stdin）。
- **零依赖 MCP stdio 服务器（`novel mcp` / `python -m novel_cli mcp`）**：
  - 100% Python 标准库 JSON-RPC 2.0 实现，自动适配换行 JSON（JSONL）与 `Content-Length` 帧。
  - 暴露 16 个开箱即用 MCP 工具（`novel_health`、`novel_books_list`、`novel_import_book`、`novel_analyze_offline`、`novel_book_results`、`novel_assets_list`、`novel_essence_search`、`novel_quality_check`、`novel_deslop`、`novel_poison_check`、`novel_constitution_check`、`novel_platform_diagnose`、`novel_tension_analysis`、`novel_writing_projects`、`novel_writing_save_chapter`、`novel_api_request`）。

### Changed — 桌面端 Agent 接入协同与创作室交互优化

- **`/api/system/agent-info` 与系统工作台 UI 升级**：新增精确 `auth_mode`（`env_token` / `desktop_auto` / `none`）、`managed_by`、`service_written`、`agent_version`（动态读取 `novel_core.__version__`）、`capabilities` 与 `mcp` 快捷命令，以及一键复制的 MCP `mcpServers` JSON 配置卡片与中英文翻译。
- **创作室重命名选区修复**：`WritingWorkbench` 在重命名作品后同步传入新项目 ID 至 `loadProjects`，消除 MUI `<Select>` 瞬态越界警告；`WritingWorkbench.test.tsx` 同步覆盖动态列表返回。
- **数据目录与隔离机制收口**：统一以 `NOVEL_LAB_DATA_DIR` > `XUAN_DATA_DIR` 为数据根目录，将 `novel_core.config.agent_token_file()` 改为动态解析函数，消除导入期路径快照泄漏；`scripts/llm_client.py` 同步跟随。

### Fixed — 服务生命周期、跨平台信号与 CI 门禁

- **服务生命周期加固**：`novel serve` 透传 `NOVEL_LAB_HOST` 与 `NOVEL_LAB_MANAGED_BY=novel-cli`、优先运行清理并完整采纳子进程写出的 `service.json` 与自动签发令牌（输出仍对密钥脱敏）；`novel stop` 保护桌面端进程（`managed_by == "desktop"` 须显式 `--force`）并在 Windows 使用凭据校验停机信号文件 / POSIX `SIGTERM` 优雅退场；`novel_desktop.server` 与 `launch` 安装幂等关闭与信号处理。
- **CI 门禁全绿修复**：补全 `pyproject.toml` Ruff 一方包与 `src` 根配置、重构 `SystemWorkbench` Hook 调用消除 ESLint `rules-of-hooks` 报错、将 `devtools/ui_smoke.py` 版本号剥离正则通用化（替代硬编码版本号）。

## [1.3.1] - 2026-11-25（真实模型链路修复）

本版的核心是**用真实模型网关做端到端实测**，修掉九个「自动化测试全绿、真实链路却不可用」的缺陷。1.3.0 的整修内容随本版一并发布（此前未发版）。

### Fixed — 用户路径实测（2026-11-25 第二轮）

> 用真实网关把「导入 → 拆书 → 写作 → 质检 → 导出 → 投稿」整条用户路径跑了一遍后修掉的缺陷。

- **写作任务整体失败（max_tokens 写死）**：`writing_service` 硬编码 `max_tokens=6000`。推理型模型把预算全烧在 thinking 上、正文一个字都不留 → 返回空正文 → 写作任务直接 `error`。实测同一任务修复前 `status=error`，修复后 `status=done`（一致性 92.4）。现在按目标字数推算输出预算（≥8192），并由 `llm_client` 再按上下文窗口收紧。
- **未拆的书会显示别人的分析结果**：`_load_assembled_card` 为了兼容 CLI 命名空间，会回退到「裸书名」资产。用户导入一本恰好与内置精选库同名的稿子（实测《暮冬念春》）且尚未拆书时，结果页与「生成报告」都显示 18K 字成品分析——数据看着像真的，实际来自另一部作品。现在只有 `corpus/raw/<书名>` 或 `corpus/sampled/<书名>` 有本书专属产物时才允许回退；否则返回空并明确报「未分析」。
- **生成正文带自写标题**：写作 prompt 只说「请写第 N 章」，模型普遍把 `## 第二章` 当首行写出，落盘的章节正文开头带标题，与外部章号重复。现在落盘前剥掉首行的章节标题（正文里同样形式的引用不动）。
- **`/api/platform/format` 静默丢正文**：同组的 `/check`、`/diagnose` 用 `chapter_text`，只有 `/format` 用 `content`。调用方按文档习惯传 `chapter_text` 时正文被丢弃，返回 200 与只有标题的空壳稿。现在两种字段名都接受，正文为空时明确 400。
- **写作失败后状态卡在「生成中」**：任务 `status=error` 时 `message` 仍是上一次的「第N稿生成中」，界面永远等不到结果。现在一并更新为「生成失败」。
- **导入书名是文件名**：整本合集文件名像 `全书合集_完整精修版_v6_20261023.txt`，导入后书名、资产、报告与导出文件名全是这串字符。现在从正文首行的《书名》或「短标题 + 作者：」推断，推断不出才回落到文件名（实测该合集正确识别为《暮冬念春》）。
- **章节标题保留 Markdown 标记与全角空格**：`# 第001章　暮冬未尽时` 被原样存进章节列表与导出稿。现在规范化掉 `#` 前缀与 U+3000。

### Fixed — 真实模型链路（2026-11-25 实测）
- **推理模型经 Anthropic 协议整体不可用**：网关返回 `[thinking, text]` 双块时，`_call_anthropic` 要求每个块都有 `text` 键，一律抛「响应格式异常」。实测 `deepseek-4.1-flash` / `glm-5.3-flash` 两个模型全部不可调用。现在只取 `text` 块、跳过 `thinking`/`redacted_thinking`/`tool_use`；全是思考块时报「返回空正文」并给出思考字符数，而不是含糊的格式错误。
- **拆书资产永远无法入库**：`assemble.py` 的 CLI 路径组装后会用 `_clean_verbatim` 清洗模型照抄的原文台词，但 `pipeline.py` 这条路径从没调用它。模型把原文对白当「声线证据」抄进 `refusal_pattern`/`anger_pattern`，`compliance` 判「连续 12 字匹配原文」REJECT，关键资产被整批阻塞。实测 6 章示例书 voice-card 5 处硬错误 → 清洗后 0。现在 voice-card / structure-obs / commercial-obs / craft-card 四类资产在合规扫描前统一清洗。
- **Markdown 合集被切成 1 章**：用户用 Markdown 整理的整本合集，章节标题写作 `# 第134章 油热那一声`，`sampler` 的章节正则从行首要求直接是「第」，一本 137 章的书整本只切出 1 章，拆书、采样、报告全部失真。现在放行 Markdown 标题标记（`#`~`######`）；目录里的 `· 第001章…` 索引行仍不当作正文标题。实测该合集 137 章全部正确切出。
- **笔法报告深度段永远为空**：`docs/internal/RULES.md` 要求 pass5 每条技法产出 `deep_analysis` 七段（读者心理机制/执行步骤/适用场景/使用边界/强度控制/组合套路/迁移清单），但 `prompts/pass5_craft.md` 的输出结构里从未声明这些字段，模型自然不产出——实测每次拆书都报「深度分析缺段 28/28」，万字笔法报告的主要篇幅来源因此缺失。现在提示词声明七段并给出字数要求，pipeline 增加覆盖率门禁（全部技法都缺时重试并追加针对性提示）。

### Fixed — 数据安全与分析状态
- **章节编辑器安全读取**：编辑器销毁、状态缺失或 `getText()` 异常时不再把正文误判为空串，避免竞态下清空作者内容。
- **拆书产物隔离**：新分析归档旧整书产物；续传按批次与逐 Pass 状态只补缺失/失败项；Pass 5 失败保留 Pass 1–4 并将整书标记为 `partial`，不再复用旧笔法卡或孤儿产物。
- **中文 QC 报告读取**：报告列表与读取端统一文件名校验，中文 Markdown/JSON 报告可正常预览，路径穿越与 Windows ADS 名称继续拒绝。
- **报告 KPI 合并去重**：概览与资产列表统一按数据库/磁盘报告 stem 求并集，部分重叠时不再少算。
- **新分析批次快照**：前端按后端权威 `chapter_states` 完整替换旧状态，空快照也会清空上一轮成功徽标，暂停与进度不再显示互相矛盾。
- **写作取消竞态**：LLM 响应返回后立即丢弃已取消任务的稿子，取消与最终落盘通过双锁原子决裁，不再出现“已取消但仍覆盖章节”。
- **圣母资敌上下文识别**：毒点检测补充灭门仇敌却无条件原谅、把救命情报送给敌人等自然表达，避免仅凭宽恕或盟友互动误报。

### Fixed — 模型、质检与移动端体验
- **模型编辑与连通性测试**：编辑框可显示并显式清空 `context_window` / `api_key_env`；前端测试超时覆盖后端最长 3600 秒调用窗口。
- **QC 截断提示**：综合质检按后端真实总数与响应上限展示问题及动态截断说明，不再写死 50 条。
- **移动端分析页与写作台**：375px 视口下分析页签恢复有效宽度，Studio 三栏改为纵向滚动堆叠，桌面布局保持不变。
- **写作台空项目加载**：先读取章节索引，确认章节缺失时跳过详情请求；索引读取失败仍回退详情校验，避免空项目首屏 404 与误覆盖服务端正文。
- **帮助术语搜索与 E2E 稳定性**：中文界面可搜索英文术语、英文定义与拼音；新手引导不再阻塞冒烟测试，简洁模式资产库入口先展开「更多工具」。
- **32K 模型输出预算**：按实际 Prompt 与上下文窗口自动收紧 `max_tokens`，为响应预留空间，不再因输出上限独占窗口而直接拒绝请求。
- **隔离 E2E 数据与密钥防污染**：同步始终排除仓库密钥文件，服务启动前强制导出 `XUAN_DATA_DIR`，沙箱仅注册不可外连的 dummy 模型与空密钥库；自动选择可运行的 Python 3.11+，并修复 Windows 别名失效及服务启动残片导致的 E2E 卡住。
- **管理后台删除保护**：运行中、分析中与暂停中的书籍统一禁止删除；暂停任务仍可能持有后台线程，前端禁用与后端 409 同时生效。
- **精华书籍通知去重**：大纲导出、节拍导出与整本反哺只发送一条通知，不再由组件与父工作台重复弹出相同 Snackbar。
- **窄屏页签与可访问名称**：精华、质检、高级、系统与平台工作台页签支持横向滚动；滚动、删除与资产类型筛选控件补齐可访问名称。
- **下拉框术语提示**：声线卡等选择控件的术语浮层不再拦截展开后的菜单选项，普通术语提示仍保留点击进入帮助的能力。
- **本地免密模型调用**：模型就绪判断与实际请求统一允许精确回环地址免密调用，支持 IPv4、IPv6 与 localhost；带 `localhost` 字样的外部域名不再被误判为本地服务。

### Verification
- 后端：2803 项通过，7 skipped；`ruff check .` 通过。
- 前端：441 项通过（73 套件）；ESLint、TypeScript 与 Vite 生产构建通过。
- 真实链路：网关 `deepseek-4.1-flash` / `glm-5.3-flash` 经项目自带 `_call_anthropic` 与 `model_test` 实测连通；137 章 Markdown 合集实测正确切分为 137 章；pass5 实测 19 条技法 `deep_analysis` 全齐（修复前 28/28 全缺）。
- 6 章示例书 `pipeline.py` 端到端跑通 pass1–5，四类资产清洗后 0 硬错误并成功入库。
- 浏览器：含写作项目夹具的隔离服务 Playwright 22 项通过、3 项空库跳过；无写作夹具的标准副本 17 项通过、8 项按前置条件跳过；空库 onboarding 3 项全部通过；写作取消竞态及管理后台/精华工坊巡检通过。

## [1.3.0] - 2026-11-23（企业级可用性整修：去伪数据、补缺口、修崩溃）

本版针对真实使用反馈「按钮按不了、流程复杂、资产糊弄或缺失」做全量体检与修复：新增 1 个 API 端点（140 → 141），全量测试 2723 → 2727，前端 418 项全绿。

### Fixed — 崩溃与数据丢失（P0）
- **写作台 Tiptap 空指针崩溃**：`ChapterEditor` 在编辑器 destroy 竞态下调用 `getText()` 会抛 `Cannot read properties of null (reading 'nodes')`；所有读取改走安全封装并增加 `isDestroyed/state` 守卫。
- **错误边界一崩全崩**：`App.tsx` 的 `ErrorBoundary` 按 workbench 设 key，任一工作台崩溃不再锁死后续导航；错误页新增「刷新页面」出口。
- **章节加载失败会把真稿显示成空白**：只有 404 才清空正文；网络/服务错误保留内容、禁止保存并提示重试；用户加载期间输入的内容不再被服务器响应覆盖。
- **精选库幽灵书**：`curated://` 纲要模板不再写入 `books` 表，启动时清理历史幽灵行；分析页「已导入书目」只列真实导入书。
- **报告 KPI/资产库报告分类为 0**：DB 未同步时按磁盘 `reports/*.md` 合并展示，不再让 12 份真实报告“消失”。
- **Admin 401 无限循环**：`/admin/me` 探测不再触发“会话失效”回调；未登录打开管理后台只发 1 次请求并显示登录表单。
- **模型添加/保存失败提示被弹窗遮住**：错误 Alert 进入弹窗内部；原密码错误不再被当作会话吊销而强制登出。

### Fixed — 虚假通过 / 误导性数据
- **全书质检把 `{error}` 当成功**：空目录/无章节文件改为红色加载失败，不再显示 `PASS + 共 0 个问题`；被跳过的检查会列出并标注「N 项未执行」。
- **QC 综合未评估维度仍按 100 分计入总分**：界面显式列出未评估维度与原因。
- **去 AI 味面板**：有 issues 时不再显示「文风非常自然」；AI 分数按后端 0–100 显示（原按 /10 误标红）。
- **精选库《暮冬念春》元数据与实测资产冲突**：字数/均章/平台改为实测值（328,658 字、157 章、番茄），并标注「纲要模板·无全文」。
- **三个题材包伪造来源书**（短剧爽文/苟道长生/规则怪谈）：移除虚构书名与「千万级爆款」等市场断言，明确标注“暂无合规语料样本”。
- **导出大纲/节拍**：curated 模板的参考数字与逐章骨架增加“非实测”声明。

### Added / Changed — 资产与流程补缺口
- **GUI 补齐 Pass 5 笔法拆解**：一键分析现在生成笔法卡与笔法分析报告；pass5 失败按尽力而为处理，不影响 pass1-4 已产出的资产。
- **QC 历史报告可查看**：新增 `GET /api/quality/reports/{name}` 与报告预览弹窗。
- **分析页去重**：左侧栏不再重复渲染整套导入面板/书目/示例；一键分析启动后进入进度页而非空白结果页。
- **新手/管理入口**：首启引导与简洁模式改按“是否导入过书”判断（内置资产不再让新手永远进进阶模式）；管理后台入口始终可见。
- **模型路由可见**：模型管理页展示 default/cheap/strong 绑定与任务路由；预设补充 context_window / api_key_env 字段。
- **资产库**：书籍行显示书名与真实体积（不再显示内部 book_id 与 0.0 KB）；语料详情按 books 表 source_path 解析，正常导入书可预览。
- **资产编辑**：下拉上限 100→500 并剔除报告/语料虚拟行；切页签保持面板挂载，未保存 JSON 用 sessionStorage 恢复。
- **写作台**：移除硬编码演示正文；无工程时不再渲染可编辑正文（避免无提示丢失）；伏笔暗线按精华库书籍查询并可切换归属；导出/新建等弹窗内联错误。
- **导入示例语料**：不再用“铁律二未通过”红错迎接新手，改为明确说明“示例仅体验流程，不生成正式万字报告”。

## [1.2.2] - 2026-11-18（企业级全维深度硬化与无模型接管工作台闭环）

本版聚焦第二轮全栈深度审计揭示的核心引擎、前端交互与后端持久化缺陷，新增 **3 个 REST API 端点**（137 → 140），新增 **42 项全栈深度回归测试**（2681 → 2723）。

### Added — Web-AI 离线接管工作台与极速拆书报告生成

- **全流程 Web-AI 接管工作台（`ProgressPanel.tsx`）**：在无外部 API Key 或欠费环境下，拆书流水线提供可视化接管面板：
  - 步骤一：Pass 选择器（Pass 1 结构大纲 ~ Pass 5 笔法深度），实时展示各 Pass 的入库标记；
  - 步骤二：一键复制结构化 Prompt 与对应切片（`GET /api/analyze/takeover/<book_id>?pass_id=passN`），支持系统剪贴板与弹窗预览兜底；
  - 步骤三：粘贴任意网页版大模型（ChatGPT / Claude / DeepSeek 等）生成的 JSON 结果并一键校验保存（`POST /api/analyze/takeover/<book_id>`）；
  - 步骤四：一键触发离线 4D 资产全量组装与万字长篇拆书双报告生成（`POST /api/book/<book_id>/reports`），自动刷新概览与拆书成果。

### Fixed — 核心引擎与算法深度硬化

- **中文大写章节号完整支持**：`scripts/chapter_loader.py` 与 `scripts/assemble.py` 引入 `_parse_cn_int` 算法，支持 `零〇一二两三四五六七八九十百千万` 等汉字数词解析与连字符章号；自动排除番外/楔子/序章/设定/大纲等非正文章节；导出 `is_chapter_filename` 与 `read_text_file`。
- **笔法卡深度解构数据保护**：`scripts/assemble.py` 修复组装时丢失 `deep_analysis` 7 维深度分析对象的缺陷，移除 200 字符硬截断；全面接入 `clean_verbatim` 原文引用脱敏。
- **人物角色枚举归一化**：`scripts/normalize.py` 增加 `男主`/`男主角` → `主角`、`女主角` → `女主`、`男配`/`女配` → `配角` 的归一化映射，消除 Pass 2 角色卡校验因枚举漂移导致的校验失败。
- **原文引用清洗与英文缩写误伤修复**：`scripts/clean_verbatim.py` 与 `scripts/compliance.py` 修复英文缩写与所有格（如 `don't`, `can't`）被当作单引号错误截断的隐患；修复 12 字符滑窗边界与长引用清理。
- **单句段与 POV 人称一致性算法修正**：`scripts/consistency.py` 严格限定单句段判定条件（长度 <= 25 且标点 <= 1 且非标题）；第一人称检测自动剥离对话内容，防止人物台词中的“我”导致第三人称作品误报为第一人称；CJK 首两字兜底安全防护。
- **长文本连续性追踪事务安全**：`scripts/state_tracker.py` 修复伏笔与时间线 upsert 时覆写导致其他元数据丢失的缺陷；剔除冗余 action 标记；增加类型防御与原子写盘。
- **单章质检算法精细化**：`scripts/chapter_check.py` 限制对白占比连续衰减上限；章末钩子支持可选配对引号与中英文标点去重；增加 `「『` 直角引号开篇支持；`[他她]` 人称代词旁白与模板句式对称匹配；打分低于 50% 自动记录 issues。
- **密钥安全存储原子写与备份**：`scripts/secret_store.py` 消除读取阶段静默创建目录行为；增加损坏密文 `.corrupt.bak` 自动备份机制与原子写替换。

### Fixed — Web 前端体验与竞态防线

- **章节编辑器空行爆炸根除（2^N `\n`）**：`ChapterEditor.tsx` 为 `editor.getText()` 明确指定 `{ blockSeparator: '\n' }` 并以 `emitUpdate: false` 阻止二次循环更新，消除每次保存/切换编辑器空行翻倍的严重缺陷。
- **写作台草稿覆盖与无损切换**：`WritingWorkbench.tsx` 消除跨章节切换时旧章节内容残留自动保存覆盖新章节的竞态；增加 `serverContentRef` 追踪与离开页面确认提示；只读项目安全过滤与保存防重点击。
- **高级资产编辑防覆盖防线**：`AdvancedWorkbench.tsx` 分离下拉选中项与已加载资产，增加未保存退出确认与 `Ctrl+S` / `Cmd+S` 快捷键。
- **SSE 状态连通与超时治理**：`api/client.ts` 对瞬时失败任务正常分发连接事件，防止无限 loading；`AppContext.tsx` 过滤跨书籍串扰事件与任务范围事件。
- **UI 对比度与双语补齐**：全面修复暗色模式下 `TropePanel`、`HelpWorkbench`、`InlineGuide`、`InspirationWorkbench` 的文本对比度；补齐 17 处中英双语词条。

### Fixed — 后端隔离、事务与数据持久化

- **测试隔离与配置防污染**：`tests/_isolation.py` 统一接管并重置 `XUAN_DATA_DIR`；消除 `gui/config.py` 导入时直接触发目录迁移的副作用；日志服务动态跟随临时目录。
- **报告数据双源聚合持久化**：`gui/migrate.py` 实现 `sync_report()` 同步 SQLite `reports` 表，`list_reports()` 智能聚合磁盘与数据库双真相源；`services._run_analysis` 支持通过状态驱动直接落盘报告。
- **章节标题持久化**：`gui/writing_service.py` 与 `gui/writing_extra.py` 补齐 `title` 字段落盘与读取。
- **SQLite 事务死锁防范与连接池清理**：`gui/db.py` 开启 `BEGIN IMMEDIATE` 并支持保存点嵌套；跨线程连接池上限防护，自动回收死亡线程连接。
- **输入校验与去 AI 味算法优化**：修复 `name_generator`、大纲/人物卡/便签 CRUD、精华分析等 6 处可能产生 500 的脏输入漏洞，优雅返回 400；去 AI 味服务优化长文本扫描光标与误报模式。

## [1.2.1] - 2026-11-17（跨平台干净环境契约对齐）

### Fixed

- **无用户 `models.json` 的干净 Linux/CI 环境兼容性修复**：`scripts/write.py` 将 `--max-attempts` 边界校验前置至所有运行分支之前；`scripts/llm_client.py` 明确分离 `any_model_configured()`（配置表存在性契约，保障 CLI 与测试桩路由）与 `any_model_ready()`（排除未填密钥仓库模板的真实可用性探针），使 Ubuntu Python 3.11/3.12/3.13 与 Windows 全矩阵门禁一致通过。

## [1.2.0] - 2026-11-17（企业级全栈升级与无外部模型闭环）

本版聚焦「外部 LLM API Key 失效 / 402 欠费 / 纯离线场景下的全链路可用性」与「企业级安全、数据一致性及工程门禁升级」，新增 **3 个 REST API 端点**（134 → 137）、**1 项数据库迁移**（`0005_essence_chain_reveal`）及 **31 项后端回归测试**（2650 → 2681）。

### Added — 无外部模型闭环与 AI 接管工作流

- **纯离线拆书分析闭环（`POST /api/analyze/offline`）**：在未配置模型或 API Key 失效时，支持一键执行离线分层采样、客观量化指标测算（对话占比、句长分布、体感词密度等）并生成可直接投喂给任意对话型 AI 的《AI接管任务.md》与切片包。
- **LLM 401/402/403 智能熔断与降级兜底**：`scripts/llm_client.py` 与 `gui/services.py` 识别鉴权失败、余额不足（HTTP 402）与占位符模板配置，立即停止无意义重试并触发离线切片与接管指南生成；写作台 `_run_generate` 在模型失败时自动保留组装好的结构化 Prompt 与创作指南，支持前端一键复制接管。
- **创作室章节持久化与跨面板联动**：新增 `GET /api/writing/projects/<project>/chapters` 与 `GET /api/writing/projects/<project>/chapters/<chapter_no>`，沉浸创作室支持章节列表读取、落盘保存与一键复制组装 Prompt；资产注入（`inject`）改为声线卡可选并自动融合项目大纲与人物设定；质检台新增项目与章节快捷选择器。
- **模型连通性深度探针（`any_model_ready`）**：区分「仅配置条目」与「真正持有有效凭证可调用」，首页仪表盘、模型管理器与首启向导实时联动刷新状态。

### Fixed & Security — 企业级安全与数据一致性加固

- **安装包版权语料泄漏根除（P0）**：修复 `desktop/sync_backend.py` 将本地 `corpus/` 原文打包进安装目录的隐患；补齐 `synonyms.json` 同步；修复 `build/build_portable.py` 与 `build/installer.iss` 启动入口统一走 `gui\launch.py`。
- **Electron 桌面端与本地 HTTP 安全防线**：`desktop/main.js` 增加 `http:`/`https:` 外链协议白名单、多显示器脱屏坐标自愈与启动超时清理；`gui/server.py` 注入安全响应头（`X-Content-Type-Options` / `X-Frame-Options` / `Referrer-Policy`），并在全量 `/api/*` 请求（含 `GET` 与 `OPTIONS`）实施 Loopback `Host` DNS Rebinding 防护与跨源 `Origin` 拦截；`scripts/llm_client.py` 脱敏代理 URL 凭据日志。
- **引擎铁律与检测精度强化**：`scripts/report.py` 补齐英文报告 5,000 词铁律二门禁；`scripts/distill.py` 锚定运行时 `ASSETS_ROOT` 并阻断空提取伪装成功；`scripts/setting_check.py` 修复多分隔符禁用词切分与常见双字词误报；`scripts/retrieve.py` 增加资产文件签名缓存失效机制。
- **状态与数据库一致性**：迁移 `0005` 为 `essence_chains` 补齐 `reveal_chapter` 持久化列并支持幂等迁移；修复 `advanced_service` Windows 盘符冒号路径穿越、删除资产残留 SQLite 索引、外部目录质检临时副本残留及管理员删书锁泄漏问题。
- **前端体验打磨**：修复浅色主题顶栏图标白底白字不可见、暗色模式编辑器配色、拆书工作台原文阅读与资产结果面板挂载、分析控制栏暂停/续跑/重试/离线分析全按钮闭环及全量中英双语词条对齐。

## [1.1.0] - 2026-11-11（稳定性大修：116 项修复）

本版是把 1.0.0 之后累积的 **116 个提交**（90 fix / 8 feat）正式收进版本号。
1.0.0 的安装包构建于 2026-11-02，不含下列任何修复。

### Fixed — 数据正确性

- **整书资产卡从未生成过**：`_assemble_after_analysis` 的 manifest 缺 `selected_indices`，
  导致 `sample_chapters: []` → 校验必失败 → 静默跳过落盘。GUI 显示「分析完成」但资产全空。
- **`normalize_pass3` 编造数据**：按 prompt 规范输出的 `chapter_opening_patterns` 被丢弃，
  落进「从 pov 推导」的兜底分支凭空造数。磁盘上 7 张 voice-card 有 5 张开篇模式完全相同。
  同批修复 `body_reaction_vocabulary` 恒为空、`subtext_level` 硬编码、`narration.paragraph` 硬编码。
- **前端 `deepToCamel` 把 11 处 snake_case 读取点打成 `undefined`**：最严重的是资产编辑器
  会把一张 0 校验错误的 voice-card 改废成 9 个硬错误，而界面仍提示「保存成功」。
- **`load_state` 无锁读覆盖并发写**：Windows 上写 200 次只剩 130 次。
- **`pause` / `retry_failed` 非原子写**：8×20 并发丢 140/160。
- **5 种导出格式静默丢章却报满数**；**投稿导出章号错乱**（`第10章` 编成「第1章」）；
  **章号取文件名第一个数字**（`番外1` 与 `第1章` 撞号导致整本质检失败）。
- **模型以 `status/message` 形态拒答被当成功**：生产库 4 份 pass2 文件受影响。

### Fixed — 进程与并发

- **进程级段错误（exit 139）**：`gui/db.py::get_conn()` 在库路径变化时跨线程关闭连接，
  包括别的线程正在执行语句的那条。SQLite C 库中是未定义行为。
  现按 tid 记录绑定路径，只丢弃本线程的连接。
- **SSE / JSON 编码无兜底**：事件含代理字符时连接静默断开，前端进度突然不动。

### Fixed — 编码与路径

- **正文解码链**：UTF-16(BOM) → UTF-8(BOM) → GB18030 → GBK，此前只认 UTF-8/GBK。
- **记事本另存的 UTF-8 资产卡在 GUI 里报「损坏」**；**孤立代理字符导致落盘 500、
  docx/epub 产出非法 XML**；**读正文不统一换行，投稿稿每行末尾留着 `\r`**。
- **CLI 只认 `.txt`**，GUI 能导入的 `.md` 书在命令行里「不存在」。

### Fixed — 契约与界面

- 资产类型筛选用后端不认的 kind（选中即 400）；「快速预设」整块不渲染（后端 dict / 前端当数组）；
  已导入书目列表只有展示点不动；章节数恒为 0；取消任务后永远转圈；
  报告监听线程 24h 超时后静默消失；手工编辑过的报告在资产详情里 500、字数统计成 0。

### Changed

- 铁律四准入门槛与宪法对齐：25 万字 → **30 万字**，并补均章上限（1,500~4,000 字）。
- 仓库整理与中英双语化：修正 8 处错误的仓库地址（指向 404 的旧名），
  新增 `README.en.md` / `docs/INDEX.md`，删除 5 份过时文档，远端分支 13 → 1。
- `.gitignore` 补齐 `.ruff_cache/` / `.pytest_cache/` / `node_modules/` 等 12 类。

## [1.0.0] - 2026-11-01（首个正式版）

本版两大主题：**小白可用**（导航/向导/术语/写作台全面降复杂度）与**可对外部署**（访问令牌真正生效 + 服务端模式）。

### Added

- **易用性专项 WS-A1~A6**（用户反馈「有些功能我都不太会用，太复杂了」）：
  - **导航简化**：左侧导航从 10 项平铺收敛为「主创作流 4 项 + 更多工具（可折叠）+ 管理区（齿轮）」；新增 `ui.mode = simple | advanced`，空库新用户默认简洁模式，顶部常驻切换，存 `settings.json` + `localStorage` 双持久化。
  - **摩擦清零**：新增 `EmptyState` / `DisabledTooltipButton` / `GlossaryTooltip` 三个原语；禁用按钮用 tooltip 讲清「为什么点不动」（缺文件 / 缺题材 / 缺模型）；导入错误按扩展名给出可操作提示（.pdf/.doc/.md）；`friendlyError` 扩展端口占用、100MB 上限等场景。
  - **术语就地解释**：抽取 `help/glossary.ts`（18 条双语术语，含 deslop / poison），悬停即可看释义并跳到帮助锚点，不必再翻帮助中心。
  - **智能默认**：新增 `utils/inferGenre.ts`，按文件名关键词自动推断题材并预选（仍可手改，后端铁律一校验不变）。
  - **向导重做**：`OnboardingWizard` v2——4 步可达（此前第 3/4 步永远看不到）、存储升级为 `{done, dismissedAt}` 可重播、感知模型是否已配置（未配则给「去配置模型」而非死链）、末步三选一分流。
  - **快乐路径可视化**：首页新增 `JourneyStepper` 三步闭环（配置模型 → 拆一本书 → 写一章并质检），基于 overview 推断每一步状态；帮助中心同源渲染，避免文案漂移。
  - **可发现性**：命令面板（Cmd/Ctrl+K）从 11 条扩到 31 条，按「工作台 / 创作 / 资产 / 系统」分组，支持直达资产类筛选、写作对话框、分析子页签；`InlineGuide` 全量 i18n 并补齐去 AI 味 / 毒点避雷 / 平台适配 / 精华库四个子页。
  - **写作台重组**：工坊流水线 9 个扁平 tab 在简洁模式下收敛为 3 组（创作 / 工具 / 管理），完整模式保持原序与原索引（不影响 `initialPipelineTab`）。

- **对外部署能力**：
  - 前端现在真正发送 `X-Auth-Token`（此前后端校验 `NOVEL_LAB_TOKEN`、前端却从不发送，一旦开启令牌整个界面立刻全 401，机制存在但不可用）；SSE 走 `?auth=` 查询参数。
  - 新增 `NOVEL_LAB_HOST` 环境变量与 `--server` 启动模式（不弹浏览器、不生成握手令牌、不启用父进程看护），用于云服务器 / systemd / docker 部署。

### Fixed

- **向导第 3/4 步不可达**：s2 主按钮直接结束流程，4 步向导实际只有 2 步可用。
- **「重看引导」点了没反应**：弹窗仍受「空库」条件限制，而想重看的人恰恰都有数据；现改为主动重播绕过空库判断。
- **`--no-browser` 部署全 403**：该参数是 Electron 专用模式，会生成随机握手令牌并只在 stdout 打印，服务端部署无人消费 → 所有 `/api/*` 被拒。新增 `--server` 修正。
- **`Date.now()` 在渲染期调用**（CI eslint `react-hooks` 规则）：`OnboardingWizard.finish()` 改 `useCallback` 明确为事件处理器。
- **P0 输入校验**：`text_access` / `router` / `services` / `deslop_service` 共 10 处路径参数传非字符串时 `TypeError` 变 500，现统一 400 并指名参数。
- **前端竞态**：`WritingExtras` 项目/章节/张力/黄金三章/留存/统计六类请求加序列守卫；`loadProjects` 陈旧响应不再覆盖当前选择。
- **图表空态**：`ReaderRetentionChart` / `EmotionWaveChart` / `RhythmRadarChart` / `CreationRateChart` 在无数据时显示占位而非空白（此前 `ReaderRetentionChart` 还因缺失 `return` 导致 32 个 TS 错误）。
- **国际化补全**：`WritingExtras` 24 处错误前缀、3 处确认框、模板标题、人物关系/留存评级/热点标签等全量双语化。
- **数据库安全**：`_exec_sql_file` 改为逐语句执行并断言不在事务中，防止隐式提交（静默吞掉事务）。
- **测试确定性**：修复文件 mtime 依赖导致的不稳定用例。

### Changed

- `AGENTS.md §7` 实测口径更新为：测试 **2332** / API 端点 **132** / 版本 **2.3.0**。
- 前端构建产物重新分块（echarts / tiptap / markdown / virtual / writing-extras 独立 chunk），`WritingWorkbench` 主包从 213KB 降至 145KB。

### Verified

- 后端 **2332** 用例全绿（7 跳过），含口径守卫 `test_doc_metrics` 与版本一致性 `test_version_consistency`。
- 前端 **69 套件 / 393 用例**全绿；`tsc --noEmit` 0 错误；`eslint` 0 error（7 warning）；`npm run build` 成功且 dist 已入库。
- CI 五条腿全绿：Python 3.11 / 3.12 / 3.13（ubuntu）、Python 3.13（windows）、Web（build + lint + test + E2E + dist freshness）。
- 真实服务冒烟：启动 `GuiServer` 后 `/`、`/api/status`、`/api/overview`、`/api/genres`、`/api/assets`、`/api/writing/projects` 全 200；首页引用的 5 个构建产物逐个 fetch 均 200（防 dist/index.html 不同步白屏）。
- 令牌链路实测：无令牌 401 / 错误令牌 401 / 正确令牌（header 与 `?auth=` 两种）200 / 静态首页无令牌 200。
- ⚠️ **外部模型链路未实测**（无可用 LLM key，仅 mock / 离线验证）；安装包未做代码签名，SmartScreen 会提示「未知发布者」。

## [2.0.0] - 2026-09-28（企业级加固 + 管理员系统 + 单文件安装器）

第一版正式发布。相比 1.1.2 的主要变化：

### Added
- **管理员系统**：单管理员账号（PBKDF2-HMAC-SHA256 200k 轮 + 随机盐），首次启动生成随机初始密码（服务端日志一次性显示）。
- 管理员会话：`HttpOnly; SameSite=Lax` Cookie（`nl_admin_session`），服务端内存表，12 小时有效期；同 IP 连续 5 次失败锁定 5 分钟；失败记录 5 分钟过期自动清理。
- 管理后台前端（`Alt+9`）：仪表盘（含最近操作）、书库管理、资产管理、审计日志（含 action/username 过滤）、会话管理（查看/吊销）、修改密码、退出登录。
- CSRF 防护：管理员写操作校验 Origin/Referer（本机来源）。
- CLI 紧急重置：`novel 重置管理员密码`（随机新密码 + 吊销全部会话 + 强制下次改密 + 审计）。
- **单文件自解压安装器**：`novel-lab-installer-*.sh`（3.1MB），payload SHA-256 防篡改，`--prefix`/`--bin-dir` 可配，装后自动自检，`--uninstall` 安全卸载。
- 安装器覆盖升级：检测已安装版本 → 自动备份旧代码 → 数据目录原位保留。
- 管理员删书：仅限 corpus 内原文、状态文件、资产目录、SQLite 相关行；analyzing 状态 409 拒绝；非法 book_id 400；corpus 外 source_path 跳过不删。
- 审计日志（JSONL）：登录/登出/删书/改密/会话吊销/密码重置等关键操作全记录。
- API：77 个端点（含 11 个 `/api/admin/*` 管理员路由）。

### Verified
- Python 1133 例全绿（3 跳过，含 `tests/test_admin.py` 16 例），ruff 全清，coverage 62%（`--fail-under=60`）。
- tsc 全清，ESLint 0 警告/错误，vitest 51/51，`npm run build` 成功。
- 管理员流程 HTTP 真机 18/18：登录/限流/Cookie、首次改密、仪表盘、书库/会话/审计、未登录 401、退出吊销。
- 干净安装→自检→服务→中文上传→全量测试→卸载零残留→篡改拦截，全链路实测。
- **外部模型链路未实测**（无可用 LLM key，仅 mock/离线验证）。

## [Unreleased] - 2026-09-28（企业出版级第五轮：测试直调生产函数 + 纵深防御 + 远端一致性）

### Fixed
- P0-2 原子发布逻辑提取为 `novel.publish_reports_atomically`，测试直调生产函数（4 例）。
- `TestSecretStorePerms` 直调生产函数 `save_secrets` 验证 0o600（此前只重复 os.open）。
- 服务层 batch_size 纵深防御：`_require_positive_batch_size`，内部调用传非法值直接 400（3 例回归）。
- `BaseChart` 注册 `HeatmapChart`：QcVisuals 热力图此前因未注册静默空白。
- 远端一致性：修正推送脚本 CRLF/LF 字节偏差（约 100 文件 blob SHA 不一致）与 8 个过期 dist 残留；
  远端 `eb46ff05` 经完整 recursive tree 对比验证（373 文件，路径/blob SHA/mode 全一致）。

### Verified
- Python 1074 例全绿（3 跳过），ruff 全清，coverage 62%。
- tsc 全清，ESLint 0 警告，vitest 40/40，`npm run build` 成功。
- **外部模型链路未实测**（无可用 LLM key，仅 mock/离线验证）。

## [Unreleased] - 2026-09-28（企业出版级第四轮：安全审计 + 测试补强 + 性能）

### Security
- 修复 `get_book_results` book_id 未校验（路径穿越/文件探测）。
- 修复 `export_book_for_platform` book_dir 未约束在项目根。
- 修复 CORS 放行 `Origin: null`。
- 修复 `distill_status` genre 拼入 glob（加白名单）。
- 修复 secrets 文件先写后 chmod 的 TOCTOU 窗口（改用 os.open 0o600 原子创建）。

### Added
- **ECharts 懒加载**：BarChart/RadarChart/PieChart/BaseChart 改 React.lazy，echarts 604KB 拆为独立 chunk 按需加载。
- **E2E 用户旅程**（2 例，隔离服务实测）：分析页上传导入→书入库；未选题材时一键分析禁用。
- **纯函数测试补强**（89 例）：batch/normalize/report/assemble/inject/model_service 校验。

### Verified
- Python 1069 例全绿（3 跳过），ruff 全清，coverage 61%。
- tsc 全清，ESLint 0 警告，vitest 40/40，Playwright 冒烟 4/4 + 旅程 2/2。
- 性能：20 并发平均 10-115ms；3.6MB 文件上传导入 1.5s。
- **外部模型链路未实测**（无可用 LLM key，仅 mock/离线验证）。

## [Unreleased] - 2026-09-28（企业级整改第三轮：原子发布 + 竞态彻底关闭 + P2 polish）

### Added
- **`tests/test_p2_validation.py`**（7 例）：P2-B5/B6 非法 `chapter_num`/`batch_size` 返回 400 回归。
- **`tests/test_atomic_publish.py`**（2 例）：P0-2 CLI 报告原子发布，部分失败回滚。
- **`AnalysisControlBar.test.tsx`**（3 例）：题材必填（下拉加载/未选禁用/加载失败提示）。

### Fixed
- **P0-2 原子发布**：CLI 两份报告要么全进 `reports/`，要么全不进；中途失败自动回滚已搬入文件。
- **P1-F5 彻底关闭**：`AppContext.loadBookResults` 加序列号守卫，旧请求无法覆盖全局 `bookResults`（此前 `latest` 只守组件本地态）。
- **P0-4**：移除题材下拉自动选中首项，用户必须显式选择（必填本意）。
- **P2-F9**：`ResultPanel` 章节切换移除过期闭包导致的双请求。
- **P2-F12**：`AnalysisResultView` 错误态加重试按钮。
- **P2-F13**：`StylePanel` 删除、`SettingsWorkbench` 重置加二次确认。
- **P2-F15**：`ProgressPanel` 状态文案中文化（idle→空闲等）。
- **P2-F16**：`PlatformPanel` 默认平台与异步列表校准。
- **P2-F17**：`ScorePanel` 截断加剩余条数提示。
- **P2-F18**：`MarkdownReport`/`ResultPanel`/`WritingWorkbench` 硬编码浅色背景改主题色，修复暗色可读性。
- **P2-F10/F11**：`AnalysisView` 窄屏单列、`SettingsWorkbench` 表单 flexWrap。
- **Ruff UP012**：移除 `test_import_upload.py` 多余的 utf-8 参数。

### Changed
- **测试基线 971 → 980**（新增 9 例），`AGENTS.md` 口径同步。
- **Vitest 37 → 40**。

## [Unreleased] - 2026-09-28（企业级整改第二轮：P0-3/P0-4 + P1 全清 + 门禁）

### Added
- **`GET /api/genres`**：题材注册表 API，前端下拉与后端校验的**同一来源**（`scripts/genre_registry` 磁盘派生，34 题材）。
- **`tests/test_genre_validation.py`**（7 例）：adapter 与注册表同源、已知/未知/空/非字符串题材、非法题材 400、`GET /api/genres` 排序。
- **Coverage fail-under=60**：`pyproject.toml` 与 CI 双配置，覆盖率跌破基线即失败。

### Fixed
- **P0-3 书籍导入**：`POST /api/import-upload`（multipart），前端直传 `File`，不再依赖非标准 `File.path`；修复 `batch_size=NULL` 时 `get_status` 崩溃。
- **P0-4 题材必填**：`start_analysis` 非法题材返回 400；前端题材改为必填下拉（`/api/genres` 动态加载），移除 `'未知'` 默认值。
- **P1-F8**：`AppContext` 初始化错误写入 `initError` 并在顶部展示，不再静默吞错。
- **P1-F5**：`AnalysisResultView` bookId 切换竞态守卫（latest 标志 + 渲染期重置）。
- **P1-F3/F4**：QC 合格线改从 `qualityPassLine`（默认 75）、写书目标分改从 `consistencyTarget`，不再硬编码 70/90。
- **P1-F1**：暗色模式硬编码 `#fff` 改 `background.paper`。
- **P1-F2**：E2E 饼图断言加强为 canvas 真实渲染 + 有尺寸。
- **P2-B5/B6**：`chapter_num`/`batch_size` 非法值返回 400 而非 500。
- **P2-F14**：写书 AssemblePanel 默认题材改为空，强制显式选择。
- **P2-F19**：删除 `ControlBar.tsx` 死代码。
- **ESLint**：4 warnings → 0（exhaustive-deps、memoization、第三方库兼容性注释）。

### Changed
- **ECharts 按需引入**：`BaseChart` 改用 `echarts/core` + 显式注册，chunk 1126KB → 604KB（-46%）。

## [Unreleased] - 2026-09-27（企业级整改第一轮：P0 全清）

基线 `edfae04`（909 测试全绿）起，在独立 worktree 分支 `feat/enterprise-hardening` 完成 6 次提交。测试基线 **909 → 951**，`ruff check .` 全程保持全绿，pre-commit 每次跑全量。

### Added
- **`scripts/genre_registry.py`**：`CORE_GENRES`（3 个全链路题材）与 `KNOWN_GENRES`（34 个，含 32 个仅有 prose 卡的题材）改为**扫描 `assets/` 磁盘派生**，取代 `validate.py` / `chapter_check.py` 中的硬编码题材清单。刻意不引入 `config/genres.json`——那会成为第二个真相源，把漂移从「代码 vs 磁盘」换成「配置 vs 磁盘」。语义分裂为两集是必要的：craft-card 校验只用 `CORE_GENRES`（避免为 prose-only 题材造假阳性），tropes 标注用 `KNOWN_GENRES`。
- **第三方许可证归因**：新增 `LICENSES/oh-story-claudecode/LICENSE`（逐字保留上游 1081 字节 MIT 文本，未作修改）与 `THIRD_PARTY_NOTICES.md`（清单由脚本从磁盘派生生成，不手抄 slug）。32 张 `genre-prose-card-*.json` 的 `provenance` 补写 `copyright`。
- 守卫测试新增 3 文件共 **40 例**：`test_genre_registry.py`(19)、`test_third_party_notices.py`(15)、`test_bugbear_regressions.py`(6)。全部配「正向基线 + 负向拒绝」双向断言，防止守卫本身空转。

### Fixed
- **12 维评分权重的单一真相源**：`chapter_check.py` 的权重常量此前与文件头 docstring、`DIMENSION_ORDER` 互为并行副本，而 `tests/test_regressions.py` 的对应断言是**空转的**（断言表达式恒真）。改为运行时守卫 + 真断言。
- **`provenance` 校验 warn → err**：原先只是「建议声明」，结果 32 张卡长期无人填写 `copyright`，使 MIT「许可证副本须同时包含版权声明与许可声明」的条件不成立。软约束在归因这类问题上不起作用，必须硬阻断。
- **异常链断裂 21 处（`B904`）**：`gui/*_service.py`、`gui/router.py`、`scripts/llm_client.py` 在 `except` 中 `raise` 未带 `from exc`，导致 400/500 业务异常丢失原始栈信息，排查时无法区分底层错误与处理过程自身的错误。
- **`gui/launch.py` 自检可静默失效**：`names` 是 `mods` 的手抄副本，新增模块时漏改会让自检少打一行、整体看起来仍是绿的。改为从 `mod.__name__` 派生名字，消除平行列表这一根因。
- **`dist/` 换行符假脏**：`git status` 长期挂着十余个实质为空的「已修改」（`git diff` 实测为空），既污染变更视图，也威胁 CI 的 dist freshness 门禁。`.gitattributes` 补 `gui/web/dist/** -text`，并补 `gui/web/index.html text eol=lf`——后者才是根因：产物换行风格继承自源模板，只给产物打补丁治不好。验证：完整 `vite build` 后 `git status --porcelain` 仅剩 `.gitattributes` 自身。

### Changed
- **ruff 规则集 `["E4","E7","E9","F"]` → `["E4","E7","E9","F","I","C4","B","UP"]`**：按「存量体量 × 缺陷相关性」分三批启用（`I`+`C4` / `B` / `UP`），每批都由全量测试证明无行为变化。启用 `I` 前专门用 `--diff` 核验重排不会越过 `sys.path` 引导块（本项目 ignore `E402` 正因依赖该引导顺序，此类故障静态检查发现不了）。`B023` 的 4 处经核验**当前不是 bug**（闭包每轮立即调用、未逃逸出循环），选择重构为模块级函数消除隐患而非 `# noqa` 压制；`zip` 的 7 处按语义分 `strict=True`（5，等长即应报错）与 `strict=False`（2，`zip(xs, xs[1:])` 天然差一），未一刀切。
- **`UP`（pyupgrade）1036 处存量落地**（第三批，独立提交以便整体回滚）：984 处安全自动修复 + 52 处 `UP035` 收敛，实测 `+644/−649`。此处有一条不看就会踩的耦合——`UP006`/`UP045` 把注解迁到内置容器后，原 `from typing import Dict, List, Tuple` 全部成为未使用导入，而本仓库 `select` 早已含 `F`（`F401`），**只应用 `UP` 而不同步清理导入会让门禁当场报 52+ 处失败**；`UP035`（deprecated-import）自身标记为不可自动修复，实为靠 `F401` 删除失效导入后自然归零，无需手写迁移。运行时安全性另有论证而非仅凭测试转绿：`target-version=py310` 使 PEP 604 的 `X | None` 在运行时即可求值，故未加 `from __future__ import annotations` 的文件也不会炸，CI 矩阵 3.11/3.12/3.13 全部 ≥3.10。75 处 `F401` 删除逐个核过范围：被改写的 29 行导入全为 `from typing import ...` 形态，无任何 `from gui.xxx import` 项目内 re-export 被动过——那是唯一可能悄悄破坏外部调用方的类别。
- `AGENTS.md` 记录题材注册表派生机制、第三方归因登记约定，测试基线同步至 951。

### Known Issues（本轮未做，已定性排序）
- `SIM`(56) / `RET`(12) 以风格为主，暂缓；`PTH`(49) 判定**不启用**：`os.path` 属正当用法，纯风格迁移只制造 diff 噪音。
- 前端审计项「移除 console.log」经实测**不成立**：`gui/web/src` 下仅 3 处 `console.*`，两处是 SSE 帧解析失败的诊断告警、一处是 `ErrorBoundary.componentDidCatch` 的标准写法，删掉会让故障静默，故保留。
- `provenance.verified` 维持 `false`：其语义是**内容级**核验，许可证已核验不等于内容已核验。

## [Unreleased] - 2026-09-23（总工第二轮：规则体系 + 存量处置 + 铁律一修复）

### Added
- **`docs/internal/PROJECT_LAW.md` 升级 v1 → v2**：从「只有三铁律条文」扩为**完整可执行规则体系**——三条业务铁律（题材隔离 / 万字报告 / 纯标准库）+ 六条工程约束（校验先于副作用 / 路径实时求值 / 索引可对账可收敛 / 规则上线必须回扫存量 / 交付物只经门禁路径产出 / 文档数字单一来源）。每条按**条文 / 适用范围 / 判定标准 / 理由 / 预期作用**五要素书写，判定标准全部落到可执行命令或测试上。
- **`python -m gui.migrate --prune`（含 `--dry-run`）**：删除「文件已不存在」的索引行（assets / reports），补上索引收敛能力。清理前自动 `backup()`，可回滚。
- `gui/platform_service.get_platform` 错误码 400 → **404**：该函数的 `platform_id` 来自**路径**（`GET /api/platform/{id}`），按 `router.py` 约定属「资源不存在」；其余三个平台接口的 platform_id 来自**请求体**，属参数校验，维持 400。前端不区分 400/404，无兼容性风险。
- `gui/style_service._rel_or_name()`：`save_style` 原先直接 `fp.relative_to(config.ROOT_DIR)`，当 ASSETS_ROOT 不在项目根内时抛 `ValueError`（这也是该模块此前**无法被隔离测试**、零覆盖的原因之一）。现与 `gui/migrate.py::_rel_path` 统一为同样的回退语义。
- **CI 新增跨平台作业 `python-cross-platform`**：`ubuntu-latest` × Python 3.11/3.12/3.13。项目对外承诺「纯标准库、跨平台」，而原矩阵只有 windows-latest + 3.13 单点——承诺需要持续验证。首次加入时设 `continue-on-error: true`（本机只有 Windows + 3.13，新腿红绿无法本地预判）；**首轮 CI（run 35884685050）三个 ubuntu 腿全部通过**，日志实测确认 `Ran 909 tests`（与 Windows 同规模）且 `ruff check .` 全绿，跨平台兼容性已获证据 → **同日去掉 `continue-on-error` 升级为门禁**。若日后出现偶发失败，应排查根因而不是改回非阻断。
- 新增测试文件 `tests/test_gui_module_smoke.py`（12 用例）：覆盖此前**零测试引用**的 `gui/launch.py`、`gui/platform_service.py`、`gui/style_service.py`。

### Fixed
- **`同步检查` 对「非流水线产出」的书误报采样漂移**：`corpus/raw/Lord_of_the_Mysteries/` 是**空目录**——该书资产由**会话直接产出**（`novel.py 组装` 会明确报错「缺少 `pass1_structure.json`（AI 会话内应先产出该 pass JSON）」），这是受支持的模式。但旧实现仍拿「后来的采样器 manifest（27 章）」去比「会话当时选的章（19 章）」，报出一条**无法成立**的漂移——两者是两次独立决策，本不可比。
  - 修复：为「采样一致性」比对补上**前提守卫**——只有存在 pass 产出的书才做该比对（「资产过期」同理）。非流水线产出的书**显式打印说明**（`[说明] 非流水线产出…→ 跳过…比对`）而非静默跳过，符合铁律一「禁止静默跳过」。
  - 效果：`novel.py 同步检查` 由 `exit=1 / 1 个问题` 变为 `exit=0 / 全部 6 本资产与报告同步`。
  - 新增 6 条测试，含**反向守护**（有 pass 产出的书必须**仍然**报采样漂移，防止把守卫改成永远通过）；反向验证：仅移除该前提守卫时 1 条用例失败，还原后全绿。
- **铁律一实现过严导致 `聚合` 命令完全不可用**：`pass5_aggregate.main()` 原先把 mismatch 判定放在 `--books` 过滤**之前**，只要 `assets/` 下存在任何异题材 voice-card 就 `sys.exit(1)`——即使用户已显式限定书目。本项目常态就是多题材并存（3 个题材），于是 `聚合` **完全不可用**，`novel.py 状态` 里那句「拆 ≥3 本同题材后跑 'novel 聚合'」成了死路。现判定对象修正为**本次聚合的 source_books**，与 `PROJECT_LAW.md` 铁律一原文对齐：`--books` 显式指定的书必须属于目标题材（否则硬失败，防静默漏掉）；未显式指定时范围外的书**打印列出**但不阻断。
- **索引只增不删（永久漂移）**：`run_migrate()` 只有 UPSERT，从不删除已消失文件的对应行。删除报告后 `reports` 表仍留 8 条指向不存在文件的记录，GUI 会列出幽灵报告，而 `--check` 只能报告差异、**无任何修复手段**。现由 `--prune` 收敛。
- **`MODELS.md` 与配置事实不符**：该文档曾声称「不调用任何外部 LLM API」，但 `config/models.json` 实际已配置外部模型，且密钥存储中存有对应条目，GUI `/api/overview` 返回 `model_configured: true`。现更正为实测状态，原声明保留为历史沿革。
- **`CHANGELOG` 重复的 `[Unreleased]` 段落**：旧段落排在 `[1.1.0]` 之后、与文件顶部重复，且条目已被 1.1.0/1.1.2 摘要覆盖。改为 `## [历史存档] 1.1.0 发布前的详细条目草稿`，**内容原样保留**（比摘要更详细）。
- `pyproject.toml` 的 `exclude` 移除了两个不存在的目录（`.worktrees`、`指纹拆书`）。
- `gui/web/test-results/.last-run.json` 从版本库移除跟踪（`test-results/` 本就在 `.gitignore` 中，但该文件已被跟踪，导致每次跑 e2e 都弄脏工作区）。

### Changed
- **删除 4 本存量不达标报告**（8 个文件）：`chireng_chosen` / `qingning_chosen` / `sangshi_chosen` / `Lord_of_the_Mysteries` 的拆书报告与笔法分析。合计仅 5612–7024 字 < 10000 字门槛。
  - **定性**：其中 3 本（chireng / qingning / sangshi，提交于 **2026-09-01**）早于铁律二硬校验（**2026-09-07**）6 天，属**规则时间差**，不视为违规；`Lord_of_the_Mysteries`（提交于 **2026-09-21**）晚于铁律 14 天，属**门禁旁路**（会话直接写文件，提交信息 `session-agent reports`，未经过 `novel.py 分析` 与 GUI 两条门禁路径）——两者都按「规则上线必须回扫存量」约束处置，**不判违规**。
  - 同步执行 `gui.migrate --prune` 清理 8 条孤儿索引行；`--check` 现为 `一致: YES`（资产 65/65、报告 4/4）。
  - 可从 git 历史恢复：`git checkout <commit> -- reports/<文件名>`。
  - **未做任何内容填充**（不编造分析）。需要时重跑：`python novel.py 分析 <书名> --genre <题材>`。
- 报告数 12 → **4**；测试基线 881 → **909**（新增 28 用例：prune 5 + 聚合作用域 5 + gui 模块冒烟 12 + 同步检查非流水线产出守卫 6）。
- 文档口径同步（AGENTS §7 / PROJECT_SUMMARY / HANDOFF）；`AGENTS.md §8` 的文档索引标注 `PROJECT_LAW.md` 为**规则单一权威来源，优先于本文件**。
- HEAD 由 detached 状态切回 `master` 分支。

### Known Issues（未修，需业务决策）
- 铁律二存量缺口已通过「删除 + 回扫机制」处置，但 4 本书**当前无报告**；重生成属分析产出工作。
- `Lord_of_the_Mysteries` 采样漂移（manifest 27 章 vs 资产 19 章）——既有已知项，`novel.py 同步检查` 可复现。
- `_sample_words()` 在 `assemble.py` 与 `pipeline.py` 的双份实现：`tests/test_sample_words.py` **有意**锁定两份（用例注释写明「同时锁定两者，防止将来只改一处」），属设计取舍，未合并。
- 超大请求体（>10MB）：服务端确实返回 `413`（仅发头部即可读到），但客户端真发超大 body 时会因服务端提前关闭触发 TCP RST 而读不到该响应。低危，未改。
- `_BOOKS` 为进程内内存字典，不随 SQLite 恢复；重启后 `/api/book/{id}` 对 DB 中已存在的书返回 404。前端有 `.catch(() => {})` 兜底且 `/api/status` 重启后 `book_id` 为 null，实际影响很小。
- 52 个函数 > 60 行（`pipeline.py::main()` 358 行等）；lint 债见 `docs/lint-debt.md`。

## [Unreleased] - 2026-09-23（总工全面检查修复）

### Fixed
- **报告「先写盘、后校验」→ 改为「校验通过才落盘」**：`gui/services.py::_generate_reports` 此前先把两份 Markdown 写进 `reports/`，再调铁律二合计校验；校验失败**只抑制 `report_ready` 事件，不删已落盘的文件**。实测后果：6 本书里 **4 本**（chireng/qingning/sangshi/Lord_of_the_Mysteries）合计仅 5612–7024 字，全部低于 10000 字门槛，用项目自身的 `report.check_combined_report_length()` 判定均为 `ok=False`，却一直躺在交付目录里冒充合格品。现改为在内存中生成两份 Markdown → 先判定 → 通过才落盘，不通过**一个字节都不写**。
- **`novel.py 质检` 抛裸 `KeyError` 崩栈**：`book_quality.book_quality_check` 在无法质检时返回 `{"error": ..., "error_type": ...}`（目录不存在 / 空目录 / 同章号命中多个物理文件），该返回**没有** `total_chapters` 等字段，而 CLI 直接索引它 → 用户看到的是 traceback 而不是「目录不存在」。全仓 grep 显示 `error_type` 契约此前**没有任何调用方消费**。现先判 `error`，给可读信息并非零退出；`--json` 模式仍输出机器可读错误对象。
- **测试污染真实运行态（隔离漏洞）**：`gui/system_service.py` 的 `_SETTINGS_FILE = config.STATE_ROOT / "settings.json"` 是**导入期快照**，测试用 `setattr(config, "STATE_ROOT", tmp)` 重定向时它**不会跟随**，导致 `tests/test_system_service.py` 写进**真实** `gui_state/settings.json`（受控实验：写入哨兵值 → 跑测试 → 哨兵被完全抹掉）。这与 AGENTS.md §4 记录的 R1 事故同类，但 config patch 对它完全无效；既有 `test_zz_state_dir_leak_guard` 只覆盖 `gui/state/`，因此漏网。现改为函数内实时求值；同类隐患 `gui/style_service.py::STYLES_DIR` 一并修复。
- **资产库显示陈旧文件体积**：`AssetIndex` 走 SQLite 路径时直接回吐 `assets.size/mtime` 缓存列，而这些列停留在上次索引时刻（2026-09-21）。文件此后被批量重写，实测 65 个资产中 **24 个**体积不符，最严重的「暮冬念春-structure-obs」显示 28593 而实际 74875（差 2.6 倍）。现以实时 `stat()` 为准，仅在文件不可读时退回缓存值（对齐 AGENTS.md §7「所有数字以实测磁盘为准」）。
- **`_generate_reports` 虚报 `report_ids`**：craft-card 缺失时「笔法分析」并未生成，事件里却仍列出 `report:{book_id}-笔法分析`。现只列**实际写出**的报告。

### Added
- **`novel.py 同步检查` 覆盖报告铁律二**：此前只查资产（缺失/过期/采样漂移），报告**没有任何回头复核手段**——而合计校验只发生在生成时，这正是上述 4 本不达标报告能潜伏至今的结构性原因。新增第 4 项检查，实测直接抓出 4 本不达标 + 1 处已知采样漂移。
- **三道回归防线**（均做过反向验证：把 bug 放回去必须失败）：
  - `tests/test_module_config_snapshot.py`：AST 静态扫描「模块级 `X = config.<路径常量>` 导入期快照」，新增即失败（白名单仅 `logging_setup`，附理由）。
  - `tests/test_config_isolation.py::TestRuntimePathFollowsConfig`：**确定性**行为测试——重定向 config 后断言真实 `gui_state/settings.json` 指纹（存在性+sha256+mtime）不变。仅靠内容哈希会因「覆写成同值」漏报。
  - `tests/test_zz_state_dir_leak_guard.py::TestRealGuiStateLeakGuard`：泄漏守卫从 `gui/state/` 扩展到 `gui_state/`。
  - 另：`tests/test_report_write_gate.py`（4 用例，锁「低于门槛不得落盘」）、`tests/test_cli_qc_error_path.py`（3 用例，锁「不得崩栈 + 非零退出」）。
- `scripts/report.py::combined_report_ok(book_chars, craft_chars)`：纯长度判定（不读盘），供写盘前校验与 `check_combined_report_length` 共用，门槛与口径仍是单一来源。
- `tests/test_doc_metrics.py`：守住 `AGENTS.md` §7「当前实测口径」的确定性指标（测试数 / 端点数 / 版本号）与实测一致，并禁止 README 再写死测试基线（改为指向单一权威来源）。起因：文档口径长期漂移，同一时期 README 写 782、AGENTS 写 853、PROJECT_SUMMARY 正文写 782/55 而页脚写 853/65、HANDOFF 写 780/801/55/60。

### Changed
- 测试基线 **853 → 881**（新增 24 用例：报告写盘门禁 4 + CLI 错误路径 3 + 隔离防线 8 + 文档口径 5 + 同步检查报告项 5，另有既有用例调整）
- 文档口径统一为实测值（资产 65 / 报告 12 / 书 8（已拆 6）/ 测试 881 / API 端点 65 / 版本 1.1.2）
- README 不再写死测试基线数字，改指向 `AGENTS.md` §7

### Known Issues（本次未修，需业务决策或后续排期）
- **4 本存量报告仍不达标**（合计 5612–7024 字 < 10000）：代码层门禁已修复，但这 4 份报告的内容补齐属于分析产出工作，**未做任何内容填充**（不编造分析）。请对 chireng_chosen / qingning_chosen / sangshi_chosen / Lord_of_the_Mysteries 重新跑 `novel.py 分析`。
- `Lord_of_the_Mysteries` 采样漂移（manifest 27 章 vs 资产 19 章）——既有已知项，`同步检查` 现可复现。
- 超大请求体（>10MB）契约差异：服务端**确实**返回 `413 Content Too Large`（仅发头部即可读到）；但客户端在真正流式发送超大 body 时，会因服务端提前关闭连接触发 TCP RST 而**读不到**该响应。低危（本地单机、前端不会发这么大的包），未改。
- `_BOOKS` 为进程内内存字典，不随 SQLite 恢复：重启 GUI 后 `/api/book/{id}` 对 DB 中已存在的书返回 404「未导入」。前端对该调用有 `.catch(() => {})` 兜底且 `/api/status` 重启后 `book_id` 为 null，实际影响很小。

## [1.1.2] - 2026-09-21

### Added
- 题材 **realistic-romance**：`KNOWN_GENRES` 白名单 + 种子题材包 +《暮冬念春》四卡/报告入库
- `docs/detection-authority.md` 补全：钩子/开头/对话带/entities 别名与属性写入红线

### Fixed
- **章末钩子计分悬崖**：旧「每命中 +3、收束 +2」使「3 类钩子 + 有效收束」永远 11 分；改为 hits 主导（≥3+收束=12），补充转折/设问词表
- **开头检测词表/窗口**：现实场景（会议室/巷口/车厢等）与动作词补齐；开头窗口先 `lstrip`
- realistic-romance **对话带** 0.08–0.30 → **0.06–0.45**（157 章分位数实测，避免对峙/自白章误伤）
- **`commercial-obs.common_mistakes` 组装时静默丢失**：该字段不来自 `pass4_commercial.json`，而是人工后补进资产文件的，`assemble_obs` 只搬运 pass 字段，因此每次重新组装都会丢掉它（sangshi_chosen 与 暮冬念春 各踩一次，两次都靠人工从备份补回）。现按同一口径兜底：优先取 `opening_analysis.common_mistakes`，否则由本卡 `retention_risk_points` 汇总为**字符串列表**（非新造观察）。回归见 `tests/test_assemble_commercial_common_mistakes.py`（8 用例）
- **语料缺章无法被发现**：`sampler.split_chapters` 只按标题行切分，语料少章它看不出来——《暮冬念春》的语料曾静默缺掉第 154 章（156/157），直到人工逐章比对才发现。`pipeline.py` 现于采样前做**章号连续性校验**，缺号时明确告警并给出替换建议
- **CLI 退出码全线丢失（严重）**：`scripts/` 下 **20 个**脚本的入口都写成 `if __name__ == "__main__": main()`，`main()` 里的 `return 1` 被直接丢弃，进程退出码恒为 0。而 `novel.py` 的 `run_script()` 正是靠返回码判断成败（如 `分析` 命令的 `if rc1 != 0: return rc1`），因此**所有失败分支从未触发过**——实测组装因 schema REJECT 失败时退出码仍为 0。现全部改为 `sys.exit(main())`（无 `import sys` 的用 `raise SystemExit(main())`），并加契约测试 `tests/test_cli_exit_code.py` 锁定
- **组装在校验前就写盘**：原流程是「组装一个写一个」，校验发生在写盘之后——一旦 REJECT，磁盘上的旧资产已被覆盖，只能靠 git / 备份找回。现改为**先组装到内存 → 全部校验 → 通过才落盘**；失败时明确提示「已阻止写盘」，旧资产保持原样
- **`consistency.py` 无退出码语义**：作为风格一致性质检脚本，此前只打印诊断、进程恒返回 0，无法用于 CI 或上层脚本判断。现按阈值给判定（默认 75，与 `chapter_check` / `qc` 的 PASS 线一致，可用 `--threshold` 覆盖），并补 `import sys`
- **新增 `novel.py 同步检查`**：拆书是「pass 产出 → 组装」两段式，改了 pass 忘了组装会让资产**静默过期**，此前无任何检测手段。新命令查三项：资产缺失 / 资产过期 / 采样索引（`manifest.selected_indices`）与资产记录（`meta.sample_chapters`）不一致。实测抓出 `Lord_of_the_Mysteries` 采样漂移（manifest 27 章 vs 资产 19 章）
- **资产加来源指纹**：资产此前只记 `extracted_at`（日期），无法判断「这份资产是从哪一版 pass 组装来的」，同步检查只能用 mtime 做启发式判断——**内容未变但文件被重写就会误报**（实测撞到过一次）。现组装时把来源 pass 的 sha256 前 16 位写入 `meta.source_fingerprint`，判定升级为**内容级确定性**（实测：内容改动后准确报「指纹 x → y，已过期」）；老资产无指纹时自动退回 mtime 并明确标注是启发式
- **`total_sample_words` 名实不符（报告在说谎）**：该字段一律填 `metrics.total_chars`（**全书**字数），但字段名与两个消费方（`report.py` 写「**采样范围**：… 共 N 字」、`report_craft.py` 取 `words`）都要求它是**采样**字数。实测症状：《暮冬念春》报告写着「采样范围：第 1-2 章 等 27 章（共 **328658** 字）」——27 章采样不可能有 32.8 万字，自相矛盾。现 `pipeline` 生成 manifest 时算好 `sample_words`（采样章实际字数），`_sample_words()` 优先取它（修复后报告为 **61189** 字）；老 manifest 无该字段时退回旧行为。⚠ `assemble.py` 与 `pipeline.py` 各有一份该 helper（历史重复实现），已同时修正并由 `tests/test_sample_words.py` 锁定两处
- **新增 `novel.py 回填元数据`**：`meta.source_fingerprint` 是新增字段，此前产出的资产没有它（只能退回 mtime 判据）。新命令一次性补齐 —— **只动该字段，不碰任何分析内容**（实测：16 个资产回填后，除 `source_fingerprint` 外**零差异**），避免重新组装覆盖既有产出。对纯会话产出的资产（`corpus/raw/<书>/` 为空，如 `Lord_of_the_Mysteries`）如实提示「无来源 pass 文件，无法计算指纹」，不伪造
- **注入时角色顺序随机**：`inject.render_voices` 按 pass2 产出顺序渲染 ——《暮冬念春》13 个角色里配角「白汐」被排在 4 个工具人之后，主角也可能排在末尾。注入产物是喂给写作 LLM 的 **system prompt**，靠前内容注意力更高。现按 `_ROLE_ORDER`（主角 0 / 配角 1 / 工具人·龙套 2 / 未知 3）做**稳定排序**，同权重角色保持原有相对顺序

### Changed
- 测试基线 **801 → 853 OK**（common_mistakes 8 + CLI 退出码契约 2 + 资产同步检查 9 + 采样字数语义 5 + 元数据回填 6 + 注入角色排序 6）
- 资产 **65** · 报告 **10** · 已拆书 **6**（campus-redemption×4 + realistic-romance×1 + xuanhuan×1）
- 口径变更后分数与历史分不可横比；详见 `docs/detection-authority.md`

## [1.1.1] - 2026-09-18

### Fixed
- GUI 写作台项目列表：`novel/` 不存在时不再返回空，**恒含只读 `default`**
- GUI 系统页模型列表：正确显示模型 `id`（此前误读 `model_id` 导致空白）
- 文档口径刷新：README / AGENTS / PROJECT_SUMMARY 测试基线对齐 **782 OK**

### Note
- 相对 v1.1.0：连续打分、题材对话带、碎片检测、LLM 备用/降级等能力已在 1.1.0；本版为 GUI 热修 + 文档对齐

## [1.1.0] - 2026-09-18

### Added
- 对话占比满分区题材可配（`dialogue_optimal`）；campus-redemption = 0.07–0.35
- LLM 备用模型路由与显式降级提示
- 章内无标点碎片重复检测（20 字 n-gram）
- `docs/detection-authority.md` 检测口径权威说明
- 安装器/便携包版本 **v1.1.0**

### Changed
- 章节评分：悬崖档位 → 连续打分；「了」字密度按语料 p75/p90 标定
- QC D9 接入章内重复；payoff_types 蒸馏口径归一为占比
- 全量测试基线 **780 OK**；55 资产 **0 WARN / 0 REJECT**

## [历史存档] 1.1.0 发布前的详细条目草稿

> 2026-09-23（总工排查）说明：本段落原标题为 `## [Unreleased]`，位置排在 `[1.1.0]` **之后**，
> 与文件顶部的当前 `[Unreleased]` 重复，且其条目已被 1.1.0 / 1.1.2 的摘要覆盖。
> 为避免与「尚未发布」混淆，改为历史存档标题。**内容原样保留**（它比摘要更详细，
> 是当时修复的完整记录）。

### Added

- **对话占比满分区题材可配（P1-4）**：题材包 `quality_thresholds.dialogue_optimal`（或 `commercial.quality_thresholds.dialogue_optimal`）可覆盖默认 (0.15, 0.40)；campus-redemption 按语料 voice-card 实测（0.0737–0.3016）标定为 **0.07–0.35**，慢热抒情不再被 15% 硬线征税
- `docs/detection-authority.md`：同类检测「以谁为准」权威口径（重复 / 矛盾 / 章节分 / 资产校验）
- `llm_client.describe_llm_degradation`：LLM 额度/网络失败时显式列出「不可用能力 / 仍然可用能力」；pipeline 与 write 在 chat 失败时输出该提示（评估报告 item 10）
- **章内无标点碎片重复漏报**：`check_intra_chapter_repeats` 在句读切分外并入 20 字 n-gram 区间并集覆盖检测；句读侧有发现时仍以句读占比定档（避免二次抬档），句读漏报时才启用碎片占比；`source` 标明主因
- **sangshi commercial-obs 缺顶层 `common_mistakes`**：由本卡 opening_analysis / retention_risk_points 汇总补齐（非新造观察）；55 资产现 **0 WARN / 0 REJECT**
- P2-2 模块冒烟：sampler / clean_verbatim / state_tracker / convert_genre_card / import_genre_prose_cards / pipeline 补导入与纯函数回归
- `tests/test_dialogue_band_and_setting.py`：对话带解析/题材包实装/setting_check 检测行为（世界观禁词、属性矛盾、别名）/LLM 降级文案
- `tests/test_logic_check.py`：24 个用例，为下列三处修复建立回归护栏
- `tests/test_model_config.py`：4 个用例，守住 `model_config` 可导入底线
- 前端新增 `assetKindLabels.test.ts` 与 `HomeDashboard.test.tsx`（共 7 个用例），锁定「同一张标签表同时服务 snake_case 与 camelCase 键、首页饼图不出现原始英文 kind / undefined」
- `tests/test_asset_contract_e2e.py`：18 个用例，把蒸馏卡与题材文风卡索引的契约串成端到端护栏——内存四维蒸馏输出 → 专用校验 → 渲染 → 注入写作 prompt → 服务边界拒绝「蒸馏当单书卡打分」；索引判为独立 kind；部分覆盖题材（某维度无贡献书）仍写出四个文件；章节加载诊断结构（`files` / `ignored` / `duplicates` / `aliases`）。全部使用内存对象或临时目录，不读写真实资产
- 资产体系新增两个独立 kind：`distilled`（跨书题材蒸馏卡）与 `genre-prose-card-index`（题材文风卡寻址索引），各有专用校验契约；GUI 资产库把两者列为独立分类（「蒸馏规则」「题材文风卡索引」），写作台新增「蒸馏规则（可选）」独立下拉
- `tests/test_llm_fallback.py`：LLM 备用模型路由 31 用例（余额/权限类不重试立即切换、全链路失败汇总原因、`test_model` 强制 `allow_fallback=False`）
- `tests/test_fatigue_calibration.py`：「了」字密度按语料分位数（p75/p90）标定的回归护栏
- `tests/test_qc_intra_repeat.py`：QC D9 接入章内重复后的分数与 `cross_chapter`/`intra_chapter` 计数契约
- `tests/test_scoring_continuity.py`：章节评分连续化回归（边界无悬崖、单调性、锚点、了字密度 p75→p90 线性扣分）
- `scripts/model_config.py` 新增 `fallback` 子命令，可为模型写入备用链
- GUI 质检台问题列表支持展开/收起完整清单，并提示截断条数

### Fixed

- **悬崖式档位导致假性掉分与刷分空间（P1-2）**：章节 12 维中字数/对话占比/情绪密度/段落节奏/了字密度/让字密度/直陈式情绪词/旁白情绪标签等改为**分段线性连续打分**（`chapter_check._ramp`），满分区与权重不变；1499→1500、14.9%→15.0%、27.0→27.1 等边界不再整档跳 2–4 分。分数可带 1 位小数；历史章节分会变化
- **「了」字密度阈值与语料脱节**：旧 `>5`/`>8` 使语料 100% 章扣满、维度零区分度；改为 corpus p75=27.0 / p90=31.2，并在 p75→p90 间连续扣分（0→3）
- **QC 与 `novel 质检` 双命令不对称**：章内碎片重复此前只进 `book_quality` 不进 `qc`；现 D9（句子重复）并行消费跨章句与章内重复，`raw` 分列 `cross_chapter`/`intra_chapter`
- **payoff_types 四种单位混加成 103**：蒸馏聚合前按书内归一为占比再跨书中位数；`sources` 保留原始值；dashboard 按实际量纲渲染
- **LLM 无备用路由**：`chat()` 支持 `resolve_fallback_chain` + `allow_fallback`；余额/权限类错误不重试立即切换；`test_model` 显式关闭回退以免误报连通成功
- **蒸馏/index 资产被套用单书卡校验（整份 REJECT）**：`validate.py` 此前没有 distilled 与题材文风卡索引的校验器，`auto_kind` 兜底把它们判成 `voice-card`，于是「缺少 narration / dialogue / emotion_handling / banned」等单书卡硬错误全部报在蒸馏卡与索引上，四个 `*-distilled.json` 与题材文风卡索引均无法通过校验。现新增 `validate_distilled` 与 `validate_genre_prose_card_index`（并注册进 `DISPATCH`），`auto_kind` 支持按文件名线索识别索引、按 `meta.dimension` 或 `rules`/`blindspots`/`stats` 三元组识别蒸馏卡；`validate_asset_data(kind, data)` 提供纯数据校验结果，且不污染全局 `ERRORS`/`WARNS`
- **蒸馏写盘无结构门禁**：`distill.py` 曾直接 `json.dump` 四维结果落盘，残缺 payload 会安静写进 `assets/`。现 `write_distilled_outputs` 在**任何 mkdir/写文件之前**对四个维度全量校验（维度齐备、`meta.dimension` 与输出维度一致、`meta.genre` 白名单、distilled 专用契约），任一硬错误即抛 `ValueError` 且不留半成品；警告不阻断写盘
- **部分覆盖题材的蒸馏被门禁判死（零文件写出）**：写盘门禁要求 `meta.source_books` 至少 1 项，而某维度**无任何贡献书**时蒸馏产物天然是 `source_books: []`（`books_count: 0`、`rules: []`），于是「3 本书只有 voice-card」这类部分覆盖题材从「可蒸馏」变成整体失败、一个文件都不写。现空维度（无来源书 / 书数为 0 / 无规则三者同时成立）豁免该要求，其余情况仍要求非空；同时 GUI 服务层把门禁的 `ValueError` 转成 400 可读错误（原先冒到路由层变成 500，用户只看到「服务器内部错误」）
- **单文件重索引破坏资产 key 口径**：`gui/migrate.py` 的 `sync_asset` 用 `asset_key=stem` 重索引，而迁移与详情定位都用 `kind:stem`（`get_asset_by_key(f"{kind}:{name}")`）——写盘后重索引会另插一行重复资产，或在 path 冲突时把既有行的 `asset_key` 静默改写掉，详情查询随即落空。现统一为 `f"{kind}:{stem}"` 且 path 用 `_rel_path`（与 `run_migrate` 同口径）
- GUI 首页资产类型分布的标签改为复用共享表 `assetKindLabels.ts`（原先首页另有一份本地表，键为 camelCase 且缺 `distilled` / `prose_card_index`，「蒸馏规则」「题材文风卡索引」在饼图里显示成原始英文 kind）
- **章节加载污染与静默覆盖**：`book_quality` / `qc` / `logic_check` 各自递归扫 `*.txt` 并 `texts[num] = read_text()` 直接赋值，导致 `_备份/`、`备份/`、`backup/`、`.git/`、`build/`、`dist/` 下的旧稿被当正文参与质检；同一章号命中多个文件时又按遍历顺序静默覆盖、结果不可复现。现统一委托 `chapter_loader`：排除备份/构建目录（大小写不敏感）、文件名取不到章号记入 `ignored`、同一章号命中多个**不同物理文件**抛 `ChapterLoadError`、同一物理文件被多个章号引用（别名）抛 `ChapterAliasError`，并保留 `novel_dir` 与其 `chapters/` 的双根语义（外部符号链接补扫、同一物理文件只加载一次）
- **章节评分与量化指标漏算四角引号**：对白统计只认 `"` 与 `“”`，以 `「」`、`『』` 成文的章节对白占比被算成 0，连带影响节奏类维度。现 `metrics.dialogue_char_count` 统一四类引号口径，`chapter_check` 与 `metrics` 共用同一分子
- **单书评分/注入接受错配 kind**：资产引用只给文件名，而蒸馏卡历史上落成 `*-voice-card-distilled.json` 这类基础卡后缀，服务层会把它当单书 voice 卡打分、把索引当文风卡注入。现服务层按**内容**自证 kind（`assert_asset_kind`），蒸馏卡当 voice、索引当 prose-card 传入一律以 400 拒绝；GUI 侧两者独立成 kind 与独立分类，不再与 `voice` / `prose_card` 混用
- **`novel 模型` 完全不可用**：`model_config.py` 写的是 `from llm_client import (..., secret_store)`，但 `llm_client.py` 里的 `secret_store` 是**函数内延迟 import**（`load_secrets`/`save_secrets` 各自 `import secret_store`），并非模块级属性，因此该 import 必然抛 `ImportError: cannot import name 'secret_store' from 'llm_client'`——连 `list` 都进不去，模型配置在加载阶段就被拦死。现改为独立 `import secret_store`
- **时间线检测误报（严重）**：旧实现把「昨天/今天/明天」当作时间锚点，并以**全书不回落的最高水位线**逐章比较，导致任何不含前瞻时间词的章节都被判「时间线倒退」。在一本 157 章中文长篇上实测产生 **33 条误报（占 21% 章节）**，直接把「逻辑合理」维度打到 0 分、连带 `novel qc` 判定 FAIL。根因是把**相对指代**当成了**绝对位置**，且不区分对白与比喻。现改为：剥离引号内对白与比喻（「好像昨天才见过」）后，只在**同一场景窗口（1000 字）内**校验「句首第N天」的日序单调性——同一段叙述里出现「第三天…第二天…第三天」才报「编号错误」
- **数值类矛盾检测零覆盖**：正则只认阿拉伯数字，而中文小说的年龄/天数/金额普遍写作汉字数字，实测全书「阿拉伯数字+岁」为 0 处——报「0 问题」并非一致，而是读不到数据。现同时接受汉字数字（含「十八」「一百二十」），并用实体名粗筛（剔除「已经不是」「我那时候」这类非人名片段）控制误报；「十八」与「18」视为同一取值
- **`qc` 空声线卡未走兜底**：声线卡存在但 `dialogue.character_voices` 为空列表时，`check_voices` 恒返回 0——「人物弧线」被直接打到 0 分（而卡片为 `None` 时反而按「无法评估」记 100，两条分支不一致）；「手法运用」的 35 分声线子项同样恒为 0，使该维度凭空被压到 65 分。现统一按「无法评估」跳过（人物弧线），并按可评估子项（情绪 20 + 叙述 15 + 禁忌 20 + 意象 10 = 65）重归一（手法运用）
- **质检问题列表静默截断**：`total_issues=61` 却只展示 50 条且无提示；现上报 `issues_truncated`/`issues_limit`，CLI/GUI 均提示可见条数，质检台可展开全量
- GUI 首页「资产总数」排除报告/语料虚拟类别，消除 69 虚报（实际 55），饼图口径同步对齐
- echarts 5.6.0 → 6.1.0，修复 XSS 漏洞（GHSA-fgmj-fm8m-jvvx）
- `dashboard/smoke-test.js` 曾硬编码另一套 WorkBuddy 实例路径，导致冒烟测试测的是陈旧快照；已改为读本仓库产物
- `.githooks/pre-commit` 索引模式 `100644→100755`，POSIX 克隆上钩子不再被静默跳过；并校验暂存资产 schema

### Changed

- 根目录 QA 调试产物归档至 `docs/archive/qa-artifacts/`
- 根目录 Agent 协作文档（HANDOFF / RULES / PROJECT_LAW / PROJECT_SUMMARY）归档至 `docs/internal/`；无许可第三方参考内容与本地拆书实验产物移出版本库（仅本地留存，已加入 `.gitignore`）
- README 新增 CI / License 徽章；截图区移除「暗色首页」（首页暂不响应暗色模式，修复后补回）
- 全量测试基线：**780 tests OK**（2026-09-18）；55 资产 **0 WARN / 0 REJECT**
- 检测口径权威说明见 `docs/detection-authority.md`

## [1.0.0-baseline] - 2026-09-13

开源基线。此前的完整变更历史见 `git log`，要点：

- 拆书引擎：五遍扫描 + 蒸馏 + 万字报告 + 版权合规检查（纯标准库）
- 资产体系八类：文风卡 / 笔法卡 / 结构观测 / 商业观测 / 题材包 / 蒸馏 / 文风卡库 / 桥段库
- GUI 工作台：首页 / 分析 / 资产库 / 写作台 / 质检台 / 高级 / 系统（65 个 API 端点）
- 质量体系：章节 12 维检查 + 全书质检 + QC 四层十二维
- 测试基线：353 用例全绿，pre-commit 钩子强制
