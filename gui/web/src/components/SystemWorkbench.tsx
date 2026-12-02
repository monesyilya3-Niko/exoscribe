// M5 系统与合规工作台：系统状态 / 版权合规 / 模型配置 / 设置。
import { useState, useEffect, useRef } from 'react'
import Box from '@mui/material/Box'
import TextField from '@mui/material/TextField'
import ContextHelpButton from './ContextHelpButton'
import Tabs from '@mui/material/Tabs'
import Tab from '@mui/material/Tab'
import Typography from '@mui/material/Typography'
import Button from '@mui/material/Button'
import Paper from '@mui/material/Paper'
import Alert from '@mui/material/Alert'
import CircularProgress from '@mui/material/CircularProgress'
import Chip from '@mui/material/Chip'
import { systemApi } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import ModelManager from './ModelManager'
import { friendlyError } from '../api/client'
import { useI18n } from '../state/I18nContext'
import { useAppOptional } from '../state/AppContext'

export function requestSystemTab(tabIndex: number): void {
  try {
    sessionStorage.setItem('novellab.pendingSystemTab', String(tabIndex))
    window.dispatchEvent(new CustomEvent('novellab:system-tab', { detail: { tab: tabIndex } }))
  } catch {
    /* ignore in isolated tests */
  }
}

export default function SystemWorkbench() {
  const { t } = useI18n()
  const [tab, setTab] = useState(() => {
    try {
      const pending = sessionStorage.getItem('novellab.pendingSystemTab')
      if (pending !== null) {
        sessionStorage.removeItem('novellab.pendingSystemTab')
        const n = Number(pending)
        if (Number.isInteger(n) && n >= 0 && n <= 3) return n
      }
    } catch {
      /* ignore */
    }
    return 0
  })

  useEffect(() => {
    const onTab = (e: Event) => {
      const idx = (e as CustomEvent<{ tab: number }>).detail?.tab
      if (typeof idx === 'number' && idx >= 0 && idx <= 3) {
        try { sessionStorage.removeItem('novellab.pendingSystemTab') } catch { /* ignore */ }
        setTab(idx)
      }
    }
    window.addEventListener('novellab:system-tab', onTab)
    return () => window.removeEventListener('novellab:system-tab', onTab)
  }, [])
  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <Box sx={{ display: 'flex', alignItems: 'center', borderBottom: 1, borderColor: 'divider', pr: 1 }}>
        <Tabs
          variant="scrollable"
          scrollButtons="auto"
          allowScrollButtonsMobile
          value={tab}
          onChange={(_, v) => setTab(v)}
          sx={{ flex: 1, minWidth: 0, px: 2 }}
        >
          <Tab label={t('system_tab_status')} />
          <Tab label={t('system_tab_compliance')} />
          <Tab label={t('system_tab_models')} />
          <Tab label={t('system_tab_settings')} />
        </Tabs>
        <ContextHelpButton guideKey="system" />
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 2 }}>
        {tab === 0 && <SystemStatusPanel />}
        {tab === 1 && <CompliancePanel />}
        {tab === 2 && <ModelManager />}
        {tab === 3 && <SettingsPanel />}
      </Box>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 系统状态
// ---------------------------------------------------------------------------

function SystemStatusPanel() {
  const { t } = useI18n()
  const [status, setStatus] = useState<Record<string, unknown> | null>(null)
  const [agentInfo, setAgentInfo] = useState<Record<string, unknown> | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  // 复制反馈：区分「已复制」与「复制失败」（非安全上下文剪贴板不可用时如实报错，
  // 不显示假的成功——DiffReviewView 2026-11-27 踩过这个坑）
  const [copyMsg, setCopyMsg] = useState('')
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => () => {
    if (copyTimer.current) clearTimeout(copyTimer.current)
  }, [])

  const handleCopy = async (text: string) => {
    const ok = text ? await copyToClipboard(text) : false
    setCopyMsg(ok
      ? t('system_agent_copied', '已复制')
      : t('system_agent_copy_failed', '复制失败：当前环境不允许访问剪贴板，请手动选中复制'))
    if (copyTimer.current) clearTimeout(copyTimer.current)
    copyTimer.current = setTimeout(() => setCopyMsg(''), 3000)
  }

  const load = async () => {
    setLoading(true)
    setError('')
    try {
      const data = await systemApi.status()
      setStatus(data as Record<string, unknown>)
      // Agent 接入信息取不到不算失败：它是附加信息，不能拖垮整个状态页。
      try {
        setAgentInfo(await systemApi.agentInfo() as Record<string, unknown>)
      } catch {
        setAgentInfo(null)
      }
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  if (loading) return <CircularProgress />
  if (error) return <Alert severity="error">{error}</Alert>
  if (!status) return null

  // free_bytes / low_space 是 2026-11-25 新增的混合类型字段（数值 + 布尔），
  // 故这里用 unknown 记录，取值时逐个收窄。
  const disk = status.disk as Record<string, unknown>
  const diskNum = (k: string) => Number(disk[k] ?? 0)
  const counts = status.counts as Record<string, unknown>
  const model = status.model as Record<string, unknown>
  const paths = status.paths as Record<string, string>
  // 备份信息（后端 system_status.backups）：items/count/ignored/dir/restoreCommand/auto/keep
  const backups = (status.backups ?? {
    items: [], count: 0, ignored: [], dir: '', restoreCommand: '', auto: true, keep: 3,
  }) as {
    items: { name: string; bytes: number; timestamp: string }[]
    /** 存在但**不能**被 --rollback 使用的手工备份文件名 */
    ignored: string[]
    count: number; dir: string; restoreCommand: string; auto: boolean; keep: number
  }

  const fmtSize = (bytes: number) => {
    if (bytes > 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
    if (bytes > 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${bytes} B`
  }

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', mb: 2 }}>
        <Typography variant="h6">{t('system_status_title')}</Typography>
        <Button variant="outlined" size="small" onClick={load}>{t('system_status_refresh')}</Button>
      </Box>

      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_disk_title')}</Typography>
        <Typography variant="body2">{t('system_disk_assets')}{fmtSize(diskNum('assets_bytes'))} | {t('system_disk_reports')}{fmtSize(diskNum('reports_bytes'))}</Typography>
        <Typography variant="body2">{t('system_disk_corpus')}{fmtSize(diskNum('corpus_bytes'))} | {t('system_disk_novel')}{fmtSize(diskNum('novel_bytes'))}</Typography>
        <Typography variant="body2">{t('system_disk_db')}{fmtSize(diskNum('db_bytes'))} | {t('system_disk_total')}{fmtSize(diskNum('total_bytes'))}</Typography>
        {/* 2026-11-25：补剩余空间。旧界面只显示「占用了多少」，用户磁盘快满时
            没有任何预警，分析一本大书会跑到一半写失败。 */}
        {disk.freeBytes != null && (
          <Typography variant="body2" sx={{ mt: 0.5 }}>
            {t('system_disk_free', '剩余可用：')}{fmtSize(diskNum('freeBytes'))}
            {disk.volumeTotalBytes != null && (
              <> {t('system_disk_volume', '（卷总容量')}{fmtSize(diskNum('volumeTotalBytes'))}）</>
            )}
          </Typography>
        )}
        {disk.lowSpace === true && (
          <Alert severity="warning" sx={{ mt: 1 }}>
            {t('system_disk_low_warning', '磁盘剩余空间不足 500MB，分析大书或导出可能失败，请及时清理。')}
          </Alert>
        )}
      </Paper>

      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_counts_title')}</Typography>
        <Typography variant="body2">
          {t('system_counts_assets_prefix')}{String(counts.assets ?? 0)}{t('system_counts_assets_unit')}{String(counts.reports ?? 0)}{t('system_counts_reports_unit')}{((counts.bookNames ?? counts.book_names ?? []) as string[]).length}{t('system_counts_books_unit')}
        </Typography>
        <Typography variant="body2" color="text.secondary">
          {((counts.bookNames ?? counts.book_names ?? []) as string[]).join('、')}
        </Typography>
      </Paper>

      {/* 本地备份：备份天天在做、恢复也有命令，但此前界面上完全看不到——
          用户既不知道有备份，库坏了也不知道怎么救。这里只摆事实 + 给出命令，
          不提供一键恢复按钮（覆盖数据库不可逆，误点代价太大）。 */}
      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>
          {t('system_backup_title', '本地数据库备份')}
        </Typography>
        {backups.count > 0 ? (
          <>
            <Typography variant="body2" sx={{ mb: 0.5 }}>
              {t('system_backup_desc',
                '启动时与每日自动备份 index.db，保留最近 {keep} 个。',
                { keep: backups.keep })}
            </Typography>
            {backups.items.map((b) => (
              <Typography key={b.name} variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                {b.timestamp} · {fmtSize(b.bytes)}
              </Typography>
            ))}
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
              {t('system_backup_restore_hint', '需要回滚时在项目目录执行：')}
              <code style={{ marginLeft: 4 }}>{backups.restoreCommand}</code>
            </Typography>
            {(backups.ignored ?? []).length > 0 && (
              <Typography variant="caption" color="warning.main" sx={{ display: 'block', mt: 0.5 }}>
                {t('system_backup_ignored',
                  '另有 {n} 个手工备份不会被自动恢复（文件名不是时间戳格式）：{names}',
                  { n: (backups.ignored ?? []).length, names: (backups.ignored ?? []).join('、') })}
              </Typography>
            )}
          </>
        ) : (
          <Typography variant="body2" color="text.secondary">
            {t('system_backup_none', '还没有备份文件（首次启动后会自动生成）。')}
          </Typography>
        )}
      </Paper>

      {/* Agent 接入（S4）：两个产品共用同一份数据，但此前用户无从得知 Agent
          该怎么连——地址、令牌、命令全靠翻文档。这里摊在界面上，可一键复制。
          刻意只展示、不提供「自动配置」：Agent 通常跑在别的进程/机器上。 */}
      <Paper sx={{ p: 2, mb: 2 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1, mb: 1 }}>
          <Typography variant="subtitle2">
            {t('system_agent_title', 'Agent 接入（终端版）')}
          </Typography>
          {agentInfo && Boolean(agentInfo.agentVersion ?? agentInfo.agent_version) && (
            <Chip
              size="small"
              variant="outlined"
              label={t('system_agent_version', 'Agent 版本：v{version}', {
                version: String(agentInfo.agentVersion ?? agentInfo.agent_version),
              })}
            />
          )}
          {agentInfo && (agentInfo.serviceWritten ?? agentInfo.service_written) !== undefined && (
            <Chip
              size="small"
              color={(agentInfo.serviceWritten ?? agentInfo.service_written) ? 'success' : 'default'}
              variant="outlined"
              label={(agentInfo.serviceWritten ?? agentInfo.service_written)
                ? t('system_agent_service_ready', '发现文件已就绪')
                : t('system_agent_service_missing', '未写入 service.json')}
            />
          )}
          {agentInfo && Boolean(agentInfo.llmMode ?? agentInfo.llm_mode) && (() => {
            const llmMode = String(agentInfo.llmMode ?? agentInfo.llm_mode ?? '')
            return (
              <Chip
                size="small"
                color={llmMode === 'api_key' ? 'primary' : 'info'}
                variant="outlined"
                label={llmMode === 'api_key'
                  ? t('system_agent_llm_api_key', '调用模式：优先外部 API Key')
                  : t('system_agent_llm_direct', '调用模式：无 API Key，由 Agent 直接接管')}
              />
            )
          })()}
        </Box>
        {agentInfo ? (() => {
          const authMode = String(agentInfo.authMode ?? agentInfo.auth_mode ?? '')
          const tokenRequired = Boolean(agentInfo.tokenRequired ?? agentInfo.token_required)
          const tokenLabel = (authMode === 'env_token' || (!authMode && tokenRequired))
            ? t('system_agent_token_on', '已启用（Agent 需带 NOVEL_LAB_TOKEN）')
            : authMode === 'desktop_auto'
              ? t('system_agent_token_desktop_auto', '已启用桌面自动签发（写入本地 service.json，CLI / MCP 自动读取，无需手动配置）')
              : t('system_agent_token_off', '未启用（仅本机可访问）')
          const mcp = (agentInfo.mcp ?? null) as Record<string, unknown> | null
          const mcpConfig = mcp ? (mcp.configJson ?? mcp.config_json) : null
          const mcpFallbackConfig = mcp ? (mcp.fallbackConfigJson ?? mcp.fallback_config_json) : null
          const mcpAutoServe = Boolean(mcp && (mcp.autoServe ?? mcp.auto_serve))
          const mcpJson = mcpConfig ? JSON.stringify(mcpConfig, null, 2) : ''
          const mcpFallbackJson = mcpFallbackConfig ? JSON.stringify(mcpFallbackConfig, null, 2) : ''
          return (
            <>
              <Typography variant="body2">
                {t('system_agent_base_url', '服务地址：')}
                <code style={{ wordBreak: 'break-all' }}>
                  {String(agentInfo.baseUrl ?? agentInfo.base_url ?? '')}
                </code>
                <Button size="small" sx={{ ml: 1 }}
                  onClick={() => handleCopy(String(agentInfo.baseUrl ?? agentInfo.base_url ?? ''))}>
                  {t('system_agent_copy', '复制')}
                </Button>
              </Typography>
              <Typography variant="body2">
                {t('system_agent_token', '访问令牌：')}
                {tokenLabel}
              </Typography>
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                {t('system_agent_shared',
                  '两版共用数据目录：{dir}（Agent 处理的结果，刷新桌面端即可见）',
                  { dir: String(agentInfo.dataDir ?? agentInfo.data_dir ?? '') })}
              </Typography>
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
                {t('system_agent_cmds', '在终端执行：')}
              </Typography>
              {((agentInfo.commands ?? []) as { id: string; label: string; command: string; desc: string }[]).map((c) => (
                <Box key={c.id} sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1, mt: 0.5 }}>
                  <code style={{ flex: 1, minWidth: 0, wordBreak: 'break-all' }}>{c.command}</code>
                  <Typography variant="caption" color="text.secondary">{c.desc}</Typography>
                  <Button size="small" onClick={() => handleCopy(c.command)}>
                    {t('system_agent_copy', '复制')}
                  </Button>
                </Box>
              ))}
              {mcpJson && (
                <Box sx={{ mt: 1.5, pt: 1.5, borderTop: 1, borderColor: 'divider' }}>
                  <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 1 }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
                      <Typography variant="caption" sx={{ fontWeight: 600 }}>
                        {t('system_agent_mcp_title', 'MCP 客户端接入配置（Claude / Cursor / Codex 等）')}
                      </Typography>
                      {mcpAutoServe && (
                        <Chip
                          size="small"
                          color="success"
                          variant="outlined"
                          label={t('system_agent_mcp_auto_serve', '自动拉起服务')}
                        />
                      )}
                    </Box>
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                      <Button size="small" onClick={() => handleCopy(mcpJson)}>
                        {t('system_agent_copy_mcp', '复制 MCP 配置')}
                      </Button>
                      {mcpFallbackJson && (
                        <Button size="small" variant="outlined" onClick={() => handleCopy(mcpFallbackJson)}>
                          {t('system_agent_copy_fallback_mcp', '复制免安装 MCP 配置')}
                        </Button>
                      )}
                    </Box>
                  </Box>
                  <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
                    {t('system_agent_mcp_desc', '将下方 JSON 放入客户端 mcpServers 配置，即可直接调用拆书、质检、扩写与导出工具：')}
                  </Typography>
                  <Box
                    component="pre"
                    sx={{
                      m: 0,
                      p: 1,
                      borderRadius: 1,
                      bgcolor: 'action.hover',
                      fontSize: '0.75rem',
                      overflowX: 'auto',
                    }}
                  >
                    {mcpJson}
                  </Box>
                </Box>
              )}
            </>
          )
        })() : (
          <Typography variant="body2" color="text.secondary">
            {t('system_agent_unavailable', '暂时取不到 Agent 接入信息（服务端可能未更新）。')}
          </Typography>
        )}
        {copyMsg && (
          <Alert severity={copyMsg === t('system_agent_copied', '已复制') ? 'success' : 'warning'}
            sx={{ mt: 1, py: 0 }}>
            {copyMsg}
          </Alert>
        )}
      </Paper>

      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_model_title')}</Typography>
        <Chip label={model.configured ? t('system_model_configured') : t('system_model_unconfigured')} size="small" color={model.configured ? 'success' : 'warning'} />
        {Array.isArray(model.models) && (model.models as Record<string, unknown>[]).map((m, i) => (
          <Typography key={i} variant="body2">{String(m.id)} — {String(m.name)}</Typography>
        ))}
      </Paper>

      <Paper sx={{ p: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_paths_title')}</Typography>
        {Object.entries(paths).map(([k, v]) => (
          <Typography key={k} variant="body2" sx={{ fontSize: 12, fontFamily: 'monospace' }}>
            {k}: {v}
          </Typography>
        ))}
      </Paper>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 版权合规
// ---------------------------------------------------------------------------

function CompliancePanel() {
  const { t } = useI18n()
  const [results, setResults] = useState<Record<string, unknown> | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [voice, setVoice] = useState('')
  const [bookPath, setBookPath] = useState('')

  const doScan = async () => {
    setLoading(true)
    setError('')
    try {
      // 2026-11-23：把可选的原文/声线卡路径传给后端。此前固定空 body，
      // 12-gram 原文比对永远无法执行，页面却给绿色 PASS，属于虚假合规保证。
      const data = await systemApi.compliance({
        voice: voice.trim() || undefined,
        book_path: bookPath.trim() || undefined,
      })
      setResults(data as Record<string, unknown>)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }

  const items = (results?.results ?? []) as { name: string; verdict: string; errors: string[]; warns: string[] }[]
  const summary = results?.summary as Record<string, number> | undefined

  return (
    <Box>
      <Typography variant="h6" gutterBottom>{t('system_comp_title')}</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
        {t(
          'system_comp_scope_note',
          '默认只扫描资产元数据（抽象级别、contains_verbatim、引用长度）。要执行原文 12 字连续比对，请在下方填写原文 TXT 路径。',
        )}
      </Typography>
      <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap', mb: 2 }}>
        <TextField
          size="small"
          label={t('system_comp_voice_label', 'voice-card 路径（可选）')}
          value={voice}
          onChange={(e) => setVoice(e.target.value)}
          sx={{ minWidth: 260, flex: 1 }}
        />
        <TextField
          size="small"
          label={t('system_comp_book_label', '原文 TXT 路径（可选，用于 12-gram 比对）')}
          value={bookPath}
          onChange={(e) => setBookPath(e.target.value)}
          sx={{ minWidth: 320, flex: 1 }}
        />
        <Button variant="contained" onClick={doScan} disabled={loading}>
          {loading ? <CircularProgress size={20} /> : t('system_comp_btn_scan')}
        </Button>
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {summary && (
        <Alert severity={summary.rejected > 0 ? 'error' : summary.warned > 0 ? 'warning' : 'success'} sx={{ mb: 2 }}>
          {t('system_comp_summary_total')}{summary.total}{t('system_comp_summary_assets')}{summary.passed} PASS / {summary.warned} WARN / {summary.rejected} REJECT
        </Alert>
      )}
      {items.map((r) => (
        <Paper key={r.name} sx={{ p: 1.5, mb: 1 }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            <Typography variant="body2" sx={{ flex: 1 }}>{r.name}</Typography>
            <Chip
              label={r.verdict} size="small"
              color={r.verdict === 'PASS' ? 'success' : r.verdict === 'WARN' ? 'warning' : 'error'}
            />
          </Box>
          {(r.errors ?? []).map((e, i) => (
            <Typography key={i} variant="caption" sx={{ color: 'error.main', display: 'block' }}>{e}</Typography>
          ))}
          {(r.warns ?? []).map((w, i) => (
            <Typography key={i} variant="caption" sx={{ color: 'warning.main', display: 'block' }}>{w}</Typography>
          ))}
        </Paper>
      ))}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 设置
// ---------------------------------------------------------------------------

function SettingsPanel() {
  const { t } = useI18n()
  const app = useAppOptional()
  const setWorkbench = app?.setWorkbench
  const [settings, setSettings] = useState<Record<string, unknown> | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    systemApi.settings()
      .then((data) => setSettings(data as Record<string, unknown>))
      .catch((e) => setError(friendlyError(e)))
  }, [])

  if (error) return <Alert severity="error">{error}</Alert>
  if (!settings) return <CircularProgress />

  const paths = (settings.paths ?? {}) as Record<string, string>
  const env = (settings.envOverrides ?? {}) as Record<string, string>

  return (
    <Box>
      <Typography variant="h6" gutterBottom>{t('system_settings_title')}</Typography>
      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_settings_service')}</Typography>
        <Typography variant="body2">
          {t('system_settings_port')}
          {/* 2026-11-23：后端 settings.port 是默认配置值 8000；实际监听端口
              可能是 8001+（占用自动 +1）或手动 --port。以浏览器地址为准。 */}
          {String(window.location.port || settings.port || '-')}
        </Typography>
        <Typography variant="body2">{t('system_settings_batch_size')}{String(settings.batchSize ?? settings.batch_size ?? '-')}{t('system_settings_chars_unit')}</Typography>
      </Paper>
      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_paths_title')}</Typography>
        {Object.entries(paths).map(([k, v]) => (
          <Typography key={k} variant="body2" sx={{ fontSize: 12, fontFamily: 'monospace' }}>{k}: {String(v)}</Typography>
        ))}
      </Paper>
      <Paper sx={{ p: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('system_settings_env_title')}</Typography>
        {Object.entries(env).map(([k, v]) => (
          <Typography key={k} variant="body2" sx={{ fontSize: 12, fontFamily: 'monospace' }}>
            {k}: {v ? String(v) : t('system_settings_env_unset')}
          </Typography>
        ))}
      </Paper>
      <Alert severity="info" sx={{ mt: 2 }}>
        {t('system_settings_notice')}
      </Alert>
      <Box sx={{ mt: 2, display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <Button variant="contained" size="small" onClick={() => setWorkbench?.('settings' as never)} data-testid="go-settings-btn">
          {t('system_settings_go_edit', '去设置页修改')}
        </Button>
        <Typography variant="caption" color="text.secondary">
          {t('system_settings_go_hint', '阈值与写作偏好请在“设置”中修改，此处仅展示。')}
        </Typography>
      </Box>
    </Box>
  )
}

