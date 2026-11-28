import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import DeslopPanel, { QUICK_POLISH_RULE_COUNT } from './DeslopPanel'
import { I18nProvider } from '../state/I18nContext'
import { writeStorage, removeStorage } from '../safeStorage'

const mockDeslop = vi.fn()

vi.mock('../api/client', () => ({
  writingApi: {
    deslop: (...args: unknown[]) => mockDeslop(...args),
  },
  friendlyError: (e: unknown) => String(e),
}))

vi.mock('../state/ThemeModeContext', () => ({
  useThemeMode: () => ({ isDark: false }),
}))

describe('DeslopPanel 去 AI 味诊断面板', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('初始渲染包含标题、输入框与诊断按钮', () => {
    render(<DeslopPanel />)
    expect(screen.getByText('去 AI 味全维度诊断与润色')).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/粘贴待检测的章节/)).toBeInTheDocument()
    expect(screen.getByText('开始去 AI 味诊断')).toBeInTheDocument()
  })

  it('规则示例的条数来自规则表，不写死在文案里', async () => {
    // 2026-11-27：文案曾写死「21 条」，而规则表实际有 23 条；
    // 同一个数字还写死在 i18n 词条里，加规则就得记得改两处。
    // 现在条数由 QUICK_POLISH_RULES.length 派生。
    // 「规则示例对比」按钮仅在已有诊断结果后出现，所以先跑一次诊断。
    expect(QUICK_POLISH_RULE_COUNT).toBeGreaterThan(0)
    mockDeslop.mockResolvedValueOnce({
      aiScore: 10,
      verdict: 'CLEAN',
      verdictCn: '干净',
      stats: { wordCount: 20, sentenceCount: 2, issuesCount: 0, rangDensity: 0 },
      issues: [],
      suggestions: [],
    })
    render(<DeslopPanel />)
    fireEvent.change(screen.getByPlaceholderText(/粘贴待检测的章节/), {
      target: { value: '雨停了，街上没有人。' },
    })
    fireEvent.click(screen.getByText('开始去 AI 味诊断'))
    await waitFor(() => {
      expect(
        screen.getByTitle(new RegExp(`仅 ${QUICK_POLISH_RULE_COUNT} 条固定规则示例`)),
      ).toBeInTheDocument()
    })
    expect(screen.queryByTitle(/仅 21 条固定规则示例/)).toBeNull()
  })

  it('规则示例对比真的执行替换（数据表重构后行为不变）', async () => {
    // 2026-11-27：把 23 条 `p = p.replace(...)` 重构为 QUICK_POLISH_RULES 数据表。
    // 重构最容易出的事就是抄错某条正则——界面不会报错，只是不再替换。
    // 这里挑三条有代表性的规则，走完整交互（诊断 → 对比）验证真的替换了。
    mockDeslop.mockResolvedValueOnce({
      aiScore: 10,
      verdict: 'CLEAN',
      verdictCn: '干净',
      stats: { wordCount: 20, sentenceCount: 2, issuesCount: 0, rangDensity: 0 },
      issues: [],
      suggestions: [],
    })
    const source = '这一刻时间仿佛凝固了。他倒吸了一口凉气。天地之间仿佛只剩下了他心跳的声音。'
    render(<DeslopPanel />)
    fireEvent.change(screen.getByPlaceholderText(/粘贴待检测的章节/), {
      target: { value: source },
    })
    fireEvent.click(screen.getByText('开始去 AI 味诊断'))

    const compareBtn = await screen.findByRole('button', { name: /规则示例对比/ })
    fireEvent.click(compareBtn)

    await waitFor(() => {
      const body = document.body.textContent ?? ''
      expect(body).toContain('四周陷入了一片死寂')
      expect(body).toContain('下意识屏住了呼吸')
      expect(body).toContain('目之所及只剩下')
    })
    // 注意：不能断言「原文套话不再出现」——双栏对比的左栏本来就显示原稿。
  })

  it('输入文本后调用诊断并展示诊断报告', async () => {
    mockDeslop.mockResolvedValueOnce({
      aiScore: 42.5,
      verdict: 'NOTICEABLE',
      verdictCn: 'AI 腔明显（存在高频模板与直陈宣泄）',
      stats: {
        wordCount: 850,
        sentenceCount: 36,
        issuesCount: 2,
        rangDensity: 3.5,
      },
      issues: [
        {
          type: 'hollow_rhetoric',
          label: '时间凝固模板',
          snippet: '这一刻时间仿佛凝固了',
          index: 0,
          weight: 12,
          suggestion: '改为描写周围人物动作的戛然而止。',
        },
      ],
      suggestions: ['警惕玄虚修辞，网文需要的是落地的动作与环境反馈。'],
    })

    render(<DeslopPanel />)
    const textarea = screen.getByPlaceholderText(/粘贴待检测的章节/)
    fireEvent.change(textarea, { target: { value: '这一刻时间仿佛凝固了。' } })

    const btn = screen.getByText('开始去 AI 味诊断')
    fireEvent.click(btn)

    await waitFor(() => {
      expect(mockDeslop).toHaveBeenCalledWith('这一刻时间仿佛凝固了。')
      expect(screen.getByText('42.5')).toBeInTheDocument()
      expect(screen.getByText(/AI 腔明显/)).toBeInTheDocument()
      expect(screen.getByText(/时间凝固模板/)).toBeInTheDocument()
    })
  })

  it('切换到 Exoscribe 英文模式并展示副词占比报告', async () => {
    mockDeslop.mockResolvedValueOnce({
      aiScore: 38.0,
      verdict: 'MILD',
      verdictCn: '轻度模式化（个别英文模板与修辞冗余）',
      stats: {
        wordCount: 320,
        sentenceCount: 18,
        issuesCount: 1,
        rangDensity: 0.0,
        adverbDensity: 5.2,
      },
      issues: [
        {
          type: 'hollow_rhetoric',
          label: 'A testament to 虚辞',
          snippet: 'a testament to',
          index: 0,
          weight: 12,
          suggestion: 'Anchor in concrete actions.',
        },
      ],
      suggestions: ['Cut abstract LLM metaphors.'],
    })

    render(<DeslopPanel />)
    const enToggle = screen.getByText('Exoscribe 英文')
    fireEvent.click(enToggle)

    const textarea = screen.getByPlaceholderText(/粘贴待检测的章节/)
    fireEvent.change(textarea, { target: { value: 'His bravery was a testament to courage.' } })

    const btn = screen.getByText('开始去 AI 味诊断')
    fireEvent.click(btn)

    await waitFor(() => {
      expect(mockDeslop).toHaveBeenCalledWith('His bravery was a testament to courage.', 'en')
      expect(screen.getByText('38')).toBeInTheDocument()
      expect(screen.getByText(/A testament to 虚辞/)).toBeInTheDocument()
      expect(screen.getByText(/5.2%/)).toBeInTheDocument()
    })
  })

  it('在 en-US 语言环境下渲染英文标题、按钮与诊断结果', async () => {
    mockDeslop.mockResolvedValueOnce({
      aiScore: 12.0,
      verdict: 'NATURAL',
      verdictCn: '自然生动（无明显 AI 痕迹）',
      stats: {
        wordCount: 150,
        sentenceCount: 10,
        issuesCount: 0,
        rangDensity: 0.0,
        adverbDensity: 0.0,
      },
      issues: [],
      suggestions: [],
    })

    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <DeslopPanel />
        </I18nProvider>
      )

      expect(screen.getByText('Anti-Slop Full-Spectrum Diagnostics & Polish')).toBeInTheDocument()
      expect(screen.getByPlaceholderText(/Paste chapter or snippet to diagnose/)).toBeInTheDocument()
      expect(screen.getByText('Start Anti-Slop Diagnosis')).toBeInTheDocument()
      expect(screen.getByText('Bilingual Auto')).toBeInTheDocument()
      expect(screen.getByText('Chinese Webnovel')).toBeInTheDocument()
      expect(screen.getByText('Exoscribe English')).toBeInTheDocument()

      const textarea = screen.getByPlaceholderText(/Paste chapter or snippet to diagnose/)
      fireEvent.change(textarea, { target: { value: 'He walked into the stormy night without looking back.' } })

      const btn = screen.getByText('Start Anti-Slop Diagnosis')
      fireEvent.click(btn)

      await waitFor(() => {
        expect(mockDeslop).toHaveBeenCalledWith('He walked into the stormy night without looking back.')
        expect(screen.getByText('12')).toBeInTheDocument()
        expect(screen.getByText('NATURAL')).toBeInTheDocument()
        expect(screen.getByText('Slop Index (lower is more natural)')).toBeInTheDocument()
        expect(screen.getByText('Key Suggestions')).toBeInTheDocument()
        expect(screen.getByText(/Prose is exceptionally natural and vivid/)).toBeInTheDocument()
      })
    } finally {
      removeStorage('novellab.locale')
    }
  })
})
