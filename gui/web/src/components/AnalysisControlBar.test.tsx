// P0-4 AnalysisControlBar 回归：题材必填、下拉加载、失败提示、选择后可分析。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import AnalysisControlBar from './AnalysisControlBar'

const mockGetGenres = vi.fn()

vi.mock('../api/client', () => ({
  getGenres: (...args: unknown[]) => mockGetGenres(...args),
  friendlyError: (e: unknown) => String(e),
}))

// AppContext 的 mock：提供 book 和 runFullAnalysis。
// 用可覆盖的持有者，便于单条用例让 runFullAnalysis 返回事前提示。
const appState = vi.hoisted(() => ({ runFullAnalysis: vi.fn() }))
vi.mock('../state/AppContext', () => ({
  useApp: () => ({
    book: { id: 'test-book', name: '测试书' },
    runFullAnalysis: appState.runFullAnalysis,
  }),
}))

describe('AnalysisControlBar 题材必填', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockGetGenres.mockResolvedValue(['campus-redemption', 'dushi-gaowu'])
  })

  it('加载题材列表并渲染下拉', async () => {
    render(<AnalysisControlBar onGoResult={() => {}} />)
    await waitFor(() => {
      expect(mockGetGenres).toHaveBeenCalled()
    })
    // MUI Select 应渲染
    expect(screen.getAllByLabelText(/题材/).length).toBeGreaterThanOrEqual(1)
  })

  it('未选题材时一键分析按钮禁用', async () => {
    render(<AnalysisControlBar onGoResult={() => {}} />)
    await waitFor(() => {
      expect(mockGetGenres).toHaveBeenCalled()
    })
    const btn = screen.getByRole('button', { name: /一键分析/ })
    expect(btn).toBeDisabled()
  })

  it('后端给出「篇幅偏短」事前提示时必须显示出来', async () => {
    // 2026-11-27：CLI 对 <5 章的稿子直接拒绝拆解，GUI 却一路放行——
    // 用户拆一本 2 章的书，五遍扫描照跑、token 照烧，最后报告必定不达标。
    // 现在后端在启动前返回 preflight_warning，界面必须如实展示。
    appState.runFullAnalysis.mockResolvedValueOnce({
      preflightWarning: '该书篇幅偏短：仅 2 章（建议 ≥5 章）。拆书仍会正常产出资产卡，但万字拆书报告很可能达不到门槛。',
    })
    render(<AnalysisControlBar onGoResult={() => {}} />)
    await waitFor(() => expect(mockGetGenres).toHaveBeenCalled())

    fireEvent.mouseDown(screen.getAllByRole('combobox')[0])
    const option = await screen.findByText('campus-redemption')
    fireEvent.click(option)

    const btn = await screen.findByRole('button', { name: /一键分析/ })
    await waitFor(() => expect(btn).toBeEnabled())
    fireEvent.click(btn)

    await waitFor(() => {
      expect(screen.getByText(/该书篇幅偏短/)).toBeInTheDocument()
    })
    expect(appState.runFullAnalysis).toHaveBeenCalledTimes(1)
  })

  it('没有事前提示时不渲染警告', async () => {
    appState.runFullAnalysis.mockResolvedValueOnce({})
    render(<AnalysisControlBar onGoResult={() => {}} />)
    await waitFor(() => expect(mockGetGenres).toHaveBeenCalled())
    fireEvent.mouseDown(screen.getAllByRole('combobox')[0])
    fireEvent.click(await screen.findByText('campus-redemption'))
    const btn = await screen.findByRole('button', { name: /一键分析/ })
    await waitFor(() => expect(btn).toBeEnabled())
    fireEvent.click(btn)
    await waitFor(() => expect(appState.runFullAnalysis).toHaveBeenCalled())
    expect(screen.queryByText(/篇幅偏短/)).toBeNull()
  })

  it('题材加载失败显示错误提示', async () => {
    mockGetGenres.mockRejectedValueOnce(new Error('网络错误'))
    render(<AnalysisControlBar onGoResult={() => {}} />)
    await waitFor(() => {
      expect(screen.getByText(/题材列表加载失败/)).toBeInTheDocument()
    })
  })

  it('在 en-US 语言环境下正确渲染英文标签与按钮', async () => {
    const { I18nProvider } = await import('../state/I18nContext')
    render(
      <I18nProvider initialLocale="en-US">
        <AnalysisControlBar onGoResult={() => {}} />
      </I18nProvider>,
    )
    await waitFor(() => {
      expect(mockGetGenres).toHaveBeenCalled()
    })
    expect(screen.getAllByLabelText(/Genre/i).length).toBeGreaterThanOrEqual(1)
    const btn = screen.getByRole('button', { name: /One-Click Analysis/i })
    expect(btn).toBeDisabled()
  })

  it('在 en-US 语言环境下题材加载失败显示英文错误', async () => {
    const { I18nProvider } = await import('../state/I18nContext')
    mockGetGenres.mockRejectedValueOnce(new Error('Network error'))
    render(
      <I18nProvider initialLocale="en-US">
        <AnalysisControlBar onGoResult={() => {}} />
      </I18nProvider>,
    )
    await waitFor(() => {
      expect(screen.getByText(/Failed to load genres/i)).toBeInTheDocument()
    })
  })
})

