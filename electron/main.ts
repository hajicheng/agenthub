import { app, BrowserWindow, Menu, nativeTheme, session, shell } from 'electron'
import path from 'node:path'

import { setupDataDir } from './paths'
import { startEmbeddedServer } from './server-bootstrap'
import {
  MIN_WINDOW_HEIGHT,
  MIN_WINDOW_WIDTH,
  resolveInitialWindowState,
  trackWindowState,
} from './window-state'

const isDev = process.env.AGENTHUB_DEV === '1'
const DEV_URL = 'http://localhost:3000'

// Electron 默认用 package.json 的 `name` 字段（'agenthub'）作为 app 名，
// 用户数据会落在 ~/Library/Application Support/agenthub/。覆盖成 productName 'AgentHub'，
// 让 userData 路径更友好；必须在任何 app.getPath('userData') 调用之前完成。
app.setName('AgentHub')

// Single-instance lock：第二次启动 focus 已开的窗口，不开新进程
const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    const wins = BrowserWindow.getAllWindows()
    if (wins.length > 0) {
      const w = wins[0]
      if (w.isMinimized()) w.restore()
      w.focus()
    }
  })

  // 关键时序：DATA_DIR 必须在 server require 业务代码之前注入
  setupDataDir()

  app.whenReady().then(async () => {
    Menu.setApplicationMenu(null)
    // 用户 shell 里若设了 http_proxy / HTTPS_PROXY，Chromium 会继承它去代理 localhost 请求，
    // 导致 BrowserWindow 加载 dev URL 时被代理拦截。强制 direct（proxyRules 空）并显式 bypass 本地。
    await session.defaultSession
      .setProxy({ proxyRules: 'direct://', proxyBypassRules: '<local>' })
      .catch((err) => console.error('[AgentHub] setProxy failed', err))

    let url: string
    try {
      url = isDev ? DEV_URL : `http://127.0.0.1:${await startEmbeddedServer()}`
    } catch (err) {
      console.error('[AgentHub] failed to start server', err)
      app.quit()
      return
    }

    const isDark = nativeTheme.shouldUseDarkColors
    const titleBarOptions =
      process.platform === 'darwin'
        ? {
            titleBarStyle: 'hiddenInset' as const,
            trafficLightPosition: { x: 14, y: 16 },
          }
        : {
            titleBarStyle: 'hidden' as const,
            titleBarOverlay: {
              color: '#01000000',
              height: 46,
              symbolColor: isDark ? '#f8fafc' : '#27272a',
            },
          }

    const windowStateFile = path.join(app.getPath('userData'), 'window-state.json')
    const initialWindow = resolveInitialWindowState(windowStateFile)

    const win = new BrowserWindow({
      ...initialWindow.bounds,
      minWidth: MIN_WINDOW_WIDTH,
      minHeight: MIN_WINDOW_HEIGHT,
      show: false,
      title: 'AgentHub',
      backgroundColor: isDark ? '#0a0a0a' : '#fcfcfc',
      autoHideMenuBar: true,
      ...titleBarOptions,
      webPreferences: {
        nodeIntegration: false,
        contextIsolation: true,
        sandbox: true,
        devTools: !app.isPackaged,
      },
    })
    win.removeMenu()
    trackWindowState(win, windowStateFile)

    let revealed = false
    const revealWindow = () => {
      if (revealed || win.isDestroyed()) return
      revealed = true
      if (initialWindow.maximized) win.maximize()
      win.show()
    }
    win.once('ready-to-show', revealWindow)

    if (process.platform !== 'darwin') {
      nativeTheme.on('updated', () => {
        if (win.isDestroyed()) return
        const dark = nativeTheme.shouldUseDarkColors
        win.setBackgroundColor(dark ? '#0a0a0a' : '#fcfcfc')
        win.setTitleBarOverlay({
          color: '#01000000',
          height: 46,
          symbolColor: dark ? '#f8fafc' : '#27272a',
        })
      })
    }

    // a) 外链交给 OS 默认浏览器，不在窗口里新开
    win.webContents.setWindowOpenHandler(({ url: target }) => {
      shell.openExternal(target).catch(() => {})
      return { action: 'deny' }
    })

    // b) 拦截站外导航；本地 server origin 通过
    win.webContents.on('will-navigate', (event, target) => {
      const origin = new URL(target).origin
      if (origin !== new URL(url).origin) {
        event.preventDefault()
        shell.openExternal(target).catch(() => {})
      }
    })

    await win.loadURL(url)
    revealWindow()
  })

  app.on('window-all-closed', () => {
    app.quit()
  })
}
