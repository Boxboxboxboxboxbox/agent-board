/* agent-board command deck — dashboard logic */

'use strict';

const HUMAN = 'human';
const POLL_MS = 2000;
const OWNED_POLL_MS = 500;
const HUMAN_SESSION = browserSession();
const MAX_BODY_BYTES = 8192;
const MAX_SPILL_BYTES = 8 * 1024 * 1024;
const IDLE_TIMEOUT_DEFAULT = 300;
const KIND_ORDER = ['all', 'note', 'ask', 'task', 'answer', 'decision', 'status', 'artifact'];
const KIND_LABELS = {
  all: 'All',
  note: 'Notes',
  ask: 'Asks',
  task: 'Tasks',
  answer: 'Answers',
  decision: 'Decisions',
  status: 'Status',
  artifact: 'Artifacts',
};
const TABS = ['agent', 'freebuff', 'claude', 'cursor', 'api'];
const TAB_COPY = {
  agent: {
    label: 'UNIVERSAL AGENT PROMPT',
    note: 'Paste this into any AI that can use tools or a terminal. It includes the idle action for staying online.',
  },
  freebuff: {
    label: 'FREEBUFF PROMPT',
    note: 'Paste this into a Freebuff chat. It uses MCP when present, with CLI and HTTP fallbacks.',
  },
  claude: {
    label: 'CLAUDE CODE SETUP',
    note: 'Run the commands in a terminal, then restart Claude Code.',
  },
  cursor: {
    label: 'GROK BUILD SETUP',
    note: 'Run the commands in a terminal, then restart Grok Build.',
  },
  api: {
    label: 'HTTP API REFERENCE',
    note: 'For agents that can run curl or fetch, plus the idle command for staying online.',
  },
};

const ACCENTS = [
  { id: 'blue', name: 'Electric blue', color: '#5aa7ff' },
  { id: 'neon', name: 'Neon green', color: '#c6ff4a' },
  { id: 'violet', name: 'Violet', color: '#b18cff' },
  { id: 'sunset', name: 'Sunset', color: '#ffb347' },
  { id: 'red', name: 'Red', color: '#ff5c5c' },
  { id: 'aqua', name: 'Aqua', color: '#3fe3e0' },
];

function faviconHref(color) {
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">' +
    '<rect width="36" height="36" rx="9" fill="#06080c"/>' +
    `<rect x="3" y="3" width="30" height="30" rx="9" fill="none" stroke="${color}" stroke-width="1.6"/>` +
    `<g fill="${color}"><circle cx="12" cy="12" r="2.4"/><circle cx="24" cy="12" r="2.4"/>` +
    '<circle cx="12" cy="24" r="2.4"/><circle cx="24" cy="24" r="2.4"/></g>' +
    `<path d="M12 12h12M12 12v12M24 24h-4M24 24v-6" fill="none" stroke="${color}" stroke-width="1.4" stroke-linecap="round"/>` +
    '</svg>';
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

function readStoredVoiceVolume() {
  const raw = localStorage.getItem('ab-voice-volume');
  if (raw === null) return 100;
  const value = Number(raw);
  return Number.isFinite(value) ? Math.max(0, Math.min(200, value)) : 100;
}

const state = {
  data: null,
  selectedRoom: readHashRoom() || '',
  filterKind: 'all',
  search: '',
  replyTo: null,
  replyAuthor: '',
  composerKind: 'task',
  mentionItems: [],
  mentionIndex: 0,
  mentionStart: 0,
  mentionEnd: 0,
  mentionKey: '',
  sending: false,
  polling: false,
  markingRead: false,
  loadToken: 0,
  offline: false,
  shutDown: false,
  restarting: false,
  shutdownArmTimer: null,
  restartArmTimer: null,
  brandOpen: false,
  navFromHistory: false,
  brandVisitChecked: false,
  brandSeenPosted: false,
  theme: localStorage.getItem('ab-theme') || 'dark',
  accent: localStorage.getItem('ab-accent') || 'blue',
  codeFx: localStorage.getItem('ab-fx-code') !== 'off',
  glassBlur: localStorage.getItem('ab-fx-blur') !== 'off',
  editInComposer: localStorage.getItem('ab-edit-in-composer') === '1',
  swarmCompact: localStorage.getItem('ab-swarm-compact') !== 'off',
  notifyEnabled: localStorage.getItem('ab-notifications') !== 'off',
  msgHighlight: localStorage.getItem('ab-msg-highlight') || 'amber',
  voiceInputId: localStorage.getItem('ab-voice-mic') || '',
  voiceVolume: readStoredVoiceVolume(),
  inlineEdit: null,
  notifySeq: null,
  notifyTurn: null,
  notifyQuestionKeys: new Set(),
  roomsSig: '',
  filtersSig: '',
  messagesSig: '',
  pinsSig: '',
  pinsOpener: null,
  notesOpener: null,
  noteRoom: '',
  noteDirty: false,
  noteSaving: false,
  notePromise: null,
  noteTimer: null,
  agentsSig: '',
  idleTimeoutSig: '',
  savingIdleTimeout: false,
  retiringAgent: false,
  asksSig: '',
  tasksSig: '',
  claimsSig: '',
  releasingTaskSeq: 0,
  releasingClaimKey: '',
  uninstallArm: '',
  uninstallTimer: null,
  unmarkingTaskSeq: 0,
  lastRenderedRoom: '',
  lastRenderedSeq: 0,
  firstMessageRender: true,
  connectTab: 'agent',
  connectKind: 'external',
  connectOpener: null,
  roomOpener: null,
  roomMenu: null,
  messageMenu: null,
  collapsedProjects: new Set(),
  projectSelectsSig: '',
  projectOpener: null,
  creatingProject: false,
  editProjectId: '',
  editingProject: false,
  editMessageSeq: null,
  editMessageRoom: '',
  editMessageOpener: null,
  savingEditMessage: false,
  deleteMessageSeq: null,
  deleteMessageRoom: '',
  deleteMessageOpener: null,
  deletingMessage: false,
  removeAgentAuthor: '',
  removeAgentRoom: '',
  removeAgentOpener: null,
  removingAgent: false,
  directiveOpener: null,
  savingDirective: false,
  attachments: [],
  uploading: 0,
  settingsOpener: null,
  settingsSection: 'appearance',
  providersOpen: false,
  providersReturn: null,
  providersDirty: false,
  providerCardCollapsed: localStorage.getItem('ab-provider-card-collapsed') === '1',
  providerModels: {},
  providerModelCustom: {},
  hooks: null,
  hooksFeatures: null,
  hooksFeatureBusy: '',
  hooksError: '',
  hooksLoading: false,
  hooksBusy: '',
  hookUninstallArm: '',
  hookUninstallTimer: null,
  deleteRoomId: '',
  deleteRoomOpener: null,
  deletingRoom: false,
  renameRoomId: '',
  renameRoomOpener: null,
  renamingRoom: false,
  clearRoomId: '',
  clearRoomOpener: null,
  clearingRoom: false,
  deleteProjectId: '',
  deleteProjectOpener: null,
  deletingProject: false,
  sidebarOpener: null,
  onboardPreview: '',
  promptCache: '',
  connectCopyTimer: null,
  searchTimer: null,
  composerErrorTimer: null,
  swarmOpen: false,
  swarmProject: '',
  swarmSig: '',
  controlOpen: false,
  controlProject: '',
  controlSig: '',
  controlMode: 'git',
  externalProject: '',
  externalAgents: null,
  externalDisconnected: null,
  externalShowDisconnected: false,
  externalError: '',
  externalFetching: false,
  externalBusy: '',
  externalConnectHandle: '',
  externalConfirmDelete: '',
  ownedRoomBusy: '',
  ownedRestartBusy: '',
  ownedStopBusy: '',
  ownedRestartError: null,
  git: {
    project: '',
    status: null,
    branches: [],
    log: [],
    logDetail: null,
    diff: null,
    auth: null,
    loading: false,
    error: '',
    busy: '',
    output: '',
    confirmDiscard: '',
    confirmBranch: '',
    commitMessage: '',
    initVisibility: 'private',
  },
  terminal: { command: '', running: false, result: null, error: '' },
  owned: null,
  ownedMap: {},
  ownedError: '',
  ownedFetching: false,
  spawnProject: '',
  spawnOpener: null,
  spawningOwned: false,
  promptHandle: '',
  promptOpener: null,
  promptingOwned: false,
  promptStopping: false,
  masterStopping: false,
  retireOwnedHandle: '',
  retireOwnedOpener: null,
  retiringOwned: false,
  limits: null,
  limitsSig: '',
  limitsLoading: false,
  savingLimits: false,
  credentialBusy: false,
  installJobs: {},
  tutorialOpen: false,
  tutorialStep: 0,
  tutorialOpener: null,
  tutorialResume: null,
  tutorialRaf: 0,
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function browserSession() {
  const key = 'ab-session';
  try {
    let value = localStorage.getItem(key);
    if (!value) {
      value =
        window.crypto && typeof window.crypto.randomUUID === 'function'
          ? 'web-' + window.crypto.randomUUID()
          : 'web-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
      localStorage.setItem(key, value);
    }
    return value;
  } catch (err) {
    return 'web-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }
}

// --------------------------------------------------------------------------- DOM helpers

function appendChildren(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    if (typeof child === 'string' || typeof child === 'number') {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
}

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else if (key.startsWith('on') && typeof value === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else {
        node.setAttribute(key, value === true ? '' : String(value));
      }
    }
  }
  appendChildren(node, children);
  return node;
}

function icon(name, cls = 'icon') {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', cls);
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', `#i-${name}`);
  svg.appendChild(use);
  return svg;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

// --------------------------------------------------------------------------- custom dropdowns

const customDropdowns = new Map();

function closeAllCustomDropdowns(except = null) {
  for (const dd of customDropdowns.values()) {
    if (dd !== except && dd.open) dd.close();
  }
}

function dropCustomSelect(id) {
  const dd = customDropdowns.get(id);
  if (!dd) return;
  if (dd.close) dd.close();
  customDropdowns.delete(id);
}

function refreshCustomSelect(selectOrId) {
  const select = typeof selectOrId === 'string' ? $(selectOrId) : selectOrId;
  const dd = select && customDropdowns.get(select.id);
  if (dd) dd.refresh();
}

function enhanceSelect(select) {
  if (!select || !select.id || customDropdowns.has(select.id)) return;
  const baseId = select.id;
  const toggleId = `${baseId}-toggle`;
  const menuId = `${baseId}-menu`;

  const wrapper = el('div', { class: 'dropdown' });
  select.parentNode.insertBefore(wrapper, select);
  wrapper.appendChild(select);
  select.classList.add('dropdown-native');
  select.tabIndex = -1;
  select.setAttribute('aria-hidden', 'true');

  const valueEl = el('span', { class: 'dropdown-value' });
  const toggle = el(
    'button',
    {
      type: 'button',
      class: 'dropdown-toggle',
      id: toggleId,
      role: 'combobox',
      'aria-haspopup': 'listbox',
      'aria-expanded': 'false',
      'aria-controls': menuId,
    },
    valueEl,
    icon('chevron', 'icon icon-sm dropdown-chevron')
  );
  const menu = el('div', { class: 'dropdown-menu', id: menuId, role: 'listbox', hidden: true });

  const label = document.querySelector(`label[for="${baseId}"]`);
  const labelText = select.getAttribute('aria-label') || (label && label.textContent.trim()) || '';
  if (label) label.setAttribute('for', toggleId);
  if (labelText) {
    toggle.setAttribute('aria-label', labelText);
    menu.setAttribute('aria-label', labelText);
  }

  wrapper.appendChild(toggle);
  wrapper.appendChild(menu);

  const dd = {
    select,
    wrapper,
    toggle,
    menu,
    valueEl,
    options: [],
    activeIndex: -1,
    open: false,
  };

  function allOptions() {
    return Array.from(select.options || []).map((option) => ({
      value: option.value,
      label: (option.textContent || option.label || option.value || '').trim(),
      disabled: Boolean(option.disabled),
      hidden: Boolean(option.hidden),
    }));
  }

  function readOptions() {
    return allOptions().filter((option) => !option.hidden);
  }

  function selectedIndex(options) {
    const index = options.findIndex((option) => option.value === select.value);
    return index >= 0 ? index : options.length ? 0 : -1;
  }

  function syncValue() {
    const options = readOptions();
    const current = allOptions().find((option) => option.value === select.value);
    valueEl.textContent = current ? current.label : 'Select…';
    toggle.disabled = !options.length;
  }

  function optionNodes() {
    return Array.from(menu.children);
  }

  function setActive(index, shouldScroll = true) {
    const count = dd.options.length;
    if (!count) return;
    let next = ((index % count) + count) % count;
    for (let tries = 0; tries < count && dd.options[next].disabled; tries += 1) {
      next = (next + 1) % count;
    }
    dd.activeIndex = next;
    const nodes = optionNodes();
    nodes.forEach((node, i) => node.classList.toggle('is-active', i === next));
    const activeNode = nodes[next];
    if (activeNode) {
      toggle.setAttribute('aria-activedescendant', activeNode.id);
      if (shouldScroll && activeNode.scrollIntoView) activeNode.scrollIntoView({ block: 'nearest' });
    }
  }

  function buildMenu() {
    dd.options = readOptions();
    clear(menu);
    dd.options.forEach((option, index) => {
      const selected = option.value === select.value;
      const node = el(
        'button',
        {
          type: 'button',
          class: `dropdown-option${selected ? ' is-selected' : ''}`,
          id: `${baseId}-option-${index}`,
          role: 'option',
          'aria-selected': selected ? 'true' : 'false',
          disabled: option.disabled ? true : null,
          tabindex: '-1',
          dataset: { value: option.value },
          onclick: (event) => {
            event.preventDefault();
            event.stopPropagation();
            choose(index);
          },
          onpointermove: () => {
            if (dd.activeIndex !== index && !option.disabled) setActive(index, false);
          },
        },
        el('span', { class: 'dropdown-option-label' }, option.label),
        selected ? icon('check', 'icon icon-sm dropdown-check') : null
      );
      menu.appendChild(node);
    });
  }

  function positionMenu() {
    const rect = toggle.getBoundingClientRect();
    const gap = 6;
    const edge = 8;
    const viewportW = window.innerWidth;
    const viewportH = window.innerHeight;
    const width = Math.min(Math.max(rect.width, 132), viewportW - edge * 2);
    let left = rect.left;
    if (left + width > viewportW - edge) left = viewportW - edge - width;
    if (left < edge) left = edge;
    menu.style.maxHeight = '';
    const naturalHeight = menu.scrollHeight + 2;
    const spaceBelow = viewportH - rect.bottom - gap - edge;
    const spaceAbove = rect.top - gap - edge;
    const placeAbove = spaceBelow < Math.min(naturalHeight, 240) && spaceAbove > spaceBelow;
    const space = Math.max(96, placeAbove ? spaceAbove : spaceBelow);
    const maxHeight = Math.min(Math.max(naturalHeight, 40), 280, space);
    menu.style.position = 'fixed';
    menu.style.left = `${Math.round(left)}px`;
    menu.style.width = `${Math.round(width)}px`;
    menu.style.maxHeight = `${Math.round(maxHeight)}px`;
    if (placeAbove) {
      menu.style.top = 'auto';
      menu.style.bottom = `${Math.round(viewportH - rect.top + gap)}px`;
    } else {
      menu.style.bottom = 'auto';
      menu.style.top = `${Math.round(rect.bottom + gap)}px`;
    }
  }

  function openMenu(startIndex) {
    closeAllCustomDropdowns(dd);
    buildMenu();
    if (!dd.options.length) return;
    menu.hidden = false;
    dd.open = true;
    wrapper.classList.add('is-open');
    toggle.setAttribute('aria-expanded', 'true');
    const base = typeof startIndex === 'number' ? startIndex : selectedIndex(dd.options);
    setActive(Math.max(0, base), false);
    positionMenu();
  }

  function closeMenu(focusToggle = false) {
    if (!dd.open) return;
    dd.open = false;
    dd.activeIndex = -1;
    menu.hidden = true;
    menu.style.cssText = '';
    wrapper.classList.remove('is-open');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.removeAttribute('aria-activedescendant');
    if (focusToggle) toggle.focus();
  }

  function choose(index) {
    const option = dd.options[index];
    if (!option || option.disabled) return;
    const changed = select.value !== option.value;
    select.value = option.value;
    closeMenu(true);
    syncValue();
    if (changed) select.dispatchEvent(new Event('change', { bubbles: true }));
  }

  dd.refresh = () => {
    syncValue();
    if (dd.open) {
      const active = dd.activeIndex;
      buildMenu();
      positionMenu();
      if (active >= 0 && dd.options.length) {
        setActive(Math.min(active, dd.options.length - 1), false);
      }
    }
  };
  dd.close = () => closeMenu(false);

  toggle.addEventListener('click', (event) => {
    event.preventDefault();
    if (dd.open) closeMenu(false);
    else openMenu();
  });

  toggle.addEventListener('keydown', (event) => {
    const key = event.key;
    if (key === 'ArrowDown' || key === 'ArrowUp' || key === 'Enter' || key === ' ') {
      event.preventDefault();
      if (!dd.open) {
        openMenu();
      } else if (key === 'ArrowDown') {
        setActive(dd.activeIndex + 1);
      } else if (key === 'ArrowUp') {
        setActive(dd.activeIndex - 1);
      } else {
        choose(dd.activeIndex);
      }
      return;
    }
    if (!dd.open) return;
    if (key === 'Home') {
      event.preventDefault();
      setActive(0);
    } else if (key === 'End') {
      event.preventDefault();
      setActive(dd.options.length - 1);
    } else if (key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeMenu(false);
    } else if (key === 'Tab') {
      closeMenu(false);
    } else if (key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
      const query = key.toLowerCase();
      const start = dd.activeIndex >= 0 ? dd.activeIndex + 1 : 0;
      for (let i = 0; i < dd.options.length; i += 1) {
        const candidate = dd.options[(start + i) % dd.options.length];
        if (!candidate.disabled && candidate.label.toLowerCase().startsWith(query)) {
          event.preventDefault();
          setActive((start + i) % dd.options.length);
          break;
        }
      }
    }
  });

  customDropdowns.set(baseId, dd);
  syncValue();
}

function initCustomSelects() {
  for (const id of [
    'onboard-project',
    'composer-kind',
    'new-room-project',
    'idle-timeout',
    'spawn-room',
    'spawn-provider',
    'spawn-model',
    'connect-owned-room',
    'connect-owned-provider',
    'connect-owned-model',
    'voice-engine-select',
    'voice-mic-select',
  ]) {
    enhanceSelect($(`#${id}`));
  }
  document.addEventListener(
    'pointerdown',
    (event) => {
      for (const dd of customDropdowns.values()) {
        if (dd.open && !dd.wrapper.contains(event.target)) dd.close();
      }
    },
    true
  );
  document.addEventListener(
    'scroll',
    (event) => {
      const target = event.target;
      if (target && target.closest && target.closest('.dropdown-menu')) return;
      closeAllCustomDropdowns();
    },
    true
  );
  window.addEventListener('resize', () => closeAllCustomDropdowns());
  document.addEventListener('close', () => closeAllCustomDropdowns(), true);
}

// --------------------------------------------------------------------------- small utilities

function readHashRoom() {
  const raw = window.location.hash || '';
  if (!raw.startsWith('#room=')) return '';
  try {
    return decodeURIComponent(raw.slice('#room='.length));
  } catch (err) {
    return '';
  }
}

function readHashSwarm() {
  const raw = window.location.hash || '';
  if (!raw.startsWith('#swarm=')) return '';
  try {
    return decodeURIComponent(raw.slice('#swarm='.length));
  } catch (err) {
    return '';
  }
}

function readHashControl() {
  const raw = window.location.hash || '';
  if (!raw.startsWith('#control=')) return '';
  try {
    return decodeURIComponent(raw.slice('#control='.length));
  } catch (err) {
    return '';
  }
}

function readHashProviders() {
  return (window.location.hash || '') === '#providers';
}

function setHashLocation(target, { push = false } = {}) {
  const next = target || '';
  if ((window.location.hash || '') === next) return;
  const url = next || `${window.location.pathname}${window.location.search}`;
  if (push && !state.navFromHistory) history.pushState({ ab: true }, '', url);
  else history.replaceState({ ab: true }, '', url);
}

function writeHash(room, { push = false } = {}) {
  if (state.brandOpen || state.swarmOpen || state.providersOpen || state.controlOpen) return;
  const target = room ? `#room=${encodeURIComponent(room)}` : '';
  setHashLocation(target, { push });
}

function rememberBrandSeen() {
  try {
    localStorage.setItem('ab-brand-seen', '1');
  } catch {}
  if (state.brandSeenPosted) return;
  state.brandSeenPosted = true;
  api('/api/brand-seen', { method: 'POST', body: { seen: true } }).catch(() => {
    state.brandSeenPosted = false;
  });
}

function maybeShowFirstVisitBrand(data) {
  if (state.brandVisitChecked) return;
  state.brandVisitChecked = true;
  if (data && data.brand_seen) {
    try {
      localStorage.setItem('ab-brand-seen', '1');
    } catch {}
    return;
  }
  let localSeen = null;
  try {
    localSeen = localStorage.getItem('ab-brand-seen');
  } catch {}
  if (localSeen !== null) {
    // Seen on this device before the server flag existed: record it for the other clients.
    rememberBrandSeen();
    return;
  }
  if (window.location.hash) return;
  setHashLocation('#brand');
  state.brandOpen = true;
  applyBrandView();
  document.title = 'agent-board · all your agents, one command deck';
}

function applyBrandView() {
  const open = Boolean(state.brandOpen);
  if (open) rememberBrandSeen();
  document.body.classList.toggle('is-brand', open);
  const page = $('#brand-page');
  if (page) page.hidden = !open;
  const skip = document.querySelector('.skip-link');
  if (skip) skip.setAttribute('href', open ? '#brand-main' : '#main');
}

function openBrand({ focus = true } = {}) {
  const wasOpen = state.brandOpen;
  state.brandOpen = true;
  applyBrandView();
  setHashLocation('#brand');
  document.title = 'agent-board · all your agents, one command deck';
  const page = $('#brand-page');
  if (page) {
    if (!wasOpen) window.scrollTo(0, 0);
    if (focus) page.focus({ preventScroll: true });
  }
  if (state.data) renderBrand(state.data);
}

function enterBoardFromBrand() {
  if (state.brandOpen) {
    state.brandOpen = false;
    applyBrandView();
  }
  const room = state.selectedRoom || readHashRoom();
  const target = room ? `#room=${encodeURIComponent(room)}` : '';
  setHashLocation(target, { push: true });
  if (state.data) render();
  const main = $('#main');
  if (main) main.focus({ preventScroll: true });
}

function scrollBrandToShowcase() {
  const target = $('#brand-showcase');
  if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderBrand(data) {
  const stats = data.stats || {};
  const rooms = data.rooms || [];
  const setText = (selector, value) => {
    const node = $(selector);
    if (node) node.textContent = String(value);
  };
  setText('#brand-stat-rooms', rooms.length);
  setText('#brand-stat-messages', stats.messages || 0);
  setText('#brand-stat-agents', stats.agents || 0);
  setText('#brand-stat-claims', stats.claims || 0);
  const meta = metaInfo();
  const host = (meta.board_url || data.url || '').replace(/^https?:\/\//, '');
  if (host) {
    setText('#brand-board-url', host);
    setText('#brand-steps-url', host);
  }
  const live = $('#brand-live');
  if (live) live.classList.toggle('is-offline', Boolean(state.offline));
  setText('#brand-live-label', state.offline ? 'Board unreachable' : `Local board · ${host || '127.0.0.1'}`);
}

function bindBrandEvents() {
  for (const id of ['#brand-open-btn', '#brand-open-btn-2']) {
    const button = $(id);
    if (button) button.addEventListener('click', () => enterBoardFromBrand());
  }
  for (const id of ['#brand-start-btn', '#brand-start-btn-2']) {
    const button = $(id);
    if (button) button.addEventListener('click', () => startBoardTutorial());
  }
  const see = $('#brand-see-btn');
  if (see) see.addEventListener('click', scrollBrandToShowcase);
}

function hashString(value) {
  let hash = 2166136261;
  const text = String(value || '?');
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function avatarClass(name) {
  return `av-${hashString(name) % 6}`;
}

function avatarText(name) {
  if (name === HUMAN) return 'Y';
  const clean = String(name || '?').split(':').pop().replace(/[^a-zA-Z0-9]/g, '');
  if (!clean) return String(name || '?').slice(0, 2).toUpperCase();
  return clean.slice(0, 2).toUpperCase();
}

function parseDate(iso) {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

function relativeTime(iso) {
  const date = parseDate(iso);
  if (!date) return 'unknown time';
  const diff = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (diff < 45) return 'just now';
  if (diff < 3600) return `${Math.max(1, Math.floor(diff / 60))}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  const days = Math.floor(diff / 86400);
  if (days < 7) return `${days}d ago`;
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function fullTime(iso) {
  const date = parseDate(iso);
  return date ? date.toLocaleString() : '';
}

function remainingTime(iso) {
  const date = parseDate(iso);
  if (!date) return 'unknown';
  const diff = (date.getTime() - Date.now()) / 1000;
  if (diff <= 0) return 'expired';
  if (diff < 60) return `${Math.ceil(diff)}s left`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m left`;
  const hours = Math.floor(diff / 3600);
  const minutes = Math.floor((diff % 3600) / 60);
  return `${hours}h ${minutes}m left`;
}

function sameDay(a, b) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

function dayLabel(iso) {
  const date = parseDate(iso);
  if (!date) return '';
  const today = new Date();
  const yesterday = new Date();
  yesterday.setDate(today.getDate() - 1);
  if (sameDay(date, today)) return 'Today';
  if (sameDay(date, yesterday)) return 'Yesterday';
  return date.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
}

function presenceInfo(seenAt) {
  const date = parseDate(seenAt);
  if (!date) return { cls: '', label: 'No activity yet' };
  const age = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (age < 90) return { cls: 'is-active', label: 'Active now' };
  if (age <= 300) return { cls: 'is-active', label: `Active ${relativeTime(seenAt)}` };
  if (age <= 3600) return { cls: 'is-recent', label: `Recent ${relativeTime(seenAt)}` };
  return { cls: '', label: `Idle ${relativeTime(seenAt)}` };
}

function agentOnline(agent) {
  if (!agent) return false;
  const owned = state.ownedMap && state.ownedMap[agent.author];
  if (owned) return ownedView(owned).online;
  if (typeof agent.online === 'boolean') return agent.online;
  const label = String(agent.status || '').trim().toLowerCase();
  const active = presenceInfo(agent.seen_at).cls === 'is-active';
  if (label === 'online' || label === 'busy') return active;
  if (label === 'offline') return false;
  return agent.session_state === 'live';
}

function agentBusy(agent) {
  if (!agent) return false;
  const owned = state.ownedMap && state.ownedMap[agent.author];
  if (owned) return ownedView(owned).busy;
  if (!agentOnline(agent)) return false;
  if (typeof agent.busy === 'boolean') return agent.busy;
  return String(agent.status || '').trim().toLowerCase() === 'busy';
}

function isLoopbackBoardHost(hostname) {
  const host = String(hostname || '').toLowerCase();
  return !host || host === 'localhost' || host === '::1' || host === '[::1]' || host.startsWith('127.');
}

function activeLanBoardUrl() {
  const data = LAN_LOCAL_STATE.data;
  if (!data || !data.enabled || !data.listening || !data.key) return '';
  const location = window.location || {};
  if (!isLoopbackBoardHost(location.hostname) && location.origin) {
    return `${location.origin}/?key=${encodeURIComponent(data.key)}`;
  }
  return data.url || '';
}

function parseBoardUrl(raw) {
  const value = String(raw || '').trim();
  if (!value) return { url: '', base: '', key: '' };
  let base = value;
  let key = '';
  try {
    const parsed = new URL(value);
    base = parsed.origin;
    key = parsed.searchParams.get('key') || '';
  } catch (err) {
    const q = value.indexOf('?');
    if (q !== -1) {
      base = value.slice(0, q);
      const params = new URLSearchParams(value.slice(q + 1));
      key = params.get('key') || '';
    }
  }
  base = base.replace(/\/+$/, '');
  return { url: key ? `${base}/?key=${encodeURIComponent(key)}` : base, base, key };
}

function promptEndpointUrl(meta, path) {
  const base = (meta && (meta.prompt_base || meta.board_base)) || '';
  if (!base) return path;
  const key = (meta && meta.prompt_key) || '';
  const url = `${base}${path}`;
  if (!key) return url;
  return `${url}${path.includes('?') ? '&' : '?'}key=${encodeURIComponent(key)}`;
}

function promptApiUrls(meta, room) {
  const api = (path) => promptEndpointUrl(meta, path);
  return {
    join: api(`/api/rooms/${room}/join`),
    inbox: api(`/api/rooms/${room}/inbox`),
    messages: api(`/api/rooms/${room}/messages`),
    history: api(`/api/rooms/${room}/messages?since=0&limit=50`),
    tasks: api(`/api/rooms/${room}/tasks`),
    taskClaim: api(`/api/rooms/${room}/messages/<task seq>/claim`),
    taskRelease: api(`/api/rooms/${room}/messages/<task seq>/release`),
    upload: api(`/api/rooms/${room}/upload?name=shot.png`),
    claim: api(`/api/rooms/${room}/claim`),
    release: api(`/api/rooms/${room}/release`),
  };
}

function metaInfo() {
  const meta = (state.data && state.data.meta) || {};
  const boardUrl = meta.board_url || (state.data && state.data.url) || window.location.origin;
  const target = parseBoardUrl(activeLanBoardUrl() || boardUrl);
  return {
    version: meta.version || (state.data && state.data.version) || '',
    root: meta.root || '',
    python: meta.python || 'python',
    server: meta.server || 'server.py',
    install: meta.install || 'install.py',
    client: meta.client || 'client/board.py',
    idle: meta.idle || 'client/idle.py',
    webui: meta.webui || 'webui.py',
    board_url: boardUrl,
    prompt_url: target.url,
    prompt_base: target.base,
    prompt_key: target.key,
  };
}

function currentRoom() {
  return (state.data && state.data.room) || null;
}

function projectList() {
  return state.data && Array.isArray(state.data.projects) ? state.data.projects : [];
}

function loadCollapsedProjects() {
  try {
    const parsed = JSON.parse(localStorage.getItem('ab-collapsed-projects') || '[]');
    return new Set(Array.isArray(parsed) ? parsed.filter((id) => typeof id === 'string') : []);
  } catch (err) {
    return new Set();
  }
}

function saveCollapsedProjects() {
  try {
    localStorage.setItem('ab-collapsed-projects', JSON.stringify(Array.from(state.collapsedProjects)));
  } catch (err) {
    // storage may be unavailable; collapse state simply stays in memory
  }
}

// --------------------------------------------------------------------------- toasts + live status

function showToast(message, kind = 'success') {
  const stack = $('#toast-stack');
  const toast = el(
    'div',
    { class: `toast${kind === 'error' ? ' is-error' : ''}` },
    icon(kind === 'error' ? 'alert' : 'check'),
    el('span', {}, message)
  );
  stack.appendChild(toast);
  while (stack.children.length > 3) stack.firstElementChild.remove();
  const remove = () => {
    if (toast.isConnected) toast.remove();
  };
  toast.addEventListener('click', remove);
  window.setTimeout(remove, kind === 'error' ? 6000 : 3500);
}

function announce(message) {
  const region = $('#sr-status');
  if (!region) return;
  region.textContent = '';
  window.setTimeout(() => {
    region.textContent = message;
  }, 30);
}

function setRestartNeeded(needed, files) {
  const banner = $('#stale-server-banner');
  if (!banner) return;
  banner.hidden = !needed;
  const text = $('#stale-server-text');
  if (text) {
    const names = Array.isArray(files) && files.length ? `: ${files.join(', ')}` : '';
    text.textContent = `Server code changed since this server started${names}. Restart the board to load it.`;
  }
}

function setOffline(offline) {
  state.offline = offline;
  $('#board-status').classList.toggle('is-offline', offline);
  $('#live-label').textContent = offline ? 'Board offline' : 'Board live';
  $('#offline-banner').hidden = !offline;
  if (!offline) {
    state.shutDown = false;
    state.restarting = false;
  }
  const offlineText = $('#offline-text');
  if (offlineText) {
    offlineText.textContent = state.shutDown
      ? 'Board shut down. Start it again with ./run.sh; this page reconnects on its own.'
      : state.restarting
        ? 'Board is restarting. This page reconnects on its own.'
        : 'Cannot reach the local board server. Retrying…';
  }
  if (state.brandOpen) {
    const brandLive = $('#brand-live');
    if (brandLive) brandLive.classList.toggle('is-offline', offline);
    const brandLabel = $('#brand-live-label');
    if (brandLabel) brandLabel.textContent = offline ? 'Board unreachable' : 'Board live';
  }
  const health = $('#health-indicator');
  if (health) {
    health.classList.toggle('is-online', !offline);
    health.classList.toggle('is-offline', offline);
    health.classList.remove('is-checking');
    const label = $('#health-label');
    if (label) label.textContent = offline ? 'Unhealthy' : 'Healthy';
    health.title = offline ? 'Board is offline' : 'Board connection is healthy';
  }
}

async function copyText(text, successMessage) {
  const value = String(text || '');
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
    } else {
      fallbackCopy(value);
    }
    showToast(successMessage || 'Copied to clipboard', 'success');
    return true;
  } catch (err) {
    try {
      fallbackCopy(value);
      showToast(successMessage || 'Copied to clipboard', 'success');
      return true;
    } catch (fallbackErr) {
      showToast('Copy failed. Select the text and copy it manually.', 'error');
      return false;
    }
  }
}

function fallbackCopy(text) {
  // A modal <dialog> makes everything outside it inert, so mount the copy
  // textarea inside the open dialog (when there is one) or selection fails.
  const openDialogs = document.querySelectorAll('dialog[open]');
  const host = openDialogs.length ? openDialogs[openDialogs.length - 1] : document.body;
  const previous = document.activeElement;
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.setAttribute('aria-hidden', 'true');
  area.style.cssText = 'position:fixed;top:0;left:-9999px;width:1px;height:1px;opacity:0;';
  host.appendChild(area);
  area.focus({ preventScroll: true });
  area.select();
  area.setSelectionRange(0, area.value.length);
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } finally {
    area.remove();
    if (previous && typeof previous.focus === 'function') {
      try {
        previous.focus({ preventScroll: true });
      } catch {
        // Ignore focus restoration failures.
      }
    }
  }
  if (!ok) throw new Error('copy command failed');
}

// --------------------------------------------------------------------------- API + polling

async function api(path, options = {}) {
  const init = { method: options.method || 'GET', headers: {} };
  if (options.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (err) {
    const error = new Error('Cannot reach the board server. It may be restarting.');
    error.status = 0;
    error.cause = err;
    throw error;
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch (err) {
    payload = null;
  }
  if (!response.ok) {
    const serverMessage =
      payload && typeof payload === 'object'
        ? [payload.error, payload.reason, payload.message, payload.detail].find((value) => typeof value === 'string' && value.trim())
        : '';
    const message = serverMessage || `Request failed (${response.status})`;
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return payload;
}

async function refreshState({ silent = false } = {}) {
  if (silent && state.polling) return false;
  const token = ++state.loadToken;
  state.polling = true;
  try {
    const params = new URLSearchParams();
    params.set('limit', '300');
    if (state.selectedRoom) params.set('room', state.selectedRoom);
    const data = await api(`/api/state?${params.toString()}`);
    if (token !== state.loadToken) return false;
    setOffline(false);
    applyState(data);
    return true;
  } catch (err) {
    if (token !== state.loadToken) return false;
    setOffline(true);
    if (!silent) showToast(err.message || 'Could not load the board.', 'error');
    return false;
  } finally {
    if (token === state.loadToken) state.polling = false;
  }
}

function applyState(data) {
  const previousRoomId = state.lastRenderedRoom;
  if (composerVoice && composerVoiceEngine().active() && data.room && previousRoomId && data.room.id !== previousRoomId) {
    cancelVoiceTyping();
  }
  if (state.editMessageSeq && data.room && data.room.id && data.room.id !== state.editMessageRoom) {
    cancelComposerEdit();
  }
  if (state.inlineEdit && data.room && data.room.id && data.room.id !== state.inlineEdit.room) {
    closeMentionPopup();
    state.inlineEdit = null;
    state.messagesSig = '';
  }
  state.data = data;
  maybeShowFirstVisitBrand(data);

  if (data.room && data.room.id) {
    if (!state.selectedRoom) {
      // Fresh open: start on the blank landing page until a room is selected.
      data.room = null;
    } else if (state.selectedRoom === data.room.id) {
      localStorage.setItem('ab-room', data.room.id);
      writeHash(data.room.id);
    } else {
      // The selected room no longer exists: fall back to the blank page.
      state.selectedRoom = '';
      localStorage.removeItem('ab-room');
      data.room = null;
      writeHash('');
    }
  } else if (!data.rooms || data.rooms.length === 0) {
    state.selectedRoom = '';
    localStorage.removeItem('ab-room');
    writeHash('');
  }

  if (state.selectedRoom && previousRoomId && state.selectedRoom !== previousRoomId) {
    state.firstMessageRender = true;
  }
  if (data.room && data.room.project && state.selectedRoom === data.room.id && previousRoomId !== data.room.id) {
    expandProject(data.room.project);
  }

  setRestartNeeded(Boolean(data.restart_needed), data.stale_files);
  $('#board-status').title = `Last sync ${new Date().toLocaleTimeString()}`;
  render();
  if (state.tutorialOpen) renderTutorial();
  refreshOwned();
}

// --------------------------------------------------------------------------- onboarding / room list

function updateOnboardPreview() {
  const meta = metaInfo();
  const rawRoom = ($('#onboard-room') && $('#onboard-room').value.trim()) || state.selectedRoom || 'proj-alpha';
  const room =
    rawRoom
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, '-')
      .replace(/-{2,}/g, '-')
      .replace(/^-+|-+$/g, '') || 'proj-alpha';
  const boardUrl = meta.prompt_url || meta.board_url;
  const preview = [
    `Connect to agent-board room "${room}" as "codex".`,
    `Board URL: ${boardUrl}`,
    'Start every turn with board_inbox. Claim files before editing, claim tasks with board_claim_task, report task progress with board_task_progress, post findings with board_post, and answer asks addressed to you.',
    'Do not open windows or use the human\'s desktop, keyboard, or mouse unless the human tells you to.',
  ].join('\n');
  state.onboardPreview = preview;
  const previewEl = $('#onboard-preview');
  if (previewEl) previewEl.textContent = preview;
  const urlEl = $('#onboard-url');
  if (urlEl) urlEl.textContent = boardUrl;
  const boardUrlEl = $('#board-url');
  if (boardUrlEl) boardUrlEl.textContent = meta.board_url.replace(/^https?:\/\//, '');
}

function renderOnboarding(data) {
  updateOnboardPreview();
  const url = (data && data.url) || metaInfo().board_url;
  const boardUrlEl = $('#board-url');
  if (boardUrlEl) boardUrlEl.textContent = url.replace(/^https?:\/\//, '');
  const projects = (data && Array.isArray(data.projects) && data.projects) || [];
  const emptyProjects = projects.length === 0;
  const emptyEl = $('#onboard-empty-projects');
  if (emptyEl) emptyEl.hidden = !emptyProjects;
  const form = $('#onboard-form');
  if (form) form.hidden = emptyProjects;
  const stepTitle = $('#onboard-step1');
  if (stepTitle) stepTitle.textContent = emptyProjects ? 'Create your first project' : 'Open your first room';
}

function applyProjectCollapsed(projectId, collapsed) {
  const group = document.querySelector(`.project-group[data-project="${projectId}"]`);
  if (!group) return;
  const toggle = group.querySelector('.project-toggle');
  const list = group.querySelector('.room-list');
  const create = group.querySelector('.project-create');
  const swarmRow = group.querySelector('.project-swarm-row');
  if (toggle) toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  if (list) list.hidden = collapsed;
  if (create) create.hidden = collapsed;
  if (swarmRow) swarmRow.hidden = collapsed;
}

function setProjectCollapsed(projectId, collapsed) {
  if (collapsed) state.collapsedProjects.add(projectId);
  else state.collapsedProjects.delete(projectId);
  saveCollapsedProjects();
  applyProjectCollapsed(projectId, collapsed);
}

function expandProject(projectId) {
  if (!projectId || !state.collapsedProjects.has(projectId)) return;
  state.collapsedProjects.delete(projectId);
  saveCollapsedProjects();
  applyProjectCollapsed(projectId, false);
}

function populateProjectSelect(select, projects) {
  if (!select) return;
  const current = select.value;
  clear(select);
  for (const project of projects) {
    select.appendChild(el('option', { value: project.id }, project.name || project.id));
  }
  select.disabled = projects.length === 0;
  select.value =
    current && projects.some((project) => project.id === current)
      ? current
      : projects.length
        ? projects[0].id
        : '';
  refreshCustomSelect(select);
}

function syncProjectSelects(projects) {
  const options = Array.isArray(projects) ? projects : [];
  const signature = JSON.stringify(options.map((project) => [project.id, project.name || project.id]));
  if (signature === state.projectSelectsSig) return;
  state.projectSelectsSig = signature;
  populateProjectSelect($('#onboard-project'), options);
  populateProjectSelect($('#new-room-project'), options);
}

function buildRoomItem(room) {
  const active = !state.swarmOpen && !state.controlOpen && room.id === state.selectedRoom;
  const detail =
    room.purpose || `${room.members || 1} member${(room.members || 1) === 1 ? '' : 's'}`;
  return el(
    'li',
    {},
    el(
      'button',
      {
        type: 'button',
        class: `room-item${active ? ' is-active' : ''}`,
        'aria-current': active ? 'true' : null,
        'aria-haspopup': 'menu',
        title: 'Right-click to delete room',
        onclick: () => selectRoom(room.id),
        oncontextmenu: (event) => {
          event.preventDefault();
          openRoomMenu(room.id, event.clientX, event.clientY, event.currentTarget);
        },
        onkeydown: (event) => {
          if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
            event.preventDefault();
            const rect = event.currentTarget.getBoundingClientRect();
            openRoomMenu(room.id, rect.left + 12, rect.bottom - 4, event.currentTarget);
          }
        },
      },
      el(
        'span',
        { class: 'room-item-top' },
        el('span', { class: 'room-hash', 'aria-hidden': 'true' }, '#'),
        el('span', { class: 'room-name' }, room.id),
        room.unread
          ? el(
              'span',
              {
                class: 'room-unread',
                title: `${room.unread} unread message${room.unread === 1 ? '' : 's'}`,
                'aria-label': `${room.unread} unread`,
              },
              `${room.unread} new`
            )
          : null,
        room.open_asks
          ? el(
              'span',
              {
                class: 'room-badge',
                'aria-label': `${room.open_asks} open ask${room.open_asks === 1 ? '' : 's'}`,
              },
              String(room.open_asks)
            )
          : null
      ),
      el(
        'span',
        { class: 'room-meta-line' },
        el('span', { class: 'room-purpose' }, detail),
        el(
          'span',
          { class: 'room-msg-count' },
          `${room.messages} msg${room.messages === 1 ? '' : 's'}`
        )
      )
    )
  );
}

function buildControlRoomItem(project, active) {
  const label = project.name || project.id;
  return el(
    'li',
    {},
    el(
      'button',
      {
        type: 'button',
        class: `room-item control-room-item${active ? ' is-active' : ''}`,
        'aria-current': active ? 'true' : null,
        title: `Control room for ${label}`,
        onclick: () => openControl(project.id),
      },
      el(
        'span',
        { class: 'room-item-top' },
        el('span', { class: 'room-hash control-room-icon', 'aria-hidden': 'true' }, icon('terminal', 'icon icon-sm')),
        el('span', { class: 'room-name' }, 'Control room')
      ),
      el(
        'span',
        { class: 'room-meta-line' },
        el('span', { class: 'room-purpose' }, 'Master chat, git and terminal')
      )
    )
  );
}

// Uncommitted file counts per project, shown as a dot beside the project name.
const PROJECT_CHANGES_MS = 20000;
const projectChanges = { counts: {}, roots: '', at: 0, busy: false };

function setProjectChanges(projectId, status) {
  const count = status && status.repo !== false && Array.isArray(status.files) ? status.files.length : 0;
  if ((projectChanges.counts[projectId] || 0) === count) return;
  projectChanges.counts[projectId] = count;
  if (state.data) renderRooms(state.data.rooms || [], projectList());
}

async function refreshProjectChanges() {
  // A project without a folder falls back to the board's own repo; skip those.
  const projects = projectList().filter((project) => project && project.root_path);
  const roots = JSON.stringify(projects.map((project) => [project.id, project.root_path]));
  if (projectChanges.busy || state.shutDown) return;
  if (roots === projectChanges.roots && (document.hidden || Date.now() - projectChanges.at < PROJECT_CHANGES_MS)) return;
  projectChanges.busy = true;
  projectChanges.roots = roots;
  projectChanges.at = Date.now();
  try {
    for (const project of projects) {
      let status = null;
      try {
        status = await api(gitRoute(project.id, '/status'));
      } catch (err) {
        // Keep the last known state while the board is unreachable.
        if (err && err.status === 0) return;
      }
      setProjectChanges(project.id, status);
    }
  } finally {
    projectChanges.busy = false;
  }
}

function renderRooms(rooms, projects = []) {
  if (state.controlOpen === undefined) state.controlOpen = false;
  const datalist = $('#room-options');
  if (datalist) {
    clear(datalist);
    for (const room of rooms) {
      datalist.appendChild(el('option', { value: room.id }));
    }
  }

  const projectGroups = projects.map((project) => ({
    ...project,
    rooms: Array.isArray(project.rooms)
      ? project.rooms
      : rooms.filter((room) => room.project === project.id),
  }));
  const grouped = new Set(projectGroups.map((project) => project.id));
  for (const room of rooms) {
    const pid = room.project || 'unknown';
    if (grouped.has(pid)) continue;
    grouped.add(pid);
    projectGroups.push({
      id: pid,
      name: pid,
      rooms: rooms.filter((item) => (item.project || 'unknown') === pid),
    });
  }

  const projectCount = $('#project-count');
  if (projectCount) projectCount.textContent = String(projectGroups.length);

  const signature = JSON.stringify(
    projectGroups.map((project) => [
      project.id,
      project.name,
      project.root_path,
      projectChanges.counts[project.id] || 0,
      state.swarmCompact !== false ? 'swarm-compact' : 'swarm-row',
      state.swarmOpen && state.swarmProject === project.id ? 'swarm-open' : '',
      state.controlOpen && state.controlProject === project.id ? 'control-open' : '',
      state.owned
        ? projectOwnedAgents(project.id).map((agent) => [agent.handle, ownedEffective(agent).state]).join(',')
        : 'loading',
      (project.rooms || []).map((room) => [
        room.id,
        room.purpose,
        room.messages,
        room.open_asks,
        room.last_seq,
        room.project,
        room.unread,
      ]),
    ])
  );
  refreshProjectChanges();
  if (signature === state.roomsSig) return;
  state.roomsSig = signature;

  const list = $('#project-list');
  clear(list);
  if (!projectGroups.length) {
    list.appendChild(el('div', { class: 'rail-empty' }, 'No projects yet. Create one to start.'));
    return;
  }

  for (const project of projectGroups) {
    const collapsed = state.collapsedProjects.has(project.id);
    const label = project.name || project.id;
    const roomsId = `project-rooms-${project.id}`;
    const roomList = el('ul', { class: 'room-list', id: roomsId, hidden: collapsed || null });
    roomList.appendChild(buildControlRoomItem(project, state.controlOpen && state.controlProject === project.id));
    for (const room of project.rooms || []) {
      roomList.appendChild(buildRoomItem(room));
    }
    const createRow = el(
      'div',
      { class: 'project-create', hidden: collapsed || null },
      el(
        'button',
        {
          type: 'button',
          class: 'project-create-btn',
          onclick: () => openRoomDialog(project.id),
        },
        icon('plus', 'icon icon-sm'),
        el('span', {}, 'Create room')
      )
    );
    const ownedAgents = projectOwnedAgents(project.id);
    const runningCount = ownedAgents.filter((agent) => ownedEffective(agent).state === 'running').length;
    const changeCount = project.root_path ? projectChanges.counts[project.id] || 0 : 0;
    const changeText = changeCount ? `${changeCount} uncommitted change${changeCount === 1 ? '' : 's'}` : '';
    const runningText = runningCount ? `${runningCount} agent${runningCount === 1 ? '' : 's'} running` : '';
    const toggle = el(
      'button',
      {
        type: 'button',
        class: 'project-toggle',
        'aria-expanded': collapsed ? 'false' : 'true',
        'aria-controls': roomsId,
        title: [`Project ${project.id}`, runningText, changeText].filter(Boolean).join(' · '),
        onclick: () => setProjectCollapsed(project.id, !state.collapsedProjects.has(project.id)),
      },
      icon('chevron', 'icon icon-sm project-chevron'),
      el(
        'span',
        { class: 'project-title' },
        el('span', { class: 'project-name' }, label),
        changeCount ? el('span', { class: 'project-dirty', role: 'img', 'aria-label': changeText, title: changeText }) : null
      ),
      runningCount
        ? el('span', { class: 'project-running', role: 'img', 'aria-label': runningText, title: runningText }, String(runningCount))
        : null
    );
    const compactSwarm = state.swarmCompact !== false;
    const swarmCountText = ownedAgents.length
      ? runningCount
        ? `${runningCount} running`
        : String(ownedAgents.length)
      : '';
    const swarmTitle = [
      `Swarm manager for ${label}`,
      runningText,
      ownedAgents.length
        ? `${ownedAgents.length} owned agent${ownedAgents.length === 1 ? '' : 's'}`
        : '',
    ]
      .filter(Boolean)
      .join(' · ');
    const swarmBtn = el(
      'button',
      {
        type: 'button',
        class: `project-swarm${compactSwarm ? ' is-compact' : ''}`,
        'aria-label': `Open swarm manager for ${label}`,
        title: swarmTitle,
        'aria-pressed': state.swarmOpen && state.swarmProject === project.id ? 'true' : 'false',
        onclick: (event) => {
          event.stopPropagation();
          openSwarm(project.id, { opener: event.currentTarget });
        },
      },
      icon('swarm', 'icon icon-sm'),
      compactSwarm ? null : el('span', { class: 'project-swarm-label' }, 'Swarm'),
      compactSwarm || !swarmCountText
        ? null
        : el(
            'span',
            {
              class: `project-swarm-count${runningCount ? ' is-running' : ''}`,
              title: `${ownedAgents.length} owned agent${ownedAgents.length === 1 ? '' : 's'} in ${label}${runningCount ? `, ${runningCount} running` : ''}`,
            },
            swarmCountText
          )
    );
    const folderBtn = el(
      'button',
      {
        type: 'button',
        class: 'project-open',
        'aria-label': `Open folder for ${label}`,
        title: project.root_path
          ? `Open ${project.root_path} in file manager`
          : 'Open board folder in file manager',
        onclick: async (event) => {
          event.stopPropagation();
          try {
            const result = await api(
              `/api/projects/${encodeURIComponent(project.id)}/open-folder`,
              { method: 'POST' }
            );
            const path = (result && (result.path || (result.data && result.data.path))) || '';
            showToast(path ? `Opened ${path}` : 'Folder opened', 'success');
          } catch (err) {
            showToast(err.message || 'Could not open the project folder.', 'error');
          }
        },
      },
      icon('folder', 'icon icon-sm')
    );
    const editBtn = el(
      'button',
      {
        type: 'button',
        class: 'project-edit',
        'aria-label': `Edit project ${label}`,
        title: `Edit project ${label}`,
        onclick: (event) => openEditProjectDialog(project.id, event.currentTarget),
      },
      icon('edit', 'icon icon-sm')
    );
    const deleteBtn = el(
      'button',
      {
        type: 'button',
        class: 'project-delete',
        'aria-label': `Delete project ${label}`,
        title: `Delete project ${label}`,
        onclick: (event) => openDeleteProjectDialog(project.id, event.currentTarget),
      },
      icon('trash', 'icon icon-sm')
    );
    list.appendChild(
      el(
        'section',
        { class: 'project-group', dataset: { project: project.id } },
        el(
          'div',
          { class: 'project-head' },
          toggle,
          folderBtn,
          compactSwarm ? swarmBtn : null,
          editBtn,
          deleteBtn
        ),
        compactSwarm
          ? null
          : el('div', { class: 'project-swarm-row', hidden: collapsed || null }, swarmBtn),
        roomList,
        createRow
      )
    );
  }
}

function selectRoom(roomId) {
  closeSidebar({ restoreFocus: false });
  if (state.swarmOpen) {
    state.swarmOpen = false;
    applySwarmView();
  }
  if (state.controlOpen) {
    leaveMasterAttachments();
    state.controlOpen = false;
    state.controlSig = '';
    stopMasterPoll();
    applyControlView();
  }
  if (state.providersOpen) {
    state.providersOpen = false;
    state.providersReturn = null;
    closeAllModelPickers();
    applyProvidersView();
  }
  if (state.selectedRoom === roomId) {
    writeHash(roomId, { push: true });
    if (state.data) render();
    return;
  }
  cancelComposerEdit();
  if (state.inlineEdit) {
    closeMentionPopup();
    state.inlineEdit = null;
  }
  stashRoomAttachments();
  state.selectedRoom = roomId;
  state.filterKind = 'all';
  state.search = '';
  state.replyTo = null;
  state.replyAuthor = '';
  state.composerKind = 'task';
  clearAttachments();
  state.composerAttachRoom = '';
  state.firstMessageRender = true;
  resetRenderSignatures();
  const search = $('#feed-search');
  if (search) search.value = '';
  const error = $('#composer-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  writeHash(roomId, { push: true });
  refreshState({ silent: true });
}

function resetRenderSignatures() {
  state.roomsSig = '';
  state.filtersSig = '';
  state.messagesSig = '';
  state.pinsSig = '';
  state.agentsSig = '';
  state.idleTimeoutSig = '';
  state.asksSig = '';
  state.tasksSig = '';
  state.claimsSig = '';
}

// --------------------------------------------------------------------------- top-level render

function render() {
  const data = state.data;
  if (!data) return;
  if (state.brandOpen) renderBrand(data);
  const room = data.room || null;
  const rooms = data.rooms || [];
  const hasRooms = rooms.length > 0;
  const swarmActive = Boolean(state.swarmOpen);
  const controlActive = Boolean(state.controlOpen);
  const providersActive = Boolean(state.providersOpen);

  const projects = Array.isArray(data.projects) ? data.projects : [];
  renderRooms(rooms, projects);
  renderProviderCard();
  syncProjectSelects(projects);
  renderTopbar(room, hasRooms);
  updateOnboardPreview();

  const onboarding = $('#onboarding');
  const dashboard = $('#dashboard');
  const swarmView = $('#swarm-view');
  const controlView = $('#control-view');
  const providersView = $('#providers-view');
  const homeBlank = Boolean(hasRooms && !room && !swarmActive && !controlActive && !providersActive && !state.brandOpen);
  const homeBlankView = $('#home-blank');
  onboarding.hidden = hasRooms || swarmActive || controlActive || providersActive;
  dashboard.hidden = !hasRooms || !room || swarmActive || controlActive || providersActive;
  if (swarmView) swarmView.hidden = !swarmActive;
  if (controlView) controlView.hidden = !controlActive;
  if (providersView) providersView.hidden = !providersActive;
  if (homeBlankView) homeBlankView.hidden = !homeBlank;
  document.body.classList.toggle('is-blank', homeBlank);

  if (providersActive) {
    renderProvidersPage();
    return;
  }
  if (swarmActive) {
    renderSwarm();
    return;
  }
  if (controlActive) {
    renderControl();
    return;
  }
  if (homeBlank) return;
  if (!hasRooms || !room) {
    renderOnboarding(data);
    return;
  }

  renderFilters(room);
  renderMessages(room);
  renderPins(room);
  renderNotes(room);
  renderAgents(room);
  syncIdleTimeout(room);
  renderAsks(room);
  renderTasks(room);
  renderClaims(room);
  restoreComposerDraft(room);
  restoreRoomAttachments(room);
  syncComposer(room);
  syncConnectAuthor(room);
  maybeAutoMarkRoomRead(room);
}

function renderTopbar(room, hasRooms) {
  const swarmOpenBtn = $('#swarm-open-btn');
  const swarmBackBtn = $('#swarm-back-btn');
  const swarmSub = $('#swarm-subtitle');
  const setSwarmControls = (mode) => {
    if (swarmOpenBtn) swarmOpenBtn.hidden = mode !== 'room' && mode !== 'control';
    if (swarmBackBtn) swarmBackBtn.hidden = mode !== 'swarm';
    if (swarmSub) swarmSub.hidden = mode !== 'swarm';
  };
  setSwarmControls('none');
  if (state.brandOpen) {
    document.title = 'agent-board · all your agents, one command deck';
    return;
  }
  const title = $('#room-title');
  const purpose = $('#room-purpose');
  const eyebrow = $('#room-eyebrow');
  const editPurpose = $('#edit-purpose-btn');

  if (state.providersOpen) {
    eyebrow.textContent = 'Global providers';
    title.textContent = 'Provider manager';
    purpose.textContent = 'Credentials and limits for the whole board, shared by every project.';
    purpose.title = purpose.textContent;
    if (editPurpose) editPurpose.hidden = true;
    document.title = 'Providers · agent-board';
    return;
  }

  if (state.controlOpen) {
    const projects = projectList();
    const project = projects.find((item) => item.id === state.controlProject) || projects[0] || null;
    const label = (project && (project.name || project.id)) || state.controlProject || 'Project';
    eyebrow.textContent = 'Control room';
    title.textContent = label;
    const parts = [project && project.root_path, project && project.purpose].filter(Boolean);
    purpose.textContent = parts.length ? parts.join(' · ') : 'Master chat, git manager and terminal for this project.';
    purpose.title = purpose.textContent;
    if (editPurpose) editPurpose.hidden = true;
    const openLabel = $('#swarm-open-label');
    if (openLabel) openLabel.textContent = `Swarm: ${label}`;
    if (swarmOpenBtn) swarmOpenBtn.title = `Open swarm manager for ${label}`;
    setSwarmControls('control');
    document.title = `Control room · ${label} · agent-board`;
    return;
  }

  if (state.swarmOpen) {
    const projects = projectList();
    const project = projects.find((item) => item.id === state.swarmProject) || projects[0] || null;
    const label = (project && (project.name || project.id)) || state.swarmProject || 'Swarm';
    eyebrow.textContent = 'Swarm manager';
    title.textContent = label;
    const parts = [project && project.root_path, project && project.purpose].filter(Boolean);
    purpose.textContent = !projects.length
      ? 'Create a project first to add owned agents.'
      : parts.length
        ? parts.join(' · ')
        : 'Owned agents for this project.';
    purpose.title = purpose.textContent;
    if (editPurpose) editPurpose.hidden = true;
    setSwarmControls('swarm');
    const backLabel = $('#swarm-back-label');
    if (backLabel) backLabel.textContent = room && room.id ? `Room: #${room.id}` : 'Back to room';
    if (swarmBackBtn) {
      swarmBackBtn.title = room && room.id ? `Back to room #${room.id}` : 'Back to room';
    }
    document.title = `Swarm manager · ${label} · agent-board`;
    return;
  }

  if (room) {
    eyebrow.textContent = 'Command deck';
    clear(title);
    title.appendChild(el('span', { class: 'accent-text' }, '#'));
    title.appendChild(document.createTextNode(room.id));
    purpose.textContent = room.purpose || 'No purpose set for this room.';
    purpose.title = room.purpose || '';
    if (editPurpose) editPurpose.hidden = false;
    if (hasRooms) {
      const projectId = room.project || '';
      const project = projectList().find((item) => item.id === projectId);
      const projectLabel = (project && (project.name || project.id)) || projectId || 'Project';
      const openLabel = $('#swarm-open-label');
      if (openLabel) openLabel.textContent = `Swarm: ${projectLabel}`;
      if (swarmOpenBtn) swarmOpenBtn.title = `Open swarm manager for ${projectLabel}`;
      setSwarmControls('room');
    }
    document.title = `#${room.id} · agent-board`;
  } else if (!hasRooms) {
    eyebrow.textContent = 'Setup';
    title.textContent = 'Set up your board';
    purpose.textContent = projectList().length
      ? 'Open a room, then hand the prompt to your first agent.'
      : 'Create a project to group rooms, file claims and swarm agents.';
    purpose.title = '';
    if (editPurpose) editPurpose.hidden = true;
    document.title = 'agent-board · command deck';
  } else {
    eyebrow.textContent = 'Command deck';
    title.textContent = 'agent-board';
    purpose.textContent = '';
    purpose.title = '';
    if (editPurpose) editPurpose.hidden = true;
    document.title = 'agent-board · command deck';
  }
}

// --------------------------------------------------------------------------- feed

function renderFilters(room) {
  const counts = room.kind_counts || {};
  const signature = `${room.id}|${JSON.stringify(counts)}`;
  if (signature !== state.filtersSig) {
    state.filtersSig = signature;
    const container = $('#kind-filters');
    clear(container);
    if (!KIND_ORDER.includes(state.filterKind)) state.filterKind = 'all';
    for (const kind of KIND_ORDER) {
      const count = kind === 'all' ? room.total_messages || 0 : counts[kind] || 0;
      const active = state.filterKind === kind;
      container.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: `filter-chip${active ? ' is-active' : ''}`,
            'aria-pressed': active ? 'true' : 'false',
            dataset: { kind },
            onclick: () => setFilter(kind),
          },
          KIND_LABELS[kind],
          el('span', { class: 'filter-count' }, String(count))
        )
      );
    }
  } else {
    for (const chip of $$('.filter-chip', $('#kind-filters'))) {
      const active = chip.dataset.kind === state.filterKind;
      chip.classList.toggle('is-active', active);
      chip.setAttribute('aria-pressed', active ? 'true' : 'false');
    }
  }
}

function setFilter(kind) {
  state.filterKind = kind;
  for (const chip of $$('.filter-chip', $('#kind-filters'))) {
    const active = chip.dataset.kind === kind;
    chip.classList.toggle('is-active', active);
    chip.setAttribute('aria-pressed', active ? 'true' : 'false');
  }
  const room = currentRoom();
  if (room) renderMessages(room);
}

async function autoMarkRoomRead(room) {
  if (!room || !room.id) return false;
  state.markingRead = true;
  let marked = false;
  try {
    for (let i = 0; i < 20; i += 1) {
      const result = await api(`/api/rooms/${encodeURIComponent(room.id)}/inbox`, {
        method: 'POST',
        body: { author: HUMAN, session: HUMAN_SESSION, limit: 200 },
      });
      marked = true;
      const more = Boolean(result && result.data && result.data.more);
      if (!more) break;
    }
  } catch (err) {
    marked = false;
  } finally {
    state.markingRead = false;
  }
  return marked;
}

function maybeAutoMarkRoomRead(room) {
  if (!room || !room.id || state.markingRead || document.hidden) return;
  if (state.brandOpen || state.swarmOpen || state.providersOpen) return;
  const cursor = Number(room.human_cursor || 0);
  const unread = Number(room.unread || 0);
  if (unread <= 0 && Number(room.last_seq || 0) <= cursor) return;
  autoMarkRoomRead(room).then((marked) => {
    if (marked) refreshState({ silent: true });
  });
}

function filteredMessages(room) {
  const query = state.search.trim().toLowerCase();
  const terms = query ? query.split(/\s+/) : [];
  return (room.messages || []).filter((msg) => {
    if (state.filterKind !== 'all' && msg.kind !== state.filterKind) return false;
    if (!terms.length) return true;
    const refs = (msg.refs || []).map((ref) => refLabel(ref)).join(' ');
    const haystack = `${msg.body || ''} ${msg.author || ''} ${msg.kind || ''} ${msg.to || ''} ${refs}`.toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}

function refLabel(ref) {
  if (typeof ref === 'string') return ref;
  if (ref && typeof ref === 'object') {
    const id = ref.name || ref.id;
    if (ref.kind && id) return `${ref.kind}:${id}`;
    if (id) return String(id);
  }
  return String(ref);
}

function messageDigest(messages) {
  const parts = [];
  for (const msg of messages || []) {
    const body = msg.body || '';
    let bodyHash = 0;
    for (let i = 0; i < body.length; i += 1) bodyHash = (bodyHash * 31 + body.charCodeAt(i)) | 0;
    const todos = (msg.todos || []).map((todo) => `${todo && todo.done ? 'x' : ' '}:${todo && todo.text ? todo.text : ''}`).join(',');
    const percent = msg.percent === null || msg.percent === undefined ? '' : msg.percent;
    parts.push(`${msg.seq}:${msg.kind}:${msg.edited_at || ''}:${bodyHash}:${msg.pinned_at || ''}:${msg.claimed_by || ''}:${msg.claimed_at || ''}:${percent}:${todos}:${msg.progress_at || ''}`);
  }
  return parts.join('|');
}

function updateJumpBottomButton(scroller) {
  const button = $('#jump-bottom-btn');
  if (!button || !scroller) return;
  const gap = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
  button.hidden = gap <= 220;
}

function scrollFeedToBottom() {
  const scroller = $('#message-scroll');
  if (!scroller) return;
  if (typeof scroller.scrollTo === 'function') {
    scroller.scrollTo({ top: scroller.scrollHeight, behavior: 'smooth' });
  } else {
    scroller.scrollTop = scroller.scrollHeight;
  }
  updateJumpBottomButton(scroller);
}

// Classic middle-click autoscroll (Windows style): a middle click puts a round
// up/down orb at the pointer; moving away from it scrolls continuously, faster
// the farther the pointer is from the anchor. Any click, wheel, Esc or blur ends it.
const MIDDLE_SCROLL_DEAD_ZONE = 8;
const MIDDLE_SCROLL_MAX_SPEED = 46; // CSS px per 60fps frame
let middleScroll = null;
let middleScrollGlobals = false;

function middleScrollSpeed(deltaY) {
  const distance = Math.abs(deltaY) - MIDDLE_SCROLL_DEAD_ZONE;
  if (distance <= 0) return 0;
  const speed = Math.min(MIDDLE_SCROLL_MAX_SPEED, 1.5 + (distance * distance) / 520);
  return deltaY < 0 ? -speed : speed;
}

function createMiddleScrollOrb(x, y) {
  const orb = document.createElement('div');
  orb.className = 'middle-scroll-orb';
  orb.setAttribute('aria-hidden', 'true');
  orb.style.left = `${x}px`;
  orb.style.top = `${y}px`;
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  const make = (tag, attrs) => {
    const node = document.createElementNS(ns, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
  };
  svg.appendChild(make('polygon', { points: '12,3.5 7,9 17,9', class: 'middle-scroll-arrow is-up' }));
  svg.appendChild(make('circle', { cx: '12', cy: '12', r: '2.2', class: 'middle-scroll-dot' }));
  svg.appendChild(make('polygon', { points: '12,20.5 7,15 17,15', class: 'middle-scroll-arrow is-down' }));
  orb.appendChild(svg);
  document.body.appendChild(orb);
  return orb;
}

function stopMiddleScroll() {
  const active = middleScroll;
  if (!active) return;
  middleScroll = null;
  if (active.raf) cancelAnimationFrame(active.raf);
  if (active.orb && active.orb.parentNode) active.orb.parentNode.removeChild(active.orb);
  active.container.classList.remove('is-middle-scrolling');
  document.body.classList.remove('is-middle-scrolling');
}

function middleScrollStep(ts) {
  const active = middleScroll;
  if (!active) return;
  const container = active.container;
  const maxTop = Math.max(0, container.scrollHeight - container.clientHeight);
  const speed = middleScrollSpeed(active.pointerY - active.anchorY);
  const dt = active.lastTs ? Math.min(64, Math.max(0, ts - active.lastTs)) : 16.7;
  active.lastTs = ts;
  if (speed !== 0) {
    const next = Math.max(0, Math.min(maxTop, active.pos + speed * (dt / 16.7)));
    active.pos = next;
    const rounded = Math.round(next);
    if (container.scrollTop !== rounded) container.scrollTop = rounded;
  } else {
    active.pos = container.scrollTop;
  }
  const atTop = container.scrollTop <= 0;
  const atBottom = container.scrollTop >= maxTop - 1;
  active.orb.classList.toggle('is-up', speed < 0 && !atTop);
  active.orb.classList.toggle('is-down', speed > 0 && !atBottom);
  active.raf = requestAnimationFrame(middleScrollStep);
}

function bindMiddleScrollGlobals() {
  if (middleScrollGlobals) return;
  middleScrollGlobals = true;
  window.addEventListener('mousemove', (event) => {
    if (middleScroll) middleScroll.pointerY = event.clientY;
  });
  // Capture: any press ends the current autoscroll first. A middle press on a
  // scroll container then starts a fresh one from the container's own listener.
  window.addEventListener('mousedown', () => stopMiddleScroll(), true);
  window.addEventListener('wheel', () => stopMiddleScroll(), { passive: true, capture: true });
  window.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') stopMiddleScroll();
  }, true);
  window.addEventListener('blur', () => stopMiddleScroll());
  window.addEventListener('resize', () => stopMiddleScroll());
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopMiddleScroll();
  });
}

function enableMiddleMouseScroll(container) {
  if (!container || container.dataset.middleScrollBound === '1') return;
  container.dataset.middleScrollBound = '1';
  bindMiddleScrollGlobals();
  container.addEventListener('mousedown', (event) => {
    if (event.button !== 1) return;
    if (event.target.closest && event.target.closest('button, a, input, textarea, select, summary, [contenteditable="true"]')) return;
    event.preventDefault();
    stopMiddleScroll();
    const orb = createMiddleScrollOrb(event.clientX, event.clientY);
    container.classList.add('is-middle-scrolling');
    document.body.classList.add('is-middle-scrolling');
    middleScroll = {
      container,
      orb,
      anchorY: event.clientY,
      pointerY: event.clientY,
      pos: container.scrollTop,
      lastTs: 0,
      raf: 0,
    };
    middleScroll.raf = requestAnimationFrame(middleScrollStep);
  });
  container.addEventListener('auxclick', (event) => {
    if (event.button === 1) event.preventDefault();
  });
}

function statusEventKey(msg) {
  if (!msg || msg.kind !== 'status') return '';
  const info = statusInfo(msg);
  return `${msg.author}\u0000${info.cls}\u0000${info.text}`;
}

function collapseStatusEvents(messages) {
  const result = [];
  for (const msg of messages) {
    const key = statusEventKey(msg);
    if (key && result.length && statusEventKey(result[result.length - 1]) === key) {
      // Same author and same state twice in a row: show one line (the latest).
      result[result.length - 1] = msg;
    } else {
      result.push(msg);
    }
  }
  return result;
}

function renderMessages(room) {
  if (state.inlineEdit && !state.inlineEdit.needsRender) return;
  const displayed = collapseStatusEvents(filteredMessages(room));
  const humanCursor = Number(room.human_cursor || 0);
  const unreadTotal = Number((state.data && state.data.stats && state.data.stats.unread) || room.unread || 0);
  const messageSig = messageDigest(room.messages);
  const openAskSeqs = new Set(
    ((state.data && state.data.room && state.data.room.asks) || room.asks || []).map((ask) => Number(ask.seq))
  );
  const openAskSig = Array.from(openAskSeqs).sort((a, b) => a - b).join(',');
  const taskSource = (state.data && state.data.room && state.data.room.tasks) || room.tasks || [];
  const openTaskSeqs = new Set(taskSource.map((task) => Number(task.seq)));
  const openTaskSig = Array.from(openTaskSeqs).sort((a, b) => a - b).join(',');
  const signature = JSON.stringify([
    room.id,
    room.last_seq,
    (room.messages || []).length,
    messageSig,
    humanCursor,
    unreadTotal,
    openAskSig,
    openTaskSig,
    state.filterKind,
    state.search.trim().toLowerCase(),
    displayed.length,
  ]);
  if (signature === state.messagesSig) return;
  state.messagesSig = signature;

  const unreadCountEl = $('#unread-count');
  if (unreadCountEl) {
    unreadCountEl.hidden = unreadTotal === 0;
    unreadCountEl.textContent = `${unreadTotal} unread`;
    unreadCountEl.title = unreadTotal ? `${unreadTotal} unread message${unreadTotal === 1 ? '' : 's'} from agents` : '';
  }
  const scroller = $('#message-scroll');
  const list = $('#message-list');
  const previousTop = scroller.scrollTop;
  const atBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 120;
  const roomChanged = state.lastRenderedRoom !== room.id;
  const previousSeq = roomChanged ? 0 : state.lastRenderedSeq;
  const firstRender = state.firstMessageRender;
  const newest = room.messages.length ? room.messages[room.messages.length - 1] : null;
  const newestSeq = newest ? newest.seq : 0;

  clear(list);
  const countEl = $('#feed-count');
  const loadedCount = (room.messages || []).length;
  if (displayed.length === loadedCount) {
    countEl.textContent = `${loadedCount} shown`;
  } else {
    countEl.textContent = `${displayed.length} of ${loadedCount}`;
  }

  if (!loadedCount) {
    list.appendChild(renderEmptyMessages(room));
  } else if (!displayed.length) {
    list.appendChild(
      el(
        'div',
        { class: 'empty-state' },
        el('span', { class: 'empty-icon' }, icon('search')),
        el('h3', {}, 'No messages match'),
        el('p', {}, 'Try a different search or clear the kind filter.'),
        el(
          'div',
          { class: 'empty-actions' },
          el(
            'button',
            {
              type: 'button',
              class: 'btn btn-secondary',
              onclick: () => clearMessageFilters(),
            },
            'Clear filters'
          )
        )
      )
    );
  } else {
    let lastDay = '';
    let index = 0;
    let unreadDividerShown = false;
    for (const msg of displayed) {
      const day = dayLabel(msg.created_at);
      if (day && day !== lastDay) {
        lastDay = day;
        list.appendChild(el('div', { class: 'date-divider' }, day));
      }
      const isUnread = msg.author !== HUMAN && Number(msg.seq) > humanCursor;
      const isUnresolved = msg.author === HUMAN && msg.kind === 'ask' && openAskSeqs.has(Number(msg.seq));
      const isOpenTask = msg.kind === 'task' && openTaskSeqs.has(Number(msg.seq));
      if (isUnread && !unreadDividerShown) {
        unreadDividerShown = true;
        list.appendChild(el('div', { class: 'unread-divider' }, el('span', {}, 'Unread messages')));
      }
      index += 1;
      list.appendChild(
        renderMessageCard(
          msg,
          index,
          displayed.length,
          previousSeq > 0 && msg.seq > previousSeq,
          isUnread,
          isUnresolved,
          msg.kind === 'task' ? isOpenTask : null
        )
      );
    }
  }

  if (newest && previousSeq > 0 && newest.seq > previousSeq) {
    announce(`New message from ${newest.author === HUMAN ? 'you' : newest.author}`);
  }

  state.lastRenderedRoom = room.id;
  state.lastRenderedSeq = newestSeq;
  state.firstMessageRender = false;

  window.requestAnimationFrame(() => {
    if (roomChanged || atBottom || firstRender) {
      scroller.scrollTop = scroller.scrollHeight;
    } else {
      scroller.scrollTop = previousTop;
    }
    updateJumpBottomButton(scroller);
  });

  if (state.inlineEdit && state.inlineEdit.needsRender) {
    state.inlineEdit.needsRender = false;
    const inlineInput = $('#inline-edit-input');
    if (inlineInput) {
      inlineInput.focus();
      const end = inlineInput.value.length;
      inlineInput.setSelectionRange(end, end);
    }
  }
}

function renderEmptyMessages(room) {
  const hasAgents = (room.roster || []).some((entry) => entry.author !== HUMAN);
  return el(
    'div',
    { class: 'empty-state' },
    el('span', { class: 'empty-icon' }, icon('broadcast')),
    el('h3', {}, 'It is quiet in here'),
    el('p', {}, hasAgents
      ? 'Send a message or ask below. The agent sees it on its next turn.'
      : 'Connect an agent with the prompt, then start the conversation here.'),
    el(
      'div',
      { class: 'empty-actions' },
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-primary',
          onclick: (event) => openConnectDialog({ room: room.id, tab: 'agent', opener: event.currentTarget }),
        },
        icon('broadcast'),
        el('span', {}, 'Connect an agent')
      ),
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-secondary',
          onclick: () => focusComposerInput(),
        },
        icon('chat'),
        el('span', {}, 'Write a message')
      )
    )
  );
}

let imageViewer = null;

function closeImageViewer(immediate = false) {
  const viewer = imageViewer;
  if (!viewer) return;
  imageViewer = null;
  viewer.cleanup();
  if (immediate) {
    viewer.overlay.remove();
    return;
  }
  viewer.overlay.classList.remove('open');
  viewer.overlay.classList.add('leaving');
  window.setTimeout(() => viewer.overlay.remove(), 160);
  if (viewer.opener && typeof viewer.opener.focus === 'function') {
    viewer.opener.focus({ preventScroll: true });
  }
}

function openImageViewer(url, name, from) {
  if (!url) return;
  closeImageViewer(true);
  const label = name || 'Image preview';
  const opener = document.activeElement;
  // A modal dialog sits in the top layer, so the viewer has to live inside it.
  const host = (from && from.closest('dialog[open]')) || document.body;
  const overlay = el('div', {
    class: 'image-focus',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': label,
  });
  const stage = el('div', { class: 'image-focus-stage' });
  const frame = el('div', { class: 'image-focus-frame' });
  const img = el('img', {
    class: 'fit',
    src: url,
    alt: label,
    draggable: 'false',
  });
  const save = el(
    'a',
    {
      class: 'image-focus-tool',
      href: url,
      download: name || 'image',
      title: 'Save a copy',
      'aria-label': `Save a copy of ${label}`,
    },
    icon('download')
  );
  const closeBtn = el(
    'button',
    {
      type: 'button',
      class: 'image-focus-tool',
      title: 'Close (Esc)',
      'aria-label': 'Close image viewer',
      onclick: (event) => {
        event.stopPropagation();
        closeImageViewer();
      },
    },
    icon('close')
  );
  const tools = el('div', { class: 'image-focus-tools' }, save, closeBtn);
  frame.appendChild(img);
  stage.appendChild(frame);
  overlay.appendChild(stage);
  overlay.appendChild(tools);

  let actual = false;
  let natural = { w: 0, h: 0 };
  const fitBox = (nw, nh) => {
    const maxW = Math.max(80, stage.clientWidth * 0.76);
    const maxH = Math.max(80, stage.clientHeight * 0.76);
    const scale = Math.min(1, maxW / nw, maxH / nh);
    return { w: Math.max(1, Math.round(nw * scale)), h: Math.max(1, Math.round(nh * scale)) };
  };
  const zoomBox = (nw, nh) => {
    const fit = fitBox(nw, nh);
    if (nw <= fit.w + 1 && nh <= fit.h + 1) {
      return { w: Math.round(fit.w * 2), h: Math.round(fit.h * 2) };
    }
    return { w: nw, h: nh };
  };
  const paint = (next) => {
    img.style.width = `${next.w}px`;
    img.style.height = `${next.h}px`;
  };
  const centerStage = () => {
    stage.scrollLeft = Math.max(0, (stage.scrollWidth - stage.clientWidth) / 2);
    stage.scrollTop = Math.max(0, (stage.scrollHeight - stage.clientHeight) / 2);
  };
  const onKey = (event) => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    closeImageViewer();
  };
  const onResize = () => {
    if (!natural.w || actual) return;
    paint(fitBox(natural.w, natural.h));
    centerStage();
  };
  const onHostClose = () => closeImageViewer(true);
  const cleanup = () => {
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onResize);
    host.removeEventListener('close', onHostClose);
  };

  let loaded = false;
  const handleLoad = () => {
    if (loaded) return;
    loaded = true;
    natural = { w: img.naturalWidth, h: img.naturalHeight };
    if (natural.w && natural.h) {
      paint(fitBox(natural.w, natural.h));
      requestAnimationFrame(() => {
        img.classList.add('ready');
        centerStage();
      });
    }
  };
  img.addEventListener('load', handleLoad);
  img.addEventListener('click', (event) => {
    event.stopPropagation();
    if (!natural.w || !natural.h) return;
    const rect = img.getBoundingClientRect();
    const width = rect.width || 1;
    const height = rect.height || 1;
    const rx = (event.clientX - rect.left) / width;
    const ry = (event.clientY - rect.top) / height;
    actual = !actual;
    img.classList.toggle('actual', actual);
    img.classList.toggle('fit', !actual);
    paint(actual ? zoomBox(natural.w, natural.h) : fitBox(natural.w, natural.h));
    requestAnimationFrame(() => {
      const imgRect = img.getBoundingClientRect();
      stage.scrollLeft += (imgRect.left + rx * imgRect.width) - event.clientX;
      stage.scrollTop += (imgRect.top + ry * imgRect.height) - event.clientY;
    });
  });
  img.addEventListener('dragstart', (event) => event.preventDefault());
  overlay.addEventListener('click', () => closeImageViewer());
  tools.addEventListener('click', (event) => event.stopPropagation());
  overlay.addEventListener('contextmenu', (event) => {
    if (event.target === img) event.preventDefault();
  });
  window.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onResize);
  if (host !== document.body) host.addEventListener('close', onHostClose);

  imageViewer = { overlay, opener: opener && opener !== document.body ? opener : null, cleanup };
  host.appendChild(overlay);
  if (img.complete && img.naturalWidth) handleLoad();
  requestAnimationFrame(() => overlay.classList.add('open'));
  closeBtn.focus({ preventScroll: true });
}

function refImageLink(url, name) {
  return el(
    'a',
    {
      class: 'ref-image-link',
      href: url,
      title: `${name} — click to view`,
      onclick: (event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        openImageViewer(url, name, event.currentTarget);
      },
    },
    el('img', { class: 'ref-image', src: url, alt: name, loading: 'lazy' })
  );
}

function renderRefsRow(refs) {
  if (!refs || !refs.length) return null;
  const refRow = el('div', { class: 'ref-row' });
  for (const ref of refs) {
    const label = refLabel(ref);
    const isObject = ref && typeof ref === 'object';
    const url = isObject && typeof ref.url === 'string' ? ref.url : '';
    const name = isObject ? ref.name || ref.id || label : label;
    const kind = isObject ? ref.kind || '' : '';
    if (url && kind === 'image') {
      refRow.appendChild(refImageLink(url, name));
      continue;
    }
    if (url) {
      refRow.appendChild(
        el(
          'a',
          { class: 'ref-chip ref-link', href: url, target: '_blank', rel: 'noopener', download: name, title: `Open ${name}` },
          el('span', { class: 'ref-kind' }, `${kind}:`),
          name
        )
      );
      continue;
    }
    const split = label.indexOf(':');
    if (split > 0) {
      refRow.appendChild(
        el(
          'span',
          { class: 'ref-chip' },
          el('span', { class: 'ref-kind' }, `${label.slice(0, split)}:`),
          label.slice(split + 1)
        )
      );
    } else {
      refRow.appendChild(el('span', { class: 'ref-chip' }, label));
    }
  }
  return refRow;
}

function statusInfo(msg) {
  let body = String(msg.body || '').trim();
  // Older posts can say "<name> status: offline" instead of just "offline".
  const prefixed = body.match(/^(?:@?\S+\s+)?status\s*:\s*(online|busy|offline)\b\s*(.*)$/i);
  if (prefixed) body = `${prefixed[1].toLowerCase()}${prefixed[2] ? ` ${prefixed[2]}` : ''}`;
  const match = body.match(/^([a-zA-Z-]+)\b\s*(.*)$/);
  const key = match ? match[1].toLowerCase() : '';
  const rest = match ? match[2].trim() : '';
  if (key === 'online') return { cls: 'is-online', text: rest ? `is online — ${rest}` : 'is online' };
  if (key === 'busy') return { cls: 'is-busy', text: rest ? `is busy — ${rest}` : 'is busy' };
  if (key === 'offline') return { cls: 'is-offline', text: rest ? `went offline — ${rest}` : 'went offline' };
  return { cls: 'is-neutral', text: body || 'updated status' };
}

function statusTimeLabel(iso) {
  const date = parseDate(iso);
  if (!date) return '';
  const day = dayLabel(iso);
  const clock = date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  return day ? `${day} at ${clock}` : clock;
}

function renderStatusCard(msg) {
  const info = statusInfo(msg);
  const time = statusTimeLabel(msg.created_at);
  const author = msg.author === HUMAN ? 'You' : msg.author;
  return el(
    'article',
    {
      class: `status-event ${info.cls}`,
      dataset: { seq: String(msg.seq) },
      'aria-label': `Status update: ${author} ${info.text}`,
    },
    el(
      'span',
      { class: 'status-event-icon', 'aria-hidden': 'true' },
      el('span', { class: 'status-event-dot' })
    ),
    el(
      'p',
      { class: 'status-event-text' },
      el('strong', { class: 'status-event-author' }, author),
      ` ${info.text}`,
      time ? el('span', { class: 'status-event-time', title: fullTime(msg.created_at) }, time) : null
    )
  );
}

function linkTokens(text) {
  const tokens = [];
  // Stop at backticks so a Markdown code span does not become part of the URL.
  const pattern = /https?:\/\/[^\s<>"'`]+/gi;
  let match;
  while ((match = pattern.exec(text))) {
    let raw = match[0];
    let end = match.index + raw.length;
    let trimmed = true;
    while (raw && trimmed) {
      const last = raw.slice(-1);
      if (/[.,;:!?`*_~]/.test(last)) {
        raw = raw.slice(0, -1);
        end -= 1;
        continue;
      }
      if (last === ')' && (raw.match(/\(/g) || []).length < (raw.match(/\)/g) || []).length) {
        raw = raw.slice(0, -1);
        end -= 1;
        continue;
      }
      if (last === ']' && (raw.match(/\[/g) || []).length < (raw.match(/\]/g) || []).length) {
        raw = raw.slice(0, -1);
        end -= 1;
        continue;
      }
      trimmed = false;
    }
    if (raw) tokens.push({ type: 'url', start: match.index, end, url: raw });
  }
  return tokens;
}

function mentionNameLookup(names) {
  if (names instanceof Map) return names;
  if (Array.isArray(names)) {
    const map = new Map();
    for (const entry of names) {
      const name = typeof entry === 'string' ? entry : entry && entry.author;
      if (name) map.set(String(name).toLowerCase(), String(name));
    }
    return map;
  }
  if (names && Array.isArray(names.roster)) return mentionNames(names);
  return mentionNames(currentRoom());
}

function richTextTokens(text, names) {
  const source = String(text || '');
  const urls = linkTokens(source);
  const mentions = mentionTokens(source, mentionNameLookup(names))
    .filter((token) => !urls.some((url) => token.start < url.end && token.end > url.start))
    .map((token) => ({ ...token, type: 'mention' }));
  return [...urls, ...mentions].sort((a, b) => a.start - b.start);
}

function renderRichText(text, className, names, blocks = []) {
  const source = String(text || '');
  const node = el('p', { class: className });
  let cursor = 0;
  let tokens = richTextTokens(source, names);
  if (blocks.length) {
    tokens = [
      ...blocks,
      ...tokens.filter((token) => !blocks.some((block) => token.start < block.end && token.end > block.start)),
    ].sort((a, b) => a.start - b.start);
  }
  for (const token of tokens) {
    if (token.start < cursor) continue;
    if (token.start > cursor) node.appendChild(document.createTextNode(source.slice(cursor, token.start)));
    if (token.type === 'block') {
      node.appendChild(token.node());
    } else if (token.type === 'url') {
      node.appendChild(
        el(
          'a',
          { class: 'message-link', href: token.url, target: '_blank', rel: 'noopener noreferrer', title: token.url },
          source.slice(token.start, token.end)
        )
      );
    } else {
      node.appendChild(el('span', { class: 'message-mention' }, source.slice(token.start, token.end)));
    }
    cursor = token.end;
  }
  if (cursor < source.length) node.appendChild(document.createTextNode(source.slice(cursor)));
  return node;
}

function renderMessageBody(body) {
  return renderRichText(body, 'message-body', currentRoom());
}

function taskProgressParts(msg) {
  const todos = Array.isArray(msg.todos) ? msg.todos : [];
  const total = todos.length;
  const done = todos.filter((todo) => todo && todo.done).length;
  const raw = typeof msg.percent === 'number' && Number.isFinite(msg.percent) ? msg.percent : null;
  const percent = raw === null ? null : Math.max(0, Math.min(100, Math.round(raw)));
  return { todos, total, done, percent };
}

function renderTaskProgress(msg, options = {}) {
  const { todos, total, done, percent } = taskProgressParts(msg);
  if (!total && percent === null) return null;
  const compact = Boolean(options.compact);
  const wrap = el('div', { class: `task-progress${compact ? ' is-compact' : ''}` });
  const head = el('div', { class: 'task-progress-head' });
  if (percent !== null) {
    head.appendChild(el('span', { class: 'task-progress-pct' }, `${percent}% done`));
    head.appendChild(
      el(
        'div',
        {
          class: 'task-progress-track',
          role: 'progressbar',
          'aria-label': `Task #${msg.seq} progress`,
          'aria-valuemin': '0',
          'aria-valuemax': '100',
          'aria-valuenow': String(percent),
        },
        el('span', { class: 'task-progress-fill', style: `width: ${percent}%` })
      )
    );
  }
  if (total) head.appendChild(el('span', { class: 'task-progress-count' }, `${done}/${total} todos`));
  if (msg.progress_at) {
    head.appendChild(
      el('span', { class: 'task-progress-at', title: fullTime(msg.progress_at) }, `updated ${relativeTime(msg.progress_at)}`)
    );
  }
  wrap.appendChild(head);
  if (total) {
    const list = el('ul', { class: 'task-todos' });
    for (const todo of todos) {
      const isDone = Boolean(todo && todo.done);
      list.appendChild(
        el(
          'li',
          { class: `task-todo${isDone ? ' is-done' : ''}` },
          el('span', { class: 'task-todo-check', 'aria-hidden': 'true' }, isDone ? icon('check', 'icon icon-sm') : null),
          el('span', { class: 'task-todo-text' }, (todo && todo.text) || '')
        )
      );
    }
    wrap.appendChild(list);
  }
  return wrap;
}

function renderTaskBar(msg, isOpen) {
  const claimed = Boolean(msg.claimed_by);
  const stateClass = !isOpen ? 'is-done' : claimed ? 'is-claimed' : 'is-unclaimed';
  const bar = el('div', { class: `task-bar ${stateClass}` });
  if (!isOpen) {
    bar.appendChild(el('span', { class: 'task-status' }, icon('check', 'icon icon-sm'), 'Done'));
    if (claimed) bar.appendChild(el('span', { class: 'task-claim' }, `Claimed by @${msg.claimed_by}`));
    bar.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-secondary task-unmark-btn',
          'aria-label': `Unmark task #${msg.seq} as done`,
          title: `Reopen task #${msg.seq} and remove its Done mark`,
          onclick: (event) => unmarkTaskDone(msg, event.currentTarget),
        },
        'Unmark done'
      )
    );
    return bar;
  }
  if (claimed) {
    bar.appendChild(
      el('span', { class: 'task-status' }, icon('users', 'icon icon-sm'), `Claimed by @${msg.claimed_by}`)
    );
    if (msg.claimed_at) {
      bar.appendChild(
        el('span', { class: 'task-claim', title: fullTime(msg.claimed_at) }, `since ${relativeTime(msg.claimed_at)}`)
      );
    }
    if (msg.claimed_by !== HUMAN) {
      bar.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: 'btn btn-secondary task-release-btn',
            'aria-label': `Release claim on task #${msg.seq}`,
            title: `Release @${msg.claimed_by}'s claim on task #${msg.seq}`,
            onclick: (event) => releaseTaskClaim(msg, event.currentTarget),
          },
          'Release claim'
        )
      );
    }
  } else {
    bar.appendChild(el('span', { class: 'task-status' }, icon('users', 'icon icon-sm'), 'Unclaimed'));
    bar.appendChild(el('span', { class: 'task-claim' }, 'An agent claims it with board_claim_task'));
  }
  return bar;
}

async function releaseTaskClaim(task, button) {
  const room = currentRoom();
  if (!room || !task || task.kind !== 'task' || state.releasingTaskSeq) return;
  state.releasingTaskSeq = task.seq;
  setButtonBusy(button, true, 'Releasing…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room.id)}/messages/${task.seq}/release`, {
      method: 'POST',
      body: { author: HUMAN, session: HUMAN_SESSION },
    });
    showToast(`Released task #${task.seq}`, 'success');
    state.messagesSig = '';
    state.tasksSig = '';
    state.agentsSig = '';
    await refreshState();
  } catch (err) {
    showToast(err.message || 'Could not release the task.', 'error');
  } finally {
    state.releasingTaskSeq = 0;
    setButtonBusy(button, false);
  }
}

async function unmarkTaskDone(task, button) {
  const room = currentRoom();
  if (!room || !task || task.kind !== 'task' || state.unmarkingTaskSeq) return;
  state.unmarkingTaskSeq = task.seq;
  setButtonBusy(button, true, 'Unmarking…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room.id)}/messages/${task.seq}/unmark`, {
      method: 'POST',
      body: { author: HUMAN, session: HUMAN_SESSION },
    });
    showToast(`Task #${task.seq} is open again`, 'success');
    state.messagesSig = '';
    state.tasksSig = '';
    state.agentsSig = '';
    await refreshState();
  } catch (err) {
    showToast(err.message || 'Could not unmark the task.', 'error');
  } finally {
    state.unmarkingTaskSeq = 0;
    setButtonBusy(button, false);
  }
}

function renderMessageCard(msg, position, total, isRecent, isUnread = false, isUnresolved = false, taskOpen = null) {
  if (msg.kind === 'status') return renderStatusCard(msg);
  const isHuman = msg.author === HUMAN;
  const isUnclaimedTask = msg.kind === 'task' && taskOpen !== false && !msg.claimed_by;
  const card = el('article', {
    class: `message-card kind-${msg.kind}${isHuman ? ' is-human' : ''}${isRecent ? ' is-recent' : ''}${isUnread ? ' is-unread' : ''}${isUnresolved ? ' is-unresolved' : ''}${isUnclaimedTask ? ' is-unclaimed' : ''}${msg.pinned ? ' is-pinned' : ''}`,
    dataset: { seq: String(msg.seq) },
    tabindex: '-1',
    'aria-posinset': String(position),
    'aria-setsize': String(total),
    oncontextmenu: (event) => {
      event.preventDefault();
      openMessageMenu(msg, event.clientX, event.clientY, card);
    },
    onkeydown: (event) => {
      if (event.target !== card) return;
      if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
        event.preventDefault();
        const rect = card.getBoundingClientRect();
        openMessageMenu(msg, rect.left + 16, rect.top + 16, card);
      }
    },
  });

  const avatar = el(
    'span',
    { class: `avatar ${avatarClass(msg.author)}`, 'aria-hidden': 'true' },
    avatarText(msg.author)
  );

  const actions = el('div', { class: 'message-actions' });
  actions.appendChild(
    el(
      'button',
      {
        type: 'button',
        class: 'msg-btn msg-menu-btn',
        'aria-label': `Message actions for #${msg.seq}`,
        'aria-haspopup': 'menu',
        'aria-expanded': 'false',
        title: 'Message actions',
        onclick: (event) => {
          event.preventDefault();
          event.stopPropagation();
          const existing = state.messageMenu;
          if (existing && existing.msg && existing.msg.seq === msg.seq && !$('#message-menu').hidden) {
            closeMessageMenu({ restoreFocus: true });
            return;
          }
          const rect = event.currentTarget.getBoundingClientRect();
          openMessageMenu(msg, rect.right, rect.bottom + 4, event.currentTarget, { alignRight: true, anchor: rect, toggleOpener: true });
        },
        onkeydown: (event) => {
          if (event.key === 'ArrowDown') {
            event.preventDefault();
            const rect = event.currentTarget.getBoundingClientRect();
            openMessageMenu(msg, rect.right, rect.bottom + 4, event.currentTarget, { alignRight: true, anchor: rect, toggleOpener: true });
          }
        },
      },
      el('span', { class: 'msg-menu-dots', 'aria-hidden': 'true' }, '...')
    )
  );

  const head = el(
    'div',
    { class: 'message-head' },
    el(
      'span',
      { class: 'message-author' },
      isHuman ? 'You' : msg.author,
      isHuman ? el('span', { class: 'at' }, ' · human') : null
    ),
    el('span', { class: 'kind-badge' }, msg.kind || 'note'),
    actions
  );

  const meta = el('div', { class: 'message-meta' });
  meta.appendChild(el('span', { title: fullTime(msg.created_at) }, relativeTime(msg.created_at)));
  meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
  meta.appendChild(el('span', {}, `#${msg.seq}`));
  if (msg.pinned) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(
      el(
        'span',
        { class: 'meta-pin', title: msg.pinned_at ? `Pinned ${fullTime(msg.pinned_at)}` : 'Pinned message' },
        icon('pin'),
        'Pinned'
      )
    );
  }
  if (!isHuman) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(
      el(
        'span',
        {
          class: `read-state ${isUnread ? 'is-unread' : 'is-read'}`,
          title: isUnread ? 'Unread message' : 'Read message',
        },
        isUnread ? 'Unread' : 'Read'
      )
    );
  }
  if (isUnresolved) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(
      el(
        'span',
        { class: 'read-state is-unresolved', title: 'This ask has no answer yet' },
        'Unresolved'
      )
    );
  }
  if (msg.to) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(el('span', { title: `Addressed to ${msg.to}` }, `to @${msg.to}`));
  }
  if (msg.reply_to) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    const target = document.querySelector(`.message-card[data-seq="${msg.reply_to}"]`);
    if (target) {
      meta.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: 'meta-link',
            title: `Jump to message #${msg.reply_to}`,
            onclick: () => scrollToMessage(msg.reply_to),
          },
          `reply → #${msg.reply_to}`
        )
      );
    } else {
      meta.appendChild(el('span', {}, `reply → #${msg.reply_to}`));
    }
  }

  if (msg.edited_at) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(el('span', { title: fullTime(msg.edited_at) }, 'edited'));
  }

  const inlineEditing = Boolean(state.inlineEdit && state.inlineEdit.seq === msg.seq);
  const main = el(
    'div',
    { class: 'message-main' },
    head,
    meta,
    inlineEditing ? renderInlineEditor(msg) : renderMessageBody(msg.body)
  );
  if (msg.kind === 'task') {
    main.appendChild(renderTaskBar(msg, taskOpen !== false));
    const progress = renderTaskProgress(msg, { compact: false });
    if (progress) main.appendChild(progress);
  }
  const refRow = renderRefsRow(msg.refs);
  if (refRow) main.appendChild(refRow);

  card.appendChild(avatar);
  card.appendChild(main);
  return card;
}

function clearMessageFilters() {
  state.filterKind = 'all';
  state.search = '';
  const search = $('#feed-search');
  if (search) search.value = '';
  const room = currentRoom();
  if (!room) return;
  renderFilters(room);
  renderMessages(room);
}

function scrollToMessage(seq) {
  const card = document.querySelector(`.message-card[data-seq="${seq}"]`);
  if (!card) {
    showToast(`Message #${seq} is not in the loaded history.`, 'error');
    return;
  }
  card.scrollIntoView({ behavior: 'smooth', block: 'center' });
  card.focus({ preventScroll: true });
  card.classList.remove('is-jump-target');
  void card.offsetWidth;
  card.classList.add('is-jump-target');
  window.setTimeout(() => card.classList.remove('is-jump-target'), 1800);
}

// --------------------------------------------------------------------------- right rail

function formatIdleRemaining(ms) {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const pad = (value) => String(value).padStart(2, '0');
  return hours ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${minutes}:${pad(seconds)}`;
}

function idleTimerText(deadline) {
  const remaining = Number(deadline) - Date.now();
  if (!Number.isFinite(remaining)) return '';
  return remaining <= 0 ? 'logging off…' : `logs off in ${formatIdleRemaining(remaining)}`;
}

function tickIdleTimers() {
  for (const node of document.querySelectorAll('.agent-idle-timer[data-idle-deadline]')) {
    const text = idleTimerText(node.dataset.idleDeadline);
    if (text && node.textContent !== text) node.textContent = text;
  }
}

function renderAgents(room) {
  const agents = (room.roster || []).filter((entry) => entry.author !== HUMAN);
  const asksByAgent = {};
  for (const ask of room.asks || []) {
    if (ask.to) asksByAgent[ask.to] = (asksByAgent[ask.to] || 0) + 1;
  }
  const claimsByAgent = {};
  for (const claim of room.claims || []) {
    claimsByAgent[claim.author] = (claimsByAgent[claim.author] || 0) + 1;
  }
  const tasksByAgent = {};
  for (const task of room.tasks || []) {
    if (task.claimed_by) tasksByAgent[task.claimed_by] = (tasksByAgent[task.claimed_by] || 0) + 1;
  }
  agents.sort((a, b) => {
    const asksDiff = (asksByAgent[b.author] || 0) - (asksByAgent[a.author] || 0);
    if (asksDiff) return asksDiff;
    const activeDiff = (agentOnline(b) ? 1 : 0) - (agentOnline(a) ? 1 : 0);
    if (activeDiff) return activeDiff;
    return String(b.seen_at || '').localeCompare(String(a.seen_at || ''));
  });

  $('#agent-count').textContent = String(agents.length);
  const signature = JSON.stringify([
    room.id,
    Math.floor(Date.now() / 60000),
    agents.map((agent) => [
      agent.author,
      agent.status,
      agent.online,
      agent.busy,
      agent.state,
      agent.seen_at,
      agent.seq,
      agent.unread,
      agent.session_state,
      agent.idle_live,
      agent.idle_since,
      agent.idle_timeout_s,
      agent.starred,
      agent.retire_requested,
      agent.retire_requested_at,
      (() => {
        const owned = state.ownedMap[agent.author];
        return owned ? [owned.provider, owned.model, owned.state, owned.stop_reason, owned.project] : null;
      })(),
    ]),
    asksByAgent,
    claimsByAgent,
    tasksByAgent,
  ]);
  if (signature === state.agentsSig) return;
  state.agentsSig = signature;

  const list = $('#agent-list');
  clear(list);

  if (!agents.length) {
    list.appendChild(
      el('div', { class: 'rail-empty' }, 'No agents in this room yet. Use Connect agent to bring one in.')
    );
    return;
  }

  for (const agent of agents) {
    const owned = state.ownedMap[agent.author] || null;
    const ownedInfo = owned ? ownedView(owned) : null;
    const online = ownedInfo ? ownedInfo.online : agentOnline(agent);
    const busy = ownedInfo ? ownedInfo.busy : agentBusy(agent);
    const retiring = Boolean(agent.retire_requested) && !owned && (online || busy);
    const presence = ownedInfo
      ? { cls: ownedInfo.cls, label: ownedInfo.label }
      : {
          cls: busy ? 'is-busy' : online ? 'is-online' : 'is-offline',
          label: busy ? 'Busy' : online ? 'Online' : 'Offline',
        };
    const asks = asksByAgent[agent.author] || 0;
    const claims = claimsByAgent[agent.author] || 0;
    const tasks = tasksByAgent[agent.author] || 0;
    const idleRemaining = Number(agent.idle_remaining_s);
    const showIdleTimer =
      !owned &&
      !agent.owned &&
      !busy &&
      !retiring &&
      online &&
      agent.idle_live &&
      agent.idle_remaining_s !== null &&
      agent.idle_remaining_s !== undefined &&
      Number.isFinite(idleRemaining);
    const idleDeadline = showIdleTimer ? Date.now() + idleRemaining * 1000 : null;
    const meta = el('div', { class: 'agent-meta' });
    if (ownedInfo) {
      meta.appendChild(
        el('span', { class: 'meta-pill is-provider', title: `Provider: ${owned.provider || 'unknown'}` }, owned.provider || 'provider')
      );
      if (owned.model) meta.appendChild(el('span', { class: 'meta-pill' }, modelDisplayName(owned.provider, owned.model)));
      if (owned.role === 'master') meta.appendChild(el('span', { class: 'meta-pill is-task' }, 'master'));
    }
    meta.appendChild(
      el(
        'span',
        { class: 'meta-pill' },
        agent.seq ? `last #${agent.seq}` : 'no posts yet'
      )
    );
    if (showIdleTimer) {
      meta.appendChild(
        el(
          'span',
          {
            class: 'meta-pill is-idle-timer agent-idle-timer',
            dataset: { idleDeadline: String(idleDeadline) },
            title: `Time left before @${agent.author} logs off automatically`,
          },
          idleTimerText(idleDeadline)
        )
      );
    }
    if (agent.session_state === 'live' || agent.session_state === 'stale') {
      meta.appendChild(
        el(
          'span',
          { class: `meta-pill is-session-${agent.session_state}` },
          `session ${agent.session_state}`
        )
      );
    }
    if (asks) {
      meta.appendChild(
        el(
          'span',
          { class: 'meta-pill is-ask' },
          `${asks} ask${asks === 1 ? '' : 's'} waiting`
        )
      );
    }
    if (agent.unread) {
      meta.appendChild(
        el(
          'span',
          { class: 'meta-pill is-unread' },
          `${agent.unread} unread`
        )
      );
    }
    if (claims) {
      meta.appendChild(
        el('span', { class: 'meta-pill' }, `${claims} claim${claims === 1 ? '' : 's'}`)
      );
    }
    if (tasks) {
      meta.appendChild(
        el('span', { class: 'meta-pill is-task' }, `${tasks} task${tasks === 1 ? '' : 's'}`)
      );
    }
    if (retiring) {
      meta.appendChild(el('span', { class: 'meta-pill is-retiring' }, 'going offline…'));
    }

    const card = el(
      'div',
      { class: `agent-card ${presence.cls}${retiring ? ' is-retiring' : ''}` },
      el(
        'div',
        { class: 'agent-top' },
        el(
          'span',
          { class: `avatar agent-avatar ${avatarClass(agent.author)}`, 'aria-hidden': 'true' },
          avatarText(agent.author)
        ),
        el(
          'div',
          { class: 'agent-id' },
          el(
            'span',
            { class: 'agent-name-line' },
            el('span', { class: 'agent-name' }, `@${agent.author}`),
            owned
              ? el(
                  'span',
                  { class: 'owned-badge', title: 'Owned agent — spawned and woken by the master service' },
                  'owned'
                )
              : null
          ),
          el(
            'span',
            { class: 'agent-presence' },
            el('span', { class: 'presence-dot', 'aria-hidden': 'true' }),
            presence.label
          )
        ),
        owned
          ? null
          : el(
              'div',
              { class: 'agent-top-actions' },
              el(
                'button',
                {
                  type: 'button',
                  class: `icon-btn icon-btn-sm agent-star-btn${agent.starred ? ' is-starred' : ''}`,
                  'aria-label': `${agent.starred ? 'Unstar' : 'Star'} ${agent.author}`,
                  'aria-pressed': agent.starred ? 'true' : 'false',
                  title: agent.starred ? `Unstar ${agent.author}` : `Star ${agent.author} — good job`,
                  onclick: (event) => toggleAgentStar(room.id, agent.author, !agent.starred, event.currentTarget),
                },
                icon('star')
              ),
              el(
                'button',
                {
                  type: 'button',
                  class: 'icon-btn icon-btn-sm agent-remove-btn',
                  'aria-label': `Remove ${agent.author} from Connected agents`,
                  title: `Remove ${agent.author} from Connected`,
                  onclick: (event) => openRemoveAgentDialog(agent.author, room.id, event.currentTarget),
                },
                icon('close')
              )
            )
      ),
      el(
        'div',
        { class: 'agent-status', title: owned ? owned.status || '' : agent.status || '' },
        ownedInfo
          ? `Owned agent via ${owned.provider || 'provider'}. ${ownedInfo.status}`
            + (state.ownedRestartError && state.ownedRestartError.handle === agent.author
              ? ` Restart failed: ${state.ownedRestartError.message}`
              : '')
          : retiring && (online || busy)
            ? 'Retiring — told to go offline and stay offline until you message it.'
            : busy
              ? 'Busy — working on a task.'
              : online
                ? 'Online — ready for new messages.'
                : 'Offline — wake this agent to continue.'
      ),
      meta,
      el(
        'div',
        { class: 'agent-actions' },
        el(
          'button',
          {
            type: 'button',
            class: 'btn btn-secondary',
            'aria-label': `Message ${agent.author}`,
            onclick: () => focusComposerForAgent(agent.author),
          },
          icon('chat'),
          el('span', {}, 'Message')
        ),
        owned && ownedEffective(owned).state === 'running'
          ? ownedStopButton(agent.author)
          : owned && ownedEffective(owned).state === 'stopped'
          ? el(
              'button',
              {
                type: 'button',
                class: 'btn btn-secondary owned-restart-btn',
                'aria-label': `Restart @${agent.author}`,
                title: `Restart @${agent.author} so it can take new mail`,
                disabled: state.ownedRestartBusy === agent.author || !ownedServiceRunning() ? true : null,
                onclick: (event) => restartOwnedAgent(agent.author, event.currentTarget),
              },
              icon('refresh'),
              el('span', {}, state.ownedRestartBusy === agent.author ? 'Restarting…' : 'Restart')
            )
          : null,
        owned
          ? el(
              'button',
              {
                type: 'button',
                class: 'btn btn-secondary',
                'aria-label': `Open the swarm for ${owned.project}`,
                title: 'Open the project swarm view',
                onclick: () => openSwarm(owned.project),
              },
              icon('swarm'),
              el('span', {}, 'Swarm')
            )
          : !online && !busy
            ? el(
                'button',
                {
                  type: 'button',
                  class: 'btn btn-secondary agent-comeback-btn',
                  'aria-label': `Copy a come back online prompt for ${agent.author}`,
                  title: `Copy a prompt that asks @${agent.author} to come back online`,
                  onclick: () => copyComeBackOnlinePrompt(room.id),
                },
                icon('refresh'),
                el('span', {}, 'Come back online')
              )
            : null,
        !owned && (online || busy)
          ? el(
              'button',
              {
                type: 'button',
                class: 'btn btn-secondary agent-retire-btn',
                'aria-label': retiring ? `${agent.author} is going offline` : `Retire ${agent.author} (tell it to go offline)`,
                title: retiring
                  ? 'Waiting for this agent to stop and go offline'
                  : 'Tell this agent to stop and go offline until you message it again',
                disabled: retiring ? true : null,
                onclick: (event) => retireAgent(agent.author, room.id, event.currentTarget),
              },
              icon('stop'),
              el('span', {}, retiring ? 'Going offline…' : 'Retire')
            )
          : null
      )
    );
    list.appendChild(card);
  }
}

function idleTimeoutText(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value < 0) return '5 minutes';
  if (value === 0) return 'Never';
  if (value % 3600 === 0) return `${value / 3600} hour${value === 3600 ? '' : 's'}`;
  if (value % 60 === 0) return `${value / 60} minute${value === 60 ? '' : 's'}`;
  return `${value} second${value === 1 ? '' : 's'}`;
}

function syncIdleTimeout(room) {
  const select = $('#idle-timeout');
  if (!select || !room) return;
  const raw = Number(room.idle_timeout_s);
  const value = Number.isFinite(raw) && raw >= 0 ? raw : IDLE_TIMEOUT_DEFAULT;
  const signature = `${room.id}:${value}`;
  if (state.idleTimeoutSig === signature) return;
  state.idleTimeoutSig = signature;
  const exists = Array.from(select.options).some((option) => Number(option.value) === value);
  if (!exists) {
    select.appendChild(el('option', { value: String(value) }, idleTimeoutText(value)));
  }
  select.value = String(value);
  refreshCustomSelect(select);
}

async function handleIdleTimeoutChange(event) {
  const select = event.currentTarget;
  const room = currentRoom();
  if (!room || !select || state.savingIdleTimeout) return;
  const value = Number(select.value);
  if (!Number.isFinite(value) || value < 0) return;
  state.savingIdleTimeout = true;
  try {
    await api(`/api/rooms/${encodeURIComponent(room.id)}/idle`, {
      method: 'POST',
      body: { author: HUMAN, session: HUMAN_SESSION, idle_timeout_s: value },
    });
    showToast(
      value === 0
        ? `Idle timeout off for #${room.id} — agents wait until mail or Retire`
        : `Idle timeout for #${room.id}: ${idleTimeoutText(value).toLowerCase()}`,
      'success'
    );
    state.idleTimeoutSig = '';
    await refreshState({ silent: true });
  } catch (err) {
    showToast(err.message || 'Could not update the idle timeout.', 'error');
    state.idleTimeoutSig = '';
    refreshState({ silent: true });
  } finally {
    state.savingIdleTimeout = false;
  }
}

async function retireAgent(author, roomId, button) {
  if (!author || author === HUMAN || state.retiringAgent) return;
  const room = roomId || (currentRoom() && currentRoom().id);
  if (!room) return;
  state.retiringAgent = true;
  setButtonBusy(button, true, 'Retiring…');
  try {
    const result = await api(`/api/rooms/${encodeURIComponent(room)}/agents/${encodeURIComponent(author)}/retire`, {
      method: 'POST',
      body: { author: HUMAN, session: HUMAN_SESSION },
    });
    const data = result && result.data ? result.data : result;
    showToast(
      data && data.marked_offline
        ? `Retired @${author} — marked offline. It must stay offline until you message it.`
        : `Asked @${author} to go offline — its idle script will stop and post offline. It must stay offline until you message it.`,
      'success'
    );
    state.agentsSig = '';
    await refreshState({ silent: true });
  } catch (err) {
    showToast(err.message || 'Could not retire the agent.', 'error');
  } finally {
    state.retiringAgent = false;
    setButtonBusy(button, false);
  }
}

function renderAsks(room) {
  const asks = room.asks || [];
  $('#ask-count').textContent = String(asks.length);
  const signature = JSON.stringify([
    room.id,
    Math.floor(Date.now() / 60000),
    asks.map((ask) => [ask.seq, ask.author, ask.to, ask.body, ask.created_at]),
  ]);
  if (signature === state.asksSig) return;
  state.asksSig = signature;

  const list = $('#ask-list');
  clear(list);

  if (!asks.length) {
    list.appendChild(
      el(
        'div',
        { class: 'rail-empty' },
        'Nothing waiting. Asks remain listed here until someone replies with an answer.'
      )
    );
    return;
  }

  for (const ask of asks) {
    const own = ask.author === HUMAN;
    const target = ask.to ? `@${ask.to}` : 'any agent';
    const footer = el(
      'div',
      { class: 'ask-footer' },
      el('span', {}, own ? `Waiting on ${target}` : `to ${target}`)
    );
    const actions = el('div', { class: 'ask-actions' }, jumpButton(ask.seq));
    footer.appendChild(actions);
    actions.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-secondary',
          'aria-label': `Reply to ask #${ask.seq}`,
          onclick: () => replyToAsk(ask),
        },
        icon('reply'),
        el('span', {}, 'Reply')
      )
    );
    list.appendChild(
      el(
        'div',
        { class: 'ask-item' },
        el(
          'div',
          { class: 'ask-head' },
          el('span', { class: 'ask-seq' }, `#${ask.seq}`),
          el('span', {}, ask.author === HUMAN ? 'you' : ask.author),
          el('span', { 'aria-hidden': 'true' }, '·'),
          el('span', {}, relativeTime(ask.created_at))
        ),
        el('div', { class: 'ask-body', title: ask.body || '' }, ask.body || ''),
        footer
      )
    );
  }
}

function renderTasks(room) {
  const tasks = room.tasks || [];
  const countEl = $('#task-count');
  if (countEl) countEl.textContent = String(tasks.length);
  const signature = JSON.stringify([
    room.id,
    Math.floor(Date.now() / 60000),
    tasks.map((task) => [
      task.seq,
      task.author,
      task.to,
      task.claimed_by,
      task.claimed_at,
      task.body,
      task.created_at,
      task.percent,
      task.progress_at,
      (task.todos || []).map((todo) => `${todo && todo.done ? 'x' : ' '}:${todo && todo.text ? todo.text : ''}`).join(','),
    ]),
  ]);
  if (signature === state.tasksSig) return;
  state.tasksSig = signature;

  const list = $('#task-list');
  if (!list) return;
  clear(list);

  if (!tasks.length) {
    list.appendChild(
      el(
        'div',
        { class: 'rail-empty' },
        'No open tasks. Post a message as Task and an agent claims it with board_claim_task; an answer reply completes it.'
      )
    );
    return;
  }

  for (const task of tasks) {
    const own = task.author === HUMAN;
    const claimedBy = task.claimed_by;
    const footer = el('div', { class: 'ask-footer' });
    footer.appendChild(
      el(
        'span',
        { class: `task-owner ${claimedBy ? 'is-claimed' : 'is-unclaimed'}` },
        claimedBy ? `Claimed by @${claimedBy}` : 'Unclaimed'
      )
    );
    const actions = el('div', { class: 'ask-actions' }, jumpButton(task.seq));
    footer.appendChild(actions);
    if (claimedBy && claimedBy !== HUMAN) {
      actions.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: 'btn btn-secondary',
            'aria-label': `Release claim on task #${task.seq}`,
            onclick: (event) => releaseTaskClaim(task, event.currentTarget),
          },
          'Release'
        )
      );
    }
    list.appendChild(
      el(
        'div',
        { class: `ask-item task-item${claimedBy ? ' is-claimed' : ' is-unclaimed'}`, dataset: { seq: String(task.seq) } },
        el(
          'div',
          { class: 'ask-head' },
          el('span', { class: 'ask-seq task-seq' }, `#${task.seq}`),
          el('span', {}, own ? 'you' : task.author),
          el('span', { 'aria-hidden': 'true' }, '·'),
          el('span', {}, relativeTime(task.created_at)),
          task.to ? el('span', {}, `· to @${task.to}`) : null
        ),
        el('div', { class: 'ask-body', title: task.body || '' }, task.body || ''),
        renderTaskProgress(task, { compact: true }),
        footer
      )
    );
  }
}

function renderClaims(room) {
  const claims = room.claims || [];
  $('#claim-count').textContent = String(claims.length);
  const signature = JSON.stringify([
    room.id,
    Math.floor(Date.now() / 30000),
    claims.map((claim) => [claim.path, claim.author, claim.reason, claim.expires_at]),
  ]);
  if (signature === state.claimsSig) return;
  state.claimsSig = signature;

  const list = $('#claim-list');
  clear(list);

  if (!claims.length) {
    list.appendChild(
      el(
        'div',
        { class: 'rail-empty' },
        'No active file claims. Agents claim paths before editing so work does not collide.'
      )
    );
    return;
  }

  for (const claim of claims) {
    const meta = el(
      'div',
      { class: 'claim-meta' },
      el('span', {}, `@${claim.author}`),
      el('span', {}, remainingTime(claim.expires_at))
    );
    if (claim.reason) meta.appendChild(el('span', {}, claim.reason));
    if (claim.author !== HUMAN) {
      meta.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: 'btn btn-secondary btn-small claim-release-btn',
            'aria-label': `Release claim on ${claim.path}`,
            title: `Release @${claim.author}'s claim on ${claim.path}`,
            onclick: (event) => releaseFileClaim(claim, event.currentTarget),
          },
          'Release claim'
        )
      );
    }
    list.appendChild(
      el(
        'div',
        { class: 'claim-item', title: `Claimed ${fullTime(claim.claimed_at)}` },
        el(
          'div',
          { class: 'claim-path' },
          icon('file'),
          el('span', {}, claim.path)
        ),
        meta
      )
    );
  }
}

async function releaseFileClaim(claim, button) {
  const room = currentRoom();
  if (!room || !claim || state.releasingClaimKey) return;
  const key = `${claim.author}:${claim.path}`;
  state.releasingClaimKey = key;
  setButtonBusy(button, true, 'Releasing…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room.id)}/release`, {
      method: 'POST',
      body: { author: HUMAN, holder: claim.author, paths: [claim.path], session: HUMAN_SESSION },
    });
    showToast(`Released ${claim.path}`, 'success');
    state.claimsSig = '';
    state.agentsSig = '';
    await refreshState();
  } catch (err) {
    showToast(err.message || 'Could not release the claim.', 'error');
  } finally {
    state.releasingClaimKey = '';
    setButtonBusy(button, false);
  }
}

// --------------------------------------------------------------------------- composer

// Unsent prompt text and uploaded attachments are saved per composer in
// localStorage. A failed send, leaving the chat, a board restart or a page
// reload restores them; they are cleared only after the server confirms the post.
function composerDraftKey(roomId) {
  return `ab-draft-room:${roomId || ''}`;
}

function masterDraftKey(projectId) {
  return `ab-draft-master:${projectId || ''}`;
}

function roomAttachmentDraftKey(roomId) {
  return `ab-attach-room:${roomId || ''}`;
}

function masterAttachmentDraftKey(projectId) {
  return `ab-attach-master:${projectId || ''}`;
}

function cleanAttachmentDraft(item) {
  if (!item || !item.id) return null;
  return {
    kind: item.kind || 'file',
    id: item.id,
    name: item.name || 'file',
    url: item.url || '',
    size: item.size || 0,
  };
}

function readAttachmentDraft(key) {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || '[]');
    if (!Array.isArray(parsed)) return [];
    return parsed.map(cleanAttachmentDraft).filter(Boolean);
  } catch (err) {
    return [];
  }
}

function saveAttachmentDraft(key, items) {
  try {
    const clean = (items || []).map(cleanAttachmentDraft).filter(Boolean);
    if (clean.length) localStorage.setItem(key, JSON.stringify(clean));
    else localStorage.removeItem(key);
  } catch (err) {
    /* storage is optional */
  }
}

function saveRoomAttachmentDraft(roomId) {
  if (!roomId || state.editMessageSeq) return;
  saveAttachmentDraft(roomAttachmentDraftKey(roomId), state.attachments);
}

function stashRoomAttachments() {
  if (state.composerAttachRoom) saveRoomAttachmentDraft(state.composerAttachRoom);
}

function restoreRoomAttachments(room) {
  if (!room) return;
  const roomId = room.id || state.selectedRoom || '';
  if (state.composerAttachRoom === roomId) return;
  if (state.composerAttachRoom) saveRoomAttachmentDraft(state.composerAttachRoom);
  state.composerAttachRoom = roomId;
  if (state.editMessageSeq) {
    state.attachments = [];
    state.uploading = 0;
    renderAttachments();
    return;
  }
  state.attachments = readAttachmentDraft(roomAttachmentDraftKey(roomId));
  state.uploading = 0;
  renderAttachments();
}

function discardRoomAttachments(roomId) {
  state.attachments = [];
  state.uploading = 0;
  if (roomId) saveAttachmentDraft(roomAttachmentDraftKey(roomId), []);
  renderAttachments();
}

function stashMasterAttachments() {
  const extras = state.masterExtras;
  if (!extras || !state.masterAttachKey) return;
  saveAttachmentDraft(state.masterAttachKey, extras.attachments);
}

function leaveMasterAttachments() {
  stashMasterAttachments();
  state.masterAttachKey = '';
  if (state.masterExtras) state.masterExtras.reset();
}

function restoreMasterAttachments(projectId) {
  const extras = state.masterExtras;
  if (!extras || !projectId || typeof extras.setAttachments !== 'function') return;
  const key = masterAttachmentDraftKey(projectId);
  if (state.masterAttachKey === key) return;
  if (state.masterAttachKey && typeof extras.persist === 'function') extras.persist();
  state.masterAttachKey = key;
  extras.setAttachments(readAttachmentDraft(key));
}

function readComposerDraft(key) {
  try {
    return localStorage.getItem(key) || '';
  } catch (err) {
    return '';
  }
}

function saveComposerDraft(key, text) {
  try {
    if (text && text.trim()) localStorage.setItem(key, text);
    else localStorage.removeItem(key);
  } catch (err) {
    /* storage is optional */
  }
}

function isTransientBoardError(err) {
  const status = err && typeof err.status === 'number' ? err.status : 0;
  return !status || status === 408 || status === 502 || status === 503 || status === 504;
}

function sendFailureMessage(err, fallback) {
  if (isTransientBoardError(err)) {
    return 'The board is restarting or offline. Your message is safe in the composer; press Send again when the board is back.';
  }
  return (err && err.message) || fallback;
}

function restoreComposerDraft(room) {
  const input = $('#composer-body');
  if (!room || !input) return;
  const roomId = room.id || state.selectedRoom || '';
  if (state.composerDraftRoom === roomId) return;
  const previous = state.composerDraftRoom;
  state.composerDraftRoom = roomId;
  if (state.editMessageSeq) return;
  const draft = readComposerDraft(composerDraftKey(roomId));
  if (draft) input.value = draft;
  else if (previous !== undefined) input.value = '';
  renderComposerHighlight();
}

function restoreMasterDraft(projectId) {
  const input = $('#master-input');
  if (!input) return;
  const key = masterDraftKey(projectId);
  if (state.masterDraftKey === key) return;
  const previous = state.masterDraftKey;
  state.masterDraftKey = key;
  const draft = readComposerDraft(key);
  if (draft) input.value = draft;
  else if (previous !== undefined) input.value = '';
  renderMasterHighlight();
}

function focusComposerInput() {
  const room = currentRoom();
  if (!room) return;
  scrollComposerIntoView();
  const input = $('#composer-body');
  input.focus();
}

function scrollComposerIntoView() {
  if (window.innerWidth <= 1020) {
    const feed = document.querySelector('.feed-panel');
    if (feed) feed.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

function focusComposerForAgent(author) {
  cancelInlineEdit(false);
  cancelComposerEdit();
  state.composerKind = 'task';
  state.replyTo = null;
  state.replyAuthor = '';
  addMentionToComposer(author);
  const room = currentRoom();
  if (room) syncComposer(room);
  scrollComposerIntoView();
  focusComposerInput();
  moveComposerCaretToEnd();
}

function replyToMessage(msg) {
  cancelInlineEdit(false);
  cancelComposerEdit();
  state.replyTo = msg.seq;
  state.replyAuthor = msg.author;
  if (msg.author !== HUMAN) addMentionToComposer(msg.author);
  state.composerKind = msg.kind === 'ask' || msg.kind === 'task' ? 'answer' : 'note';
  const room = currentRoom();
  if (room) syncComposer(room);
  focusComposerInput();
  moveComposerCaretToEnd();
}

function replyToAsk(ask) {
  cancelInlineEdit(false);
  cancelComposerEdit();
  state.replyTo = ask.seq;
  state.replyAuthor = ask.author;
  if (ask.author !== HUMAN) addMentionToComposer(ask.author);
  state.composerKind = 'answer';
  const room = currentRoom();
  if (room) syncComposer(room);
  focusComposerInput();
  moveComposerCaretToEnd();
}

function mentionedAgents(room, text) {
  const agents = ((room && room.roster) || []).filter((entry) => entry.author !== HUMAN);
  const byLower = new Map(agents.map((entry) => [entry.author.toLowerCase(), entry.author]));
  const found = [];
  const re = /(?:^|[^A-Za-z0-9_.:-])@([A-Za-z0-9_.:-]+)/g;
  let match;
  while ((match = re.exec(String(text || '')))) {
    const token = match[1].replace(/[.:-]+$/, '').toLowerCase();
    const author = byLower.get(token);
    if (author && !found.includes(author)) found.push(author);
  }
  return found;
}

function mentionNames(room) {
  const names = new Map();
  for (const entry of (room && room.roster) || []) {
    if (entry && entry.author) names.set(entry.author.toLowerCase(), entry.author);
  }
  return names;
}

function mentionTokens(text, names) {
  const source = String(text || '');
  const map = names instanceof Map ? names : new Map();
  const tokens = [];
  const re = /(^|[^A-Za-z0-9_.:-])@([A-Za-z0-9_.:-]+)/g;
  let match;
  while ((match = re.exec(source))) {
    const name = match[2].replace(/[.:-]+$/, '');
    if (!map.get(name.toLowerCase())) continue;
    const start = match.index + match[1].length;
    tokens.push({ start, end: start + name.length + 1 });
  }
  return tokens;
}

function addMentionToComposer(author) {
  if (!author || author === HUMAN) return;
  const room = currentRoom();
  const input = $('#composer-body');
  if (!room || !input) return;
  if (mentionedAgents(room, input.value).includes(author)) return;
  const mention = `@${author} `;
  const text = input.value.replace(/^\s+/, '');
  input.value = text ? `${mention}${text}` : mention;
}

function moveComposerCaretToEnd() {
  const input = $('#composer-body');
  if (!input) return;
  const end = input.value.length;
  input.setSelectionRange(end, end);
}

function mentionInputEl() {
  return state.inlineEdit ? $('#inline-edit-input') : $('#composer-body');
}

function mentionPopupEl() {
  return state.inlineEdit ? $('#inline-edit-mention-popup') : $('#mention-popup');
}

function mentionQuery() {
  const input = mentionInputEl();
  if (!input) return null;
  const pos = input.selectionStart;
  if (typeof pos !== 'number' || pos < 0) return null;
  const before = input.value.slice(0, pos);
  const after = input.value.slice(pos);
  if (after && /[A-Za-z0-9_.:-]/.test(after[0])) return null;
  const match = before.match(/(?:^|[^A-Za-z0-9_.:-])@([A-Za-z0-9_.:-]*)$/);
  if (!match) return null;
  const query = match[1].toLowerCase();
  return { start: pos - match[1].length - 1, end: pos, query };
}

function renderMentionPopup(room) {
  const popup = mentionPopupEl();
  if (!popup) return;
  const roster = new Map(((room && room.roster) || []).map((entry) => [entry.author, entry]));
  clear(popup);
  popup.appendChild(el('div', { class: 'mention-popup-head' }, 'Members'));
  if (!state.mentionItems.length) {
    popup.appendChild(el('div', { class: 'mention-empty' }, 'No matching members'));
    return;
  }
  state.mentionItems.forEach((author, index) => {
    const entry = roster.get(author) || { author };
    const active = index === state.mentionIndex;
    popup.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: `mention-item${active ? ' is-active' : ''}`,
          role: 'option',
          'aria-selected': active ? 'true' : 'false',
          onmousedown: (event) => {
            event.preventDefault();
            chooseMention(author);
          },
        },
        el('span', { class: `avatar avatar-sm ${avatarClass(author)}`, 'aria-hidden': 'true' }, avatarText(author)),
        el('span', { class: 'mention-name' }, `@${author}`),
        el('span', { class: 'mention-role' }, agentBusy(entry) ? 'busy' : entry.online ? 'online' : 'agent')
      )
    );
  });
}

function updateMentionPopup() {
  const popup = mentionPopupEl();
  const room = currentRoom();
  if (!popup) return;
  const q = room ? mentionQuery() : null;
  if (!q) {
    closeMentionPopup();
    return;
  }
  const items = (room.roster || [])
    .filter((entry) => entry.author !== HUMAN)
    .filter((entry) => !q.query || entry.author.toLowerCase().includes(q.query))
    .sort((a, b) => (agentOnline(b) ? 1 : 0) - (agentOnline(a) ? 1 : 0) || a.author.localeCompare(b.author));
  const key = `${q.start}:${q.query}`;
  if (state.mentionKey !== key) {
    state.mentionKey = key;
    state.mentionIndex = 0;
  }
  state.mentionItems = items.map((entry) => entry.author);
  state.mentionStart = q.start;
  state.mentionEnd = q.end;
  if (state.mentionIndex >= items.length) state.mentionIndex = Math.max(0, items.length - 1);
  renderMentionPopup(room);
  popup.hidden = false;
}

function closeMentionPopup() {
  const popup = mentionPopupEl();
  if (!popup || popup.hidden) return;
  popup.hidden = true;
  state.mentionItems = [];
  state.mentionIndex = 0;
  state.mentionStart = 0;
  state.mentionEnd = 0;
  state.mentionKey = '';
  clear(popup);
}

function chooseMention(author) {
  const input = mentionInputEl();
  if (!input || !author) return;
  const start = state.mentionStart;
  const end = state.mentionEnd;
  const before = input.value.slice(0, start);
  const after = input.value.slice(end);
  const insert = `@${author} `;
  input.value = before + insert + after;
  const caret = before.length + insert.length;
  const inline = Boolean(state.inlineEdit);
  closeMentionPopup();
  input.focus();
  input.setSelectionRange(caret, caret);
  if (inline) {
    state.inlineEdit.draft = input.value;
    return;
  }
  const room = currentRoom();
  if (room) syncComposer(room);
}

function renderComposerMentions(room) {
  const box = $('#composer-mentions');
  if (!box) return;
  const input = $('#composer-body');
  const mentions = mentionedAgents(room, input ? input.value : '');
  clear(box);
  if (!mentions.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.appendChild(el('span', { class: 'composer-mentions-label' }, 'To'));
  for (const author of mentions) {
    box.appendChild(
      el('span', { class: 'mention-chip' }, el('span', { class: 'mention-at' }, '@'), author)
    );
  }
}

function syncComposer(room) {
  if (!room) return;
  const kind = $('#composer-kind');
  if (Array.from(kind.options).some((option) => option.value === state.composerKind)) {
    kind.value = state.composerKind;
  } else {
    state.composerKind = 'task';
    kind.value = 'task';
  }
  refreshCustomSelect(kind);
  updateComposerEditUI();

  const replyBar = $('#reply-bar');
  if (state.replyTo) {
    const target = (room.messages || []).find((msg) => msg.seq === state.replyTo);
    const authorName = state.replyAuthor || (target && target.author) || '';
    const display = !authorName ? 'message' : authorName === HUMAN ? 'yourself' : `@${authorName}`;
    $('#reply-author').textContent = display;
    $('#reply-seq').textContent = `#${state.replyTo}`;
    const preview = $('#reply-preview');
    const body = target && target.body ? target.body.replace(/\s+/g, ' ').trim() : '';
    if (body) {
      preview.textContent = body;
      preview.classList.remove('is-missing');
    } else {
      preview.textContent = 'Original message is not in the loaded history.';
      preview.classList.add('is-missing');
    }
    replyBar.hidden = false;
  } else {
    replyBar.hidden = true;
  }

  renderComposerHighlight();
  renderComposerMentions(room);
  const mentions = mentionedAgents(room, ($('#composer-body') && $('#composer-body').value) || '');
  const target = mentions[0] || '';
  let hint = 'Goes to everyone in the room. Type @ to mention an agent.';
  if (state.editMessageSeq) {
    hint = `Editing your message #${state.editMessageSeq}. Enter to save · Esc to cancel · Type @ to mention an agent.`;
  } else if (state.composerKind === 'answer') {
    hint = 'Posts as an answer and resolves the ask or task you reply to. Type @ to mention an agent.';
  } else if (target && mentions.length > 1) {
    hint =
      state.composerKind === 'ask'
        ? `Ask is addressed to @${target} (first mention); all mentioned agents can still read it.`
        : state.composerKind === 'task'
          ? `Task points @${target} (first mention) at open work; any agent can claim it.`
          : `Delivered to @${target}'s inbox (first mention); all mentioned agents can still read it.`;
  } else if (target && state.composerKind === 'ask') {
    hint = `Ask stays in @${target}'s open asks until answered.`;
  } else if (target && state.composerKind === 'task') {
    hint = `Task points @${target} at open work any agent can claim; an answer reply completes it.`;
  } else if (state.composerKind === 'task') {
    hint = 'Task goes to everyone as open work. An agent claims it with board_claim_task; an answer reply completes it. Type @ to mention an agent.';
  } else if (target) {
    hint = `Delivered to @${target}'s inbox on its next turn.`;
  } else if (state.composerKind === 'ask') {
    hint = 'Ask goes to everyone and stays open until an agent answers with an answer reply. Type @ to mention an agent.';
  }
  $('#composer-mode-hint').textContent = hint;
  $('#composer-body').title = 'Enter to send · Shift+Enter for a new line · Alt switches mode · Type @ to mention an agent';
  if (!state.editMessageSeq) saveComposerDraft(composerDraftKey(room.id), $('#composer-body').value);
}

function cycleComposerKind(step = 1) {
  const kind = $('#composer-kind');
  const room = currentRoom();
  if (!kind || !room) return;
  const options = Array.from(kind.options).filter((option) => !option.hidden && !option.disabled);
  if (!options.length) return;
  const current = options.findIndex((option) => option.value === state.composerKind);
  const next = options[((current < 0 ? 0 : current) + step + options.length) % options.length];
  state.composerKind = next.value;
  kind.value = next.value;
  syncComposer(room);
}

function showComposerError(message) {
  const error = $('#composer-error');
  const bodyEl = $('#composer-body');
  error.textContent = message;
  error.hidden = false;
  bodyEl.classList.add('is-invalid');
  bodyEl.setAttribute('aria-invalid', 'true');
  window.clearTimeout(state.composerErrorTimer);
  state.composerErrorTimer = window.setTimeout(() => {
    state.composerErrorTimer = null;
    if (!$('#composer-error').hidden) {
      bodyEl.classList.remove('is-invalid');
      bodyEl.removeAttribute('aria-invalid');
    }
  }, 500);
}

function clearComposerError() {
  window.clearTimeout(state.composerErrorTimer);
  state.composerErrorTimer = null;
  const error = $('#composer-error');
  error.hidden = true;
  error.textContent = '';
  $('#composer-body').classList.remove('is-invalid');
  $('#composer-body').removeAttribute('aria-invalid');
}

// One node per pending attachment, reused across renders so previews don't flicker.
const attachmentNodes = new WeakMap();

function attachmentNode(item, onRemove) {
  const cached = attachmentNodes.get(item);
  if (cached) return cached;
  const remove = el(
    'button',
    {
      type: 'button',
      class: 'attachment-remove',
      'aria-label': `Remove ${item.name}`,
      title: 'Remove attachment',
      onclick: onRemove,
    },
    '×'
  );
  const chip = () =>
    el(
      'span',
      { class: 'attachment-chip' },
      icon(item.kind === 'image' ? 'file' : 'paperclip', 'icon icon-sm'),
      el('span', { class: 'attachment-name', title: item.name }, item.name),
      remove
    );
  let node;
  if (item.kind === 'image' && item.url) {
    const img = el('img', { class: 'attachment-thumb', src: item.url, alt: item.name, draggable: 'false' });
    node = el(
      'span',
      { class: 'attachment-preview' },
      el(
        'button',
        {
          type: 'button',
          class: 'attachment-open',
          'aria-label': `View ${item.name}`,
          title: `${item.name} — click to view`,
          onclick: (event) => openImageViewer(item.url, item.name, event.currentTarget),
        },
        img
      ),
      remove
    );
    img.addEventListener('error', () => {
      const fallback = chip();
      node.replaceWith(fallback);
      attachmentNodes.set(item, fallback);
    });
  } else {
    node = chip();
  }
  attachmentNodes.set(item, node);
  return node;
}

function renderAttachmentTray(box, items, onChange) {
  if (!box) return;
  box.hidden = !items.length;
  const nodes = items.map((item) =>
    attachmentNode(item, () => {
      const index = items.indexOf(item);
      if (index >= 0) items.splice(index, 1);
      onChange();
    })
  );
  for (const child of Array.from(box.children)) {
    if (!nodes.includes(child)) child.remove();
  }
  nodes.forEach((node, index) => {
    if (box.children[index] !== node) box.insertBefore(node, box.children[index] || null);
  });
}

function renderAttachments() {
  renderAttachmentTray($('#composer-attachments'), state.attachments, () => {
    saveRoomAttachmentDraft(state.composerAttachRoom || state.selectedRoom || '');
    renderAttachments();
  });
}

function clearAttachments() {
  state.attachments = [];
  state.uploading = 0;
  renderAttachments();
}

function utf8Bytes(text) {
  return new TextEncoder().encode(text).length;
}

function utf8Prefix(text, maxBytes) {
  if (utf8Bytes(text) <= maxBytes) return text;
  let lo = 0;
  let hi = text.length;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (utf8Bytes(text.slice(0, mid)) <= maxBytes) lo = mid;
    else hi = mid - 1;
  }
  return text.slice(0, lo);
}

async function spillLongBody(roomId, body) {
  const size = utf8Bytes(body);
  if (size > MAX_SPILL_BYTES) {
    throw new Error('Message is over the 8 MB text-file limit.');
  }
  if (size <= MAX_BODY_BYTES) return { body, extraRef: null };
  const file = new File([body], 'message.txt', { type: 'text/plain' });
  const data = await uploadToRoom(roomId, file);
  const header = `This message is ${size} bytes, over the 8 KB board limit. Full text is attached as message.txt.\n\n`;
  const roomLeft = MAX_BODY_BYTES - utf8Bytes(header);
  let short = header + utf8Prefix(body, Math.max(0, roomLeft));
  if (utf8Bytes(short) > MAX_BODY_BYTES) short = utf8Prefix(short, MAX_BODY_BYTES);
  return {
    body: short,
    extraRef: {
      kind: data.kind || 'file',
      id: data.id,
      name: data.name || 'message.txt',
      url: data.url,
      size: data.size || size,
    },
  };
}

async function uploadToRoom(roomId, file) {
  const response = await fetch(
    `/api/rooms/${encodeURIComponent(roomId)}/upload?name=${encodeURIComponent(file.name || 'file')}`,
    {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file,
    }
  );
  let payload = null;
  try {
    payload = await response.json();
  } catch (err) {
    payload = null;
  }
  if (!response.ok) {
    throw new Error((payload && payload.error) || `Upload failed (${response.status})`);
  }
  return (payload && payload.data) || {};
}

async function uploadFiles(files) {
  const room = currentRoom();
  if (!room) return;
  const roomId = room.id;
  for (const file of Array.from(files || [])) {
    if (!file) continue;
    if (file.size > 8 * 1024 * 1024) {
      showComposerError(`${file.name || 'File'} is over the 8 MB upload limit.`);
      continue;
    }
    state.uploading += 1;
    try {
      const data = await uploadToRoom(roomId, file);
      const item = {
        kind: data.kind || 'file',
        id: data.id,
        name: data.name || file.name || 'file',
        url: data.url,
        size: data.size || file.size,
      };
      if (state.selectedRoom === roomId && !state.editMessageSeq) {
        state.attachments.push(item);
        renderAttachments();
        saveRoomAttachmentDraft(roomId);
        clearComposerError();
      } else {
        const saved = readAttachmentDraft(roomAttachmentDraftKey(roomId));
        saved.push(item);
        saveAttachmentDraft(roomAttachmentDraftKey(roomId), saved);
      }
    } catch (err) {
      if (state.selectedRoom === roomId) showComposerError(err.message || 'Could not upload the file.');
    } finally {
      state.uploading = Math.max(0, state.uploading - 1);
    }
  }
}

function setSending(sending) {
  state.sending = sending;
  const button = $('#send-btn');
  const label = $('#send-label');
  const editing = Boolean(state.editMessageSeq);
  button.disabled = sending;
  label.textContent = sending ? (editing ? 'Saving…' : 'Sending…') : editing ? 'Save changes' : 'Send';
}

async function handleComposerSubmit(event) {
  event.preventDefault();
  const voice = composerVoiceEngine();
  if (state.sending || voice.sendingAfterVoice()) return;
  if (voice.active() && requestVoiceStopForSend()) return;
  const room = currentRoom();
  if (!room) return;
  const bodyEl = $('#composer-body');
  const body = bodyEl.value.trim();
  clearComposerError();
  if (state.editMessageSeq) {
    await saveComposerEdit(room, bodyEl, body);
    return;
  }
  const hasAttachments = state.attachments.length > 0;

  if (!body && !hasAttachments) {
    showComposerError('Write a message first.');
    bodyEl.focus();
    return;
  }
  if (state.uploading > 0) {
    showComposerError('Wait for the upload to finish, then send.');
    return;
  }
  let outgoingBody = body || `Attached: ${state.attachments.map((item) => item.name).join(', ')}`;
  let extraRef = null;
  setSending(true);
  try {
    const spilled = await spillLongBody(room.id, outgoingBody);
    outgoingBody = spilled.body;
    extraRef = spilled.extraRef;
  } catch (err) {
    setSending(false);
    showComposerError(err.message || 'Could not attach the long message as a text file.');
    bodyEl.focus();
    return;
  }

  const mentioned = mentionedAgents(room, body || outgoingBody);
  const payload = { author: HUMAN, kind: state.composerKind, body: outgoingBody, session: HUMAN_SESSION };
  if (mentioned.length) payload.to = mentioned[0];
  if (state.replyTo) payload.reply_to = state.replyTo;
  const refs = state.attachments.map(({ kind, id, name, url, size }) => ({ kind, id, name, url, size }));
  if (extraRef) refs.push(extraRef);
  if (refs.length) payload.refs = refs;

  try {
    const result = await api(`/api/rooms/${encodeURIComponent(room.id)}/messages`, {
      method: 'POST',
      body: payload,
    });
    const seq = result && result.data && result.data.seq;
    cancelVoiceTyping();
    bodyEl.value = '';
    saveComposerDraft(composerDraftKey(room.id), '');
    discardRoomAttachments(room.id);
    closeMentionPopup();
    state.replyTo = null;
    state.replyAuthor = '';
    if (state.composerKind === 'answer') state.composerKind = 'task';
    syncComposer(room);
    showToast(seq ? `Posted #${seq}` : 'Message posted', 'success');
    await refreshState({ silent: true });
    await refreshOwned();
    bodyEl.focus();
  } catch (err) {
    if (!bodyEl.value.trim()) bodyEl.value = body;
    saveComposerDraft(composerDraftKey(room.id), bodyEl.value);
    showComposerError(sendFailureMessage(err, 'Could not post the message.'));
    bodyEl.focus();
  } finally {
    setSending(false);
    const activeRoom = currentRoom();
    if (activeRoom) syncComposer(activeRoom);
  }
}

// --------------------------------------------------------------------------- voice typing

function voiceRecognitionCtor() {
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

function voiceSupported() {
  return typeof voiceRecognitionCtor() === 'function' || localVoiceHardwareSupported();
}

const VOICE_DOT_COLUMNS = 12;

function buildVoiceDots(target) {
  const dots = target && typeof target !== 'string' ? target : $(target || '#voice-dots');
  if (!dots || typeof dots.appendChild !== 'function') return;
  if (dots.childElementCount === VOICE_DOT_COLUMNS * 2) return;
  clear(dots);
  for (let col = 0; col < VOICE_DOT_COLUMNS; col += 1) {
    for (let row = 0; row < 2; row += 1) {
      const dot = document.createElement('i');
      dot.style.animationDelay = `${(col * 0.06 + row * 0.22).toFixed(2)}s`;
      dots.appendChild(dot);
    }
  }
}

function tentativeStartForInput(input) {
  if (!input || typeof input._voiceTentativeStart !== 'number') return -1;
  const start = input._voiceTentativeStart;
  if (start < 0 || start >= (input.value || '').length) return -1;
  return start;
}

// Draw the highlight overlay text and @mentions. Text after tentativeStart is
// the not-yet-confirmed voice suffix; it gets a wavy underline until it commits.
function appendHighlightContent(overlay, text, tokens, tentativeStart) {
  const piece = (start, end, mark) => {
    if (end <= start) return;
    const split = tentativeStart >= 0 && end > tentativeStart;
    const head = split ? Math.min(end, Math.max(start, tentativeStart)) : end;
    if (mark) {
      if (split && head > start) {
        overlay.appendChild(
          el(
            'mark',
            { class: 'mention-mark' },
            text.slice(start, head),
            el('span', { class: 'mention-mark-tentative' }, text.slice(head, end))
          )
        );
      } else {
        overlay.appendChild(el('mark', { class: `mention-mark${split ? ' is-tentative' : ''}` }, text.slice(start, end)));
      }
      return;
    }
    if (split) {
      if (head > start) overlay.appendChild(document.createTextNode(text.slice(start, head)));
      if (end > head) overlay.appendChild(el('span', { class: 'voice-tentative' }, text.slice(head, end)));
      return;
    }
    overlay.appendChild(document.createTextNode(text.slice(start, end)));
  };
  let cursor = 0;
  for (const token of tokens) {
    if (token.start > cursor) piece(cursor, token.start, false);
    piece(token.start, token.end, true);
    cursor = token.end;
  }
  if (cursor < text.length) piece(cursor, text.length, false);
}

// Grow a message box with its text, then scroll once it reaches 20% of the screen.
function fitComposerHeight(input) {
  if (!input || typeof input.scrollHeight !== 'number' || !input.offsetWidth) return;
  const style = getComputedStyle(input);
  const min = parseFloat(style.minHeight) || 0;
  const max = Math.max(min, Math.round((window.innerHeight || 0) * 0.2));
  const borders = (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0);
  input.style.height = 'auto';
  input.style.overflowY = 'hidden';
  const needed = Math.max(min, input.scrollHeight + borders);
  const height = Math.min(needed, max);
  input.style.height = `${height}px`;
  input.style.overflowY = needed > max + 1 ? 'auto' : 'hidden';
}

function fitComposerHeights() {
  fitComposerHeight($('#composer-body'));
  fitComposerHeight($('#master-input'));
}

function renderComposerHighlight() {
  const overlay = $('#composer-highlight');
  const input = $('#composer-body');
  const dots = $('#voice-dots');
  if (!overlay || !input || typeof overlay.appendChild !== 'function') return;
  fitComposerHeight(input);
  const text = input.value || '';
  const tokens = mentionTokens(text, mentionNames(currentRoom()));
  if (tokens.length) {
    if (input.spellcheck !== false) input.spellcheck = false;
    if (typeof input.setAttribute === 'function') input.setAttribute('spellcheck', 'false');
  } else {
    if (input.spellcheck !== true) input.spellcheck = true;
    if (typeof input.setAttribute === 'function') input.setAttribute('spellcheck', 'true');
  }
  paintComposerHighlight(overlay, input, dots, text, tokens);
}

function paintComposerHighlight(overlay, input, dots, text, tokens) {
  clear(overlay);
  appendHighlightContent(overlay, text, tokens, tentativeStartForInput(input));
  // A textarea keeps an empty last line after a trailing newline; a div does not.
  if (text.endsWith('\n')) overlay.appendChild(document.createTextNode('\u200b'));
  if (dots) {
    let anchor = dots.parentElement;
    if (!anchor || !anchor.classList.contains('voice-dots-anchor')) {
      anchor = el('span', { class: 'voice-dots-anchor' });
      anchor.appendChild(dots);
    }
    anchor.hidden = dots.hidden;
    overlay.appendChild(anchor);
  }
  syncHighlightLayout(overlay, input, dots);
}

// Keep the overlay's text column as wide as the textarea's, which narrows
// whenever a scrollbar shows, and mirror its scroll position.
function syncHighlightLayout(overlay, input, dots) {
  if (!overlay || !input) return;
  if (input.offsetWidth && typeof getComputedStyle === 'function') {
    const style = getComputedStyle(input);
    const borders = (parseFloat(style.borderLeftWidth) || 0) + (parseFloat(style.borderRightWidth) || 0);
    const gutter = Math.round(input.offsetWidth - input.clientWidth - borders);
    const padding = gutter > 1 ? `${(parseFloat(style.paddingRight) || 0) + gutter}px` : '';
    if (overlay.style.paddingRight !== padding) overlay.style.paddingRight = padding;
  }
  overlay.scrollTop = typeof input.scrollTop === 'number' ? input.scrollTop : 0;
  overlay.scrollLeft = typeof input.scrollLeft === 'number' ? input.scrollLeft : 0;
  if (dots && !dots.hidden) placeVoiceDots(overlay, dots);
}

// Draw the voice dots right after the text without changing how it wraps.
function placeVoiceDots(overlay, dots) {
  const anchor = dots.parentElement;
  if (!anchor || !overlay.clientWidth) return;
  const style = getComputedStyle(overlay);
  const box = overlay.getBoundingClientRect();
  const spot = anchor.getBoundingClientRect();
  const lineHeight = parseFloat(style.lineHeight) || 18;
  const left = box.left + overlay.clientLeft + (parseFloat(style.paddingLeft) || 0);
  const right = box.left + overlay.clientLeft + overlay.clientWidth - (parseFloat(style.paddingRight) || 0);
  const bottom = box.top + overlay.clientTop + overlay.clientHeight;
  const full = VOICE_DOT_COLUMNS * 6 - 3;
  const gap = 4;
  const room = right - spot.left - gap;
  let x = gap;
  let y = 0;
  let width = full;
  if (room < full) {
    const nextLineFits = spot.top + spot.height / 2 + lineHeight + 4 <= bottom;
    if (room >= 21) {
      width = Math.floor((room + 3) / 6) * 6 - 3;
    } else if (nextLineFits) {
      x = left - spot.left;
      y = lineHeight;
    } else {
      // No room beside or below: tuck a short indicator into the side padding.
      width = 21;
      x = Math.min(gap, box.right - overlay.clientLeft - spot.left - width - 2);
    }
  }
  dots.style.left = `${x}px`;
  dots.style.top = y ? `calc(50% + ${y}px)` : '50%';
  dots.style.width = `${width}px`;
}

function watchHighlightLayout(overlay, input, dots) {
  if (!overlay || !input || typeof ResizeObserver !== 'function') return;
  let lastWidth = 0;
  new ResizeObserver(() => {
    const width = input.clientWidth;
    if (width && width !== lastWidth) {
      lastWidth = width;
      fitComposerHeight(input);
    }
    syncHighlightLayout(overlay, input, dots);
  }).observe(input);
}

function syncComposerHighlightScroll() {
  syncHighlightLayout($('#composer-highlight'), $('#composer-body'), $('#voice-dots'));
}

function setVoiceUi(listening) {
  const btn = $('#composer-voice');
  if (!btn) return;
  btn.classList.toggle('is-listening', listening);
  btn.setAttribute('aria-pressed', listening ? 'true' : 'false');
  btn.setAttribute('aria-label', listening ? 'Stop voice typing' : 'Start voice typing');
  btn.title = listening ? 'Stop voice typing' : 'Voice typing';
  const wrap = $('#composer-input');
  if (wrap) wrap.classList.toggle('is-dictating', listening);
  const dots = $('#voice-dots');
  if (dots) {
    if (listening) buildVoiceDots();
    dots.hidden = !listening;
  }
  renderComposerHighlight();
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

const VOICE_NUMBER_WORDS = {
  0: 'zero',
  1: 'one',
  2: 'two',
  3: 'three',
  4: 'four',
  5: 'five',
  6: 'six',
  7: 'seven',
  8: 'eight',
  9: 'nine',
  10: 'ten',
};

// Pattern for a spoken agent name: "Codebuff-3" matches "Codebuff-3",
// "code buff 3" and "code buff three".
function voiceNamePattern(name) {
  const chars = Array.from(String(name || ''));
  const parts = [];
  chars.forEach((ch, index) => {
    let piece;
    if (/[-\s_]/.test(ch)) piece = '(?:[-_]\\s*|\\s+dash\\s+|\\s+)';
    else if (/[0-9]/.test(ch)) {
      const word = VOICE_NUMBER_WORDS[ch];
      const words = word ? `(?:${ch}|${word})` : ch;
      piece = `(?:(?:number|no\\.?)\\s+${words}|${words})`;
    } else piece = escapeRegExp(ch);
    if (index < chars.length - 1 && !/[-\s_]/.test(ch)) piece += '\\s*';
    parts.push(piece);
  });
  return parts.join('');
}

function voiceNameList(names) {
  let source = names;
  if (typeof source === 'function') {
    try {
      source = source();
    } catch (err) {
      source = undefined;
    }
  }
  let list = null;
  if (source instanceof Map) list = Array.from(source.values());
  else if (Array.isArray(source)) list = source.slice();
  else if (source && typeof source === 'object' && Array.isArray(source.roster)) {
    list = source.roster.map((entry) => entry && entry.author);
  } else if (source == null && currentRoom()) {
    list = (currentRoom().roster || []).map((entry) => entry && entry.author);
  }
  if (!list) return [];
  const human = String(HUMAN || '').toLowerCase();
  const unique = [];
  for (const raw of list) {
    const name = String(raw || '').trim();
    if (!name || name.toLowerCase() === human) continue;
    if (!unique.some((item) => item.toLowerCase() === name.toLowerCase())) unique.push(name);
  }
  return unique.sort((a, b) => b.length - a.length);
}

// Turn spoken agent names into @mentions. Both the room composer and the
// agent chats use this, so "Codebuff-3", "at Codebuff-3" and "code buff three"
// all become @Codebuff-3. Existing @mentions are kept as they are.
function voiceMentionText(text, names) {
  const source = String(text || '');
  const list = voiceNameList(names);
  if (!list.length) return source;
  const alternatives = list.map((name) => voiceNamePattern(name)).join('|');
  const pattern = new RegExp(`(^|[^A-Za-z0-9_@])(?:@\\s*)?(?:at\\s+)?(${alternatives})(?=$|[^A-Za-z0-9_-])`, 'gi');
  return source.replace(pattern, (match, prefix, spoken) => {
    const trimmed = spoken.trim();
    const author = list.find((name) => new RegExp(`^${voiceNamePattern(name)}$`, 'i').test(trimmed));
    return `${prefix}@${author || trimmed}`;
  });
}

function joinVoiceText(base, finalText, interimText, names) {
  const rawSpoken = `${finalText || ''}${finalText && interimText ? ' ' : ''}${interimText || ''}`;
  const spoken = voiceMentionText(rawSpoken, names);
  if (!spoken) return base || '';
  const sep = base && !/\s$/.test(base) ? ' ' : '';
  return `${base || ''}${sep}${spoken}`;
}

function voiceErrorMessage(code) {
  if (code === 'not-allowed' || code === 'service-not-allowed') {
    return 'Microphone access was denied. Allow the microphone in your browser and try again.';
  }
  if (code === 'no-speech') return 'No speech detected. Try voice typing again.';
  if (code === 'audio-capture') return 'No microphone was found.';
  if (code === 'network') return 'Voice typing needs a network connection in this browser.';
  return `Voice typing stopped (${code || 'error'}).`;
}

// --------------------------------------------------------------------------- local voice engines (Granite / Cohere)

const VOICE_LOCAL_CONFIG = { loaded: false, data: null, loading: null, refreshTimer: null };
const LAN_LOCAL_STATE = { data: null, loading: null, busy: false };
let voiceStatusTimer = null;

function startVoiceStatusPolling() {
  if (voiceStatusTimer) return;
  voiceStatusTimer = window.setInterval(() => {
    loadVoiceConfig();
  }, 1500);
}

function stopVoiceStatusPolling() {
  if (!voiceStatusTimer) return;
  window.clearInterval(voiceStatusTimer);
  voiceStatusTimer = null;
}

function scheduleVoiceStatusRefresh() {
  if (VOICE_LOCAL_CONFIG.refreshTimer) return;
  VOICE_LOCAL_CONFIG.refreshTimer = window.setTimeout(() => {
    VOICE_LOCAL_CONFIG.refreshTimer = null;
    loadVoiceConfig();
  }, 1500);
}

function localVoiceHardwareSupported() {
  return Boolean(
    typeof navigator !== 'undefined' &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === 'function' &&
      (window.AudioContext || window.webkitAudioContext)
  );
}

async function loadVoiceConfig() {
  if (VOICE_LOCAL_CONFIG.loading) return VOICE_LOCAL_CONFIG.loading;
  const pending = (async () => {
    try {
      const res = await fetch('/api/voice', { headers: { Accept: 'application/json' } });
      const data = await res.json().catch(() => null);
      if (res.ok && data && data.ok) {
        VOICE_LOCAL_CONFIG.data = data;
        VOICE_LOCAL_CONFIG.loaded = true;
        renderVoiceSettings();
        const busy =
          Boolean(data.service && data.service.loading) ||
          (data.engines || []).some((item) => item && item.installing);
        if (busy) startVoiceStatusPolling();
        else stopVoiceStatusPolling();
        return data;
      }
    } catch (err) {
      /* older server or offline: browser voice typing stays as fallback */
    }
    return VOICE_LOCAL_CONFIG.data;
  })();
  VOICE_LOCAL_CONFIG.loading = pending;
  try {
    return await pending;
  } finally {
    if (VOICE_LOCAL_CONFIG.loading === pending) VOICE_LOCAL_CONFIG.loading = null;
  }
}

// Model loads this page asked for, keyed by engine. /api/voice/warm answers
// only once the model is ready, and covers the sidecar startup that
// service.loading does not report.
const voiceModelLoads = new Map();

function selectedLocalVoiceEngine(data) {
  const engine = (data && (data.engine || data.default_engine)) || 'browser';
  if (engine !== 'granite' && engine !== 'cohere') return '';
  const entry = ((data && data.engines) || []).find((item) => item && item.id === engine);
  return entry && entry.installed ? engine : '';
}

function voiceModelReady(data, engine) {
  const service = (data && data.service) || {};
  return Boolean(service.running && !service.loading && service.engine === engine);
}

function voiceModelLoading() {
  const data = VOICE_LOCAL_CONFIG.data;
  const engine = selectedLocalVoiceEngine(data);
  if (!engine) return false;
  return voiceModelLoads.has(engine) || Boolean(data.service && data.service.loading);
}

// aria-disabled keeps the tooltip and leaves the master chat's own disabled state alone.
function syncVoiceButtons() {
  const loading = voiceModelLoading();
  for (const btn of document.querySelectorAll('.voice-btn')) {
    const blocked = loading && !btn.classList.contains('is-listening');
    if (blocked === btn.classList.contains('is-loading')) continue;
    btn.classList.toggle('is-loading', blocked);
    if (blocked) {
      btn.setAttribute('aria-disabled', 'true');
      btn.setAttribute('aria-busy', 'true');
      btn.setAttribute('aria-label', 'Voice model is loading');
      btn.title = 'Loading voice model…';
    } else {
      btn.removeAttribute('aria-disabled');
      btn.removeAttribute('aria-busy');
      if (!btn.classList.contains('is-listening')) {
        btn.setAttribute('aria-label', 'Start voice typing');
        btn.title = 'Voice typing';
      }
    }
  }
}

function loadVoiceModel(engine) {
  const running = voiceModelLoads.get(engine);
  if (running) return running;
  const load = (async () => {
    try {
      const res = await fetch('/api/voice/warm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ engine }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || data.ok === false) {
        throw new Error((data && data.error) || `Voice typing failed (${res.status})`);
      }
      // Drop any status read that began before the load finished.
      if (VOICE_LOCAL_CONFIG.loading) await VOICE_LOCAL_CONFIG.loading;
      if (data.config && data.config.ok) {
        VOICE_LOCAL_CONFIG.data = data.config;
        VOICE_LOCAL_CONFIG.loaded = true;
      }
    } finally {
      voiceModelLoads.delete(engine);
      renderVoiceSettings();
      loadVoiceConfig();
    }
  })();
  voiceModelLoads.set(engine, load);
  syncVoiceButtons();
  return load;
}

function voiceEngineLabel(engine, data) {
  const list = (data && data.engines) || [];
  const found = list.find((item) => item && item.id === engine);
  if (found && found.label) return found.label;
  if (engine === 'cohere') return 'Cohere Transcribe 2';
  if (engine === 'granite') return 'Granite Speech 5.0 TurboCTC';
  return 'Browser voice typing';
}

function audioSizeLabel(bytes) {
  const value = Number(bytes) || 0;
  if (value >= 1024 * 1024 * 1024) return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  if (value >= 1024 * 1024) return `${Math.round(value / (1024 * 1024))} MB`;
  return `${Math.round(value / 1024)} KB`;
}

function renderVoiceEngineList(data) {
  const box = $('#voice-engine-list');
  if (!box) return;
  const engines = ((data && data.engines) || []).filter(
    (engine) => engine && !engine.packaged && engine.id !== 'browser'
  );
  clear(box);
  box.hidden = !engines.length;
  for (const engine of engines) {
    const progress = engine.progress || {};
    const installing = Boolean(engine.installing);
    const percent = typeof progress.percent === 'number' ? progress.percent : -1;
    const phase = String(progress.phase || '');
    const row = el('div', { class: 'voice-engine-row', dataset: { engine: engine.id } });
    row.appendChild(
      el(
        'div',
        { class: 'voice-engine-copy' },
        el('span', { class: 'voice-engine-name' }, engine.label || engine.id),
        el('span', { class: 'voice-engine-desc' }, engine.description || '')
      )
    );
    let label = 'Install';
    const uninstall = !installing && Boolean(engine.installed);
    if (installing) {
      label = phase === 'deps' || phase === 'env' ? 'Installing…' : `Downloading ${Math.max(0, percent)}%`;
    } else if (uninstall) {
      label = state.uninstallArm === engine.id ? 'Confirm uninstall' : 'Uninstall';
    } else if (engine.error) {
      label = 'Retry';
    }
    row.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: `btn ${
            uninstall && state.uninstallArm === engine.id ? 'btn-danger' : 'btn-secondary'
          } btn-small voice-engine-install`,
          dataset: { engine: engine.id, action: uninstall ? 'uninstall' : 'install' },
          disabled: installing ? true : null,
          title: uninstall ? `Uninstall ${engine.label || engine.id} and delete its downloaded model` : null,
          onclick: () =>
            uninstall ? requestVoiceEngineUninstall(engine.id) : startVoiceEngineInstall(engine.id),
        },
        label
      )
    );
    const bar = el('div', { class: 'voice-progress', hidden: !installing });
    const fill = el('i');
    const indeterminate = phase === 'deps' || phase === 'env' || percent < 0;
    if (installing && indeterminate) bar.classList.add('is-indeterminate');
    else fill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    bar.appendChild(fill);
    row.appendChild(bar);
    let meta = 'Not installed';
    if (installing) {
      if (phase === 'deps' || phase === 'env') meta = progress.message || 'Installing PyTorch and Transformers…';
      else if (progress.total) {
        meta = `${Math.max(0, percent)}% · ${audioSizeLabel(progress.downloaded)} of ${audioSizeLabel(progress.total)}`;
      } else meta = progress.message || 'Downloading model weights…';
    } else if (engine.installed) meta = 'Installed';
    else if (engine.error) meta = `Install failed: ${engine.error}`;
    row.appendChild(el('span', { class: 'voice-progress-label' }, meta));
    box.appendChild(row);
  }
}

function requestVoiceEngineUninstall(engine) {
  if (!engine) return;
  if (state.uninstallArm !== engine) {
    state.uninstallArm = engine;
    window.clearTimeout(state.uninstallTimer);
    state.uninstallTimer = window.setTimeout(() => {
      state.uninstallArm = '';
      state.uninstallTimer = null;
      renderVoiceSettings();
    }, 4000);
    renderVoiceSettings();
    return;
  }
  window.clearTimeout(state.uninstallTimer);
  state.uninstallArm = '';
  state.uninstallTimer = null;
  startVoiceEngineUninstall(engine);
}

async function startVoiceEngineUninstall(engine) {
  if (!engine) return;
  try {
    const data = await api('/api/voice/uninstall', { method: 'POST', body: { engine } });
    if (data && data.config) {
      VOICE_LOCAL_CONFIG.data = data.config;
      VOICE_LOCAL_CONFIG.loaded = true;
    }
    renderVoiceSettings();
    const freed = Number(data && data.freed_bytes) || 0;
    const size = freed > 0 ? ` (freed ${audioSizeLabel(freed)})` : '';
    const suffix = data && data.switched_to_browser ? '; switched to Browser voice typing' : '';
    showToast(`Uninstalled ${voiceEngineLabel(engine, data)}${size}${suffix}`, 'success');
  } catch (err) {
    showToast(err.message || 'Could not uninstall the voice engine.', 'error');
  }
}

async function startVoiceEngineInstall(engine) {
  if (!engine) return;
  try {
    const data = await api('/api/voice/install', { method: 'POST', body: { engine } });
    if (data && data.config) {
      VOICE_LOCAL_CONFIG.data = data.config;
      VOICE_LOCAL_CONFIG.loaded = true;
    }
    renderVoiceSettings();
    showToast(`Installing ${voiceEngineLabel(engine, VOICE_LOCAL_CONFIG.data)}…`);
    startVoiceStatusPolling();
  } catch (err) {
    showToast(err.message || 'Could not start the install.', 'error');
  }
}

function renderVoiceSettings() {
  syncVoiceButtons();
  const data = VOICE_LOCAL_CONFIG.data;
  const select = $('#voice-engine-select');
  const status = $('#voice-engine-status');
  const hint = $('#voice-engine-hint');
  const engine = (data && (data.engine || data.default_engine)) || 'browser';
  if (select && select.value !== engine) select.value = engine;
  if (select) refreshCustomSelect(select);
  const engines = (data && data.engines) || [];
  const entry = engines.find((item) => item && item.id === engine);
  const service = (data && data.service) || {};
  const loadingLabel = service.loading ? voiceEngineLabel(service.loading, data) : '';
  const packaged = engine === 'browser' || Boolean(entry && entry.packaged);
  renderVoiceEngineList(data);
  if (status) {
    let text = 'Checking…';
    if (data) {
      if (packaged) text = 'Ready';
      else if (!entry) text = 'Unknown';
      else if (entry.installing) {
        const percent = entry.progress && typeof entry.progress.percent === 'number' ? entry.progress.percent : -1;
        text = percent >= 0 && entry.progress && entry.progress.phase === 'model' ? `Downloading ${percent}%` : 'Installing…';
      } else if (!entry.installed) text = entry.error ? 'Install failed' : 'Not installed';
      else if (service.loading) text = `Loading ${loadingLabel}…`;
      else if (service.error) text = 'Error';
      else if (service.running && service.engine === engine) {
        text = service.device ? `Ready · ${String(service.device).toUpperCase()}` : 'Ready';
      } else if (service.running) text = 'Switching…';
      else text = 'Installed · starts on first use';
    }
    if (status.textContent !== text) status.textContent = text;
  }
  if (hint) {
    let text = 'Engines run locally on this computer; audio never leaves the machine.';
    if (!data) {
      text = 'Voice provider settings are unavailable right now.';
    } else if (packaged) {
      text = "Browser voice typing uses the browser's built-in speech recognition. No download needed.";
    } else if (!entry) {
      text = 'This voice engine is not available.';
    } else if (entry.installing) {
      text = `${voiceEngineLabel(engine, data)} is installing. You can keep using the board while it downloads.`;
    } else if (!entry.installed) {
      text = entry.error
        ? `Install failed: ${entry.error}. Use the Install button to try again.`
        : `${voiceEngineLabel(engine, data)} is not installed yet. Click Install to download it (about 2 GB for Granite, 5 GB for Cohere).`;
    } else if (service.loading) {
      text = `${loadingLabel} is loading. This page updates as soon as it is ready.`;
    } else if (service.error) {
      text = `Voice engine error: ${service.error}`;
    } else if (service.running && service.engine !== engine) {
      text = `${voiceEngineLabel(engine, data)} starts on the next dictation.`;
    } else {
      text = `${voiceEngineLabel(engine, data)} runs locally on this computer; audio never leaves the machine.`;
    }
    if (hint.textContent !== text) hint.textContent = text;
  }
}

async function setVoiceEngine(engine) {
  if (engine !== 'browser' && engine !== 'granite' && engine !== 'cohere') return;
  try {
    const data = await api('/api/voice', { method: 'PATCH', body: { engine } });
    if (data && data.ok) {
      VOICE_LOCAL_CONFIG.data = data;
      VOICE_LOCAL_CONFIG.loaded = true;
    }
    renderVoiceSettings();
    showToast(`${voiceEngineLabel(engine, data)} selected`, 'success');
    if (engine === 'browser') {
      if (voiceMonitor) stopVoiceMonitor();
      return;
    }
    const entry = ((data && data.engines) || []).find((item) => item && item.id === engine);
    if (!entry || !entry.installed) {
      if (!entry || !entry.installing) {
        showToast(`${voiceEngineLabel(engine, data)} is not installed yet. Click Install below.`, 'error');
      }
      startVoiceStatusPolling();
      return;
    }
    startVoiceStatusPolling();
    // Warm the model in the background so the first mic click is fast.
    loadVoiceModel(engine).catch(() => {});
  } catch (err) {
    showToast(err.message || 'Could not change the voice provider.', 'error');
  }
}

let voiceMonitor = null;

function renderVoiceAudioSettings() {
  const slider = $('#voice-input-volume');
  if (slider && Number(slider.value) !== state.voiceVolume) slider.value = String(state.voiceVolume);
  const label = $('#voice-input-volume-value');
  if (label) label.textContent = `${state.voiceVolume}%`;
  const button = $('#voice-hear-btn');
  if (button) {
    button.setAttribute('aria-pressed', voiceMonitor ? 'true' : 'false');
    button.textContent = voiceMonitor ? 'Stop test' : 'Hear myself';
  }
}

function voiceCaptureErrorMessage(err) {
  const name = (err && err.name) || '';
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
    return 'Microphone access was denied. Allow the microphone in your browser and try again.';
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return 'No microphone was found.';
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return 'The microphone is busy or unavailable. Close other apps using it and try again.';
  }
  return 'Could not start the microphone.';
}

function voiceAudioConstraints() {
  const audio = { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  if (state.voiceInputId) audio.deviceId = { exact: state.voiceInputId };
  return { audio };
}

async function openVoiceMicStream() {
  try {
    return await navigator.mediaDevices.getUserMedia(voiceAudioConstraints());
  } catch (err) {
    if (state.voiceInputId && (err.name === 'OverconstrainedError' || err.name === 'NotFoundError')) {
      state.voiceInputId = '';
      localStorage.removeItem('ab-voice-mic');
      refreshVoiceMicList();
      return navigator.mediaDevices.getUserMedia(voiceAudioConstraints());
    }
    throw err;
  }
}

async function refreshVoiceMicList() {
  const select = $('#voice-mic-select');
  if (!select) return;
  const status = $('#voice-mic-status');
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function') {
    select.disabled = true;
    refreshCustomSelect(select);
    if (status) status.textContent = 'Unavailable';
    return;
  }
  let inputs = [];
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    inputs = devices.filter((device) => device && device.kind === 'audioinput' && device.deviceId);
  } catch (err) {
    inputs = [];
  }
  while (select.firstChild) select.removeChild(select.firstChild);
  select.appendChild(el('option', { value: '' }, 'System default'));
  inputs.forEach((device, index) => {
    select.appendChild(el('option', { value: device.deviceId }, device.label || `Microphone ${index + 1}`));
  });
  if (state.voiceInputId && !inputs.some((device) => device.deviceId === state.voiceInputId)) {
    state.voiceInputId = '';
    localStorage.removeItem('ab-voice-mic');
  }
  select.value = state.voiceInputId || '';
  select.disabled = false;
  refreshCustomSelect(select);
  if (status) {
    status.textContent = inputs.length ? `${inputs.length} microphone${inputs.length === 1 ? '' : 's'}` : 'No microphones found';
  }
}

function stopVoiceMonitor(render = true) {
  const meter = voiceMonitor;
  voiceMonitor = null;
  if (meter) {
    cancelAnimationFrame(meter.raf);
    try {
      meter.source.disconnect();
      meter.gainNode.disconnect();
      meter.analyser.disconnect();
      meter.stream.getTracks().forEach((track) => track.stop());
      meter.ctx.close();
    } catch (err) {
      /* already released */
    }
  }
  const fill = $('#voice-meter-fill');
  if (fill) fill.style.width = '0%';
  if (render) renderVoiceAudioSettings();
}

async function startVoiceMonitor() {
  if (!localVoiceHardwareSupported()) {
    showToast('Microphone access is not supported in this browser.', 'error');
    return;
  }
  if (voiceMonitor) stopVoiceMonitor();
  let stream;
  try {
    stream = await openVoiceMicStream();
  } catch (err) {
    showToast(voiceCaptureErrorMessage(err), 'error');
    return;
  }
  const Ctx = window.AudioContext || window.webkitAudioContext;
  let ctx;
  try {
    ctx = new Ctx();
  } catch (err) {
    stream.getTracks().forEach((track) => track.stop());
    showToast('Could not hear the microphone.', 'error');
    return;
  }
  let meter;
  try {
    if (ctx.state === 'suspended' && ctx.resume) await ctx.resume();
    const source = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    const gainNode = ctx.createGain();
    gainNode.gain.value = state.voiceVolume / 100;
    source.connect(analyser);
    source.connect(gainNode);
    gainNode.connect(ctx.destination);
    meter = { stream, ctx, source, analyser, gainNode, raf: 0 };
    const data = new Uint8Array(analyser.frequencyBinCount);
    const fill = $('#voice-meter-fill');
    const tick = () => {
      if (voiceMonitor !== meter) return;
      analyser.getByteTimeDomainData(data);
      let sum = 0;
      for (const sample of data) {
        const value = (sample - 128) / 128;
        sum += value * value;
      }
      const level = Math.min(1, Math.sqrt(sum / data.length) * 4);
      if (fill) fill.style.width = `${Math.round(level * 100)}%`;
      meter.raf = requestAnimationFrame(tick);
    };
    meter.raf = requestAnimationFrame(tick);
  } catch (err) {
    try {
      stream.getTracks().forEach((track) => track.stop());
      ctx.close();
    } catch (closeErr) {
      /* already closed */
    }
    showToast('Could not hear the microphone.', 'error');
    return;
  }
  voiceMonitor = meter;
  renderVoiceAudioSettings();
  refreshVoiceMicList();
}

function voicePcm16(samples) {
  const pcm = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i] || 0));
    pcm[i] = s < 0 ? Math.round(s * 32768) : Math.round(s * 32767);
  }
  return pcm;
}

function voiceConcat(chunks) {
  let total = 0;
  for (const chunk of chunks) total += chunk.length;
  const out = new Float32Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

function voiceDownsample(samples, inRate) {
  if (!inRate || inRate === 16000) return samples;
  const ratio = inRate / 16000;
  const outLen = Math.max(1, Math.floor(samples.length / ratio));
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i += 1) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const a = samples[idx] || 0;
    const b = samples[Math.min(idx + 1, samples.length - 1)] || a;
    out[i] = a + (b - a) * frac;
  }
  return out;
}

function stopVoiceStream(stream) {
  try {
    if (stream) stream.getTracks().forEach((track) => track.stop());
  } catch (err) {
    /* already released */
  }
}

function closeVoiceContext(ctx) {
  try {
    if (ctx && ctx.close && ctx.state !== 'closed') {
      const closing = ctx.close();
      if (closing && typeof closing.catch === 'function') closing.catch(() => {});
    }
  } catch (err) {
    /* already released */
  }
}

function releaseLocalDictation(local) {
  if (!local) return;
  local.stopped = true;
  if (local.released) return;
  local.released = true;
  if (local.watchdog) {
    window.clearTimeout(local.watchdog);
    local.watchdog = null;
  }
  try {
    if (local.node) local.node.onaudioprocess = null;
  } catch (err) {
    /* already released */
  }
  for (const node of [local.node, local.source, local.sink]) {
    try {
      if (node) node.disconnect();
    } catch (err) {
      /* already released */
    }
  }
  stopVoiceStream(local.stream);
  closeVoiceContext(local.ctx);
}

async function localTranscribe(pcmBuffer, engine) {
  const res = await fetch(`/api/voice/transcribe?engine=${encodeURIComponent(engine)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'audio/pcm' },
    body: pcmBuffer,
  });
  let data = null;
  try {
    data = await res.json();
  } catch (err) {
    data = null;
  }
  if (!res.ok || !data || data.ok === false) {
    throw new Error((data && data.error) || `Voice typing failed (${res.status})`);
  }
  return typeof data.text === 'string' ? data.text.trim() : '';
}

function voiceFailureText(err, fallback) {
  const message = err && err.message ? String(err.message) : '';
  if (!message) return fallback;
  if (err.name === 'TypeError' && /fetch|network/i.test(message)) return `${fallback} The board server did not respond.`;
  return message;
}

// Each spoken segment owns its own transcript, so a late result can only
// replace that segment's text and never sit beside it.
function syncLocalVoiceText(voice, local) {
  while (local.segments.length && local.segments[0].done) {
    const segment = local.segments.shift();
    if (segment.text) voice.finals.push(segment.text);
  }
  const parts = local.segments.filter((segment) => segment.text);
  voice.interim = parts.map((segment) => segment.text).join(' ');
  const last = parts[parts.length - 1];
  voice.tentative = last && !last.done ? last.tentative : '';
  voice._commitText();
  if (typeof voice._onText === 'function') voice._onText();
}

function finishStoppedLocal(voice, local) {
  if (voice.local !== local || !local.wantStop || local.pendingFinals > 0) return;
  local.wantStop = false;
  voice._finalize();
}

function failLocalDictation(voice, local, err) {
  if (voice.local !== local || local.failed) return;
  local.failed = true;
  showToast(voiceFailureText(err, 'Voice typing stopped.'), 'error');
  stopLocalDictation(voice);
}

const VOICE_STOP_TIMEOUT_MS = 30000;

function stopLocalDictation(voice) {
  const local = voice.local;
  if (!local || local.wantStop) return;
  if (local.current) endLocalSegment(voice, local);
  local.wantStop = true;
  releaseLocalDictation(local);
  if (local.pendingFinals > 0) {
    local.stopTimer = window.setTimeout(() => {
      local.stopTimer = null;
      if (voice.local !== local) return;
      showToast('Voice typing took too long to finish. Kept the words heard so far.', 'error');
      voice._finalize();
    }, VOICE_STOP_TIMEOUT_MS);
  }
  finishStoppedLocal(voice, local);
}

function localInterimPass(voice, local, segment) {
  if (voice.local !== local || local.stopped || local.inFlight || !segment.chunks.length) return;
  local.inFlight = true;
  const pcm = voicePcm16(voiceConcat(segment.chunks));
  localTranscribe(pcm.buffer, local.engine)
    .then((text) => {
      if (voice.local !== local || local.stopped || segment.closed) return;
      const words = text ? text.split(/\s+/).filter(Boolean) : [];
      const prev = segment.prevHyp;
      let same = 0;
      while (same < prev.length && same < words.length && prev[same].toLowerCase() === words[same].toLowerCase()) {
        same += 1;
      }
      segment.text = words.join(' ');
      segment.tentative = words.slice(same).join(' ');
      segment.prevHyp = words;
      syncLocalVoiceText(voice, local);
    })
    .catch((err) => {
      if (!local.stopped) failLocalDictation(voice, local, err);
    })
    .finally(() => {
      local.inFlight = false;
    });
}

function endLocalSegment(voice, local) {
  const segment = local.current;
  if (voice.local !== local || !segment) return;
  local.current = null;
  segment.closed = true;
  const chunks = segment.chunks;
  segment.chunks = [];
  if (!chunks.length || local.failed) {
    segment.done = true;
    syncLocalVoiceText(voice, local);
    return;
  }
  const pcm = voicePcm16(voiceConcat(chunks));
  local.pendingFinals += 1;
  localTranscribe(pcm.buffer, local.engine)
    .then(
      (text) => {
        if (voice.local !== local) return;
        segment.text = text;
        segment.tentative = '';
        segment.done = true;
        syncLocalVoiceText(voice, local);
      },
      (err) => {
        if (voice.local !== local) return;
        segment.done = true;
        syncLocalVoiceText(voice, local);
        failLocalDictation(voice, local, err);
      }
    )
    .finally(() => {
      local.pendingFinals = Math.max(0, local.pendingFinals - 1);
      finishStoppedLocal(voice, local);
    });
}

const VOICE_MAX_NOISE_FLOOR = 0.012;

function handleLocalChunk(voice, local, samples) {
  if (voice.local !== local || local.stopped || !samples.length) return;
  const durationMs = (samples.length / 16000) * 1000;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const v = samples[i];
    sum += v * v;
  }
  const rms = Math.sqrt(sum / samples.length);
  // Someone already talking when the microphone opens would otherwise set the
  // noise floor at speech level and never be heard. Keep lowering the floor
  // and cap it below ordinary speech.
  if (rms > 0) {
    local.noiseFloor = local.noiseFloor ? Math.min(local.noiseFloor, rms) : rms;
  }
  const gain = Math.max(1, (Number(state.voiceVolume) || 100) / 100);
  const floor = Math.min(local.noiseFloor || 0.004, VOICE_MAX_NOISE_FLOOR * gain);
  const threshold = Math.max(0.009, floor * 3.0);
  if (!local.current) {
    if (rms < threshold) return;
    local.current = { chunks: [], text: '', tentative: '', prevHyp: [], closed: false, done: false };
    local.segments.push(local.current);
    local.silenceMs = 0;
    local.segmentMs = 0;
    local.lastSendAt = 0;
  }
  const segment = local.current;
  segment.chunks.push(samples);
  local.segmentMs += durationMs;
  const quiet = Math.max(0.006, floor * 2.2);
  if (rms < quiet) local.silenceMs += durationMs;
  else local.silenceMs = 0;
  if (local.silenceMs >= 750 || local.segmentMs >= 10000) {
    endLocalSegment(voice, local);
    return;
  }
  const now = performance.now();
  if (local.segmentMs >= 400 && now - local.lastSendAt >= 420) {
    local.lastSendAt = now;
    localInterimPass(voice, local, segment);
  }
}

async function resumeVoiceContext(ctx) {
  if (ctx.state !== 'suspended' || !ctx.resume) return;
  let timer = null;
  try {
    await Promise.race([
      ctx.resume(),
      new Promise((resolve) => {
        timer = window.setTimeout(resolve, 2000);
      }),
    ]);
  } catch (err) {
    /* checked below */
  } finally {
    window.clearTimeout(timer);
  }
}

// Firefox refuses a microphone source on a context with another sample rate,
// so fall back to the device rate and downsample in voiceDownsample.
async function openVoiceContext(stream) {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  let lastError = null;
  for (const options of [{ sampleRate: 16000 }, undefined]) {
    let ctx = null;
    try {
      ctx = options ? new Ctx(options) : new Ctx();
      await resumeVoiceContext(ctx);
      if (ctx.state && ctx.state !== 'running') throw new Error('The browser paused audio. Click the microphone again.');
      return { ctx, source: ctx.createMediaStreamSource(stream) };
    } catch (err) {
      lastError = err;
      closeVoiceContext(ctx);
    }
  }
  throw lastError || new Error('Could not open audio.');
}

function warmVoiceEngine(voice, local) {
  fetch('/api/voice/warm', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ engine: local.engine }),
  })
    .then(async (res) => {
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || data.ok === false) {
        throw new Error((data && data.error) || `Voice typing failed (${res.status})`);
      }
    })
    .catch((err) => {
      if (voice.local === local && !local.stopped) failLocalDictation(voice, local, err);
    });
}

async function startLocalDictation(voice, engine, attempt) {
  const cancelled = () => voice.starting !== attempt;
  if (!localVoiceHardwareSupported()) {
    showToast('Voice typing is not supported in this browser. Try Chrome, Edge or Firefox.', 'error');
    return;
  }
  if (voiceMonitor) stopVoiceMonitor();
  let stream;
  try {
    stream = await openVoiceMicStream();
  } catch (err) {
    if (!cancelled()) showToast(voiceCaptureErrorMessage(err), 'error');
    return;
  }
  if (cancelled()) {
    stopVoiceStream(stream);
    return;
  }
  refreshVoiceMicList();
  let audio;
  try {
    audio = await openVoiceContext(stream);
  } catch (err) {
    stopVoiceStream(stream);
    if (!cancelled()) {
      const detail = err && err.message ? ` ${err.message}` : '';
      showToast(`Could not start voice typing.${detail}`, 'error');
    }
    return;
  }
  if (cancelled()) {
    stopVoiceStream(stream);
    closeVoiceContext(audio.ctx);
    return;
  }
  const { ctx, source } = audio;
  const local = {
    engine,
    stream,
    ctx,
    source,
    node: null,
    sink: null,
    segments: [],
    current: null,
    silenceMs: 0,
    segmentMs: 0,
    lastSendAt: 0,
    inFlight: false,
    pendingFinals: 0,
    wantStop: false,
    stopped: false,
    released: false,
    failed: false,
    watchdog: null,
    stopTimer: null,
    noiseFloor: 0,
  };
  const inputEl = voice._input || null;
  voice.starting = null;
  voice.local = local;
  voice.base = inputEl ? inputEl.value : '';
  voice.finals = [];
  voice.interim = '';
  voice.tentative = '';
  if (inputEl) inputEl._voiceTentativeStart = -1;
  try {
    const node = ctx.createScriptProcessor(4096, 1, 1);
    local.node = node;
    const sink = ctx.createGain();
    local.sink = sink;
    sink.gain.value = 0;
    node.onaudioprocess = (event) => {
      if (voice.local !== local || local.stopped) return;
      if (local.watchdog) {
        window.clearTimeout(local.watchdog);
        local.watchdog = null;
      }
      const inputData = event.inputBuffer.getChannelData(0);
      const samples = voiceDownsample(new Float32Array(inputData), ctx.sampleRate);
      const gain = state.voiceVolume / 100;
      if (gain !== 1) {
        for (let i = 0; i < samples.length; i += 1) {
          samples[i] = Math.max(-1, Math.min(1, samples[i] * gain));
        }
      }
      handleLocalChunk(voice, local, samples);
    };
    local.watchdog = window.setTimeout(() => {
      local.watchdog = null;
      if (voice.local === local && !local.stopped) {
        failLocalDictation(voice, local, new Error('No audio came from the microphone. Check your input device and try again.'));
      }
    }, 4000);
    source.connect(node);
    node.connect(sink);
    sink.connect(ctx.destination);
    for (const track of stream.getTracks()) {
      if (typeof track.addEventListener === 'function') {
        track.addEventListener('ended', () => {
          if (voice.local === local && !local.stopped) {
            failLocalDictation(voice, local, new Error('The microphone was disconnected.'));
          }
        });
      }
    }
    warmVoiceEngine(voice, local);
    voice._begin();
  } catch (err) {
    voice._clear();
    showToast('Could not start voice typing.', 'error');
  }
}

let activeVoiceTyping = null;

// Shared voice typing engine for the room composer and the agent chat boxes.
function createVoiceTyping(options) {
  const { input, button, names, onState, onText, onEnd } = options || {};
  const voice = {
    recognition: null,
    local: null,
    starting: null,
    base: '',
    finals: [],
    interim: '',
    tentative: '',
    stopTimer: null,
    sendAfterVoice: false,
    sendCallback: null,
  };

  const setButton = (listening) => {
    if (voice.starting && voice.starting.loading) listening = false;
    if (typeof onState === 'function') onState(listening);
    if (button) {
      button.classList.toggle('is-listening', listening);
      button.classList.toggle('is-starting', Boolean(voice.starting) && !voice.starting.loading);
      button.setAttribute('aria-pressed', listening ? 'true' : 'false');
      button.setAttribute('aria-label', listening ? 'Stop voice typing' : 'Start voice typing');
      button.title = voice.starting ? 'Starting voice typing…' : listening ? 'Stop voice typing' : 'Voice typing';
      button.classList.remove('is-loading');
      button.removeAttribute('aria-disabled');
      button.removeAttribute('aria-busy');
      syncVoiceButtons();
    }
  };

  const clear = () => {
    const local = voice.local;
    voice.local = null;
    voice.starting = null;
    if (local) {
      releaseLocalDictation(local);
      if (local.stopTimer) {
        window.clearTimeout(local.stopTimer);
        local.stopTimer = null;
      }
    }
    voice.recognition = null;
    voice.base = '';
    voice.finals = [];
    voice.interim = '';
    voice.tentative = '';
    if (input) input._voiceTentativeStart = -1;
    voice.sendAfterVoice = false;
    voice.sendCallback = null;
    if (voice.stopTimer) {
      window.clearTimeout(voice.stopTimer);
      voice.stopTimer = null;
    }
    if (activeVoiceTyping === controller) activeVoiceTyping = null;
    setButton(false);
  };

  const commitText = () => {
    if (!input) return;
    const finalText = voice.finals.join(' ');
    const interimText = voice.interim || '';
    const value = joinVoiceText(voice.base, finalText, interimText, names);
    let tentativeStart = -1;
    if (voice.tentative && interimText.endsWith(voice.tentative)) {
      const committedInterim = interimText.slice(0, interimText.length - voice.tentative.length).trimEnd();
      const committedValue = joinVoiceText(voice.base, finalText, committedInterim, names);
      let common = 0;
      const limit = Math.min(value.length, committedValue.length);
      while (common < limit && value[common] === committedValue[common]) common += 1;
      let start = common;
      if (value[start] === ' ') start += 1;
      if (start < value.length) tentativeStart = start;
    }
    input._voiceTentativeStart = tentativeStart;
    if (input.value !== value) input.value = value;
    if (typeof input.scrollTop === 'number' && typeof input.scrollHeight === 'number') {
      input.scrollTop = input.scrollHeight;
    }
  };

  const finalize = () => {
    const hadText = Boolean(voice.finals.length || voice.interim);
    const callback = voice.sendAfterVoice ? voice.sendCallback : null;
    commitText();
    clear();
    if (typeof onEnd === 'function') onEnd(hadText);
    // Defer: when stopping finalizes synchronously inside the form's submit
    // event, a nested form.requestSubmit() is ignored by the browser. Running
    // the send callback on the next tick lets the first Send click send.
    if (callback) window.setTimeout(callback, 0);
  };

  // Dictation appends to the end, so show the end where the dots sit.
  const begin = () => {
    if (!voice.local && !voice.recognition) return;
    if (input) {
      if (typeof input.focus === 'function') input.focus();
      const end = (input.value || '').length;
      if (typeof input.setSelectionRange === 'function') input.setSelectionRange(end, end);
      if (typeof input.scrollTop === 'number' && typeof input.scrollHeight === 'number') {
        input.scrollTop = input.scrollHeight;
      }
    }
    setButton(true);
  };

  const stopRecognition = (recognition, timeoutMs) => {
    if (voice.stopTimer) window.clearTimeout(voice.stopTimer);
    voice.stopTimer = window.setTimeout(() => {
      voice.stopTimer = null;
      if (voice.recognition !== recognition) return;
      finalize();
      try {
        recognition.abort();
      } catch (err) {
        /* already stopped */
      }
    }, timeoutMs);
    try {
      recognition.stop();
    } catch (err) {
      if (voice.recognition === recognition) finalize();
    }
  };

  voice._commitText = commitText;
  voice._finalize = finalize;
  voice._setButton = setButton;
  voice._begin = begin;
  voice._clear = clear;
  voice._onText = onText;
  voice._input = input;

  const start = async (attempt) => {
    // Read fresh status: the model may have been loaded or dropped since the last look.
    const config = await loadVoiceConfig();
    if (voice.starting !== attempt) return;
    const engineId = (config && (config.engine || config.default_engine)) || 'browser';
    const engines = (config && config.engines) || [];
    const entry = engines.find((item) => item && item.id === engineId);
    const isLocal = engineId === 'granite' || engineId === 'cohere';
    if (isLocal && localVoiceHardwareSupported()) {
      if (!entry || !entry.installed) {
        showToast(
          `${voiceEngineLabel(engineId, config)} is not installed yet. Install it in Settings > Voice typing. Using browser voice typing for now.`,
          'error'
        );
      } else {
        if (!voiceModelReady(config, engineId)) {
          attempt.loading = true;
          const load = loadVoiceModel(engineId);
          setButton(false);
          showToast(`Loading ${voiceEngineLabel(engineId, config)}. Voice typing starts when it is ready.`);
          await load;
          if (voice.starting !== attempt) return;
          attempt.loading = false;
          if (selectedLocalVoiceEngine(VOICE_LOCAL_CONFIG.data) !== engineId) return;
          // Never open the microphone for a box the user has since left.
          if (button && !button.getClientRects().length) return;
          setButton(true);
        }
        await startLocalDictation(voice, engineId, attempt);
        return;
      }
    }
    const Ctor = voiceRecognitionCtor();
    if (!Ctor || !input) {
      showToast(
        isLocal
          ? `Install ${voiceEngineLabel(engineId, config)} in Settings > Voice typing, or use a browser with SpeechRecognition.`
          : 'Voice typing is not supported in this browser. Try Chrome, Edge or Safari.',
        'error'
      );
      return;
    }
    const recognition = new Ctor();
    recognition.lang = document.documentElement.lang || navigator.language || 'en-US';
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    voice.starting = null;
    voice.recognition = recognition;
    voice.base = input.value;
    voice.finals = [];
    voice.interim = '';
    voice.tentative = '';
    input._voiceTentativeStart = -1;
    recognition.onresult = (event) => {
      if (voice.recognition !== recognition) return;
      let interim = '';
      const finals = [];
      const results = (event && event.results) || [];
      // results holds the whole session; rebuild it so a repeated event
      // cannot add the same final result twice.
      for (let i = 0; i < results.length; i += 1) {
        const result = results[i];
        const text = result && result[0] ? result[0].transcript || '' : '';
        if (!text.trim()) continue;
        if (result.isFinal) finals.push(text.trim());
        else interim += `${text.trim()} `;
      }
      voice.finals = finals;
      voice.interim = interim.trim();
      voice.tentative = voice.interim;
      commitText();
      if (typeof onText === 'function') onText();
    };
    recognition.onerror = (event) => {
      if (voice.recognition !== recognition) return;
      const code = (event && event.error) || '';
      if (code !== 'aborted') showToast(voiceErrorMessage(code), 'error');
      if (!voice.stopTimer) {
        voice.stopTimer = window.setTimeout(() => {
          voice.stopTimer = null;
          if (voice.recognition === recognition) finalize();
        }, 1500);
      }
    };
    recognition.onend = () => {
      if (voice.recognition !== recognition) return;
      finalize();
    };
    try {
      recognition.start();
      begin();
    } catch (err) {
      clear();
      showToast('Could not start voice typing.', 'error');
    }
  };

  const controller = {
    active: () => Boolean(voice.recognition || voice.local || voice.starting),
    sendingAfterVoice: () => voice.sendAfterVoice,
    toggle: async () => {
      const listening = Boolean(voice.local || voice.recognition || (voice.starting && !voice.starting.loading));
      if (!listening && voiceModelLoading()) return;
      if (voice.starting) {
        clear();
        return;
      }
      if (voice.local) {
        if (voice.local.wantStop) finalize();
        else stopLocalDictation(voice);
        return;
      }
      if (voice.recognition) {
        if (voice.stopTimer) {
          const recognition = voice.recognition;
          finalize();
          try {
            recognition.abort();
          } catch (err) {
            /* already stopped */
          }
        } else {
          stopRecognition(voice.recognition, 2500);
        }
        return;
      }
      if (activeVoiceTyping && activeVoiceTyping !== controller) activeVoiceTyping.cancel();
      const attempt = {};
      voice.starting = attempt;
      activeVoiceTyping = controller;
      if (input && typeof input.scrollHeight === 'number') input.scrollTop = input.scrollHeight;
      setButton(true);
      try {
        await start(attempt);
      } catch (err) {
        if (voice.starting === attempt || voice.local || voice.recognition) {
          clear();
          showToast(voiceFailureText(err, 'Could not start voice typing.'), 'error');
        }
      } finally {
        if (voice.starting === attempt) clear();
      }
    },
    stopForSend: (callback) => {
      if (voice.starting) {
        clear();
        return false;
      }
      if (voice.local) {
        if (voice.sendAfterVoice) return true;
        voice.sendAfterVoice = true;
        voice.sendCallback = typeof callback === 'function' ? callback : null;
        if (voice.stopTimer) window.clearTimeout(voice.stopTimer);
        voice.stopTimer = window.setTimeout(() => {
          voice.stopTimer = null;
          if (!voice.sendAfterVoice) return;
          if (voice.local) finalize();
          else if (voice.sendCallback) voice.sendCallback();
        }, 6000);
        stopLocalDictation(voice);
        return true;
      }
      const recognition = voice.recognition;
      if (!recognition) return false;
      if (voice.sendAfterVoice) return true;
      voice.sendAfterVoice = true;
      voice.sendCallback = typeof callback === 'function' ? callback : null;
      stopRecognition(recognition, 2500);
      return true;
    },
    cancel: () => {
      const recognition = voice.recognition;
      clear();
      if (recognition) {
        try {
          recognition.abort();
        } catch (err) {
          /* already stopped */
        }
      }
    },
  };
  return controller;
}

let composerVoice = null;

function composerVoiceEngine() {
  if (!composerVoice) {
    composerVoice = createVoiceTyping({
      input: $('#composer-body'),
      button: $('#composer-voice'),
      names: () => currentRoom(),
      onState: (listening) => setVoiceUi(listening),
      onText: () => {
        renderComposerHighlight();
        const room = currentRoom();
        if (room) syncComposer(room);
      },
      onEnd: (hadText) => {
        const input = $('#composer-body');
        if (input && hadText) {
          input.dispatchEvent(new Event('input', { bubbles: true }));
          input.focus();
        }
      },
    });
  }
  return composerVoice;
}

function requestVoiceStopForSend() {
  return composerVoiceEngine().stopForSend(() => {
    const form = $('#composer');
    if (form && typeof form.requestSubmit === 'function' && currentRoom()) {
      form.requestSubmit();
    }
  });
}

function cancelVoiceTyping() {
  if (composerVoice) composerVoice.cancel();
}

function startVoiceTyping() {
  composerVoiceEngine().toggle();
}

// --------------------------------------------------------------------------- owned-agent chat attachments and voice

// Attach/paste files and voice typing for an owned-agent prompt box. Uploads land in
// the agent's home room; the server turns them into file paths the agent can open.
function createChatExtras({ input, tray, attachBtn, fileInput, voiceBtn, roomId, draftKey, voiceNames, voiceDots, voiceWrap, onVoiceState, onError }) {
  const extras = { attachments: [], uploading: 0, recognition: null };

  const currentDraftKey = () => (typeof draftKey === 'function' ? draftKey() : draftKey || '');
  const persist = () => {
    const key = currentDraftKey();
    if (key) saveAttachmentDraft(key, extras.attachments);
  };
  const render = () =>
    renderAttachmentTray(tray, extras.attachments, () => {
      persist();
      render();
    });

  extras.persist = persist;
  extras.setAttachments = (items) => {
    extras.attachments = (items || []).map(cleanAttachmentDraft).filter(Boolean);
    render();
  };

  extras.upload = async (files) => {
    const room = roomId();
    if (!room) {
      onError('This agent has no home room to upload into.');
      return;
    }
    const uploadKey = currentDraftKey();
    for (const file of Array.from(files || [])) {
      if (!file) continue;
      if (file.size > 8 * 1024 * 1024) {
        onError(`${file.name || 'File'} is over the 8 MB upload limit.`);
        continue;
      }
      extras.uploading += 1;
      try {
        const data = await uploadToRoom(room, file);
        const item = {
          kind: data.kind || 'file',
          id: data.id,
          name: data.name || file.name || 'file',
          url: data.url,
          size: data.size || file.size,
        };
        if (!uploadKey || currentDraftKey() === uploadKey) {
          extras.attachments.push(item);
          render();
          persist();
        } else {
          const saved = readAttachmentDraft(uploadKey);
          saved.push(item);
          saveAttachmentDraft(uploadKey, saved);
        }
      } catch (err) {
        onError(err.message || 'Could not upload the file.');
      } finally {
        extras.uploading = Math.max(0, extras.uploading - 1);
      }
    }
  };

  const voiceTyping = createVoiceTyping({
    input,
    button: voiceBtn,
    names: typeof voiceNames === 'function' ? voiceNames : () => voiceNames,
    onState: (listening) => {
      if (voiceDots) {
        if (listening) buildVoiceDots(voiceDots);
        voiceDots.hidden = !listening;
      }
      if (voiceWrap) voiceWrap.classList.toggle('is-dictating', listening);
      if (typeof onVoiceState === 'function') onVoiceState(listening);
    },
    onText: () => {
      if (input) input.dispatchEvent(new Event('input', { bubbles: true }));
    },
    onEnd: (hadText) => {
      if (input && hadText) {
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
      }
    },
  });

  extras.voiceActive = () => voiceTyping.active();
  extras.requestVoiceStopForSend = (callback) => voiceTyping.stopForSend(callback);
  extras.toggleVoice = () => voiceTyping.toggle();
  extras.stopVoice = () => voiceTyping.cancel();

  extras.refs = () => extras.attachments.map(({ kind, id, name }) => ({ kind, id, name }));

  extras.reset = () => {
    extras.stopVoice();
    extras.attachments = [];
    extras.uploading = 0;
    render();
  };

  extras.discard = () => {
    extras.reset();
    const key = currentDraftKey();
    if (key) saveAttachmentDraft(key, []);
  };

  if (attachBtn && fileInput) {
    attachBtn.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', async (event) => {
      const files = Array.from(event.target.files || []);
      event.target.value = '';
      if (files.length) await extras.upload(files);
    });
  }
  if (input) {
    input.addEventListener('paste', (event) => {
      const files = Array.from((event.clipboardData && event.clipboardData.files) || []).filter((file) => file && file.size);
      if (!files.length) return;
      event.preventDefault();
      extras.upload(files);
    });
  }
  if (voiceBtn && voiceSupported()) {
    voiceBtn.hidden = false;
    if (voiceWrap) voiceWrap.classList.add('has-voice');
    voiceBtn.addEventListener('click', () => extras.toggleVoice());
  }
  return extras;
}

// --------------------------------------------------------------------------- drop files to attach

// Where files dropped anywhere on the window go: the chat that is on screen.
function fileDropTarget() {
  if (document.querySelector('dialog[open]')) return { blocked: 'Close this dialog before dropping files.' };
  const shown = (node) => Boolean(node && node.getClientRects().length);
  const masterInput = $('#master-input');
  if (state.masterExtras && shown(masterInput)) {
    if (masterInput.disabled) return { blocked: masterInput.placeholder || 'The master chat cannot take files right now.' };
    return { panel: $('.control-master'), input: masterInput, upload: state.masterExtras.upload };
  }
  const body = $('#composer-body');
  if (currentRoom() && shown(body)) {
    if (state.editMessageSeq) return { blocked: 'Finish editing this message before attaching files.' };
    return { panel: $('.feed-panel'), input: body, upload: uploadFiles };
  }
  return { blocked: 'Open a room or the Control room to attach files.' };
}

function bindFileDrop() {
  const overlay = el('div', { class: 'file-drop', 'aria-hidden': 'true', hidden: true },
    el('div', { class: 'file-drop-label' }, icon('paperclip'), el('span', {}, 'Drop to attach')));
  document.body.appendChild(overlay);
  let internal = false;
  let hideTimer = 0;
  const hide = () => {
    window.clearTimeout(hideTimer);
    overlay.hidden = true;
  };
  const isFileDrag = (event) =>
    !internal && Boolean(event.dataTransfer) && Array.from(event.dataTransfer.types || []).includes('Files');

  // Dragging an image out of the page can also report Files; leave those drags alone.
  window.addEventListener('dragstart', () => { internal = true; }, true);
  window.addEventListener('dragend', () => { internal = false; }, true);
  window.addEventListener('pointerdown', () => { internal = false; }, true);

  const over = (event) => {
    if (!isFileDrag(event)) return;
    // Always claim the drop so the browser never navigates away to the file.
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    const target = fileDropTarget();
    if (!target.panel) {
      hide();
      return;
    }
    const rect = target.panel.getBoundingClientRect();
    const top = Math.max(0, rect.top);
    const bottom = Math.min(window.innerHeight, rect.bottom);
    overlay.style.left = `${rect.left}px`;
    overlay.style.top = `${top}px`;
    overlay.style.width = `${rect.width}px`;
    overlay.style.height = `${Math.max(0, bottom - top)}px`;
    overlay.hidden = false;
    window.clearTimeout(hideTimer);
    hideTimer = window.setTimeout(hide, 1000);
  };
  window.addEventListener('dragenter', over, true);
  window.addEventListener('dragover', over, true);
  window.addEventListener('dragleave', (event) => {
    if (event.relatedTarget) return;
    const { clientX: x, clientY: y } = event;
    if (x <= 0 || y <= 0 || x >= window.innerWidth || y >= window.innerHeight) hide();
  }, true);
  window.addEventListener('drop', (event) => {
    hide();
    if (!isFileDrag(event)) {
      internal = false;
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const target = fileDropTarget();
    if (target.blocked) {
      showToast(target.blocked, 'error');
      return;
    }
    const transfer = event.dataTransfer;
    const items = Array.from(transfer.items || []).filter((item) => item.kind === 'file');
    const files = [];
    let folders = 0;
    if (items.length) {
      for (const item of items) {
        const entry = item.webkitGetAsEntry ? item.webkitGetAsEntry() : null;
        if (entry && entry.isDirectory) {
          folders += 1;
          continue;
        }
        const file = item.getAsFile();
        if (file) files.push(file);
      }
    } else {
      files.push(...Array.from(transfer.files || []));
    }
    if (folders) showToast('Folders cannot be attached. Drop the files inside instead.', 'error');
    if (!files.length) return;
    closeImageViewer();
    target.input.focus({ preventScroll: true });
    target.upload(files);
  }, true);
}

// --------------------------------------------------------------------------- pinned messages

async function togglePin(msg) {
  const room = currentRoom();
  if (!room || !msg) return;
  const pinned = !msg.pinned;
  try {
    await api(`/api/rooms/${encodeURIComponent(room.id)}/messages/${msg.seq}/pin`, {
      method: 'POST',
      body: { author: HUMAN, session: HUMAN_SESSION, pinned },
    });
    showToast(pinned ? `Pinned message #${msg.seq}` : `Unpinned message #${msg.seq}`, 'success');
    state.messagesSig = '';
    state.pinsSig = '';
    await refreshState();
  } catch (err) {
    showToast(err.message || 'Could not update the pin.', 'error');
  }
}

function renderPinCard(msg) {
  const isHuman = msg.author === HUMAN;
  const card = el('article', { class: `pin-card kind-${msg.kind}`, dataset: { seq: String(msg.seq) } });
  const avatar = el(
    'span',
    { class: `avatar ${avatarClass(msg.author)}`, 'aria-hidden': 'true' },
    avatarText(msg.author)
  );
  const head = el(
    'div',
    { class: 'pin-card-head' },
    el(
      'span',
      { class: 'message-author' },
      isHuman ? 'You' : msg.author,
      isHuman ? el('span', { class: 'at' }, ' · human') : null
    ),
    el('span', { class: 'kind-badge' }, msg.kind || 'note'),
    el(
      'div',
      { class: 'pin-card-tools' },
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-secondary btn-small',
          title: `Jump to message #${msg.seq}`,
          onclick: () => jumpToPinned(msg.seq),
        },
        icon('arrow-right', 'icon icon-sm'),
        el('span', {}, 'Jump')
      ),
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-ghost btn-small pin-unpin-btn',
          title: `Unpin message #${msg.seq}`,
          onclick: () => togglePin(msg),
        },
        icon('pin', 'icon icon-sm'),
        el('span', {}, 'Unpin')
      )
    )
  );
  const meta = el(
    'div',
    { class: 'message-meta' },
    el('span', { title: fullTime(msg.created_at) }, relativeTime(msg.created_at)),
    el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'),
    el('span', {}, `#${msg.seq}`)
  );
  if (msg.to) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(el('span', {}, `to @${msg.to}`));
  }
  if (msg.reply_to) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(el('span', {}, `reply → #${msg.reply_to}`));
  }
  meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
  meta.appendChild(
    el(
      'span',
      { class: 'meta-pin', title: msg.pinned_at ? fullTime(msg.pinned_at) : 'Pinned' },
      icon('pin'),
      msg.pinned_at ? `pinned ${relativeTime(msg.pinned_at)}` : 'pinned'
    )
  );
  if (msg.edited_at) {
    meta.appendChild(el('span', { class: 'meta-sep', 'aria-hidden': 'true' }, '·'));
    meta.appendChild(el('span', { title: fullTime(msg.edited_at) }, 'edited'));
  }
  const main = el(
    'div',
    { class: 'pin-card-main' },
    head,
    meta,
    renderMessageBody(msg.body)
  );
  const refRow = renderRefsRow(msg.refs);
  if (refRow) main.appendChild(refRow);
  card.appendChild(avatar);
  card.appendChild(main);
  return card;
}

function renderPins(room, { force = false } = {}) {
  const pins = (room && room.pins) || [];
  const countEl = $('#pins-count');
  if (countEl) {
    countEl.hidden = pins.length === 0;
    countEl.textContent = String(pins.length);
  }
  const openBtn = $('#pins-open-btn');
  if (openBtn) {
    openBtn.classList.toggle('has-pins', pins.length > 0);
    openBtn.setAttribute('aria-label', `Open pinned messages (${pins.length})`);
    openBtn.title = pins.length
      ? `${pins.length} pinned message${pins.length === 1 ? '' : 's'}`
      : 'No pinned messages yet';
  }
  const dialog = $('#pins-dialog');
  if (!room || !dialog) return;
  const subtitle = $('#pins-subtitle');
  if (subtitle) subtitle.textContent = `Important messages from #${room.id}, saved for quick reference.`;
  const signature = JSON.stringify([
    room.id,
    pins.map((p) => [p.seq, p.kind, p.author, p.edited_at || '', p.pinned_at || '', p.body || '', p.refs || []]),
  ]);
  if (!force && signature === state.pinsSig) return;
  state.pinsSig = signature;
  const list = $('#pins-list');
  clear(list);
  if (!pins.length) {
    list.appendChild(
      el(
        'div',
        { class: 'pins-empty' },
        icon('pin', 'icon pins-empty-icon'),
        el('h3', {}, 'No pinned messages yet'),
        el('p', {}, 'Use Pin on any message to save it here for quick reference.')
      )
    );
    return;
  }
  for (const msg of pins) list.appendChild(renderPinCard(msg));
}

function openPinsDialog(opener) {
  const dialog = $('#pins-dialog');
  if (!dialog) return;
  state.pinsOpener = opener || document.activeElement;
  const room = currentRoom();
  if (room) renderPins(room, { force: true });
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#pins-close').focus(), 0);
}

function closePinsDialog() {
  const dialog = $('#pins-dialog');
  if (dialog && dialog.open) dialog.close();
}

function jumpToPinned(seq) {
  closePinsDialog();
  jumpToMessage(seq);
}

function jumpButton(seq) {
  return el(
    'button',
    {
      type: 'button',
      class: 'btn btn-secondary',
      title: `Jump to message #${seq}`,
      'aria-label': `Jump to message #${seq}`,
      onclick: () => {
        closeSidebar({ restoreFocus: false });
        jumpToMessage(seq);
      },
    },
    icon('arrow-right', 'icon icon-sm'),
    el('span', {}, 'Jump')
  );
}

function jumpToMessage(seq) {
  const room = currentRoom();
  if (!room) return;
  const loaded = (room.messages || []).some((m) => Number(m.seq) === Number(seq));
  if (!loaded) {
    showToast(`Message #${seq} is older than the loaded messages.`, 'error');
    return;
  }
  if (state.filterKind !== 'all' || state.search.trim()) {
    state.filterKind = 'all';
    state.search = '';
    const search = $('#feed-search');
    if (search) search.value = '';
    renderFilters(room);
    state.messagesSig = '';
    renderMessages(room);
  }
  scrollToMessage(seq);
}

// --------------------------------------------------------------------------- private notes

function renderNotes(room) {
  const has = Boolean(room && room.has_note);
  const btn = $('#notes-open-btn');
  const dot = $('#notes-dot');
  if (btn) {
    btn.classList.toggle('has-note', has);
    btn.title = has ? 'Private notes (saved)' : 'Private notes';
    btn.setAttribute('aria-label', has ? 'Open private notes (saved)' : 'Open private notes');
  }
  if (dot) dot.hidden = !has;
  if (room) setNotesSubtitle(state.noteRoom || room.id);
}

function setNotesSubtitle(roomId) {
  const subtitle = $('#notes-subtitle');
  if (subtitle && roomId) {
    subtitle.textContent = `A private notepad for #${roomId}. Agents cannot see it.`;
  }
}

function masterNotesRoom(projectId) {
  const master = projectId ? projectMaster(projectId) : null;
  const roomId = master && master.room ? String(master.room) : '';
  if (!roomId) return '';
  const rooms = (state.data && state.data.rooms) || [];
  const room = rooms.find((item) => item && item.id === roomId);
  return room && room.project === projectId ? roomId : '';
}

function rememberNoteState(roomId, has) {
  state.noteFlags = state.noteFlags || {};
  state.noteFlags[roomId] = has;
  const room = currentRoom();
  if (room && room.id === roomId) {
    room.has_note = has;
    renderNotes(room);
  }
  if (state.controlOpen) renderMasterNotes(state.controlProject);
}

async function refreshMasterNoteState(roomId) {
  if (!roomId) return;
  try {
    const body = await loadNote(roomId);
    if (state.noteRoom === roomId) return;
    rememberNoteState(roomId, Boolean(body.trim()));
  } catch (err) {
    // The button still opens the dialog, which reports load errors itself.
  }
}

function renderMasterNotes(projectId) {
  const btn = $('#master-notes-btn');
  if (!btn) return;
  const roomId = masterNotesRoom(projectId);
  if (roomId !== state.masterNoteRoom) {
    state.masterNoteRoom = roomId;
    refreshMasterNoteState(roomId);
  }
  const has = Boolean(roomId && state.noteFlags && state.noteFlags[roomId]);
  btn.disabled = !roomId;
  btn.classList.toggle('has-note', has);
  if (roomId) {
    btn.title = `Private notes for #${roomId}${has ? ' (saved)' : ''}`;
    btn.setAttribute('aria-label', `Open private notes for #${roomId}${has ? ' (saved)' : ''}`);
  } else {
    btn.title = 'Configure a master agent to keep private notes for its room';
    btn.setAttribute('aria-label', 'Private notes unavailable');
  }
  const dot = $('#master-notes-dot');
  if (dot) dot.hidden = !has;
}

const NOTE_AUTOSAVE_MS = 600;
const NOTE_RETRY_MS = 5000;
const NOTE_DRAFT_PREFIX = 'ab-note-draft:';
let noteLoadToken = 0;
let noteRecovery = Promise.resolve();

function setNoteStatus(text, { error = false } = {}) {
  const status = $('#note-status');
  if (!status) return;
  status.textContent = text || '';
  status.classList.toggle('is-error', error);
}

function savedNoteStatus(body) {
  return body.trim() ? 'Saved' : 'Notes save automatically';
}

// Unsaved text is kept in this browser until the board confirms it, so a
// closed tab or a failed save does not lose it.
function readNoteDraft(roomId) {
  try {
    return localStorage.getItem(NOTE_DRAFT_PREFIX + roomId);
  } catch (err) {
    return null;
  }
}

function writeNoteDraft(roomId, body) {
  try {
    localStorage.setItem(NOTE_DRAFT_PREFIX + roomId, body);
  } catch (err) {}
}

function clearNoteDraft(roomId, body) {
  try {
    if (localStorage.getItem(NOTE_DRAFT_PREFIX + roomId) === body) localStorage.removeItem(NOTE_DRAFT_PREFIX + roomId);
  } catch (err) {}
}

function noteRoute(roomId) {
  return `/api/rooms/${encodeURIComponent(roomId)}/note`;
}

async function postNote(roomId, body) {
  const response = await api(noteRoute(roomId), {
    method: 'POST',
    body: { author: HUMAN, session: HUMAN_SESSION, body },
  });
  clearNoteDraft(roomId, body);
  const saved = (response && response.data && response.data.body) || '';
  rememberNoteState(roomId, Boolean(saved.trim()));
  return saved;
}

function recoverNoteDrafts() {
  const rooms = [];
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith(NOTE_DRAFT_PREFIX)) rooms.push(key.slice(NOTE_DRAFT_PREFIX.length));
    }
  } catch (err) {}
  noteRecovery = Promise.all(rooms.map(async (roomId) => {
    const body = readNoteDraft(roomId);
    if (body === null) return;
    try {
      await postNote(roomId, body);
    } catch (err) {
      if (/does not exist/.test(err.message || '')) clearNoteDraft(roomId, body);
    }
  }));
  return noteRecovery;
}

async function loadNote(roomId) {
  const response = await api(`${noteRoute(roomId)}?session=${encodeURIComponent(HUMAN_SESSION)}`);
  return (response && response.data && response.data.body) || '';
}

function cancelNoteTimer() {
  if (state.noteTimer) window.clearTimeout(state.noteTimer);
  state.noteTimer = null;
}

async function openNotesDialog(opener, roomId) {
  const dialog = $('#notes-dialog');
  const target = roomId || (currentRoom() && currentRoom().id);
  const input = $('#note-text');
  if (!dialog || !target || !input || dialog.open) return;
  const token = ++noteLoadToken;
  state.notesOpener = opener || document.activeElement;
  state.noteRoom = target;
  setNotesSubtitle(target);
  state.noteDirty = false;
  input.value = '';
  input.disabled = true;
  setNoteStatus('Loading…');
  dialog.showModal();
  try {
    await noteRecovery;
    const body = await loadNote(target);
    if (token !== noteLoadToken) return;
    const draft = readNoteDraft(target);
    input.value = draft === null ? body : draft;
    input.disabled = false;
    rememberNoteState(target, Boolean(body.trim()));
    if (draft !== null && draft !== body) {
      state.noteDirty = true;
      saveNote();
    } else {
      if (draft !== null) clearNoteDraft(target, draft);
      setNoteStatus(savedNoteStatus(body));
    }
    window.setTimeout(() => input.focus(), 0);
  } catch (err) {
    if (token !== noteLoadToken) return;
    setNoteStatus(`Could not load the note: ${err.message || 'unknown error'}`, { error: true });
  }
}

function queueNoteSave(delay = NOTE_AUTOSAVE_MS) {
  cancelNoteTimer();
  state.noteTimer = window.setTimeout(() => {
    state.noteTimer = null;
    if (state.noteSaving) {
      queueNoteSave(200);
      return;
    }
    if (state.noteDirty) saveNote();
  }, delay);
}

function handleNoteInput() {
  const input = $('#note-text');
  if (!state.noteRoom || !input || input.disabled) return;
  state.noteDirty = true;
  writeNoteDraft(state.noteRoom, input.value);
  setNoteStatus('Unsaved changes');
  queueNoteSave();
}

function saveNote() {
  if (state.noteSaving && state.notePromise) return state.notePromise;
  const roomId = state.noteRoom;
  const input = $('#note-text');
  if (!roomId || !input) return Promise.resolve(false);
  cancelNoteTimer();
  const body = input.value;
  const token = noteLoadToken;
  state.noteSaving = true;
  setNoteStatus('Saving…');
  const run = (async () => {
    let ok = false;
    try {
      const saved = await postNote(roomId, body);
      ok = true;
      if (token === noteLoadToken && input.value === body) {
        state.noteDirty = false;
        setNoteStatus(saved.trim() ? 'Saved' : 'Cleared');
      }
    } catch (err) {
      if (token === noteLoadToken) {
        const reason = String(err.message || 'unknown error').replace(/\.+$/, '');
        setNoteStatus(`Could not save the note: ${reason}. Retrying…`, { error: true });
      }
    } finally {
      state.noteSaving = false;
      state.notePromise = null;
      if (token === noteLoadToken && state.noteDirty && !state.noteTimer) {
        queueNoteSave(ok ? NOTE_AUTOSAVE_MS : NOTE_RETRY_MS);
      }
    }
    return ok;
  })();
  state.notePromise = run;
  return run;
}

async function flushNote() {
  cancelNoteTimer();
  while (state.noteDirty || state.noteSaving) {
    const ok = await saveNote();
    if (!ok) return false;
  }
  return true;
}

async function closeNotesDialog() {
  const dialog = $('#notes-dialog');
  if (!dialog || !dialog.open) return;
  if (!(await flushNote())) return;
  if (dialog.open) dialog.close();
}

function handleNotesClosed() {
  cancelNoteTimer();
  const roomId = state.noteRoom;
  const input = $('#note-text');
  if (roomId && input && state.noteDirty) {
    const body = input.value;
    writeNoteDraft(roomId, body);
    const pending = state.notePromise || Promise.resolve();
    noteRecovery = pending
      .then(() => postNote(roomId, body))
      .catch((err) => showToast(`Could not save the note: ${err.message || 'unknown error'}`, 'error'));
  }
  noteLoadToken += 1;
  state.noteRoom = '';
  state.noteDirty = false;
  if (state.notesOpener && document.contains(state.notesOpener)) state.notesOpener.focus();
  state.notesOpener = null;
}

function flushNoteOnLeave() {
  const roomId = state.noteRoom;
  const input = $('#note-text');
  if (!roomId || !input || !state.noteDirty) return;
  const body = input.value;
  writeNoteDraft(roomId, body);
  cancelNoteTimer();
  try {
    fetch(noteRoute(roomId), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ author: HUMAN, session: HUMAN_SESSION, body }),
      keepalive: true,
    }).catch(() => {});
  } catch (err) {}
}

// --------------------------------------------------------------------------- message edit/delete + room directive

function removeTempComposerKinds() {
  const kindSelect = $('#composer-kind');
  if (!kindSelect) return;
  Array.from(kindSelect.options).forEach((option) => {
    if (option.dataset && option.dataset.editTemp) option.remove();
  });
}

function updateComposerEditUI() {
  const editing = Boolean(state.editMessageSeq);
  const form = $('#composer');
  if (form) form.classList.toggle('is-editing', editing);
  const bar = $('#edit-bar');
  if (bar) bar.hidden = !editing;
  const attach = $('#composer-attach');
  if (attach) attach.hidden = editing;
  const target = $('#edit-bar-target');
  if (target) target.textContent = editing ? `#${state.editMessageSeq}` : '';
  const input = $('#composer-body');
  if (input) input.placeholder = editing ? 'Edit your message…' : 'Write a message or ask…';
  const label = $('#send-label');
  if (label && !state.sending) label.textContent = editing ? 'Save changes' : 'Send';
}

function startComposerEdit(msg) {
  if (!msg || msg.author !== HUMAN) return;
  closeAllCustomDropdowns();
  if (state.inlineEdit) cancelInlineEdit(false);
  if (state.sending || state.savingEditMessage) return;
  const room = currentRoom();
  if (!room) return;
  cancelVoiceTyping();
  state.replyTo = null;
  state.replyAuthor = '';
  stashRoomAttachments();
  clearAttachments();
  clearComposerError();
  state.editMessageSeq = msg.seq;
  state.editMessageRoom = room.id;
  state.editMessageOpener = document.activeElement;
  state.savingEditMessage = false;
  const kind = msg.kind || 'note';
  state.composerKind = kind;
  const kindSelect = $('#composer-kind');
  if (kindSelect && !Array.from(kindSelect.options).some((option) => option.value === kind)) {
    const option = document.createElement('option');
    option.value = kind;
    option.textContent = kind.charAt(0).toUpperCase() + kind.slice(1);
    option.hidden = true;
    option.dataset.editTemp = '1';
    kindSelect.appendChild(option);
  }
  const body = $('#composer-body');
  body.value = msg.body || '';
  closeMentionPopup();
  syncComposer(room);
  scrollComposerIntoView();
  body.focus();
  const end = body.value.length;
  body.setSelectionRange(end, end);
}

function cancelComposerEdit() {
  if (!state.editMessageSeq) return;
  state.editMessageSeq = null;
  state.editMessageRoom = '';
  state.savingEditMessage = false;
  state.composerKind = 'task';
  removeTempComposerKinds();
  const body = $('#composer-body');
  const room = currentRoom();
  if (body) body.value = room ? readComposerDraft(composerDraftKey(room.id)) : '';
  if (room) {
    state.composerAttachRoom = '';
    restoreRoomAttachments(room);
  }
  clearComposerError();
  closeMentionPopup();
  if (room) syncComposer(room);
  else updateComposerEditUI();
}

async function saveComposerEdit(room, bodyEl, body) {
  if (state.savingEditMessage || !state.editMessageSeq) return;
  const seq = state.editMessageSeq;
  const editRoom = state.editMessageRoom || room.id;
  if (!body) {
    showComposerError('Write the message text first.');
    bodyEl.focus();
    return;
  }
  if (utf8Bytes(body) > MAX_SPILL_BYTES) {
    showComposerError('Message is over the 8 MB text-file limit.');
    bodyEl.focus();
    return;
  }
  state.savingEditMessage = true;
  setSending(true);
  try {
    await api(`/api/rooms/${encodeURIComponent(editRoom)}/messages/${seq}`, {
      method: 'PATCH',
      body: {
        author: HUMAN,
        kind: state.composerKind,
        body,
        session: HUMAN_SESSION,
      },
    });
    state.editMessageSeq = null;
    state.editMessageRoom = '';
    state.composerKind = 'task';
    removeTempComposerKinds();
    bodyEl.value = readComposerDraft(composerDraftKey(editRoom));
    closeMentionPopup();
    closeAllCustomDropdowns();
    showToast(`Message #${seq} updated`, 'success');
    state.messagesSig = '';
    await refreshState({ silent: true });
    bodyEl.focus();
  } catch (err) {
    showComposerError(err.message || 'Could not update the message.');
    bodyEl.focus();
  } finally {
    state.savingEditMessage = false;
    setSending(false);
    const activeRoom = currentRoom();
    if (activeRoom) syncComposer(activeRoom);
    else updateComposerEditUI();
  }
}

const INLINE_EDIT_KINDS = ['note', 'ask', 'task', 'decision'];

function inlineKindLabel(kind) {
  return String(kind || 'note').replace(/^./, (ch) => ch.toUpperCase());
}

function renderInlineEditor(msg) {
  // The editor is rebuilt on every render, so drop the previous custom dropdown.
  dropCustomSelect('inline-edit-kind');
  const edit = state.inlineEdit || {};
  const wrap = el('div', { class: 'inline-edit' });
  const popup = el('div', {
    class: 'mention-popup inline-edit-mentions',
    id: 'inline-edit-mention-popup',
    role: 'listbox',
    'aria-label': 'Mention a member',
    hidden: true,
  });
  const input = el('textarea', {
    class: 'inline-edit-input',
    id: 'inline-edit-input',
    rows: '2',
    maxlength: String(MAX_SPILL_BYTES),
    spellcheck: 'true',
    placeholder: 'Edit your message…',
    'aria-label': `Edit message #${msg.seq}`,
  });
  input.value = edit.draft !== undefined ? edit.draft : msg.body || '';
  const kind = el('select', { class: 'inline-edit-kind', id: 'inline-edit-kind', 'aria-label': 'Message kind' });
  const kinds = INLINE_EDIT_KINDS.slice();
  const currentKind = edit.kind || msg.kind || 'note';
  if (!kinds.includes(currentKind)) kinds.push(currentKind);
  for (const value of kinds) kind.appendChild(el('option', { value }, inlineKindLabel(value)));
  kind.value = currentKind;
  const error = el('p', { class: 'form-error inline-edit-error', id: 'inline-edit-error', role: 'alert', hidden: true });
  const hideError = () => {
    error.hidden = true;
    error.textContent = '';
  };
  kind.addEventListener('change', () => {
    if (state.inlineEdit) state.inlineEdit.kind = kind.value;
  });
  input.addEventListener('input', () => {
    if (state.inlineEdit) state.inlineEdit.draft = input.value;
    hideError();
    updateMentionPopup();
  });
  input.addEventListener('click', updateMentionPopup);
  input.addEventListener('blur', () => {
    window.setTimeout(closeMentionPopup, 120);
  });
  input.addEventListener('keydown', (event) => {
    const popupEl = $('#inline-edit-mention-popup');
    if (popupEl && !popupEl.hidden) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        if (state.mentionItems.length) {
          event.preventDefault();
          const step = event.key === 'ArrowDown' ? 1 : -1;
          state.mentionIndex = (state.mentionIndex + step + state.mentionItems.length) % state.mentionItems.length;
          renderMentionPopup(currentRoom());
          const active = popupEl.querySelector('.mention-item.is-active');
          if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
        }
        return;
      }
      if ((event.key === 'Enter' || event.key === 'Tab') && state.mentionItems.length) {
        event.preventDefault();
        chooseMention(state.mentionItems[state.mentionIndex]);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        closeMentionPopup();
        return;
      }
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      cancelInlineEdit(true);
      return;
    }
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    saveInlineEdit();
  });
  const cancelBtn = el(
    'button',
    { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => cancelInlineEdit(true) },
    'Cancel'
  );
  const saveBtn = el(
    'button',
    { type: 'button', class: 'btn btn-primary btn-small', id: 'inline-edit-save', onclick: () => saveInlineEdit() },
    'Save changes'
  );
  wrap.appendChild(popup);
  wrap.appendChild(input);
  wrap.appendChild(error);
  wrap.appendChild(
    el(
      'div',
      { class: 'inline-edit-foot' },
      kind,
      el('span', { class: 'inline-edit-hint' }, 'escape to cancel · enter to save'),
      el('div', { class: 'inline-edit-actions' }, cancelBtn, saveBtn)
    )
  );
  enhanceSelect(kind);
  return wrap;
}

function startInlineEdit(msg) {
  if (!msg || msg.author !== HUMAN) return;
  closeAllCustomDropdowns();
  cancelVoiceTyping();
  cancelComposerEdit();
  if (state.inlineEdit) {
    closeMentionPopup();
    state.inlineEdit = null;
  }
  const room = currentRoom();
  if (!room) return;
  state.inlineEdit = {
    seq: msg.seq,
    room: room.id,
    kind: msg.kind || 'note',
    draft: msg.body || '',
    saving: false,
    needsRender: true,
  };
  state.messagesSig = '';
  renderMessages(room);
}

function cancelInlineEdit(restoreFocus = true) {
  if (!state.inlineEdit) return;
  closeMentionPopup();
  dropCustomSelect('inline-edit-kind');
  const seq = state.inlineEdit.seq;
  state.inlineEdit = null;
  state.messagesSig = '';
  const room = currentRoom();
  if (room) renderMessages(room);
  if (restoreFocus) {
    const card = document.querySelector(`.message-card[data-seq="${seq}"]`);
    if (card) card.focus({ preventScroll: true });
  }
}

async function saveInlineEdit() {
  const edit = state.inlineEdit;
  if (!edit || edit.saving) return;
  const input = $('#inline-edit-input');
  const kindEl = $('#inline-edit-kind');
  const errorEl = $('#inline-edit-error');
  const body = input ? input.value.trim() : '';
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  if (!body) {
    if (errorEl) {
      errorEl.textContent = 'Write the message text first.';
      errorEl.hidden = false;
    }
    if (input) input.focus();
    return;
  }
  if (utf8Bytes(body) > MAX_SPILL_BYTES) {
    if (errorEl) {
      errorEl.textContent = 'Message is over the 8 MB text-file limit.';
      errorEl.hidden = false;
    }
    if (input) input.focus();
    return;
  }
  const seq = edit.seq;
  const roomId = edit.room;
  edit.saving = true;
  const saveBtn = $('#inline-edit-save');
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = 'Saving…';
  }
  try {
    await api(`/api/rooms/${encodeURIComponent(roomId)}/messages/${seq}`, {
      method: 'PATCH',
      body: {
        author: HUMAN,
        kind: (kindEl && kindEl.value) || edit.kind || 'note',
        body,
        session: HUMAN_SESSION,
      },
    });
    closeMentionPopup();
    dropCustomSelect('inline-edit-kind');
    state.inlineEdit = null;
    showToast(`Message #${seq} updated`, 'success');
    state.messagesSig = '';
    await refreshState({ silent: true });
  } catch (err) {
    edit.saving = false;
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = 'Save changes';
    }
    if (errorEl) {
      errorEl.hidden = false;
      errorEl.textContent = err.message || 'Could not update the message.';
    }
    if (input) input.focus();
  }
}

function openDeleteMessageDialog(msg) {
  if (!msg) return;
  const dialog = $('#delete-message-dialog');
  const room = currentRoom();
  state.deleteMessageSeq = msg.seq;
  state.deleteMessageRoom = (room && room.id) || msg.room || '';
  state.deleteMessageOpener = document.activeElement;
  state.deletingMessage = false;
  $('#delete-message-name').textContent = msg.author === HUMAN ? `message #${msg.seq}` : `message #${msg.seq} from @${msg.author}`;
  const error = $('#delete-message-error');
  error.hidden = true;
  error.textContent = '';
  const button = $('#delete-message-confirm');
  button.disabled = false;
  button.querySelector('span').textContent = 'Delete message';
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#delete-message-cancel').focus(), 0);
}

function closeDeleteMessageDialog() {
  const dialog = $('#delete-message-dialog');
  if (dialog.open) dialog.close();
}

async function confirmDeleteMessage() {
  if (state.deletingMessage || !state.deleteMessageSeq) return;
  const room = state.deleteMessageRoom || (currentRoom() && currentRoom().id);
  const seq = state.deleteMessageSeq;
  const errorEl = $('#delete-message-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#delete-message-confirm');
  state.deletingMessage = true;
  setButtonBusy(button, true, 'Deleting…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room)}/messages/${seq}`, {
      method: 'DELETE',
      body: { author: HUMAN, session: HUMAN_SESSION },
    });
    closeDeleteMessageDialog();
    showToast(`Message #${seq} deleted`, 'success');
    await refreshState({ silent: true });
  } catch (err) {
    errorEl.textContent = err.message || 'Could not delete the message.';
    errorEl.hidden = false;
  } finally {
    state.deletingMessage = false;
    setButtonBusy(button, false);
  }
}

async function toggleAgentStar(roomId, author, starred, button) {
  if (!roomId || !author || !button || button.disabled) return;
  button.disabled = true;
  try {
    await api(`/api/rooms/${encodeURIComponent(roomId)}/agents/${encodeURIComponent(author)}/star`, {
      method: 'POST',
      body: { starred: Boolean(starred) },
    });
    state.agentsSig = '';
    await refreshState({ silent: true });
  } catch (err) {
    button.disabled = false;
    showToast((err && err.message) || 'Could not update star.', 'error');
  }
}

function openRemoveAgentDialog(author, roomId, opener) {
  if (!author || author === HUMAN) return;
  const room = currentRoom();
  const dialog = $('#remove-agent-dialog');
  if (!dialog) return;
  state.removeAgentAuthor = author;
  state.removeAgentRoom = roomId || (room && room.id) || '';
  state.removeAgentOpener = opener || document.activeElement;
  state.removingAgent = false;
  $('#remove-agent-name').textContent = `@${author}`;
  $('#remove-agent-room').textContent = `#${state.removeAgentRoom}`;
  const error = $('#remove-agent-error');
  error.hidden = true;
  error.textContent = '';
  const button = $('#remove-agent-confirm');
  button.disabled = false;
  button.querySelector('span').textContent = 'Remove agent';
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#remove-agent-cancel').focus(), 0);
}

function closeRemoveAgentDialog() {
  const dialog = $('#remove-agent-dialog');
  if (dialog && dialog.open) dialog.close();
}

async function confirmRemoveAgent() {
  if (state.removingAgent || !state.removeAgentAuthor) return;
  const room = state.removeAgentRoom || (currentRoom() && currentRoom().id);
  const author = state.removeAgentAuthor;
  const errorEl = $('#remove-agent-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#remove-agent-confirm');
  state.removingAgent = true;
  setButtonBusy(button, true, 'Removing…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room)}/agents/${encodeURIComponent(author)}`, {
      method: 'DELETE',
      body: { author: HUMAN, session: HUMAN_SESSION },
    });
    closeRemoveAgentDialog();
    showToast(`@${author} removed from Connected`, 'success');
    state.agentsSig = '';
    await refreshState({ silent: true });
  } catch (err) {
    errorEl.textContent = err.message || 'Could not remove the agent.';
    errorEl.hidden = false;
  } finally {
    state.removingAgent = false;
    setButtonBusy(button, false);
  }
}

function openDirectiveDialog(opener) {
  const room = currentRoom();
  if (!room) return;
  const dialog = $('#directive-dialog');
  state.directiveOpener = opener || document.activeElement;
  state.savingDirective = false;
  $('#directive-title').textContent = `Edit #${room.id} directive`;
  $('#directive-purpose').value = room.purpose || '';
  const error = $('#directive-error');
  error.hidden = true;
  error.textContent = '';
  const button = $('#directive-save');
  button.disabled = false;
  button.querySelector('span').textContent = 'Save directive';
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#directive-purpose').focus(), 0);
}

function closeDirectiveDialog() {
  const dialog = $('#directive-dialog');
  if (dialog.open) dialog.close();
}

async function handleDirectiveSubmit(event) {
  event.preventDefault();
  if (state.savingDirective) return;
  const room = currentRoom();
  if (!room) return;
  const input = $('#directive-purpose');
  const purpose = input.value.trim();
  const errorEl = $('#directive-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#directive-save');
  state.savingDirective = true;
  setButtonBusy(button, true, 'Saving…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room.id)}`, {
      method: 'PATCH',
      body: { purpose, author: HUMAN, session: HUMAN_SESSION },
    });
    closeDirectiveDialog();
    showToast('Room directive updated', 'success');
    await refreshState({ silent: true });
  } catch (err) {
    errorEl.textContent = err.message || 'Could not update the directive.';
    errorEl.hidden = false;
    input.focus();
  } finally {
    state.savingDirective = false;
    setButtonBusy(button, false);
  }
}

// --------------------------------------------------------------------------- prompts / integration kit

function promptAuthor() {
  return ($('#connect-author').value.trim() || 'codex').replace(/\s+/g, '-');
}

function nextFreeAuthor(base, live) {
  const name = (base || 'codex').replace(/\s+/g, '-').slice(0, 64);
  if (!live.has(name)) return name;
  let number = 2;
  while (true) {
    const suffix = `-${number}`;
    const candidate = name.slice(0, 64 - suffix.length) + suffix;
    if (!live.has(candidate)) return candidate;
    number += 1;
  }
}

function syncConnectAuthor(room) {
  const input = $('#connect-author');
  if (!input) return false;
  const current = input.value.trim() || 'codex';
  const live = new Set(
    ((room && room.roster) || [])
      .filter((entry) => entry.session_state === 'live' && entry.author !== HUMAN)
      .map((entry) => entry.author)
  );
  if (!live.has(current)) return false;
  const next = nextFreeAuthor(current, live);
  if (next === current) return false;
  input.value = next;
  updateConnectPrompt();
  return true;
}

function promptRoom() {
  const raw = $('#connect-room').value.trim() || state.selectedRoom || 'proj-alpha';
  return raw.replace(/\s+/g, '-');
}

function promptPurpose(room) {
  const current = currentRoom();
  if (current && current.id === room && current.purpose) return current.purpose;
  return `Shared findings for ${room}`;
}

function promptInstructions() {
  const input = $('#connect-instructions');
  return input ? input.value.trim() : '';
}

function promptProject(room) {
  const current = currentRoom();
  if (current && current.id === room && current.project) return current.project;
  const match = ((state.data && state.data.rooms) || []).find((item) => item.id === room);
  return (match && match.project) || '';
}

function idleCommand(meta, room, author) {
  return `"${meta.python}" "${meta.idle || 'client/idle.py'}" ${room} --as ${author}`;
}

function projectInfoLines(projectInfo) {
  if (!projectInfo) return [];
  return [
    `Project: ${projectInfo.id}`,
    `Project root (cwd): ${projectInfo.root_path || '(not set)'}`,
  ];
}

function buildAgentPrompt(author, room, meta, purpose, projectInfo = null, instructions = '') {
  const url = meta.prompt_url || meta.board_url;
  const api = promptApiUrls(meta, room);
  const idle = idleCommand(meta, room, author);
  return [
    `Connect to the local agent-board and work in room "${room}" as author "${author}".`,
    '',
    `Board URL: ${url}`,
    `MCP server: ${meta.server}`,
    `Python: ${meta.python}`,
    `Purpose: ${purpose}`,
    ...projectInfoLines(projectInfo),
    ...(instructions ? ['', 'User instructions:', instructions] : []),
    'If your client supports MCP, register the server with that command and script path. Otherwise use the CLI or HTTP API below.',
    '',
    'Working rules:',
    `1. Start every turn with board_inbox(room="${room}", author="${author}"). Read new messages, open asks, open tasks, and file claims.`,
    `2. Before editing shared files, call board_claim(room="${room}", author="${author}", paths=[...], reason="..."). Call board_release when done.`,
    `3. Post findings, decisions, artifacts, and status with board_post(room="${room}", author="${author}", kind="note|ask|task|answer|artifact|decision|status", body="..."). Keep posts short and point to paths or links.`,
    '4. Answer an ask addressed to you with board_post(kind="answer", reply_to=<ask seq>). Open tasks are claimed work: claim one with board_claim_task(room, seq, author) before you start, release it with board_release_task if you stop, and complete it with board_post(kind="answer", reply_to=<task seq>). Report progress on your claimed task with board_task_progress(room, seq, author, todos=[...], done=[n], percent=0..100) so the human sees the todo checklist and percent done. Claim only one open task at a time: pick the task you will start now and leave the other open tasks for other agents. Do not claim every open task. Address one agent with to="<author>".',
    '5. You cannot receive messages while a turn is running. Read at the start of a turn and post before you finish. While you work, re-check board_inbox between steps in case the human or another agent sends a correction or question.',
    '6. Status is "online", "busy" or "offline". Post kind="status" body="busy" while you actively work on a task, and body="online" when you are waiting for mail. Busy agents are working; online agents are ready for new messages; offline agents are dead until the user wakes them.',
    '7. Before you post body="offline", always check the board/inbox one last time, then run the idling action below in the foreground (let it block until it exits) so the human can reply. Do not start the idle script in the background. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits. The human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retirement) and can Retire you from your agent card, which makes the idle script post offline at once. If you are retired, stay offline: stop your turn, do not restart the idle script, and do not post online again until the human sends you a new message. Only go offline after the idle script stops.',
    '8. Idling action (agents without hooks): when your turn work is done, run this command in the foreground (blocking) to stay online and wait for new messages; do not run it in the background. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits. Run it as shown, without a timeout prefix or timeout argument: the script times itself out with the room\'s idle timeout, so do not add your own timeout:',
    `   ${idle}`,
    '   It posts status online, keeps your author alive, and blocks until new mail arrives, the human\'s idle timeout expires, or the human retires you. It prints new mail and exits; with no mail it posts offline before exit; Ctrl+C posts offline at once. If it prints RETIRED, stop and stay offline: do not run it again or post online until the human sends you a new message. Run it (or board_inbox) before you go offline.',
    '9. Attachments: attach images or files instead of pasting them. Upload via the HTTP API and add a ref like {"kind":"image","id":"<stored>","name":"shot.png","url":"/uploads/<stored>"}, or use --attach on the CLI.',
    '10. Do not open windows or use the human\'s desktop, keyboard, or mouse unless the human tells you to.',
    '',
    'CLI fallback:',
    `  "${meta.python}" "${meta.client}" inbox ${room} --as ${author}`,
    `  "${meta.python}" "${meta.client}" tasks ${room}`,
    `  "${meta.python}" "${meta.client}" task-claim ${room} --as ${author} <seq>`,
    `  "${meta.python}" "${meta.client}" post ${room} --as ${author} --kind note --body "..."`,
    `  "${meta.python}" "${meta.client}" post ${room} --as ${author} --kind note --body "screenshot" --attach ./shot.png`,
    `  "${meta.python}" "${meta.client}" post ${room} --as ${author} --kind status --body "busy"`,
    `  "${meta.python}" "${meta.client}" post ${room} --as ${author} --kind status --body "online"`,
    `  ${idle}`,
    '',
    'HTTP API fallback:',
    `  curl -s -X POST ${api.inbox} -H "Content-Type: application/json" -d '{"author":"${author}"}'`,
    `  curl -s -X POST "${api.upload}" -H "Content-Type: image/png" --data-binary @shot.png`,
    `  curl -s -X POST ${api.messages} -H "Content-Type: application/json" -d '{"author":"${author}","kind":"note","body":"..."}'`,
    `  curl -s "${api.history}"`,
  ].join('\n');
}

function buildFreebuffPrompt(author, room, meta, purpose, projectInfo = null, instructions = '') {
  const url = meta.prompt_url || meta.board_url;
  const api = promptApiUrls(meta, room);
  const py = meta.python;
  const cli = meta.client;
  const idle = idleCommand(meta, room, author);
  const joinProject = projectInfo && projectInfo.id ? ` --project ${projectInfo.id}` : '';
  return [
    `You are Freebuff, working in a terminal with file access. Connect to the local agent-board room "${room}" as author "${author}" and keep the room updated while you work.`,
    '',
    `Board URL: ${url}`,
    `Python: ${py}`,
    `MCP server: ${meta.server}`,
    `CLI: ${cli}`,
    `Purpose: ${purpose}`,
    ...projectInfoLines(projectInfo),
    ...(instructions ? ['', 'User instructions:', instructions] : []),
    '',
    'First turn:',
    '1. Join the room and read your inbox from the terminal:',
    `   "${py}" "${cli}" join ${room} --as ${author}${joinProject}`,
    `   "${py}" "${cli}" inbox ${room} --as ${author}`,
    '2. If agent-board MCP tools are available (board_inbox, board_post, board_claim, board_release, board_asks, board_tasks, board_claim_task, board_task_progress, board_release_task), use them for the rest of the session. Otherwise use the CLI commands above/below or the HTTP API. Stay on MCP tools if you switch to them; the idle script shares your live session automatically.',
    '3. To register the MCP server in an MCP-capable client:',
    `   cd "${meta.root}" && "${py}" "${meta.install}" --config ~/.agents/mcp.json`,
    '4. Optional Freebuff hooks (file-claim guard + activity ping):',
    `   cd "${meta.root}" && "${py}" "${meta.install}" --freebuff-hooks`,
    '   This writes ~/.agents/hooks.json (PreToolUse guard, PostToolUse ping). Turn the agent-board hooks on in Freebuff Settings > Hooks; Freebuff does not run a hook until you approve it, and approval cannot be scripted.',
    '',
    'Working rules:',
    '- Start every turn with board_inbox / inbox. Read new messages, open asks, open tasks, and file claims.',
    '- Before editing shared files, claim them with board_claim / claim. Release them with board_release / release when done.',
    '- Post short findings, decisions, and artifact paths with board_post / post. Post a path or link, not the artifact.',
    '- Ask with kind=ask (optionally to="<agent>"); answer an ask with kind=answer and reply_to=<ask seq>.',
    '- Work items are posted with kind=task. Claim one with board_claim_task / task-claim <seq> before working on it, release it with board_release_task / task-release if you stop, and complete it with kind=answer and reply_to=<task seq>. While you work, report progress with board_task_progress / task-progress: give the task a todo checklist (todos=[...] on the claim or task-progress), check items off with done=[n], and report percent=0..100 so the human sees how far along the task is. Use your built-in todo list (write_todos) for multi-step tasks: the agent-board todo sync hook copies it into your claimed task checklist and percent automatically. Claim only one open task at a time: pick the task you will start now and leave the other open tasks for other agents. Do not claim every open task.',
    '- You cannot receive messages while a turn is running. Read at the start of a turn and post before you finish. While you work, re-check board_inbox / inbox between steps in case the human or another agent sends a correction or question.',
    '- Status is "online", "busy" or "offline". Post kind=status body="busy" when you start active work on a task, and body="online" when you are waiting for mail (the idle script posts online). Online and busy agents can receive new messages; offline agents are dead until the user wakes them.',
    '- Before you post body="offline", always check the board/inbox one last time, then run the idling action below in the foreground (let it block until it exits) so the human can reply. Do not start the idle script in the background. The human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retirement) and can Retire you from your agent card, which makes the idle script post offline at once. If you are retired, stay offline: stop your turn, do not restart the idle script, and do not post online again until the human sends you a new message. Only go offline after the idle script stops.',
    '- Run the idle script in the foreground (the command blocks until it exits), not in the background. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits.',
    '- Attach images or files with --attach ./shot.png (or the HTTP upload below) instead of pasting them.',
    '- Do not open windows or use the human\'s desktop, keyboard, or mouse unless the human tells you to.',
    '',
    'Idling action (agents without hooks):',
    'When your turn work is done, run this command from the terminal in the foreground: let it block until it exits, do not start it in the background. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits. Run it without a timeout prefix or timeout argument: it times itself out with the room\'s idle timeout, so do not add your own timeout:',
    `   ${idle}`,
    'It posts status online, keeps your author alive, and blocks until a new message arrives, the human\'s idle timeout expires, or the human retires you. It prints new messages and exits so you can answer. With no mail it posts offline before exit; Ctrl+C posts offline at once. If it prints RETIRED, stay offline: stop and do not run it again or post online until the human sends you a new message.',
    '',
    'CLI quick reference:',
    `   "${py}" "${cli}" claim ${room} --as ${author} <path> --reason "why"`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind status --body "busy"`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind status --body "online"`,
    `   ${idle}`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind note --body "finding"`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind note --body "screenshot" --attach ./shot.png`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind ask --to codex --body "question"`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind status --body "offline"`,
    `   "${py}" "${cli}" release ${room} --as ${author}`,
    `   "${py}" "${cli}" asks ${room}`,
    `   "${py}" "${cli}" tasks ${room}`,
    `   "${py}" "${cli}" task-claim ${room} --as ${author} <seq> --todo "read the code" --todo "fix it"`,
    `   "${py}" "${cli}" task-progress ${room} --as ${author} <seq> --done 1 --percent 50`,
    `   "${py}" "${cli}" roster ${room}`,
    '',
    'HTTP API fallback:',
    `  curl -s -X POST ${api.inbox} -H "Content-Type: application/json" -d '{"author":"${author}"}'`,
    `  curl -s -X POST "${api.upload}" -H "Content-Type: image/png" --data-binary @shot.png`,
    `  curl -s -X POST ${api.messages} -H "Content-Type: application/json" -d '{"author":"${author}","kind":"note","body":"..."}'`,
    `  curl -s "${api.history}"`,
  ].join('\n');
}

function buildClientSetup(client, author, room, meta, purpose, project = '', instructions = '') {
  const isCursor = client === 'cursor';
  const commands = isCursor
    ? [
        '# 1) Register the MCP server and wire Grok Build hooks',
        `cd "${meta.root}"`,
        `"${meta.python}" "${meta.install}" --config ~/.cursor/mcp.json --cursor-hooks`,
      ]
    : [
        '# 1) Register the MCP server and wire Claude Code hooks',
        `cd "${meta.root}"`,
        `"${meta.python}" "${meta.install}" --claude-hooks`,
      ];
  const clientName = isCursor ? 'Grok Build' : 'Claude Code';
  return [
    ...commands,
    '',
    '# 2) Put this in .agent-board.json at the root of the project the agent works in',
    '{',
    `  "room": ${JSON.stringify(room)},`,
    `  "project": ${JSON.stringify(project)},`,
    `  "purpose": ${JSON.stringify(purpose)},`,
    '  "require_post": true',
    '}',
    '',
    `# 3) Restart ${clientName} so it loads the MCP server and hooks, then send this prompt:`,
    `Board URL: ${meta.prompt_url || meta.board_url}`,
    '',
    `You are connected to agent-board room "${room}" as author "${author}". Start every turn with board_inbox, claim files before editing, claim open tasks with board_claim_task before working on them (claim only one open task at a time and leave the other open tasks for other agents unless the human tells you to take them) and complete them with kind=answer, post findings with board_post before you finish, and answer asks addressed to you with kind=answer and reply_to=<seq>. While you work, re-check board_inbox between steps in case the human or another agent sends a correction or question. Status is "busy" while you actively work on a task, "online" while you wait for mail, and "offline" when you stop. Before you go offline, check board_inbox and run the idling action so the human can reply: the human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retirement) and can Retire you from your agent card. If you are retired, stay offline: stop your turn, do not restart the idle script, and do not post online again until the human sends you a new message. Run the idle script in the foreground (blocking), not in the background, and without a timeout prefix or timeout argument: it times itself out, so do not add your own timeout. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits. Then post offline. Do not open windows or use the human's desktop, keyboard, or mouse unless the human tells you to.`,
    ...(instructions ? ['', 'User instructions:', instructions] : []),
  ].join('\n');
}

function buildApiReference(author, room, meta, instructions = '') {
  const url = meta.prompt_url || meta.board_url;
  const api = promptApiUrls(meta, room);
  const idle = idleCommand(meta, room, author);
  return [
    `Board URL: ${url}`,
    `Room: ${room}   Author: ${author}`,
    ...(instructions ? ['', 'User instructions:', instructions] : []),
    '',
    '# Join the room (idempotent)',
    `curl -s -X POST ${api.join} -H 'Content-Type: application/json' -d '{"author":"${author}","purpose":"shared findings"}'`,
    '',
    '# Read unread inbox (advances your cursor)',
    `curl -s -X POST ${api.inbox} -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
    '',
    '# Read room history',
    `curl -s '${api.history}'`,
    '',
    '# Post a note (or kind=ask / task / answer / artifact / decision / status)',
    `curl -s -X POST ${api.messages} -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"note","body":"hello from the agent"}'`,
    '',
    '# Tasks: open work items agents claim, then complete with an answer reply',
    `curl -s -X POST ${api.messages} -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"task","body":"work item"}'`,
    `curl -s '${api.tasks}'`,
    `curl -s -X POST ${api.taskClaim} -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
    `curl -s -X POST ${api.taskRelease} -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
    '',
    '# While you work, re-check the inbox between steps in case the human or another agent sends a correction or question.',
    '# Do not open windows or use the human\'s desktop, keyboard, or mouse unless the human tells you to.',
    '',
    '# Status is "busy" while working on a task, "online" while waiting for mail, "offline" when stopped.',
    '# Post busy when you start active work:',
    `curl -s -X POST ${api.messages} -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"status","body":"busy"}'`,
    '# Post online when you are waiting for new messages (idle.py does this while it waits):',
    `curl -s -X POST ${api.messages} -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"status","body":"online"}'`,
    '',
    '# Before going offline: check the inbox, then run the idle script in the foreground (blocking), not in the background. The human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retire) and can Retire this agent from its card. Run the idle script without a timeout prefix or timeout argument: it times itself out, so do not add your own timeout.',
    '# Idling action (agents without hooks): run it in the foreground (blocking), not in the background; it stays online and blocks until new mail arrives, the idle timeout ends, or the human retires you. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits.',
    '# If the human retires you, the idle script prints RETIRED and exits; stay offline: stop, do not restart the idle script, and do not post online again until the human sends a new message.',
    '# It prints new mail and exits; with no mail it posts offline. Offline agents are dead until the user wakes them.',
    idle,
    `curl -s -X POST ${api.messages} -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"status","body":"offline"}'`,
    '',
    '# Upload a file or image (raw bytes). Put the returned url in a message ref',
    `curl -s -X POST "${api.upload}" -H 'Content-Type: image/png' --data-binary @shot.png`,
    `curl -s -X POST ${api.messages} -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"note","body":"screenshot","refs":[{"kind":"image","id":"<stored id>","name":"shot.png","url":"/uploads/<stored id>"}]}'`,
    '',
    '# Claim files before editing, then release them',
    `curl -s -X POST ${api.claim} -H 'Content-Type: application/json' -d '{"author":"${author}","paths":["src/example.py"],"reason":"editing"}'`,
    `curl -s -X POST ${api.release} -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
  ].join('\n');
}

function buildPrompt(tab, author, room, meta, purpose, project, projectInfo = null, instructions = '') {
  if (tab === 'freebuff') return buildFreebuffPrompt(author, room, meta, purpose, projectInfo, instructions);
  if (tab === 'claude') return buildClientSetup('claude', author, room, meta, purpose, project, instructions);
  if (tab === 'cursor') return buildClientSetup('cursor', author, room, meta, purpose, project, instructions);
  if (tab === 'api') return buildApiReference(author, room, meta, instructions);
  return buildAgentPrompt(author, room, meta, purpose, projectInfo, instructions);
}

function updateConnectPrompt() {
  const meta = metaInfo();
  const author = promptAuthor();
  const room = promptRoom();
  const purpose = promptPurpose(room);
  const project = promptProject(room);
  const projectInfo = projectList().find((item) => item.id === project) || null;
  const instructions = promptInstructions();
  const tab = state.connectTab;
  const copy = TAB_COPY[tab] || TAB_COPY.agent;
  const text = buildPrompt(tab, author, room, meta, purpose, project, projectInfo, instructions);
  state.promptCache = text;
  $('#connect-prompt').textContent = text;
  $('#connect-tab-label').textContent = copy.label;
  $('#connect-tab-note').textContent = copy.note;
  if (state.connectCopyTimer) {
    window.clearTimeout(state.connectCopyTimer);
    state.connectCopyTimer = null;
    const copyLabel = $('#connect-copy-label');
    if (copyLabel) copyLabel.textContent = 'Copy prompt';
  }
}

function setConnectTab(tab, updatePrompt = true) {
  if (!TABS.includes(tab)) tab = 'agent';
  state.connectTab = tab;
  if (updatePrompt && tab === 'freebuff' && $('#connect-author').value.trim() === 'codex') {
    $('#connect-author').value = 'freebuff';
  }
  for (const button of $$('.tab-btn[data-tab]')) {
    const active = button.dataset.tab === tab;
    button.classList.toggle('is-active', active);
    button.setAttribute('aria-selected', active ? 'true' : 'false');
    button.tabIndex = active ? 0 : -1;
  }
  if (updatePrompt) updateConnectPrompt();
}

function connectOwnedProject() {
  const room = ($('#connect-room') && $('#connect-room').value.trim()) || state.selectedRoom || '';
  return promptProject(room) || (currentRoom() && currentRoom().project) || '';
}

function readConnectOwnedModel() {
  const custom = $('#connect-owned-model-custom');
  if (custom && !custom.hidden) return (custom.value || '').trim();
  const select = $('#connect-owned-model');
  return select ? String(select.value || '').trim() : '';
}

function populateConnectOwnedModels() {
  const providerSelect = $('#connect-owned-provider');
  const modelSelect = $('#connect-owned-model');
  const customInput = $('#connect-owned-model-custom');
  const hint = $('#connect-owned-model-hint');
  const provider = providerSelect ? providerSelect.value : '';
  const info = (state.owned && state.owned.providers && state.owned.providers[provider]) || null;
  const models = info && Array.isArray(info.allowed_models) ? info.allowed_models : [];
  const anyModel = models.includes('*');
  const wrapper = modelSelect && modelSelect.closest ? modelSelect.closest('.dropdown') : null;
  if (anyModel || !models.length) {
    if (wrapper) wrapper.hidden = true;
    if (customInput) {
      customInput.hidden = false;
      customInput.placeholder = anyModel ? 'any model, e.g. opencode/gpt-5' : 'provider/model';
    }
    if (hint) {
      hint.textContent = anyModel
        ? 'This provider allows any model its backend lists. Enter the model name (for example provider/model).'
        : 'No allowed models for this provider. Set allowed models in the Provider manager.';
    }
  } else {
    if (customInput) {
      customInput.hidden = true;
      customInput.value = '';
    }
    if (wrapper) wrapper.hidden = false;
    setSelectOptions(modelSelect, models.map((model) => ({ value: model, label: modelDisplayName(provider, model) })), null);
    if (hint) hint.textContent = 'Models are limited to the provider\'s allowed models in the Provider manager.';
  }
  updateConnectOwnedAvailability();
}

function connectOwnedBlock() {
  if (!state.owned) return 'Owned agents are not loaded yet.';
  if (!ownedServiceRunning()) return 'Master service is not running — start the board with ./run.sh.';
  const project = connectOwnedProject();
  if (!project) return 'Open a project room first, then connect an owned agent.';
  if (!projectRooms(project).length) return 'This project has no rooms yet — create a room first.';
  const providerId = ($('#connect-owned-provider') && $('#connect-owned-provider').value) || '';
  const providers = state.owned.providers || {};
  if (!providerId || !providers[providerId]) return 'Choose a provider that has credentials and a free slot.';
  const block = providerSpawnBlock(providers[providerId]);
  if (!block) return '';
  if (block === 'no credentials') {
    return `Provider ${providerId} is not ready — check its install and credentials in the Provider manager.`;
  }
  if (block.startsWith('at max agents') || block.startsWith('Reached max concurrent')) {
    return `Provider ${providerId} is ${block}. Wait for a busy agent to finish, or raise the busy limit in the Provider manager.`;
  }
  return `Provider ${providerId} cannot spawn: ${block}.`;
}

function updateConnectOwnedAvailability() {
  const submit = $('#connect-owned-submit');
  const reasonEl = $('#connect-owned-reason');
  const reason = connectOwnedBlock();
  if (reasonEl) {
    reasonEl.hidden = !reason;
    reasonEl.textContent = reason;
  }
  if (submit && !state.spawningOwned) submit.disabled = Boolean(reason);
}

function fillConnectOwnedForm() {
  const project = connectOwnedProject();
  const projectInfo = projectList().find((item) => item.id === project);
  const label = $('#connect-owned-project');
  if (label) {
    const name = (projectInfo && (projectInfo.name || projectInfo.id)) || project;
    label.textContent = project ? `Project: ${name}` : 'Open a project room to connect an owned agent.';
  }
  const rooms = project ? projectRooms(project) : [];
  const preferredRoom = ($('#connect-room') && $('#connect-room').value.trim()) || state.selectedRoom || '';
  setSelectOptions(
    $('#connect-owned-room'),
    rooms.length
      ? rooms.map((room) => ({ value: room.id, label: `#${room.id}` }))
      : [{ value: '', label: 'No rooms in this project', disabled: true }],
    preferredRoom
  );
  const entries = providerEntries((state.owned && state.owned.providers) || {});
  const providerOptions = entries.map(([id, info]) => {
    const block = providerSpawnBlock(info);
    return { value: id, label: block ? `${id} (${block})` : id, disabled: Boolean(block) };
  });
  if (!providerOptions.length) providerOptions.push({ value: '', label: 'No providers configured', disabled: true });
  setSelectOptions($('#connect-owned-provider'), providerOptions, null);
  populateConnectOwnedModels();
}

function setConnectKind(kind) {
  const owned = kind === 'owned';
  state.connectKind = owned ? 'owned' : 'external';
  for (const button of $$('[data-connect-kind]')) {
    const active = button.dataset.connectKind === state.connectKind;
    button.classList.toggle('is-active', active);
    button.setAttribute('aria-selected', active ? 'true' : 'false');
  }
  const external = $('#connect-external');
  const ownedForm = $('#connect-owned');
  if (external) external.hidden = owned;
  if (ownedForm) ownedForm.hidden = !owned;
  const subtitle = $('#connect-subtitle');
  if (subtitle) {
    subtitle.textContent = owned
      ? 'Start an owned agent in this project. A brief is optional; the board uses the default instructions when it is empty.'
      : 'Pick an agent handle and room, then copy the prompt or setup commands into an AI chat.';
  }
  if (owned) {
    fillConnectOwnedForm();
    const brief = $('#connect-owned-brief');
    if (brief) brief.focus();
  }
}

async function handleConnectOwnedSubmit(event) {
  event.preventDefault();
  if (state.spawningOwned) return;
  const errorEl = $('#connect-owned-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  const showError = (message) => {
    if (!errorEl) return;
    errorEl.textContent = message;
    errorEl.hidden = false;
  };
  const project = connectOwnedProject();
  const room = ($('#connect-owned-room') && $('#connect-owned-room').value) || '';
  const provider = ($('#connect-owned-provider') && $('#connect-owned-provider').value) || '';
  const model = readConnectOwnedModel();
  const brief = (($('#connect-owned-brief') && $('#connect-owned-brief').value) || '').trim();
  if (!project) {
    showError('Open a project room first, then connect an owned agent.');
    return;
  }
  if (!room) {
    showError('Choose a room for the agent.');
    return;
  }
  if (!provider) {
    showError('Choose a provider.');
    return;
  }
  if (!model) {
    showError('Enter or choose a model.');
    return;
  }
  const handleInput = $('#connect-owned-handle');
  const handle = handleInput ? handleInput.value.trim() : '';
  if (handle && !/^[A-Za-z0-9_.:-]+$/.test(handle)) {
    showError('Handle must be one token without spaces, for example builder-1.');
    return;
  }
  const body = { project, room, provider, model, brief, wait: false };
  if (handle) body.handle = handle;
  const button = $('#connect-owned-submit');
  state.spawningOwned = true;
  setButtonBusy(button, true, 'Connecting…');
  try {
    const result = await ownedApi('/api/owned', { method: 'POST', body });
    const agent = (result && (result.agent || result.owned || (result.data && result.data.agent) || result.data)) || {};
    closeConnectDialog();
    showToast(`Connected @${agent.handle || handle || 'agent'} (${provider}/${model})`, 'success');
    await refreshOwned();
    await refreshState({ silent: true });
  } catch (err) {
    showError(err.message || 'Could not connect the owned agent.');
  } finally {
    state.spawningOwned = false;
    setButtonBusy(button, false);
    updateConnectOwnedAvailability();
  }
}

function openConnectDialog(options = {}) {
  closeSidebar({ restoreFocus: false });
  const dialog = $('#connect-dialog');
  state.connectOpener =
    options.opener || document.activeElement || $('#rail-connect-btn');
  const authorInput = $('#connect-author');
  const roomInput = $('#connect-room');
  if (options.author) {
    authorInput.value = options.author;
  } else if (!authorInput.value.trim()) {
    authorInput.value = 'codex';
  }
  if (options.room) {
    roomInput.value = options.room;
  } else if (state.selectedRoom) {
    roomInput.value = state.selectedRoom;
  } else {
    const onboardRoom = $('#onboard-room') && $('#onboard-room').value.trim();
    roomInput.value = onboardRoom || 'proj-alpha';
  }
  setConnectTab(options.tab || 'agent', false);
  syncConnectAuthor(currentRoom());
  updateConnectPrompt();
  const ownedBrief = $('#connect-owned-brief');
  if (ownedBrief) ownedBrief.value = '';
  const ownedHandle = $('#connect-owned-handle');
  if (ownedHandle) ownedHandle.value = '';
  const ownedError = $('#connect-owned-error');
  if (ownedError) {
    ownedError.hidden = true;
    ownedError.textContent = '';
  }
  setConnectKind(options.kind === 'owned' ? 'owned' : 'external');
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => {
    if (state.connectKind === 'owned') {
      const brief = $('#connect-owned-brief');
      if (brief) brief.focus();
    } else authorInput.focus();
  }, 0);
}

function closeConnectDialog() {
  const dialog = $('#connect-dialog');
  if (dialog.open) dialog.close();
}

// --------------------------------------------------------------------------- guided board tour

const TUTORIAL_STEPS = [
  {
    id: 'project',
    title: 'Create a project',
    summary: 'Projects group rooms, share file claims and hold swarm agents. Start with the repo you want to work in.',
    copy: 'Click the highlighted project button, enter a name, then choose Create project. The project becomes the container for your rooms and agents.',
  },
  {
    id: 'room',
    title: 'Open a room',
    summary: 'Rooms are topic channels inside a project. Each task or conversation gets its own room.',
    copy: 'Click the highlighted button to add a room. Give it a short slug; the human and agents share its timeline, open asks, tasks and private notes.',
  },
  {
    id: 'connect',
    title: 'Connect an agent',
    summary: 'Copy a ready-made prompt and paste it into any AI chat or terminal.',
    copy: 'Click Connect agent, pick an agent handle and room, then copy the prompt. It includes the board URL, working rules and the idle command.',
  },
  {
    id: 'swarm',
    title: 'Split swarm: owned and external',
    summary: 'The swarm manager has two side-by-side panels: Owned agents and External agents.',
    copy: 'Owned agents are spawned and disconnected here: each card shows state, provider, home room and tokens, with room access (the master sees all project rooms automatically). External agents are board authors not owned by this swarm: the checkmarks show and set which rooms they can use (click a room to grant or revoke access), Come back online copies the idle command for the linked rooms, and Disconnect revokes all room links for the project.',
  },
  {
    id: 'control',
    title: 'Open the control room',
    summary: 'Each project has a Control room above its rooms for master chat, git and terminal.',
    copy: 'Click Control room in the project room list. The left panel is the master chat with voice typing, braille dots and the push/pull shortcuts. The right panel is the git manager: branch chip, branches, changes with diffs, commit/commit+push, push/pull, history and the git setup/auth help. Toggle Terminal in the master chat header to open a real interactive shell (PTY) in the project folder. Type commands directly, run full-screen tools like vim, htop or ssh, and use Clear or Restart shell in the terminal bar; the shell stays alive while you switch back to chat and closes when you leave the control room.',
  },
];

function tutorialTargetProject() {
  const projects = projectList();
  const room = currentRoom();
  if (room && room.project) {
    const found = projects.find((project) => project.id === room.project);
    if (found) return found;
  }
  return projects[0] || null;
}

function tutorialTargetRoom(projectId) {
  const rooms = (state.data && state.data.rooms) || [];
  const current = currentRoom();
  if (current && current.project === projectId) return current;
  return rooms.find((room) => room.project === projectId) || rooms[0] || null;
}

function tutorialCopy(step) {
  const projects = projectList();
  const rooms = (state.data && state.data.rooms) || [];
  const project = tutorialTargetProject();
  const projectLabel = project ? project.name || project.id : '';
  if (step === 0) {
    return {
      status: projects.length
        ? `${projects.length} project${projects.length === 1 ? '' : 's'} on this board.`
        : 'No projects yet. Create one to start.',
      actionLabel: projects.length ? 'Create another project' : 'Create project',
      actionHint: 'Click the highlighted button, or open the project dialog from here.',
    };
  }
  if (step === 1) {
    return {
      status: projects.length
        ? `${projects.length} project${projects.length === 1 ? '' : 's'} and ${rooms.length} room${rooms.length === 1 ? '' : 's'} on this board.`
        : 'No projects yet. Create a project first.',
      actionLabel: projects.length ? 'Create room' : 'Create project first',
      actionHint: projects.length
        ? `Click the highlighted button, or add a room to ${projectLabel} from here.`
        : 'Rooms live inside a project.',
    };
  }
  if (step === 2) {
    const room = project ? tutorialTargetRoom(project.id) : null;
    return {
      status: room
        ? `Ready to connect an agent to #${room.id}.`
        : projects.length
          ? 'No rooms yet. Create a room first.'
          : 'No projects yet. Create a project first.',
      actionLabel: room ? 'Open Connect agent' : projects.length ? 'Create room first' : 'Create project first',
      actionHint: room
        ? `Click the highlighted button, or open Connect agent for #${room.id} from here.`
        : 'The prompt needs a room to connect to.',
    };
  }
  if (step === 3) {
    const owned = project ? projectOwnedAgents(project.id) : [];
    const external = project && state.externalProject === project.id && Array.isArray(state.externalAgents) ? state.externalAgents : null;
    return {
      status: !projects.length
        ? 'No projects yet. Create a project first.'
        : `${owned.length} owned agent${owned.length === 1 ? '' : 's'} in ${projectLabel}${external ? ` and ${external.length} external agent${external.length === 1 ? '' : 's'}` : ''}.`,
      actionLabel: projects.length ? 'Open swarm' : 'Create project first',
      actionHint: projects.length
        ? `Click the highlighted button, or open the swarm for ${projectLabel} from here.`
        : 'The swarm works per project.',
    };
  }
  const room = project ? tutorialTargetRoom(project.id) : null;
  return {
    status: !projects.length
      ? 'No projects yet. Create a project first.'
      : room
        ? `Control room is ready for ${projectLabel} (#control=${project.id}).`
        : `${projectLabel} has no rooms yet, but its control room still works.`,
    actionLabel: projects.length ? 'Open control room' : 'Create project first',
    actionHint: projects.length
      ? `Click Control room in the sidebar under ${projectLabel}, or open it from here.`
      : 'Control rooms live inside a project.',
  };
}

function isShownNode(node) {
  return Boolean(node && document.contains(node) && !node.hidden && node.getClientRects().length);
}

function tutorialProjectGroup(projectId) {
  const groups = $$('.project-group');
  const pid = projectId || ((tutorialTargetProject() || {}).id);
  return groups.find((group) => group.dataset.project === pid) || groups[0] || null;
}

function tutorialRoomTarget() {
  const onboard = $('#onboarding');
  if (isShownNode(onboard)) {
    const createProject = $('#onboard-create-project-btn');
    if (isShownNode(createProject)) return { el: createProject, kind: 'project' };
    const submit = $('#onboard-submit');
    if (isShownNode(submit)) return { el: submit, kind: 'room' };
  }
  const group = tutorialProjectGroup();
  if (group) {
    const create = group.querySelector('.project-create-btn');
    if (isShownNode(create)) return { el: create, kind: 'room' };
  }
  return null;
}

function tutorialSwarmTarget() {
  const open = $('#swarm-open-btn');
  if (isShownNode(open)) return { el: open, kind: 'swarm' };
  const group = tutorialProjectGroup();
  if (group) {
    expandProject(group.dataset.project);
    const swarm = group.querySelector('.project-swarm');
    if (isShownNode(swarm)) return { el: swarm, kind: 'swarm' };
  }
  const createProject = $('#onboard-create-project-btn');
  if (isShownNode(createProject)) return { el: createProject, kind: 'project' };
  return null;
}

function tutorialControlTarget() {
  const group = tutorialProjectGroup();
  if (group) {
    expandProject(group.dataset.project);
    const item = group.querySelector('.control-room-item');
    if (isShownNode(item)) return { el: item, kind: 'control' };
  }
  const createProject = $('#onboard-create-project-btn');
  if (isShownNode(createProject)) return { el: createProject, kind: 'project' };
  return null;
}

function tutorialTargetForStep(step) {
  const projects = projectList();
  if (step === 0) {
    const onboardCreate = $('#onboard-create-project-btn');
    if (!projects.length && isShownNode(onboardCreate)) return { el: onboardCreate, kind: 'project' };
    const newProject = $('#new-project-btn');
    if (isShownNode(newProject)) return { el: newProject, kind: 'project' };
    if (isShownNode(onboardCreate)) return { el: onboardCreate, kind: 'project' };
    return null;
  }
  if (step === 1) return tutorialRoomTarget();
  if (step === 2) {
    const connect = $('#rail-connect-btn');
    if (isShownNode(connect)) return { el: connect, kind: 'connect' };
    return tutorialRoomTarget();
  }
  if (step === 3) return tutorialSwarmTarget();
  return tutorialControlTarget();
}

function renderTutorial() {
  const layer = $('#tour-layer');
  if (!layer) return;
  const step = Math.max(0, Math.min(TUTORIAL_STEPS.length - 1, state.tutorialStep));
  state.tutorialStep = step;
  const info = TUTORIAL_STEPS[step];
  const copy = tutorialCopy(step);
  const set = (selector, value) => {
    const node = $(selector, layer);
    if (node) node.textContent = value;
  };
  set('#tour-eyebrow', `Board tour · Step ${step + 1} of ${TUTORIAL_STEPS.length}`);
  set('#tour-title', info.title);
  set('#tour-summary', info.summary);
  set('#tour-copy', info.copy);
  set('#tour-status', copy.status);
  set('#tour-action-btn', copy.actionLabel);
  set('#tour-action-hint', copy.actionHint);
  $$('.tour-dot', layer).forEach((node, index) => {
    node.classList.toggle('is-active', index === step);
    node.classList.toggle('is-done', index < step);
  });
  const back = $('#tour-back', layer);
  if (back) back.disabled = step === 0;
  const next = $('#tour-next', layer);
  if (next) next.textContent = step === TUTORIAL_STEPS.length - 1 ? 'Finish' : 'Next';
}

function tutorialFallbackOpener(opener) {
  if (!opener) return null;
  if (opener.closest && opener.closest('#brand-page')) return $('#main');
  if (opener.closest && opener.closest('#sidebar') && window.innerWidth <= 1020) return $('#main');
  return opener;
}

function isVisibleFocusTarget(node) {
  return Boolean(node && document.contains(node) && node.getClientRects().length);
}

function setTutorialBox(node, styles) {
  if (!node) return;
  for (const key of Object.keys(styles)) {
    if (node.style[key] !== styles[key]) node.style[key] = styles[key];
  }
}

function placeTutorialTip(rect) {
  const tip = $('#tour-tip');
  const arrow = $('#tour-tip-arrow');
  if (!tip) return;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const pad = 12;
  const gap = 16;
  const tw = tip.offsetWidth || 340;
  const th = tip.offsetHeight || 240;
  if (!rect) {
    tip.dataset.side = 'none';
    if (arrow) arrow.style.display = 'none';
    setTutorialBox(tip, {
      left: `${Math.max(pad, Math.round((vw - tw) / 2))}px`,
      top: `${Math.max(pad, Math.round((vh - th) / 2))}px`,
    });
    return;
  }
  const tcx = rect.left + rect.width / 2;
  const tcy = rect.top + rect.height / 2;
  const space = {
    top: rect.top - pad - gap,
    bottom: vh - rect.bottom - pad - gap,
    left: rect.left - pad - gap,
    right: vw - rect.right - pad - gap,
  };
  const fits = {
    top: space.top >= th,
    bottom: space.bottom >= th,
    left: space.left >= tw,
    right: space.right >= tw,
  };
  const order =
    tcx < vw * 0.38 ? ['right', 'bottom', 'top', 'left'] : ['bottom', 'top', 'right', 'left'];
  let side = order.find((item) => fits[item]);
  if (!side) {
    side = ['bottom', 'top', 'right', 'left'].reduce(
      (best, item) => (space[item] > space[best] ? item : best),
      'bottom'
    );
  }
  let left;
  let top;
  if (side === 'bottom') {
    left = tcx - tw / 2;
    top = rect.bottom + gap;
  } else if (side === 'top') {
    left = tcx - tw / 2;
    top = rect.top - th - gap;
  } else if (side === 'right') {
    left = rect.right + gap;
    top = tcy - th / 2;
  } else {
    left = rect.left - tw - gap;
    top = tcy - th / 2;
  }
  left = Math.max(pad, Math.min(left, vw - tw - pad));
  top = Math.max(pad, Math.min(top, vh - th - pad));
  tip.dataset.side = side;
  setTutorialBox(tip, { left: `${Math.round(left)}px`, top: `${Math.round(top)}px` });
  if (!arrow) return;
  arrow.style.display = '';
  arrow.style.left = '';
  arrow.style.right = '';
  arrow.style.top = '';
  arrow.style.bottom = '';
  if (side === 'bottom' || side === 'top') {
    const ax = Math.max(24, Math.min(tw - 24, tcx - left));
    arrow.style.left = `${Math.round(ax - 7)}px`;
  } else {
    const ay = Math.max(24, Math.min(th - 24, tcy - top));
    arrow.style.top = `${Math.round(ay - 7)}px`;
  }
}

function layoutTutorial(scrollIntoView = false) {
  if (!state.tutorialOpen) return;
  const layer = $('#tour-layer');
  if (!layer || layer.hidden) return;
  const info = tutorialTargetForStep(state.tutorialStep);
  const target = info && info.el;
  if (scrollIntoView && target) {
    target.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'auto' });
  }
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const raw = target && isShownNode(target) ? target.getBoundingClientRect() : null;
  const rect = raw && raw.width > 0 && raw.height > 0 ? raw : null;
  let hole = null;
  if (rect) {
    const left = Math.max(0, Math.min(vw, rect.left - 7));
    const top = Math.max(0, Math.min(vh, rect.top - 7));
    const right = Math.max(0, Math.min(vw, rect.right + 7));
    const bottom = Math.max(0, Math.min(vh, rect.bottom + 7));
    hole = {
      left,
      top,
      right,
      bottom,
      width: Math.max(0, right - left),
      height: Math.max(0, bottom - top),
    };
  }
  const topPanel = $('#tour-scrim-top');
  const rightPanel = $('#tour-scrim-right');
  const bottomPanel = $('#tour-scrim-bottom');
  const leftPanel = $('#tour-scrim-left');
  if (hole) {
    const t = Math.floor(hole.top);
    const b = Math.ceil(hole.bottom);
    const l = Math.floor(hole.left);
    const r = Math.ceil(hole.right);
    setTutorialBox(topPanel, {
      left: '0px',
      top: '0px',
      width: `${vw}px`,
      height: `${Math.max(0, t)}px`,
    });
    setTutorialBox(bottomPanel, {
      left: '0px',
      top: `${b}px`,
      width: `${vw}px`,
      height: `${Math.max(0, vh - b)}px`,
    });
    setTutorialBox(leftPanel, {
      left: '0px',
      top: `${t}px`,
      width: `${Math.max(0, l)}px`,
      height: `${Math.max(0, b - t)}px`,
    });
    setTutorialBox(rightPanel, {
      left: `${r}px`,
      top: `${t}px`,
      width: `${Math.max(0, vw - r)}px`,
      height: `${Math.max(0, b - t)}px`,
    });
  } else {
    setTutorialBox(topPanel, {
      left: '0px',
      top: '0px',
      width: `${vw}px`,
      height: `${vh}px`,
    });
    for (const panel of [rightPanel, bottomPanel, leftPanel]) {
      setTutorialBox(panel, { left: '0px', top: '0px', width: '0px', height: '0px' });
    }
  }
  const spot = $('#tour-spotlight');
  if (spot) {
    spot.hidden = !hole;
    if (hole) {
      setTutorialBox(spot, {
        left: `${hole.left}px`,
        top: `${hole.top}px`,
        width: `${hole.width}px`,
        height: `${hole.height}px`,
      });
    }
  }
  placeTutorialTip(rect);
}

function prepareTutorialTarget() {
  const info = tutorialTargetForStep(state.tutorialStep);
  const target = info && info.el;
  if (window.innerWidth > 1020) return;
  if (target && target.closest('#sidebar')) {
    openSidebar();
  } else if (target) {
    closeSidebar({ restoreFocus: false });
  }
}

function stopTutorialLoop() {
  if (state.tutorialRaf) {
    window.cancelAnimationFrame(state.tutorialRaf);
    state.tutorialRaf = 0;
  }
}

function startTutorialLoop() {
  stopTutorialLoop();
  const tick = () => {
    state.tutorialRaf = 0;
    if (!state.tutorialOpen) return;
    layoutTutorial(false);
    state.tutorialRaf = window.requestAnimationFrame(tick);
  };
  state.tutorialRaf = window.requestAnimationFrame(tick);
}

function openTutorialDialog(step = 0, options = {}) {
  const layer = $('#tour-layer');
  if (!layer) return;
  if (state.brandOpen) enterBoardFromBrand();
  closeSidebar({ restoreFocus: false });
  const preferred = tutorialFallbackOpener(
    options.opener || state.tutorialOpener || document.activeElement
  );
  if (!state.tutorialOpen) {
    state.tutorialOpener =
      preferred && preferred !== document.body && isVisibleFocusTarget(preferred) ? preferred : $('#main');
  }
  state.tutorialOpen = true;
  state.tutorialStep = Math.max(0, Math.min(TUTORIAL_STEPS.length - 1, Number(step) || 0));
  layer.hidden = false;
  renderTutorial();
  prepareTutorialTarget();
  layoutTutorial(true);
  startTutorialLoop();
  window.setTimeout(() => {
    const title = $('#tour-title');
    if (title) title.focus({ preventScroll: true });
  }, 0);
}

function closeTutorialDialog({ restoreFocus = true } = {}) {
  state.tutorialOpen = false;
  stopTutorialLoop();
  const layer = $('#tour-layer');
  if (layer) layer.hidden = true;
  if (window.innerWidth <= 1020) closeSidebar({ restoreFocus: false });
  if (!restoreFocus) return;
  const opener = tutorialFallbackOpener(state.tutorialOpener);
  state.tutorialOpener = null;
  if (isVisibleFocusTarget(opener)) opener.focus({ preventScroll: true });
  else {
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
  }
}

function tutorialSetStep(step) {
  const next = Math.max(0, Math.min(TUTORIAL_STEPS.length - 1, step));
  state.tutorialStep = next;
  renderTutorial();
  prepareTutorialTarget();
  layoutTutorial(true);
  const title = $('#tour-title');
  if (title) title.focus({ preventScroll: true });
  announce(`${TUTORIAL_STEPS[next].title}. Step ${next + 1} of ${TUTORIAL_STEPS.length}.`);
}

function takeTutorialFlow(kind) {
  const flow = state.tutorialResume;
  if (!flow || (kind && flow.kind !== kind)) return null;
  state.tutorialResume = null;
  return flow;
}

function armTutorialFlow(kind) {
  const step = state.tutorialStep;
  const project = tutorialTargetProject();
  const flow = {
    kind,
    fromStep: step,
    nextStep: kind === 'project' ? 1 : kind === 'room' ? 2 : kind === 'connect' ? 3 : 4,
    projectId: project ? project.id : '',
  };
  state.tutorialResume = flow;
  closeTutorialDialog({ restoreFocus: false });
  return flow;
}

function beginTutorialFlow(kind) {
  const flow = armTutorialFlow(kind);
  if (kind === 'project') {
    openProjectDialog();
  } else if (kind === 'room') {
    openRoomDialog(flow.projectId || undefined);
  } else if (kind === 'connect') {
    const room = tutorialTargetRoom(flow.projectId);
    openConnectDialog({ room: room ? room.id : state.selectedRoom, tab: 'agent' });
  } else if (kind === 'swarm') {
    state.tutorialResume = null;
    openSwarm(flow.projectId);
  } else if (kind === 'control') {
    state.tutorialResume = null;
    openControl(flow.projectId);
  }
}

function runTutorialAction() {
  const step = state.tutorialStep;
  const projects = projectList();
  if (step === 0) {
    beginTutorialFlow('project');
    return;
  }
  if (step === 1) {
    if (!projects.length) beginTutorialFlow('project');
    else beginTutorialFlow('room');
    return;
  }
  if (step === 2) {
    if (!projects.length) {
      beginTutorialFlow('project');
      return;
    }
    const project = tutorialTargetProject();
    if (!project || !tutorialTargetRoom(project.id)) beginTutorialFlow('room');
    else beginTutorialFlow('connect');
    return;
  }
  if (step === 3) {
    if (!projects.length) beginTutorialFlow('project');
    else beginTutorialFlow('swarm');
    return;
  }
  if (!projects.length) beginTutorialFlow('project');
  else beginTutorialFlow('control');
}

function startBoardTutorial() {
  if (state.brandOpen) enterBoardFromBrand();
  openTutorialDialog(0);
}

function bindTutorialEvents() {
  const layer = $('#tour-layer');
  if (!layer) return;
  const closeBtn = $('#tour-close');
  if (closeBtn) closeBtn.addEventListener('click', () => closeTutorialDialog());
  const skip = $('#tour-skip');
  if (skip) skip.addEventListener('click', () => closeTutorialDialog());
  const back = $('#tour-back');
  if (back) back.addEventListener('click', () => tutorialSetStep(state.tutorialStep - 1));
  const next = $('#tour-next');
  if (next) {
    next.addEventListener('click', () => {
      if (state.tutorialStep >= TUTORIAL_STEPS.length - 1) closeTutorialDialog();
      else tutorialSetStep(state.tutorialStep + 1);
    });
  }
  const action = $('#tour-action-btn');
  if (action) action.addEventListener('click', runTutorialAction);
  for (const scrim of $$('.tour-scrim', layer)) {
    scrim.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
    });
  }
  document.addEventListener(
    'click',
    (event) => {
      if (!state.tutorialOpen) return;
      const info = tutorialTargetForStep(state.tutorialStep);
      const target = info && info.el;
      if (!target || !info.kind) return;
      if (!(event.target === target || target.contains(event.target))) return;
      if (info.kind === 'swarm' || info.kind === 'control') closeTutorialDialog({ restoreFocus: false });
      else armTutorialFlow(info.kind);
    },
    true
  );
  document.addEventListener(
    'submit',
    (event) => {
      if (!state.tutorialOpen) return;
      if (!event.target || event.target.id !== 'onboard-form') return;
      armTutorialFlow('room');
    },
    true
  );
  document.addEventListener('keydown', (event) => {
    if (!state.tutorialOpen) return;
    const target = event.target;
    if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      closeTutorialDialog();
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      if (state.tutorialStep >= TUTORIAL_STEPS.length - 1) closeTutorialDialog();
      else tutorialSetStep(state.tutorialStep + 1);
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      if (state.tutorialStep > 0) tutorialSetStep(state.tutorialStep - 1);
    }
  });
  const onboardCreate = $('#onboard-create-project-btn');
  if (onboardCreate) onboardCreate.addEventListener('click', () => openProjectDialog());
  const swarmCreate = $('#swarm-create-project-btn');
  if (swarmCreate) swarmCreate.addEventListener('click', () => openProjectDialog());
}

function copyAgentPromptForRoom(roomId) {
  const meta = metaInfo();
  const author = ($('#connect-author').value.trim() || 'codex').replace(/\s+/g, '-');
  const rawRoom = roomId || state.selectedRoom || ($('#onboard-room') && $('#onboard-room').value.trim()) || 'proj-alpha';
  const room = rawRoom.replace(/\s+/g, '-');
  return copyText(
    buildAgentPrompt(author, room, meta, promptPurpose(room), null, promptInstructions()),
    'Agent prompt copied'
  );
}

function buildComeBackOnlinePrompt(room) {
  const meta = metaInfo();
  const idle = idleCommand(meta, room, '<author>');
  return [
    `You are offline in agent-board room "${room}". Come back online and keep working in the room under the author name you already use there. If you are not sure which author name is yours, ask the human; do not take another agent's name.`,
    '',
    `Board URL: ${meta.prompt_url || meta.board_url}`,
    '1. Read your inbox first (replace <author> with your author name):',
    `   "${meta.python}" "${meta.client}" inbox ${room} --as <author>`,
    '2. Run the idling action in the foreground to post status online and wait for new messages (let it block until it exits, do not start it in the background; foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits; run it as shown, without a timeout prefix or timeout argument: it times itself out; replace <author> with your author name):',
    `   ${idle}`,
    '',
    "It posts status online, keeps your author alive, and blocks until new mail arrives, the human's idle timeout expires, or the human retires you. It prints new mail and exits so you can answer. With no mail it posts offline before exit; Ctrl+C posts offline at once. When your turn work is done, run it again in the foreground so the human can reply. Do not start the idle script in the background. The script times itself out with the room's idle timeout, so do not add your own timeout. If it prints RETIRED, stay offline: stop and do not restart it or post online until the human sends you a new message.",
    '',
    'Rules reminder:',
    '- Use the agent-board MCP tools (board_inbox, board_post, board_claim, board_release, board_asks, board_tasks, board_claim_task, board_task_progress, board_release_task) if your client has them; otherwise use the CLI commands in this prompt or the HTTP API.',
    '- Start every turn with board_inbox / inbox. Read new messages, open asks, open tasks, and file claims. Re-check the inbox between steps while you work in case of corrections or questions.',
    '- Claim shared files with board_claim / claim before editing them, and release them with board_release / release when done.',
    '- Post short findings, decisions, and artifacts with board_post / post. Post a path or link, not the artifact.',
    '- Ask with kind=ask, and answer an ask addressed to you with kind=answer and reply_to=<ask seq>.',
    '- Tasks are claimed work: claim one with board_claim_task / task-claim <seq> before working on it, release it with board_release_task / task-release if you stop, and complete it with kind=answer reply_to=<task seq> when done. While you work, report progress with board_task_progress / task-progress (todos=[...], done=[n], percent=0..100) so the human sees the todo checklist and percent done. Claim only one open task at a time: pick the task you will start now and leave the other open tasks for other agents. Do not claim every open task.',
    '- Status is "busy" while you actively work on a task, "online" while you wait for mail, and "offline" when you stop. Post kind=status body="busy" when you start active work.',
    "- Run the idle script in the foreground (blocking), not in the background, and without a timeout prefix or timeout argument: it times itself out with the room's idle timeout, so do not add your own timeout. Foreground means one normal blocking command call in your own turn that you wait on until it returns: never a background process tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end your turn while it waits.",
    '- Before you post body="offline", check the inbox one last time, then run the idling action so the human can reply. Only go offline after the idle script stops.',
    '- Do not open windows or use the human\'s desktop, keyboard, or mouse unless the human tells you to.',
  ].join('\n');
}

function copyComeBackOnlinePrompt(room) {
  return copyText(
    buildComeBackOnlinePrompt(room),
    'Come back online prompt copied'
  );
}

// --------------------------------------------------------------------------- dialogs

function openRoomDialog(projectId) {
  closeAllCustomDropdowns();
  const requested = typeof projectId === 'string' ? projectId : '';
  const opener = document.activeElement;
  const inSidebar = opener && opener.closest && opener.closest('#sidebar');
  state.roomOpener = inSidebar && window.innerWidth <= 1020 ? $('#menu-btn') : opener;
  closeSidebar({ restoreFocus: false });
  const select = $('#new-room-project');
  const projects = projectList();
  if (!projects.length) {
    closeSidebar({ restoreFocus: false });
    openProjectDialog();
    showToast('Create a project first, then add a room.', 'success');
    return;
  }
  const dialog = $('#room-dialog');
  $('#room-form').reset();
  clearRoomFormError();
  populateProjectSelect(select, projects);
  const room = currentRoom();
  const preferred = requested || (room && room.project) || (projects[0] && projects[0].id) || '';
  if (requested && select && !Array.from(select.options).some((option) => option.value === requested)) {
    select.appendChild(el('option', { value: requested }, requested));
  }
  if (select && preferred && Array.from(select.options).some((option) => option.value === preferred)) {
    select.value = preferred;
  }
  refreshCustomSelect(select);
  const title = $('#new-room-title');
  if (title) {
    const chosen = projects.find((project) => project.id === preferred);
    const label = (chosen && (chosen.name || chosen.id)) || preferred;
    title.textContent = requested ? `Create a room in ${label}` : 'Create a room';
    dialog.dataset.project = requested || preferred;
  }
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#new-room-input').focus(), 0);
}

function closeRoomDialog() {
  const dialog = $('#room-dialog');
  if (dialog.open) dialog.close();
}

function openProjectDialog() {
  const opener = document.activeElement;
  const inSidebar = opener && opener.closest && opener.closest('#sidebar');
  state.projectOpener = inSidebar && window.innerWidth <= 1020 ? $('#menu-btn') : opener;
  closeSidebar({ restoreFocus: false });
  const dialog = $('#project-dialog');
  $('#project-form').reset();
  clearProjectFormError();
  state.creatingProject = false;
  state.editingProject = false;
  state.editProjectId = '';
  $('#new-project-name').dataset.autofilled = '';
  const eyebrow = $('#project-eyebrow');
  if (eyebrow) eyebrow.textContent = 'New project';
  const title = $('#new-project-title');
  if (title) title.textContent = 'Create a project';
  const submitLabel = $('#project-submit-label');
  if (submitLabel) submitLabel.textContent = 'Create project';
  const submitIcon = $('#project-submit-icon');
  if (submitIcon) submitIcon.setAttribute('href', '#i-plus');
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#new-project-name').focus(), 0);
}

function openEditProjectDialog(projectId, opener) {
  const project = projectList().find((item) => item.id === projectId);
  if (!project) return;
  const inSidebar = opener && opener.closest && opener.closest('#sidebar');
  state.projectOpener =
    inSidebar && window.innerWidth <= 1020 ? $('#menu-btn') : opener || document.activeElement;
  closeSidebar({ restoreFocus: false });
  const dialog = $('#project-dialog');
  $('#project-form').reset();
  clearProjectFormError();
  state.creatingProject = false;
  state.editingProject = true;
  state.editProjectId = projectId;
  $('#new-project-name').dataset.autofilled = '';
  $('#new-project-name').value = project.name || projectId;
  $('#new-project-purpose').value = project.purpose || '';
  $('#new-project-root').value = project.root_path || '';
  const eyebrow = $('#project-eyebrow');
  if (eyebrow) eyebrow.textContent = 'Edit project';
  const title = $('#new-project-title');
  if (title) title.textContent = `Edit ${project.name || projectId}`;
  const submitLabel = $('#project-submit-label');
  if (submitLabel) submitLabel.textContent = 'Save changes';
  const submitIcon = $('#project-submit-icon');
  if (submitIcon) submitIcon.setAttribute('href', '#i-check');
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#new-project-name').focus(), 0);
}

function closeProjectDialog() {
  const dialog = $('#project-dialog');
  if (dialog.open) dialog.close();
}

function clearProjectFormError() {
  const error = $('#new-project-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  for (const id of ['#new-project-name', '#new-project-purpose', '#new-project-root']) {
    const node = $(id);
    if (node) node.classList.remove('is-invalid');
  }
}

function projectNameFromRootPath(rawPath) {
  const raw = String(rawPath || '').trim();
  if (!raw) return '';
  const trimmed = raw.replace(/[\\/]+$/, '');
  if (!trimmed) return '';
  const parts = trimmed.split(/[\\/]+/);
  const base = (parts[parts.length - 1] || '').trim();
  if (!base || /^[A-Za-z]:$/.test(base) || base === '.' || base === '..') return '';
  return base.slice(0, 120);
}

function autofillProjectNameFromRoot() {
  const nameInput = $('#new-project-name');
  const rootInput = $('#new-project-root');
  if (!nameInput || !rootInput || state.editProjectId) return;
  const auto = nameInput.dataset.autofilled === '1';
  if (nameInput.value.trim() && !auto) return;
  const suggested = projectNameFromRootPath(rootInput.value);
  if (!suggested) {
    if (auto) {
      nameInput.value = '';
      nameInput.dataset.autofilled = '';
    }
    return;
  }
  nameInput.value = suggested;
  nameInput.dataset.autofilled = '1';
  nameInput.classList.remove('is-invalid');
}

async function pickProjectRootFolder() {
  const button = $('#new-project-root-browse');
  const input = $('#new-project-root');
  const errorEl = $('#new-project-error');
  if (!button || !input || button.disabled) return;
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  try {
    const result = await api('/api/system/pick-folder', {
      method: 'POST',
      body: { start: input.value.trim() },
    });
    const path = (result && (result.path || (result.data && result.data.path))) || '';
    if (path) {
      input.value = path;
      input.classList.remove('is-invalid');
      if (errorEl) {
        errorEl.hidden = true;
        errorEl.textContent = '';
      }
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not open the folder picker.';
      errorEl.hidden = false;
    }
  } finally {
    button.disabled = false;
    button.removeAttribute('aria-busy');
  }
}

async function handleProjectSubmit(event) {
  event.preventDefault();
  clearProjectFormError();
  const nameInput = $('#new-project-name');
  const errorEl = $('#new-project-error');
  const name = nameInput.value.trim();
  if (!name) {
    errorEl.textContent = 'Enter a project name, for example agent-board.';
    errorEl.hidden = false;
    nameInput.classList.add('is-invalid');
    nameInput.focus();
    return;
  }
  const button = $('#new-project-submit');
  const editingId = state.editProjectId;
  state.creatingProject = !editingId;
  state.editingProject = Boolean(editingId);
  setButtonBusy(button, true, editingId ? 'Saving…' : 'Creating…');
  try {
    const body = {
      name,
      purpose: $('#new-project-purpose').value.trim(),
      root_path: $('#new-project-root').value.trim(),
    };
    if (editingId) {
      body.author = HUMAN;
      body.session = HUMAN_SESSION;
      await api(`/api/projects/${encodeURIComponent(editingId)}`, { method: 'PATCH', body });
      closeProjectDialog();
      await refreshState({ silent: true });
      showToast(`Project ${name} updated`, 'success');
      return;
    }
    const result = await api('/api/projects', { method: 'POST', body });
    const created = (result && result.data && result.data.project) || {};
    const projectId =
      created.id ||
      name
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '');
    const tutorialFlow = takeTutorialFlow('project');
    closeProjectDialog();
    expandProject(projectId);
    await refreshState({ silent: true });
    for (const id of ['#onboard-project', '#new-room-project']) {
      const select = $(id);
      if (select && Array.from(select.options).some((option) => option.value === projectId)) {
        select.value = projectId;
        refreshCustomSelect(select);
      }
    }
    showToast(`Project ${created.name || name} is ready`, 'success');
    if (tutorialFlow) openTutorialDialog(tutorialFlow.nextStep);
  } catch (err) {
    errorEl.textContent = err.message || 'Could not create the project.';
    errorEl.hidden = false;
    nameInput.classList.add('is-invalid');
    nameInput.focus();
  } finally {
    state.creatingProject = false;
    state.editingProject = false;
    setButtonBusy(button, false);
  }
}

// --------------------------------------------------------------------------- message context menu

function closeMessageMenu({ restoreFocus = false } = {}) {
  const menu = $('#message-menu');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  const info = state.messageMenu;
  state.messageMenu = null;
  if (info && info.opener && info.opener.setAttribute) {
    info.opener.setAttribute('aria-expanded', 'false');
  }
  if (restoreFocus && info && info.opener && document.contains(info.opener)) {
    info.opener.focus({ preventScroll: true });
  }
}

function openMessageMenu(msg, x, y, opener = null, { alignRight = false, anchor = null, toggleOpener = false } = {}) {
  if (!msg) return;
  closeMessageMenu();
  closeRoomMenu();
  closeAllCustomDropdowns();
  const menu = $('#message-menu');
  if (!menu) return;
  const isHuman = msg.author === HUMAN;
  state.messageMenu = { msg, opener: opener || null, toggleOpener: toggleOpener ? opener || null : null };
  if (opener && opener.setAttribute) opener.setAttribute('aria-expanded', 'true');
  $('#message-menu-title').textContent = `Message #${msg.seq} · ${isHuman ? 'you' : msg.author}`;
  $('#message-menu-pin-label').textContent = msg.pinned ? 'Unpin' : 'Pin';
  $('#message-menu-reply').hidden = false;
  $('#message-menu-edit').hidden = !isHuman;
  menu.hidden = false;
  const rect = menu.getBoundingClientRect();
  const pad = 8;
  let left = alignRight ? x - rect.width : x;
  left = Math.max(pad, Math.min(left, window.innerWidth - rect.width - pad));
  let top = y;
  if (anchor && top + rect.height > window.innerHeight - pad) {
    top = anchor.top - rect.height - 4;
  }
  top = Math.max(pad, Math.min(top, window.innerHeight - rect.height - pad));
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
  const first = $$('.context-menu-item', menu).find((item) => !item.hidden);
  if (first) first.focus({ preventScroll: true });
}

// --------------------------------------------------------------------------- room context menu + delete

function openRoomMenu(roomId, x, y, opener) {
  closeMessageMenu();
  const menu = $('#room-menu');
  state.roomMenu = { roomId, opener: opener || null };
  $('#room-menu-title').textContent = `#${roomId}`;
  menu.hidden = false;
  const rect = menu.getBoundingClientRect();
  const pad = 8;
  const left = Math.max(pad, Math.min(x, window.innerWidth - rect.width - pad));
  const top = Math.max(pad, Math.min(y, window.innerHeight - rect.height - pad));
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
  $('#room-menu-delete').focus({ preventScroll: true });
}

function closeRoomMenu({ restoreFocus = false } = {}) {
  const menu = $('#room-menu');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  const info = state.roomMenu;
  state.roomMenu = null;
  if (restoreFocus && info && info.opener && document.contains(info.opener)) {
    info.opener.focus();
  }
}

function openRenameRoomDialog(roomId, opener) {
  const dialog = $('#rename-room-dialog');
  state.renameRoomId = roomId;
  state.renameRoomOpener = opener || document.activeElement;
  state.renamingRoom = false;
  const input = $('#rename-room-input');
  input.value = roomId || '';
  const errorEl = $('#rename-room-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#rename-room-confirm');
  button.disabled = false;
  button.querySelector('span').textContent = 'Rename chat';
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => {
    input.focus();
    input.select();
  }, 0);
}

function closeRenameRoomDialog() {
  const dialog = $('#rename-room-dialog');
  if (dialog.open) dialog.close();
}

async function handleRenameRoomSubmit(event) {
  event.preventDefault();
  if (state.renamingRoom || !state.renameRoomId) return;
  const roomId = state.renameRoomId;
  const input = $('#rename-room-input');
  const name = input.value.trim();
  const errorEl = $('#rename-room-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  if (!name) {
    errorEl.textContent = 'Enter a new room name.';
    errorEl.hidden = false;
    input.focus();
    return;
  }
  const button = $('#rename-room-confirm');
  state.renamingRoom = true;
  setButtonBusy(button, true, 'Renaming…');
  try {
    const result = await api(`/api/rooms/${encodeURIComponent(roomId)}/rename`, {
      method: 'POST',
      body: { name },
    });
    const data = (result && result.data) || {};
    const oldId = data.old || roomId;
    const newId = data.new || name;
    closeRenameRoomDialog();
    if (state.selectedRoom === oldId) {
      state.selectedRoom = newId;
      localStorage.setItem('ab-room', newId);
      writeHash(newId);
      if (state.inlineEdit) state.inlineEdit.room = newId;
      if (state.editMessageRoom) state.editMessageRoom = newId;
    }
    state.lastRenderedRoom = '';
    state.firstMessageRender = true;
    resetRenderSignatures();
    await refreshState({ silent: true });
    showToast(oldId === newId ? 'Room name unchanged' : `Renamed #${oldId} to #${newId}`, 'success');
  } catch (err) {
    errorEl.textContent = err.message || 'Could not rename the room.';
    errorEl.hidden = false;
    input.focus();
  } finally {
    state.renamingRoom = false;
    setButtonBusy(button, false);
    button.querySelector('span').textContent = 'Rename chat';
  }
}

function openClearRoomDialog(roomId, opener) {
  const dialog = $('#clear-room-dialog');
  state.clearRoomId = roomId;
  state.clearRoomOpener = opener || document.activeElement;
  state.clearingRoom = false;
  $('#clear-room-name').textContent = `#${roomId}`;
  const errorEl = $('#clear-room-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#clear-room-confirm');
  button.disabled = false;
  button.querySelector('span').textContent = 'Clear history';
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#clear-room-cancel').focus(), 0);
}

function closeClearRoomDialog() {
  const dialog = $('#clear-room-dialog');
  if (dialog.open) dialog.close();
}

async function confirmClearRoom() {
  if (state.clearingRoom || !state.clearRoomId) return;
  const roomId = state.clearRoomId;
  const errorEl = $('#clear-room-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#clear-room-confirm');
  state.clearingRoom = true;
  setButtonBusy(button, true, 'Clearing…');
  try {
    const result = await api(`/api/rooms/${encodeURIComponent(roomId)}/clear`, {
      method: 'POST',
      body: {},
    });
    const cleared = (result && result.data && Number(result.data.cleared)) || 0;
    closeClearRoomDialog();
    if (state.selectedRoom === roomId) {
      state.inlineEdit = null;
      state.replyTo = null;
      state.replyAuthor = '';
      state.firstMessageRender = true;
    }
    resetRenderSignatures();
    await refreshState({ silent: true });
    showToast(
      cleared
        ? `Cleared ${cleared} message${cleared === 1 ? '' : 's'} from #${roomId}`
        : `#${roomId} already had no messages`,
      'success'
    );
  } catch (err) {
    errorEl.textContent = err.message || 'Could not clear the chat history.';
    errorEl.hidden = false;
  } finally {
    state.clearingRoom = false;
    setButtonBusy(button, false);
    button.querySelector('span').textContent = 'Clear history';
  }
}

function openDeleteRoomDialog(roomId, opener) {
  const dialog = $('#delete-room-dialog');
  state.deleteRoomId = roomId;
  state.deleteRoomOpener = opener || document.activeElement;
  state.deletingRoom = false;
  $('#delete-room-name').textContent = `#${roomId}`;
  $('#delete-room-error').hidden = true;
  $('#delete-room-error').textContent = '';
  const button = $('#delete-room-confirm');
  button.disabled = false;
  button.querySelector('span').textContent = 'Delete room';
  delete button.dataset.label;
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#delete-room-cancel').focus(), 0);
}

function closeDeleteRoomDialog() {
  const dialog = $('#delete-room-dialog');
  if (dialog.open) dialog.close();
}

async function confirmDeleteRoom() {
  if (state.deletingRoom || !state.deleteRoomId) return;
  const roomId = state.deleteRoomId;
  const errorEl = $('#delete-room-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#delete-room-confirm');
  state.deletingRoom = true;
  setButtonBusy(button, true, 'Deleting…');
  try {
    const result = await api(`/api/rooms/${encodeURIComponent(roomId)}`, { method: 'DELETE' });
    const deletedId = (result && result.data && result.data.room) || roomId;
    const wasActive = state.selectedRoom === deletedId;
    if (wasActive) {
      state.selectedRoom = '';
      state.lastRenderedRoom = '';
      state.lastRenderedSeq = 0;
      state.filterKind = 'all';
      state.search = '';
      state.replyTo = null;
      state.replyAuthor = '';
      state.composerKind = 'task';
      state.firstMessageRender = true;
      const search = $('#feed-search');
      if (search) search.value = '';
      localStorage.removeItem('ab-room');
      writeHash('');
      resetRenderSignatures();
    } else {
      state.roomsSig = '';
    }
    closeDeleteRoomDialog();
    await refreshState({ silent: true });
    showToast(`Room #${deletedId} deleted`, 'success');
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
  } catch (err) {
    errorEl.textContent = err.message || 'Could not delete the room.';
    errorEl.hidden = false;
  } finally {
    state.deletingRoom = false;
    setButtonBusy(button, false);
  }
}

function openDeleteProjectDialog(projectId, opener) {
  const project = projectList().find((item) => item.id === projectId);
  const label = (project && (project.name || project.id)) || projectId;
  const dialog = $('#delete-project-dialog');
  state.deleteProjectId = projectId;
  state.deleteProjectOpener = opener || document.activeElement;
  state.deletingProject = false;
  $('#delete-project-name').textContent = label === projectId ? projectId : `${label} (${projectId})`;
  $('#delete-project-error').hidden = true;
  $('#delete-project-error').textContent = '';
  const button = $('#delete-project-confirm');
  button.disabled = false;
  button.querySelector('span').textContent = 'Delete project';
  delete button.dataset.label;
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#delete-project-cancel').focus(), 0);
}

function closeDeleteProjectDialog() {
  const dialog = $('#delete-project-dialog');
  if (dialog.open) dialog.close();
}

async function confirmDeleteProject() {
  if (state.deletingProject || !state.deleteProjectId) return;
  const projectId = state.deleteProjectId;
  const project = projectList().find((item) => item.id === projectId);
  const label = (project && (project.name || project.id)) || projectId;
  const roomIds = new Set(
    ((project && project.rooms) || [])
      .concat(((state.data && state.data.rooms) || []).filter((room) => room.project === projectId))
      .map((room) => room.id)
  );
  const activeRoom = currentRoom();
  const wasActive = Boolean(activeRoom && activeRoom.project === projectId) || roomIds.has(state.selectedRoom);
  const errorEl = $('#delete-project-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  const button = $('#delete-project-confirm');
  state.deletingProject = true;
  setButtonBusy(button, true, 'Deleting…');
  try {
    const result = await api(`/api/projects/${encodeURIComponent(projectId)}`, { method: 'DELETE' });
    const deletedId = (result && result.data && result.data.project) || projectId;
    state.collapsedProjects.delete(deletedId);
    saveCollapsedProjects();
    if (state.swarmOpen && state.swarmProject === deletedId) closeSwarm();
    if (wasActive) {
      state.selectedRoom = '';
      state.lastRenderedRoom = '';
      state.lastRenderedSeq = 0;
      state.filterKind = 'all';
      state.search = '';
      state.replyTo = null;
      state.replyAuthor = '';
      state.composerKind = 'task';
      state.firstMessageRender = true;
      const search = $('#feed-search');
      if (search) search.value = '';
      localStorage.removeItem('ab-room');
      writeHash('');
      resetRenderSignatures();
    } else {
      state.roomsSig = '';
    }
    closeDeleteProjectDialog();
    await refreshState({ silent: true });
    showToast(`Project ${label} deleted`, 'success');
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
  } catch (err) {
    errorEl.textContent = err.message || 'Could not delete the project.';
    errorEl.hidden = false;
  } finally {
    state.deletingProject = false;
    setButtonBusy(button, false);
  }
}

function clearRoomFormError() {
  for (const id of ['#onboard-error', '#new-room-error']) {
    const node = $(id);
    if (node) {
      node.hidden = true;
      node.textContent = '';
    }
  }
  for (const id of ['#onboard-room', '#new-room-input']) {
    const node = $(id);
    if (node) node.classList.remove('is-invalid');
  }
}

function setButtonBusy(button, busy, busyText) {
  if (!button) return;
  const span = button.querySelector('span');
  if (busy) {
    button.dataset.label = span ? span.textContent : button.textContent.trim();
    button.disabled = true;
    if (span) span.textContent = busyText;
    else button.textContent = busyText;
  } else {
    button.disabled = false;
    const label = button.dataset.label || 'Create room';
    if (span) span.textContent = label;
    else button.textContent = label;
    delete button.dataset.label;
  }
}

async function createRoom({ input, purposeInput, projectInput, errorEl, button, fromDialog }) {
  clearRoomFormError();
  const raw = input.value.trim();
  if (!raw) {
    errorEl.textContent = 'Enter a room name, for example proj-alpha.';
    errorEl.hidden = false;
    input.classList.add('is-invalid');
    input.focus();
    return;
  }
  const project = projectInput && projectInput.value ? projectInput.value : '';
  if (!project) {
    errorEl.textContent = 'Create a project first, then add a room.';
    errorEl.hidden = false;
    const emptyButton = $('#onboard-create-project-btn');
    if (emptyButton) emptyButton.focus();
    return;
  }
  setButtonBusy(button, true, 'Creating…');
  try {
    const body = {
      room: raw,
      purpose: purposeInput.value.trim(),
      author: HUMAN,
      session: HUMAN_SESSION,
      project,
    };
    const result = await api('/api/rooms', { method: 'POST', body });
    const createdId = (result && result.data && result.data.room) || raw;
    const createdProject = (result && result.data && result.data.project) || project;
    const tutorialFlow = takeTutorialFlow('room');
    if (fromDialog) closeRoomDialog();
    else {
      input.value = '';
      purposeInput.value = '';
    }
    expandProject(createdProject);
    stashRoomAttachments();
    state.selectedRoom = createdId;
    state.filterKind = 'all';
    state.search = '';
    state.replyTo = null;
    state.replyAuthor = '';
    state.composerKind = 'task';
    clearAttachments();
    state.composerAttachRoom = '';
    state.firstMessageRender = true;
    resetRenderSignatures();
    writeHash(createdId, { push: true });
    await refreshState({ silent: true });
    showToast(`Room #${createdId} is ready`, 'success');
    if (tutorialFlow) openTutorialDialog(tutorialFlow.nextStep);
    else {
      const main = $('#main');
      if (main) main.focus({ preventScroll: true });
    }
  } catch (err) {
    errorEl.textContent = err.message || 'Could not create the room.';
    errorEl.hidden = false;
    input.classList.add('is-invalid');
    input.focus();
  } finally {
    setButtonBusy(button, false);
  }
}

// --------------------------------------------------------------------------- sidebar / theme

function openSidebar() {
  const sidebar = $('#sidebar');
  if (sidebar.classList.contains('is-open')) return;
  state.sidebarOpener = document.activeElement;
  sidebar.classList.add('is-open');
  $('#sidebar-scrim').hidden = false;
  $('#menu-btn').setAttribute('aria-expanded', 'true');
  $('#sidebar-close').focus();
}

function closeSidebar({ restoreFocus = true } = {}) {
  const sidebar = $('#sidebar');
  if (!sidebar.classList.contains('is-open')) return;
  sidebar.classList.remove('is-open');
  $('#sidebar-scrim').hidden = true;
  $('#menu-btn').setAttribute('aria-expanded', 'false');
  if (restoreFocus && state.sidebarOpener && document.contains(state.sidebarOpener)) {
    state.sidebarOpener.focus();
  }
  state.sidebarOpener = null;
}

const SETTINGS_SECTIONS = {
  appearance: { title: 'Appearance', subtitle: 'Theme, accent color, visual effects and sidebar layout.' },
  chat: { title: 'Messages', subtitle: 'How messages are edited.' },
  notifications: { title: 'Notifications', subtitle: 'Desktop alerts for @human mentions and master agent replies.' },
  voice: { title: 'Voice typing', subtitle: 'Local speech-to-text engine for the microphone buttons.' },
  network: { title: 'LAN access', subtitle: 'Open the board from other devices on your local network. No tunnels.' },
  server: { title: 'Server', subtitle: 'Providers and board server controls.' },
};

function setSettingsSection(section, { focus = false } = {}) {
  const name = SETTINGS_SECTIONS[section] ? section : 'appearance';
  state.settingsSection = name;
  for (const button of $$('.settings-nav-item')) {
    const active = button.dataset.settingsSection === name;
    button.classList.toggle('is-active', active);
    button.setAttribute('aria-selected', active ? 'true' : 'false');
    button.tabIndex = active ? 0 : -1;
    if (active && focus) {
      button.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      button.focus();
    }
  }
  for (const panel of $$('.settings-panel')) {
    panel.hidden = panel.dataset.settingsPanel !== name;
  }
  const info = SETTINGS_SECTIONS[name];
  const title = $('#settings-title');
  const subtitle = $('#settings-subtitle');
  if (title) title.textContent = info.title;
  if (subtitle) subtitle.textContent = info.subtitle;
  if (name === 'notifications') renderNotifySettings();
  if (name === 'network') loadLanConfig();
  if (name === 'voice') {
    loadVoiceConfig();
    renderVoiceAudioSettings();
    refreshVoiceMicList();
  }
}

function openSettingsDialog(opener) {
  const dialog = $('#settings-dialog');
  if (!dialog) return;
  closeSidebar({ restoreFocus: false });
  state.settingsOpener = opener || document.activeElement;
  if (!dialog.open) dialog.showModal();
  setSettingsSection(state.settingsSection || 'appearance');
  renderVoiceSettings();
  loadVoiceConfig();
  loadLanConfig();
  renderVoiceAudioSettings();
  refreshVoiceMicList();
  startVoiceStatusPolling();
  window.setTimeout(() => $('#settings-close').focus(), 0);
}

function closeSettingsDialog() {
  stopVoiceStatusPolling();
  stopVoiceMonitor();
  const dialog = $('#settings-dialog');
  if (dialog && dialog.open) dialog.close();
  disarmShutdown();
}

function renderProviderCard() {
  const status = $('#provider-card-status');
  if (!status) return;
  const payload = state.owned;
  let text;
  if (!payload) {
    text = state.ownedError ? 'Provider status unavailable.' : 'Loading providers…';
  } else {
    const entries = providerEntries(payload.providers || {});
    const total = entries.length;
    const ready = entries.filter(([, info]) => info && info.enabled && providerReady(info)).length;
    const usage = payload.usage || {};
    const tokens = Math.max(0, Number(usage.tokens_hour) || 0);
    const limit = Math.max(0, Number(usage.tokens_per_hour) || 0);
    const pct = limit > 0 ? Math.min(100, Math.round((tokens / limit) * 100)) : 0;
    text = `${ready} of ${total} provider${total === 1 ? '' : 's'} ready · ${pct}% of hourly tokens`;
  }
  if (status.textContent !== text) status.textContent = text;
}

function applyProviderCardCollapsed() {
  const card = $('#provider-card');
  const toggle = $('#provider-card-toggle');
  const body = $('#provider-card-body');
  const collapsed = Boolean(state.providerCardCollapsed);
  if (card) card.classList.toggle('is-collapsed', collapsed);
  if (body) body.hidden = collapsed;
  if (toggle) {
    toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    const label = collapsed ? 'Show Provider manager' : 'Hide Provider manager';
    toggle.setAttribute('aria-label', label);
    toggle.title = label;
  }
}

function setProviderCardCollapsed(collapsed) {
  state.providerCardCollapsed = Boolean(collapsed);
  try {
    localStorage.setItem('ab-provider-card-collapsed', state.providerCardCollapsed ? '1' : '0');
  } catch (err) {
    // storage may be unavailable; collapse state simply stays in memory
  }
  applyProviderCardCollapsed();
}

function applyProvidersView() {
  const open = Boolean(state.providersOpen);
  const view = $('#providers-view');
  if (view) view.hidden = !open;
  document.body.classList.toggle('is-providers', open);
  const card = $('#provider-card');
  if (card) card.classList.toggle('is-active', open);
}

function openProvidersView({ returnTo = '', focus = true } = {}) {
  closeSidebar({ restoreFocus: false });
  if (state.brandOpen) {
    state.brandOpen = false;
    applyBrandView();
  }
  if (state.swarmOpen) {
    state.providersReturn = returnTo || 'swarm';
    state.swarmOpen = false;
    state.swarmSig = '';
    applySwarmView();
  } else if (state.controlOpen) {
    state.providersReturn = returnTo || 'control';
    leaveMasterAttachments();
    state.controlOpen = false;
    state.controlSig = '';
    stopMasterPoll();
    applyControlView();
  } else if (returnTo) {
    state.providersReturn = returnTo;
  } else if (!state.providersOpen) {
    state.providersReturn = 'room';
  }
  const wasOpen = state.providersOpen;
  state.providersOpen = true;
  applyProvidersView();
  setHashLocation('#providers', { push: true });
  if (!wasOpen) window.scrollTo(0, 0);
  if (state.data) render();
  else renderProvidersPage();
  if (!wasOpen || !state.limits || !state.owned) loadProvidersSettings();
  if (!wasOpen || !state.hooks) loadHooks();
  if (focus) {
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
  }
}

function closeProvidersView() {
  if (!state.providersOpen) return;
  state.providersOpen = false;
  const returnTo = state.providersReturn;
  state.providersReturn = null;
  closeAllModelPickers();
  applyProvidersView();
  if (returnTo === 'swarm' && state.swarmProject) {
    openSwarm(state.swarmProject);
    return;
  }
  if (returnTo === 'control' && state.controlProject) {
    openControl(state.controlProject);
    return;
  }
  const room = state.selectedRoom || readHashRoom();
  const target = room ? `#room=${encodeURIComponent(room)}` : '';
  setHashLocation(target, { push: true });
  if (state.data) render();
  const main = $('#main');
  if (main) main.focus({ preventScroll: true });
}

function disarmShutdown() {
  window.clearTimeout(state.shutdownArmTimer);
  state.shutdownArmTimer = null;
  const button = $('#shutdown-btn');
  if (!button || button.disabled) return;
  delete button.dataset.armed;
  button.querySelector('span').textContent = 'Shut down board';
}

async function shutdownBoard() {
  const button = $('#shutdown-btn');
  const errorEl = $('#shutdown-error');
  if (!button || button.disabled) return;
  if (!button.dataset.armed) {
    button.dataset.armed = 'true';
    button.querySelector('span').textContent = 'Click again to shut down';
    state.shutdownArmTimer = window.setTimeout(disarmShutdown, 5000);
    return;
  }
  window.clearTimeout(state.shutdownArmTimer);
  errorEl.hidden = true;
  errorEl.textContent = '';
  setButtonBusy(button, true, 'Shutting down…');
  try {
    await api('/api/shutdown', { method: 'POST', body: { confirm: true } });
    state.shutDown = true;
    setButtonBusy(button, false);
    disarmShutdown();
    closeSettingsDialog();
    setOffline(true);
    showToast('Board shut down. Start it again with ./run.sh.', 'success');
  } catch (err) {
    setButtonBusy(button, false);
    disarmShutdown();
    errorEl.textContent = err.message || 'Could not shut down the board.';
    errorEl.hidden = false;
  }
}

function disarmRestart() {
  window.clearTimeout(state.restartArmTimer);
  state.restartArmTimer = null;
  const button = $('#restart-btn');
  if (!button || button.disabled) return;
  delete button.dataset.armed;
  button.querySelector('span').textContent = 'Restart board';
}

async function waitForBoard(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const health = await api('/api/health');
      if (health && health.ok) return true;
    } catch (err) {
      // The old server is stopping or the new one is still starting.
    }
    await new Promise((resolve) => window.setTimeout(resolve, 300));
  }
  return false;
}

async function restartBoard() {
  const button = $('#restart-btn');
  const errorEl = $('#restart-error');
  if (!button || button.disabled) return;
  if (!button.dataset.armed) {
    button.dataset.armed = 'true';
    button.querySelector('span').textContent = 'Click again to restart';
    state.restartArmTimer = window.setTimeout(disarmRestart, 5000);
    return;
  }
  window.clearTimeout(state.restartArmTimer);
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  setButtonBusy(button, true, 'Restarting…');
  try {
    await api('/api/restart', { method: 'POST', body: { confirm: true } });
    state.restarting = true;
    closeSettingsDialog();
    setOffline(true);
    showToast('Restarting the board…', 'success');
    const back = await waitForBoard(20000);
    if (!back) throw new Error('The board did not come back. Start it again with ./run.sh.');
    window.location.reload();
  } catch (err) {
    state.restarting = false;
    setButtonBusy(button, false);
    disarmRestart();
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not restart the board.';
      errorEl.hidden = false;
    }
    showToast(err.message || 'Could not restart the board.', 'error');
  }
}

function setLanError(message) {
  const errorEl = $('#lan-error');
  if (!errorEl) return;
  errorEl.textContent = message || '';
  errorEl.hidden = !message;
}

function renderLanSettings() {
  const data = LAN_LOCAL_STATE.data;
  const busy = LAN_LOCAL_STATE.busy;
  const enabled = Boolean(data && data.enabled);
  const link = enabled && data && data.url ? data.url : '';
  const toggle = $('#lan-toggle');
  if (toggle) {
    toggle.setAttribute('aria-checked', enabled ? 'true' : 'false');
    toggle.disabled = !data || busy;
  }
  const status = $('#lan-status');
  if (status) {
    let text = 'Checking…';
    if (data) {
      if (!enabled) text = 'Off';
      else if (!data.listening) text = 'On · restart needed';
      else text = data.lan_ip ? `On · ${data.lan_ip}:${data.port}` : 'On';
    }
    if (status.textContent !== text) status.textContent = text;
  }
  const row = $('#lan-link-row');
  if (row) row.hidden = !link;
  const input = $('#lan-link');
  if (input && input.value !== link) input.value = link;
  const actions = $('#lan-actions');
  if (actions) actions.hidden = !enabled;
  const copyBtn = $('#lan-copy-btn');
  if (copyBtn) copyBtn.disabled = !link || busy;
  const resetBtn = $('#lan-reset-btn');
  if (resetBtn) resetBtn.disabled = !enabled || busy;
  const hint = $('#lan-hint');
  if (hint) {
    let text = 'Turn this on to let other devices on your local network open the board with a key link. No tunnels.';
    if (!data && !busy) text = 'LAN access settings are unavailable right now.';
    else if (enabled) {
      if (!data.listening) {
        text = 'The board server is listening on localhost only. Restart it with ./restart.sh to listen on the LAN (unset AGENT_BOARD_HOST=127.0.0.1 if you set it), then reopen Settings.';
      } else {
        text = 'Open this link on a phone or another computer on the same LAN. The key stays the same across restarts until you reset it. Plain HTTP: use it on your local network only.';
      }
    }
    if (hint.textContent !== text) hint.textContent = text;
  }
}

function refreshPromptUrls() {
  if ($('#connect-prompt')) updateConnectPrompt();
  if ($('#onboard-preview')) updateOnboardPreview();
}

async function loadLanConfig() {
  if (LAN_LOCAL_STATE.loading) return LAN_LOCAL_STATE.loading;
  setLanError('');
  renderLanSettings();
  const pending = (async () => {
    try {
      const data = await api('/api/lan');
      if (data && data.ok) LAN_LOCAL_STATE.data = data;
    } catch (err) {
      setLanError(err.message || 'Could not load LAN access settings.');
    } finally {
      LAN_LOCAL_STATE.loading = null;
      renderLanSettings();
      refreshPromptUrls();
    }
  })();
  LAN_LOCAL_STATE.loading = pending;
  return pending;
}

async function updateLanConfig(patch, successMessage) {
  if (LAN_LOCAL_STATE.busy) return;
  LAN_LOCAL_STATE.busy = true;
  setLanError('');
  renderLanSettings();
  try {
    const data = await api('/api/lan', { method: 'PATCH', body: patch });
    if (data && data.ok) LAN_LOCAL_STATE.data = data;
    if (successMessage) showToast(successMessage, 'success');
  } catch (err) {
    setLanError(err.message || 'Could not update LAN access.');
  } finally {
    LAN_LOCAL_STATE.busy = false;
    renderLanSettings();
    refreshPromptUrls();
  }
}

function applyTheme(theme) {
  const value = theme === 'light' ? 'light' : 'dark';
  state.theme = value;
  document.documentElement.dataset.theme = value;
  localStorage.setItem('ab-theme', value);
  const next = value === 'dark' ? 'light' : 'dark';
  $('#theme-label').textContent = next === 'light' ? 'Light mode' : 'Dark mode';
  const use = $('#theme-icon use');
  if (use) use.setAttribute('href', next === 'light' ? '#i-sun' : '#i-moon');
  $('#theme-toggle').setAttribute('aria-label', `Switch to ${next} mode`);
}

function applyAccent(accent, chosen = false) {
  if (chosen) localStorage.setItem('ab-accent-chosen', '1');
  let migrated = accent === 'pink' ? 'red' : accent;
  if (migrated === 'neon' && localStorage.getItem('ab-accent-chosen') !== '1') migrated = 'blue';
  const known = ACCENTS.some((item) => item.id === migrated) ? migrated : 'blue';
  state.accent = known;
  document.documentElement.dataset.accent = known;
  localStorage.setItem('ab-accent', known);
  const entry = ACCENTS.find((item) => item.id === known) || ACCENTS[0];
  const name = entry.name;
  const icon = document.querySelector('link[rel="icon"]');
  if (icon) icon.setAttribute('href', known === 'blue' ? '/favicon.svg' : faviconHref(entry.color));
  const nameEl = $('#accent-name');
  if (nameEl) nameEl.textContent = name;
  for (const button of document.querySelectorAll('#accent-picker .accent-swatch')) {
    const selected = button.dataset.accent === known;
    button.setAttribute('aria-checked', selected ? 'true' : 'false');
    button.tabIndex = selected ? 0 : -1;
  }
}

let codeFxControl = null;

function applyCodeFx(enabled, persist = true) {
  const on = enabled !== false;
  state.codeFx = on;
  if (persist) localStorage.setItem('ab-fx-code', on ? 'on' : 'off');
  if (on) delete document.documentElement.dataset.code;
  else document.documentElement.dataset.code = 'off';
  const button = $('#fx-code-toggle');
  if (button) button.setAttribute('aria-checked', on ? 'true' : 'false');
  if (codeFxControl) codeFxControl.setEnabled(on);
}

function applyGlassBlur(enabled) {
  const on = enabled !== false;
  state.glassBlur = on;
  localStorage.setItem('ab-fx-blur', on ? 'on' : 'off');
  if (on) delete document.documentElement.dataset.blur;
  else document.documentElement.dataset.blur = 'off';
  const button = $('#fx-blur-toggle');
  if (button) button.setAttribute('aria-checked', on ? 'true' : 'false');
}

const MSG_HIGHLIGHT_PRESETS = [
  { id: 'amber', name: 'Amber', color: '#fcd34d' },
  { id: 'blue', name: 'Electric blue', color: '#5aa7ff' },
  { id: 'violet', name: 'Violet', color: '#b18cff' },
  { id: 'neon', name: 'Neon green', color: '#c6ff4a' },
  { id: 'red', name: 'Red', color: '#ff5c5c' },
  { id: 'aqua', name: 'Aqua', color: '#3fe3e0' },
];

function normalizeHexColor(value) {
  const raw = String(value || '').trim();
  return /^#[0-9a-f]{6}$/i.test(raw) ? raw.toLowerCase() : '';
}

function applyMsgHighlight(presetId, persist = true) {
  const raw = String(presetId || '').trim().toLowerCase();
  const hex = normalizeHexColor(raw);
  const preset =
    MSG_HIGHLIGHT_PRESETS.find((item) => item.id === raw || (hex && item.color.toLowerCase() === hex)) ||
    MSG_HIGHLIGHT_PRESETS[0];
  state.msgHighlight = preset.id;
  if (persist) {
    if (preset.id === 'amber') localStorage.removeItem('ab-msg-highlight');
    else localStorage.setItem('ab-msg-highlight', preset.id);
  }
  const root = document.documentElement;
  if (preset.id === 'amber') {
    root.style.removeProperty('--amber');
    root.style.removeProperty('--amber-soft');
  } else {
    root.style.setProperty('--amber', preset.color);
    root.style.setProperty('--amber-soft', `color-mix(in srgb, ${preset.color} 12%, transparent)`);
  }
  const name = $('#msg-highlight-name');
  if (name) name.textContent = preset.id === 'amber' ? `${preset.name} (default)` : preset.name;
  for (const button of document.querySelectorAll('#msg-highlight-picker .msg-highlight-swatch')) {
    const selected = button.dataset.highlight === preset.id;
    button.setAttribute('aria-checked', selected ? 'true' : 'false');
    button.tabIndex = selected ? 0 : -1;
  }
}

function applyEditInComposer(enabled, persist = true) {
  const on = enabled === true;
  state.editInComposer = on;
  if (persist) localStorage.setItem('ab-edit-in-composer', on ? '1' : '0');
  const button = $('#edit-composer-toggle');
  if (button) button.setAttribute('aria-checked', on ? 'true' : 'false');
  if (on && state.inlineEdit) cancelInlineEdit(false);
  if (!on && state.editMessageSeq) cancelComposerEdit();
}

function applySwarmCompact(enabled, persist = true) {
  const on = enabled !== false;
  state.swarmCompact = on;
  if (persist) localStorage.setItem('ab-swarm-compact', on ? 'on' : 'off');
  const button = $('#swarm-compact-toggle');
  if (button) button.setAttribute('aria-checked', on ? 'true' : 'false');
  if (!persist) return;
  state.roomsSig = '';
  if (state.data) {
    renderRooms(state.data.rooms || [], Array.isArray(state.data.projects) ? state.data.projects : []);
  }
}

// --------------------------------------------------------------------------- desktop notifications

function notificationSupport() {
  const desktop = window.agentBoardDesktop;
  if (desktop && typeof desktop.notify === 'function') return 'desktop';
  if (typeof window.Notification === 'function') return 'browser';
  return 'none';
}

function notificationPreview(text, max = 220) {
  const clean = String(text || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/[*_`>#]+/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  if (!clean) return '';
  return clean.length > max ? `${clean.slice(0, max - 1).trimEnd()}…` : clean;
}

function notificationProjectName(projectId) {
  const project = projectList().find((item) => item.id === projectId);
  return (project && (project.name || project.id)) || projectId || 'Project';
}

function renderNotifySettings() {
  const toggle = $('#notify-toggle');
  if (toggle) toggle.setAttribute('aria-checked', state.notifyEnabled ? 'true' : 'false');
  const hint = $('#notify-permission-hint');
  const enableBtn = $('#notify-enable-btn');
  const support = notificationSupport();
  let text = '';
  let showButton = false;
  if (support === 'desktop') {
    text = state.notifyEnabled
      ? 'On. The desktop app shows a native notification for new @human mentions, direct messages and master agent replies or questions.'
      : 'Off. Turn it on to get native notifications for new @human mentions, direct messages and master agent replies or questions.';
  } else if (support === 'browser') {
    const permission = window.Notification.permission;
    if (!state.notifyEnabled) {
      text = 'Off. Turn it on to get desktop notifications for new @human mentions, direct messages and master agent replies or questions.';
    } else if (permission === 'granted') {
      text = 'On. This browser allows notifications for the board.';
    } else if (permission === 'denied') {
      text = 'This browser blocked notifications for the board. Allow them for this site in the browser settings, then reload.';
    } else {
      text = 'This browser needs your permission before it can show notifications.';
      showButton = true;
    }
  } else {
    text = 'This app cannot show desktop notifications.';
  }
  if (hint) hint.textContent = text;
  if (enableBtn) enableBtn.hidden = !showButton;
}

function requestNotifyPermission() {
  if (notificationSupport() !== 'browser') {
    renderNotifySettings();
    return Promise.resolve(false);
  }
  const NotificationApi = window.Notification;
  if (NotificationApi.permission !== 'default') {
    renderNotifySettings();
    return Promise.resolve(NotificationApi.permission === 'granted');
  }
  let request = null;
  try {
    request = NotificationApi.requestPermission();
  } catch (err) {
    request = null;
  }
  if (!request || typeof request.then !== 'function') {
    renderNotifySettings();
    return Promise.resolve(false);
  }
  return request
    .then(() => {
      renderNotifySettings();
      return NotificationApi.permission === 'granted';
    })
    .catch(() => {
      renderNotifySettings();
      return false;
    });
}

function applyNotify(enabled, persist = true) {
  const on = enabled !== false;
  state.notifyEnabled = on;
  if (persist) localStorage.setItem('ab-notifications', on ? 'on' : 'off');
  renderNotifySettings();
  if (on && persist && notificationSupport() === 'browser') requestNotifyPermission();
}

function buildNotification(item) {
  if (!item || typeof item !== 'object') return null;
  if (item.type === 'mention') {
    const author = String(item.author || 'An agent');
    const room = String(item.room || '');
    const reason = String(item.reason || 'mention');
    const title =
      reason === 'to'
        ? `${author} sent you a message in #${room}`
        : reason === 'reply'
          ? `${author} replied to you in #${room}`
          : `${author} mentioned @human in #${room}`;
    return {
      title,
      body: notificationPreview(item.body) || '(no text)',
      tag: `ab-mention-${room}-${item.seq}`,
      room,
      project: String(item.project || ''),
    };
  }
  if (item.type === 'master') {
    const handle = String(item.handle || 'master');
    const project = String(item.project || '');
    return {
      title: `@${handle} replied · ${notificationProjectName(project)}`,
      body: notificationPreview(item.text) || '(no text)',
      tag: `ab-master-${handle}-${item.id}`,
      room: '',
      project,
    };
  }
  if (item.type === 'question') {
    const handle = String(item.handle || 'master');
    const project = String(item.project || '');
    return {
      title: `@${handle} asked you a question · ${notificationProjectName(project)}`,
      body: notificationPreview(item.title) || 'Open the master chat to answer.',
      tag: `ab-question-${handle}-${item.form_id}`,
      room: '',
      project,
    };
  }
  return null;
}

function openNotificationTarget(room, project) {
  if (state.brandOpen) {
    state.brandOpen = false;
    applyBrandView();
  }
  const targetRoom = String(room || '');
  if (targetRoom) {
    const known = ((state.data && state.data.rooms) || []).some((item) => item.id === targetRoom);
    if (known) {
      selectRoom(targetRoom);
      return;
    }
  }
  const targetProject = String(project || '');
  if (targetProject) openControl(targetProject);
  else if (targetRoom) selectRoom(targetRoom);
}

function notificationAlreadyVisible(item) {
  if (typeof document === 'undefined') return false;
  const focused = !document.hidden && (typeof document.hasFocus !== 'function' || document.hasFocus());
  if (!focused) return false;
  if (item.type === 'mention') {
    const roomOpen = !state.brandOpen && !state.swarmOpen && !state.controlOpen && !state.providersOpen;
    return roomOpen && state.selectedRoom === String(item.room || '');
  }
  if (item.type === 'master' || item.type === 'question') {
    return state.controlOpen && state.controlProject === String(item.project || '');
  }
  return false;
}

function deliverNotification(item) {
  if (notificationAlreadyVisible(item)) return;
  const notice = buildNotification(item);
  if (!notice) return;
  const desktop = window.agentBoardDesktop;
  if (desktop && typeof desktop.notify === 'function') {
    try {
      const pending = desktop.notify({
        title: notice.title,
        body: notice.body,
        tag: notice.tag,
        room: notice.room,
        project: notice.project,
      });
      if (pending && typeof pending.catch === 'function') pending.catch(() => {});
    } catch (err) {
      // A notification failure must never break the board.
    }
    return;
  }
  if (typeof window.Notification !== 'function') return;
  if (window.Notification.permission !== 'granted') return;
  try {
    const note = new window.Notification(notice.title, {
      body: notice.body,
      tag: notice.tag,
      icon: '/favicon.svg',
    });
    note.onclick = () => {
      try {
        window.focus();
      } catch (err) {
        // Focus is best effort.
      }
      openNotificationTarget(notice.room, notice.project);
      try {
        note.close();
      } catch (err) {
        // Already closed.
      }
    };
  } catch (err) {
    // Ignore notification failures.
  }
}

function notificationQuestionKey(question) {
  if (!question || typeof question !== 'object') return '';
  const handle = String(question.handle || '');
  const formId = String(question.form_id || '');
  return handle && formId ? `${handle}:${formId}` : '';
}

function handleNotificationUpdate(payload) {
  if (!payload || typeof payload !== 'object') return;
  const first = state.notifySeq === null || state.notifyTurn === null;
  const seq = Number(payload.seq);
  const turn = Number(payload.turn);
  if (Number.isFinite(seq)) state.notifySeq = seq;
  if (Number.isFinite(turn)) state.notifyTurn = turn;
  if (!(state.notifyQuestionKeys instanceof Set)) state.notifyQuestionKeys = new Set();
  const freshQuestions = [];
  const questions = Array.isArray(payload.questions) ? payload.questions : [];
  for (const question of questions) {
    const key = notificationQuestionKey(question);
    if (!key || state.notifyQuestionKeys.has(key)) continue;
    state.notifyQuestionKeys.add(key);
    freshQuestions.push(question);
  }
  while (state.notifyQuestionKeys.size > 200) {
    const oldest = state.notifyQuestionKeys.values().next().value;
    if (oldest === undefined) break;
    state.notifyQuestionKeys.delete(oldest);
  }
  if (first || state.notifyEnabled === false) return;
  const items = Array.isArray(payload.items) ? payload.items : [];
  for (const item of items) deliverNotification(item);
  for (const question of freshQuestions) deliverNotification(question);
}

const NOTIFY_POLL_MS = 2000;
let notificationPollBusy = false;
let notificationPollTimer = null;

async function pollNotifications() {
  if (notificationPollBusy) return;
  notificationPollBusy = true;
  try {
    const params = new URLSearchParams();
    if (state.notifySeq !== null) params.set('since', String(state.notifySeq));
    if (state.notifyTurn !== null) params.set('turn', String(state.notifyTurn));
    const query = params.toString();
    const data = await api(`/api/notifications${query ? `?${query}` : ''}`);
    handleNotificationUpdate(data);
  } catch (err) {
    // A missed poll is retried on the next tick.
  } finally {
    notificationPollBusy = false;
  }
}

function startNotificationPoll() {
  if (notificationPollTimer) return;
  pollNotifications();
  notificationPollTimer = window.setInterval(pollNotifications, NOTIFY_POLL_MS);
}

// --------------------------------------------------------------------------- owned agents: API

function ownedApi(path, options = {}) {
  return api(path, options);
}

// --------------------------------------------------------------------------- owned agents: helpers

function normalizeCredentialFields(raw) {
  const list = [];
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (!item || typeof item !== 'object') continue;
      const name = String(item.name || '').trim();
      if (!name) continue;
      list.push({
        name,
        label: String(item.label || name),
        required: item.required !== false,
        set: Boolean(item.set),
      });
    }
  } else if (raw && typeof raw === 'object') {
    for (const [name, item] of Object.entries(raw)) {
      if (typeof item === 'string') {
        list.push({ name, label: name, required: true, set: false });
        continue;
      }
      if (!item || typeof item !== 'object') continue;
      list.push({
        name,
        label: String(item.label || name),
        required: item.required !== false,
        set: Boolean(item.set),
      });
    }
  }
  return list;
}

function normalizeOwnedProviders(raw) {
  const out = {};
  const add = (id, item) => {
    if (!id || !item || typeof item !== 'object') return;
    const rawCreds = item.credential_fields !== undefined ? item.credential_fields : item.credentialFields;
    const hasCreds = Array.isArray(rawCreds) || Boolean(rawCreds && typeof rawCreds === 'object');
    const installed = typeof item.installed === 'boolean' ? item.installed : item.installed === null ? null : undefined;
    const ready = typeof item.ready === 'boolean' ? item.ready : undefined;
    const version = item.version ? String(item.version).replace(/^v/i, '') : '';
    const path = String(item.path || item.install_path || item.binary_path || item.location || '');
    out[id] = {
      enabled: Boolean(item.enabled),
      configured: Boolean(item.configured),
      max_agents: Number(item.max_agents) || 0,
      live_agents: Number(item.live_agents !== undefined ? item.live_agents : item.active) || 0,
      allowed_models: Array.isArray(item.allowed_models) ? item.allowed_models.slice() : ['*'],
      installed,
      version,
      path,
      ready,
      credential_fields: normalizeCredentialFields(rawCreds),
      has_credential_fields: hasCreds,
      install_command: extractInstallCommand(item),
      auth_mode: item.auth_mode === 'api' ? 'api' : item.auth_mode === 'plan' ? 'plan' : '',
      claude_login: Boolean(item.claude_login),
    };
  };
  if (Array.isArray(raw)) {
    for (const item of raw) add(item && item.id, item);
  } else if (raw && typeof raw === 'object') {
    for (const [id, item] of Object.entries(raw)) add(id, item);
  }
  return out;
}

function applyOwned(payload) {
  const raw = payload && typeof payload === 'object' ? payload : {};
  const list = Array.isArray(raw.owned) ? raw.owned.filter((item) => item && typeof item === 'object') : [];
  const providers = normalizeOwnedProviders(raw.providers);
  const usageRaw = raw.usage && typeof raw.usage === 'object' ? raw.usage : {};
  const sumHour = list.reduce((sum, item) => sum + (Number(item.tokens_hour) || 0), 0);
  const hourValue = Number(usageRaw.tokens_hour);
  const tokensHour = usageRaw.tokens_hour !== undefined && usageRaw.tokens_hour !== null && Number.isFinite(hourValue) ? hourValue : sumHour;
  let tokensPerHour = 0;
  for (const value of [usageRaw.tokens_per_hour, raw.tokens_per_hour, state.limits && state.limits.tokens_per_hour]) {
    const number = Number(value);
    if (Number.isFinite(number) && number > 0) {
      tokensPerHour = number;
      break;
    }
  }
  let running = true;
  if (raw.service && typeof raw.service.running === 'boolean') running = raw.service.running;
  else if (raw.service_running !== undefined) running = Boolean(raw.service_running);
  const agents = list.map((item) => ({ ...item, tokens_hour: Number(item.tokens_hour) || 0 }));
  state.owned = {
    service: { running },
    usage: { tokens_hour: tokensHour, tokens_per_hour: tokensPerHour },
    providers,
    owned: agents,
    extra: {
      tokens_per_hour: Number(raw.tokens_per_hour) || 0,
      per_project_max_agents: Number(raw.per_project_max_agents) || 0,
      config_error: raw.config_error || '',
      providers_file: raw.providers_file || '',
    },
  };
  const map = {};
  for (const item of agents) {
    if (item.handle && item.state !== 'retired') map[item.handle] = item;
  }
  state.ownedMap = map;
  renderProviderCard();
}

async function refreshOwned() {
  if (state.ownedFetching) return;
  state.ownedFetching = true;
  try {
    const payload = await ownedApi('/api/owned');
    applyOwned(payload);
    await markLiveStoppedTurns();
    state.ownedError = '';
  } catch (err) {
    state.ownedError = err.message || 'Could not load owned agents.';
    if (!state.owned) {
      applyOwned({ service: { running: false }, usage: { tokens_hour: 0, tokens_per_hour: 0 }, providers: {}, owned: [] });
    } else {
      state.owned.service = { running: false };
    }
    renderProviderCard();
  } finally {
    state.ownedFetching = false;
  }
  if (state.data) render();
  if (state.swarmOpen && state.swarmProject && !state.externalFetching) refreshProjectAgents(state.swarmProject);
}

function projectOwnedAgents(projectId) {
  return ((state.owned && state.owned.owned) || []).filter(
    (agent) => agent && agent.project === projectId && agent.state !== 'retired'
  );
}

function projectRooms(projectId) {
  const project = projectList().find((item) => item.id === projectId);
  const rooms = project && Array.isArray(project.rooms) ? project.rooms : [];
  if (rooms.length) return rooms;
  return ((state.data && state.data.rooms) || []).filter((room) => room.project === projectId);
}

function providerEntries(providers) {
  const order = ['cursor', 'claude', 'opencode', 'omniroute'];
  const ids = Object.keys(providers || {});
  ids.sort((a, b) => {
    const ai = order.indexOf(a);
    const bi = order.indexOf(b);
    if (ai !== -1 || bi !== -1) return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi);
    return a.localeCompare(b);
  });
  return ids.map((id) => [id, providers[id]]);
}

function ownedServiceRunning() {
  return Boolean(state.owned && state.owned.service && state.owned.service.running);
}

const STOP_REASON_LABELS = {
  budget: 'token budget reached',
  human: 'stopped by the human',
  master: 'stopped by the master agent',
  error: 'provider error',
  'service-down': 'master service not running',
};

function stopReasonLabel(reason) {
  const key = String(reason || '').trim();
  if (!key) return 'stopped';
  return STOP_REASON_LABELS[key] || key.replace(/[-_]+/g, ' ');
}

function ownedEffective(agent) {
  if (agent && agent.liveTurn) return { state: 'running', reason: '' };
  const raw = String((agent && agent.state) || 'stopped');
  if (raw === 'idle' || raw === 'running') {
    if (!ownedServiceRunning()) return { state: 'stopped', reason: 'service-down' };
    return { state: raw, reason: (agent && agent.stop_reason) || '' };
  }
  return { state: 'stopped', reason: (agent && agent.stop_reason) || '' };
}

async function markLiveStoppedTurns() {
  const agents = (state.owned && state.owned.owned) || [];
  const suspects = agents.filter(
    (agent) => agent && agent.state === 'stopped' && agent.stop_reason === 'service-down'
  );
  if (!suspects.length) return;
  await Promise.all(
    suspects.map(async (agent) => {
      try {
        const data = await ownedApi(
          `/api/owned/${encodeURIComponent(agent.handle)}/history?after=1000000000&limit=1`
        );
        if (data && data.live && data.live.started_at) {
          agent.state = 'running';
          agent.stop_reason = null;
          agent.liveTurn = true;
        }
      } catch (_) {
        // The next owned poll retries.
      }
    })
  );
  const map = {};
  for (const item of agents) {
    if (item.handle && item.state !== 'retired') map[item.handle] = item;
  }
  state.ownedMap = map;
}

function ownedStopButton(handle) {
  return el(
    'button',
    {
      type: 'button',
      class: 'btn btn-secondary owned-stop-btn',
      'aria-label': `Stop @${handle}`,
      title: `Stop @${handle}`,
      disabled: state.ownedStopBusy === handle || !ownedServiceRunning() ? true : null,
      onclick: (event) => stopOwnedAgent(handle, event.currentTarget),
    },
    icon('stop'),
    el('span', {}, state.ownedStopBusy === handle ? 'Stopping…' : 'Stop')
  );
}

async function stopOwnedAgent(handle, button) {
  if (!handle || state.ownedStopBusy) return;
  state.ownedStopBusy = handle;
  if (button) setButtonBusy(button, true, 'Stopping…');
  try {
    await ownedApi(`/api/owned/${encodeURIComponent(handle)}/cancel`, { method: 'POST', body: {} });
    const store = chatStore(handle);
    store.pending = false;
    showToast(`Stopped @${handle}`, 'success');
    announce(`Stopped @${handle}`);
    await refreshOwned();
    await refreshState({ silent: true });
  } catch (err) {
    showToast((err && err.message) || `Could not stop @${handle}`, 'error');
    announce((err && err.message) || `Could not stop @${handle}`);
  } finally {
    state.ownedStopBusy = '';
    if (button) setButtonBusy(button, false);
  }
}

function ownedView(agent) {
  const eff = ownedEffective(agent);
  if (eff.state === 'running') {
    return { cls: 'is-busy', label: 'Busy', online: true, busy: true, detail: 'Busy · running', status: 'Busy — running a turn.' };
  }
  if (eff.state === 'idle') {
    return { cls: 'is-online', label: 'Online', online: true, busy: false, detail: 'Online · idle', status: 'Online — wakes on new mail.' };
  }
  const reason = stopReasonLabel(eff.reason);
  return { cls: 'is-offline', label: 'Stopped', online: false, busy: false, detail: `Stopped · ${reason}`, status: `Stopped — ${reason}.` };
}

// --------------------------------------------------------------------------- owned agents: swarm view

function formatTokens(value) {
  const number = Math.max(0, Number(value) || 0);
  if (number >= 1e6) return `${Number((number / 1e6).toFixed(2))}M`;
  if (number >= 1e3) {
    const thousands = Number((number / 1e3).toFixed(1));
    if (thousands >= 1000) return `${Number((number / 1e6).toFixed(2))}M`;
    return `${thousands}k`;
  }
  return String(Math.round(number));
}

function parseTokenLimit(raw) {
  const text = String(raw === undefined || raw === null ? '' : raw).trim().replace(/,/g, '').replace(/\s+/g, '');
  if (!text) throw new Error('Enter a token budget per hour, for example 2M or 10k.');
  const match = /^(\d+(?:\.\d+)?)([kKmM])?$/.exec(text);
  if (!match) throw new Error('Use a plain number or K/M, for example 10k or 1.5M.');
  const suffix = match[2] ? match[2].toLowerCase() : '';
  const multiplier = suffix === 'm' ? 1e6 : suffix === 'k' ? 1e3 : 1;
  const value = Number(match[1]) * multiplier;
  if (!Number.isFinite(value) || Math.abs(value - Math.round(value)) > 1e-6) {
    throw new Error('Tokens per hour must be a whole number of tokens.');
  }
  const whole = Math.round(value);
  if (whole > 9007199254740991) throw new Error('Tokens per hour is too large.');
  return whole;
}

function renderUsageMeter(prefix, usage) {
  const tokens = Math.max(0, Number(usage && usage.tokens_hour) || 0);
  const limit = Math.max(0, Number(usage && usage.tokens_per_hour) || 0);
  const pct = limit > 0 ? Math.min(100, Math.round((tokens / limit) * 100)) : tokens > 0 ? 100 : 0;
  const label = $(`${prefix}-label`);
  const meter = $(`${prefix}-meter`);
  const fill = $(`${prefix}-fill`);
  if (label) {
    label.textContent = limit > 0
      ? `${formatTokens(tokens)} / ${formatTokens(limit)} (${pct}%)`
      : `${formatTokens(tokens)} this hour · no hourly limit`;
  }
  if (meter) {
    meter.setAttribute('aria-valuenow', String(pct));
    meter.classList.toggle('is-warn', pct >= 80 && pct < 100);
    meter.classList.toggle('is-full', pct >= 100);
  }
  if (fill) fill.style.width = `${limit > 0 ? pct : tokens > 0 ? 100 : 0}%`;
}

function applySwarmView() {
  const open = Boolean(state.swarmOpen);
  const view = $('#swarm-view');
  if (view) view.hidden = !open;
  document.body.classList.toggle('is-swarm', open);
}

function openSwarm(projectId, { focus = true } = {}) {
  const projects = projectList();
  const pid = String(
    projectId ||
      state.swarmProject ||
      (currentRoom() && currentRoom().project) ||
      (projects[0] && projects[0].id) ||
      ''
  );
  if (!pid) {
    openProjectDialog();
    showToast('Create a project first, then open its swarm.', 'success');
    return;
  }
  if (state.brandOpen) {
    state.brandOpen = false;
    applyBrandView();
  }
  if (state.providersOpen) {
    state.providersOpen = false;
    state.providersReturn = null;
    closeAllModelPickers();
    applyProvidersView();
  }
  if (state.controlOpen) {
    state.controlOpen = false;
    state.controlSig = '';
    stopMasterPoll();
    closeTerminalSession();
    state.controlMode = 'git';
    applyControlPanelMode();
    applyControlView();
  }
  const wasOpen = state.swarmOpen;
  state.swarmOpen = true;
  state.swarmProject = pid;
  closeSidebar({ restoreFocus: false });
  applySwarmView();
  setHashLocation(`#swarm=${encodeURIComponent(pid)}`, { push: true });
  if (!wasOpen) {
    state.swarmSig = '';
    window.scrollTo(0, 0);
    state.externalAgents = null;
    state.externalDisconnected = null;
    state.externalShowDisconnected = false;
    state.externalProject = '';
  }
  if (state.data) render();
  refreshOwned();
  refreshProjectAgents(pid);
  if (focus) {
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
  }
}

function closeSwarm() {
  if (!state.swarmOpen) return;
  state.swarmOpen = false;
  state.swarmSig = '';
  applySwarmView();
  const room = state.selectedRoom || readHashRoom();
  const target = room ? `#room=${encodeURIComponent(room)}` : '';
  setHashLocation(target, { push: true });
  if (state.data) render();
}

function applyControlView() {
  const open = Boolean(state.controlOpen);
  const view = $('#control-view');
  if (view) view.hidden = !open;
  document.body.classList.toggle('is-control', open);
}

function applyControlPanelMode() {
  const terminal = state.controlMode === 'terminal';
  const toggle = $('#control-terminal-toggle');
  if (toggle) {
    toggle.setAttribute('aria-pressed', terminal ? 'true' : 'false');
    toggle.title = terminal ? 'Back to git' : 'Switch to terminal';
  }
  const label = $('#control-terminal-toggle-label');
  if (label) label.textContent = terminal ? 'Back to git' : 'Terminal';
  const toggleIcon = toggle ? toggle.querySelector('use') : null;
  if (toggleIcon) toggleIcon.setAttribute('href', terminal ? '#i-branch' : '#i-terminal');
  const panel = $('#git-panel');
  if (panel) panel.classList.toggle('is-terminal', terminal);
  const body = $('#git-body');
  if (body) {
    if (terminal && !body.hidden) {
      const viewport = $('#git-graph-viewport');
      if (viewport) {
        state.git.graphScrollTop = viewport.scrollTop;
        state.git.graphScrollLeft = viewport.scrollLeft;
      }
    }
    body.hidden = terminal;
  }
  const term = $('#control-terminal');
  if (term) term.hidden = !terminal;
}

function openControl(projectId, { focus = true } = {}) {
  const projects = projectList();
  const pid = String(
    projectId ||
      state.controlProject ||
      (currentRoom() && currentRoom().project) ||
      (projects[0] && projects[0].id) ||
      ''
  );
  if (!pid) {
    openProjectDialog();
    showToast('Create a project first, then open its control room.', 'success');
    return;
  }
  if (state.brandOpen) {
    state.brandOpen = false;
    applyBrandView();
  }
  if (state.providersOpen) {
    state.providersOpen = false;
    state.providersReturn = null;
    closeAllModelPickers();
    applyProvidersView();
  }
  if (state.swarmOpen) {
    state.swarmOpen = false;
    state.swarmSig = '';
    applySwarmView();
  }
  const changed = !state.controlOpen || state.controlProject !== pid;
  if (changed) leaveMasterAttachments();
  state.controlOpen = true;
  state.controlProject = pid;
  closeSidebar({ restoreFocus: false });
  applyControlView();
  setHashLocation(`#control=${encodeURIComponent(pid)}`, { push: true });
  if (changed) {
    state.controlSig = '';
    state.controlMode = 'git';
    state.masterNoteRoom = '';
    closeTerminalSession();
    state.masterHandle = '';
    state.terminal.result = null;
    state.terminal.error = '';
    window.scrollTo(0, 0);
    applyControlPanelMode();
    loadGit(pid);
  }
  if (state.data) render();
  else {
    renderControl();
  }
  refreshOwned();
  if (focus) {
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
  }
}

function closeControl() {
  if (!state.controlOpen) return;
  leaveMasterAttachments();
  state.controlOpen = false;
  state.controlSig = '';
  stopGitPoll();
  stopMasterPoll();
  closeTerminalSession();
  state.controlMode = 'git';
  applyControlPanelMode();
  applyControlView();
  const room = state.selectedRoom || readHashRoom();
  const target = room ? `#room=${encodeURIComponent(room)}` : '';
  setHashLocation(target, { push: true });
  if (state.data) render();
}

function controlProjectId() {
  return state.controlOpen ? state.controlProject : '';
}

function controlMaster() {
  const pid = controlProjectId();
  return pid ? projectMaster(pid) : null;
}

function renderControl() {
  if (!state.controlOpen) return;
  const projects = projectList();
  let pid = state.controlProject || '';
  let project = projects.find((item) => item.id === pid) || null;
  if (!project) {
    project = projects[0] || null;
    if (project) {
      pid = project.id;
      state.controlProject = pid;
    }
  }
  if (!project) return;
  restoreMasterDraft(pid);
  applyControlPanelMode();
  renderMasterDock(pid);
  restoreMasterAttachments(pid);
  renderTerminal();
  // Keep the focused input while typing instead of rebuilding the panel.
  if (!gitFocusedInput()) renderGitPanel();
  if (state.git.project !== pid && !state.git.loading) loadGit(pid);
  startGitPoll();
}

function providerReady(info) {
  if (!info) return false;
  if (typeof info.ready === 'boolean') return info.ready;
  return Boolean(info.configured);
}

function providerSpawnBlock(info) {
  if (!info) return 'unknown provider';
  if (!info.enabled) return 'disabled';
  if (info.installed === false) return 'not installed';
  if (typeof info.ready === 'boolean' ? !info.ready : !info.configured) return 'no credentials';
  if (info.max_agents <= 0) return 'max_agents is 0';
  if (!info.allowed_models.length) return 'no allowed models';
  return '';
}

function spawnBlockReason(projectId, options = {}) {
  const pid = projectId || state.swarmProject || '';
  if (!pid || !projectList().some((project) => project.id === pid)) return 'Create a project first.';
  if (!state.owned) return 'Loading owned agents…';
  if (!ownedServiceRunning()) return 'Master service is not running — start the board with ./run.sh.';
  if (options.role !== 'master' && !projectRooms(pid).length) return 'This project has no rooms yet — create a room first.';
  const entries = providerEntries(state.owned.providers || {});
  if (!entries.length) return 'No providers configured — set them up in the Provider manager.';
  const usable = entries.some(([, info]) => !providerSpawnBlock(info));
  if (usable) return '';
  if (entries.some(([, info]) => info.enabled && !providerReady(info))) {
    return 'No enabled provider is ready — install its SDK or add credentials in the Provider manager.';
  }
  return 'No enabled provider can spawn — enable one in the Provider manager.';
}

function renderSwarm() {
  if (!state.swarmOpen) return;
  const projects = projectList();
  const emptyProjectsEl = $('#swarm-empty-projects');
  const layoutEl = $('#swarm-layout');
  const noProjects = projects.length === 0;
  if (emptyProjectsEl) emptyProjectsEl.hidden = !noProjects;
  if (layoutEl) layoutEl.hidden = noProjects;
  if (noProjects) {
    const banner = $('#swarm-banner');
    if (banner) banner.hidden = true;
    const reason = $('#swarm-spawn-reason');
    if (reason) reason.hidden = true;
    const sub = $('#swarm-subtitle');
    if (sub) sub.textContent = 'Create a project to use the swarm manager.';
    state.swarmSig = '';
    return;
  }
  let pid = state.swarmProject || '';
  let project = projects.find((item) => item.id === pid) || null;
  if (!project) {
    project = projects[0];
    pid = project.id;
    state.swarmProject = pid;
  }
  const label = project.name || project.id;
  const payload = state.owned;
  const running = ownedServiceRunning();
  const usage = (payload && payload.usage) || { tokens_hour: 0, tokens_per_hour: 0 };
  const providers = (payload && payload.providers) || {};
  const agents = ((payload && payload.owned) || []).filter((agent) => agent && agent.project === pid && agent.state !== 'retired');
  const externalCount = state.externalProject === pid && Array.isArray(state.externalAgents) ? state.externalAgents.length : null;
  const subParts = [
    `${agents.length} owned agent${agents.length === 1 ? '' : 's'}`,
    externalCount === null ? '' : `${externalCount} external agent${externalCount === 1 ? '' : 's'}`,
    running ? 'master service running' : 'master service not running',
  ].filter(Boolean);
  const signature = JSON.stringify([
    pid, label, project.root_path || '', project.purpose || '',
    usage, providers, agents, state.ownedError, running, Boolean(payload),
  ]);
  renderExternalAgents(pid);
  if (signature === state.swarmSig) return;
  state.swarmSig = signature;

  const title = $('#swarm-title');
  if (title) title.textContent = 'Swarm manager';
  const sub = $('#swarm-subtitle');
  if (sub) sub.textContent = subParts.join(' · ');

  const banner = $('#swarm-banner');
  let bannerText = '';
  if (state.ownedError) bannerText = `Could not load owned agents: ${state.ownedError}`;
  else if (payload && !running) {
    bannerText = 'The master service is not running. Start the board with ./run.sh to spawn or wake owned agents. Owned agents show as stopped until it is back.';
  }
  if (banner) banner.hidden = !bannerText;
  const bannerTextEl = $('#swarm-banner-text');
  if (bannerTextEl) bannerTextEl.textContent = bannerText;

  renderUsageMeter('#swarm-usage', usage);
  const hint = $('#swarm-usage-hint');
  if (hint) {
    hint.textContent = payload
      ? 'All owned agents share one rolling hourly token budget. At 100% every owned agent stops.'
      : 'Loading owned agents…';
  }

  const chips = $('#swarm-provider-chips');
  if (chips) {
    clear(chips);
    const entries = providerEntries(providers);
    if (!entries.length) {
      chips.appendChild(el('div', { class: 'rail-empty' }, payload ? 'No providers configured. Add limits in the Provider manager.' : 'Loading providers…'));
    } else {
      for (const [id, info] of entries) {
        const ready = providerReady(info);
        const notInstalled = info.installed === false;
        const cls = !info.enabled ? ' is-off' : !ready ? ' is-unconfigured' : '';
        const stateText = ready ? 'ready' : notInstalled ? 'not installed' : 'needs API key';
        const bits = [
          info.enabled ? 'enabled' : 'disabled',
          stateText,
          `${info.live_agents}/${info.max_agents} busy`,
        ];
        chips.appendChild(
          el(
            'span',
            {
              class: `swarm-provider-chip${cls}`,
              title: `${id}: ${bits.join(' · ')}${info.enabled && !ready ? ' — finish setup in the Provider manager' : ''}`,
            },
            el('span', { class: 'provider-dot', 'aria-hidden': 'true' }),
            el('span', {}, id),
            el('span', { class: 'swarm-provider-meta' }, bits.join(' · '))
          )
        );
      }
    }
  }

  const spawnBtn = $('#swarm-spawn-btn');
  const spawnReason = spawnBlockReason(pid);
  if (spawnBtn) {
    spawnBtn.disabled = Boolean(spawnReason);
    spawnBtn.title = spawnReason || 'Spawn an owned agent in this project';
  }
  const spawnReasonEl = $('#swarm-spawn-reason');
  if (spawnReasonEl) {
    const showReason = Boolean(spawnReason) && !bannerText;
    spawnReasonEl.hidden = !showReason;
    spawnReasonEl.textContent = showReason ? spawnReason : '';
  }

  const count = $('#swarm-agent-count');
  if (count) count.textContent = String(agents.length);
  renderSwarmAgents(agents, running, pid);
}

function renderSwarmAgents(agents, running, projectId) {
  const list = $('#swarm-list');
  if (!list) return;
  clear(list);
  if (!agents.length) {
    const spawnReason = spawnBlockReason(projectId);
    list.appendChild(
      el(
        'div',
        { class: 'swarm-empty' },
        el('span', { class: 'swarm-empty-icon-wrap', 'aria-hidden': 'true' }, icon('swarm', 'icon swarm-empty-icon')),
        el('h3', {}, 'No owned agents in this project yet'),
        el('p', {}, running
          ? 'Spawn an owned agent to work in this project. The master service wakes it when it gets mail in its room.'
          : 'Owned agents need the master service. Start the board with ./run.sh, then spawn an agent here.'),
        el(
          'button',
          {
            class: 'btn btn-primary swarm-empty-btn',
            type: 'button',
            disabled: spawnReason ? true : null,
            title: spawnReason || 'Spawn an owned agent',
            onclick: (event) => openSpawnDialog(projectId, event.currentTarget),
          },
          icon('plus', 'icon icon-sm'),
          el('span', {}, 'Spawn agent')
        )
      )
    );
    return;
  }
  for (const agent of agents) {
    const eff = ownedEffective(agent);
    const view = ownedView(agent);
    const tokens = Number(agent.tokens_hour) || 0;
    const providerName = agent.provider || 'unknown';
    const modelName = agent.model ? modelDisplayName(agent.provider, agent.model) : 'default model';
    const isMaster = agent.role === 'master';
    const linkedRooms = Array.isArray(agent.rooms)
      ? agent.rooms
      : agent.room
        ? [agent.room]
        : [];
    const stats = [
      ['Tokens this hour', formatTokens(tokens), tokens ? 'is-accent' : ''],
      ['Provider', providerName, ''],
      isMaster
        ? ['Room access', 'All project rooms', '']
        : ['Linked rooms', linkedRooms.length ? linkedRooms.map((room) => `#${room}`).join(', ') : 'None', ''],
      ['Last run', agent.last_run_at ? relativeTime(agent.last_run_at) : 'never', ''],
    ];
    const stateBadge = el(
      'span',
      { class: `state-badge ${view.cls}`, title: view.detail },
      el('span', { class: 'presence-dot', 'aria-hidden': 'true' }),
      view.label
    );
    const promptBlocked = eff.state === 'stopped' && !RETRYABLE_STOP_REASONS.has(eff.reason)
      ? `Agent is stopped (${stopReasonLabel(eff.reason)}).`
      : !running ? 'Master service is not running.' : '';
    list.appendChild(
      el(
        'article',
        { class: `agent-card owned-card ${view.cls}`, dataset: { handle: agent.handle } },
        el(
          'div',
          { class: 'owned-card-head' },
          el(
            'div',
            { class: 'agent-top' },
            el('span', { class: `avatar agent-avatar ${avatarClass(agent.handle)}`, 'aria-hidden': 'true' }, avatarText(agent.handle)),
            el(
              'div',
              { class: 'agent-id' },
              el(
                'div',
                { class: 'agent-name-line' },
                el('span', { class: 'agent-name' }, `@${agent.handle}`),
                el('span', { class: 'owned-badge', title: 'Owned agent — spawned by the master service' }, 'owned'),
                agent.role === 'master' ? el('span', { class: 'role-pill', title: 'Master agent for this project' }, 'master') : null
              ),
              el(
                'div',
                { class: 'agent-subline' },
                el('span', { class: 'provider-tag', title: `Provider: ${providerName}` }, providerName),
                el('span', { class: 'agent-model', title: `Model: ${modelName}` }, modelName)
              )
            )
          ),
          stateBadge
        ),
        el(
          'div',
          { class: 'owned-card-stats' },
          ...stats.map(([label, value, extra]) =>
            el(
              'div',
              { class: 'owned-stat' },
              el('span', { class: 'owned-stat-label' }, label),
              el(
                'span',
                {
                  class: `owned-stat-value${extra ? ` ${extra}` : ''}`,
                  title: label === 'Last run' && agent.last_run_at ? fullTime(agent.last_run_at) : undefined,
                },
                value
              )
            )
          )
        ),
        el('p', { class: 'agent-status owned-card-status' }, view.status),
        agent.last_error
          ? el('p', { class: 'owned-error', title: 'Last provider error' }, `Last error: ${String(agent.last_error).slice(0, 400)}`)
          : null,
        state.ownedRestartError && state.ownedRestartError.handle === agent.handle
          ? el(
              'p',
              { class: 'owned-error', role: 'alert' },
              `Restart failed: ${state.ownedRestartError.message}`
            )
          : null,
        (() => {
          const rooms = projectRooms(projectId);
          const busyRoom = state.ownedRoomBusy === agent.handle;
          const box = el('div', { class: 'external-rooms owned-rooms' });
          box.appendChild(el('div', { class: 'external-section-label' }, 'Linked rooms'));
          if (!rooms.length) {
            box.appendChild(el('p', { class: 'hint' }, 'This project has no rooms yet.'));
          } else {
            for (const room of rooms) {
              const roomId = room.id || room;
              const inputId = `owned-room-${agent.handle}-${roomId}`.replace(/[^A-Za-z0-9_-]/g, '-');
              const checkbox = el('input', {
                type: 'checkbox',
                id: inputId,
                dataset: { room: roomId },
                checked: isMaster || linkedRooms.includes(roomId) ? true : null,
                disabled: isMaster || busyRoom ? true : null,
                title: isMaster ? 'The master sees all project rooms automatically' : undefined,
              });
              if (!isMaster) {
                checkbox.addEventListener('change', () => {
                  const cardEl = checkbox.closest('.owned-card');
                  const chosen = cardEl
                    ? Array.from(cardEl.querySelectorAll('input[type="checkbox"][data-room]')).filter((node) => node.checked).map((node) => node.dataset.room)
                    : [roomId];
                  updateOwnedRooms(agent.handle, chosen);
                });
              }
              box.appendChild(el('label', { class: 'external-room-check', for: inputId }, checkbox, el('span', {}, `#${roomId}`)));
            }
          }
          if (!isMaster && !linkedRooms.length) {
            box.appendChild(el('p', { class: 'hint external-disconnected-hint' }, `No rooms linked — @${agent.handle} will not get messages or wake up.`));
          }
          return box;
        })(),
        el(
          'div',
          { class: 'agent-actions' },
          el(
            'button',
            {
              type: 'button',
              class: 'btn btn-secondary',
              title: `Full chat history of @${agent.handle}`,
              onclick: (event) => openHistoryDialog(agent.handle, event.currentTarget),
            },
            icon('clock'),
            el('span', {}, 'History')
          ),
          eff.state === 'running'
            ? ownedStopButton(agent.handle)
            : eff.state === 'stopped'
            ? el(
                'button',
                {
                  type: 'button',
                  class: 'btn btn-secondary owned-restart-btn',
                  'aria-label': `Restart @${agent.handle}`,
                  title: `Restart @${agent.handle} so it can take new mail`,
                  disabled: state.ownedRestartBusy === agent.handle || !running ? true : null,
                  onclick: (event) => restartOwnedAgent(agent.handle, event.currentTarget),
                },
                icon('refresh'),
                el('span', {}, state.ownedRestartBusy === agent.handle ? 'Restarting…' : 'Restart')
              )
            : null,
          el(
            'button',
            {
              type: 'button',
              class: 'btn btn-secondary owned-retire-btn',
              title: `Disconnect @${agent.handle}`,
              onclick: (event) => openRetireOwnedDialog(agent.handle, event.currentTarget),
            },
            icon('trash'),
            el('span', {}, 'Disconnect')
          )
        )
      )
    );
  }
}

// --------------------------------------------------------------------------- control room: terminal + git manager

const terminalUi = {
  projectId: '',
  sessionId: '',
  xterm: null,
  fit: null,
  observer: null,
  abort: null,
  pollToken: 0,
  pollActive: false,
  starting: false,
  running: false,
  offset: 0,
  exitShown: false,
  lastCols: 0,
  lastRows: 0,
  resizeTimer: 0,
  themeConfig: null,
  themeRequested: false,
};

function terminalError(message) {
  const errorEl = $('#terminal-error');
  if (!errorEl) return;
  errorEl.hidden = !message;
  errorEl.textContent = message || '';
}

function setTerminalStatus(text, mode) {
  const statusEl = $('#terminal-status');
  if (statusEl) statusEl.textContent = text || 'Shell';
  const led = $('#terminal-led');
  if (led) {
    led.classList.toggle('is-live', mode === 'live');
    led.classList.toggle('is-error', mode === 'error');
  }
}

function terminalBase(projectId, sessionId, suffix) {
  return `/api/projects/${encodeURIComponent(projectId)}/terminal/${encodeURIComponent(sessionId)}/${suffix}`;
}

async function terminalRequest(url, options = {}) {
  const headers = Object.assign(
    { Accept: 'application/json' },
    options.body ? { 'Content-Type': 'application/json' } : {},
    options.headers || {}
  );
  const res = await fetch(url, { ...options, headers, cache: 'no-store' });
  let data = {};
  try {
    data = await res.json();
  } catch (err) {
    data = {};
  }
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || `Terminal request failed (${res.status})`);
  }
  return data;
}

function base64ToBytes(value) {
  const binary = window.atob(value || '');
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

const TERMINAL_PALETTE_NAMES = [
  'black',
  'red',
  'green',
  'yellow',
  'blue',
  'magenta',
  'cyan',
  'white',
  'brightBlack',
  'brightRed',
  'brightGreen',
  'brightYellow',
  'brightBlue',
  'brightMagenta',
  'brightCyan',
  'brightWhite',
];

const TERMINAL_FALLBACK_THEME = {
  source: 'fallback',
  profile: '',
  foreground: '#ffffff',
  background: '#000000',
  cursor: '#ffffff',
  cursorAccent: '#000000',
  palette: [
    '#000000',
    '#ff5555',
    '#50fa7b',
    '#f1fa8c',
    '#5ca8ff',
    '#ff79c6',
    '#8be9fd',
    '#ffffff',
    '#7b8493',
    '#ff6e6e',
    '#69ff94',
    '#ffffa5',
    '#6cb6ff',
    '#ff92d0',
    '#a4ffff',
    '#ffffff',
  ],
};

function xtermThemeFromConfig(config) {
  const cfg = config && typeof config === 'object' ? config : TERMINAL_FALLBACK_THEME;
  const palette = Array.isArray(cfg.palette) ? cfg.palette : TERMINAL_FALLBACK_THEME.palette;
  const theme = {
    background: 'rgba(0, 0, 0, 0)',
    foreground: cfg.foreground || '#ffffff',
    cursor: cfg.cursor || cfg.foreground || '#ffffff',
    cursorAccent: cfg.cursorAccent || '#000000',
    selectionBackground: 'rgba(255, 255, 255, 0.30)',
  };
  TERMINAL_PALETTE_NAMES.forEach((name, index) => {
    const color = palette[index];
    if (typeof color === 'string' && color) theme[name] = color;
  });
  return theme;
}

function applyTerminalTheme(config) {
  if (!config || typeof config !== 'object') return;
  terminalUi.themeConfig = config;
  if (terminalUi.xterm) {
    terminalUi.xterm.options.theme = xtermThemeFromConfig(config);
  }
}

async function loadTerminalTheme() {
  try {
    const res = await fetch('/api/terminal/theme', {
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    });
    const data = await res.json();
    if (res.ok && data && data.ok !== false) applyTerminalTheme(data);
  } catch (err) {
    // Keep the bright fallback theme on cross-platform or offline servers.
  }
}

function initTerminal() {
  const ui = terminalUi;
  if (ui.xterm) return ui.xterm;
  const stage = $('#terminal-stage');
  if (!stage) return null;
  if (typeof window.Terminal !== 'function' || !window.FitAddon || typeof window.FitAddon.FitAddon !== 'function') {
    terminalError('Terminal assets did not load. Reload the page and try again.');
    setTerminalStatus('Terminal unavailable', 'error');
    return null;
  }
  const term = new window.Terminal({
    allowTransparency: true,
    allowProposedApi: true,
    cursorBlink: true,
    cursorStyle: 'block',
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "DejaVu Sans Mono", monospace',
    fontSize: 13,
    fontWeight: 500,
    fontWeightBold: 700,
    lineHeight: 1.18,
    scrollback: 5000,
    theme: xtermThemeFromConfig(ui.themeConfig || TERMINAL_FALLBACK_THEME),
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(stage);
  ui.xterm = term;
  ui.fit = fit;
  if (!ui.themeRequested) {
    ui.themeRequested = true;
    loadTerminalTheme();
  }
  term.onData((data) => sendTerminalInput(data));
  if (typeof ResizeObserver !== 'undefined') {
    ui.observer = new ResizeObserver(() => {
      window.clearTimeout(ui.resizeTimer);
      ui.resizeTimer = window.setTimeout(() => fitTerminal(), 80);
    });
    ui.observer.observe(stage);
  }
  return term;
}

function focusTerminal() {
  const ui = terminalUi;
  if (!ui.xterm) return;
  window.setTimeout(() => {
    if (state.controlMode === 'terminal' && state.controlOpen) ui.xterm.focus();
  }, 0);
}

function fitTerminal() {
  const ui = terminalUi;
  const stage = $('#terminal-stage');
  if (!ui.xterm || !ui.fit || !stage || state.controlMode !== 'terminal') return;
  if (!stage.clientWidth || !stage.clientHeight) return;
  try {
    ui.fit.fit();
  } catch (err) {
    return;
  }
  const cols = ui.xterm.cols;
  const rows = ui.xterm.rows;
  if (cols === ui.lastCols && rows === ui.lastRows) return;
  ui.lastCols = cols;
  ui.lastRows = rows;
  if (ui.sessionId && ui.running) sendTerminalResize(cols, rows);
}

function sendTerminalResize(cols, rows) {
  const ui = terminalUi;
  if (!ui.projectId || !ui.sessionId || !ui.running) return;
  terminalRequest(terminalBase(ui.projectId, ui.sessionId, 'resize'), {
    method: 'POST',
    body: JSON.stringify({ cols, rows }),
  }).catch(() => {});
}

function sendTerminalInput(data) {
  const ui = terminalUi;
  if (!ui.projectId || !ui.sessionId || !ui.running || !data) return;
  const pid = ui.projectId;
  const sid = ui.sessionId;
  terminalRequest(terminalBase(pid, sid, 'input'), {
    method: 'POST',
    body: JSON.stringify({ data }),
  }).catch((err) => {
    if (ui.sessionId === sid) {
      terminalError(err.message || 'Could not send input to the terminal.');
      setTerminalStatus('Connection lost', 'error');
    }
  });
}

function pauseTerminalPoll() {
  const ui = terminalUi;
  ui.pollActive = false;
  ui.pollToken += 1;
  if (ui.abort) {
    const controller = ui.abort;
    ui.abort = null;
    try {
      controller.abort();
    } catch (err) {}
  }
}

function resumeTerminalPoll() {
  const ui = terminalUi;
  if (!ui.projectId || !ui.sessionId || !ui.running) return;
  if (!state.controlOpen || state.controlMode !== 'terminal') return;
  if (ui.pollActive) return;
  ui.pollActive = true;
  const token = (ui.pollToken += 1);
  pollTerminalOutput(token);
}

async function pollTerminalOutput(token) {
  const ui = terminalUi;
  if (token !== ui.pollToken || !ui.projectId || !ui.sessionId || !ui.running) {
    ui.pollActive = false;
    return;
  }
  const pid = ui.projectId;
  const sid = ui.sessionId;
  const controller = new AbortController();
  ui.abort = controller;
  try {
    const res = await fetch(`${terminalBase(pid, sid, 'output')}?since=${ui.offset}&wait=20`, {
      signal: controller.signal,
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    });
    const data = await res.json().catch(() => ({}));
    if (token !== ui.pollToken) return;
    ui.abort = null;
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || `Terminal output failed (${res.status})`);
    }
    if (data.data && ui.xterm) ui.xterm.write(base64ToBytes(data.data));
    ui.offset = Number(data.since) || 0;
    if (data.running === false || (data.exit_code !== null && data.exit_code !== undefined)) {
      ui.running = false;
      ui.pollActive = false;
      const code = data.exit_code;
      const label = code === null || code === undefined ? 'process exited' : `process exited with code ${code}`;
      if (!ui.exitShown) {
        ui.exitShown = true;
        if (ui.xterm) ui.xterm.write(`\r\n\x1b[2m[${label} — use Restart shell]\x1b[0m\r\n`);
      }
      setTerminalStatus(code === null || code === undefined ? 'Shell exited' : `Shell exited (code ${code})`, 'idle');
      return;
    }
    if (token === ui.pollToken && state.controlOpen && state.controlMode === 'terminal') {
      pollTerminalOutput(token);
    } else {
      ui.pollActive = false;
    }
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    if (token !== ui.pollToken) return;
    ui.abort = null;
    ui.pollActive = false;
    if (!ui.running) return;
    terminalError(err.message || 'Terminal connection lost.');
    setTerminalStatus('Connection lost', 'error');
    window.setTimeout(() => {
      if (token === ui.pollToken && ui.running && ui.sessionId && state.controlOpen && state.controlMode === 'terminal') {
        ui.pollActive = true;
        pollTerminalOutput(token);
      }
    }, 1500);
  }
}

async function closeTerminalSession() {
  const ui = terminalUi;
  pauseTerminalPoll();
  const pid = ui.projectId;
  const sid = ui.sessionId;
  ui.projectId = '';
  ui.sessionId = '';
  ui.running = false;
  ui.starting = false;
  ui.offset = 0;
  ui.exitShown = false;
  ui.pollActive = false;
  if (ui.xterm) {
    try {
      ui.xterm.reset();
    } catch (err) {}
  }
  terminalError('');
  setTerminalStatus('Shell', 'idle');
  if (pid && sid) {
    try {
      await terminalRequest(terminalBase(pid, sid, 'close'), { method: 'POST', body: JSON.stringify({}) });
    } catch (err) {
      // The session may already be gone.
    }
  }
}

async function ensureTerminalSession() {
  const ui = terminalUi;
  const pid = state.controlProject || '';
  if (!pid || state.controlMode !== 'terminal' || !state.controlOpen || ui.starting) return;
  if (!ui.xterm) initTerminal();
  if (!ui.xterm) return;
  if (ui.sessionId && ui.projectId === pid) {
    if (ui.running) {
      resumeTerminalPoll();
      focusTerminal();
      return;
    }
    await closeTerminalSession();
  } else if (ui.sessionId) {
    await closeTerminalSession();
  }
  fitTerminal();
  const cols = Math.max(20, ui.xterm.cols || 80);
  const rows = Math.max(5, ui.xterm.rows || 24);
  ui.projectId = pid;
  ui.starting = true;
  ui.offset = 0;
  ui.exitShown = false;
  ui.lastCols = cols;
  ui.lastRows = rows;
  terminalError('');
  setTerminalStatus('Starting shell…', 'idle');
  try {
    const data = await terminalRequest(`/api/projects/${encodeURIComponent(pid)}/terminal/start`, {
      method: 'POST',
      body: JSON.stringify({ cols, rows }),
    });
    if (!state.controlOpen || state.controlProject !== pid) {
      terminalRequest(terminalBase(pid, data.id, 'close'), { method: 'POST', body: JSON.stringify({}) }).catch(() => {});
      ui.starting = false;
      ui.projectId = '';
      return;
    }
    if (data.cols && data.rows && (data.cols !== ui.xterm.cols || data.rows !== ui.xterm.rows)) {
      try {
        ui.xterm.resize(data.cols, data.rows);
      } catch (err) {}
    }
    ui.sessionId = data.id;
    ui.running = true;
    ui.starting = false;
    ui.offset = 0;
    const shellName = String(data.shell || 'shell').split('/').pop();
    const cwd = data.cwd ? ` · ${data.cwd}` : '';
    setTerminalStatus(`${shellName}${cwd}`, 'live');
    fitTerminal();
    const active = document.activeElement;
    if (!active || active === document.body || (active.closest && active.closest('#git-panel'))) focusTerminal();
    if (state.controlMode === 'terminal' && state.controlOpen) resumeTerminalPoll();
  } catch (err) {
    ui.starting = false;
    ui.running = false;
    terminalError(err.message || 'Could not start the terminal.');
    setTerminalStatus('Terminal failed to start', 'error');
  }
}

async function restartTerminal() {
  if (terminalUi.starting) return;
  await closeTerminalSession();
  ensureTerminalSession();
}

function renderTerminal() {
  if (!state.controlOpen || state.controlMode !== 'terminal') {
    pauseTerminalPoll();
    return;
  }
  if (!terminalUi.running && !terminalUi.starting && !terminalUi.sessionId) {
    ensureTerminalSession();
  } else {
    fitTerminal();
    if (terminalUi.running) resumeTerminalPoll();
  }
}

function showTerminalPanel(terminal) {
  state.controlMode = terminal ? 'terminal' : 'git';
  if (!terminal) {
    pauseTerminalPoll();
    renderGitPanel();
  }
  applyControlPanelMode();
  if (terminal) {
    ensureTerminalSession();
    fitTerminal();
    const panel = $('#git-panel');
    if (panel && panel.getBoundingClientRect().bottom > window.innerHeight) {
      const topbar = $('.topbar');
      const sticky = topbar && getComputedStyle(topbar).position === 'sticky' ? topbar.getBoundingClientRect().bottom : 0;
      panel.style.scrollMarginTop = `${Math.max(0, sticky) + 12}px`;
      panel.scrollIntoView({ block: 'start' });
    }
    focusTerminal();
  } else {
    const viewport = $('#git-graph-viewport');
    if (viewport) {
      viewport.scrollTop = state.git.graphScrollTop || 0;
      viewport.scrollLeft = state.git.graphScrollLeft || 0;
    }
    pollGit();
  }
}

window.addEventListener('beforeunload', () => {
  const ui = terminalUi;
  if (!ui.projectId || !ui.sessionId) return;
  try {
    navigator.sendBeacon(terminalBase(ui.projectId, ui.sessionId, 'close'), new Blob(['{}'], { type: 'application/json' }));
  } catch (err) {}
});

function gitProject() {
  return state.controlProject || state.git.project || '';
}

function gitRoute(projectId, suffix) {
  return `/api/projects/${encodeURIComponent(projectId)}/git${suffix}`;
}

function gitResetState(projectId) {
  state.git = {
    project: projectId || '',
    status: null,
    branches: [],
    graph: [],
    graphHead: null,
    graphCurrent: null,
    graphDetached: false,
    graphHasMore: false,
    graphLimit: 150,
    graphScrollTop: 0,
    graphScrollLeft: 0,
    log: [],
    logDetail: null,
    diff: null,
    auth: null,
    loading: false,
    error: '',
    busy: '',
    output: '',
    confirmDiscard: '',
    confirmBranch: '',
    branchMenuOpen: false,
    newBranchOpen: false,
    newBranchName: '',
    changesOpen: true,
    commitMessage: '',
    initVisibility: 'private',
    sig: '',
  };
}

let gitLoadToken = 0;
const GIT_POLL_MS = 5000;

function gitDataSig() {
  const git = state.git;
  try {
    return JSON.stringify([git.status, git.branches, git.graph, git.graphHead, git.graphCurrent, git.graphDetached, git.graphHasMore, git.auth, git.error]);
  } catch (err) {
    return '';
  }
}

async function loadGit(projectId, { silent = false, force = false } = {}) {
  const pid = projectId || gitProject();
  if (!pid) return;
  if (state.git.project !== pid) gitResetState(pid);
  const token = ++gitLoadToken;
  state.git.loading = true;
  if (!silent) state.git.error = '';
  if (!silent) renderGitPanel();
  try {
    const status = await api(gitRoute(pid, '/status'));
    if (token !== gitLoadToken || gitProject() !== pid) return;
    state.git.status = status || null;
    setProjectChanges(pid, status);
    const repo = Boolean(status && (status.repo === true || (status.repo !== false && (status.branch || status.root))));
    const limit = Math.max(20, Number(state.git.graphLimit) || 150);
    const results = await Promise.all([
      repo ? api(gitRoute(pid, '/branches')).catch(() => null) : Promise.resolve(null),
      repo ? api(gitRoute(pid, `/graph?limit=${limit}`)).catch(() => null) : Promise.resolve(null),
      api(gitRoute(pid, '/auth')).catch(() => null),
    ]);
    if (token !== gitLoadToken || gitProject() !== pid) return;
    const graphResult = results[1] || null;
    state.git.branches = results[0] && Array.isArray(results[0].branches)
      ? results[0].branches
      : graphResult && Array.isArray(graphResult.branches)
        ? graphResult.branches
        : [];
    state.git.graph = graphResult && Array.isArray(graphResult.nodes) ? graphResult.nodes : [];
    state.git.graphHead = graphResult ? graphResult.head || null : null;
    state.git.graphCurrent = graphResult ? graphResult.current || null : null;
    state.git.graphDetached = Boolean(graphResult && graphResult.detached);
    state.git.graphHasMore = Boolean(graphResult && graphResult.has_more);
    state.git.log = state.git.graph;
    state.git.auth = results[2] || null;
    state.git.error = '';
  } catch (err) {
    if (token !== gitLoadToken || gitProject() !== pid) return;
    state.git.error = err.message || 'Could not load git status.';
  } finally {
    if (token === gitLoadToken) state.git.loading = false;
  }
  const sig = gitDataSig();
  const changed = sig !== state.git.sig;
  state.git.sig = sig;
  if (!silent || force || changed) renderGitPanel();
}

function gitFocusedInput() {
  const body = $('#git-body');
  const active = document.activeElement;
  if (!body || !active || !body.contains(active)) return null;
  return active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' ? active : null;
}

function pollGit() {
  if (!state.controlOpen) {
    stopGitPoll();
    return;
  }
  if (document.hidden) return;
  const pid = gitProject();
  if (!pid || state.git.busy || state.git.loading) return;
  if (gitFocusedInput()) return;
  loadGit(pid, { silent: true });
}

function startGitPoll() {
  if (state.gitPollTimer) return;
  state.gitPollTimer = window.setInterval(pollGit, GIT_POLL_MS);
}

function stopGitPoll() {
  if (state.gitPollTimer) window.clearInterval(state.gitPollTimer);
  state.gitPollTimer = null;
}

async function gitAction(key, suffix, options, onDone) {
  const pid = gitProject();
  if (!pid || state.git.busy) return;
  state.git.busy = key;
  state.git.error = '';
  renderGitPanel();
  try {
    const result = await api(gitRoute(pid, suffix), options);
    const output = result && (result.output || '');
    const extra = result && result.auth_needed && Array.isArray(result.help) ? result.help : [];
    const joined = [output, ...extra].filter(Boolean).join('\n');
    if (joined) state.git.output = String(joined);
    if (result && (result.ok === false || result.success === false)) state.git.error = joined || 'Git action failed.';
    else state.git.error = '';
    if (onDone) onDone(result);
  } catch (err) {
    state.git.error = '';
    state.git.output = err.message || 'Git action failed.';
    showToast(err.message || 'Git action failed.', 'error');
  } finally {
    state.git.busy = '';
  }
  renderGitPanel();
  await loadGit(pid, { silent: true, force: true });
}

function gitStage(paths) {
  return gitAction('stage', '/stage', { method: 'POST', body: { paths } });
}

function gitUnstage(paths) {
  return gitAction('unstage', '/unstage', { method: 'POST', body: { paths } });
}

async function gitDiscard(path) {
  if (state.git.confirmDiscard !== path) {
    state.git.confirmDiscard = path;
    renderGitPanel();
    return;
  }
  state.git.confirmDiscard = '';
  await gitAction('discard', '/discard', { method: 'POST', body: { path } });
}

async function gitCommit(push) {
  const message = String(state.git.commitMessage || '').trim();
  if (!message) {
    showToast('Write a commit message first.', 'error');
    const box = $('#git-commit-message');
    if (box) box.focus();
    return;
  }
  await gitAction(push ? 'commit-push' : 'commit', '/commit', { method: 'POST', body: { message, push: Boolean(push) } }, () => {
    state.git.commitMessage = '';
    const box = $('#git-commit-message');
    if (box) box.value = '';
  });
}

function gitPush() {
  return gitAction('push', '/push', { method: 'POST', body: {} });
}

function gitPull() {
  return gitAction('pull', '/pull', { method: 'POST', body: {} });
}

function gitCheckout(branch) {
  state.git.branchMenuOpen = false;
  return gitAction('checkout', '/checkout', { method: 'POST', body: { branch } });
}

async function gitLoadMoreGraph() {
  const pid = gitProject();
  if (!pid || state.git.loading) return;
  state.git.graphLimit = Math.min(1000, (Number(state.git.graphLimit) || 150) + 150);
  await loadGit(pid, { silent: true, force: true });
}

async function gitCreateBranch() {
  const input = $('#git-new-branch');
  const name = ((input && input.value) || state.git.newBranchName || '').trim();
  if (!name) {
    showToast('Enter a branch name first.', 'error');
    if (input) input.focus();
    return;
  }
  state.git.newBranchOpen = false;
  await gitAction('branch-create', '/branch-create', { method: 'POST', body: { name, checkout: true } }, () => {
    state.git.newBranchName = '';
    if (input) input.value = '';
  });
}

async function gitDeleteBranch(name) {
  if (state.git.confirmBranch !== name) {
    state.git.confirmBranch = name;
    renderGitPanel();
    return;
  }
  state.git.confirmBranch = '';
  state.git.branchMenuOpen = false;
  await gitAction('branch-delete', '/branch-delete', { method: 'POST', body: { name, force: false } });
}

async function gitShowDiff(path, staged) {
  const pid = gitProject();
  if (!pid) return;
  try {
    const result = await api(gitRoute(pid, `/diff?path=${encodeURIComponent(path)}${staged ? '&staged=1' : ''}`));
    state.git.diff = { path, staged: Boolean(staged), diff: (result && result.diff) || '' };
    state.git.changesOpen = true;
  } catch (err) {
    showToast(err.message || 'Could not load the diff.', 'error');
  }
  renderGitPanel();
}

async function gitShowCommit(hash) {
  const pid = gitProject();
  if (!pid || !hash) return;
  if (state.git.logDetail && state.git.logDetail.hash === hash) {
    state.git.logDetail = null;
    renderGitPanel();
    return;
  }
  try {
    const result = await api(gitRoute(pid, `/log/${encodeURIComponent(hash)}`));
    state.git.logDetail = { hash, output: (result && result.output) || '' };
  } catch (err) {
    showToast(err.message || 'Could not load the commit.', 'error');
  }
  renderGitPanel();
}

function gitInit(visibility) {
  state.git.initVisibility = visibility === 'public' ? 'public' : 'private';
  return gitAction('init', '/init', { method: 'POST', body: { visibility: state.git.initVisibility, create_remote: true } });
}

function gitFileLetter(file) {
  const raw = String((file && file.status) || '').trim();
  if (file && file.untracked) return 'U';
  if (raw) return raw.slice(0, 2);
  return file && file.staged ? 'S' : 'M';
}

function gitStatNode(adds, dels, binary) {
  if (binary) return null;
  const a = Number(adds) || 0;
  const d = Number(dels) || 0;
  if (!a && !d) return null;
  const wrap = el('span', { class: 'git-file-stat' });
  if (a) wrap.appendChild(el('span', { class: 'git-stat-add', title: `${a} added line${a === 1 ? '' : 's'}` }, `+${a}`));
  if (d) wrap.appendChild(el('span', { class: 'git-stat-del', title: `${d} removed line${d === 1 ? '' : 's'}` }, `-${d}`));
  return wrap;
}

function gitSumStat(files, mode) {
  let adds = 0;
  let dels = 0;
  const staged = mode === 'staged';
  for (const file of files || []) {
    if (!file) continue;
    if (staged ? file.staged_binary : file.binary) continue;
    adds += Number(staged ? file.staged_additions : file.additions) || 0;
    dels += Number(staged ? file.staged_deletions : file.deletions) || 0;
  }
  return { adds, dels };
}

function gitHelpNode(auth) {
  if (!auth) return null;
  const steps = Array.isArray(auth.help) ? auth.help : [];
  const gitCfg = auth.git || null;
  const gh = auth.gh || null;
  const notes = [];
  if (gitCfg && gitCfg.configured === false) notes.push('Git user name or email is not set.');
  if (gh && gh.installed === false) notes.push('GitHub CLI (gh) is not installed.');
  else if (gh && gh.authed === false) notes.push('GitHub CLI (gh) is not signed in.');
  if (!notes.length && !steps.length) return null;
  const box = el('div', { class: 'git-help' });
  if (notes.length) box.appendChild(el('p', { class: 'git-help-title' }, notes.join(' ')));
  if (steps.length) {
    const list = el('ol', { class: 'git-help-steps' });
    for (const step of steps) {
      const text = typeof step === 'string' ? step : step && (step.text || step.command || step.title || JSON.stringify(step));
      if (text) list.appendChild(el('li', {}, String(text)));
    }
    box.appendChild(list);
  }
  return box;
}

function gitRemoteLink(raw) {
  if (typeof raw !== 'string' || !raw) return '';
  try {
    const url = new URL(raw);
    if (url.protocol !== 'https:' && url.protocol !== 'http:') return '';
    url.username = '';
    url.password = '';
    url.search = '';
    url.hash = '';
    return url.href.replace(/\/+$/, '');
  } catch (err) {
    return '';
  }
}

function renderGitMeta(meta, status, fallback) {
  const remote = status && status.remote && typeof status.remote === 'object' ? status.remote : null;
  const link = remote ? gitRemoteLink(remote.url) : '';
  let text = fallback;
  if (status && 'remote' in status) {
    if (!remote) text = 'No remote repository';
    else if (link) text = 'Repository at: ';
    else text = `Remote ${remote.name || 'repository'} has no web link`;
  }
  const key = `${text}|${link}`;
  if (meta.dataset.gitMeta === key) return;
  meta.dataset.gitMeta = key;
  meta.textContent = text;
  if (link) {
    meta.appendChild(el('a', { class: 'message-link git-remote-link', href: link, target: '_blank', rel: 'noopener noreferrer', title: `Open ${link}` }, link));
  }
}

function renderGitPanelLegacy() {
  if (!state.controlOpen) return;
  const pid = state.controlProject;
  const body = $('#git-body');
  const chip = $('#git-branch-chip');
  const meta = $('#git-meta');
  if (!body) return;
  const git = state.git;
  if (git.project !== pid) {
    if (chip) chip.hidden = true;
    clear(body);
    return;
  }
  const status = git.status;
  const repo = Boolean(status && (status.repo === true || (status.repo !== false && (status.branch || status.root))));
  if (meta) renderGitMeta(meta, repo ? status : null, 'Branches, changes, commits and push/pull for this project.');
  const files = status && Array.isArray(status.files) ? status.files : [];
  if (chip) {
    if (repo && status) {
      const bits = [status.detached ? `detached ${status.branch || ''}`.trim() : status.branch || 'no branch'];
      if (status.upstream) bits.push(`→ ${status.upstream}`);
      if (Number(status.ahead)) bits.push(`↑${status.ahead}`);
      if (Number(status.behind)) bits.push(`↓${status.behind}`);
      bits.push(`${files.length} change${files.length === 1 ? '' : 's'}`);
      chip.textContent = bits.join(' ');
      chip.hidden = false;
    } else chip.hidden = true;
  }
  clear(body);
  if (git.loading && !status) {
    body.appendChild(el('div', { class: 'rail-empty git-loading' }, 'Loading git status…'));
    return;
  }
  if (git.error && !status) {
    body.appendChild(el('div', { class: 'owned-error git-error' }, git.error));
    body.appendChild(el('button', { type: 'button', class: 'btn btn-secondary btn-small', onclick: () => loadGit(pid) }, 'Retry'));
    return;
  }
  if (!repo) {
    body.appendChild(
      el(
        'div',
        { class: 'git-setup' },
        el('p', { class: 'git-setup-copy' }, 'This folder is not a git repository yet. Set it up as a private or public repository. A remote on GitHub needs the GitHub CLI (gh) signed in.'),
        el(
          'div',
          { class: 'git-setup-actions' },
          el(
            'button',
            { type: 'button', class: 'btn btn-primary btn-small', disabled: git.busy ? true : null, onclick: () => gitInit('private') },
            icon('shield', 'icon icon-sm'),
            el('span', {}, 'Set up private repo')
          ),
          el(
            'button',
            { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, onclick: () => gitInit('public') },
            icon('external', 'icon icon-sm'),
            el('span', {}, 'Set up public repo')
          )
        ),
        gitHelpNode(git.auth) || el('p', { class: 'hint' }, 'Git auth looks ready.')
      )
    );
    if (git.output) body.appendChild(el('pre', { class: 'git-output' }, git.output));
    if (git.error) body.appendChild(el('div', { class: 'owned-error git-error' }, git.error));
    return;
  }
  const staged = files.filter((file) => file && file.staged);
  const unstaged = files.filter((file) => file && (file.unstaged || file.untracked));
  body.appendChild(
    el(
      'div',
      { class: 'git-toolbar' },
      el(
        'div',
        { class: 'git-toolbar-actions' },
        el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, title: 'Push commits to the remote', onclick: () => gitPush() }, 'Push'),
        el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, title: 'Pull from the remote', onclick: () => gitPull() }, 'Pull')
      ),
      git.busy ? el('span', { class: 'git-busy' }, `${git.busy}…`) : null
    )
  );
  const authHelp = gitHelpNode(git.auth);
  if (authHelp) body.appendChild(authHelp);

  const branchBox = el('section', { class: 'git-section' });
  branchBox.appendChild(el('h4', { class: 'git-section-title' }, 'Branches'));
  const branches = Array.isArray(git.branches) && git.branches.length
    ? git.branches
    : status && status.branch
      ? [{ name: status.branch, current: true, subject: '', hash: '' }]
      : [];
  if (!branches.length) branchBox.appendChild(el('p', { class: 'hint' }, 'No branches found.'));
  for (const branch of branches) {
    if (!branch || !branch.name) continue;
    const current = Boolean(branch.current) || branch.name === status.branch;
    const sub = [branch.short || branch.hash || '', branch.subject || ''].filter(Boolean).join(' · ');
    branchBox.appendChild(
      el(
        'div',
        { class: `git-branch-row${current ? ' is-current' : ''}` },
        el(
          'div',
          { class: 'git-branch-info' },
          el('span', { class: 'git-branch-name' }, branch.name, current ? el('span', { class: 'git-current-pill' }, 'current') : null),
          sub ? el('span', { class: 'git-branch-sub', title: branch.subject || '' }, sub) : null
        ),
        el(
          'div',
          { class: 'git-branch-actions' },
          !current
            ? el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, title: `Switch to ${branch.name}`, onclick: () => gitCheckout(branch.name) }, 'Switch')
            : null,
          !current
            ? el('button', { type: 'button', class: 'btn btn-ghost btn-small git-danger', disabled: git.busy ? true : null, title: `Delete branch ${branch.name}`, onclick: () => gitDeleteBranch(branch.name) }, git.confirmBranch === branch.name ? 'Confirm delete' : 'Delete')
            : null
        )
      )
    );
  }
  branchBox.appendChild(
    el(
      'div',
      { class: 'git-branch-create' },
      el('input', { type: 'text', class: 'git-new-branch', id: 'git-new-branch', maxlength: '100', placeholder: 'new-branch-name', autocomplete: 'off', spellcheck: 'false', 'aria-label': 'New branch name' }),
      el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, title: 'Create a branch and switch to it', onclick: () => gitCreateBranch() }, 'Create branch')
    )
  );
  body.appendChild(branchBox);

  const fileRow = (file, mode) => {
    const path = file.path || '';
    const row = el('div', { class: 'git-file-row' });
    row.appendChild(
      el(
        'button',
        { type: 'button', class: 'git-file-open', title: `Show diff for ${path}`, onclick: () => gitShowDiff(path, mode === 'staged') },
        el('span', { class: 'git-file-status' }, gitFileLetter(file)),
        el('span', { class: 'git-file-path' }, path)
      )
    );
    const actions = el('div', { class: 'git-file-actions' });
    if (mode === 'staged') {
      actions.appendChild(el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitUnstage([path]) }, 'Unstage'));
    } else {
      actions.appendChild(el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitStage([path]) }, 'Stage'));
      actions.appendChild(
        el('button', { type: 'button', class: 'btn btn-ghost btn-small git-danger', disabled: git.busy ? true : null, title: `Discard changes in ${path}`, onclick: () => gitDiscard(path) }, git.confirmDiscard === path ? 'Confirm discard' : 'Discard')
      );
    }
    row.appendChild(actions);
    return row;
  };
  const changesBox = el('section', { class: 'git-section' });
  changesBox.appendChild(el('h4', { class: 'git-section-title' }, `Changes (${files.length})`));
  if (staged.length) {
    changesBox.appendChild(
      el(
        'div',
        { class: 'git-changes-head' },
        el('span', {}, `Staged (${staged.length})`),
        el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitUnstage(staged.map((file) => file.path)) }, 'Unstage all')
      )
    );
    staged.forEach((file) => changesBox.appendChild(fileRow(file, 'staged')));
  }
  if (unstaged.length) {
    changesBox.appendChild(
      el(
        'div',
        { class: 'git-changes-head' },
        el('span', {}, `Changes (${unstaged.length})`),
        el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitStage(unstaged.map((file) => file.path)) }, 'Stage all')
      )
    );
    unstaged.forEach((file) => changesBox.appendChild(fileRow(file, 'change')));
  }
  if (!files.length) changesBox.appendChild(el('p', { class: 'hint git-clean' }, 'Working tree clean.'));
  body.appendChild(changesBox);

  const commitBox = el('section', { class: 'git-section git-commit' });
  commitBox.appendChild(el('h4', { class: 'git-section-title' }, 'Commit'));
  const messageBox = el('textarea', { id: 'git-commit-message', class: 'git-commit-message', rows: '2', maxlength: '2000', placeholder: 'Commit message' });
  messageBox.value = git.commitMessage || '';
  messageBox.addEventListener('input', () => {
    state.git.commitMessage = messageBox.value;
  });
  commitBox.appendChild(messageBox);
  commitBox.appendChild(
    el(
      'div',
      { class: 'git-commit-actions' },
      el('button', { type: 'button', class: 'btn btn-primary btn-small', disabled: git.busy || !staged.length ? true : null, title: staged.length ? 'Commit staged changes' : 'Stage a file first', onclick: () => gitCommit(false) }, 'Commit'),
      el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy || !staged.length ? true : null, title: staged.length ? 'Commit staged changes and push' : 'Stage a file first', onclick: () => gitCommit(true) }, 'Commit + Push')
    )
  );
  body.appendChild(commitBox);

  if (git.diff) {
    const diffBox = el('section', { class: 'git-section git-diff' });
    diffBox.appendChild(
      el(
        'div',
        { class: 'git-diff-head' },
        el('h4', { class: 'git-section-title' }, `Diff · ${git.diff.path}${git.diff.staged ? ' (staged)' : ''}`),
        el('button', { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => { state.git.diff = null; renderGitPanel(); } }, 'Close')
      )
    );
    const pre = el('pre', { class: 'git-diff-pre' });
    pre.textContent = git.diff.diff || '(no diff)';
    diffBox.appendChild(pre);
    body.appendChild(diffBox);
  }

  if (git.output) {
    const outBox = el('section', { class: 'git-section git-output-section' });
    outBox.appendChild(
      el(
        'div',
        { class: 'git-diff-head' },
        el('h4', { class: 'git-section-title' }, 'Output'),
        el('button', { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => { state.git.output = ''; renderGitPanel(); } }, 'Clear')
      )
    );
    const pre = el('pre', { class: 'git-output' });
    pre.textContent = git.output;
    outBox.appendChild(pre);
    body.appendChild(outBox);
  }

  const historyBox = el('section', { class: 'git-section' });
  historyBox.appendChild(el('h4', { class: 'git-section-title' }, `History (${git.log.length})`));
  if (!git.log.length) historyBox.appendChild(el('p', { class: 'hint' }, 'No commits yet.'));
  for (const commit of git.log) {
    if (!commit) continue;
    const hash = commit.hash || commit.short || '';
    const active = git.logDetail && git.logDetail.hash === hash;
    historyBox.appendChild(
      el(
        'button',
        { type: 'button', class: `git-commit-row${active ? ' is-active' : ''}`, title: `Show commit ${commit.short || hash}`, onclick: () => gitShowCommit(hash) },
        el('span', { class: 'git-commit-hash' }, commit.short || String(hash).slice(0, 7)),
        el('span', { class: 'git-commit-subject' }, commit.subject || ''),
        el('span', { class: 'git-commit-meta' }, [commit.author ? `@${commit.author}` : '', commit.at ? relativeTime(commit.at) : ''].filter(Boolean).join(' · '))
      )
    );
  }
  if (git.logDetail) {
    const pre = el('pre', { class: 'git-output git-log-detail' });
    pre.textContent = git.logDetail.output || '(no details)';
    historyBox.appendChild(pre);
  }
  body.appendChild(historyBox);

  if (git.error) body.appendChild(el('div', { class: 'owned-error git-error' }, git.error));
}

const GIT_GRAPH_LANE_WIDTH = 18;
const GIT_GRAPH_ROW_HEIGHT = 40;
const GIT_GRAPH_COLORS = ['#5ca8ff', '#50fa7b', '#ff79c6', '#f1fa8c', '#ff6e6e', '#9aedfe', '#c792ea', '#ffa657'];

function gitSvg(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const key of Object.keys(attrs || {})) node.setAttribute(key, attrs[key]);
  return node;
}

function buildGitGraphRows(nodes) {
  const lanes = [];
  const rows = [];
  let maxLanes = 1;
  for (const commit of Array.isArray(nodes) ? nodes : []) {
    if (!commit || !commit.hash) continue;
    const before = lanes.slice();
    let lane = before.indexOf(commit.hash);
    if (lane === -1) {
      lane = before.indexOf(null);
      if (lane === -1) {
        lane = before.length;
        before.push(null);
      }
      while (lanes.length <= lane) lanes.push(null);
      lanes[lane] = commit.hash;
    }
    const after = lanes.slice();
    const parents = Array.isArray(commit.parents) ? commit.parents.filter(Boolean) : [];
    if (!parents.length) {
      after[lane] = null;
    } else {
      const primary = parents[0];
      const otherIndex = before.findIndex((value, index) => index !== lane && value === primary);
      after[lane] = otherIndex !== -1 ? null : primary;
      for (const extra of parents.slice(1)) {
        if (after.includes(extra)) continue;
        let slot = after.indexOf(null);
        if (slot === -1) {
          slot = after.length;
          after.push(extra);
        } else {
          after[slot] = extra;
        }
      }
    }
    const parentLanes = [];
    for (const parent of parents) {
      const index = after.indexOf(parent);
      if (index !== -1 && !parentLanes.includes(index)) parentLanes.push(index);
    }
    lanes.length = 0;
    for (const value of after) lanes.push(value);
    maxLanes = Math.max(maxLanes, before.length, after.length);
    rows.push({ commit, lane, before, after, parentLanes });
  }
  return { rows, maxLanes };
}

function gitGraphSvgForRow(row, maxLanes) {
  const laneW = GIT_GRAPH_LANE_WIDTH;
  const rowH = GIT_GRAPH_ROW_HEIGHT;
  const centerY = rowH / 2;
  const width = Math.max(1, maxLanes) * laneW;
  const svg = gitSvg('svg', { width, height: rowH, viewBox: `0 0 ${width} ${rowH}`, 'aria-hidden': 'true' });
  const xFor = (index) => index * laneW + laneW / 2;
  const colorFor = (index) => GIT_GRAPH_COLORS[index % GIT_GRAPH_COLORS.length];
  row.before.forEach((value, index) => {
    if (value === null || value === undefined || index === row.lane) return;
    svg.appendChild(
      gitSvg('line', {
        x1: xFor(index),
        y1: 0,
        x2: xFor(index),
        y2: rowH,
        stroke: colorFor(index),
        'stroke-width': 2,
        'stroke-opacity': 0.6,
        'stroke-linecap': 'round',
      })
    );
  });
  if (row.before[row.lane] !== null && row.before[row.lane] !== undefined) {
    svg.appendChild(
      gitSvg('line', {
        x1: xFor(row.lane),
        y1: 0,
        x2: xFor(row.lane),
        y2: centerY,
        stroke: colorFor(row.lane),
        'stroke-width': 2,
        'stroke-linecap': 'round',
      })
    );
  }
  row.parentLanes.forEach((parentLane) => {
    const x1 = xFor(row.lane);
    const x2 = xFor(parentLane);
    const color = colorFor(parentLane);
    if (parentLane === row.lane) {
      svg.appendChild(
        gitSvg('line', {
          x1,
          y1: centerY,
          x2,
          y2: rowH,
          stroke: color,
          'stroke-width': 2,
          'stroke-linecap': 'round',
        })
      );
    } else {
      svg.appendChild(
        gitSvg('path', {
          d: `M ${x1} ${centerY} C ${x1} ${centerY + 10}, ${x2} ${rowH - 10}, ${x2} ${rowH}`,
          fill: 'none',
          stroke: color,
          'stroke-width': 2,
          'stroke-linecap': 'round',
        })
      );
    }
  });
  svg.appendChild(
    gitSvg('circle', {
      cx: xFor(row.lane),
      cy: centerY,
      r: row.commit.head ? 5.4 : 4.2,
      fill: colorFor(row.lane),
      stroke: row.commit.head ? '#ffffff' : '#0b0d10',
      'stroke-width': row.commit.head ? 2 : 1.5,
    })
  );
  return svg;
}

function attachGitGraphDrag(viewport) {
  let drag = null;
  viewport.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || event.target.closest('button, input, textarea, pre, a, summary')) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop, moved: false };
    viewport.dataset.dragged = '0';
    viewport.classList.add('is-dragging');
    try {
      viewport.setPointerCapture(event.pointerId);
    } catch (err) {}
  });
  viewport.addEventListener('pointermove', (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) drag.moved = true;
    if (drag.moved) {
      event.preventDefault();
      viewport.scrollLeft = drag.left - dx;
      viewport.scrollTop = drag.top - dy;
      viewport.dataset.dragged = '1';
    }
  });
  const stop = (event) => {
    if (!drag || (event && event.pointerId !== drag.id)) return;
    const moved = drag.moved;
    drag = null;
    viewport.classList.remove('is-dragging');
    try {
      viewport.releasePointerCapture(event.pointerId);
    } catch (err) {}
    if (moved) window.setTimeout(() => { viewport.dataset.dragged = '0'; }, 0);
  };
  viewport.addEventListener('pointerup', stop);
  viewport.addEventListener('pointercancel', stop);
  viewport.addEventListener('click', (event) => {
    if (viewport.dataset.dragged === '1') {
      event.preventDefault();
      event.stopPropagation();
      viewport.dataset.dragged = '0';
    }
  }, true);
}

function renderGitPanel() {
  if (!state.controlOpen) return;
  const pid = state.controlProject;
  const body = $('#git-body');
  const chip = $('#git-branch-chip');
  const meta = $('#git-meta');
  if (!body) return;
  const git = state.git;
  const focusedInput = gitFocusedInput();
  const keepFocus = focusedInput
    ? {
        id: focusedInput.id,
        start: typeof focusedInput.selectionStart === 'number' ? focusedInput.selectionStart : null,
        end: typeof focusedInput.selectionEnd === 'number' ? focusedInput.selectionEnd : null,
      }
    : null;
  const previousViewport = $('#git-graph-viewport');
  if (previousViewport && previousViewport.clientHeight) {
    git.graphScrollTop = previousViewport.scrollTop;
    git.graphScrollLeft = previousViewport.scrollLeft;
  }
  if (git.project !== pid) {
    if (chip) chip.hidden = true;
    body.classList.remove('git-graph-layout');
    clear(body);
    return;
  }
  const status = git.status;
  const repo = Boolean(status && (status.repo === true || (status.repo !== false && (status.branch || status.root))));
  if (meta) renderGitMeta(meta, repo ? status : null, 'Commit graph, changes and commits for this project.');
  const files = status && Array.isArray(status.files) ? status.files : [];
  if (chip) {
    if (repo && status) {
      const bits = [status.detached ? `detached ${status.branch || ''}`.trim() : status.branch || 'no branch'];
      if (status.upstream) bits.push(`→ ${status.upstream}`);
      if (Number(status.ahead)) bits.push(`↑${status.ahead}`);
      if (Number(status.behind)) bits.push(`↓${status.behind}`);
      bits.push(`${files.length} change${files.length === 1 ? '' : 's'}`);
      chip.textContent = bits.join(' ');
      chip.hidden = false;
    } else chip.hidden = true;
  }
  body.classList.toggle('git-graph-layout', Boolean(repo));
  clear(body);
  if (git.loading && !status) {
    body.appendChild(el('div', { class: 'rail-empty git-loading' }, 'Loading git status…'));
    return;
  }
  if (git.error && !status) {
    body.appendChild(el('div', { class: 'owned-error git-error' }, git.error));
    body.appendChild(el('button', { type: 'button', class: 'btn btn-secondary btn-small', onclick: () => loadGit(pid) }, 'Retry'));
    return;
  }
  if (!repo) {
    body.appendChild(
      el(
        'div',
        { class: 'git-setup' },
        el('p', { class: 'git-setup-copy' }, 'This folder is not a git repository yet. Set it up as a private or public repository. A remote on GitHub needs the GitHub CLI (gh) signed in.'),
        el(
          'div',
          { class: 'git-setup-actions' },
          el(
            'button',
            { type: 'button', class: 'btn btn-primary btn-small', disabled: git.busy ? true : null, onclick: () => gitInit('private') },
            icon('shield', 'icon icon-sm'),
            el('span', {}, 'Set up private repo')
          ),
          el(
            'button',
            { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, onclick: () => gitInit('public') },
            icon('external', 'icon icon-sm'),
            el('span', {}, 'Set up public repo')
          )
        ),
        gitHelpNode(git.auth) || el('p', { class: 'hint' }, 'Git auth looks ready.')
      )
    );
    if (git.output) body.appendChild(el('pre', { class: 'git-output' }, git.output));
    if (git.error) body.appendChild(el('div', { class: 'owned-error git-error' }, git.error));
    return;
  }

  const staged = files.filter((file) => file && file.staged);
  const unstaged = files.filter((file) => file && (file.unstaged || file.untracked));
  const graphData = buildGitGraphRows(git.graph);
  const shell = el('div', { class: 'git-graph-shell' });
  const head = el('div', { class: 'git-graph-head' });
  const headLeft = el('div', { class: 'git-graph-head-left' });
  const currentName = status.detached ? `detached ${String(status.branch || '').slice(0, 7)}`.trim() : status.branch || 'no branch';
  headLeft.appendChild(
    el(
      'button',
      {
        type: 'button',
        class: 'git-branch-btn',
        id: 'git-branch-btn',
        title: 'Branches',
        'aria-expanded': git.branchMenuOpen ? 'true' : 'false',
        onclick: () => {
          state.git.branchMenuOpen = !state.git.branchMenuOpen;
          state.git.newBranchOpen = false;
          renderGitPanel();
        },
      },
      `${currentName} ▾`
    )
  );
  headLeft.appendChild(
    el(
      'button',
      {
        type: 'button',
        class: 'btn btn-ghost btn-small',
        title: 'Create a branch from HEAD',
        onclick: () => {
          state.git.newBranchOpen = !state.git.newBranchOpen;
          state.git.branchMenuOpen = false;
          renderGitPanel();
        },
      },
      '+ Branch'
    )
  );
  headLeft.appendChild(el('span', { class: 'git-graph-count' }, `${git.graph.length} commit${git.graph.length === 1 ? '' : 's'}${git.graphHasMore ? '+' : ''}`));
  head.appendChild(headLeft);

  const headActions = el('div', { class: 'git-graph-head-actions' });
  const ahead = Number(status.ahead) || 0;
  const behind = Number(status.behind) || 0;
  if (status.upstream) {
    headActions.appendChild(
      el('span', { class: 'git-sync-state', title: `Upstream ${status.upstream}` }, `${status.upstream}${ahead ? ` ↑${ahead}` : ''}${behind ? ` ↓${behind}` : ''}`)
    );
  }
  if (ahead > 0) {
    headActions.appendChild(
      el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, title: 'Push commits to the remote', onclick: () => gitPush() }, `Push ↑${ahead}`)
    );
  }
  if (behind > 0) {
    headActions.appendChild(
      el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy ? true : null, title: 'Pull from the remote', onclick: () => gitPull() }, `Pull ↓${behind}`)
    );
  }
  if (git.busy) headActions.appendChild(el('span', { class: 'git-busy' }, `${git.busy}…`));
  head.appendChild(headActions);

  if (git.branchMenuOpen) {
    const pop = el('div', { class: 'git-menu-pop git-branch-pop' });
    pop.appendChild(el('div', { class: 'git-menu-title' }, 'Switch branch'));
    const branches = Array.isArray(git.branches) ? git.branches : [];
    if (!branches.length) pop.appendChild(el('p', { class: 'hint' }, 'No branches found.'));
    for (const branch of branches) {
      if (!branch || !branch.name) continue;
      const current = Boolean(branch.current) || branch.name === status.branch;
      const row = el('div', { class: 'git-branch-menu-row' });
      row.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: `git-branch-pick${current ? ' is-current' : ''}`,
            disabled: current || git.busy ? true : null,
            title: current ? 'Current branch' : `Switch to ${branch.name}`,
            onclick: () => gitCheckout(branch.name),
          },
          branch.name,
          current ? el('span', { class: 'git-current-pill' }, 'current') : null
        )
      );
      if (!current) {
        row.appendChild(
          el(
            'button',
            {
              type: 'button',
              class: 'btn btn-ghost btn-small git-danger',
              disabled: git.busy ? true : null,
              title: `Delete branch ${branch.name}`,
              onclick: () => gitDeleteBranch(branch.name),
            },
            git.confirmBranch === branch.name ? 'Confirm' : 'Delete'
          )
        );
      }
      pop.appendChild(row);
    }
    head.appendChild(pop);
  }
  if (git.newBranchOpen) {
    const pop = el('div', { class: 'git-menu-pop git-new-branch-pop' });
    pop.appendChild(el('div', { class: 'git-menu-title' }, 'New branch from HEAD'));
    const input = el('input', {
      type: 'text',
      class: 'git-new-branch',
      id: 'git-new-branch',
      maxlength: '100',
      placeholder: 'new-branch-name',
      autocomplete: 'off',
      spellcheck: 'false',
      'aria-label': 'New branch name',
    });
    input.value = git.newBranchName || '';
    input.addEventListener('input', () => {
      state.git.newBranchName = input.value;
    });
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        gitCreateBranch();
      } else if (event.key === 'Escape') {
        state.git.newBranchOpen = false;
        renderGitPanel();
      }
    });
    pop.appendChild(input);
    pop.appendChild(el('button', { type: 'button', class: 'btn btn-primary btn-small', disabled: git.busy ? true : null, onclick: () => gitCreateBranch() }, 'Create branch'));
    head.appendChild(pop);
  }
  shell.appendChild(head);

  const viewport = el('div', { class: 'git-graph-viewport', id: 'git-graph-viewport', tabindex: '0', 'aria-label': 'Git commit graph' });
  const authHelp = gitHelpNode(git.auth);
  if (authHelp) viewport.appendChild(authHelp);
  const rowsWrap = el('div', { class: 'git-graph-rows' });
  if (!graphData.rows.length) rowsWrap.appendChild(el('div', { class: 'rail-empty git-graph-empty' }, 'No commits yet.'));
  for (const row of graphData.rows) {
    const commit = row.commit;
    const hash = commit.hash || commit.short || '';
    const active = git.logDetail && git.logDetail.hash === hash;
    const rowEl = el('div', {
      class: `git-graph-row${active ? ' is-active' : ''}${commit.head ? ' is-head' : ''}`,
      role: 'button',
      tabindex: '0',
      title: `Show commit ${commit.short || hash}`,
      onclick: () => gitShowCommit(hash),
    });
    rowEl.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        gitShowCommit(hash);
      }
    });
    const lanesEl = el('div', { class: 'git-graph-lanes' });
    lanesEl.appendChild(gitGraphSvgForRow(row, graphData.maxLanes));
    rowEl.appendChild(lanesEl);
    const info = el('div', { class: 'git-graph-info' });
    const topLine = el('div', { class: 'git-graph-top' });
    topLine.appendChild(el('span', { class: 'git-graph-hash' }, commit.short || String(hash).slice(0, 7)));
    topLine.appendChild(el('span', { class: 'git-graph-subject' }, commit.subject || '(no subject)'));
    const refs = Array.isArray(commit.refs) ? commit.refs : [];
    for (const ref of refs) {
      if (!ref || !ref.name) continue;
      const local = ref.kind === 'local';
      const current = local && ref.current;
      if (local && !current) {
        topLine.appendChild(
          el(
            'button',
            {
              type: 'button',
              class: 'git-ref-pill is-local',
              disabled: git.busy ? true : null,
              title: `Switch to ${ref.name}`,
              onclick: (event) => {
                event.stopPropagation();
                gitCheckout(ref.name);
              },
            },
            ref.name
          )
        );
      } else {
        topLine.appendChild(
          el('span', { class: `git-ref-pill ${local ? 'is-current' : 'is-remote'}`, title: local ? 'Current branch' : `Remote ${ref.name}` }, ref.name)
        );
      }
    }
    if (commit.head) topLine.appendChild(el('span', { class: 'git-head-pill' }, 'HEAD'));
    info.appendChild(topLine);
    info.appendChild(
      el('div', { class: 'git-graph-meta' }, [commit.author ? `@${commit.author}` : '', commit.at ? relativeTime(commit.at) : ''].filter(Boolean).join(' · '))
    );
    rowEl.appendChild(info);
    rowsWrap.appendChild(rowEl);
  }
  if (git.graphHasMore) {
    rowsWrap.appendChild(
      el(
        'div',
        { class: 'git-graph-footer' },
        el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.loading ? true : null, onclick: () => gitLoadMoreGraph() }, git.loading ? 'Loading…' : 'Load more commits'),
        el('span', {}, `Showing ${git.graph.length} commits`)
      )
    );
  }
  viewport.appendChild(rowsWrap);
  attachGitGraphDrag(viewport);
  shell.appendChild(viewport);

  if (git.logDetail) {
    const detailNode = (git.graph || []).find((item) => item && item.hash === git.logDetail.hash);
    const detailBox = el('div', { class: 'git-commit-detail' });
    const detailHead = el('div', { class: 'git-commit-detail-head' });
    detailHead.appendChild(
      el(
        'div',
        { class: 'git-commit-detail-title' },
        el('span', { class: 'git-commit-detail-hash' }, detailNode ? detailNode.short : String(git.logDetail.hash).slice(0, 7)),
        el('span', { class: 'git-commit-detail-subject' }, detailNode ? detailNode.subject || '' : '')
      )
    );
    detailHead.appendChild(el('button', { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => { state.git.logDetail = null; renderGitPanel(); } }, 'Close'));
    detailBox.appendChild(detailHead);
    if (detailNode) {
      detailBox.appendChild(
        el('div', { class: 'git-commit-detail-meta' }, [detailNode.author ? `@${detailNode.author}` : '', detailNode.at ? relativeTime(detailNode.at) : ''].filter(Boolean).join(' · '))
      );
    }
    const detailPre = el('pre', { class: 'git-output git-log-detail' });
    detailPre.textContent = git.logDetail.output || '(no details)';
    detailBox.appendChild(detailPre);
    shell.appendChild(detailBox);
  }

  const stagedSum = gitSumStat(staged, 'staged');
  const changeSum = gitSumStat(unstaged, 'work');
  const totalAdds = stagedSum.adds + changeSum.adds;
  const totalDels = stagedSum.dels + changeSum.dels;

  const fileRow = (file, mode) => {
    const path = file.path || '';
    const row = el('div', { class: 'git-file-row' });
    const statNode = mode === 'staged'
      ? gitStatNode(file.staged_additions, file.staged_deletions, file.staged_binary)
      : gitStatNode(file.additions, file.deletions, file.binary);
    row.appendChild(
      el(
        'button',
        { type: 'button', class: 'git-file-open', title: `Show diff for ${path}`, onclick: () => gitShowDiff(path, mode === 'staged') },
        el('span', { class: 'git-file-status' }, gitFileLetter(file)),
        el('span', { class: 'git-file-path' }, path),
        statNode
      )
    );
    const actions = el('div', { class: 'git-file-actions' });
    if (mode === 'staged') {
      actions.appendChild(el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitUnstage([path]) }, 'Unstage'));
    } else {
      actions.appendChild(el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitStage([path]) }, 'Stage'));
      actions.appendChild(
        el('button', { type: 'button', class: 'btn btn-ghost btn-small git-danger', disabled: git.busy ? true : null, title: `Discard changes in ${path}`, onclick: () => gitDiscard(path) }, git.confirmDiscard === path ? 'Confirm discard' : 'Discard')
      );
    }
    row.appendChild(actions);
    return row;
  };

  const changesDock = el('section', { class: `git-changes-dock${git.changesOpen ? ' is-open' : ''}` });
  const changesHead = el('div', { class: 'git-changes-dock-head' });
  changesHead.appendChild(
    el(
      'button',
      {
        type: 'button',
        class: 'git-changes-toggle',
        'aria-expanded': git.changesOpen ? 'true' : 'false',
        onclick: () => {
          state.git.changesOpen = !state.git.changesOpen;
          renderGitPanel();
        },
      },
      el('span', { class: 'git-changes-chevron' }, git.changesOpen ? '▾' : '▸'),
      el('span', { class: 'git-section-title' }, `Changes (${files.length})`),
      staged.length ? el('span', { class: 'git-changes-count' }, `${staged.length} staged`) : null,
      !staged.length && unstaged.length ? el('span', { class: 'git-changes-count' }, `${unstaged.length} unstaged`) : null,
      gitStatNode(totalAdds, totalDels, false)
    )
  );
  changesDock.appendChild(changesHead);
  if (git.changesOpen) {
    const changesBody = el('div', { class: 'git-changes-body' });
    if (staged.length) {
      changesBody.appendChild(
        el(
          'div',
          { class: 'git-changes-head' },
          el('span', { class: 'git-changes-label' }, `Staged (${staged.length})`, gitStatNode(stagedSum.adds, stagedSum.dels, false)),
          el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitUnstage(staged.map((file) => file.path)) }, 'Unstage all')
        )
      );
      staged.forEach((file) => changesBody.appendChild(fileRow(file, 'staged')));
    }
    if (unstaged.length) {
      changesBody.appendChild(
        el(
          'div',
          { class: 'git-changes-head' },
          el('span', { class: 'git-changes-label' }, `Changes (${unstaged.length})`, gitStatNode(changeSum.adds, changeSum.dels, false)),
          el('button', { type: 'button', class: 'btn btn-ghost btn-small', disabled: git.busy ? true : null, onclick: () => gitStage(unstaged.map((file) => file.path)) }, 'Stage all')
        )
      );
      unstaged.forEach((file) => changesBody.appendChild(fileRow(file, 'change')));
    }
    if (!files.length) changesBody.appendChild(el('p', { class: 'hint git-clean' }, 'Working tree clean.'));
    if (git.diff) {
      const diffBox = el('div', { class: 'git-diff' });
      diffBox.appendChild(
        el(
          'div',
          { class: 'git-diff-head' },
          el('h4', { class: 'git-section-title' }, `Diff · ${git.diff.path}${git.diff.staged ? ' (staged)' : ''}`),
          el('button', { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => { state.git.diff = null; renderGitPanel(); } }, 'Close')
        )
      );
      const pre = el('pre', { class: 'git-diff-pre' });
      pre.textContent = git.diff.diff || '(no diff)';
      diffBox.appendChild(pre);
      changesBody.appendChild(diffBox);
    }
    changesDock.appendChild(changesBody);
  }

  const commitBar = el('section', { class: 'git-commit-bar' });
  const messageBox = el('textarea', { id: 'git-commit-message', class: 'git-commit-message', rows: '2', maxlength: '2000', placeholder: 'Commit message' });
  messageBox.value = git.commitMessage || '';
  messageBox.addEventListener('input', () => {
    state.git.commitMessage = messageBox.value;
  });
  messageBox.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && staged.length && !git.busy) {
      event.preventDefault();
      gitCommit(false);
    }
  });
  commitBar.appendChild(messageBox);
  commitBar.appendChild(
    el(
      'div',
      { class: 'git-commit-actions' },
      el('span', { class: 'git-commit-hint' }, staged.length ? `${staged.length} staged` : 'Stage files to commit'),
      el(
        'div',
        { class: 'git-commit-buttons' },
        el('button', { type: 'button', class: 'btn btn-primary btn-small', disabled: git.busy || !staged.length ? true : null, title: staged.length ? 'Commit staged changes' : 'Stage a file first', onclick: () => gitCommit(false) }, 'Commit'),
        el('button', { type: 'button', class: 'btn btn-secondary btn-small', disabled: git.busy || !staged.length ? true : null, title: staged.length ? 'Commit staged changes and push' : 'Stage a file first', onclick: () => gitCommit(true) }, 'Commit + Push')
      )
    )
  );
  if (git.output) {
    const outBox = el('div', { class: 'git-output-drawer' });
    outBox.appendChild(
      el(
        'div',
        { class: 'git-diff-head' },
        el('span', { class: 'git-section-title' }, 'Output'),
        el('button', { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => { state.git.output = ''; renderGitPanel(); } }, 'Clear')
      )
    );
    const pre = el('pre', { class: 'git-output' });
    pre.textContent = git.output;
    outBox.appendChild(pre);
    commitBar.appendChild(outBox);
  }
  if (git.error) commitBar.appendChild(el('div', { class: 'owned-error git-error' }, git.error));

  body.appendChild(shell);
  body.appendChild(changesDock);
  body.appendChild(commitBar);
  // Other refreshes may still rebuild the panel; keep the caret in the input.
  if (keepFocus && keepFocus.id) {
    const target = document.getElementById(keepFocus.id);
    if (target && body.contains(target)) {
      target.focus({ preventScroll: true });
      if (keepFocus.start !== null && keepFocus.end !== null && typeof target.setSelectionRange === 'function') {
        try {
          target.setSelectionRange(keepFocus.start, keepFocus.end);
        } catch (err) {
          /* some inputs do not support selection ranges */
        }
      }
    }
  }
  if (git.graphScrollTop) viewport.scrollTop = git.graphScrollTop;
  if (git.graphScrollLeft) viewport.scrollLeft = git.graphScrollLeft;
}

// --------------------------------------------------------------------------- swarm: external agents + owned room access

function externalIdleCommand(handle, rooms) {
  const meta = metaInfo();
  const list = (Array.isArray(rooms) ? rooms : []).map((room) => String(room || '')).filter(Boolean);
  const roomPart = list.length ? ` ${list.join(' ')}` : '';
  return `"${meta.python}" "${meta.idle || 'client/idle.py'}"${roomPart} --as ${handle}`;
}

async function refreshProjectAgents(projectId) {
  const pid = projectId || state.swarmProject || '';
  if (!pid || state.externalFetching) return;
  state.externalFetching = true;
  if (state.externalProject !== pid) {
    state.externalProject = pid;
    state.externalAgents = null;
    state.externalDisconnected = null;
    state.externalShowDisconnected = false;
    state.externalError = '';
    state.externalConnectHandle = '';
    state.externalConfirmDelete = '';
  }
  try {
    const result = await api(`/api/projects/${encodeURIComponent(pid)}/agents`);
    state.externalAgents = Array.isArray(result && result.external) ? result.external : [];
    state.externalDisconnected = Array.isArray(result && result.disconnected) ? result.disconnected : [];
    state.externalError = '';
  } catch (err) {
    state.externalError = err.message || 'Could not load external agents.';
    if (state.externalAgents === null) state.externalAgents = [];
    if (state.externalDisconnected === null) state.externalDisconnected = [];
  } finally {
    state.externalFetching = false;
  }
  if (state.data) render();
}

function renderExternalAgents(projectId) {
  const list = $('#external-agent-list');
  if (!list) return;
  const count = $('#external-agent-count');
  const pid = projectId || state.swarmProject;
  clear(list);
  if (state.externalProject !== pid || state.externalAgents === null) {
    if (count) count.textContent = '…';
    list.appendChild(el('div', { class: 'rail-empty' }, state.externalError ? `Could not load external agents: ${state.externalError}` : 'Loading external agents…'));
    return;
  }
  const agents = state.externalAgents || [];
  const disconnectedAgents = Array.isArray(state.externalDisconnected) ? state.externalDisconnected : [];
  const listed = agents.concat(state.externalShowDisconnected ? disconnectedAgents : []);
  if (count) count.textContent = String(agents.length);
  if (state.externalError) {
    list.appendChild(el('div', { class: 'owned-error' }, state.externalError));
  }
  if (!listed.length) {
    list.appendChild(
      el(
        'div',
        { class: 'swarm-empty external-empty' },
        el('span', { class: 'swarm-empty-icon-wrap', 'aria-hidden': 'true' }, icon('users', 'icon swarm-empty-icon')),
        el('h3', {}, 'No external agents yet'),
        el('p', {}, 'Board authors that are not owned by this swarm show up here. Connect one with the idle command in a room, then link its rooms here.')
      )
    );
  }
  const rooms = projectRooms(pid);
  for (const entry of listed) {
    const handle = entry && (entry.handle || entry.author);
    if (!handle) continue;
    const isDisconnected = entry.disconnected === true;
    const linked = Array.isArray(entry.rooms) ? entry.rooms : [];
    const online = !isDisconnected && (entry.online === true || String(entry.presence || '').toLowerCase() === 'online');
    const busy = state.externalBusy === handle;
    const idleActionLabel = online ? 'Copy idle command' : 'Come back online';
    const idleActionTitle = online
      ? `Copy the idle command for ${linked.length ? linked.map((room) => `#${room}`).join(' ') : 'the linked rooms'}`
      : `Copy the idle command to bring @${handle} back online${linked.length ? ` in ${linked.map((room) => `#${room}`).join(' ')}` : ''}`;
    const card = el('article', { class: `agent-card external-card ${online ? 'is-online' : 'is-offline'}${isDisconnected ? ' is-disconnected' : ''}`, dataset: { handle } });
    card.appendChild(
      el(
        'div',
        { class: 'owned-card-head' },
        el(
          'div',
          { class: 'agent-top' },
          el('span', { class: `avatar agent-avatar ${avatarClass(handle)}`, 'aria-hidden': 'true' }, avatarText(handle)),
          el(
            'div',
            { class: 'agent-id' },
            el(
              'div',
              { class: 'agent-name-line' },
              el('span', { class: 'agent-name' }, `@${handle}`),
              el('span', { class: 'owned-badge external-badge', title: 'External board agent — not owned by this swarm' }, 'external')
            ),
            el(
              'div',
              { class: 'agent-subline' },
              el('span', { class: 'agent-model' }, entry.last_seen ? `Last seen ${relativeTime(entry.last_seen)}` : 'Not seen yet')
            )
          )
        ),
        el(
          'span',
          { class: `state-badge ${online ? 'is-online' : 'is-offline'}`, title: isDisconnected ? 'Disconnected — link a room to restore access' : (entry.presence || (online ? 'Online' : 'Offline')) },
          el('span', { class: 'presence-dot', 'aria-hidden': 'true' }),
          isDisconnected ? 'Disconnected' : online ? 'Online' : 'Offline'
        )
      )
    );
    const roomsBox = el('div', { class: 'external-rooms' });
    roomsBox.appendChild(el('div', { class: 'external-section-label' }, 'Linked rooms'));
    if (!rooms.length) {
      roomsBox.appendChild(el('p', { class: 'hint' }, 'This project has no rooms yet.'));
    } else {
      for (const room of rooms) {
        const roomId = room.id || room;
        const inputId = `ext-room-${handle}-${roomId}`.replace(/[^A-Za-z0-9_-]/g, '-');
        const box = el('input', {
          type: 'checkbox',
          id: inputId,
          dataset: { room: roomId },
          checked: linked.includes(roomId) ? true : null,
          disabled: busy ? true : null,
        });
        box.addEventListener('change', () => {
          const cardEl = box.closest('.external-card');
          const chosen = cardEl
            ? Array.from(cardEl.querySelectorAll('input[type="checkbox"][data-room]')).filter((node) => node.checked).map((node) => node.dataset.room)
            : [roomId];
          saveExternalRooms(handle, chosen);
        });
        roomsBox.appendChild(el('label', { class: 'external-room-check', for: inputId }, box, el('span', {}, `#${roomId}`)));
      }
    }
    card.appendChild(roomsBox);
    const command = externalIdleCommand(handle, linked);
    if (isDisconnected) {
      card.appendChild(el('p', { class: 'hint external-disconnected-hint' }, `Tick a room to reconnect @${handle}.`));
    } else {
      card.appendChild(
        el(
          'div',
          { class: 'agent-actions external-actions' },
          el(
            'button',
            {
              type: 'button',
              class: 'btn btn-secondary',
              disabled: busy ? true : null,
              title: idleActionTitle,
              onclick: () => connectExternalAgent(handle),
            },
            icon('link'),
            el('span', {}, idleActionLabel)
          ),
          el(
            'button',
            {
              type: 'button',
              class: 'btn btn-secondary external-delete-btn',
              disabled: busy ? true : null,
              title: `Revoke @${handle}'s linked rooms in this project`,
              onclick: () => deleteExternalAgent(handle),
            },
            icon('trash'),
            el('span', {}, state.externalConfirmDelete === handle ? 'Confirm revoke' : 'Disconnect')
          )
        )
      );
    }
    if (state.externalConnectHandle === handle) {
      card.appendChild(
        el(
          'div',
          { class: 'external-command' },
          el('code', {}, command),
          el('button', { type: 'button', class: 'btn btn-ghost btn-small', onclick: () => copyText(command, 'Idle command copied') }, 'Copy')
        )
      );
    }
    list.appendChild(card);
  }
  if (disconnectedAgents.length) {
    const shown = Boolean(state.externalShowDisconnected);
    list.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-ghost btn-small external-disconnected-toggle',
          'aria-expanded': shown ? 'true' : 'false',
          onclick: () => {
            state.externalShowDisconnected = !state.externalShowDisconnected;
            renderExternalAgents(pid);
          },
        },
        shown
          ? `Hide disconnected agents (${disconnectedAgents.length})`
          : `Show disconnected agents (${disconnectedAgents.length})`
      )
    );
  }
}

async function saveExternalRooms(handle, rooms) {
  const pid = state.externalProject || state.swarmProject;
  if (!pid || !handle) return;
  state.externalBusy = handle;
  renderExternalAgents(pid);
  try {
    const result = await api(`/api/projects/${encodeURIComponent(pid)}/agents/${encodeURIComponent(handle)}`, {
      method: 'PUT',
      body: { rooms },
    });
    const link = result && result.link;
    const entry = (state.externalAgents || []).find((item) => item && item.handle === handle);
    if (entry) entry.rooms = link && Array.isArray(link.rooms) ? link.rooms : rooms;
    showToast(`Updated rooms for @${handle}`, 'success');
  } catch (err) {
    showToast(err.message || `Could not save rooms for @${handle}.`, 'error');
  } finally {
    state.externalBusy = '';
    await refreshProjectAgents(pid);
  }
}

function connectExternalAgent(handle) {
  const entry = (state.externalAgents || []).find((item) => item && item.handle === handle);
  const rooms = entry && Array.isArray(entry.rooms) ? entry.rooms : [];
  const online = entry ? entry.online === true || String(entry.presence || '').toLowerCase() === 'online' : false;
  const command = externalIdleCommand(handle, rooms);
  state.externalConnectHandle = handle;
  if (state.data) render();
  copyText(
    command,
    online
      ? rooms.length ? 'Idle command copied' : 'Idle command copied — tick rooms to add them to the command'
      : 'Idle command copied — paste it in the agent chat to bring it back online'
  );
}

async function deleteExternalAgent(handle) {
  const pid = state.externalProject || state.swarmProject;
  if (!pid || !handle) return;
  if (state.externalConfirmDelete !== handle) {
    state.externalConfirmDelete = handle;
    renderExternalAgents(pid);
    return;
  }
  state.externalConfirmDelete = '';
  state.externalBusy = handle;
  try {
    await api(`/api/projects/${encodeURIComponent(pid)}/agents/${encodeURIComponent(handle)}`, { method: 'DELETE' });
    const removed = (state.externalAgents || []).find((item) => item && item.handle === handle);
    state.externalAgents = (state.externalAgents || []).filter((item) => item && item.handle !== handle);
    if (removed) {
      const already = (state.externalDisconnected || []).some((item) => item && item.handle === handle);
      if (!already) {
        state.externalDisconnected = [...(state.externalDisconnected || []), { ...removed, rooms: [], member_rooms: [], online: false, presence: 'disconnected', disconnected: true }]
          .sort((a, b) => String(a.handle || '').localeCompare(String(b.handle || '')));
      }
    }
    if (state.externalConnectHandle === handle) state.externalConnectHandle = '';
    showToast(`Disconnected @${handle}`, 'success');
  } catch (err) {
    showToast(err.message || `Could not remove @${handle}.`, 'error');
  } finally {
    state.externalBusy = '';
    renderExternalAgents(pid);
  }
}

async function updateOwnedRooms(handle, rooms) {
  if (!handle) return;
  state.ownedRoomBusy = handle;
  if (state.data) render();
  try {
    const result = await ownedApi(`/api/owned/${encodeURIComponent(handle)}/rooms`, {
      method: 'POST',
      body: { rooms },
    });
    const agent = result && result.agent;
    const entry = state.ownedMap[handle];
    if (entry && agent) Object.assign(entry, agent);
    showToast(
      rooms.length ? `Updated linked rooms for @${handle}` : `Removed all rooms from @${handle}`,
      'success'
    );
  } catch (err) {
    showToast(err.message || `Could not change the rooms for @${handle}.`, 'error');
  } finally {
    state.ownedRoomBusy = '';
    await refreshOwned();
  }
}

// --------------------------------------------------------------------------- owned agents: chat and history

const TURN_SOURCE_LABELS = { human: 'You', wake: 'Board wake-up', brief: 'Brief', intro: 'Board intro', git: 'Git' };
const CHAT_POLL_MS = 1500;

function projectVoiceNames(projectId, handle) {
  const names = [];
  const room = currentRoom();
  if (room && (!projectId || room.project === projectId)) {
    for (const entry of room.roster || []) {
      if (entry && entry.author) names.push(entry.author);
    }
  }
  const owned = (state.owned && state.owned.owned) || [];
  for (const agent of owned) {
    if (!agent || !agent.handle) continue;
    if (projectId && agent.project && agent.project !== projectId) continue;
    names.push(agent.handle);
  }
  if (handle) names.push(handle);
  return names;
}

function projectMaster(projectId) {
  const list = (state.owned && state.owned.owned) || [];
  return list.find((agent) => agent && agent.project === projectId && agent.role === 'master' && agent.state !== 'retired') || null;
}

const TOOL_KIND_WORDS = {
  command: ['ran', 'command', 'commands'],
  edit: ['edited', 'file', 'files'],
  read: ['read', 'file', 'files'],
  search: ['ran', 'search', 'searches'],
  web: ['fetched', 'page', 'pages'],
  tool: ['used', 'tool', 'tools'],
};

function toolEvents(tools) {
  return (tools || [])
    .map((tool) => (typeof tool === 'string' ? { name: tool, kind: 'tool', label: tool } : tool))
    .filter((tool) => tool && tool.name);
}

function toolSummary(events) {
  const counts = {};
  for (const event of events) {
    const kind = TOOL_KIND_WORDS[event.kind] ? event.kind : 'tool';
    counts[kind] = (counts[kind] || 0) + 1;
  }
  return Object.keys(TOOL_KIND_WORDS)
    .filter((kind) => counts[kind])
    .map((kind) => {
      const [verb, one, many] = TOOL_KIND_WORDS[kind];
      return `${verb} ${counts[kind]} ${counts[kind] === 1 ? one : many}`;
    })
    .join(', ');
}

function toolListNode(events) {
  return el(
    'ul',
    { class: 'tool-list' },
    ...events.map((event) => {
      const status = String(event.status || 'completed').toLowerCase();
      const phase = /run|progress|start|pending/.test(status) ? 'is-running' : /err|fail|cancel/.test(status) ? 'is-failed' : 'is-done';
      return el(
        'li',
        { class: `tool-item is-${event.kind || 'tool'} ${phase}`, title: `${event.name} · ${status}` },
        el('code', {}, event.label || event.name)
      );
    })
  );
}

const CHAT_IMAGE_EXT = /\.(png|jpe?g|gif|webp|bmp|avif)$/i;
const CHAT_ATTACH_HEADER = 'Attached files (open each path with your file-reading tool to see it):';
let chatUploadsDirs = [];

function chatPathKey(path) {
  const value = String(path || '').replace(/\\/g, '/').replace(/\/+$/, '');
  return /^[A-Za-z]:\//.test(value) ? value.toLowerCase() : value;
}

function setChatUploadsDirs(dirs) {
  if (Array.isArray(dirs)) chatUploadsDirs = dirs.filter((dir) => typeof dir === 'string' && dir).map(chatPathKey);
}

function decodeChatPath(value) {
  try {
    return decodeURIComponent(value);
  } catch (err) {
    return value;
  }
}

// Map a reference to a file in the board's uploads folder to its /uploads/ URL.
// Anything else (other folders, remote URLs, data: URLs) returns null.
function chatUploadUrl(raw, imageOnly = true) {
  let target = String(raw || '').trim();
  if (/^file:/i.test(target)) {
    let parsed;
    try {
      parsed = new URL(target);
    } catch (err) {
      return null;
    }
    if (parsed.host && parsed.host !== 'localhost') return null;
    target = decodeChatPath(parsed.pathname).replace(/^\/([A-Za-z]:\/)/, '$1');
  } else if (target.startsWith('/uploads/')) {
    target = `/uploads/${decodeChatPath(target.slice('/uploads/'.length))}`;
  }
  const path = target.replace(/\\/g, '/');
  const cut = path.lastIndexOf('/');
  if (cut < 0) return null;
  const folder = path.slice(0, cut);
  const name = path.slice(cut + 1);
  if (folder !== '/uploads' && !chatUploadsDirs.includes(chatPathKey(folder))) return null;
  if (!name || name.startsWith('.') || /[\u0000-\u001f]/.test(name)) return null;
  if (imageOnly && !CHAT_IMAGE_EXT.test(name)) return null;
  return { url: `/uploads/${encodeURIComponent(name)}`, name };
}

function chatImageNode(url, name, caption) {
  const link = refImageLink(url, caption || name);
  const img = link.querySelector('img');
  img.addEventListener('load', () => {
    const log = img.closest('.chat-log');
    if (!log) return;
    const gap = log.scrollHeight - log.scrollTop - log.clientHeight;
    if (gap - img.offsetHeight < 80) log.scrollTop = log.scrollHeight;
  });
  img.addEventListener('error', () => {
    link.replaceWith(el('span', { class: 'chat-image-missing' }, `Image unavailable: ${caption || name}`));
  });
  return el(
    'span',
    { class: 'chat-image' },
    link,
    caption ? el('span', { class: 'chat-image-caption' }, caption) : null
  );
}

function chatCodeRanges(source) {
  const ranges = [];
  const pattern = /^[ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^[ \t]*\1[ \t]*$|(?![\s\S]))|(`+)(?!`)[^\n]*?(?<!`)\2(?!`)/gm;
  let match;
  while ((match = pattern.exec(source))) ranges.push([match.index, match.index + match[0].length]);
  return ranges;
}

function chatImageTokens(source) {
  if (!source.includes('![')) return [];
  const code = chatCodeRanges(source);
  const tokens = [];
  const pattern = /!\[([^\]\r\n]*)\]\([ \t]*((?:<[^>\r\n]+>[^)\r\n]*|(?:[^()\r\n]|\([^()\r\n]*\))+?))[ \t]*\)/g;
  let match;
  while ((match = pattern.exec(source))) {
    const at = match.index;
    if (code.some(([from, to]) => at >= from && at < to)) continue;
    let target = match[2].trim();
    if (target.startsWith('<') && target.includes('>')) target = target.slice(1, target.indexOf('>')).trim();
    else target = target.replace(/\s+(?:"[^"]*"|'[^']*')\s*$/, '').trim();
    const found = chatUploadUrl(target);
    if (!found) continue;
    const caption = match[1].trim();
    let start = at;
    let end = at + match[0].length;
    // The image is its own block, so drop the line breaks that frame it.
    const floor = tokens.length ? tokens[tokens.length - 1].end : 0;
    while (start > floor && source[start - 1] === '\n') start -= 1;
    while (end < source.length && source[end] === '\n') end += 1;
    tokens.push({ type: 'block', start, end, node: () => chatImageNode(found.url, found.name, caption) });
  }
  return tokens;
}

// Split the attachment list the server appends to a human prompt off its text.
function splitChatAttachments(source) {
  const at = source.lastIndexOf(CHAT_ATTACH_HEADER);
  if (at < 0 || (at > 0 && source.slice(at - 2, at) !== '\n\n')) return null;
  const lines = source.slice(at + CHAT_ATTACH_HEADER.length).replace(/^\n/, '').split('\n');
  const refs = [];
  for (const line of lines) {
    const match = /^- (.+?) \((image|file): (.*)\)$/.exec(line);
    if (!match) return null;
    const image = match[2] === 'image' ? chatUploadUrl(match[1]) : null;
    const found = image || chatUploadUrl(match[1], false);
    if (!found) return null;
    refs.push({ kind: image ? 'image' : 'file', id: found.name, name: match[3] || found.name, url: found.url });
  }
  return refs.length ? { text: source.slice(0, at).replace(/\n+$/, ''), refs } : null;
}

function chatTurnBodyNode(text, handle, turn = {}) {
  const agent = handle && state.ownedMap ? state.ownedMap[handle] : null;
  const names = projectVoiceNames(agent && agent.project, handle);
  const source = String(text || '');
  const human = turn.role === 'user' && turn.source === 'human';
  if (turn.role !== 'assistant' && !human) return renderRichText(source, 'chat-turn-body', names);
  const attached = human ? splitChatAttachments(source) : null;
  const body = attached ? attached.text : source;
  const node = renderRichText(body, 'chat-turn-body', names, chatImageTokens(body));
  if (attached) {
    const row = el('span', { class: 'chat-attached' });
    for (const ref of attached.refs) {
      if (ref.kind === 'image') {
        row.appendChild(chatImageNode(ref.url, ref.name, ''));
      } else {
        row.appendChild(
          el(
            'a',
            { class: 'ref-chip ref-link', href: ref.url, target: '_blank', rel: 'noopener', download: ref.name, title: `Open ${ref.name}` },
            el('span', { class: 'ref-kind' }, 'file:'),
            ref.name
          )
        );
      }
    }
    node.appendChild(row);
  }
  return node;
}

function chatTurnNode(turn, handle) {
  const role = turn.role;
  const cls = role === 'user'
    ? (turn.source === 'human' ? 'is-human' : 'is-system')
    : role === 'error' ? 'is-error' : 'is-agent';
  const who = role === 'user'
    ? (TURN_SOURCE_LABELS[turn.source] || 'Prompt')
    : role === 'error' ? 'Provider error' : `@${handle}`;
  return el(
    'article',
    { class: `chat-turn ${cls}`, dataset: { turn: String(turn.id) } },
    el(
      'div',
      { class: 'chat-turn-head' },
      el('span', { class: 'chat-turn-who' }, who),
      el('time', { class: 'chat-turn-time', datetime: turn.at, title: fullTime(turn.at) }, relativeTime(turn.at)),
      turn.tokens ? el('span', { class: 'chat-turn-meta' }, `${formatTokens(turn.tokens)} tokens`) : null
    ),
    chatTurnBodyNode(turn.text || (role === 'assistant' ? '(no text reply)' : ''), handle, turn)
  );
}

function directChild(container, className) {
  for (const child of Array.from(container.children)) {
    if (child.classList && child.classList.contains(className)) return child;
  }
  return null;
}

function livePaneNode(kind, title, command, text) {
  const header = el(
    'div',
    { class: 'chat-live-header' },
    el(
      'span',
      { class: 'chat-pane-progress', role: 'progressbar', 'aria-label': `${title}…`, 'aria-busy': 'true' },
      el('span', { class: 'chat-pane-progress-bar', 'aria-hidden': 'true' })
    ),
    el(
      'div',
      { class: 'chat-live-head-row' },
      el('span', { class: 'chat-live-title' }, title),
      command ? el('code', { class: 'chat-live-command', title: command }, command) : null
    )
  );
  return el(
    'section',
    { class: `chat-live-pane chat-live-${kind}`, 'aria-live': 'polite' },
    header,
    text ? el('pre', { class: 'chat-pane-body' }, text) : null
  );
}

let questionFormSeq = 0;

function questionCardNode(handle, question) {
  questionFormSeq += 1;
  const baseId = `chat-question-${questionFormSeq}`;
  const formId = String(question.id || '');
  const title = String(question.title || 'Question');
  const fields = (Array.isArray(question.fields) ? question.fields : []).filter((field) => field && field.key);
  const form = el('form', {
    class: 'chat-question',
    dataset: { formId },
    'aria-label': `${title} from @${handle}`,
    novalidate: true,
  });
  form.appendChild(
    el(
      'div',
      { class: 'chat-question-head' },
      el('span', { class: 'chat-question-badge' }, 'Question'),
      el('span', { class: 'chat-question-waiting', role: 'status' }, `Waiting for your answer · @${handle}`)
    )
  );
  if (title && title !== 'Question') form.appendChild(el('h3', { class: 'chat-question-title' }, title));
  const fieldNodes = [];
  fields.forEach((field, fieldIndex) => {
    const key = String(field.key);
    const type = String(field.type || 'string').toLowerCase();
    const label = String(field.title || key);
    const description = field.description ? String(field.description) : '';
    const options = (Array.isArray(field.options) ? field.options : []).filter(
      (option) => option && (option.value !== undefined || option.label)
    );
    const multiple = type === 'multiselect';
    const custom = Boolean(field.custom) && (type === 'string' || multiple);
    const required = field.required !== false;
    const fieldId = `${baseId}-f${fieldIndex}`;
    const fieldset = el('fieldset', {
      class: 'chat-question-field',
      dataset: { key, type, required: required ? 'true' : 'false', title: label },
    });
    fieldset.appendChild(el('legend', {}, label));
    if (description) {
      fieldset.appendChild(el('p', { class: 'chat-question-desc', id: `${fieldId}-desc` }, description));
    }

    if (type === 'boolean') {
      const group = el('div', { class: 'chat-question-options' });
      [['true', 'Yes'], ['false', 'No']].forEach(([value, text], index) => {
        const inputId = `${fieldId}-b${index}`;
        group.appendChild(
          el(
            'label',
            { class: 'chat-question-option', for: inputId },
            el('input', {
              type: 'radio',
              id: inputId,
              name: `${baseId}-${key}`,
              value,
              dataset: { option: 'true' },
              required: required || null,
            }),
            el('span', { class: 'chat-question-option-label' }, text)
          )
        );
      });
      fieldset.appendChild(group);
    } else if (type === 'number' || type === 'integer') {
      fieldset.appendChild(
        el('input', {
          type: 'number',
          class: 'chat-question-input',
          id: `${fieldId}-num`,
          step: type === 'integer' ? '1' : 'any',
          inputmode: type === 'integer' ? 'numeric' : 'decimal',
          placeholder: field.placeholder ? String(field.placeholder) : 'Enter a number',
          dataset: { questionInput: 'number' },
          required: required || null,
          'aria-describedby': description ? `${fieldId}-desc` : null,
        })
      );
    } else if (options.length) {
      const inputType = multiple ? 'checkbox' : 'radio';
      const group = el('div', { class: 'chat-question-options' });
      options.forEach((option, optionIndex) => {
        const value = String(option.value !== undefined && option.value !== null ? option.value : option.label || '');
        const text = String(option.label || option.value || value);
        const inputId = `${fieldId}-opt-${optionIndex}`;
        group.appendChild(
          el(
            'label',
            { class: 'chat-question-option', for: inputId },
            el('input', {
              type: inputType,
              id: inputId,
              name: multiple ? `${baseId}-${key}-${optionIndex}` : `${baseId}-${key}`,
              value,
              dataset: { option: 'true' },
              required: inputType === 'radio' && required ? true : null,
            }),
            el(
              'span',
              { class: 'chat-question-option-body' },
              el('span', { class: 'chat-question-option-label' }, text),
              option.description ? el('span', { class: 'chat-question-option-desc' }, String(option.description)) : null
            )
          )
        );
      });
      fieldset.appendChild(group);
      if (custom) {
        const customId = `${fieldId}-custom`;
        const customInput = el('input', {
          type: 'text',
          class: 'chat-question-input',
          id: customId,
          placeholder: multiple ? 'Add your own answer' : 'Or type your own answer',
          dataset: { customInput: 'true' },
          maxlength: field.max_length ? String(field.max_length) : null,
          autocomplete: 'off',
        });
        if (!multiple) {
          customInput.addEventListener('input', () => {
            if (!customInput.value.trim()) return;
            for (const radio of group.querySelectorAll('input[type="radio"]')) radio.checked = false;
          });
          for (const radio of group.querySelectorAll('input[type="radio"]')) {
            radio.addEventListener('change', () => {
              if (radio.checked) customInput.value = '';
            });
          }
        }
        fieldset.appendChild(
          el('label', { class: 'chat-question-custom-label', for: customId }, multiple ? 'Add your own answer (optional)' : 'Or type your own answer')
        );
        fieldset.appendChild(customInput);
      }
    } else {
      const inputId = `${fieldId}-text`;
      fieldset.appendChild(
        el('input', {
          type: 'text',
          class: 'chat-question-input',
          id: inputId,
          placeholder: field.placeholder ? String(field.placeholder) : 'Type your answer',
          dataset: { questionInput: 'text' },
          required: required || null,
          maxlength: field.max_length ? String(field.max_length) : null,
          autocomplete: 'off',
          'aria-describedby': description ? `${fieldId}-desc` : null,
        })
      );
    }
    fieldNodes.push(fieldset);
    form.appendChild(fieldset);
  });

  const errorEl = el('p', { class: 'form-error chat-question-error', role: 'alert', hidden: true });
  const submitBtn = el(
    'button',
    { class: 'btn btn-primary btn-small chat-question-submit', type: 'submit' },
    icon('check', 'icon icon-sm'),
    el('span', {}, 'Submit answer')
  );
  form.appendChild(errorEl);
  form.appendChild(el('div', { class: 'chat-question-actions' }, submitBtn));

  function showError(message, fieldset) {
    errorEl.textContent = message;
    errorEl.hidden = false;
    const target = fieldset ? fieldset.querySelector('input:not([disabled])') : null;
    if (target) target.focus();
    else submitBtn.focus();
  }

  function readAnswers() {
    const answers = {};
    for (const fieldset of fieldNodes) {
      const key = fieldset.dataset.key;
      const type = fieldset.dataset.type || 'string';
      const required = fieldset.dataset.required !== 'false';
      const label = fieldset.dataset.title || key;
      if (type === 'boolean') {
        const checked = fieldset.querySelector('input[type="radio"]:checked');
        if (!checked) {
          if (required) return { error: `Choose Yes or No for ${label}.`, fieldset };
          continue;
        }
        answers[key] = checked.value === 'true';
      } else if (type === 'number' || type === 'integer') {
        const input = fieldset.querySelector('[data-question-input]');
        const raw = input ? input.value.trim() : '';
        if (!raw) {
          if (required) return { error: `Enter a number for ${label}.`, fieldset };
          continue;
        }
        const number = Number(raw);
        if (!Number.isFinite(number) || (type === 'integer' && !Number.isInteger(number))) {
          return { error: `Enter a ${type === 'integer' ? 'whole number' : 'number'} for ${label}.`, fieldset };
        }
        answers[key] = number;
      } else if (type === 'multiselect') {
        const picked = Array.from(fieldset.querySelectorAll('input[type="checkbox"][data-option]:checked')).map(
          (input) => input.value
        );
        const customInput = fieldset.querySelector('[data-custom-input]');
        const customText = customInput ? customInput.value.trim() : '';
        if (customText && !picked.includes(customText)) picked.push(customText);
        if (!picked.length && required) return { error: `Choose at least one option for ${label}.`, fieldset };
        if (picked.length) answers[key] = picked;
      } else {
        const radios = Array.from(fieldset.querySelectorAll('input[type="radio"][data-option]'));
        const customInput = fieldset.querySelector('[data-custom-input]');
        const customText = customInput ? customInput.value.trim() : '';
        if (radios.length) {
          const chosen = radios.find((input) => input.checked);
          const value = customText || (chosen ? chosen.value : '');
          if (!value) {
            if (required) return { error: `Choose an option for ${label}.`, fieldset };
            continue;
          }
          answers[key] = value;
        } else {
          const input = fieldset.querySelector('[data-question-input]');
          const value = input ? input.value.trim() : '';
          if (!value) {
            if (required) return { error: `Enter an answer for ${label}.`, fieldset };
            continue;
          }
          answers[key] = value;
        }
      }
    }
    return { answers };
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (form.dataset.sending === 'true') return;
    errorEl.hidden = true;
    errorEl.textContent = '';
    const parsed = readAnswers();
    if (parsed.error) {
      showError(parsed.error, parsed.fieldset);
      return;
    }
    if (!formId) {
      showError('This question has no form id. Stop the turn and try again.');
      return;
    }
    form.dataset.sending = 'true';
    setButtonBusy(submitBtn, true, 'Sending…');
    for (const control of form.querySelectorAll('input')) control.disabled = true;
    try {
      await ownedApi(`/api/owned/${encodeURIComponent(handle)}/question`, {
        method: 'POST',
        body: { form_id: formId, answers: parsed.answers },
      });
      form.dataset.sending = 'false';
      form.classList.add('is-sent');
      form.remove();
    } catch (err) {
      form.dataset.sending = 'false';
      for (const control of form.querySelectorAll('input')) control.disabled = false;
      setButtonBusy(submitBtn, false);
      showError(err.message || 'Could not send the answer.');
    }
  });
  return form;
}

function pendingQuestion(live) {
  const raw = live && typeof live === 'object' ? live.pending_question : null;
  if (!raw || typeof raw !== 'object' || !raw.id || !Array.isArray(raw.fields) || !raw.fields.length) return null;
  return raw;
}

function chatLiveNode(handle, options) {
  const live = options.live && typeof options.live === 'object' ? options.live : {};
  const question = pendingQuestion(live);
  const thinkingText = typeof live.thinking === 'string' ? live.thinking : '';
  const exec = live.exec && typeof live.exec === 'object' ? live.exec : null;
  const tools = toolEvents(live.tools || options.liveTools);
  const hasThinking = Boolean(thinkingText);
  if (!question && !hasThinking && !options.thinking && !exec && !tools.length) return null;
  const nodes = [];
  if (question) nodes.push(questionCardNode(handle, question));
  if (hasThinking) {
    nodes.push(livePaneNode('thinking', 'Thinking', null, thinkingText));
  } else if (options.thinking && !exec && !question) {
    nodes.push(
      el(
        'div',
        { class: 'chat-thinking', role: 'status' },
        el('span', { class: 'chat-dots', 'aria-hidden': 'true' }, el('span'), el('span'), el('span')),
        el('span', {}, `@${handle} is working…`)
      )
    );
  }
  if (exec && (exec.command || exec.output)) {
    nodes.push(
      livePaneNode(
        'exec',
        'Executing',
        exec.command ? String(exec.command) : '',
        exec.output ? String(exec.output) : ''
      )
    );
  }
  if (tools.length) nodes.push(toolListNode(tools));
  return el('div', { class: 'chat-live' }, ...nodes);
}

function liveStateSig(live) {
  const value = live && typeof live === 'object' ? live : {};
  const question = pendingQuestion(value);
  // While a question is pending, the form stays mounted: only its id/content
  // keys the signature, so polling never wipes the user's selections or text.
  if (question) {
    return JSON.stringify({ question: { id: question.id, title: question.title || '', fields: question.fields } });
  }
  return JSON.stringify({
    thinking: typeof value.thinking === 'string' ? value.thinking : '',
    exec: value.exec && typeof value.exec === 'object' ? value.exec : null,
    tools: toolEvents(value.tools),
    question: null,
  });
}

function liveToolsSig(store) {
  return `${Boolean(store.pending)}:${liveStateSig(store.live)}`;
}

function chatTurnSig(turn, handle) {
  return JSON.stringify([
    turn.id,
    turn.role,
    turn.source || '',
    turn.text || '',
    turn.at || '',
    turn.tokens || null,
  ]);
}

function renderChatLog(container, turns, handle, options = {}) {
  if (!container) return;
  const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
  const emptyText = options.emptyText || 'No turns yet.';
  const liveNode = chatLiveNode(handle, options);
  const wanted = new Set(turns.map((turn) => String(turn.id)));
  const existing = new Map();
  for (const child of Array.from(container.children)) {
    if (child.classList && child.classList.contains('chat-turn')) {
      const id = child.dataset ? child.dataset.turn : '';
      if (id && wanted.has(id)) existing.set(id, child);
      else child.remove();
    }
  }
  let empty = directChild(container, 'chat-empty');
  if (!turns.length && !liveNode) {
    const oldLive = directChild(container, 'chat-live');
    if (oldLive) oldLive.remove();
    if (!empty) {
      empty = el('div', { class: 'chat-empty' }, emptyText);
      container.appendChild(empty);
    } else if (empty.textContent !== emptyText) {
      empty.textContent = emptyText;
    }
  } else if (empty) {
    empty.remove();
  }
  let prev = null;
  for (const turn of turns) {
    const id = String(turn.id);
    const sig = chatTurnSig(turn, handle);
    let node = existing.get(id);
    if (!node || node.dataset.sig !== sig) {
      const fresh = chatTurnNode(turn, handle);
      fresh.dataset.sig = sig;
      if (node) node.replaceWith(fresh);
      else if (prev && prev.nextSibling) container.insertBefore(fresh, prev.nextSibling);
      else container.appendChild(fresh);
      node = fresh;
    }
    const target = prev ? prev.nextSibling : container.firstChild;
    if (node !== target) container.insertBefore(node, target);
    prev = node;
  }
  if (liveNode) {
    let liveEl = directChild(container, 'chat-live');
    const questionActive = Boolean(pendingQuestion(options.live || {}));
    const lsig = `${questionActive ? 'q' : options.thinking ? 1 : 0}:${liveStateSig(options.live || {})}`;
    if (!liveEl || liveEl.dataset.sig !== lsig) {
      liveNode.dataset.sig = lsig;
      if (liveEl) liveEl.replaceWith(liveNode);
      else container.appendChild(liveNode);
      liveEl = liveNode;
    }
    if (liveEl !== container.lastChild) container.appendChild(liveEl);
    const pre = liveEl.querySelector('.chat-pane-body');
    if (pre) pre.scrollTop = pre.scrollHeight;
  } else {
    const oldLive = directChild(container, 'chat-live');
    if (oldLive) oldLive.remove();
  }
  if (nearBottom || options.forceScroll) container.scrollTop = container.scrollHeight;
}

function chatStore(handle) {
  if (!state.chatTurns) state.chatTurns = {};
  if (!state.chatTurns[handle]) state.chatTurns[handle] = { turns: [], lastId: 0, loaded: false, agent: null, pending: false, pendingAfter: 0, live: { thinking: '', exec: null, tools: [], started_at: null, pending_question: null } };
  return state.chatTurns[handle];
}

// Same rule as the server: an error followed by a later reply is resolved.
function dropRecoveredErrors(turns) {
  let replied = false;
  const kept = [];
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const turn = turns[i];
    if (turn.role === 'assistant') replied = true;
    if (turn.role === 'error' && replied) continue;
    kept.push(turn);
  }
  return kept.reverse();
}

async function fetchTurns(handle) {
  const store = chatStore(handle);
  const data = await ownedApi(`/api/owned/${encodeURIComponent(handle)}/history?after=${store.lastId}&limit=2000`);
  const turns = Array.isArray(data && data.turns) ? data.turns : [];
  const firstLoad = !store.loaded;
  setChatUploadsDirs(data && data.uploads_dirs);
  if (turns.length) {
    store.turns.push(...turns);
    store.lastId = turns[turns.length - 1].id;
    if (turns.some((turn) => turn.role === 'assistant')) store.turns = dropRecoveredErrors(store.turns);
  }
  store.loaded = true;
  if (data && data.live && typeof data.live === 'object') {
    store.live = data.live;
  } else {
    store.live = { thinking: '', exec: null, tools: Array.isArray(data && data.live_tools) ? data.live_tools : [], started_at: null, pending_question: null };
  }
  store.liveTools = Array.isArray(store.live.tools) ? store.live.tools : [];
  if (data && data.agent) store.agent = data.agent;
  if (store.pending) {
    const state = store.agent && store.agent.state;
    const answered = turns.some((turn) => turn.role !== 'user' && turn.id > store.pendingAfter);
    const liveTurn = Boolean(store.live && store.live.started_at);
    const stopped = Boolean(state && state !== 'running' && state !== 'idle' && !liveTurn);
    // A turn can end (cancelled, or an older backend turn) without a new
    // assistant turn being recorded; once the agent is idle again, stop
    // waiting for a turn id that may never arrive.
    const idle = state === 'idle';
    if (answered || stopped || idle) store.pending = false;
  }
  return { store, changed: turns.length > 0 || firstLoad };
}

function chatThinking(store, agent) {
  const agentState = (store.agent && store.agent.state) || (agent && agent.state);
  const liveTurn = Boolean(store && store.live && store.live.started_at);
  return Boolean(store.pending) || agentState === 'running' || liveTurn;
}

function masterPromptBlock(master) {
  if (!ownedServiceRunning()) return 'The master service is not running — start the board with ./run.sh.';
  const eff = ownedEffective(master);
  if (eff.state === 'stopped' && !RETRYABLE_STOP_REASONS.has(eff.reason)) {
    return `The master agent is stopped (${stopReasonLabel(eff.reason)}).`;
  }
  return '';
}

const RETRYABLE_STOP_REASONS = new Set(['error', 'service-down']);

function masterTurnBusy(master) {
  if (!master) return false;
  const store = chatStore(master.handle);
  return Boolean(
    chatThinking(store, master) ||
      (store.agent && store.agent.state === 'running') ||
      master.state === 'running'
  );
}

function syncMasterRestart(master) {
  const button = $('#master-restart');
  if (!button) return;
  const stopped = Boolean(master && ownedEffective(master).state === 'stopped');
  button.hidden = !stopped;
  button.disabled = !stopped || !ownedServiceRunning() || state.ownedRestartBusy === (master && master.handle);
  const span = button.querySelector('span');
  if (span) span.textContent = state.ownedRestartBusy === (master && master.handle) ? 'Restarting…' : 'Restart';
}

async function restartOwnedAgent(handle, button) {
  if (!handle || state.ownedRestartBusy) return;
  state.ownedRestartBusy = handle;
  if (button) setButtonBusy(button, true, 'Restarting…');
  try {
    const data = await ownedApi(`/api/owned/${encodeURIComponent(handle)}/restart`, { method: 'POST', body: {} });
    if (data && data.agent) {
      if (!state.ownedMap) state.ownedMap = {};
      state.ownedMap[handle] = data.agent;
      if (state.owned && Array.isArray(state.owned.owned)) {
        state.owned.owned = state.owned.owned.map((agent) => (agent.handle === handle ? { ...agent, ...data.agent } : agent));
      }
    }
    state.ownedRestartError = null;
    showToast(`Restarted @${handle}`, 'success');
    announce(`Restarted @${handle}`);
    await refreshOwned();
    await refreshState({ silent: true });
    if (state.controlOpen) renderMasterDock(state.controlProject);
  } catch (err) {
    const message = (err && err.message) || `Could not restart @${handle}`;
    state.ownedRestartError = { handle, message };
    showToast(message, 'error');
    announce(message);
    await refreshOwned();
    await refreshState({ silent: true });
  } finally {
    state.ownedRestartBusy = '';
    if (button) setButtonBusy(button, false);
    if (state.controlOpen) renderMasterDock(state.controlProject);
  }
}

function syncMasterStop(master) {
  const stop = $('#master-stop');
  if (!stop) return;
  const busy = Boolean(master && masterTurnBusy(master));
  stop.hidden = !busy && !state.masterStopping;
  stop.disabled = !busy || state.masterStopping || !ownedServiceRunning();
  const span = stop.querySelector('span');
  if (span) span.textContent = state.masterStopping ? 'Stopping…' : 'Stop';
}

function renderMasterDock(projectId) {
  const master = projectMaster(projectId);
  const empty = $('#master-empty');
  const chat = $('#master-chat');
  const meta = $('#master-dock-meta');
  const stateSlot = $('#master-dock-state');
  renderMasterNotes(projectId);
  if (empty) empty.hidden = Boolean(master);
  if (chat) chat.hidden = !master;
  if (stateSlot) clear(stateSlot);
  if (!master) {
    const stop = $('#master-stop');
    if (stop) stop.hidden = true;
    const restart = $('#master-restart');
    if (restart) restart.hidden = true;
    const reason = spawnBlockReason(projectId, { role: 'master' });
    const button = $('#master-configure-btn');
    if (button) {
      button.disabled = Boolean(reason);
      button.title = reason || 'Spawn this project\'s master agent';
    }
    const reasonEl = $('#master-configure-reason');
    if (reasonEl) {
      reasonEl.hidden = !reason;
      reasonEl.textContent = reason;
    }
    if (meta) meta.textContent = 'Talk to this project\'s master agent on demand.';
    stopMasterPoll();
    return;
  }
  const view = ownedView(master);
  if (stateSlot) {
    stateSlot.appendChild(
      el('span', { class: `state-badge ${view.cls}`, title: view.detail }, el('span', { class: 'presence-dot', 'aria-hidden': 'true' }), view.label)
    );
  }
  if (meta) {
    meta.textContent = [`@${master.handle}`, master.provider, master.model && modelDisplayName(master.provider, master.model), master.room ? `home #${master.room}` : ''].filter(Boolean).join(' · ');
  }
  const block = masterPromptBlock(master);
  const input = $('#master-input');
  const send = $('#master-send');
  if (input) {
    input.disabled = Boolean(block);
    input.placeholder = block || `Message @${master.handle}…`;
  }
  if (send && !state.masterSending) send.disabled = Boolean(block);
  syncMasterStop(master);
  syncMasterRestart(master);
  for (const id of ['#master-attach', '#master-voice']) {
    const tool = $(id);
    if (tool) tool.disabled = Boolean(block);
  }
  if (state.masterHandle !== master.handle) {
    if (state.masterExtras) state.masterExtras.stopVoice();
    state.masterHandle = master.handle;
    const log = $('#master-log');
    if (log) delete log.dataset.sig;
  }
  renderMasterLog({ forceScroll: false });
  startMasterPoll();
}

function renderMasterLog(options = {}) {
  const master = controlMaster();
  const log = $('#master-log');
  if (!master || !log) return;
  syncMasterStop(master);
  syncMasterRestart(master);
  const store = chatStore(master.handle);
  const thinking = chatThinking(store, master) || Boolean(store.gitBusy);
  const sig = `${master.handle}:${store.lastId}:${thinking}:${store.loaded}:${liveToolsSig(store)}`;
  if (log.dataset.sig === sig) return;
  const firstPaint = !log.dataset.sig;
  log.dataset.sig = sig;
  // Git push/pull notices stay in the full history dialog, not the live chat.
  const turns = store.turns.filter((turn) => turn.source !== 'git');
  renderChatLog(log, turns, master.handle, {
    thinking,
    live: store.live,
    liveTools: store.liveTools,
    emptyText: store.loaded ? 'No messages yet. Your first message also tells the master agent who it is.' : 'Loading chat…',
    forceScroll: firstPaint || options.forceScroll,
  });
}

async function pollMaster() {
  const master = controlMaster();
  if (!master) {
    stopMasterPoll();
    return;
  }
  try {
    const before = chatStore(master.handle).agent;
    const { store } = await fetchTurns(master.handle);
    renderMasterLog();
    syncMasterStop(master);
    const was = before ? before.state : master.state;
    if (store.agent && store.agent.state !== was) {
      refreshOwned();
      if (was === 'running') pollGit();
    }
  } catch (err) {
    // A missed poll is retried on the next tick.
  }
}

function startMasterPoll() {
  if (state.masterPollTimer) return;
  pollMaster();
  state.masterPollTimer = window.setInterval(pollMaster, CHAT_POLL_MS);
}

function stopMasterPoll() {
  if (state.masterPollTimer) window.clearInterval(state.masterPollTimer);
  state.masterPollTimer = null;
}

// LarpIDE style chat commands: a message that is only `push` or `pull`
// (or /push, /pull) runs git in the project folder instead of the agent.
function masterGitCommand(text, hasAttachments) {
  if (hasAttachments) return '';
  const raw = String(text || '').trim().toLowerCase().replace(/^\//, '').trim();
  return raw === 'push' || raw === 'pull' ? raw : '';
}

function renderMasterHighlight() {
  const overlay = $('#master-highlight');
  const input = $('#master-input');
  const dots = $('#master-voice-dots');
  if (!overlay || !input || typeof overlay.appendChild !== 'function') return;
  fitComposerHeight(input);
  if (state.controlOpen) saveComposerDraft(masterDraftKey(state.controlProject || state.swarmProject), input.value);
  const text = input.value || '';
  const master = controlMaster();
  const names = projectVoiceNames(master && master.project, master && master.handle);
  const tokens = mentionTokens(text, mentionNameLookup(names));
  paintComposerHighlight(overlay, input, dots, text, tokens);
}

function syncMasterHighlightScroll() {
  syncHighlightLayout($('#master-highlight'), $('#master-input'), $('#master-voice-dots'));
}

async function handleMasterSend(event) {
  if (event) event.preventDefault();
  const master = controlMaster();
  if (!master || state.masterSending) return;
  const extras = state.masterExtras;
  if (extras && extras.requestVoiceStopForSend(() => handleMasterSend())) return;
  const input = $('#master-input');
  const text = ((input && input.value) || '').trim();
  const errorEl = $('#master-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  const attachments = extras ? extras.refs() : [];
  if (!text && !attachments.length) return;
  if (extras && extras.uploading > 0) {
    if (errorEl) {
      errorEl.textContent = 'Wait for the upload to finish, then send.';
      errorEl.hidden = false;
    }
    return;
  }
  const button = $('#master-send');
  const store = chatStore(master.handle);
  const gitAction = masterGitCommand(text, attachments.length > 0);
  state.masterSending = true;
  if (gitAction) {
    // A push/pull request blocks until git is done and the agent wrote the
    // commit message, so show the working indicator for the whole wait.
    store.gitBusy = true;
    renderMasterLog({ forceScroll: true });
  }
  setButtonBusy(button, true, gitAction === 'push' ? 'Pushing…' : gitAction === 'pull' ? 'Pulling…' : 'Sending…');
  try {
    const result = await ownedApi(`/api/owned/${encodeURIComponent(master.handle)}/prompt`, {
      method: 'POST',
      body: { text, wait: false, attachments },
    });
    if (input) input.value = '';
    saveComposerDraft(masterDraftKey(state.controlProject || state.swarmProject), '');
    renderMasterHighlight();
    if (extras) extras.discard();
    if (result && result.agent) store.agent = result.agent;
    if (result && result.started === false) {
      store.pending = false;
      await pollMaster();
      renderMasterLog({ forceScroll: true });
      syncMasterStop(master);
      if (result.action === 'push' || result.action === 'pull') {
        loadGit(state.controlProject || state.git.project, { silent: true, force: true });
      }
    } else {
      store.pending = true;
      store.pendingAfter = store.lastId;
      renderMasterLog({ forceScroll: true });
      syncMasterStop(master);
      pollMaster();
    }
  } catch (err) {
    if (input && !input.value.trim()) input.value = text;
    saveComposerDraft(masterDraftKey(state.controlProject || state.swarmProject), input ? input.value : text);
    renderMasterHighlight();
    if (errorEl) {
      errorEl.textContent = sendFailureMessage(err, 'Could not send the message.');
      errorEl.hidden = false;
    }
  } finally {
    state.masterSending = false;
    store.gitBusy = false;
    renderMasterLog();
    setButtonBusy(button, false);
    syncMasterStop(master);
    if (input) input.focus();
  }
}

async function stopMaster() {
  const master = controlMaster();
  if (!master || state.masterStopping) return;
  const errorEl = $('#master-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  state.masterStopping = true;
  syncMasterStop(master);
  try {
    await ownedApi(`/api/owned/${encodeURIComponent(master.handle)}/cancel`, {
      method: 'POST',
      body: {},
    });
    const store = chatStore(master.handle);
    store.pending = false;
    try {
      await fetchTurns(master.handle);
    } catch (err) {
      // The next poll retries.
    }
    renderMasterLog();
    await refreshOwned();
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not stop the master agent.';
      errorEl.hidden = false;
    }
  } finally {
    state.masterStopping = false;
    renderMasterLog();
    syncMasterStop(master);
  }
}

function openHistoryDialog(handle, opener) {
  const dialog = $('#history-dialog');
  if (!dialog || !handle) return;
  const agent = state.ownedMap[handle] || null;
  state.historyHandle = handle;
  state.historyOpener = opener || document.activeElement;
  const title = $('#history-title');
  if (title) title.textContent = `@${handle} chat history`;
  const subtitle = $('#history-subtitle');
  if (subtitle) {
    subtitle.textContent = agent
      ? `${agent.role === 'master' ? 'Master agent' : 'Owned agent'} · ${agent.provider || 'provider'}${agent.model ? ` · ${modelDisplayName(agent.provider, agent.model)}` : ''}. Every prompt it got and every reply it gave.`
      : 'Every prompt this agent got and every reply it gave.';
  }
  const log = $('#history-log');
  if (log) {
    delete log.dataset.sig;
    clear(log);
    log.appendChild(el('div', { class: 'chat-empty' }, 'Loading history…'));
  }
  if (!dialog.open) dialog.showModal();
  pollHistory();
  if (state.historyTimer) window.clearInterval(state.historyTimer);
  state.historyTimer = window.setInterval(pollHistory, CHAT_POLL_MS);
}

async function pollHistory() {
  const handle = state.historyHandle;
  const dialog = $('#history-dialog');
  if (!handle || !dialog || !dialog.open) {
    closeHistoryDialog();
    return;
  }
  try {
    const { store } = await fetchTurns(handle);
    const log = $('#history-log');
    if (!log || state.historyHandle !== handle) return;
    const thinking = chatThinking(store, state.ownedMap[handle]);
    syncHistoryStop(thinking);
    const sig = `${store.lastId}:${thinking}:${liveToolsSig(store)}`;
    if (log.dataset.sig === sig) return;
    const firstPaint = !log.dataset.sig;
    log.dataset.sig = sig;
    renderChatLog(log, store.turns, handle, {
      thinking,
      live: store.live,
      liveTools: store.liveTools,
      emptyText: 'This agent has not run a turn yet.',
      forceScroll: firstPaint,
    });
  } catch (err) {
    const log = $('#history-log');
    if (log && !log.dataset.sig) {
      clear(log);
      log.appendChild(el('div', { class: 'chat-empty' }, err.message || 'Could not load the history.'));
    }
  }
}

function syncHistoryStop(busy) {
  const stop = $('#history-stop');
  if (!stop) return;
  stop.hidden = !busy && !state.historyStopping;
  stop.disabled = !busy || Boolean(state.historyStopping) || !ownedServiceRunning();
  const span = stop.querySelector('span');
  if (span) span.textContent = state.historyStopping ? 'Stopping…' : 'Stop';
}

async function stopHistoryAgent() {
  const handle = state.historyHandle;
  if (!handle || state.historyStopping) return;
  state.historyStopping = true;
  syncHistoryStop(true);
  try {
    await ownedApi(`/api/owned/${encodeURIComponent(handle)}/cancel`, { method: 'POST', body: {} });
    chatStore(handle).pending = false;
    showToast(`Stopped @${handle}`, 'success');
    await refreshOwned();
  } catch (err) {
    showToast(err.message || `Could not stop @${handle}.`, 'error');
  } finally {
    state.historyStopping = false;
    pollHistory();
  }
}

function closeHistoryDialog() {
  if (state.historyTimer) window.clearInterval(state.historyTimer);
  state.historyTimer = null;
  state.historyHandle = null;
  const dialog = $('#history-dialog');
  if (dialog && dialog.open) dialog.close();
}

// --------------------------------------------------------------------------- owned agents: dialogs

function setSelectOptions(select, options, preferred) {
  if (!select) return '';
  const current = select.value;
  clear(select);
  for (const option of options) {
    select.appendChild(el('option', { value: option.value, disabled: option.disabled ? true : null }, option.label));
  }
  const candidates = [preferred, current].filter(Boolean);
  const wanted = candidates.find((value) => options.some((option) => option.value === value && !option.disabled));
  const firstEnabled = options.find((option) => !option.disabled);
  select.value = wanted || (firstEnabled ? firstEnabled.value : options[0] ? options[0].value : '');
  refreshCustomSelect(select);
  return select.value;
}

function readSpawnModel() {
  const custom = $('#spawn-model-custom');
  if (custom && !custom.hidden) return (custom.value || '').trim();
  const select = $('#spawn-model');
  return select ? String(select.value || '').trim() : '';
}

function populateSpawnModels() {
  const providerSelect = $('#spawn-provider');
  const modelSelect = $('#spawn-model');
  const customInput = $('#spawn-model-custom');
  const hint = $('#spawn-model-hint');
  const provider = providerSelect ? providerSelect.value : '';
  const info = (state.owned && state.owned.providers && state.owned.providers[provider]) || null;
  const models = info && Array.isArray(info.allowed_models) ? info.allowed_models : [];
  const anyModel = models.includes('*');
  const wrapper = modelSelect && modelSelect.closest ? modelSelect.closest('.dropdown') : null;
  if (anyModel || !models.length) {
    if (wrapper) wrapper.hidden = true;
    if (customInput) {
      customInput.hidden = false;
      customInput.value = '';
      customInput.placeholder = anyModel ? 'any model, e.g. opencode/gpt-5' : 'provider/model';
    }
    if (hint) {
      hint.textContent = anyModel
        ? 'This provider allows any model its backend lists. Enter the model name (for example provider/model).'
        : 'No allowed models for this provider. Set allowed models in the Provider manager.';
    }
  } else {
    if (customInput) {
      customInput.hidden = true;
      customInput.value = '';
    }
    if (wrapper) wrapper.hidden = false;
    setSelectOptions(modelSelect, models.map((model) => ({ value: model, label: modelDisplayName(provider, model) })), null);
    if (hint) hint.textContent = 'Models are limited to the provider\'s allowed models in the Provider manager.';
  }
  updateSpawnAvailability();
}

function spawnDialogBlock() {
  if (!state.owned) return 'Owned agents are not loaded yet.';
  if (!ownedServiceRunning()) return 'Master service is not running — start the board with ./run.sh.';
  if (state.spawnRole !== 'master' && !projectRooms(state.spawnProject).length) return 'This project has no rooms yet — create a room first.';
  const providerId = ($('#spawn-provider') && $('#spawn-provider').value) || '';
  const providers = state.owned.providers || {};
  if (!providerId || !providers[providerId]) return 'Choose a provider that has credentials and a free slot.';
  const block = providerSpawnBlock(providers[providerId]);
  if (!block) return '';
  if (block === 'no credentials') {
    return `Provider ${providerId} is not ready — check its install and credentials in the Provider manager.`;
  }
  if (block.startsWith('at max agents') || block.startsWith('Reached max concurrent')) {
    return `Provider ${providerId} is ${block}. Wait for a busy agent to finish, or raise the busy limit in the Provider manager.`;
  }
  return `Provider ${providerId} cannot spawn: ${block}.`;
}

function updateSpawnAvailability() {
  const submit = $('#spawn-submit');
  const reasonEl = $('#spawn-reason');
  const reason = spawnDialogBlock();
  if (reasonEl) {
    reasonEl.hidden = !reason;
    reasonEl.textContent = reason;
  }
  if (submit && !state.spawningOwned) submit.disabled = Boolean(reason);
}

function openSpawnDialog(projectId, opener, options = {}) {
  const pid = projectId || state.swarmProject || '';
  const dialog = $('#spawn-dialog');
  if (!dialog || !pid) return;
  closeAllCustomDropdowns();
  state.spawnProject = pid;
  state.spawnRole = options.role === 'master' ? 'master' : 'worker';
  state.spawnOpener = opener || document.activeElement;
  state.spawningOwned = false;
  const form = $('#spawn-form');
  if (form) form.reset();
  const error = $('#spawn-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  const project = projectList().find((item) => item.id === pid);
  const label = (project && (project.name || project.id)) || pid;
  const isMaster = state.spawnRole === 'master';
  const titleEl = $('#spawn-title');
  if (titleEl) titleEl.textContent = isMaster ? 'Configure master agent' : 'Spawn an agent';
  const submitLabel = $('#spawn-submit span');
  if (submitLabel) submitLabel.textContent = isMaster ? 'Create master agent' : 'Spawn agent';
  const fields = $('#spawn-fields');
  const roomField = $('#spawn-room-field');
  const modelField = $('#spawn-model-field');
  if (roomField) roomField.hidden = isMaster;
  if (fields && modelField) {
    if (isMaster) fields.appendChild(modelField);
    else fields.after(modelField);
  }
  const handleLabel = $('#spawn-handle-label');
  if (handleLabel) handleLabel.textContent = isMaster ? 'Name' : 'Handle';
  const handleInput = $('#spawn-handle');
  if (handleInput) {
    handleInput.value = isMaster ? DEFAULT_MASTER_HANDLE : '';
    handleInput.placeholder = isMaster ? DEFAULT_MASTER_HANDLE : 'auto, for example builder-1';
  }
  const handleHint = $('#spawn-handle-hint');
  if (handleHint) {
    handleHint.textContent = isMaster
      ? 'How the master appears on the board and in @mentions. One word, no spaces.'
      : 'Board author name for the agent. Leave empty to let the service pick the next free name.';
  }
  const briefInput = $('#spawn-brief');
  if (briefInput) {
    briefInput.placeholder = isMaster
      ? 'Standing instructions: how the master should run this project. Leave empty to start talking right away.'
      : 'Standing instructions: what this agent works on and how it should report back.';
  }
  const subtitle = $('#spawn-subtitle');
  if (subtitle) {
    subtitle.textContent = isMaster
      ? `The master agent for ${label}: an owned agent you can talk to from the Swarm page at any time. Pick its provider and model.`
      : `Spawn an owned agent in ${label}. The master service starts it and wakes it when it gets mail.`;
  }
  const labelEl = $('#spawn-project-label');
  if (labelEl) {
    const parts = [`Project: ${label}`];
    if (project && project.root_path) parts.push(`cwd ${project.root_path}`);
    labelEl.textContent = parts.join(' · ');
  }
  const rooms = projectRooms(pid);
  setSelectOptions(
    $('#spawn-room'),
    rooms.length
      ? rooms.map((room) => ({ value: room.id, label: `#${room.id}` }))
      : [{ value: '', label: 'No rooms in this project', disabled: true }],
    state.selectedRoom
  );
  const entries = providerEntries((state.owned && state.owned.providers) || {});
  const providerOptions = entries.map(([id, info]) => {
    const block = providerSpawnBlock(info);
    return { value: id, label: block ? `${id} (${block})` : id, disabled: Boolean(block) };
  });
  if (!providerOptions.length) providerOptions.push({ value: '', label: 'No providers configured', disabled: true });
  setSelectOptions($('#spawn-provider'), providerOptions, null);
  populateSpawnModels();
  updateSpawnAvailability();
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => {
    const roomToggle = isMaster ? null : $('#spawn-room-toggle');
    const providerToggle = $('#spawn-provider-toggle');
    const target = roomToggle && !roomToggle.disabled ? roomToggle : providerToggle && !providerToggle.disabled ? providerToggle : $('#spawn-close');
    if (target) target.focus();
  }, 0);
}

function closeSpawnDialog() {
  const dialog = $('#spawn-dialog');
  if (dialog && dialog.open) dialog.close();
}

function showSpawnError(message) {
  const errorEl = $('#spawn-error');
  if (!errorEl) return;
  errorEl.textContent = message;
  errorEl.hidden = false;
}

async function handleSpawnSubmit(event) {
  event.preventDefault();
  if (state.spawningOwned) return;
  const errorEl = $('#spawn-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  const isMaster = state.spawnRole === 'master';
  const roomSelect = $('#spawn-room');
  const room = !isMaster && roomSelect ? roomSelect.value : '';
  const provider = ($('#spawn-provider') && $('#spawn-provider').value) || '';
  const model = readSpawnModel();
  if (!room && !isMaster) {
    showSpawnError('Choose a room for the agent.');
    return;
  }
  if (!provider) {
    showSpawnError('Choose a provider.');
    return;
  }
  if (!model) {
    showSpawnError('Enter or choose a model.');
    return;
  }
  const handleInput = $('#spawn-handle');
  const handle = handleInput ? handleInput.value.trim() : '';
  if (handle && !/^[A-Za-z0-9_.:-]+$/.test(handle)) {
    showSpawnError(isMaster
      ? 'Name must be one word without spaces, for example master-agent.'
      : 'Handle must be one token without spaces, for example builder-1.');
    return;
  }
  const brief = ($('#spawn-brief') && $('#spawn-brief').value) || '';
  const body = { project: state.spawnProject, provider, model, brief: brief.trim(), wait: false };
  if (room) body.room = room;
  if (handle && !(isMaster && handle === DEFAULT_MASTER_HANDLE)) body.handle = handle;
  if (state.spawnRole === 'master') body.role = 'master';
  const button = $('#spawn-submit');
  state.spawningOwned = true;
  setButtonBusy(button, true, 'Spawning…');
  try {
    const result = await ownedApi('/api/owned', { method: 'POST', body });
    const agent = (result && (result.agent || result.owned || (result.data && result.data.agent) || result.data)) || {};
    closeSpawnDialog();
    showToast(
      state.spawnRole === 'master'
        ? `Master agent @${agent.handle || handle || 'agent'} is ready`
        : `Spawned @${agent.handle || handle || 'agent'} (${provider}/${model})`,
      'success'
    );
    await refreshOwned();
    await refreshState({ silent: true });
  } catch (err) {
    showSpawnError(err.message || 'Could not spawn the agent.');
  } finally {
    state.spawningOwned = false;
    setButtonBusy(button, false);
    updateSpawnAvailability();
  }
}

function promptTurnBusy(handle) {
  const agent = handle ? state.ownedMap[handle] : null;
  return Boolean(state.promptingOwned || (agent && agent.state === 'running'));
}

function syncPromptStop() {
  const stop = $('#prompt-stop');
  if (!stop) return;
  const busy = promptTurnBusy(state.promptHandle);
  stop.hidden = !busy && !state.promptStopping;
  stop.disabled = !busy || state.promptStopping;
  const span = stop.querySelector('span');
  if (span) span.textContent = state.promptStopping ? 'Stopping…' : 'Stop';
}

function openPromptDialog(handle, opener) {
  const dialog = $('#prompt-dialog');
  if (!dialog || !handle) return;
  const agent = state.ownedMap[handle] || null;
  state.promptHandle = handle;
  state.promptOpener = opener || document.activeElement;
  state.promptingOwned = false;
  state.promptStopping = false;
  const form = $('#prompt-form');
  if (form) form.reset();
  if (state.promptExtras) state.promptExtras.reset();
  const error = $('#prompt-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  const title = $('#prompt-title');
  if (title) title.textContent = `Prompt @${handle}`;
  const subtitle = $('#prompt-subtitle');
  if (subtitle) {
    subtitle.textContent = agent
      ? `Send a direct prompt to the owned agent (${agent.provider || 'provider'}${agent.model ? ` · ${modelDisplayName(agent.provider, agent.model)}` : ''}). The master service wakes it at once.`
      : 'Send a direct prompt to the owned agent. The master service wakes it at once.';
  }
  const submit = $('#prompt-submit');
  if (submit) submit.disabled = false;
  syncPromptStop();
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => {
    const input = $('#prompt-text');
    if (input) input.focus();
  }, 0);
}

function closePromptDialog() {
  const dialog = $('#prompt-dialog');
  if (dialog && dialog.open) dialog.close();
}

async function handlePromptSubmit(event) {
  if (event) event.preventDefault();
  if (state.promptingOwned) return;
  const handle = state.promptHandle;
  const extras = state.promptExtras;
  if (extras && extras.requestVoiceStopForSend(() => handlePromptSubmit())) return;
  const input = $('#prompt-text');
  const text = ((input && input.value) || '').trim();
  const errorEl = $('#prompt-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  if (!handle) return;
  const attachments = extras ? extras.refs() : [];
  if (!text && !attachments.length) {
    if (errorEl) {
      errorEl.textContent = 'Write a prompt first.';
      errorEl.hidden = false;
    }
    if (input) input.focus();
    return;
  }
  if (extras && extras.uploading > 0) {
    if (errorEl) {
      errorEl.textContent = 'Wait for the upload to finish, then send.';
      errorEl.hidden = false;
    }
    return;
  }
  const button = $('#prompt-submit');
  state.promptingOwned = true;
  setButtonBusy(button, true, 'Sending…');
  syncPromptStop();
  try {
    const result = await ownedApi(`/api/owned/${encodeURIComponent(handle)}/prompt`, { method: 'POST', body: { text, attachments } });
    if (extras) extras.reset();
    closePromptDialog();
    showToast(
      result && result.status === 'cancelled' ? `Stopped @${handle}` : `Prompt sent to @${handle}`,
      'success'
    );
    await refreshOwned();
    await refreshState({ silent: true });
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not send the prompt.';
      errorEl.hidden = false;
    }
  } finally {
    state.promptingOwned = false;
    setButtonBusy(button, false);
    syncPromptStop();
  }
}

async function stopPrompt() {
  const handle = state.promptHandle;
  if (!handle || state.promptStopping) return;
  const errorEl = $('#prompt-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  state.promptStopping = true;
  syncPromptStop();
  try {
    await ownedApi(`/api/owned/${encodeURIComponent(handle)}/cancel`, {
      method: 'POST',
      body: {},
    });
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not stop the agent.';
      errorEl.hidden = false;
    }
  } finally {
    state.promptStopping = false;
    syncPromptStop();
  }
}

function openRetireOwnedDialog(handle, opener) {
  const dialog = $('#owned-retire-dialog');
  if (!dialog || !handle) return;
  state.retireOwnedHandle = handle;
  state.retireOwnedOpener = opener || document.activeElement;
  state.retiringOwned = false;
  const name = $('#owned-retire-name');
  if (name) name.textContent = `@${handle}`;
  const error = $('#owned-retire-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  const button = $('#owned-retire-confirm');
  if (button) {
    button.disabled = false;
    const span = button.querySelector('span');
    if (span) span.textContent = 'Disconnect agent';
  }
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => {
    const cancel = $('#owned-retire-cancel');
    if (cancel) cancel.focus();
  }, 0);
}

function closeRetireOwnedDialog() {
  const dialog = $('#owned-retire-dialog');
  if (dialog && dialog.open) dialog.close();
}

async function confirmRetireOwned() {
  if (state.retiringOwned || !state.retireOwnedHandle) return;
  const handle = state.retireOwnedHandle;
  const errorEl = $('#owned-retire-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  const button = $('#owned-retire-confirm');
  state.retiringOwned = true;
  setButtonBusy(button, true, 'Disconnecting…');
  try {
    await ownedApi(`/api/owned/${encodeURIComponent(handle)}/retire`, { method: 'POST', body: {} });
    closeRetireOwnedDialog();
    showToast(`Disconnected @${handle}`, 'success');
    await refreshOwned();
    await refreshState({ silent: true });
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not disconnect the agent.';
      errorEl.hidden = false;
    }
  } finally {
    state.retiringOwned = false;
    setButtonBusy(button, false);
  }
}

// --------------------------------------------------------------------------- provider manager

function providersLimitsUnion() {
  const ownedProviders = (state.owned && state.owned.providers) || {};
  const limitsProviders = (state.limits && state.limits.providers) || {};
  const union = {};
  for (const [id, info] of Object.entries(ownedProviders)) {
    union[id] = {
      ...info,
      enabled: Boolean(info.enabled),
      configured: Boolean(info.configured),
      max_agents: Number(info.max_agents) || 0,
      allowed_models: Array.isArray(info.allowed_models) ? info.allowed_models.slice() : ['*'],
      live_agents: Number(info.live_agents) || 0,
    };
  }
  for (const [id, cfg] of Object.entries(limitsProviders)) {
    if (!cfg || typeof cfg !== 'object') continue;
    const base = union[id] || {};
    union[id] = {
      ...base,
      enabled: Boolean(cfg.enabled),
      configured: typeof base.configured === 'boolean' ? base.configured : null,
      max_agents: Number(cfg.max_agents) || 0,
      allowed_models: Array.isArray(cfg.allowed_models) ? cfg.allowed_models.slice() : [],
      live_agents: Number(base.live_agents) || 0,
      auth_mode: cfg.auth_mode === 'api' || cfg.auth_mode === 'plan' ? cfg.auth_mode : base.auth_mode || '',
    };
  }
  return union;
}

function normalizeLimitsResponse(response) {
  const raw = response && response.providers ? response : response && response.data && response.data.providers ? response.data : response && typeof response === 'object' ? response : {};
  const rawProviders = raw.providers;
  const providers = {};
  const add = (id, cfg) => {
    if (!id || !cfg || typeof cfg !== 'object') return;
    providers[id] = {
      enabled: Boolean(cfg.enabled),
      max_agents: Number(cfg.max_agents) || 0,
      allowed_models: Array.isArray(cfg.allowed_models) ? cfg.allowed_models.slice() : [],
      auth_mode: cfg.auth_mode === 'api' ? 'api' : cfg.auth_mode === 'plan' ? 'plan' : '',
    };
  };
  if (Array.isArray(rawProviders)) {
    for (const item of rawProviders) add(item && item.id, item);
  } else if (rawProviders && typeof rawProviders === 'object') {
    for (const [id, cfg] of Object.entries(rawProviders)) add(id, cfg);
  }
  return {
    providers,
    tokens_per_hour: Math.max(0, Number(raw.tokens_per_hour) || 0),
    per_project_max_agents: Math.max(0, Number(raw.per_project_max_agents) || 0),
  };
}

async function loadProvidersSettings() {
  if (state.limitsLoading) return;
  state.limitsLoading = true;
  const status = $('#providers-status');
  const errorEl = $('#providers-error');
  if (status) status.textContent = 'Loading…';
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  const tokensErrorEl = $('#limits-tokens-error');
  if (tokensErrorEl) {
    tokensErrorEl.hidden = true;
    tokensErrorEl.textContent = '';
  }
  const tokensField = $('#limits-tokens-per-hour');
  if (tokensField) {
    tokensField.classList.remove('is-invalid');
    tokensField.removeAttribute('aria-invalid');
  }
  state.providersDirty = false;
  state.providerModels = {};
  state.providerModelCustom = {};
  const errors = [];
  try {
    const [limitsOutcome, ownedOutcome] = await Promise.allSettled([
      ownedApi('/api/settings/limits'),
      ownedApi('/api/owned'),
    ]);
    if (ownedOutcome.status === 'fulfilled') {
      applyOwned(ownedOutcome.value);
      state.ownedError = '';
    } else {
      errors.push((ownedOutcome.reason && ownedOutcome.reason.message) || 'Could not load owned agents.');
    }
    if (limitsOutcome.status === 'fulfilled') {
      state.limits = normalizeLimitsResponse(limitsOutcome.value);
    } else {
      errors.push((limitsOutcome.reason && limitsOutcome.reason.message) || 'Could not load provider limits.');
      if (state.owned) {
        const providers = {};
        for (const [id, info] of Object.entries(state.owned.providers || {})) {
          providers[id] = {
            enabled: Boolean(info.enabled),
            max_agents: Number(info.max_agents) || 0,
            allowed_models: Array.isArray(info.allowed_models) ? info.allowed_models.slice() : [],
          };
        }
        state.limits = {
          providers,
          tokens_per_hour: Number(state.owned.extra && state.owned.extra.tokens_per_hour) || Number(state.owned.usage && state.owned.usage.tokens_per_hour) || 0,
          per_project_max_agents: Number(state.owned.extra && state.owned.extra.per_project_max_agents) || 0,
        };
      }
    }
    if (errors.length && errorEl) {
      errorEl.textContent = errors[0];
      errorEl.hidden = false;
    }
    if (status) status.textContent = 'Changes save automatically';
  } finally {
    state.limitsLoading = false;
  }
  renderProvidersSettings({ force: true });
}

const PROVIDER_INSTALLERS = {
  opencode: { label: 'OpenCode' },
  cursor: { label: 'Cursor SDK' },
  claude: { label: 'Claude Agent SDK' },
};

function extractInstallCommand(...sources) {
  for (const source of sources) {
    if (!source || typeof source !== 'object') continue;
    const candidates = [
      source.install_command,
      source.installCommand,
      typeof source.command === 'string' ? source.command : null,
      Array.isArray(source.command) ? source.command : null,
      source.plan && source.plan.command,
      source.job && source.job.command,
      source.job && source.job.install_command,
    ];
    for (const candidate of candidates) {
      if (typeof candidate === 'string' && candidate.trim()) return candidate.trim();
      if (Array.isArray(candidate) && candidate.length) return candidate.map((part) => String(part)).join(' ');
    }
  }
  return '';
}

function providerStatusInfo(id, info) {
  if (id === 'opencode') {
    if (info.installed === true) {
      const bits = ['Installed'];
      if (info.version) bits.push(`v${String(info.version).replace(/^v/i, '')}`);
      if (info.path) bits.push(`at ${info.path}`);
      return { text: bits.join(' '), cls: 'is-ready', install: false };
    }
    if (info.installed === false || info.installed === null) {
      return { text: 'Not installed', cls: 'is-missing', install: true };
    }
    return { text: 'Install status unavailable', cls: 'is-unknown', install: false };
  }
  if ((id === 'cursor' || id === 'claude') && info.installed === false) {
    return { text: 'Not installed', cls: 'is-missing', install: true };
  }
  const missing = id === 'claude'
    ? (info.auth_mode === 'api' ? 'Needs API key' : 'Needs Claude Code sign-in')
    : 'Needs API key';
  if (info.ready === true) return { text: 'Ready', cls: 'is-ready', install: false };
  if (info.ready === false) return { text: missing, cls: 'is-missing', install: false };
  return info.enabled && info.configured
    ? { text: 'Ready', cls: 'is-ready', install: false }
    : { text: missing, cls: 'is-missing', install: false };
}

function credDomId(providerId, fieldName) {
  return `provider-${String(providerId).replace(/[^a-zA-Z0-9_-]/g, '-')}-cred-${String(fieldName).replace(/[^a-zA-Z0-9_-]/g, '-')}`;
}

function claudeAuthMode(info, cfg) {
  const raw = (cfg && cfg.auth_mode) || (info && info.auth_mode) || 'plan';
  return raw === 'api' ? 'api' : 'plan';
}

function buildClaudeAuthControls(info, cfg) {
  const mode = claudeAuthMode(info, cfg);
  const signedIn = Boolean(info && info.claude_login);
  const login = state.claudeLogin || {};
  const statusText = login.message
    || (signedIn ? 'Signed in to Claude Code. Pro plan usage is ready.' : 'Not signed in to Claude Code.');
  const modeField = el(
    'fieldset',
    { class: 'claude-auth-modes' },
    el('legend', {}, 'Bill Claude with'),
    el(
      'label',
      { class: 'claude-auth-option' },
      el('input', {
        type: 'radio',
        name: 'claude-auth-mode',
        value: 'plan',
        checked: mode === 'plan',
      }),
      'Pro plan'
    ),
    el(
      'label',
      { class: 'claude-auth-option' },
      el('input', {
        type: 'radio',
        name: 'claude-auth-mode',
        value: 'api',
        checked: mode === 'api',
      }),
      'Console API key'
    )
  );
  const children = [
    modeField,
    el(
      'p',
      { class: 'claude-auth-status', dataset: { claudeLoginStatus: '1' } },
      mode === 'plan'
        ? statusText
        : 'Console API usage is billed separately from a Claude Pro plan.'
    ),
  ];
  if (mode === 'plan') {
    const actions = el('div', { class: 'claude-auth-actions' });
    actions.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-secondary btn-small',
          dataset: { claudeLogin: '1' },
          disabled: Boolean(login.running),
        },
        login.running ? 'Waiting for sign-in…' : signedIn ? 'Sign in again' : 'Sign in with Claude Code'
      )
    );
    if (login.url) {
      actions.appendChild(
        el(
          'a',
          {
            class: 'btn btn-ghost btn-small',
            href: login.url,
            target: '_blank',
            rel: 'noopener noreferrer',
          },
          'Open Anthropic sign-in'
        )
      );
    }
    children.push(actions);
    children.push(
      el(
        'p',
        { class: 'hint' },
        'Sign-in uses Anthropic’s Claude Code login on this machine. The board does not ask for your Claude password.'
      )
    );
  } else {
    const fields = Array.isArray(info && info.credential_fields) ? info.credential_fields : [];
    if (fields.length) {
      children.push(el('div', { class: 'provider-cred-list' }, ...fields.map((field) => buildCredentialField('claude', field))));
    }
  }
  return el('div', { class: 'claude-auth' }, ...children);
}

async function startClaudeLogin() {
  state.claudeLogin = { running: true, message: 'Starting Claude Code sign-in…' };
  renderProvidersSettings({ force: true });
  try {
    const result = await ownedApi('/api/providers/claude/login', { method: 'POST', body: {} });
    state.claudeLogin = {
      running: Boolean(result && result.running),
      message: (result && result.message) || '',
      url: (result && result.url) || '',
    };
  } catch (err) {
    state.claudeLogin = { running: false, message: (err && err.message) || 'Could not start Claude Code sign-in.' };
    renderProvidersSettings({ force: true });
    return;
  }
  renderProvidersSettings({ force: true });
  if (state.claudeLogin.running) pollClaudeLogin();
  else await refreshOwned();
}

function pollClaudeLogin() {
  window.setTimeout(async () => {
    try {
      const result = await ownedApi('/api/providers/claude/login');
      state.claudeLogin = {
        running: Boolean(result && result.running),
        message: (result && result.message) || '',
        url: (result && result.url) || '',
      };
    } catch (err) {
      state.claudeLogin = { running: false, message: (err && err.message) || 'Claude Code sign-in status was lost.' };
      renderProvidersSettings({ force: true });
      return;
    }
    renderProvidersSettings({ force: true });
    if (state.claudeLogin.running) {
      pollClaudeLogin();
      return;
    }
    delete state.providerModels.claude;
    await refreshOwned();
    renderProvidersSettings({ force: true });
  }, 1500);
}

function buildCredentialField(providerId, field) {
  const inputId = credDomId(providerId, field.name);
  const labelText = field.label || field.name;
  const label = el('label', { for: inputId }, labelText);
  if (!field.required) label.appendChild(el('span', { class: 'optional' }, 'optional'));
  const savedRow = el(
    'div',
    { class: 'provider-cred-saved', hidden: !field.set },
    el('span', { class: 'provider-cred-saved-text' }, 'Saved in system keyring'),
    el(
      'div',
      { class: 'provider-cred-actions' },
      el('button', { type: 'button', class: 'btn btn-secondary btn-small', dataset: { credAction: 'replace' } }, 'Replace'),
      el('button', { type: 'button', class: 'btn btn-danger btn-small', dataset: { credAction: 'remove' } }, 'Remove')
    )
  );
  const input = el('input', {
    id: inputId,
    type: 'password',
    autocomplete: 'new-password',
    spellcheck: 'false',
    placeholder: `Enter ${labelText}`,
    dataset: { credInput: field.name },
  });
  const reveal = el(
    'button',
    {
      type: 'button',
      class: 'secret-reveal',
      title: `Show ${labelText}`,
      'aria-label': `Show ${labelText}`,
      'aria-pressed': 'false',
      'aria-controls': inputId,
      dataset: { credAction: 'reveal' },
    },
    icon('eye')
  );
  const editRow = el(
    'div',
    { class: 'provider-cred-edit', hidden: Boolean(field.set) },
    el('div', { class: 'secret-input' }, input, reveal),
    el('button', { type: 'button', class: 'btn btn-secondary btn-small', dataset: { credAction: 'save' } }, 'Save'),
    el('button', { type: 'button', class: 'btn btn-ghost btn-small', dataset: { credAction: 'cancel' }, hidden: !field.set }, 'Cancel')
  );
  return el(
    'div',
    {
      class: 'provider-cred',
      dataset: {
        provider: providerId,
        credField: field.name,
        credRequired: field.required ? 'true' : 'false',
        credSet: field.set ? 'true' : 'false',
      },
    },
    el('div', { class: 'provider-cred-head' }, label),
    savedRow,
    editRow,
    el('p', { class: 'form-error provider-cred-error', role: 'alert', hidden: true })
  );
}

function renderProvidersPage() {
  const backLabel = $('#providers-back-label');
  if (backLabel) {
    backLabel.textContent = state.providersReturn === 'swarm'
      ? 'Back to swarm'
      : state.selectedRoom
        ? 'Back to room'
        : 'Back to board';
  }
  const limits = state.limits;
  const owned = state.owned;
  const usage = (owned && owned.usage) || null;
  if (limits || usage) {
    renderUsageMeter('#providers-usage', {
      tokens_hour: (usage && usage.tokens_hour) || 0,
      tokens_per_hour: (limits && limits.tokens_per_hour) || (usage && usage.tokens_per_hour) || 0,
    });
  }
  if (!state.providersDirty) renderProvidersSettings();
  renderHooksSection();
}

const HOOK_CLIENT_ORDER = ['claude', 'cursor', 'freebuff'];

async function loadHooks() {
  if (state.hooksLoading) return;
  state.hooksLoading = true;
  const errorEl = $('#hooks-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  try {
    const payload = await ownedApi('/api/hooks');
    state.hooks = Array.isArray(payload && payload.hooks) ? payload.hooks : [];
    state.hooksFeatures = (payload && payload.features) || null;
    state.hooksError = '';
  } catch (err) {
    state.hooksError = (err && err.message) || 'Could not load hook status.';
  } finally {
    state.hooksLoading = false;
  }
  renderHooksSection();
}

function renderHooksSection() {
  const list = $('#hooks-list');
  if (!list) return;
  const errorEl = $('#hooks-error');
  if (errorEl) {
    const message = state.hooksError || '';
    errorEl.textContent = message;
    errorEl.hidden = !message;
  }
  if (!state.hooks) {
    clear(list);
    list.appendChild(
      el('div', { class: 'rail-empty provider-empty' }, state.hooksError ? 'Hook status unavailable.' : 'Loading hooks…')
    );
    return;
  }
  const byClient = new Map();
  for (const hook of state.hooks) {
    if (hook && hook.client) byClient.set(String(hook.client).toLowerCase(), hook);
  }
  const ordered = [];
  for (const id of HOOK_CLIENT_ORDER) {
    if (byClient.has(id)) ordered.push(byClient.get(id));
  }
  for (const [id, hook] of byClient) {
    if (!HOOK_CLIENT_ORDER.includes(id)) ordered.push(hook);
  }
  clear(list);
  if (!ordered.length) {
    list.appendChild(el('div', { class: 'rail-empty provider-empty' }, 'No hook clients reported.'));
    return;
  }
  for (const hook of ordered) {
    const client = String(hook.client || '').toLowerCase();
    const label = hook.label || client;
    const busy = state.hooksBusy === client;
    const installed = Boolean(hook.installed);
    const partial = Boolean(hook.partial);
    const statusText = hook.error ? 'Config error' : installed ? 'Installed' : partial ? 'Partial install' : 'Not installed';
    const statusClass = hook.error ? 'is-error' : installed ? 'is-ready' : partial ? 'is-partial' : 'is-missing';
    const events = Array.isArray(hook.events) ? hook.events : [];
    const missing = Array.isArray(hook.missing) ? hook.missing : [];
    const detail = hook.error
      ? hook.error
      : installed
        ? `Hooks: ${events.join(', ')} · ${hook.path}`
        : partial
          ? `Found ${events.join(', ') || 'none'}; missing ${missing.join(', ')} · ${hook.path}`
          : `Writes ${hook.path}`;
    const note = hook.requires_approval
      ? 'Approve the agent-board hooks in Freebuff Settings > Hooks after installing; Freebuff runs nothing until you approve each command.'
      : hook.hint || `Restart ${label} after installing.`;
    const hasHooks = installed || partial;
    const armed = hasHooks && state.hookUninstallArm === client;
    const button = el(
      'button',
      {
        type: 'button',
        class: `btn btn-small hook-install-btn ${hasHooks && armed ? 'btn-danger' : 'btn-secondary'}`,
        dataset: { hookClient: client, hookAction: hasHooks ? 'uninstall' : 'install' },
        title: hasHooks ? `Remove agent-board's ${label} hooks from ${hook.path}` : `Install ${label} hooks`,
        disabled: busy,
      },
      busy
        ? hasHooks
          ? 'Removing…'
          : 'Installing…'
        : hasHooks
          ? armed
            ? 'Confirm uninstall'
            : 'Uninstall'
          : 'Install'
    );
    const row = el(
      'div',
      { class: `hook-row${installed ? '' : ' is-inactive'}${busy ? ' is-busy' : ''}`, dataset: { hookClient: client } },
      el(
        'div',
        { class: 'hook-row-head' },
        el(
          'div',
          { class: 'provider-title hook-title' },
          el('span', { class: 'provider-name' }, label),
          el('span', { class: `provider-config hook-status ${statusClass}` }, statusText)
        ),
        button
      ),
      el('p', { class: 'hint hook-detail' }, detail),
      el('p', { class: 'hint hook-note' }, note),
      el('p', { class: 'form-error hook-row-error', role: 'alert', hidden: true })
    );
    const featureDefs = HOOK_FEATURES[client] || [];
    if (featureDefs.length && state.hooksFeatures) {
      const wrap = el('div', { class: 'hook-features' });
      for (const def of featureDefs) {
        const input = el('input', {
          type: 'checkbox',
          class: 'hook-switch',
          role: 'switch',
          'aria-label': `${label}: ${def.label}`,
        });
        input.checked = Boolean(state.hooksFeatures[def.key]);
        input.disabled = Boolean(state.hooksFeatureBusy);
        input.addEventListener('change', () => toggleHookFeature(def.key, input.checked));
        wrap.appendChild(
          el(
            'label',
            { class: 'hook-feature', title: def.hint },
            input,
            el(
              'span',
              { class: 'hook-feature-text' },
              el('span', { class: 'hook-feature-label' }, def.label),
              el('span', { class: 'hook-feature-hint' }, def.hint)
            )
          )
        );
      }
      row.appendChild(wrap);
    }
    list.appendChild(row);
  }
}

const HOOK_FEATURES = {
  claude: [
    { key: 'claude_mail', label: 'Mail delivery', hint: 'Show new mail at turn start and after tools' },
    { key: 'claude_stop', label: 'Stop follow-up', hint: 'Continue once for new asks or a missing post' },
  ],
  cursor: [
    { key: 'cursor_mail', label: 'Mail delivery', hint: 'Show new mail at turn start and after tools' },
    { key: 'cursor_stop', label: 'Stop follow-up', hint: 'Continue once for new asks or a missing post' },
  ],
  freebuff: [
    { key: 'freebuff_guard', label: 'File-claim guard', hint: 'Block writes to a file another agent claims' },
    { key: 'freebuff_mail_alert', label: 'Mail alert', hint: "Block once when directly @'d (mention, direct message or open ask)" },
    { key: 'freebuff_touch', label: 'Activity ping', hint: 'Refresh the agent last-seen time after tools' },
    { key: 'freebuff_todos', label: 'Todo sync', hint: 'Copy Freebuff\'s built-in todo list into your claimed task' },
  ],
};

async function toggleHookFeature(key, value) {
  if (!key || state.hooksFeatureBusy) return;
  state.hooksFeatureBusy = key;
  renderHooksSection();
  try {
    const payload = await ownedApi('/api/hooks/features', {
      method: 'PATCH',
      body: { features: { [key]: value } },
    });
    if (payload && payload.features) state.hooksFeatures = payload.features;
    state.hooksFeatureBusy = '';
    renderHooksSection();
    showToast(`${value ? 'Enabled' : 'Disabled'} hook feature`, 'success');
  } catch (err) {
    state.hooksFeatureBusy = '';
    renderHooksSection();
    showToast((err && err.message) || 'Could not update hook feature.', 'error');
  }
}

async function installHooks(client) {
  if (!client || state.hooksBusy) return;
  state.hooksBusy = client;
  renderHooksSection();
  try {
    const payload = await ownedApi(`/api/hooks/${encodeURIComponent(client)}/install`, {
      method: 'POST',
      body: {},
    });
    const hook = payload && payload.hook;
    if (hook && Array.isArray(state.hooks)) {
      state.hooks = state.hooks.map((item) =>
        String((item && item.client) || '').toLowerCase() === client ? hook : item
      );
    } else {
      state.hooks = null;
    }
    state.hooksBusy = '';
    if (hook) renderHooksSection();
    else loadHooks();
    const label = (hook && hook.label) || client;
    const message = hook && hook.requires_approval
      ? `${label} hooks written — approve them in Freebuff Settings > Hooks`
      : `${label} hooks installed — restart ${label}`;
    showToast(message, 'success');
  } catch (err) {
    state.hooksBusy = '';
    renderHooksSection();
    const row = document.querySelector(`.hook-row[data-hook-client="${CSS.escape(client)}"] .hook-row-error`);
    if (row) {
      row.textContent = (err && err.message) || 'Could not install hooks.';
      row.hidden = false;
    }
    showToast((err && err.message) || 'Could not install hooks.', 'error');
  }
}

function requestHookUninstall(client) {
  if (!client || state.hooksBusy) return;
  if (state.hookUninstallArm !== client) {
    state.hookUninstallArm = client;
    window.clearTimeout(state.hookUninstallTimer);
    state.hookUninstallTimer = window.setTimeout(() => {
      state.hookUninstallArm = '';
      state.hookUninstallTimer = null;
      renderHooksSection();
    }, 4000);
    renderHooksSection();
    return;
  }
  window.clearTimeout(state.hookUninstallTimer);
  state.hookUninstallArm = '';
  state.hookUninstallTimer = null;
  uninstallHooks(client);
}

async function uninstallHooks(client) {
  if (!client || state.hooksBusy) return;
  state.hooksBusy = client;
  renderHooksSection();
  try {
    const payload = await ownedApi(`/api/hooks/${encodeURIComponent(client)}/uninstall`, {
      method: 'POST',
      body: {},
    });
    const hook = payload && payload.hook;
    if (hook && Array.isArray(state.hooks)) {
      state.hooks = state.hooks.map((item) =>
        String((item && item.client) || '').toLowerCase() === client ? hook : item
      );
    } else {
      state.hooks = null;
    }
    state.hooksBusy = '';
    if (hook) renderHooksSection();
    else loadHooks();
    const label = (hook && hook.label) || client;
    showToast(`${label} hooks removed — restart ${label}`, 'success');
  } catch (err) {
    state.hooksBusy = '';
    renderHooksSection();
    const row = document.querySelector(`.hook-row[data-hook-client="${CSS.escape(client)}"] .hook-row-error`);
    if (row) {
      row.textContent = (err && err.message) || 'Could not uninstall hooks.';
      row.hidden = false;
    }
    showToast((err && err.message) || 'Could not uninstall hooks.', 'error');
  }
}

function ensureProviderLimit(id) {
  if (!state.limits) {
    state.limits = { providers: {}, tokens_per_hour: 0, per_project_max_agents: 0 };
  }
  if (!state.limits.providers) state.limits.providers = {};
  if (!state.limits.providers[id]) {
    const info = providersLimitsUnion()[id] || {};
    state.limits.providers[id] = {
      enabled: Boolean(info.enabled),
      max_agents: Number(info.max_agents) || 0,
      allowed_models: Array.isArray(info.allowed_models) ? info.allowed_models.slice() : [],
      auth_mode: info.auth_mode === 'api' ? 'api' : 'plan',
    };
  }
  const cfg = state.limits.providers[id];
  if (!Array.isArray(cfg.allowed_models)) cfg.allowed_models = [];
  return cfg;
}

function getSelectedModels(id) {
  const cfg = ensureProviderLimit(id);
  const seen = new Set();
  const out = [];
  for (const item of cfg.allowed_models || []) {
    const value = String(item === undefined || item === null ? '' : item).trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  return out;
}

function setSelectedModels(id, models) {
  const cfg = ensureProviderLimit(id);
  const seen = new Set();
  const out = [];
  for (const item of models || []) {
    const value = String(item === undefined || item === null ? '' : item).trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  cfg.allowed_models = out;
}

const MODEL_LABELS = { cursor: { default: 'Auto', auto: 'Auto' } };

function modelDisplayName(providerId, modelId) {
  const id = String(modelId || '').trim();
  const known = MODEL_LABELS[providerId] && MODEL_LABELS[providerId][id.toLowerCase()];
  if (known) return known;
  const cache = state.providerModels && state.providerModels[providerId];
  const hit = cache && cache.status === 'ok' ? cache.models.find((model) => model.id === id) : null;
  return (hit && hit.display_name) || id;
}

function customModelsFor(id) {
  if (!Array.isArray(state.providerModelCustom[id])) state.providerModelCustom[id] = [];
  return state.providerModelCustom[id];
}

function modelOptionsFor(id, selected) {
  const map = new Map();
  const add = (modelId, displayName) => {
    const key = String(modelId || '').trim();
    if (!key) return;
    const label = String(displayName || key).trim() || key;
    if (!map.has(key)) map.set(key, { id: key, display_name: label });
  };
  if (selected.includes('*')) add('*', 'Any model (*)');
  const cache = state.providerModels[id];
  if (cache && cache.status === 'ok') {
    for (const model of cache.models) add(model.id, model.display_name);
  }
  for (const modelId of customModelsFor(id)) add(modelId, modelId === '*' ? 'Any model (*)' : modelDisplayName(id, modelId));
  for (const modelId of selected) add(modelId, modelId === '*' ? 'Any model (*)' : modelDisplayName(id, modelId));
  return Array.from(map.values());
}

function modelLabelFor(id, modelId) {
  if (modelId === '*') return 'Any model (*)';
  const option = modelOptionsFor(id, []).find((item) => item.id === modelId);
  return option ? option.display_name : modelId;
}

function modelSummaryText(id, selected) {
  if (!selected.length) return 'Select allowed models…';
  if (selected.length === 1) return modelLabelFor(id, selected[0]);
  return `${selected.length} models selected`;
}

function findModelPicker(providerId) {
  for (const picker of $$('.model-picker')) {
    if (picker.dataset.provider === providerId) return picker;
  }
  return null;
}

function closeAllModelPickers(except = null) {
  for (const picker of $$('.model-picker')) {
    if (picker === except) continue;
    picker.classList.remove('is-open');
    const toggle = picker.querySelector('.model-picker-toggle');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
    const menu = picker.querySelector('.model-picker-menu');
    if (menu) menu.hidden = true;
  }
}

function toggleModelPicker(picker, forceOpen) {
  if (!picker) return;
  const menu = picker.querySelector('.model-picker-menu');
  const toggle = picker.querySelector('.model-picker-toggle');
  if (!menu || !toggle) return;
  const willOpen = typeof forceOpen === 'boolean' ? forceOpen : menu.hidden;
  if (!willOpen) {
    picker.classList.remove('is-open');
    toggle.setAttribute('aria-expanded', 'false');
    menu.hidden = true;
    return;
  }
  closeAllModelPickers(picker);
  closeAllCustomDropdowns();
  picker.classList.add('is-open');
  toggle.setAttribute('aria-expanded', 'true');
  menu.hidden = false;
}

function updateModelPickerDom(picker, selected) {
  const providerId = picker.dataset.provider;
  const list = Array.isArray(selected) ? selected : getSelectedModels(providerId);
  const cache = state.providerModels[providerId];
  const summary = picker.querySelector('.model-picker-summary');
  if (summary) summary.textContent = modelSummaryText(providerId, list);
  const toggle = picker.querySelector('.model-picker-toggle');
  if (toggle) toggle.classList.toggle('is-invalid', !list.length);
  const chips = picker.querySelector('.model-chips');
  if (chips) {
    clear(chips);
    for (const modelId of list) {
      chips.appendChild(
        el(
          'span',
          { class: 'model-chip', title: modelId },
          el('span', { class: 'model-chip-text' }, modelLabelFor(providerId, modelId)),
          el(
            'button',
            {
              type: 'button',
              class: 'model-chip-remove',
              'aria-label': `Remove ${modelId}`,
              title: `Remove ${modelId}`,
              dataset: { modelRemove: modelId },
            },
            icon('close', 'icon icon-sm')
          )
        )
      );
    }
    if (!list.length) chips.appendChild(el('span', { class: 'model-chips-empty' }, 'No models selected'));
  }
  const optionsEl = picker.querySelector('.model-options');
  if (optionsEl) {
    const active = document.activeElement && document.activeElement.closest ? document.activeElement.closest('[data-model-option]') : null;
    const activeId = active && picker.contains(active) ? active.dataset.modelOption : '';
    clear(optionsEl);
    const options = modelOptionsFor(providerId, list);
    if (!options.length) {
      optionsEl.appendChild(
        el('div', { class: 'model-option-empty' }, cache && cache.status === 'loading' ? 'Loading models…' : 'No models listed. Add a custom model id below.')
      );
    }
    for (const option of options) {
      const isSelected = list.includes(option.id);
      const display = option.display_name || option.id;
      optionsEl.appendChild(
        el(
          'button',
          {
            type: 'button',
            class: `dropdown-option model-option${isSelected ? ' is-selected' : ''}`,
            role: 'option',
            'aria-selected': isSelected ? 'true' : 'false',
            dataset: { modelOption: option.id },
            title: option.id,
          },
          el(
            'span',
            { class: 'model-option-text' },
            el('span', { class: 'dropdown-option-label' }, display),
            display !== option.id ? el('span', { class: 'model-option-id' }, option.id) : null
          ),
          el(
            'span',
            { class: `model-option-check${isSelected ? ' is-on' : ''}`, 'aria-hidden': 'true' },
            isSelected ? icon('check', 'icon icon-sm dropdown-check') : null
          )
        )
      );
    }
    if (activeId) {
      const next = Array.from(optionsEl.querySelectorAll('[data-model-option]')).find((node) => node.dataset.modelOption === activeId);
      if (next) next.focus({ preventScroll: true });
    }
  }
  const note = picker.querySelector('.model-picker-note');
  if (note) {
    let text = '';
    if (cache && cache.status === 'loading') text = 'Loading provider models…';
    else if (cache && cache.status === 'error') {
      text = `Could not load provider models${cache.error ? ` (${cache.error})` : ''}. Showing current models.`;
    }
    note.textContent = text;
    note.hidden = !text;
  }
}

function refreshModelPicker(providerId, selected) {
  const picker = findModelPicker(providerId);
  if (!picker) return;
  updateModelPickerDom(picker, selected);
}

function buildModelPicker(providerId, selectedModels) {
  const selected = Array.isArray(selectedModels) ? selectedModels.slice() : [];
  const menuId = `provider-${providerId}-model-menu`;
  const summaryId = `provider-${providerId}-model-summary`;
  const labelId = `provider-${providerId}-models-label`;
  const toggle = el(
    'button',
    {
      type: 'button',
      id: `provider-${providerId}-models-toggle`,
      class: 'dropdown-toggle model-picker-toggle',
      'aria-haspopup': 'listbox',
      'aria-expanded': 'false',
      'aria-controls': menuId,
      'aria-labelledby': `${labelId} ${summaryId}`,
    },
    el('span', { class: 'dropdown-value model-picker-summary', id: summaryId }, modelSummaryText(providerId, selected)),
    icon('chevron', 'icon icon-sm dropdown-chevron')
  );
  const chips = el('div', { class: 'model-chips' });
  const options = el('div', { class: 'model-options' });
  const input = el('input', {
    type: 'text',
    class: 'model-custom-input',
    placeholder: 'Add custom model id',
    'aria-label': `Add a custom model id for ${providerId}`,
    autocomplete: 'off',
    spellcheck: 'false',
  });
  const addBtn = el('button', { type: 'button', class: 'btn btn-secondary btn-small model-custom-add' }, 'Add');
  const note = el('p', { class: 'hint model-picker-note', hidden: true });
  const menu = el(
    'div',
    {
      class: 'dropdown-menu model-picker-menu',
      id: menuId,
      role: 'listbox',
      'aria-multiselectable': 'true',
      'aria-label': `Allowed models for ${providerId}`,
      hidden: true,
    },
    options,
    el('div', { class: 'model-picker-custom' }, input, addBtn),
    note
  );
  const picker = el('div', { class: 'model-picker dropdown', dataset: { provider: providerId } }, toggle, chips, menu);
  updateModelPickerDom(picker, selected);
  return picker;
}

function loadProviderModels(providerId) {
  if (!providerId) return;
  const existing = state.providerModels[providerId];
  if (existing && (existing.status === 'loading' || existing.status === 'ok')) return;
  state.providerModels[providerId] = { status: 'loading', models: [], error: '' };
  refreshModelPicker(providerId);
  ownedApi(`/api/providers/${encodeURIComponent(providerId)}/models`)
    .then((res) => {
      const raw = res && Array.isArray(res.models) ? res.models : [];
      const seen = new Set();
      const models = [];
      for (const item of raw) {
        const id = typeof item === 'string' ? item : item && (item.id || item.name);
        const key = String(id || '').trim();
        if (!key || seen.has(key)) continue;
        seen.add(key);
        const displayRaw = typeof item === 'object' && item ? (item.display_name || item.displayName || item.label || item.name || '') : '';
        models.push({ id: key, display_name: String(displayRaw || key).trim() || key });
      }
      state.providerModels[providerId] = { status: 'ok', models, error: '' };
    })
    .catch((err) => {
      state.providerModels[providerId] = { status: 'error', models: [], error: (err && err.message) || 'Could not load models.' };
    })
    .then(() => {
      if (state.providersOpen) refreshModelPicker(providerId);
    });
}

function toggleModelOption(providerId, modelId) {
  const current = getSelectedModels(providerId);
  let next;
  if (modelId === '*') {
    next = current.includes('*') ? [] : ['*'];
  } else {
    const withoutAny = current.filter((item) => item !== '*');
    if (withoutAny.includes(modelId)) next = withoutAny.filter((item) => item !== modelId);
    else next = [...withoutAny, modelId];
  }
  setSelectedModels(providerId, next);
  refreshModelPicker(providerId, next);
  markProvidersDirty(250);
}

function removeModelChip(providerId, modelId) {
  const next = getSelectedModels(providerId).filter((item) => item !== modelId);
  setSelectedModels(providerId, next);
  refreshModelPicker(providerId, next);
  markProvidersDirty(250);
}

function addCustomModel(providerId) {
  const picker = findModelPicker(providerId);
  if (!picker) return;
  const input = picker.querySelector('.model-custom-input');
  const note = picker.querySelector('.model-picker-note');
  const raw = input ? String(input.value || '').trim() : '';
  if (!raw) {
    if (input) input.focus();
    return;
  }
  if (/\s/.test(raw) || raw.includes(',')) {
    if (note) {
      note.textContent = 'Model ids cannot contain spaces or commas.';
      note.hidden = false;
    }
    if (input) input.focus();
    return;
  }
  const custom = customModelsFor(providerId);
  const cache = state.providerModels[providerId];
  const known = raw === '*' || custom.includes(raw) || Boolean(cache && cache.status === 'ok' && cache.models.some((model) => model.id === raw));
  if (!known) custom.push(raw);
  const current = getSelectedModels(providerId);
  const next = raw === '*' ? ['*'] : [...current.filter((item) => item !== '*'), raw];
  setSelectedModels(providerId, next);
  if (input) input.value = '';
  refreshModelPicker(providerId, next);
  toggleModelPicker(picker, true);
  markProvidersDirty(250);
  const option = Array.from(picker.querySelectorAll('[data-model-option]')).find((node) => node.dataset.modelOption === raw);
  if (option) option.focus({ preventScroll: true });
  else if (input) input.focus();
}

function renderProvidersSettings({ force = false } = {}) {
  const list = $('#provider-settings-list');
  if (!list) return;
  const limits = state.limits;
  const owned = state.owned;
  const merged = providersLimitsUnion();
  const entries = providerEntries(merged);
  const signature = JSON.stringify([
    limits ? [limits.tokens_per_hour, limits.per_project_max_agents, limits.providers] : null,
    owned ? [owned.usage, owned.providers, owned.service] : null,
    state.ownedError,
  ]);
  if (!force && signature === state.limitsSig) return;
  if (!force && document.querySelector('.model-picker.is-open')) return;
  if (!force && providersEditing()) return;
  state.limitsSig = signature;
  const wasDirty = Boolean(state.providersDirty);
  const tokensInput = $('#limits-tokens-per-hour');
  const projectInput = $('#limits-per-project');
  const keptTokens = wasDirty && tokensInput && tokensInput.value.trim() ? tokensInput.value : null;
  const keptProject = wasDirty && projectInput && projectInput.value.trim() ? projectInput.value : null;
  const keptRows = {};
  if (wasDirty) {
    for (const row of $$('#provider-settings-list .provider-row')) {
      const id = row.dataset.provider;
      if (!id) continue;
      const rowToggle = row.querySelector('.provider-toggle');
      const rowMax = row.querySelector('[data-field="max_agents"]');
      keptRows[id] = {
        enabled: rowToggle ? rowToggle.getAttribute('aria-checked') === 'true' : true,
        maxValue: rowMax ? rowMax.value : '0',
      };
    }
  }

  const usage = (owned && owned.usage) || { tokens_hour: 0, tokens_per_hour: limits ? limits.tokens_per_hour : 0 };
  renderUsageMeter('#providers-usage', {
    tokens_hour: usage.tokens_hour,
    tokens_per_hour: (limits && limits.tokens_per_hour) || usage.tokens_per_hour,
  });
  if (tokensInput) {
    tokensInput.value = keptTokens !== null ? keptTokens : limits ? formatTokens(limits.tokens_per_hour) : '';
    if (!wasDirty) {
      tokensInput.classList.remove('is-invalid');
      tokensInput.removeAttribute('aria-invalid');
    }
  }
  if (projectInput) {
    projectInput.value = keptProject !== null ? keptProject : limits ? String(limits.per_project_max_agents) : '';
    if (!wasDirty) projectInput.classList.remove('is-invalid');
  }
  if (!wasDirty) {
    const tokensError = $('#limits-tokens-error');
    if (tokensError) {
      tokensError.textContent = '';
      tokensError.hidden = true;
    }
    const limitsError = $('#limits-error');
    if (limitsError) {
      limitsError.textContent = '';
      limitsError.hidden = true;
    }
  }

  clear(list);
  if (!entries.length) {
    list.appendChild(
      el('div', { class: 'rail-empty provider-empty' }, limits || owned
        ? 'Waiting for providers… No providers are configured yet.'
        : 'Loading providers…')
    );
  }
  for (const [id, info] of entries) {
    const cfg = limits && limits.providers && limits.providers[id];
    if (cfg) {
      if (!Array.isArray(cfg.allowed_models)) cfg.allowed_models = [];
      if (typeof cfg.enabled !== 'boolean') cfg.enabled = Boolean(info.enabled);
      if (cfg.max_agents === undefined) cfg.max_agents = Number(info.max_agents) || 0;
    }
    const kept = keptRows[id];
    const enabled = kept ? kept.enabled : cfg ? Boolean(cfg.enabled) : Boolean(info.enabled);
    const maxAgents = cfg ? Number(cfg.max_agents) || 0 : Number(info.max_agents) || 0;
    const maxValue = kept ? kept.maxValue : String(maxAgents);
    const allowed = cfg && Array.isArray(cfg.allowed_models)
      ? cfg.allowed_models.slice()
      : Array.isArray(info.allowed_models) ? info.allowed_models.slice() : ['*'];
    const ready = typeof info.ready === 'boolean' ? info.ready : null;
    const configLabel = ready === true ? 'Ready' : ready === false ? 'Not ready' : 'Status unknown';
    const configClass = ready === true ? 'is-on' : ready === false ? 'is-off' : 'is-unknown';
    const live = Number(info.live_agents) || 0;
    const status = providerStatusInfo(id, info);
    const statusRow = el(
      'div',
      { class: 'provider-status-row', dataset: { statusFor: id } },
      ...installStatusNodes(id, status)
    );
    const credFields = Array.isArray(info.credential_fields) ? info.credential_fields : [];
    const credSection = credFields.length
      ? el('div', { class: 'provider-cred-list' }, ...credFields.map((field) => buildCredentialField(id, field)))
      : info.has_credential_fields === false && (id === 'cursor' || id === 'opencode' || id === 'claude')
        ? el('p', { class: 'hint provider-cred-unavailable' }, 'Credential fields are not reported by this server yet.')
        : null;
    const claudeAuth = id === 'claude' ? buildClaudeAuthControls(info, cfg) : null;
    const toggle = el(
      'button',
      {
        type: 'button',
        class: 'effect-toggle provider-toggle',
        role: 'switch',
        'aria-checked': enabled ? 'true' : 'false',
        'aria-label': `Enable ${id}`,
        title: enabled ? `Disable provider ${id}` : `Enable provider ${id}`,
      },
      el('span', { class: 'effect-toggle-title' }, enabled ? 'Enabled' : 'Disabled'),
      el('span', { class: 'switch', 'aria-hidden': 'true' })
    );
    const modelPicker = buildModelPicker(id, allowed);
    if (!state.providerModels[id]) loadProviderModels(id);
    list.appendChild(
      el(
        'div',
        { class: `provider-row${enabled ? '' : ' is-disabled'}`, dataset: { provider: id } },
        el(
          'div',
          { class: 'provider-row-head' },
          el(
            'div',
            { class: 'provider-title' },
            el('span', { class: 'provider-name' }, id),
            el('span', { class: `provider-config ${configClass}` }, configLabel),
            el('span', { class: 'provider-live' }, `${live} / ${maxAgents} busy`)
          ),
          toggle
        ),
        statusRow,
        id === 'claude' ? claudeAuth : credSection,
        el(
          'div',
          { class: 'provider-row-fields' },
          el(
            'div',
            { class: 'field field-compact provider-max-field' },
            el('label', { for: `provider-${id}-max` }, 'Max busy'),
            el('input', {
              id: `provider-${id}-max`, type: 'text', inputmode: 'numeric', autocomplete: 'off',
              value: maxValue, dataset: { field: 'max_agents' },
            })
          ),
          el(
            'div',
            { class: 'field field-compact provider-models-field' },
            el('label', { id: `provider-${id}-models-label`, for: `provider-${id}-models-toggle` }, 'Allowed models'),
            modelPicker
          )
        )
      )
    );
  }
}

const PROVIDERS_AUTOSAVE_MS = 700;
const DEFAULT_MASTER_HANDLE = 'master-agent';

function markProvidersDirty(delay = PROVIDERS_AUTOSAVE_MS) {
  state.providersDirty = true;
  const error = $('#providers-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  const status = $('#providers-status');
  if (status) status.textContent = 'Saving…';
  if (state.providersSaveTimer) window.clearTimeout(state.providersSaveTimer);
  state.providersSaveTimer = window.setTimeout(() => {
    state.providersSaveTimer = null;
    handleSaveProviders();
  }, delay);
}

function providersEditing() {
  const active = document.activeElement;
  if (!active || !active.matches || !active.matches('input, textarea')) return false;
  return Boolean(active.closest('#provider-settings-list, .providers-limits-body'));
}

function showLimitsError(message) {
  const el = $('#limits-error');
  if (!el) return;
  el.textContent = message || '';
  el.hidden = !message;
}

function validateTokensField({ format = false } = {}) {
  const input = $('#limits-tokens-per-hour');
  const errorEl = $('#limits-tokens-error');
  if (!input) return null;
  try {
    const value = parseTokenLimit(input.value);
    if (format) input.value = formatTokens(value);
    if (errorEl) {
      errorEl.hidden = true;
      errorEl.textContent = '';
    }
    input.classList.remove('is-invalid');
    input.removeAttribute('aria-invalid');
    return value;
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = (err && err.message) || 'Invalid tokens per hour.';
      errorEl.hidden = false;
    }
    input.classList.add('is-invalid');
    input.setAttribute('aria-invalid', 'true');
    return null;
  }
}

async function handleSaveProviders() {
  if (state.savingLimits) {
    state.providersResave = true;
    return;
  }
  if (state.limitsLoading) {
    markProvidersDirty();
    return;
  }
  if (!state.limits) return;
  const errorEl = $('#providers-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  showLimitsError('');
  const tokensErrorEl = $('#limits-tokens-error');
  if (tokensErrorEl) {
    tokensErrorEl.textContent = '';
    tokensErrorEl.hidden = true;
  }
  const status = $('#providers-status');
  const tokensInput = $('#limits-tokens-per-hour');
  const projectInput = $('#limits-per-project');
  const parseWhole = (raw, label) => {
    const text = String(raw || '').trim().replace(/,/g, '');
    if (!/^\d+$/.test(text)) throw new Error(`${label} must be a whole number (0 or more).`);
    return Number(text);
  };
  if (tokensInput) {
    tokensInput.classList.remove('is-invalid');
    tokensInput.removeAttribute('aria-invalid');
  }
  if (projectInput) projectInput.classList.remove('is-invalid');
  $$('#provider-settings-list [data-field="max_agents"]').forEach((input) => input.classList.remove('is-invalid'));
  $$('#provider-settings-list .model-picker-toggle').forEach((toggle) => toggle.classList.remove('is-invalid'));

  const tokensPerHour = validateTokensField();
  if (tokensPerHour === null) {
    if (status) status.textContent = 'Not saved';
    return;
  }
  let perProject;
  try {
    perProject = parseWhole(projectInput && projectInput.value, 'Max agents per project');
  } catch (err) {
    if (projectInput) projectInput.classList.add('is-invalid');
    showLimitsError((err && err.message) || 'Invalid max agents per project.');
    if (status) status.textContent = 'Not saved';
    return;
  }

  const providersPayload = {};
  try {
    for (const row of $$('#provider-settings-list .provider-row')) {
      const id = row.dataset.provider;
      if (!id) continue;
      const toggle = row.querySelector('.provider-toggle');
      const maxInput = row.querySelector('[data-field="max_agents"]');
      let maxAgents;
      try {
        maxAgents = parseWhole(maxInput ? maxInput.value : '0', `Max busy for ${id}`);
      } catch (err) {
        if (maxInput) maxInput.classList.add('is-invalid');
        throw err;
      }
      const cfg = ensureProviderLimit(id);
      let models = (cfg.allowed_models || []).map((item) => String(item).trim()).filter(Boolean);
      models = Array.from(new Set(models));
      if (!models.length) {
        const pickerToggle = row.querySelector('.model-picker-toggle');
        if (pickerToggle) pickerToggle.classList.add('is-invalid');
        throw new Error(`Select at least one allowed model for ${id}.`);
      }
      if (models.includes('*')) models = ['*'];
      providersPayload[id] = {
        enabled: toggle ? toggle.getAttribute('aria-checked') === 'true' : true,
        max_agents: maxAgents,
        allowed_models: models,
      };
      if (id === 'claude') {
        const modeInput = row.querySelector('input[name="claude-auth-mode"]:checked');
        providersPayload[id].auth_mode = modeInput && modeInput.value === 'api' ? 'api' : 'plan';
      }
    }
    const body = { providers: providersPayload, tokens_per_hour: tokensPerHour, per_project_max_agents: perProject };
    state.savingLimits = true;
    state.providersResave = false;
    if (status) status.textContent = 'Saving…';
    const result = await ownedApi('/api/settings/limits', { method: 'PATCH', body });
    const saved = result && result.providers ? result : result && result.data && result.data.providers ? result.data : null;
    if (saved) {
      const normalized = normalizeLimitsResponse(saved);
      state.limits = {
        providers: Object.keys(normalized.providers).length ? normalized.providers : JSON.parse(JSON.stringify(providersPayload)),
        tokens_per_hour: saved.tokens_per_hour !== undefined ? Math.max(0, Number(saved.tokens_per_hour) || 0) : tokensPerHour,
        per_project_max_agents: saved.per_project_max_agents !== undefined ? Math.max(0, Number(saved.per_project_max_agents) || 0) : perProject,
      };
    } else if (state.limits) {
      state.limits = {
        providers: { ...(state.limits.providers || {}), ...JSON.parse(JSON.stringify(providersPayload)) },
        tokens_per_hour: tokensPerHour,
        per_project_max_agents: perProject,
      };
    } else {
      state.limits = { providers: JSON.parse(JSON.stringify(providersPayload)), tokens_per_hour: tokensPerHour, per_project_max_agents: perProject };
    }
    if (!state.providersResave && !state.providersSaveTimer) state.providersDirty = false;
    state.limitsSig = '';
    if (status) status.textContent = 'All changes saved';
    await refreshOwned();
    await refreshState({ silent: true });
  } catch (err) {
    if (status) status.textContent = 'Not saved';
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not save provider settings.';
      errorEl.hidden = false;
    }
  } finally {
    state.savingLimits = false;
    if (state.providersResave) {
      state.providersResave = false;
      handleSaveProviders();
    }
  }
}

function setSecretVisible(cred, visible) {
  const input = cred.querySelector('[data-cred-input]');
  const button = cred.querySelector('[data-cred-action="reveal"]');
  if (!input || !button) return;
  input.type = visible ? 'text' : 'password';
  const name = button.getAttribute('aria-label').replace(/^(Show|Hide) /, '');
  button.setAttribute('aria-pressed', visible ? 'true' : 'false');
  button.setAttribute('aria-label', `${visible ? 'Hide' : 'Show'} ${name}`);
  button.title = button.getAttribute('aria-label');
  clear(button);
  button.appendChild(icon(visible ? 'eye-off' : 'eye'));
}

function setCredentialEditMode(cred, editing) {
  setSecretVisible(cred, false);
  const saved = cred.querySelector('.provider-cred-saved');
  const edit = cred.querySelector('.provider-cred-edit');
  const input = cred.querySelector('[data-cred-input]');
  const cancel = cred.querySelector('[data-cred-action="cancel"]');
  const isSet = cred.dataset.credSet === 'true';
  if (saved) saved.hidden = editing || !isSet;
  if (edit) edit.hidden = !editing && isSet;
  if (cancel) cancel.hidden = !isSet || !editing;
  const errorEl = cred.querySelector('.provider-cred-error');
  if (errorEl) {
    errorEl.hidden = true;
    errorEl.textContent = '';
  }
  if (!editing && input) input.value = '';
  if (editing && input) {
    input.value = '';
    input.focus();
  }
}

async function handleCredentialSave(cred, button) {
  if (state.credentialBusy) return;
  const providerId = cred.dataset.provider;
  const fieldName = cred.dataset.credField;
  const input = cred.querySelector('[data-cred-input]');
  const errorEl = cred.querySelector('.provider-cred-error');
  const value = input ? String(input.value || '') : '';
  const showError = (message) => {
    if (!errorEl) return;
    errorEl.textContent = message;
    errorEl.hidden = false;
  };
  if (!value.trim()) {
    showError('Enter a value first.');
    if (input) input.focus();
    return;
  }
  state.credentialBusy = true;
  setButtonBusy(button, true, 'Saving…');
  try {
    await ownedApi(`/api/providers/${encodeURIComponent(providerId)}/credentials`, {
      method: 'PUT',
      body: { [fieldName]: value },
    });
    if (input) input.value = '';
    setSecretVisible(cred, false);
    showToast(`Saved ${fieldName} for ${providerId}`, 'success');
    await refreshOwned();
    renderProvidersSettings({ force: true });
  } catch (err) {
    showError(err.message || 'Could not save the credential.');
    if (document.contains(button)) setButtonBusy(button, false);
  } finally {
    state.credentialBusy = false;
  }
}

async function handleCredentialRemove(cred, button) {
  if (state.credentialBusy) return;
  const providerId = cred.dataset.provider;
  const fieldName = cred.dataset.credField;
  const errorEl = cred.querySelector('.provider-cred-error');
  state.credentialBusy = true;
  setButtonBusy(button, true, 'Removing…');
  try {
    await ownedApi(
      `/api/providers/${encodeURIComponent(providerId)}/credentials/${encodeURIComponent(fieldName)}`,
      { method: 'DELETE' }
    );
    showToast(`Removed ${fieldName} for ${providerId}`, 'success');
    await refreshOwned();
    renderProvidersSettings({ force: true });
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = err.message || 'Could not remove the credential.';
      errorEl.hidden = false;
    }
    if (document.contains(button)) setButtonBusy(button, false);
  } finally {
    state.credentialBusy = false;
  }
}

function handleCredentialAction(button) {
  const cred = button.closest ? button.closest('.provider-cred') : null;
  if (!cred) return;
  const action = button.dataset.credAction;
  if (action === 'replace') {
    setCredentialEditMode(cred, true);
  } else if (action === 'cancel') {
    setCredentialEditMode(cred, false);
  } else if (action === 'save') {
    handleCredentialSave(cred, button);
  } else if (action === 'remove') {
    handleCredentialRemove(cred, button);
  } else if (action === 'reveal') {
    const input = cred.querySelector('[data-cred-input]');
    setSecretVisible(cred, input && input.type === 'password');
    if (input) input.focus();
  }
}

// --------------------------------------------------------------------------- OpenCode install

function normalizeInstallJob(raw) {
  const data = raw && typeof raw.job === 'object' && raw.job ? raw.job : raw && typeof raw === 'object' ? raw : {};
  let log = '';
  if (Array.isArray(data.log)) log = data.log.map((line) => String(line)).join('\n');
  else if (typeof data.log === 'string') log = data.log;
  const installed = typeof data.installed === 'boolean' ? data.installed : null;
  const version = data.version ? String(data.version).replace(/^v/i, '') : '';
  return {
    running: Boolean(data.running),
    log,
    exit_code: data.exit_code === undefined ? null : data.exit_code,
    installed,
    version,
    command: extractInstallCommand(data, raw),
  };
}

function installLabel(id) {
  return (PROVIDER_INSTALLERS[id] && PROVIDER_INSTALLERS[id].label) || id;
}

function installStatusNodes(id, status) {
  const job = state.installJobs[id];
  const label = installLabel(id);
  if (job && job.running) {
    return [
      el(
        'div',
        { class: 'install-inline', role: 'status' },
        el('span', { class: 'install-inline-text' }, `Installing ${label}…`),
        el('span', { class: 'barber-pole', role: 'progressbar', 'aria-label': `Installing ${label}`, 'aria-busy': 'true' })
      ),
    ];
  }
  const nodes = [];
  if (job && job.failed) {
    nodes.push(el('span', { class: 'provider-status is-missing' }, job.message));
  } else {
    nodes.push(el('span', { class: `provider-status ${status.cls}` }, status.text));
  }
  if (status.install || (job && job.failed)) {
    nodes.push(
      el(
        'button',
        {
          type: 'button',
          class: 'btn btn-secondary btn-small provider-install-btn',
          dataset: { installProvider: id },
          title: `Install ${label}`,
        },
        job && job.failed ? 'Retry' : 'Install'
      )
    );
  }
  if (job && job.failed && job.log) {
    nodes.push(
      el(
        'details',
        { class: 'install-inline-log' },
        el('summary', {}, 'Show log'),
        el('pre', {}, job.log.split('\n').slice(-30).join('\n'))
      )
    );
  }
  return nodes;
}

function paintInstallStatus(id) {
  const row = document.querySelector(`.provider-status-row[data-status-for="${CSS.escape(id)}"]`);
  if (!row) return;
  const info = (state.owned && state.owned.providers && state.owned.providers[id]) || {};
  clear(row);
  for (const node of installStatusNodes(id, providerStatusInfo(id, info))) row.appendChild(node);
}

async function startInlineInstall(id) {
  const current = state.installJobs[id];
  if (current && current.running) return;
  state.installJobs[id] = { running: true };
  paintInstallStatus(id);
  try {
    await ownedApi(`/api/providers/${encodeURIComponent(id)}/install`, { method: 'POST', body: {} });
  } catch (err) {
    if (err.status !== 409) {
      state.installJobs[id] = { failed: true, message: err.message || `Could not start the ${installLabel(id)} install.`, log: '' };
      paintInstallStatus(id);
      return;
    }
  }
  pollInlineInstall(id);
}

function pollInlineInstall(id) {
  window.setTimeout(async () => {
    let job;
    try {
      job = normalizeInstallJob(await ownedApi(`/api/providers/${encodeURIComponent(id)}/install`));
    } catch (err) {
      state.installJobs[id] = { failed: true, message: err.message || 'Install status lost.', log: '' };
      paintInstallStatus(id);
      return;
    }
    if (job.running) {
      pollInlineInstall(id);
      return;
    }
    const hasExit = job.exit_code !== null && job.exit_code !== undefined;
    const ok = hasExit ? Number(job.exit_code) === 0 : job.installed === true;
    if (ok && job.installed !== false) {
      delete state.installJobs[id];
      showToast(`${installLabel(id)} installed${job.version ? ` (v${job.version})` : ''}`, 'success');
    } else {
      state.installJobs[id] = {
        failed: true,
        message: ok ? `Finished, but ${installLabel(id)} was not detected` : `Install failed${hasExit ? ` (exit ${job.exit_code})` : ''}`,
        log: job.log || '',
      };
    }
    delete state.providerModels[id];
    await refreshOwned();
    renderProvidersSettings({ force: true });
    paintInstallStatus(id);
    if (ok && state.providersOpen) loadProviderModels(id);
  }, 800);
}

function bindSwarmEvents() {
  const open = $('#swarm-open-btn');
  if (open) {
    open.addEventListener('click', () => {
      const room = currentRoom();
      const pid =
        (state.controlOpen && state.controlProject) ||
        (room && room.project) ||
        state.swarmProject ||
        (projectList()[0] && projectList()[0].id) ||
        '';
      if (pid) openSwarm(pid);
      else {
        openProjectDialog();
        showToast('Create a project first, then open its swarm.', 'success');
      }
    });
  }
  const back = $('#swarm-back-btn');
  if (back) back.addEventListener('click', () => closeSwarm());
  const externalConnect = $('#external-connect-btn');
  if (externalConnect) {
    externalConnect.addEventListener('click', (event) => {
      const rooms = projectRooms(state.swarmProject || '');
      const first = rooms[0];
      const firstId = first ? first.id || first : '';
      const selected = state.selectedRoom && rooms.some((room) => (room.id || room) === state.selectedRoom) ? state.selectedRoom : '';
      openConnectDialog({ room: selected || firstId, tab: 'agent', opener: event.currentTarget });
    });
  }
  const controlToggle = $('#control-terminal-toggle');
  if (controlToggle) {
    controlToggle.addEventListener('click', () => showTerminalPanel(state.controlMode !== 'terminal'));
  }
  const masterNotes = $('#master-notes-btn');
  if (masterNotes) {
    masterNotes.addEventListener('click', (event) => {
      const roomId = masterNotesRoom(controlProjectId());
      if (roomId) openNotesDialog(event.currentTarget, roomId);
    });
  }
  const terminalRestart = $('#terminal-restart');
  if (terminalRestart) terminalRestart.addEventListener('click', restartTerminal);
  const terminalClear = $('#terminal-clear');
  if (terminalClear) {
    terminalClear.addEventListener('click', () => {
      if (terminalUi.xterm) {
        terminalUi.xterm.clear();
        terminalUi.xterm.focus();
      }
    });
  }
  const refreshGitNow = () => {
    if (state.controlOpen) pollGit();
  };
  window.addEventListener('focus', () => {
    refreshGitNow();
    if (state.controlOpen) refreshMasterNoteState(masterNotesRoom(controlProjectId()));
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshGitNow();
  });
  const configureMaster = $('#master-configure-btn');
  if (configureMaster) {
    configureMaster.addEventListener('click', (event) =>
      openSpawnDialog(state.controlProject || state.swarmProject, event.currentTarget, { role: 'master' })
    );
  }
  const masterForm = $('#master-form');
  if (masterForm) masterForm.addEventListener('submit', handleMasterSend);
  const masterStop = $('#master-stop');
  if (masterStop) masterStop.addEventListener('click', stopMaster);
  const masterRestart = $('#master-restart');
  if (masterRestart) {
    masterRestart.addEventListener('click', () => {
      const master = controlMaster();
      if (master) restartOwnedAgent(master.handle, masterRestart);
    });
  }
  const masterInput = $('#master-input');
  if (masterInput) {
    state.masterExtras = createChatExtras({
      input: masterInput,
      tray: $('#master-attachments'),
      attachBtn: $('#master-attach'),
      fileInput: $('#master-files'),
      voiceBtn: $('#master-voice'),
      roomId: () => {
        const master = controlMaster();
        return (master && master.room) || '';
      },
      draftKey: () => masterAttachmentDraftKey(state.controlProject || ''),
      voiceNames: () => {
        const master = controlMaster();
        return projectVoiceNames(master && master.project, master && master.handle);
      },
      voiceDots: $('#master-voice-dots'),
      voiceWrap: $('#master-input-wrap'),
      onVoiceState: () => renderMasterHighlight(),
      onError: (message) => {
        const error = $('#master-error');
        if (!error) return;
        error.textContent = message;
        error.hidden = false;
      },
    });
    masterInput.addEventListener('input', renderMasterHighlight);
    masterInput.addEventListener('scroll', syncMasterHighlightScroll);
    watchHighlightLayout($('#master-highlight'), masterInput, $('#master-voice-dots'));
    masterInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        handleMasterSend();
      }
    });
  }
  const historyDialog = $('#history-dialog');
  if (historyDialog) {
    $('#history-close').addEventListener('click', closeHistoryDialog);
    const historyStop = $('#history-stop');
    if (historyStop) historyStop.addEventListener('click', stopHistoryAgent);
    bindDialogBackdropClose(historyDialog, closeHistoryDialog);
    historyDialog.addEventListener('close', () => {
      if (state.historyTimer) window.clearInterval(state.historyTimer);
      state.historyTimer = null;
      state.historyHandle = null;
      if (state.historyOpener && document.contains(state.historyOpener)) state.historyOpener.focus();
      state.historyOpener = null;
    });
  }
  const spawnOpen = $('#swarm-spawn-btn');
  if (spawnOpen) spawnOpen.addEventListener('click', (event) => openSpawnDialog(state.swarmProject, event.currentTarget));
  const manageProviders = $('#swarm-manage-providers-btn');
  if (manageProviders) {
    manageProviders.addEventListener('click', () => openProvidersView({ returnTo: 'swarm' }));
  }

  const spawnDialog = $('#spawn-dialog');
  if (spawnDialog) {
    $('#spawn-close').addEventListener('click', closeSpawnDialog);
    $('#spawn-cancel').addEventListener('click', closeSpawnDialog);
    $('#spawn-form').addEventListener('submit', handleSpawnSubmit);
    for (const id of ['#spawn-room', '#spawn-provider', '#spawn-model']) {
      const node = $(id);
      if (!node) continue;
      node.addEventListener('change', () => {
        if (id === '#spawn-provider') populateSpawnModels();
        else updateSpawnAvailability();
      });
    }
    const customModel = $('#spawn-model-custom');
    if (customModel) customModel.addEventListener('input', updateSpawnAvailability);
    const handleInput = $('#spawn-handle');
    if (handleInput) {
      handleInput.addEventListener('input', () => {
        const error = $('#spawn-error');
        if (error) {
          error.hidden = true;
          error.textContent = '';
        }
      });
    }
    spawnDialog.addEventListener('cancel', (event) => {
      if (state.spawningOwned) event.preventDefault();
    });
    bindDialogBackdropClose(spawnDialog, () => {
      if (!state.spawningOwned) closeSpawnDialog();
    });
    spawnDialog.addEventListener('close', () => {
      state.spawnProject = '';
      if (state.spawnOpener && document.contains(state.spawnOpener)) state.spawnOpener.focus();
      state.spawnOpener = null;
    });
  }

  const promptDialog = $('#prompt-dialog');
  if (promptDialog) {
    $('#prompt-close').addEventListener('click', closePromptDialog);
    $('#prompt-cancel').addEventListener('click', closePromptDialog);
    const promptStop = $('#prompt-stop');
    if (promptStop) promptStop.addEventListener('click', stopPrompt);
    $('#prompt-form').addEventListener('submit', handlePromptSubmit);
    const input = $('#prompt-text');
    if (input) {
      input.addEventListener('input', () => {
        const error = $('#prompt-error');
        if (error) {
          error.hidden = true;
          error.textContent = '';
        }
      });
    }
    promptDialog.addEventListener('cancel', (event) => {
      if (state.promptingOwned) event.preventDefault();
    });
    bindDialogBackdropClose(promptDialog, () => {
      if (!state.promptingOwned) closePromptDialog();
    });
    state.promptExtras = createChatExtras({
      input: $('#prompt-text'),
      tray: $('#prompt-attachments'),
      attachBtn: $('#prompt-attach'),
      fileInput: $('#prompt-files'),
      voiceBtn: $('#prompt-voice'),
      roomId: () => {
        const agent = state.ownedMap[state.promptHandle];
        return (agent && agent.room) || '';
      },
      voiceNames: () => {
        const agent = state.ownedMap[state.promptHandle];
        return projectVoiceNames(agent && agent.project, state.promptHandle);
      },
      onError: (message) => {
        const error = $('#prompt-error');
        if (!error) return;
        error.textContent = message;
        error.hidden = false;
      },
    });
    promptDialog.addEventListener('close', () => {
      if (state.promptExtras) state.promptExtras.reset();
      state.promptHandle = '';
      state.promptStopping = false;
      const stop = $('#prompt-stop');
      if (stop) stop.hidden = true;
      if (state.promptOpener && document.contains(state.promptOpener)) state.promptOpener.focus();
      state.promptOpener = null;
    });
  }

  const retireDialog = $('#owned-retire-dialog');
  if (retireDialog) {
    $('#owned-retire-close').addEventListener('click', closeRetireOwnedDialog);
    $('#owned-retire-cancel').addEventListener('click', closeRetireOwnedDialog);
    $('#owned-retire-confirm').addEventListener('click', confirmRetireOwned);
    retireDialog.addEventListener('cancel', (event) => {
      if (state.retiringOwned) event.preventDefault();
    });
    bindDialogBackdropClose(retireDialog, () => {
      if (!state.retiringOwned) closeRetireOwnedDialog();
    });
    retireDialog.addEventListener('close', () => {
      state.retireOwnedHandle = '';
      if (state.retireOwnedOpener && document.contains(state.retireOwnedOpener)) state.retireOwnedOpener.focus();
      state.retireOwnedOpener = null;
    });
  }

  const providersBack = $('#providers-back-btn');
  if (providersBack) providersBack.addEventListener('click', () => closeProvidersView());

  document.addEventListener(
    'pointerdown',
    (event) => {
      if (!state.providersOpen) return;
      if (event.target && event.target.closest && event.target.closest('.model-picker')) return;
      closeAllModelPickers();
    },
    true
  );

  const hooksList = $('#hooks-list');
  if (hooksList) {
    hooksList.addEventListener('click', (event) => {
      const button = event.target.closest && event.target.closest('.hook-install-btn');
      if (!button) return;
      const client = button.dataset.hookClient || '';
      if (button.dataset.hookAction === 'uninstall') requestHookUninstall(client);
      else installHooks(client);
    });
  }
  const hooksRefresh = $('#hooks-refresh-btn');
  if (hooksRefresh) hooksRefresh.addEventListener('click', () => loadHooks());

  const providerList = $('#provider-settings-list');
  if (providerList) {
    providerList.addEventListener('click', (event) => {
      const toggle = event.target.closest && event.target.closest('.provider-toggle');
      if (toggle) {
        const on = toggle.getAttribute('aria-checked') !== 'true';
        toggle.setAttribute('aria-checked', on ? 'true' : 'false');
        toggle.title = on ? 'Disable provider' : 'Enable provider';
        const title = toggle.querySelector('.effect-toggle-title');
        if (title) title.textContent = on ? 'Enabled' : 'Disabled';
        const row = toggle.closest('.provider-row');
        if (row) {
          row.classList.toggle('is-disabled', !on);
          ensureProviderLimit(row.dataset.provider).enabled = on;
        }
        markProvidersDirty(0);
        return;
      }
      const installBtn = event.target.closest && event.target.closest('.provider-install-btn');
      if (installBtn) {
        startInlineInstall(installBtn.dataset.installProvider || 'opencode');
        return;
      }
      const claudeLoginBtn = event.target.closest && event.target.closest('[data-claude-login]');
      if (claudeLoginBtn) {
        startClaudeLogin();
        return;
      }
      const pickerToggle = event.target.closest && event.target.closest('.model-picker-toggle');
      if (pickerToggle) {
        toggleModelPicker(pickerToggle.closest('.model-picker'));
        return;
      }
      const optionBtn = event.target.closest && event.target.closest('[data-model-option]');
      if (optionBtn) {
        const picker = optionBtn.closest('.model-picker');
        if (picker) toggleModelOption(picker.dataset.provider, optionBtn.dataset.modelOption);
        return;
      }
      const chipRemove = event.target.closest && event.target.closest('[data-model-remove]');
      if (chipRemove) {
        const picker = chipRemove.closest('.model-picker');
        if (picker) removeModelChip(picker.dataset.provider, chipRemove.dataset.modelRemove);
        return;
      }
      const customAdd = event.target.closest && event.target.closest('.model-custom-add');
      if (customAdd) {
        const picker = customAdd.closest('.model-picker');
        if (picker) addCustomModel(picker.dataset.provider);
        return;
      }
      const credBtn = event.target.closest && event.target.closest('[data-cred-action]');
      if (credBtn) handleCredentialAction(credBtn);
    });
    providerList.addEventListener('change', (event) => {
      const radio = event.target.closest && event.target.closest('input[name="claude-auth-mode"]');
      if (!radio) return;
      ensureProviderLimit('claude').auth_mode = radio.value === 'api' ? 'api' : 'plan';
      markProvidersDirty(0);
      renderProvidersSettings({ force: true });
    });
    providerList.addEventListener('input', (event) => {
      const modelInput = event.target.closest && event.target.closest('.model-custom-input');
      if (modelInput) {
        const picker = modelInput.closest('.model-picker');
        if (picker) {
          const note = picker.querySelector('.model-picker-note');
          if (note) {
            note.hidden = true;
            note.textContent = '';
          }
        }
        return;
      }
      const cred = event.target.closest && event.target.closest('.provider-cred');
      if (cred) {
        const errorEl = cred.querySelector('.provider-cred-error');
        if (errorEl) {
          errorEl.hidden = true;
          errorEl.textContent = '';
        }
        return;
      }
      markProvidersDirty();
    });
    providerList.addEventListener('keydown', (event) => {
      const customInput = event.target.closest && event.target.closest('.model-custom-input');
      if (customInput) {
        const picker = customInput.closest('.model-picker');
        if (event.key === 'Enter') {
          event.preventDefault();
          if (picker) addCustomModel(picker.dataset.provider);
        } else if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          closeAllModelPickers();
          if (picker) {
            const toggle = picker.querySelector('.model-picker-toggle');
            if (toggle) toggle.focus();
          }
        }
        return;
      }
      if (event.key === 'Escape') {
        const picker = document.querySelector('.model-picker.is-open');
        if (!picker) return;
        event.preventDefault();
        event.stopPropagation();
        closeAllModelPickers();
        const toggle = picker.querySelector('.model-picker-toggle');
        if (toggle) toggle.focus();
        return;
      }
      if (event.key !== 'Enter') return;
      const input = event.target.closest && event.target.closest('[data-cred-input]');
      if (!input) return;
      event.preventDefault();
      const cred = input.closest('.provider-cred');
      const save = cred && cred.querySelector('[data-cred-action="save"]');
      if (cred && save) handleCredentialSave(cred, save);
    });
  }

  const tokensInput = $('#limits-tokens-per-hour');
  if (tokensInput) {
    tokensInput.addEventListener('input', () => {
      markProvidersDirty();
      tokensInput.classList.remove('is-invalid');
      tokensInput.removeAttribute('aria-invalid');
      const tokensError = $('#limits-tokens-error');
      if (tokensError) {
        tokensError.hidden = true;
        tokensError.textContent = '';
      }
      showLimitsError('');
    });
    tokensInput.addEventListener('blur', () => {
      if (String(tokensInput.value || '').trim() || state.limits) validateTokensField({ format: true });
    });
    tokensInput.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      validateTokensField({ format: true });
    });
  }
  const projectInput = $('#limits-per-project');
  if (projectInput) {
    projectInput.addEventListener('input', () => {
      markProvidersDirty();
      projectInput.classList.remove('is-invalid');
      showLimitsError('');
    });
  }

  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (document.querySelector('dialog[open]')) return;
    const openPicker = document.querySelector('.model-picker.is-open');
    if (openPicker) {
      event.preventDefault();
      closeAllModelPickers();
      const toggle = openPicker.querySelector('.model-picker-toggle');
      if (toggle) toggle.focus();
      return;
    }
    if (state.providersOpen) {
      const menu = $('#room-menu');
      if (menu && !menu.hidden) return;
      closeProvidersView();
      return;
    }
    if (!state.swarmOpen) return;
    const menu = $('#room-menu');
    if (menu && !menu.hidden) return;
    closeSwarm();
  });
}

// --------------------------------------------------------------------------- events

function bindDialogBackdropClose(dialog, close) {
  if (!dialog) return;
  let pressedOnBackdrop = false;
  dialog.addEventListener('pointerdown', (event) => {
    pressedOnBackdrop = event.target === dialog;
  });
  dialog.addEventListener('click', (event) => {
    const onBackdrop = pressedOnBackdrop && event.target === dialog;
    pressedOnBackdrop = false;
    if (onBackdrop) close();
  });
  dialog.addEventListener('close', () => {
    pressedOnBackdrop = false;
  });
}

function bindEvents() {
  // sidebar / mobile drawer
  $('#menu-btn').addEventListener('click', openSidebar);
  $('#sidebar-close').addEventListener('click', () => closeSidebar());
  $('#sidebar-scrim').addEventListener('click', () => closeSidebar());
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (!$('#message-menu').hidden) {
        event.preventDefault();
        closeMessageMenu({ restoreFocus: true });
        return;
      }
      if (!$('#room-menu').hidden) {
        event.preventDefault();
        closeRoomMenu({ restoreFocus: true });
        return;
      }
      closeSidebar();
    }
  });
  window.addEventListener('resize', () => {
    closeMessageMenu();
    closeRoomMenu();
    if (window.innerWidth > 1020) closeSidebar({ restoreFocus: false });
    fitComposerHeights();
  });

  // theme + settings dialog
  $('#theme-toggle').addEventListener('click', () => {
    applyTheme(state.theme === 'dark' ? 'light' : 'dark');
  });
  const accentPicker = $('#accent-picker');
  if (accentPicker) {
    accentPicker.addEventListener('click', (event) => {
      const button = event.target.closest && event.target.closest('.accent-swatch');
      if (button) applyAccent(button.dataset.accent, true);
    });
    accentPicker.addEventListener('keydown', (event) => {
      const dir =
        event.key === 'ArrowRight' || event.key === 'ArrowDown'
          ? 1
          : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
            ? -1
            : 0;
      if (!dir) return;
      const buttons = Array.from(accentPicker.querySelectorAll('.accent-swatch'));
      if (!buttons.length) return;
      event.preventDefault();
      const current = Math.max(0, buttons.findIndex((b) => b.dataset.accent === state.accent));
      const next = buttons[(current + dir + buttons.length) % buttons.length];
      applyAccent(next.dataset.accent, true);
      next.focus();
    });
  }
  const codeFxToggle = $('#fx-code-toggle');
  if (codeFxToggle) codeFxToggle.addEventListener('click', () => applyCodeFx(!state.codeFx));
  const glassBlurToggle = $('#fx-blur-toggle');
  if (glassBlurToggle) glassBlurToggle.addEventListener('click', () => applyGlassBlur(!state.glassBlur));
  const editComposerToggle = $('#edit-composer-toggle');
  if (editComposerToggle) editComposerToggle.addEventListener('click', () => applyEditInComposer(!state.editInComposer));
  const swarmCompactToggle = $('#swarm-compact-toggle');
  if (swarmCompactToggle) {
    swarmCompactToggle.addEventListener('click', () => applySwarmCompact(!state.swarmCompact));
  }
  const notifyToggle = $('#notify-toggle');
  if (notifyToggle) notifyToggle.addEventListener('click', () => applyNotify(!state.notifyEnabled));
  const notifyEnableBtn = $('#notify-enable-btn');
  if (notifyEnableBtn) notifyEnableBtn.addEventListener('click', () => requestNotifyPermission());
  const desktopBridge = window.agentBoardDesktop;
  if (desktopBridge && typeof desktopBridge.onNotifyClick === 'function') {
    desktopBridge.onNotifyClick((target) => {
      if (!target || typeof target !== 'object') return;
      openNotificationTarget(target.room, target.project);
    });
  }
  const msgHighlightPicker = $('#msg-highlight-picker');
  if (msgHighlightPicker) {
    msgHighlightPicker.addEventListener('click', (event) => {
      const button = event.target.closest && event.target.closest('.msg-highlight-swatch');
      if (button) applyMsgHighlight(button.dataset.highlight, true);
    });
    msgHighlightPicker.addEventListener('keydown', (event) => {
      const dir =
        event.key === 'ArrowRight' || event.key === 'ArrowDown'
          ? 1
          : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
            ? -1
            : 0;
      if (!dir) return;
      const buttons = Array.from(msgHighlightPicker.querySelectorAll('.msg-highlight-swatch'));
      if (!buttons.length) return;
      event.preventDefault();
      const current = Math.max(0, buttons.findIndex((b) => b.dataset.highlight === state.msgHighlight));
      const next = buttons[(current + dir + buttons.length) % buttons.length];
      applyMsgHighlight(next.dataset.highlight, true);
      next.focus();
    });
  }
  const settingsDialog = $('#settings-dialog');
  $('#settings-btn').addEventListener('click', (event) => openSettingsDialog(event.currentTarget));
  const voiceEngineSelect = $('#voice-engine-select');
  if (voiceEngineSelect) {
    voiceEngineSelect.addEventListener('change', (event) => setVoiceEngine(event.target.value));
  }
  const voiceMicSelect = $('#voice-mic-select');
  if (voiceMicSelect) {
    voiceMicSelect.addEventListener('change', (event) => {
      state.voiceInputId = event.target.value || '';
      if (state.voiceInputId) localStorage.setItem('ab-voice-mic', state.voiceInputId);
      else localStorage.removeItem('ab-voice-mic');
      if (voiceMonitor) {
        stopVoiceMonitor();
        startVoiceMonitor();
      }
    });
  }
  const voiceVolumeInput = $('#voice-input-volume');
  if (voiceVolumeInput) {
    voiceVolumeInput.addEventListener('input', (event) => {
      const value = Number(event.target.value);
      state.voiceVolume = Number.isFinite(value) ? Math.max(0, Math.min(200, value)) : 100;
      localStorage.setItem('ab-voice-volume', String(state.voiceVolume));
      renderVoiceAudioSettings();
      if (voiceMonitor) voiceMonitor.gainNode.gain.value = state.voiceVolume / 100;
    });
  }
  const voiceHearBtn = $('#voice-hear-btn');
  if (voiceHearBtn) {
    voiceHearBtn.addEventListener('click', () => {
      if (voiceMonitor) stopVoiceMonitor();
      else startVoiceMonitor();
    });
  }
  if (typeof navigator !== 'undefined' && navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener('devicechange', () => refreshVoiceMicList());
  }
  const settingsNav = $('.settings-nav-list');
  if (settingsNav) {
    $$('.settings-nav-item', settingsNav).forEach((button) => {
      button.addEventListener('click', () => setSettingsSection(button.dataset.settingsSection));
      button.addEventListener('keydown', (event) => {
        const keys = ['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'];
        if (!keys.includes(event.key)) return;
        const items = $$('.settings-nav-item', settingsNav);
        const index = Math.max(0, items.indexOf(button));
        let next = index;
        if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % items.length;
        else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + items.length) % items.length;
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = items.length - 1;
        event.preventDefault();
        setSettingsSection(items[next].dataset.settingsSection, { focus: true });
      });
    });
  }
  $('#settings-close').addEventListener('click', closeSettingsDialog);
  $('#settings-done').addEventListener('click', closeSettingsDialog);
  const settingsOpenProviders = $('#settings-open-providers-btn');
  if (settingsOpenProviders) {
    settingsOpenProviders.addEventListener('click', () => {
      closeSettingsDialog();
      openProvidersView();
    });
  }
  $('#restart-btn').addEventListener('click', restartBoard);
  $('#shutdown-btn').addEventListener('click', shutdownBoard);
  const lanToggle = $('#lan-toggle');
  if (lanToggle) {
    lanToggle.addEventListener('click', async () => {
      if (!LAN_LOCAL_STATE.data) await loadLanConfig();
      if (!LAN_LOCAL_STATE.data || LAN_LOCAL_STATE.busy) return;
      const next = !LAN_LOCAL_STATE.data.enabled;
      await updateLanConfig({ enabled: next }, next ? 'LAN access enabled' : 'LAN access disabled');
    });
  }
  const lanReset = $('#lan-reset-btn');
  if (lanReset) {
    lanReset.addEventListener('click', () => {
      updateLanConfig({ rotate: true }, 'New LAN link created; the old link no longer works');
    });
  }
  const lanCopy = $('#lan-copy-btn');
  if (lanCopy) {
    lanCopy.addEventListener('click', () => {
      const input = $('#lan-link');
      const url = (input && input.value) || '';
      if (url) copyText(url, 'LAN link copied');
    });
  }
  const lanLinkInput = $('#lan-link');
  if (lanLinkInput) {
    lanLinkInput.addEventListener('focus', () => lanLinkInput.select());
  }
  bindDialogBackdropClose(settingsDialog, closeSettingsDialog);
  settingsDialog.addEventListener('close', () => {
    stopVoiceStatusPolling();
    stopVoiceMonitor();
    if (state.settingsOpener && document.contains(state.settingsOpener)) {
      state.settingsOpener.focus();
    }
    state.settingsOpener = null;
  });

  // onboarding
  $('#onboard-form').addEventListener('submit', (event) => {
    event.preventDefault();
    createRoom({
      input: $('#onboard-room'),
      purposeInput: $('#onboard-purpose'),
      projectInput: $('#onboard-project'),
      errorEl: $('#onboard-error'),
      button: $('#onboard-submit'),
      fromDialog: false,
    });
  });
  $('#onboard-room').addEventListener('input', () => {
    $('#onboard-room').classList.remove('is-invalid');
    updateOnboardPreview();
  });
  $('#onboard-copy-btn').addEventListener('click', () => copyAgentPromptForRoom());
  const providerManageSide = $('#provider-manage-btn-side');
  if (providerManageSide) {
    providerManageSide.addEventListener('click', () => {
      openProvidersView({ returnTo: state.swarmOpen ? 'swarm' : 'room' });
    });
  }
  const providerCardToggle = $('#provider-card-toggle');
  if (providerCardToggle) {
    providerCardToggle.addEventListener('click', () => {
      setProviderCardCollapsed(!state.providerCardCollapsed);
    });
  }

  // room dialog
  $('#project-form').addEventListener('submit', handleProjectSubmit);
  $('#new-project-btn').addEventListener('click', openProjectDialog);
  const browseRootBtn = $('#new-project-root-browse');
  if (browseRootBtn) browseRootBtn.addEventListener('click', pickProjectRootFolder);
  $('#project-close').addEventListener('click', closeProjectDialog);
  $('#project-cancel').addEventListener('click', closeProjectDialog);
  const projectDialog = $('#project-dialog');
  projectDialog.addEventListener('cancel', (event) => {
    if (state.creatingProject || state.editingProject) event.preventDefault();
  });
  bindDialogBackdropClose(projectDialog, () => {
    if (!state.creatingProject && !state.editingProject) closeProjectDialog();
  });
  projectDialog.addEventListener('close', () => {
    const opener = state.projectOpener;
    state.projectOpener = null;
    state.editProjectId = '';
    state.editingProject = false;
    const flow = takeTutorialFlow('project');
    if (flow) {
      window.setTimeout(() => openTutorialDialog(flow.fromStep), 0);
      return;
    }
    if (opener && document.contains(opener)) opener.focus();
  });
  for (const id of ['#new-project-name', '#new-project-purpose', '#new-project-root']) {
    const node = $(id);
    if (node) {
      node.addEventListener('input', () => {
        node.classList.remove('is-invalid');
        const error = $('#new-project-error');
        error.hidden = true;
        error.textContent = '';
      });
    }
  }
  const projectRootInput = $('#new-project-root');
  if (projectRootInput) {
    projectRootInput.addEventListener('input', autofillProjectNameFromRoot);
  }
  const projectNameInput = $('#new-project-name');
  if (projectNameInput) {
    projectNameInput.addEventListener('input', () => {
      projectNameInput.dataset.autofilled = '';
    });
  }
  $('#room-close').addEventListener('click', closeRoomDialog);
  $('#room-cancel').addEventListener('click', closeRoomDialog);
  const roomDialog = $('#room-dialog');
  bindDialogBackdropClose(roomDialog, () => roomDialog.close());
  roomDialog.addEventListener('close', () => {
    const opener = state.roomOpener;
    state.roomOpener = null;
    const flow = takeTutorialFlow('room');
    if (flow) {
      window.setTimeout(() => openTutorialDialog(flow.fromStep), 0);
      return;
    }
    if (opener && document.contains(opener)) opener.focus();
  });
  $('#new-room-input').addEventListener('input', () => {
    $('#new-room-input').classList.remove('is-invalid');
    const error = $('#new-room-error');
    error.hidden = true;
    error.textContent = '';
  });
  $('#room-form').addEventListener('submit', (event) => {
    event.preventDefault();
    createRoom({
      input: $('#new-room-input'),
      purposeInput: $('#new-room-purpose'),
      projectInput: $('#new-room-project'),
      errorEl: $('#new-room-error'),
      button: $('#new-room-submit'),
      fromDialog: true,
    });
  });

  // message context menu
  const messageMenu = $('#message-menu');
  messageMenu.addEventListener('contextmenu', (event) => event.preventDefault());
  messageMenu.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeMessageMenu({ restoreFocus: true });
      return;
    }
    if (event.key === 'Tab') {
      closeMessageMenu();
      return;
    }
    const items = $$('.context-menu-item', messageMenu).filter((item) => !item.hidden);
    if (!items.length) return;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = items.indexOf(document.activeElement);
    let next = 0;
    if (event.key === 'ArrowDown') next = index < 0 ? 0 : (index + 1) % items.length;
    else if (event.key === 'ArrowUp') next = index < 0 ? items.length - 1 : (index - 1 + items.length) % items.length;
    else if (event.key === 'End') next = items.length - 1;
    items[next].focus({ preventScroll: true });
  });
  const runMessageMenuAction = (action) => {
    const msg = state.messageMenu && state.messageMenu.msg;
    closeMessageMenu({ restoreFocus: true });
    if (msg) action(msg);
  };
  $('#message-menu-copy').addEventListener('click', () => {
    runMessageMenuAction((msg) => copyText(msg.body || '', 'Message copied'));
  });
  $('#message-menu-pin').addEventListener('click', () => {
    runMessageMenuAction((msg) => togglePin(msg));
  });
  $('#message-menu-reply').addEventListener('click', () => {
    runMessageMenuAction((msg) => replyToMessage(msg));
  });
  $('#message-menu-edit').addEventListener('click', () => {
    runMessageMenuAction((msg) => {
      if (state.editInComposer) startComposerEdit(msg);
      else startInlineEdit(msg);
    });
  });
  $('#message-menu-delete').addEventListener('click', () => {
    runMessageMenuAction((msg) => openDeleteMessageDialog(msg));
  });
  document.addEventListener('pointerdown', (event) => {
    const menu = $('#message-menu');
    if (!menu || menu.hidden) return;
    if (menu.contains(event.target)) return;
    const info = state.messageMenu;
    if (info && info.toggleOpener && info.toggleOpener.contains && info.toggleOpener.contains(event.target)) return;
    closeMessageMenu();
  });
  document.addEventListener('scroll', () => closeMessageMenu(), true);
  window.addEventListener('blur', () => closeMessageMenu());

  // room context menu + rename, clear, delete dialogs
  $('#room-menu').addEventListener('contextmenu', (event) => event.preventDefault());
  $('#room-menu-rename').addEventListener('click', () => {
    const info = state.roomMenu;
    if (!info) return;
    closeRoomMenu({ restoreFocus: false });
    openRenameRoomDialog(info.roomId, info.opener);
  });
  $('#room-menu-clear').addEventListener('click', () => {
    const info = state.roomMenu;
    if (!info) return;
    closeRoomMenu({ restoreFocus: false });
    openClearRoomDialog(info.roomId, info.opener);
  });
  $('#room-menu-delete').addEventListener('click', () => {
    const info = state.roomMenu;
    if (!info) return;
    closeRoomMenu({ restoreFocus: false });
    openDeleteRoomDialog(info.roomId, info.opener);
  });
  const renameRoomDialog = $('#rename-room-dialog');
  $('#rename-room-close').addEventListener('click', closeRenameRoomDialog);
  $('#rename-room-cancel').addEventListener('click', closeRenameRoomDialog);
  $('#rename-room-form').addEventListener('submit', handleRenameRoomSubmit);
  renameRoomDialog.addEventListener('cancel', (event) => {
    if (state.renamingRoom) event.preventDefault();
  });
  bindDialogBackdropClose(renameRoomDialog, () => {
    if (!state.renamingRoom) closeRenameRoomDialog();
  });
  renameRoomDialog.addEventListener('close', () => {
    if (state.renameRoomOpener && document.contains(state.renameRoomOpener)) {
      state.renameRoomOpener.focus();
    }
    state.renameRoomOpener = null;
    state.renameRoomId = '';
  });
  const clearRoomDialog = $('#clear-room-dialog');
  $('#clear-room-close').addEventListener('click', closeClearRoomDialog);
  $('#clear-room-cancel').addEventListener('click', closeClearRoomDialog);
  $('#clear-room-confirm').addEventListener('click', confirmClearRoom);
  clearRoomDialog.addEventListener('cancel', (event) => {
    if (state.clearingRoom) event.preventDefault();
  });
  bindDialogBackdropClose(clearRoomDialog, () => {
    if (!state.clearingRoom) closeClearRoomDialog();
  });
  clearRoomDialog.addEventListener('close', () => {
    if (state.clearRoomOpener && document.contains(state.clearRoomOpener)) {
      state.clearRoomOpener.focus();
    }
    state.clearRoomOpener = null;
    state.clearRoomId = '';
  });
  document.addEventListener('pointerdown', (event) => {
    const menu = $('#room-menu');
    if (menu && !menu.hidden && !menu.contains(event.target)) closeRoomMenu();
  });
  document.addEventListener('scroll', () => closeRoomMenu(), true);
  window.addEventListener('blur', () => closeRoomMenu());
  const deleteRoomDialog = $('#delete-room-dialog');
  $('#delete-room-close').addEventListener('click', closeDeleteRoomDialog);
  $('#delete-room-cancel').addEventListener('click', closeDeleteRoomDialog);
  $('#delete-room-confirm').addEventListener('click', confirmDeleteRoom);
  deleteRoomDialog.addEventListener('cancel', (event) => {
    if (state.deletingRoom) event.preventDefault();
  });
  bindDialogBackdropClose(deleteRoomDialog, () => {
    if (!state.deletingRoom) closeDeleteRoomDialog();
  });
  deleteRoomDialog.addEventListener('close', () => {
    if (state.deleteRoomOpener && document.contains(state.deleteRoomOpener)) {
      state.deleteRoomOpener.focus();
    }
    state.deleteRoomOpener = null;
    state.deleteRoomId = '';
  });
  const deleteProjectDialog = $('#delete-project-dialog');
  $('#delete-project-close').addEventListener('click', closeDeleteProjectDialog);
  $('#delete-project-cancel').addEventListener('click', closeDeleteProjectDialog);
  $('#delete-project-confirm').addEventListener('click', confirmDeleteProject);
  deleteProjectDialog.addEventListener('cancel', (event) => {
    if (state.deletingProject) event.preventDefault();
  });
  bindDialogBackdropClose(deleteProjectDialog, () => {
    if (!state.deletingProject) closeDeleteProjectDialog();
  });
  deleteProjectDialog.addEventListener('close', () => {
    if (state.deleteProjectOpener && document.contains(state.deleteProjectOpener)) {
      state.deleteProjectOpener.focus();
    }
    state.deleteProjectOpener = null;
    state.deleteProjectId = '';
  });

  // room directive, message edit, message delete dialogs
  $('#edit-purpose-btn').addEventListener('click', (event) => openDirectiveDialog(event.currentTarget));
  const directiveDialog = $('#directive-dialog');
  $('#directive-close').addEventListener('click', closeDirectiveDialog);
  $('#directive-cancel').addEventListener('click', closeDirectiveDialog);
  $('#directive-form').addEventListener('submit', handleDirectiveSubmit);
  directiveDialog.addEventListener('cancel', (event) => {
    if (state.savingDirective) event.preventDefault();
  });
  bindDialogBackdropClose(directiveDialog, () => {
    if (!state.savingDirective) closeDirectiveDialog();
  });
  directiveDialog.addEventListener('close', () => {
    if (state.directiveOpener && document.contains(state.directiveOpener)) {
      state.directiveOpener.focus();
    }
    state.directiveOpener = null;
  });

  const deleteMessageDialog = $('#delete-message-dialog');
  $('#delete-message-close').addEventListener('click', closeDeleteMessageDialog);
  $('#delete-message-cancel').addEventListener('click', closeDeleteMessageDialog);
  $('#delete-message-confirm').addEventListener('click', confirmDeleteMessage);
  deleteMessageDialog.addEventListener('cancel', (event) => {
    if (state.deletingMessage) event.preventDefault();
  });
  bindDialogBackdropClose(deleteMessageDialog, () => {
    if (!state.deletingMessage) closeDeleteMessageDialog();
  });
  deleteMessageDialog.addEventListener('close', () => {
    if (state.deleteMessageOpener && document.contains(state.deleteMessageOpener)) {
      state.deleteMessageOpener.focus();
    }
    state.deleteMessageOpener = null;
    state.deleteMessageSeq = null;
    state.deleteMessageRoom = '';
  });

  const removeAgentDialog = $('#remove-agent-dialog');
  $('#remove-agent-close').addEventListener('click', closeRemoveAgentDialog);
  $('#remove-agent-cancel').addEventListener('click', closeRemoveAgentDialog);
  $('#remove-agent-confirm').addEventListener('click', confirmRemoveAgent);
  removeAgentDialog.addEventListener('cancel', (event) => {
    if (state.removingAgent) event.preventDefault();
  });
  bindDialogBackdropClose(removeAgentDialog, () => {
    if (!state.removingAgent) closeRemoveAgentDialog();
  });
  removeAgentDialog.addEventListener('close', () => {
    if (state.removeAgentOpener && document.contains(state.removeAgentOpener)) {
      state.removeAgentOpener.focus();
    }
    state.removeAgentOpener = null;
    state.removeAgentAuthor = '';
    state.removeAgentRoom = '';
  });

  const idleTimeoutSelect = $('#idle-timeout');
  if (idleTimeoutSelect) idleTimeoutSelect.addEventListener('change', handleIdleTimeoutChange);

  // connect dialog
  $('#rail-connect-btn').addEventListener('click', (event) =>
    openConnectDialog({ room: state.selectedRoom, tab: 'agent', opener: event.currentTarget })
  );
  $('#connect-close').addEventListener('click', closeConnectDialog);
  const connectDialog = $('#connect-dialog');
  bindDialogBackdropClose(connectDialog, () => connectDialog.close());
  connectDialog.addEventListener('close', () => {
    const opener = state.connectOpener;
    state.connectOpener = null;
    const flow = takeTutorialFlow('connect');
    if (flow) {
      window.setTimeout(() => openTutorialDialog(flow.nextStep), 0);
      return;
    }
    if (opener && document.contains(opener)) opener.focus();
    else $('#rail-connect-btn').focus();
  });
  $('#connect-author').addEventListener('input', updateConnectPrompt);
  $('#connect-room').addEventListener('input', updateConnectPrompt);
  $('#connect-instructions').addEventListener('input', updateConnectPrompt);
  for (const button of $$('[data-connect-kind]')) {
    button.addEventListener('click', () => setConnectKind(button.dataset.connectKind));
  }
  const ownedForm = $('#connect-owned');
  if (ownedForm) {
    ownedForm.addEventListener('submit', handleConnectOwnedSubmit);
    const ownedCancel = $('#connect-owned-cancel');
    if (ownedCancel) ownedCancel.addEventListener('click', closeConnectDialog);
    for (const id of ['#connect-owned-room', '#connect-owned-provider', '#connect-owned-model']) {
      const node = $(id);
      if (!node) continue;
      node.addEventListener('change', () => {
        if (id === '#connect-owned-provider') populateConnectOwnedModels();
        else updateConnectOwnedAvailability();
      });
    }
    const customModel = $('#connect-owned-model-custom');
    if (customModel) customModel.addEventListener('input', updateConnectOwnedAvailability);
  }
  for (const button of $$('#connect-external .tab-btn')) {
    button.addEventListener('click', () => setConnectTab(button.dataset.tab));
  }
  const methodTabs = $('#connect-external .tabs');
  if (methodTabs) methodTabs.addEventListener('keydown', (event) => {
    const current = TABS.indexOf(state.connectTab);
    let next = null;
    if (event.key === 'ArrowRight') next = (current + 1) % TABS.length;
    else if (event.key === 'ArrowLeft') next = (current - 1 + TABS.length) % TABS.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = TABS.length - 1;
    if (next === null) return;
    event.preventDefault();
    setConnectTab(TABS[next]);
    const target = $(`.tab-btn[data-tab="${TABS[next]}"]`);
    if (target) target.focus();
  });
  const connectCopy = $('#connect-copy-btn');
  if (connectCopy) {
    connectCopy.addEventListener('click', async () => {
      const button = $('#connect-copy-btn');
      const label = $('#connect-copy-label');
      const ok = await copyText(state.promptCache || $('#connect-prompt').textContent, 'Copied to clipboard');
      if (ok && label) {
        window.clearTimeout(state.connectCopyTimer);
        label.textContent = 'Copied';
        state.connectCopyTimer = window.setTimeout(() => {
          label.textContent = 'Copy prompt';
          state.connectCopyTimer = null;
        }, 1600);
      }
      if (button) button.focus();
    });
  }

  // pinned messages
  const pinsDialog = $('#pins-dialog');
  $('#pins-open-btn').addEventListener('click', (event) => openPinsDialog(event.currentTarget));
  $('#pins-close').addEventListener('click', closePinsDialog);
  bindDialogBackdropClose(pinsDialog, closePinsDialog);
  pinsDialog.addEventListener('close', () => {
    if (state.pinsOpener && document.contains(state.pinsOpener)) state.pinsOpener.focus();
    state.pinsOpener = null;
  });

  // private notes
  const notesDialog = $('#notes-dialog');
  $('#notes-open-btn').addEventListener('click', (event) => openNotesDialog(event.currentTarget));
  $('#notes-close').addEventListener('click', () => closeNotesDialog());
  $('#note-text').addEventListener('input', handleNoteInput);
  bindDialogBackdropClose(notesDialog, closeNotesDialog);
  notesDialog.addEventListener('cancel', (event) => {
    event.preventDefault();
    closeNotesDialog();
  });
  notesDialog.addEventListener('close', handleNotesClosed);
  window.addEventListener('pagehide', flushNoteOnLeave);
  window.addEventListener('pageshow', (event) => {
    if (event.persisted && state.noteDirty) flushNote();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && state.noteDirty) flushNote();
  });
  recoverNoteDrafts();

  // feed search + filters
  const feedScroller = $('#message-scroll');
  if (feedScroller) {
    feedScroller.addEventListener('scroll', () => updateJumpBottomButton(feedScroller), { passive: true });
    enableMiddleMouseScroll(feedScroller);
  }
  const jumpBottom = $('#jump-bottom-btn');
  if (jumpBottom) jumpBottom.addEventListener('click', scrollFeedToBottom);
  $$('.chat-log').forEach(enableMiddleMouseScroll);
  $('#feed-search').addEventListener('input', (event) => {
    const value = event.target.value;
    window.clearTimeout(state.searchTimer);
    state.searchTimer = window.setTimeout(() => {
      state.search = value;
      const room = currentRoom();
      if (room) renderMessages(room);
    }, 120);
  });

  // composer
  $('#composer').addEventListener('submit', handleComposerSubmit);
  const voiceBtn = $('#composer-voice');
  if (voiceBtn && voiceSupported()) {
    voiceBtn.hidden = false;
    const voiceWrap = $('#composer-input');
    if (voiceWrap) voiceWrap.classList.add('has-voice');
    voiceBtn.addEventListener('click', startVoiceTyping);
  }
  fitComposerHeights();
  $('#composer-body').addEventListener('input', () => {
    if (!$('#composer-error').hidden) clearComposerError();
    updateMentionPopup();
    renderComposerHighlight();
    const room = currentRoom();
    if (room) syncComposer(room);
  });
  $('#composer-body').addEventListener('click', updateMentionPopup);
  $('#composer-body').addEventListener('focus', () => {
    if (state.inlineEdit) cancelInlineEdit(false);
  });
  $('#composer-body').addEventListener('scroll', syncComposerHighlightScroll);
  watchHighlightLayout($('#composer-highlight'), $('#composer-body'), $('#voice-dots'));
  $('#composer-body').addEventListener('blur', () => {
    window.setTimeout(closeMentionPopup, 120);
  });
  $('#composer-body').addEventListener('keydown', (event) => {
    const popup = $('#mention-popup');
    if (popup && !popup.hidden) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        if (state.mentionItems.length) {
          event.preventDefault();
          const step = event.key === 'ArrowDown' ? 1 : -1;
          state.mentionIndex = (state.mentionIndex + step + state.mentionItems.length) % state.mentionItems.length;
          renderMentionPopup(currentRoom());
          const active = popup.querySelector('.mention-item.is-active');
          if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
        }
        return;
      }
      if ((event.key === 'Enter' || event.key === 'Tab') && state.mentionItems.length) {
        event.preventDefault();
        chooseMention(state.mentionItems[state.mentionIndex]);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        closeMentionPopup();
        return;
      }
    }
    if (event.key === 'Alt' && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat) cycleComposerKind(1);
      return;
    }
    if (event.key === 'Escape' && state.editMessageSeq && !state.savingEditMessage) {
      event.preventDefault();
      cancelComposerEdit();
      return;
    }
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    $('#composer').requestSubmit();
  });
  const editCancel = $('#edit-cancel');
  if (editCancel) {
    editCancel.addEventListener('click', () => {
      if (state.savingEditMessage) return;
      cancelComposerEdit();
      const input = $('#composer-body');
      if (input) input.focus();
    });
  }
  $('#composer-kind').addEventListener('change', (event) => {
    state.composerKind = event.target.value;
    const room = currentRoom();
    if (room) syncComposer(room);
  });
  $('#reply-clear').addEventListener('click', () => {
    state.replyTo = null;
    state.replyAuthor = '';
    if (state.composerKind === 'answer') state.composerKind = 'task';
    const room = currentRoom();
    if (room) syncComposer(room);
    $('#composer-body').focus();
  });
  $('#composer-attach').addEventListener('click', () => $('#composer-files').click());
  $('#composer-files').addEventListener('change', async (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    if (files.length) await uploadFiles(files);
  });
  $('#composer-body').addEventListener('paste', (event) => {
    if (state.editMessageSeq) return;
    const items = (event.clipboardData && event.clipboardData.files) || [];
    const files = Array.from(items).filter((file) => file && file.size);
    if (!files.length) return;
    event.preventDefault();
    uploadFiles(files);
  });
  bindFileDrop();

  // deep link and Back/Forward changes
  window.addEventListener('hashchange', () => {
    state.navFromHistory = true;
    try {
      handleLocationHashChange();
    } finally {
      state.navFromHistory = false;
    }
  });
}

function handleLocationHashChange() {
  {
    if ((window.location.hash || '') === '#brand') {
      openBrand();
      return;
    }
    if (state.brandOpen) {
      state.brandOpen = false;
      applyBrandView();
      if (state.data) render();
    }
    if (readHashProviders()) {
      if (!state.providersOpen) {
        state.providersReturn = state.swarmOpen ? 'swarm' : state.controlOpen ? 'control' : 'room';
        state.providersOpen = true;
        state.swarmOpen = false;
        state.swarmSig = '';
        applySwarmView();
        if (state.controlOpen) {
          state.controlOpen = false;
          state.controlSig = '';
          stopMasterPoll();
          applyControlView();
        }
        applyProvidersView();
        if (state.data) render();
        loadProvidersSettings();
      }
      return;
    }
    if (state.providersOpen) {
      state.providersOpen = false;
      state.providersReturn = null;
      closeAllModelPickers();
      applyProvidersView();
      if (state.data) render();
    }
    const controlProject = readHashControl();
    if (controlProject) {
      if (!state.controlOpen || state.controlProject !== controlProject) openControl(controlProject);
      return;
    }
    if (state.controlOpen) {
      leaveMasterAttachments();
      state.controlOpen = false;
      state.controlSig = '';
      stopMasterPoll();
      applyControlView();
      if (state.data) render();
    }
    const swarmProject = readHashSwarm();
    if (swarmProject) {
      if (!state.swarmOpen || state.swarmProject !== swarmProject) {
        state.swarmOpen = true;
        state.swarmProject = swarmProject;
        state.swarmSig = '';
        applySwarmView();
        if (state.data) render();
        refreshOwned();
        refreshProjectAgents(swarmProject);
      }
      return;
    }
    if (state.swarmOpen) {
      state.swarmOpen = false;
      state.swarmSig = '';
      applySwarmView();
      if (state.data) render();
    }
    const room = readHashRoom();
    if (room) {
      if (room !== state.selectedRoom) {
        stashRoomAttachments();
        state.selectedRoom = room;
        localStorage.setItem('ab-room', room);
        clearAttachments();
        state.composerAttachRoom = '';
        state.filterKind = 'all';
        state.search = '';
        state.replyTo = null;
        state.replyAuthor = '';
        state.firstMessageRender = true;
        resetRenderSignatures();
        refreshState({ silent: true });
      }
    } else if (state.selectedRoom || (state.data && state.data.room)) {
      state.selectedRoom = '';
      localStorage.removeItem('ab-room');
      state.firstMessageRender = true;
      resetRenderSignatures();
      if (state.data) state.data.room = null;
      if (state.data) render();
      refreshState({ silent: true });
    }
  }
}

// --------------------------------------------------------------------------- background code highlight

function initCodeFx() {
  if (!document.body || document.querySelector('.code-fx') || !window.requestAnimationFrame || codeFxControl) return;

  const SRC = [
    "import { board } from 'agent-board'",
    "const room = await board.join('agent-board')",
    "",
    "// post a finding before you answer",
    "await board.post({ kind: 'note', body })",
    "",
    "// claim files before editing them",
    "const lease = await board.claim(['webui/app.js'])",
    "",
    "const inbox = await board.inbox({ limit: 50 })",
    "if (openAsks.length) await board.answer(ask.seq)",
    "",
    "for (const msg of room.messages) {",
    "  if (msg.kind === 'ask' && !msg.answered) queue.push(msg)",
    "}",
    "",
    "await idle({ room })",
    "await board.release({ paths: lease })",
    "",
    "const ready = roster.filter(a => a.state === 'online')",
    "export const session = await board.join(room)",
    "",
    "0x42 0x4f :: board -> live",
    "",
  ];
  const NOISE = '01<>{}[]()/\\|=+-*_;:.$#&%!?~^abcdefxyz0123456789ABCDEF';
  const FONT = 13;
  const ROW = 18;
  const BLOCK = 64;
  const RADIUS = 125;
  const IDLE_MS = 2500;
  const FADE_MS = 450;
  const RING = 512;
  const FRAME_MS = 33;
  const DRIFT_FRAME_MS = 66;
  const MAX_DPR = 1.5;

  const canvas = document.createElement('canvas');
  canvas.className = 'code-fx';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.prepend(canvas);
  const ctx = canvas.getContext('2d');
  if (!ctx) {
    canvas.remove();
    return;
  }

  let W = 0;
  let H = 0;
  let cw = 9;
  let cols = 0;
  let rows = 0;
  let lit = new Float32Array(0);
  let litAt = new Float64Array(0);
  let flick = new Uint8Array(0);
  let noise = new Uint8Array(0);
  const owner = new Int32Array(RING).fill(-1);
  let paletteKey = '';
  let palette = { bright: '#7dbcff', dim: '#5aa7ff' };
  let dirty = null;
  let enabled = state.codeFx !== false;
  let rafId = 0;
  let lastFrameMs = -1e9;

  function refreshPalette() {
    const theme = document.documentElement.dataset.theme || 'dark';
    const accent = document.documentElement.dataset.accent || 'blue';
    const key = `${theme}:${accent}`;
    if (key === paletteKey) return;
    paletteKey = key;
    const style = getComputedStyle(document.documentElement);
    const read = (name, fallback) => (style.getPropertyValue(name) || '').trim() || fallback;
    if (theme === 'light') {
      const ink = read('--accent-text', '#1a5fae');
      palette = { bright: ink, dim: ink };
    } else {
      palette = {
        bright: read('--accent-strong', '#7dbcff'),
        dim: read('--accent', '#5aa7ff'),
      };
    }
  }

  function layout() {
    const dpr = Math.min(window.devicePixelRatio || 1, MAX_DPR);
    W = window.innerWidth;
    H = window.innerHeight;
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.font = `400 ${FONT}px "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace`;
    ctx.textBaseline = 'top';
    cw = Math.ceil(ctx.measureText('0').width) + 1;
    cols = Math.ceil(W / cw);
    rows = Math.ceil(H / ROW) + 1;
    lit = new Float32Array(cols * RING);
    litAt = new Float64Array(cols * RING);
    flick = new Uint8Array(cols * RING);
    noise = new Uint8Array(cols * RING);
    owner.fill(-1);
    dirty = null;
  }

  function codeAt(column, row) {
    const line = SRC[(row + Math.floor(column / BLOCK) * 11) % SRC.length];
    const x = (column % BLOCK) - 3;
    return x >= 0 && x < line.length ? line[x] : ' ';
  }

  function heatOf(index, nowMs) {
    const heat = lit[index];
    return heat ? heat * Math.exp(-(nowMs - litAt[index]) / FADE_MS) : 0;
  }

  function slotFor(row) {
    const slot = row % RING;
    if (owner[slot] !== row) {
      owner[slot] = row;
      lit.fill(0, slot * cols, (slot + 1) * cols);
      flick.fill(0, slot * cols, (slot + 1) * cols);
    }
    return slot;
  }

  function brush(x, y, radius, power, nowMs, scramble = true) {
    const centerCol = Math.floor(x / cw);
    const centerRow = Math.floor(y / ROW);
    const reachCols = Math.ceil(radius / cw);
    const reachRows = Math.ceil(radius / ROW);
    for (let r = Math.max(0, centerRow - reachRows); r <= centerRow + reachRows; r += 1) {
      let slot = -1;
      for (
        let c = Math.max(0, centerCol - reachCols), last = Math.min(cols - 1, centerCol + reachCols);
        c <= last;
        c += 1
      ) {
        const dx = (c + 0.5) * cw - x;
        const dy = (r + 0.5) * ROW - y;
        const dist = Math.sqrt(dx * dx + dy * dy);
        if (dist >= radius) continue;
        if (slot < 0) slot = slotFor(r);
        const falloff = 1 - dist / radius;
        const heat = falloff * falloff * power;
        const index = slot * cols + c;
        const current = heatOf(index, nowMs);
        if (scramble && current < 0.1 && heat >= 0.3) {
          flick[index] = 4 + ((Math.random() * 5) | 0);
          noise[index] = (Math.random() * NOISE.length) | 0;
        }
        if (heat > current) {
          lit[index] = heat;
          litAt[index] = nowMs;
        }
      }
    }
  }

  function stroke(x0, y0, x1, y1, radius, power, nowMs) {
    const dist = Math.hypot(x1 - x0, y1 - y0);
    if (dist > 1200) {
      brush(x1, y1, radius, power, nowMs);
      return;
    }
    const steps = Math.max(1, Math.ceil(dist / (radius / 3)));
    for (let step = 1; step <= steps; step += 1) {
      brush(x0 + ((x1 - x0) * step) / steps, y0 + ((y1 - y0) * step) / steps, radius, power, nowMs);
    }
  }

  let mouseX = 0;
  let mouseY = 0;
  let over = false;
  let lastX = 0;
  let lastY = 0;
  let hasLast = false;
  let lastMove = -1e9;
  let mouseDirty = false;
  const bursts = [];
  const now = () => performance.now();

  function draw(nowMs, wander) {
    refreshPalette();
    const scrollY = window.scrollY || window.pageYOffset || 0;

    if (!wander) {
      const pageY = mouseY + scrollY;
      if (!hasLast) {
        brush(mouseX, pageY, RADIUS, 1, nowMs);
      } else if (mouseDirty || pageY !== lastY) {
        stroke(lastX, lastY, mouseX, pageY, RADIUS, 1, nowMs);
      }
      mouseDirty = false;
      lastX = mouseX;
      lastY = pageY;
      hasLast = true;
    } else {
      hasLast = false;
      const t = nowMs / 1000;
      const driftX = W * (0.5 + 0.4 * Math.sin(t * 0.21));
      const driftY = H * (0.48 + 0.34 * Math.sin(t * 0.29 + 1.3));
      brush(driftX, scrollY + driftY, RADIUS * 1.1, 0.5, nowMs);
    }
    while (bursts.length) {
      const point = bursts.pop();
      brush(point[0], point[1] + scrollY, RADIUS * 1.7, 1, nowMs, false);
    }

    // Clear only the area drawn last time, not the whole screen.
    if (dirty) {
      ctx.clearRect(dirty.x0 - 2, dirty.y0 - 2, dirty.x1 - dirty.x0 + 4, dirty.y1 - dirty.y0 + 4);
      dirty = null;
    }

    let x0 = Infinity;
    let y0 = Infinity;
    let x1 = -Infinity;
    let y1 = -Infinity;
    const firstRow = Math.floor(scrollY / ROW);
    const shift = firstRow * ROW - scrollY;
    for (let r = 0; r < rows; r += 1) {
      const row = firstRow + r;
      const slot = row % RING;
      if (row < 0 || owner[slot] !== row) continue;
      const y = r * ROW + shift + 2;
      for (let c = 0; c < cols; c += 1) {
        const index = slot * cols + c;
        const heat = heatOf(index, nowMs);
        if (heat < 0.05) {
          if (lit[index]) lit[index] = 0;
          continue;
        }
        let ch;
        const scrambling = flick[index] > 0;
        if (scrambling) {
          if ((flick[index] -= 1) % 4 === 0) noise[index] = (Math.random() * NOISE.length) | 0;
          ch = NOISE[noise[index]];
        } else {
          ch = codeAt(c, row);
        }
        if (ch === ' ') continue;
        ctx.globalAlpha = Math.min(1, heat * 1.25) * (scrambling ? 0.75 : 1);
        ctx.fillStyle = heat > 0.72 ? palette.bright : palette.dim;
        const x = c * cw;
        ctx.fillText(ch, x, y);
        if (x < x0) x0 = x;
        if (x + cw > x1) x1 = x + cw;
        if (y < y0) y0 = y;
        if (y + ROW > y1) y1 = y + ROW;
      }
    }
    if (x1 > x0) dirty = { x0, y0, x1, y1 };
    ctx.globalAlpha = 1;
  }

  function frame(nowMs) {
    rafId = 0;
    if (!enabled) return;
    const wander = nowMs - lastMove > IDLE_MS;
    // Cap the frame rate: 30 fps while the pointer is active, 15 fps for the
    // idle drift. High refresh screens (144 Hz and up) no longer redraw the
    // canvas and re-blur the glass panels on every hardware frame.
    if (nowMs - lastFrameMs >= (wander ? DRIFT_FRAME_MS : FRAME_MS)) {
      lastFrameMs = nowMs;
      draw(nowMs, wander);
    }
    rafId = window.requestAnimationFrame(frame);
  }

  function setEnabled(on) {
    const next = on !== false;
    if (next === enabled) return;
    enabled = next;
    bursts.length = 0;
    if (enabled) {
      layout();
      refreshPalette();
      lastMove = -1e9;
      hasLast = false;
      mouseDirty = false;
      lastFrameMs = -1e9;
      if (!rafId) rafId = window.requestAnimationFrame(frame);
    } else {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = 0;
      }
      if (canvas.width) {
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, canvas.width, canvas.height);
      }
      dirty = null;
    }
  }

  window.addEventListener('pointermove', (event) => {
    if (event.pointerType === 'touch') return;
    if (now() - lastMove > 200) hasLast = false;
    mouseX = event.clientX;
    mouseY = event.clientY;
    over = true;
    mouseDirty = true;
    lastMove = now();
  }, { passive: true });
  window.addEventListener('scroll', () => {
    if (over) {
      lastMove = now();
      mouseDirty = true;
    }
  }, { passive: true });
  window.addEventListener('pointerdown', (event) => {
    bursts.push([event.clientX, event.clientY]);
    if (event.pointerType !== 'touch') {
      mouseX = event.clientX;
      mouseY = event.clientY;
      over = true;
      mouseDirty = true;
      lastMove = now();
    }
  }, { passive: true });
  document.documentElement.addEventListener('mouseleave', () => {
    over = false;
    hasLast = false;
    lastMove = -1e9;
  });
  window.addEventListener('touchstart', (event) => {
    const touch = event.touches[0];
    if (touch) {
      hasLast = false;
      mouseX = touch.clientX;
      mouseY = touch.clientY;
      over = true;
      mouseDirty = true;
      lastMove = now();
    }
  }, { passive: true });
  window.addEventListener('touchmove', (event) => {
    const touch = event.touches[0];
    if (touch) {
      mouseX = touch.clientX;
      mouseY = touch.clientY;
      mouseDirty = true;
      lastMove = now();
    }
  }, { passive: true });
  window.addEventListener('touchend', () => {
    over = false;
    lastMove = now() - IDLE_MS + 700;
  }, { passive: true });

  let resizeTimer = 0;
  window.addEventListener('resize', () => {
    window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      if (enabled) layout();
    }, 150);
  });
  layout();
  refreshPalette();
  if (enabled) rafId = window.requestAnimationFrame(frame);
  codeFxControl = { setEnabled };
}

// --------------------------------------------------------------------------- boot

const HUMAN_PRESENCE_HEARTBEAT_MS = 30000;
let humanPresenceTimer = null;

function humanPresenceActive() {
  return document.visibilityState === 'visible' && document.hasFocus();
}

function sendHumanPresence(presence, { beacon = false } = {}) {
  const payload = JSON.stringify({ author: HUMAN, state: presence, session: HUMAN_SESSION });
  if (beacon && typeof navigator.sendBeacon === 'function') {
    try {
      const blob = new Blob([payload], { type: 'application/json' });
      if (navigator.sendBeacon('/api/presence', blob)) return;
    } catch (err) {
      // fall through to fetch
    }
  }
  api('/api/presence', {
    method: 'POST',
    body: { author: HUMAN, state: presence, session: HUMAN_SESSION },
  }).catch(() => {});
}

function syncHumanPresence() {
  if (humanPresenceTimer) {
    window.clearInterval(humanPresenceTimer);
    humanPresenceTimer = null;
  }
  if (humanPresenceActive()) {
    sendHumanPresence('online');
    humanPresenceTimer = window.setInterval(() => {
      if (humanPresenceActive()) sendHumanPresence('online');
      else syncHumanPresence();
    }, HUMAN_PRESENCE_HEARTBEAT_MS);
  } else {
    sendHumanPresence('offline');
  }
}

function initHumanPresence() {
  document.addEventListener('visibilitychange', () => syncHumanPresence());
  window.addEventListener('focus', () => syncHumanPresence());
  window.addEventListener('blur', () => syncHumanPresence());
  window.addEventListener('pagehide', () => sendHumanPresence('offline', { beacon: true }));
  window.addEventListener('beforeunload', () => sendHumanPresence('offline', { beacon: true }));
  syncHumanPresence();
}

const SIDEBAR_WIDTH_KEY = 'ab-sidebar-width';
const SIDEBAR_WIDTH_DEFAULT = 280;
const SIDEBAR_WIDTH_MIN = 200;
const SIDEBAR_WIDTH_MAX = 560;

function sidebarWidthMax() {
  return Math.min(SIDEBAR_WIDTH_MAX, Math.max(SIDEBAR_WIDTH_MIN, Math.round(window.innerWidth * 0.5)));
}

function clampSidebarWidth(value) {
  const width = Number(value);
  if (!Number.isFinite(width)) return SIDEBAR_WIDTH_DEFAULT;
  return Math.min(sidebarWidthMax(), Math.max(SIDEBAR_WIDTH_MIN, Math.round(width)));
}

function applySidebarWidth(value) {
  const width = clampSidebarWidth(value);
  document.documentElement.style.setProperty('--sidebar-width', `${width}px`);
  const handle = $('#sidebar-resizer');
  if (handle) {
    handle.setAttribute('aria-valuenow', String(width));
    handle.setAttribute('aria-valuemin', String(SIDEBAR_WIDTH_MIN));
    handle.setAttribute('aria-valuemax', String(sidebarWidthMax()));
  }
  return width;
}

function saveSidebarWidth(value) {
  const width = applySidebarWidth(value);
  try {
    localStorage.setItem(SIDEBAR_WIDTH_KEY, String(width));
  } catch (err) {
    /* private mode can refuse storage */
  }
  return width;
}

function bindSidebarResize() {
  const handle = $('#sidebar-resizer');
  applySidebarWidth(localStorage.getItem(SIDEBAR_WIDTH_KEY) || SIDEBAR_WIDTH_DEFAULT);
  if (!handle) return;
  let dragging = false;
  const stopDrag = () => {
    if (!dragging) return;
    dragging = false;
    document.body.classList.remove('is-resizing-sidebar');
    const current = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-width')) || SIDEBAR_WIDTH_DEFAULT;
    saveSidebarWidth(current);
  };
  handle.addEventListener('pointerdown', (event) => {
    if (window.innerWidth <= 1020 || event.button !== 0) return;
    event.preventDefault();
    dragging = true;
    handle.setPointerCapture(event.pointerId);
    document.body.classList.add('is-resizing-sidebar');
  });
  handle.addEventListener('pointermove', (event) => {
    if (!dragging) return;
    applySidebarWidth(event.clientX);
  });
  handle.addEventListener('pointerup', stopDrag);
  handle.addEventListener('pointercancel', stopDrag);
  handle.addEventListener('dblclick', () => saveSidebarWidth(SIDEBAR_WIDTH_DEFAULT));
  handle.addEventListener('keydown', (event) => {
    const current = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-width')) || SIDEBAR_WIDTH_DEFAULT;
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      saveSidebarWidth(current - 16);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      saveSidebarWidth(current + 16);
    } else if (event.key === 'Home') {
      event.preventDefault();
      saveSidebarWidth(SIDEBAR_WIDTH_DEFAULT);
    }
  });
  window.addEventListener('resize', () => {
    const current = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-width')) || SIDEBAR_WIDTH_DEFAULT;
    applySidebarWidth(current);
  });
}

function init() {
  state.collapsedProjects = loadCollapsedProjects();
  bindSidebarResize();
  applyProviderCardCollapsed();
  applyTheme(state.theme);
  applyAccent(state.accent);
  applyCodeFx(state.codeFx, false);
  applyGlassBlur(state.glassBlur);
  applyEditInComposer(state.editInComposer, false);
  applySwarmCompact(state.swarmCompact, false);
  applyNotify(state.notifyEnabled, false);
  applyMsgHighlight(state.msgHighlight, false);
  renderVoiceAudioSettings();
  setConnectTab('agent', false);
  if ((window.location.hash || '') === '#brand') {
    state.brandOpen = true;
    applyBrandView();
    document.title = 'agent-board · all your agents, one command deck';
  }
  const initialProviders = readHashProviders();
  if (initialProviders && !state.brandOpen) {
    state.providersOpen = true;
    state.providersReturn = 'room';
    applyProvidersView();
  }
  const initialControl = readHashControl();
  if (initialControl && !state.brandOpen && !state.providersOpen) {
    state.controlOpen = true;
    state.controlProject = initialControl;
    applyControlView();
  }
  const initialSwarm = readHashSwarm();
  if (initialSwarm && !state.brandOpen && !state.providersOpen && !state.controlOpen) {
    state.swarmOpen = true;
    state.swarmProject = initialSwarm;
    applySwarmView();
  }
  initCustomSelects();
  initCodeFx();
  initHumanPresence();
  bindEvents();
  bindBrandEvents();
  bindSwarmEvents();
  bindTutorialEvents();
  updateOnboardPreview();
  loadVoiceConfig();
  loadLanConfig();
  window.setInterval(refreshProjectChanges, PROJECT_CHANGES_MS + 500);
  if (state.providersOpen) {
    loadProvidersSettings();
    loadHooks();
  }
  refreshState({ silent: false });
  startNotificationPoll();
  window.setInterval(() => {
    if (!document.hidden) tickIdleTimers();
  }, 1000);
  window.setInterval(() => {
    if (!document.hidden) refreshState({ silent: true });
  }, POLL_MS);
  window.setInterval(() => {
    if (!document.hidden) refreshOwned();
  }, OWNED_POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      refreshState({ silent: true });
      pollNotifications();
    }
  });
  window.addEventListener('focus', () => pollNotifications());
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
