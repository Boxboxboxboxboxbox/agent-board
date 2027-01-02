'use strict';

// Thin Electron shell for agent-board.
// The UI is still the static web UI in ../webui, served by the Python
// backend (../webui.py). This file only starts (or reuses) that backend and
// shows it in a desktop window.

const { app, BrowserWindow, Notification, dialog, ipcMain, Menu, session, shell } = require('electron');
const {
  appIconPath,
  concealWindow,
  destroyTray,
  revealWindow,
  syncTaskbarBadge,
  syncTray,
} = require('./tray');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const {
  APP_ID,
  DESKTOP_FILE,
  installLinuxDesktopEntry,
  installWindowsStartMenuShortcut,
} = require('./shortcuts');

const ROOT = path.resolve(__dirname, '..');
const HOST = process.env.AGENT_BOARD_ELECTRON_HOST || '127.0.0.1';
const PORT = Number(
  process.env.AGENT_BOARD_ELECTRON_PORT || process.env.AGENT_BOARD_PORT || 8047
);
const BASE_URL = `http://${HOST}:${PORT}`;
const STATE_DIR = process.env.AGENT_BOARD_HOME || path.join(os.homedir(), '.agent-board');
const LOG_FILE = path.join(STATE_DIR, 'electron.log');
const LOADING_PAGE = path.join(__dirname, 'loading.html');
const HEALTH_TIMEOUT_MS = 1500;
const START_TIMEOUT_MS = 45000;

let backend = null; // Python child we started; null when we reuse a running board
let win = null;
let quitting = false;
let boardReady = false;
let unreadCount = 0;
let unreadTimer = null;
const START_HIDDEN = process.env.AGENT_BOARD_ELECTRON_HIDDEN === '1';

app.setName('agent-board');
if (process.platform === 'linux') app.setDesktopName(DESKTOP_FILE);
if (process.platform === 'win32') app.setAppUserModelId(APP_ID);

function logLine(message) {
  console.log(`[agent-board] ${message}`);
  try {
    fs.mkdirSync(STATE_DIR, { recursive: true });
    fs.appendFileSync(LOG_FILE, `${new Date().toISOString()} ${message}\n`);
  } catch {
    // Logging must never break the app.
  }
}

function checkHealth() {
  return new Promise((resolve) => {
    const req = http.get(`${BASE_URL}/api/health`, { timeout: HEALTH_TIMEOUT_MS }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        resolve(false);
        return;
      }
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        body += chunk;
      });
      res.on('end', () => {
        try {
          const data = JSON.parse(body);
          resolve(Boolean(data && data.name === 'agent-board'));
        } catch {
          resolve(false);
        }
      });
    });
    req.on('timeout', () => req.destroy());
    req.on('error', () => resolve(false));
  });
}

function logStream(prefix, stream) {
  stream.setEncoding('utf8');
  stream.on('data', (chunk) => {
    for (const line of chunk.split(/\r?\n/)) {
      if (line.trim()) logLine(`${prefix} ${line}`);
    }
  });
}

function startBackend() {
  const isWin = process.platform === 'win32';
  const launcher = path.join(ROOT, isWin ? 'run.bat' : 'run.sh');
  if (!fs.existsSync(launcher)) {
    throw new Error(`${path.basename(launcher)} not found at ${launcher}`);
  }
  logLine(`starting backend: ${launcher} --web`);
  const options = {
    cwd: ROOT,
    env: {
      ...process.env,
      AGENT_BOARD_HOST: HOST,
      AGENT_BOARD_PORT: String(PORT),
      PYTHONUNBUFFERED: '1',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  };
  // run.sh / run.bat build .venv on first run and then exec webui.py --web.
  const child = isWin
    ? spawn('cmd.exe', ['/d', '/s', '/c', `""${launcher}" --web"`], {
        ...options,
        windowsVerbatimArguments: true,
      })
    : spawn('bash', [launcher, '--web'], options);
  if (child.stdout) logStream('webui:', child.stdout);
  if (child.stderr) logStream('webui!', child.stderr);
  child.on('error', (err) => logLine(`backend failed: ${err.message}`));
  child.on('exit', (code, signal) => {
    logLine(`backend exited (code=${code}, signal=${signal})`);
    if (backend === child) backend = null;
    if (quitting) return;
    if (signal === 'SIGTERM' || signal === 'SIGINT') {
      // ./restart.sh and an external stop send SIGTERM. Do not treat that as a
      // crash: wait for a replacement server so the page can recover on its
      // own, like a browser tab does.
      recoverAfterSignalExit();
      return;
    }
    // Stopped from Settings > Shut down board, or crashed.
    const message =
      code === 0
        ? 'The board was shut down. Start the desktop app again to reopen it.'
        : 'The Python server stopped with an error. See ~/.agent-board/electron.log.';
    dialog
      .showMessageBox(win, { type: 'info', title: 'agent-board', message: 'The agent-board server stopped.', detail: message })
      .finally(() => app.quit());
  });
  return child;
}

async function recoverAfterSignalExit() {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline && !quitting) {
    await new Promise((resolve) => setTimeout(resolve, 300));
    if (await checkHealth()) {
      logLine('a board server is answering again; keeping the window open');
      if (win && !win.isDestroyed()) {
        const current = win.webContents.getURL() || '';
        if (!current.startsWith(BASE_URL)) {
          win.loadURL(BASE_URL).catch((err) => logLine(`loadURL failed: ${err.message}`));
        }
      }
      return;
    }
  }
  if (quitting || !win || win.isDestroyed()) return;
  dialog
    .showMessageBox(win, {
      type: 'info',
      title: 'agent-board',
      message: 'The agent-board server stopped.',
      detail: 'The Python server was stopped and did not come back. Start it again with ./run.sh or reopen the desktop app.',
    })
    .finally(() => app.quit());
}

function stopBackend() {
  const child = backend;
  backend = null;
  if (!child || child.exitCode !== null) return;
  logLine('stopping backend');
  try {
    child.kill('SIGTERM');
  } catch {
    // Already gone.
  }
  const timer = setTimeout(() => {
    if (child.exitCode === null) {
      try {
        child.kill('SIGKILL');
      } catch {
        // Already gone.
      }
    }
  }, 4000);
  if (timer.unref) timer.unref();
}

async function ensureBackend() {
  if (await checkHealth()) {
    logLine(`reusing the board already running at ${BASE_URL}`);
    return true;
  }
  backend = startBackend();
  const deadline = Date.now() + START_TIMEOUT_MS;
  while (Date.now() < deadline && backend) {
    await new Promise((resolve) => setTimeout(resolve, 400));
    if (await checkHealth()) {
      logLine('backend is ready');
      return true;
    }
  }
  if (!backend) {
    // The child exited during startup; its handler shows the message and quits.
    return false;
  }
  quitting = true;
  stopBackend();
  throw new Error(
    `agent-board did not answer at ${BASE_URL}/api/health within ${START_TIMEOUT_MS / 1000}s. See ${LOG_FILE}.`
  );
}

function isInternal(url) {
  return url === BASE_URL || url.startsWith(`${BASE_URL}/`);
}

function openExternal(url) {
  try {
    const parsed = new URL(url);
    if (['http:', 'https:', 'mailto:'].includes(parsed.protocol)) shell.openExternal(url);
  } catch {
    // Not a URL we can open.
  }
}

function configureSession() {
  const allowedPermission = (permission) =>
    permission === 'media' ||
    permission === 'clipboard-sanitized-write' ||
    permission === 'notifications';
  session.defaultSession.setPermissionCheckHandler(
    (webContents, permission, requestingOrigin) => {
      if (!allowedPermission(permission)) return false;
      const origin = requestingOrigin || (webContents && webContents.getURL()) || '';
      return origin.startsWith(BASE_URL);
    }
  );
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
    const origin = (details && details.requestingUrl) || webContents.getURL() || '';
    callback(allowedPermission(permission) && origin.startsWith(BASE_URL));
  });
}

function sendWindowState(target) {
  if (!target || target.isDestroyed()) return;
  target.webContents.send('agent-board:window-state', { maximized: target.isMaximized() });
}

function wireWindowActions() {
  ipcMain.handle('agent-board:window-action', (event, action) => {
    const target = BrowserWindow.fromWebContents(event.sender);
    if (!target || target.isDestroyed()) return;
    if (action === 'min') target.minimize();
    else if (action === 'max') {
      if (target.isMaximized()) target.unmaximize();
      else target.maximize();
    } else if (action === 'close') target.close();
  });
  ipcMain.handle('agent-board:window-state', (event) => {
    const target = BrowserWindow.fromWebContents(event.sender);
    return { maximized: Boolean(target && !target.isDestroyed() && target.isMaximized()) };
  });
}

function wireNotifications() {
  ipcMain.handle('agent-board:notify', (event, payload) => {
    const target = BrowserWindow.fromWebContents(event.sender);
    if (!target || target.isDestroyed()) return { ok: false };
    if (!Notification.isSupported()) return { ok: false };
    const data = payload && typeof payload === 'object' ? payload : {};
    const title = String(data.title || 'agent-board').slice(0, 200);
    const body = String(data.body || '').slice(0, 500);
    const room = String(data.room || '').slice(0, 200);
    const project = String(data.project || '').slice(0, 200);
    const note = new Notification({ title, body });
    note.on('click', () => {
      if (!target || target.isDestroyed()) return;
      revealWindow(target);
      target.webContents.send('agent-board:notify-click', { room, project });
    });
    note.show();
    return { ok: true };
  });
}

function installLaunchers() {
  try {
    if (process.platform === 'linux') {
      const file = installLinuxDesktopEntry();
      if (file) logLine(`desktop entry: ${file}`);
    } else if (process.platform === 'win32') {
      const file = installWindowsStartMenuShortcut();
      logLine(
        file
          ? `start menu shortcut: ${file}`
          : 'start menu shortcut could not be created',
      );
    }
  } catch (err) {
    logLine(`launcher registration failed: ${err.message}`);
  }
}

function windowIsInFront() {
  return Boolean(win && !win.isDestroyed() && win.isVisible() && !win.isMinimized() && win.isFocused());
}

function showMainWindow() {
  revealWindow(win, () => {
    createWindow();
    if (boardReady) loadBoard();
  });
}

function toggleMainWindow() {
  // Only conceal when agent-board is already the focused front window.
  // If another app has focus, tray click should raise us — not hide.
  if (windowIsInFront()) {
    concealWindow(win);
    return;
  }
  showMainWindow();
}

function quitFromTray() {
  quitting = true;
  app.setBadgeCount(0);
  destroyTray();
  app.quit();
}

function refreshTray() {
  if (quitting) {
    destroyTray();
    return;
  }
  syncTaskbarBadge(unreadCount, win);
  syncTray(
    true,
    {
      onShow: showMainWindow,
      onToggle: toggleMainWindow,
      onQuit: quitFromTray,
    },
    unreadCount,
  );
}

function unreadFromState(payload) {
  const rooms = payload && Array.isArray(payload.rooms) ? payload.rooms : [];
  return rooms.reduce((total, room) => total + Math.max(0, Number(room && room.unread) || 0), 0);
}

function pollUnread() {
  const req = http.get(`${BASE_URL}/api/state`, { timeout: HEALTH_TIMEOUT_MS }, (res) => {
    if (res.statusCode !== 200) {
      res.resume();
      return;
    }
    let body = '';
    res.setEncoding('utf8');
    res.on('data', (chunk) => {
      body += chunk;
    });
    res.on('end', () => {
      try {
        const data = JSON.parse(body);
        const next = unreadFromState(data && data.data ? data.data : data);
        if (next !== unreadCount) {
          unreadCount = next;
          refreshTray();
        }
      } catch {
        // Unread is optional tray decoration.
      }
    });
  });
  req.on('timeout', () => req.destroy());
  req.on('error', () => {});
}

function startUnreadPoll() {
  if (unreadTimer) return;
  pollUnread();
  unreadTimer = setInterval(pollUnread, 2000);
  if (unreadTimer.unref) unreadTimer.unref();
}

function createWindow() {
  const icon = appIconPath();
  win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 980,
    minHeight: 620,
    title: 'agent-board',
    backgroundColor: '#111318',
    frame: false,
    autoHideMenuBar: true,
    show: false,
    ...(icon ? { icon } : {}),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
      // Keep the notification poll running when the window is minimized or hidden.
      backgroundThrottling: false,
    },
  });
  Menu.setApplicationMenu(null);
  if (icon) win.setIcon(icon);
  win.once('ready-to-show', () => {
    if (!START_HIDDEN) win.show();
  });
  win.on('close', (event) => {
    if (quitting) return;
    event.preventDefault();
    concealWindow(win);
  });
  win.on('closed', () => {
    win = null;
  });
  // No app menu (Menu.setApplicationMenu(null)), so bring back the browser keys:
  // Ctrl/Cmd+R reload, Ctrl/Cmd+Shift+R hard reload, F5 reload,
  // Ctrl/Cmd+Shift+I or F12 toggle DevTools, BrowserBack/BrowserForward.
  const contents = win.webContents;
  contents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown') return;
    const mod = Boolean(input.control || input.meta);
    const key = String(input.key || '').toLowerCase();
    if (input.key === 'BrowserBack' || input.key === 'BrowserForward') {
      event.preventDefault();
      const nav = contents.navigationHistory;
      if (input.key === 'BrowserBack' && nav.canGoBack()) nav.goBack();
      else if (input.key === 'BrowserForward' && nav.canGoForward()) nav.goForward();
    } else if ((mod && key === 'r') || key === 'f5') {
      event.preventDefault();
      if (input.shift) contents.reloadIgnoringCache();
      else contents.reload();
    } else if ((mod && input.shift && key === 'i') || key === 'f12') {
      event.preventDefault();
      contents.toggleDevTools();
    }
  });
  // Windows mouse back/forward buttons arrive as app commands. On Linux the
  // Chromium history navigation already handles mouse buttons 4/5.
  if (process.platform === 'win32') {
    let lastAppCommand = 0;
    win.on('app-command', (_event, command) => {
      if (command !== 'browser-backward' && command !== 'browser-forward') return;
      const now = Date.now();
      if (now - lastAppCommand < 250) return;
      lastAppCommand = now;
      const nav = contents.navigationHistory;
      if (command === 'browser-backward' && nav.canGoBack()) nav.goBack();
      else if (command === 'browser-forward' && nav.canGoForward()) nav.goForward();
    });
  }
  win.webContents.on('did-finish-load', () => {
    logLine(`window loaded ${win.webContents.getURL()}`);
    sendWindowState(win);
  });
  win.on('maximize', () => sendWindowState(win));
  win.on('unmaximize', () => sendWindowState(win));
  win.on('enter-full-screen', () => sendWindowState(win));
  win.on('leave-full-screen', () => sendWindowState(win));
  win.webContents.on('did-fail-load', (event, code, description, url) => {
    logLine(`load failed (${code}) ${description} ${url}`);
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isInternal(url)) win.loadURL(url);
    else openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (isInternal(url)) return;
    event.preventDefault();
    openExternal(url);
  });
  win.loadFile(LOADING_PAGE).catch((err) => logLine(`loading page failed: ${err.message}`));
}

function pruneLoadingHistory() {
  if (!win || win.isDestroyed()) return;
  const nav = win.webContents.navigationHistory;
  if (!nav) return;
  try {
    for (let i = nav.length() - 1; i >= 0; i -= 1) {
      if (i === nav.getActiveIndex()) continue;
      const entry = nav.getEntryAtIndex(i);
      const url = (entry && entry.url) || '';
      if (url.startsWith('file://') && url.includes('loading.html')) {
        nav.removeEntryAtIndex(i);
      }
    }
  } catch (err) {
    logLine(`history cleanup failed: ${err.message}`);
  }
}

function loadBoard() {
  if (!win || win.isDestroyed()) return;
  win
    .loadURL(BASE_URL)
    .then(() => pruneLoadingHistory())
    .catch((err) => logLine(`loadURL failed: ${err.message}`));
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    showMainWindow();
  });

  app.whenReady().then(async () => {
    configureSession();
    wireWindowActions();
    wireNotifications();
    installLaunchers();
    createWindow();
    refreshTray();
    let ready = false;
    try {
      ready = await ensureBackend();
    } catch (err) {
      logLine(`startup failed: ${err.message}`);
      dialog.showErrorBox('agent-board', String((err && err.message) || err));
      quitting = true;
      app.quit();
      return;
    }
    if (!ready) return;
    boardReady = true;
    loadBoard();
    startUnreadPoll();
  });

  app.on('activate', () => {
    showMainWindow();
  });

  app.on('before-quit', () => {
    quitting = true;
    destroyTray();
  });

  app.on('will-quit', () => {
    if (unreadTimer) clearInterval(unreadTimer);
    unreadTimer = null;
    stopBackend();
  });

  app.on('window-all-closed', () => {
    // The tray keeps the app alive after the window is hidden.
  });

  for (const signal of ['SIGINT', 'SIGTERM']) {
    process.on(signal, () => {
      quitting = true;
      app.quit();
    });
  }
}
