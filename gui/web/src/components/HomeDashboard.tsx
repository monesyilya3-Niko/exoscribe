// 首页仪表盘（M0）：「墨」设计系统 v2 重制版。
// 纸墨质感 + 衬线标题 + 交错入场动画 + 悬浮卡片。
import { useState, useEffect, useMemo } from 'react'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import IconButton from '@mui/material/IconButton'
import Tooltip from '@mui/material/Tooltip'
import HelpOutlineIcon from '@mui/icons-material/HelpOutline'
import Grid from '@mui/material/Grid'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Typography from '@mui/material/Typography'
import Chip from '@mui/material/Chip'
import CircularProgress from '@mui/material/CircularProgress'
import Alert from '@mui/material/Alert'
import Divider from '@mui/material/Divider'
import MenuBookIcon from '@mui/icons-material/MenuBook'
import StyleIcon from '@mui/icons-material/Style'
import ArticleIcon from '@mui/icons-material/Article'
import FolderIcon from '@mui/icons-material/Folder'
import ArrowForwardIcon from '@mui/icons-material/ArrowForward'
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesome'
import AsyncBoundary from './common/AsyncBoundary'
import JourneyStepper from './JourneyStepper'
import { replayOnboarding } from './OnboardingWizard'
import { useApp } from '../state/AppContext'
import { lazy, Suspense } from 'react'
const PieChart = lazy(() => import('./charts/PieChart'))
import type { WorkbenchKey } from '../layout/WorkbenchNav'
import { friendlyError } from '../api/client'
import { kindLabel } from '../assetKindLabels'
import { ink, cardHover, stagger } from '../ink'
import { useThemeMode } from '../state/ThemeModeContext'
import { useI18n } from '../state/I18nContext'

const CAMEL_TO_SNAKE: Record<string, string> = {
  voice: 'voice',
  structure: 'structure',
  commercial: 'commercial',
  craft: 'craft',
  genrePack: 'genre_pack',
  genre_pack: 'genre_pack',
  proseCard: 'prose_card',
  prose_card: 'prose_card',
  distilled: 'distilled',
  proseCardIndex: 'prose_card_index',
  prose_card_index: 'prose_card_index',
  trope: 'trope',
  report: 'report',
  book: 'book',
}

function getKindLabel(kind: string, t: (k: string, fb?: string) => string): string {
  const snake = CAMEL_TO_SNAKE[kind] ?? kind
  const key = `asset_kind_${snake}`
  const fb = kindLabel(kind)
  return t(key, fb)
}

export default function HomeDashboard() {
  const { overview, refreshOverview, setWorkbench, openHelp } = useApp()
  const { t, locale } = useI18n()
  const [loadError, setLoadError] = useState<unknown>(null)
  const { isDark } = useThemeMode()

  useEffect(() => {
    refreshOverview()
      .then(() => setLoadError(null))
      .catch((e) => setLoadError(friendlyError(e)))
  }, [refreshOverview])

  const pieData = useMemo(() => {
    if (!overview) return []
    return Object.entries(overview.assetsByKind)
      .filter(([k, v]) => v > 0 && k !== 'report' && k !== 'book')
      .map(([k, v]) => ({ name: getKindLabel(k, t), value: v }))
  }, [overview, t])

  // 2026-11-27：内置资产数量改由后端按 <ROOT>/assets 实际计数（builtinAssets）。
  // 此前这里是写死的 `const builtInAssets = 138`（注释还写着「随 release 更新」），
  // 每加一个内置题材包就得记得改这个数字，漏了就长期显示错的量。
  // 后端没给（发布包没带资产）时就不显示该副标题，而不是显示一个可能过期的数。
  const builtInAssets = overview?.builtinAssets ?? 0
  // 源文件已丢失的书数量（后端按 source_path 实际存在性统计）
  const missingSourceBooks = overview?.booksSourceMissing ?? 0
  const kpis = overview ? [
    { label: t('home_kpi_books'), value: overview.totalBooks, sub: overview.totalImportedBooks != null ? `${overview.totalImportedBooks} ${t('home_kpi_books_imported', '已导入')}` : undefined, icon: <MenuBookIcon sx={{ fontSize: 28 }} />, accent: ink.cinnabar },
    { label: t('home_kpi_genre_packs'), value: overview.totalGenrePacks, icon: <StyleIcon sx={{ fontSize: 28 }} />, accent: ink.gold },
    { label: t('home_kpi_reports'), value: overview.totalReports, icon: <ArticleIcon sx={{ fontSize: 28 }} />, accent: ink.teal },
    { label: t('home_kpi_assets'), value: overview.totalAssets, sub: builtInAssets > 0 ? t('home_kpi_assets_sub', '含内置精选 {n} 项', { n: builtInAssets }) : undefined, icon: <FolderIcon sx={{ fontSize: 28 }} />, accent: '#3A7CA5' },
  ] : []

  const retry = () => {
    setLoadError('')
    refreshOverview().catch((e) => setLoadError(e))
  }

  const accentSoft = (c: string) => `${c}14`

  return (
    <Box sx={{ p: { xs: 2, md: 4 }, height: '100%', overflow: 'auto', maxWidth: 1200, mx: 'auto' }}>
      <AsyncBoundary
        loading={!overview && !loadError}
        error={loadError}
        onRetry={retry}
        empty={!!overview && overview.totalAssets === 0 && overview.totalBooks === 0}
        emptyTitle={t('home_empty_title')}
        emptyHint={t('home_empty_hint')}
        emptyCta={{ label: t('home_empty_cta'), onClick: () => setWorkbench('analysis' as WorkbenchKey) }}
        minHeight={420}
      >
      {overview && (
      <>
      {/* 2026-11-25 实测缺陷：已有数据时刷新失败，旧实现静默保留旧数据，
          用户完全不知道看到的是过期数字。这里补一条非阻断提示。 */}
      {loadError && (
        <Alert severity="warning" sx={{ mb: 2 }} onClose={() => setLoadError(null)}
          action={
            <Button size="small" color="inherit" onClick={retry}>
              {t('home_refresh_retry', '重试')}
            </Button>
          }>
          {t('home_stale_warning', '数据刷新失败，下面显示的是上次成功加载的数据：')}
          {' '}{typeof loadError === 'string' ? loadError : (loadError as Error)?.message ?? ''}
        </Alert>
      )}
      {/* —— 页眉：书卷气标题 —— */}
      <Box sx={{ mb: 3, ...stagger(0) }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, mb: 1 }}>
          <Box sx={{
            width: 40, height: 40, borderRadius: 3,
            background: ink.primary,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            boxShadow: '0 4px 12px rgba(16,16,20,0.18)',
          }}>
            <AutoAwesomeIcon sx={{ color: '#fff', fontSize: 22 }} />
          </Box>
          <Box>
            <Typography variant="h5" sx={{ fontWeight: 700, letterSpacing: '0.05em' }}>
              {t('home_brand_title')}
            </Typography>
            <Typography variant="caption" color="text.secondary" sx={{ letterSpacing: '0.2em' }}>
              {t('home_brand_subtitle')}
            </Typography>
          </Box>
          <Box sx={{ flex: 1 }} />
          <Tooltip title={t('home_help_tooltip')}>
            <IconButton size="small" onClick={() => openHelp('start', null)} aria-label={t('home_help_aria')}>
              <HelpOutlineIcon fontSize="small" />
            </IconButton>
          </Tooltip>
          <Chip
            label={
              !overview.modelConfigured
                ? t('home_model_not_configured')
                : overview.modelReady === false
                  ? t('home_model_missing_key', '模型待填密钥')
                  : t('home_model_configured')
            }
            color={overview.modelConfigured && overview.modelReady !== false ? 'success' : 'warning'}
            size="small"
            onClick={() => {
              try {
                sessionStorage.setItem('novellab.pendingSystemTab', '2')
                window.dispatchEvent(new CustomEvent('novellab:system-tab', { detail: { tab: 2 } }))
              } catch { /* ignore */ }
              setWorkbench('system')
            }}
            sx={{ fontWeight: 600, cursor: 'pointer' }}
          />
        </Box>
        <Divider sx={{ mt: 2 }} />
      </Box>

      {(!overview.modelConfigured || overview.modelReady === false) && (
        <Alert
          severity="warning"
          sx={{ mb: 3, borderRadius: 3, alignItems: 'center' }}
          action={
            <Button
              color="inherit"
              size="small"
              onClick={() => {
                try {
                  sessionStorage.setItem('novellab.pendingSystemTab', '2')
                  window.dispatchEvent(new CustomEvent('novellab:system-tab', { detail: { tab: 2 } }))
                } catch { /* ignore */ }
                setWorkbench('system')
              }}
            >
              {t('home_goto_models_btn', '管理模型密钥')}
            </Button>
          }
        >
          {t('home_model_alert')}
        </Alert>
      )}

      {/* —— 使用旅程进度条（WS-A4）：model → analyze → write+qc，置于 alert 之下、KPI 之上 —— */}
      <JourneyStepper
        overview={overview}
        onNavigate={(k) => {
          if (k === 'system') {
            try {
              sessionStorage.setItem('novellab.pendingSystemTab', '2')
              window.dispatchEvent(new CustomEvent('novellab:system-tab', { detail: { tab: 2 } }))
            } catch { /* ignore */ }
          }
          setWorkbench(k as WorkbenchKey)
        }}
      />

      {/* —— 新手空库引导：已导入 0 本时强引导去分析，而非让用户对着 138 项内置资产发呆 —— */}
      {overview && (overview.totalImportedBooks ?? overview.totalBooks) === 0 && (
        <Alert severity="info" sx={{ mb: 2.5, borderRadius: 2 }} action={<Button size="small" variant="contained" onClick={() => setWorkbench('analysis' as WorkbenchKey)}>{t('home_empty_cta')}</Button>}>
          {builtInAssets > 0
            ? t('home_new_user_hint',
                '还没有你的作品——内置精选 {n} 项是示例，先去“分析拆书”导入一本 .txt/.md，跑完就能看到自己的资产与报告。',
                { n: builtInAssets })
            : t('home_new_user_hint_plain',
                '还没有你的作品——先去“分析拆书”导入一本 .txt/.md，跑完就能看到自己的资产与报告。')}
        </Alert>
      )}
      {/* —— 源文件丢失提示：库里躺着打不开的书，给一个清理入口 —— */}
      {missingSourceBooks > 0 && (
        <Alert
          severity="warning"
          sx={{ mb: 2.5, borderRadius: 2 }}
          action={(
            <Button size="small" variant="outlined" onClick={() => setWorkbench('admin' as WorkbenchKey)}>
              {t('home_missing_source_cta', '去管理后台清理')}
            </Button>
          )}
        >
          {t('home_missing_source_hint',
            '有 {n} 本书的源文件已丢失，现在打不开也没法重新分析。它们仍占着书库位置——可在管理后台逐本删除。',
            { n: missingSourceBooks })}
        </Alert>
      )}
      {/* —— KPI 卡片 —— */}
      <Grid container spacing={2.5} sx={{ mb: 3 }}>
        {kpis.map((k, i) => (
          <Grid item xs={6} sm={3} key={k.label} sx={stagger(i + 1)}>
            <Card sx={{ ...cardHover, overflow: 'hidden', position: 'relative' }}>
              <Box sx={{
                position: 'absolute', top: 0, left: 0, right: 0, height: 3,
                background: k.accent,
              }} />
              <CardContent sx={{ py: 2.5, px: 2.5 }}>
                <Box sx={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', mb: 1.5 }}>
                  <Box sx={{
                    width: 44, height: 44, borderRadius: 2.5,
                    background: accentSoft(k.accent), color: k.accent,
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                  }}>
                    {k.icon}
                  </Box>
                </Box>
                <Typography
                  variant="h3"
                  sx={{ fontWeight: 700, lineHeight: 1.1, mb: 0.5 }}
                >
                  {k.value}
                </Typography>
                <Typography variant="body2" color="text.secondary" sx={{ letterSpacing: '0.1em' }}>
                  {k.label}
                </Typography>
                {(k as { sub?: string }).sub && (
                  <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5, lineHeight: 1.4 }}>
                    {(k as { sub?: string }).sub}
                  </Typography>
                )}
              </CardContent>
            </Card>
          </Grid>
        ))}
      </Grid>

      <Grid container spacing={2.5}>
        {/* —— 资产分布 —— */}
        <Grid item xs={12} md={5} sx={stagger(5)}>
          <Card sx={{ height: '100%' }}>
            <CardContent sx={{ p: 3 }}>
              <Box sx={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', mb: 1 }}>
                <Typography variant="h6" sx={{ fontWeight: 600 }}>
                  {t('home_asset_dist_title')}
                </Typography>
                <Typography variant="caption" color="text.secondary">
                  {locale === 'en-US' ? `Total ${overview.totalAssets} items` : `共 ${overview.totalAssets} 项`}
                </Typography>
              </Box>
              <Divider sx={{ mb: 2 }} />
              {pieData.length > 0 ? (
                <Suspense fallback={<Box sx={{ height: 280, display: 'flex', alignItems: 'center', justifyContent: 'center' }}><CircularProgress size={24} /></Box>}>
                  <PieChart data={pieData} height={280} />
                </Suspense>
              ) : (
                <Box sx={{ py: 8, textAlign: 'center' }}>
                  <Typography variant="body2" color="text.secondary">
                    {t('home_asset_dist_empty')}
                  </Typography>
                  <Typography variant="caption" color="text.secondary">
                    {t('home_asset_dist_empty_sub')}
                  </Typography>
                </Box>
              )}
            </CardContent>
          </Card>
        </Grid>

        {/* —— 快捷入口 —— */}
        <Grid item xs={12} md={7} sx={stagger(6)}>
          <Card sx={{ height: '100%' }}>
            <CardContent sx={{ p: 3 }}>
              <Typography variant="h6" sx={{ fontWeight: 600, mb: 1 }}>
                {t('home_quick_start_title')}
              </Typography>
              <Divider sx={{ mb: 2.5 }} />
              {/* —— 四大核心板块入口（2×2 四宫格，对齐 Exoscribe 架构） —— */}
              <Grid container spacing={2}>
                {[
                  { title: t('home_quick_action_analysis_title'), desc: t('home_quick_action_analysis_desc'), key: 'analysis' as WorkbenchKey, accent: ink.cinnabar },
                  { title: t('home_quick_action_quality_title', '文体审计'), desc: t('home_quick_action_quality_desc', '确定性去 AI 腔 · 设定宪法 · 张力与十二维质检'), key: 'quality' as WorkbenchKey, accent: ink.teal },
                  { title: t('home_quick_action_agent_title', 'Agent 与 MCP 接入'), desc: t('home_quick_action_agent_desc', 'stdio MCP 服务 · CLI 终端 · Claude / Cursor 一键接入'), key: 'system' as WorkbenchKey, accent: '#3A7CA5' },
                  { title: t('home_quick_action_writing_title'), desc: t('home_quick_action_writing_desc'), key: 'writing' as WorkbenchKey, accent: ink.gold },
                ].map((a) => (
                  <Grid item xs={12} sm={6} key={a.key}>
                    <Card
                      variant="outlined"
                      onClick={() => setWorkbench(a.key)}
                      sx={{
                        cursor: 'pointer', ...cardHover,
                        borderLeft: `3px solid ${a.accent}`,
                      }}
                    >
                      <CardContent sx={{ p: 2 }}>
                        <Typography variant="subtitle1" sx={{ fontWeight: 700, mb: 0.5 }}>
                          {a.title}
                        </Typography>
                        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1.5 }}>
                          {a.desc}
                        </Typography>
                        <Box sx={{ display: 'flex', alignItems: 'center', color: a.accent, fontSize: 13, fontWeight: 600 }}>
                          {t('home_quick_action_enter')} <ArrowForwardIcon sx={{ fontSize: 16, ml: 0.5 }} />
                        </Box>
                      </CardContent>
                    </Card>
                  </Grid>
                ))}
              </Grid>

              {overview.recentActivity && overview.recentActivity.length > 0 && (
                <Box sx={{ mt: 3 }}>
                  <Typography variant="subtitle2" sx={{ fontWeight: 700, mb: 1.5, letterSpacing: '0.05em' }}>
                    {t('home_recent_activity_title')}
                  </Typography>
                  <Box sx={{ position: 'relative', pl: 2.5 }}>
                    <Box sx={{
                      position: 'absolute', left: 6, top: 8, bottom: 8, width: 2,
                      background: isDark ? ink.nightLine : ink.line, borderRadius: 1,
                    }} />
                    {overview.recentActivity.slice(0, 5).map((a, i) => (
                      <Box key={i} sx={{ position: 'relative', pb: 1.5 }}>
                        <Box sx={{
                          position: 'absolute', left: -20.5, top: 5, width: 9, height: 9,
                          borderRadius: '50%', background: i === 0 ? ink.cinnabar : ink.inkFaint,
                          border: `2px solid ${isDark ? ink.nightCard : ink.card}`,
                        }} />
                        <Typography variant="body2" sx={{ lineHeight: 1.6 }}>
                          {a}
                        </Typography>
                      </Box>
                    ))}
                  </Box>
                </Box>
              )}
            </CardContent>
          </Card>
        </Grid>
      </Grid>

      {/* —— 重看引导入口（WS-A4）：曾有用户关掉向导后无法再找到 —— */}
      <Box sx={{ mt: 3, mb: 1, textAlign: 'center' }}>
        <Button
          size="small"
          variant="text"
          onClick={() => replayOnboarding()}
          data-testid="replay-onboarding-home"
          sx={{ color: ink.textTertiary, fontSize: 13 }}
        >
          {t('onboarding_replay')}
        </Button>
      </Box>
      </>
      )}
      </AsyncBoundary>
    </Box>
  )
}
