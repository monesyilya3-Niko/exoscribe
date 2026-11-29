// 一键分析控制条：题材下拉（必填，来自 /api/genres）+ 「一键分析」按钮 + 任务状态。
import { useEffect, useRef, useState, useMemo } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Chip from '@mui/material/Chip'
import Typography from '@mui/material/Typography'
import CircularProgress from '@mui/material/CircularProgress'
import FormControl from '@mui/material/FormControl'
import InputLabel from '@mui/material/InputLabel'
import Select from '@mui/material/Select'
import MenuItem from '@mui/material/MenuItem'
import { useApp } from '../state/AppContext'
import { getGenres } from '../api/client'
import { useI18n } from '../state/I18nContext'
import { inferGenreFromFilename } from '../utils/inferGenre'
import type { TaskStatus } from '../types'
import { friendlyError } from '../api/client'
import DisabledTooltipButton from './common/DisabledTooltipButton'

const STATUS_KEYS: Record<TaskStatus, string> = {
  idle: 'analysis_status_idle',
  running: 'analysis_status_running',
  paused: 'analysis_status_paused',
  done: 'analysis_status_done',
  partial: 'analysis_status_partial',
  error: 'analysis_status_error',
}

const STATUS_COLOR: Record<TaskStatus, 'default' | 'primary' | 'success' | 'error' | 'warning'> = {
  idle: 'default',
  running: 'primary',
  paused: 'warning',
  done: 'success',
  partial: 'warning',
  error: 'error',
}

export interface AnalysisControlBarProps {
  /** 一键分析完成后回调（切到结果页）。 */
  onGoResult: () => void
  /** 切到进度/离线接管页回调（可选，传入选定题材触发离线量化与接管面板）。 */
  onGoProgress?: (genre?: string) => void
  /** 同步当前选定题材给父级工作台。 */
  onGenreChange?: (genre: string) => void
}

export default function AnalysisControlBar({ onGoResult, onGoProgress, onGenreChange }: AnalysisControlBarProps) {
  const { t } = useI18n()
  const { book, overview, status, batchStates, runFullAnalysis, pauseAnalysis, resumeAnalysis, retryFailed } = useApp()
  const [genres, setGenres] = useState<string[]>([])
  const [genre, setGenre] = useState('')
  const [inferredFromFilename, setInferredFromFilename] = useState<string | null>(null)
  // 记录已经自动推断过题材的 bookId：保证「每本书只自动填一次」，
  // 避免重新挂载时覆盖用户手动改过的选择。
  const autoInferredForRef = useRef<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [errorKey, setErrorKey] = useState<string | null>(null)
  const [rawError, setRawError] = useState<string | null>(null)
  // 事前提示（篇幅偏短 → 报告很可能不达万字门槛）。可关闭，不阻断分析。
  const [preflightWarning, setPreflightWarning] = useState<string | null>(null)

  // P0-4：题材列表来自后端注册表（与后端校验同源），必填，无"未知"默认值。
  //
  // 依赖说明：effect 里用到书名做题材推断，所以必须把书名纳入依赖——
  // 只依赖 bookId 会让"同一本书改名后重新推断"失效，也是 react-hooks 报
  // missing dependency 的原因。提取成稳定字符串避免以整个 book 对象作依赖
  // （对象引用每次刷新都变，会导致疯狂重跑）。
  const bookId = book?.bookId || ((book as unknown as Record<string, unknown> | undefined)?.id as string | undefined)
  const onGenreChangeRef = useRef(onGenreChange)
  onGenreChangeRef.current = onGenreChange
  const bookTitleForInfer =
    ((book as unknown as Record<string, unknown> | undefined)?.title as string)
    || ((book as unknown as Record<string, unknown> | undefined)?.name as string)
    || book?.sourcePath
    || ''

  useEffect(() => {
    let cancelled = false
    getGenres()
      .then((list) => {
        if (cancelled) return
        setGenres(list)
        // WS-A3：从文件名自动推断题材（可手动覆盖）。
        // 每本书只自动填一次：否则组件重新挂载（切换工作台再回来）会把用户
        // 手动改过的题材又覆盖回推断值——2026-10-29 复查发现的实际缺陷。
        if (bookId && autoInferredForRef.current !== bookId) {
          const inferred = inferGenreFromFilename(bookTitleForInfer, list)
          if (inferred) {
            autoInferredForRef.current = bookId
            setGenre(inferred)
            setInferredFromFilename(inferred)
            onGenreChangeRef.current?.(inferred)
          }
        }
      })
      .catch(() => {
        if (!cancelled) setErrorKey('analysis_err_load_genres')
      })
    return () => {
      cancelled = true
    }
  }, [bookId, bookTitleForInfer])

  const taskStatus: TaskStatus = status?.status ?? 'idle'
  const isRunning = taskStatus === 'running'
  const isPaused = taskStatus === 'paused'
  const hasFailed = useMemo(
    () => Object.values(batchStates ?? {}).some((b) => b?.status === 'failed'),
    [batchStates],
  )

  const disabledReason = useMemo(() => {
    if (!book) return t('analysis_need_file')
    if (!genre) return t('analysis_need_genre')
    if (overview && (!overview.modelConfigured || overview.modelReady === false)) return t('analysis_need_model')
    return ''
  }, [book, genre, overview, t])

  const isDisabled = busy || isRunning || !genre || Boolean(overview && (!overview.modelConfigured || overview.modelReady === false))

  const doRun = async () => {
    if (!genre) {
      setErrorKey('analysis_err_select_genre')
      return
    }
    setBusy(true)
    setErrorKey(null)
    setRawError(null)
    try {
      // 2026-11-23：暂停状态下主按钮仍可点，但 runFullAnalysis 必然 409。
      // 暂停时把主按钮语义改成「继续分析」，直接恢复后台线程。
      if (isPaused && typeof resumeAnalysis === 'function') {
        await resumeAnalysis(genre)
        if (onGoProgress) onGoProgress(genre)
        return
      }
      const res = await runFullAnalysis(genre)
      // 2026-11-27：后端会在启动前给出「篇幅偏短」提示。此前这条信息被丢掉，
      // 用户拆一本 2 章的书要等十几分钟、烧掉 token 之后才发现报告不达标。
      const warn = (res as { preflightWarning?: string } | void)?.preflightWarning
      if (warn) setPreflightWarning(warn)
      // 2026-11-23：runFullAnalysis 只负责启动后台任务，立刻返回。旧实现随即
      // 跳到「结果」页，看到的是「尚未生成拆书结果」，像点了没反应。正确落点
      // 是进度页（能看到 running 状态、进度与失败原因）。
      if (onGoProgress) onGoProgress(genre)
      else onGoResult()
    } catch (e) {
      // 2026-11-03：此前直接用 e.message，绕过了 friendlyError 的
      // 令牌/体积/符号链接等可操作提示，英文界面下也只会看到后端中文原文。
      setRawError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  const runControlAction = async (fn: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    setErrorKey(null)
    setRawError(null)
    try {
      await fn()
    } catch (e) {
      setRawError(friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  const errorMessage = errorKey ? t(errorKey) : rawError

  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap', py: 0.5 }}>
      {status && (
        <Chip size="small" label={t(STATUS_KEYS[taskStatus] ?? 'analysis_status_idle')} color={STATUS_COLOR[taskStatus]} />
      )}
      {status && (status.done > 0 || status.total > 0) && (
        <Typography variant="caption" color="text.secondary">
          {status.done}/{status.total} {t('analysis_batches_unit')}
        </Typography>
      )}

      {!book ? (
        <Typography variant="caption" color="text.secondary">
          {t('analysis_need_book')}
        </Typography>
      ) : (
        <>
          <FormControl size="small" sx={{ minWidth: 150 }} required>
            <InputLabel id="genre-select-label">{t('analysis_genre_label')}</InputLabel>
            <Select
              labelId="genre-select-label"
              value={genre}
              label={t('analysis_genre_label')}
              onChange={(e) => {
                setGenre(e.target.value)
                setInferredFromFilename(null)
                onGenreChange?.(e.target.value)
              }}
              sx={{ fontSize: 13 }}
            >
              {genres.map((g) => (
                <MenuItem key={g} value={g} sx={{ fontSize: 13 }}>
                  {g}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          {inferredFromFilename && genre === inferredFromFilename && (
            <Chip
              size="small"
              label={t('analysis_genre_auto_hint', undefined, { genre: inferredFromFilename })}
              onDelete={() => setInferredFromFilename(null)}
              sx={{ fontSize: 11 }}
            />
          )}
          <DisabledTooltipButton disabled={isDisabled} disabledReason={disabledReason}>
            <Button
              variant="contained"
              size="small"
              disabled={isDisabled}
              onClick={doRun}
              startIcon={busy ? <CircularProgress size={14} color="inherit" /> : undefined}
            >
              {isRunning
                ? t('analysis_btn_running')
                : isPaused
                  ? t('analysis_btn_resume', '继续分析')
                  : t('analysis_btn_start')}
            </Button>
          </DisabledTooltipButton>
          {isRunning && typeof pauseAnalysis === 'function' && (
            <Button
              size="small"
              variant="outlined"
              color="warning"
              disabled={busy}
              onClick={() => void runControlAction(() => pauseAnalysis())}
            >
              {t('analysis_btn_pause', '暂停')}
            </Button>
          )}
          {isPaused && typeof resumeAnalysis === 'function' && (
            <Button
              size="small"
              variant="outlined"
              color="primary"
              disabled={busy}
              onClick={() => void runControlAction(() => resumeAnalysis(genre || undefined))}
            >
              {t('analysis_btn_resume', '继续')}
            </Button>
          )}
          {!isRunning && hasFailed && typeof retryFailed === 'function' && (
            <Button
              size="small"
              variant="outlined"
              color="error"
              disabled={busy}
              onClick={() => void runControlAction(() => retryFailed())}
            >
              {t('analysis_btn_retry_failed', '重试失败批')}
            </Button>
          )}
          {bookId && onGoProgress && (
            <Button
              size="small"
              variant="outlined"
              disabled={busy}
              onClick={() => onGoProgress(genre || 'unknown')}
            >
              {t('analysis_btn_offline', '离线量化拆解 & 接管包')}
            </Button>
          )}
        </>
      )}

      {preflightWarning && (
        <Alert
          severity="warning"
          sx={{ mt: 1, py: 0.25 }}
          onClose={() => setPreflightWarning(null)}
        >
          {preflightWarning}
        </Alert>
      )}

      {errorMessage && (
        <Typography variant="caption" color="error.main">
          {errorMessage}
        </Typography>
      )}
    </Box>
  )
}
