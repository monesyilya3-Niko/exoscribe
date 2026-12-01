"""多平台适配服务层：起点 / 番茄 / 晋江 / 七猫 格式支持。

提供各平台的章节格式、字数要求、导出适配。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import engine_adapter, text_access
from .logging_setup import get_logger
from .services import ServiceError

_log = get_logger("platform_service")

# 平台配置
PLATFORMS = {
    "qidian": {
        "name": "起点中文网",
        "chapter_min_chars": 2000,
        "chapter_max_chars": 5000,
        "chapter_format": "第{num}章 {title}",
        "title_max_len": 30,
        "supports_serialization": True,
        "climax_interval": "8-12章",
        "dialogue_sweet_spot": (20.0, 45.0),
        "rhythm_type": "长线升级·世界观宏大·智斗博弈",
        "platform_taboos": ["主角无原则圣母", "战力严重崩坏", "反派无脑降智", "通篇白话纯对白水文"],
        "genre_whitelist": [
            "玄幻", "奇幻", "武侠", "仙侠", "都市", "现实", "军事", "历史",
            "游戏", "体育", "科幻", "悬疑", "轻小说", "短篇",
        ],
    },
    "fanqie": {
        "name": "番茄小说",
        "chapter_min_chars": 1500,
        "chapter_max_chars": 4000,
        "chapter_format": "第{num}章 {title}",
        "title_max_len": 20,
        "supports_serialization": True,
        "climax_interval": "2-3章",
        "dialogue_sweet_spot": (25.0, 55.0),
        "rhythm_type": "短平快·300字入戏·高频碾压打脸",
        "platform_taboos": ["开篇大段设定说明文", "主角憋屈隐忍不还手", "章末无悬念钩子", "节奏拖沓慢热"],
        "genre_whitelist": [
            "都市", "玄幻", "悬疑", "历史", "科幻", "言情", "武侠",
            "仙侠", "游戏", "体育", "现实", "轻小说",
        ],
    },
    "jinjiang": {
        "name": "晋江文学城",
        "chapter_min_chars": 3000,
        "chapter_max_chars": 8000,
        "chapter_format": "第{num}章 {title}",
        "title_max_len": 40,
        "supports_serialization": True,
        "climax_interval": "4-6章",
        "dialogue_sweet_spot": (35.0, 60.0),
        "rhythm_type": "人设细腻·情感推拉·修罗场张力",
        "platform_taboos": ["主角人设崩塌OOC", "油腻古早霸总台词", "通篇枯燥陈述缺乏神态微表情", "低俗低质擦边"],
        "genre_whitelist": [
            "言情", "纯爱", "无CP", "奇幻", "武侠", "仙侠", "都市",
            "悬疑", "科幻", "游戏", "轻小说", "短篇",
        ],
    },
    "qimao": {
        "name": "七猫小说",
        "chapter_min_chars": 1500,
        "chapter_max_chars": 4000,
        "chapter_format": "第{num}章 {title}",
        "title_max_len": 20,
        "supports_serialization": True,
        "climax_interval": "3-5章",
        "dialogue_sweet_spot": (25.0, 50.0),
        "rhythm_type": "下沉爽感·阶级反差·强势归来逆袭",
        "platform_taboos": ["长篇受辱无底牌反制", "世界观过于晦涩深奥", "主角行事优柔寡断"],
        "genre_whitelist": [
            "都市", "玄幻", "悬疑", "历史", "科幻", "言情", "武侠",
            "仙侠", "游戏", "现实", "轻小说",
        ],
    },
    "zhihu": {
        "name": "知乎盐言",
        "chapter_min_chars": 5000,
        "chapter_max_chars": 20000,
        "chapter_format": "{title}",
        "title_max_len": 50,
        "supports_serialization": False,
        "climax_interval": "1500字一反转",
        "dialogue_sweet_spot": (15.0, 40.0),
        "rhythm_type": "第一人称代入·多重反转·现实人性撕裂",
        "platform_taboos": ["第三人称疏离叙事", "无逻辑天降外挂", "开篇缺乏核心矛盾事件", "通篇注水流水账"],
        "genre_whitelist": [
            "悬疑", "言情", "脑洞", "科幻", "奇幻", "都市", "历史",
            "现实", "成长", "治愈",
        ],
    },
    "royalroad": {
        "name": "Royal Road",
        "chapter_min_chars": 1500,
        "chapter_max_chars": 6000,
        "chapter_format": "Chapter {num}: {title}",
        "title_max_len": 60,
        "supports_serialization": True,
        "climax_interval": "3-5章",
        "dialogue_sweet_spot": (20.0, 45.0),
        "rhythm_type": "Progression Fantasy · LitRPG · Hard Magic Rules · Stat Growth",
        "platform_taboos": [
            "战力设定前后矛盾 (Power retcon)",
            "主角被动无目标 (Passive protagonist)",
            "首章百科式大灌水 (Info dump opening)",
            "章末无悬念平淡收尾 (No cliffhanger)",
        ],
        "genre_whitelist": [
            "Progression Fantasy", "LitRPG", "Fantasy", "Sci-Fi", "Action",
            "Adventure", "Isekai", "Supernatural", "Comedy", "Post-Apocalyptic",
        ],
    },
    "amazon_kdp": {
        "name": "Amazon KDP",
        "chapter_min_chars": 2000,
        "chapter_max_chars": 8000,
        "chapter_format": "Chapter {num}: {title}",
        "title_max_len": 80,
        "supports_serialization": False,
        "climax_interval": "Three-Act Arc (三幕式高潮推进)",
        "dialogue_sweet_spot": (25.0, 50.0),
        "rhythm_type": "Commercial Bestseller · Escalating Stakes · Character Agency",
        "platform_taboos": [
            "超长段落文本墙 (Wall of text formatting)",
            "叙述者直白宣告情绪 (Telling emotion conclusions)",
            "前三章缺乏核心触发事件 (Slow inciting incident)",
        ],
        "genre_whitelist": [
            "Epic Fantasy", "Urban Fantasy", "Science Fiction", "Thriller",
            "Romance", "Progression Fantasy", "Mystery", "Historical Fiction",
        ],
    },
    "webnovel": {
        "name": "Webnovel",
        "chapter_min_chars": 1200,
        "chapter_max_chars": 6000,
        "chapter_format": "Chapter {num}: {title}",
        "title_max_len": 60,
        "supports_serialization": True,
        "climax_interval": "3-5章",
        "dialogue_sweet_spot": (20.0, 50.0),
        "rhythm_type": "Global Eastern Fantasy · Fast Paced System · Face-Slapping & Power Fantasy",
        "platform_taboos": [
            "文化专有名词缺乏解释 (Unexplained cultural terms / Pinyin jargon)",
            "开篇缺乏核心金手指机制 (Slow start without goldfinger)",
            "升级断层缺乏因果代入 (Unearned power leaps)",
            "过度生硬的机器翻译腔 (Machine translation artifacts)",
        ],
        "genre_whitelist": [
            "Eastern Fantasy", "Video Games", "Sci-Fi", "Urban Life", "Fantasy",
            "Reincarnation", "System", "Romance", "Martial Arts", "Anime & Comics",
        ],
    },
}


def list_platforms() -> list[dict[str, Any]]:
    """列出支持的平台。"""
    return [
        {
            "id": pid,
            "name": p["name"],
            "chapter_min_chars": p["chapter_min_chars"],
            "chapter_max_chars": p["chapter_max_chars"],
            "supports_serialization": p["supports_serialization"],
            "climax_interval": p.get("climax_interval", ""),
            "rhythm_type": p.get("rhythm_type", ""),
            "genre_count": len(p["genre_whitelist"]),
        }
        for pid, p in PLATFORMS.items()
    ]


def get_platform(platform_id: str) -> dict[str, Any]:
    """获取平台详情。

    2026-09-23（总工排查）修正错误码：本函数的 ``platform_id`` 来自**路径**
    （路由 ``GET /api/platform/{platform_id}``），语义是「按 id 取资源」，
    因此不存在时按 ``gui/router.py`` 的约定应返回 **404 资源不存在**，
    而非 400 参数错误。其余三个平台接口的 platform_id 来自**请求体**
    （``/platform/check`` / ``format`` / ``export``），属参数校验，维持 400。
    前端不区分 400/404（只展示 message），故无兼容性风险。
    """
    if platform_id not in PLATFORMS:
        raise ServiceError(f"不支持的平台: {platform_id}", 404)
    return {"id": platform_id, **PLATFORMS[platform_id]}


def platform_char_count(text: str) -> int:
    """平台口径字数：**去空白字符数**（与导出 / 写作统计一致）。

    2026-12-01 实测缺陷：合规检查与签约诊断原先用 ``len(text)``——把换行与
    缩进空白都算进字数。于是只要多敲空行，就能把明显不够字数的短章顶过平台
    下限：

        番茄下限 1500：len=1550（可见内容仅 1200）→ compliant=True
        Webnovel 下限 1200：len=1250（可见内容仅 942）→ compliant=True

    而平台侧按真实字数判，用户会拿着"已合规"的稿子被拒。改为与本产品其它
    字数统计同一口径（``writing_extra.count_words``）。
    """
    from . import writing_extra

    return writing_extra.count_words(text)


def check_chapter_compliance(platform_id: str, chapter_text: str,
                              chapter_title: str = "") -> dict[str, Any]:
    """检查章节是否符合平台要求。"""
    if platform_id not in PLATFORMS:
        raise ServiceError(f"不支持的平台: {platform_id}", 400)
    if not isinstance(chapter_text, str):
        raise ServiceError("chapter_text 必须为字符串", 400)
    if chapter_title is None:
        chapter_title = ""
    if not isinstance(chapter_title, str):
        raise ServiceError("chapter_title 必须为字符串", 400)
    p = PLATFORMS[platform_id]

    char_count = platform_char_count(chapter_text)
    issues = []

    # 字数检查
    if char_count < p["chapter_min_chars"]:
        issues.append({
            "type": "word_count",
            "severity": "error",
            "message": f"字数 {char_count} 不足，{p['name']} 要求最少 {p['chapter_min_chars']} 字",
        })
    elif char_count > p["chapter_max_chars"]:
        issues.append({
            "type": "word_count",
            "severity": "warning",
            "message": f"字数 {char_count} 超出建议上限 {p['chapter_max_chars']} 字",
        })

    # 标题检查
    if chapter_title:
        if len(chapter_title) > p["title_max_len"]:
            issues.append({
                "type": "title_length",
                "severity": "warning",
                "message": f"标题长度 {len(chapter_title)} 超出建议 {p['title_max_len']} 字",
            })

    # 内容检查
    if not chapter_text.strip():
        issues.append({
            "type": "empty_content",
            "severity": "error",
            "message": "章节内容为空",
        })

    # 敏感词简单检查
    sensitive_words = ['政治', '色情', '赌博', '毒品', '暴力']
    found_sensitive = [w for w in sensitive_words if w in chapter_text]
    if found_sensitive:
        issues.append({
            "type": "sensitive_content",
            "severity": "warning",
            "message": f"包含可能的敏感词: {', '.join(found_sensitive)}",
        })

    has_error = any(i["severity"] == "error" for i in issues)

    return {
        "platform": p["name"],
        "platform_id": platform_id,
        "char_count": char_count,
        "title_length": len(chapter_title) if chapter_title else 0,
        "compliant": not has_error,
        "issues": issues,
        "requirements": {
            "min_chars": p["chapter_min_chars"],
            "max_chars": p["chapter_max_chars"],
            "title_max_len": p["title_max_len"],
        },
    }


_INFO_DUMP_KEYWORDS = [
    "在这个世界", "很久很久以前", "相传数万年前", "历史悠久", "众所周知",
    "力量体系分为", "地理位置极为特殊", "根据上古文献记载", "天地初开之际",
    "这片大陆上", "修仙境界划分为", "追溯到太古时期", "浩瀚的大陆"
]

_AI_SLOP_PHRASES = [
    "心中涌起一股暖流", "宛如天神下凡", "深知这个道理", "眼神中闪烁着复杂的光芒",
    "嘴角勾起一抹弧度", "不由得倒吸了一口凉气", "在心中默默发誓", "感到无比的震惊与愤怒",
    "仿佛在诉说着曾经的过往", "这一刻，时间仿佛静止了", "不是因为别的，而是因为",
    "在这寂静的夜里", "无形之中散发着", "仿佛能够穿透一切", "一时间，空气陷入了沉默"
]


def diagnose_chapter(platform_id: str, chapter_text: str,
                     chapter_title: str = "", chapter_num: int = 1) -> dict[str, Any]:
    """网文签约过稿深度诊断（黄金三章自检、说明文劝退度分析、全平台专属审核规则）。"""
    if platform_id not in PLATFORMS:
        raise ServiceError(f"不支持的平台: {platform_id}", 400)
    if not isinstance(chapter_text, str):
        raise ServiceError("chapter_text 必须为字符串", 400)
    if chapter_title is None:
        chapter_title = ""
    if not isinstance(chapter_title, str):
        raise ServiceError("chapter_title 必须为字符串", 400)
    try:
        c_num = int(chapter_num)
        if c_num < 1:
            c_num = 1
    except (TypeError, ValueError):
        c_num = 1

    p = PLATFORMS[platform_id]
    char_count = platform_char_count(chapter_text)
    score = 100
    veto_risks: list[str] = []
    actionable_fixes: list[str] = []

    # 1. 篇幅达标度
    min_c = p["chapter_min_chars"]
    max_c = p["chapter_max_chars"]
    if char_count < min_c:
        deficit = min_c - char_count
        score -= min(35, int(deficit / min_c * 40))
        veto_risks.append(f"字数不足：当前 {char_count} 字，低于 {p['name']} 最低签约门槛 {min_c} 字（缺 {deficit} 字）")
        actionable_fixes.append(f"将本章核心冲突或情绪推进补充完整，扩写至 {min_c} 字以上")
    elif char_count > max_c:
        score -= 5
        veto_risks.append(f"单章偏长：当前 {char_count} 字超出建议上限 {max_c} 字，可能造成单章定价偏高或阅读疲劳")
        actionable_fixes.append("建议在剧情转折处拆分为两章，以提升留存与追读率")

    # 2. 黄金开篇前 300 字检测（特别是前三章）
    opening_snippet = chapter_text[:300].strip()
    is_early_chapter = c_num <= 3
    has_dialogue_or_action = any(q in opening_snippet for q in ('"', "“", "”", "：")) or any(
        act in opening_snippet for act in ("退婚", "死", "杀", "冷笑", "拔剑", "签", "跪", "滚", "跑", "巴掌", "离婚", "系统")
    ) or any(
        act in opening_snippet.lower() for act in ("strike", "blade", "sword", "blood", "kill", "duck", "fight", "attack", "shout", "scream", "punch", "yell", "roar", "run", "system", "interface", "ding")
    )
    found_info_dump = [k for k in _INFO_DUMP_KEYWORDS if k in opening_snippet]

    if is_early_chapter:
        if found_info_dump:
            score -= 25
            veto_risks.append(f"头号劝退点：开篇前300字陷入大段背景/历史说明文（命中：{', '.join(found_info_dump)}）")
            actionable_fixes.append("删去开篇背景设定，直接从主角面临的生死危机、剧烈冲突或对话场景切入（先打起来，设定随剧情自然展开）")
        elif not has_dialogue_or_action:
            score -= 15
            veto_risks.append("开篇节奏较缓：前300字缺乏鲜明的动作冲突、人物对话或紧迫悬念")
            actionable_fixes.append("前三句植入核心钩子或悬念（如危机、反常事件或倒计时），抓住前三秒阅读注意力")

    # 3. 对话密度分析
    from . import engine_adapter
    dialogue_chars = engine_adapter.dialogue_char_count(chapter_text)
    dialogue_ratio = round((dialogue_chars / char_count) * 100, 1) if char_count > 0 else 0
    if char_count > 500:
        if dialogue_ratio < 12.0:
            score -= 15
            veto_risks.append(f"对话密度过低（{dialogue_ratio}%）：通篇叙述说明，读者极易产生视觉与心理疲劳")
            actionable_fixes.append("将部分陈述句转换为人物交锋对白，用角色的说话态度表现性格冲突")
        elif dialogue_ratio > 65.0:
            score -= 10
            veto_risks.append(f"对话密度过高（{dialogue_ratio}%）：通篇纯对白，缺乏环境渲染与神态动作支撑")
            actionable_fixes.append("在台词间穿插角色的微表情、肢体动作与潜台词动作节拍（action beats）")

    # 4. AI味俗套词排查
    found_slop = [phrase for phrase in _AI_SLOP_PHRASES if phrase in chapter_text]
    if found_slop:
        deduction = min(20, len(found_slop) * 5)
        score -= deduction
        veto_risks.append(f"AI味俗套表达过多（命中 {len(found_slop)} 处：{', '.join(found_slop[:3])}）")
        actionable_fixes.append("使用写作台【去AI味体检】功能，将书面说明腔与陈词滥调替换为自然网文口语表达")

    # 5. 全平台专属风格深度自检
    if platform_id == "zhihu" and "我" not in chapter_text[:500]:
        score -= 20
        veto_risks.append("知乎盐言风格偏离：前500字未见第一人称“我”，知乎读者偏好第一人称沉浸式代入")
        actionable_fixes.append("知乎短篇故事建议改为第一人称主视角叙事，直接拉满代入感与情绪撕裂度")
    elif platform_id == "fanqie" and is_early_chapter and score < 80:
        veto_risks.append("番茄完读率预警：前三章节奏偏慢，番茄算法推荐严重依赖前三章读完率")
        actionable_fixes.append("在第1章结尾必须设计强悬念钩子，第2-3章必须安排一次小型爽点兑现")
    elif platform_id == "qidian":
        virgin_mary_keywords = ["原谅了他", "得饶人处且饶人", "放虎归山", "心中不忍放过", "饶他不死"]
        found_holy = [k for k in virgin_mary_keywords if k in chapter_text]
        if found_holy:
            score -= 15
            veto_risks.append(f"起点读者大忌：主角出现无原则圣母行为（命中：{', '.join(found_holy)}）")
            actionable_fixes.append("起点读者极重杀伐果断与合理自保，消除圣母行为，改为主角权衡利弊后的果决处置")
        if dialogue_ratio > 55.0 and char_count > 1000:
            score -= 10
            veto_risks.append(f"起点宏大叙事失衡：对话占比高达 {dialogue_ratio}%，缺乏世界观、博弈与心理铺垫")
            actionable_fixes.append("起点长线文需要更扎实的势力背景与环境博弈描写，精简纯对白，增加局势分析与动作细节")
    elif platform_id == "jinjiang":
        greasy_phrases = ["小妖精", "女人你成功引起了我的注意", "不知好歹的小东西", "玩火自焚"]
        found_greasy = [k for k in greasy_phrases if k in chapter_text]
        if found_greasy:
            score -= 20
            veto_risks.append(f"晋江人设大忌：出现油腻古早霸总俗套台词（命中：{', '.join(found_greasy)}）")
            actionable_fixes.append("彻底删除油腻俗套用语，改为符合现代审美的互相尊重、平等推拉与眼神细节")
        emotional_keywords = ["眼神", "心跳", "指尖", "微怔", "垂眸", "呼吸", "眼底", "轻颤", "下意识"]
        if not any(k in chapter_text for k in emotional_keywords) and char_count > 800:
            score -= 10
            veto_risks.append("晋江情感张力不足：本章未见眼神、心跳、微表情等细腻神态描写")
            actionable_fixes.append("晋江读者极重心理共鸣，在两人互动关键节点补充神态微表情与潜台词动作节拍")
    elif platform_id == "qimao":
        insult_keywords = ["废物", "穷光蛋", "上门女婿", "窝囊废", "倒插门"]
        has_insult = any(k in chapter_text[:800] for k in insult_keywords)
        counter_keywords = ["底牌", "战神", "至尊", "神医", "龙王", "系统", "余额", "冷笑", "下跪", "大佬"]
        has_counter = any(k in chapter_text[:1200] for k in counter_keywords)
        if is_early_chapter and has_insult and not has_counter:
            score -= 15
            veto_risks.append("七猫爽点脱节预警：开篇主角受尽侮辱嘲讽，但前千字内未见任何反制底牌或爽点预期")
            actionable_fixes.append("下沉免费流极忌漫长憋屈，在受辱后 500 字内必须展示隐秘底牌或反打脸前置伏笔")
    elif platform_id == "royalroad":
        rr_infodump_words = [
            "in this world", "thousands of years ago", "the history of", "according to ancient records",
            "as everyone knows", "the magic system was divided into", "power levels were categorized",
        ]
        found_rr_dump = [k for k in rr_infodump_words if k in chapter_text[:500].lower()]
        if is_early_chapter and found_rr_dump:
            score -= 20
            veto_risks.append(f"Royal Road 读者大忌：开篇陷入大段百科式世界观说明（命中：{', '.join(found_rr_dump)}）")
            actionable_fixes.append("Royal Road 读者偏好即时行动与危机切入（In Media Res），将静态设定转化为行动中的动态发现")
        
        stat_boxes = parse_stat_box(chapter_text)
        if stat_boxes:
            box_chars = sum(len(b["raw_text"]) for b in stat_boxes)
            if box_chars > char_count * 0.45:
                score -= 10
                veto_risks.append("属性面板占用篇幅过大（超过单章 45%），可能引起读者注水差评")
                actionable_fixes.append("建议仅展示发生变动的核心属性，或使用 [spoiler=Status] 折叠完整面板")
        
        ending_snippet = chapter_text[-300:].strip()
        cliffhanger_cues = ["?", "？", "!", "！", "...", "……", "suddenly", "silence", "shadow", "door", "stared", "approached", "heard"]
        if is_early_chapter and not any(cue in ending_snippet.lower() for cue in cliffhanger_cues):
            score -= 10
            veto_risks.append("Royal Road 追读留存预警：首发章节结尾较为平淡，缺乏刺激下一章点击的悬念钩子")
            actionable_fixes.append("在章末抛出新危机、突发转折或未揭晓奖励，驱动读者点击 'Next Chapter'")
    elif platform_id == "amazon_kdp":
        paras = [p.strip() for p in chapter_text.split("\n") if p.strip()]
        long_paras = [p for p in paras if len(p) > 800]
        if long_paras:
            score -= 15
            veto_risks.append(f"Kindle 移动端阅读排版大忌：存在 {len(long_paras)} 个超长段落（>800字），在电子阅读器上会形成窒息的“文本墙（Wall of Text）”")
            actionable_fixes.append("将大段叙述按说话人转换、动作节奏或感官转换拆分为短段落，保持视觉呼吸感")
        
        passive_cues = ["he waited for someone", "she had no choice but", "nothing ever happened", "he was forced to wait", "bored"]
        found_passive = [k for k in passive_cues if k in chapter_text[:600].lower()]
        if is_early_chapter and found_passive:
            score -= 15
            veto_risks.append("KDP 商业受众劝退点：主角表现出被动无聊或缺乏主动目标")
            actionable_fixes.append("商业畅销小说强调主角的主动能动性（Protagonist Agency），开篇即赋予其清晰的当下欲望或紧迫阻碍")
    elif platform_id == "webnovel":
        wn_jargon = ["dantian", "qi sea", "shifu", "martial nephew", "daoist friend", "immortal venerable", "face slapping"]
        found_jargon = [k for k in wn_jargon if k in chapter_text[:600].lower()]
        if is_early_chapter and len(found_jargon) >= 3:
            score -= 15
            veto_risks.append(f"Webnovel 出海读者门槛预警：前 600 字密集出现东方专有拼音术语（命中：{', '.join(found_jargon)}），海外新读者极易劝退")
            actionable_fixes.append("建议对修仙术语增加西方化通用意译（如用 'Spiritual Core' 代替单纯 'Dantian'）或通过上下文白描释义")

        system_cues = ["system", "interface", "ding", "panel", "awakened", "reborn", "cheat", "talent", "level", "stat"]
        if is_early_chapter and not any(cue in chapter_text[:600].lower() for cue in system_cues):
            score -= 10
            veto_risks.append("Webnovel 商业流核心看点偏弱：黄金开篇未明确展示金手指、系统或独特天赋线索")
            actionable_fixes.append("Webnovel 平台读者高度偏好快节奏爽点，开篇建议尽早亮出核心金手指机制")

    score = max(20, min(100, score))
    if score >= 85:
        grade = "A"
        signing_prob = "高（具备高过稿潜力）"
    elif score >= 70:
        grade = "B"
        signing_prob = "中（基本合格，建议按优化建议调整后投递）"
    else:
        grade = "C"
        signing_prob = "低（存在明显硬伤，容易被编辑当场秒拒）"

    return {
        "platform": p["name"],
        "platform_id": platform_id,
        "chapter_num": c_num,
        "char_count": char_count,
        "score": score,
        "grade": grade,
        "signing_prob": signing_prob,
        "dialogue_ratio": dialogue_ratio,
        "veto_risks": veto_risks,
        "actionable_fixes": actionable_fixes,
    }



#: 章节标题自带的章号前缀（"第1章"、"第三十二章 "、"Chapter 3：" …）。
_CHAPTER_PREFIX_RE = re.compile(
    r"^\s*(?:第\s*[0-9零〇一二三四五六七八九十百千万两]{1,8}\s*[章节回]"
    r"|chapter\s*[0-9]+)\s*[:：、.·\-—]?\s*",
    re.IGNORECASE)


def format_chapter(platform_id: str, chapter_num: int, title: str,
                   content: str) -> dict[str, Any]:
    """按平台格式化章节。"""
    if platform_id not in PLATFORMS:
        raise ServiceError(f"不支持的平台: {platform_id}", 400)
    if not isinstance(title, str):
        raise ServiceError("title 必须为字符串", 400)
    if not isinstance(content, str):
        raise ServiceError("content 必须为字符串", 400)
    # 章号会直接拼进投稿标题，0 或负数会产出"第-3章 …"这种能一路贴到编辑眼前的垃圾
    if not isinstance(chapter_num, int) or isinstance(chapter_num, bool) or chapter_num < 1:
        raise ServiceError("chapter_num 必须为正整数", 400)
    p = PLATFORMS[platform_id]

    # 格式化标题：只有模板自己会补 {num} 时才剥掉原标题的章号前缀，
    # 否则"第1章 初见"会变成"第1章 第1章 初见"（2026-10-08 实测到的重复前缀）。
    # 知乎模板是纯 "{title}"，不剥——剥了就把章号整个丢了。
    fmt = p["chapter_format"]
    m = _CHAPTER_PREFIX_RE.match(title) if "{num}" in fmt else None
    if m is None:
        formatted_title = fmt.format(num=chapter_num, title=title)
    else:
        bare = title[m.end():].strip()
        # 标题只有章号（"第1章"）或空：前者原样保留，后者补一个光秃秃的章号。
        formatted_title = fmt.format(num=chapter_num, title=bare) if bare else (
            title.strip() or f"第{chapter_num}章")
    # 空标题会让模板留下"第1章 "这种尾巴，导出稿里看着像手没擦干净。
    formatted_title = formatted_title.rstrip()

    # 组装完整章节
    full_chapter = f"{formatted_title}\n\n{content}"

    return {
        "platform": p["name"],
        "platform_id": platform_id,
        "formatted_title": formatted_title,
        "full_chapter": full_chapter,
        "char_count": platform_char_count(full_chapter),
        "content_char_count": platform_char_count(content),
    }


def export_book_for_platform(platform_id: str, book_dir: str) -> dict[str, Any]:
    """将整本书导出为平台适配格式。

    读取章节目录，按平台格式化并检查合规性。
    """
    if not isinstance(platform_id, str):
        raise ServiceError("platform_id 必须为字符串", 400)
    if not isinstance(book_dir, str):
        raise ServiceError("book_dir 必须为字符串", 400)
    if platform_id not in PLATFORMS:
        raise ServiceError(f"不支持的平台: {platform_id}", 400)
    p = PLATFORMS[platform_id]

    # book_dir 自 2026-10-08 起不再限制目录（用户稿子常在项目外），
    # 可读范围改由 text_access 按内容收紧：正文扩展名 + 非符号链接 + 体积上限。
    chapter_files = text_access.text_files_in(book_dir, field="book_dir")
    # 必须按**真实章号**排序与编号（2026-11-05 修）。
    #
    # 原实现是 ``enumerate(chapter_files, 1)``，而 text_files_in 按**文件名字典序**
    # 排序——于是 ``第10章`` 排在 ``第1章`` 前面，循环序号把「第10章」编成第 1 章。
    # 实测（4 个文件 第1/第2/第10/第11 章）::
    #
    #   [(1,'第1章 标题10'), (2,'第2章 标题11'), (3,'第3章 标题1'), (4,'第4章 标题2')]
    #
    # 任何按 ``第N章`` 命名的 10 章以上稿件，投稿稿章号全错。
    # 现在用 chapter_loader 的章号解析（它认 第N章 / chapter-N / 纯数字），
    # 取不到章号的文件（设定笔记、番外等）排到末尾并保持文件名序。
    numbered: list[tuple[int, Path]] = []
    unnumbered: list[Path] = []
    for fp in chapter_files:
        no = engine_adapter.chapter_number_from_path(fp)
        if no is not None:
            numbered.append((no, fp))
        else:
            unnumbered.append(fp)
    numbered.sort(key=lambda x: x[0])

    used_nums: set[int] = {no for no, _ in numbered}
    next_auto_num = max(used_nums, default=0) + 1
    ordered_pairs: list[tuple[int, Path]] = []
    seen_assigned: set[int] = set()
    for no, fp in numbered:
        if no in seen_assigned:
            while next_auto_num in used_nums or next_auto_num in seen_assigned:
                next_auto_num += 1
            assigned = next_auto_num
            next_auto_num += 1
        else:
            assigned = no
        seen_assigned.add(assigned)
        ordered_pairs.append((assigned, fp))
    for fp in unnumbered:
        while next_auto_num in used_nums or next_auto_num in seen_assigned:
            next_auto_num += 1
        seen_assigned.add(next_auto_num)
        ordered_pairs.append((next_auto_num, fp))
        next_auto_num += 1

    chapters = []
    total_chars = 0
    non_compliant = 0

    for num, fp in ordered_pairs:
        try:
            # 走 text_access 而不是 Path.read_text：国内稿子大量是 GBK，
            # 只按 UTF-8 解会让整章被静默跳过，导出的书凭空少一章。
            content = text_access.read_text(fp, field="book_dir")
        except ServiceError as exc:
            _log.warning(f"导出跳过无法读取的章节 {fp.name}: {exc.message}")
            continue

        # 提取标题：剥除 Markdown 标题前缀，并判定首行是否确为标题，防止无标题稿丢失第一段正文
        stripped_content = content.strip()
        lines = stripped_content.split("\n", 1)
        raw_first = lines[0].strip() if lines else ""
        clean_first = re.sub(r"^#{1,6}\s*", "", raw_first).strip()
        looks_like_title = (
            bool(clean_first)
            and len(clean_first) <= 60
            and "。" not in clean_first
            and "，" not in clean_first
        )
        if looks_like_title:
            title = clean_first
            body = lines[1].strip() if len(lines) > 1 else ""
        else:
            title = f"第{num}章" if "{num}" not in p["chapter_format"] else ""
            body = stripped_content

        # 检查合规性
        compliance = check_chapter_compliance(platform_id, body, title)
        if not compliance["compliant"]:
            non_compliant += 1

        # 格式化
        formatted = format_chapter(platform_id, num, title, body)

        chapters.append({
            "num": num,
            "title": formatted["formatted_title"],
            "char_count": formatted["content_char_count"],
            "compliant": compliance["compliant"],
            "issues": compliance["issues"],
            # 正文必须带回去（2026-11-05 修）。
            #
            # format_chapter 早就产出了 full_chapter，但这里只挑了标题/字数/合规，
            # 正文被丢弃——前端文案写着「导出合并稿」，用户实际拿不到任何稿子，
            # 只看到一行统计。
            "full_chapter": formatted["full_chapter"],
        })
        total_chars += formatted["content_char_count"]

    return {
        "platform": p["name"],
        "platform_id": platform_id,
        "total_chapters": len(chapters),
        "total_chars": total_chars,
        "non_compliant_chapters": non_compliant,
        "chapters": chapters,
        "export_ready": non_compliant == 0,
        # 合并稿：前端可直接下载/复制，不必逐章拼接（2026-11-05）
        "merged_text": "\n\n".join(c["full_chapter"] for c in chapters),
    }


# ---------------------------------------------------------------------------
# LitRPG 属性面板与 Royal Road 格式化引擎
# ---------------------------------------------------------------------------

#: XML/HTML 非法控制字符（C0 段除 \t \n \r，外加 U+FFFE/U+FFFF）。
#: 与 writing_extra._escape_xml 同口径——docx/epub/shunn 早已过滤，
#: BBCode 路径也必须有，否则同一个字符在不同导出格式里表现不一致。
_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

_STAT_BOX_BRACKET_RE = re.compile(
    r"(?m)^[ \t]*(\[|【)\s*(Status(?:\s+Window)?|Character\s+Sheet|System\s+(?:Notification|Prompt)|属性面板|角色面板|状态栏|系统提示)\s*(\]|】)[ \t]*\n(.*?)(?=(?:\n[ \t]*\n|\n[ \t]*(?:\[|【)|\Z))",
    re.DOTALL | re.IGNORECASE,
)

_STAT_BOX_ASCII_RE = re.compile(
    r"(?m)^[ \t]*([+┌][-+─═]+[+┐])[ \t]*\n(.*?)\n[ \t]*([+└][-+─═]+[+┘])",
    re.DOTALL,
)

#: 边框/内容行的字符集合（ASCII 与 Unicode 方框字符）。
_BOX_BORDER_CHARS = frozenset("-+─═│|║╔╗╚╝┌┐└┘├┤┬┴┼ ═╪")
_TOP_BORDER_STARTS = frozenset("+┌╔")
_ROW_STARTS = frozenset("|│║")


def _is_box_border(line: str) -> bool:
    """该行是否是方框边框（顶边 / 分隔线 / 底边）。"""
    s = line.strip()
    if len(s) < 3 or s[0] not in _TOP_BORDER_STARTS | {"├", "╠", "└", "╚"}:
        return False
    if not any(ch in "-─═" for ch in s):
        return False
    return all(ch in _BOX_BORDER_CHARS for ch in s)


def _is_box_row(line: str) -> bool:
    """该行是否是方框内容行（``| ... |`` / ``│ ... │``）。"""
    s = line.strip()
    return len(s) >= 2 and s[0] in _ROW_STARTS and s[-1] in _ROW_STARTS


def _iter_ascii_boxes(text: str):
    """逐行扫描 ASCII / Unicode 方框，返回 (start, end, body_lines)。

    2026-12-01 实测缺陷：原实现用单条正则
    ``^[+┌][-+─═]+[+┐]\\n(.*?)\\n[+└]...`` 匹配。收尾字符类里含 ``+``，
    于是**任意一条 ``+---+`` 分隔线都会被当成块的结束边**，非贪婪模式下
    遇到第一条分隔线就收工。而"表头 + 分隔线 + 字段"正是最常见的属性面板
    画法：

        +-----------------+
        | Status Window   |
        +-----------------+     ← 老实现到此结束
        | STR: 18         |     ← 字段全部丢失
        +-----------------+

    结果 fields 恒为空且**没有任何提示**。现在改为逐行扫描：只有在
    「下一行不是本框内容行/边框」时才算块结束，分隔线不再截断。
    """
    lines = text.splitlines(keepends=True)
    i, n = 0, len(lines)
    while i < n:
        if not _is_box_border(lines[i].rstrip("\r\n")):
            i += 1
            continue
        start = i
        last = i
        j = i + 1
        while j < n:
            cur = lines[j].rstrip("\r\n")
            if _is_box_row(cur) or _is_box_border(cur):
                last = j
                j += 1
                continue
            break
        body: list[str] = []
        for k in range(start + 1, last + 1):
            cur = lines[k].rstrip("\r\n")
            if _is_box_border(cur):
                continue  # 分隔线与底边不入字段
            body.append(cur)
        start_off = sum(len(x) for x in lines[:start])
        end_off = sum(len(x) for x in lines[:last + 1])
        yield start_off, end_off, body
        i = last + 1

_STAT_BOX_BBCODE_RE = re.compile(
    r"(?ms)\[spoiler=(?:\"|')?([^\"'\]]+)(?:\"|')?\](.*?)\[/spoiler\]",
    re.IGNORECASE,
)

_STAT_FIELD_LINE_RE = re.compile(
    r"^\s*[-*•]?\s*([A-Za-z\u4e00-\u9fff\s/]+?)\s*[:：]\s*(.+?)\s*$"
)


def parse_stat_box(text: str) -> list[dict[str, Any]]:
    """解析并提取文本中的 LitRPG / Progression Fantasy 属性面板与状态栏。

    支持常见格式：
    1. 标题方括号标签块：[Status / 属性面板] ... 键值对行
    2. ASCII/Unicode 边框字符绘制的方框：+---+ 或 ┌───┐
    3. Royal Road 风格 BBCode：[spoiler=Status] 或 [box]
    """
    if not text or not isinstance(text, str):
        return []

    results: list[dict[str, Any]] = []
    seen_spans: list[tuple[int, int]] = []

    # 1. BBCode spoiler blocks [spoiler=Status]...[/spoiler]
    for m in _STAT_BOX_BBCODE_RE.finditer(text):
        title = m.group(1).strip()
        body = m.group(2).strip()
        fields: dict[str, str] = {}
        for line in body.split("\n"):
            fm = _STAT_FIELD_LINE_RE.match(line)
            if fm:
                fields[fm.group(1).strip()] = fm.group(2).strip()
        span = (m.start(), m.end())
        seen_spans.append(span)
        results.append({
            "type": "bbcode_spoiler",
            "title": title or "Status Window",
            "fields": fields,
            "raw_text": m.group(0),
            "start": m.start(),
            "end": m.end(),
            "char_count": len(m.group(0)),
        })

    # 2. ASCII/Unicode box borders（逐行扫描，见 _iter_ascii_boxes 注释）
    for box_start, box_end, body_lines in _iter_ascii_boxes(text):
        if any(s <= box_start and box_end <= e for s, e in seen_spans):
            continue
        fields: dict[str, str] = {}
        title = "Status Window"
        for line in body_lines:
            clean_l = line.strip().strip("|│║").strip()
            if not clean_l:
                continue
            fm = _STAT_FIELD_LINE_RE.match(clean_l)
            if fm:
                fields[fm.group(1).strip()] = fm.group(2).strip()
            elif "status" in clean_l.lower() or "面板" in clean_l or "sheet" in clean_l.lower():
                title = clean_l
        seen_spans.append((box_start, box_end))
        results.append({
            "type": "ascii_box",
            "title": title,
            "fields": fields,
            "raw_text": text[box_start:box_end],
            "start": box_start,
            "end": box_end,
            "char_count": box_end - box_start,
        })

    # 3. Bracketed headers [Status Window] or 【属性面板】
    for m in _STAT_BOX_BRACKET_RE.finditer(text):
        title = m.group(2).strip()
        body = m.group(4).strip()
        if any(s <= m.start() and m.end() <= e for s, e in seen_spans):
            continue
        fields = {}
        for line in body.split("\n"):
            clean_l = line.strip()
            fm = _STAT_FIELD_LINE_RE.match(clean_l)
            if fm:
                fields[fm.group(1).strip()] = fm.group(2).strip()
        span = (m.start(), m.end())
        seen_spans.append(span)
        results.append({
            "type": "bracket_window",
            "title": title,
            "fields": fields,
            "raw_text": m.group(0),
            "start": m.start(),
            "end": m.end(),
            "char_count": len(m.group(0)),
        })

    results.sort(key=lambda x: x["start"])
    return results


def format_royalroad_chapter(
    chapter_title: str,
    chapter_text: str,
    author_note_head: str = "",
    author_note_foot: str = "",
    wrap_stat_boxes: bool = True,
) -> str:
    """生成符合 Royal Road 规范的连载正文（支持作者说头尾注释与 BBCode 状态面板封装）。"""
    if not isinstance(chapter_title, str):
        raise ServiceError("chapter_title 必须为字符串", 400)
    if not isinstance(chapter_text, str):
        raise ServiceError("chapter_text 必须为字符串", 400)
    if author_note_head is not None and not isinstance(author_note_head, str):
        raise ServiceError("author_note_head 必须为字符串", 400)
    if author_note_foot is not None and not isinstance(author_note_foot, str):
        raise ServiceError("author_note_foot 必须为字符串", 400)
    if wrap_stat_boxes is not None and not isinstance(wrap_stat_boxes, bool):
        raise ServiceError("wrap_stat_boxes 必须为布尔值", 400)
    # None is treated as "not provided" to keep backward compat with callers
    # that may pass body.get("author_note_head") which can be None.
    if author_note_head is None:
        author_note_head = ""
    if author_note_foot is None:
        author_note_foot = ""
    if wrap_stat_boxes is None:
        wrap_stat_boxes = True
    # 过滤 XML/HTML 非法控制字符（2026-11-05）。
    #
    # BBCode 最终会被 Royal Road 渲染成 HTML，而 C0 控制字符（\x00-\x08、
    # \x0b、\x0c、\x0e-\x1f）在 HTML 里同样非法——原样输出会让浏览器显示
    # 乱码方块，某些站点直接拒绝提交。docx/epub/shunn 走 _escape_xml 已经
    # 过滤过，BBCode 这条路径漏了，口径不一致。
    chapter_title = _ILLEGAL_CTRL_RE.sub("", chapter_title)
    chapter_text = _ILLEGAL_CTRL_RE.sub("", chapter_text)
    author_note_head = _ILLEGAL_CTRL_RE.sub("", author_note_head or "")
    author_note_foot = _ILLEGAL_CTRL_RE.sub("", author_note_foot or "")

    body = (chapter_text or "").strip()
    if wrap_stat_boxes:
        stat_boxes = parse_stat_box(body)
        for box in reversed(stat_boxes):
            if box["type"] != "bbcode_spoiler" and box["fields"]:
                wrapped = f'[spoiler="{box["title"]}"]\n{box["raw_text"].strip()}\n[/spoiler]'
                body = body[:box["start"]] + wrapped + body[box["end"]:]

    parts: list[str] = []
    if author_note_head.strip():
        parts.append(f"[b]Author's Note:[/b]\n{author_note_head.strip()}\n\n---")

    parts.append(body)

    if author_note_foot.strip():
        parts.append(f"---\n[b]Author's Note:[/b]\n{author_note_foot.strip()}")

    return "\n\n".join(parts)
