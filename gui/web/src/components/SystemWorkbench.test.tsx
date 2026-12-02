import { render, screen, fireEvent, waitFor, waitForElementToBeRemoved } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import SystemWorkbench from './SystemWorkbench'
import { I18nProvider } from '../state/I18nContext'
import { systemApi, modelApi } from '../api/client'

vi.mock('../api/client', () => ({
  systemApi: {
    status: vi.fn(),
    agentInfo: vi.fn(),
    compliance: vi.fn(),
    settings: vi.fn(),
  },
  modelApi: {
    list: vi.fn(),
    presets: vi.fn(),
    add: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    setKey: vi.fn(),
    test: vi.fn(),
  },
  friendlyError: vi.fn((e) => String(e)),
}))

describe('SystemWorkbench 响应式页签', () => {
  it('主工作台页签在窄屏可横向滚动', async () => {
    vi.mocked(systemApi.status).mockResolvedValue({ disk: {}, counts: {}, model: {}, paths: {} } as any)
    render(<SystemWorkbench />)
    expect(screen.getByRole('tablist').parentElement).toHaveClass('MuiTabs-scrollableX')
    await screen.findByRole('heading', { name: '系统状态' })
  })
})

describe('SystemWorkbench 系统与合规工作台双语国际化支持', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {
        assetsBytes: 2048000,
        reportsBytes: 1024000,
        corpusBytes: 512000,
        novelBytes: 256000,
        dbBytes: 128000,
        totalBytes: 3968000,
      },
      counts: {
        assets: 42,
        reports: 12,
        bookNames: ['斗破苍穹', '诡秘之主'],
      },
      model: {
        configured: true,
        models: [
          { id: 'gpt-4o', name: 'OpenAI GPT-4o' },
        ],
      },
      paths: {
        workspace: '/data/workspace',
      },
    })

    vi.mocked(systemApi.compliance).mockResolvedValue({
      summary: {
        total: 10,
        passed: 8,
        warned: 1,
        rejected: 1,
      },
      results: [
        {
          name: 'asset_01.json',
          verdict: 'PASS',
          errors: [],
          warns: [],
        },
      ],
    })

    vi.mocked(systemApi.settings).mockResolvedValue({
      port: 8080,
      batchSize: 5000,
      paths: {
        dataDir: '/data',
      },
      envOverrides: {
        OPENAI_API_KEY: 'sk-***',
      },
    })

    vi.mocked(modelApi.list).mockResolvedValue({
      models: [
        {
          id: 'gpt-4o',
          label: 'GPT-4 Omni',
          protocol: 'openai',
          baseUrl: 'https://api.openai.com/v1',
          modelName: 'gpt-4o',
          roles: ['chat', 'reasoning'],
          hasKey: true,
        },
      ],
    })

    vi.mocked(modelApi.presets).mockResolvedValue({
      presets: [
        {
          name: 'deepseek-chat',
          label: 'DeepSeek Chat',
          protocol: 'openai',
          baseUrl: 'https://api.deepseek.com/v1',
          modelName: 'deepseek-chat',
        },
      ],
    })
  })

  it('zh-CN 默认环境下渲染中文顶层 Tabs 与四大子面板', async () => {
    render(
      <I18nProvider initialLocale="zh-CN">
        <SystemWorkbench />
      </I18nProvider>
    )

    // 四大 Tab 标签
    expect(screen.getByRole('tab', { name: '系统状态' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '版权合规' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '模型配置' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '设置' })).toBeInTheDocument()

    // 默认处于系统状态页签
    expect(await screen.findByRole('heading', { name: '系统状态' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '刷新' })).toBeInTheDocument()
    expect(screen.getByText('磁盘占用')).toBeInTheDocument()
    expect(screen.getByText('数据统计')).toBeInTheDocument()
    expect(screen.getByText('模型状态')).toBeInTheDocument()
    expect(screen.getByText('已配置')).toBeInTheDocument()
    expect(screen.getByText(/资产 42 个/)).toBeInTheDocument()

    // 切换到版权合规页签
    fireEvent.click(screen.getByRole('tab', { name: '版权合规' }))
    expect(await screen.findByRole('heading', { name: '版权合规扫描' })).toBeInTheDocument()
    const scanBtn = screen.getByRole('button', { name: '全量扫描' })
    expect(scanBtn).toBeInTheDocument()
    fireEvent.click(scanBtn)
    await waitFor(() => {
      expect(screen.getByText(/共 10 个资产：8 PASS \/ 1 WARN \/ 1 REJECT/)).toBeInTheDocument()
      expect(screen.getByText('asset_01.json')).toBeInTheDocument()
    })

    // 切换到设置页签
    fireEvent.click(screen.getByRole('tab', { name: '设置' }))
    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument()
    expect(screen.getByText('服务')).toBeInTheDocument()
    expect(screen.getByText('环境变量覆盖')).toBeInTheDocument()
    expect(screen.getByText(/此页是只读诊断信息/)).toBeInTheDocument()

    // 切换到模型配置页签
    fireEvent.click(screen.getByRole('tab', { name: '模型配置' }))
    expect(await screen.findByRole('heading', { name: '模型管理' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '添加模型' })).toBeInTheDocument()
    expect(screen.getByText('已配 Key')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '测试' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '密钥' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '编辑' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '删除' })).toBeInTheDocument()

    // 打开添加模型对话框检查中文文案并关闭
    fireEvent.click(screen.getByRole('button', { name: '添加模型' }))
    expect(await screen.findByText('快速选择预设：')).toBeInTheDocument()
    expect(screen.getByLabelText('模型 ID')).toBeInTheDocument()
    expect(screen.getByLabelText('显示名称')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '添加' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    await waitForElementToBeRemoved(() => screen.queryByRole('dialog'))
  })

  it('en-US 语言环境下全量渲染英文 Tabs 与子面板文案', async () => {
    render(
      <I18nProvider initialLocale="en-US">
        <SystemWorkbench />
      </I18nProvider>
    )

    // 英文四大 Tab
    expect(screen.getByRole('tab', { name: 'System Status' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Copyright Compliance' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Model Config' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Settings' })).toBeInTheDocument()

    // 默认处于英文系统状态页签
    expect(await screen.findByRole('heading', { name: 'System Status' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeInTheDocument()
    expect(screen.getByText('Disk Usage')).toBeInTheDocument()
    expect(screen.getByText('Data Statistics')).toBeInTheDocument()
    expect(screen.getByText('Model Status')).toBeInTheDocument()
    expect(screen.getByText('Configured')).toBeInTheDocument()
    expect(screen.getByText(/Assets: 42/)).toBeInTheDocument()

    // 切换到英文版权合规面板
    fireEvent.click(screen.getByRole('tab', { name: 'Copyright Compliance' }))
    expect(await screen.findByRole('heading', { name: 'Copyright Compliance Scan' })).toBeInTheDocument()
    const scanBtn = screen.getByRole('button', { name: 'Full Scan' })
    expect(scanBtn).toBeInTheDocument()
    fireEvent.click(scanBtn)
    await waitFor(() => {
      expect(screen.getByText(/Total 10 assets: 8 PASS \/ 1 WARN \/ 1 REJECT/)).toBeInTheDocument()
      expect(screen.getByText('asset_01.json')).toBeInTheDocument()
    })

    // 切换到英文设置面板
    fireEvent.click(screen.getByRole('tab', { name: 'Settings' }))
    expect(await screen.findByRole('heading', { name: 'System Settings' })).toBeInTheDocument()
    expect(screen.getByText('Services')).toBeInTheDocument()
    expect(screen.getByText('Environment Overrides')).toBeInTheDocument()
    expect(screen.getByText(/This page is read-only diagnostics/)).toBeInTheDocument()

    // 切换到英文模型管理面板
    fireEvent.click(screen.getByRole('tab', { name: 'Model Config' }))
    expect(await screen.findByRole('heading', { name: 'Model Management' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add Model' })).toBeInTheDocument()
    expect(screen.getByText('Key Set')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Test' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'API Key' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument()

    // 打开添加模型对话框检查英文文案
    fireEvent.click(screen.getByRole('button', { name: 'Add Model' }))
    expect(await screen.findByText('Quick Presets:')).toBeInTheDocument()
    expect(screen.getByLabelText('Model ID')).toBeInTheDocument()
    expect(screen.getByLabelText('Display Name')).toBeInTheDocument()
    expect(screen.getByLabelText('Protocol')).toBeInTheDocument()
    expect(screen.getByLabelText('Base URL')).toBeInTheDocument()
    expect(screen.getByLabelText('Model Name')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add' })).toBeInTheDocument()

    // 关闭对话框
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitForElementToBeRemoved(() => screen.queryByRole('dialog'))
  })
})


describe('SystemWorkbench 本地备份可见性', () => {
  it('有备份时列出时间戳并给出回滚命令；无备份时说明会自动生成', async () => {
    // 2026-11-29：备份天天在做、恢复也有命令（python -m gui.migrate --rollback），
    // 但界面上此前完全看不到——用户既不知道有备份，库坏了也不知道怎么救。
    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {}, counts: {}, model: {}, paths: {},
      backups: {
        items: [
          { name: 'index.db.bak-20261129-073000', bytes: 2048, timestamp: '20261129-073000' },
          { name: 'index.db.bak-20261128-073000', bytes: 1024, timestamp: '20261128-073000' },
        ],
        count: 2,
        dir: '/data/state',
        restoreCommand: 'python -m gui.migrate --rollback',
        auto: true,
        keep: 3,
      },
    } as any)
    const { unmount } = render(<SystemWorkbench />)
    await waitFor(() => {
      expect(screen.getByText('本地数据库备份')).toBeInTheDocument()
      expect(screen.getByText(/20261129-073000/)).toBeInTheDocument()
      expect(screen.getByText('python -m gui.migrate --rollback')).toBeInTheDocument()
    })
    unmount()

    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {}, counts: {}, model: {}, paths: {},
      backups: { items: [], count: 0, dir: '', restoreCommand: '', auto: true, keep: 3 },
    } as any)
    render(<SystemWorkbench />)
    await waitFor(() => {
      expect(screen.getByText(/还没有备份文件/)).toBeInTheDocument()
    })
    expect(screen.queryByText('python -m gui.migrate --rollback')).toBeNull()
  })
})

describe('SystemWorkbench Agent 接入信息', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('展示服务地址与可复制的命令，并说明两版共用数据目录', async () => {
    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {}, counts: {}, model: {}, paths: {},
    } as any)
    vi.mocked(systemApi.agentInfo).mockResolvedValue({
      baseUrl: 'http://127.0.0.1:8123',
      port: 8123,
      tokenRequired: false,
      authMode: 'desktop_auto',
      serviceWritten: true,
      agentVersion: '1.4.0',
      llmMode: 'api_key',
      dataDir: '/data/暮冬念春',
      dataDirShared: true,
      commands: [
        { id: 'health', label: '探活', command: 'novel health', desc: '确认能连上' },
        { id: 'books', label: '书籍', command: 'novel books', desc: '列出书库' },
      ],
      mcp: {
        transport: 'stdio',
        autoServe: true,
        command: 'novel',
        args: ['mcp'],
        configJson: {
          mcpServers: {
            'novel-lab': { command: 'novel', args: ['mcp'] },
          },
        },
        fallbackConfigJson: {
          mcpServers: {
            exoscribe: { command: 'python', args: ['-m', 'novel_cli', 'mcp'] },
          },
        },
      },
    } as any)

    render(<SystemWorkbench />)
    await waitFor(() => {
      expect(screen.getByText('Agent 接入（终端版）')).toBeInTheDocument()
      expect(screen.getByText('http://127.0.0.1:8123')).toBeInTheDocument()
      expect(screen.getByText('novel health')).toBeInTheDocument()
      expect(screen.getByText('novel books')).toBeInTheDocument()
      expect(screen.getByText(/桌面自动签发/)).toBeInTheDocument()
      expect(screen.getByText('发现文件已就绪')).toBeInTheDocument()
      expect(screen.getByText('Agent 版本：v1.4.0')).toBeInTheDocument()
      expect(screen.getByText('调用模式：优先外部 API Key')).toBeInTheDocument()
      expect(screen.getByText('自动拉起服务')).toBeInTheDocument()
      expect(screen.getByText(/MCP 客户端接入配置/)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: '复制 MCP 配置' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: '复制免安装 MCP 配置' })).toBeInTheDocument()
      // 两版共用数据目录要写清楚，否则用户不知道 Agent 的成果在哪看
      expect(screen.getByText(/\/data\/暮冬念春/)).toBeInTheDocument()
    })
  })

  it('token 启用时明确提示 Agent 需携带令牌', async () => {
    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {}, counts: {}, model: {}, paths: {},
    } as any)
    vi.mocked(systemApi.agentInfo).mockResolvedValue({
      baseUrl: 'http://127.0.0.1:8000', port: 8000,
      tokenRequired: true, authMode: 'env_token', dataDir: '/d', commands: [],
    } as any)

    render(<SystemWorkbench />)
    await waitFor(() => {
      expect(screen.getByText(/已启用（Agent 需带 NOVEL_LAB_TOKEN）/)).toBeInTheDocument()
    })
  })

  it('无令牌且在 en-US 下正确展示禁用提示与英文 MCP 配置文案', async () => {
    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {}, counts: {}, model: {}, paths: {},
    } as any)
    vi.mocked(systemApi.agentInfo).mockResolvedValue({
      baseUrl: 'http://127.0.0.1:8000',
      port: 8000,
      tokenRequired: false,
      authMode: 'none',
      serviceWritten: false,
      llmMode: 'agent_direct',
      dataDir: '/d',
      commands: [],
      mcp: {
        configJson: { mcpServers: { 'novel-lab': { command: 'novel', args: ['mcp'] } } },
      },
    } as any)

    render(
      <I18nProvider initialLocale="en-US">
        <SystemWorkbench />
      </I18nProvider>
    )
    await waitFor(() => {
      expect(screen.getByText('Agent Access (terminal edition)')).toBeInTheDocument()
      expect(screen.getByText(/disabled \(loopback access only\)/)).toBeInTheDocument()
      expect(screen.getByText('service.json not written')).toBeInTheDocument()
      expect(screen.getByText('Mode: Direct Agent takeover (no API Key)')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Copy MCP Config' })).toBeInTheDocument()
    })
  })

  it('接口不可用时不拖垮状态页，只显示降级说明', async () => {
    vi.mocked(systemApi.status).mockResolvedValue({
      disk: {}, counts: {}, model: {}, paths: {},
    } as any)
    vi.mocked(systemApi.agentInfo).mockRejectedValue(new Error('404'))

    render(<SystemWorkbench />)
    await waitFor(() => {
      // 状态页本身仍在（降级不拖垮整页）
      expect(screen.getAllByText('系统状态').length).toBeGreaterThan(0)
      expect(screen.getByText(/暂时取不到 Agent 接入信息/)).toBeInTheDocument()
    })
  })
})
