import { act, render, screen, waitFor, fireEvent } from '@testing-library/react'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import WritingWorkbench from './WritingWorkbench'
import { writingApi } from '../api/client'
import { I18nProvider } from '../state/I18nContext'
import { UiModeProvider } from '../state/UiModeContext'
import { writeStorage, removeStorage } from '../safeStorage'

const mockProjects = vi.fn()
const mockGetProjectMeta = vi.fn()
const mockUpdateProjectMeta = vi.fn()
const mockOutlines = vi.fn()
const mockCharacters = vi.fn()
const mockNotes = vi.fn()
const mockStats = vi.fn()
const mockListChapters = vi.fn()
const mockImportChapter = vi.fn()
const mockDeslop = vi.fn()
const mockCheckPoisons = vi.fn()
const mockDiagnose = vi.fn()
const mockListAssets = vi.fn()
const mockListChains = vi.fn()
const mockExport = vi.fn()
const mockCreateOutline = vi.fn()

vi.mock('../api/client', () => ({
  writingApi: {
    projects: () => mockProjects(),
    getProjectMeta: (proj: string) => mockGetProjectMeta(proj),
    updateProjectMeta: (proj: string, body: any) => mockUpdateProjectMeta(proj, body),
    outlines: (proj: string) => mockOutlines(proj),
    characters: (proj: string) => mockCharacters(proj),
    notes: (proj: string) => mockNotes(proj),
    stats: (proj: string, days?: number) => mockStats(proj, days),
    listChapters: (proj: string) => mockListChapters(proj),
    importChapter: (body: any) => mockImportChapter(body),
    deslop: (text: string) => mockDeslop(text),
    export: (proj: string, fmt?: string) => mockExport(proj, fmt),
    createOutline: (body: any) => mockCreateOutline(body),
    createCharacter: vi.fn().mockResolvedValue({ id: 10 }),
    createNote: vi.fn().mockResolvedValue({ id: 10 }),
    inject: vi.fn().mockResolvedValue({ prompt: 'test prompt', char_count: 10 }),
    generate: vi.fn().mockResolvedValue({ status: 'done', taskId: 't1' }),
    taskState: vi.fn().mockResolvedValue({ status: 'done' }),
    score: vi.fn().mockResolvedValue({ score: 95 }),
    assembleCandidates: vi.fn().mockResolvedValue([]),
    assemble: vi.fn().mockResolvedValue({}),
  },
  toolsApi: {
    checkPoison: (text: string) => mockCheckPoisons(text),
  },
  platformApi: {
    diagnose: (body: any) => mockDiagnose(body),
  },
  essenceApi: {
    listAssets: (params?: any) => mockListAssets(params),
    listChains: (bookId?: string) => mockListChains(bookId),
    listBooks: vi.fn().mockResolvedValue({ books: [{ bookId: 'book_01', title: '测试书' }] }),
    createChain: vi.fn().mockResolvedValue({ id: 99, title: 'new chain' }),
  },
  assetApi: {
    list: vi.fn().mockResolvedValue({ items: [] }),
  },
  subscribeTaskEvents: vi.fn(() => () => {}),
  friendlyError: (e: any) => (e?.message ? e.message : String(e)),
}))

vi.mock('../state/AppContext', () => ({
  useApp: () => ({
    consistencyTarget: 90,
  }),
  useAppOptional: () => null,
}))

vi.mock('./useWritingAssets', () => ({
  useWritingAssets: () => ({
    assets: [],
    distilledAssets: [],
    byKind: () => [],
    voice: '',
    setVoice: vi.fn(),
    genrePack: '',
    setGenrePack: vi.fn(),
    craft: '',
    setCraft: vi.fn(),
    distilled: '',
    setDistilled: vi.fn(),
    proseCard: '',
    setProseCard: vi.fn(),
    mismatches: [],
    voiceGenre: '',
    refresh: vi.fn().mockResolvedValue(undefined),
  }),
}))

describe('WritingWorkbench - 沉浸式创作室与多空间闭环', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    delete (writingApi as Record<string, unknown>).getChapter
    mockProjects.mockResolvedValue([
      { id: 'p1', name: '万界仙途', readOnly: false, platform: 'fanqie', genre: 'xianxia', targetWords: 1000000 },
    ])
    mockGetProjectMeta.mockResolvedValue({
      project: '万界仙途',
      platform: 'fanqie',
      genre: 'xianxia',
      targetWords: 1000000,
      summary: '少年持逆天珠入宗门',
      meta: {},
      createdAt: 1000,
      updatedAt: 2000,
    })
    mockOutlines.mockResolvedValue([
      { id: 1, project: '万界仙途', kind: 'chapter', title: '第1章 惊变', summary: '宗门考核受挫', status: 'planned', sortOrder: 1 },
    ])
    mockCharacters.mockResolvedValue([
      { id: 1, project: '万界仙途', name: '林凡', role: '主角', description: '表面病弱内藏杀伐果断', extra: '' },
    ])
    mockNotes.mockResolvedValue([
      { id: 1, project: '万界仙途', title: '金手指伏笔', content: '珠子在月圆之夜发光' },
    ])
    mockStats.mockResolvedValue({
      project: '万界仙途',
      todayWords: 3200,
      todayChapters: 1,
      totalWords: 50000,
      totalChapters: 16,
      streakDays: 5,
      history: [],
    })
    mockListChapters.mockResolvedValue({ project: 'p1', chapters: [] })
    mockListAssets.mockResolvedValue({
      assets: [
        {
          id: 1,
          bookId: 'book_01',
          category: 'hook',
          title: '30秒退婚逆袭钩子',
          content: '今日你退我婚约，他日莫悔！',
          summary: '番茄开篇高爆钩子',
          tags: '逆袭,退婚',
          genre: 'xianxia',
          platform: 'fanqie',
          rating: 5,
          userNote: '',
          createdAt: 1000,
          updatedAt: 2000,
        },
      ],
    })
    mockListChains.mockResolvedValue({
      chains: [
        {
          id: 1,
          bookId: '万界仙途',
          title: '神秘石珠身世',
          category: 'identity',
          plantChapter: 1,
          revealChapter: 5,
          climaxChapter: 10,
          description: '主角身上的上古至宝',
          status: 'planted',
          createdAt: 1000,
          updatedAt: 1000,
        },
      ],
    })
    mockExport.mockResolvedValue({
      filename: '万界仙途-全书导出.docx',
      contentBase64: 'UEsDBBQAAAAI',
      format: 'docx',
      chapters: 16,
      words: 50000,
    })
  })

  it('默认渲染沉浸创作室 StudioView，包含作品企划与三栏主体', async () => {
    render(<WritingWorkbench />)
    expect(screen.getByText('沉浸创作室 (Studio)')).toBeInTheDocument()
    expect(screen.getByText('工坊流水线 (Pipeline)')).toBeInTheDocument()
    expect(screen.getAllByRole('tablist')[0].parentElement).toHaveClass('MuiTabs-scrollableX')

    await waitFor(() => {
      // 顶栏作品与平台定位
      expect(screen.getByText('番茄小说')).toBeInTheDocument()
      expect(screen.getByText('保存并入库')).toBeInTheDocument()
      expect(screen.getByText('下一章')).toBeInTheDocument()
      expect(screen.getByText('全书导出')).toBeInTheDocument()
      expect(screen.getByText('⚡ 排毒与去AI')).toBeInTheDocument()
      expect(screen.getByText('📊 签约预测')).toBeInTheDocument()
      // 左栏大纲
      expect(screen.getByText(/大纲 \(1\)/)).toBeInTheDocument()
    })
  })

  it('支持无缝切换到工坊流水线 Pipeline 模式', async () => {
    render(<WritingWorkbench />)
    const pipelineTab = screen.getByRole('tab', { name: /工坊流水线/ })
    fireEvent.click(pipelineTab)
    await waitFor(() => {
      expect(screen.getByRole('tab', { name: '资产注入' })).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: 'AI 章节生成' })).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: '单章质检打分' })).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: '去 AI 味实验室' })).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: '小说精华数据库' })).toBeInTheDocument()
    })
  })

  it('WS-A6：advanced 模式（无 UiModeProvider 回退）仍平铺展示全部 9 个 tab', async () => {
    render(<WritingWorkbench />)
    fireEvent.click(screen.getByRole('tab', { name: /工坊流水线/ }))
    await waitFor(() => {
      // 9 个 tab 全在，且不出现分组按钮（保留旧肌肉记忆）
      expect(screen.getAllByRole('tab')).toHaveLength(11) // 2 个模式 tab + 9 个 pipeline tab
      expect(screen.queryByTestId('pipeline-group-create')).not.toBeInTheDocument()
    })
  })

  it('WS-A6：simple 模式按 3 组收敛，切换组只显示该组 tab', async () => {
    render(
      <I18nProvider initialLocale="zh-CN">
        <UiModeProvider defaultMode="simple">
          <WritingWorkbench />
        </UiModeProvider>
      </I18nProvider>
    )
    fireEvent.click(screen.getByRole('tab', { name: /工坊流水线/ }))

    // 组导航出现
    await waitFor(() => expect(screen.getByTestId('pipeline-group-create')).toBeInTheDocument())
    expect(screen.getByTestId('pipeline-group-tools')).toBeInTheDocument()
    expect(screen.getByTestId('pipeline-group-manage')).toBeInTheDocument()

    // 默认在「创作」组：只渲染该组 3 个 tab
    expect(screen.getByRole('tab', { name: '资产注入' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'AI 章节生成' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '单章质检打分' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: '小说精华数据库' })).not.toBeInTheDocument()

    // 切到「工具」组 → 显示去 AI 味 / 毒点避雷
    fireEvent.click(screen.getByTestId('pipeline-group-tools'))
    await waitFor(() => {
      expect(screen.getByRole('tab', { name: '去 AI 味实验室' })).toBeInTheDocument()
      expect(screen.queryByRole('tab', { name: '资产注入' })).not.toBeInTheDocument()
    })

    // 切到「管理」组 → 显示精华库
    fireEvent.click(screen.getByTestId('pipeline-group-manage'))
    await waitFor(() => {
      expect(screen.getByRole('tab', { name: '小说精华数据库' })).toBeInTheDocument()
    })
  })

  it('一键全维排毒与去 AI 检测并渲染诊断反馈', async () => {
    mockCheckPoisons.mockResolvedValue({
      score: 85,
      verdict: '轻度风险',
      totalIssues: 1,
      findings: [
        {
          line: 1,
          type: 'abused_protagonist',
          typeName: '开局过度憋屈虐主',
          severity: 'high',
          snippet: '林凡被抽打得皮开肉绽无力还手',
          matched: '无力还手',
          reason: '缺乏底牌反制机制',
          suggestion: '在被羞辱同时展现神珠微光或心理算计',
        },
      ],
    })
    mockDeslop.mockResolvedValue({
      aiScore: 4.2,
      verdict: 'MILD',
      verdictCn: '轻度 AI 指纹',
      stats: { wordCount: 1500, sentenceCount: 80, issuesCount: 2, rangDensity: 0.1 },
      issues: [],
      suggestions: ['减少“不可否认”此类虚浮转折'],
    })

    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('⚡ 排毒与去AI')).toBeInTheDocument())

    // 2026-11-23：编辑器不再预填演示正文，必须先通过真实「插入正文」链路写入内容。
    fireEvent.click(screen.getByText('精华资产反哺'))
    await waitFor(() => expect(screen.getByText('插入正文')).toBeInTheDocument())
    fireEvent.click(screen.getByText('插入正文'))
    await waitFor(() =>
      expect(screen.getByText(/已成功将【30秒退婚逆袭钩子】插入当前正文/)).toBeInTheDocument(),
    )

    fireEvent.click(screen.getByText('⚡ 排毒与去AI'))
    await waitFor(() => {
      expect(mockCheckPoisons).toHaveBeenCalled()
      expect(mockDeslop).toHaveBeenCalled()
      expect(screen.getByText(/毒点排查: 轻度风险/)).toBeInTheDocument()
      expect(screen.getByText(/开局过度憋屈虐主/)).toBeInTheDocument()
      expect(screen.getByText(/AI 指纹: 轻度 AI 指纹/)).toBeInTheDocument()
    })
  })

  it('五维精华反哺：资产一键插入正文', async () => {
    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('精华资产反哺')).toBeInTheDocument())

    fireEvent.click(screen.getByText('精华资产反哺'))
    await waitFor(() => {
      expect(screen.getByText('30秒退婚逆袭钩子')).toBeInTheDocument()
      expect(screen.getByText('插入正文')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('插入正文'))
    await waitFor(() => {
      expect(screen.getByText(/已成功将【30秒退婚逆袭钩子】插入当前正文/)).toBeInTheDocument()
    })
  })

  it('企划定位对话框：支持修改并持久化平台与题材属性', async () => {
    mockUpdateProjectMeta.mockResolvedValue({
      project: '万界仙途',
      platform: 'qidian',
      genre: 'xianxia',
      targetWords: 2000000,
      summary: '升级流宗门大作',
    })

    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('企划定位')).toBeInTheDocument())

    fireEvent.click(screen.getByText('企划定位'))
    await waitFor(() => {
      expect(screen.getByText('作品企划与多平台定位')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('保存企划'))
    await waitFor(() => {
      expect(mockUpdateProjectMeta).toHaveBeenCalledWith('p1', expect.objectContaining({
        platform: expect.any(String),
        genre: expect.any(String),
      }))
      expect(screen.getByText('作品企划定位已保存并持久化')).toBeInTheDocument()
    })
  })

  it('全书导出对话框：支持选择格式并调用导出端点', async () => {
    // 模拟 URL.createObjectURL 与 revokeObjectURL
    window.URL.createObjectURL = vi.fn().mockReturnValue('blob:test')
    window.URL.revokeObjectURL = vi.fn()

    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('全书导出')).toBeInTheDocument())

    fireEvent.click(screen.getByText('全书导出'))
    await waitFor(() => {
      expect(screen.getByText('全书一键导出与排版生成')).toBeInTheDocument()
      expect(screen.getByText('立即下载')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('立即下载'))
    await waitFor(() => {
      expect(mockExport).toHaveBeenCalledWith('p1', 'docx')
      expect(screen.getByText(/全书已成功导出为 万界仙途-全书导出.docx/)).toBeInTheDocument()
    })
  })

  it('导出 Shunn 且作者信息未填时，必须提示占位符而不是只报成功', async () => {
    // 2026-11-27：此前主界面这条导出无论作者填没填都只说「全书已成功导出」，
    // 而 Shunn 投稿稿里此时是 Author Name / author@example.com —— 用户可能
    // 直接投出去被退稿。工坊流水线那条导出一直有该提示，主界面漏了。
    window.URL.createObjectURL = vi.fn().mockReturnValue('blob:test')
    window.URL.revokeObjectURL = vi.fn()
    mockExport.mockResolvedValueOnce({
      filename: '万界仙途-投稿稿.txt',
      format: 'shunn',
      chapters: 2,
      words: 1234,
      content: 'Author Name\nauthor@example.com\n',
      skipped: [],
      authorMissing: true,
    })

    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('全书导出')).toBeInTheDocument())
    fireEvent.click(screen.getByText('全书导出'))
    await waitFor(() => expect(screen.getByText('立即下载')).toBeInTheDocument())

    fireEvent.click(screen.getByText('立即下载'))
    await waitFor(() => {
      expect(screen.getByText(/作者名与联系方式仍是占位符/)).toBeInTheDocument()
      expect(screen.queryByText(/全书已成功导出为/)).toBeNull()
    })
  })

  it('下一章轮转：自动递增章号并重置章节状态', async () => {
    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('下一章')).toBeInTheDocument())

    fireEvent.click(screen.getByText('下一章'))
    await waitFor(() => {
      expect(screen.getByText(/已准备好开启第 2 章创作/)).toBeInTheDocument()
      const titleInput = screen.getByDisplayValue('第2章')
      expect(titleInput).toBeInTheDocument()
    })
  })

  it('伏笔暗线协同提醒与右栏图谱联动', async () => {
    render(<WritingWorkbench />)
    await waitFor(() => {
      // 本章处于第1章埋设阶段，触发协同提醒条
      expect(screen.getByText(/本章（第 1 章）伏笔暗线协同推进提醒/)).toBeInTheDocument()
      expect(screen.getByText(/神秘石珠身世/)).toBeInTheDocument()
    })

    // 切换右栏至精华与暗线
    fireEvent.click(screen.getByText('精华资产反哺'))
    await waitFor(() => expect(screen.getByText(/伏笔暗线 \(1\)/)).toBeInTheDocument())

    // 切换至暗线子页签
    fireEvent.click(screen.getByText(/伏笔暗线 \(1\)/))
    await waitFor(() => {
      expect(screen.getByText('草蛇灰线推进图谱')).toBeInTheDocument()
      expect(screen.getByText('引用暗线到正文')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('引用暗线到正文'))
    await waitFor(() => {
      expect(screen.getByText(/已成功将【神秘石珠身世】插入当前正文/)).toBeInTheDocument()
    })
  })

  it('在 en-US 语言环境下企划定位弹窗渲染英文', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <WritingWorkbench />
        </I18nProvider>
      )
      await waitFor(() => expect(screen.getByText('Project Plan')).toBeInTheDocument())

      fireEvent.click(screen.getByText('Project Plan'))
      await waitFor(() => {
        expect(screen.getByText('Project Planning & Platform Strategy')).toBeInTheDocument()
        expect(screen.getByText('Save Project Plan')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByText('Cancel'))
    } finally {
      removeStorage('novellab.locale')
    }
  })

  it('在 en-US 语言环境下全书导出弹窗渲染英文', async () => {
    writeStorage('novellab.locale', 'en-US')
    try {
      render(
        <I18nProvider>
          <WritingWorkbench />
        </I18nProvider>
      )
      await waitFor(() => expect(screen.getByText('Full Book Export')).toBeInTheDocument())

      fireEvent.click(screen.getByText('Full Book Export'))
      await waitFor(() => {
        expect(screen.getByText('Full Novel One-Click Export & Formatting')).toBeInTheDocument()
        expect(screen.getByText('Download Now')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByText('Cancel'))
    } finally {
      removeStorage('novellab.locale')
    }
  })

  it('过滤只读 default 项目并始终使用项目 id 而非显示名发起请求', async () => {
    mockProjects.mockResolvedValue([
      { id: 'default', name: 'default（CLI 只读）', readOnly: true },
      { id: 'proj-beta', name: '剑道独尊', readOnly: false, platform: 'qidian', genre: 'xianxia', targetWords: 800000 },
    ])

    render(<WritingWorkbench />)
    await waitFor(() => {
      expect(mockGetProjectMeta).toHaveBeenCalledWith('proj-beta')
    })
    expect(mockGetProjectMeta).not.toHaveBeenCalledWith('default')
    expect(mockGetProjectMeta).not.toHaveBeenCalledWith('default（CLI 只读）')
    expect(mockGetProjectMeta).not.toHaveBeenCalledWith('剑道独尊')
  })

  it('草稿 localStorage 安全：切换章号与切换空项目不会跨章污染或泄漏旧正文', async () => {
    const mockGetChapter = vi.fn((proj: string, ch: number) => {
      if (proj === 'proj-a' && ch === 1) {
        return Promise.resolve({ project: 'proj-a', chapterNo: 1, title: '第1章 破境', content: '甲项目第一章服务端真稿', wordCount: 11 })
      }
      return Promise.reject(new Error('404 Not Found'))
    })
    ;(writingApi as Record<string, unknown>).getChapter = mockGetChapter

    mockProjects.mockResolvedValue([
      { id: 'proj-a', name: '甲作品', readOnly: false },
      { id: 'proj-b', name: '乙作品', readOnly: false },
    ])
    mockListChapters.mockImplementation((proj: string) => Promise.resolve({
      project: proj,
      chapters: proj === 'proj-a'
        ? [{ chapterNo: 1, title: '第1章 破境', wordCount: 11 }]
        : [],
    }))

    render(<WritingWorkbench />)
    await waitFor(() => {
      expect(mockGetChapter).toHaveBeenCalledWith('proj-a', 1)
      expect(screen.getByDisplayValue('第1章 破境')).toBeInTheDocument()
    })

    // 未做用户编辑时不应写入 localStorage 草稿
    expect(localStorage.getItem('novel_draft_proj-a_ch1')).toBeNull()

    // 索引确认第 2 章不存在时跳过详情请求，且不得把第 1 章正文带到新章。
    fireEvent.click(screen.getByText('下一章'))
    await waitFor(() => {
      expect(screen.getByDisplayValue('第2章')).toBeInTheDocument()
      expect(screen.queryByText('甲项目第一章服务端真稿')).not.toBeInTheDocument()
    })
    expect(mockGetChapter).not.toHaveBeenCalledWith('proj-a', 2)
    expect(localStorage.getItem('novel_draft_proj-a_ch2')).toBeNull()
  })

  it('空项目章节索引加载完成后不请求不存在的第 1 章', async () => {
    let resolveChapters!: (value: { project: string; chapters: [] }) => void
    mockListChapters.mockReturnValue(new Promise((resolve) => { resolveChapters = resolve }))
    const mockGetChapter = vi.fn()
    ;(writingApi as Record<string, unknown>).getChapter = mockGetChapter

    render(<WritingWorkbench />)
    await waitFor(() => expect(mockListChapters).toHaveBeenCalledWith('p1'))
    await act(async () => {
      resolveChapters({ project: 'p1', chapters: [] })
    })

    expect(mockGetChapter).not.toHaveBeenCalled()
  })

  it('章节索引读取失败时仍请求详情，避免误判为空稿覆盖服务端正文', async () => {
    mockListChapters.mockRejectedValue(new Error('offline'))
    const mockGetChapter = vi.fn().mockResolvedValue({
      project: 'p1', chapterNo: 1, title: '第1章 真稿', content: '服务端已有正文', wordCount: 6,
    })
    ;(writingApi as Record<string, unknown>).getChapter = mockGetChapter

    render(<WritingWorkbench />)
    await waitFor(() => {
      expect(mockGetChapter).toHaveBeenCalledWith('p1', 1)
      expect(screen.getByText('服务端已有正文')).toBeInTheDocument()
    })
  })

  it('保存章节同步传递 title 字段并在请求飞行中拦截连点', async () => {
    let resolveSave!: (v: unknown) => void
    mockImportChapter.mockImplementation(
      () => new Promise((resolve) => { resolveSave = resolve }),
    )

    render(<WritingWorkbench />)
    await waitFor(() => expect(screen.getByText('番茄小说')).toBeInTheDocument())

    // 2026-11-23：编辑器初始为空，先走真实插入链路写入正文，并显式填写标题。
    fireEvent.click(screen.getByText('精华资产反哺'))
    await waitFor(() => expect(screen.getByText('插入正文')).toBeInTheDocument())
    fireEvent.click(screen.getByText('插入正文'))
    await waitFor(() =>
      expect(screen.getByText(/已成功将【30秒退婚逆袭钩子】插入当前正文/)).toBeInTheDocument(),
    )
    fireEvent.change(screen.getByLabelText('章节标题'), { target: { value: '第1章 惊变' } })

    const saveBtn = screen.getByText('保存并入库')

    fireEvent.click(saveBtn)
    fireEvent.click(saveBtn)

    expect(mockImportChapter).toHaveBeenCalledTimes(1)
    expect(mockImportChapter).toHaveBeenCalledWith(expect.objectContaining({
      project: 'p1',
      chapter_no: 1,
      title: '第1章 惊变',
    }))

    resolveSave({ project: 'p1', chapterNo: 1, title: '第1章 惊变', charCount: 80, overwrote: false })
    await waitFor(() => {
      expect(screen.getByText(/第 1 章已入库/)).toBeInTheDocument()
    })
  })
  it('已入库章节提供删除入口，确认后调用删除并刷新列表（2026-12-01）', async () => {
    // 此前章节列表只有「点击切换」，没有任何删除入口：写错章号/重复导入后
    // 用户只能进文件系统手删。本用例守住入口、确认交互与删除后刷新。
    const mockDeleteChapter = vi.fn().mockResolvedValue({
      deleted: true, project: 'p1', chapterNo: 2, wordsRemoved: 800,
    })
    ;(writingApi as Record<string, unknown>).deleteChapter = mockDeleteChapter
    const mockGetChapter = vi.fn(() => Promise.reject(new Error('404 Not Found')))
    ;(writingApi as Record<string, unknown>).getChapter = mockGetChapter

    mockListChapters.mockResolvedValue({
      project: 'p1',
      chapters: [
        { chapterNo: 1, title: '第1章', wordCount: 1200 },
        { chapterNo: 2, title: '第2章', wordCount: 800 },
      ],
    })

    render(<WritingWorkbench />)
    await waitFor(() => {
      expect(mockListChapters).toHaveBeenCalledWith('p1')
    })
    // 「已入库章节」在右侧「文风生成」子页里
    fireEvent.click(screen.getByText('文风生成'))
    await waitFor(() => {
      expect(screen.getByText(/已入库章节/)).toBeInTheDocument()
    })

    const deleteIcons = document.querySelectorAll('.MuiChip-deleteIcon')
    expect(deleteIcons.length).toBeGreaterThanOrEqual(2)

    // 取消确认：不得调用接口
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const listCallsBefore = mockListChapters.mock.calls.length
    fireEvent.click(deleteIcons[0])
    expect(confirmSpy).toHaveBeenCalled()
    expect(mockDeleteChapter).not.toHaveBeenCalled()

    // 确认：调用接口并重新拉列表
    confirmSpy.mockReturnValue(true)
    fireEvent.click(deleteIcons[0])
    await waitFor(() => {
      expect(mockDeleteChapter).toHaveBeenCalledWith('p1', 1)
    })
    await waitFor(() => {
      expect(mockListChapters.mock.calls.length).toBeGreaterThan(listCallsBefore)
    })
    confirmSpy.mockRestore()
    delete (writingApi as Record<string, unknown>).deleteChapter
  })
  it('可删除当前作品：确认后调用接口并重新枚举项目（2026-12-01）', async () => {
    // 此前项目建出来删不掉：拼错名字的试验项目会永久挂在列表里，
    // 目录与库内五张关联表也清不掉。
    const mockDeleteProject = vi.fn().mockResolvedValue({
      deleted: true, project: 'p1', chaptersRemoved: 2, purged: {},
    })
    ;(writingApi as Record<string, unknown>).deleteProject = mockDeleteProject

    render(<WritingWorkbench />)
    await waitFor(() => {
      expect(mockProjects).toHaveBeenCalled()
    })

    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const btn = await screen.findByRole('button', { name: /删除作品/ })
    fireEvent.click(btn)
    expect(confirmSpy).toHaveBeenCalled()
    expect(mockDeleteProject).not.toHaveBeenCalled()

    confirmSpy.mockReturnValue(true)
    const projectsCallsBefore = mockProjects.mock.calls.length
    fireEvent.click(btn)
    await waitFor(() => {
      expect(mockDeleteProject).toHaveBeenCalledWith('p1')
    })
    await waitFor(() => {
      expect(mockProjects.mock.calls.length).toBeGreaterThan(projectsCallsBefore)
    })
    confirmSpy.mockRestore()
    delete (writingApi as Record<string, unknown>).deleteProject
  })
  it('可重命名当前作品：确认后调用接口并选中新名字（2026-12-01）', async () => {
    // 此前改名只能「新建项目 + 手动搬文件」，书稿一多等于做不到。
    let projList = [
      { id: 'p1', name: '万界仙途', readOnly: false, platform: 'fanqie', genre: 'xianxia', targetWords: 1000000 },
    ]
    mockProjects.mockImplementation(async () => projList)
    const mockRenameProject = vi.fn().mockImplementation(async (_old: string, nextName: string) => {
      projList = [
        { id: nextName, name: nextName, readOnly: false, platform: 'fanqie', genre: 'xianxia', targetWords: 1000000 },
      ]
      return { renamed: true, oldName: 'p1', newName: nextName, id: nextName, updated: {} }
    })
    ;(writingApi as Record<string, unknown>).renameProject = mockRenameProject

    render(<WritingWorkbench />)
    await waitFor(() => {
      expect(mockProjects).toHaveBeenCalled()
    })

    fireEvent.click(await screen.findByRole('button', { name: /重命名作品/ }))
    const input = await screen.findByLabelText('新的作品名称')
    fireEvent.change(input, { target: { value: '新书名' } })
    fireEvent.click(screen.getByRole('button', { name: '重命名' }))

    await waitFor(() => {
      expect(mockRenameProject).toHaveBeenCalledWith('p1', '新书名')
    })
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    delete (writingApi as Record<string, unknown>).renameProject
  })
})
