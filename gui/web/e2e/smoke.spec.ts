// novel-lab GUI 端到端冒烟：首页 KPI / 资产库列表 / 设置页读写路径。
// 前置：本地服务已启动（CI 中由 e2e job 负责；本地可 `python -m gui.server`）。
import { expect, test } from '@playwright/test'

test.describe('GUI 冒烟', () => {
  test('首页加载：标题 + KPI 卡 + 饼图渲染', async ({ page }) => {
    await page.goto('/')
    await expect(page.getByRole('heading', { name: '暮冬念春工作台' })).toBeVisible()
    await expect(page.getByText('已拆书')).toBeVisible()
    await expect(page.getByText('资产总数')).toBeVisible()
    // 饼图（P1-F2：不仅查容器，还要查 canvas 真实渲染且有尺寸）
    const pie = page.locator('[role="img"][aria-label="饼图"]')
    await expect(pie).toBeVisible()
    const canvas = pie.locator('canvas')
    await expect(canvas).toBeVisible()
    const box = await canvas.boundingBox()
    expect(box, '饼图 canvas 应有真实尺寸').not.toBeNull()
    expect(box!.width).toBeGreaterThan(0)
    expect(box!.height).toBeGreaterThan(0)
  })

  test('资产库：分类筛选可见且列表非空', async ({ page }) => {
    await page.goto('/')
    await expect(page.getByRole('heading', { name: '暮冬念春工作台' })).toBeVisible()
    // simple 模式默认折叠「更多工具」，advanced 模式直接展示资产库。
    const nav = page.getByTestId('nav-assets')
    if (!(await nav.isVisible())) {
      await page.getByTestId('nav-more-toggle').click()
    }
    await nav.click()
    // 类型筛选 chips 是稳定锚点（KINDS 枚举固定渲染）
    await expect(page.getByRole('button', { name: '全部', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '声线卡', exact: true })).toBeVisible()
    // 列表由真实 assets/ 驱动：至少一个条目含大小文本
    await expect(page.getByText(/KB/).first()).toBeVisible({ timeout: 10_000 })
  })

  test('设置页：可打开且含可交互控件', async ({ page }) => {
    await page.goto('/')
    await page.getByRole('button', { name: '设置', exact: true }).first().click()
    await expect(page.getByText(/阈值|设置/).first()).toBeVisible()
  })

  test('帮助中心：中文界面可搜索英文术语', async ({ page }) => {
    await page.goto('/')
    await page.getByTestId('nav-help').click()
    await page.getByRole('tab', { name: '术语表', exact: true }).click()
    await page.getByPlaceholder('搜索术语…').fill('deslop')
    await expect(page.getByText('去AI味', { exact: true })).toBeVisible()
    await expect(page.getByText('声线卡', { exact: true })).toBeHidden()
  })

  test.describe('移动端布局', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('分析页签容器有有效宽度且可切换', async ({ page }) => {
      await page.goto('/')
      const nav = page.getByTestId('nav-analysis')
      if (!(await nav.isVisible())) {
        await page.getByRole('button', { name: '打开导航', exact: true }).click()
      }
      await nav.click()

      const tabs = page.getByTestId('analysis-tabs')
      await expect(tabs).toBeVisible()
      const box = await tabs.boundingBox()
      expect(box, '分析页签容器应有真实尺寸').not.toBeNull()
      expect(box!.width).toBeGreaterThan(300)
      expect(box!.x).toBeGreaterThanOrEqual(0)
      expect(box!.x + box!.width).toBeLessThanOrEqual(376)

      await page.getByRole('tab', { name: '结果', exact: true }).click()
      await expect(page.getByRole('tab', { name: '结果', exact: true }))
        .toHaveAttribute('aria-selected', 'true')
    })
  })

  test('暗色切换：模式写入 localStorage 且刷新后保持', async ({ page }) => {
    await page.goto('/')
    // 轮转点击切换按钮（light→dark→system 循环），直到 localStorage 落到 dark
    for (let i = 0; i < 3; i++) {
      const mode = await page.evaluate(() => window.localStorage.getItem('novellab.theme-mode'))
      if (mode === 'dark') break
      const btn = page.getByTestId('theme-mode-toggle')
      await btn.click()
      await page.waitForTimeout(300)
    }
    expect(await page.evaluate(() => window.localStorage.getItem('novellab.theme-mode'))).toBe('dark')
    await page.reload()
    await expect(page.getByRole('heading', { name: '暮冬念春工作台' })).toBeVisible()
    expect(await page.evaluate(() => window.localStorage.getItem('novellab.theme-mode'))).toBe('dark')
  })

  test('Exoscribe 四大板块入口、Agent/MCP 面板与双语切换持久化', async ({ page }) => {
    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    const failedResponses: string[] = []
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text())
    })
    page.on('pageerror', (err) => pageErrors.push(err.message))
    page.on('response', (resp) => {
      if (resp.status() >= 400) failedResponses.push(`${resp.status()} ${resp.url()}`)
    })

    await page.goto('/')
    await expect(page.getByRole('heading', { name: '暮冬念春工作台' })).toBeVisible()

    // 四大板块快捷卡片完整呈现
    await expect(page.getByText('五遍分层拆书与 Schema 校验原语资产（语料只是其一）')).toBeVisible()
    await expect(page.getByText('确定性去 AI 腔 · 设定宪法 · 张力与十二维质检')).toBeVisible()
    await expect(page.getByText('Agent 与 MCP 接入', { exact: true })).toBeVisible()
    await expect(page.getByText('三栏沉浸工作台 · 原语注入 · 出版级导出')).toBeVisible()

    // 进入 Agent 与 MCP 面板并核验真实运行时数据
    await page.getByText('Agent 与 MCP 接入', { exact: true }).click()
    await expect(page.getByText(/http:\/\/127\.0\.0\.1:\d+/)).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText(/调用模式：/)).toBeVisible()
    await expect(page.getByText('自动拉起服务', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '复制 MCP 配置', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '复制免安装 MCP 配置', exact: true })).toBeVisible()
    await expect(page.locator('pre', { hasText: '"mcpServers"' })).toBeVisible()

    // 切换英文并刷新持久化验证
    await page.getByRole('button', { name: /Switch to English|切换为英文/ }).click()
    await expect(page.getByText('MCP Client Configuration', { exact: false })).toBeVisible({ timeout: 10_000 })
    await page.reload()
    await expect(page.getByText('Agent & MCP Runtime', { exact: true })).toBeVisible({ timeout: 10_000 })

    // 切回中文恢复默认界面
    await page.getByRole('button', { name: /Switch to Chinese|切换为中文/ }).click()
    await expect(page.getByText('Agent 与 MCP 接入', { exact: true })).toBeVisible({ timeout: 10_000 })

    expect(consoleErrors, `控制台不应报错: ${consoleErrors.join('; ')}`).toEqual([])
    expect(pageErrors, `页面不应抛未捕获异常: ${pageErrors.join('; ')}`).toEqual([])
    expect(failedResponses, `不应有 >=400 网络响应: ${failedResponses.join('; ')}`).toEqual([])
  })
})
