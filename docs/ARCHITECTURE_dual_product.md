# 双产品架构：Agent 版 + 桌面版

> 状态：**已定稿，分阶段实施中**（2026-11-30）
> 决策人：用户三选一定标 —— 单仓三包 / 共用数据目录 / 最完整规范的接口

## 1. 目标

同一份能力，交付两个产品：

| 产品 | 使用者 | 形态 | 交互 |
|---|---|---|---|
| **桌面版** `novel-desktop` | 创作者 | 图形界面（Web UI + 本地服务） | 点按、可视化 |
| **Agent 版** `novel-cli` | AI Agent / 脚本 | 终端命令 + 常驻服务 | 命令、JSON |

两者**共用同一份数据**：Agent 拆好的书与资产，创作者打开桌面端立刻可见，无需导入导出。

## 2. 仓库形态：单仓三包

```
novel-lab/
├─ packages/
│  ├─ novel-core/          # 内核：数据模型 / 服务层 / 引擎适配（无 UI、无 HTTP）
│  ├─ novel-cli/           # Agent 版：终端命令 + 常驻服务客户端
│  └─ novel-desktop/       # 桌面版：HTTP 服务 + Web UI（现 gui/ 与 gui/web/）
├─ tests/                  # 全仓共享测试
└─ docs/
```

### 为什么不是拆成两个仓库
公共代码只能复制或做成外部依赖。复制会在半年内分叉成两套行为；做成依赖则每次改动都要发版协调。单仓三包能在**一个 PR 里同时改内核与两个消费端**，并由同一套测试兜住。

### 依赖方向（硬约束）

```
novel-cli ─┐
           ├──► novel-core
novel-desktop ─┘
```

* `novel-core` **不得** import `novel-cli` / `novel-desktop`
* `novel-cli` **不得** import `novel-desktop`（桌面端是 U 层，Agent 版不依赖 GUI）
* 内核零第三方依赖（延续现行铁律：`gui/`、`scripts/` 不引入第三方库）

## 3. 数据归属：共用同一目录

| 项 | 位置 |
|---|---|
| 数据根 | `%LOCALAPPDATA%\暮冬念春`（可用 `NOVEL_LAB_DATA_DIR` 覆盖） |
| 主库 | `<数据根>/index.db`（SQLite，唯一权威） |
| 资产 | `<数据根>/assets/*.json` |
| 语料 | `<数据根>/corpus/` |
| 报告 | `<数据根>/reports/` |

两个产品读写同一份数据。为此新增约束：
* **写操作只走服务层**，不允许 CLI 绕过服务直接改 SQLite（避免脑裂与锁竞争）
* 桌面端运行时，CLI 通过 HTTP 服务调用；服务未运行时，CLI 可自带一个进程内服务（见 §5）

## 4. Agent 接口：常驻服务 + CLI 客户端

选型理由：Agent 常常连续调用多次、单次任务可能跑几分钟。纯 CLI 每次重启进程，模型连接、内存缓存、任务状态都无法复用。

```
Agent ──► novel (CLI) ──HTTP──► 常驻服务 ──► novel-core ──► SQLite / 文件
```

### 4.1 服务发现

服务启动时在数据根写 `service.json`：

```json
{
  "pid": 12345,
  "host": "127.0.0.1",
  "port": 8000,
  "token_required": false,
  "started_at": "2026-11-30T10:00:00+08:00",
  "version": "1.4.0"
}
```

CLI 默认读取它来定位服务；也支持 `--base-url` 直接指定。进程已死的陈旧文件会被识别并清理。

### 4.2 统一响应信封（沿用现有契约）

```json
{"code": 0, "data": {...}, "message": ""}
```

CLI 对 Agent 的输出再包一层，保证**成功与失败同构、可直接 `json.loads`**：

```json
{"ok": true,  "data": {...}, "error": null, "meta": {"command": "status", "elapsed_ms": 12}}
{"ok": false, "data": null,  "error": {"kind": "http", "code": 404, "message": "..."}, "meta": {...}}
```

### 4.3 退出码（Agent 判断成败的唯一可靠依据）

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 运行时失败（服务返回业务错误、结果不合预期） |
| 2 | 用法错误（参数不对） |
| 3 | 服务不可达（未启动 / 端口不通 / 文件被清理） |

### 4.4 命令面

* 常用操作用**具名子命令**（`status` / `books` / `assets` / `health` …）
* 未覆盖的能力用**通用逃生口** `novel api GET /api/xxx`，保证不会因为缺一个命令就卡住 Agent

## 5. 分阶段实施

| 阶段 | 内容 | 状态 |
|---|---|---|
| **S1** | `packages/novel-cli` 落地：服务发现 + JSON 信封 + 退出码 + 具名命令 + `api` 逃生口 + `serve` | ✅ 完成 |
| **S2** | `packages/novel-core` 抽出：27 个模块（config/db/logging/migrations + 服务层整簇），`gui` 保留为兼容别名 | ✅ 完成 |
| **S3a** | `packages/novel-desktop` 落地：`server` / `router` / `launch` 迁入，`gui/` 保留物理兼容层 | ✅ 完成 |
| **S3b** | `gui/web`（前端源码 + dist）迁入 `novel-desktop` | ⏸ **评估后暂缓**（见下） |
| **S4** | 桌面端「Agent 接入」面板：服务地址 / `auth_mode` 令牌状态 / CLI 与 MCP JSON 一键复制 | ✅ 完成（含 v1.4.0 30 命令 + MCP 31 工具 / 5 资源 / 3 资源模板 / 3 提示词） |
| **S5** | 清理：`gui` 兼容别名退役，文档与 CI 切到新包名 | 待办 |

### 为什么 S3b 暂缓（2026-11-30 评估）

前端目录不是普通的源码目录，它同时是**打包源**：

```
desktop/sync_backend.py   gui/web/dist/ → desktop/backend/gui/web/dist/
desktop/main.js           Electron 按 backend/gui/web 的相对布局取文件
```

也就是说，**打包产物里的目录布局是 Electron 侧写死的**。物理搬目录必须同时改：
运行时路径解析（`config.WEB_DIR`）、打包映射（`sync_backend.py`）、
Electron 取文件路径（`main.js`）、CI 工作目录、dependabot 目录、打包测试断言。

而打包产物**本机无法验证**（没有 Electron 构建环境）。盲目搬的结果是：
源码态能跑、安装版白屏——比不搬更糟。

已做的安全前置（本可用，已加测试）：

* `config._resolve_web_dir()` **布局无关**：优先
  `packages/novel-desktop/src/novel_desktop/web`，回落 `gui/web`。
  将来真要搬时，运行时不需要「一刀切」改路径，且打包环境仍能找到 `gui/web`。
* `tests/test_web_dir_resolution.py` 用构造的两种布局锁定优先级与回落。

重启 S3b 的前置条件：能在真实 Electron 构建产物上跑一次安装包冒烟。

### 打包链路的实锤缺陷与修复（2026-12-01）

**缺陷**：三包拆分（S1/S2/S3a）把代码迁到 `packages/*/src` 后，
`desktop/sync_backend.py` **仍只同步 `gui/` 与 `scripts/`**。用包内自带的
embeddable Python 从 `desktop/backend` 启动，即安装版的真实启动方式：

```
File "backend/gui/launch.py", line 17, in <module>
from novel_desktop import launch as _impl
ModuleNotFoundError: No module named 'novel_desktop'
```

安装版会当场起不来（Electron 只显示"后端服务未能启动"）。同类问题还有
`pyproject.toml`：`config._find_project_root()` 与
`novel_desktop._find_repo_root()` 都要求它与 `gui/` / `scripts/` 同目录，
缺失即找不到项目根 → `GUI_DIR` / `SCRIPTS_DIR` 全部指错。

**修复**：

* `sync_backend.py` 新增 `RUNTIME_PACKAGES`（`novel-core`、`novel-desktop`）
  同步 `packages/*/src`，并把仓库根 `pyproject.toml` 作为项目根标记一并同步
* `sync_all(backend=..., with_python_win=...)` 可同步到临时目录（供测试）
* 新增 `_required_bundle_files()` 与 `check_layout()`：同步完立刻自检，
  缺关键文件就在打包阶段失败，而不是等用户装完发现白屏
* CLI 支持 `python desktop/sync_backend.py --check` 只校验已有产物

**验证**（此前"打包无法验证"的部分被打通）：

* `tests/test_packaging_layout.py`：同步到临时目录 → 断言关键文件齐备 →
  **子进程 `import gui.launch`**（当年 ModuleNotFoundError 的直接复现路径）→
  断言 `config.ROOT_DIR` 解析到 backend → corpus 只允许空目录壳
* 真机：用 `desktop/build/python-win/python.exe` 从 `desktop/backend` 启动，
  进程存活、`GET /` 返回 200 且含 script 标签（前端已托管）、
  `/api/health` 403 属 token 鉴权预期

**对 S3b 的影响**：打包布局现在**可自动验证**（同步 + 子进程导入 + 真机启动），
只剩"Electron 安装包本机打不出"这一条外部限制。S3b 从"无法验证"降为
"可验证后端、不可验证 Electron 壳"，重启成本明显下降。

### 当前结构（S3a 后）

```
novel-lab/
├─ packages/
│  ├─ novel-core/src/novel_core/        27 个模块  内核（零依赖）
│  ├─ novel-desktop/src/novel_desktop/   4 个模块  桌面壳（依赖 core）
│  └─ novel-cli/src/novel_cli/           6 个模块  Agent 端（纯 HTTP 客户端）
├─ gui/                                 桥接层 + 前端静态资源（gui/web）
│  ├─ __init__.py                       别名桥（26 个内核模块）
│  ├─ server.py / router.py / launch.py 物理兼容层（旧命令入口）
│  └─ web/                              前端源码 + 已提交的 dist
└─ tests/
```

### 可验证的边界（由测试守死）

| 守卫 | 位置 |
|---|---|
| 别名后 `gui.X is novel_core.X`（不是两份模块） | `test_core_package_boundaries.py` |
| 别名后 `gui.X is novel_desktop.X` + ROUTES 只有一份 | `test_desktop_package_boundaries.py` |
| 内核不得 import 桌面壳/终端端；桌面壳不得 import 终端端 | 上述两个文件 |
| 三包 pyproject 的依赖方向、console script、版本一致 | `test_package_metadata.py` |
| 内核/桌面壳零第三方依赖 | `test_stdlib_only.py`、两个 boundaries 文件 |


S2/S3 是纯搬运，必须**零行为变化**：每一步都以「全量测试通过 + 冒烟通过」为验收。

## 6. 兼容性

* 现有 `python novel.py <中文子命令>` **保留**，定位为开发/运维工具，不是 Agent 接口
* 现有 HTTP API 路径与信封**不变**，桌面端与 CLI 共用
* 现有测试全部继续有效；新增 CLI 契约测试独立成文件
