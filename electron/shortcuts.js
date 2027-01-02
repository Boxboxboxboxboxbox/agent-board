'use strict';

// Registers the desktop launcher for the Electron shell, like Ghostline does:
// a .desktop entry on Linux and a Start Menu shortcut on Windows.

const { app, shell } = require('electron');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const DESKTOP_FILE = 'agent-board.desktop';
const SHORTCUT_NAME = 'agent-board.lnk';
const APP_ID = 'agent-board.desktop';

function quoteDesktop(value) {
  if (!/[\s"\\$`]/.test(value)) return value;
  return `"${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}

function unpackedAppDir() {
  // Always the folder that contains this file, even if Electron was started
  // with a temporary script path. app.getAppPath() would follow that path and
  // rewrite the desktop launcher to a directory that later disappears.
  return __dirname;
}

function linuxLaunchCommand() {
  const exe = process.env.APPIMAGE || process.execPath;
  if (app.isPackaged || process.env.APPIMAGE) return quoteDesktop(exe);
  return `${quoteDesktop(exe)} ${quoteDesktop(unpackedAppDir())}`;
}

function desktopIconPath() {
  const icon = path.join(ROOT, 'webui', 'favicon.svg');
  return fs.existsSync(icon) ? icon : '';
}

function linuxDesktopBody() {
  const icon = desktopIconPath();
  return [
    '[Desktop Entry]',
    'Type=Application',
    'Name=agent-board',
    'Comment=Local command board for AI agents',
    `Exec=${linuxLaunchCommand()}`,
    icon ? `Icon=${icon}` : '',
    'Terminal=false',
    'Categories=Development;',
    'StartupNotify=true',
    'StartupWMClass=agent-board',
    'SingleMainWindow=true',
  ]
    .filter(Boolean)
    .join('\n');
}

function installLinuxDesktopEntry() {
  if (process.platform !== 'linux') return null;
  const dir = path.join(app.getPath('home'), '.local', 'share', 'applications');
  fs.mkdirSync(dir, { recursive: true });
  const body = linuxDesktopBody();
  const file = path.join(dir, DESKTOP_FILE);
  let current = null;
  try {
    current = fs.readFileSync(file, 'utf8').trim();
  } catch {
    // First install.
  }
  if (current !== body) fs.writeFileSync(file, `${body}\n`);
  return file;
}

function windowsLaunch() {
  const portable = process.env.PORTABLE_EXECUTABLE_FILE;
  if (portable && fs.existsSync(portable)) {
    return { target: portable, cwd: path.dirname(portable), args: [] };
  }
  if (app.isPackaged) {
    return { target: process.execPath, cwd: path.dirname(process.execPath), args: [] };
  }
  return {
    target: process.execPath,
    cwd: path.dirname(process.execPath),
    args: [unpackedAppDir()],
  };
}

function shortcutArgs(args) {
  return args.map((arg) => (/\s/.test(arg) ? `"${arg}"` : arg)).join(' ');
}

function installWindowsStartMenuShortcut() {
  if (process.platform !== 'win32') return null;
  const dir = path.join(app.getPath('appData'), 'Microsoft', 'Windows', 'Start Menu', 'Programs');
  fs.mkdirSync(dir, { recursive: true });
  const shortcut = path.join(dir, SHORTCUT_NAME);
  const launch = windowsLaunch();
  const details = {
    target: launch.target,
    cwd: launch.cwd,
    args: shortcutArgs(launch.args),
    description: 'agent-board',
    icon: launch.target,
    iconIndex: 0,
    appUserModelId: APP_ID,
  };
  // "create" fails once the .lnk exists, so update an existing link.
  const operation = fs.existsSync(shortcut) ? 'update' : 'create';
  let ok = shell.writeShortcutLink(shortcut, operation, details);
  if (!ok && operation === 'update') {
    ok = shell.writeShortcutLink(shortcut, 'create', details);
  }
  return ok ? shortcut : null;
}

module.exports = {
  APP_ID,
  DESKTOP_FILE,
  SHORTCUT_NAME,
  installLinuxDesktopEntry,
  installWindowsStartMenuShortcut,
};
