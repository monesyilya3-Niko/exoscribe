// REST/SSE 客户端封装。统一做 snake_case（后端）↔ camelCase（前端）转换。
//
// 架构（P3 重构）：
// - 单一请求核心 typedRequest<T>：超时（AbortController）、res.ok 校验、
//   非 JSON 容错、错误中文化、deepToCamel 全局转换。
// - 领域映射函数消费 camelCase 数据（不再有 snake/camel 双轨 hack）。

import type {
  ApiResponse,
  AssetItem,
  AssetListResult,
  Batch,
  Book,
  BookResults,
  Chapter,
  ChapterScore,
  ModelInfo,
  Overview,
  ProgressEvent,
  ReportItem,
  StatusInfo,
} from '../types'

import { tGlobal } from '../i18n/translations'

const BASE = '/api'
const DEFAULT_TIMEOUT_MS = 30_000

/** 业务错误：带 HTTP 状态码与用户可读的中文消息。 */
export class ApiError extends Error {
  readonly code: number
  constructor(message: string, code: number) {
    super(message)
    this.name = 'ApiError'
    this.code = code
  }
}

/**
 * 管理员会话失效（401）全局回调。
 * AdminWorkbench 注册后，任何 /api/admin/* 请求返回 401 即自动回登录页。
 */
let adminUnauthorizedHandler: (() => void) | null = null
export function onAdminUnauthorized(fn: (() => void) | null) {
  adminUnauthorizedHandler = fn
}

/** 识别上游 LLM 密钥失效/欠费/上下文超限/空输出等典型故障并给出可操作提示。 */
function classifyLlmOrInfraMessage(msg: string): string | null {
  const lower = msg.toLowerCase()
  // 上游 LLM 402 / 订阅过期 / 欠费 / API Key 失效
  if (
    lower.includes('http 402')
    || lower.includes('subscription_required')
    || lower.includes('payment required')
    || lower.includes('insufficient_quota')
    || lower.includes('insufficient balance')
    || lower.includes('invalid_api_key')
    || msg.includes('余额不足')
    || msg.includes('欠费')
    || msg.includes('未配置 API Key')
    || (lower.includes('http 401') && !msg.includes('NOVEL_LAB_TOKEN') && !msg.includes('访问令牌'))
    || (lower.includes('http 403') && (lower.includes('api') || lower.includes('forbidden') || msg.includes('模型')))
  ) {
    return `${tGlobal('error_action_llm_quota_or_402')}（${msg}）`
  }
  // 上下文窗口预算超限（必须在 file size 判断前拦截，避免 "exceeds context window size" 误报成 100MB 文件过大）
  if (
    lower.includes('context_window')
    || lower.includes('context window')
    || lower.includes('maximum context length')
    || msg.includes('上下文窗口')
  ) {
    return `${tGlobal('error_action_llm_context_exceeded')}（${msg}）`
  }
  // 推理模型耗尽 max_tokens / 空输出
  if (
    msg.includes('返回空文本')
    || msg.includes('未返回任何正文')
    || (lower.includes('finish_reason') && lower.includes('length'))
  ) {
    return `${tGlobal('error_action_llm_empty_output')}（${msg}）`
  }
  return null
}

/** 把底层异常翻译为用户可读中文（AsyncBoundary/告警条统一展示）。 */
export function friendlyError(e: unknown): string {
  if (typeof e === 'string' && e.trim()) {
    return classifyLlmOrInfraMessage(e) ?? e
  }
  if (e instanceof ApiError) {
    const msg = e.message || ''
    const lower = msg.toLowerCase()
    // 访问令牌缺失/错误：服务端开了 NOVEL_LAB_TOKEN，客户端却没带上正确令牌。
    // 不解释的话用户只看到「缺少或非法访问令牌」，不知道要怎么做。
    if (e.code === 401 && (msg.includes('NOVEL_LAB_TOKEN') || msg.includes('访问令牌') || lower.includes('auth token'))) {
      return '访问令牌无效或已过期——请在页面地址后追加 ?auth=<服务端 NOVEL_LAB_TOKEN> 后重新打开页面'
    }
    const llmHint = classifyLlmOrInfraMessage(msg)
    if (llmHint) return llmHint
    // 以下提示走 i18n：此前是硬编码中文，英文界面下错误提示仍是中文。
    if (lower.includes('100mb') || lower.includes('file too large')
        || (lower.includes('exceeds') && lower.includes('size'))
        || msg.includes('超过 100MB') || msg.includes('文件过大')) {
      return tGlobal('error_action_file_too_large', msg)
    }
    if (lower.includes('symlink') || msg.includes('符号链接')) {
      return tGlobal('error_action_symlink_rejected', msg)
    }
    if (lower.includes('eaddrinuse') || lower.includes('address already in use')
        || (lower.includes('port') && lower.includes('already'))
        || (lower.includes('port') && lower.includes('in use'))
        || (msg.includes('端口') && msg.includes('占用'))) {
      return tGlobal('error_action_port_busy', msg)
    }
    return msg
  }
  if (e instanceof DOMException && e.name === 'AbortError') return '请求超时，请重试'
  if (e instanceof TypeError) {
    const m = e.message.toLowerCase()
    if (m.includes('eaddrinuse') || m.includes('address already in use')) return tGlobal('error_action_port_busy')
    return '无法连接服务——请确认暮冬念春正在运行'
  }
  if (e instanceof Error && e.message) {
    const llmHint = classifyLlmOrInfraMessage(e.message)
    if (llmHint) return llmHint
    const lm = e.message.toLowerCase()
    if (lm.includes('eaddrinuse') || lm.includes('address already in use')) return '端口被占用，请关闭占用程序或更换端口后重试'
    if (lm.includes('file too large') || lm.includes('exceeds') && lm.includes('size')) return e.message + '，请拆分后重试'
    return e.message
  }
  return '发生未知错误，请重试'
}

// ---------------------------------------------------------------------------
// 字段转换
// ---------------------------------------------------------------------------

/** 递归把 snake_case 键转为 camelCase（含数组和嵌套对象）。 */
export function deepToCamel<T>(obj: unknown): T {
  if (Array.isArray(obj)) return obj.map(deepToCamel) as T
  if (obj !== null && typeof obj === 'object' && !(obj instanceof Date)) {
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(obj as Record<string, unknown>)) {
      const key = k.replace(/_([a-z])/g, (_, c: string) => c.toUpperCase())
      out[key] = deepToCamel(v)
    }
    return out as T
  }
  return obj as T
}

function batchFromSnake(b: Record<string, unknown>): Batch {
  return {
    chapterIndex: b.chapterIndex as number,
    batchIndex: b.batchIndex as number,
    charStart: b.charStart as number,
    charEnd: b.charEnd as number,
    text: (b.text ?? '') as string,
    status: (b.status ?? 'pending') as Batch['status'],
  }
}

function chapterFromSnake(c: Record<string, unknown>): Chapter {
  return {
    index: c.index as number,
    title: c.title as string,
    batchCount: c.batchCount as number,
    batches: ((c.batches ?? []) as Record<string, unknown>[]).map(batchFromSnake),
  }
}

function bookFromSnake(b: Record<string, unknown>): Book {
  return {
    bookId: b.bookId as string,
    title: b.title as string,
    sourcePath: b.sourcePath as string,
    totalChapters: b.totalChapters as number,
    skippedEmptyChapters: (b.skippedEmptyChapters ?? undefined) as number | undefined,
    chapters: ((b.chapters ?? []) as Record<string, unknown>[]).map(chapterFromSnake),
  }
}

// ---------------------------------------------------------------------------
// 身份握手 token（Electron 模式）：main.js 经 URL ?handshake= 传入，
// 每次 API 请求携带 X-Handshake-Token 头，后端校验防端口抢占伪造。
// ---------------------------------------------------------------------------
function getHandshakeToken(): string | null {
  try {
    const m = /[?&]handshake=([^&]+)/.exec(window.location.search)
    return m ? decodeURIComponent(m[1]) : null
  } catch {
    return null
  }
}
const HANDSHAKE_TOKEN: string | null = getHandshakeToken()

// ---------------------------------------------------------------------------
// 访问令牌（服务端部署模式）：后端设了 NOVEL_LAB_TOKEN 后，所有 /api/* 都要求
// X-Auth-Token。此前前端从不发送该头，导致一旦开启令牌，整个界面立刻全 401
// —— 即「令牌机制存在但不可用」。这里与握手 token 同源（URL 参数）取用。
//
// SSE（EventSource）发不了自定义头，后端已额外接受 ?auth= 查询参数；
// 需要它的地方用 authQuerySuffix() 拼到 URL 上。
// ---------------------------------------------------------------------------
function getAuthToken(): string | null {
  try {
    const m = /[?&]auth=([^&]+)/.exec(window.location.search)
    return m ? decodeURIComponent(m[1]) : null
  } catch {
    return null
  }
}
const AUTH_TOKEN: string | null = getAuthToken()

/** 供 EventSource 之类无法带自定义头的场景拼 ?auth= 后缀。 */
export function authQuerySuffix(): string {
  return AUTH_TOKEN ? `&auth=${encodeURIComponent(AUTH_TOKEN)}` : ''
}

// ---------------------------------------------------------------------------
// 请求核心（唯一出口；post/put/del/get 是薄别名）
// ---------------------------------------------------------------------------

async function typedRequest<T>(
  method: string,
  path: string,
  body?: unknown,
  timeoutMs: number = DEFAULT_TIMEOUT_MS,
  retryCount: number = 0,
  skipCamel: boolean = false,
): Promise<T> {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeoutMs)
  let res: Response
  try {
    const headers: Record<string, string> = {}
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (HANDSHAKE_TOKEN) headers['X-Handshake-Token'] = HANDSHAKE_TOKEN
    if (AUTH_TOKEN) headers['X-Auth-Token'] = AUTH_TOKEN
    res = await fetch(`${BASE}${path}`, {
      method,
      headers: Object.keys(headers).length ? headers : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    })
  } catch (err) {
    // 幂等 GET 请求遇到瞬时网络异常（如服务短暂重启），重试一次
    if (method === 'GET' && retryCount < 1 && err instanceof TypeError) {
      await new Promise((r) => setTimeout(r, 200))
      return typedRequest<T>(method, path, body, timeoutMs, retryCount + 1)
    }
    throw err
  } finally {
    clearTimeout(timer)
  }

  return parseApiResponse<T>(res, path, skipCamel)
}

/**
 * 解析统一响应体：非 JSON / 业务 code 非零都抛 ApiError。
 *
 * ``skipCamel`` 用于**会被原样写回后端**的响应（目前只有资产详情）。这类载荷
 * 的键名是数据本身（资产 JSON 的 schema），不是 API 字段名；转成 camelCase 后
 * 前端原样提交回去，落盘的就是 camelCase，`scripts/validate.py` 直接判 9 个
 * 硬错（缺 emotion_handling / meta.source_title 等）——实测 0 错资产改一次就废。
 */
async function parseApiResponse<T>(res: Response, path: string,
                                   skipCamel: boolean = false): Promise<T> {
  let json: ApiResponse<unknown>
  try {
    json = (await res.json()) as ApiResponse<unknown>
  } catch {
    // 非 JSON 响应（代理/崩溃页等）
    throw new ApiError(`服务返回异常响应 (HTTP ${res.status})`, res.status)
  }
  if (json.code !== 0) {
    // 管理员接口 401 → 会话失效，通知全局回调自动回登录页。
    // 2026-11-23 P0：/admin/me 是会话探测本身，/admin/login 的 401 是密码错误，
    // 都不能触发「会话失效」回调——否则 me() 401 → 回调 refreshAdmin → me() 401
    // 形成无限请求循环（未登录打开管理后台必现）。
    const isSessionProbe = path.startsWith('/admin/me') || path.startsWith('/admin/login')
      || path.startsWith('/admin/logout')
    if (json.code === 401 && path.startsWith('/admin/') && !isSessionProbe && adminUnauthorizedHandler) {
      adminUnauthorizedHandler()
    }
    throw new ApiError(json.message || `请求失败 (code=${json.code})`, json.code)
  }
  return skipCamel ? (json.data as T) : deepToCamel<T>(json.data)
}

const UPLOAD_TIMEOUT_MS = 120_000

/** 上传文件导入（P0-3）：浏览器 File 直传，不走 path。 */
async function uploadRequest<T>(path: string, form: FormData): Promise<T> {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), UPLOAD_TIMEOUT_MS)
  let res: Response
  try {
    // 注意：不手动设 Content-Type，浏览器会自动带 boundary。
    const upHeaders: Record<string, string> = {}
    if (HANDSHAKE_TOKEN) upHeaders['X-Handshake-Token'] = HANDSHAKE_TOKEN
    if (AUTH_TOKEN) upHeaders['X-Auth-Token'] = AUTH_TOKEN
    res = await fetch(`${BASE}${path}`, { method: 'POST', body: form, signal: ctrl.signal, headers: Object.keys(upHeaders).length ? upHeaders : undefined })
  } finally {
    clearTimeout(timer)
  }
  return parseApiResponse<T>(res, path)
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  return typedRequest<T>(method, path, body)
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

export async function importBook(path: string, batchSize?: number): Promise<Book> {
  const data = await request<Record<string, unknown>>('POST', '/import', { path, batch_size: batchSize })
  return bookFromSnake(data)
}

/** 上传 .txt 文件导入（P0-3 修复：浏览器拿不到 file.path，改走 multipart 上传）。 */
export async function uploadBook(file: File, batchSize?: number): Promise<Book> {
  const form = new FormData()
  form.append('file', file, file.name)
  if (batchSize) form.append('batch_size', String(batchSize))
  const data = await uploadRequest<Record<string, unknown>>('/import-upload', form)
  return bookFromSnake(data)
}

export interface SampleInfo {
  name: string
  genre: string
  size: number
  chapters: number
}

/** 获取内置示例语料列表。 */
export async function listSamples(): Promise<SampleInfo[]> {
  const data = await request<{ samples: SampleInfo[] }>('GET', '/samples')
  return data.samples
}

/** 已导入书目（2026-11-03 新增端点）。
 *
 * 此前普通工作台没有书列表，用户导入一本书后刷新页面就找不回来。
 */
export interface LibraryBook {
  bookId: string
  title: string
  genre: string | null
  status: 'idle' | 'done' | 'ready' | string
  sourcePath: string | null
  /** 源文件已不存在（用户删了/临时目录被清理）：这类书永远拆不了，需重新导入或删除。 */
  sourceMissing?: boolean
  importedAt: string | null
  updatedAt: string | null
}

export async function listBooks(): Promise<LibraryBook[]> {
  const data = await request<{ total: number; books: LibraryBook[] }>('GET', '/books')
  return data.books ?? []
}

/** 一键导入内置示例语料。 */
export async function importSample(name: string): Promise<Book> {
  const data = await request<Record<string, unknown>>('POST', '/samples/import', { name })
  return bookFromSnake(data)
}

export async function getBook(bookId: string): Promise<Book> {
  const data = await request<Record<string, unknown>>('GET', `/book/${bookId}`)
  return bookFromSnake(data)
}

export async function getChapter(bookId: string, idx: number): Promise<Chapter> {
  const data = await request<Record<string, unknown>>('GET', `/book/${bookId}/chapter/${idx}`)
  return {
    index: data.index as number,
    title: data.title as string,
    batchCount: data.batchCount as number,
    text: data.text as string,
    batches: ((data.batches ?? []) as Record<string, unknown>[]).map(batchFromSnake),
  } as Chapter
}

export async function splitBatches(bookId: string, idx: number, batchSize?: number): Promise<Batch[]> {
  const data = await request<Record<string, unknown>[]>('POST', `/book/${bookId}/chapter/${idx}/batch`, { batch_size: batchSize })
  return (data as unknown as Record<string, unknown>[]).map(batchFromSnake)
}

export async function startAnalysis(
  bookId: string,
  genre: string,
  modelId?: string,
  batchSize?: number,
): Promise<{ taskId: string; cursor: string }> {
  return toCamel(await request<Record<string, unknown>>('POST', '/analyze/start', {
    book_id: bookId,
    genre,
    model_id: modelId,
    batch_size: batchSize,
  }))
}

function toCamel<T>(obj: Record<string, unknown>): T {
  return deepToCamel<T>(obj)
}

export async function pauseAnalysis(bookId: string): Promise<{ cursor: string }> {
  return toCamel(await request<Record<string, unknown>>('POST', '/analyze/pause', { book_id: bookId }))
}

export async function resumeAnalysis(bookId: string, genre?: string, modelId?: string): Promise<{ cursor: string }> {
  return toCamel(await request<Record<string, unknown>>('POST', '/analyze/resume', {
    book_id: bookId,
    genre,
    model_id: modelId,
  }))
}

export async function retryFailed(bookId: string): Promise<{ retried: number }> {
  return toCamel(await request<Record<string, unknown>>('POST', '/analyze/retry-failed', { book_id: bookId }))
}

export async function getGenres(): Promise<string[]> {
  const data = await request<{ genres: string[] }>('GET', '/genres')
  return data.genres ?? []
}

export const listGenres = getGenres

export async function getStatus(bookId?: string): Promise<StatusInfo> {
  const q = bookId ? `?book_id=${encodeURIComponent(bookId)}` : ''
  const data = await request<Record<string, unknown>>('GET', `/status${q}`)
  return {
    status: data.status as StatusInfo['status'],
    bookId: data.bookId as string | null,
    cursor: data.cursor as string,
    done: data.done as number,
    total: data.total as number,
    lastError: (data.lastError ?? '') as string,
    reportError: (data.reportError ?? '') as string,
    takeoverGuidePath: (data.takeoverGuidePath ?? '') as string,
    chapterStates: (data.chapterStates ?? data.chapter_states ?? undefined) as
      StatusInfo['chapterStates'],
  }
}

export async function getModels(): Promise<{ models: ModelInfo[]; anyConfigured: boolean }> {
  const data = await request<Record<string, unknown>>('GET', '/config/models')
  const models = ((data.models ?? []) as Record<string, unknown>[]).map((m) => toCamel<ModelInfo>(m))
  return { models, anyConfigured: data.anyConfigured as boolean }
}

export async function getAsset(
  bookId: string,
  chapterIndex: number,
  batchIndex: number,
  passName: string,
): Promise<Record<string, unknown>> {
  const q = new URLSearchParams({
    book_id: bookId,
    chapter: String(chapterIndex),
    batch: String(batchIndex),
    pass: passName,
  })
  return request<Record<string, unknown>>('GET', `/asset?${q.toString()}`)
}

// ---------------------------------------------------------------------------
// 阶段一新增 API（概览 / 资产 / 报告 / 拆书结果 / 一键分析）
// ---------------------------------------------------------------------------

function assetItemFromSnake(a: Record<string, unknown>): AssetItem {
  return {
    kind: a.kind as AssetItem['kind'],
    id: a.id as string,
    name: a.name as string,
    path: a.path as string,
    size: a.size as number,
    mtime: a.mtime as number,
    bookId: (a.bookId ?? undefined) as string | undefined,
    // 2026-11-03：列表层用途说明。此前白名单漏掉这两个字段，
    // 后端加了也没传到界面，同题材的题材包与文风卡仍分不清。
    genre: (a.genre ?? undefined) as string | undefined,
    purpose: (a.purpose ?? undefined) as string | undefined,
    usage: (a.usage ?? undefined) as string | undefined,
  }
}

function chapterScoreFromSnake(c: Record<string, unknown>): ChapterScore {
  return {
    chapterIndex: c.chapterIndex as number,
    title: c.title as string,
    consistency: c.consistency as number,
    quality: c.quality as number,
  }
}

export async function getOverview(): Promise<Overview> {
  return request<Overview>('GET', '/overview')
}

export async function listAssets(kind?: string, offset = 0, limit = 50): Promise<AssetListResult> {
  const q = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (kind) q.set('kind', kind)
  const data = await request<Record<string, unknown>>('GET', `/assets?${q.toString()}`)
  return {
    total: data.total as number,
    items: ((data.items ?? []) as Record<string, unknown>[]).map(assetItemFromSnake),
  }
}

export async function getAssetDetail(kind: string, id: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>('GET', `/assets/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`)
}

export async function listReports(): Promise<ReportItem[]> {
  const data = await request<Record<string, unknown>[]>('GET', '/reports')
  return (data as unknown as Record<string, unknown>[]).map((r) => toCamel<ReportItem>(r))
}

export async function getReport(reportId: string): Promise<{ id: string; name: string; markdown: string }> {
  return request<{ id: string; name: string; markdown: string }>(
    'GET',
    `/reports/${encodeURIComponent(reportId)}`,
  )
}

export async function getBookResults(bookId: string): Promise<BookResults> {
  const data = await request<Record<string, unknown>>('GET', `/book/${bookId}/results`)
  return {
    bookId: data.bookId as string,
    title: data.title as string,
    voiceCard: (data.voiceCard ?? {}) as Record<string, unknown>,
    structure: (data.structure ?? {}) as Record<string, unknown>,
    commercial: (data.commercial ?? {}) as Record<string, unknown>,
    craftCard: (data.craftCard ?? {}) as Record<string, unknown>,
    chapterScores: ((data.chapterScores ?? []) as Record<string, unknown>[]).map(chapterScoreFromSnake),
    reportIds: (data.reportIds ?? []) as string[],
  }
}

export async function getBookScores(bookId: string): Promise<ChapterScore[]> {
  const data = await request<Record<string, unknown>[]>('GET', `/book/${bookId}/scores`)
  return (data as unknown as Record<string, unknown>[]).map(chapterScoreFromSnake)
}

export async function runFullAnalysis(
  bookId: string,
  genre: string,
  modelId?: string,
): Promise<{ taskId: string; cursor: string; status: string; preflightWarning?: string }> {
  return toCamel(
    await request<Record<string, unknown>>('POST', '/analyze/full', {
      book_id: bookId,
      genre,
      model_id: modelId,
    }),
  )
}

export async function runOfflineAnalysis(
  bookId: string,
  genre = 'unknown',
): Promise<import('../types').OfflineAnalysisResult> {
  return request<import('../types').OfflineAnalysisResult>('POST', '/analyze/offline', {
    book_id: bookId,
    genre,
  })
}

export async function getTakeoverStatus(
  bookId: string,
): Promise<import('../types').TakeoverStatus> {
  return request<import('../types').TakeoverStatus>(
    'GET',
    `/analyze/takeover/${encodeURIComponent(bookId)}`,
  )
}

export async function getTakeoverPass(
  bookId: string,
  passName: string,
): Promise<import('../types').TakeoverPassDetail> {
  const raw = await getRaw<Record<string, unknown>>(
    `/analyze/takeover/${encodeURIComponent(bookId)}?pass_name=${encodeURIComponent(passName)}`,
  )
  return {
    bookId: String(raw.book_id ?? raw.bookId ?? bookId),
    passName: String(raw.pass_name ?? raw.passName ?? passName),
    promptBundle: String(raw.prompt_bundle ?? raw.promptBundle ?? ''),
    charCount: Number(raw.char_count ?? raw.charCount ?? 0),
    saved: Boolean(raw.saved),
    existingJson: (raw.existing_json ?? raw.existingJson ?? null) as string | Record<string, unknown> | null,
  }
}

export async function saveTakeoverPass(
  bookId: string,
  passName: string,
  content: string,
): Promise<import('../types').SaveTakeoverPassResult> {
  return request<import('../types').SaveTakeoverPassResult>(
    'POST',
    `/analyze/takeover/${encodeURIComponent(bookId)}`,
    { pass_name: passName, content },
  )
}

export async function generateBookReports(
  bookId: string,
  opts?: { genre?: string; assemble?: boolean },
): Promise<import('../types').GenerateBookReportsResult> {
  return request<import('../types').GenerateBookReportsResult>(
    'POST',
    `/book/${encodeURIComponent(bookId)}/reports`,
    { genre: opts?.genre ?? 'unknown', assemble: opts?.assemble ?? true },
  )
}

// ---------------------------------------------------------------------------
// SSE
// ---------------------------------------------------------------------------

export function subscribeEvents(bookId: string | null, onEvent: (e: ProgressEvent) => void): () => void {
  const params = new URLSearchParams()
  if (bookId) params.set('book_id', bookId)
  // Electron 模式：EventSource 发不了自定义头，token 走查询参数（后端同样校验）。
  if (HANDSHAKE_TOKEN) params.set('handshake_token', HANDSHAKE_TOKEN)
  if (AUTH_TOKEN) params.set('auth', AUTH_TOKEN)
  const q = params.toString() ? `?${params.toString()}` : ''
  const es = new EventSource(`${BASE}/events${q}`)
  es.onmessage = (msg) => {
    try {
      const data = JSON.parse(msg.data) as Record<string, unknown>
      if (data.status === 'connected' || !('status' in data)) return
      onEvent({
        bookId: (data.book_id ?? data.bookId ?? undefined) as string | undefined,
        taskId: (data.task_id ?? data.taskId ?? undefined) as string | undefined,
        taskType: (data.task_type ?? data.taskType ?? undefined) as string | undefined,
        cursor: (data.cursor ?? '') as string,
        chapterIndex: data.chapter_index as number,
        batchIndex: data.batch_index as number,
        status: data.status as ProgressEvent['status'],
        done: data.done as number,
        total: data.total as number,
      })
    } catch (e) {
      console.warn('[sse] 无法解析的事件帧', e)
    }
  }
  return () => es.close()
}

// ---------------------------------------------------------------------------
// 阶段二：写作（M2）+ 质检（M3）——薄别名组
// ---------------------------------------------------------------------------

const post = <T>(path: string, body?: unknown) => typedRequest<T>('POST', path, body)
const put = <T>(path: string, body?: unknown) => typedRequest<T>('PUT', path, body)
const del = <T>(path: string) => typedRequest<T>('DELETE', path)
const get = <T>(path: string) => typedRequest<T>('GET', path)

/**
 * 不做 camelCase 转换的 GET（只给"原样写回后端"的载荷用）。
 *
 * 资产详情是资产 JSON 本体：键名就是 schema（``emotion_handling`` /
 * ``meta.source_title``）。转成 camelCase 后前端原样提交回保存接口，
 * 落盘即成为不合规 schema —— 实测 0 错误资产经一次「详情→保存」后
 * 产生 9 个硬错误，而界面仍提示「保存成功」。
 */
const getRaw = <T>(path: string) =>
  typedRequest<T>('GET', path, undefined, DEFAULT_TIMEOUT_MS, 0, true)

// 写作
export const writingApi = {
  projects: () => get<import('../types').WritingProject[]>('/writing/projects'),
  createProject: (name: string) =>
    post<import('../types').WritingProject>('/writing/projects', { name }),
  /** 重命名写作项目（2026-12-01 新增）：目录、state.json 与库内关联记录一起改。 */
  renameProject: (project: string, name: string) =>
    post<{ renamed: boolean; oldName: string; newName: string; id: string; warning?: string }>(
      `/writing/projects/${encodeURIComponent(project)}/rename`,
      { name },
    ),
  /** 删除写作项目（2026-12-01 新增）：目录 + 关联记录一并清理。 */
  deleteProject: (project: string) =>
    del<{ deleted: boolean; project: string; chaptersRemoved: number; purged: Record<string, number> }>(
      `/writing/projects/${encodeURIComponent(project)}`,
    ),
  listChapters: (project: string) =>
    get<{ project: string; chapters: import('../types').SavedChapterSummary[] }>(
      `/writing/projects/${encodeURIComponent(project)}/chapters`,
    ),
  getChapter: (project: string, chapterNo: number) =>
    get<import('../types').SavedChapterDetail>(
      `/writing/projects/${encodeURIComponent(project)}/chapters/${chapterNo}`,
    ),
  /** 删除单章（2026-12-01 新增）：写错章号 / 重复导入后的补救手段。 */
  deleteChapter: (project: string, chapterNo: number) =>
    del<{ deleted: boolean; project: string; chapterNo: number; wordsRemoved: number }>(
      `/writing/projects/${encodeURIComponent(project)}/chapters/${chapterNo}`,
    ),
  inject: (body: Record<string, unknown>) => post<import('../types').InjectResult>('/writing/inject', body),
  generate: (body: Record<string, unknown>) => post<import('../types').WritingTaskState>('/writing/generate', body),
  taskState: (taskId: string) => get<import('../types').WritingTaskState>(`/writing/tasks/${taskId}`),
  /** 取消写作任务（2026-11-03）：在当前轮 LLM 调用结束后停止，不落盘。 */
  cancelTask: (taskId: string) =>
    post<{ taskId: string; status: string; cancelled: boolean }>(`/writing/tasks/${encodeURIComponent(taskId)}/cancel`, {}),
  importChapter: (body: Record<string, unknown>) => post<import('../types').ImportChapterResult>('/writing/chapters', body),
  score: (body: Record<string, unknown>) => post<import('../types').ScoreResult>('/writing/score', body),
  assemble: (body: Record<string, unknown>) => post<Record<string, unknown>>('/writing/assemble', body),
  assembleCandidates: () => get<Record<string, unknown>[]>('/writing/assemble-candidates'),
  // v2.0.2 写作增值功能：大纲 / 人物卡 / 便签 / 统计 / 导出
  outlines: (project: string) => get<OutlineItem[]>(`/writing/outlines?project=${encodeURIComponent(project)}`),
  createOutline: (body: Record<string, unknown>) => post<OutlineItem>('/writing/outlines', body),
  updateOutline: (id: number, body: Record<string, unknown>) => put<OutlineItem>(`/writing/outlines/${id}`, body),
  deleteOutline: (id: number) => del<{ deleted: boolean }>(`/writing/outlines/${id}`),
  reorderOutlines: (project: string, orderIds: number[]) =>
    post<OutlineItem[]>('/writing/outlines/reorder', { project, order_ids: orderIds }),
  characters: (project: string) => get<CharacterCard[]>(`/writing/characters?project=${encodeURIComponent(project)}`),
  createCharacter: (body: Record<string, unknown>) => post<CharacterCard>('/writing/characters', body),
  updateCharacter: (id: number, body: Record<string, unknown>) => put<CharacterCard>(`/writing/characters/${id}`, body),
  deleteCharacter: (id: number) => del<{ deleted: boolean }>(`/writing/characters/${id}`),
  notes: (project: string) => get<NoteItem[]>(`/writing/notes?project=${encodeURIComponent(project)}`),
  createNote: (body: Record<string, unknown>) => post<NoteItem>('/writing/notes', body),
  updateNote: (id: number, body: Record<string, unknown>) => put<NoteItem>(`/writing/notes/${id}`, body),
  deleteNote: (id: number) => del<{ deleted: boolean }>(`/writing/notes/${id}`),
  stats: (project: string, days = 30) =>
    get<WritingStats>(`/writing/stats?project=${encodeURIComponent(project)}&days=${days}`),
  exportTxt: (project: string) =>
    get<ExportResult>(`/writing/export?project=${encodeURIComponent(project)}`),
  export: (project: string, format: 'txt' | 'md' | 'docx' | 'epub' | 'shunn' = 'txt') =>
    get<ExportResult>(`/writing/export?project=${encodeURIComponent(project)}&format=${format}`),
  deslop: (text: string, lang: 'auto' | 'zh' | 'en' = 'auto') =>
    post<DeslopResult>('/writing/deslop', { text, lang }),
  countWords: (text: string, mode: 'auto' | 'zh' | 'cjk' | 'en' = 'auto') =>
    post<WordCountResult>('/writing/count-words', { text, mode }),
  analyzeTension: (body: {
    text: string
    benchmark?: 'classic' | 'fast_hook' | 'steady' | 'face_slap'
    segments_count?: number
  }) => post<TensionAnalysisResult>('/writing/tension-analysis', body),
  analyzeGoldenThreeTension: (body: {
    chapters: string[]
    benchmark?: 'classic' | 'upgrade_shuangwen' | 'fast_hook' | 'suspense_mystery'
    points_per_chapter?: number
  }) => post<GoldenThreeTensionResult>('/writing/golden-three-tension', body),
  estimateReaderRetention: (body: {
    chapters: string[]
    benchmark?: 'classic' | 'upgrade_shuangwen' | 'fast_hook' | 'suspense_mystery'
    points_per_chapter?: number
  }) => post<ReaderRetentionResult>('/writing/reader-retention', body),
  getProjectMeta: (project: string) =>
    get<ProjectMeta>(`/writing/projects/${encodeURIComponent(project)}/meta`),
  updateProjectMeta: (
    project: string,
    body: {
      platform?: string
      genre?: string
      target_words?: number
      summary?: string
      meta?: Record<string, unknown>
    }
  ) => post<ProjectMeta>(`/writing/projects/${encodeURIComponent(project)}/meta`, body),
}

export interface TensionAnalysisResult {
  segments: string[]
  tensionCurve: number[]
  benchmarkCurve: number[]
  benchmarkName: string
  climaxIndex: number
  climaxSegment: string
  maxTension: number
  avgTension: number
  tensionVariance: number
  benchmarkAlignmentScore: number
  flatZones: Array<{
    segmentIndex: number
    label: string
    tension: number
  }>
  pacingFeedback: string[]
}

export interface ChapterMetric {
  chapterIndex: number
  charCount: number
  segments: string[]
  tensionCurve: number[]
  benchmarkCurve: number[]
  maxTension: number
  avgTension: number
  tensionVariance: number
  climaxIndex: number
  climaxSegment: string
  openingScore: number
  hookScore: number
  flatZones: Array<{
    segmentIndex: number
    label: string
    tension: number
  }>
  chapterVerdict: string
}

export interface ChapterHandoff {
  fromChapter: number
  toChapter: number
  endTension: number
  startTension: number
  drop: number
  status: 'SMOOTH' | 'CLIFF_DROP' | 'SUDDEN_JUMP' | 'WEAK_HOOK'
  comment: string
}

export interface GoldenThreeTensionResult {
  benchmark: string
  benchmarkName: string
  pointsPerChapter: number
  totalChapters: number
  totalChars: number
  chaptersMetrics: ChapterMetric[]
  handoffs: ChapterHandoff[]
  combinedCurve: number[]
  combinedBenchmarkCurve: number[]
  combinedAlignmentScore: number
  globalClimax: {
    chapterIndex: number
    segmentIndex: number
    maxTension: number
  }
  verdict: 'EXCELLENT' | 'GOOD' | 'WARNING_DROP' | 'WARNING_FLAT' | 'FAIR'
  verdictTitle: string
  cliffhangerRating: 'STRONG' | 'MODERATE' | 'WEAK'
  recommendations: string[]
}

export interface ChapterRetentionItem {
  chapterIndex: number
  charCount: number
  startRetention: number
  endRetention: number
  chapterChurnPct: number
  retentionRate: number
  hotspotsCount: number
  avgTension: number
  maxTension: number
}

export interface DropoffHotspot {
  chapterIndex: number
  segmentIndex: number
  segmentLabel: string
  riskLevel: 'CRITICAL' | 'HIGH' | 'MEDIUM'
  estimatedDropPct: number
  reason: string
  fixSuggestion: string
}

export interface ReaderRetentionResult {
  benchmark: string
  benchmarkName: string
  pointsPerChapter: number
  totalChapters: number
  totalChars: number
  retentionCurve: number[]
  finalRetentionRate: number
  totalDropPct: number
  overallGrade: 'S' | 'A' | 'B' | 'C'
  gradeDescription: string
  chaptersRetention: ChapterRetentionItem[]
  dropoffHotspots: DropoffHotspot[]
  retentionAdvice: string[]
}

export interface ProjectMeta {
  project: string
  platform: string
  genre: string
  targetWords: number
  summary: string
  meta: Record<string, unknown>
  createdAt: number
  updatedAt: number
}

export interface ExportResult {
  filename: string
  content?: string
  contentBase64?: string
  // 后端实际支持 5 种；原先只声明 3 种，epub/shunn 走的是 any 通道
  format: 'txt' | 'md' | 'docx' | 'epub' | 'shunn'
  chapters: number
  words: number
  /** Shunn 投稿稿专用：作者名/联系方式仍为占位符时为 true */
  authorMissing?: boolean
}

export interface DeslopIssue {
  type: string
  label: string
  snippet: string
  index: number
  weight: number
  suggestion: string
}

export interface DeslopResult {
  aiScore: number
  verdict: 'NATURAL' | 'MILD' | 'NOTICEABLE' | 'SEVERE'
  verdictCn: string
  stats: {
    wordCount: number
    sentenceCount: number
    issuesCount: number
    rangDensity: number
    adverbDensity?: number
  }
  issues: DeslopIssue[]
  suggestions: string[]
}

export interface WordCountResult {
  total: number
  cjkChars: number
  enWords: number
  readingTimeMinutes: number
  primaryLanguage: 'zh' | 'en' | 'unknown'
}

export interface OutlineItem {
  id: number; project: string; kind: 'volume' | 'chapter'; title: string
  summary: string; status: 'planned' | 'writing' | 'done'; sortOrder: number
  createdAt: string; updatedAt: string
}

export interface CharacterCard {
  id: number; project: string; name: string; role: string
  description: string; extra: string; createdAt: string; updatedAt: string
}

export interface NoteItem {
  id: number; project: string; title: string; content: string
  createdAt: string; updatedAt: string
}

export interface WritingStats {
  project: string; todayWords: number; todayChapters: number
  totalWords: number; totalChapters: number; streakDays: number
  history: { date: string; words: number; chapters: number }[]
}

// 质检
export const qualityApi = {
  check: (body: Record<string, unknown>) => post<Record<string, unknown>>('/quality/check', body),
  book: (body: Record<string, unknown>) => post<Record<string, unknown>>('/quality/book', body),
  qc: (body: Record<string, unknown>) => post<import('../types').QualityTaskState>('/quality/qc', body),
  taskState: (taskId: string) => get<import('../types').QualityTaskState>(`/quality/tasks/${taskId}`),
  reports: () => get<import('../types').QcReportItem[]>('/quality/reports'),
  report: (name: string, format: 'md' | 'json' = 'md') =>
    get<{ name: string; format: string; content: string }>(
      `/quality/reports/${encodeURIComponent(name)}?format=${format}`,
    ),
}

// 系统
export const systemApi = {
  status: () => get<Record<string, unknown>>('/system/status'),
  // Agent 接入信息（S4）：真实监听地址 / 令牌 / 可复制命令
  agentInfo: () => get<Record<string, unknown>>('/system/agent-info'),
  compliance: (body?: Record<string, unknown>) => post<Record<string, unknown>>('/system/compliance', body ?? {}),
  models: () => get<Record<string, unknown>>('/system/models'),
  settings: () => get<Record<string, unknown>>('/system/settings'),
  updateSettings: (body: Record<string, unknown>) => put<Record<string, unknown>>('/system/settings', body),
  resetSettings: () => post<Record<string, unknown>>('/system/settings/reset'),
}

// 高级分析
export const advancedApi = {
  distillStatus: (genre: string) => get<Record<string, unknown>>(`/advanced/distill/${encodeURIComponent(genre)}`),
  distillRun: (genre: string) => post<Record<string, unknown>>(`/advanced/distill/${encodeURIComponent(genre)}`),
  batchStatus: () => get<Record<string, unknown>>('/advanced/batch-status'),
  aggregate: (genre: string) => get<Record<string, unknown>>(`/advanced/aggregate/${encodeURIComponent(genre)}`),
}

// 模型管理
export const modelApi = {
  list: () => get<Record<string, unknown>>('/models'),
  presets: () => get<Record<string, unknown>>('/models/presets'),
  get: (id: string) => get<Record<string, unknown>>(`/models/${encodeURIComponent(id)}`),
  add: (body: Record<string, unknown>) => post<Record<string, unknown>>('/models', body),
  update: (id: string, body: Record<string, unknown>) => put<Record<string, unknown>>(`/models/${encodeURIComponent(id)}`, body),
  delete: (id: string) => del<Record<string, unknown>>(`/models/${encodeURIComponent(id)}`),
  setKey: (id: string, apiKey: string) => post<Record<string, unknown>>(`/models/${encodeURIComponent(id)}/key`, { api_key: apiKey }),
  // 后端允许最长 3600 秒；另留 60 秒传输余量，避免健康但慢的模型被前端提前 abort。
  test: (id: string) =>
    typedRequest<Record<string, unknown>>(
      'POST', `/models/${encodeURIComponent(id)}/test`, undefined, 3_660_000,
    ),
}

// 资产
export const assetApi = {
  list: (params?: { kind?: string; limit?: number; offset?: number }) => {
    const q = new URLSearchParams()
    if (params?.kind) q.set('kind', params.kind)
    if (params?.limit) q.set('limit', String(params.limit))
    if (params?.offset) q.set('offset', String(params.offset))
    const qs = q.toString()
    return get<Record<string, unknown>>(`/assets${qs ? `?${qs}` : ''}`)
  },
  // 必须走 getRaw：content 是资产 JSON 本体，会被编辑器原样写回后端。
  detail: (kind: string, id: string) =>
    getRaw<Record<string, unknown>>(`/assets/${kind}/${encodeURIComponent(id)}`),
  update: (kind: string, id: string, content: Record<string, unknown>) =>
    put<Record<string, unknown>>(`/assets/${kind}/${encodeURIComponent(id)}`, { content }),
  delete: (kind: string, id: string) =>
    del<Record<string, unknown>>(`/assets/${kind}/${encodeURIComponent(id)}`),
}

// 桥段库：只读，直读后端 assets/trope-library.json（见 /api/tropes，返回 total_count）。
export const tropeApi = {
  list: () => get<import('../types').TropeListResult>('/tropes'),
}

// SSE：按 task_id 订阅（写作/质检长任务）
export function subscribeTaskEvents(taskId: string, onEvent: (e: Record<string, unknown>) => void): () => void {
  const params = new URLSearchParams({ task_id: taskId })
  if (HANDSHAKE_TOKEN) params.set('handshake_token', HANDSHAKE_TOKEN)
  if (AUTH_TOKEN) params.set('auth', AUTH_TOKEN)
  const es = new EventSource(`${BASE}/events?${params.toString()}`)
  es.onmessage = (msg) => {
    try {
      const data = JSON.parse(msg.data) as Record<string, unknown>
      onEvent(data)
    } catch (e) {
      console.warn('[sse] 无法解析的任务事件', e)
    }
  }
  es.onerror = () => {
    // SSE 断线：EventSource 会自动重连
  }
  return () => es.close()
}

// 文风集成
export const styleApi = {
  analyze: (body: { text: string; name?: string }) => post<Record<string, unknown>>('/style/analyze', body),
  save: (body: { name: string; style_card: Record<string, unknown> }) => post<Record<string, unknown>>('/style/save', body),
  list: () => get<Record<string, unknown>>('/style/list'),
  get: (name: string) => get<Record<string, unknown>>(`/style/${encodeURIComponent(name)}`),
  delete: (name: string) => del<Record<string, unknown>>(`/style/${encodeURIComponent(name)}`),
  apply: (body: { style_name: string; base_prompt: string }) => post<Record<string, unknown>>('/style/apply', body),
}

export interface SubmissionDiagnosisResult {
  platform: string
  platformId: string
  chapterNum: number
  charCount: number
  score: number
  grade: string
  signingProb: string
  dialogueRatio: number
  vetoRisks: string[]
  actionableFixes: string[]
}

// 多平台适配
export const platformApi = {
  list: () => get<Record<string, unknown>>('/platform/list'),
  get: (id: string) => get<Record<string, unknown>>(`/platform/${encodeURIComponent(id)}`),
  check: (body: { platform_id: string; chapter_text: string; chapter_title?: string }) =>
    post<Record<string, unknown>>('/platform/check', body),
  diagnose: (body: { platform_id: string; chapter_text: string; chapter_title?: string; chapter_num?: number }) =>
    post<SubmissionDiagnosisResult>('/platform/diagnose', body),
  format: (body: { platform_id: string; chapter_num: number; title: string; content: string }) =>
    post<Record<string, unknown>>('/platform/format', body),
  export: (body: { platform_id: string; book_dir: string }) =>
    post<Record<string, unknown>>('/platform/export', body),
  parseStatBox: (text: string) =>
    post<{ statBoxes: Array<Record<string, unknown>>; count: number }>('/platform/litrpg/stat-box', { text }),
  formatRoyalRoad: (body: {
    title: string
    text: string
    author_note_head?: string
    author_note_foot?: string
    wrap_stat_boxes?: boolean
  }) => post<{ formatted: string; stat_boxes_found: number }>('/platform/royalroad/format', body),
}

// 管理员系统
export interface AdminMe {
  loggedIn: boolean
  username: string
  mustChangePassword?: boolean
}
export interface AdminDashboard {
  version: string
  python: string
  startedAt: string
  uptimeSeconds: number
  books: {
    total: number
    analyzing: number
    items: { bookId: string; title: string; status: string; totalChapters: number }[]
  }
  assetsTotal: number
  reportsTotal: number
  assetsByKind: Record<string, number>
  diskBytes: Record<string, number>
  diskTotalBytes: number
  recentAudit: AdminAuditEntry[]
}
export interface AdminBookSummary {
  bookId: string
  title: string
  status: string
  totalChapters: number
  doneBatches?: number
  totalBatches?: number
}
export interface AdminAuditEntry {
  ts: string
  username: string
  ip: string
  action: string
  detail: string
}
export interface AdminSession {
  id: string
  username: string
  ip: string
  createdAt: string
  expiresAt: string
  current?: boolean
}

export const adminApi = {
  me: () => get<AdminMe>('/admin/me'),
  login: (username: string, password: string) =>
    post<{ username: string; mustChangePassword: boolean }>('/admin/login', { username, password }),
  logout: () => post<{ loggedOut: boolean }>('/admin/logout', {}),
  dashboard: () => get<AdminDashboard>('/admin/dashboard'),
  books: () => get<AdminBookSummary[]>('/admin/books'),
  deleteBook: (bookId: string) => del<{ bookId: string; status: 'ok' | 'partial'; removed: string[]; skipped: string[]; warnings: string[] }>(`/admin/books/${encodeURIComponent(bookId)}`),
  assets: (kind?: string) =>
    get<AssetListResult>(`/admin/assets${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`),
  deleteAsset: (kind: string, id: string) =>
    del<Record<string, unknown>>(`/admin/assets/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`),
  reports: () => get<ReportItem[]>('/admin/reports'),
  audit: (limit = 100, action = '', username = '') => {
    const q = new URLSearchParams({ limit: String(limit) })
    if (action) q.set('action', action)
    if (username) q.set('username', username)
    return get<AdminAuditEntry[]>(`/admin/audit?${q}`)
  },
  changePassword: (oldPassword: string, newPassword: string) =>
    post<{ changed: boolean }>('/admin/change-password', { oldPassword, newPassword }),
  sessions: () => get<AdminSession[]>('/admin/sessions'),
  revokeSession: (id: string) => del<{ revoked: boolean }>(`/admin/sessions/${encodeURIComponent(id)}`),
}

export interface NameGenerateParams {
  kind?: string
  style?: string
  gender?: string
  count?: number
}

export interface NameGenerateResult {
  kind: string
  style: string
  gender: string
  count: number
  names: string[]
}

export interface PoisonFinding {
  line: number
  type: string
  typeName: string
  severity: string
  snippet: string
  matched: string
  reason: string
  suggestion: string
}

export interface PoisonCheckResult {
  score: number
  verdict: string
  totalIssues: number
  findings: PoisonFinding[]
  /** 实际扫描行数（后端上限 MAX_SCAN_LINES） */
  scannedLines?: number
  /** 全文行数；与 scannedLines 不等说明结论不完整 */
  totalLines?: number
  /** 是否因超长只扫描了一部分——为 true 时结论不能当作「全书安全」 */
  truncated?: boolean
}

export interface GoldfingerItem {
  id: string
  name: string
  category: string
  triggerMechanism: string
  costAndLimits: string[]
  progressionCurve: string
  antiCollapseRule: string
}

export interface HookItem {
  id: string
  name: string
  genre: string
  first300Words: string
  chapter1Beat: string
  chapter2Beat: string
  chapter3Beat: string
}

export interface TabooItem {
  id: string
  name: string
  severity: string
  description: string
  readerReaction: string
  fixSuggestion: string
}

export interface ShuangdianItem {
  id: string
  name: string
  category: string
  suppression: string
  buildUp: string
  mockery: string
  silence: string
  crush: string
  spectators: string
  upgradePath: string
  antiFatigueTip: string
}

export interface WorldTierItem {
  tier: string
  powerDesc: string
  breakthroughCost: string
}

export interface WorldSystemItem {
  id: string
  name: string
  genre: string
  tierLadder: WorldTierItem[]
  ironRules: string[]
  currencyAndResources: string
  powerCollapseWarning: string
}

export interface DialogueItem {
  id: string
  name: string
  category: string
  aiSlopBad: string
  humanGood: string
  subtext: string
  actionBeats: string
  speechProfileTip: string
}

export interface CharacterPersonaItem {
  id: string
  name: string
  roleType: string
  genre: string
  surfaceMask: string
  hiddenContrast: string
  coreMotivation: string
  fatalFlaw: string
  antiCollapseRule: string
  catchphrase: string
  arcProgression: string
}

export interface SensoryBreakdown {
  vision: string
  physiology: string
  touchAndTemp: string
  soundAndSilence: string
}

export interface EmotionItem {
  id: string
  emotionScene: string
  category: string
  aiClicheExample: string
  sensoryBreakdown: SensoryBreakdown
  environmentalResonance: string
  masterProseSample: string
  writingRhythmTip: string
}

export const toolsApi = {
  generateNames: (params?: NameGenerateParams) => {
    const q = new URLSearchParams()
    if (params?.kind) q.set('kind', params.kind)
    if (params?.style) q.set('style', params.style)
    if (params?.gender) q.set('gender', params.gender)
    if (params?.count) q.set('count', String(params.count))
    return get<NameGenerateResult>(`/tools/names?${q}`)
  },
  checkPoison: (text: string) => post<PoisonCheckResult>('/tools/poison-check', { text }),
  getGoldfingers: () => get<{ totalCount: number; goldfingers: GoldfingerItem[] }>('/tools/goldfingers'),
  getHooks: () => get<{ totalCount: number; hooks: HookItem[] }>('/tools/hooks'),
  getTaboos: () => get<{ totalCount: number; taboos: TabooItem[] }>('/tools/taboos'),
  getShuangdians: () => get<{ totalCount: number; shuangdians: ShuangdianItem[] }>('/tools/shuangdians'),
  getWorlds: () => get<{ totalCount: number; worlds: WorldSystemItem[] }>('/tools/worlds'),
  getDialogues: () => get<{ totalCount: number; dialogues: DialogueItem[] }>('/tools/dialogues'),
  getCharacters: () => get<{ totalCount: number; characters: CharacterPersonaItem[] }>('/tools/characters'),
  getEmotions: () => get<{ totalCount: number; emotions: EmotionItem[] }>('/tools/emotions'),
}

export interface EssenceBook {
  bookId: string
  title: string
  genre: string
  platform: string
  totalChapters: number
  totalChars: number
  /** 纲要模板（人工整理、无全文）；true 时 totalChars/totalChapters 只是参考值。 */
  isCurated?: boolean
  /** zh / en：海外标杆的 totalChars 是英文字符数，展示单位不同。 */
  language?: 'zh' | 'en'
  avgChapterLen: number
  dialogueRatio: number
  rhythmClimaxInterval: number
  aiSlopScore: number
  summary: string
  meta: Record<string, unknown>
  // 2026-11-03：后端返回 ISO 字符串（如 "2026-10-11T18:05:47+00:00"），
  // 此前声明为 number，与事实不符——按数字比较/格式化的代码会静默出错。
  createdAt: string
  updatedAt: string
}

export interface EssenceAsset {
  id: number
  bookId: string
  category: 'outline' | 'hook' | 'opening' | 'character' | 'persona' | 'trope' | 'style' | string
  title: string
  content: string
  summary: string
  tags: string
  genre: string
  platform: string
  rating: number
  userNote: string
  // 同 EssenceBook：后端返回 ISO 字符串，不是时间戳数字
  createdAt: string
  updatedAt: string
}

export interface EssenceMacroAnalysisResult {
  bookId: string
  title: string
  genre: string
  platform: string
  totalChapters: number
  totalChars: number
  avgChapterLen: number
  dialogueRatio: number
  rhythmClimaxInterval: number
  aiSlopScore: number
  openingThreeChapters: Array<{
    chapterIndex: number
    title: string
    charCount: number
    hookType: string
    hasPayoffOrAnticipation: boolean
    dialogueRatio: number
    excerpt: string
  }>
  highFrequencySpeechPatterns: Array<{
    phrase: string
    count: number
  }>
  suggestedAssets: Array<{
    category: string
    title: string
    summary: string
    content: string
  }>
}

export const essenceApi = {
  listBooks: (params?: { genre?: string; platform?: string }) => {
    const q = new URLSearchParams()
    if (params?.genre) q.set('genre', params.genre)
    if (params?.platform) q.set('platform', params.platform)
    const qs = q.toString()
    return get<{ books: EssenceBook[] }>(`/essence/books${qs ? `?${qs}` : ''}`)
  },
  getBook: (bookId: string) => get<EssenceBook>(`/essence/books/${encodeURIComponent(bookId)}`),
  deleteBook: (bookId: string) => del<{ deleted: boolean; bookId: string }>(`/essence/books/${encodeURIComponent(bookId)}`),
  getStats: () => get<EssenceStats>('/essence/stats'),
  analyzeMacro: (body: {
    title: string
    text: string
    genre?: string
    platform?: string
    book_id?: string
    /** 后端默认 true（自动写 4 条资产）；前端传 false 改为用户逐条「沉淀入库」。 */
    auto_save_assets?: boolean
  }) => post<EssenceMacroAnalysisResult>('/essence/analyze', body),
  listAssets: (params?: { book_id?: string; category?: string; tag?: string; genre?: string; platform?: string; query?: string }) => {
    const q = new URLSearchParams()
    if (params?.book_id) q.set('book_id', params.book_id)
    if (params?.category) q.set('category', params.category)
    if (params?.tag) q.set('tag', params.tag)
    if (params?.genre) q.set('genre', params.genre)
    if (params?.platform) q.set('platform', params.platform)
    if (params?.query) q.set('query', params.query)
    const qs = q.toString()
    return get<{ assets: EssenceAsset[] }>(`/essence/assets${qs ? `?${qs}` : ''}`)
  },
  createAsset: (body: {
    book_id: string
    category: string
    title: string
    content: string
    summary?: string
    tags?: string
    genre?: string
    platform?: string
    rating?: number
    user_note?: string
  }) => post<EssenceAsset>('/essence/assets', body),
  deleteAsset: (assetId: number) => del<{ deleted: boolean; assetId: number }>(`/essence/assets/${assetId}`),
  adoptAsset: (body: { asset_id: number; project: string; target_kind?: string }) =>
    post<{ adopted: boolean; targetKind: string; recordId: number }>('/essence/adopt', body),
  adoptBook: (bookId: string, project: string) =>
    post<{ adopted: boolean; bookId: string; totalAdopted: number }>(`/essence/books/${encodeURIComponent(bookId)}/adopt-all`, { project }),
  listChains: (bookId?: string) => {
    const q = bookId ? `?book_id=${encodeURIComponent(bookId)}` : ''
    return get<{ chains: EssenceChain[] }>(`/essence/chains${q}`)
  },
  createChain: (body: {
    book_id: string
    title: string
    category?: string
    plant_chapter?: number
    reveal_chapter?: number
    climax_chapter?: number
    description?: string
    status?: string
  }) => post<EssenceChain>('/essence/chains', body),
  deleteChain: (chainId: number) => del<{ deleted: boolean; chainId: number }>(`/essence/chains/${chainId}`),

  /** 导出全书五维大纲 Markdown */
  exportOutline: (bookId: string) =>
    get<{ bookId: string; markdown: string }>(`/essence/books/${encodeURIComponent(bookId)}/export-outline`),

  /** 导出分章节拍轻提纲 Markdown */
  exportBeats: (bookId: string) =>
    get<{ bookId: string; markdown: string }>(`/essence/books/${encodeURIComponent(bookId)}/export-beats`),

  /** 宪法正典审查（返回合规分数与违禁列表） */
  checkConstitution: (body: {
    text: string
    rules?: any[]
    characters_forbidden?: Record<string, string[]>
  }) => post<ConstitutionCheckResult>('/essence/constitution/check', body),
}

// 注意：这些类型声明的是**运行时**键名，即 deepToCamel 转换后的 camelCase。
// 后端源码里写的是 snake_case，但 client.ts 统一转换过——按 snake 声明会让
// TS 与实际数据相反，掩盖「读到 undefined」类缺陷（2026-11-05 修）。
export interface ConstitutionViolation {
  ruleId: string
  ruleName: string
  matchedTerm: string
  lineNo: number
  snippet: string
  severity: string
}

export interface CharacterVoiceAlert {
  character: string
  forbiddenPhrase: string
  lineNo: number
  snippet: string
}

export interface ConstitutionCheckResult {
  complianceScore: number
  isCompliant: boolean
  violations: ConstitutionViolation[]
  characterVoiceAlerts: CharacterVoiceAlert[]
  summary: string
}

export interface EssenceStats {
  totalBooks: number
  totalChars: number
  totalChapters: number
  totalAssets: number
  totalChains: number
  curatedBooks?: number
  measuredBooks?: number
  genreDistribution: Record<string, number>
  categoryDistribution: Record<string, number>
}

export interface EssenceChain {
  id: number
  bookId: string
  title: string
  category: string
  plantChapter: number
  revealChapter: number
  climaxChapter: number
  description: string
  status: 'planted' | 'developing' | 'revealed' | 'recycled'
  createdAt: number
  updatedAt: number
}

