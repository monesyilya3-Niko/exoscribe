// 管理员系统工作台：登录门禁 / 仪表盘 / 书库管理 / 资产管理 / 操作日志 / 安全设置。
import { useState, useEffect, useCallback, useRef } from 'react'
import Box from '@mui/material/Box'
import ContextHelpButton from './ContextHelpButton'
import Tabs from '@mui/material/Tabs'
import Tab from '@mui/material/Tab'
import Typography from '@mui/material/Typography'
import Button from '@mui/material/Button'
import Paper from '@mui/material/Paper'
import Alert from '@mui/material/Alert'
import CircularProgress from '@mui/material/CircularProgress'
import Chip from '@mui/material/Chip'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import TextField from '@mui/material/TextField'
import Dialog from '@mui/material/Dialog'
import DialogTitle from '@mui/material/DialogTitle'
import DialogContent from '@mui/material/DialogContent'
import DialogContentText from '@mui/material/DialogContentText'
import DialogActions from '@mui/material/DialogActions'
import Grid from '@mui/material/Grid'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Select from '@mui/material/Select'
import MenuItem from '@mui/material/MenuItem'
import FormControl from '@mui/material/FormControl'
import InputLabel from '@mui/material/InputLabel'
import LogoutIcon from '@mui/icons-material/Logout'
import {
  adminApi,
  friendlyError,
  onAdminUnauthorized,
  ApiError,
  type AdminDashboard,
  type AdminBookSummary,
  type AdminAuditEntry,
  type AdminSession,
} from '../api/client'
import { ink, fadeUp } from '../ink'
import LockOutlinedIcon from '@mui/icons-material/LockOutlined'
import { useI18n } from '../state/I18nContext'
import { useAppOptional, ADMIN_SESSION_HINT } from '../state/AppContext'
import { writeStorage, removeStorage } from '../safeStorage'

function fmtSize(bytes: number): string {
  if (!bytes) return '0 B'
  if (bytes > 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  if (bytes > 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function fmtUptime(seconds: number, t?: (k: string, fb?: string) => string): string {
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  if (h > 0) {
    return t
      ? t('admin_uptime_hours_mins', `${h} 小时 ${m} 分`).replace('{h}', String(h)).replace('{m}', String(m))
      : `${h} 小时 ${m} 分`
  }
  return t ? t('admin_uptime_mins', `${m} 分钟`).replace('{m}', String(m)) : `${m} 分钟`
}

export default function AdminWorkbench() {
  const appCtx = useAppOptional()
  const refreshAdmin = appCtx?.refreshAdmin
  const [me, setMe] = useState<{ username: string } | null>(null)
  const [checking, setChecking] = useState(true)
  const [forceChangePw, setForceChangePw] = useState(false)

  const checkMe = useCallback(async () => {
    setChecking(true)
    try {
      const r = await adminApi.me()
      setMe({ username: r.username })
      writeStorage(ADMIN_SESSION_HINT, '1')
      // 刷新页面后恢复强制改密状态（后端 /api/admin/me 返回 mustChangePassword）
      setForceChangePw(!!r.mustChangePassword)
    } catch {
      setMe(null)
      setForceChangePw(false)
      removeStorage(ADMIN_SESSION_HINT)
    } finally {
      setChecking(false)
    }
  }, [])

  useEffect(() => { checkMe() }, [checkMe])

  // 会话失效（401）自动回登录页并同步全局导航可见性
  useEffect(() => {
    onAdminUnauthorized(() => {
      // 2026-11-23 P0：这里不能再调 refreshAdmin（它内部就是 /admin/me），
      // 否则 401 回调会自我触发成无限循环。只把本组件退回登录表单；
      // 全局导航的 admin 可见性会在下一次正常刷新时收敛。
      setMe(null)
      setForceChangePw(false)
      removeStorage(ADMIN_SESSION_HINT)
    })
    return () => onAdminUnauthorized(null)
  }, [])

  if (checking) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100%' }}>
        <CircularProgress />
      </Box>
    )
  }

  if (!me) {
    return (
      <LoginForm
        onDone={(mustChange) => {
          void checkMe()
          void refreshAdmin?.()
          if (mustChange) setForceChangePw(true)
        }}
      />
    )
  }
  return (
    <AdminPanels
      username={me.username}
      onLogout={() => {
        setMe(null)
        removeStorage(ADMIN_SESSION_HINT)
        void refreshAdmin?.()
      }}
      forceChangePw={forceChangePw}
    />
  )
}

// ---------------------------------------------------------------------------
// 登录
// ---------------------------------------------------------------------------

function LoginForm({ onDone }: { onDone: (mustChange: boolean) => void }) {
  const { t } = useI18n()
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    setError('')
    setBusy(true)
    try {
      const r = await adminApi.login(username.trim(), password)
      onDone(!!r.mustChangePassword)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Box sx={{
      display: 'flex', justifyContent: 'center', alignItems: 'center',
      minHeight: '100%', p: 3,
      background: (theme) => theme.palette.mode === 'dark' ? ink.night : ink.bg,
    }}>
      <Paper sx={{ p: 0, width: 400, overflow: 'hidden', ...fadeUp }}>
        {/* 顶部装饰条 */}
        <Box sx={{
          height: 96,
          background: ink.primary,
          display: 'flex', alignItems: 'center', px: 4, gap: 2,
        }}>
          <Box sx={{
            width: 48, height: 48, borderRadius: 3,
            background: 'rgba(255,255,255,0.14)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
          }}>
            <LockOutlinedIcon sx={{ color: '#fff', fontSize: 26 }} />
          </Box>
          <Box>
            <Typography variant="h6" sx={{ color: '#fff', fontWeight: 700, letterSpacing: '0.1em' }}>
              {t('admin_title', '管理后台')}
            </Typography>
            <Typography variant="caption" sx={{ color: 'rgba(255,255,255,0.65)', letterSpacing: '0.2em' }}>
              {t('admin_subtitle', 'ADMIN CONSOLE')}
            </Typography>
          </Box>
        </Box>
        <Box sx={{ p: 4 }}>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 3, lineHeight: 1.7 }}>
            {t('admin_login_notice', '后台管理仅限本机访问。首次启动的初始密码见数据目录下的 admin-初始密码.txt（改密后自动删除）。')}
          </Typography>
          {error && <Alert severity="error" sx={{ mb: 2, borderRadius: 2 }}>{error}</Alert>}
          <TextField
            fullWidth label={t('admin_username', '用户名')} value={username} disabled={busy}
            onChange={(e) => setUsername(e.target.value)} sx={{ mb: 2 }}
            autoComplete="username" variant="outlined"
          />
          <TextField
            fullWidth label={t('admin_password', '密码')} type="password" value={password} disabled={busy}
            onChange={(e) => setPassword(e.target.value)} autoComplete="current-password"
            onKeyDown={(e) => { if (e.key === 'Enter') submit() }} sx={{ mb: 3 }}
            variant="outlined"
          />
          <Button
            fullWidth variant="contained" size="large"
            disabled={busy || !password} onClick={submit}
            sx={{ borderRadius: 2.5, py: 1.4, fontSize: 15 }}
          >
            {busy ? t('admin_logging_in', '登录中…') : t('admin_login_btn', '登 录')}
          </Button>
        </Box>
      </Paper>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 管理面板
// ---------------------------------------------------------------------------

function AdminPanels({ username, onLogout, forceChangePw }: {
  username: string
  onLogout: () => void
  forceChangePw: boolean
}) {
  const { t } = useI18n()
  // 首次登录强制改密：锁定在安全设置页，其他 Tab 禁用
  const [tab, setTab] = useState(forceChangePw ? 5 : 0)
  useEffect(() => { if (forceChangePw) setTab(5) }, [forceChangePw])

  const logout = async () => {
    try { await adminApi.logout() } finally { onLogout() }
  }

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {forceChangePw && (
        <Alert severity="warning" sx={{ borderRadius: 0 }}>
          {t('admin_force_change_notice', '首次登录请立即修改初始密码，修改完成前其他功能不可用。')}
        </Alert>
      )}
      <Box sx={{ display: 'flex', alignItems: 'center', borderBottom: 1, borderColor: 'divider', pr: 2 }}>
        <Tabs value={tab} onChange={(_, v) => { if (!forceChangePw) setTab(v) }} sx={{ px: 2, flex: 1 }}>
          <Tab label={t('admin_tab_dashboard', '仪表盘')} disabled={forceChangePw} />
          <Tab label={t('admin_tab_books', '书库管理')} disabled={forceChangePw} />
          <Tab label={t('admin_tab_assets', '资产管理')} disabled={forceChangePw} />
          <Tab label={t('admin_tab_audit', '操作日志')} disabled={forceChangePw} />
          <Tab label={t('admin_tab_sessions', '会话管理')} disabled={forceChangePw} />
          <Tab label={t('admin_tab_security', '安全设置')} />
        </Tabs>
        <Chip label={username} size="small" sx={{ mr: 1 }} />
        <Button size="small" startIcon={<LogoutIcon />} onClick={logout}>{t('admin_logout', '退出')}</Button>
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 2 }}>
        {tab === 0 && <DashboardPanel />}
        {tab === 1 && <BooksPanel />}
        {tab === 2 && <AssetsPanel />}
        {tab === 3 && <AuditPanel />}
        {tab === 4 && <SessionsPanel />}
        {tab === 5 && <SecurityPanel onLogout={onLogout} />}
      </Box>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 仪表盘
// ---------------------------------------------------------------------------

function DashboardPanel() {
  const { t } = useI18n()
  const [data, setData] = useState<AdminDashboard | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setData(await adminApi.dashboard())
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  if (loading) return <CircularProgress />
  if (error) return <Alert severity="error">{error}</Alert>
  if (!data) return null

  const cards = [
    {
      label: t('admin_dash_books', '书籍'),
      value: String(data.books.total),
      sub: data.books.analyzing > 0
        ? `${data.books.analyzing} ${t('admin_dash_analyzing', '本分析中')}`
        : t('admin_dash_idle', '全部空闲'),
    },
    {
      label: t('admin_dash_assets', '资产'),
      value: String(data.assetsTotal),
      sub: Object.entries(data.assetsByKind).map(([k, v]) => `${k} ${v}`).join(' · ') || '—',
    },
    {
      label: t('admin_dash_reports', '报告'),
      value: String(data.reportsTotal),
      sub: t('admin_dash_reports_sub', '拆书/笔法报告'),
    },
    {
      label: t('admin_dash_disk_usage', '数据占用'),
      value: fmtSize(data.diskTotalBytes),
      sub: `${t('admin_dash_uptime', '运行')} ${fmtUptime(data.uptimeSeconds, t)}`,
    },
  ]

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
        <Typography variant="h6">{t('admin_dash_title', '系统仪表盘')}</Typography>
        <Box sx={{ display: 'flex', gap: 1, alignItems: 'center' }}>
          <ContextHelpButton guideKey="admin" title={t('admin_help_guide', '查看管理后台指南')} />
          <Chip size="small" label={`v${data.version}`} />
          <Chip size="small" label={`Python ${data.python}`} />
          <Button variant="outlined" size="small" onClick={load}>{t('admin_refresh', '刷新')}</Button>
        </Box>
      </Box>
      <Grid container spacing={2} sx={{ mb: 2 }}>
        {cards.map((c) => (
          <Grid item xs={6} md={3} key={c.label}>
            <Card>
              <CardContent>
                <Typography variant="caption" color="text.secondary">{c.label}</Typography>
                <Typography variant="h5">{c.value}</Typography>
                <Typography variant="caption" color="text.secondary" noWrap title={c.sub}>{c.sub}</Typography>
              </CardContent>
            </Card>
          </Grid>
        ))}
      </Grid>
      <Paper sx={{ p: 2, mb: 2 }}>
        <Typography variant="subtitle2" gutterBottom>{t('admin_dash_disk_breakdown', '磁盘占用')}</Typography>
        {Object.entries(data.diskBytes).map(([k, v]) => (
          <Box key={k} sx={{ display: 'flex', justifyContent: 'space-between', py: 0.5 }}>
            <Typography variant="body2" color="text.secondary">{k}/</Typography>
            <Typography variant="body2">{fmtSize(v)}</Typography>
          </Box>
        ))}
      </Paper>
      {data.books.items.length > 0 && (
        <Paper sx={{ p: 2, mb: 2 }}>
          <Typography variant="subtitle2" gutterBottom>{t('admin_dash_recent_books', '最近书籍')}</Typography>
          {data.books.items.map((b) => (
            <Box key={b.bookId} sx={{ display: 'flex', justifyContent: 'space-between', py: 0.5 }}>
              <Typography variant="body2">{b.title}</Typography>
              <Typography variant="body2" color="text.secondary">
                {b.totalChapters} {t('admin_dash_chapters_suffix', '章')} · {b.status}
              </Typography>
            </Box>
          ))}
        </Paper>
      )}
      {data.recentAudit && data.recentAudit.length > 0 && (
        <Paper sx={{ p: 2 }}>
          <Typography variant="subtitle2" gutterBottom>{t('admin_dash_recent_ops', '最近操作')}</Typography>
          {data.recentAudit.map((e, i) => (
            <Box key={i} sx={{ display: 'flex', gap: 1, py: 0.5, alignItems: 'center' }}>
              <Chip size="small" label={e.action} sx={{ maxWidth: 180 }} />
              <Typography variant="body2" color="text.secondary" noWrap sx={{ flex: 1 }} title={e.detail}>
                {e.username} · {e.detail}
              </Typography>
              <Typography variant="caption" color="text.secondary" sx={{ whiteSpace: 'nowrap' }}>{e.ts}</Typography>
            </Box>
          ))}
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 书库管理
// ---------------------------------------------------------------------------

function BooksPanel() {
  const { t } = useI18n()
  const [books, setBooks] = useState<AdminBookSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirm, setConfirm] = useState<AdminBookSummary | null>(null)
  const [deleting, setDeleting] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setBooks(await adminApi.books())
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const doDelete = async () => {
    if (!confirm) return
    setDeleting(true)
    try {
      const r = await adminApi.deleteBook(confirm.bookId)
      if (r.status === 'partial') {
        const tmpl = t('admin_books_partial_delete', '《{title}》删除不完全，残留需手动清理：{warnings}')
        setError(tmpl.replace('{title}', confirm.title).replace('{warnings}', r.warnings.join('；')))
      } else {
        const tmpl = t('admin_books_delete_success', '已删除《{title}》，清理：{removed}')
        setNotice(tmpl.replace('{title}', confirm.title).replace('{removed}', r.removed.join('、')))
      }
      setConfirm(null)
      load()
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setDeleting(false)
    }
  }

  if (loading) return <CircularProgress />

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
        <Typography variant="h6">
          {t('admin_books_title', '书库管理')}（{books.length} {t('admin_books_count_suffix', '本')}）
        </Typography>
        <Button variant="outlined" size="small" onClick={load}>{t('admin_refresh', '刷新')}</Button>
      </Box>
      {notice && <Alert severity="success" sx={{ mb: 2 }} onClose={() => setNotice('')}>{notice}</Alert>}
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      <Paper>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>{t('admin_col_book_title', '书名')}</TableCell>
              <TableCell>{t('admin_col_chapters', '章节')}</TableCell>
              <TableCell>{t('admin_col_status', '状态')}</TableCell>
              <TableCell align="right">{t('admin_col_actions', '操作')}</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {books.map((b) => (
              <TableRow key={b.bookId}>
                <TableCell>{b.title}</TableCell>
                <TableCell>{b.totalChapters}</TableCell>
                <TableCell>
                  <Chip size="small" label={b.status}
                    color={b.status === 'analyzing' ? 'warning' : 'default'} />
                </TableCell>
                <TableCell align="right">
                  {/* 2026-11-23：后端分析中的状态是 running/paused，旧实现只认
                      'analyzing'，删除按钮在实时分析时仍可点，确认后 409 被弹窗遮住。 */}
                  <Button
                    size="small" color="error"
                    disabled={b.status === 'analyzing' || b.status === 'running' || b.status === 'paused'}
                    title={(b.status === 'analyzing' || b.status === 'running' || b.status === 'paused')
                      ? t('admin_books_delete_analyzing_tip', '分析中的书籍不可删除')
                      : t('admin_books_delete_tip', '删除本书全部数据')}
                    onClick={() => setConfirm(b)}
                  >
                    {t('admin_books_delete_btn', '删除')}
                  </Button>
                </TableCell>
              </TableRow>
            ))}
            {books.length === 0 && (
              <TableRow><TableCell colSpan={4} align="center" sx={{ color: 'text.secondary', py: 3 }}>
                {t('admin_books_empty', '暂无书籍')}
              </TableCell></TableRow>
            )}
          </TableBody>
        </Table>
      </Paper>
      <Dialog open={!!confirm} onClose={() => setConfirm(null)}>
        <DialogTitle>{t('admin_books_dialog_title', '确认删除')}</DialogTitle>
        <DialogContent>
          <DialogContentText>
            {t('admin_books_dialog_desc', '将彻底删除《{title}》的状态文件、原文、分析资产与数据库记录，此操作不可恢复。继续吗？').replace('{title}', confirm?.title || '')}
          </DialogContentText>
          {error && <Alert severity="error" sx={{ mt: 1.5 }}>{error}</Alert>}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirm(null)} disabled={deleting}>{t('admin_cancel', '取消')}</Button>
          <Button color="error" onClick={doDelete} disabled={deleting}>
            {deleting ? t('admin_deleting', '删除中…') : t('admin_confirm_delete', '确认删除')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 资产管理
// ---------------------------------------------------------------------------

// 必须与后端 asset_index.ASSET_KINDS 完全一致（2026-11-05）。
// 原值 'voice_card' / 'genre_prose_card' 不在白名单里，选中即 400
// 「未知资产类型」——界面上整块变红色错误；'report' 虽能过但是虚拟 kind，
// 恒为 0 条。
const ASSET_KINDS = ['', 'voice', 'structure', 'commercial', 'craft',
                     'genre_pack', 'prose_card', 'distilled', 'trope']

function AssetsPanel() {
  const { t } = useI18n()
  const [kind, setKind] = useState('')
  const [items, setItems] = useState<{ id: string; name: string; kind: string }[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const getKindLabel = (k: string) => {
    switch (k) {
      case '': return t('admin_assets_kind_all', '全部')
      case 'voice':
      case 'voice_card': return t('admin_assets_kind_voice_card', '声线卡')
      case 'structure': return t('admin_assets_kind_structure', '结构观测')
      case 'commercial': return t('admin_assets_kind_commercial', '商业观测')
      case 'craft': return t('admin_assets_kind_craft', '笔法卡')
      case 'genre_pack': return t('admin_assets_kind_genre_pack', '题材包')
      case 'prose_card':
      case 'genre_prose_card': return t('admin_assets_kind_genre_prose_card', '题材文风卡')
      case 'distilled': return t('admin_assets_kind_distilled', '蒸馏规则')
      case 'trope': return t('admin_assets_kind_trope', '桥段')
      case 'book': return t('admin_assets_kind_book', '书籍（语料）')
      case 'prose_card_index': return t('admin_assets_kind_prose_card_index', '题材文风卡索引')
      case 'report': return t('admin_assets_kind_report', '报告')
      default: return k
    }
  }

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const r = await adminApi.assets(kind || undefined)
      setItems((r.items as { id: string; name: string; kind: string }[]) || [])
      setTotal(r.total || 0)
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }, [kind])

  useEffect(() => { load() }, [load])

  const del = async (itemKind: string, id: string, name: string) => {
    // 2026-11-23：界面没有回收站/恢复入口，不能再承诺“移入回收站”。
    const confirmMsg = t('admin_assets_delete_confirm', '删除资产「{name}」？此操作无法在界面撤销。').replace('{name}', name)
    if (!window.confirm(confirmMsg)) return
    try {
      await adminApi.deleteAsset(itemKind, id)
      setNotice(t('admin_assets_delete_success', '已删除资产「{name}」').replace('{name}', name))
      load()
    } catch (e) {
      setError(friendlyError(e))
    }
  }

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
        <Typography variant="h6">
          {t('admin_assets_title', '资产管理')}（{total}）
        </Typography>
        <Box sx={{ display: 'flex', gap: 1 }}>
          <FormControl size="small" sx={{ minWidth: 130 }}>
            <InputLabel id="admin-asset-kind-label">{t('admin_assets_filter_kind', '类型')}</InputLabel>
            <Select labelId="admin-asset-kind-label" value={kind} label={t('admin_assets_filter_kind', '类型')} onChange={(e) => setKind(e.target.value)}>
              {ASSET_KINDS.map((k) => (
                <MenuItem key={k} value={k}>{getKindLabel(k)}</MenuItem>
              ))}
            </Select>
          </FormControl>
          <Button variant="outlined" size="small" onClick={load}>{t('admin_refresh', '刷新')}</Button>
        </Box>
      </Box>
      {notice && <Alert severity="success" sx={{ mb: 2 }} onClose={() => setNotice('')}>{notice}</Alert>}
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {loading ? <CircularProgress /> : (
        <Paper>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t('admin_col_name', '名称')}</TableCell>
                <TableCell>{t('admin_col_kind', '类型')}</TableCell>
                <TableCell align="right">{t('admin_col_actions', '操作')}</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {items.map((it) => (
                <TableRow key={it.id}>
                  <TableCell>{it.name}</TableCell>
                  <TableCell>
                    <Chip size="small" label={getKindLabel(it.kind)} />
                  </TableCell>
                  <TableCell align="right">
                    {/* 2026-11-23：book/report/prose_card_index 是虚拟资产行，没有
                        可删除的资产文件；旧实现按钮可点但必然 404，看起来像坏按钮。 */}
                    {(() => {
                      const virtual = it.kind === 'book' || it.kind === 'report'
                        || it.kind === 'prose_card_index'
                      return (
                        <Button
                          size="small"
                          color="error"
                          disabled={virtual}
                          title={virtual
                            ? t('admin_assets_delete_virtual_tip', '该行由书籍/报告索引派生，请在对应页面管理')
                            : undefined}
                          onClick={() => del(it.kind, it.id, it.name)}
                        >
                          {t('admin_books_delete_btn', '删除')}
                        </Button>
                      )
                    })()}
                  </TableCell>
                </TableRow>
              ))}
              {items.length === 0 && (
                <TableRow><TableCell colSpan={3} align="center" sx={{ color: 'text.secondary', py: 3 }}>
                  {t('admin_assets_empty', '暂无资产')}
                </TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 操作日志
// ---------------------------------------------------------------------------

function AuditPanel() {
  const { t } = useI18n()
  const [entries, setEntries] = useState<AdminAuditEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filterAction, setFilterAction] = useState('')
  const [filterUser, setFilterUser] = useState('')
  // 已应用的过滤条件（避免每敲一个字母就发请求）
  const [applied, setApplied] = useState({ action: '', user: '' })

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setEntries(await adminApi.audit(200, applied.action.trim(), applied.user.trim()))
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }, [applied])

  useEffect(() => { load() }, [load])

  const applyFilter = () => setApplied({ action: filterAction, user: filterUser })
  const clearFilter = () => {
    setFilterAction(''); setFilterUser('')
    setApplied({ action: '', user: '' })
  }

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
        <Typography variant="h6">{t('admin_audit_title', '操作日志（最近 200 条）')}</Typography>
        <Button variant="outlined" size="small" onClick={load}>{t('admin_refresh', '刷新')}</Button>
      </Box>
      <Box sx={{ display: 'flex', gap: 2, mb: 2 }}>
        <TextField size="small" label={t('admin_audit_filter_action', '按动作过滤')} placeholder={t('admin_audit_filter_action_ph', '如 admin.login')}
          value={filterAction} onChange={e => setFilterAction(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') applyFilter() }} sx={{ width: 220 }} />
        <TextField size="small" label={t('admin_audit_filter_user', '按用户过滤')} placeholder={t('admin_audit_filter_user_ph', '如 admin')}
          value={filterUser} onChange={e => setFilterUser(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') applyFilter() }} sx={{ width: 180 }} />
        <Button variant="outlined" size="small" onClick={applyFilter}>{t('admin_audit_filter_btn', '筛选')}</Button>
        {(applied.action || applied.user) && (
          <Button size="small" onClick={clearFilter}>{t('admin_audit_clear_btn', '清除')}</Button>
        )}
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {loading ? <CircularProgress /> : (
        <Paper>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t('admin_col_time', '时间')}</TableCell>
                <TableCell>{t('admin_col_user', '用户')}</TableCell>
                <TableCell>{t('admin_col_ip', 'IP')}</TableCell>
                <TableCell>{t('admin_col_action', '动作')}</TableCell>
                <TableCell>{t('admin_col_detail', '详情')}</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {entries.map((e, i) => (
                <TableRow key={i}>
                  <TableCell sx={{ whiteSpace: 'nowrap' }}>{e.ts}</TableCell>
                  <TableCell>{e.username}</TableCell>
                  <TableCell>{e.ip}</TableCell>
                  <TableCell><Chip size="small" label={e.action} /></TableCell>
                  <TableCell sx={{ maxWidth: 360, overflow: 'hidden', textOverflow: 'ellipsis' }}
                    title={e.detail}>{e.detail}</TableCell>
                </TableRow>
              ))}
              {entries.length === 0 && (
                <TableRow><TableCell colSpan={5} align="center" sx={{ color: 'text.secondary', py: 3 }}>
                  {t('admin_audit_empty', '暂无日志')}
                </TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 会话管理
// ---------------------------------------------------------------------------

function SessionsPanel() {
  const { t } = useI18n()
  const [sessions, setSessions] = useState<AdminSession[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setSessions(await adminApi.sessions())
    } catch (e) {
      setError(friendlyError(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const revoke = async (id: string, isCurrent: boolean) => {
    if (isCurrent) {
      if (!window.confirm(t('admin_sessions_revoke_current_confirm', '这是你当前正在使用的会话！吊销后你将立即被登出。确定继续吗？'))) return
    } else if (!window.confirm(t('admin_sessions_revoke_confirm', '确定吊销会话 {id}？该会话将立即失效。').replace('{id}', id))) {
      return
    }
    try {
      await adminApi.revokeSession(id)
      load()
    } catch (e) {
      setError(friendlyError(e))
    }
  }

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
        <Typography variant="h6">
          {t('admin_sessions_title', '在线会话')}（{sessions.length}）
        </Typography>
        <Button variant="outlined" size="small" onClick={load}>{t('admin_refresh', '刷新')}</Button>
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {loading ? <CircularProgress /> : (
        <Paper>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t('admin_col_session_id', '会话 ID（前缀）')}</TableCell>
                <TableCell>{t('admin_col_user', '用户')}</TableCell>
                <TableCell>{t('admin_col_ip', 'IP')}</TableCell>
                <TableCell>{t('admin_col_created_at', '创建时间')}</TableCell>
                <TableCell>{t('admin_col_expires_at', '过期时间')}</TableCell>
                <TableCell>{t('admin_col_actions', '操作')}</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {sessions.map(s => (
                <TableRow key={s.id} sx={s.current ? { backgroundColor: 'action.selected' } : undefined}>
                  <TableCell sx={{ fontFamily: 'monospace' }}>
                    {s.id}
                    {s.current && <Chip size="small" label={t('admin_session_current', '当前')} color="primary" sx={{ ml: 1 }} />}
                  </TableCell>
                  <TableCell>{s.username}</TableCell>
                  <TableCell>{s.ip}</TableCell>
                  <TableCell sx={{ whiteSpace: 'nowrap' }}>{s.createdAt}</TableCell>
                  <TableCell sx={{ whiteSpace: 'nowrap' }}>{s.expiresAt}</TableCell>
                  <TableCell>
                    <Button size="small" color="warning" onClick={() => revoke(s.id, !!s.current)}>
                      {t('admin_session_revoke_btn', '吊销')}
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
              {sessions.length === 0 && (
                <TableRow><TableCell colSpan={6} align="center" sx={{ color: 'text.secondary', py: 3 }}>
                  {t('admin_sessions_empty', '无在线会话')}
                </TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </Paper>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------
// 安全设置
// ---------------------------------------------------------------------------

function SecurityPanel({ onLogout }: {
  onLogout: () => void
}) {
  const { t } = useI18n()
  const [oldPw, setOldPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [newPw2, setNewPw2] = useState('')
  const [error, setError] = useState('')
  const [ok, setOk] = useState('')
  const [busy, setBusy] = useState(false)
  const logoutTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    return () => {
      if (logoutTimerRef.current) clearTimeout(logoutTimerRef.current)
    }
  }, [])

  const submit = async () => {
    setError('')
    setOk('')
    if (newPw !== newPw2) { setError(t('admin_sec_mismatch', '两次输入的新密码不一致')); return }
    if (newPw.length < 8) { setError(t('admin_sec_min_length', '新密码至少 8 位')); return }
    setBusy(true)
    try {
      await adminApi.changePassword(oldPw, newPw)
      setOk(t('admin_sec_success', '密码已修改，历史会话已吊销，请重新登录。'))
      setOldPw(''); setNewPw(''); setNewPw2('')
      if (logoutTimerRef.current) clearTimeout(logoutTimerRef.current)
      // 2026-11-25 实测缺陷：原来先调 onPasswordChanged（= 解除强制改密），
      // 1.5 秒后才 onLogout。这段窗口里 5 个页签已重新可点，但后端会话
      // 已在改密时被吊销——用户点任何页签都会 401。管理后台应当改完就立刻
      // 退出回登录页，不给这段"看起来能用、点了全报错"的窗口。
      logoutTimerRef.current = setTimeout(onLogout, 800)
    } catch (e) {
      if (e instanceof ApiError && e.code === 401) {
        // 会话被吊销属于正常流程
        onLogout()
        return
      }
      setError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Box sx={{ maxWidth: 480 }}>
      <Typography variant="h6" gutterBottom>{t('admin_sec_title', '修改密码')}</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        {t('admin_sec_subtitle', '修改后所有已登录会话立即失效，需要重新登录。')}
      </Typography>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {ok && <Alert severity="success" sx={{ mb: 2 }}>{ok}</Alert>}
      <TextField fullWidth label={t('admin_sec_old_pw', '原密码')} type="password" value={oldPw} disabled={busy}
        onChange={(e) => setOldPw(e.target.value)} sx={{ mb: 2 }} autoComplete="current-password" />
      <TextField fullWidth label={t('admin_sec_new_pw', '新密码（至少 8 位）')} type="password" value={newPw} disabled={busy}
        onChange={(e) => setNewPw(e.target.value)} sx={{ mb: 2 }} autoComplete="new-password" />
      <TextField fullWidth label={t('admin_sec_confirm_pw', '确认新密码')} type="password" value={newPw2} disabled={busy}
        onChange={(e) => setNewPw2(e.target.value)} sx={{ mb: 2 }} autoComplete="new-password"
        onKeyDown={(e) => { if (e.key === 'Enter') submit() }} />
      <Button variant="contained" disabled={busy || !oldPw || !newPw} onClick={submit}>
        {busy ? t('admin_sec_submitting', '提交中…') : t('admin_sec_submit_btn', '修改密码')}
      </Button>
      <Paper sx={{ p: 2, mt: 3 }}>
        <Typography variant="subtitle2" gutterBottom>{t('admin_sec_specs_title', '安全说明')}</Typography>
        <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: 'pre-line' }}>
          {t('admin_sec_specs_item1', '· 密码经 PBKDF2-HMAC-SHA256（20 万轮）加盐哈希存储，服务端不保存明文')}{'\n'}
          {t('admin_sec_specs_item2', '· 会话 Cookie 为 HttpOnly，有效期 12 小时')}{'\n'}
          {t('admin_sec_specs_item3', '· 连续 5 次登录失败将锁定 IP 5 分钟')}{'\n'}
          {t('admin_sec_specs_item4', '· 所有管理操作记入审计日志')}
        </Typography>
      </Paper>
    </Box>
  )
}
