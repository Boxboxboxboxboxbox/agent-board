'use strict';

// Tray icon for the agent-board desktop window. Behavior matches Ghostline:
// left click toggles the window, double-click opens it, middle-click quits,
// and the menu has Open and Quit. On Linux, middle-click is also watched on
// the session bus because some trays report it as a normal click.

const { Menu, Tray, app, nativeImage } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

let tray = null;
let trayBadged = null;
let lastBadge = -1;
let trayHandlers = null;
let linuxMiddleWatch = null;
let linuxClickDelay = null;
let linuxMiddleAt = 0;

function firstImage(candidates) {
  return candidates.find((file) => {
    try {
      return nativeImage.createFromPath(file).isEmpty() === false;
    } catch {
      return false;
    }
  });
}

function trayIconPath() {
  return firstImage([
    path.join(process.resourcesPath || '', 'tray.png'),
    path.join(__dirname, 'tray.png'),
  ]);
}

function appIconPath() {
  return trayIconPath();
}

function countBadge(count) {
  const label = count > 99 ? '99+' : String(count);
  const wide = label.length > 2;
  const width = wide ? 20 : 16;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="16">
  <rect x="0" y="0" width="${width}" height="16" rx="8" fill="#f23f42"/>
  <text x="${width / 2}" y="12.5" text-anchor="middle" font-family="sans-serif" font-size="11" font-weight="700" fill="#ffffff">${label}</text>
</svg>`;
  return nativeImage.createFromDataURL(
    `data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}`,
  );
}

function syncTaskbarBadge(count, win) {
  const n = Math.max(0, Math.floor(Number(count) || 0));
  if (lastBadge !== n) {
    app.setBadgeCount(n);
    lastBadge = n;
  }
  if (!win || win.isDestroyed()) return;
  win.setTitle(n === 0 ? 'agent-board' : `agent-board (${n})`);
  if (process.platform === 'win32') {
    if (n === 0) win.setOverlayIcon(null, '');
    else win.setOverlayIcon(countBadge(n), n === 1 ? '1 unread message' : `${n} unread messages`);
  }
}

function overlayDot(image) {
  const { width, height } = image.getSize();
  const pixels = Buffer.from(image.toBitmap());
  const radius = Math.round(Math.min(width, height) * 0.16);
  const ring = Math.max(1, Math.round(radius * 0.28));
  const cx = Math.round(width - radius - Math.max(1, width * 0.08));
  const cy = Math.round(radius + Math.max(1, height * 0.08));
  const outer2 = radius * radius;
  const inner = Math.max(1, radius - ring);
  const inner2 = inner * inner;
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const d2 = (x - cx) * (x - cx) + (y - cy) * (y - cy);
      if (d2 > outer2) continue;
      const i = (y * width + x) * 4;
      if (d2 > inner2) {
        pixels[i] = 255;
        pixels[i + 1] = 255;
        pixels[i + 2] = 255;
        pixels[i + 3] = 255;
      } else {
        pixels[i] = 0x42;
        pixels[i + 1] = 0x3f;
        pixels[i + 2] = 0xf2;
        pixels[i + 3] = 255;
      }
    }
  }
  return nativeImage.createFromBitmap(pixels, { width, height });
}

function trayImage(unread) {
  const file = trayIconPath();
  const image = file ? nativeImage.createFromPath(file) : nativeImage.createEmpty();
  const size = process.platform === 'linux' ? 22 : 16;
  if (image.isEmpty()) return image;
  const marked = unread ? overlayDot(image) : image;
  return marked.resize({ width: size, height: size });
}

function applyTrayImage(unread, count) {
  if (!tray || tray.isDestroyed()) return;
  const image = trayImage(unread);
  if (image.isEmpty()) return;
  if (process.platform === 'linux') {
    const file = path.join(app.getPath('userData'), unread ? 'tray-unread.png' : 'tray-idle.png');
    fs.writeFileSync(file, image.toPNG());
    tray.setImage(file);
  } else {
    tray.setImage(image);
  }
  tray.setToolTip(unread ? `agent-board — ${count} unread` : 'agent-board');
  trayBadged = unread;
}

function revealWindow(win, create) {
  if (!win || win.isDestroyed()) {
    if (create) create();
    return;
  }
  win.setSkipTaskbar(false);
  if (win.isMinimized()) win.restore();
  win.show();
  win.moveTop();
  if (process.platform === 'linux') {
    win.setAlwaysOnTop(true);
    win.focus();
    app.focus();
    setTimeout(() => {
      if (!win.isDestroyed()) win.setAlwaysOnTop(false);
    }, 80);
    return;
  }
  win.focus();
  app.focus({ steal: true });
}

function concealWindow(win) {
  if (!win || win.isDestroyed()) return;
  win.hide();
  win.setSkipTaskbar(true);
}

function linuxMiddleRecent() {
  return linuxMiddleAt !== 0 && Date.now() - linuxMiddleAt < 250;
}

function stopLinuxMiddleWatch() {
  linuxMiddleAt = 0;
  if (linuxClickDelay) {
    clearTimeout(linuxClickDelay);
    linuxClickDelay = null;
  }
  if (!linuxMiddleWatch) return;
  linuxMiddleWatch.kill();
  linuxMiddleWatch = null;
}

function trayButton(event) {
  if (!event || typeof event !== 'object' || !('button' in event)) return undefined;
  return event.button;
}

function quitFromTray() {
  linuxMiddleAt = 0;
  if (linuxClickDelay) {
    clearTimeout(linuxClickDelay);
    linuxClickDelay = null;
  }
  if (trayHandlers) trayHandlers.onQuit();
}

function watchLinuxTrayMiddleClick() {
  if (process.platform !== 'linux' || linuxMiddleWatch) return;
  const match = "type='method_call',member='SecondaryActivate'";
  const lined = fs.existsSync('/usr/bin/stdbuf');
  linuxMiddleWatch = spawn(
    lined ? '/usr/bin/stdbuf' : '/usr/bin/dbus-monitor',
    lined ? ['-oL', '-eL', '/usr/bin/dbus-monitor', '--session', match] : ['--session', match],
    { stdio: ['ignore', 'pipe', 'ignore'] },
  );
  linuxMiddleWatch.unref();
  linuxMiddleWatch.on('error', () => {
    linuxMiddleWatch = null;
  });
  linuxMiddleWatch.on('exit', () => {
    linuxMiddleWatch = null;
  });
  let buffer = '';
  if (linuxMiddleWatch.stdout) {
    linuxMiddleWatch.stdout.setEncoding('utf8');
    linuxMiddleWatch.stdout.on('data', (chunk) => {
      buffer += chunk;
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';
      if (!lines.some((line) => line.includes('SecondaryActivate'))) return;
      linuxMiddleAt = Date.now();
      if (linuxClickDelay) quitFromTray();
    });
  }
}

function ensureTray(handlers, unread, count) {
  trayHandlers = {
    onShow: handlers.onShow,
    onToggle: handlers.onToggle || handlers.onShow,
    onQuit: handlers.onQuit,
  };
  if (tray && !tray.isDestroyed()) {
    if (trayBadged !== unread) applyTrayImage(unread, count);
    else if (unread) tray.setToolTip(`agent-board — ${count} unread`);
    return;
  }
  const image = trayImage(unread);
  if (image.isEmpty()) return;
  tray = new Tray(image);
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: 'Open', click: () => trayHandlers && trayHandlers.onShow() },
      { type: 'separator' },
      { label: 'Quit', click: () => trayHandlers && trayHandlers.onQuit() },
    ]),
  );
  tray.on('click', (event) => {
    const button = trayButton(event);
    if (button === 'middle' || button === 2) {
      quitFromTray();
      return;
    }
    if (process.platform === 'linux' && linuxMiddleWatch) {
      if (linuxMiddleRecent()) {
        quitFromTray();
        return;
      }
      if (linuxClickDelay) clearTimeout(linuxClickDelay);
      linuxClickDelay = setTimeout(() => {
        linuxClickDelay = null;
        if (linuxMiddleRecent()) {
          quitFromTray();
          return;
        }
        if (trayHandlers) trayHandlers.onToggle();
      }, 150);
      return;
    }
    if (trayHandlers) trayHandlers.onToggle();
  });
  tray.on('double-click', () => {
    if (trayHandlers) trayHandlers.onShow();
  });
  tray.on('middle-click', () => quitFromTray());
  watchLinuxTrayMiddleClick();
  applyTrayImage(unread, count);
}

function destroyTray() {
  stopLinuxMiddleWatch();
  if (tray && !tray.isDestroyed()) tray.destroy();
  tray = null;
  trayBadged = null;
  trayHandlers = null;
}

function syncTray(enabled, handlers, unread = 0) {
  if (enabled) {
    ensureTray(handlers, unread > 0, unread);
    return;
  }
  destroyTray();
}

function currentTray() {
  return tray;
}

module.exports = {
  appIconPath,
  trayIconPath,
  revealWindow,
  concealWindow,
  syncTray,
  destroyTray,
  syncTaskbarBadge,
  currentTray,
};
