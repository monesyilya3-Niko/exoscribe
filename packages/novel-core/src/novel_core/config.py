"""GUI 自有配置：端口、批次大小、静态目录、路径解析。

只依赖标准库 + 项目内相对路径，不 import 任何第三方包，也不 import scripts/。
模型配置复用 ``scripts/model_config.py``（由 engine_adapter 统一接入）。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

_AGENT_TOKEN_LOCK = threading.Lock()


def _find_project_root(start: Path) -> Path:
    """定位项目根目录（含 pyproject.toml 与 gui/ 的那一层）。

    2026-11-30（双产品线拆分 S2）：原实现写死 ``Path(__file__).parent.parent``，
    一旦本模块被搬进 ``packages/novel-core/src/novel_core/``，深度变化会让
    ROOT_DIR 指到 ``packages/novel-core/src``，所有数据/资产/前端路径全部错位。
    改为向上查找标记文件，文件搬到哪一层都能找到根；安装成独立包时用
    ``NOVEL_LAB_HOME`` 显式指定。
    """
    env = os.environ.get("EXOSCRIBE_HOME") or os.environ.get("NOVEL_LAB_HOME")
    if env:
        candidate = Path(env).expanduser().resolve()
        if (candidate / "gui").is_dir() or (candidate / "pyproject.toml").is_file():
            return candidate
    for parent in [start, *start.parents]:
        if (parent / "pyproject.toml").is_file() and (parent / "gui").is_dir():
            return parent
    # 兜底：保持旧语义（调用方所在目录的父级），避免异常布局下直接崩
    return start.parent


# novel-lab 项目根目录（novel-lab/）
ROOT_DIR = _find_project_root(Path(__file__).resolve().parent)
# GUI 包根目录（novel-lab/gui/）
# 注意：**必须由 ROOT_DIR 推导**，不能用 ``Path(__file__).parent``——
# 本模块已搬到 packages/novel-core/src/novel_core/，与 gui/ 深度不同。
GUI_DIR = ROOT_DIR / "gui"
# scripts 目录（novel-lab/scripts/）
SCRIPTS_DIR = ROOT_DIR / "scripts"


def _resolve_web_dir() -> Path:
    """定位前端目录，**布局无关**（2026-11-30 为 S3b 铺路）。

    两种布局都要支持：
    - 历史/打包布局：``<root>/gui/web``（``desktop/sync_backend.py`` 把前端
      拷进安装包的 ``backend/gui/web/dist``，Electron 侧按这个相对布局取文件）
    - 三包布局：``<root>/packages/novel-desktop/src/novel_desktop/web``

    优先三包布局（存在即用），否则回落 ``gui/web``。这样将来把目录搬走时
    不必「一刀切」改运行时路径，也不会在打包环境里指到不存在的目录。
    """
    candidates = (
        ROOT_DIR / "packages" / "novel-desktop" / "src" / "novel_desktop" / "web",
        ROOT_DIR / "gui" / "web",
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]  # 都不存在时返回新布局路径，便于日志提示去建它


# 前端源码目录（三包布局优先，回落 gui/web）
WEB_DIR = _resolve_web_dir()
# 前端预构建产物目录
DIST_DIR = WEB_DIR / "dist"

# 默认服务端口；被占用时自动 +1。
DEFAULT_PORT = 8000
# 默认批次大小（字符数），单批文本不超过该值。
DEFAULT_BATCH_SIZE = 4000

def _data_dir_override() -> str:
    return (
        os.environ.get("EXOSCRIBE_DATA_DIR")
        or os.environ.get("NOVEL_LAB_DATA_DIR")
        or os.environ.get("XUAN_DATA_DIR")
        or ""
    ).strip()


def _user_data_dir() -> Path:
    r"""平台用户数据目录（桌面端运行时数据归宿）。

    - Windows: %LOCALAPPDATA%\暮冬念春
    - macOS: ~/Library/Application Support/暮冬念春
    - Linux: ~/.local/share/暮冬念春
    可经 EXOSCRIBE_DATA_DIR / NOVEL_LAB_DATA_DIR / XUAN_DATA_DIR 环境变量覆盖（测试/便携模式）。
    旧版 xuan 目录数据自动迁移（见 _migrate_legacy_state）。
    """
    override = _data_dir_override()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "暮冬念春"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "暮冬念春"
    return Path.home() / ".local" / "share" / "暮冬念春"


def _migrate_one(legacy: Path, dest: Path) -> None:
    """单项 legacy 迁移：合并补拷，永不删除目标已有文件。

    P0-1 修复（2026-09-29）：旧实现 ``dest 存在但无 marker → shutil.rmtree(dest)``
    在以下真实场景删用户数据——首次迁移中断后用户继续使用 App（新资产/报告写入
    dest），或 ``.migration-complete`` 丢失（dotfile 被清理工具误删），下次启动
    会把整个用户数据目录删掉再从陈旧 legacy 重拷。且第一项 ``(gui_state, target)``
    的 dest 就是用户数据根目录，一删全没。

    新语义：目标已存在的文件一律保留（用户新数据优先），只补拷缺失文件；
    中断/丢 marker 后重跑也是幂等合并，不删任何东西。
    """
    import shutil

    marker = dest / ".migration-complete"
    if marker.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    for src in legacy.rglob("*"):
        rel = src.relative_to(legacy)
        if rel.name == ".lock":
            continue  # 单实例锁含旧 PID，不迁移
        dst = dest / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        elif not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    marker.touch()


def _migrate_legacy_state(target: Path) -> None:
    """旧版数据迁移：ROOT_DIR 下的运行时数据 -> 用户数据目录（仅首次）。

    迁移映射（旧 -> 新）：
    - gui_state/ -> <user>/（STATE_ROOT 本体）
    - assets/ -> <user>/assets/
    - reports/ -> <user>/reports/
    - corpus/ -> <user>/corpus/
    - novel/ -> <user>/novel/
    - prompts/generated/ -> <user>/prompts/generated/
    - gui/state/ -> <user>/state_json/
    - 旧版 xuan 用户目录 -> 暮冬念春用户目录（改名迁移）
    目标已存在且标记完整则跳过对应项；失败不阻断启动，下次重试。
    标记机制：迁移成功后在 dest 内写 `.migration-complete`；迁移为幂等合并，
    中断或 marker 丢失后重跑只会补拷缺失文件，永不删除目标已有数据。
    """
    # 旧版 xuan 用户目录 -> 暮冬念春（品牌改名迁移）
    _old_xuan_dir = None
    if sys.platform == "win32":
        _base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        _old_xuan_dir = Path(_base) / "xuan"
    elif sys.platform == "darwin":
        _old_xuan_dir = Path.home() / "Library" / "Application Support" / "xuan"
    else:
        _old_xuan_dir = Path.home() / ".local" / "share" / "xuan"
    migrations = [
        (ROOT_DIR / "gui_state", target),
        (ROOT_DIR / "assets", target / "assets"),
        (ROOT_DIR / "reports", target / "reports"),
        (ROOT_DIR / "corpus", target / "corpus"),
        (ROOT_DIR / "novel", target / "novel"),
        (ROOT_DIR / "prompts" / "generated", target / "prompts" / "generated"),
        (ROOT_DIR / "gui" / "state", target / "state_json"),
    ]
    # xuan -> 暮冬念春：仅当未指定数据目录环境变量、旧目录存在、目标不存在时迁移
    if (
        not _data_dir_override()
        and _old_xuan_dir
        and _old_xuan_dir.is_dir()
        and _old_xuan_dir != target
        and not target.exists()
    ):
        migrations.append((_old_xuan_dir, target))
    for legacy, dest in migrations:
        if not legacy.is_dir():
            continue
        try:
            _migrate_one(legacy, dest)
        except OSError:
            pass  # 迁移失败不阻断启动，下次再试


def migrate_legacy_state(target: Path | None = None) -> None:
    """显式执行旧版运行时数据迁移（幂等合并，永不删除已有文件）。

    不在 ``import gui.config`` 时无条件执行，避免 CLI ``--help`` 或单测导入期产生
    磁盘写入副作用；由 ``GuiServer._start_inner()`` 与 ``gui.migrate.main()`` 调用。
    """
    if target is not None:
        _migrate_legacy_state(Path(target))
        return
    # 若测试通过 monkeypatch 重定向了 STATE_ROOT 或设置了数据目录环境变量，不自动搬运真实旧目录
    if _data_dir_override():
        return
    if STATE_ROOT != _USER_DATA_DIR:
        return
    _migrate_legacy_state(_USER_DATA_DIR)


# 运行时状态目录：只放**运行时产物**（SQLite 库 / WAL / SHM、单实例锁、备份）。
# 桌面端：%LOCALAPPDATA%\暮冬念春（Win）/ ~/Library/Application Support/暮冬念春（macOS）
#        / ~/.local/share/暮冬念春（Linux）；旧版 ROOT_DIR/gui_state 及旧版 xuan 目录在启动期迁移。
_USER_DATA_DIR = _user_data_dir()
STATE_ROOT = _USER_DATA_DIR

# 状态/资产落盘目录（用户数据目录，桌面端可写）。
# Windows Program Files 安装后程序目录只读，所有运行时写入必须走这里。
ASSETS_ROOT = _USER_DATA_DIR / "assets"

# 状态 JSON 副本目录：state_store 的 `gui_state_*.json` 降级副本落这里。
# 已迁移到用户数据目录（原 ROOT_DIR/gui/state 只读安装下不可写）。
#
# 【不入库】该目录被 .gitignore 整目录忽略（见 .gitignore「状态 JSON 副本目录」段）。
# 它是 SQLite（gui_state/index.db）的**派生镜像**，SQLite 才是任务状态的唯一权威来源；
# 跟踪派生数据会造成双真相源漂移与提交噪声，与「长期稳定可维护」相悖。
# 【机制保留】与 STATE_ROOT 分离，仅用于保留运行时 JSON 降级写入能力（库不可用/未初始化
# 时仍能落盘与读取），不改变任何代码逻辑；备份由 gui_state/*.bak-* 与 migrate backup 承担。
STATE_JSON_DIR = _USER_DATA_DIR / "state_json"

# SQLite 持久化库路径（Q1：gui_state/index.db）。
DB_PATH = STATE_ROOT / "index.db"
# 单实例锁文件（W09，P1）。
LOCK_PATH = STATE_ROOT / ".lock"

# Agent 访问令牌文件（2026-12-01，S4 补齐）。
#
# 背景：安装版桌面端启动时（`gui/launch.py --no-browser`）会生成一次性握手令牌，
# `/api/*` 必须携带 `X-Handshake-Token`——浏览器前端从 URL 里拿到它，所以界面正常。
# 但「Agent 接入」面板让用户跑 `novel health` 等命令，CLI 发的是 `X-Auth-Token`，
# 且桌面端**从不写 service.json**（只有 `novel serve` 写）：安装版上 Agent 根本连不上，
# 面板等于假功能。
#
# 方案：桌面/服务启动时为 Agent 生成**持久**令牌（第一次生成后复用），落在数据目录、
# 只允许当前用户读；`service.json` 里带上它，CLI 发现服务时自动读取。
# 服务端在握手模式下同时接受「浏览器握手头」与「Agent 令牌」两种凭据。
def agent_token_file() -> Path:
    """Agent 访问令牌文件路径（实时跟随 STATE_ROOT，避免导入期快照泄漏）。"""
    return STATE_ROOT / "agent-token"


def get_or_create_agent_token() -> str:
    """读取或生成 Agent 访问令牌（首次生成后持久复用，权限 0600）。

    生成失败（目录只读等）时退回进程内随机令牌：本次运行仍可被
    `service.json` 里的值使用，只是重启后失效——比直接不让 Agent 连接要好。
    """
    import secrets

    token_file = agent_token_file()

    def _read_existing() -> str:
        try:
            if token_file.is_file():
                return token_file.read_text(encoding="utf-8").strip()
        except OSError:
            pass
        return ""

    with _AGENT_TOKEN_LOCK:
        existing = _read_existing()
        if existing:
            return existing

        token = secrets.token_urlsafe(32)
        try:
            token_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(
                str(token_file),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(token)
            try:
                os.chmod(token_file, 0o600)  # Windows 上为放宽 ACL 的近似，失败无妨
            except OSError:
                pass
            return token
        except FileExistsError:
            for _ in range(10):
                winner = _read_existing()
                if winner:
                    return winner
                time.sleep(0.01)
        except OSError:
            pass
        return _read_existing() or token


# 资产索引扫描范围（阶段一），全部位于用户数据目录（运行时可写）。
REPORTS_DIR = _USER_DATA_DIR / "reports"      # 拆书报告 / 笔法分析 Markdown
CORPUS_DIR = _USER_DATA_DIR / "corpus"        # 已导入语料（*.txt）
CONFIG_DIR = ROOT_DIR / "config"        # 模型配置 models.json 等（只读，随包发布）
# 阶段二写作产出目录（预留，阶段一不扫描）。
NOVEL_DIR = _USER_DATA_DIR / "novel"
# 注入 prompt 可选落盘目录（W11）。
PROMPTS_DIR = _USER_DATA_DIR / "prompts" / "generated"

# 可选的端口环境变量覆盖（便于自动化测试 / 部署）。
_ENV_PORT = (os.environ.get("EXOSCRIBE_PORT") or os.environ.get("NOVEL_LAB_GUI_PORT") or "").strip()

# 可选访问令牌（纵深防御）：设置后所有 /api/* 请求须带 X-Auth-Token 头
# （SSE 的 EventSource 无法自定义头，额外接受 ?auth= 查询参数）。
# 未设置时维持本机免认证模型。参见 SECURITY.md。
API_TOKEN = (os.environ.get("EXOSCRIBE_TOKEN") or os.environ.get("NOVEL_LAB_TOKEN") or "").strip()


# 监听地址（服务端部署用）：默认 127.0.0.1 仅本机可见。
# 设为 0.0.0.0 等对外地址时，server 层会强制要求同时配置 NOVEL_LAB_TOKEN。
_ENV_HOST = (os.environ.get("EXOSCRIBE_HOST") or os.environ.get("NOVEL_LAB_HOST") or "").strip()


def resolve_host() -> str:
    """解析监听地址：环境变量 > 默认 127.0.0.1（仅本机）。"""
    return _ENV_HOST or "127.0.0.1"


def resolve_port(preferred: int | None = None) -> int:
    """解析最终端口：参数 > 环境变量 > settings.json > 默认值。L5：校验 1–65535。

    2026-11-29：补上 settings.json 回退。此前 ``update_settings`` 接受并写入
    ``port``，而这里只认参数/环境变量——设置页的「端口」因此是个只写不读的
    假开关（界面靠「需重启」chip 掩盖了这件事）。现在真正"重启后生效"。
    """
    if preferred is not None:
        port = int(preferred)
    elif _ENV_PORT.isdigit():
        port = int(_ENV_PORT)
    else:
        saved = _saved_settings().get("port")
        if isinstance(saved, int) and not isinstance(saved, bool) and 1 <= saved <= 65535:
            port = saved
        else:
            port = DEFAULT_PORT
    if not (1 <= port <= 65535):
        raise ValueError(f"端口超出有效范围 1-65535: {port}")
    return port


def batch_size_from_env() -> int:
    """批次大小：环境变量 > settings.json > 默认值。

    2026-11-29：此前只读环境变量，而 ``update_settings`` 是接受 ``batch_size``
    并写进 settings.json 的——**写了永远不生效**。设置页把它做成只读展示
    （配「需重启」chip + 环境变量提示），所以界面上看不出问题，但 API 这层
    是个假开关。现在补上 settings.json 回退，与 ``get_settings`` 展示的口径
    一致（它读的就是 settings.json）。

    注意：本函数被高频调用，读文件开销可忽略（几百字节）；解析失败一律回退
    默认值，绝不让配置错误变成启动失败。
    """
    raw = os.environ.get("NOVEL_LAB_GUI_BATCH_SIZE", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    saved = _saved_settings().get("batch_size")
    if isinstance(saved, int) and not isinstance(saved, bool) and saved > 0:
        return saved
    return DEFAULT_BATCH_SIZE


VALID_EXECUTION_MODES = ("auto", "agent_direct", "api_key")

_EXECUTION_MODE_ALIASES = {
    "auto": "auto",
    "agent": "agent_direct",
    "agent_direct": "agent_direct",
    "agent-direct": "agent_direct",
    "offline": "agent_direct",
    "local": "agent_direct",
    "api": "api_key",
    "api_key": "api_key",
    "api-key": "api_key",
    "external": "api_key",
}


def normalize_execution_mode(raw: object) -> str | None:
    """将执行模式字符串归一化为 auto / agent_direct / api_key；非法返回 None。"""
    if not isinstance(raw, str):
        return None
    return _EXECUTION_MODE_ALIASES.get(raw.strip().lower())


def resolve_execution_mode() -> str:
    """解析全局执行模式：环境变量 > settings.json > 默认 auto（每次实时求值）。

    - ``auto``：有可用外部 API Key 时走外部模型，无 Key 或熔断时切为 Agent 直接接管；
    - ``agent_direct``：全局强制纯 Agent 端模式（完全禁用外部模型，即使本地残留 Key 也不调用外部 API）；
    - ``api_key``：偏好外部模型 API。
    """
    env_raw = (
        os.environ.get("EXOSCRIBE_EXECUTION_MODE")
        or os.environ.get("NOVEL_LAB_EXECUTION_MODE")
        or ""
    ).strip()
    if env_raw:
        parsed_env = normalize_execution_mode(env_raw)
        if parsed_env is not None:
            return parsed_env
    saved = _saved_settings().get("execution_mode")
    parsed_saved = normalize_execution_mode(saved)
    if parsed_saved is not None:
        return parsed_saved
    return "auto"


def is_agent_direct_forced() -> bool:
    """是否已启用全局纯 Agent 端模式（禁止调用任何外部大模型 API）。"""
    return resolve_execution_mode() == "agent_direct"


def _saved_settings() -> dict:
    """读取 ``STATE_ROOT/settings.json``（惰性、失败即空）。

    刻意不 import ``gui.system_service``——它是上层，反向依赖会造成循环导入；
    这里只需要读一个小 JSON 文件。路径**每次实时求值**，跟随测试对
    ``config.STATE_ROOT`` 的重定向。
    """
    import json

    try:
        fp = STATE_ROOT / "settings.json"
        if not fp.is_file():
            return {}
        data = json.loads(fp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
