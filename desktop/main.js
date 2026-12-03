// novel-lab 桌面版主进程。
// 职责：启动内嵌 Python 后端 → 等待服务就绪 → 打开原生窗口 → 退出时回收后端。
// 后端零依赖（纯标准库），随包携带 Windows embeddable Python，用户机器无需装 Python。
'use strict'

const { app, BrowserWindow, dialog, ipcMain, screen, shell } = require('electron')
const { spawn } = require('child_process')
const path = require('path')
const http = require('http')

let backend = null
let mainWindow = null
let backendUrl = null
let handshakeToken = null

const isPackaged = app.isPackaged
// 打包后：resources/backend/{gui,scripts,python-win}；开发时：项目根目录。
const BACKEND_DIR = isPackaged
  ? path.join(process.resourcesPath, 'backend')
  : path.join(__dirname, '..')
// 开发模式下的解释器名：Windows 上 `python3` 是 Microsoft Store 别名，
// 实测 spawn 它得到退出码 9009 且零输出（2026-10-08），后端根本不启动，
// 界面只能干等到超时。可用 NOVEL_LAB_PYTHON 显式指定（与 .githooks/pre-commit 同约定）。
// 打包态走 resources/backend/python-win/python.exe，与此无关。
const PYTHON_EXE = isPackaged
  ? path.join(BACKEND_DIR, 'python-win', 'python.exe')
  : (process.env.NOVEL_LAB_PYTHON
    || (process.platform === 'win32' ? 'python' : 'python3'))

const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.focus()
    }
  })
}

function parseUrlFromOutput(text) {
  const m = /\[GUI\] 暮冬念春 服务已启动:\s*(http:\/\/[^\s]+)/.exec(text)
  if (!m) return null
  const url = m[1].replace(/\/$/, '')
  const tm = /\[GUI\] 握手令牌:\s*([A-Za-z0-9_-]+)/.exec(text)
  return { url, token: tm ? tm[1] : null }
}

function waitForHttp(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  return new Promise((resolve, reject) => {
    let settled = false
    const attempt = () => {
      if (settled) return
      let retried = false
      const retryOnce = () => {
        if (settled || retried) return
        retried = true
        if (Date.now() > deadline) {
          settled = true
          return reject(new Error('后端服务启动超时'))
        }
        setTimeout(attempt, 400)
      }
      const headers = handshakeToken ? { 'X-Handshake-Token': handshakeToken } : {}
      const req = http.get(url + '/api/overview', { headers }, (res) => {
        res.resume()
        if (res.statusCode === 200) {
          if (!settled) {
            settled = true
            resolve()
          }
          return
        }
        retryOnce()
      })
      req.on('error', retryOnce)
      req.setTimeout(2000, () => { req.destroy(); retryOnce() })
    }
    attempt()
  })
}

function startBackend() {
  return new Promise((resolve, reject) => {
    app.quitting = false
    backendUrl = null
    handshakeToken = null
    let out = ''
    try {
      backend = spawn(PYTHON_EXE, ['-u', 'gui/launch.py', '--no-browser'], {
        cwd: BACKEND_DIR,
        windowsHide: true,
        // PYTHONUNBUFFERED=1：Windows 管道下 stdout 块缓冲会导致启动 URL
        // 长时间刷不出来，-u 与环境变量双保险。
        env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUNBUFFERED: '1' },
      })
    } catch (e) {
      return reject(e)
    }
    backend.on('error', (e) => {
      clearTimeout(startupTimer)
      reject(e)
    })
    const onData = (d) => {
      out += d.toString()
      if (out.length > 16384) out = out.slice(-16384)
      const parsed = parseUrlFromOutput(out)
      // 必须 URL 和 token 都到齐才继续：两行 print 可能分属不同管道
      // 数据块，若只拿到 URL 就摘监听，token 会永远收不到导致 403。
      if (parsed && parsed.url && parsed.token) {
        backendUrl = parsed.url
        handshakeToken = parsed.token
        clearTimeout(startupTimer)
        backend.stdout.off('data', onData)
        backend.stderr.off('data', onData)
        waitForHttp(parsed.url, 30000).then(resolve).catch(reject)
      }
    }
    backend.stdout.on('data', onData)
    backend.stderr.on('data', onData)
    backend.on('exit', (code) => {
      if (!backendUrl) {
        clearTimeout(startupTimer)
        reject(new Error(`后端启动失败，退出码 ${code}\n${out.slice(-500)}`))
      }
    })
    const startupTimer = setTimeout(() => {
      if (!backendUrl) reject(new Error('后端启动超时（60s）'))
    }, 60000)
  })
}

const fs = require('fs')

function windowStatePath() {
  return path.join(app.getPath('userData'), 'window-state.json')
}

function loadWindowState() {
  const defaults = { width: 1440, height: 900, x: undefined, y: undefined }
  try {
    const raw = fs.readFileSync(windowStatePath(), 'utf-8')
    const s = JSON.parse(raw)
    // 校验数值合法性，损坏的配置回退默认值。
    if (typeof s.width === 'number' && s.width >= 1024) defaults.width = s.width
    if (typeof s.height === 'number' && s.height >= 640) defaults.height = s.height
    if (typeof s.x === 'number') defaults.x = s.x
    if (typeof s.y === 'number') defaults.y = s.y
    // 多显示器防护：若上次保存在副屏、拔掉副屏后重启，坐标可能落在所有可见工作区之外。
    if (typeof defaults.x === 'number' && typeof defaults.y === 'number') {
      const displays = screen.getAllDisplays()
      const visible = displays.some(({ workArea }) => {
        const ix = Math.min(defaults.x + defaults.width, workArea.x + workArea.width) - Math.max(defaults.x, workArea.x)
        const iy = Math.min(defaults.y + defaults.height, workArea.y + workArea.height) - Math.max(defaults.y, workArea.y)
        return ix >= 100 && iy >= 100
      })
      if (!visible) {
        defaults.x = undefined
        defaults.y = undefined
      }
    }
  } catch (_) { /* 首次启动或配置损坏，用默认值 */ }
  return defaults
}

function saveWindowState(win) {
  if (!win || win.isDestroyed()) return
  try {
    const [width, height] = win.getSize()
    const [x, y] = win.getPosition()
    // 最大化状态下不保存位置（恢复时位置无意义），只记大小。
    const state = win.isMaximized() ? { width, height } : { width, height, x, y }
    fs.writeFileSync(windowStatePath(), JSON.stringify(state))
  } catch (_) { /* 保存失败不影响运行 */ }
}

// 原生路径选择器。质检/拆书的"章节路径"填的是用户硬盘上的真实路径，手打
// 一长串 Windows 路径（反斜杠、盘符、中文目录）既是"有些路径放不进去"这类反馈的
// 来源之一，也容易填错。这里只把路径字符串交回页面，之后的准入仍由后端
// gui/text_access 判定——主进程不是安全边界，别在这里加"允许哪些目录"的白名单。
// 只认两种枚举值，其它输入一律当作没选：渲染层能要求的仅仅是一个路径。
ipcMain.handle('novel-lab:pick-path', async (_event, kind) => {
  if (kind !== 'dir' && kind !== 'file') return null
  const options = kind === 'dir'
    ? { title: '选择章节目录', properties: ['openDirectory'] }
    : {
        title: '选择章节文件',
        properties: ['openFile'],
        filters: [{ name: '正文', extensions: ['txt', 'md'] }],
      }
  const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : undefined
  const res = win ? await dialog.showOpenDialog(win, options) : await dialog.showOpenDialog(options)
  if (res.canceled || !res.filePaths.length) return null
  return res.filePaths[0]
})

function createWindow() {
  // 窗口状态持久化：记住用户调整后的大小/位置，下次启动恢复。
  const winState = loadWindowState()
  mainWindow = new BrowserWindow({
    width: winState.width,
    height: winState.height,
    x: winState.x,
    y: winState.y,
    minWidth: 1024,
    minHeight: 640,
    title: '暮冬念春',
    autoHideMenuBar: true,
    backgroundColor: '#FFFFFF',
    show: false,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      // 沙箱下 preload 仍可用 contextBridge + ipcRenderer（Electron 官方支持的子集），
      // 因此不需要为了桥而关掉 sandbox。
      preload: path.join(__dirname, 'preload.js'),
    },
  })
  // 关闭/退出前保存窗口状态（防崩溃丢失：resize/move 即时保存）。
  const saveState = () => saveWindowState(mainWindow)
  mainWindow.on('resize', saveState)
  mainWindow.on('move', saveState)
  mainWindow.on('close', saveState)
  const frontUrl = handshakeToken ? backendUrl + '/?handshake=' + encodeURIComponent(handshakeToken) : backendUrl + '/'
  mainWindow.loadURL(frontUrl)
  mainWindow.once('ready-to-show', () => mainWindow.show())
  // 外部链接用系统浏览器打开，不在应用窗口内跳转。
  // setWindowOpenHandler 只拦截 window.open() 弹窗；will-navigate 拦截
  // 同窗口导航（链接点击、重定向、location.href）。
  //
  // 安全：用 URL origin 严格比较，不用字符串前缀（前缀可被绕过，
  // 如 backendUrl=http://127.0.0.1:8000 时 http://127.0.0.1:8000.evil.com 也会通过）。
  //
  // ⚠️ 同源导航也要拦（2026-10-14 审计修复 ELE-04）：
  // 原实现只对**跨源**导航做 preventDefault，同源则放行——而注释自称
  // "防止外部页面在应用窗口内加载"，两者范围不一致。虽然后端
  // _serve_static 只服务 DIST_DIR（含路径穿越防护），同源可达的内容仍是
  // 本应用自己的页面，风险有限；但 Electron 窗口**没有地址栏**，一旦窗口内
  // 出现非入口页的内容，用户无法分辨。
  //
  // 本应用前端**不使用路由**（全仓无 pushState / react-router / location.href），
  // 故同源导航没有任何合法用途——除初始入口页与资源加载（资源不经 will-navigate）。
  // 现收紧为：只允许加载应用入口（backendUrl + '/'，可带 handshake 查询串），
  // 其余一律拦截（同源的开系统浏览器无意义，故直接忽略；跨源的转交系统浏览器）。
  const backendOrigin = new URL(backendUrl).origin
  const entryPath = new URL(backendUrl).pathname || '/'
  const isInternalUrl = (url) => {
    try {
      const u = new URL(url)
      // 只认「同源 + 入口路径」——同源的其它路径不再放行（见上方说明）。
      return u.origin === backendOrigin && u.pathname === entryPath
    } catch (_) {
      return false
    }
  }
  const isSafeExternalUrl = (url) => {
    try {
      const u = new URL(url)
      // 安全白名单：严禁向 shell.openExternal 透传 file:/ms-msdt:/smb:/javascript: 等本地协议
      return u.origin !== backendOrigin && (u.protocol === 'https:' || u.protocol === 'http:')
    } catch (_) {
      return false
    }
  }
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (isInternalUrl(url)) return
    event.preventDefault()
    // 仅跨源且为安全 HTTP(S) 协议时转交系统浏览器；同源非入口或危险协议一律拦掉。
    if (isSafeExternalUrl(url)) {
      shell.openExternal(url)
    }
  })
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (!isInternalUrl(url)) {
      if (isSafeExternalUrl(url)) {
        shell.openExternal(url)
      }
      return { action: 'deny' }
    }
    return { action: 'allow' }
  })
  mainWindow.on('closed', () => { mainWindow = null })
}

function stopBackend() {
  app.quitting = true
  backendUrl = null
  handshakeToken = null
  if (backend && !backend.killed) {
    try {
      if (process.platform === 'win32') {
        // B5：同步等待 taskkill 完成，避免后端变孤儿导致下次启动报"已在运行"。
        const { spawnSync } = require('child_process')
        spawnSync('taskkill', ['/pid', String(backend.pid), '/T', '/F'])
      } else {
        backend.kill('SIGTERM')
      }
    } catch (_) { /* 忽略回收失败 */ }
    backend = null
  }
}

app.on('window-all-closed', () => {
  stopBackend()
  if (process.platform !== 'darwin') app.quit()
})

// B6：macOS 点击 Dock 图标时重建窗口（window-all-closed 后 app 未退出）。
app.on('activate', () => {
  if (BrowserWindow.getAllWindows().length === 0) {
    // 后端已随窗口关闭而停止，需重启
    startBackend().then(createWindow).catch((e) => {
      dialog.showErrorBox('启动失败', `后端重启失败：${e.message}`)
    })
  }
})

app.on('before-quit', stopBackend)

app.whenReady().then(async () => {
  try {
    await startBackend()
    createWindow()
    // B4：窗口创建后监听后端退出，崩溃时弹窗提示而非白屏卡死。
    backend.on('exit', (code) => {
      if (app.quitting) return
      dialog.showErrorBox(
        '暮冬念春 后端已停止',
        `后端服务意外退出（退出码 ${code}）。\n\n请重启应用恢复。如频繁出现，请联系开发者。`
      )
    })
  } catch (e) {
    dialog.showErrorBox(
      '暮冬念春 启动失败',
      `后端服务未能启动：\n${e.message}\n\n请尝试重新安装，或联系开发者。`
    )
    stopBackend()
    app.quit()
  }
})
