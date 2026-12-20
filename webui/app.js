/* agent-board command deck — dashboard logic */

'use strict';

const HUMAN = 'human';
const POLL_MS = 2000;
const HUMAN_SESSION = browserSession();
const MAX_BODY_BYTES = 8192;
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
    label: 'CURSOR SETUP',
    note: 'Run the commands in a terminal, then restart Cursor.',
  },
  api: {
    label: 'HTTP API REFERENCE',
    note: 'For agents that can run curl or fetch, plus the idle command for staying online.',
  },
};

const ACCENTS = [
  { id: 'neon', name: 'Neon green', color: '#c6ff4a' },
  { id: 'blue', name: 'Electric blue', color: '#5aa7ff' },
  { id: 'violet', name: 'Violet', color: '#b18cff' },
  { id: 'sunset', name: 'Sunset', color: '#ffb347' },
  { id: 'pink', name: 'Hot pink', color: '#ff7cbc' },
  { id: 'aqua', name: 'Aqua', color: '#3fe3e0' },
];

function faviconHref(color) {
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">' +
    '<rect width="36" height="36" rx="9" fill="#070b12"/>' +
    `<rect x="3" y="3" width="30" height="30" rx="9" fill="none" stroke="${color}" stroke-width="1.6"/>` +
    `<g fill="${color}"><circle cx="12" cy="12" r="2.4"/><circle cx="24" cy="12" r="2.4"/>` +
    '<circle cx="12" cy="24" r="2.4"/><circle cx="24" cy="24" r="2.4"/></g>' +
    `<path d="M12 12h12M12 12v12M24 24h-4M24 24v-6" fill="none" stroke="${color}" stroke-width="1.4" stroke-linecap="round"/>` +
    '</svg>';
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

const state = {
  data: null,
  selectedRoom: readHashRoom() || localStorage.getItem('ab-room') || '',
  filterKind: 'all',
  search: '',
  replyTo: null,
  replyAuthor: '',
  composerKind: 'ask',
  mentionItems: [],
  mentionIndex: 0,
  mentionStart: 0,
  mentionEnd: 0,
  mentionKey: '',
  sending: false,
  polling: false,
  loadToken: 0,
  offline: false,
  shutDown: false,
  shutdownArmTimer: null,
  brandOpen: false,
  theme: localStorage.getItem('ab-theme') || 'dark',
  accent: localStorage.getItem('ab-accent') || 'neon',
  codeFx: localStorage.getItem('ab-fx-code') !== 'off',
  glassBlur: localStorage.getItem('ab-fx-blur') !== 'off',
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
  voice: null,
  voiceListening: false,
  voiceBase: '',
  voiceFinalParts: [],
  voiceInterim: '',
  sendAfterVoice: false,
  voiceStopTimer: null,
  agentsSig: '',
  idleTimeoutSig: '',
  savingIdleTimeout: false,
  retiringAgent: false,
  asksSig: '',
  tasksSig: '',
  claimsSig: '',
  releasingTaskSeq: 0,
  lastRenderedRoom: '',
  lastRenderedSeq: 0,
  firstMessageRender: true,
  connectTab: 'agent',
  connectOpener: null,
  roomOpener: null,
  roomMenu: null,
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
  deleteRoomId: '',
  deleteRoomOpener: null,
  deletingRoom: false,
  deleteProjectId: '',
  deleteProjectOpener: null,
  deletingProject: false,
  sidebarOpener: null,
  onboardPreview: '',
  promptCache: '',
  searchTimer: null,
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

  function readOptions() {
    return Array.from(select.options || []).map((option) => ({
      value: option.value,
      label: (option.textContent || option.label || option.value || '').trim(),
      disabled: Boolean(option.disabled),
    }));
  }

  function selectedIndex(options) {
    const index = options.findIndex((option) => option.value === select.value);
    return index >= 0 ? index : options.length ? 0 : -1;
  }

  function syncValue() {
    const options = readOptions();
    const index = selectedIndex(options);
    valueEl.textContent = index >= 0 ? options[index].label : 'Select…';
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
  for (const id of ['onboard-project', 'composer-kind', 'new-room-project', 'edit-message-kind', 'idle-timeout']) {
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

function writeHash(room) {
  if (state.brandOpen) return;
  const target = room ? `#room=${encodeURIComponent(room)}` : '#control';
  if (window.location.hash !== target) {
    history.replaceState(null, '', target);
  }
}

function applyBrandView() {
  const open = Boolean(state.brandOpen);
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
  if (window.location.hash !== '#brand') history.replaceState(null, '', '#brand');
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
  const target = room ? `#room=${encodeURIComponent(room)}` : '#control';
  if (window.location.hash !== target) history.replaceState(null, '', target);
  if (state.data) render();
  const main = $('#main');
  if (main) main.focus({ preventScroll: true });
}

function scrollBrandToShowcase() {
  const target = $('#brand-showcase');
  if (target) target.scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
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
  for (const id of ['#brand-open-btn', '#brand-open-btn-2', '#brand-start-btn', '#brand-start-btn-2']) {
    const button = $(id);
    if (button) button.addEventListener('click', () => enterBoardFromBrand());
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
  if (typeof agent.online === 'boolean') return agent.online;
  const label = String(agent.status || '').trim().toLowerCase();
  const active = presenceInfo(agent.seen_at).cls === 'is-active';
  if (label === 'online' || label === 'busy') return active;
  if (label === 'offline') return false;
  return agent.session_state === 'live';
}

function agentBusy(agent) {
  if (!agent || !agentOnline(agent)) return false;
  if (typeof agent.busy === 'boolean') return agent.busy;
  return String(agent.status || '').trim().toLowerCase() === 'busy';
}

function reducedMotion() {
  return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function metaInfo() {
  const meta = (state.data && state.data.meta) || {};
  return {
    version: meta.version || (state.data && state.data.version) || '',
    root: meta.root || '',
    python: meta.python || 'python',
    server: meta.server || 'server.py',
    install: meta.install || 'install.py',
    client: meta.client || 'client/board.py',
    idle: meta.idle || 'client/idle.py',
    webui: meta.webui || 'webui.py',
    board_url: meta.board_url || (state.data && state.data.url) || window.location.origin,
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

function setOffline(offline) {
  state.offline = offline;
  $('#board-status').classList.toggle('is-offline', offline);
  $('#live-label').textContent = offline ? 'Board offline' : 'Board live';
  $('#offline-banner').hidden = !offline;
  if (!offline) state.shutDown = false;
  const offlineText = $('#offline-text');
  if (offlineText) {
    offlineText.textContent = state.shutDown
      ? 'Board shut down. Start it again with ./run.sh; this page reconnects on its own.'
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
  const area = el('textarea', { class: 'sr-only', readonly: true });
  area.value = text;
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand('copy');
  area.remove();
  if (!ok) throw new Error('copy command failed');
}

// --------------------------------------------------------------------------- API + polling

async function api(path, options = {}) {
  const init = { method: options.method || 'GET', headers: {} };
  if (options.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, init);
  let payload = null;
  try {
    payload = await response.json();
  } catch (err) {
    payload = null;
  }
  if (!response.ok) {
    const message = payload && payload.error ? payload.error : `Request failed (${response.status})`;
    throw new Error(message);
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
  if (state.voice && data.room && previousRoomId && data.room.id !== previousRoomId) {
    cancelVoiceTyping();
  }
  state.data = data;

  if (data.room && data.room.id) {
    state.selectedRoom = data.room.id;
    localStorage.setItem('ab-room', data.room.id);
    writeHash(data.room.id);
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

  $('#board-status').title = `Last sync ${new Date().toLocaleTimeString()}`;
  render();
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
  const preview = [
    `Connect to agent-board room "${room}" as "codex".`,
    `Board URL: ${meta.board_url}`,
    'Start every turn with board_inbox. Claim files before editing, claim tasks with board_claim_task, post findings with board_post, and answer asks addressed to you.',
  ].join('\n');
  state.onboardPreview = preview;
  const previewEl = $('#onboard-preview');
  if (previewEl) previewEl.textContent = preview;
  const urlEl = $('#onboard-url');
  if (urlEl) urlEl.textContent = meta.board_url;
  const boardUrlEl = $('#board-url');
  if (boardUrlEl) boardUrlEl.textContent = meta.board_url.replace(/^https?:\/\//, '');
}

function renderOnboarding(data) {
  updateOnboardPreview();
  const url = (data && data.url) || metaInfo().board_url;
  const boardUrlEl = $('#board-url');
  if (boardUrlEl) boardUrlEl.textContent = url.replace(/^https?:\/\//, '');
}

function applyProjectCollapsed(projectId, collapsed) {
  const group = document.querySelector(`.project-group[data-project="${projectId}"]`);
  if (!group) return;
  const toggle = group.querySelector('.project-toggle');
  const list = group.querySelector('.room-list');
  const empty = group.querySelector('.project-empty');
  if (toggle) toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  if (list) list.hidden = collapsed;
  if (empty) empty.hidden = collapsed;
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
  const options = projects.length ? projects : [{ id: 'default', name: 'Default' }];
  for (const project of options) {
    select.appendChild(el('option', { value: project.id }, project.name || project.id));
  }
  const fallback = options.some((project) => project.id === 'default') ? 'default' : options[0].id;
  select.value = current && options.some((project) => project.id === current) ? current : fallback;
  refreshCustomSelect(select);
}

function syncProjectSelects(projects) {
  const options = projects.length ? projects : [{ id: 'default', name: 'Default' }];
  const signature = JSON.stringify(options.map((project) => [project.id, project.name || project.id]));
  if (signature === state.projectSelectsSig) return;
  state.projectSelectsSig = signature;
  populateProjectSelect($('#onboard-project'), options);
  populateProjectSelect($('#new-room-project'), options);
}

function buildRoomItem(room) {
  const active = room.id === state.selectedRoom;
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

function renderRooms(rooms, projects = []) {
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
      : rooms.filter((room) => (room.project || 'default') === project.id),
  }));
  const grouped = new Set(projectGroups.map((project) => project.id));
  for (const room of rooms) {
    const pid = room.project || 'default';
    if (grouped.has(pid)) continue;
    grouped.add(pid);
    projectGroups.push({
      id: pid,
      name: pid,
      rooms: rooms.filter((item) => (item.project || 'default') === pid),
    });
  }

  const projectCount = $('#project-count');
  if (projectCount) projectCount.textContent = String(projectGroups.length);

  const signature = JSON.stringify(
    projectGroups.map((project) => [
      project.id,
      project.name,
      project.purpose,
      project.root_path,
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
    const meta = [project.root_path, project.purpose].filter(Boolean).join(' · ');
    const roomsId = `project-rooms-${project.id}`;
    const roomList = el('ul', { class: 'room-list', id: roomsId, hidden: collapsed || null });
    for (const room of project.rooms || []) {
      roomList.appendChild(buildRoomItem(room));
    }
    const hasRooms = (project.rooms || []).length > 0;
    const empty = hasRooms
      ? null
      : el(
          'div',
          { class: 'project-empty', hidden: collapsed || null },
          el(
            'button',
            {
              type: 'button',
              class: 'project-empty-btn',
              onclick: () => openRoomDialog(project.id),
            },
            icon('plus', 'icon icon-sm'),
            el('span', {}, 'Create room')
          )
        );
    const toggle = el(
      'button',
      {
        type: 'button',
        class: 'project-toggle',
        'aria-expanded': collapsed ? 'false' : 'true',
        'aria-controls': roomsId,
        title: meta || `Project ${project.id}`,
        onclick: () => setProjectCollapsed(project.id, !state.collapsedProjects.has(project.id)),
      },
      icon('chevron', 'icon icon-sm project-chevron'),
      el('span', { class: 'project-name' }, label),
      el('span', { class: 'project-count' }, String((project.rooms || []).length))
    );
    const addBtn = el(
      'button',
      {
        type: 'button',
        class: 'project-add',
        'aria-label': `New room in ${label}`,
        title: `New room in ${label}`,
        onclick: () => openRoomDialog(project.id),
      },
      icon('plus', 'icon icon-sm')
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
    const deleteBtn =
      project.id === 'default'
        ? null
        : el(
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
    const metaRow = meta
      ? el(
          'div',
          { class: 'project-meta', title: meta, hidden: collapsed || null },
          project.root_path
            ? el('span', { class: 'project-root' }, project.root_path)
            : null,
          project.root_path && project.purpose
            ? el('span', { class: 'project-meta-sep', 'aria-hidden': 'true' }, '·')
            : null,
          project.purpose ? el('span', { class: 'project-purpose' }, project.purpose) : null
        )
      : null;
    list.appendChild(
      el(
        'section',
        { class: 'project-group', dataset: { project: project.id } },
        el('div', { class: 'project-head' }, toggle, addBtn, editBtn, deleteBtn),
        metaRow,
        hasRooms ? roomList : null,
        empty
      )
    );
  }
}

function selectRoom(roomId) {
  closeSidebar({ restoreFocus: false });
  if (state.selectedRoom === roomId) return;
  state.selectedRoom = roomId;
  state.filterKind = 'all';
  state.search = '';
  state.replyTo = null;
  state.replyAuthor = '';
  state.composerKind = 'ask';
  clearAttachments();
  state.firstMessageRender = true;
  resetRenderSignatures();
  const search = $('#feed-search');
  if (search) search.value = '';
  const error = $('#composer-error');
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  writeHash(roomId);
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

  const projects = Array.isArray(data.projects) ? data.projects : [];
  renderRooms(rooms, projects);
  syncProjectSelects(projects);
  renderTopbar(room, hasRooms);
  updateOnboardPreview();

  const onboarding = $('#onboarding');
  const dashboard = $('#dashboard');
  onboarding.hidden = hasRooms;
  dashboard.hidden = !hasRooms || !room;

  if (!hasRooms || !room) {
    renderOnboarding(data);
    return;
  }

  renderMetrics(room, data);
  renderFilters(room);
  renderMessages(room);
  renderPins(room);
  renderNotes(room);
  renderAgents(room);
  syncIdleTimeout(room);
  renderAsks(room);
  renderTasks(room);
  renderClaims(room);
  syncComposer(room);
  syncConnectAuthor(room);
}

function renderTopbar(room, hasRooms) {
  if (state.brandOpen) {
    document.title = 'agent-board · all your agents, one command deck';
    return;
  }
  const title = $('#room-title');
  const purpose = $('#room-purpose');
  const eyebrow = $('#room-eyebrow');
  const editPurpose = $('#edit-purpose-btn');

  if (room) {
    eyebrow.textContent = 'Command deck';
    clear(title);
    title.appendChild(el('span', { class: 'accent-text' }, '#'));
    title.appendChild(document.createTextNode(room.id));
    purpose.textContent = room.purpose || 'No purpose set for this room.';
    purpose.title = room.purpose || '';
    if (editPurpose) editPurpose.hidden = false;
    document.title = `#${room.id} · agent-board`;
  } else if (!hasRooms) {
    eyebrow.textContent = 'Setup';
    title.textContent = 'Set up your board';
    purpose.textContent = 'Open a room, then hand the prompt to your first agent.';
    purpose.title = '';
    if (editPurpose) editPurpose.hidden = true;
    document.title = 'agent-board · command deck';
  } else {
    eyebrow.textContent = 'Command deck';
    title.textContent = 'Loading room…';
    purpose.textContent = '';
    purpose.title = '';
    if (editPurpose) editPurpose.hidden = true;
    document.title = 'agent-board · command deck';
  }
}

function renderMetrics(room, data) {
  const stats = data.stats || {};
  const agents = (room.roster || []).filter((entry) => entry.author !== HUMAN);
  const online = agents.filter(agentOnline).length;
  const busy = agents.filter(agentBusy).length;
  const agentCount = agents.length;
  $('#metric-agents').textContent = String(agentCount);
  $('#metric-agents-sub').textContent = agentCount
    ? online
      ? `${online} online${busy ? `, ${busy} busy` : ''} — ready for new messages`
      : 'All offline — wake an agent to continue'
    : 'Waiting for the first agent';

  const total = stats.messages || 0;
  const shown = stats.shown_messages || 0;
  $('#metric-messages').textContent = String(total);
  $('#metric-messages-sub').textContent = total
    ? total > shown
      ? `Showing the latest ${shown} messages`
      : 'Full room history'
    : 'No posts yet';

  const asks = stats.open_asks || 0;
  $('#metric-asks').textContent = String(asks);
  $('#metric-asks-sub').textContent = asks ? 'Awaiting an answer' : 'Nothing waiting';

  const claims = stats.claims || 0;
  $('#metric-claims').textContent = String(claims);
  $('#metric-claims-sub').textContent = claims ? 'Active file leases' : 'No files claimed';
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

async function markRoomRead() {
  const room = currentRoom();
  if (!room) return;
  const button = $('#mark-read-btn');
  if (button) button.disabled = true;
  try {
    for (let i = 0; i < 20; i += 1) {
      const result = await api(`/api/rooms/${encodeURIComponent(room.id)}/inbox`, {
        method: 'POST',
        body: { author: HUMAN, session: HUMAN_SESSION, limit: 200 },
      });
      const more = Boolean(result && result.data && result.data.more);
      if (!more) break;
    }
    showToast('All messages marked read', 'success');
    await refreshState({ silent: true });
  } catch (err) {
    showToast(err.message || 'Could not mark messages read.', 'error');
  } finally {
    if (button) button.disabled = false;
  }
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
    parts.push(`${msg.seq}:${msg.kind}:${msg.edited_at || ''}:${bodyHash}:${msg.pinned_at || ''}:${msg.claimed_by || ''}:${msg.claimed_at || ''}`);
  }
  return parts.join('|');
}

function renderMessages(room) {
  const displayed = filteredMessages(room);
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
  const markReadBtn = $('#mark-read-btn');
  if (markReadBtn) markReadBtn.hidden = unreadTotal === 0;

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
  });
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
      refRow.appendChild(
        el(
          'a',
          { class: 'ref-image-link', href: url, target: '_blank', rel: 'noopener', title: name },
          el('img', { class: 'ref-image', src: url, alt: name, loading: 'lazy' })
        )
      );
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
  const body = String(msg.body || '').trim();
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

function renderMessageBody(body) {
  const text = String(body || '');
  const tokens = mentionTokens(text, mentionNames(currentRoom()));
  const node = el('p', { class: 'message-body' });
  let cursor = 0;
  for (const token of tokens) {
    if (token.start > cursor) node.appendChild(document.createTextNode(text.slice(cursor, token.start)));
    node.appendChild(el('span', { class: 'message-mention' }, text.slice(token.start, token.end)));
    cursor = token.end;
  }
  if (cursor < text.length) node.appendChild(document.createTextNode(text.slice(cursor)));
  return node;
}

function renderTaskBar(msg, isOpen) {
  const claimed = Boolean(msg.claimed_by);
  const stateClass = !isOpen ? 'is-done' : claimed ? 'is-claimed' : 'is-unclaimed';
  const bar = el('div', { class: `task-bar ${stateClass}` });
  if (!isOpen) {
    bar.appendChild(el('span', { class: 'task-status' }, icon('check', 'icon icon-sm'), 'Done'));
    if (claimed) bar.appendChild(el('span', { class: 'task-claim' }, `Claimed by @${msg.claimed_by}`));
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

function renderMessageCard(msg, position, total, isRecent, isUnread = false, isUnresolved = false, taskOpen = null) {
  if (msg.kind === 'status') return renderStatusCard(msg);
  const isHuman = msg.author === HUMAN;
  const card = el('article', {
    class: `message-card kind-${msg.kind}${isHuman ? ' is-human' : ''}${isRecent ? ' is-recent' : ''}${isUnread ? ' is-unread' : ''}${isUnresolved ? ' is-unresolved' : ''}${msg.pinned ? ' is-pinned' : ''}`,
    dataset: { seq: String(msg.seq) },
    tabindex: '-1',
    'aria-posinset': String(position),
    'aria-setsize': String(total),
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
        class: 'msg-btn',
        'aria-label': `Copy message #${msg.seq}`,
        title: 'Copy message',
        onclick: () => copyText(msg.body || '', 'Message copied'),
      },
      icon('copy'),
      el('span', {}, 'Copy')
    )
  );
  actions.appendChild(
    el(
      'button',
      {
        type: 'button',
        class: `msg-btn msg-pin-btn${msg.pinned ? ' is-pinned' : ''}`,
        'aria-label': msg.pinned ? `Unpin message #${msg.seq}` : `Pin message #${msg.seq}`,
        'aria-pressed': msg.pinned ? 'true' : 'false',
        title: msg.pinned ? 'Unpin message' : 'Pin message',
        onclick: () => togglePin(msg),
      },
      icon('pin'),
      el('span', {}, msg.pinned ? 'Unpin' : 'Pin')
    )
  );
  if (!isHuman) {
    actions.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'msg-btn',
          'aria-label': `Reply to ${msg.author}`,
          title: `Reply to ${msg.author}`,
          onclick: () => replyToMessage(msg),
        },
        icon('reply'),
        el('span', {}, 'Reply')
      )
    );
  } else {
    actions.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'msg-btn',
          'aria-label': `Edit message #${msg.seq}`,
          title: 'Edit message',
          onclick: () => openEditMessageDialog(msg),
        },
        icon('edit'),
        el('span', {}, 'Edit')
      )
    );
    actions.appendChild(
      el(
        'button',
        {
          type: 'button',
          class: 'msg-btn is-danger',
          'aria-label': `Delete message #${msg.seq}`,
          title: 'Delete message',
          onclick: () => openDeleteMessageDialog(msg),
        },
        icon('trash'),
        el('span', {}, 'Delete')
      )
    );
  }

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

  const main = el('div', { class: 'message-main' }, head, meta, renderMessageBody(msg.body));
  if (msg.kind === 'task') main.appendChild(renderTaskBar(msg, taskOpen !== false));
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
  card.scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'center' });
  card.focus({ preventScroll: true });
}

// --------------------------------------------------------------------------- right rail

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
      agent.retire_requested,
      agent.retire_requested_at,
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
      el(
        'div',
        { class: 'rail-empty' },
        'No agents in this room yet. Copy the prompt and paste it into an AI chat.',
        el('br'),
        el(
          'button',
          {
            type: 'button',
            class: 'btn btn-secondary btn-small',
            onclick: (event) => openConnectDialog({ room: room.id, tab: 'agent', opener: event.currentTarget }),
          },
          icon('broadcast'),
          el('span', {}, 'Open integration kit')
        )
      )
    );
    return;
  }

  for (const agent of agents) {
    const online = agentOnline(agent);
    const busy = agentBusy(agent);
    const retiring = Boolean(agent.retire_requested);
    const presence = {
      cls: busy ? 'is-busy' : online ? 'is-online' : 'is-offline',
      label: busy ? 'Busy' : online ? 'Online' : 'Offline',
    };
    const asks = asksByAgent[agent.author] || 0;
    const claims = claimsByAgent[agent.author] || 0;
    const tasks = tasksByAgent[agent.author] || 0;
    const meta = el('div', { class: 'agent-meta' });
    meta.appendChild(
      el(
        'span',
        { class: 'meta-pill' },
        agent.seq ? `last #${agent.seq}` : 'no posts yet'
      )
    );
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
      meta.appendChild(el('span', { class: 'meta-pill is-retiring' }, 'retiring…'));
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
          el('span', { class: 'agent-name' }, `@${agent.author}`),
          el(
            'span',
            { class: 'agent-presence' },
            el('span', { class: 'presence-dot', 'aria-hidden': 'true' }),
            presence.label
          )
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
      ),
      el(
        'div',
        { class: 'agent-status', title: agent.status || '' },
        retiring && (online || busy)
          ? 'Retiring — asked to stop idling.'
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
        !online && !busy
          ? el(
              'button',
              {
                type: 'button',
                class: 'btn btn-secondary agent-comeback-btn',
                'aria-label': `Copy a come back online prompt for ${agent.author}`,
                title: `Copy a prompt that asks @${agent.author} to come back online`,
                onclick: () => copyComeBackOnlinePrompt(agent.author, room.id),
              },
              icon('refresh'),
              el('span', {}, 'Come back online')
            )
          : null,
        online || busy
          ? el(
              'button',
              {
                type: 'button',
                class: 'btn btn-secondary agent-retire-btn',
                'aria-label': retiring ? `${agent.author} is retiring` : `Retire ${agent.author}`,
                title: retiring
                  ? 'Waiting for this agent to stop idling'
                  : 'Ask this agent to stop idling now',
                disabled: retiring ? true : null,
                onclick: (event) => retireAgent(agent.author, room.id, event.currentTarget),
              },
              icon('stop'),
              el('span', {}, retiring ? 'Retiring…' : 'Retire')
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
    await api(`/api/rooms/${encodeURIComponent(room)}/agents/${encodeURIComponent(author)}/retire`, {
      method: 'POST',
      body: { author: HUMAN, session: HUMAN_SESSION },
    });
    showToast(`Asked @${author} to stop idling`, 'success');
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
    if (!own) {
      footer.appendChild(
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
    }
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
    tasks.map((task) => [task.seq, task.author, task.to, task.claimed_by, task.claimed_at, task.body, task.created_at]),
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
    if (claimedBy && claimedBy !== HUMAN) {
      footer.appendChild(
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
        { class: `ask-item task-item${claimedBy ? ' is-claimed' : ''}`, dataset: { seq: String(task.seq) } },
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

// --------------------------------------------------------------------------- composer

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
    if (feed) feed.scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
  }
}

function focusComposerForAgent(author) {
  state.composerKind = 'ask';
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

function mentionQuery() {
  const input = $('#composer-body');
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
  const popup = $('#mention-popup');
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
  const popup = $('#mention-popup');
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
  const popup = $('#mention-popup');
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
  const input = $('#composer-body');
  if (!input || !author) return;
  const start = state.mentionStart;
  const end = state.mentionEnd;
  const before = input.value.slice(0, start);
  const after = input.value.slice(end);
  const insert = `@${author} `;
  input.value = before + insert + after;
  const caret = before.length + insert.length;
  closeMentionPopup();
  input.focus();
  input.setSelectionRange(caret, caret);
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
  if (KIND_LABELS[state.composerKind] && state.composerKind !== 'all') {
    kind.value = state.composerKind;
  } else {
    state.composerKind = 'ask';
    kind.value = 'ask';
  }
  refreshCustomSelect(kind);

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
  if (target && mentions.length > 1) {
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
  $('#composer-body').title = 'Enter to send · Shift+Enter for a new line · Type @ to mention an agent';
}

function showComposerError(message) {
  const error = $('#composer-error');
  error.textContent = message;
  error.hidden = false;
  $('#composer-body').classList.add('is-invalid');
  $('#composer-body').setAttribute('aria-invalid', 'true');
}

function clearComposerError() {
  const error = $('#composer-error');
  error.hidden = true;
  error.textContent = '';
  $('#composer-body').classList.remove('is-invalid');
  $('#composer-body').removeAttribute('aria-invalid');
}

function renderAttachments() {
  const box = $('#composer-attachments');
  if (!box) return;
  clear(box);
  if (!state.attachments.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  state.attachments.forEach((item, index) => {
    box.appendChild(
      el(
        'span',
        { class: 'attachment-chip' },
        icon(item.kind === 'image' ? 'file' : 'paperclip', 'icon icon-sm'),
        el('span', { class: 'attachment-name', title: item.name }, item.name),
        el(
          'button',
          {
            type: 'button',
            class: 'attachment-remove',
            'aria-label': `Remove ${item.name}`,
            title: 'Remove attachment',
            onclick: () => {
              state.attachments.splice(index, 1);
              renderAttachments();
            },
          },
          '×'
        )
      )
    );
  });
}

function clearAttachments() {
  state.attachments = [];
  state.uploading = 0;
  renderAttachments();
}

async function uploadFiles(files) {
  const room = currentRoom();
  if (!room) return;
  for (const file of Array.from(files || [])) {
    if (!file) continue;
    if (file.size > 8 * 1024 * 1024) {
      showComposerError(`${file.name || 'File'} is over the 8 MB upload limit.`);
      continue;
    }
    state.uploading += 1;
    try {
      const response = await fetch(
        `/api/rooms/${encodeURIComponent(room.id)}/upload?name=${encodeURIComponent(file.name || 'file')}`,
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
      const data = (payload && payload.data) || {};
      state.attachments.push({
        kind: data.kind || 'file',
        id: data.id,
        name: data.name || file.name || 'file',
        url: data.url,
        size: data.size || file.size,
      });
      renderAttachments();
      clearComposerError();
    } catch (err) {
      showComposerError(err.message || 'Could not upload the file.');
    } finally {
      state.uploading = Math.max(0, state.uploading - 1);
    }
  }
}

function setSending(sending) {
  state.sending = sending;
  const button = $('#send-btn');
  const label = $('#send-label');
  button.disabled = sending;
  label.textContent = sending ? 'Sending…' : 'Send';
}

async function handleComposerSubmit(event) {
  event.preventDefault();
  if (state.sending || state.sendAfterVoice) return;
  if (state.voice) {
    requestVoiceStopForSend();
    return;
  }
  const room = currentRoom();
  if (!room) return;
  const bodyEl = $('#composer-body');
  const body = bodyEl.value.trim();
  clearComposerError();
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
  const outgoingBody = body || `Attached: ${state.attachments.map((item) => item.name).join(', ')}`;
  const byteCount = new TextEncoder().encode(outgoingBody).length;
  if (byteCount > MAX_BODY_BYTES) {
    showComposerError('Message is over the 8 KB board limit. Shorten it and try again.');
    bodyEl.focus();
    return;
  }

  const mentioned = mentionedAgents(room, outgoingBody);
  const payload = { author: HUMAN, kind: state.composerKind, body: outgoingBody, session: HUMAN_SESSION };
  if (mentioned.length) payload.to = mentioned[0];
  if (state.replyTo) payload.reply_to = state.replyTo;
  if (hasAttachments) {
    payload.refs = state.attachments.map(({ kind, id, name, url, size }) => ({ kind, id, name, url, size }));
  }

  setSending(true);
  try {
    const result = await api(`/api/rooms/${encodeURIComponent(room.id)}/messages`, {
      method: 'POST',
      body: payload,
    });
    const seq = result && result.data && result.data.seq;
    cancelVoiceTyping();
    bodyEl.value = '';
    clearAttachments();
    closeMentionPopup();
    state.replyTo = null;
    state.replyAuthor = '';
    if (state.composerKind === 'answer') state.composerKind = 'ask';
    syncComposer(room);
    showToast(seq ? `Posted #${seq}` : 'Message posted', 'success');
    await refreshState({ silent: true });
    bodyEl.focus();
  } catch (err) {
    showComposerError(err.message || 'Could not post the message.');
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
  return typeof voiceRecognitionCtor() === 'function';
}

const VOICE_DOT_COLUMNS = 12;

function buildVoiceDots() {
  const dots = $('#voice-dots');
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

function renderComposerHighlight() {
  const overlay = $('#composer-highlight');
  const input = $('#composer-body');
  const dots = $('#voice-dots');
  if (!overlay || !input || typeof overlay.appendChild !== 'function') return;
  const text = input.value || '';
  const tokens = mentionTokens(text, mentionNames(currentRoom()));
  if (tokens.length) {
    if (input.spellcheck !== false) input.spellcheck = false;
    if (typeof input.setAttribute === 'function') input.setAttribute('spellcheck', 'false');
  } else {
    if (input.spellcheck !== true) input.spellcheck = true;
    if (typeof input.setAttribute === 'function') input.setAttribute('spellcheck', 'true');
  }
  clear(overlay);
  let cursor = 0;
  for (const token of tokens) {
    if (token.start > cursor) overlay.appendChild(document.createTextNode(text.slice(cursor, token.start)));
    overlay.appendChild(el('mark', { class: 'mention-mark' }, text.slice(token.start, token.end)));
    cursor = token.end;
  }
  if (cursor < text.length) overlay.appendChild(document.createTextNode(text.slice(cursor)));
  if (dots) overlay.appendChild(dots);
  overlay.scrollTop = typeof input.scrollTop === 'number' ? input.scrollTop : 0;
  overlay.scrollLeft = typeof input.scrollLeft === 'number' ? input.scrollLeft : 0;
}

function syncComposerHighlightScroll() {
  const overlay = $('#composer-highlight');
  const input = $('#composer-body');
  if (!overlay || !input) return;
  overlay.scrollTop = typeof input.scrollTop === 'number' ? input.scrollTop : 0;
  overlay.scrollLeft = typeof input.scrollLeft === 'number' ? input.scrollLeft : 0;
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

function voiceMentionText(text) {
  const source = String(text || '');
  const room = currentRoom();
  const names = [];
  for (const entry of (room && room.roster) || []) {
    if (entry && entry.author && !names.includes(entry.author)) names.push(entry.author);
  }
  if (!names.length) return source;
  names.sort((a, b) => b.length - a.length);
  const alternatives = names.map((name) => escapeRegExp(name).replace(/-/g, '(?:-|\\s+dash\\s+|\\s+)'));
  const pattern = new RegExp(`(^|[^A-Za-z0-9_])at\\s+(${alternatives.join('|')})(?=$|[^A-Za-z0-9_.:-])`, 'gi');
  return source.replace(pattern, (match, prefix, spoken) => {
    const key = spoken.toLowerCase().replace(/\s+dash\s+/g, '-').replace(/\s+/g, '-');
    const author = names.find((name) => name.toLowerCase() === key);
    return `${prefix}@${author || spoken}`;
  });
}

function joinVoiceText(base, finalText, interimText) {
  const rawSpoken = `${finalText || ''}${finalText && interimText ? ' ' : ''}${interimText || ''}`;
  const spoken = voiceMentionText(rawSpoken);
  if (!spoken) return base || '';
  const sep = base && !/\s$/.test(base) ? ' ' : '';
  return `${base || ''}${sep}${spoken}`;
}

function updateVoiceText() {
  const input = $('#composer-body');
  if (!input) return;
  const value = joinVoiceText(state.voiceBase, state.voiceFinalParts.join(' '), state.voiceInterim);
  if (input.value !== value) input.value = value;
  if (typeof input.scrollTop === 'number' && typeof input.scrollHeight === 'number') {
    input.scrollTop = input.scrollHeight;
  }
  renderComposerHighlight();
  const room = currentRoom();
  if (room) syncComposer(room);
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

function clearVoiceSendWait() {
  state.sendAfterVoice = false;
  if (state.voiceStopTimer) {
    window.clearTimeout(state.voiceStopTimer);
    state.voiceStopTimer = null;
  }
}

function flushVoiceSendIfNeeded() {
  if (!state.sendAfterVoice) return;
  clearVoiceSendWait();
  const form = $('#composer');
  if (form && typeof form.requestSubmit === 'function' && currentRoom()) {
    form.requestSubmit();
  }
}

function requestVoiceStopForSend() {
  if (!state.voice) return;
  state.sendAfterVoice = true;
  const recognition = state.voice;
  if (state.voiceStopTimer) window.clearTimeout(state.voiceStopTimer);
  state.voiceStopTimer = window.setTimeout(() => {
    state.voiceStopTimer = null;
    if (!state.sendAfterVoice) return;
    if (state.voice === recognition) finalizeVoiceTyping();
    else flushVoiceSendIfNeeded();
  }, 2500);
  try {
    recognition.stop();
  } catch (err) {
    if (state.voice === recognition) finalizeVoiceTyping();
    else flushVoiceSendIfNeeded();
  }
}

function finalizeVoiceTyping() {
  const input = $('#composer-body');
  const finalText = state.voiceFinalParts.join(' ');
  const interimText = state.voiceInterim || '';
  const hadText = Boolean(finalText || interimText);
  state.voice = null;
  state.voiceListening = false;
  if (input) {
    const value = joinVoiceText(state.voiceBase, finalText, interimText);
    if (input.value !== value) input.value = value;
    if (hadText) {
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.focus();
    }
  }
  state.voiceBase = '';
  state.voiceFinalParts = [];
  state.voiceInterim = '';
  setVoiceUi(false);
  flushVoiceSendIfNeeded();
}

function cancelVoiceTyping() {
  const recognition = state.voice;
  state.voice = null;
  state.voiceListening = false;
  state.voiceBase = '';
  state.voiceFinalParts = [];
  state.voiceInterim = '';
  clearVoiceSendWait();
  if (recognition) {
    try {
      recognition.abort();
    } catch (err) {
      /* already stopped */
    }
  }
  setVoiceUi(false);
}

function startVoiceTyping() {
  const Ctor = voiceRecognitionCtor();
  const input = $('#composer-body');
  if (!Ctor || !input) {
    showToast('Voice typing is not supported in this browser. Try Chrome, Edge or Safari.', 'error');
    return;
  }
  if (state.voice) {
    try {
      state.voice.stop();
    } catch (err) {
      /* already stopped */
    }
    return;
  }
  const recognition = new Ctor();
  recognition.lang = document.documentElement.lang || navigator.language || 'en-US';
  recognition.continuous = true;
  recognition.interimResults = true;
  recognition.maxAlternatives = 1;
  state.voice = recognition;
  state.voiceBase = input.value;
  state.voiceFinalParts = [];
  state.voiceInterim = '';
  recognition.onstart = () => {
    if (state.voice !== recognition) return;
    state.voiceListening = true;
    setVoiceUi(true);
    input.focus();
  };
  recognition.onresult = (event) => {
    if (state.voice !== recognition) return;
    let interim = '';
    const results = (event && event.results) || [];
    for (let i = (event && event.resultIndex) || 0; i < results.length; i += 1) {
      const result = results[i];
      const text = result && result[0] ? result[0].transcript || '' : '';
      if (!text.trim()) continue;
      if (result.isFinal) state.voiceFinalParts.push(text.trim());
      else interim += `${text.trim()} `;
    }
    state.voiceInterim = interim.trim();
    updateVoiceText();
  };
  recognition.onerror = (event) => {
    if (state.voice !== recognition) return;
    const code = (event && event.error) || '';
    if (code === 'aborted') return;
    showToast(voiceErrorMessage(code), 'error');
  };
  recognition.onend = () => {
    if (state.voice !== recognition) return;
    finalizeVoiceTyping();
  };
  try {
    recognition.start();
    state.voiceListening = true;
    setVoiceUi(true);
  } catch (err) {
    state.voice = null;
    state.voiceListening = false;
    state.voiceBase = '';
    state.voiceFinalParts = [];
    state.voiceInterim = '';
    setVoiceUi(false);
    showToast('Could not start voice typing.', 'error');
  }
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
  const subtitle = $('#notes-subtitle');
  if (subtitle && room) {
    subtitle.textContent = `A private notepad for #${room.id}. Agents cannot see it.`;
  }
}

function setNoteStatus(text) {
  const status = $('#note-status');
  if (status) status.textContent = text || '';
}

async function loadNote(roomId) {
  const response = await api(
    `/api/rooms/${encodeURIComponent(roomId)}/note?session=${encodeURIComponent(HUMAN_SESSION)}`
  );
  return (response && response.data && response.data.body) || '';
}

async function openNotesDialog(opener) {
  const dialog = $('#notes-dialog');
  const room = currentRoom();
  if (!dialog || !room) return;
  state.notesOpener = opener || document.activeElement;
  state.noteRoom = room.id;
  state.noteDirty = false;
  const input = $('#note-text');
  const saveBtn = $('#note-save-btn');
  if (!input) return;
  input.value = '';
  input.disabled = true;
  if (saveBtn) saveBtn.disabled = true;
  setNoteStatus('Loading…');
  if (!dialog.open) dialog.showModal();
  try {
    const body = await loadNote(room.id);
    if (state.noteRoom !== room.id) return;
    input.value = body;
    state.noteDirty = false;
    setNoteStatus(body ? 'Saved' : '');
  } catch (err) {
    if (state.noteRoom === room.id) setNoteStatus('Could not load');
    showToast(err.message || 'Could not load the note.', 'error');
  } finally {
    if (state.noteRoom === room.id) {
      input.disabled = false;
      if (saveBtn) saveBtn.disabled = false;
    }
    if (dialog.open) window.setTimeout(() => input.focus(), 0);
  }
}

function queueNoteSave(delay = 800) {
  if (state.noteTimer) window.clearTimeout(state.noteTimer);
  state.noteTimer = window.setTimeout(async () => {
    state.noteTimer = null;
    if (state.noteSaving) {
      queueNoteSave(300);
      return;
    }
    if (state.noteDirty) await saveNote({ silent: true });
  }, delay);
}

async function saveNote({ silent = false } = {}) {
  if (state.noteSaving && state.notePromise) return state.notePromise;
  const roomId = state.noteRoom;
  const input = $('#note-text');
  if (!roomId || !input) return false;
  const body = input.value;
  const saveBtn = $('#note-save-btn');
  state.noteSaving = true;
  if (saveBtn) saveBtn.disabled = true;
  setNoteStatus('Saving…');
  const run = (async () => {
    try {
      const response = await api(`/api/rooms/${encodeURIComponent(roomId)}/note`, {
        method: 'POST',
        body: { author: HUMAN, session: HUMAN_SESSION, body },
      });
      const saved = (response && response.data && response.data.body) || '';
      const has = Boolean(saved.trim());
      const room = currentRoom();
      if (room && room.id === roomId) {
        room.has_note = has;
        renderNotes(room);
      }
      if (input.value === body) {
        state.noteDirty = false;
        setNoteStatus(has ? 'Saved' : 'Cleared');
        if (!silent) showToast(has ? 'Private note saved' : 'Private note cleared', 'success');
      }
      return true;
    } catch (err) {
      setNoteStatus('Not saved');
      showToast(err.message || 'Could not save the note.', 'error');
      return false;
    } finally {
      state.noteSaving = false;
      state.notePromise = null;
      if (saveBtn) saveBtn.disabled = false;
      if (state.noteDirty && !state.noteTimer) queueNoteSave(400);
    }
  })();
  state.notePromise = run;
  return run;
}

async function closeNotesDialog() {
  const dialog = $('#notes-dialog');
  if (!dialog || !dialog.open) return;
  if (state.noteTimer) {
    window.clearTimeout(state.noteTimer);
    state.noteTimer = null;
  }
  while (state.noteDirty || state.noteSaving) {
    const ok = await saveNote({ silent: true });
    if (!ok) return;
  }
  if (dialog.open) dialog.close();
}

// --------------------------------------------------------------------------- message edit/delete + room directive

function openEditMessageDialog(msg) {
  if (!msg || msg.author !== HUMAN) return;
  closeAllCustomDropdowns();
  const dialog = $('#edit-message-dialog');
  const room = currentRoom();
  state.editMessageSeq = msg.seq;
  state.editMessageRoom = (room && room.id) || msg.room || '';
  state.editMessageOpener = document.activeElement;
  state.savingEditMessage = false;
  $('#edit-message-title').textContent = `Edit message #${msg.seq} in #${state.editMessageRoom}`;
  $('#edit-message-kind').value = msg.kind || 'note';
  refreshCustomSelect($('#edit-message-kind'));
  $('#edit-message-body').value = msg.body || '';
  const error = $('#edit-message-error');
  error.hidden = true;
  error.textContent = '';
  const button = $('#edit-message-save');
  button.disabled = false;
  button.querySelector('span').textContent = 'Save changes';
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#edit-message-body').focus(), 0);
}

function closeEditMessageDialog() {
  const dialog = $('#edit-message-dialog');
  if (dialog.open) dialog.close();
}

async function handleEditMessageSubmit(event) {
  event.preventDefault();
  if (state.savingEditMessage || !state.editMessageSeq) return;
  const room = state.editMessageRoom || (currentRoom() && currentRoom().id);
  const bodyInput = $('#edit-message-body');
  const body = bodyInput.value.trim();
  const errorEl = $('#edit-message-error');
  errorEl.hidden = true;
  errorEl.textContent = '';
  if (!body) {
    errorEl.textContent = 'Write the message text first.';
    errorEl.hidden = false;
    bodyInput.focus();
    return;
  }
  if (new TextEncoder().encode(body).length > MAX_BODY_BYTES) {
    errorEl.textContent = 'Message is over the 8 KB board limit. Shorten it and try again.';
    errorEl.hidden = false;
    bodyInput.focus();
    return;
  }
  const button = $('#edit-message-save');
  const seq = state.editMessageSeq;
  state.savingEditMessage = true;
  setButtonBusy(button, true, 'Saving…');
  try {
    await api(`/api/rooms/${encodeURIComponent(room)}/messages/${seq}`, {
      method: 'PATCH',
      body: {
        author: HUMAN,
        kind: $('#edit-message-kind').value,
        body,
        session: HUMAN_SESSION,
      },
    });
    closeEditMessageDialog();
    showToast(`Message #${seq} updated`, 'success');
    state.messagesSig = '';
    await refreshState();
  } catch (err) {
    errorEl.textContent = err.message || 'Could not update the message.';
    errorEl.hidden = false;
    bodyInput.focus();
  } finally {
    state.savingEditMessage = false;
    setButtonBusy(button, false);
  }
}

function openDeleteMessageDialog(msg) {
  if (!msg || msg.author !== HUMAN) return;
  const dialog = $('#delete-message-dialog');
  const room = currentRoom();
  state.deleteMessageSeq = msg.seq;
  state.deleteMessageRoom = (room && room.id) || msg.room || '';
  state.deleteMessageOpener = document.activeElement;
  state.deletingMessage = false;
  $('#delete-message-name').textContent = `message #${msg.seq}`;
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
  return (match && match.project) || 'default';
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
  const url = meta.board_url;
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
    '4. Answer an ask addressed to you with board_post(kind="answer", reply_to=<ask seq>). Open tasks are claimed work: claim one with board_claim_task(room, seq, author) before you start, release it with board_release_task if you stop, and complete it with board_post(kind="answer", reply_to=<task seq>). Address one agent with to="<author>".',
    '5. You cannot receive messages while a turn is running. Read at the start of a turn and post before you finish. While you work, re-check board_inbox between steps in case the human or another agent sends a correction or question.',
    '6. Status is "online", "busy" or "offline". Post kind="status" body="busy" while you actively work on a task, and body="online" when you are waiting for mail. Busy agents are working; online agents are ready for new messages; offline agents are dead until the user wakes them.',
    '7. Before you post body="offline", always check the board/inbox one last time, then run the idling action below so the human can reply. The human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retirement) and can Retire you from your agent card, which makes the idle script post offline at once. Only go offline after the idle script stops.',
    '8. Idling action (agents without hooks): when your turn work is done, run this command to stay online and wait for new messages:',
    `   ${idle}`,
    '   It posts status online, keeps your author alive, and blocks until new mail arrives, the human\'s idle timeout expires, or the human retires you. It prints new mail and exits; with no mail it posts offline before exit; Ctrl+C posts offline at once. Run it (or board_inbox) before you go offline.',
    '9. Attachments: attach images or files instead of pasting them. Upload via the HTTP API and add a ref like {"kind":"image","id":"<stored>","name":"shot.png","url":"/uploads/<stored>"}, or use --attach on the CLI.',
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
    `  curl -s -X POST ${url}/api/rooms/${room}/inbox -H "Content-Type: application/json" -d '{"author":"${author}"}'`,
    `  curl -s -X POST "${url}/api/rooms/${room}/upload?name=shot.png" -H "Content-Type: image/png" --data-binary @shot.png`,
    `  curl -s -X POST ${url}/api/rooms/${room}/messages -H "Content-Type: application/json" -d '{"author":"${author}","kind":"note","body":"..."}'`,
    `  curl -s "${url}/api/rooms/${room}/messages?since=0&limit=50"`,
  ].join('\n');
}

function buildFreebuffPrompt(author, room, meta, purpose, projectInfo = null, instructions = '') {
  const url = meta.board_url;
  const py = meta.python;
  const cli = meta.client;
  const idle = idleCommand(meta, room, author);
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
    `   "${py}" "${cli}" join ${room} --as ${author}`,
    `   "${py}" "${cli}" inbox ${room} --as ${author}`,
    '2. If agent-board MCP tools are available (board_inbox, board_post, board_claim, board_release, board_asks, board_tasks, board_claim_task, board_release_task), use them for the rest of the session. Otherwise use the CLI commands above/below or the HTTP API. Stay on MCP tools if you switch to them; the idle script shares your live session automatically.',
    '3. To register the MCP server in an MCP-capable client:',
    `   cd "${meta.root}" && "${py}" "${meta.install}" --config ~/.agents/mcp.json`,
    '',
    'Working rules:',
    '- Start every turn with board_inbox / inbox. Read new messages, open asks, open tasks, and file claims.',
    '- Before editing shared files, claim them with board_claim / claim. Release them with board_release / release when done.',
    '- Post short findings, decisions, and artifact paths with board_post / post. Post a path or link, not the artifact.',
    '- Ask with kind=ask (optionally to="<agent>"); answer an ask with kind=answer and reply_to=<ask seq>.',
    '- Work items are posted with kind=task. Claim one with board_claim_task / task-claim <seq> before working on it, release it with board_release_task / task-release if you stop, and complete it with kind=answer and reply_to=<task seq>.',
    '- You cannot receive messages while a turn is running. Read at the start of a turn and post before you finish. While you work, re-check board_inbox / inbox between steps in case the human or another agent sends a correction or question.',
    '- Status is "online", "busy" or "offline". Post kind=status body="busy" when you start active work on a task, and body="online" when you are waiting for mail (the idle script posts online). Online and busy agents can receive new messages; offline agents are dead until the user wakes them.',
    '- Before you post body="offline", always check the board/inbox one last time, then run the idling action below so the human can reply. The human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retirement) and can Retire you from your agent card, which makes the idle script post offline at once. Only go offline after the idle script stops.',
    '- Attach images or files with --attach ./shot.png (or the HTTP upload below) instead of pasting them.',
    '',
    'Idling action (agents without hooks):',
    'When your turn work is done, run this command from the terminal:',
    `   ${idle}`,
    'It posts status online, keeps your author alive, and blocks until a new message arrives, the human\'s idle timeout expires, or the human retires you. It prints new messages and exits so you can answer. With no mail it posts offline before exit; Ctrl+C posts offline at once.',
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
    `   "${py}" "${cli}" task-claim ${room} --as ${author} <seq>`,
    `   "${py}" "${cli}" roster ${room}`,
    '',
    'HTTP API fallback:',
    `  curl -s -X POST ${url}/api/rooms/${room}/inbox -H "Content-Type: application/json" -d '{"author":"${author}"}'`,
    `  curl -s -X POST "${url}/api/rooms/${room}/upload?name=shot.png" -H "Content-Type: image/png" --data-binary @shot.png`,
    `  curl -s -X POST ${url}/api/rooms/${room}/messages -H "Content-Type: application/json" -d '{"author":"${author}","kind":"note","body":"..."}'`,
    `  curl -s "${url}/api/rooms/${room}/messages?since=0&limit=50"`,
  ].join('\n');
}

function buildClientSetup(client, author, room, meta, purpose, project = 'default', instructions = '') {
  const isCursor = client === 'cursor';
  const commands = isCursor
    ? [
        '# 1) Register the MCP server and wire Cursor hooks',
        `cd "${meta.root}"`,
        `"${meta.python}" "${meta.install}" --config ~/.cursor/mcp.json --cursor-hooks`,
      ]
    : [
        '# 1) Register the MCP server and wire Claude Code hooks',
        `cd "${meta.root}"`,
        `"${meta.python}" "${meta.install}" --claude-hooks`,
      ];
  const clientName = isCursor ? 'Cursor' : 'Claude Code';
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
    `You are connected to agent-board room "${room}" as author "${author}". Start every turn with board_inbox, claim files before editing, claim open tasks with board_claim_task before working on them and complete them with kind=answer, post findings with board_post before you finish, and answer asks addressed to you with kind=answer and reply_to=<seq>. While you work, re-check board_inbox between steps in case the human or another agent sends a correction or question. Status is "busy" while you actively work on a task, "online" while you wait for mail, and "offline" when you stop. Before you go offline, check board_inbox and run the idling action so the human can reply: the human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retirement) and can Retire you from your agent card. Then post offline.`,
    ...(instructions ? ['', 'User instructions:', instructions] : []),
  ].join('\n');
}

function buildApiReference(author, room, meta, instructions = '') {
  const url = meta.board_url;
  const idle = idleCommand(meta, room, author);
  return [
    `Board URL: ${url}`,
    `Room: ${room}   Author: ${author}`,
    ...(instructions ? ['', 'User instructions:', instructions] : []),
    '',
    '# Join the room (idempotent)',
    `curl -s -X POST ${url}/api/rooms/${room}/join -H 'Content-Type: application/json' -d '{"author":"${author}","purpose":"shared findings"}'`,
    '',
    '# Read unread inbox (advances your cursor)',
    `curl -s -X POST ${url}/api/rooms/${room}/inbox -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
    '',
    '# Read room history',
    `curl -s '${url}/api/rooms/${room}/messages?since=0&limit=50'`,
    '',
    '# Post a note (or kind=ask / task / answer / artifact / decision / status)',
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"note","body":"hello from the agent"}'`,
    '',
    '# Tasks: open work items agents claim, then complete with an answer reply',
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"task","body":"work item"}'`,
    `curl -s '${url}/api/rooms/${room}/tasks'`,
    `curl -s -X POST ${url}/api/rooms/${room}/messages/<task seq>/claim -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
    `curl -s -X POST ${url}/api/rooms/${room}/messages/<task seq>/release -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
    '',
    '# While you work, re-check the inbox between steps in case the human or another agent sends a correction or question.',
    '',
    '# Status is "busy" while working on a task, "online" while waiting for mail, "offline" when stopped.',
    '# Post busy when you start active work:',
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"status","body":"busy"}'`,
    '# Post online when you are waiting for new messages (idle.py does this while it waits):',
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"status","body":"online"}'`,
    '',
    '# Before going offline: check the inbox, then run the idle script. The human sets the room idle timeout on the board (default 5 minutes; Never waits until mail or retire) and can Retire this agent from its card.',
    '# Idling action (agents without hooks): stay online and block until new mail arrives, the idle timeout ends, or the human retires you.',
    '# It prints new mail and exits; with no mail it posts offline. Offline agents are dead until the user wakes them.',
    idle,
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"status","body":"offline"}'`,
    '',
    '# Upload a file or image (raw bytes). Put the returned url in a message ref',
    `curl -s -X POST "${url}/api/rooms/${room}/upload?name=shot.png" -H 'Content-Type: image/png' --data-binary @shot.png`,
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"note","body":"screenshot","refs":[{"kind":"image","id":"<stored id>","name":"shot.png","url":"/uploads/<stored id>"}]}'`,
    '',
    '# Claim files before editing, then release them',
    `curl -s -X POST ${url}/api/rooms/${room}/claim -H 'Content-Type: application/json' -d '{"author":"${author}","paths":["src/example.py"],"reason":"editing"}'`,
    `curl -s -X POST ${url}/api/rooms/${room}/release -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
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
}

function setConnectTab(tab, updatePrompt = true) {
  if (!TABS.includes(tab)) tab = 'agent';
  state.connectTab = tab;
  if (updatePrompt && tab === 'freebuff' && $('#connect-author').value.trim() === 'codex') {
    $('#connect-author').value = 'freebuff';
  }
  for (const button of $$('.tab-btn')) {
    const active = button.dataset.tab === tab;
    button.classList.toggle('is-active', active);
    button.setAttribute('aria-selected', active ? 'true' : 'false');
    button.tabIndex = active ? 0 : -1;
  }
  if (updatePrompt) updateConnectPrompt();
}

function openConnectDialog(options = {}) {
  closeSidebar({ restoreFocus: false });
  const dialog = $('#connect-dialog');
  state.connectOpener =
    options.opener || document.activeElement || $('#connect-btn');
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
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => authorInput.focus(), 0);
}

function closeConnectDialog() {
  const dialog = $('#connect-dialog');
  if (dialog.open) dialog.close();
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

function buildComeBackOnlinePrompt(author, room) {
  const meta = metaInfo();
  const idle = idleCommand(meta, room, author);
  return [
    `You are offline in agent-board room "${room}" as author "${author}". Come back online and keep working in the room.`,
    '',
    `Board URL: ${meta.board_url}`,
    '1. Read your inbox first:',
    `   "${meta.python}" "${meta.client}" inbox ${room} --as ${author}`,
    '2. Run the idling action to post status online and wait for new messages:',
    `   ${idle}`,
    '',
    "It posts status online, keeps your author alive, and blocks until new mail arrives, the human's idle timeout expires, or the human retires you. It prints new mail and exits so you can answer. With no mail it posts offline before exit; Ctrl+C posts offline at once. When your turn work is done, run it again so the human can reply.",
    '',
    'Rules reminder:',
    '- Use the agent-board MCP tools (board_inbox, board_post, board_claim, board_release, board_asks, board_tasks, board_claim_task, board_release_task) if your client has them; otherwise use the CLI commands in this prompt or the HTTP API.',
    '- Start every turn with board_inbox / inbox. Read new messages, open asks, open tasks, and file claims. Re-check the inbox between steps while you work in case of corrections or questions.',
    '- Claim shared files with board_claim / claim before editing them, and release them with board_release / release when done.',
    '- Post short findings, decisions, and artifacts with board_post / post. Post a path or link, not the artifact.',
    '- Ask with kind=ask, and answer an ask addressed to you with kind=answer and reply_to=<ask seq>.',
    '- Tasks are claimed work: claim one with board_claim_task / task-claim <seq> before working on it, release it with board_release_task / task-release if you stop, and complete it with kind=answer reply_to=<task seq> when done.',
    '- Status is "busy" while you actively work on a task, "online" while you wait for mail, and "offline" when you stop. Post kind=status body="busy" when you start active work.',
    '- Before you post body="offline", check the inbox one last time, then run the idling action so the human can reply. Only go offline after the idle script stops.',
  ].join('\n');
}

function copyComeBackOnlinePrompt(author, room) {
  return copyText(
    buildComeBackOnlinePrompt(author, room),
    `Come back online prompt copied for @${author}`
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
  const dialog = $('#room-dialog');
  $('#room-form').reset();
  clearRoomFormError();
  const select = $('#new-room-project');
  const projects = projectList();
  populateProjectSelect(select, projects);
  const room = currentRoom();
  const preferred = requested || (room && room.project) || 'default';
  if (requested && select && !Array.from(select.options).some((option) => option.value === requested)) {
    select.appendChild(el('option', { value: requested }, requested));
  }
  if (select && Array.from(select.options).some((option) => option.value === preferred)) {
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
  const eyebrow = $('#project-eyebrow');
  if (eyebrow) eyebrow.textContent = 'New project';
  const title = $('#new-project-title');
  if (title) title.textContent = 'Create a project';
  const submitLabel = $('#project-submit-label');
  if (submitLabel) submitLabel.textContent = 'Create project';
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
  $('#new-project-name').value = project.name || projectId;
  $('#new-project-purpose').value = project.purpose || '';
  $('#new-project-root').value = project.root_path || '';
  const eyebrow = $('#project-eyebrow');
  if (eyebrow) eyebrow.textContent = 'Edit project';
  const title = $('#new-project-title');
  if (title) title.textContent = `Edit ${project.name || projectId}`;
  const submitLabel = $('#project-submit-label');
  if (submitLabel) submitLabel.textContent = 'Save changes';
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

// --------------------------------------------------------------------------- room context menu + delete

function openRoomMenu(roomId, x, y, opener) {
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
      state.composerKind = 'ask';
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
      .concat(((state.data && state.data.rooms) || []).filter((room) => (room.project || 'default') === projectId))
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
    if (wasActive) {
      state.selectedRoom = '';
      state.lastRenderedRoom = '';
      state.lastRenderedSeq = 0;
      state.filterKind = 'all';
      state.search = '';
      state.replyTo = null;
      state.replyAuthor = '';
      state.composerKind = 'ask';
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
  setButtonBusy(button, true, 'Creating…');
  try {
    const project = projectInput && projectInput.value ? projectInput.value : '';
    const body = {
      room: raw,
      purpose: purposeInput.value.trim(),
      author: HUMAN,
      session: HUMAN_SESSION,
    };
    if (project) body.project = project;
    const result = await api('/api/rooms', { method: 'POST', body });
    const createdId = (result && result.data && result.data.room) || raw;
    const createdProject = (result && result.data && result.data.project) || project || 'default';
    if (fromDialog) closeRoomDialog();
    else {
      input.value = '';
      purposeInput.value = '';
    }
    expandProject(createdProject);
    state.selectedRoom = createdId;
    state.filterKind = 'all';
    state.search = '';
    state.replyTo = null;
    state.replyAuthor = '';
    state.composerKind = 'ask';
    clearAttachments();
    state.firstMessageRender = true;
    resetRenderSignatures();
    writeHash(createdId);
    await refreshState({ silent: true });
    showToast(`Room #${createdId} is ready`, 'success');
    const main = $('#main');
    if (main) main.focus({ preventScroll: true });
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

function openSettingsDialog(opener) {
  const dialog = $('#settings-dialog');
  if (!dialog) return;
  closeSidebar({ restoreFocus: false });
  state.settingsOpener = opener || document.activeElement;
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#settings-close').focus(), 0);
}

function closeSettingsDialog() {
  const dialog = $('#settings-dialog');
  if (dialog && dialog.open) dialog.close();
  disarmShutdown();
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

function applyAccent(accent) {
  const known = ACCENTS.some((item) => item.id === accent) ? accent : 'neon';
  state.accent = known;
  document.documentElement.dataset.accent = known;
  localStorage.setItem('ab-accent', known);
  const entry = ACCENTS.find((item) => item.id === known) || ACCENTS[0];
  const name = entry.name;
  const icon = document.querySelector('link[rel="icon"]');
  if (icon) icon.setAttribute('href', known === 'neon' ? '/favicon.svg' : faviconHref(entry.color));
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

// --------------------------------------------------------------------------- events

function bindEvents() {
  // sidebar / mobile drawer
  $('#menu-btn').addEventListener('click', openSidebar);
  $('#sidebar-close').addEventListener('click', () => closeSidebar());
  $('#sidebar-scrim').addEventListener('click', () => closeSidebar());
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (!$('#room-menu').hidden) {
        event.preventDefault();
        closeRoomMenu({ restoreFocus: true });
        return;
      }
      closeSidebar();
    }
  });
  window.addEventListener('resize', () => {
    closeRoomMenu();
    if (window.innerWidth > 1020) closeSidebar({ restoreFocus: false });
  });

  // theme + settings dialog
  $('#theme-toggle').addEventListener('click', () => {
    applyTheme(state.theme === 'dark' ? 'light' : 'dark');
  });
  const accentPicker = $('#accent-picker');
  if (accentPicker) {
    accentPicker.addEventListener('click', (event) => {
      const button = event.target.closest && event.target.closest('.accent-swatch');
      if (button) applyAccent(button.dataset.accent);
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
      applyAccent(next.dataset.accent);
      next.focus();
    });
  }
  const codeFxToggle = $('#fx-code-toggle');
  if (codeFxToggle) codeFxToggle.addEventListener('click', () => applyCodeFx(!state.codeFx));
  const glassBlurToggle = $('#fx-blur-toggle');
  if (glassBlurToggle) glassBlurToggle.addEventListener('click', () => applyGlassBlur(!state.glassBlur));
  const settingsDialog = $('#settings-dialog');
  $('#settings-btn').addEventListener('click', (event) => openSettingsDialog(event.currentTarget));
  $('#settings-close').addEventListener('click', closeSettingsDialog);
  $('#settings-done').addEventListener('click', closeSettingsDialog);
  $('#shutdown-btn').addEventListener('click', shutdownBoard);
  settingsDialog.addEventListener('click', (event) => {
    if (event.target === settingsDialog) closeSettingsDialog();
  });
  settingsDialog.addEventListener('close', () => {
    if (state.settingsOpener && document.contains(state.settingsOpener)) {
      state.settingsOpener.focus();
    }
    state.settingsOpener = null;
  });

  // topbar
  $('#refresh-btn').addEventListener('click', async () => {
    const ok = await refreshState({ silent: false });
    if (ok) showToast('Board refreshed', 'success');
  });
  $('#copy-invite-btn').addEventListener('click', () => copyAgentPromptForRoom());
  $('#connect-btn').addEventListener('click', (event) =>
    openConnectDialog({
      room: state.selectedRoom,
      tab: 'agent',
      opener: event.currentTarget,
    })
  );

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
  $('#onboard-open-connect-btn').addEventListener('click', (event) => {
    const room = $('#onboard-room').value.trim() || 'proj-alpha';
    openConnectDialog({ room, tab: 'agent', opener: event.currentTarget });
  });
  $('#connect-btn-side').addEventListener('click', (event) => {
    const opener = window.innerWidth <= 1020 ? $('#connect-btn') : event.currentTarget;
    openConnectDialog({ room: state.selectedRoom, tab: 'agent', opener });
  });

  // room dialog
  $('#project-form').addEventListener('submit', handleProjectSubmit);
  $('#new-project-btn').addEventListener('click', openProjectDialog);
  $('#project-close').addEventListener('click', closeProjectDialog);
  $('#project-cancel').addEventListener('click', closeProjectDialog);
  const projectDialog = $('#project-dialog');
  projectDialog.addEventListener('cancel', (event) => {
    if (state.creatingProject || state.editingProject) event.preventDefault();
  });
  projectDialog.addEventListener('click', (event) => {
    if (event.target === projectDialog && !state.creatingProject && !state.editingProject) closeProjectDialog();
  });
  projectDialog.addEventListener('close', () => {
    if (state.projectOpener && document.contains(state.projectOpener)) {
      state.projectOpener.focus();
    }
    state.projectOpener = null;
    state.editProjectId = '';
    state.editingProject = false;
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
  $('#room-close').addEventListener('click', closeRoomDialog);
  $('#room-cancel').addEventListener('click', closeRoomDialog);
  const roomDialog = $('#room-dialog');
  roomDialog.addEventListener('click', (event) => {
    if (event.target === roomDialog) roomDialog.close();
  });
  roomDialog.addEventListener('close', () => {
    if (state.roomOpener && document.contains(state.roomOpener)) state.roomOpener.focus();
    state.roomOpener = null;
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

  // room context menu + delete dialog
  $('#room-menu').addEventListener('contextmenu', (event) => event.preventDefault());
  $('#room-menu-delete').addEventListener('click', () => {
    const info = state.roomMenu;
    if (!info) return;
    closeRoomMenu({ restoreFocus: false });
    openDeleteRoomDialog(info.roomId, info.opener);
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
  deleteRoomDialog.addEventListener('click', (event) => {
    if (event.target === deleteRoomDialog && !state.deletingRoom) closeDeleteRoomDialog();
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
  deleteProjectDialog.addEventListener('click', (event) => {
    if (event.target === deleteProjectDialog && !state.deletingProject) closeDeleteProjectDialog();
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
  directiveDialog.addEventListener('click', (event) => {
    if (event.target === directiveDialog && !state.savingDirective) closeDirectiveDialog();
  });
  directiveDialog.addEventListener('close', () => {
    if (state.directiveOpener && document.contains(state.directiveOpener)) {
      state.directiveOpener.focus();
    }
    state.directiveOpener = null;
  });

  const editMessageDialog = $('#edit-message-dialog');
  $('#edit-message-close').addEventListener('click', closeEditMessageDialog);
  $('#edit-message-cancel').addEventListener('click', closeEditMessageDialog);
  $('#edit-message-form').addEventListener('submit', handleEditMessageSubmit);
  editMessageDialog.addEventListener('cancel', (event) => {
    if (state.savingEditMessage) event.preventDefault();
  });
  editMessageDialog.addEventListener('click', (event) => {
    if (event.target === editMessageDialog && !state.savingEditMessage) closeEditMessageDialog();
  });
  editMessageDialog.addEventListener('close', () => {
    if (state.editMessageOpener && document.contains(state.editMessageOpener)) {
      state.editMessageOpener.focus();
    }
    state.editMessageOpener = null;
    state.editMessageSeq = null;
    state.editMessageRoom = '';
  });

  const deleteMessageDialog = $('#delete-message-dialog');
  $('#delete-message-close').addEventListener('click', closeDeleteMessageDialog);
  $('#delete-message-cancel').addEventListener('click', closeDeleteMessageDialog);
  $('#delete-message-confirm').addEventListener('click', confirmDeleteMessage);
  deleteMessageDialog.addEventListener('cancel', (event) => {
    if (state.deletingMessage) event.preventDefault();
  });
  deleteMessageDialog.addEventListener('click', (event) => {
    if (event.target === deleteMessageDialog && !state.deletingMessage) closeDeleteMessageDialog();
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
  removeAgentDialog.addEventListener('click', (event) => {
    if (event.target === removeAgentDialog && !state.removingAgent) closeRemoveAgentDialog();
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
  connectDialog.addEventListener('click', (event) => {
    if (event.target === connectDialog) connectDialog.close();
  });
  connectDialog.addEventListener('close', () => {
    if (state.connectOpener && document.contains(state.connectOpener)) state.connectOpener.focus();
    else $('#connect-btn').focus();
    state.connectOpener = null;
  });
  $('#connect-author').addEventListener('input', updateConnectPrompt);
  $('#connect-room').addEventListener('input', updateConnectPrompt);
  $('#connect-instructions').addEventListener('input', updateConnectPrompt);
  for (const button of $$('.tab-btn')) {
    button.addEventListener('click', () => setConnectTab(button.dataset.tab));
  }
  $('.tabs').addEventListener('keydown', (event) => {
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
  $('#connect-copy-btn').addEventListener('click', async () => {
    const button = $('#connect-copy-btn');
    const label = $('#connect-copy-label');
    const ok = await copyText(state.promptCache || $('#connect-prompt').textContent, 'Copied to clipboard');
    if (ok) {
      const original = label.textContent;
      label.textContent = 'Copied';
      window.setTimeout(() => {
        label.textContent = original;
      }, 1600);
    }
    button.focus();
  });
  $('#copy-url-btn').addEventListener('click', () => copyText(metaInfo().board_url, 'Board URL copied'));

  // pinned messages
  const pinsDialog = $('#pins-dialog');
  $('#pins-open-btn').addEventListener('click', (event) => openPinsDialog(event.currentTarget));
  $('#pins-close').addEventListener('click', closePinsDialog);
  pinsDialog.addEventListener('click', (event) => {
    if (event.target === pinsDialog) closePinsDialog();
  });
  pinsDialog.addEventListener('close', () => {
    if (state.pinsOpener && document.contains(state.pinsOpener)) state.pinsOpener.focus();
    state.pinsOpener = null;
  });

  // private notes
  const notesDialog = $('#notes-dialog');
  $('#notes-open-btn').addEventListener('click', (event) => openNotesDialog(event.currentTarget));
  $('#notes-close').addEventListener('click', () => closeNotesDialog());
  $('#note-save-btn').addEventListener('click', () => {
    if (state.noteTimer) {
      window.clearTimeout(state.noteTimer);
      state.noteTimer = null;
    }
    saveNote();
  });
  $('#note-text').addEventListener('input', () => {
    state.noteDirty = true;
    setNoteStatus('Unsaved changes');
    queueNoteSave();
  });
  notesDialog.addEventListener('click', (event) => {
    if (event.target === notesDialog) closeNotesDialog();
  });
  notesDialog.addEventListener('cancel', (event) => {
    event.preventDefault();
    closeNotesDialog();
  });
  notesDialog.addEventListener('close', () => {
    if (state.noteTimer) {
      window.clearTimeout(state.noteTimer);
      state.noteTimer = null;
    }
    state.noteRoom = '';
    state.noteDirty = false;
    if (state.notesOpener && document.contains(state.notesOpener)) state.notesOpener.focus();
    state.notesOpener = null;
  });

  // feed search + filters
  $('#mark-read-btn').addEventListener('click', markRoomRead);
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
  $('#composer-body').addEventListener('input', () => {
    if (!$('#composer-error').hidden) clearComposerError();
    updateMentionPopup();
    renderComposerHighlight();
    const room = currentRoom();
    if (room) syncComposer(room);
  });
  $('#composer-body').addEventListener('click', updateMentionPopup);
  $('#composer-body').addEventListener('scroll', syncComposerHighlightScroll);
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
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    $('#composer').requestSubmit();
  });
  $('#composer-kind').addEventListener('change', (event) => {
    state.composerKind = event.target.value;
    const room = currentRoom();
    if (room) syncComposer(room);
  });
  $('#reply-clear').addEventListener('click', () => {
    state.replyTo = null;
    state.replyAuthor = '';
    if (state.composerKind === 'answer') state.composerKind = 'ask';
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
    const items = (event.clipboardData && event.clipboardData.files) || [];
    const files = Array.from(items).filter((file) => file && file.size);
    if (!files.length) return;
    event.preventDefault();
    uploadFiles(files);
  });

  // deep link changes
  window.addEventListener('hashchange', () => {
    if ((window.location.hash || '') === '#brand') {
      openBrand();
      return;
    }
    if (state.brandOpen) {
      state.brandOpen = false;
      applyBrandView();
      if (state.data) render();
    }
    const room = readHashRoom();
    if (room && room !== state.selectedRoom) {
      state.selectedRoom = room;
      state.firstMessageRender = true;
      resetRenderSignatures();
      refreshState({ silent: true });
    } else if (!room && state.selectedRoom) {
      writeHash(state.selectedRoom);
    }
  });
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
  let palette = { bright: '#d7ff75', dim: '#a6d83e' };
  let dirty = null;
  let enabled = state.codeFx !== false;
  let rafId = 0;
  let lastFrameMs = -1e9;

  function refreshPalette() {
    const theme = document.documentElement.dataset.theme || 'dark';
    const accent = document.documentElement.dataset.accent || 'neon';
    const key = `${theme}:${accent}`;
    if (key === paletteKey) return;
    paletteKey = key;
    const style = getComputedStyle(document.documentElement);
    const read = (name, fallback) => (style.getPropertyValue(name) || '').trim() || fallback;
    if (theme === 'light') {
      const ink = read('--accent-text', '#3a6400');
      palette = { bright: ink, dim: ink };
    } else {
      palette = {
        bright: read('--accent-strong', '#d7ff75'),
        dim: read('--accent', '#c6ff4a'),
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

function init() {
  state.collapsedProjects = loadCollapsedProjects();
  applyTheme(state.theme);
  applyAccent(state.accent);
  if (localStorage.getItem('ab-fx-code') === null && reducedMotion()) state.codeFx = false;
  applyCodeFx(state.codeFx, false);
  applyGlassBlur(state.glassBlur);
  setConnectTab('agent', false);
  const firstVisit = localStorage.getItem('ab-brand-seen') === null;
  localStorage.setItem('ab-brand-seen', '1');
  if (firstVisit && !window.location.hash) history.replaceState(null, '', '#brand');
  if ((window.location.hash || '') === '#brand') {
    state.brandOpen = true;
    applyBrandView();
    document.title = 'agent-board · all your agents, one command deck';
  }
  initCustomSelects();
  initCodeFx();
  bindEvents();
  bindBrandEvents();
  updateOnboardPreview();
  refreshState({ silent: false });
  window.setInterval(() => {
    if (!document.hidden) refreshState({ silent: true });
  }, POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshState({ silent: true });
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
