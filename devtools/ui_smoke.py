"""真机 UI 冒烟验收：起服务 → 真浏览器点一遍主工作台 → 收集 JS 报错与失败请求。

**为什么放在 devtools/ 而不是 scripts/**：
铁律三要求 `scripts/` 与 `gui/` 只准依赖 Python 标准库，而本脚本必须用
Playwright（第三方）驱动真 Chromium。它是**开发期验收工具**，不是运行时源码，
故放在与 `scripts/`、`gui/` 并列的 `devtools/`，不参与打包也不进运行时依赖图。
`tests/test_stdlib_only.py` 的扫描范围（RUNTIME_DIRS）不包含本目录，这是有意为之。

为什么需要它：
仓库已有 443 条前端单测（jsdom）+ 2810 条后端单测，但两者都**不渲染真实浏览器**。
jsdom 不跑真 CSS、不跑 ECharts canvas、不跑 Tiptap 的真实编辑行为，也看不见
「点进去白屏」「控制台一堆报错但测试全绿」这类缺陷——而这正是用户说的
「很多功能都是假的、根本用不了」的主要来源。

本脚本产出三类硬证据：
1. 每个工作台的 console error / pageerror 数量（0 才算过）
2. 失败的网络请求（4xx/5xx）
3. 关键 DOM 锚点是否真实渲染（不是空壳）

用法：
    python devtools/ui_smoke.py --port 8791              # 冒烟
    python devtools/ui_smoke.py --port 8791 --shots out  # 附带截图
退出码：0 全过，1 有失败。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 工作台 → (导航显示名, 内容锚点)
#
# ⚠️ 锚点硬规则（与 SUBTABS 同一条）：**绝不能是任何导航文案或页签名**。
# 左导航常驻页面，用导航文案当锚点必然命中 → 检查恒真。
# 历史教训：本文件初版用的是「写作」「高级」「资产」「系统」「设置」「帮助」「分析」
# 这类词——它们全是导航文案的子串（辅助写作/高级功能/资产库…），
# 于是顶层检查其实只证明了「导航渲染出来了」（2026-11-27 窄屏排查时发现）。
WORKBENCHES: list[dict[str, Any]] = [
    {"key": "home", "label": "首页", "anchor": "使用旅程"},
    {"key": "analysis", "label": "分析拆书", "anchor": "已导入书目"},
    {"key": "writing", "label": "辅助写作", "anchor": "沉浸创作室"},
    {"key": "quality", "label": "质量检验", "anchor": "章节路径（可选）"},
    {"key": "assets", "label": "资产库", "anchor": "声线卡"},
    {"key": "advanced", "label": "高级功能", "anchor": "题材蒸馏"},
    {"key": "system", "label": "系统", "anchor": "数据统计"},
    {"key": "settings", "label": "设置", "anchor": "界面偏好"},
    {"key": "help", "label": "帮助中心", "anchor": "新手上路"},
]

# 子页签：顶层能渲染 ≠ 子页签没坏。每条 (工作台, 页签文案, 内容锚点)。
#
# ⚠️ 锚点选择的硬规则：**锚点绝不能是该工作台的任一页签文案**。
# 页签栏本身就在页面上，用页签文案当锚点必然命中 → 检查恒真 → 虚假「全过」。
# 历史教训：本文件初版对分析页用了「原文」「进度」「批次」「结果」，
# 四个全是页签文案的子串，四条检查实际全是空转（2026-11-27 自查发现）。
# 现在的锚点一律取自各页签**正文里的独有文案**（见各条注释）。
# 断言时还会先剥离全局框架文字与本工作台全部页签文案，再判残余内容长度。
SUBTABS: list[dict[str, Any]] = [
    # 分析拆书（页签：导入/原文阅读/进度/批次明细/结果）
    {"workbench": "analysis", "tab": "导入", "anchor": "已导入书目"},
    {"workbench": "analysis", "tab": "原文阅读", "anchor": "请在左侧选择章节开始阅读"},
    {"workbench": "analysis", "tab": "进度", "anchor": ["还没有可查看的拆书进度", "运行离线量化拆解"]},
    {"workbench": "analysis", "tab": "批次明细", "anchor": "请先选择章节查看分析结果"},
    {"workbench": "analysis", "tab": "结果", "anchor": ["完成后在此查看结果", "尚未生成拆书结果"]},
    # 质量检验（页签：单章检查/全书质检/QC 综合/毒点避雷）
    {"workbench": "quality", "tab": "单章检查", "anchor": "还没有检查结果"},
    {"workbench": "quality", "tab": "全书质检", "anchor": "章节目录路径"},
    {"workbench": "quality", "tab": "QC 综合", "anchor": ["历史报告", "开始 QC"]},
    {"workbench": "quality", "tab": "毒点避雷", "anchor": "一键扫描毒点"},
    # 高级功能（页签：蒸馏/题材聚合/批量状态/资产编辑/平台适配）
    {"workbench": "advanced", "tab": "蒸馏", "anchor": "可蒸馏书目"},
    {"workbench": "advanced", "tab": "题材聚合", "anchor": "题材包预览"},
    {"workbench": "advanced", "tab": "批量状态", "anchor": "批量拆书状态"},
    {"workbench": "advanced", "tab": "资产编辑", "anchor": "资产 JSON 内容"},
    {"workbench": "advanced", "tab": "平台适配", "anchor": "多平台合规与签约诊断"},
    # 系统（页签：系统状态/版权合规/模型配置/设置）
    {"workbench": "system", "tab": "系统状态", "anchor": "数据统计"},
    {"workbench": "system", "tab": "版权合规", "anchor": "版权合规扫描"},
    {"workbench": "system", "tab": "模型配置", "anchor": "模型管理"},
    {"workbench": "system", "tab": "设置", "anchor": "系统设置"},
    # 辅助写作：需先切到「工坊流水线」才有这 9 个页签（默认是沉浸创作室）
    {"workbench": "writing", "mode": "工坊流水线", "tab": "资产注入", "anchor": "声线卡（必选）"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "AI 章节生成", "anchor": "选项目"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "单章质检打分", "anchor": "双维度打分"},
    # 注意：不能用「资产组装」——那是页签文案「拆书资产组装」的子串，会空转
    {"workbench": "writing", "mode": "工坊流水线", "tab": "拆书资产组装", "anchor": "多轮拆书"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "文风模型分析", "anchor": "风格分析"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "创作者企划中心", "anchor": "写作项目"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "去 AI 味实验室", "anchor": "全维度诊断与润色"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "灵感与毒点避雷工坊", "anchor": "起名工坊"},
    {"workbench": "writing", "mode": "工坊流水线", "tab": "小说精华数据库", "anchor": "精华工坊"},
]

# 功能流：不只是「页面渲染出来了」，而是**真点按钮、真出结果**。
# 这是「功能是不是假的」最直接的判据——渲染对但点了没反应，正是用户抱怨的那类。
SAMPLE_TEXT = (
    "这一刻，时间仿佛凝固了。林渊瞳孔猛然收缩，倒吸了一口凉气。\n"
    "“你竟然敢背叛我？”他嘴角勾起一抹玩味的笑意，眼中闪过一丝复杂的神色。\n"
    "命运的齿轮在这一刻悄然转动。人物内心充满了愤怒与悲伤，情绪无比激烈。\n"
    "不得不说，这个计划意味着我们将要面对前所未有的挑战。然而不仅如此，\n"
    "他深知，这不仅仅是一场战斗，更是一场关于尊严与信念的考验。"
)

FLOWS: list[dict[str, Any]] = [
    {
        "name": "单章质检出分",
        "workbench": "质量检验",
        "tab": "单章检查",
        "steps": [
            ("fill", "或粘贴章节正文", SAMPLE_TEXT),
            ("click", "检查"),
            ("wait_text", "不通过"),   # 该样本应判 FAIL；前端本地化渲染为「不通过」
            ("wait_text", "字数"),     # 12 维明细里必然有字数项，证明真的出了逐维结果
        ],
    },
    {
        "name": "题材聚合出预览",
        "workbench": "高级功能",
        "tab": "题材聚合",
        "steps": [
            ("click", "生成聚合预览"),
            ("wait_text", "聚合预览已生成"),
        ],
    },
    {
        "name": "毒点扫描出结论",
        "workbench": "质量检验",
        "tab": "毒点避雷",
        # 纯本地规则扫描：不烧 token、不联网，适合每次冒烟都跑。
        "steps": [
            # 该输入框此前无 label，2026-11-27 补了 aria-label；这里按 label 定位，
            # 顺带守护那条 a11y 修复不再被改回去。
            ("fill", "待检测的章节正文或剧情草稿", SAMPLE_TEXT),
            ("click", "一键扫描毒点"),
            # 命中或干净都必须给结论，不能点了没反应
            ("wait_any", ["检出问题清单", "干得漂亮"]),
        ],
    },
    {
        "name": "资产库打开详情",
        "workbench": "资产库",
        "tab": None,
        "steps": [
            ("click", "声线卡"),
            ("wait_text", "声线卡"),
            # 左侧导航也是 ListItemButton，必须排除（曾误点到「首页」跳回工作台）
            ("click_listitem", None),
            ("wait_text", "查看原始数据"),
        ],
    },
    {
        "name": "版权合规全量扫描",
        "workbench": "系统",
        "tab": "版权合规",
        "steps": [
            ("click", "全量扫描"),
            ("wait_text", "PASS"),
        ],
    },
    {
        # 真实数据路径：库里没书时跳过（不算失败），有书时走「打开书 → 点章节 → 读原文」。
        # 这条是唯一验证「书真的能打开、章节真的能读」的检查。
        "name": "打开书并读章节",
        "workbench": "分析拆书",
        "tab": "导入",
        "requires_books": True,
        "steps": [
            ("click_first_library_book", None),
            ("wait_regex", r"第\s*1\s*章"),          # 左侧章节列表出现
            ("click_regex_button", r"第\s*1\s*章"),  # 点第一章
            ("click_tab", "原文阅读"),
            ("wait_min_chars", 200),                 # 阅读区必须有实质正文
        ],
    },
    {
        # 守护「源文件丢失的书不该打出 404」：点它必须给可读提示，而不是静默失败。
        # 库里没有这类书时跳过。
        "name": "源文件丢失的书点开有提示",
        "workbench": "分析拆书",
        "tab": "导入",
        "requires_missing_books": True,
        "steps": [
            ("click_missing_book", None),
            ("wait_text", "源文件已被移动或删除"),
        ],
    },
    {
        # 导出是写操作里最容易「看起来能点、其实没产出文件」的一条。
        # 只在隔离模式跑（需要已播种的写作项目），断言真的产生了一个非空下载。
        "name": "全书导出真的产出文件",
        "workbench": "辅助写作",
        "tab": None,
        "requires_isolated": True,
        "steps": [
            ("click", "全书导出"),
            ("wait_text", "全书一键导出与排版生成"),
            # 点击与「等待下载」必须包在一起，否则下载事件早就过去了
            ("click_download", ("立即下载", 500)),
        ],
    },
    {
        # 离线量化拆解：全程本地（不烧 token、不联网），是拆书主链路里能安全自动化的一段。
        # 跑通说明「采样 → 量化 → Pass 投喂包」这条真链路可用。
        "name": "离线量化拆解跑通",
        "workbench": "分析拆书",
        "tab": "导入",
        "requires_books": True,
        "steps": [
            ("click_first_library_book", None),
            ("wait_regex", r"第\s*1\s*章"),
            ("click_tab", "进度"),
            ("click", "运行离线量化拆解"),
            ("wait_text", "离线接管拆书工作台"),
            ("wait_text", "第一步：选择拆书阶段"),
        ],
    },
    {
        # 写作台最核心的写入链路：选工程 → 写正文 → 保存并入库。
        # 只有隔离模式跑（会真的往写作项目里写文件）。
        "name": "写作台保存章节入库",
        "workbench": "辅助写作",
        "tab": None,
        "requires_isolated": True,
        "steps": [
            ("select_mui_option", ("当前小说", "冒烟工程")),
            ("type_into_editor", "林渊把刀往桌上一搁，铜钱滚了一地。\n“你数。”他说。\n掌柜的手停在半空。"),
            # 保存成功的提示是 Snackbar，autoHideDuration=3000ms——
            # 必须点完立刻轮询，慢一步就抓不到了（曾因此误判成失败）。
            ("click_and_wait_text", ("保存并入库", "已入库")),
        ],
    },
    {
        # 全书 QC：四层十二维，纯本地算法（不烧 token）。这是质检台最重的一条链路，
        # 也是「点了没反应」的高发区——它要等异步任务跑完才出总分。
        "name": "全书QC出总分",
        "workbench": "质量检验",
        "tab": "QC 综合",
        "requires_isolated": True,
        "steps": [
            ("fill", "章节目录路径", "冒烟工程"),
            ("click", "开始 QC"),
            # 总分出现即证明四层十二维真的跑完并回填了结果（异步任务，最长等 90s）
            ("wait_text_long", ("总分", 90_000)),
        ],
    },
    {
        # 平台合规检查：纯本地规则（字数/对白/禁忌），不烧 token。
        # 验证「选平台 → 贴正文 → 检查 → 出结论」这条投稿前的必经链路。
        "name": "平台合规检查出结论",
        "workbench": "高级功能",
        "tab": "平台适配",
        "steps": [
            ("fill", "章节正文", SAMPLE_TEXT),
            ("click", "检查合规性"),
            ("wait_any", ["合规检查结果", "合规", "不合规"]),
        ],
    },
    {
        # 命令面板（Ctrl+K）与 Alt+数字快捷键：用户高频的键盘路径，
        # 此前完全没在真机验过——「键盘按了没反应」最伤老用户。
        "name": "命令面板与快捷键",
        "workbench": "首页",
        "tab": None,
        "steps": [
            ("press_keys", "Control+k"),
            # 命令面板的搜索框只有 placeholder——inner_text 不含 input placeholder 属性，
            # 必须按 placeholder 定位（首版用文本断言，误判成「没打开」）。
            ("wait_placeholder", "搜索工作台或操作"),
            ("press_keys", "Escape"),
            ("wait_text_long", ("使用旅程", 15_000)),
            # Alt+4 = 质量检验（WORKBENCH_ORDER 第 4 项）
            ("press_keys", "Alt+4"),
            ("wait_text_long", ("章节路径（可选）", 15_000)),
            ("press_keys", "Alt+1"),
            ("wait_text_long", ("使用旅程", 15_000)),
        ],
    },
    {
        # 管理后台是唯一需要登录的工作台，此前完全没进过冒烟。
        # 隔离模式下管理员已在起服务前预置为已知密码（见 _prepare_admin_password）。
        "name": "管理后台登录可见仪表盘",
        "workbench": "管理后台",
        "tab": None,
        "requires_admin": True,
        "steps": [
            ("fill", "用户名", "admin"),
            ("fill", "密码", "{ADMIN_PW}"),
            # 按钮文案是「登 录」（中间一个空格，MUI 排版习惯），用正则容忍空白
            ("click_regex_button", r"登\s*录"),
            ("wait_text_long", ("系统仪表盘", 30_000)),
        ],
    },
    {
        # 模型配置错 = 整个应用不可用，但这条 CRUD 从没被真机验过。
        # 只在隔离模式跑（模型配置写盘，不碰真实 config）。
        "name": "模型管理新增可见",
        "workbench": "系统",
        "tab": "模型配置",
        "requires_isolated": True,
        "steps": [
            ("click", "添加模型"),
            ("fill", "模型 ID", "smoke-tmp"),
            ("fill", "显示名称", "冒烟临时模型"),
            ("fill", "Base URL", "http://127.0.0.1:9/v1"),
            ("fill", "模型名称", "smoke-model"),
            # 对话框提交按钮文案是「添加」（无空格，与登录按钮的「登 录」不同）
            ("click_and_wait_text", ("添加", "smoke-tmp")),
        ],
    },
]


# 表单可访问性审计：找出「用户能聚焦但读屏软件叫不出名字」的控件。
# 只查可聚焦元素（tabIndex >= 0）——MUI 每个 Select 内部都有一个
# 不可聚焦的原生 input（MuiSelect-nativeInput），它不是用户能碰的控件，
# 算进来会产生 4 条纯噪音。
A11Y_JS = """
() => {
  const out = [];
  const nodes = document.querySelectorAll(
    'input:not([type=hidden]), textarea, select, [contenteditable="true"]'
  );
  for (const el of nodes) {
    if (el.tabIndex < 0) continue;                       // 不可聚焦 → 不是用户控件
    if (el.closest('[aria-hidden="true"]')) continue;    // 明确对读屏隐藏
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;           // 视觉不可见
    const named = el.getAttribute('aria-label')
      || el.getAttribute('aria-labelledby')
      || el.getAttribute('title')
      || (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`))
      || el.closest('label');
    if (!named) {
      out.push((el.tagName.toLowerCase() + ' '
        + (el.getAttribute('type') || '')
        + ' ph=' + (el.getAttribute('placeholder') || '').slice(0, 30)).trim());
    }
  }
  return out;
}
"""


#: 切工作台的性能守卫：超过预算判失败，超过预警值只提示。
#: 实测基线（真实数据）：150–370ms；空库：150–250ms。留足余量避免抖动误报。
SWITCH_BUDGET_MS = 3_000
SWITCH_WARN_MS = 1_200


def _wait_anchor(page: Any, anchor: str, budget_ms: int = SWITCH_BUDGET_MS) -> int | None:
    """轮询等待锚点出现，返回耗时（ms）；超预算返回 None。"""
    import time as _time

    deadline = _time.perf_counter() + budget_ms / 1000
    while _time.perf_counter() < deadline:
        try:
            if anchor in page.inner_text("body"):
                return int((budget_ms / 1000 - (deadline - _time.perf_counter())) * 1000)
        except Exception:  # noqa: BLE001 - 页面切换瞬间可能取不到，重试即可
            pass
        page.wait_for_timeout(50)
    return None


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _wait_ready(port: int, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/api/overview"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - 固定本机地址
                if r.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.5)
    return False


# 全局框架文字（左导航 + 顶栏 + 版本号 + 全局状态提示）。判定子页签内容前必须剥掉，
# 否则「页面只要没白屏」就能通过，等于没检查。
CHROME_MARKERS = (
    "暮冬念春", "全功能工作台", "进阶", "搜索…", "Ctrl+K",
    "首页", "分析拆书", "辅助写作", "质量检验", "更多工具", "资产库", "高级功能",
    "系统", "设置", "管理后台", "帮助中心", "空闲", "请先导入书籍",
)


def _strip_chrome(text: str, tab_labels: list[str]) -> str:
    """剥掉全局框架文字、动态版本号与本组页签文案，返回残余正文（去掉全部空白后）。"""
    out = re.sub(r"\bv\d+\.\d+\.\d+\b", " ", text)
    for marker in CHROME_MARKERS:
        out = out.replace(marker, " ")
    for label in tab_labels:
        out = out.replace(label, " ")
    return "".join(out.split())


def _has_books(port: int) -> bool:
    """库里是否有已导入的书——决定依赖真实数据的流是跑还是跳过。"""
    try:
        with urllib.request.urlopen(  # noqa: S310 - 固定本机地址
            f"http://127.0.0.1:{port}/api/books", timeout=10,
        ) as r:
            data = json.loads(r.read().decode("utf-8")).get("data") or {}
            return int(data.get("total") or 0) > 0
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _prepare_admin_password(data_dir: str) -> str | None:
    """在**服务启动前**把管理员账号建好并设成已知密码。

    为什么必须前置：
    - 服务启动时会 ensure_initialized()，首次创建返回随机初始密码且只打到 stdout，
      冒烟拿不到；而且它会置 must_change_password=True，登录后会被强制改密。
    - 所以在这里先建账号、再用 change_password 把「必须改密」旗标清掉。
    返回可用密码；失败返回 None（管理后台流会 SKIP）。
    """
    script = (
        "import os, sys\n"
        "from gui import admin\n"
        "pw = admin.ensure_initialized()\n"
        "if pw is None:\n"
        "    print('EXISTS')\n"
        "    sys.exit(2)\n"
        "admin.change_password('admin', pw, 'SmokeAdmin#2026', '127.0.0.1')\n"
        "print('OK')\n"
    )
    env = dict(os.environ)
    env["XUAN_DATA_DIR"] = data_dir
    env["NOVEL_LAB_DATA_DIR"] = data_dir
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        r = subprocess.run(  # noqa: S603 - 固定解释器与本仓库模块
            [sys.executable, "-c", script],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"[ui-smoke] 管理员预置失败：{exc}")
        return None
    if "OK" in (r.stdout or ""):
        return "SmokeAdmin#2026"
    print(f"[ui-smoke] 管理员预置未成功（stdout={r.stdout!r} stderr={r.stderr[:200]!r}）")
    return None


def _seed_isolated(port: int) -> None:
    """隔离模式播种：导入一本内置示例语料，并建一个写作项目 + 写一章。

    这样「导出下载」这类**写操作**功能流才有真实数据可操作；
    全部落在临时目录里，不碰用户真实数据。
    """
    def _post(path: str, body: dict) -> tuple[int, str]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as e:
            return 0, str(e)

    def _get(path: str) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(  # noqa: S310
                f"http://127.0.0.1:{port}{path}", timeout=30,
            ) as r:
                return r.status, r.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as e:
            return 0, str(e)

    # 1) 导入一本内置示例（先查清单，取第一个）
    st, body = _get("/api/samples")
    sample = None
    if st == 200:
        for s in (json.loads(body).get("data") or {}).get("samples") or []:
            sample = s.get("name")
            break
    if sample:
        code, _ = _post("/api/samples/import", {"name": sample})
        print(f"[ui-smoke] 播种：导入示例 {sample} -> {code}")

    # 2) 建写作项目 + 写一章（供导出流使用）
    code, _ = _post("/api/writing/projects", {"name": "冒烟工程"})
    print(f"[ui-smoke] 播种：新建写作项目 -> {code}")
    chapter = (
        "第1章 试锋\n\n"
        "林渊把刀往桌上一搁。\n“钱呢？”\n掌柜的没抬头，手指在算盘上拨了两下：“三百文，少一个子儿都不卖。”\n"
        "林渊笑了，从怀里摸出个布包，往桌上一抖。铜钱滚了一地，有两枚掉进了砖缝。\n“你数。”他说。\n"
    )
    code, _ = _post("/api/writing/chapters", {
        "project": "冒烟工程", "chapter_no": 1, "title": "第1章 试锋", "content": chapter,
    })
    print(f"[ui-smoke] 播种：写入第 1 章 -> {code}")

    # 3) 造一本「源文件丢失」的书，让那条流真的能跑而不是永远 SKIP。
    #    做法：写一个临时 txt → 导入 → 删掉源文件。
    #    这条流守的是「书不会从列表里静默消失、且明说源文件没了」，
    #    一直跳过等于没测。
    try:
        tmp_dir = Path(tempfile.mkdtemp(prefix="smoke-src-"))
        src = tmp_dir / "冒烟-源文件会消失.txt"
        src.write_text(
            "第1章 空街\n\n雨停了。街上没有人。\n\n第2章 门\n\n门开着，屋里没有灯。\n",
            encoding="utf-8",
        )
        code, body = _post("/api/import", {"path": str(src)})
        print(f"[ui-smoke] 播种：导入待删源书 -> {code}")
        if code == 200:
            src.unlink(missing_ok=True)
            print("[ui-smoke] 播种：已删除源文件（制造 source_missing）")
    except (OSError, ValueError) as exc:  # 播种失败不该让整轮冒烟崩
        print(f"[ui-smoke] 播种源文件丢失书失败（该流会 SKIP）: {exc}")


def _has_missing_books(port: int) -> bool:
    """库里是否存在「源文件已丢失」的书——决定该流的跑/跳。"""
    try:
        with urllib.request.urlopen(  # noqa: S310 - 固定本机地址
            f"http://127.0.0.1:{port}/api/books", timeout=10,
        ) as r:
            data = json.loads(r.read().decode("utf-8")).get("data") or {}
            return any(b.get("source_missing") for b in (data.get("books") or []))
    except (urllib.error.URLError, OSError, ValueError):
        return False


def run(port: int, shots_dir: str | None, isolated: bool = False) -> int:
    from playwright.sync_api import sync_playwright

    if not _port_free(port):
        print(f"[ui-smoke] 端口 {port} 被占用，请换一个 --port", file=sys.stderr)
        return 1

    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")

    # 隔离模式：把数据目录指到临时目录（XUAN_DATA_DIR），
    # 这样就能安全地跑**写操作**（新建作品、保存章节、导出）而不碰用户真实数据。
    tmpdir: str | None = None
    admin_pw: str | None = None
    if isolated:
        import tempfile
        tmpdir = tempfile.mkdtemp(prefix="novellab_uismoke_")
        env["XUAN_DATA_DIR"] = tmpdir
        env["NOVEL_LAB_DATA_DIR"] = tmpdir
        print(f"[ui-smoke] 隔离数据目录：{tmpdir}")
        # 必须在起服务之前建管理员（服务启动时才会做一次性初始化）
        admin_pw = _prepare_admin_password(tmpdir)

    proc = subprocess.Popen(  # noqa: S603 - 固定解释器与本仓库模块
        [sys.executable, "-m", "gui.launch", "--port", str(port), "--server"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    failures: list[str] = []
    report: list[dict[str, Any]] = []
    try:
        if not _wait_ready(port):
            print("[ui-smoke] 服务未能就绪", file=sys.stderr)
            return 1

        outdir = Path(shots_dir) if shots_dir else None
        if outdir:
            outdir.mkdir(parents=True, exist_ok=True)

        # 隔离模式下先播种：导入一本内置示例 + 建一个写作项目并写一章，
        # 这样「导出下载」这类写操作流才有真实数据可操作。
        if isolated:
            _seed_isolated(port)

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            console_errors: list[str] = []
            page_errors: list[str] = []
            failed_requests: list[str] = []
            # 浏览器会把任何 4xx 响应记成 console.error（"Failed to load resource"）。
            # 我们对「预期内的 4xx」（如登录前 /api/admin/me 的 401）做了白名单，
            # 这里记下条数，评估 console 时抵消掉同样数量的泛化网络错误。
            expected_net_errors = [0]

            def _on_console(m: Any) -> None:
                if m.type == "error":
                    console_errors.append(m.text)

            page.on("console", _on_console)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            def _on_response(resp: Any) -> None:
                if resp.status < 400 or "/api/" not in resp.url:
                    return
                # 登录前探测 /api/admin/me 拿 401 是**预期行为**（未登录），
                # 把它算成失败会让管理后台流永远红。只放行这一条。
                if resp.status == 401 and resp.url.rstrip("/").endswith("/api/admin/me"):
                    expected_net_errors[0] += 1
                    return
                failed_requests.append(f"{resp.status} {resp.url}")

            def _real_console_errors() -> list[str]:
                """扣掉与白名单 4xx 对应的泛化网络错误后，真正需要关注的 console 错误。"""
                out: list[str] = []
                budget = expected_net_errors[0]
                for msg in console_errors:
                    if "Failed to load resource" in msg and budget > 0:
                        budget -= 1
                        continue
                    out.append(msg)
                return out

            page.on("response", _on_response)

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=60_000)

            # 首启向导（onboarding）会在全新库/新浏览器配置下弹出并**挡住全屏交互**。
            # 冒烟要测的是工作台本身，先把向导关掉；关不掉就说明它确实卡住了页面，记为失败线索。
            try:
                wizard = page.get_by_role("dialog").filter(has_text="跳过")
                if wizard.count() > 0:
                    page.get_by_role("button", name="跳过", exact=False).first.click(timeout=5_000)
                    page.wait_for_timeout(600)
                    print("[ui-smoke] 已关闭首启向导")
            except Exception:  # noqa: BLE001 - 关不掉不致命，后续交互会暴露真实问题
                pass

            for wb in WORKBENCHES:
                console_errors.clear()
                page_errors.clear()
                failed_requests.clear()

                row: dict[str, Any] = {"workbench": wb["key"], "ok": True, "issues": []}
                try:
                    # 左导航按可访问名点击；找不到则回退到 Alt+数字快捷键之外再判定失败
                    nav = page.get_by_role("button", name=wb["label"], exact=False).first
                    if nav.count() == 0:
                        nav = page.get_by_text(wb["label"], exact=True).first
                    nav.click(timeout=8_000)
                    # 性能守卫：切工作台的目标是「锚点出现」，不是固定睡 1.2s。
                    # 用轮询测量真实耗时，超阈值判失败——防止将来引入
                    # 重复请求 / O(n²) 渲染却没人发现（实测基线 150–370ms）。
                    switch_ms = _wait_anchor(page, wb["anchor"], budget_ms=SWITCH_BUDGET_MS)
                    row["switch_ms"] = switch_ms
                    if switch_ms is None:
                        row["ok"] = False
                        row["issues"].append(
                            f"切换超时：{SWITCH_BUDGET_MS}ms 内锚点未出现（性能退化？）")
                    elif switch_ms > SWITCH_WARN_MS:
                        row["issues"].append(f"切换偏慢：{switch_ms}ms（基线 150–370ms）")

                    body_text = page.inner_text("body")
                    if wb["anchor"] not in body_text:
                        row["ok"] = False
                        row["issues"].append(f"锚点未渲染：期望页面上出现「{wb['anchor']}」")
                    if len(body_text.strip()) < 40:
                        row["ok"] = False
                        row["issues"].append(f"页面近乎空白（正文 {len(body_text)} 字符）")
                    # 可访问性：能聚焦却叫不出名字的控件 = 读屏用户无法使用
                    unnamed = page.evaluate(A11Y_JS)
                    if unnamed:
                        row["ok"] = False
                        row["issues"].append(
                            f"无名称的可聚焦控件 ×{len(unnamed)}：{unnamed[:4]}"
                        )
                except Exception as exc:  # noqa: BLE001 - 冒烟脚本要把任何异常记成一条失败
                    row["ok"] = False
                    row["issues"].append(f"进入工作台失败：{type(exc).__name__}: {exc}")

                real_console = _real_console_errors()
                if real_console:
                    row["ok"] = False
                    row["issues"].append(f"console.error ×{len(real_console)}：{real_console[:3]}")
                if page_errors:
                    row["ok"] = False
                    row["issues"].append(f"未捕获异常 ×{len(page_errors)}：{page_errors[:3]}")
                if failed_requests:
                    row["ok"] = False
                    row["issues"].append(f"失败请求 ×{len(failed_requests)}：{failed_requests[:5]}")

                if outdir:
                    page.screenshot(path=str(outdir / f"{wb['key']}.png"), full_page=False)

                report.append(row)
                if not row["ok"]:
                    failures.append(wb["key"])
                print(f"[ui-smoke] {wb['label']:<8} {'OK' if row['ok'] else 'FAIL'} "
                      + ("" if row["ok"] else " | " + " ; ".join(row["issues"])))

                # —— 深入该工作台的子页签 ——
                for spec in (s for s in SUBTABS if s["workbench"] == wb["key"]):
                    console_errors.clear()
                    page_errors.clear()
                    failed_requests.clear()
                    sub: dict[str, Any] = {
                        "workbench": wb["key"], "tab": spec["tab"], "ok": True, "issues": [],
                    }
                    try:
                        # 有些工作台要先切模式（写作台默认是沉浸创作室，流水线页签才可见）
                        if spec.get("mode"):
                            page.get_by_role("tab", name=spec["mode"], exact=False).first.click(timeout=8_000)
                            page.wait_for_timeout(1_000)
                        tab = page.get_by_role("tab", name=spec["tab"], exact=False).first
                        if tab.count() == 0:
                            sub["ok"] = False
                            sub["issues"].append(f"找不到页签「{spec['tab']}」")
                        else:
                            tab.click(timeout=8_000)
                            page.wait_for_timeout(1_000)
                            text = page.inner_text("body")
                            labels = [s["tab"] for s in SUBTABS if s["workbench"] == wb["key"]]
                            residual = _strip_chrome(text, labels)
                            # 剥掉框架与页签文案后，仍必须有实质内容——这是「不空转」的关键
                            if len(residual) < 8:
                                sub["ok"] = False
                                sub["issues"].append(
                                    f"剥离框架/页签文案后内容仅 {len(residual)} 字符：{residual!r}"
                                )
                            anchor = spec.get("anchor")
                            if anchor:
                                # anchor 可以是字符串或字符串列表（同一页签在「空态/有数据」
                                # 两种状态下文案不同，任一命中即算渲染正常）
                                candidates = anchor if isinstance(anchor, list) else [anchor]
                                if not any(a in text for a in candidates):
                                    sub["ok"] = False
                                    sub["issues"].append(f"锚点未渲染：期望任一 {candidates}")
                            if len(text.strip()) < 40:
                                sub["ok"] = False
                                sub["issues"].append(f"页签近乎空白（{len(text)} 字符）")
                    except Exception as exc:  # noqa: BLE001
                        sub["ok"] = False
                        sub["issues"].append(f"切换失败：{type(exc).__name__}: {exc}")

                    real_console = _real_console_errors()
                    if real_console:
                        sub["ok"] = False
                        sub["issues"].append(f"console.error ×{len(real_console)}：{real_console[:3]}")
                    if page_errors:
                        sub["ok"] = False
                        sub["issues"].append(f"未捕获异常 ×{len(page_errors)}：{page_errors[:3]}")
                    if failed_requests:
                        sub["ok"] = False
                        sub["issues"].append(f"失败请求 ×{len(failed_requests)}：{failed_requests[:5]}")

                    if outdir and sub["ok"]:
                        page.screenshot(
                            path=str(outdir / f"{wb['key']}__{spec['tab']}.png"), full_page=False,
                        )

                    report.append(sub)
                    if not sub["ok"]:
                        failures.append(f"{wb['key']}/{spec['tab']}")
                    print(f"[ui-smoke]   └ {spec['tab']:<8} {'OK' if sub['ok'] else 'FAIL'} "
                          + ("" if sub["ok"] else " | " + " ; ".join(sub["issues"])))

            # —— 功能流：真点按钮、真出结果（必须在关浏览器之前） ——
            for flow in FLOWS:
                console_errors.clear()
                page_errors.clear()
                failed_requests.clear()
                row_f: dict[str, Any] = {"flow": flow["name"], "ok": True, "issues": []}

                # 真实数据前置条件：不满足就跳过（跳过不算失败，但会明说）
                if flow.get("requires_books") and not _has_books(port):
                    print(f"[ui-smoke] ≡ {flow['name']:<12} SKIP（库里没有书）")
                    report.append({"flow": flow["name"], "ok": True, "skipped": True})
                    continue
                if flow.get("requires_missing_books") and not _has_missing_books(port):
                    print(f"[ui-smoke] ≡ {flow['name']:<12} SKIP（库里没有源文件丢失的书）")
                    report.append({"flow": flow["name"], "ok": True, "skipped": True})
                    continue
                if flow.get("requires_isolated") and not isolated:
                    print(f"[ui-smoke] ≡ {flow['name']:<12} SKIP（需要 --isolated 才跑写操作）")
                    report.append({"flow": flow["name"], "ok": True, "skipped": True})
                    continue
                if flow.get("requires_admin") and not admin_pw:
                    print(f"[ui-smoke] ≡ {flow['name']:<12} SKIP（管理员未预置）")
                    report.append({"flow": flow["name"], "ok": True, "skipped": True})
                    continue

                try:
                    page.get_by_role("button", name=flow["workbench"], exact=False).first.click(timeout=8_000)
                    page.wait_for_timeout(900)
                    if flow.get("tab"):
                        page.get_by_role("tab", name=flow["tab"], exact=False).first.click(timeout=8_000)
                        page.wait_for_timeout(900)
                    for step in flow["steps"]:
                        kind = step[0]
                        if kind == "fill":
                            value = step[2]
                            if value == "{ADMIN_PW}":
                                value = admin_pw or ""
                            page.get_by_label(step[1], exact=False).first.fill(value)
                        elif kind == "fill_placeholder":
                            page.get_by_placeholder(step[1], exact=False).first.fill(step[2])
                        elif kind == "click":
                            page.get_by_role("button", name=step[1], exact=False).first.click(timeout=8_000)
                            page.wait_for_timeout(2_500)
                        elif kind == "click_listitem":
                            # 资产库列表项：左侧导航同样用 ListItemButton（带 data-testid=nav-*），
                            # 必须排除，否则会误点「首页」跳回工作台而不是打开资产详情。
                            item = page.locator(
                                '.MuiListItemButton-root:not([data-testid^="nav-"])',
                            ).first
                            item.click(timeout=8_000)
                            page.wait_for_timeout(2_500)
                        elif kind == "click_first_library_book":
                            # 「已导入书目」里的书是 role=button 的 Box。
                            # 必须跳过「源文件丢失」的书：它点开必然 404（那是另一条
                            # 已修的 UX 路径，不该混进这条「书能不能读」的检查里）。
                            books = page.get_by_role("button").filter(
                                has_not_text="源文件丢失",
                            ).filter(has_text="待拆").or_(
                                page.get_by_role("button").filter(
                                    has_not_text="源文件丢失",
                                ).filter(has_text="已拆"),
                            )
                            target = books.first
                            if target.count() == 0:
                                raise RuntimeError("书单里没有可打开的（源文件在的）书")
                            target.click(timeout=8_000)
                            page.wait_for_timeout(3_000)
                        elif kind == "click_missing_book":
                            miss = page.get_by_role("button").filter(has_text="源文件丢失").first
                            if miss.count() == 0:
                                raise RuntimeError("书单里没有「源文件丢失」的书")
                            miss.click(timeout=8_000)
                            page.wait_for_timeout(2_000)
                        elif kind == "wait_regex":
                            page.wait_for_timeout(1_500)
                            if not re.search(step[1], page.inner_text("body")):
                                row_f["ok"] = False
                                row_f["issues"].append(f"页面未匹配正则 {step[1]}")
                        elif kind == "click_regex_button":
                            page.get_by_role("button", name=re.compile(step[1])).first.click(timeout=8_000)
                            page.wait_for_timeout(2_500)
                        elif kind == "click_tab":
                            page.get_by_role("tab", name=step[1], exact=False).first.click(timeout=8_000)
                            page.wait_for_timeout(2_500)
                        elif kind == "select_mui_option":
                            # MUI Select 不是原生 <select>，只能点开下拉再点选项
                            field_label, option = step[1]
                            page.get_by_label(field_label, exact=False).first.click(timeout=8_000)
                            page.wait_for_timeout(600)
                            page.get_by_role("option", name=option, exact=False).first.click(timeout=8_000)
                            page.wait_for_timeout(2_000)
                        elif kind == "press_keys":
                            # 键盘路径：Ctrl+K 命令面板、Alt+N 切工作台等。
                            # 先点 body 保证焦点不在某个输入框（有的快捷键会主动让路）。
                            page.locator("body").click(position={"x": 5, "y": 5})
                            page.wait_for_timeout(200)
                            page.keyboard.press(step[1])
                            page.wait_for_timeout(800)
                        elif kind == "type_into_editor":
                            editor = page.locator("[contenteditable='true']").first
                            editor.click(timeout=8_000)
                            page.wait_for_timeout(300)
                            page.keyboard.type(step[1], delay=8)
                            page.wait_for_timeout(500)
                        elif kind == "click_and_wait_text":
                            # 用于只在 Snackbar 里出现一下的瞬时反馈（默认 3s 就消失）。
                            # 点完立刻轮询，最多等 3 秒，抓到即过。
                            btn_name, expect = step[1]
                            page.get_by_role("button", name=btn_name, exact=False).first.click(timeout=8_000)
                            seen = False
                            for _ in range(30):
                                if expect in page.inner_text("body"):
                                    seen = True
                                    break
                                page.wait_for_timeout(100)
                            if not seen:
                                row_f["ok"] = False
                                row_f["issues"].append(f"点击「{btn_name}」后 3 秒内没出现「{expect}」")
                        elif kind == "wait_min_chars":
                            page.wait_for_timeout(2_000)
                            body = _strip_chrome(page.inner_text("body"), [])
                            if len(body) < int(step[1]):
                                row_f["ok"] = False
                                row_f["issues"].append(
                                    f"正文只有 {len(body)} 字符（要求 ≥{step[1]}）——阅读区可能是空的"
                                )
                        elif kind == "click_download":
                            btn_name, min_bytes = step[1]
                            try:
                                with page.expect_download(timeout=45_000) as dl_info:
                                    page.get_by_role(
                                        "button", name=btn_name, exact=False,
                                    ).first.click(timeout=8_000)
                                dl = dl_info.value
                            except Exception as exc:  # noqa: BLE001
                                row_f["ok"] = False
                                row_f["issues"].append(f"没有触发下载：{type(exc).__name__}: {exc}")
                                break
                            path = dl.path()
                            size = os.path.getsize(path) if path else 0
                            if size < int(min_bytes):
                                row_f["ok"] = False
                                row_f["issues"].append(
                                    f"导出文件只有 {size} 字节（要求 ≥{min_bytes}）——约等于空文件"
                                )
                        elif kind == "wait_text_long":
                            # 异步任务（如全书 QC）需要轮询等待，给定上限
                            text_key, budget_ms = step[1]
                            waited = 0
                            ok_seen = False
                            while waited < int(budget_ms):
                                if text_key in page.inner_text("body"):
                                    ok_seen = True
                                    break
                                page.wait_for_timeout(1_000)
                                waited += 1_000
                            if not ok_seen:
                                row_f["ok"] = False
                                row_f["issues"].append(
                                    f"{int(budget_ms)//1000}s 内没等到「{text_key}」——任务可能卡住或没回填"
                                )
                        elif kind == "wait_placeholder":
                            # placeholder 不是 innerText，只能按属性定位
                            page.wait_for_timeout(600)
                            loc = page.get_by_placeholder(step[1], exact=False)
                            if loc.count() == 0 or not loc.first.is_visible():
                                row_f["ok"] = False
                                row_f["issues"].append(f"没有可见的输入框，placeholder 含「{step[1]}」")
                        elif kind == "wait_text":
                            page.wait_for_timeout(1_500)
                            if step[1] not in page.inner_text("body"):
                                row_f["ok"] = False
                                row_f["issues"].append(f"结果里没有出现「{step[1]}」")
                        elif kind == "wait_any":
                            page.wait_for_timeout(1_500)
                            body = page.inner_text("body")
                            if not any(t in body for t in step[1]):
                                row_f["ok"] = False
                                row_f["issues"].append(
                                    f"结果里没有出现任一预期结论 {step[1]}"
                                )
                        else:
                            raise ValueError(f"未知步骤类型：{kind}")
                except Exception as exc:  # noqa: BLE001
                    row_f["ok"] = False
                    row_f["issues"].append(f"流程失败：{type(exc).__name__}: {exc}")

                real_console = _real_console_errors()
                if real_console:
                    row_f["ok"] = False
                    row_f["issues"].append(f"console.error ×{len(real_console)}：{real_console[:3]}")
                if page_errors:
                    row_f["ok"] = False
                    row_f["issues"].append(f"未捕获异常 ×{len(page_errors)}：{page_errors[:3]}")
                if failed_requests:
                    row_f["ok"] = False
                    row_f["issues"].append(f"失败请求 ×{len(failed_requests)}：{failed_requests[:5]}")

                if outdir:
                    page.screenshot(path=str(outdir / f"flow__{flow['name']}.png"), full_page=True)
                report.append(row_f)
                if not row_f["ok"]:
                    failures.append(f"flow:{flow['name']}")
                print(f"[ui-smoke] ≡ {flow['name']:<12} {'OK' if row_f['ok'] else 'FAIL'} "
                      + ("" if row_f["ok"] else " | " + " ; ".join(row_f["issues"])))

            # —— 窄窗口布局检查 ——
            # 此前所有检查都在 1440×900 下跑，窗口一缩就没人验过。
            # 判据：内容区不得出现横向溢出（scrollWidth 明显超出视口），
            # 且各工作台的关键锚点仍然可见。横向溢出是实打实的布局崩坏。
            NARROW_W, NARROW_H = 820, 640
            # 先整页刷新：前面若某个流失败时留下了打开的对话框，
            # 遮罩会把窄屏检查整片挡住，造成 9 条连锁假失败。
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=60_000)
            page.wait_for_timeout(800)
            try:
                wiz = page.get_by_role("dialog").filter(has_text="跳过")
                if wiz.count() > 0:
                    page.get_by_role("button", name="跳过", exact=False).first.click(timeout=5_000)
                    page.wait_for_timeout(400)
            except Exception:  # noqa: BLE001 - 关不掉不影响后续判断
                pass
            page.set_viewport_size({"width": NARROW_W, "height": NARROW_H})
            page.wait_for_timeout(800)
            for wb in WORKBENCHES:
                console_errors.clear()
                page_errors.clear()
                failed_requests.clear()
                row_n: dict[str, Any] = {
                    "workbench": wb["key"], "viewport": f"{NARROW_W}x{NARROW_H}",
                    "ok": True, "issues": [],
                }
                try:
                    # 窄屏下导航收进抽屉，先按汉堡菜单打开
                    burger = page.get_by_role("button", name="打开导航")
                    if burger.count() == 0:
                        burger = page.get_by_role("button", name=re.compile("导航|菜单"))
                    if burger.count() > 0:
                        burger.first.click(timeout=5_000)
                        page.wait_for_timeout(500)

                    # 简洁模式下「资产库 / 高级功能」收在可折叠的「更多工具」组里，
                    # 直接找会找不到——先展开分组再点（这是设计，不是缺陷）。
                    nav_item = page.get_by_role("button", name=wb["label"], exact=False)
                    if nav_item.count() == 0:
                        more = page.get_by_role("button", name="更多工具", exact=False)
                        if more.count() > 0:
                            more.first.click(timeout=5_000)
                            page.wait_for_timeout(500)
                            nav_item = page.get_by_role("button", name=wb["label"], exact=False)
                    nav_item.first.click(timeout=8_000)
                    page.wait_for_timeout(1_000)
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(400)

                    metrics = page.evaluate(
                        """() => ({
                            scrollW: document.documentElement.scrollWidth,
                            clientW: document.documentElement.clientWidth,
                            bodyW: document.body.scrollWidth,
                        })""",
                    )
                    overflow = max(metrics["scrollW"], metrics["bodyW"]) - metrics["clientW"]
                    if overflow > 4:
                        row_n["ok"] = False
                        row_n["issues"].append(
                            f"窄屏横向溢出 {overflow}px（内容宽 {max(metrics['scrollW'], metrics['bodyW'])} "
                            f"> 视口 {metrics['clientW']}）"
                        )
                    if wb["anchor"] not in page.inner_text("body"):
                        row_n["ok"] = False
                        row_n["issues"].append(f"窄屏下锚点不可见：「{wb['anchor']}」")
                except Exception as exc:  # noqa: BLE001
                    row_n["ok"] = False
                    row_n["issues"].append(f"窄屏进入失败：{type(exc).__name__}: {exc}")

                real_console = _real_console_errors()
                if real_console:
                    row_n["ok"] = False
                    row_n["issues"].append(f"console.error ×{len(real_console)}：{real_console[:2]}")
                if page_errors:
                    row_n["ok"] = False
                    row_n["issues"].append(f"未捕获异常 ×{len(page_errors)}：{page_errors[:2]}")

                report.append(row_n)
                if not row_n["ok"]:
                    failures.append(f"narrow:{wb['key']}")
                print(f"[ui-smoke] ⇤ {wb['label']:<8} {'OK' if row_n['ok'] else 'FAIL'} "
                      + ("" if row_n["ok"] else " | " + " ; ".join(row_n["issues"])))

            browser.close()

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(json.dumps({"report": report, "failures": failures}, ensure_ascii=False, indent=2))
    if failures:
        print(f"[ui-smoke] 失败工作台：{failures}", file=sys.stderr)
        return 1
    print("[ui-smoke] 全部工作台通过")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="真机 UI 冒烟验收")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--shots", default=None, help="截图输出目录（可选）")
    ap.add_argument("--isolated", action="store_true",
                    help="用临时数据目录（XUAN_DATA_DIR）并播种示例，安全跑写操作流（导出等）")
    args = ap.parse_args(argv)
    return run(args.port, args.shots, args.isolated)


if __name__ == "__main__":
    raise SystemExit(main())
