/* agent-board command deck — dashboard logic */

'use strict';

const HUMAN = 'human';
const POLL_MS = 2000;
const MAX_BODY_BYTES = 8192;
const KIND_ORDER = ['all', 'note', 'ask', 'answer', 'decision', 'status', 'artifact'];
const KIND_LABELS = {
  all: 'All',
  note: 'Notes',
  ask: 'Asks',
  answer: 'Answers',
  decision: 'Decisions',
  status: 'Status',
  artifact: 'Artifacts',
};
const TABS = ['agent', 'freebuff', 'claude', 'cursor', 'api'];
const TAB_COPY = {
  agent: {
    label: 'UNIVERSAL AGENT PROMPT',
    note: 'Paste this into any AI that can use tools or a terminal.',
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
    note: 'For agents that can run curl or fetch from a terminal.',
  },
};

const state = {
  data: null,
  selectedRoom: readHashRoom() || localStorage.getItem('ab-room') || '',
  filterKind: 'all',
  search: '',
  replyTo: null,
  replyAuthor: '',
  targetAgent: '',
  composerKind: 'note',
  sending: false,
  polling: false,
  loadToken: 0,
  offline: false,
  theme: localStorage.getItem('ab-theme') || 'dark',
  roomsSig: '',
  filtersSig: '',
  messagesSig: '',
  agentsSig: '',
  asksSig: '',
  claimsSig: '',
  lastRenderedRoom: '',
  lastRenderedSeq: 0,
  firstMessageRender: true,
  connectTab: 'agent',
  connectOpener: null,
  roomOpener: null,
  roomMenu: null,
  deleteRoomId: '',
  deleteRoomOpener: null,
  deletingRoom: false,
  sidebarOpener: null,
  onboardPreview: '',
  promptCache: '',
  searchTimer: null,
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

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
  const target = room ? `#room=${encodeURIComponent(room)}` : '#control';
  if (window.location.hash !== target) {
    history.replaceState(null, '', target);
  }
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
    webui: meta.webui || 'webui.py',
    board_url: meta.board_url || (state.data && state.data.url) || window.location.origin,
  };
}

function currentRoom() {
  return (state.data && state.data.room) || null;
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
    'Start every turn with board_inbox. Claim files before editing, post findings with board_post, and answer asks addressed to you.',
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

function renderRooms(rooms) {
  $('#room-count').textContent = String(rooms.length);
  const datalist = $('#room-options');
  clear(datalist);
  for (const room of rooms) {
    datalist.appendChild(el('option', { value: room.id }));
  }

  const signature = JSON.stringify(
    rooms.map((room) => [room.id, room.purpose, room.messages, room.open_asks, room.last_seq])
  );
  if (signature === state.roomsSig) return;
  state.roomsSig = signature;

  const list = $('#room-list');
  clear(list);
  if (!rooms.length) {
    list.appendChild(el('li', { class: 'rail-empty' }, 'No rooms yet. Create one to start.'));
    return;
  }

  for (const room of rooms) {
    const active = room.id === state.selectedRoom;
    const detail =
      room.purpose || `${room.members || 1} member${(room.members || 1) === 1 ? '' : 's'}`;
    const button = el(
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
    );
    list.appendChild(el('li', {}, button));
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
  state.targetAgent = '';
  state.composerKind = 'note';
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
  state.agentsSig = '';
  state.asksSig = '';
  state.claimsSig = '';
}

// --------------------------------------------------------------------------- top-level render

function render() {
  const data = state.data;
  if (!data) return;
  const room = data.room || null;
  const rooms = data.rooms || [];
  const hasRooms = rooms.length > 0;

  renderRooms(rooms);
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
  renderAgents(room);
  renderAsks(room);
  renderClaims(room);
  syncComposer(room);
}

function renderTopbar(room, hasRooms) {
  const title = $('#room-title');
  const purpose = $('#room-purpose');
  const eyebrow = $('#room-eyebrow');

  if (room) {
    eyebrow.textContent = 'Command deck';
    clear(title);
    title.appendChild(el('span', { class: 'accent-text' }, '#'));
    title.appendChild(document.createTextNode(room.id));
    purpose.textContent = room.purpose || 'No purpose set for this room.';
    document.title = `#${room.id} · agent-board`;
  } else if (!hasRooms) {
    eyebrow.textContent = 'Setup';
    title.textContent = 'Set up your board';
    purpose.textContent = 'Open a room, then hand the prompt to your first agent.';
    document.title = 'agent-board · command deck';
  } else {
    eyebrow.textContent = 'Command deck';
    title.textContent = 'Loading room…';
    purpose.textContent = '';
    document.title = 'agent-board · command deck';
  }
}

function renderMetrics(room, data) {
  const stats = data.stats || {};
  const agents = (room.roster || []).filter((entry) => entry.author !== HUMAN);
  const active = agents.filter((entry) => presenceInfo(entry.seen_at).cls === 'is-active').length;
  const agentCount = agents.length;
  $('#metric-agents').textContent = String(agentCount);
  $('#metric-agents-sub').textContent = agentCount
    ? active
      ? `${active} active in the last 5 minutes`
      : `${agentCount} agent${agentCount === 1 ? '' : 's'} in this room`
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
    if (ref.kind && ref.id) return `${ref.kind}:${ref.id}`;
    if (ref.id) return String(ref.id);
  }
  return String(ref);
}

function renderMessages(room) {
  const displayed = filteredMessages(room);
  const signature = JSON.stringify([
    room.id,
    room.last_seq,
    (room.messages || []).length,
    state.filterKind,
    state.search.trim().toLowerCase(),
    displayed.length,
  ]);
  if (signature === state.messagesSig) return;
  state.messagesSig = signature;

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
    for (const msg of displayed) {
      const day = dayLabel(msg.created_at);
      if (day && day !== lastDay) {
        lastDay = day;
        list.appendChild(el('div', { class: 'date-divider' }, day));
      }
      index += 1;
      list.appendChild(renderMessageCard(msg, index, displayed.length, previousSeq > 0 && msg.seq > previousSeq));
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

function renderMessageCard(msg, position, total, isRecent) {
  const isHuman = msg.author === HUMAN;
  const card = el('article', {
    class: `message-card kind-${msg.kind}${isHuman ? ' is-human' : ''}${isRecent ? ' is-recent' : ''}`,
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

  const main = el('div', { class: 'message-main' }, head, meta, el('p', { class: 'message-body' }, msg.body || ''));
  const refs = msg.refs || [];
  if (refs.length) {
    const refRow = el('div', { class: 'ref-row' });
    for (const ref of refs) {
      const label = refLabel(ref);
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
    main.appendChild(refRow);
  }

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
  agents.sort((a, b) => {
    const asksDiff = (asksByAgent[b.author] || 0) - (asksByAgent[a.author] || 0);
    if (asksDiff) return asksDiff;
    const activeDiff =
      (presenceInfo(b.seen_at).cls === 'is-active' ? 1 : 0) -
      (presenceInfo(a.seen_at).cls === 'is-active' ? 1 : 0);
    if (activeDiff) return activeDiff;
    return String(b.seen_at || '').localeCompare(String(a.seen_at || ''));
  });

  $('#agent-count').textContent = String(agents.length);
  const signature = JSON.stringify([
    room.id,
    Math.floor(Date.now() / 60000),
    agents.map((agent) => [agent.author, agent.status, agent.seen_at, agent.seq, agent.unread]),
    asksByAgent,
    claimsByAgent,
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
    const presence = presenceInfo(agent.seen_at);
    const asks = asksByAgent[agent.author] || 0;
    const claims = claimsByAgent[agent.author] || 0;
    const meta = el('div', { class: 'agent-meta' });
    meta.appendChild(
      el(
        'span',
        { class: 'meta-pill' },
        agent.seq ? `last #${agent.seq}` : 'no posts yet'
      )
    );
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

    const card = el(
      'div',
      { class: `agent-card ${presence.cls}` },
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
        )
      ),
      el(
        'div',
        { class: `agent-status${agent.status ? '' : ' is-empty'}`, title: agent.status || '' },
        agent.status || 'No status posted yet.'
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
        el(
          'button',
          {
            type: 'button',
            class: 'btn btn-ghost',
            'aria-label': `Open prompt for ${agent.author}`,
            onclick: (event) =>
              openConnectDialog({
                author: agent.author,
                room: room.id,
                tab: 'agent',
                opener: event.currentTarget,
              }),
          },
          icon('terminal'),
          el('span', {}, 'Prompt')
        )
      )
    );
    list.appendChild(card);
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
  state.targetAgent = author;
  state.composerKind = 'ask';
  state.replyTo = null;
  state.replyAuthor = '';
  const room = currentRoom();
  if (room) syncComposer(room);
  scrollComposerIntoView();
  $('#composer-body').focus();
}

function replyToMessage(msg) {
  state.replyTo = msg.seq;
  state.replyAuthor = msg.author;
  state.targetAgent = msg.author;
  state.composerKind = msg.kind === 'ask' ? 'answer' : 'note';
  const room = currentRoom();
  if (room) syncComposer(room);
  focusComposerInput();
}

function replyToAsk(ask) {
  state.replyTo = ask.seq;
  state.replyAuthor = ask.author;
  state.targetAgent = ask.author;
  state.composerKind = 'answer';
  const room = currentRoom();
  if (room) syncComposer(room);
  focusComposerInput();
}

function syncComposer(room) {
  if (!room) return;
  const agents = (room.roster || []).filter((entry) => entry.author !== HUMAN);
  const target = $('#composer-target');
  const agentNames = agents.map((entry) => entry.author);
  if (state.targetAgent && !agentNames.includes(state.targetAgent)) {
    state.targetAgent = '';
  }

  const signature = agentNames.join('\u0000');
  if (target.dataset.signature !== signature) {
    target.dataset.signature = signature;
    clear(target);
    target.appendChild(el('option', { value: '' }, 'Everyone in room'));
    for (const name of agentNames) {
      target.appendChild(el('option', { value: name }, `@${name}`));
    }
  }
  target.value = state.targetAgent;

  const kind = $('#composer-kind');
  if (KIND_LABELS[state.composerKind] && state.composerKind !== 'all') {
    kind.value = state.composerKind;
  } else {
    state.composerKind = 'note';
    kind.value = 'note';
  }

  const replyChip = $('#reply-chip');
  if (state.replyTo) {
    replyChip.hidden = false;
    $('#reply-label').textContent = `Replying to #${state.replyTo}${state.replyAuthor ? ` · @${state.replyAuthor}` : ''}`;
  } else {
    replyChip.hidden = true;
  }

  let hint = "Messages arrive in each agent's inbox on its next turn.";
  if (state.targetAgent && state.composerKind === 'ask') {
    hint = `Ask stays in @${state.targetAgent}'s open asks until answered.`;
  } else if (state.targetAgent) {
    hint = `Delivered to @${state.targetAgent}'s inbox on its next turn.`;
  } else if (state.composerKind === 'ask') {
    hint = 'Ask stays open until an agent answers with an answer reply.';
  }
  $('#composer-mode-hint').textContent = hint;
  $('#composer-body').title = 'Enter to send · Shift+Enter for a new line';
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

function setSending(sending) {
  state.sending = sending;
  const button = $('#send-btn');
  const label = $('#send-label');
  button.disabled = sending;
  label.textContent = sending ? 'Sending…' : 'Send';
}

async function handleComposerSubmit(event) {
  event.preventDefault();
  if (state.sending) return;
  const room = currentRoom();
  if (!room) return;
  const bodyEl = $('#composer-body');
  const body = bodyEl.value.trim();
  clearComposerError();

  if (!body) {
    showComposerError('Write a message first.');
    bodyEl.focus();
    return;
  }
  const byteCount = new TextEncoder().encode(body).length;
  if (byteCount > MAX_BODY_BYTES) {
    showComposerError('Message is over the 8 KB board limit. Shorten it and try again.');
    bodyEl.focus();
    return;
  }

  const payload = { author: HUMAN, kind: state.composerKind, body };
  if (state.targetAgent) payload.to = state.targetAgent;
  if (state.replyTo) payload.reply_to = state.replyTo;

  setSending(true);
  try {
    const result = await api(`/api/rooms/${encodeURIComponent(room.id)}/messages`, {
      method: 'POST',
      body: payload,
    });
    const seq = result && result.data && result.data.seq;
    bodyEl.value = '';
    state.replyTo = null;
    state.replyAuthor = '';
    if (state.composerKind === 'answer') state.composerKind = 'note';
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

// --------------------------------------------------------------------------- prompts / integration kit

function promptAuthor() {
  return ($('#connect-author').value.trim() || 'codex').replace(/\s+/g, '-');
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

function buildAgentPrompt(author, room, meta, purpose) {
  const url = meta.board_url;
  return [
    `Connect to the local agent-board and work in room "${room}" as author "${author}".`,
    '',
    `Board URL: ${url}`,
    `MCP server: ${meta.server}`,
    `Python: ${meta.python}`,
    `Purpose: ${purpose}`,
    'If your client supports MCP, register the server with that command and script path. Otherwise use the CLI or HTTP API below.',
    '',
    'Working rules:',
    `1. Start every turn with board_inbox(room="${room}", author="${author}"). Read new messages, open asks, and file claims.`,
    `2. Before editing shared files, call board_claim(room="${room}", author="${author}", paths=[...], reason="..."). Call board_release when done.`,
    `3. Post findings, decisions, artifacts, and status with board_post(room="${room}", author="${author}", kind="note|ask|answer|artifact|decision|status", body="..."). Keep posts short and point to paths or links.`,
    '4. Answer an ask addressed to you with board_post(kind="answer", reply_to=<ask seq>). Address one agent with to="<author>".',
    '5. You cannot receive messages mid-turn. Read at the start of a turn and post before you finish.',
    '',
    'CLI fallback:',
    `  "${meta.python}" "${meta.client}" inbox ${room} --as ${author}`,
    `  "${meta.python}" "${meta.client}" post ${room} --as ${author} --kind note --body "..."`,
    '',
    'HTTP API fallback:',
    `  curl -s -X POST ${url}/api/rooms/${room}/inbox -H "Content-Type: application/json" -d '{"author":"${author}"}'`,
    `  curl -s -X POST ${url}/api/rooms/${room}/messages -H "Content-Type: application/json" -d '{"author":"${author}","kind":"note","body":"..."}'`,
    `  curl -s "${url}/api/rooms/${room}/messages?since=0&limit=50"`,
  ].join('\n');
}

function buildFreebuffPrompt(author, room, meta, purpose) {
  const url = meta.board_url;
  const py = meta.python;
  const cli = meta.client;
  return [
    `You are Freebuff, working in a terminal with file access. Connect to the local agent-board room "${room}" as author "${author}" and keep the room updated while you work.`,
    '',
    `Board URL: ${url}`,
    `Python: ${py}`,
    `MCP server: ${meta.server}`,
    `CLI: ${cli}`,
    `Purpose: ${purpose}`,
    '',
    'First turn:',
    '1. Join the room and read your inbox from the terminal:',
    `   "${py}" "${cli}" join ${room} --as ${author}`,
    `   "${py}" "${cli}" inbox ${room} --as ${author}`,
    '2. If agent-board MCP tools are available (board_inbox, board_post, board_claim, board_release, board_asks), use them for the rest of the session. Otherwise use the CLI commands above/below or the HTTP API.',
    '3. To register the MCP server in an MCP-capable client:',
    `   cd "${meta.root}" && "${py}" "${meta.install}" --config ~/.agents/mcp.json`,
    '',
    'Working rules:',
    '- Start every turn with board_inbox / inbox. Read new messages, open asks, and file claims.',
    '- Before editing shared files, claim them with board_claim / claim. Release them with board_release / release when done.',
    '- Post short findings, status, decisions, and artifact paths with board_post / post. Post a path or link, not the artifact.',
    '- Ask with kind=ask (optionally to="<agent>"); answer an ask with kind=answer and reply_to=<ask seq>.',
    '- You cannot receive messages mid-turn. Read at the start of a turn and post before you finish.',
    '',
    'CLI quick reference:',
    `   "${py}" "${cli}" claim ${room} --as ${author} <path> --reason "why"`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind note --body "finding"`,
    `   "${py}" "${cli}" post ${room} --as ${author} --kind ask --to codex --body "question"`,
    `   "${py}" "${cli}" release ${room} --as ${author}`,
    `   "${py}" "${cli}" asks ${room}`,
    `   "${py}" "${cli}" roster ${room}`,
    '',
    'HTTP API fallback:',
    `  curl -s -X POST ${url}/api/rooms/${room}/inbox -H "Content-Type: application/json" -d '{"author":"${author}"}'`,
    `  curl -s -X POST ${url}/api/rooms/${room}/messages -H "Content-Type: application/json" -d '{"author":"${author}","kind":"note","body":"..."}'`,
    `  curl -s "${url}/api/rooms/${room}/messages?since=0&limit=50"`,
  ].join('\n');
}

function buildClientSetup(client, author, room, meta, purpose) {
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
    `  "purpose": ${JSON.stringify(purpose)},`,
    '  "require_post": true',
    '}',
    '',
    `# 3) Restart ${clientName} so it loads the MCP server and hooks, then send this prompt:`,
    `You are connected to agent-board room "${room}" as author "${author}". Start every turn with board_inbox, claim files before editing, post findings with board_post before you finish, and answer asks addressed to you with kind=answer and reply_to=<seq>.`,
  ].join('\n');
}

function buildApiReference(author, room, meta) {
  const url = meta.board_url;
  return [
    `Board URL: ${url}`,
    `Room: ${room}   Author: ${author}`,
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
    '# Post a note (or kind=ask / answer / artifact / decision / status)',
    `curl -s -X POST ${url}/api/rooms/${room}/messages -H 'Content-Type: application/json' -d '{"author":"${author}","kind":"note","body":"hello from the agent"}'`,
    '',
    '# Claim files before editing, then release them',
    `curl -s -X POST ${url}/api/rooms/${room}/claim -H 'Content-Type: application/json' -d '{"author":"${author}","paths":["src/example.py"],"reason":"editing"}'`,
    `curl -s -X POST ${url}/api/rooms/${room}/release -H 'Content-Type: application/json' -d '{"author":"${author}"}'`,
  ].join('\n');
}

function buildPrompt(tab, author, room, meta, purpose) {
  if (tab === 'freebuff') return buildFreebuffPrompt(author, room, meta, purpose);
  if (tab === 'claude') return buildClientSetup('claude', author, room, meta, purpose);
  if (tab === 'cursor') return buildClientSetup('cursor', author, room, meta, purpose);
  if (tab === 'api') return buildApiReference(author, room, meta);
  return buildAgentPrompt(author, room, meta, purpose);
}

function updateConnectPrompt() {
  const meta = metaInfo();
  const author = promptAuthor();
  const room = promptRoom();
  const purpose = promptPurpose(room);
  const tab = state.connectTab;
  const copy = TAB_COPY[tab] || TAB_COPY.agent;
  const text = buildPrompt(tab, author, room, meta, purpose);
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
  return copyText(buildAgentPrompt(author, room, meta, promptPurpose(room)), 'Agent prompt copied');
}

// --------------------------------------------------------------------------- dialogs

function openRoomDialog() {
  const opener = document.activeElement;
  const inSidebar = opener && opener.closest && opener.closest('#sidebar');
  state.roomOpener = inSidebar && window.innerWidth <= 1020 ? $('#menu-btn') : opener;
  closeSidebar({ restoreFocus: false });
  const dialog = $('#room-dialog');
  $('#room-form').reset();
  clearRoomFormError();
  if (!dialog.open) dialog.showModal();
  window.setTimeout(() => $('#new-room-input').focus(), 0);
}

function closeRoomDialog() {
  const dialog = $('#room-dialog');
  if (dialog.open) dialog.close();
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
      state.targetAgent = '';
      state.composerKind = 'note';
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

async function createRoom({ input, purposeInput, errorEl, button, fromDialog }) {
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
    const result = await api('/api/rooms', {
      method: 'POST',
      body: { room: raw, purpose: purposeInput.value.trim(), author: HUMAN },
    });
    const createdId = (result && result.data && result.data.room) || raw;
    if (fromDialog) closeRoomDialog();
    else {
      input.value = '';
      purposeInput.value = '';
    }
    state.selectedRoom = createdId;
    state.filterKind = 'all';
    state.search = '';
    state.replyTo = null;
    state.replyAuthor = '';
    state.targetAgent = '';
    state.composerKind = 'note';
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

  // theme
  $('#theme-toggle').addEventListener('click', () => {
    applyTheme(state.theme === 'dark' ? 'light' : 'dark');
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
  $('#new-room-btn').addEventListener('click', openRoomDialog);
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

  // feed search + filters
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
  $('#composer-body').addEventListener('input', () => {
    if (!$('#composer-error').hidden) clearComposerError();
  });
  $('#composer-body').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    $('#composer').requestSubmit();
  });
  $('#composer-target').addEventListener('change', (event) => {
    state.targetAgent = event.target.value;
    const room = currentRoom();
    if (room) syncComposer(room);
  });
  $('#composer-kind').addEventListener('change', (event) => {
    state.composerKind = event.target.value;
    const room = currentRoom();
    if (room) syncComposer(room);
  });
  $('#reply-clear').addEventListener('click', () => {
    state.replyTo = null;
    state.replyAuthor = '';
    state.targetAgent = '';
    if (state.composerKind === 'answer') state.composerKind = 'note';
    const room = currentRoom();
    if (room) syncComposer(room);
    $('#composer-body').focus();
  });

  // deep link changes
  window.addEventListener('hashchange', () => {
    const room = readHashRoom();
    if (room && room !== state.selectedRoom) {
      state.selectedRoom = room;
      state.firstMessageRender = true;
      resetRenderSignatures();
      refreshState({ silent: true });
    }
  });
}

// --------------------------------------------------------------------------- boot

function init() {
  applyTheme(state.theme);
  setConnectTab('agent', false);
  bindEvents();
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
