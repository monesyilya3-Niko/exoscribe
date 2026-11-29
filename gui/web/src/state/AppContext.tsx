// 全局状态 Context：书/章节/批次/任务进度 + 工作台/资产索引缓存。
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { Book, BookResults, Chapter, Overview, ProgressEvent, StatusInfo } from '../types'
import type { WorkbenchKey } from '../layout/WorkbenchNav'
import * as api from '../api/client'
import { systemApi, adminApi, friendlyError } from '../api/client'
import { readStorage, removeStorage } from '../safeStorage'

/** 管理员会话提示（仅表示"可能已登录"，用于避免每次页面加载都打 401 探测）。 */
export const ADMIN_SESSION_HINT = 'novellab.admin.session'

interface AppState {
  // 当前导入的书
  book: Book | null
  // 当前选中的章节索引（1 起）
  selectedChapter: number | null
  // 当前章节全文（含批次）
  currentChapter: Chapter | null
  // 任务状态
  status: StatusInfo | null
  // 进度事件（最近一次）
  lastEvent: ProgressEvent | null
  // 各批次状态映射（key = c{ch}-b{batch}）
  batchStates: Record<string, { status: string; asset?: string }>

  // 阶段一：工作台 + 概览 + 拆书结果缓存
  workbench: WorkbenchKey
  setWorkbench: (k: WorkbenchKey) => void
  // 帮助中心定向跳转：openHelp 直接打开帮助中心并定位到指定页签/指南
  helpRequest: { tab: 'start' | 'glossary' | 'guides' | 'faq', anchor: string | null, nonce: number } | null
  openHelp: (tab: 'start' | 'glossary' | 'guides' | 'faq', anchor?: string | null) => void
  overview: Overview | null
  refreshOverview: () => Promise<void>
  bookResults: BookResults | null
  loadBookResults: (bookId: string) => Promise<void>
  refreshBookResults: () => Promise<void>

  // 初始化错误（P1-F8：不再静默吞错，UI 可展示）
  initError: string | null

  // 系统设置阈值（P1-F3/F4：QC 合格线/写书目标分统一口径，不再硬编码）
  qualityPassLine: number
  consistencyTarget: number
  // 设置页保存后刷新阈值（避免 QC/写作面板沿用旧值直到整页刷新）
  refreshThresholds: () => Promise<void>

  // 管理员可见性（AppContext 探测 admin/me；默认隐藏，登录后可见）
  isAdmin: boolean
  refreshAdmin: () => Promise<void>

  // actions
  importBook: (path: string) => Promise<void>
  uploadBook: (file: File) => Promise<void>
  importSampleBook: (name: string) => Promise<void>
  /** 切换到已导入的某本书（2026-11-05）：书单列表此前只有展示，点不动 */
  openBook: (bookId: string) => Promise<void>
  selectChapter: (idx: number) => Promise<void>
  refreshStatus: () => Promise<void>
  startAnalysis: (genre: string) => Promise<void>
  runFullAnalysis: (genre: string) => Promise<{ preflightWarning?: string } | void>
  pauseAnalysis: () => Promise<void>
  resumeAnalysis: (genre?: string) => Promise<void>
  retryFailed: () => Promise<void>
}

const AppContext = createContext<AppState | null>(null)

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [book, setBook] = useState<Book | null>(null)
  const [selectedChapter, setSelectedChapter] = useState<number | null>(null)
  const [currentChapter, setCurrentChapter] = useState<Chapter | null>(null)
  const [status, setStatus] = useState<StatusInfo | null>(null)
  const [lastEvent, setLastEvent] = useState<ProgressEvent | null>(null)
  const [batchStates, setBatchStates] = useState<Record<string, { status: string; asset?: string }>>({})
  const [initError, setInitError] = useState<string | null>(null)
  const [qualityPassLine, setQualityPassLine] = useState(75)
  const [consistencyTarget, setConsistencyTarget] = useState(90)
  const [isAdmin, setIsAdmin] = useState(false)

  // 阶段一新增状态。
  const [workbench, setWorkbench] = useState<WorkbenchKey>('home')
  const [overview, setOverview] = useState<Overview | null>(null)
  const [bookResults, setBookResults] = useState<BookResults | null>(null)
  // 帮助中心定向跳转（nonce 保证重复打开同一指南也能触发重新定位）。
  const [helpRequest, setHelpRequest] = useState<{ tab: 'start' | 'glossary' | 'guides' | 'faq', anchor: string | null, nonce: number } | null>(null)
  const helpNonce = useRef(0)
  const openHelp = useCallback((tab: 'start' | 'glossary' | 'guides' | 'faq', anchor?: string | null) => {
    helpNonce.current += 1
    setHelpRequest({ tab, anchor: anchor ?? null, nonce: helpNonce.current })
    setWorkbench('help')
  }, [])

  const bookIdRef = useRef<string | null>(null)

  const refreshStatus = useCallback(async () => {
    const s = await api.getStatus(bookIdRef.current ?? undefined)
    setStatus(s)
    // 2026-11-23：一次章节读取失败曾让「初始化失败」红条永久挂在所有页面。
    // 只要状态刷新成功，就说明服务可用，清掉旧错误。
    setInitError(null)
    if (s.bookId) bookIdRef.current = s.bookId
    // 2026-11-23：刷新页面/SSE 断档后，批次矩阵必须从 /api/status 的快照恢复。
    // 旧实现只靠 SSE 事件累积，刷新后所有批变回 pending（顶栏却不一致）。
    if (s.chapterStates) {
      const restored: Record<string, { status: string; asset?: string }> = {}
      for (const [key, val] of Object.entries(s.chapterStates)) {
        restored[key] = val.asset
          ? { status: val.status, asset: val.asset }
          : { status: val.status }
      }
      setBatchStates(restored)
    }
  }, [])

  const refreshOverview = useCallback(async () => {
    const ov = await api.getOverview()
    setOverview(ov)
  }, [])

  // 竞态守卫：只让最后一次请求的响应写入全局 bookResults / currentChapter
  const bookResultsSeq = useRef(0)
  const selectChapterSeq = useRef(0)
  const loadBookResults = useCallback(async (bookId: string) => {
    const seq = ++bookResultsSeq.current
    const r = await api.getBookResults(bookId)
    if (seq === bookResultsSeq.current) setBookResults(r)
  }, [])

  const refreshBookResults = useCallback(async () => {
    const bid = bookIdRef.current
    if (!bid) return
    try {
      await loadBookResults(bid)
    } catch {
      // 无结果时静默（前端显示空态）。
    }
  }, [loadBookResults])

  // 订阅 SSE 进度。
  useEffect(() => {
    const close = api.subscribeEvents(bookIdRef.current, (e) => {
      // 忽略按 task_id 派发的写作/质检任务事件，避免异构进度污染拆书状态
      if (e.taskId || e.taskType) return
      // 忽略非当前书目的拆书事件，防止跨书污染
      if (e.bookId && e.bookId !== bookIdRef.current) return
      setLastEvent(e)
      if ((e.status === 'success' || e.status === 'failed' || e.status === 'running') && e.cursor) {
        const key = e.cursor
        setBatchStates((prev) => ({ ...prev, [key]: { status: e.status } }))
      }
      // 任务结束/完成时刷新一次状态。
      if (e.status === 'done' || (e.status as string) === 'partial') {
        // 同上：SSE 回调里的刷新失败不应变成未处理的 rejection。
        refreshStatus().catch(() => { /* 下次事件会重试 */ })
        // 同上：SSE 回调里的刷新失败不应变成未处理的 rejection。
        refreshBookResults().catch(() => { /* 下次事件会重试 */ })
        // 2026-11-25 实测缺陷：SSE 事件回调里裸调 refreshOverview() 没有 catch，
        // 网络抖动时会产生未处理的 Promise rejection（控制台报错、状态不更新）。
        refreshOverview().catch(() => { /* 概览刷新失败不影响主流程，下次事件会重试 */ })
      }
      // 任务致命失败（2026-11-05）：后端主循环异常分支会广播 error，
      // 原先前端只认 done，于是未配模型 / 读盘失败后进度条永远停在「运行中」，
      // 用户必须手动刷新才能看到失败，且看不到原因（/api/status 已补 last_error）。
      if (e.status === 'error') {
        // 同上：SSE 回调里的刷新失败不应变成未处理的 rejection。
        refreshStatus().catch(() => { /* 下次事件会重试 */ })
        // 2026-11-25 实测缺陷：SSE 事件回调里裸调 refreshOverview() 没有 catch，
        // 网络抖动时会产生未处理的 Promise rejection（控制台报错、状态不更新）。
        refreshOverview().catch(() => { /* 概览刷新失败不影响主流程，下次事件会重试 */ })
      }
      // 报告生成完成（拆书 done 后异步回调）→ 刷新拆书结果以显示 report_ids。
      if ((e.status as string) === 'report_ready') {
        // 同上：SSE 回调里的刷新失败不应变成未处理的 rejection。
        refreshBookResults().catch(() => { /* 下次事件会重试 */ })
        // 2026-11-25 实测缺陷：SSE 事件回调里裸调 refreshOverview() 没有 catch，
        // 网络抖动时会产生未处理的 Promise rejection（控制台报错、状态不更新）。
        refreshOverview().catch(() => { /* 概览刷新失败不影响主流程，下次事件会重试 */ })
      }
      // 报告生成失败（2026-11-05）：铁律二未过或组装异常时后端广播 report_error
      // 并带 message。原先前端完全不处理这个事件，用户只看到「报告未生成」，
      // 不知道是字数不到一万还是组装失败。
      if ((e.status as string) === 'report_error') {
        // 同上：SSE 回调里的刷新失败不应变成未处理的 rejection。
        refreshStatus().catch(() => { /* 下次事件会重试 */ })
        // 同上：SSE 回调里的刷新失败不应变成未处理的 rejection。
        refreshBookResults().catch(() => { /* 下次事件会重试 */ })
        // 2026-11-25 实测缺陷：SSE 事件回调里裸调 refreshOverview() 没有 catch，
        // 网络抖动时会产生未处理的 Promise rejection（控制台报错、状态不更新）。
        refreshOverview().catch(() => { /* 概览刷新失败不影响主流程，下次事件会重试 */ })
      }
    })
    return close
  }, [refreshStatus, refreshBookResults, refreshOverview])

  const applyImportedBook = useCallback(async (b: Book) => {
    setBook(b)
    bookIdRef.current = b.bookId
    bookResultsSeq.current += 1
    selectChapterSeq.current += 1
    setBookResults(null)
    setSelectedChapter(null)
    setCurrentChapter(null)
    // 初始化批次状态
    const states: Record<string, { status: string }> = {}
    for (const ch of b.chapters) {
      for (const bt of ch.batches) {
        states[`c${bt.chapterIndex}-b${bt.batchIndex}`] = { status: bt.status }
      }
    }
    setBatchStates(states)
    await refreshStatus()
  }, [refreshStatus])

  const importBook = useCallback(async (path: string) => {
    const b = await api.importBook(path)
    await applyImportedBook(b)
  }, [applyImportedBook])

  // P0-3：浏览器文件上传导入（拿不到 file.path 时走这里）。
  const uploadBook = useCallback(async (file: File) => {
    const b = await api.uploadBook(file)
    await applyImportedBook(b)
  }, [applyImportedBook])

  // 内置示例语料一键导入：走同一 applyImportedBook，保证切换当前书并给出成功反馈。
  const importSampleBook = useCallback(async (name: string) => {
    const b = await api.importSample(name)
    await applyImportedBook(b)
  }, [applyImportedBook])

  /**
   * 切换到已导入的某本书（2026-11-05）。
   *
   * 「已导入书目」列表原先只有展示、点不动——用户看到书也切不回去，
   * 刷新页面后就再也找不回（book_id 只存在于列表数据里）。
   * 这里复用导入路径的 applyImportedBook（它会设当前书、清空章节选择、
   * 初始化批次状态），只是书籍信息来自后端的 /api/books 列表。
   */
  const openBook = useCallback(async (bookId: string) => {
    const b = await api.getBook(bookId)
    await applyImportedBook(b)
  }, [applyImportedBook])

  // 竞态守卫（与 loadBookResults 同模式）：A→B 快速切换时，A 的迟到响应
  // 不得覆盖 B。只让最后一次 selectChapter 的响应写入 currentChapter。
  const selectChapter = useCallback(async (idx: number) => {
    if (!bookIdRef.current || !Number.isInteger(idx) || idx < 1) return
    const seq = ++selectChapterSeq.current
    setSelectedChapter(idx)
    try {
      const ch = await api.getChapter(bookIdRef.current, idx)
      if (seq === selectChapterSeq.current) setCurrentChapter(ch)
    } catch (e) {
      if (seq === selectChapterSeq.current) {
        setCurrentChapter(null)
        setInitError(friendlyError(e))
      }
    }
  }, [])

  const startAnalysis = useCallback(async (genre: string) => {
    if (!bookIdRef.current) return
    await api.startAnalysis(bookIdRef.current, genre)
    await refreshStatus()
  }, [refreshStatus])

  const runFullAnalysis = useCallback(async (genre: string) => {
    if (!bookIdRef.current) return
    // 2026-11-27：把后端的事前提示（篇幅偏短、报告很可能不达万字门槛）透传出去。
    // 此前一律静默放行——用户拆一本 2 章的书，五遍扫描照跑、token 照烧，
    // 最后报告必定不达标，而问题要等十几分钟才暴露。
    const res = await api.runFullAnalysis(bookIdRef.current, genre)
    await refreshStatus()
    return res as { preflightWarning?: string } | void
  }, [refreshStatus])

  const pauseAnalysis = useCallback(async () => {
    if (!bookIdRef.current) return
    await api.pauseAnalysis(bookIdRef.current)
    await refreshStatus()
  }, [refreshStatus])

  const resumeAnalysis = useCallback(async (genre?: string) => {
    if (!bookIdRef.current) return
    if (genre) {
      await api.resumeAnalysis(bookIdRef.current, genre)
    } else {
      await api.resumeAnalysis(bookIdRef.current)
    }
    await refreshStatus()
  }, [refreshStatus])

  const retryFailed = useCallback(async () => {
    if (!bookIdRef.current) return
    await api.retryFailed(bookIdRef.current)
    await refreshStatus()
  }, [refreshStatus])

  // P1-F3/F4：加载系统阈值设置（失败则用默认值，不阻断初始化）。
  // 抽出为独立回调：设置页保存阈值后可调用 refreshThresholds() 即时刷新，
  // 否则 QC 合格线/写书目标分会沿用旧值直到整页刷新。
  const refreshThresholds = useCallback(async () => {
    try {
      const d = await systemApi.settings()
      const th = (d as Record<string, unknown>).thresholds as
        | { qualityPassLine?: number; consistencyTarget?: number }
        | undefined
      if (typeof th?.qualityPassLine === 'number') setQualityPassLine(th.qualityPassLine)
      if (typeof th?.consistencyTarget === 'number') setConsistencyTarget(th.consistencyTarget)
    } catch {
      /* 保持旧值 */
    }
  }, [])

  const refreshAdmin = useCallback(async () => {
    try {
      const r = await adminApi.me()
      setIsAdmin(!!r.loggedIn)
    } catch {
      setIsAdmin(false)
      // 探测失败说明会话不存在/已过期：清掉提示，后续页面不再无意义地打 401。
      removeStorage(ADMIN_SESSION_HINT)
    }
  }, [])

  // 初始加载：恢复会话 + 加载概览（P1-F8：错误写入 initError，不再静默吞掉）。
  /* eslint-disable react-hooks/set-state-in-effect -- 挂载初始化请求内部均在异步回调中更新状态 */
  useEffect(() => {
    let cancelled = false
    const fail = (e: unknown) => {
      // 2026-11-03：走 friendlyError，与其它工作台同口径（令牌/体积/端口等
      // 可操作提示不能被裸 e.message 吞掉）
      if (!cancelled) setInitError(friendlyError(e))
    }
    refreshStatus()
      .then(() => {
        const bid = bookIdRef.current
        if (bid) return api.getBook(bid).then((b) => { if (!cancelled) setBook(b) })
      })
      .catch(fail)
    refreshOverview().catch(fail)
    refreshThresholds()
    // 只有本地存在管理员会话提示时才探测 /admin/me。
    // 未登录用户此前每次页面加载都必打一条 401 红色错误（P2 审计项）。
    if (readStorage(ADMIN_SESSION_HINT) === '1') refreshAdmin()
    return () => { cancelled = true }
  }, [refreshStatus, refreshOverview, refreshThresholds, refreshAdmin])
  /* eslint-enable react-hooks/set-state-in-effect */

  const value = useMemo<AppState>(
    () => ({
      book,
      initError,
      qualityPassLine,
      consistencyTarget,
      refreshThresholds,
      selectedChapter,
      currentChapter,
      status,
      lastEvent,
      batchStates,
      isAdmin,
      refreshAdmin,
      workbench,
      setWorkbench,
      helpRequest,
      openHelp,
      overview,
      refreshOverview,
      bookResults,
      loadBookResults,
      refreshBookResults,
      importBook,
      uploadBook,
      importSampleBook,
      openBook,
      selectChapter,
      refreshStatus,
      startAnalysis,
      runFullAnalysis,
      pauseAnalysis,
      resumeAnalysis,
      retryFailed,
    }),
    [
      book, selectedChapter, currentChapter, status, lastEvent, batchStates,
      initError, qualityPassLine, consistencyTarget,
      isAdmin, workbench, overview, bookResults,
      importBook, uploadBook, importSampleBook, openBook, selectChapter, refreshStatus, startAnalysis, runFullAnalysis,
      pauseAnalysis, resumeAnalysis, retryFailed, refreshThresholds, refreshAdmin, refreshOverview, loadBookResults, refreshBookResults,
      helpRequest, openHelp,
    ],
  )

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>
}

export function useApp(): AppState {
  const ctx = useContext(AppContext)
  if (!ctx) throw new Error('useApp 必须在 AppProvider 内使用')
  return ctx
}

/** 可选版本：在 Provider 之外返回 null（供 ContextHelpButton 等在单元测试中独立渲染的组件使用）。 */
export function useAppOptional(): AppState | null {
  return useContext(AppContext)
}
