// 去 AI 味深度诊断与优化面板（Deslop Diagnostic Panel）
import { useState } from 'react'
import Box from '@mui/material/Box'
import Paper from '@mui/material/Paper'
import Typography from '@mui/material/Typography'
import Button from '@mui/material/Button'
import TextField from '@mui/material/TextField'
import Alert from '@mui/material/Alert'
import Chip from '@mui/material/Chip'
import LinearProgress from '@mui/material/LinearProgress'
import CircularProgress from '@mui/material/CircularProgress'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Grid from '@mui/material/Grid'
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh'
import PsychologyIcon from '@mui/icons-material/Psychology'
import CompareArrowsIcon from '@mui/icons-material/CompareArrows'
import ToggleButton from '@mui/material/ToggleButton'
import ToggleButtonGroup from '@mui/material/ToggleButtonGroup'
import { writingApi, friendlyError, type DeslopResult } from '../api/client'
import { useThemeMode } from '../state/ThemeModeContext'
import { useI18n } from '../state/I18nContext'
import { ink, glassCard } from '../ink'
import DiffReviewView from './DiffReviewView'
import InlineGuide from './InlineGuide'

/** 「规则示例对比」用的固定替换表（非 AI 改写，覆盖率有限）。
 *
 * 2026-11-27：从一串 `p = p.replace(...)` 改成数据表，条数由
 * ``QUICK_POLISH_RULES.length`` 派生。此前提示文案写死「21 条」，
 * 而表里实际是 22 条；更麻烦的是同一个数字还写死在 i18n 词条里，
 * 加一条规则得记得改两处，漏了就长期显示错的量。
 */
const QUICK_POLISH_RULES: ReadonlyArray<readonly [RegExp, string]> = [
  [/这一刻[，,]?(?:时间|空气|呼吸)?仿佛(?:凝固|停止|静止)了?/g, '四周陷入了一片死寂'],
  [/天地(?:之间|间)?仿佛只剩(?:下|下了)?/g, '目之所及只剩下'],
  [/命运的齿轮(?:在这一刻|开始|悄然)?转动[。！？]?/g, ''],
  [/十分愤怒感到生气/g, '攥紧了拳头'],
  [/就在这时[，,]?/g, ''],
  [/猛然间[，,]?/g, ''],
  [/倒吸了一口(?:凉气|冷气)/g, '下意识屏住了呼吸'],
  [/瞳孔(?:猛然|剧烈)?收缩/g, '目光骤然一凛'],
  [/眼底(?:闪过|掠过)(?:一丝|一抹)?(?:复杂的|冰冷的|凌厉的)?(?:神色|光芒|暗芒)?/g, '眸色微沉'],
  [/宛如(?:一[只头尊])?断了线的风筝/g, '整个人倒飞砸落'],
  [/(?:不可置否|毋庸置疑|显而易见地?)/g, ''],
  [/嘴角(?:微微)?勾起(?:一抹|一丝)?(?:玩味|戏谑|冰冷|嘲讽|残忍|淡淡)?的(?:笑意|弧度|冷笑)/g, '扯了扯嘴角'],
  [/\ba testament to\b/gi, 'proof of'],
  [/\b(?:delve|delves|delved|delving)(?:\s+deep)?\s+into\b/gi, 'explore'],
  [/\b(?:rich\s+|intricate\s+)?tapestry\s+of\b/gi, 'depth of'],
  [/\bbeacon\s+of\s+(?:hope|light)\b/gi, 'light'],
  [/\bdance\s+of\s+(?:shadows|light)\b/gi, 'shadows moving'],
  [/\bair\s+was\s+(?:thick|heavy)\s+with\s+tension\b/gi, 'tension gripped the room'],
  [/\b(?:sent\s+chills?|a\s+shiver)\s+(?:down|ran\s+down)\s+(?:his|her|their|my)?\s*spine\b/gi, 'felt a sudden chill'],
  [/\b(?:he|she|they|I)\s+could\s+hear\b/gi, 'heard'],
  [/\b(?:he|she|they|I)\s+watched\s+as\b/gi, ''],
  [/\bsaid\s+softly\b/gi, 'whispered'],
  [/\breplied\s+coldly\b/gi, 'snapped'],
]

export const QUICK_POLISH_RULE_COUNT = QUICK_POLISH_RULES.length

export default function DeslopPanel() {
  const { isDark } = useThemeMode()
  const { t, locale } = useI18n()
  const [text, setText] = useState('')
  const [lang, setLang] = useState<'auto' | 'zh' | 'en'>('auto')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<DeslopResult | null>(null)
  const [showDiff, setShowDiff] = useState(false)
  const [polishedText, setPolishedText] = useState('')

  const handleAnalyze = async () => {
    if (!text.trim()) {
      setError(t('deslop_empty_input_error'))
      return
    }
    setLoading(true)
    setError('')
    setResult(null)
    try {
      const res = await (lang === 'auto' ? writingApi.deslop(text) : writingApi.deslop(text, lang))
      setResult(res)
    } catch (e) {
      setError(`${t('deslop_error_prefix')}${friendlyError(e)}`)
    } finally {
      setLoading(false)
    }
  }

  const handleQuickPolishSample = () => {
    if (!text.trim()) return
    // 规则示例（非 AI 精修）：固定替换表。
    // 2026-11-27：改成数据驱动——条数由 QUICK_POLISH_RULES.length 派生，
    // 提示文案不再写死「21 条」。此前文案说 21，实际表里是 22 条，
    // 同一份数字还写死在 i18n 词条里，加一条规则就得记得改两处。
    let p = text
    for (const [pattern, replacement] of QUICK_POLISH_RULES) {
      p = p.replace(pattern, replacement)
    }
    if (p === text) {
      setError(t('deslop_polish_no_match', '规则示例未命中任何可替换句式，建议用 AI 写作台进行精修。'))
      return
    }
    setPolishedText(p)
    setShowDiff(true)
  }

  if (showDiff) {
    return (
      <DiffReviewView
        originalText={text}
        polishedText={polishedText}
        onAccept={(accepted) => {
          setText(accepted)
          setShowDiff(false)
          setResult(null)
        }}
        onReject={() => setShowDiff(false)}
      />
    )
  }

  const scoreColor = (score: number) => {
    if (score < 25) return '#16A34A'
    if (score < 50) return '#D97706'
    return '#DC2626'
  }

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%', gap: 2.5 }}>
      {/* 标题说明 */}
      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5 }}>
          <PsychologyIcon sx={{ color: 'primary.main', fontSize: 28 }} />
          <Box>
            <Typography variant="h6" fontWeight={700}>
              {t('deslop_title')}
            </Typography>
            <Typography variant="caption" color="text.secondary">
              {t('deslop_desc')}
            </Typography>
          </Box>
        </Box>
        {result && (
          <Button
            variant="outlined"
            size="small"
            startIcon={<CompareArrowsIcon />}
            onClick={handleQuickPolishSample}
            title={t('deslop_btn_compare_tip',
              '仅 {n} 条固定规则示例，非 AI 改写；诊断未命中时不会产生改动',
              { n: QUICK_POLISH_RULE_COUNT })}
          >
            {t('deslop_btn_compare', '规则示例对比')}
          </Button>
        )}
      </Box>

      <InlineGuide
        what={t('deslop_guide_what', '检测 AI 痕迹，揪出「AI 腔」套话并给出降噪改写建议')}
        steps={[
          t('deslop_guide_step1', '粘贴待检正文'),
          t('deslop_guide_step2', '选择语言模式（自动 / 中文 / 英文）'),
          t('deslop_guide_step3', '点击诊断，查看评分与逐条优化建议'),
        ]}
      />

      {error && <Alert severity="error" onClose={() => setError('')}>{error}</Alert>}

      {/* 文本输入区 */}
      <Paper elevation={0} sx={{ p: 2, ...glassCard(isDark) }}>
        <TextField
          multiline
          rows={6}
          fullWidth
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={t('deslop_placeholder')}
          variant="outlined"
          size="small"
          sx={{ mb: 1.5 }}
        />
        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
            <Typography variant="caption" color="text.secondary">
              {t('deslop_char_count')}{text.length} {t('deslop_chars_unit')}
            </Typography>
            <ToggleButtonGroup
              size="small"
              value={lang}
              exclusive
              onChange={(_, newLang) => {
                if (newLang) setLang(newLang)
              }}
              sx={{ height: 28 }}
            >
              <ToggleButton value="auto" sx={{ px: 1, py: 0, fontSize: '0.75rem' }}>
                {t('deslop_mode_auto')}
              </ToggleButton>
              <ToggleButton value="zh" sx={{ px: 1, py: 0, fontSize: '0.75rem' }}>
                {t('deslop_mode_zh')}
              </ToggleButton>
              <ToggleButton value="en" sx={{ px: 1, py: 0, fontSize: '0.75rem' }}>
                {t('deslop_mode_en')}
              </ToggleButton>
            </ToggleButtonGroup>
          </Box>
          <Box sx={{ display: 'flex', gap: 1 }}>
            <Button
              variant="contained"
              startIcon={loading ? <CircularProgress size={16} color="inherit" /> : <AutoFixHighIcon />}
              onClick={handleAnalyze}
              disabled={loading}
            >
              {loading ? t('deslop_scanning') : t('deslop_btn_diagnose')}
            </Button>
          </Box>
        </Box>
      </Paper>

      {/* 诊断结果报告 */}
      {result && (
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, flex: 1, minHeight: 0, overflow: 'auto' }}>
          {/* 评分总览卡 */}
          <Grid container spacing={2}>
            <Grid item xs={12} md={4}>
              <Card elevation={0} sx={{ height: '100%', ...glassCard(isDark) }}>
                <CardContent sx={{ textAlign: 'center', py: 2.5 }}>
                  <Typography variant="caption" color="text.secondary" fontWeight={600}>
                    {t('deslop_score_title')}
                  </Typography>
                  <Typography
                    variant="h3"
                    fontWeight={800}
                    sx={{ my: 1, color: scoreColor(result.aiScore) }}
                  >
                    {result.aiScore}
                  </Typography>
                  <Chip
                    label={locale === 'en-US' && result.verdict ? result.verdict : result.verdictCn}
                    size="small"
                    sx={{
                      bgcolor: `${scoreColor(result.aiScore)}22`,
                      color: scoreColor(result.aiScore),
                      fontWeight: 700,
                    }}
                  />
                  <LinearProgress
                    variant="determinate"
                    value={Math.min(result.aiScore, 100)}
                    sx={{
                      mt: 2,
                      height: 6,
                      borderRadius: 3,
                      bgcolor: isDark ? 'rgba(255,255,255,0.08)' : 'rgba(0,0,0,0.06)',
                      '& .MuiLinearProgress-bar': { bgcolor: scoreColor(result.aiScore) },
                    }}
                  />
                </CardContent>
              </Card>
            </Grid>
            <Grid item xs={12} md={8}>
              <Card elevation={0} sx={{ height: '100%', ...glassCard(isDark) }}>
                <CardContent sx={{ py: 2 }}>
                  <Typography variant="subtitle2" fontWeight={700} sx={{ mb: 1.5 }}>
                    {t('deslop_suggestions_title')}
                  </Typography>
                  {result.suggestions.length === 0 ? (
                    // 2026-11-23：不能只看 suggestions 是否为空。实测同一屏会出现
                    // 「100 分 / 重度 AI 味 / 2 条问题」却显示「文风非常自然」——因为
                    // 模型没给 suggestions。有 issues 时必须如实提示。
                    (result.issues?.length ?? 0) > 0 || (result.stats?.issuesCount ?? 0) > 0 ? (
                      <Typography variant="body2" color="warning.main">
                        {t(
                          'deslop_no_suggestions_but_issues',
                          '检测到 {n} 个问题，但模型没有给出逐条改写建议；请查看下方问题列表。',
                          {
                            n: String(
                              Math.max(result.issues?.length ?? 0, result.stats?.issuesCount ?? 0),
                            ),
                          },
                        )}
                      </Typography>
                    ) : (
                      <Typography variant="body2" color="success.main">
                        {t('deslop_clean_success')}
                      </Typography>
                    )
                  ) : (
                    result.suggestions.map((s, idx) => (
                      <Typography key={idx} variant="body2" color="text.secondary" sx={{ mb: 1, display: 'flex', gap: 1 }}>
                        <span style={{ color: '#2563EB', fontWeight: 700 }}>•</span>
                        {s}
                      </Typography>
                    ))
                  )}
                  <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 3, mt: 2, pt: 1.5, borderTop: `1px solid ${isDark ? ink.nightLine : ink.hairline}` }}>
                    <Typography variant="caption" color="text.secondary">
                      {result.stats.adverbDensity !== undefined && result.stats.adverbDensity > 0 ? t('deslop_western_word_count') : t('deslop_word_count')}：<b>{result.stats.wordCount}</b>
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                      {t('deslop_sentence_count')}：<b>{result.stats.sentenceCount}</b>
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                      {t('deslop_issues_found')}：<b>{result.stats.issuesCount}</b> {t('deslop_count_unit')}
                    </Typography>
                    {result.stats.adverbDensity !== undefined && result.stats.adverbDensity > 0 ? (
                      <Typography variant="caption" color="text.secondary">
                        {t('deslop_adverb_density')}：<b>{result.stats.adverbDensity.toFixed(1)}%</b>
                      </Typography>
                    ) : (
                      <Typography variant="caption" color="text.secondary">
                        {t('deslop_rang_density')}：<b>{result.stats.rangDensity}</b>
                      </Typography>
                    )}
                  </Box>
                </CardContent>
              </Card>
            </Grid>
          </Grid>

          {/* 问题定位清单 */}
          <Paper elevation={0} sx={{ p: 2, ...glassCard(isDark) }}>
            <Typography variant="subtitle2" fontWeight={700} sx={{ mb: 1.5 }}>
              {t('deslop_issues_title')} ({result.issues.length})
            </Typography>
            {result.issues.length === 0 ? (
              <Typography variant="body2" color="text.secondary">{t('deslop_no_issues')}</Typography>
            ) : (
              result.issues.map((it, idx) => (
                <Box
                  key={idx}
                  sx={{
                    p: 1.5,
                    mb: 1.2,
                    borderRadius: 1.5,
                    border: `1px solid ${isDark ? ink.nightLine : ink.hairline}`,
                    bgcolor: isDark ? 'rgba(255,255,255,0.02)' : 'rgba(0,0,0,0.01)',
                  }}
                >
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.8 }}>
                    <Chip label={it.label} size="small" color="warning" variant="outlined" />
                    <Typography variant="body2" fontWeight={600} sx={{ color: '#DC2626' }}>
                      “{it.snippet}”
                    </Typography>
                  </Box>
                  <Typography variant="caption" color="text.secondary">
                    {t('deslop_optimize_tip')}{it.suggestion}
                  </Typography>
                </Box>
              ))
            )}
          </Paper>
        </Box>
      )}
    </Box>
  )
}
