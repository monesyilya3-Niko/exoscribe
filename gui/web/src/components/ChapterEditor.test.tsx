// ChapterEditor 回归用例（对应交接文档待办 ③）。
//
// 覆盖 2026-09-29 bug 狩猎修的两个行为：
//   1) 外部非空 value 变化必须回同步到编辑器（受控契约）；
//   2) 空段落 / 换行在“纯文本 → HTML → 纯文本”往返中保真。
// 外加：HTML 转义（value 里的 <>& 不得被当成标签解析）、字数统计显示。
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ChapterEditor from './ChapterEditor'
import { toolsApi } from '../api/client'
import { I18nProvider } from '../state/I18nContext'
import { writeStorage, removeStorage } from '../safeStorage'

vi.mock('../api/client', () => ({
  toolsApi: {
    checkPoison: vi.fn().mockResolvedValue({
      score: 0,
      verdict: '安全：未发现明显弃坑毒点，行文节奏舒畅',
      totalIssues: 0,
      findings: [],
    }),
  },
  writingApi: {
    deslop: vi.fn().mockResolvedValue({
      aiScore: 0,
      verdict: 'NATURAL',
      verdictCn: '行文自然',
      stats: {
        wordCount: 100,
        sentenceCount: 5,
        issuesCount: 0,
        rangDensity: 0,
      },
      issues: [],
      suggestions: [],
    }),
  },
  essenceApi: {
    checkConstitution: vi.fn().mockResolvedValue({
      complianceScore: 100,
      isCompliant: true,
      violations: [],
      characterVoiceAlerts: [],
      summary: '全章设定完美合规',
    }),
  },
  friendlyError: (e: unknown) => String(e),
}))

const noop = vi.fn()

/** 取编辑器内各 <p> 的纯文本，按 \n 连接（模拟 getText 的块分隔语义）。 */
function editorParagraphs(container: HTMLElement): string {
  const ps = container.querySelectorAll('.tiptap > p')
  return Array.from(ps)
    .map((p) => p.textContent ?? '')
    .join('\n')
}

describe('ChapterEditor', () => {
  it('初始渲染显示传入的纯文本', async () => {
    const { container } = render(<ChapterEditor value="温霜禾抱着礼物盒" onChange={noop} />)
    await screen.findByText('温霜禾抱着礼物盒')
    expect(container.querySelector('.tiptap')?.textContent).toContain('温霜禾抱着礼物盒')
  })

  it('外部非空 value 变化会同步回编辑器（受控契约）', async () => {
    const { container, rerender } = render(<ChapterEditor value="第一版正文" onChange={noop} />)
    await screen.findByText('第一版正文')
    rerender(<ChapterEditor value="第二版正文" onChange={noop} />)
    await screen.findByText('第二版正文')
    expect(container.querySelector('.tiptap')?.textContent).not.toContain('第一版正文')
  })

  it('外部 value 清空会清空编辑器', async () => {
    const { container, rerender } = render(<ChapterEditor value="待清空的正文" onChange={noop} />)
    await screen.findByText('待清空的正文')
    rerender(<ChapterEditor value="" onChange={noop} />)
    // clearContent 后编辑器只剩一个空段落
    const ps = container.querySelectorAll('.tiptap > p')
    expect(ps.length).toBe(1)
    expect(ps[0].textContent).toBe('')
  })

  it('空段落保真：中间的空行往返不丢失', async () => {
    const { container } = render(<ChapterEditor value={'甲段落\n\n丙段落'} onChange={noop} />)
    await screen.findByText('甲段落')
    // 三个 <p>：甲 / 空 / 丙，join 后还原原文
    expect(editorParagraphs(container)).toBe('甲段落\n\n丙段落')
  })

  it('多段带空行外部灌入不会触发 onChange 空行翻倍（防 2^N \\n 爆炸）且排查读取单 \\n 分隔', async () => {
    const onChange = vi.fn()
    const { rerender } = render(<ChapterEditor value="初始段落" onChange={onChange} />)
    await screen.findByText('初始段落')
    onChange.mockClear()

    // 外部受控更新多段落文本：emitUpdate: false 不得反向触发 onUpdate/onChange，更不得产生 \n\n\n\n
    rerender(<ChapterEditor value={'第一段\n\n第二段'} onChange={onChange} />)
    await screen.findByText('第一段')
    expect(onChange).not.toHaveBeenCalled()
    for (const call of onChange.mock.calls) {
      expect(call[0]).not.toContain('\n\n\n\n')
    }

    // 毒点排查读取 editor.getText({ blockSeparator: '\n' })，保持精确单空行 '第一段\n\n第二段'
    vi.mocked(toolsApi.checkPoison).mockClear()
    const btn = await screen.findByText('🛡️ 毒点避雷排查')
    fireEvent.click(btn)
    await waitFor(() => {
      expect(toolsApi.checkPoison).toHaveBeenCalledWith('第一段\n\n第二段')
    })
  })

  it('多段换行保真', async () => {
    const { container } = render(<ChapterEditor value={'第一段\n第二段\n第三段'} onChange={noop} />)
    await screen.findByText('第一段')
    expect(editorParagraphs(container)).toBe('第一段\n第二段\n第三段')
  })

  it('value 中的 HTML 特殊字符被转义，不解析为标签', async () => {
    const { container } = render(<ChapterEditor value={'a<b>&"引号"'} onChange={noop} />)
    await screen.findByText('a<b>&"引号"')
    // 纯文本模式：编辑器内不得出现真正的 <b> 元素
    expect(container.querySelector('.tiptap b')).toBeNull()
  })

  it('显示实时字数', async () => {
    render(<ChapterEditor value="你好世界" onChange={noop} />)
    await screen.findByText('4 字')
  })

  it('达到目标字数显示达标提示', async () => {
    render(<ChapterEditor value="你好世界" onChange={noop} targetChars={4} />)
    await screen.findByText('已达目标 4 字')
  })

  it('点击毒点避雷排查按钮弹出诊断弹窗', async () => {
    render(<ChapterEditor value="主角一剑横扫八荒，斩灭妖邪。" onChange={noop} />)
    const btn = await screen.findByText('🛡️ 毒点避雷排查')
    fireEvent.click(btn)

    await waitFor(() => {
      expect(screen.getByText('🛡️ 章节毒点排查诊断')).toBeDefined()
      expect(screen.getByText(/未命中任何已知的过度憋屈/)).toBeDefined()
    })

    const closeBtn = screen.getByText('关闭并返回写作')
    fireEvent.click(closeBtn)
  })

  it('点击去AI味体检按钮弹出诊断弹窗', async () => {
    render(<ChapterEditor value="主角一剑横扫八荒，斩灭妖邪。" onChange={noop} />)
    const btn = await screen.findByText('✨ 去AI味体检')
    fireEvent.click(btn)

    await waitFor(() => {
      expect(screen.getByText('✨ 章节去 AI 味诊断')).toBeDefined()
      expect(screen.getByText(/未检测到任何程式化套路/)).toBeDefined()
    })

    const closeBtn = screen.getByText('关闭并返回写作')
    fireEvent.click(closeBtn)
  })

  it('点击设定宪法审查按钮弹出诊断弹窗', async () => {
    render(<ChapterEditor value="主角推开房门，点燃烛火。" onChange={noop} />)
    const btn = await screen.findByText('📜 设定宪法审查')
    fireEvent.click(btn)

    await waitFor(() => {
      expect(screen.getByText('📜 章节设定与世界观宪法审查')).toBeDefined()
      expect(screen.getByText(/全章设定完美合规/)).toBeDefined()
    })

    const closeBtn = screen.getByText('关闭并返回写作')
    fireEvent.click(closeBtn)
  })

  it('在 en-US 语言环境下渲染英文动作按钮与单位', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <ChapterEditor value="A cold wind howled across the frozen wasteland." onChange={noop} />
        </I18nProvider>,
      )
      await screen.findByText('🛡️ Anti-Poison Check')
      expect(screen.getByText('✨ Anti-Slop Audit')).toBeDefined()
      expect(screen.getByText('📜 Novel Constitution')).toBeDefined()
      expect(screen.getByText(/words/)).toBeDefined()
    } finally {
      removeStorage('novellab.locale')
    }
  })

  it('在 en-US 语言环境下打开毒点排查弹窗渲染英文标题与警报', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <ChapterEditor value="A cold wind howled across the frozen wasteland." onChange={noop} />
        </I18nProvider>,
      )
      const poisonBtn = await screen.findByText('🛡️ Anti-Poison Check')
      fireEvent.click(poisonBtn)
      await waitFor(() => {
        expect(screen.getByText('🛡️ Chapter Anti-Poison Audit')).toBeDefined()
        expect(screen.getByText(/Smooth narrative flow!/)).toBeDefined()
        expect(screen.getByText('Close & Return')).toBeDefined()
      })
    } finally {
      removeStorage('novellab.locale')
    }
  })

  it('在 en-US 语言环境下打开去AI味体检弹窗渲染英文标题与警报', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <ChapterEditor value="A cold wind howled across the frozen wasteland." onChange={noop} />
        </I18nProvider>,
      )
      const deslopBtn = await screen.findByText('✨ Anti-Slop Audit')
      fireEvent.click(deslopBtn)
      await waitFor(() => {
        expect(screen.getByText('✨ Chapter Anti-Slop Audit')).toBeDefined()
        expect(screen.getByText(/Prose flows naturally/)).toBeDefined()
        expect(screen.getByText('Close & Return')).toBeDefined()
      })
    } finally {
      removeStorage('novellab.locale')
    }
  })

  it('在 en-US 语言环境下打开设定宪法审查弹窗渲染英文标题与关闭按钮', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <ChapterEditor value="A cold wind howled across the frozen wasteland." onChange={noop} />
        </I18nProvider>,
      )
      const constBtn = await screen.findByText('📜 Novel Constitution')
      fireEvent.click(constBtn)
      await waitFor(() => {
        expect(screen.getByText('📜 Novel Constitution & Canon Audit')).toBeDefined()
        expect(screen.getByText('Close & Return')).toBeDefined()
      })
    } finally {
      removeStorage('novellab.locale')
    }
  })

  it('在 en-US 语言环境下正文为空点击排查给出英文提示', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <ChapterEditor value="" onChange={noop} />
        </I18nProvider>,
      )
      const poisonBtn = await screen.findByText('🛡️ Anti-Poison Check')
      fireEvent.click(poisonBtn)
      await waitFor(() => {
        expect(screen.getByText('Draft is empty. Please enter chapter text first.')).toBeDefined()
      })
    } finally {
      removeStorage('novellab.locale')
    }
  })
})

describe('ChapterEditor 可访问性', () => {
  it('正文编辑器必须有可访问名称（读屏用户要知道这是章节正文框）', () => {
    render(
      <I18nProvider initialLocale="zh-CN">
        <ChapterEditor value="" onChange={() => {}} />
      </I18nProvider>,
    )
    // Tiptap 的 contenteditable 通过 editorProps 带上 role=textbox + aria-label；
    // 此前它没有任何名称，真机 a11y 审计会把它标成「无名称的可聚焦控件」。
    const editor = screen.getByRole('textbox')
    expect(editor).toHaveAttribute('aria-label')
    expect((editor.getAttribute('aria-label') || '').length).toBeGreaterThan(0)
  })
})
