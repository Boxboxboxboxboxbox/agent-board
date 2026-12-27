# agent-board desktop window (Electron)

A thin Electron shell around the existing web UI. The backend stays Python:
`electron/main.js` starts `../webui.py` (or reuses one already running on
`127.0.0.1:8047`) and opens the same pages in a desktop window.

## Run

From the repo root:

```sh
./build-electron.sh
```

It runs `npm install` in `electron/` and opens the app. Or run the steps by hand:

```sh
cd electron
npm install
npm start
```

Requires Node.js and Python 3.10+ on PATH (the launchers create `.venv` if
missing). No build step.

## What it does

- Reuses a running board at `http://127.0.0.1:8047` when `/api/health` answers,
  otherwise starts the backend with `../run.sh --web` (`../run.bat --web` on
  Windows) on `127.0.0.1:8047`. The launchers build `.venv` on first run and
  then run `webui.py` in the foreground.
- Shows a loading screen like Ghostline's while the backend starts: dark card,
  agent-board logo, "Starting agent-board…", spinner and "Loading". The window
  opens at once and switches to the board when `/api/health` answers. The board
  opens on its blank start page (no room selected) until you pick a room in the
  sidebar.
- Custom title bar, like Ghostline's: a frameless window with a drag strip,
  the agent-board name and icon on the left and minimize / maximize / close
  buttons on the right (close turns red on hover). Double-click the strip to
  maximize or restore. `preload.js` adds it to the page, so the normal browser
  UI is unchanged.
- Animations are not gated by the OS "reduce motion" setting (the same fix as
  Ghostline's Windows fixes), so themed motion and smooth scrolling always run.
- Registers itself as a launcher on every launch, like Ghostline:
  `~/.local/share/applications/agent-board.desktop` on Linux (icon is
  `webui/favicon.svg`, starts this app) and the `agent-board.lnk` Start Menu
  shortcut in `%APPDATA%\Microsoft\Windows\Start Menu\Programs` on Windows.
  The files are rewritten only when their content changes.
- Keyboard shortcuts like a browser: Ctrl/Cmd+R or F5 reload, Ctrl/Cmd+Shift+R
  (or Shift+F5) reload without cache, Ctrl/Cmd+Shift+I or F12 toggle DevTools,
  and BrowserBack / BrowserForward keys navigate.
- Mouse buttons 4/5 (Back / Forward) move between rooms and views (room, control
  room, swarm manager, providers, brand page) instead of the loading screen. The
  loading screen is removed from the window history once the board loads, and
  the web UI keeps one history entry per room or view. On Windows the
  `browser-backward` / `browser-forward` app commands do the same.
- One window, one instance. A second launch focuses the open window.
- Stops the Python server it started when the window closes. A server that was
  already running before launch is left alone.
- Shows a message and closes when the server stops, for example after
  Settings > Shut down board.
- A restart signal (SIGTERM, for example from `./restart.sh`) is not treated as
  a crash: Electron waits for the replacement server and keeps the window open
  if it answers within 15 seconds, so the page recovers like a browser tab.
- Allows microphone permission for the board origin (voice typing); all other
  permissions are denied. External links open in the system browser.
- Writes main-process and server logs to `~/.agent-board/electron.log`.

## Settings

| Env var | Default | Use |
| --- | --- | --- |
| `AGENT_BOARD_ELECTRON_PORT` | `AGENT_BOARD_PORT` or `8047` | Port to use |
| `AGENT_BOARD_ELECTRON_HOST` | `127.0.0.1` | Host to use |
| `AGENT_BOARD_HOME` | `~/.agent-board` | State folder and log location |
