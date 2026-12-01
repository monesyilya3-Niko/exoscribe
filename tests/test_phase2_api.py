"""阶段二 API 集成测试（W15 spec 要求）。

覆盖：13 个新端点走 router.dispatch + 错误包裹。
延迟 import router 避免模块级副作用。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = None
_SAVED = {}


def setUpModule():
    global _TMP, _SAVED
    from gui import config
    _TMP = tempfile.mkdtemp(prefix="phase2_api_")
    _SAVED["ROOT_DIR"] = config.ROOT_DIR
    config.ROOT_DIR = Path(_TMP)
    for name in ("STATE_ROOT", "STATE_JSON_DIR", "ASSETS_ROOT", "NOVEL_DIR",
                 "CORPUS_DIR", "PROMPTS_DIR", "REPORTS_DIR",
                 # 派生常量是导入期快照，patch STATE_ROOT 带不动，必须一起重定向。
                 "DB_PATH", "LOCK_PATH"):
        _SAVED[name] = getattr(config, name)
        setattr(config, name, config.ROOT_DIR / name.lower())
    config.ASSETS_ROOT.mkdir(parents=True, exist_ok=True)
    config.NOVEL_DIR.mkdir(parents=True, exist_ok=True)
    config.CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    config.PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
    vc = {
        "meta": {"title": "测试书", "genre": "campus-redemption", "confidence": 0.9},
        "narration": {"pov": "third_limited"},
        "dialogue": {"character_voices": []},
        "emotion_handling": {"mode": "体感"},
        "banned": {"never_used_words": []},
    }
    (config.ASSETS_ROOT / "testbook-voice-card.json").write_text(
        json.dumps(vc, ensure_ascii=False), encoding="utf-8")


def tearDownModule():
    from gui import config
    for name, value in _SAVED.items():
        setattr(config, name, value)
    if _TMP:
        shutil.rmtree(_TMP, ignore_errors=True)


def _dispatch(method, path, body=None, query=None):
    from gui.services import ServiceError

    from gui import router
    try:
        resp, _ct = router.dispatch(method, path, body or {}, query or {})
        return resp
    except ServiceError as exc:
        return {"code": exc.code, "message": str(exc), "data": None}


class TestRouteRegistration(unittest.TestCase):
    def test_writing_quality_routes_registered(self):
        # 2026-09-29：POST /api/writing/projects（新建写作项目）加入后 13→14。
        # 2026-09-30：写作创作页新增 14 条路由（大纲/人物/便签/统计/导出），14→28。
        # 2026-10-10：新增大纲批量重排（outlines/reorder）与去 AI 味检测（deslop），28→30。
        # 2026-10-10：新增项目元数据管理（GET/POST /api/writing/projects/.../meta），30→32。
        # 2026-10-15：新增跨语种字数统计（POST /api/writing/count-words），32→33。
        # 2026-10-15：新增章节情绪张力波形分析（POST /api/writing/tension-analysis），33→34。
        from gui import router
        new_routes = [r for r in router.ROUTES
                      if '/api/writing/' in r[1].pattern or '/api/quality/' in r[1].pattern]
        # 2026-10-23：新增商业网文读者留存流失预测（POST /api/writing/reader-retention），35→36。
        # 2026-11-03：新增写作任务取消（POST /api/writing/tasks/{id}/cancel），36→37。
        # 2026-11-17：新增项目章节列表与单章正文读取（GET /api/writing/projects/.../chapters[/{no}]），37→39。
        # 2026-11-23：新增 QC 历史报告正文读取（GET /api/quality/reports/{name}），39→40。
        # 2026-12-01：新增章节删除（DELETE /api/writing/projects/.../chapters/{no}），40→41。
        # 2026-12-01：新增写作项目删除（DELETE /api/writing/projects/{project}），41→42。
        # 2026-12-01：新增写作项目重命名（POST /api/writing/projects/{project}/rename），42→43。
        self.assertEqual(len(new_routes), 43, f"Expected 43 routes, got {len(new_routes)}")


class TestWritingEndpoints(unittest.TestCase):
    def test_tension_analysis(self):
        resp = _dispatch('POST', '/api/writing/tension-analysis', {
            'text': '剑光纵横！狂暴的杀气崩裂天地，他咬紧牙关，目眦欲裂地斩出最后一剑！',
            'benchmark': 'classic',
            'segments_count': 5,
        })
        self.assertEqual(resp['code'], 0)
        self.assertIn('tension_curve', resp['data'])
        self.assertEqual(len(resp['data']['tension_curve']), 5)
        self.assertIn('benchmark_curve', resp['data'])
        self.assertEqual(len(resp['data']['benchmark_curve']), 5)
        self.assertIn('pacing_feedback', resp['data'])

    def test_projects(self):
        resp = _dispatch('GET', '/api/writing/projects')
        self.assertEqual(resp['code'], 0)
        self.assertIsInstance(resp['data'], list)

    def test_inject(self):
        resp = _dispatch('POST', '/api/writing/inject',
                         {'voice': 'voice:testbook-voice-card'})
        self.assertEqual(resp['code'], 0)
        self.assertIn('prompt', resp['data'])
        self.assertGreater(resp['data']['char_count'], 0)

    def test_inject_missing_voice_400(self):
        resp = _dispatch('POST', '/api/writing/inject', {})
        self.assertEqual(resp['code'], 400)

    def test_generate_missing_voice_400(self):
        resp = _dispatch('POST', '/api/writing/generate', {
            'project': 'apitest', 'chapter_no': 1, 'task': '测试',
        })
        self.assertEqual(resp['code'], 400)

    def test_score(self):
        resp = _dispatch('POST', '/api/writing/score', {
            'voice': 'voice:testbook-voice-card',
            'text': '测试内容。' * 30,
        })
        self.assertEqual(resp['code'], 0)
        self.assertIn('consistency', resp['data'])
        self.assertIn('quality', resp['data'])

    def test_assemble_empty_genre_400(self):
        resp = _dispatch('POST', '/api/writing/assemble', {'name': 'x', 'genre': ''})
        self.assertEqual(resp['code'], 400)

    def test_assemble_candidates(self):
        resp = _dispatch('GET', '/api/writing/assemble-candidates')
        self.assertEqual(resp['code'], 0)
        self.assertIsInstance(resp['data'], list)

    def test_task_not_found_404(self):
        resp = _dispatch('GET', '/api/writing/tasks/nonexistent')
        self.assertEqual(resp['code'], 404)


class TestQualityEndpoints(unittest.TestCase):
    def test_check(self):
        resp = _dispatch('POST', '/api/quality/check', {
            'text': '测试内容。' * 30,
            'voice': 'voice:testbook-voice-card',
        })
        self.assertEqual(resp['code'], 0)

    def test_check_no_input_400(self):
        resp = _dispatch('POST', '/api/quality/check', {})
        self.assertEqual(resp['code'], 400)

    def test_reports(self):
        resp = _dispatch('GET', '/api/quality/reports')
        self.assertEqual(resp['code'], 0)
        self.assertIsInstance(resp['data'], list)

    def test_task_not_found_404(self):
        resp = _dispatch('GET', '/api/quality/tasks/nonexistent')
        self.assertEqual(resp['code'], 404)
