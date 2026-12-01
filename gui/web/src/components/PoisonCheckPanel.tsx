import { useState, useEffect } from 'react'
import Box from '@mui/material/Box'
import Paper from '@mui/material/Paper'
import Typography from '@mui/material/Typography'
import Button from '@mui/material/Button'
import TextField from '@mui/material/TextField'
import Chip from '@mui/material/Chip'
import Tabs from '@mui/material/Tabs'
import Tab from '@mui/material/Tab'
import Alert from '@mui/material/Alert'
import CircularProgress from '@mui/material/CircularProgress'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Divider from '@mui/material/Divider'
import {
  toolsApi,
  friendlyError,
  type PoisonCheckResult,
  type TabooItem,
} from '../api/client'
import { useI18n } from '../state/I18nContext'
import InlineGuide from './InlineGuide'

export default function PoisonCheckPanel() {
  const { t } = useI18n()
  const [subTab, setSubTab] = useState(0)

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <InlineGuide
        what="排查弃坑雷区，一键扫描 10 大毒点并给出避雷改法"
        steps={['粘贴正文段落或剧情草稿', '（可选）切换上方“毒点扫描 / 规范库”标签了解红线', '点击“一键扫描毒点”查看扣分与逐条建议']}
      />
      <Paper sx={{ p: 2 }}>
        <Box sx={{ borderBottom: 1, borderColor: 'divider', mb: 2 }}>
          <Tabs
            variant="scrollable"
            scrollButtons="auto"
            allowScrollButtonsMobile
            value={subTab}
            onChange={(_, v) => setSubTab(v)}
          >
            <Tab label={t('poison_tab_scanner', '毒点快速排查 (本地规则)')} />
            <Tab label={t('poison_tab_library', '弃坑避雷规范库 (10大红线)')} />
          </Tabs>
        </Box>

        {subTab === 0 && <PoisonScannerSection />}
        {subTab === 1 && <TabooLibrarySection />}
      </Paper>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 1. 毒点快速排查
// ---------------------------------------------------------------------------

function PoisonScannerSection() {
  const { t } = useI18n()
  const [text, setText] = useState('')
  const [result, setResult] = useState<PoisonCheckResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const handleScan = async () => {
    if (!text.trim()) {
      setError(t('poison_empty_error', '请先输入或粘贴需要排查的正文段落'))
      return
    }
    setLoading(true)
    setError('')
    try {
      const res = await toolsApi.checkPoison(text)
      setResult(res)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }

  const getSeverityChip = (severity: string) => {
    switch (severity) {
      case 'fatal':
        return <Chip size="small" label={t('poison_fatal_tag', '致命毒点')} color="error" />
      case 'critical':
        return <Chip size="small" label={t('poison_high_tag', '严重预警')} color="warning" />
      case 'high':
        return <Chip size="small" label={t('poison_high_tag', '中度注意')} color="info" />
      default:
        return <Chip size="small" label={severity} />
    }
  }

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography variant="body2" color="text.secondary">
        {t('poison_desc', '基于商业网文大数据提炼的纯本地 10 大核心毒点检测器（过度憋屈、圣母资敌、降智舔狗、战力断崖、长篇说教、女配白送、绿帽擦边等）。不消耗大模型 Token，零网络延迟。')}
        {/* 2026-11-25：补预期说明。实测该检测器是**精确措辞匹配**（10 条规则各约 3 条
            固定短语），用户自然写作同一情节但换种说法时常常检测不到。旧文案只说
            「基于大数据提炼」，容易被理解成语义理解，漏检时会以为软件坏了。 */}
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
          {t('poison_desc_limit', '说明：这是本地关键词规则匹配（每个毒点约 3 条固定短语），用于快速扫出典型措辞；它不理解语义，换了说法可能漏检。命中只是提示，仍需你自己判断剧情。')}
        </Typography>
      </Typography>

      <TextField
        multiline
        rows={8}
        fullWidth
        // 2026-11-27：此前只有 placeholder、没有可访问名称 —— 屏幕阅读器认不出这个输入框。
        // 注意：aria-label 直接写在 TextField 上会落到外层 MuiFormControl 的 div，
        // 输入框本身仍无名称（真机自动化 get_by_label 会解析到那个 div 而 fill 失败），
        // 必须走 inputProps 才能贴到 textarea 元素上。
        inputProps={{ 'aria-label': t('poison_input_aria', '待检测的章节正文或剧情草稿') }}
        placeholder={t('poison_placeholder', '请在此粘贴需要检测的章节正文或剧情草稿...')}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />

      <Box sx={{ display: 'flex', gap: 2, alignItems: 'center' }}>
        <Button
          variant="contained"
          color="primary"
          onClick={handleScan}
          disabled={loading}
          sx={{ height: 40, px: 3 }}
        >
          {loading ? <CircularProgress size={20} /> : t('poison_scan_action', '一键扫描毒点')}
        </Button>
        <Button
          variant="outlined"
          onClick={() => {
            setText('')
            setResult(null)
            setError('')
          }}
          disabled={loading}
        >
          {t('poison_clear', '清空')}
        </Button>
      </Box>

      {error && <Alert severity="error">{error}</Alert>}

      {result && (
        <Paper variant="outlined" sx={{ p: 2, mt: 1, display: 'flex', flexDirection: 'column', gap: 2 }}>
          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5 }}>
              <Typography variant="h6" fontWeight={700}>
                {t('poison_result_title', '检测结果：')}
              </Typography>
              <Chip
                label={result.truncated
                  ? t('poison_verdict_truncated', '结论不完整（仅扫描部分正文）')
                  : result.verdict}
                color={result.truncated ? 'warning'
                  : result.score === 0 ? 'success' : result.score < 30 ? 'warning' : 'error'}
                sx={{ fontWeight: 600 }}
              />
            </Box>
            <Typography variant="body2" color="text.secondary">
              {t('poison_score_label', '毒点扣分值：')}<strong>{result.score}</strong> {t('poison_score_unit', '分（0分最佳）')} | {t('poison_issues_count', '检出问题：')}<strong>{result.totalIssues}</strong> {t('poison_issues_unit', '处')}
            </Typography>
          </Box>

          <Divider />

          {/* 2026-12-01：超长正文只扫描一部分时，必须明确告知——
              否则用户会把「未命中」当成「全书安全」。 */}
          {result.truncated && (
            <Alert severity="warning">
              {t('poison_truncated_alert',
                '正文过长：本次仅扫描前 {scanned} 行（全文 {total} 行），结论不完整。请分段复扫剩余部分。',
                { scanned: result.scannedLines ?? 0, total: result.totalLines ?? 0 })}
            </Alert>
          )}

          {result.findings.length === 0 ? (
            <Alert severity="success">
              {t('poison_clean_alert', '干得漂亮！本段正文未命中任何已知的恶性毒点或降智情节，行文节奏舒畅。')}
            </Alert>
          ) : (
            <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
              <Typography variant="subtitle2" color="text.secondary">
                {t('poison_findings_title', '检出问题清单与修改建议：')}
              </Typography>
              {result.findings.map((item, idx) => (
                <Card key={idx} variant="outlined" sx={{ bgcolor: 'background.default' }}>
                  <CardContent sx={{ display: 'flex', flexDirection: 'column', gap: 1, py: 1.5, '&:last-child': { pb: 1.5 } }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
                      <Chip size="small" label={`第 ${item.line} 行`} />
                      <Typography variant="subtitle2" fontWeight={700}>
                        {item.typeName}
                      </Typography>
                      {getSeverityChip(item.severity)}
                      <Typography variant="caption" sx={{ ml: 'auto', bgcolor: 'action.hover', px: 1, py: 0.5, borderRadius: 1 }}>
                        {t('poison_matched_prefix', '命中关键词：')}{item.matched}
                      </Typography>
                    </Box>

                    <Typography variant="body2" sx={{ bgcolor: 'action.selected', p: 1, borderRadius: 1, fontStyle: 'italic' }}>
                      “...{item.snippet}...”
                    </Typography>

                    <Typography variant="caption" color="text.secondary">
                      <strong>{t('poison_reader_pain', '【读者痛点】')}</strong> {item.reason}
                    </Typography>

                    <Typography variant="caption" color="success.main" fontWeight={600}>
                      <strong>{t('poison_fix_guide', '【修改建议】')}</strong> {item.suggestion}
                    </Typography>
                  </CardContent>
                </Card>
              ))}
            </Box>
          )}
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 2. 弃坑避雷规范库
// ---------------------------------------------------------------------------

function TabooLibrarySection() {
  const { t } = useI18n()
  const [taboos, setTaboos] = useState<TabooItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    toolsApi
      .getTaboos()
      .then((res) => {
        setTaboos(res.taboos || [])
      })
      .catch((e) => setError(friendlyError(e)))
      .finally(() => setLoading(false))
  }, [])

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', p: 4 }}>
        <CircularProgress />
      </Box>
    )
  }

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography variant="body2" color="text.secondary">
        {t('poison_library_desc', '数百万商业读者验证的 10 大弃坑毒点红线清单。下笔前对照自检，避免因为一处剧情瑕疵引发书评区差评暴动。')}
      </Typography>

      {error && <Alert severity="error">{error}</Alert>}

      <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(360px, 100%), 1fr))', gap: 2 }}>
        {taboos.map((item) => (
          <Card key={item.id} variant="outlined" sx={{ display: 'flex', flexDirection: 'column' }}>
            <CardContent sx={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 1 }}>
              <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <Typography variant="subtitle1" fontWeight={700}>
                  {item.name}
                </Typography>
                <Chip
                  size="small"
                  label={item.severity === 'fatal' ? t('poison_fatal_tag', '绝对红线') : t('poison_high_tag', '高危警报')}
                  color={item.severity === 'fatal' ? 'error' : 'warning'}
                />
              </Box>

              <Typography variant="caption" color="text.primary">
                <strong>{t('poison_phenomenon', '现象描述：')}</strong> {item.description}
              </Typography>

              <Typography variant="caption" color="error.main">
                <strong>{t('poison_reader_reaction', '读者反应：')}</strong> {item.readerReaction}
              </Typography>

              <Box sx={{ mt: 'auto', pt: 1, bgcolor: 'action.hover', p: 1, borderRadius: 1 }}>
                <Typography variant="caption" color="success.main" fontWeight={600}>
                  <strong>{t('poison_taboo_guide', '【避雷指南】')}</strong> {item.fixSuggestion}
                </Typography>
              </Box>
            </CardContent>
          </Card>
        ))}
      </Box>
    </Box>
  )
}

