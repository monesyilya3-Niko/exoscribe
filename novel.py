#!/usr/bin/env python3
"""
novel-lab CLI 统一入口 — 一条命令覆盖全部工作流

用法:
  novel 分析 <book.txt> --genre xxx           # 一键拆书+拆书报告+笔法报告
  novel 拆书 <book.txt> --genre xxx           # 拆书（pipeline）
  novel 批量 <corpus目录> --genre xxx [--report]  # 批量拆书
  novel 聚合 --genre xxx                      # Pass5 题材包（需≥3本）
  novel 蒸馏 --genre xxx [--books a b c]      # 跨书蒸馏四类资产（需≥2本）
  novel 注入 <voice-card.json> [--structure ...] [--commercial ...]  # 资产→写作prompt
  novel 写作 <voice-card.json> --chapter N --task "要点" [--target-score 90]  # 写章节
  novel 打分 <voice-card.json> <章节.txt>      # 一致性打分
  novel 报告 <voice-card.json> [--structure ...] [--commercial ...]  # 拆书报告
  novel 校验 <资产.json>                       # schema 校验
  novel 合规 <资产.json> <book.txt>            # 版权合规扫描
  novel 模型                                   # 查看模型配置
  novel 状态                                   # 项目概览
"""
import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent  # novel-lab/ 本身
_DEFAULT_ROOT = ROOT
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))  # 使 scripts/ 下的模块可直接 import
PY = sys.executable


def _configure_console_encoding() -> None:
    """让 stdout/stderr 在 GBK 控制台下不因特殊符号崩栈（2026-10-12 审计修复 CLI-05）。

    背景：CLI 大量使用 ✓ / ✗ / ⚠ / 🔴 等符号，而 Windows 中文控制台默认
    GBK 编码——实测 `PYTHONIOENCODING=gbk` 下 `print('✓')` 直接抛
    ``UnicodeEncodeError: 'gbk' codec can't encode character '\\u2713'``。
    最讽刺的是这发生在**报错路径**上：本想告诉用户"质检失败"，
    结果先崩在打印失败信息的那一行。

    修法：把 stdout/stderr 的错误处理器改为 ``backslashreplace``——
    不可编码的字符降级为 ``\\u2713`` 这类转义而非抛异常。
    内容仍是可读的，且不会中断输出。

    只在需要时改（已是 utf-8 的环境不动，避免影响重定向/管道行为）。
    铁律三：纯标准库。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            enc = (stream.encoding or "").lower()
            # utf-8 环境无需处理；errors 已是容错模式也跳过
            if "utf" in enc or getattr(stream, "errors", "") == "backslashreplace":
                continue
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            # reconfigure 在部分流上不可用（如已被包装的管道）；失败不影响主流程
            continue


def _validate_dispatch_keys() -> list[str]:
    """返回 scripts/validate.py::DISPATCH 支持的全部资产类型键。

    「校验」子命令的 --kind choices 由此派生，而非手写列表——
    单一来源，新增校验器时 CLI 自动跟上（2026-10-12 审计修复 CLI-06：
    原手写列表落后于 DISPATCH，distilled / genre-prose-card-index /
    tool-library 三类资产无法通过 CLI 校验）。

    导入失败时回退到历史 7 项，保证 CLI 仍可用。
    """
    try:
        import validate as validate_mod
        keys = sorted(validate_mod.DISPATCH.keys())
        return keys or _FALLBACK_KINDS
    except Exception:  # noqa: BLE001 — 校验器加载失败不应让 CLI 起不来
        return _FALLBACK_KINDS


# 历史 7 项（validate 不可用时的兜底）
_FALLBACK_KINDS = ["voice-card", "genre-pack", "trope-library", "craft-card",
                   "structure-obs", "commercial-obs", "genre-prose-card"]


def run_script(name: str, args: list) -> int:
    """运行 scripts/ 下的脚本，透传参数。"""
    script = SCRIPTS / name
    if not script.exists():
        print(f"✗ 脚本不存在: {script}")
        return 1
    cmd = [PY, str(script)] + [str(a) for a in args]
    # 子进程同样可能打印 ✓/✗ 等符号：GBK 控制台下需相同的容错设置，
    # 否则 novel.py 自己活下来了、被调用的脚本却崩在输出上（CLI-05）。
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8:backslashreplace")
    return subprocess.call(cmd, env=env)


def publish_reports_atomically(srcs, reports_dir) -> list:
    """原子发布：多个报告文件要么全部搬入 reports_dir，要么一个都不进。

    同名旧报告会先被搬到 reports_dir 内的临时备份目录；中途任一 move 失败时，
    已搬入的新文件被移除，被覆盖的旧报告从备份完整恢复。成功或失败后备份
    目录都会被清理，不留残留。

    注意：失败时已搬入 staging 的新文件会被移除（不恢复回 staging），调用方
    负责清理 staging 目录（novel.py main 的 finally 即如此）。

    返回已搬入的目标路径列表。
    """
    reports_dir = Path(reports_dir)
    staged = []  # [(目标路径, 备份路径或None)]
    backup_root = None
    try:
        for src in srcs:
            src = Path(src)
            if not src.exists():
                continue
            dst = reports_dir / src.name
            backup = None
            if dst.exists() or dst.is_symlink():
                if backup_root is None:
                    # 备份目录建在 reports_dir 内：同文件系统，move 为原子 rename。
                    backup_root = Path(tempfile.mkdtemp(prefix=".publish_backup_", dir=str(reports_dir)))
                backup = backup_root / dst.name
                if backup.exists():
                    # 同一批次出现同名源：调用方 bug，先报出来而不是静默覆盖备份。
                    raise ValueError(f"重复的报告文件名: {dst.name}")
                shutil.move(str(dst), str(backup))
            # 先登记再搬新文件：新文件搬运失败时，旧报告仍能从备份恢复。
            staged.append((dst, backup))
            shutil.move(str(src), str(dst))
    except Exception:
        # 逆序回滚：先删新文件，再把旧报告从备份搬回来。
        for dst, backup in reversed(staged):
            try:
                if dst.exists() or dst.is_symlink():
                    dst.unlink()
            except OSError:
                pass
            if backup is not None:
                try:
                    shutil.move(str(backup), str(dst))
                except OSError:
                    pass
        raise
    finally:
        if backup_root is not None:
            shutil.rmtree(backup_root, ignore_errors=True)
    return [dst for dst, _ in staged]


def resolve_book_src(book: str) -> Path:
    """把「书名」或路径解析为语料文件。

    2026-09-21 新增：此前 `novel 拆书 暮冬念春` 直接报「文件不存在: 暮冬念春」，
    因为参数只被当路径用，必须写全 `corpus/暮冬念春.txt` 才能跑。现支持：
      1) 存在的路径 → 原样返回；
      2) 书名 → 在 corpus/ 下找 <name>.txt / <name>_chosen.txt；
      3) 唯一模糊命中 → 返回该文件；
      4) 仍找不到 → 报错并列出 corpus/ 下全部可用书目。
    """
    p = Path(book)
    if p.exists():
        return p
    corpus = ROOT / "corpus"
    # 后缀必须与 GUI 导入/正文读取同口径（2026-11-05）。
    # 原实现只认 .txt：GUI 能导入 .md 书，CLI 却"找不到语料"——
    # 同一份文件在两种入口一有一无。
    for suffix in (".txt", ".md"):
        for cand in (corpus / f"{book}{suffix}", corpus / f"{book}_chosen{suffix}"):
            if cand.exists():
                return cand
    if corpus.is_dir():
        def _corpus_files():
            out = []
            for suffix in (".txt", ".md"):
                out.extend(corpus.glob(f"*{suffix}"))
            return sorted(out)

        files = _corpus_files()
        hits = [x for x in files if book in x.stem]
        if len(hits) == 1:
            return hits[0]
        avail = ", ".join(x.stem for x in files)
        sys.exit(f"找不到语料: {book}\n"
                 f"  可传完整路径，或 corpus/ 下的书名。\n"
                 f"  当前可用: {avail if avail else '(空)'}")
    sys.exit(f"文件不存在: {p}")


def cmd_reset_admin_password() -> int:
    """本地重置管理员密码：生成随机新密码，输出到终端一次。"""
    # 2026-10-12 审计修复 CLI-11：删除原先的
    #   sys.path.insert(0, str(ROOT / "gui"))
    # 那行有两个问题：
    #   a) **完全多余** —— 实测不加也能 `from gui import admin`
    #      （ROOT 已在 sys.path，gui/ 是可导入包）。
    #   b) 把 gui/ 塞进顶层模块搜索路径，会让 gui/config.py、gui/db.py
    #      以**顶层模块名** config / db 暴露。scripts/ 也在 sys.path 里，
    #      两者同名就会按插入顺序互相遮蔽（实测 insert(0) 后顶层 config
    #      指向 gui/config.py）。这与 AGENTS.md §2 的依赖方向约定相悖，
    #      且冲突是隐式的——将来谁在 scripts/ 加个 config.py 就会踩坑。
    # 统一用包路径 `from gui import admin` 导入即可。
    from gui import admin
    try:
        new_pw = admin.reset_password()
    except Exception as e:  # noqa: BLE001
        print(f"✗ 重置失败: {e}")
        return 1
    print("✓ 管理员密码已重置，全部会话已吊销")
    print(f"  新密码: {new_pw}")
    print("  请妥善保存，下次登录后会被要求修改密码")
    return 0


@contextlib.contextmanager
def _status_llm_scope():
    """当测试把 novel.ROOT 重定向到临时沙箱且未显式设置数据目录 env 时，同步隔离 llm_client。"""
    import llm_client

    if (
        ROOT != _DEFAULT_ROOT
        and not (os.environ.get("NOVEL_LAB_DATA_DIR") or os.environ.get("XUAN_DATA_DIR"))
        and getattr(llm_client.resolve_models_file, "__module__", "") == llm_client.__name__
    ):
        old_cfg = llm_client.CONFIG_DIR
        old_models = llm_client.MODELS_FILE
        llm_client.CONFIG_DIR = ROOT / "config"
        llm_client.MODELS_FILE = ROOT / "config" / "models.json"
        os.environ["NOVEL_LAB_DATA_DIR"] = str(ROOT)
        os.environ["XUAN_DATA_DIR"] = str(ROOT)
        try:
            yield llm_client
        finally:
            llm_client.CONFIG_DIR = old_cfg
            llm_client.MODELS_FILE = old_models
            os.environ.pop("NOVEL_LAB_DATA_DIR", None)
            os.environ.pop("XUAN_DATA_DIR", None)
    else:
        yield llm_client


def cmd_status():
    """项目概览：资产/章节/报告状态。

    ⚠️ 退出码反映健康度（2026-10-12 审计修复 CLI-09）：
    原实现对损坏的资产/项目文件只打印"（损坏，跳过）"却**仍 return 0**，
    于是 `novel 状态` 无法用作门禁——CI 里"有损坏也报成功"。
    现在只要有任一文件损坏就返回 1（内容照常打印，信息不丢）。
    """
    print("=" * 50)
    print("novel-lab 项目状态")
    print("=" * 50)
    damaged: list[str] = []
    assets = sorted((ROOT / "assets").glob("*-voice-card.json"))
    assets = [a for a in assets if not a.name.startswith("synthetic_")]
    print(f"\n[资产] {len(assets)} 本已拆:")
    for a in assets:
        try:
            vc = json.loads(a.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, OSError):
            print(f"  - {a.name}: （损坏，跳过）")
            damaged.append(a.name)
            continue
        if (
            not isinstance(vc, dict)
            or not isinstance(vc.get("meta"), dict)
            or ("dialogue" in vc and not isinstance(vc.get("dialogue"), dict))
        ):
            print(f"  - {a.name}: （损坏，跳过）")
            damaged.append(a.name)
            continue
        dlg = vc.get("dialogue") or {}
        c_voices = dlg.get("character_voices", [])
        if not isinstance(c_voices, list):
            print(f"  - {a.name}: （损坏，跳过）")
            damaged.append(a.name)
            continue
        meta = vc["meta"]
        conf = meta.get("confidence", 0)
        try:
            conf_str = f"{float(conf):.0%}"
        except (TypeError, ValueError):
            conf_str = "?"
        print(f"  - {a.name.replace('-voice-card.json','')}: "
              f"{meta.get('genre','?')} | 置信 {conf_str} | "
              f"角色 {len(c_voices)} 个")
    packs = sorted((ROOT / "assets").glob("*-genre-pack.json"))
    if packs:
        print(f"\n[题材包] {len(packs)} 份: {[p.name for p in packs]}")
    else:
        print("\n[题材包] 无（拆 ≥3 本同题材后跑 'novel 聚合'）")
    novels = sorted((ROOT / "novel").glob("*/state.json"))
    if novels:
        print("\n[创作项目]")
        for s in novels:
            try:
                state = json.loads(s.read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError):
                print(f"  - {s.parent.name}: （损坏，跳过）")
                damaged.append(str(s))
                continue
            if not isinstance(state, dict):
                print(f"  - {s.parent.name}: （损坏，跳过）")
                damaged.append(str(s))
                continue
            print(f"  - {state.get('name','?')}: 第{state.get('current_chapter',1)}章/"
                  f"第{state.get('current_arc',1)}卷, 今日{state.get('word_count_today',0)}字")
    reports = sorted((ROOT / "reports").glob("*.md"))
    if reports:
        print(f"\n[拆书报告] {len(reports)} 份: {[r.name for r in reports]}")
    with _status_llm_scope() as llm_mod:
        models_path = llm_mod.resolve_models_file()
        if models_path.exists():
            try:
                models = json.loads(models_path.read_text(encoding="utf-8-sig"))
                if not isinstance(models, dict) or not isinstance(models.get("models", {}), dict):
                    raise ValueError("models.json 结构非法")
                model_ids = list((models.get("models") or {}).keys())
                if llm_mod.any_model_ready():
                    print(f"\n[模型] {model_ids}")
                else:
                    print(f"\n[模型] {model_ids}（未就绪/缺有效凭据 —— LLM 层由 WorkBuddy 内置智能承担）")
            except (json.JSONDecodeError, OSError, ValueError):
                print("\n[模型] 配置文件损坏")
                damaged.append(str(models_path))
        else:
            print("\n[模型] 未配置外部模型 —— LLM 层由 WorkBuddy 内置智能承担"
                  "（pass1-5 分析与写作改写由 AI 直接读文本完成，无 API 依赖）")
    print("\n提示: 'novel 拆书 --help' 查看各子命令详细用法")
    if damaged:
        print(f"\n✗ 状态检查发现 {len(damaged)} 处损坏文件（上述已标注），"
              f"退出码为非零以便门禁使用。")
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description="novel-lab CLI", prog="novel")
    sub = ap.add_subparsers(dest="cmd", help="子命令")

    p_check = sub.add_parser("检查", help="章节质量+一致性双维度检查")
    sub.add_parser("重置管理员密码", help="本地紧急重置 admin 密码（吊销全部会话）")
    p_check.add_argument("chapter", help="章节文件路径")
    p_check.add_argument("--voice", help="voice-card 路径（一致性打分）")
    p_check.add_argument("--genre-pack", help="题材包路径（可选）")
    p_check.add_argument("--json", action="store_true")

    p_qa = sub.add_parser("质检", help="全书内容质检（重复/连贯/凑字数/乱编/AI味）")
    p_qa.add_argument("chapter_dir", help="章节目录或单章txt")
    p_qa.add_argument("--voice", help="voice-card 路径（可选）")
    p_qa.add_argument("--json", action="store_true")

    p0 = sub.add_parser("分析", help="一键拆书+拆书报告+笔法报告")
    p0.add_argument("book")
    p0.add_argument("--genre", required=True)
    p0.add_argument("--model-id")
    p0.add_argument("--dry-run", action="store_true")
    p0.add_argument("--from-assets", action="store_true",
                    help="跳过 LLM 拆书扫描，直接从已有资产卡生成并原子发布双报告")

    p1 = sub.add_parser("拆书", help="拆书：TXT → 资产")
    p1.add_argument("book")
    p1.add_argument("--genre", required=True)
    p1.add_argument("--model-id")
    p1.add_argument("--dry-run", action="store_true")

    p2 = sub.add_parser("批量", help="批量拆书：目录多本 TXT")
    p2.add_argument("corpus")
    p2.add_argument("--genre", required=True)
    p2.add_argument("--report", action="store_true")
    p2.add_argument("--dry-run", action="store_true")

    p3 = sub.add_parser("聚合", help="Pass5 题材包聚合（需 ≥3 本）")
    p3.add_argument("--genre", required=True)
    p3.add_argument("--books")

    p3b = sub.add_parser("蒸馏", help="跨书蒸馏四类资产（voice/craft/structure/commercial）")
    p3b.add_argument("--genre", required=True, help="题材目录名，如 campus-redemption")
    p3b.add_argument("--books", nargs="*", default=None, help="可选，限定参与蒸馏的书籍")

    p3f = sub.add_parser("import-genre-prose-cards", help="批量移植 oh-story 题材文风卡 → genre-prose-card 轻量资产")
    p3f.add_argument("--src", required=True, help="源 *.md 目录（genre-prose-cards）")
    p3f.add_argument("--out", default="assets", help="落库目录（默认 assets/）")

    p3c = sub.add_parser("convert-genre-card", help="体裁散文卡 → genre-pack 规则包")
    p3c.add_argument("--input", required=True, help="源散文卡 markdown 路径")
    p3c.add_argument("--output", required=True, help="目标 JSON 路径")
    p3c.add_argument("--genre-id", required=True, help="meta.id，如 genre-youth-romance")
    p3c.add_argument("--force", action="store_true", help="幂等覆盖：已存在且同 schema_version 则跳过")

    p3d = sub.add_parser("state-track", help="长文本状态追踪（读/写状态、应用事务、校验修订号）")
    p3d.add_argument("action", choices=["show", "apply", "validate", "context"], help="子动作")
    p3d.add_argument("--state", required=True, help="_tracking-state.json 路径")
    p3d.add_argument("--transaction", help="逐章事务 JSON 路径（apply 用）")
    p3d.add_argument("--expected-revision", type=int, help="期望修订号（validate 用）")

    p3e = sub.add_parser("qc", help="QC 统一质检（四层十二维整合）")
    p3e.add_argument("chapter_dir", help="章节目录或单章 txt")
    p3e.add_argument("--voice", help="voice-card 路径（人物弧线/手法运用维度）")
    p3e.add_argument("--genre-pack", help="题材包路径（阈值解析）")
    p3e.add_argument("--asset", help="资产 JSON 路径（版权合规）")
    p3e.add_argument("--book", help="原文 TXT 路径（版权合规 ngram 索引）")
    p3e.add_argument("--novel-dir", help="novel-writing 项目目录（定位 entities.json）")
    p3e.add_argument("--auto", action="store_true", help="标记为写作流程自动触发（预留钩子）")
    p3e.add_argument("--llm-hook", action="store_true",
                     help="启用 LLM 因果合理性二次判定（无模型时自动降级为纯算法）")
    p3e.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p3e.add_argument("--no-save", action="store_true", help="不落盘，仅打印 stdout")

    p4 = sub.add_parser("注入", help="资产 → 写作 prompt")
    p4.add_argument("voice")
    p4.add_argument("--structure")
    p4.add_argument("--commercial")
    p4.add_argument("--genre-pack")
    p4.add_argument("--genre-prose-card", help="题材文风卡 JSON（可选，注入软约束参考提示）")
    p4.add_argument("--craft-card", help="craft-card JSON（可选，注入写作技法）")
    p4.add_argument("--distilled", help="蒸馏规则 JSON（可选，注入跨书聚合规则）")
    p4.add_argument("--tracking-state", help="追踪状态 JSON（可选，注入长文本连续性上下文）")
    p4.add_argument("--out", help="输出路径，默认 prompts/generated/<名>-writing-prompt.md")

    p5 = sub.add_parser("写作", help="生成章节（含改写循环，默认目标 90）")
    p5.add_argument("voice")
    p5.add_argument("--prompt", help="写作 prompt（缺省自动注入）")
    p5.add_argument("--chapter", type=int, required=True)
    p5.add_argument("--task", required=True)
    p5.add_argument("--novel-dir", default="novel")
    p5.add_argument("--novel-name", default="新书")
    p5.add_argument("--words", type=int, default=2400)
    p5.add_argument("--target-score", type=int, default=90)
    p5.add_argument("--max-attempts", type=int, default=3,
                    help="最多生成轮数（1 初稿 + N-1 改写，默认 3）")
    p5.add_argument("--dry-run", action="store_true")

    p6 = sub.add_parser("打分", help="章节一致性打分")
    p6.add_argument("voice")
    p6.add_argument("chapter")

    p7 = sub.add_parser("报告", help="拆书报告（可变现）")
    p7.add_argument("voice")
    p7.add_argument("--structure")
    p7.add_argument("--commercial")
    p7.add_argument("--title")
    p7.add_argument("--out")

    p8 = sub.add_parser("校验", help="schema 校验")
    p8.add_argument("asset")
    # choices 从 validate.DISPATCH 派生（2026-10-12 审计修复 CLI-06）：
    # 原先是手写的 7 项硬编码列表，而 DISPATCH 已有 10 个校验器——
    # distilled / genre-prose-card-index / tool-library 三类资产用户
    # 根本无法通过 CLI 校验（choices 直接拒绝）。派生自单一来源即可永不漂移。
    p8.add_argument("--kind", choices=sorted(_validate_dispatch_keys()))

    p12 = sub.add_parser("笔法报告", help="craft-card → 笔法深度分析报告")
    p12.add_argument("craft_card", help="craft-card JSON 文件路径")
    p12.add_argument("--out")

    p9 = sub.add_parser("合规", help="版权合规扫描")
    p9.add_argument("asset")
    p9.add_argument("book")

    p13 = sub.add_parser("组装", help="组装 AI 产出的 pass1-5 JSON 为可入库资产（无模型模式必用）")
    p13.add_argument("name", help="书名（corpus/raw/ 下的目录名）")
    p13.add_argument("--genre", default="unknown", help="题材 id")
    p13.add_argument("--skip-craft", action="store_true", help="跳过 craft-card（pass5 缺失时）")

    p14 = sub.add_parser("同步检查",
                         help="资产同步检查（corpus/raw 的 pass 产出 vs assets/ 四卡）")
    p14.add_argument("book", nargs="?", help="书名；省略则检查全部已拆书")

    p15 = sub.add_parser("回填元数据",
                         help="给已有资产补 meta.source_fingerprint（只动该字段）")
    p15.add_argument("book", nargs="?", help="书名；省略则处理全部已拆书")
    p15.add_argument("--dry-run", action="store_true", help="只预览，不写盘")

    p10 = sub.add_parser("模型", help="模型配置与连通性")
    p10.add_argument("--test", help="测试指定模型连通性")

    p11 = sub.add_parser("状态", help="项目概览")

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 0

    if args.cmd == "分析":
        # 一键：拆书 → 拆书报告 → 笔法报告 → 自动质检（Hook）
        if args.from_assets:
            cand_path = Path(args.book)
            if cand_path.exists():
                src = cand_path
                name = src.stem
            elif (ROOT / "assets" / f"{args.book}-voice-card.json").exists() or (
                ROOT / "assets" / f"{args.book}-craft-card.json"
            ).exists():
                name = Path(args.book).stem
                src = ROOT / "corpus" / f"{name}.txt"
            elif (ROOT / "assets" / f"{args.book}_chosen-voice-card.json").exists() or (
                ROOT / "assets" / f"{args.book}_chosen-craft-card.json"
            ).exists():
                name = f"{args.book}_chosen"
                src = ROOT / "corpus" / f"{name}.txt"
            else:
                src = resolve_book_src(args.book)
                name = src.stem
            vc_check = ROOT / "assets" / f"{name}-voice-card.json"
            cc_check = ROOT / "assets" / f"{name}-craft-card.json"
            if not vc_check.exists() and not cc_check.exists():
                print(f"✗ 未找到已有资产卡: {vc_check}")
                return 1
            if args.dry_run:
                return 0
            print(f"[--from-assets] 跳过 LLM 拆书扫描，直接从已有资产卡（{name}）生成报告")
        else:
            src = resolve_book_src(args.book)
            name = src.stem
            book_arg = str(src)
            vc_existing = ROOT / "assets" / f"{name}-voice-card.json"
            # 1. 跑 pipeline（含 Pass5）
            rc1 = run_script("pipeline.py", [book_arg, "--genre", args.genre] +
                             (["--model-id", args.model_id] if args.model_id else []) +
                             (["--dry-run"] if args.dry_run else []))
            if rc1 != 0:
                if vc_existing.exists():
                    print(
                        f"\n💡 检测到本地已有资产卡 {vc_existing.name}，可跳过 LLM 扫描直接生成报告：\n"
                        f"   python novel.py 分析 {name} --genre {args.genre} --from-assets"
                    )
                return rc1
            if args.dry_run:
                return 0
        # 2/3. 生成报告 → 先写 staging 临时目录（校验先于副作用：reports/ 不见次品）
        # P0-2 修复：原来先直写 reports/ 再做万字校验，校验失败次品已落盘。
        # P1-B4 修复：原来丢弃 run_script 返回码，脚本失败时旧报告冒充本轮成果。
        # 【单一来源】校验逻辑在 scripts/report.py::check_combined_report_length，
        # 与 GUI（services._generate_reports）共用同一函数，避免两处口径漂移。
        from report import check_combined_report_length  # 局部导入：scripts 路径在此处才注入
        staging = Path(tempfile.mkdtemp(prefix=f"novel-lab-staging-{name}-"))
        try:
            vc = ROOT / "assets" / f"{name}-voice-card.json"
            so = ROOT / "assets" / f"{name}-structure-obs.json"
            co = ROOT / "assets" / f"{name}-commercial-obs.json"
            cc = ROOT / "assets" / f"{name}-craft-card.json"
            book_out = staging / f"{name}-拆书报告.md"
            craft_out = staging / f"{name}-笔法分析.md"
            if vc.exists():
                rpt_args = [str(vc), "--out", str(book_out)]
                if so.exists():
                    rpt_args += ["--structure", str(so)]
                if co.exists():
                    rpt_args += ["--commercial", str(co)]
                rc = run_script("report.py", rpt_args)
                if rc != 0:
                    print(f"  ✗ 拆书报告生成失败（exit {rc}），reports/ 未写入")
                    return rc
            if cc.exists():
                rc = run_script("report_craft.py", [str(cc), "--out", str(craft_out)])
                if rc != 0:
                    print(f"  ✗ 笔法报告生成失败（exit {rc}），reports/ 未写入")
                    return rc
            # 3.5 铁律二合计校验：在 staging 上做，通过后才搬入 reports/
            _chk = check_combined_report_length(staging, name)
            _book_len, _craft_len, _total = _chk["book_chars"], _chk["craft_chars"], _chk["total"]
            print(f"\n[铁律二] 拆书报告 {_book_len} 字 + 笔法分析 {_craft_len} 字 = 合计 {_total} 字")
            # 用上 report.py 的 missing 字段：两份里有空的那份要明确点名，
            # 否则用户只看到"合计不足"却不知道是哪一份没生成
            # （2026-10-12 审计 CLI-02 引入该字段，此处是其真实消费点）。
            if _chk.get("missing"):
                _cn = {"book": "拆书报告", "craft": "笔法分析"}
                _gap = "、".join(_cn.get(m, m) for m in _chk["missing"])
                print(f"  ⚠ 其中 {_gap} 为空（0 字）")
            if not _chk["ok"]:
                print(f"  ✗ 合计 {_total} 字 < 硬门槛 {_chk['min_chars']} 字，交付阻断（不产出半成品）")
                sys.exit(1)
            print(f"  ✓ 合计 {_total} 字 ≥ {_chk['min_chars']} 字，铁律二通过")
            # 原子发布：两份报告要么全进 reports/，要么全不进；中途失败回滚，
            # 同名旧报告从备份完整恢复（见 publish_reports_atomically）。
            publish_reports_atomically((book_out, craft_out), ROOT / "reports")
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        # 3. 自动质检 Hook（借鉴 oh-story：拆书完成后自动检查）
        #
        # 两处修复（2026-10-12 审计 CLI-08）：
        #   a) 原先 `if corpus_file.exists():` 无 else —— 语料不在 corpus/ 时
        #      **什么都不打印**，用户看到"[Hook] 自动质检:" 后是空的，
        #      以为质检跑过了。补 else 明确说明"未执行"。
        #   b) 整段质检无 try 包裹 —— Hook 崩溃会冒泡中断「分析」命令，
        #      而此时报告**已发布**，用户以为整个分析失败。
        #      Hook 是辅助信息，不该拖垮主流程；改为捕获后降级为提示。
        print("\n[Hook] 自动质检:")
        corpus_file = src if src.is_file() else (ROOT / "corpus" / f"{name}.txt")
        if not corpus_file.exists():
            md_alt = ROOT / "corpus" / f"{name}.md"
            if md_alt.exists():
                corpus_file = md_alt
        if not corpus_file.exists():
            print(f"  ⚠ 未执行：corpus/{name}.txt（或 .md）不存在（质检需要语料原文）")
            print("    如需质检，请把语料放到 corpus/ 后单独跑 `novel 质检 <目录>`")
        else:
            try:
                import book_quality
                qa = book_quality.book_quality_check(
                    str(corpus_file), str(vc) if vc.exists() else None)
                sev = qa.get("severity", {})
                if qa["total_issues"] == 0:
                    print(f"  ✅ 质检通过（{qa['total_chapters']}章 0问题）")
                else:
                    print(f"  ⚠ 质检 {qa['total_issues']} 个问题"
                          f"（{sev.get('critical',0)}严重/{sev.get('high',0)}高/"
                          f"{sev.get('medium',0)}中）")
                    # 本 Hook 实际渲染的问题行数：切片与下方提示共用，
                    # 避免两处各写一份字面量。
                    hook_issue_rows = 5
                    shown_issues = qa["issues"][:hook_issue_rows]
                    for issue in shown_issues:
                        print(f"    · {issue['detail'][:60]}")
                    # 2026-09-17（第二轮收口）：只要实际渲染条数少于总数就必须
                    # 说明（不只是超过 5 条时），否则读者会以为问题只有列出来的
                    # 这几条。提示中的条数取实际渲染行数，不写字面量。
                    hint = book_quality.format_truncation_hint(
                        qa["total_issues"], len(shown_issues))
                    if hint:
                        print(f"    {hint}")
            except Exception as exc:  # noqa: BLE001 — Hook 是辅助信息，不得拖垮主流程
                print(f"  ⚠ 质检 Hook 执行失败（不影响已发布的报告）: "
                      f"{type(exc).__name__}: {exc}")
                print("    如需质检，请单独跑 `novel 质检 <目录>`")

        print("\n分析完成。资产目录: assets/ | 报告目录: reports/")
        return 0

    if args.cmd == "拆书":
        rc = run_script("pipeline.py",
                        [str(resolve_book_src(args.book)), "--genre", args.genre] +
                        (["--model-id", args.model_id] if args.model_id else []) +
                        (["--dry-run"] if args.dry_run else []))
        if rc != 0 or args.dry_run:
            return rc
        # 铁律二**不在此校验**（2026-10-13 修正）。
        #
        # 首版（2026-10-12 修 CLI-01 时）给拆书加了 enforce_iron_rule_2，
        # 但那是语义错配：铁律二口径是「拆书报告 + 笔法分析**合计** ≥ 10000」，
        # 而 pipeline.py 只产笔法分析一份。实测仓库真实笔法分析的字数分布
        # 为 [22128, 5163, 15887, 6845, 20625, 20273]——**2/6 单份不足 10000**，
        # 套用后拆书命令会对正常产出误报失败（比原缺陷更糟）。
        #
        # 铁律二由「分析」命令收口（它跑完整链路，两份报告都产，
        # 在 staging 上做合计校验后再原子发布——见上方 3.5 节）。
        # 拆书/批量的单份报告字数提示由 report.py 自己的 soft warning 承担。
        return rc
    if args.cmd == "批量":
        rc = run_script("batch.py", [args.corpus, "--genre", args.genre] +
                        (["--report"] if args.report else []) +
                        (["--dry-run"] if args.dry_run else []))
        if rc != 0 or args.dry_run:
            return rc
        # 批量：**不做铁律二校验**（2026-10-13 修正，见下）。
        #
        # 首版（2026-10-12）给批量加了 enforce_iron_rule_2，但那是语义错配：
        # 铁律二的口径是「拆书报告 + 笔法分析**合计** ≥ 10000」——实测仓库
        # 真实报告的**单份拆书报告从未达到 10000**（4719~7204 字），必须两份
        # 相加才够。而 batch.py 只产拆书报告一份（batch.py:127），结构上
        # 不可能满足合计门槛，套用后批量命令**永远失败**。
        #
        # 批量的定位是**批量产出拆书报告**（中间产物），不是最终交付；
        # 单份报告的字数提示由 report.py 自己的 soft warning 承担。
        # 铁律二仍由「分析」（全链）与「拆书」（产笔法分析）收口。
        return rc
    if args.cmd == "检查":
        # 双维度检查：章节质量 + 一致性
        import json as _json
        ch_path = Path(args.chapter)
        if not ch_path.exists():
            sys.exit(f"文件不存在: {ch_path}")
        try:
            import chapter_loader

            text = chapter_loader.read_text_file(ch_path)
        except (UnicodeError, OSError) as exc:
            sys.exit(f"读取章节失败: {exc}")

        # 1. 章节质量
        import chapter_check
        gp = None
        if args.genre_pack:
            try:
                gp = _json.loads(Path(args.genre_pack).read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError) as exc:
                sys.exit(f"读取题材包失败: {exc}")
        qc = chapter_check.chapter_check(text, gp)

        # 2. 一致性（如果有 voice-card）
        vc_score = None
        vc_details = []
        if args.voice:
            import consistency
            try:
                vc_data = _json.loads(Path(args.voice).read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError) as exc:
                sys.exit(f"读取 voice-card 失败: {exc}")
            vc_score, vc_details, _ = consistency.score_text(vc_data, text, label=ch_path.name)

        # 输出
        if args.json:
            out = {"quality": qc}
            if vc_score is not None:
                out["consistency"] = {"score": vc_score, "details": vc_details}
            print(_json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"章节检查: {ch_path.name}")
            print(f"{'='*50}")
            print(f"质量评分: {qc['score']}/100 ({qc['verdict']})")
            for d in qc['details']:
                print(f"  {d}")
            if vc_score is not None:
                print(f"\n一致性评分: {vc_score:.1f}/100")
                for d in vc_details:
                    print(f"  {d}")
            if qc['issues']:
                print("\n需改进:")
                for i in qc['issues']:
                    print(f"  ⚠ {i}")
        # 退出码反映**双维度**判定（2026-10-12 修 CLI-03；2026-10-13 修 CLI-14）：
        # CLI-03 让质量维度的 verdict 参与退出码；但同一命令还算了**一致性**
        # 评分（vc_score），它当时被忽略——实测：一致性 56 分（远低于 75 线）
        # 赫然打印在输出里，命令却 EXIT=0，CI/脚本编排据此放行声线走样的章节。
        # 用户改用直连 consistency.py 会得到相反结论——两条路径语义分裂。
        #
        # 现要求两个维度都达标才返回 0。一致性 PASS 线取 75，与直连脚本
        # （scripts/consistency.py --threshold 默认 75）及项目其它维度一致。
        # 未传 --voice 时 vc_score 为 None，只按质量维度判（保持原行为）。
        CONSISTENCY_PASS_LINE = 75.0
        quality_ok = qc.get("verdict") == "PASS"
        consistency_ok = vc_score is None or vc_score >= CONSISTENCY_PASS_LINE
        if not consistency_ok:
            print(f"\n✗ 一致性评分 {vc_score:.1f} < {CONSISTENCY_PASS_LINE:.0f}，判定不通过")
        return 0 if (quality_ok and consistency_ok) else 1

    if args.cmd == "质检":
        import book_quality
        result = book_quality.book_quality_check(args.chapter_dir, args.voice)
        # 2026-09-23（总工排查）修复：引擎用 {"error": ..., "error_type": ...} 表达
        # 「无法质检」（目录不存在 / 空目录 / 同章号命中多个物理文件），这种返回里
        # **没有** total_chapters 等字段。原实现直接索引 result['total_chapters']，
        # 于是 `novel 质检 <不存在目录>` 抛裸 KeyError 崩栈，用户看到的是 traceback
        # 而不是「目录不存在」。现先判 error，给出可读信息并非零退出。
        if result.get("error"):
            # --json 时仍输出机器可读的错误对象（消费者按 code/error 判定），
            # 非 --json 时给人看的可读信息走 stderr；两种模式都以非零退出表意失败。
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"✗ 质检失败: {result['error']}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("全书内容质检")
            print(f"{'='*50}")
            print(f"章节: {result['total_chapters']} | 问题: {result['total_issues']} | 判定: {result['verdict']}")
            print()
            for sev in ['critical', 'high', 'medium', 'low']:
                count = result['severity'].get(sev, 0)
                if count:
                    print(f"  {sev}: {count}")
            print()
            # 本命令实际渲染的问题行数：切片与下方提示共用，避免两处各写一份字面量。
            qc_issue_rows = 20
            shown_issues = result['issues'][:qc_issue_rows]
            for issue in shown_issues:
                sev_icon = {'critical': '🔴', 'high': '🟠', 'medium': '🟡', 'low': '⚪'}.get(issue['severity'], '⚪')
                print(f"  {sev_icon} {issue['detail']}")
            # 2026-09-17（第二轮收口）：本命令只列 qc_issue_rows 条，JSON 里也最多
            # issues_limit 条——只要实际渲染条数少于总数就必须说明（不只是超过 50 条时），
            # 否则「31 个问题只列 20 条」会被误读。提示中的条数取实际渲染行数，不写字面量；
            # 未砍短时不新增任何输出。
            hint = book_quality.format_truncation_hint(result['total_issues'], len(shown_issues))
            if hint:
                # 响应体也被截断时（issues_limit），额外说明 --json 的上限。
                limit_note = (f"（--json 输出最多 {result['issues_limit']} 条）"
                              if result.get("issues_truncated") else "")
                print(f"  {hint}{limit_note}")
        # 退出码反映判定（2026-10-12 审计修复 CLI-04）：
        # 原实现只在 result.get("error") 时 return 1，判定 FAIL（含 critical 级
        # 问题）仍裸 return 0——与直连脚本语义相反
        # （scripts/book_quality.py:760 是 `sys.exit(0 if verdict == "PASS" else 1)`）。
        return 0 if result.get("verdict") == "PASS" else 1

    if args.cmd == "聚合":
        return run_script("pass5_aggregate.py", ["--genre", args.genre] +
                          (["--books", args.books] if args.books else []))
    if args.cmd == "蒸馏":
        return run_script("distill.py", ["--genre", args.genre] +
                          (["--books"] + list(args.books) if args.books else []))
    if args.cmd == "convert-genre-card":
        return run_script("convert_genre_card.py",
                          ["--input", args.input, "--output", args.output,
                           "--genre-id", args.genre_id] +
                          (["--force"] if args.force else []))
    if args.cmd == "import-genre-prose-cards":
        return run_script("import_genre_prose_cards.py",
                          ["--src", args.src, "--out", args.out])
    if args.cmd == "state-track":
        cmd_args = [args.action, "--state", args.state]
        if args.transaction:
            cmd_args += ["--transaction", args.transaction]
        if args.expected_revision is not None:
            cmd_args += ["--expected-revision", args.expected_revision]
        return run_script("state_tracker.py", cmd_args)
    if args.cmd == "qc":
        qc_args = [args.chapter_dir]
        if args.voice:
            qc_args += ["--voice", args.voice]
        if args.genre_pack:
            qc_args += ["--genre-pack", args.genre_pack]
        if args.asset:
            qc_args += ["--asset", args.asset]
        if args.book:
            qc_args += ["--book", args.book]
        if args.novel_dir:
            qc_args += ["--novel-dir", args.novel_dir]
        if args.llm_hook:
            qc_args += ["--llm-hook"]
        if args.json:
            qc_args += ["--json"]
        if args.no_save:
            qc_args += ["--no-save"]
        # --auto 仅作标记（写作流程钩子预留），qc.py 本身是检测-only，不改变执行逻辑
        return run_script("qc.py", qc_args)
    if args.cmd == "注入":
        return run_script("inject.py", [args.voice] +
                          (["--structure", args.structure] if args.structure else []) +
                          (["--commercial", args.commercial] if args.commercial else []) +
                          (["--genre-pack", args.genre_pack] if args.genre_pack else []) +
                          (["--genre-prose-card", args.genre_prose_card] if args.genre_prose_card else []) +
                          (["--craft-card", args.craft_card] if args.craft_card else []) +
                          (["--distilled", args.distilled] if args.distilled else []) +
                          (["--tracking-state", args.tracking_state] if args.tracking_state else []) +
                          (["--out", args.out] if args.out else []))
    if args.cmd == "写作":
        # 缺省 prompt 时自动注入
        if args.prompt:
            prompt = args.prompt
        else:
            name = Path(args.voice).stem.replace("-voice-card", "")
            gen = ROOT / "prompts" / "generated" / f"{name}-writing-prompt.md"
            if not gen.exists():
                print(f"✗ 写作 prompt 不存在，先运行: novel 注入 {args.voice}")
                return 1
            prompt = str(gen)
        return run_script("write.py", [
            "--prompt", prompt, "--chapter", args.chapter, "--task", args.task,
            "--novel-dir", args.novel_dir, "--novel-name", args.novel_name,
            "--words", args.words, "--voice", args.voice,
            "--target-score", args.target_score,
            "--max-attempts", args.max_attempts] + (["--dry-run"] if args.dry_run else []))
    if args.cmd == "打分":
        return run_script("consistency.py", [args.voice, args.chapter])
    if args.cmd == "报告":
        return run_script("report.py", [args.voice] +
                          (["--structure", args.structure] if args.structure else []) +
                          (["--commercial", args.commercial] if args.commercial else []) +
                          (["--title", args.title] if args.title else []) +
                          (["--out", args.out] if args.out else []))
    if args.cmd == "笔法报告":
        return run_script("report_craft.py", [args.craft_card] +
                          (["--out", args.out] if args.out else []))
    if args.cmd == "校验":
        return run_script("validate.py", [args.asset] +
                          (["--kind", args.kind] if args.kind else []))
    if args.cmd == "合规":
        return run_script("compliance.py", [args.asset, args.book])
    if args.cmd == "组装":
        return run_script("assemble.py", [args.name, "--genre", args.genre] +
                          (["--skip-craft"] if args.skip_craft else []))
    if args.cmd == "同步检查":
        return run_script("asset_sync_check.py",
                          ([args.book] if args.book else []))
    if args.cmd == "回填元数据":
        return run_script("backfill_meta.py",
                          ([args.book] if args.book else []) +
                          (["--dry-run"] if args.dry_run else []))
    if args.cmd == "模型":
        if args.test:
            return run_script("llm_client.py", [args.test])
        return run_script("model_config.py", ["list"])
    if args.cmd == "状态":
        return cmd_status()
    if args.cmd == "重置管理员密码":
        return cmd_reset_admin_password()
    ap.print_help()
    return 0


if __name__ == "__main__":
    _configure_console_encoding()
    sys.exit(main())
