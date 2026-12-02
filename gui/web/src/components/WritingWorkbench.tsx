// M2 写作工作台：一屏三栏沉浸创作室（Studio）+ 专业工坊流水线（Pipeline）。
import { useState, useEffect, useRef, useMemo, useCallback, lazy, Suspense } from 'react'
import Accordion from '@mui/material/Accordion'
import AccordionDetails from '@mui/material/AccordionDetails'
import AccordionSummary from '@mui/material/AccordionSummary'
import Box from '@mui/material/Box'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import ContextHelpButton from './ContextHelpButton'
import InlineGuide from './InlineGuide'
import ChapterEditor from './ChapterEditor'
import TropePanel from './TropePanel'
import Tabs from '@mui/material/Tabs'
import Tab from '@mui/material/Tab'
import Typography from '@mui/material/Typography'
import Button from '@mui/material/Button'
import TextField from '@mui/material/TextField'
import MenuItem from '@mui/material/MenuItem'
import Paper from '@mui/material/Paper'
import Alert from '@mui/material/Alert'
import Chip from '@mui/material/Chip'
import IconButton from '@mui/material/IconButton'
import Tooltip from '@mui/material/Tooltip'
import Card from '@mui/material/Card'
import LinearProgress from '@mui/material/LinearProgress'
import CircularProgress from '@mui/material/CircularProgress'
import Divider from '@mui/material/Divider'
import Dialog from '@mui/material/Dialog'
import DialogTitle from '@mui/material/DialogTitle'
import DialogContent from '@mui/material/DialogContent'
import DialogActions from '@mui/material/DialogActions'
import Snackbar from '@mui/material/Snackbar'
import EditNoteIcon from '@mui/icons-material/EditNote'
import SecurityIcon from '@mui/icons-material/Security'
import SaveIcon from '@mui/icons-material/Save'
import DeleteIcon from '@mui/icons-material/Delete'
import SettingsSuggestIcon from '@mui/icons-material/SettingsSuggest'
import PersonIcon from '@mui/icons-material/Person'
import ContentCopyIcon from '@mui/icons-material/ContentCopy'
import InputIcon from '@mui/icons-material/Input'
import TuneIcon from '@mui/icons-material/Tune'
import ViewSidebarIcon from '@mui/icons-material/ViewSidebar'
import AssessmentIcon from '@mui/icons-material/Assessment'
import TrendingUpIcon from '@mui/icons-material/TrendingUp'
import FileDownloadIcon from '@mui/icons-material/FileDownload'
import AddIcon from '@mui/icons-material/Add'
import NavigateNextIcon from '@mui/icons-material/NavigateNext'
import NotificationsActiveIcon from '@mui/icons-material/NotificationsActive'
import { InkEmptyState } from './SkeletonBlocks'
import * as clientMod from '../api/client'
import {
  writingApi,
  toolsApi,
  platformApi,
  essenceApi,
  assetApi,
  subscribeTaskEvents,
  friendlyError,
  type PoisonCheckResult,
  type DeslopResult,
  type ProjectMeta,
  type EssenceAsset,
  type OutlineItem,
  type CharacterCard,
  type NoteItem,
  type WritingStats,
  type SubmissionDiagnosisResult,
  type EssenceChain,
} from '../api/client'
import type { WritingProject, WritingTaskState, ScoreResult } from '../types'
import { useApp, useAppOptional } from '../state/AppContext'
import { useI18n } from '../state/I18nContext'
import { useUiModeOptional } from '../state/UiModeContext'
import StylePanel from './StylePanel'
import DeslopPanel from './DeslopPanel'
import InspirationWorkbench from './InspirationWorkbench'
import EssenceWorkbench from './EssenceWorkbench'
import { useWritingAssets, type WritingAssetSelection } from './useWritingAssets'
import GlossaryTooltip from './common/GlossaryTooltip'
import DisabledTooltipButton from './common/DisabledTooltipButton'

const WritingExtras = lazy(() => import('./WritingExtras'))

// 写作任务状态中文化
const WRITING_STATUS_LABEL_KEYS: Record<string, [string, string]> = {
  pending: ['studio_status_pending', '等待中'],
  running: ['studio_status_running', '写作中'],
  rewriting: ['studio_status_rewriting', '改写中'],
  scoring: ['studio_status_scoring', '打分中'],
  done: ['studio_status_done', '已完成'],
  error: ['studio_status_error', '失败'],
  // 后端 cancel() 会置 status="cancelled" 并广播 phase="cancelled"。
  // 原先这里没有这条、终态判定也没包含它，于是点了「取消任务」后
  // 进度条与按钮一直转圈，任务其实已经停了（2026-11-05 修）。
  cancelled: ['studio_status_cancelled', '已取消'],
}

/** 状态标签走 i18n：2026-11-25 实测英文界面里这里仍显示中文。 */
function writingStatusLabel(
  s: string | null | undefined,
  t: (k: string, fb?: string) => string,
): string | null | undefined {
  if (!s) return s
  const ent = WRITING_STATUS_LABEL_KEYS[s]
  return ent ? t(ent[0], ent[1]) : s
}

function getProjectId(p: WritingProject): string {
  return p.id || p.name
}

async function safeFetchGenres(): Promise<string[]> {
  let fn: (() => Promise<string[]>) | undefined
  try {
    fn = ((clientMod as Record<string, unknown>).listGenres
      ?? (clientMod as Record<string, unknown>).getGenres) as (() => Promise<string[]>) | undefined
  } catch {
    fn = undefined
  }
  if (typeof fn !== 'function') return []
  try {
    const res = await fn()
    return Array.isArray(res) ? res : []
  } catch {
    return []
  }
}

function deriveChapterTitle(
  chapterNo: number,
  serverTitle?: string,
  text?: string,
  savedList?: Array<{ chapterNo: number; title: string }>,
  preferredTitle?: string,
): string {
  if (serverTitle && serverTitle.trim()) return serverTitle.trim()
  if (preferredTitle && preferredTitle.trim()) return preferredTitle.trim()
  const fromList = savedList?.find((c) => c.chapterNo === chapterNo)?.title
  if (fromList && fromList.trim()) return fromList.trim()
  if (text) {
    const firstLine = text.split('\n').map((l) => l.trim()).find(Boolean) ?? ''
    const cleaned = firstLine.replace(/^#+\s*/, '').trim()
    if (
      cleaned
      && cleaned.length <= 40
      && (/^第\s*[0-9一二三四五六七八九十百千万零〇]+\s*[章回节]/.test(cleaned) || /^Chapter\s+\d+/i.test(cleaned))
    ) {
      return cleaned
    }
  }
  return `第${chapterNo}章`
}

/**
 * 题材包按「与声线卡同题材优先」排序。
 *
 * 2026-11-02：题材包已扩充到 51 个，平铺下拉时用户很难找到不会触发铁律一
 * 拒绝（400）的那一个。同题材的排在最前，调用方再给它们加「（同题材）」标注。
 * 声线卡题材未知（历史资产缺 meta.genre）时保持后端原序，不做任何猜测。
 */
function sortGenrePacks<T extends { genre?: string }>(packs: T[], voiceGenre?: string): T[] {
  if (!voiceGenre) return packs
  return [
    ...packs.filter((a) => a.genre === voiceGenre),
    ...packs.filter((a) => a.genre !== voiceGenre),
  ]
}

export interface WritingWorkbenchProps {
  initialMode?: 'studio' | 'pipeline'
  initialPipelineTab?: number
}

/**
 * 下拉项的两行展示：名称 + 一行小字说明。
 *
 * 2026-11-03：写作页的题材包与文风卡同名（都是「传统玄幻」），只显示 name 时
 * 选错了才知道。这里补一个 tag（规则包 / 风格样本）和题材标签，选中前就能分清。
 * 说明只在有值时才渲染，不占额外高度。
 */
function AssetMenuLabel({ asset, tag }: { asset: { name: string; genre?: string }; tag?: string }) {
  return (
    <Box component="span" sx={{ display: 'flex', flexDirection: 'column', lineHeight: 1.3 }}>
      <Box component="span">
        {asset.name}
        {tag ? <Box component="span" sx={{ ml: 0.5, fontSize: 12, opacity: 0.6 }}>{tag}</Box> : null}
      </Box>
      {asset.genre ? (
        <Box component="span" sx={{ fontSize: 11, opacity: 0.55 }}>{asset.genre}</Box>
      ) : null}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// WS-A6：Pipeline 9 tab 的三组心智模型（顺序即索引，索引兼容旧 localStorage）
// ---------------------------------------------------------------------------
/** 9 个 pipeline tab 的 i18n key，索引即约定：仓库内多处按 0..8 取面板 */
export const PIPELINE_TAB_KEYS = [
  'pipeline_tab_inject',
  'pipeline_tab_generate',
  'pipeline_tab_score',
  'pipeline_tab_assemble',
  'pipeline_tab_style',
  'pipeline_tab_extras',
  'pipeline_tab_deslop',
  'pipeline_tab_poison',
  'pipeline_tab_essence',
] as const

export interface PipelineGroup {
  id: string
  labelKey: string
  fallback: string
  /** 该组包含的 tab 索引（与 PIPELINE_TAB_KEYS 对齐） */
  tabs: number[]
}

/** 创作 → 工具 → 管理：simple 模式下按组展开，降低 9 平铺 tab 的认知负荷 */
export const PIPELINE_GROUPS: PipelineGroup[] = [
  { id: 'create', labelKey: 'pipeline_group_create', fallback: '创作', tabs: [0, 1, 2] },
  { id: 'tools', labelKey: 'pipeline_group_tools', fallback: '工具', tabs: [6, 7] },
  { id: 'manage', labelKey: 'pipeline_group_manage', fallback: '管理', tabs: [3, 4, 5, 8] },
]

export default function WritingWorkbench({
  initialMode,
  initialPipelineTab = 0,
}: WritingWorkbenchProps = {}) {
  const { t } = useI18n()
  // simple 模式启用分组导航；未提供 UiModeProvider 时（遗留单测）回退 advanced 行为
  const uiMode = useUiModeOptional()
  const pipelineGrouped = uiMode?.mode === 'simple'
  // 若环境未提供 getProjectMeta（如仅针对资产注入面板的遗留测试），自动以工坊流水线模式运行保持兼容
  const defaultMode =
    initialMode ?? (typeof writingApi?.getProjectMeta === 'function' ? 'studio' : 'pipeline')
  const [mode, setMode] = useState<'studio' | 'pipeline'>(() => {
    try {
      const pending = sessionStorage.getItem('novellab.pendingWritingMode')
      if (pending === 'studio' || pending === 'pipeline') {
        sessionStorage.removeItem('novellab.pendingWritingMode')
        return pending
      }
    } catch { /* ignore */ }
    return defaultMode
  })
  const [pipelineTab, setPipelineTab] = useState(initialPipelineTab)
  const sel = useWritingAssets()

  useEffect(() => {
    const onMode = (e: Event) => {
      const nextMode = (e as CustomEvent<{ mode: 'studio' | 'pipeline' }>).detail?.mode
      if (nextMode === 'studio' || nextMode === 'pipeline') {
        try { sessionStorage.removeItem('novellab.pendingWritingMode') } catch { /* ignore */ }
        setMode(nextMode)
      }
    }
    window.addEventListener('novellab:writing-mode', onMode)
    return () => window.removeEventListener('novellab:writing-mode', onMode)
  }, [])

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* 顶部主工作台模式切换栏 */}
      <Box
        sx={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          borderBottom: 1,
          borderColor: 'divider',
          px: 2,
          py: 0.5,
          bgcolor: 'background.paper',
        }}
      >
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, minWidth: 0, flex: { xs: 1, md: 'none' } }}>
          <Tabs
            value={mode}
            onChange={(_, v) => setMode(v)}
            variant="scrollable"
            scrollButtons="auto"
            sx={{
              minHeight: 40,
              minWidth: 0,
              maxWidth: '100%',
              '& .MuiTab-root': { minHeight: 40, py: 0.5, fontWeight: 'bold' },
            }}
          >
            <Tab
              value="studio"
              icon={<EditNoteIcon fontSize="small" />}
              iconPosition="start"
              label={t('workbench_mode_studio')}
            />
            <Tab
              value="pipeline"
              icon={<TuneIcon fontSize="small" />}
              iconPosition="start"
              label={t('workbench_mode_pipeline')}
            />
          </Tabs>
        </Box>

        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <ContextHelpButton guideKey="writing" />
        </Box>
      </Box>

      {/* 主体工作区 */}
      <Box sx={{ flex: 1, minHeight: 0, overflow: 'hidden' }}>
        {mode === 'studio' ? (
          <StudioView sel={sel} onSwitchPipeline={() => setMode('pipeline')} />
        ) : (
          <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
            <Box sx={{ borderBottom: 1, borderColor: 'divider', px: 2, bgcolor: 'background.paper' }}>
              {/* WS-A6：advanced 保持 9 tab 原序（肌肉记忆不破）；simple 收敛为 3 组两级导航 */}
              {pipelineGrouped ? (
                <>
                  {/* 组级小标题（可点，选中即跳到该组第一个 tab） */}
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, pt: 1 }}>
                    {PIPELINE_GROUPS.map((g, gi) => {
                      const active = g.tabs.includes(pipelineTab)
                      return (
                        <Box key={g.id} sx={{ display: 'flex', alignItems: 'center' }}>
                          {gi > 0 && <Divider orientation="vertical" flexItem sx={{ mx: 0.75, my: 1 }} />}
                          <Button
                            size="small"
                            variant={active ? 'contained' : 'text'}
                            onClick={() => setPipelineTab(g.tabs[0])}
                            data-testid={`pipeline-group-${g.id}`}
                            sx={{ minWidth: 0, fontSize: 12, py: 0.25, px: 1.25 }}
                          >
                            {t(g.labelKey, g.fallback)}
                          </Button>
                        </Box>
                      )
                    })}
                  </Box>
                  <Tabs
                    value={pipelineTab}
                    onChange={(_, v) => setPipelineTab(v)}
                    sx={{ minHeight: 40 }}
                    variant="scrollable"
                    scrollButtons="auto"
                  >
                    {PIPELINE_GROUPS
                      .find((g) => g.tabs.includes(pipelineTab))!
                      .tabs.map((idx) => (
                        <Tab key={idx} value={idx} label={t(PIPELINE_TAB_KEYS[idx])} />
                      ))}
                  </Tabs>
                </>
              ) : (
                <Tabs
                  value={pipelineTab}
                  onChange={(_, v) => setPipelineTab(v)}
                  sx={{ minHeight: 40 }}
                  variant="scrollable"
                  scrollButtons="auto"
                >
                  {PIPELINE_TAB_KEYS.map((k, idx) => (
                    <Tab key={k} value={idx} label={t(k)} />
                  ))}
                </Tabs>
              )}
            </Box>
            <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 2 }}>
              {pipelineTab === 0 && <InjectPanel sel={sel} />}
              {pipelineTab === 1 && <GeneratePanel sel={sel} />}
              {pipelineTab === 2 && <ScorePanel />}
              {pipelineTab === 3 && <AssemblePanel sel={sel} />}
              {pipelineTab === 4 && <StylePanel />}
              {pipelineTab === 5 && (
                <Suspense fallback={<Box sx={{ display: 'flex', justifyContent: 'center', p: 3 }}><CircularProgress size={28} /></Box>}>
                  <WritingExtras />
                </Suspense>
              )}
              {pipelineTab === 6 && <DeslopPanel />}
              {pipelineTab === 7 && <InspirationWorkbench />}
              {pipelineTab === 8 && <EssenceWorkbench />}
            </Box>
          </Box>
        )}
      </Box>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 注入面板
// ---------------------------------------------------------------------------

function InjectPanel({ sel }: { sel: WritingAssetSelection }) {
  const { t } = useI18n()
  const { assets, distilledAssets, byKind } = sel
  const { voice, setVoice, genrePack, setGenrePack, craft, setCraft } = sel
  const { distilled, setDistilled, proseCard, setProseCard } = sel
  const [prompt, setPrompt] = useState('')
  const [copiedPrompt, setCopiedPrompt] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  // 2026-11-02：51 个题材包平铺时用户很难找到能用的那个。
  // 与声线卡同题材的排在最前并加标注——它们才是不会被铁律一拒绝的选项。
  const sortedGenrePacks = useMemo(
    () => sortGenrePacks(byKind('genre_pack'), sel.voiceGenre),
    [sel.voiceGenre, byKind],
  )

  const canInject = Boolean(voice || genrePack || craft || distilled || proseCard)

  const doInject = async () => {
    setLoading(true)
    setError('')
    setCopiedPrompt(false)
    try {
      const r = await writingApi.inject({
        voice: voice || '', genre_pack: genrePack || undefined, craft: craft || undefined,
        distilled: distilled || undefined, prose_card: proseCard || undefined, save: true,
      })
      setPrompt(r.prompt)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }

  return (
    <Box>
      <Typography variant="h6" gutterBottom>{t('pipe_panel_inject', '资产注入')}</Typography>
      <InlineGuide
        what={t('guide_inject_what')}
        steps={[t('guide_inject_step_1'), t('guide_inject_step_2'), t('guide_inject_step_3'), t('guide_inject_step_4')]}
        tips={[t('guide_inject_tip_1'), t('guide_inject_tip_2'), t('guide_inject_tip_3')]}
      />
      {assets.length === 0 && (
        <Alert severity="info" sx={{ mb: 2 }}>{t('gen_no_assets_hint', '暂无可用资产，请先在「分析」工作台完成拆书')}</Alert>
      )}
      {sel.mismatches.length > 0 && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          {t('gen_genre_mismatch_prefix', '题材不一致（铁律一：禁止跨题材污染）：声线卡为「{voice}」，', { voice: sel.voiceGenre ?? '' })}
          {sel.mismatches.map((m) => `${m.label}为「${m.genre}」`).join('、')}
          {t('gen_genre_mismatch_suffix', '。提交会被后端拒绝（400），请换成同题材资产，或将题材未知的一侧留空。')}
        </Alert>
      )}
      <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap', mb: 2 }}>
        <TextField select label={t('gen_voice_label', '声线卡（必选）')} value={voice} onChange={(e) => setVoice(e.target.value)} sx={{ minWidth: 220 }} size="small">
          {byKind('voice').map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
        </TextField>
        <TextField select label={t('gen_genre_pack_label', '题材包（可选）')} value={genrePack} onChange={(e) => setGenrePack(e.target.value)} sx={{ minWidth: 240 }} size="small">
          <MenuItem value="">{t('gen_none_option', '无')}</MenuItem>
          {sortedGenrePacks.map((a) => (
            <MenuItem key={a.id} value={a.id}>
              <AssetMenuLabel asset={a} tag={t('asset_lib_pack_tag', '· 规则包（注入用）')} />
            </MenuItem>
          ))}
        </TextField>
        <TextField select label={t('gen_craft_label', '笔法卡（可选）')} value={craft} onChange={(e) => setCraft(e.target.value)} sx={{ minWidth: 220 }} size="small">
          <MenuItem value="">{t('gen_none_option', '无')}</MenuItem>
          {byKind('craft').map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
        </TextField>
        <TextField select label={t('gen_distilled_label', '蒸馏规则（可选）')} value={distilled} onChange={(e) => setDistilled(e.target.value)} sx={{ minWidth: 220 }} size="small">
          <MenuItem value="">{t('gen_none_option', '无')}</MenuItem>
          {distilledAssets.map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
        </TextField>
        <TextField select label={t('gen_prose_card_label', '文风参照卡（可选）')} value={proseCard} onChange={(e) => setProseCard(e.target.value)} sx={{ minWidth: 220 }} size="small">
          <MenuItem value="">{t('gen_none_option', '无')}</MenuItem>
          {byKind('prose_card').map((a) => (
            <MenuItem key={a.id} value={a.id}>
              <AssetMenuLabel asset={a} tag={t('asset_lib_prose_tag', '· 风格样本（参照用）')} />
            </MenuItem>
          ))}
        </TextField>
        <DisabledTooltipButton
          disabled={!canInject || loading}
          disabledReason={t('gen_inject_disabled_reason', '请至少选择一个资产（声线卡 / 题材包 / 笔法卡 / 蒸馏卡 / 题材文风卡）后再生成 Prompt')}
        >
          <Button variant="contained" onClick={doInject} disabled={!canInject || loading}>
            {loading ? <CircularProgress size={20} /> : t('gen_generate_prompt', '生成 Prompt')}
          </Button>
        </DisabledTooltipButton>
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {prompt && (
        <Paper sx={{ p: 2, maxHeight: 400, overflow: 'auto', bgcolor: 'background.paper' }}>
          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 1 }}>
            <Typography variant="caption" color="text.secondary">{prompt.length} 字符</Typography>
            <Button
              size="small"
              variant="outlined"
              startIcon={<ContentCopyIcon fontSize="small" />}
              onClick={() => {
                void navigator.clipboard.writeText(prompt)
                setCopiedPrompt(true)
              }}
            >
              {copiedPrompt ? '已复制 ✓' : '复制完整 Prompt'}
            </Button>
          </Box>
          <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12, margin: 0 }}>{prompt}</pre>
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 写作面板
// ---------------------------------------------------------------------------

function GeneratePanel({ sel }: { sel: WritingAssetSelection }) {
  // P1-F4：写书目标分来自系统设置，不再硬编码 90。
  const { consistencyTarget } = useApp()
  const { t } = useI18n()
  const [projects, setProjects] = useState<WritingProject[]>([])
  const [project, setProject] = useState('')
  const [chapterNo, setChapterNo] = useState(1)
  const [task, setTask] = useState('')
  // voice / genre-pack 与「注入」页签共享同一份选择（useWritingAssets）：
  // 注入页选好的资产，生成章节时会自动用上；此处可直接调整。
  const { voice, setVoice, genrePack, setGenrePack, byKind } = sel
  const [running, setRunning] = useState(false)
  const [taskState, setTaskState] = useState<WritingTaskState | null>(null)
  const [error, setError] = useState('')
  const [importContent, setImportContent] = useState('')
  const [importResult, setImportResult] = useState('')
  const [importing, setImporting] = useState(false)
  const sseUnsubRef = useRef<(() => void) | null>(null)

  // 组件卸载时清理 SSE 订阅
  useEffect(() => {
    return () => { sseUnsubRef.current?.() }
  }, [])

  const loadProjects = useCallback((selectId?: string) => {
    writingApi
      .projects()
      .then((ps) => {
        setProjects(ps)
        const writable = ps.filter((p) => !p.readOnly)
        if (selectId) {
          setProject(selectId)
        } else {
          setProject((prev) => (
            prev && writable.some((p) => getProjectId(p) === prev)
              ? prev
              : (writable[0] ? getProjectId(writable[0]) : '')
          ))
        }
      })
      .catch((e) => setError(`加载项目失败: ${e}`))
  }, [])

  useEffect(() => {
    loadProjects()
  }, [loadProjects])

  // 新建项目对话框
  const [newProjOpen, setNewProjOpen] = useState(false)
  const [newProjName, setNewProjName] = useState('')
  const [creatingProj, setCreatingProj] = useState(false)

  const doCreateProject = async () => {
    const name = newProjName.trim()
    if (!name || creatingProj) return
    setCreatingProj(true)
    setError('')
    try {
      const created = await writingApi.createProject(name)
      setNewProjOpen(false)
      setNewProjName('')
      loadProjects(created.id || created.name) // 刷新列表并自动选中新建项目
    } catch (e) {
      setError(`新建项目失败: ${friendlyError(e)}`)
    } finally {
      setCreatingProj(false)
    }
  }

  const doGenerate = useCallback(async () => {
    setRunning(true)
    setError('')
    setTaskState(null)
    sseUnsubRef.current?.()  // 清理旧订阅
    try {
      const r = await writingApi.generate({
        voice, project, chapter_no: chapterNo, task, target_score: consistencyTarget,
        genre_pack: genrePack || undefined,
      })
      setTaskState(r)
      if ((r.status === 'running' || r.status === 'pending') && r.taskId) {
        const unsub = subscribeTaskEvents(r.taskId, async () => {
          try {
            const s = await writingApi.taskState(r.taskId)
            setTaskState(s)
            if (s.status === 'done' || s.status === 'error' || s.status === 'degraded'
                || s.status === 'cancelled') {
              setRunning(false)
              unsub()
              sseUnsubRef.current = null
            }
          } catch { /* ignore */ }
        })
        sseUnsubRef.current = unsub
      } else {
        setRunning(false)
      }
    } catch (e) {
      setError(friendlyError(e))
      setRunning(false)
    }
  }, [voice, project, chapterNo, task, consistencyTarget, genrePack])

  const doImport = useCallback(async () => {
    if (!importContent.trim() || !project || importing) return
    setImporting(true)
    try {
      const r = await writingApi.importChapter({
        project, chapter_no: chapterNo, content: importContent, voice: voice || undefined,
        genre_pack: genrePack || undefined,
      })
      const summary = r.overwrote
        ? `第 ${r.chapterNo} 章已覆盖（本次 ${r.charCount} 字；字数统计只记增量）`
        : `第 ${r.chapterNo} 章入库成功（${r.charCount} 字）`
      setImportResult(`${summary}\n${JSON.stringify(r, null, 2)}`)
    } catch (e) {
      setImportResult(friendlyError(e))
    } finally {
      setImporting(false)
    }
  }, [importContent, project, importing, voice, genrePack, chapterNo])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        void doImport()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [doImport])

  const writableProjects = useMemo(() => projects.filter((p) => !p.readOnly), [projects])

  return (
    <Box>
      <Typography variant="h6" gutterBottom>{t('pipe_panel_generate', '写作')}</Typography>
      <InlineGuide
        what={t('guide_generate_what')}
        steps={[t('guide_generate_step_1'), t('guide_generate_step_2'), t('guide_generate_step_3'), t('guide_generate_step_4')]}
        example={t('guide_generate_example')}
        tips={[t('guide_generate_tip_1'), t('guide_generate_tip_2')]}
        defaultOpen
      />
      {sel.mismatches.length > 0 && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          {t('gen_genre_mismatch_prefix', '题材不一致（铁律一：禁止跨题材污染）：声线卡为「{voice}」，', { voice: sel.voiceGenre ?? '' })}
          {sel.mismatches.map((m) => `${m.label}为「${m.genre}」`).join('、')}
          {t('gen_genre_mismatch_suffix', '。提交会被后端拒绝（400），请换成同题材资产，或将题材未知的一侧留空。')}
        </Alert>
      )}
      <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap', mb: 2 }}>
        <TextField select label={t('pipe_project', '项目')} value={project} onChange={(e) => setProject(e.target.value)} sx={{ minWidth: 180 }} size="small">
          {writableProjects.map((p) => {
            const pid = getProjectId(p)
            return <MenuItem key={pid} value={pid}>{p.name}</MenuItem>
          })}
        </TextField>
        <Button variant="outlined" size="small" onClick={() => { setNewProjName(''); setNewProjOpen(true) }} sx={{ alignSelf: 'center' }}>
          {t('pipe_new_project', '新建项目')}
        </Button>
        <Dialog open={newProjOpen} onClose={() => setNewProjOpen(false)} maxWidth="xs" fullWidth>
          <DialogTitle>{t('writing_new_project_title', '新建写作项目')}</DialogTitle>
          <DialogContent>
            <TextField
              autoFocus
              fullWidth
              label={t('writing_project_name_label', '项目名')}
              value={newProjName}
              onChange={(e) => setNewProjName(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') doCreateProject() }}
              helperText={t('writing_project_name_helper', '会作为目录名使用：不能包含 / \\，不能叫 default')}
              sx={{ mt: 1 }}
            />
          </DialogContent>
          <DialogActions>
            <Button onClick={() => setNewProjOpen(false)}>{t('action_cancel', '取消')}</Button>
            <Button variant="contained" onClick={doCreateProject} disabled={!newProjName.trim() || creatingProj}>
              {creatingProj ? t('action_creating', '创建中…') : t('action_create', '创建')}
            </Button>
          </DialogActions>
        </Dialog>
        <TextField label={t('studio_chapter_no_label', '章节号')} type="number" value={chapterNo} onChange={(e) => setChapterNo(Math.max(1, Math.round(Number(e.target.value) || 1)))} sx={{ width: 100 }} size="small" />
        <GlossaryTooltip term="声线卡">
          <TextField select label={t('gen_voice_label', '声线卡（必选）')} value={voice} onChange={(e) => setVoice(e.target.value)} sx={{ minWidth: 200 }} size="small">
            {byKind('voice').map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
          </TextField>
        </GlossaryTooltip>
        <GlossaryTooltip term="题材包">
          <TextField select label={t('gen_genre_pack_label', '题材包（可选）')} value={genrePack} onChange={(e) => setGenrePack(e.target.value)} sx={{ minWidth: 200 }} size="small">
            <MenuItem value="">{t('gen_none_option', '无')}</MenuItem>
            {sortGenrePacks(byKind('genre_pack'), sel.voiceGenre).map((a) => (
              <MenuItem key={a.id} value={a.id}>
                {a.name}
                {sel.voiceGenre && a.genre === sel.voiceGenre
                  ? t('gen_same_genre_tag', '（同题材）')
                  : ''}
              </MenuItem>
            ))}
          </TextField>
        </GlossaryTooltip>
        <TextField label={t('gen_task_label', '写作要点')} value={task} onChange={(e) => setTask(e.target.value)} sx={{ minWidth: 250 }} size="small" />
        {(() => {
          const missing: string[] = []
          if (!project) missing.push('写作项目')
          if (!voice) missing.push('声线卡')
          if (!task.trim()) missing.push('写作要点')
          const disabled = missing.length > 0 || running
          const reason = missing.length > 0 ? `请先填写：${missing.join('、')}` : undefined
          return (
            <DisabledTooltipButton disabled={disabled && !running} disabledReason={reason}>
              <Button variant="contained" onClick={doGenerate} disabled={disabled}>
                {running ? <CircularProgress size={20} /> : t('pipe_btn_start_write', '开始写作')}
              </Button>
            </DisabledTooltipButton>
          )
        })()}
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}

      {taskState && (
        <Paper sx={{ p: 2, mb: 2 }}>
          <Typography variant="subtitle2">
            {t('pipe_task_state', '状态：{s} | 第{n}章').replace('{s}', String(writingStatusLabel(taskState.status, t))).replace('{n}', String(taskState.chapterNo))}
            {taskState.attempt ? ` | ${t('pipe_attempt', '第 {n} 稿').replace('{n}', String(taskState.attempt))}` : ''}
          </Typography>
          {taskState.status === 'pending' || taskState.status === 'running' || taskState.status === 'rewriting' || taskState.status === 'scoring' ? (
            <>
              <LinearProgress sx={{ mt: 1 }} />
              {/* 2026-11-03：此前任务一旦开跑就只能干等（最多 N 轮 × LLM 超时） */}
              <Button size="small" color="error" variant="outlined" sx={{ mt: 1 }}
                onClick={() => { void writingApi.cancelTask(taskState.taskId).catch(() => {}) }}>
                {t('pipe_cancel_task', '取消任务')}
              </Button>
            </>
          ) : null}
          {taskState.score != null && (
            <Typography variant="body2" sx={{ mt: 1 }}>
              {t('pipe_scores', '一致性 {c}/100（目标 {t}）| 质量 {q}/100（及格 {p}）')
                .replace('{c}', taskState.score.toFixed(1)).replace('{t}', String(taskState.targetScore))
                .replace('{q}', String(taskState.qualityScore)).replace('{p}', String(taskState.passLine))}
            </Typography>
          )}
          {taskState.message && <Typography variant="body2" color="text.secondary">{taskState.message}</Typography>}
          {taskState.status === 'degraded' && (
            <Alert severity="info" sx={{ mt: 1 }}>
              {taskState.notice}
              {taskState.guidePath && <><br />{t('studio_guide_saved', '指引已落盘：')}{taskState.guidePath}</>}
            </Alert>
          )}
          {taskState.status === 'error' && (
            <Alert severity="error" sx={{ mt: 1 }}>{friendlyError(taskState.error)}</Alert>
          )}
          {(taskState.status === 'degraded' || taskState.status === 'error') && (taskState.guideMarkdown || taskState.prompt) && (
            <Box sx={{ mt: 1.5 }}>
              <Box sx={{ display: 'flex', gap: 1, mb: 1, flexWrap: 'wrap' }}>
                {taskState.guideMarkdown && (
                  <Button
                    size="small"
                    variant="contained"
                    startIcon={<ContentCopyIcon fontSize="small" />}
                    onClick={() => void navigator.clipboard.writeText(taskState.guideMarkdown!)}
                  >
                    {t('pipe_copy_takeover', '复制 AI 接管任务包（含要点与 Prompt）')}
                  </Button>
                )}
                {taskState.prompt && (
                  <Button
                    size="small"
                    variant="outlined"
                    startIcon={<ContentCopyIcon fontSize="small" />}
                    onClick={() => void navigator.clipboard.writeText(taskState.prompt!)}
                  >
                    {t('pipe_copy_system', '仅复制 System Prompt')}
                  </Button>
                )}
              </Box>
              <Box sx={{ maxHeight: 200, overflow: 'auto', bgcolor: 'action.hover', p: 1.5, borderRadius: 1 }}>
                <pre style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 12 }}>
                  {taskState.guideMarkdown || taskState.prompt}
                </pre>
              </Box>
            </Box>
          )}
          {taskState.chapterPath && taskState.status === 'done' && (
            <Alert severity="success" sx={{ mt: 1 }}>已落盘：{taskState.chapterPath}</Alert>
          )}
        </Paper>
      )}

      <Divider sx={{ my: 2 }} />
      <TropePanel
        currentGenre={sel.voiceGenre}
        taskText={task}
        onInsert={(text) => setTask((prev) => (prev ? `${prev}\n${text}` : text))}
      />
      <Divider sx={{ my: 2 }} />
      <Typography variant="subtitle1" gutterBottom>{t('studio_manual_import_title', '手动入库（无模型时贴回正文）')}</Typography>
      <Box sx={{ mb: 1 }}>
        <ChapterEditor
          value={importContent}
          onChange={setImportContent}
          placeholder={t('pipe_import_ph', '把在别处写好的章节正文粘贴到这里……')}
          targetChars={1500}
        />
      </Box>
      <Button variant="outlined" onClick={doImport} disabled={!importContent.trim() || !project || importing}>
        {t('pipe_import_btn', '入库并打分')}
      </Button>
      {importResult && (
        <Paper sx={{ p: 1, mt: 1, bgcolor: 'background.paper' }}>
          <pre style={{ fontSize: 12, margin: 0 }}>{importResult}</pre>
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 打分面板
// ---------------------------------------------------------------------------

function ScorePanel() {
  const { t } = useI18n()
  const [assets, setAssets] = useState<{ id: string; name: string; kind: string }[]>([])
  const [voice, setVoice] = useState('')
  const [text, setText] = useState('')
  const [result, setResult] = useState<ScoreResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    assetApi.list({ kind: 'voice', limit: 50 })
      .then((j) => {
        const items = ((j as Record<string, unknown>).items ?? []) as { id: string; name: string; kind: string }[]
        setAssets(items)
        if (items.length > 0) setVoice(items[0].id)
      })
      .catch((e) => setError(`加载资产失败: ${e}`))
  }, [])

  const doScore = async () => {
    setLoading(true)
    setError('')
    try {
      const r = await writingApi.score({ voice, text })
      setResult(r)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }

  return (
    <Box>
      <Typography variant="h6" gutterBottom>{t('pipe_panel_score', '双维度打分')}</Typography>
      <InlineGuide
        what={t('guide_score_what')}
        steps={[t('guide_score_step_1'), t('guide_score_step_2'), t('guide_score_step_3'), t('guide_score_step_4')]}
        tips={[t('guide_score_tip_1'), t('guide_score_tip_2')]}
      />
      <Box sx={{ display: 'flex', gap: 2, mb: 2 }}>
        <TextField select label="voice-card" value={voice} onChange={(e) => setVoice(e.target.value)} sx={{ minWidth: 220 }} size="small">
          {assets.map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
        </TextField>
        <Button variant="contained" onClick={doScore} disabled={!voice || !text.trim() || loading}>
          {loading ? <CircularProgress size={20} /> : t('pipe_btn_score', '打分')}
        </Button>
      </Box>
      <Box sx={{ mb: 2 }}>
        <ChapterEditor
          value={text}
          onChange={setText}
          placeholder={t('pipe_score_ph', '把要打分的章节正文粘贴到这里……')}
          targetChars={1500}
        />
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {result && (
        <Paper sx={{ p: 2 }}>
          <Typography variant="subtitle1">
            {t('pipe_verdict', '综合判定：')}<strong>{result.verdict}</strong> | {t('pipe_pass_line', '及格线')} {result.passLine}
          </Typography>
          <Typography variant="body2" sx={{ mt: 1 }}>
            {t('pipe_score_pair', '一致性 {c}/100 | 质量 {q}/100').replace('{c}', result.consistency.score.toFixed(1)).replace('{q}', String(result.quality.score))}
          </Typography>
          <Box sx={{ mt: 1 }}>
            <Typography variant="caption" color="text.secondary">{t('pipe_five_dims', '五维明细：')}</Typography>
            {/* 2026-11-25 实测缺陷：旧实现只渲染 details.slice(0, 8)。一个典型的
                14 行明细里，第 [1][2] 维就占满前 8 行，于是「[4] 禁忌 20.0 —
                禁忌词表为空，跳过检查」这条**没检查就给满分**的说明被截断，
                用户看到 100 分制总分却不知道其中 20 分是跳过的。
                现在：维度汇总行（[N] 开头）全部显示，分项明细折叠展开。 */}
            {result.consistency.details
              .filter((d: string) => d.trim().startsWith('['))
              .map((d: string, i: number) => (
                <Typography key={`sum-${i}`} variant="body2" sx={{ fontSize: 12, fontWeight: 600 }}>{d}</Typography>
              ))}
            <Accordion disableGutters>
              <AccordionSummary expandIcon={<ExpandMoreIcon />}>
                <Typography variant="caption" color="text.secondary">
                  {t('pipe_detail_expand', '展开逐项明细（共 {n} 行）').replace('{n}', String(result.consistency.details.length))}
                </Typography>
              </AccordionSummary>
              <AccordionDetails sx={{ pt: 0 }}>
                {result.consistency.details
                  .filter((d: string) => !d.trim().startsWith('['))
                  .map((d: string, i: number) => (
                    <Typography key={`det-${i}`} variant="body2" sx={{ fontSize: 12 }}>{d}</Typography>
                  ))}
              </AccordionDetails>
            </Accordion>
          </Box>
          {result.quality.issues.length > 0 && (
            <Box sx={{ mt: 1 }}>
              <Typography variant="caption" color="error">{t('pipe_quality_issues_label', '质量问题：')}</Typography>
              {result.quality.issues.map((iss, i) => (
                <Typography key={i} variant="body2" sx={{ fontSize: 12, color: 'error.main' }}>{iss}</Typography>
              ))}
            </Box>
          )}
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 组装面板
// ---------------------------------------------------------------------------

function AssemblePanel({ sel }: { sel: WritingAssetSelection }) {
  const { t } = useI18n()
  const appCtx = useAppOptional()
  const [candidates, setCandidates] = useState<{ name: string; passes: string[] }[]>([])
  const [genres, setGenres] = useState<string[]>([])
  const [name, setName] = useState('')
  // P2-F14：默认题材改为空，必须显式选择，避免误用 campus-redemption。
  const [genre, setGenre] = useState('')
  const [result, setResult] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    writingApi.assembleCandidates()
      .then((r) => {
        setCandidates(r as { name: string; passes: string[] }[])
        if (r.length > 0) setName((r[0] as { name: string }).name)
      })
      .catch((e) => setError(`加载候选失败: ${e}`))
    void safeFetchGenres().then(setGenres)
  }, [])

  const doAssemble = async () => {
    if (loading) return
    setLoading(true)
    try {
      const r = await writingApi.assemble({ name, genre })
      setResult(JSON.stringify(r, null, 2))
      await Promise.allSettled([sel.refresh?.(), appCtx?.refreshOverview?.()])
    } catch (e) {
      setResult(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }

  return (
    <Box>
      <Typography variant="h6" gutterBottom>{t('pipe_assemble_title', '资产组装')}</Typography>
      <InlineGuide
        what={t('guide_assemble_what')}
        steps={[t('guide_assemble_step_1'), t('guide_assemble_step_2'), t('guide_assemble_step_3')]}
        tips={[t('guide_assemble_tip_1')]}
      />
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {candidates.length === 0 && !error && (
        <Alert severity="info" sx={{ mb: 2 }}>{t('pipe_no_assemblable', '暂无可组装的书目（需先完成 pass1-5）')}</Alert>
      )}
      <Box sx={{ display: 'flex', gap: 2, mb: 2 }}>
        <TextField select label={t('pipe_book_label', '书名')} value={name} onChange={(e) => setName(e.target.value)} sx={{ minWidth: 200 }} size="small">
          {candidates.map((c) => <MenuItem key={c.name} value={c.name}>{c.name}（{c.passes.length} pass）</MenuItem>)}
        </TextField>
        {genres.length > 0 ? (
          <TextField select label={t('pipe_genre_label', '题材')} value={genre} onChange={(e) => setGenre(e.target.value)} sx={{ minWidth: 180 }} size="small">
            {genres.map((g) => (
              <MenuItem key={g} value={g}>{g}</MenuItem>
            ))}
            {genre && !genres.includes(genre) && (
              <MenuItem value={genre}>{genre}</MenuItem>
            )}
            {!genres.includes('unknown') && (
              <MenuItem value="unknown">unknown</MenuItem>
            )}
          </TextField>
        ) : (
          <TextField label={t('pipe_genre_label', '题材')} value={genre} onChange={(e) => setGenre(e.target.value)} sx={{ minWidth: 180 }} size="small" />
        )}
        <DisabledTooltipButton
          disabled={!name || !genre || loading}
          disabledReason={
            !name
              ? t('pipe_assemble_need_book', '请先选择书名（列表中只显示已有 pass 产物的书）')
              : t('pipe_assemble_need_genre', '请先填写题材后再组装入库')
          }
        >
          <Button variant="contained" onClick={doAssemble} disabled={!name || !genre || loading}>
            {loading ? <CircularProgress size={20} /> : t('pipe_assemble_btn', '组装入库')}
          </Button>
        </DisabledTooltipButton>
      </Box>
      {result && (
        <Paper sx={{ p: 1, bgcolor: 'background.paper' }}>
          <pre style={{ fontSize: 12, margin: 0 }}>{result}</pre>
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 沉浸式创作室 (StudioView)：一屏三栏闭环生产力
// ---------------------------------------------------------------------------

const PLATFORM_LABELS: Record<string, { name: string; color: 'default' | 'primary' | 'secondary' | 'error' | 'info' | 'success' | 'warning' }> = {
  general: { name: '通用平台', color: 'default' },
  fanqie: { name: '番茄小说', color: 'error' },
  qidian: { name: '起点中文网', color: 'primary' },
  jinjiang: { name: '晋江文学城', color: 'secondary' },
  qimao: { name: '七猫中文网', color: 'warning' },
  zhihu: { name: '知乎盐选', color: 'info' },
}

interface StudioViewProps {
  sel: WritingAssetSelection
  onSwitchPipeline: () => void
}

/** 弹窗内联错误：对话框打开时，外层 Alert 会被遮罩挡住，按钮看起来像没反应。 */
function StudioDialogError({ message, onClose }: { message: string; onClose: () => void }) {
  if (!message) return null
  return (
    <Alert severity="error" sx={{ mb: 2 }} onClose={onClose}>
      {message}
    </Alert>
  )
}

function StudioView({ sel, onSwitchPipeline }: StudioViewProps) {
  const { t } = useI18n()
  const [projects, setProjects] = useState<WritingProject[]>([])
  const [currentProject, setCurrentProject] = useState<string>('')
  const [meta, setMeta] = useState<ProjectMeta | null>(null)
  const [outlines, setOutlines] = useState<OutlineItem[]>([])
  const [characters, setCharacters] = useState<CharacterCard[]>([])
  const [notes, setNotes] = useState<NoteItem[]>([])
  const [stats, setStats] = useState<WritingStats | null>(null)
  const [savedChapters, setSavedChapters] = useState<Array<{ chapterNo: number; title: string; wordCount: number }>>([])
  const [chapterListState, setChapterListState] = useState<{ project: string; loaded: boolean } | null>(null)

  // 中栏编辑状态
  const [chapterNo, setChapterNo] = useState<number>(1)
  const [chapterTitle, setChapterTitle] = useState<string>('第1章')
  // 2026-11-23：不再预填演示正文。真实用户打开创作室时，编辑器必须是空的；
  // 旧版硬编码一段「林凡/神秘石珠」示例，用户会误以为是自己的稿件，
  // 且无工程时输入根本不会保存（草稿 key 依赖 project），属于典型的糊弄式假数据。
  const [content, setContent] = useState<string>('')
  const [isDirty, setIsDirty] = useState<boolean>(false)
  // 章节加载失败（非 404）：网络/服务异常时必须禁止保存，避免用空白覆盖服务端真稿。
  const [chapterLoadError, setChapterLoadError] = useState<string>('')
  // 加载请求飞行期间用户是否已经动手编辑（用 ref 读取最新值，避免 effect 闭包快照）。
  const isDirtyRef = useRef(false)
  isDirtyRef.current = isDirty
  const [saving, setSaving] = useState<boolean>(false)
  const [copyingPrompt, setCopyingPrompt] = useState<boolean>(false)
  const [creatingStudioProj, setCreatingStudioProj] = useState<boolean>(false)
  const [savingMeta, setSavingMeta] = useState<boolean>(false)
  const [creatingOutline, setCreatingOutline] = useState<boolean>(false)
  const [creatingChar, setCreatingChar] = useState<boolean>(false)
  const [creatingNote, setCreatingNote] = useState<boolean>(false)
  const [creatingChain, setCreatingChain] = useState<boolean>(false)

  // 本地草稿自动暂存 Key（仅在真实用户编辑时写入，杜绝跨章/跨项目污染与覆盖服务端真稿）
  const getDraftKey = (proj: string, ch: number) => `novel_draft_${proj}_ch${ch}`
  const loadedChapterKeyRef = useRef<string>('')
  const serverContentRef = useRef<string>('')
  const prevProjectRef = useRef<string>('')
  const chapterNoRef = useRef<number>(chapterNo)
  chapterNoRef.current = chapterNo
  const savedChaptersRef = useRef(savedChapters)
  savedChaptersRef.current = savedChapters
  const pendingOutlineTitleRef = useRef<{ key: string; title: string } | null>(null)

  const persistDraftOnUserEdit = useCallback((proj: string, ch: number, nextText: string) => {
    if (!proj) return
    const draftKey = getDraftKey(proj, ch)
    try {
      if (nextText === serverContentRef.current) {
        localStorage.removeItem(draftKey)
        setIsDirty(false)
      } else {
        localStorage.setItem(draftKey, nextText)
        setIsDirty(true)
      }
    } catch {
      setIsDirty(nextText !== serverContentRef.current)
    }
  }, [])

  // 未保存草稿离开页面拦截
  useEffect(() => {
    if (!isDirty) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [isDirty])

  // 切换项目或章号时：优先恢复未入库的本地草稿；章节索引确认不存在时不发详情请求，避免空库首屏 404。
  useEffect(() => {
    if (!currentProject) return
    const listMatchesProject = chapterListState?.project === currentProject
    if (!listMatchesProject) {
      if (prevProjectRef.current !== currentProject) {
        prevProjectRef.current = currentProject
        serverContentRef.current = ''
        setContent('')
        setIsDirty(false)
        setChapterLoadError('')
      }
      return
    }

    const key = `${currentProject}::${chapterNo}`
    loadedChapterKeyRef.current = key
    setChapterLoadError('')
    const switchedProject = Boolean(prevProjectRef.current && prevProjectRef.current !== currentProject)
    prevProjectRef.current = currentProject

    const pendingTitle =
      pendingOutlineTitleRef.current?.key === key ? pendingOutlineTitleRef.current.title : undefined
    if (pendingOutlineTitleRef.current?.key === key) {
      pendingOutlineTitleRef.current = null
    }

    let rawDraft: string | null = null
    try {
      rawDraft = localStorage.getItem(getDraftKey(currentProject, chapterNo))
    } catch {
      rawDraft = null
    }

    const hasGetChapter = typeof writingApi.getChapter === 'function'
    const knownMissing = chapterListState.loaded
      && !savedChaptersRef.current.some((chapter) => chapter.chapterNo === chapterNo)
    if (hasGetChapter || switchedProject || chapterNo > 1 || pendingTitle) {
      setChapterTitle(deriveChapterTitle(chapterNo, undefined, undefined, savedChaptersRef.current, pendingTitle))
    }

    if (rawDraft !== null) {
      serverContentRef.current = ''
      setContent(rawDraft)
      setIsDirty(true)
      if (hasGetChapter && !knownMissing) {
        let cancelled = false
        writingApi.getChapter(currentProject, chapterNo)
          .then((res) => {
            if (cancelled || loadedChapterKeyRef.current !== key) return
            const srv = typeof res?.content === 'string' ? res.content : ''
            serverContentRef.current = srv
            setChapterTitle(deriveChapterTitle(chapterNo, res?.title, srv, savedChaptersRef.current, pendingTitle))
            if (rawDraft === srv) {
              try { localStorage.removeItem(getDraftKey(currentProject, chapterNo)) } catch { /* ignore */ }
              setIsDirty(false)
            }
          })
          .catch((e) => {
            if (cancelled || loadedChapterKeyRef.current !== key) return
            // 用鸭子类型取 code，不依赖具体错误类；测试 mock 的普通 Error 也能安全判断。
            if ((e as { code?: unknown } | null)?.code === 404) {
              // 404 才是真的“章节不存在”；草稿仍保留，允许用户入库新章。
              serverContentRef.current = ''
              setIsDirty(rawDraft !== '')
            } else {
              // 网络/服务错误不能当成 404，否则草稿的“待保存”状态会被误判。
              setChapterLoadError(friendlyError(e))
              setIsDirty(rawDraft !== '')
            }
          })
        return () => { cancelled = true }
      }
      return
    }

    serverContentRef.current = ''
    setIsDirty(false)
    if (hasGetChapter) {
      setContent('')
      if (knownMissing) return
      let cancelled = false
      writingApi.getChapter(currentProject, chapterNo)
        .then((res) => {
          if (cancelled || loadedChapterKeyRef.current !== key) return
          const srv = typeof res?.content === 'string' ? res.content : ''
          // 用户已在请求飞行期间开始写：绝不能拿服务器旧稿覆盖编辑器内容。
          if (isDirtyRef.current) {
            serverContentRef.current = srv
            return
          }
          serverContentRef.current = srv
          setContent(srv)
          setIsDirty(false)
          setChapterTitle(deriveChapterTitle(chapterNo, res?.title, srv, savedChaptersRef.current, pendingTitle))
        })
        .catch((e) => {
          if (cancelled || loadedChapterKeyRef.current !== key) return
          if ((e as { code?: unknown } | null)?.code === 404) {
            serverContentRef.current = ''
            setContent('')
            setIsDirty(false)
          } else {
            // 非 404：保留“加载失败”状态并禁止保存，避免空白稿覆盖服务端正文。
            // 若用户已在飞行期间开始写，保留其内容，不要二次清空。
            setChapterLoadError(friendlyError(e))
            serverContentRef.current = ''
            if (!isDirtyRef.current) {
              setContent('')
              setIsDirty(false)
            }
          }
        })
      return () => { cancelled = true }
    } else if (switchedProject || chapterNo > 1) {
      setContent('')
    }
  }, [currentProject, chapterNo, chapterListState])

  // 左右栏交互
  const [leftTab, setLeftTab] = useState<'outlines' | 'characters' | 'notes'>('outlines')
  const [rightOpen, setRightOpen] = useState<boolean>(true)
  const [rightTab, setRightTab] = useState<'check' | 'essence' | 'generate'>('check')

  // 右栏诊断数据
  const [poisonLoading, setPoisonLoading] = useState(false)
  const [poisonResult, setPoisonResult] = useState<PoisonCheckResult | null>(null)
  const [deslopLoading, setDeslopLoading] = useState(false)
  const [deslopResult, setDeslopResult] = useState<DeslopResult | null>(null)
  const [diagLoading, setDiagLoading] = useState(false)
  const [diagResult, setDiagResult] = useState<SubmissionDiagnosisResult | null>(null)

  // 右栏精华反哺数据与伏笔暗线
  const [essenceAssets, setEssenceAssets] = useState<EssenceAsset[]>([])
  const [essenceCategory, setEssenceCategory] = useState<string>('all')
  const [chains, setChains] = useState<EssenceChain[]>([])
  const [essenceSubTab, setEssenceSubTab] = useState<'assets' | 'chains'>('assets')

  // 对话框状态：企划定位、新建作品、全书导出、新建大纲、新建人设、新建便签、新建暗线
  const [openMetaDialog, setOpenMetaDialog] = useState(false)
  const [metaPlatform, setMetaPlatform] = useState('fanqie')
  const [metaGenre, setMetaGenre] = useState('xianxia')
  const [metaTargetWords, setMetaTargetWords] = useState(1000000)
  const [metaSummary, setMetaSummary] = useState('')
  const [openNewProj, setOpenNewProj] = useState(false)
  const [newProjName, setNewProjName] = useState('')
  // 重命名项目（2026-12-01）：此前只能新建+手动搬文件
  const [openRenameProj, setOpenRenameProj] = useState(false)
  const [renameProjValue, setRenameProjValue] = useState('')
  const [renamingProj, setRenamingProj] = useState(false)

  // 命令面板深度跳转：novellab:writing-action { action }
  useEffect(() => {
    const apply = (action?: string) => {
      if (action === 'new-project') setOpenNewProj(true)
      else if (action === 'new-outline') setOpenNewOutline(true)
      else if (action === 'new-character') setOpenNewChar(true)
      else if (action === 'new-note') setOpenNewNote(true)
    }
    // 冷启动/lazy 挂载：命令面板触发时本组件可能还没挂载，事件会丢失。
    // 读取它留下的 pending action 并立即消费。
    try {
      const pending = sessionStorage.getItem('novellab.pendingWritingAction')
      if (pending) {
        apply(pending)
        sessionStorage.removeItem('novellab.pendingWritingAction')
      }
    } catch { /* ignore */ }
    const handler = (e: Event) => {
      const action = (e as CustomEvent<{ action: string }>).detail?.action
      try { sessionStorage.removeItem('novellab.pendingWritingAction') } catch { /* ignore */ }
      apply(action)
    }
    window.addEventListener('novellab:writing-action', handler)
    return () => window.removeEventListener('novellab:writing-action', handler)
  }, [])

  const [openExportDialog, setOpenExportDialog] = useState(false)
  const [exportFormat, setExportFormat] = useState<'docx' | 'epub' | 'shunn' | 'md' | 'txt'>('docx')
  const [exporting, setExporting] = useState(false)

  const [openNewOutline, setOpenNewOutline] = useState(false)
  const [newOutlineTitle, setNewOutlineTitle] = useState('')
  const [newOutlineSummary, setNewOutlineSummary] = useState('')

  const [openNewChar, setOpenNewChar] = useState(false)
  const [newCharName, setNewCharName] = useState('')
  const [newCharRole, setNewCharRole] = useState('主角')
  const [newCharDesc, setNewCharDesc] = useState('')

  const [openNewNote, setOpenNewNote] = useState(false)
  const [newNoteTitle, setNewNoteTitle] = useState('')
  const [newNoteContent, setNewNoteContent] = useState('')

  const [openNewChain, setOpenNewChain] = useState(false)
  // 伏笔暗线挂在**精华库**的书籍下，而不是写作项目下（2026-11-05 修）。
  // 原先直接把 currentProject 当 book_id 发出去，而后端 create_chain 会在
  // essence_books 里查父行，查不到即 404——实测「我的写作项目」这类名字必然
  // 报「未找到小说精华档案」，功能 100% 不可用。
  const [chainBookId, setChainBookId] = useState('')
  const [essenceBookOptions, setEssenceBookOptions] = useState<Array<{ bookId: string; title: string }>>([])
  const [newChainTitle, setNewChainTitle] = useState('')
  const [newChainCategory, setNewChainCategory] = useState('identity')
  const [newChainPlant, setNewChainPlant] = useState(1)
  const [newChainReveal, setNewChainReveal] = useState(5)
  const [newChainClimax, setNewChainClimax] = useState(10)
  const [newChainDesc, setNewChainDesc] = useState('')

  const [toast, setToast] = useState('')
  const [error, setError] = useState('')

  // 2026-11-23 P1：伏笔列表此前用写作项目名去查 essenceApi.listChains(projName)，
  // 而后端按精华库 book_id 归档——项目名几乎永远查不到，列表恒 0、新建后也不出现。
  // 现在以 chainBookId（精华库书籍）为唯一查询键，并让用户可切换归属书。
  useEffect(() => {
    let cancelled = false
    essenceApi.listBooks()
      .then((res) => {
        if (cancelled) return
        const books = ((res as { books?: Array<{ bookId: string; title: string }> })?.books) || []
        setEssenceBookOptions(books)
        setChainBookId((prev) => prev || books[0]?.bookId || '')
      })
      .catch(() => { if (!cancelled) setEssenceBookOptions([]) })
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    let cancelled = false
    if (!chainBookId) {
      setChains([])
      return
    }
    essenceApi.listChains(chainBookId)
      .then((res) => {
        if (!cancelled) setChains(((res as { chains?: EssenceChain[] })?.chains) || [])
      })
      .catch(() => { if (!cancelled) setChains([]) })
    return () => { cancelled = true }
  }, [chainBookId])

  // 计算当前章对应的伏笔协同推进节点
  const activeForeshadowings = useMemo(() => {
    return chains
      .map((c) => {
        if (c.plantChapter === chapterNo) {
          return { chain: c, stage: 'plant', stageName: '埋设初期' }
        }
        if (c.revealChapter === chapterNo) {
          return { chain: c, stage: 'reveal', stageName: '显露推进' }
        }
        if (c.climaxChapter === chapterNo) {
          return { chain: c, stage: 'climax', stageName: '高潮回收' }
        }
        return null
      })
      .filter((item): item is { chain: EssenceChain; stage: string; stageName: string } => item !== null)
  }, [chains, chapterNo])

  // 加载项目列表与当前项目关联信息。
  // 依赖 currentProject：函数内读取它判断"当前选中项是否仍然存在"。
  // 写成 [] 会捕获首次渲染的过期闭包——项目列表刷新后即使选中项已被删除，
  // 也不会回落到第一个项目（2026-10-29 复查确认）。
  // 用 ref 读最新值可以保住 [] 依赖的稳定性，同时消除过期闭包。
  const currentProjectRef = useRef(currentProject)
  currentProjectRef.current = currentProject

  const writableProjects = useMemo(() => projects.filter((p) => !p.readOnly), [projects])
  const currentProjectDisplayName = useMemo(
    () => writableProjects.find((p) => getProjectId(p) === currentProject)?.name || currentProject,
    [writableProjects, currentProject],
  )

  const loadProjects = useCallback(async (preferredProject?: string) => {
    try {
      const ps = await writingApi.projects()
      setProjects(ps)
      const writable = ps.filter((p) => !p.readOnly)
      const cur = preferredProject ?? currentProjectRef.current
      if (writable.length > 0) {
        if (writable.some((p) => getProjectId(p) === cur)) {
          if (preferredProject) setCurrentProject(preferredProject)
        } else {
          setCurrentProject(getProjectId(writable[0]))
        }
      } else {
        setCurrentProject('')
      }
    } catch (e) {
      setError(`加载项目失败: ${friendlyError(e)}`)
    }
  }, [])

  const loadProjectData = useCallback(async (projName: string) => {
    if (!projName) return
    try {
      const chapterListRequest = typeof writingApi.listChapters === 'function'
        ? writingApi.listChapters(projName).then(
          (res) => ({ loaded: true, chapters: res?.chapters ?? [] }),
          () => ({ loaded: false, chapters: null }),
        )
        : Promise.resolve({ loaded: true, chapters: null })
      const [metaRes, outlineRes, charRes, noteRes, statsRes, chapterListRes] = await Promise.all([
        writingApi.getProjectMeta(projName).catch(() => null),
        writingApi.outlines(projName).catch(() => []),
        writingApi.characters(projName).catch(() => []),
        writingApi.notes(projName).catch(() => []),
        writingApi.stats(projName, 30).catch(() => null),
        chapterListRequest,
      ])
      setMeta(metaRes)
      if (metaRes) {
        setMetaPlatform(metaRes.platform || 'fanqie')
        setMetaGenre(metaRes.genre || 'xianxia')
        setMetaTargetWords(metaRes.targetWords || 1000000)
        setMetaSummary(metaRes.summary || '')
      }
      setOutlines(outlineRes || [])
      setCharacters(charRes || [])
      setNotes(noteRes || [])
      setStats(statsRes)
      const chaps = (chapterListRes.chapters || []).map((c) => ({
        chapterNo: c.chapterNo,
        title: c.title,
        wordCount: c.wordCount,
      }))
      setSavedChapters(chaps)
      setChapterListState({ project: projName, loaded: chapterListRes.loaded })
      const curChSummary = chaps.find((c) => c.chapterNo === chapterNoRef.current)
      if (curChSummary?.title) {
        setChapterTitle((prev) => (!prev || prev === `第${chapterNoRef.current}章` ? curChSummary.title : prev))
      }
      // 伏笔列表由 chainBookId 的独立 effect 加载（见上），此处不再按项目名查询。
    } catch (e) {
      console.warn('加载项目详情失败', e)
    }
  }, [])

  /**
   * 删除单章（2026-12-01）。
   *
   * 此前界面上没有任何删除入口：写错章号、重复导入、或建了测试章之后，
   * 用户只能自己进 novel/<项目>/chapters/ 手删文件。
   * 删除后重新拉一次项目详情，章节列表与码字统计会一起刷新。
   */
  const handleDeleteChapter = useCallback(async (no: number) => {
    if (!currentProject) return
    const confirmed = window.confirm(
      t('studio_delete_chapter_confirm',
        '确定删除第 {no} 章？已落盘的章节文件会被删除，且无法撤销。',
        { no }),
    )
    if (!confirmed) return
    try {
      await writingApi.deleteChapter(currentProject, no)
      await loadProjectData(currentProject)
      if (no === chapterNoRef.current) {
        setChapterNo(no + 1)
        setChapterTitle('')
        setContent('')
      }
    } catch (e) {
      setError(friendlyError(e))
    }
  }, [currentProject, loadProjectData, t])

  /**
   * 删除当前写作项目（2026-12-01）。
   *
   * 此前建错名字或建了试验项目之后，列表里永远挂着、目录与库内关联记录
   * 也清不掉，只能进文件系统手删。删除后重新枚举项目列表（会自动选中
   * 剩下的第一个项目并清空正文区）。
   */
  const handleDeleteProject = useCallback(async () => {
    if (!currentProject) return
    const confirmed = window.confirm(
      t('studio_delete_project_confirm',
        '确定删除作品「{name}」？该作品的目录、全部章节与大纲/人物/便签/码字统计都会被永久删除，无法撤销。',
        { name: currentProjectDisplayName || currentProject }),
    )
    if (!confirmed) return
    try {
      await writingApi.deleteProject(currentProject)
      setContent('')
      setChapterTitle('')
      setSavedChapters([])
      await loadProjects()
    } catch (e) {
      setError(friendlyError(e))
    }
  }, [currentProject, currentProjectDisplayName, loadProjects, t])

  /**
   * 重命名当前作品（2026-12-01）。
   *
   * 后端会在一个事务里改目录、state.json 与五张关联表，失败自动回滚；
   * 成功后重新枚举项目并选中新名字（否则下拉框会指向一个已不存在的 id）。
   */
  const handleRenameProject = useCallback(async () => {
    if (!currentProject) return
    const next = renameProjValue.trim()
    if (!next || next === currentProject) return
    setRenamingProj(true)
    try {
      const res = await writingApi.renameProject(currentProject, next)
      setOpenRenameProj(false)
      setRenameProjValue('')
      if (res?.warning) setToast(res.warning)
      else setToast(t('studio_renamed_toast', '作品已重命名为《{name}》', { name: res?.newName || next }))
      await loadProjects(res?.id || next)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setRenamingProj(false)
    }
  }, [currentProject, renameProjValue, loadProjects, t])

  const loadEssenceAssets = useCallback(async () => {
    try {
      const cat = essenceCategory === 'all' ? undefined : essenceCategory
      const res = await essenceApi.listAssets({ category: cat })
      setEssenceAssets(res.assets || [])
    } catch (e) {
      console.warn('加载精华资产失败', e)
    }
  }, [essenceCategory])

  useEffect(() => {
    loadProjects()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (currentProject) {
      loadProjectData(currentProject)
    }
  }, [currentProject, loadProjectData])

  useEffect(() => {
    loadEssenceAssets()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [essenceCategory])

  // 新建项目
  const handleCreateProject = async () => {
    if (!newProjName.trim() || creatingStudioProj) return
    setCreatingStudioProj(true)
    try {
      const p = await writingApi.createProject(newProjName.trim())
      setOpenNewProj(false)
      setNewProjName('')
      setToast(`小说工程《${p.name}》已创建`)
      setCurrentProject(getProjectId(p))
      await loadProjects()
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setCreatingStudioProj(false)
    }
  }

  // 保存企划 Meta
  const handleSaveMeta = async () => {
    if (!currentProject || savingMeta) return
    setSavingMeta(true)
    try {
      const updated = await writingApi.updateProjectMeta(currentProject, {
        platform: metaPlatform,
        genre: metaGenre,
        target_words: metaTargetWords,
        summary: metaSummary,
      })
      setMeta(updated)
      setOpenMetaDialog(false)
      setToast('作品企划定位已保存并持久化')
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setSavingMeta(false)
    }
  }

  // 触发文件下载
  const triggerDownload = (blob: Blob, filename: string) => {
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  }

  // 全书导出
  const handleExportProject = async (format: 'docx' | 'epub' | 'shunn' | 'md' | 'txt') => {
    setExporting(true)
    setError('')
    try {
      const res = await writingApi.export(currentProject, format)
      if ((format === 'docx' || format === 'epub') && res.contentBase64) {
        const bin = atob(res.contentBase64)
        const bytes = new Uint8Array(bin.length)
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
        const mimeType =
          format === 'epub'
            ? 'application/epub+zip'
            : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        const blob = new Blob([bytes], { type: mimeType })
        triggerDownload(blob, res.filename)
      } else {
        const blob = new Blob([res.content || ''], { type: 'text/plain;charset=utf-8' })
        triggerDownload(blob, res.filename)
      }
      // 2026-11-27：必须把 author_missing 透出到提示里。此前不论作者信息是否填写
      // 都只报「全书已成功导出」——而 Shunn 投稿稿此时带着占位符
      // （Author Name / author@example.com），用户可能直接投出去被退稿。
      // 工坊流水线那条导出（WritingExtras）一直有该提示，主界面这条漏了。
      if (res.authorMissing) {
        setToast(
          t('studio_export_shunn_no_author',
            '已导出 {filename}（{chapters} 章）。注意：作者名与联系方式仍是占位符（Author Name / author@example.com），投稿前请先在「企划定位」填写。',
            { filename: res.filename, chapters: res.chapters }),
        )
      } else {
        setToast(`全书已成功导出为 ${res.filename}（共 ${res.chapters} 章，${res.words.toLocaleString()} 字）`)
      }
      setOpenExportDialog(false)
    } catch (e) {
      setError(`导出失败: ${friendlyError(e)}`)
    } finally {
      setExporting(false)
    }
  }

  // 下一章快捷切换（仅已脏改的章节由编辑回调持久化，不污染未修改章节草稿）
  const handleNextChapter = useCallback(() => {
    const next = chapterNo + 1
    setChapterNo(next)
    const existingMeta = savedChapters.find((c) => c.chapterNo === next)
    setChapterTitle(existingMeta?.title || `第${next}章`)
    let rawDraft: string | null = null
    if (currentProject) {
      try {
        rawDraft = localStorage.getItem(getDraftKey(currentProject, next))
      } catch {
        rawDraft = null
      }
    }
    if (typeof writingApi.getChapter !== 'function') {
      setContent(rawDraft ?? '')
    }
    setToast(`已准备好开启第 ${next} 章创作${rawDraft ? '（已自动恢复本章本地草稿）' : ''}`)
  }, [currentProject, chapterNo, savedChapters])

  // 快捷创建章节大纲
  const handleCreateOutline = async () => {
    if (!newOutlineTitle.trim() || !currentProject || creatingOutline) return
    setCreatingOutline(true)
    try {
      await writingApi.createOutline({
        project: currentProject,
        title: newOutlineTitle.trim(),
        summary: newOutlineSummary.trim(),
        kind: 'chapter',
        status: 'planned',
      })
      setOpenNewOutline(false)
      setNewOutlineTitle('')
      setNewOutlineSummary('')
      setToast('新章节大纲已规划入库')
      loadProjectData(currentProject)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setCreatingOutline(false)
    }
  }

  // 快捷创建人物卡
  const handleCreateCharacter = async () => {
    if (!newCharName.trim() || !currentProject || creatingChar) return
    setCreatingChar(true)
    try {
      await writingApi.createCharacter({
        project: currentProject,
        name: newCharName.trim(),
        role: newCharRole,
        description: newCharDesc.trim(),
      })
      setOpenNewChar(false)
      setNewCharName('')
      setNewCharDesc('')
      setToast(`人物卡【${newCharName}】已创建`)
      loadProjectData(currentProject)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setCreatingChar(false)
    }
  }

  // 快捷创建便签
  const handleCreateNote = async () => {
    if (!newNoteTitle.trim() || !currentProject || creatingNote) return
    setCreatingNote(true)
    try {
      await writingApi.createNote({
        project: currentProject,
        title: newNoteTitle.trim(),
        content: newNoteContent.trim(),
      })
      setOpenNewNote(false)
      setNewNoteTitle('')
      setNewNoteContent('')
      setToast('灵感便签已保存')
      loadProjectData(currentProject)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setCreatingNote(false)
    }
  }

  // 快捷创建伏笔暗线
  const openNewChainDialog = useCallback(async () => {
    setOpenNewChain(true)
    try {
      const res = await essenceApi.listBooks()
      const books = ((res as { books?: Array<{ bookId: string; title: string }> })?.books) || []
      setEssenceBookOptions(books)
      // 只有一本书时自动选中，省一次点击
      if (books.length === 1) setChainBookId(books[0].bookId)
    } catch {
      setEssenceBookOptions([])
    }
  }, [])

  const handleCreateChain = async () => {
    if (!newChainTitle.trim() || creatingChain) return
    if (!chainBookId) {
      setError(t('studio_chain_need_book',
        '请先选择这条伏笔所属的精华库书籍（伏笔档案按书归档，不挂在写作项目下）'))
      return
    }
    setCreatingChain(true)
    try {
      await essenceApi.createChain({
        book_id: chainBookId,
        title: newChainTitle.trim(),
        category: newChainCategory,
        plant_chapter: newChainPlant,
        reveal_chapter: newChainReveal,
        climax_chapter: newChainClimax,
        description: newChainDesc.trim(),
      })
      setOpenNewChain(false)
      setNewChainTitle('')
      setNewChainDesc('')
      setToast(`伏笔暗线【${newChainTitle}】已建档并启动追踪`)
      // 立即按归属书刷新，避免新暗线要等切页/刷新才出现。
      const refreshed = await essenceApi.listChains(chainBookId).catch(() => ({ chains: [] }))
      setChains(((refreshed as { chains?: EssenceChain[] })?.chains) || [])
      loadProjectData(currentProject)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setCreatingChain(false)
    }
  }

  // 章节保存入库
  const handleSaveChapter = useCallback(async () => {
    if (saving) return
    if (!currentProject) {
      setError('请先新建可写的小说工程')
      return
    }
    if (chapterLoadError) {
      setError('章节加载失败，暂不能保存（避免空白稿覆盖服务器正文）。请刷新或切换章节后重试。')
      return
    }
    if (!content.trim()) {
      setError('章节正文不能为空')
      return
    }
    setSaving(true)
    setError('')
    try {
      const trimmedTitle = chapterTitle.trim() || `第${chapterNo}章`
      const r = await writingApi.importChapter({
        project: currentProject,
        chapter_no: chapterNo,
        title: trimmedTitle,
        content: content,
      })
      serverContentRef.current = content
      setIsDirty(false)
      if (r.title) setChapterTitle(r.title)
      setToast(`第 ${chapterNo} 章已入库！共 ${r.charCount} 字（${r.overwrote ? '覆盖旧章' : '新增章节'}）`)
      try {
        localStorage.removeItem(getDraftKey(currentProject, chapterNo))
      } catch (_e) {
        void _e
      }
      // 重新加载统计与大纲
      loadProjectData(currentProject)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setSaving(false)
    }
  }, [saving, content, currentProject, chapterNo, chapterTitle, loadProjectData, chapterLoadError])

  // 快捷键支持：Ctrl+S 保存入库，Alt+N 快速开启下一章
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        void handleSaveChapter()
      } else if (e.altKey && e.key.toLowerCase() === 'n') {
        e.preventDefault()
        handleNextChapter()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [handleSaveChapter, handleNextChapter])

  // 一键全维排毒与去AI检测
  const handleRunFullCheck = useCallback(async () => {
    if (!content.trim()) {
      setError('请先在编辑器输入或生成正文')
      return
    }
    setRightOpen(true)
    setRightTab('check')
    setPoisonLoading(true)
    setDeslopLoading(true)
    setError('')
    try {
      const [pRes, dRes] = await Promise.all([
        toolsApi.checkPoison(content),
        writingApi.deslop(content),
      ])
      setPoisonResult(pRes)
      setDeslopResult(dRes)
      setToast('正文排毒与 AI 指纹检测已完成')
    } catch (e) {
      setError(`排查检测失败: ${friendlyError(e)}`)
    } finally {
      setPoisonLoading(false)
      setDeslopLoading(false)
    }
  }, [content])

  // 多平台签约过稿预测
  const handleRunPlatformDiagnose = useCallback(async () => {
    if (!content.trim()) {
      setError('请先在编辑器输入正文')
      return
    }
    setRightOpen(true)
    setRightTab('check')
    setDiagLoading(true)
    setError('')
    try {
      const targetPlatform = meta?.platform || 'fanqie'
      const res = await platformApi.diagnose({
        platform_id: targetPlatform,
        chapter_text: content,
        chapter_title: chapterTitle,
        chapter_num: chapterNo,
      })
      setDiagResult(res)
      setToast(`已完成针对《${PLATFORM_LABELS[targetPlatform]?.name || targetPlatform}》的签约深度评级`)
    } catch (e) {
      setError(`签约诊断失败: ${friendlyError(e)}`)
    } finally {
      setDiagLoading(false)
    }
  }, [content, chapterTitle, chapterNo, meta?.platform])

  // 编辑器用户改动回调（唯一草稿写盘入口）
  const handleEditorChange = useCallback((nextText: string) => {
    // 同步写 ref：即使 React 还没重渲染，飞行中的章节请求也必须看到“用户已编辑”。
    isDirtyRef.current = nextText !== serverContentRef.current
    setContent(nextText)
    persistDraftOnUserEdit(currentProjectRef.current, chapterNoRef.current, nextText)
  }, [persistDraftOnUserEdit])

  // 精华资产/人设一键{t('studio_insert_to_text', '插入正文')}
  const insertTextToEditor = useCallback((textToInsert: string, label: string) => {
    setContent((prev) => {
      const next = prev ? `${prev}\n\n${textToInsert}` : textToInsert
      isDirtyRef.current = true
      persistDraftOnUserEdit(currentProjectRef.current, chapterNoRef.current, next)
      return next
    })
    setToast(`已成功将【${label}】插入当前正文`)
  }, [persistDraftOnUserEdit])

  const platformInfo = useMemo(() => PLATFORM_LABELS[meta?.platform || 'fanqie'] || PLATFORM_LABELS.general, [meta?.platform])
  const totalWords = useMemo(() => stats?.totalWords || 0, [stats?.totalWords])
  const targetWords = useMemo(() => meta?.targetWords || 1000000, [meta?.targetWords])
  const progressPct = useMemo(() => Math.min(100, Math.round((totalWords / targetWords) * 100)), [totalWords, targetWords])

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* 1. 顶栏：作品企划控制台 */}
      <Paper
        square
        elevation={0}
        sx={{
          borderBottom: 1,
          borderColor: 'divider',
          px: 2,
          py: 1,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 1.5,
          bgcolor: 'background.paper',
        }}
      >
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap' }}>
          <TextField
            select
            size="small"
            label={t('studio_project_label', '当前小说')}
            value={currentProject}
            onChange={(e) => setCurrentProject(e.target.value)}
            sx={{ minWidth: 180 }}
          >
            {writableProjects.length === 0 && (
              <MenuItem value="" disabled>
                {t('studio_no_project_option', '（暂无小说工程）')}
              </MenuItem>
            )}
            {writableProjects.map((p) => {
              const pid = getProjectId(p)
              return (
                <MenuItem key={pid} value={pid}>
                  {p.name}
                </MenuItem>
              )
            })}
          </TextField>

          <Button
            size="small"
            variant="outlined"
            onClick={() => setOpenNewProj(true)}
            sx={{ height: 40 }}
          >
            {t('studio_btn_new_project', '+ 新建作品')}
          </Button>

          {/* 重命名项目（2026-12-01）：此前改名只能「新建 + 手动搬文件」。 */}
          <Button
            size="small"
            variant="text"
            disabled={!currentProject}
            startIcon={<EditNoteIcon fontSize="small" />}
            onClick={() => {
              setRenameProjValue(currentProjectDisplayName || currentProject)
              setOpenRenameProj(true)
            }}
            sx={{ height: 40 }}
          >
            {t('studio_btn_rename_project', '重命名作品')}
          </Button>

          {/* 删除项目（2026-12-01）：此前建错名字/试验项目在列表里永远挂着，
              目录与库内五张关联表也清不掉，只能手动删文件。 */}
          <Button
            size="small"
            color="error"
            variant="text"
            disabled={!currentProject}
            startIcon={<DeleteIcon fontSize="small" />}
            onClick={() => { void handleDeleteProject() }}
            sx={{ height: 40 }}
          >
            {t('studio_btn_delete_project', '删除作品')}
          </Button>

          <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />

          <Chip
            size="small"
            label={platformInfo.name}
            color={platformInfo.color}
            variant="outlined"
            sx={{ fontWeight: 'bold' }}
          />
          <Chip size="small" label={meta?.genre || '仙侠修真'} variant="filled" />

          {/* 进度条与目标字数 */}
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, minWidth: 220 }}>
            <Box sx={{ flex: 1 }}>
              <Box sx={{ display: 'flex', justifyContent: 'space-between', mb: 0.2 }}>
                <Typography variant="caption" sx={{ color: 'text.secondary', fontWeight: 'bold' }}>
                  {t('studio_creation_progress', '创作进度: {current} / {target} 字', {
                    current: totalWords.toLocaleString(),
                    target: targetWords.toLocaleString(),
                  })}
                </Typography>
                <Typography variant="caption" sx={{ color: 'primary.main', fontWeight: 'bold' }}>
                  {progressPct}%
                </Typography>
              </Box>
              <LinearProgress variant="determinate" value={progressPct} sx={{ height: 6, borderRadius: 3 }} />
            </Box>
          </Box>

          <Chip
            size="small"
            icon={<TrendingUpIcon />}
            label={t('studio_today_written', '今日已写: {words} 字', { words: stats?.todayWords || 0 })}
            color="success"
            variant="outlined"
          />

          <Button
            size="small"
            startIcon={<SettingsSuggestIcon />}
            onClick={() => setOpenMetaDialog(true)}
          >
            {t('studio_btn_meta', '企划定位')}
          </Button>

          <Button
            size="small"
            variant="outlined"
            color="primary"
            startIcon={<FileDownloadIcon />}
            onClick={() => setOpenExportDialog(true)}
          >
            {t('studio_btn_export', '全书导出')}
          </Button>

          <Button
            size="small"
            variant="text"
            startIcon={<TuneIcon />}
            onClick={onSwitchPipeline}
          >
            {t('studio_btn_pipeline', '工坊流水线')}
          </Button>
        </Box>

        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <Tooltip title={rightOpen ? t('studio_collapse_copilot', '折叠右侧智能副驾') : t('studio_expand_copilot', '展开右侧智能副驾')}>
            <IconButton size="small" onClick={() => setRightOpen(!rightOpen)} color={rightOpen ? 'primary' : 'default'}>
              <ViewSidebarIcon />
            </IconButton>
          </Tooltip>
        </Box>
      </Paper>

      {/* 2. 三栏生产力工作区 */}
      <Box
        data-testid="studio-workspace"
        sx={{
          flex: 1,
          minHeight: 0,
          display: 'flex',
          flexDirection: { xs: 'column', md: 'row' },
          overflow: { xs: 'auto', md: 'hidden' },
        }}
      >
        {/* 左栏：企划大纲树 & 设定智库 (280px) */}
        <Paper
          square
          elevation={0}
          data-testid="studio-outline-panel"
          sx={{
            width: { xs: '100%', md: 280 },
            minWidth: { xs: 0, md: 280 },
            minHeight: { xs: 320, md: 0 },
            flexShrink: 0,
            borderRight: { xs: 0, md: 1 },
            borderBottom: { xs: 1, md: 0 },
            borderColor: 'divider',
            display: 'flex',
            flexDirection: 'column',
            bgcolor: 'background.paper',
          }}
        >
          <Box sx={{ borderBottom: 1, borderColor: 'divider' }}>
            <Tabs
              value={leftTab}
              onChange={(_, v) => setLeftTab(v)}
              variant="fullWidth"
              sx={{ minHeight: 40, '& .MuiTab-root': { minHeight: 40, py: 0.5, fontSize: 13 } }}
            >
              <Tab value="outlines" label={`${t('studio_tab_outlines', '大纲')} (${outlines.length})`} />
              <Tab value="characters" label={`${t('studio_tab_characters', '人设')} (${characters.length})`} />
              <Tab value="notes" label={`${t('studio_tab_notes', '便签')} (${notes.length})`} />
            </Tabs>
          </Box>

          <Box sx={{ px: 1.5, py: 0.8, borderBottom: 1, borderColor: 'divider', display: 'flex', justifyContent: 'flex-end', bgcolor: 'action.hover' }}>
            {leftTab === 'outlines' && (
              <Button size="small" startIcon={<AddIcon />} onClick={() => setOpenNewOutline(true)} sx={{ fontSize: 11, py: 0.2 }}>
                {t('studio_btn_plan_chapter', '规划新章')}
              </Button>
            )}
            {leftTab === 'characters' && (
              <Button size="small" startIcon={<AddIcon />} onClick={() => setOpenNewChar(true)} sx={{ fontSize: 11, py: 0.2 }}>
                {t('studio_btn_new_char', '新建人设')}
              </Button>
            )}
            {leftTab === 'notes' && (
              <Button size="small" startIcon={<AddIcon />} onClick={() => setOpenNewNote(true)} sx={{ fontSize: 11, py: 0.2 }}>
                {t('studio_btn_new_note', '新增便签')}
              </Button>
            )}
          </Box>

          <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 1.5 }}>
            {leftTab === 'outlines' && (
              <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
                {outlines.length === 0 ? (
                  <Typography variant="body2" color="text.secondary" sx={{ textAlign: 'center', py: 3 }}>
                    {t('studio_outline_empty', '暂无大纲。可在上方点「规划新章」或去工坊流水线规划卷章。')}
                  </Typography>
                ) : (
                  outlines.map((ot) => (
                    <Card
                      key={ot.id}
                      variant="outlined"
                      sx={{
                        p: 1,
                        cursor: 'pointer',
                        '&:hover': { borderColor: 'primary.main', bgcolor: 'action.hover' },
                      }}
                      onClick={() => {
                        let targetNo = chapterNo
                        const m = ot.title.match(/第\s*(\d+)\s*章/)
                        if (m) {
                          targetNo = Number(m[1])
                          pendingOutlineTitleRef.current = {
                            key: `${currentProject}::${targetNo}`,
                            title: ot.title,
                          }
                          setChapterNo(targetNo)
                        }
                        setChapterTitle(ot.title)
                        let savedDraft: string | null = null
                        if (currentProject) {
                          try {
                            savedDraft = localStorage.getItem(getDraftKey(currentProject, targetNo))
                          } catch {
                            savedDraft = null
                          }
                        }
                        if (savedDraft !== null) {
                          if (targetNo === chapterNo) setContent(savedDraft)
                          setToast(`已选定大纲章节: ${ot.title}（已自动恢复本地草稿）`)
                        } else {
                          setToast(`已选定大纲章节: ${ot.title}`)
                        }
                      }}
                    >
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                          {ot.title}
                        </Typography>
                        <Chip
                          size="small"
                          label={ot.status === 'done' ? '已写' : ot.status === 'writing' ? '写作中' : '待写'}
                          color={ot.status === 'done' ? 'success' : ot.status === 'writing' ? 'primary' : 'default'}
                          sx={{ height: 20, fontSize: 11 }}
                        />
                      </Box>
                      {ot.summary && (
                        <>
                          <Typography
                            variant="caption"
                            color="text.secondary"
                            sx={{
                              display: '-webkit-box',
                              WebkitLineClamp: 2,
                              WebkitBoxOrient: 'vertical',
                              overflow: 'hidden',
                              mt: 0.5,
                            }}
                          >
                            {ot.summary}
                          </Typography>
                          <Box sx={{ display: 'flex', justifyContent: 'flex-end', mt: 0.5 }}>
                            <Button
                              size="small"
                              variant="text"
                              startIcon={<InputIcon fontSize="small" />}
                              sx={{ fontSize: 11, py: 0 }}
                              onClick={(e) => {
                                e.stopPropagation()
                                insertTextToEditor(`【大纲细纲骨架：${ot.title}】\n${ot.summary}\n\n`, ot.title)
                              }}
                            >
                              {t('studio_ref_outline', '引用细纲到正文')}
                            </Button>
                          </Box>
                        </>
                      )}
                    </Card>
                  ))
                )}
              </Box>
            )}

            {leftTab === 'characters' && (
              <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
                {characters.length === 0 ? (
                  <Typography variant="body2" color="text.secondary" sx={{ textAlign: 'center', py: 3 }}>
                    {t('studio_no_characters', '暂无人物卡。可在工坊流水线中创建主角/配角人设。')}
                  </Typography>
                ) : (
                  characters.map((ch) => (
                    <Card key={ch.id} variant="outlined" sx={{ p: 1 }}>
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                          <PersonIcon fontSize="small" color="primary" />
                          <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                            {ch.name}
                          </Typography>
                        </Box>
                        <Chip size="small" label={ch.role} sx={{ height: 20, fontSize: 11 }} />
                      </Box>
                      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', my: 0.5 }}>
                        {ch.description}
                      </Typography>
                      <Button
                        size="small"
                        variant="text"
                        startIcon={<InputIcon fontSize="small" />}
                        sx={{ fontSize: 11, p: 0 }}
                        onClick={() => insertTextToEditor(`【角色登场：${ch.name}】（${ch.role}）\n设定特征：${ch.description}`, ch.name)}
                      >
                        {t('studio_ref_setting', '引用设定到正文')}
                      </Button>
                    </Card>
                  ))
                )}
              </Box>
            )}

            {leftTab === 'notes' && (
              <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
                {notes.length === 0 ? (
                  <Typography variant="body2" color="text.secondary" sx={{ textAlign: 'center', py: 3 }}>
                    {t('studio_no_notes', '暂无便签。')}
                  </Typography>
                ) : (
                  notes.map((n) => (
                    <Card key={n.id} variant="outlined" sx={{ p: 1 }}>
                      <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                        {n.title}
                      </Typography>
                      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', my: 0.5 }}>
                        {n.content}
                      </Typography>
                      <Button
                        size="small"
                        variant="text"
                        startIcon={<InputIcon fontSize="small" />}
                        sx={{ fontSize: 11, p: 0 }}
                        onClick={() => insertTextToEditor(`【灵感便签：${n.title}】\n${n.content}`, n.title)}
                      >
                        {t('studio_ref_note', '引用便签')}
                      </Button>
                    </Card>
                  ))
                )}
              </Box>
            )}
          </Box>
        </Paper>

        {/* 中栏：沉浸式正文编辑器 (Flex: 1) */}
        <Box
          data-testid="studio-editor-panel"
          sx={{
            flex: { xs: '0 0 auto', md: 1 },
            width: { xs: '100%', md: 'auto' },
            minWidth: 0,
            minHeight: { xs: 640, md: 0 },
            display: 'flex',
            flexDirection: 'column',
            p: { xs: 1.5, md: 2 },
            overflow: 'auto',
          }}
        >
          {error && <Alert severity="error" sx={{ mb: 1.5 }} onClose={() => setError('')}>{error}</Alert>}

          {/* 章节控制条 */}
          <Paper sx={{ p: 1.5, mb: 1.5, display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap' }}>
            <TextField
              type="number"
              size="small"
              label={t('studio_chapter_no', '章号')}
              value={chapterNo}
              onChange={(e) => setChapterNo(Math.max(1, Number(e.target.value)))}
              sx={{ width: 90 }}
            />
            <TextField
              size="small"
              label={t('studio_chapter_title', '章节标题')}
              value={chapterTitle}
              onChange={(e) => setChapterTitle(e.target.value)}
              sx={{ flex: 1, minWidth: 200 }}
              placeholder={t('studio_chapter_title_ph', '例如：第1章 惊变')}
            />
            <Tooltip title={t('studio_sc_save', '快捷键: Ctrl+S')}>
              <span>
                <Button
                  variant="contained"
                  color="primary"
                  startIcon={<SaveIcon />}
                  onClick={handleSaveChapter}
                  disabled={saving || !!chapterLoadError}
                >
                  {saving ? t('studio_saving', '入库中...') : t('studio_btn_save', '保存并入库')}
                </Button>
              </span>
            </Tooltip>
            <Tooltip title={t('studio_sc_next', '快捷键: Alt+N')}>
              <Button
                variant="outlined"
                color="secondary"
                startIcon={<NavigateNextIcon />}
                onClick={handleNextChapter}
              >
                {t('studio_btn_next_ch', '下一章')}
              </Button>
            </Tooltip>
            <Button
              variant="outlined"
              color="error"
              startIcon={<SecurityIcon />}
              onClick={handleRunFullCheck}
            >
              {t('studio_tab_deslop', '⚡ 排毒与去AI')}
            </Button>
            <Button
              variant="outlined"
              color="info"
              startIcon={<AssessmentIcon />}
              onClick={handleRunPlatformDiagnose}
            >
              {t('studio_tab_signing', '📊 签约预测')}
            </Button>
            <Box sx={{ ml: 'auto', display: 'flex', alignItems: 'center', gap: 1 }}>
              <Chip
                size="small"
                label={t('studio_this_chars', '本章 {n} 字').replace('{n}', content.length.toLocaleString())}
                color={content.length >= 2000 ? 'success' : content.length >= 1000 ? 'primary' : 'default'}
                variant={content.length >= 2000 ? 'filled' : 'outlined'}
                sx={{ fontWeight: 'bold' }}
              />
            </Box>
          </Paper>

          {/* 本章伏笔暗线协同推进提醒 */}
          {activeForeshadowings.length > 0 && (
            <Alert
              severity="info"
              icon={<NotificationsActiveIcon />}
              sx={{ mb: 1.5, borderRadius: 2 }}
            >
              <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                {t('studio_chain_reminder', '本章（第 {n} 章）伏笔暗线协同推进提醒：').replace('{n}', String(chapterNo))}
              </Typography>
              {activeForeshadowings.map((af, i) => (
                <Box key={i} sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mt: 0.5 }}>
                  <Typography variant="body2" sx={{ fontSize: 13 }}>
                    • 【{af.stageName}】<strong>{af.chain.title}</strong>：{af.chain.description || '按大纲节奏推进此伏笔'}
                  </Typography>
                  <Button
                    size="small"
                    variant="text"
                    startIcon={<InputIcon fontSize="small" />}
                    onClick={() => insertTextToEditor(`【伏笔推进提醒：${af.chain.title}】（${af.stageName}阶段）\n${af.chain.description}`, af.chain.title)}
                    sx={{ fontSize: 11, py: 0 }}
                  >
                    {t('studio_ref_to_text', '引用到正文')}
                  </Button>
                </Box>
              ))}
            </Alert>
          )}

          {chapterLoadError && (
            <Alert severity="error" sx={{ mb: 1.5 }}>
              {t('studio_load_failed', '章节加载失败，已禁止保存以避免空白稿覆盖服务器正文：')}{chapterLoadError}
            </Alert>
          )}
          {/* 无工程时明确提示：避免用户对空编辑器/无法保存产生误解 */}
          {!currentProject && (
            <Alert severity="info" sx={{ mb: 1.5 }}>
              {t('studio_no_project_hint', '尚未选择作品。请先点右上角「+ 新建作品」建立小说工程；在未选择作品时输入的内容不会保存。')}
            </Alert>
          )}

          {/* Tiptap 正文编辑器主体。2026-11-23：没有可写工程时不再渲染编辑器——
              否则用户可输入但草稿 key 依赖 project，切页/刷新即静默丢失。 */}
          <Paper sx={{ flex: 1, minHeight: 480, p: 2, display: 'flex', flexDirection: 'column' }}>
            {currentProject ? (
              <ChapterEditor
                value={content}
                onChange={handleEditorChange}
                minHeight={420}
                placeholder={t('studio_editor_ph', '在此沉浸创作章节正文……随写随查左侧大纲设定，右侧智能副驾实时排雷并反哺精华资产。')}
                targetChars={3000}
                enablePoisonCheck={false}
                enableDeslopCheck={false}
              />
            ) : (
              <Box sx={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 1.5, color: 'text.secondary', minHeight: 420 }}>
                <InkEmptyState title={t('studio_no_work_yet', '还没有可写入的小说作品')} hint={t('studio_no_project_cta', '请先点右上角「+ 新建作品」建立工程；建立后即可在此写作、保存并质检。')} icon={<EditNoteIcon sx={{ fontSize: 36 }} />} />
              </Box>
            )}
          </Paper>
        </Box>

        {/* 右栏：智能副驾 Inspector & 五维精华反哺 (360px) */}
        {rightOpen && (
          <Paper
            square
            elevation={0}
            data-testid="studio-copilot-panel"
            sx={{
              width: { xs: '100%', md: 360 },
              minWidth: { xs: 0, md: 360 },
              minHeight: { xs: 480, md: 0 },
              flexShrink: 0,
              borderLeft: { xs: 0, md: 1 },
              borderTop: { xs: 1, md: 0 },
              borderColor: 'divider',
              display: 'flex',
              flexDirection: 'column',
              bgcolor: 'background.paper',
            }}
          >
            <Box sx={{ borderBottom: 1, borderColor: 'divider' }}>
              <Tabs
                value={rightTab}
                onChange={(_, v) => setRightTab(v)}
                variant="fullWidth"
                sx={{ minHeight: 40, '& .MuiTab-root': { minHeight: 40, py: 0.5, fontSize: 13 } }}
              >
                <Tab value="check" label={t('studio_subtab_check', '排雷与去AI')} />
                <Tab value="essence" label={t('studio_subtab_essence', '精华资产反哺')} />
                <Tab value="generate" label={t('studio_subtab_generate', '文风生成')} />
              </Tabs>
            </Box>

            <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 1.5 }}>
              {/* Tab 1: 排雷与去 AI 味 */}
              {rightTab === 'check' && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <Box sx={{ display: 'flex', gap: 1 }}>
                    <Button
                      fullWidth
                      size="small"
                      variant="contained"
                      color="error"
                      onClick={handleRunFullCheck}
                      disabled={poisonLoading || deslopLoading}
                    >
                      {poisonLoading || deslopLoading ? t('studio_diagnosing', '诊断中...') : t('studio_btn_full_check', '一键排雷与去AI味')}
                    </Button>
                    <Button
                      fullWidth
                      size="small"
                      variant="outlined"
                      color="info"
                      onClick={handleRunPlatformDiagnose}
                      disabled={diagLoading}
                    >
                      {diagLoading ? t('studio_diagnosing', '诊断中...') : t('studio_btn_signing_pred', '签约预测')}
                    </Button>
                  </Box>

                  {/* 签约诊断结果 */}
                  {diagResult && (
                    <Card variant="outlined" sx={{ p: 1.5, borderColor: 'info.main' }}>
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Typography variant="subtitle2" sx={{ fontWeight: 'bold', color: 'info.main' }}>
                          {t('studio_sign_grade', '签约评级:')} {diagResult.grade}
                        </Typography>
                        <Chip size="small" label={`签约概率: ${diagResult.signingProb}`} color="info" />
                      </Box>
                      <Typography variant="caption" sx={{ display: 'block', mt: 0.5 }}>
                        {t('studio_dialogue_ratio', '对白占比:')} {Number(diagResult.dialogueRatio).toFixed(1)}% | {t('studio_total_score', '综合评分:')} {diagResult.score}{t('studio_score_unit', '分')}
                      </Typography>
                      {diagResult.vetoRisks.length > 0 && (
                        <Box sx={{ mt: 1 }}>
                          <Typography variant="caption" color="error.main" sx={{ fontWeight: 'bold' }}>
                            ⚠️ 平台劝退风险:
                          </Typography>
                          {diagResult.vetoRisks.map((vr, i) => (
                            <Typography key={i} variant="caption" color="error" sx={{ display: 'block' }}>
                              • {vr}
                            </Typography>
                          ))}
                        </Box>
                      )}
                    </Card>
                  )}

                  {/* 10大毒点排查结果 */}
                  {poisonResult && (
                    <Card variant="outlined" sx={{ p: 1.5, borderColor: poisonResult.findings.length > 0 ? 'warning.main' : 'success.main' }}>
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                          {t('studio_poison_verdict', '毒点排查:')} {poisonResult.verdict}
                        </Typography>
                        <Chip
                          size="small"
                          label={`违规项: ${poisonResult.findings.length}`}
                          color={poisonResult.findings.length > 0 ? 'error' : 'success'}
                        />
                      </Box>
                      {poisonResult.findings.length === 0 ? (
                        <Typography variant="caption" color="success.main" sx={{ display: 'block', mt: 1 }}>
                          ✅ 未发现虐主、战力崩溃、反派无脑等 10 大核心毒点。
                        </Typography>
                      ) : (
                        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1, mt: 1 }}>
                          {poisonResult.findings.map((f, i) => (
                            <Box key={i} sx={{ p: 1, bgcolor: 'action.hover', borderRadius: 1 }}>
                              <Typography variant="caption" sx={{ fontWeight: 'bold', color: 'error.main' }}>
                                [{f.typeName}] {f.snippet}
                              </Typography>
                              <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                                💡 建议: {f.suggestion}
                              </Typography>
                            </Box>
                          ))}
                        </Box>
                      )}
                    </Card>
                  )}

                  {/* 去 AI 味结果。2026-11-23：后端 aiScore 是 0-100
                      （deslop_service 的 verdict 阈值 18/40/65），旧界面按 x/10
                      与 >2/>5 判定，30 分会显示“30/10”并标红。 */}
                  {deslopResult && (
                    <Card variant="outlined" sx={{ p: 1.5, borderColor: deslopResult.aiScore > 40 ? 'warning.main' : 'success.main' }}>
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                          AI 指纹: {deslopResult.verdictCn}
                        </Typography>
                        <Chip
                          size="small"
                          label={`AI评分: ${deslopResult.aiScore}/100`}
                          color={deslopResult.aiScore > 65 ? 'error' : deslopResult.aiScore > 40 ? 'warning' : deslopResult.aiScore > 18 ? 'info' : 'success'}
                        />
                      </Box>
                      {deslopResult.suggestions.length > 0 && (
                        <Box sx={{ mt: 1 }}>
                          <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 'bold' }}>
                            {t('studio_colloquial_advice', '口语化脱水建议:')}
                          </Typography>
                          {deslopResult.suggestions.slice(0, 4).map((sug, i) => (
                            <Typography key={i} variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                              • {sug}
                            </Typography>
                          ))}
                        </Box>
                      )}
                    </Card>
                  )}
                </Box>
              )}

              {/* Tab 2: 精华资产与伏笔暗线 */}
              {rightTab === 'essence' && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
                  <Tabs
                    value={essenceSubTab}
                    onChange={(_, v) => setEssenceSubTab(v)}
                    variant="fullWidth"
                    sx={{ minHeight: 32, '& .MuiTab-root': { minHeight: 32, py: 0.5, fontSize: 12 } }}
                  >
                    <Tab value="assets" label={`五维提炼卡 (${essenceAssets.length})`} />
                    <Tab value="chains" label={`伏笔暗线 (${chains.length})`} />
                  </Tabs>

                  {essenceSubTab === 'assets' ? (
                    <>
                      <TextField
                        select
                        size="small"
                        fullWidth
                        label={t('studio_asset_kind', '资产类别')}
                        value={essenceCategory}
                        onChange={(e) => setEssenceCategory(e.target.value)}
                      >
                        <MenuItem value="all">{t('essence_cat_all', '全部精华资产')}</MenuItem>
                        <MenuItem value="outline">{t('essence_cat_outline', '骨架大纲')}</MenuItem>
                        <MenuItem value="hook">{t('essence_cat_hook', '开篇钩子')}</MenuItem>
                        <MenuItem value="character">{t('essence_cat_character', '人设反差')}</MenuItem>
                        <MenuItem value="trope">{t('essence_cat_trope', '爆款桥段')}</MenuItem>
                        <MenuItem value="style">{t('essence_cat_style', '反AI口语')}</MenuItem>
                      </TextField>

                      {essenceAssets.length === 0 ? (
                        <Typography variant="body2" color="text.secondary" sx={{ textAlign: 'center', py: 3 }}>
                          {t('studio_no_essence', '暂无提炼资产。请先在「小说精华数据库」或「灵感工坊」中提炼沉淀。')}
                        </Typography>
                      ) : (
                        essenceAssets.map((asset) => (
                          <Card key={asset.id} variant="outlined" sx={{ p: 1.5 }}>
                            <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                              <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                                {asset.title}
                              </Typography>
                              <Chip size="small" label={asset.category} variant="outlined" sx={{ height: 20 }} />
                            </Box>
                            <Typography
                              variant="caption"
                              color="text.secondary"
                              sx={{
                                display: '-webkit-box',
                                WebkitLineClamp: 3,
                                WebkitBoxOrient: 'vertical',
                                overflow: 'hidden',
                                my: 0.5,
                              }}
                            >
                              {asset.content}
                            </Typography>
                            <Box sx={{ display: 'flex', gap: 1, mt: 1 }}>
                              <Button
                                size="small"
                                variant="contained"
                                startIcon={<InputIcon />}
                                sx={{ fontSize: 11 }}
                                onClick={() => insertTextToEditor(asset.content, asset.title)}
                              >
                                {t('studio_insert_to_text', '插入正文')}
                              </Button>
                              <Button
                                size="small"
                                variant="outlined"
                                startIcon={<ContentCopyIcon />}
                                sx={{ fontSize: 11 }}
                                onClick={() => {
                                  navigator.clipboard.writeText(asset.content)
                                  setToast(`已复制: ${asset.title}`)
                                }}
                              >
                                {t('studio_copy', '复制')}
                              </Button>
                            </Box>
                          </Card>
                        ))
                      )}
                    </>
                  ) : (
                    <>
                      <TextField
                        select
                        size="small"
                        fullWidth
                        label={t('studio_chain_owner_label', '伏笔归属（精华库书籍）')}
                        value={chainBookId}
                        onChange={(e) => setChainBookId(e.target.value)}
                        helperText={essenceBookOptions.length === 0
                          ? t('studio_chain_book_empty', '精华库还没有书籍档案，请先在「精华工坊」建立档案')
                          : t('studio_chain_owner_hint', '切换书籍查看对应的伏笔暗线')}
                      >
                        {essenceBookOptions.map((b) => (
                          <MenuItem key={b.bookId} value={b.bookId}>{b.title || b.bookId}</MenuItem>
                        ))}
                      </TextField>
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 'bold' }}>
                          {t('studio_chain_graph', '草蛇灰线推进图谱')}
                        </Typography>
                        <Button
                          size="small"
                          variant="outlined"
                          startIcon={<AddIcon />}
                          onClick={() => {
                            setNewChainPlant(chapterNo)
                            setNewChainReveal(Math.max(chapterNo + 3, 5))
                            setNewChainClimax(Math.max(chapterNo + 8, 10))
                            openNewChainDialog()
                          }}
                          sx={{ fontSize: 11, py: 0.2 }}
                        >
                          {t('studio_chain_new', '记录新暗线')}
                        </Button>
                      </Box>

                      {chains.length === 0 ? (
                        <Typography variant="body2" color="text.secondary" sx={{ textAlign: 'center', py: 3 }}>
                          {t('studio_chain_empty', '当前作品尚无伏笔暗线。点击右上角即可添加第一条草蛇灰线！')}
                        </Typography>
                      ) : (
                        chains.map((chain) => {
                          const isCurPlant = chain.plantChapter === chapterNo
                          const isCurReveal = chain.revealChapter === chapterNo
                          const isCurClimax = chain.climaxChapter === chapterNo
                          const isCurActive = isCurPlant || isCurReveal || isCurClimax
                          return (
                            <Card
                              key={chain.id}
                              variant="outlined"
                              sx={{
                                p: 1.5,
                                borderColor: isCurActive ? 'primary.main' : 'divider',
                                bgcolor: isCurActive ? 'action.hover' : 'inherit',
                              }}
                            >
                              <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                                <Typography variant="subtitle2" sx={{ fontWeight: 'bold' }}>
                                  {chain.title}
                                </Typography>
                                <Chip
                                  size="small"
                                  label={
                                    chain.category === 'identity'
                                      ? '身份谜题'
                                      : chain.category === 'power'
                                      ? '力量伏笔'
                                      : chain.category === 'fate'
                                      ? '恩怨宿命'
                                      : chain.category === 'truth'
                                      ? '世界真相'
                                      : '草蛇灰线'
                                  }
                                  sx={{ height: 20, fontSize: 10 }}
                                />
                              </Box>

                              {isCurActive && (
                                <Chip
                                  size="small"
                                  color="primary"
                                  label={`🔔 当前第${chapterNo}章关键推进点（${isCurPlant ? '埋设' : isCurReveal ? '显露' : '高潮回收'}）`}
                                  sx={{ height: 20, fontSize: 10, mt: 0.5 }}
                                />
                              )}

                              <Box sx={{ my: 1 }}>
                                <Box sx={{ display: 'flex', justifyContent: 'space-between', mb: 0.3 }}>
                                  <Typography variant="caption" sx={{ fontSize: 11, color: isCurPlant ? 'primary.main' : 'text.secondary' }}>
                                    {t('studio_chain_plant', '埋设: 第 {n} 章').replace('{n}', String(chain.plantChapter))}
                                  </Typography>
                                  <Typography variant="caption" sx={{ fontSize: 11, color: isCurReveal ? 'primary.main' : 'text.secondary' }}>
                                    {t('studio_chain_reveal', '显露: 第 {n} 章').replace('{n}', String(chain.revealChapter))}
                                  </Typography>
                                  <Typography variant="caption" sx={{ fontSize: 11, color: isCurClimax ? 'error.main' : 'text.secondary' }}>
                                    {t('studio_chain_climax', '回收: 第 {n} 章').replace('{n}', String(chain.climaxChapter))}
                                  </Typography>
                                </Box>
                                <LinearProgress
                                  variant="determinate"
                                  value={
                                    chapterNo <= chain.plantChapter
                                      ? 15
                                      : chapterNo >= chain.climaxChapter
                                      ? 100
                                      : Math.round(
                                          ((chapterNo - chain.plantChapter) /
                                            Math.max(1, chain.climaxChapter - chain.plantChapter)) *
                                            100
                                        )
                                  }
                                  sx={{ height: 5, borderRadius: 3 }}
                                />
                              </Box>

                              {chain.description && (
                                <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
                                  {chain.description}
                                </Typography>
                              )}

                              <Box sx={{ display: 'flex', gap: 1 }}>
                                <Button
                                  size="small"
                                  variant="contained"
                                  startIcon={<InputIcon />}
                                  sx={{ fontSize: 11 }}
                                  onClick={() =>
                                    insertTextToEditor(
                                      `【伏笔暗线协同：${chain.title}】\n设计轨迹：第${chain.plantChapter}章埋设 → 第${chain.revealChapter}章显露 → 第${chain.climaxChapter}章高潮回收\n设定详情：${chain.description}`,
                                      chain.title
                                    )
                                  }
                                >
                                  {t('studio_ref_chain', '引用暗线到正文')}
                                </Button>
                                <Button
                                  size="small"
                                  variant="outlined"
                                  startIcon={<ContentCopyIcon />}
                                  sx={{ fontSize: 11 }}
                                  onClick={() => {
                                    navigator.clipboard.writeText(chain.description || chain.title)
                                    setToast(`已复制伏笔暗线: ${chain.title}`)
                                  }}
                                >
                                  {t('studio_copy', '复制')}
                                </Button>
                              </Box>
                            </Card>
                          )
                        })
                      )}
                    </>
                  )}
                </Box>
              )}

              {/* Tab 3: 文风与 AI 生成 */}
              {rightTab === 'generate' && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
                  <Typography variant="body2" color="text.secondary">
                    {t('studio_inject_hint', '从拆书模型中注入 voice 与题材规范，快速给当前章节注入叙事声线：')}
                  </Typography>
                  <TextField
                    select
                    size="small"
                    fullWidth
                    label={t('gen_voice_label', '声线卡（必选）')}
                    value={sel.voice}
                    onChange={(e) => sel.setVoice(e.target.value)}
                  >
                    {sel.byKind('voice').map((a) => (
                      <MenuItem key={a.id} value={a.id}>
                        {a.name}
                      </MenuItem>
                    ))}
                  </TextField>
                  <TextField
                    select
                    size="small"
                    fullWidth
                    label={t('gen_genre_pack_label', '题材包（可选）')}
                    value={sel.genrePack}
                    onChange={(e) => sel.setGenrePack(e.target.value)}
                  >
                    <MenuItem value="">{t('gen_none_option', '无')}</MenuItem>
                    {sortGenrePacks(sel.byKind('genre_pack'), sel.voiceGenre).map((a) => (
                      <MenuItem key={a.id} value={a.id}>
                        {a.name}
                        {sel.voiceGenre && a.genre === sel.voiceGenre
                          ? t('gen_same_genre_tag', '（同题材）')
                          : ''}
                      </MenuItem>
                    ))}
                  </TextField>
                  <Button
                    variant="contained"
                    disabled={copyingPrompt || (!sel.voice && !sel.genrePack && !sel.proseCard)}
                    startIcon={<ContentCopyIcon fontSize="small" />}
                    onClick={async () => {
                      setCopyingPrompt(true)
                      try {
                        const r = await writingApi.inject({
                          voice: sel.voice || '',
                          genre_pack: sel.genrePack || undefined,
                          prose_card: sel.proseCard || undefined,
                          craft: sel.craft || undefined,
                          distilled: sel.distilled || undefined,
                          project: currentProject || undefined,
                          chapter_no: chapterNo,
                          task_outline: chapterTitle,
                        })
                        await navigator.clipboard.writeText(r.prompt)
                        setToast(`已复制第 ${chapterNo} 章完整写作 Prompt（${r.prompt.length} 字），可直接发给任意对话 AI`)
                      } catch (e) {
                        setError(friendlyError(e))
                      } finally {
                        setCopyingPrompt(false)
                      }
                    }}
                  >
                    {copyingPrompt ? '组装中…' : '一键复制本章完整 Prompt（离线/外部 AI）'}
                  </Button>
                  {savedChapters.length > 0 && (
                    <Box sx={{ mt: 1 }}>
                      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
                        {t('studio_saved_chapters', '已入库章节（点击快速切换回显）：')}
                      </Typography>
                      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
                        {savedChapters.map((sc) => (
                          <Chip
                            key={sc.chapterNo}
                            size="small"
                            color={sc.chapterNo === chapterNo ? 'primary' : 'default'}
                            variant={sc.chapterNo === chapterNo ? 'filled' : 'outlined'}
                            label={`第${sc.chapterNo}章 (${sc.wordCount}字)`}
                            onClick={() => {
                              setChapterNo(sc.chapterNo)
                              setChapterTitle(sc.title || `第${sc.chapterNo}章`)
                            }}
                            onDelete={() => { void handleDeleteChapter(sc.chapterNo) }}
                            deleteIcon={<DeleteIcon fontSize="small" />}
                          />
                        ))}
                      </Box>
                    </Box>
                  )}
                  <Button variant="outlined" onClick={onSwitchPipeline} startIcon={<TuneIcon />}>
                    {t('studio_goto_generator', '前往工坊高级生成器')}
                  </Button>
                </Box>
              )}
            </Box>
          </Paper>
        )}
      </Box>

      {/* 企划定位对话框 */}
      <Dialog open={openMetaDialog} onClose={() => setOpenMetaDialog(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('studio_meta_dialog_title', '作品企划与多平台定位')}</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <TextField
            select
            fullWidth
            size="small"
            label={t('studio_meta_platform_label', '目标签约平台')}
            value={metaPlatform}
            onChange={(e) => setMetaPlatform(e.target.value)}
          >
            <MenuItem value="fanqie">{t('platform_fanqie_desc', '番茄小说 (30秒黄金钩/每章留扣/防虐主)')}</MenuItem>
            <MenuItem value="qidian">{t('platform_qidian_desc', '起点中文网 (大纵深世界观/严密升级/反圣母)')}</MenuItem>
            <MenuItem value="jinjiang">{t('platform_jinjiang_desc', '晋江文学城 (人设细腻反差/推拉克制/微表情)')}</MenuItem>
            <MenuItem value="qimao">{t('platform_qimao_desc', '七猫中文网 (开局强冲突受辱/底牌强反制)')}</MenuItem>
            <MenuItem value="zhihu">{t('platform_zhihu_desc', '知乎盐选 (第一人称高反转/三幕式快节奏)')}</MenuItem>
            <MenuItem value="general">{t('platform_general_desc', '通用网文平台')}</MenuItem>
          </TextField>

          <TextField
            fullWidth
            size="small"
            label={t('studio_meta_genre_label', '小说题材')}
            value={metaGenre}
            onChange={(e) => setMetaGenre(e.target.value)}
            placeholder={t('studio_meta_genre_ph', '例如：xianxia / dushi / xuanhuan')}
          />

          <TextField
            type="number"
            fullWidth
            size="small"
            label={t('studio_meta_target_words_label', '全书目标字数')}
            value={metaTargetWords}
            onChange={(e) => setMetaTargetWords(Number(e.target.value))}
          />

          <TextField
            fullWidth
            multiline
            rows={3}
            size="small"
            label={t('studio_meta_summary_label', '作品一句话卖点与核心主线')}
            value={metaSummary}
            onChange={(e) => setMetaSummary(e.target.value)}
            placeholder={t('studio_meta_summary_ph', '说明主角核心爽点、金手指与主线目标')}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenMetaDialog(false)}>{t('action_cancel', '取消')}</Button>
          <Button variant="contained" onClick={handleSaveMeta} disabled={savingMeta || !currentProject}>
            {t('studio_meta_save_btn', '保存企划')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 新建作品对话框 */}
      <Dialog open={openNewProj} onClose={() => setOpenNewProj(false)}>
        <DialogTitle>{t('studio_new_proj_title', '新建小说作品')}</DialogTitle>
        <DialogContent sx={{ pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <TextField
            autoFocus
            fullWidth
            size="small"
            label={t('studio_new_proj_name_label', '小说作品名称')}
            placeholder={t('studio_new_proj_name_ph', '例如：万界仙途')}
            value={newProjName}
            onChange={(e) => setNewProjName(e.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenNewProj(false)}>{t('action_cancel', '取消')}</Button>
          <Button variant="contained" onClick={handleCreateProject} disabled={creatingStudioProj || !newProjName.trim()}>
            {creatingStudioProj ? t('action_creating', '创建中…') : t('action_create', '创建')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 重命名作品对话框（2026-12-01） */}
      <Dialog open={openRenameProj} onClose={() => setOpenRenameProj(false)}>
        <DialogTitle>{t('studio_rename_proj_title', '重命名作品')}</DialogTitle>
        <DialogContent sx={{ pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
            {t('studio_rename_proj_hint',
              '目录名、章节与大纲/人物/便签/统计都会一起改；改完后项目会以新名字出现。')}
          </Typography>
          <TextField
            autoFocus
            fullWidth
            size="small"
            label={t('studio_rename_proj_label', '新的作品名称')}
            value={renameProjValue}
            onChange={(e) => setRenameProjValue(e.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenRenameProj(false)}>{t('action_cancel', '取消')}</Button>
          <Button
            variant="contained"
            onClick={() => { void handleRenameProject() }}
            disabled={renamingProj || !renameProjValue.trim() || renameProjValue.trim() === currentProject}
          >
            {renamingProj ? t('action_renaming', '重命名中…') : t('action_rename', '重命名')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 全书导出对话框 */}
      <Dialog open={openExportDialog} onClose={() => setOpenExportDialog(false)} maxWidth="xs" fullWidth>
        <DialogTitle>{t('studio_export_dialog_title', '全书一键导出与排版生成')}</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <Typography variant="body2" color="text.secondary">
            {t('studio_export_summary', '当前工程《{project}》已写 {chapters} 章，共 {words} 字。', {
              project: currentProjectDisplayName,
              chapters: stats?.totalChapters || 0,
              words: (stats?.totalWords || 0).toLocaleString(),
            })}
          </Typography>
          <TextField
            select
            fullWidth
            size="small"
            label={t('studio_export_format_label', '导出排版格式')}
            value={exportFormat}
            onChange={(e) => setExportFormat(e.target.value as 'docx' | 'epub' | 'shunn' | 'md' | 'txt')}
          >
            <MenuItem value="docx">{t('studio_export_format_docx', '📘 Word 文档 (.docx) — 官方标准排版稿（带标题封面）')}</MenuItem>
            <MenuItem value="epub">{t('studio_export_format_epub', '📱 标准电子书 (.epub) — EPUB 3.0 出版容器（Kindle / Apple Books）')}</MenuItem>
            <MenuItem value="shunn">{t('studio_export_format_shunn', '📑 国际投稿文稿 (.txt) — William Shunn 标准文稿格式（带字数估算）')}</MenuItem>
            <MenuItem value="md">{t('studio_export_format_md', '📝 Markdown 结构稿 (.md) — 适合 Obsidian/知识库')}</MenuItem>
            <MenuItem value="txt">{t('studio_export_format_txt', '📄 纯文本 (.txt) — 干净无格式，直接复制粘贴')}</MenuItem>
          </TextField>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenExportDialog(false)}>{t('action_cancel', '取消')}</Button>
          <Button
            variant="contained"
            color="primary"
            startIcon={<FileDownloadIcon />}
            onClick={() => handleExportProject(exportFormat)}
            disabled={exporting}
          >
            {exporting ? t('studio_exporting', '导出中...') : t('studio_export_download_btn', '立即下载')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 新建章节大纲对话框 */}
      <Dialog open={openNewOutline} onClose={() => setOpenNewOutline(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('studio_new_outline_title', '规划新章节大纲')}</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <TextField
            autoFocus
            fullWidth
            size="small"
            label={t('studio_outline_title_label', '章节标题')}
            placeholder={t('studio_outline_title_ph', '例如：第2章 惊变')}
            value={newOutlineTitle}
            onChange={(e) => setNewOutlineTitle(e.target.value)}
          />
          <TextField
            fullWidth
            multiline
            rows={3}
            size="small"
            label={t('studio_outline_summary_label', '本章剧情细纲与冲突目标')}
            placeholder={t('studio_outline_summary_ph', '说明本章主要发生什么事件、制造什么悬念或爽点')}
            value={newOutlineSummary}
            onChange={(e) => setNewOutlineSummary(e.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenNewOutline(false)}>{t('action_cancel', '取消')}</Button>
          <Button variant="contained" onClick={handleCreateOutline} disabled={creatingOutline || !newOutlineTitle.trim() || !currentProject}>
            {t('studio_outline_save_btn', '保存大纲')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 新建人物卡对话框 */}
      <Dialog open={openNewChar} onClose={() => setOpenNewChar(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('studio_new_char_title', '新建核心人物设定卡')}</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <TextField
            autoFocus
            fullWidth
            size="small"
            label={t('studio_char_name_label', '人物姓名')}
            placeholder={t('studio_char_name_ph', '例如：白灵儿')}
            value={newCharName}
            onChange={(e) => setNewCharName(e.target.value)}
          />
          <TextField
            select
            fullWidth
            size="small"
            label={t('studio_char_role_label', '角色定位')}
            value={newCharRole}
            onChange={(e) => setNewCharRole(e.target.value)}
          >
            <MenuItem value="主角">{t('studio_char_role_protagonist', '主角 (主角光环/核心行动驱动)')}</MenuItem>
            <MenuItem value="女主角">{t('studio_char_role_heroine', '女主角 (羁绊/情感推拉)')}</MenuItem>
            <MenuItem value="反派">{t('studio_char_role_villain', '反派 (压迫感/利益冲突)')}</MenuItem>
            <MenuItem value="宿敌">{t('studio_char_role_rival', '宿敌 (镜像对照/势均力敌)')}</MenuItem>
            <MenuItem value="导师">{t('studio_char_role_mentor', '导师 (传道/暗藏秘密)')}</MenuItem>
            <MenuItem value="配角">{t('studio_char_role_supporting', '配角 (插科打诨/辅助推进)')}</MenuItem>
          </TextField>
          <TextField
            fullWidth
            multiline
            rows={3}
            size="small"
            label={t('studio_char_desc_label', '人设反差与核心特质')}
            placeholder={t('studio_char_desc_ph', '例如：表面清冷孤傲，实则内藏反差护短；具有关键血脉')}
            value={newCharDesc}
            onChange={(e) => setNewCharDesc(e.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenNewChar(false)}>{t('action_cancel', '取消')}</Button>
          <Button variant="contained" onClick={handleCreateCharacter} disabled={creatingChar || !newCharName.trim() || !currentProject}>
            {t('studio_char_save_btn', '保存人物')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 新建灵感便签对话框 */}
      <Dialog open={openNewNote} onClose={() => setOpenNewNote(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('studio_new_note_title', '随手记下灵感便签')}</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <TextField
            autoFocus
            fullWidth
            size="small"
            label={t('studio_note_title_label', '便签标题')}
            placeholder={t('studio_note_title_ph', '例如：万剑归宗的视觉描写')}
            value={newNoteTitle}
            onChange={(e) => setNewNoteTitle(e.target.value)}
          />
          <TextField
            fullWidth
            multiline
            rows={3}
            size="small"
            label={t('studio_note_content_label', '灵感详情')}
            placeholder={t('studio_note_content_ph', '例如：剑气如雨倒卷长空，带出金石裂帛之音')}
            value={newNoteContent}
            onChange={(e) => setNewNoteContent(e.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenNewNote(false)}>{t('action_cancel', '取消')}</Button>
          <Button variant="contained" onClick={handleCreateNote} disabled={creatingNote || !newNoteTitle.trim() || !currentProject}>
            {t('studio_note_save_btn', '保存便签')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* 新建伏笔暗线对话框 */}
      <Dialog open={openNewChain} onClose={() => setOpenNewChain(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('studio_new_chain_title', '记录全书草蛇灰线（伏笔暗线）')}</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <StudioDialogError message={error} onClose={() => setError('')} />
          <TextField
            select
            fullWidth
            size="small"
            required
            label={t('studio_chain_book_label', '所属书籍（精华库）')}
            value={chainBookId}
            onChange={(e) => setChainBookId(e.target.value)}
            helperText={essenceBookOptions.length === 0
              ? t('studio_chain_book_empty',
                  '精华库还没有书籍档案，请先在「精华工坊」为已拆解的书建立档案')
              : t('studio_chain_book_hint', '伏笔暗线按书归档，用于与已拆解作品对照')}
          >
            {essenceBookOptions.map((b) => (
              <MenuItem key={b.bookId} value={b.bookId}>{b.title || b.bookId}</MenuItem>
            ))}
          </TextField>
          <TextField
            autoFocus
            fullWidth
            size="small"
            label={t('studio_chain_title_label', '伏笔线索名称')}
            placeholder={t('studio_chain_title_ph', '例如：林凡胸前神秘石珠的来历')}
            value={newChainTitle}
            onChange={(e) => setNewChainTitle(e.target.value)}
          />
          <TextField
            select
            fullWidth
            size="small"
            label={t('studio_chain_type_label', '伏笔类型')}
            value={newChainCategory}
            onChange={(e) => setNewChainCategory(e.target.value)}
          >
            <MenuItem value="identity">{t('studio_chain_type_identity', '身份谜题 (主角或大反派隐匿身世)')}</MenuItem>
            <MenuItem value="power">{t('studio_chain_type_power', '力量伏笔 (神功残卷/异宝异动/底牌法则)')}</MenuItem>
            <MenuItem value="fate">{t('studio_chain_type_fate', '恩怨宿命 (宗门灭顶旧案/复仇契机)')}</MenuItem>
            <MenuItem value="truth">{t('studio_chain_type_truth', '世界真相 (天地禁制/天道伪善/世界黑幕)')}</MenuItem>
            <MenuItem value="emotion">{t('studio_chain_type_emotion', '情感暗涌 (红颜身份/背叛契机)')}</MenuItem>
          </TextField>
          <Box sx={{ display: 'flex', gap: 1.5 }}>
            <TextField
              type="number"
              fullWidth
              size="small"
              label={t('studio_chain_plant_label', '埋设章号 (Plant)')}
              value={newChainPlant}
              onChange={(e) => setNewChainPlant(Math.max(1, Number(e.target.value)))}
            />
            <TextField
              type="number"
              fullWidth
              size="small"
              label={t('studio_chain_reveal_label', '显露章号 (Reveal)')}
              value={newChainReveal}
              onChange={(e) => setNewChainReveal(Math.max(1, Number(e.target.value)))}
            />
            <TextField
              type="number"
              fullWidth
              size="small"
              label={t('studio_chain_climax_label', '回收章号 (Climax)')}
              value={newChainClimax}
              onChange={(e) => setNewChainClimax(Math.max(1, Number(e.target.value)))}
            />
          </Box>
          <TextField
            fullWidth
            multiline
            rows={3}
            size="small"
            label={t('studio_chain_desc_label', '暗线闭环规划与关键意象')}
            placeholder={t('studio_chain_desc_ph', '说明在埋设时给读者留下的微弱疑点，以及高潮时如何反转引爆')}
            value={newChainDesc}
            onChange={(e) => setNewChainDesc(e.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenNewChain(false)}>{t('action_cancel', '取消')}</Button>
          <Button variant="contained" onClick={handleCreateChain} disabled={creatingChain || !newChainTitle.trim()}>
            {t('studio_chain_start_btn', '启动暗线追踪')}
          </Button>
        </DialogActions>
      </Dialog>

      <Snackbar open={Boolean(toast)} autoHideDuration={3000} onClose={() => setToast('')} message={toast} />
    </Box>
  )
}












