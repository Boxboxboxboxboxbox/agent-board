'use strict';

// Preload for the agent-board desktop window.
// Adds the custom title bar (like Ghostline's) on top of the existing web UI
// and exposes window controls to the page through contextBridge.

const { contextBridge, ipcRenderer } = require('electron');

const ICON_MIN =
  '<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M2 6h8" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>';
const ICON_MAX =
  '<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><rect x="2.4" y="2.4" width="7.2" height="7.2" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>';
const ICON_RESTORE =
  '<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M3.5 4.5h5v5h-5zM4.5 3.5h5v5" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>';
const ICON_CLOSE =
  '<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>';

const LOGO_SRC =
  'data:image/svg+xml,' +
  encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">' +
      '<rect width="36" height="36" rx="9" fill="#06080c"/>' +
      '<rect x="3" y="3" width="30" height="30" rx="9" fill="none" stroke="#5aa7ff" stroke-width="1.6"/>' +
      '<circle cx="12" cy="12" r="2.4" fill="#5aa7ff"/>' +
      '<circle cx="24" cy="12" r="2.4" fill="#5aa7ff"/>' +
      '<circle cx="12" cy="24" r="2.4" fill="#5aa7ff"/>' +
      '<circle cx="24" cy="24" r="2.4" fill="#5aa7ff"/>' +
      '<path d="M12 12h12M12 12v12M24 24h-4M24 24v-6" fill="none" stroke="#5aa7ff" stroke-width="1.4" stroke-linecap="round"/>' +
      '</svg>',
  );

const TITLEBAR_CSS = `
:root { --ab-titlebar-h: 34px; }
html.ab-electron .app-shell {
  height: calc(100dvh - var(--ab-titlebar-h));
  margin-top: var(--ab-titlebar-h);
}
html.ab-electron .brand-page {
  min-height: calc(100dvh - var(--ab-titlebar-h));
}
html.ab-electron .brand-nav {
  top: var(--ab-titlebar-h);
}
html.ab-electron .ab-loading {
  height: calc(100vh - var(--ab-titlebar-h));
  margin-top: var(--ab-titlebar-h);
}
.ab-titlebar {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  z-index: 10000;
  height: var(--ab-titlebar-h);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-left: 12px;
  background: color-mix(in srgb, var(--bg-2, #0d1117) 88%, transparent);
  border-bottom: 1px solid var(--border, rgba(255, 255, 255, 0.12));
  color: var(--text, #f5f9fe);
  font-family: var(--font-sans, system-ui, sans-serif);
  -webkit-app-region: drag;
  app-region: drag;
  user-select: none;
  -webkit-user-select: none;
}
.ab-titlebar-brand {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0.04em;
  color: var(--muted, #98a2b0);
  pointer-events: none;
}
.ab-titlebar-brand img {
  display: block;
  width: 15px;
  height: 15px;
}
.ab-titlebar-actions {
  display: flex;
  height: 100%;
  margin-left: auto;
  -webkit-app-region: no-drag;
  app-region: no-drag;
}
.ab-titlebar-btn {
  width: 46px;
  height: 100%;
  min-height: 0;
  margin: 0;
  padding: 0;
  display: grid;
  place-items: center;
  background: transparent;
  color: var(--text, #f5f9fe);
  border: 0;
  border-radius: 0;
  box-shadow: none;
  font: inherit;
  cursor: default;
  -webkit-app-region: no-drag;
  app-region: no-drag;
}
.ab-titlebar-btn:hover {
  background: var(--hover, rgba(255, 255, 255, 0.08));
  color: var(--text, #f5f9fe);
  border-color: transparent;
}
.ab-titlebar-btn:active {
  transform: none;
}
.ab-titlebar-btn.ab-close:hover {
  background: #e81123;
  color: #ffffff;
}
.ab-titlebar-btn svg {
  display: block;
}
`;

let maxButton = null;

function windowAction(action) {
  return ipcRenderer.invoke('agent-board:window-action', action);
}

function setMaximized(maximized) {
  if (!maxButton) return;
  maxButton.title = maximized ? 'Restore' : 'Maximize';
  maxButton.setAttribute('aria-label', maximized ? 'Restore window' : 'Maximize window');
  maxButton.innerHTML = maximized ? ICON_RESTORE : ICON_MAX;
}

function buildButton(action, label, className, icon) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = `ab-titlebar-btn ${className}`;
  button.dataset.windowAction = action;
  button.title = label;
  button.setAttribute('aria-label', label);
  button.innerHTML = icon;
  return button;
}

function mountTitlebar() {
  if (document.getElementById('ab-titlebar')) return;
  document.documentElement.classList.add('ab-electron');

  const style = document.createElement('style');
  style.id = 'ab-titlebar-style';
  style.textContent = TITLEBAR_CSS;
  document.head.appendChild(style);

  const bar = document.createElement('header');
  bar.id = 'ab-titlebar';
  bar.className = 'ab-titlebar';

  const brand = document.createElement('div');
  brand.className = 'ab-titlebar-brand';
  const logo = document.createElement('img');
  logo.src = LOGO_SRC;
  logo.alt = '';
  logo.setAttribute('aria-hidden', 'true');
  const name = document.createElement('span');
  name.textContent = 'agent-board';
  brand.append(logo, name);

  const actions = document.createElement('div');
  actions.className = 'ab-titlebar-actions';
  const minButton = buildButton('min', 'Minimize', '', ICON_MIN);
  maxButton = buildButton('max', 'Maximize', '', ICON_MAX);
  const closeButton = buildButton('close', 'Close', 'ab-close', ICON_CLOSE);
  actions.append(minButton, maxButton, closeButton);
  bar.append(brand, actions);
  document.body.appendChild(bar);

  actions.addEventListener('click', (event) => {
    const button = event.target.closest('[data-window-action]');
    if (!button) return;
    event.stopPropagation();
    void windowAction(button.dataset.windowAction);
  });
  bar.addEventListener('dblclick', (event) => {
    if (event.target.closest('[data-window-action]')) return;
    void windowAction('max');
  });

  ipcRenderer.on('agent-board:window-state', (_event, state) => {
    setMaximized(Boolean(state && state.maximized));
  });
  ipcRenderer
    .invoke('agent-board:window-state')
    .then((state) => setMaximized(Boolean(state && state.maximized)))
    .catch(() => {
      // Keep the default Maximize icon.
    });
}

contextBridge.exposeInMainWorld('agentBoardDesktop', {
  isDesktop: true,
  windowAction,
  getWindowState: () => ipcRenderer.invoke('agent-board:window-state'),
  onWindowState: (callback) => {
    const listener = (_event, state) => callback(state);
    ipcRenderer.on('agent-board:window-state', listener);
    return () => ipcRenderer.removeListener('agent-board:window-state', listener);
  },
  notify: (payload) => ipcRenderer.invoke('agent-board:notify', payload),
  onNotifyClick: (callback) => {
    const listener = (_event, target) => callback(target);
    ipcRenderer.on('agent-board:notify-click', listener);
    return () => ipcRenderer.removeListener('agent-board:notify-click', listener);
  },
});

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', mountTitlebar, { once: true });
} else {
  mountTitlebar();
}
