(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const LYRIC_OFFSET_STORAGE_KEY = "shengyu-ktv-lyric-offsets-v1";
  const VIDEO_HEIGHT_STORAGE_KEY = "shengyu-ktv-video-height-v1";
  const LYRIC_OFFSET_STEP_SECONDS = 0.2;
  const LYRIC_OFFSET_LIMIT_SECONDS = 6;
  const PLAYER_CONTROLS_IDLE_MS = 6_000;
  const BILIBILI_LOGIN_POLL_MS = 1_700;
  const DEFAULT_ROOM_ID = "03";

  function roomIdFromLocation() {
    const match = window.location.pathname.match(/^\/room\/([^/]+)$/);
    return match?.[1]?.toLowerCase() || DEFAULT_ROOM_ID;
  }

  function readLyricOffsets() {
    try {
      const stored = JSON.parse(localStorage.getItem(LYRIC_OFFSET_STORAGE_KEY) || "{}");
      if (!stored || typeof stored !== "object" || Array.isArray(stored)) return {};
      return Object.fromEntries(
        Object.entries(stored)
          .map(([songId, offset]) => [songId, Number(offset)])
          .filter(([songId, offset]) => songId && Number.isFinite(offset))
      );
    } catch {
      return {};
    }
  }

  function readMaxVideoHeight() {
    try {
      const value = Number(localStorage.getItem(VIDEO_HEIGHT_STORAGE_KEY));
      return [480, 720, 1080].includes(value) ? value : 1080;
    } catch {
      return 1080;
    }
  }

  const state = {
    songs: [],
    history: [], ranking: [],
    remoteSongs: [],
    searchLoading: false,
    searchError: "",
    searchRequestToken: 0,
    queue: [],
    roomId: roomIdFromLocation(),
    roomRevision: 0,
    roomEventId: 0,
    joinUrl: "",
    bilibiliAuth: { logged_in: false, error: "" },
    maxVideoHeight: readMaxVideoHeight(),
    tasks: [],
    storage: null,
    storageVolumes: null,
    storageBusy: false,
    activeView: "home",
    viewHistory: [],
    librarySort: "recent",
    libraryPageSize: 12,
    selectedSong: null,
    currentSongId: "",
    currentQueueItemId: "",
    currentSinger: "本桌",
    importResource: null,
    lyricSong: null,
    lyricCandidates: [],
    lyricSearchToken: 0,
    lyrics: null,
    lyricsSongId: "",
    lyricsVisible: false,
    playerOpen: false,
    pitch: 0,
    tempo: 1,
    volume: 0.82,
    lyricOffsets: readLyricOffsets(),
    lyricOffsetSeconds: 0,
    loadedMediaSignature: "",
    playing: false,
    originalMode: false,
    elapsed: 0,
    duration: 0,
    apiAvailable: false
  };

  let playerControlsHideTimer = null;
  let engine;
  let lyricView;
  let lyricRequest = null;
  let playerReturnFocus;
  let roomSeek = false;
  let roomSocket = null;
  let roomSocketReconnectTimer = null;
  let roomSnapshotRefreshTimer = null;
  let bilibiliLoginPollTimer = null;
  let bilibiliLoginPollInFlight = false;
  let bilibiliLoginActive = false;

  function roomApiPath(suffix = "") {
    return `/api/v1/rooms/${encodeURIComponent(state.roomId || DEFAULT_ROOM_ID)}${suffix}`;
  }

  function makeCommandId() {
    if (window.crypto?.randomUUID) return `web-${window.crypto.randomUUID()}`;
    return `web-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
  }

  function roomCommandFields() {
    return {
      expected_revision: Number(state.roomRevision || 0),
      command_id: makeCommandId()
    };
  }

  function queryParams(fields) {
    const params = new URLSearchParams();
    Object.entries(fields).forEach(([key, value]) => params.append(key, value));
    return params;
  }

  function roomCommandQuery() {
    return queryParams(roomCommandFields()).toString();
  }

  const encode = (value) => String(value ?? "")
    // Android 10's stock WebView 83 predates String.prototype.replaceAll.
    // Global regular expressions keep the same escaping behavior on old TVs.
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");

  const root = document.documentElement;
  const isGuestRoom = () => root.classList.contains("guest");
  const byId = new Map();
  const getSong = id => byId.get(id);
  const currentSong = () => getSong(state.currentSongId);
  const songHasPlayableMedia = song => Boolean((song?.ready || song?.status === "downloaded") && (song.media?.original || song.media?.accompaniment));
  const artist = song => song.artist || song.sourceOwner || "未知歌手";
  const duration = song => song.duration || formatTime(song.durationSeconds || 0);
  const wide = matchMedia("(min-width:1280px)");
  const phone = matchMedia("(max-width:700px)");
  const paths = {
    wave: "M2 10v4m5-9v14m5-17v20m5-16v12m5-8v4",
    mic: "M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0z M5 10v1a7 7 0 0 0 14 0v-1M12 18v4m-4 0h8",
    artist: "M7 7a5 5 0 1 1 10 0 5 5 0 1 1-10 0 M3 22a9 8 0 0 1 18 0",
    chart: "M3 21V11h5v10zm6.5 0V3h5v18zm6.5 0V8h5v13z",
    disc: "M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0 M6 12a6 6 0 0 1 6-6",
    queue: "M3 5h18M3 11h12M3 17h7m5-1 2 2 5-6",
    settings: "M3 6h5m4 0h9M3 17h9m4 0h5M8 3h4v6H8zm4 11h4v6h-4z",
    screen: "M2 4h20v14H2z M8 22h8m-4-4v4M10 8l5 3-5 3z",
    search: "M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0m12 5 6 6",
    phone: "M7 2h10q2 0 2 2v16q0 2-2 2H7q-2 0-2-2V4q0-2 2-2M10 18h4",
    plus: "M12 4v16M4 12h16",
    sort: "M4 5h10M4 11h7M4 17h4M18 4v16l-4-4m4 4 4-4",
    play: "M6 3l14 9-14 9z",
    pause: "M6 4h4v16H6zm8 0h4v16h-4z",
    repeat: "M5 8a9 9 0 1 1-1 7M5 3v6h6",
    next: "M4 4l12 8-12 8zM20 4v16",
    pitch: "M9 17V6l11-3v11M3 18a3 3 0 1 0 6 0 3 3 0 1 0-6 0m11-3a3 3 0 1 0 6 0 3 3 0 1 0-6 0",
    speed: "M4 19a10 10 0 1 1 16 0H4zm8-5 5-6",
    volume: "M3 9h4l5-5v16l-5-5H3zM16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14",
    lyrics: "M3 4h18v16H3zm4 5h10M7 14h7",
    recent: "M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0m10-6v6l4 2"
  };
  const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
  function label(id, text, name) {
    const button = document.getElementById(id);
    if (button.textContent === text && (!name || button.dataset.icon === name)) return;
    if (name) button.dataset.icon = name;
    button.innerHTML = icon(button.dataset.icon) + encode(text);
  }
  function setText(selector, value) {
    const node = $(selector);
    if (node.textContent !== value) node.textContent = value;
  }
  function normalizeSong(song) {
    return { ...song, title: (song.remote && song.cleanTitle) || song.title || song.bvid || "未命名歌曲" };
  }
  function indexSongs(songs) {
    byId.clear();
    state.songs = songs.map(normalizeSong);
    state.songs.forEach(song => byId.set(song.id, song));
  }
  function lyricOffsetForSong(songId) {
    const offset = Number(state.lyricOffsets[songId]);
    return Number.isFinite(offset)
      ? Math.max(-LYRIC_OFFSET_LIMIT_SECONDS, Math.min(LYRIC_OFFSET_LIMIT_SECONDS, offset))
      : 0;
  }

  function formatLyricOffset(offset = state.lyricOffsetSeconds) {
    const normalized = Math.abs(offset) < 0.05 ? 0 : offset;
    return `${normalized > 0 ? "+" : ""}${normalized.toFixed(1)}s`;
  }

  function updateLyricOffsetUi() {
    const label = $("#lyricOffsetLabel");
    if (label) label.textContent = formatLyricOffset();
  }

  function persistLyricOffsets() {
    try {
      localStorage.setItem(LYRIC_OFFSET_STORAGE_KEY, JSON.stringify(state.lyricOffsets));
    } catch {
      // 存储不可用时仍允许本次演唱临时微调。
    }
  }

  function setLyricOffset(offset, { announce = false } = {}) {
    const song = currentSong();
    if (!song) return;
    const value = Math.max(
      -LYRIC_OFFSET_LIMIT_SECONDS,
      Math.min(LYRIC_OFFSET_LIMIT_SECONDS, Math.round(Number(offset || 0) * 10) / 10)
    );
    state.lyricOffsetSeconds = value;
    if (Math.abs(value) < 0.05) delete state.lyricOffsets[song.id];
    else state.lyricOffsets[song.id] = value;
    persistLyricOffsets();
    updateLyricOffsetUi();
    updateLyricsUi();
    if (!announce) return;
    const message = value === 0
      ? "本首歌曲已恢复默认同步"
      : value > 0
        ? `歌词提前 ${formatLyricOffset(value).replace("+", "")}`
        : `歌词延后 ${Math.abs(value).toFixed(1)}s`;
    showToast(value === 0 ? "歌词同步已复原" : "歌词同步已调整", message);
  }

  function adjustLyricOffset(direction) {
    setLyricOffset(state.lyricOffsetSeconds + direction * LYRIC_OFFSET_STEP_SECONDS, {
      announce: true
    });
  }

  // A second Next press can arrive before SQLite acknowledges the first.
  // Exclude all claimed entries until their individual commands settle.
  const startingEntries = new Set();
  function pendingQueueItems() {
    const currentQueueItemId = String(state.currentQueueItemId || "");
    return state.queue.filter(
      item => item.id !== currentQueueItemId && !startingEntries.has(item.id)
    );
  }

  function nextPlayableQueueEntry() {
    for (const item of pendingQueueItems()) {
      const song = getSong(item.songId);
      if (songHasPlayableMedia(song)) return { item, song };
    }
    return null;
  }

  // Keep the action and record identity, as well as the old position for a deleted row.
  const controls = "button,input,textarea";
  const regionSelector = "[data-region],dialog,#karaokePlayer";
  const dialogStack = [];
  const activeDialog = () => dialogStack[dialogStack.length - 1]?.dialog;
  const region = element => element?.closest(regionSelector);
  const scope = () => activeDialog() || (state.playerOpen ? $("#karaokePlayer") : $("#appShell"));
  const visible = element => Boolean(element?.isConnected && !element.disabled &&
    !element.closest("[hidden],[inert]") && element.getClientRects().length &&
    getComputedStyle(element).visibility !== "hidden");
  const focusables = parent => $$(controls, parent).filter(visible);
  function remember(element = document.activeElement) {
    const area = region(element);
    if (!area) return null;
    return { element, area, key: element.dataset.key, index: focusables(area).indexOf(element) };
  }
  function resolve(saved) {
    if (!saved) return null;
    if (visible(saved.element)) return saved.element;
    const items = focusables(saved.area);
    return (saved.key && items.find(el => el.dataset.key === saved.key)) ||
      items[Math.min(saved.index, items.length - 1)];
  }
  function place(element) {
    if (!visible(element) || !scope().contains(element)) return false;
    element.focus({ preventScroll:true });
    const area = region(element);
    if (area && area.scrollHeight > area.clientHeight) {
      const outer = area.getBoundingClientRect(), inner = element.getBoundingClientRect();
      const top = inner.top - outer.top - 7, bottom = inner.bottom - outer.bottom + 7;
      if (top < 0 || bottom > 0) area.scrollTop += top < 0 ? top : bottom;
    }
    return true;
  }
  function restore(saved) {
    if (place(resolve(saved))) return;
    if (state.playerOpen && !activeDialog()) {
      if (controlsHidden()) $("#karaokePlayer").focus();
      else place($("#playerPlayButton"));
      return;
    }
    if (activeDialog()) place(focusables(activeDialog())[0]);
    else place($(".nav-list [aria-current]")) || place($("#pageSearchInput"));
  }
  const markup = new WeakMap();
  function paint(selector, html) {
    const target = $(selector);
    if (markup.get(target) === html) return;
    const focus = target.contains(document.activeElement) && remember();
    target.innerHTML = html;
    markup.set(target, html);
    if (focus) restore(focus);
  }
  const viewMemory = new Map();
  let queueReturnFocus;
  function displayView() {
    const name = state.activeView;
    const queue = $("#queuePanel");
    (wide.matches ? $("#appShell") : $(".workspace")).appendChild(queue);
    queue.classList.toggle("is-active", name === "queue");
    $("#main-content").hidden = name === "queue" && !wide.matches;
    $$("[data-view]").forEach(el => el.classList.toggle("is-active", el.dataset.view === name));
    const active = name === "search" || (phone.matches && ["charts","artists"].includes(name)) ? "home" : name;
    $$(".nav-list [data-view-target]").forEach(el => {
      if (el.dataset.viewTarget === active) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
  }
  function navigate(name, { back = false, search = false, saved = null } = {}) {
    if (name === "queue" && wide.matches) {
      queueReturnFocus = remember();
      place(focusables($("#queuePanel"))[0]);
      return;
    }
    $("#toastRegion").hidden = true;
    const main = $("#main-content");
    const previous = state.activeView;
    if (previous !== name) {
      if (!back) {
        const focus = region(document.activeElement) === $("#sideNav") ? viewMemory.get(previous) || remember() : remember();
        state.viewHistory.push({ name:previous, focus, scroll:main.scrollTop, query:$("#pageSearchInput").value });
        if (state.viewHistory.length > 32) state.viewHistory.shift();
      }
      state.activeView = name;
      displayView();
      renderView();
      main.scrollTop = saved?.scroll || 0;
      if (name === "settings" && !isGuestRoom() && state.apiAvailable) loadStorageVolumes({ quiet:true });
    }
    if (search) place($("#pageSearchInput"));
    else if (saved) restore(saved.focus);
    else {
      const pane = name === "queue" ? $("#queuePanel") : main;
      if (name === "home" && !viewMemory.has(name)) place($("#pageSearchInput"));
      else place(resolve(viewMemory.get(name))) || place(focusables(pane)[0]) || restore();
    }
  }
  function openDialog(dialog) {
    if (dialog.hasAttribute("open")) return;
    clearPlayerControlsAutoHide();
    dialogStack.push({ dialog, saved:remember() });
    dialog.showModal();
    dialog.scrollTop = 0;
    place($("[autofocus]", dialog) || focusables(dialog)[0]);
  }
  function onDialogClosed(dialog) {
    if (activeDialog() !== dialog || dialog.hasAttribute("open")) return;
    const previous = dialogStack.pop();
    if (dialog.id === "bilibiliLoginDialog") stopBilibiliLoginPolling({ cancel:true });
    if (dialog.id === "lyricsDialog") {
      state.lyricSearchToken++;
      $("#lyricsSearchButton").removeAttribute("aria-busy");
    }
    if (dialog.id === "confirmDialog") previous.confirm(false);
    if (dialog.contains($("#toastRegion"))) {
      $("#toastRegion").hidden = true;
      document.body.appendChild($("#toastRegion"));
    }
    if (state.playerOpen && !activeDialog()) revealPlayerControls();
    restore(previous.saved);
  }
  function closeDialog(dialog) {
    if (dialog !== activeDialog()) return;
    dialog.close();
    onDialogClosed(dialog);
  }
  function confirmAction(message) {
    const dialog = $("#confirmDialog");
    $("p", dialog).textContent = message;
    return new Promise(resolve => {
      openDialog(dialog);
      dialogStack[dialogStack.length - 1].confirm = resolve;
    });
  }
  function handleAndroidBack() {
    if (activeDialog()) closeDialog(activeDialog());
    else if (state.playerOpen) {
      if (controlsHidden()) closePlayer();
      else hidePlayerControls();
    } else if (wide.matches && region(document.activeElement) === $("#queuePanel")) {
      restore(queueReturnFocus || viewMemory.get(state.activeView));
    } else if (state.viewHistory.length) {
      const saved = state.viewHistory.pop();
      if (saved.name === "search" && $("#pageSearchInput").value !== saved.query) {
        search(saved.query, true, saved);
      } else navigate(saved.name, { back:true, saved });
    } else if (state.activeView !== "home") navigate("home", { back:true });
    else return false;
    return true;
  }
  window.EasyKtvAndroidBack = Object.freeze({ handle:handleAndroidBack });

  // Move within actual visual rows, including wrapped actions and rows outside
  // the viewport. Crossing a pane boundary is explicit so fixed bars can't
  // intercept Down while scrolling through songs.
  function rowsIn(area) {
    const rows = [];
    const boxes = focusables(area).map(el => {
      const rect = el.getBoundingClientRect();
      return { el, x:rect.left + rect.width / 2, y:rect.top + rect.height / 2 };
    }).sort((a,b) => a.y - b.y);
    for (const box of boxes) {
      let row = rows[rows.length - 1];
      if (!row || box.y - row[0].y > 21) { row = []; rows.push(row); }
      row.push(box);
    }
    return rows.map(row => row.sort((a,b) => a.x - b.x));
  }
  function moveFocus(key) {
    const origin = document.activeElement, area = region(origin);
    if (!area || !scope().contains(origin)) return restore();
    const rows = rowsIn(area);
    const y = rows.findIndex(row => row.some(box => box.el === origin));
    if (y < 0) return restore();
    const row = rows[y], x = row.findIndex(box => box.el === origin);
    const vertical = key === "ArrowUp" || key === "ArrowDown";
    const step = key === "ArrowLeft" || key === "ArrowUp" ? -1 : 1;
    // Up and Down must never land on a delete button by accident.
    const deletes = el => el.matches("[data-delete-song],[data-remove]");
    const landing = items => {
      const safe = deletes(origin) ? [] : items?.filter(item => !deletes(item.el));
      return safe?.length ? safe : items;
    };
    const closest = (items, axis) => landing(items)?.reduce((best, item) =>
      Math.abs(item[axis] - row[x][axis]) < Math.abs(best[axis] - row[x][axis]) ? item : best)?.el;
    const target = vertical ? closest(rows[y + step], "x") : row[x + step]?.el;
    if (target) return place(target);
    if (activeDialog() || state.playerOpen) return;
    const nav = $("#sideNav"), bar = $("#playBar"), search = $("#searchForm");
    const queue = $("#queuePanel"), main = $("#main-content"), status = $("#connection");
    const pane = main.hidden ? queue : main;
    if (!vertical) {
      if (area === nav && !phone.matches && step < 0) {
        place(focusables(bar)[0] || $("#pageSearchInput"));
      } else if (area === nav && !phone.matches && step > 0) {
        place(resolve(viewMemory.get(state.activeView))) || place($("#pageSearchInput"));
      } else if (step < 0 && area === queue && wide.matches) {
        place(resolve(viewMemory.get(state.activeView))) || place($("#pageSearchInput"));
      } else if (step < 0 && !phone.matches) {
        place($(".nav-list [aria-current]"));
      } else if (step > 0 && wide.matches && (area === main || area === search)) {
        queueReturnFocus = remember();
        place(focusables(queue)[0]);
      }
      return;
    }
    const order = [status, search, pane, bar];
    if (phone.matches) order.push(nav);
    if (area === nav && !phone.matches) {
      place(step > 0 ? focusables(bar)[0] || $("#pageSearchInput") : $("#pageSearchInput"));
      return;
    }
    if (area === queue && wide.matches) {
      place(step > 0 ? focusables(bar).slice(-1)[0] || $("#pageSearchInput") : $("#pageSearchInput"));
      return;
    }
    let i = order.indexOf(area);
    for (let n = 1; n < order.length; n++) {
      i = (i + step + order.length) % order.length;
      const next = rowsIn(order[i]);
      if (next.length) {
        place(closest(next[step > 0 ? 0 : next.length - 1], "x"));
        return;
      }
    }
  }
  function handleKey(event) {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
    const code = event.keyCode;
    const key = event.key && event.key !== "Unidentified" ? event.key :
      ({ 4:"Back", 13:"Enter", 37:"ArrowLeft", 38:"ArrowUp", 39:"ArrowRight", 40:"ArrowDown", 19:"ArrowUp", 20:"ArrowDown", 21:"ArrowLeft", 22:"ArrowRight", 23:"Enter",
        66:"Enter", 85:"MediaPlayPause", 86:"MediaStop", 87:"MediaTrackNext",
        126:"MediaPlay", 127:"MediaPause" })[code];
    const el = document.activeElement;
    const editing = el.matches("input:not([type=range]):not([type=checkbox]),textarea");
    const arrow = /^Arrow(Left|Right|Up|Down)$/.test(key);
    const ok = ["Enter","OK","Select","Accept"].includes(key);
    const media = {
      MediaPlayPause:togglePlayback, MediaPlay:() => { if (!state.playing) togglePlayback(); },
      MediaPause:() => { if (state.playing) togglePlayback(); },
      MediaTrackNext:() => playNextSong(), MediaStop:stopPlayback
    };
    if (Object.prototype.hasOwnProperty.call(media, key) && !isGuestRoom()) {
      event.preventDefault();
      if (!event.repeat) media[key]();
      return;
    }
    if (["Back","Escape","BrowserBack","GoBack"].includes(key) || (key === "Backspace" && !editing)) {
      if (event.repeat || handleAndroidBack()) event.preventDefault();
      return;
    }
    if (arrow || ok || key === "Tab") root.classList.add("remote");
    if (ok && editing && key !== "Enter") {
      event.preventDefault();
      if (el.id === "pageSearchInput") search(el.value, true);
      else if (el.id === "lyricsSearchInput") searchLyricsForSong();
      else if (el.id === "bvidInput") inspectBvid();
      else el.click();
      return;
    }
    if (state.playerOpen && !activeDialog()) {
      if (controlsHidden()) {
        event.preventDefault();
        if (key === "ArrowLeft" || key === "ArrowRight") seekBy(key === "ArrowLeft" ? -5 : 5);
        else revealPlayerControls(true);
        return;
      }
      revealPlayerControls();
      if (key === " ") { event.preventDefault(); togglePlayback(); return; }
    }
    if (arrow) {
      if (el.type === "range" && ["ArrowLeft","ArrowRight"].includes(key)) return;
      if (editing && !root.classList.contains("tv") && el.value &&
        ((key === "ArrowLeft" && el.selectionStart > 0) ||
         (key === "ArrowRight" && el.selectionEnd < el.value.length))) return;
      event.preventDefault();
      moveFocus(key);
    } else if (ok && !editing) {
      event.preventDefault();
      if (!event.repeat && el.matches(controls)) el.click();
    }
  }

  const suggestions = ["周杰伦","孙燕姿","陈奕迅","王菲","五月天","邓紫棋"];
  const empty = (text, action = "去搜歌") =>
    `<div class="empty">${encode(text)}${action ? `<button data-search="">${action}</button>` : ""}</div>`;
  const tiles = names => `<div class="tiles">${names.map(name =>
    `<button data-search="${encode(name)}" data-key="search-${encode(name)}">${icon("search")}<span>${encode(name)}</span></button>`).join("")}</div>`;
  const rows = html => html ? `<div class="rows">${html}</div>` : "";
  const pages = {};
  function paged(name, items, render) {
    const size = name === "recent" ? 3 : state.libraryPageSize;
    const count = Math.ceil(items.length / size);
    const page = pages[name] = Math.max(1, Math.min(count, pages[name] || 1));
    const start = (page - 1) * size;
    const content = items.slice(start, start + size).map((item, i) => render(item, start + i)).join("");
    const controls = count > 1 ? `<div class="paging">
      <button data-page="${name}" data-step="-1" ${page === 1 ? "disabled" : ""}>上一页</button>
      <span>${page} / ${count}</span>
      <button data-page="${name}" data-step="1" ${page === count ? "disabled" : ""}>下一页</button></div>` : "";
    return (name === "artists" ? `<div class="tiles">${content}</div>` : rows(content)) + controls;
  }
  function songInfo(song, key, meta, status = "", rank = "") {
    const image = song.coverUrl ? `<img loading="lazy" decoding="async" alt="" referrerpolicy="no-referrer" src="${encode(song.coverUrl)}">` : "";
    return `<button class="song-info" data-song="${encode(song.id)}" data-key="detail-${encode(key)}" aria-label="${encode(song.title)}，歌曲详情">
      ${rank ? `<span class="rank">${rank}</span>` : ""}
      <span class="cover">${icon("disc")}${image}</span>
      <span class="song-copy"><strong>${encode(song.title)}</strong><small>${encode(meta)}</small>
      ${status ? `<span class="phone">${encode(status)}</span>` : ""}</span></button>`;
  }
  function songRow(song, options = {}) {
    const id = encode(song.id);
    const key = options.key || song.id;
    const ready = songHasPlayableMedia(song);
    const preparing = state.tasks.some(t => t.songId === song.id && activeTask(t));
    const availability = ready ? (song.media.accompaniment ? "已就绪" : "仅原唱") : (preparing ? "准备中" : "未下载");
    const status = options.status || availability;
    const text = ready || preparing ? "点歌" : "下载并点歌";
    const meta = `${artist(song)} · ${duration(song)}`;
    return `<article class="row">
      ${songInfo(song, key, meta, status, options.rank)}
      <span class="state">${encode(status)}</span>
      <button class="primary" data-order="${id}" data-key="order-${encode(key)}">${text}</button>
      ${options.library && !isGuestRoom() ? `<button class="action" data-delete-song="${id}" data-key="delete-${id}">删除</button>` : ""}
      </article>`;
  }
  const ranked = () => state.ranking.filter(item => getSong(item.songId));
  const rankRow = (entry, index) => songRow(getSong(entry.songId), {
    status:`唱过 ${entry.count} 次`, rank:index + 1, key:`rank-${entry.songId}`
  });
  function renderHome() {
    const recent = state.history;
    const top = ranked();
    let content = "";
    if (!top.length && !recent.length) {
      content = `<h2>${icon("search")}搜索建议</h2><p>搜歌点唱后，这里会显示最近唱过的歌和本地常唱。</p>${tiles(suggestions)}`;
    } else {
      if (recent.length) content += `<h2>${icon("recent")}最近唱过</h2>` + paged("recent", recent, entry =>
        !getSong(entry.songId) ? `<article class="row"><div class="song-copy">歌曲已从曲库删除<small>${encode(entry.singer)} · 唱过</small></div><button data-search="">去搜歌</button></article>` :
        songRow(getSong(entry.songId), {
          key:entry.id,
          status:`${entry.singer} · ${{ singing:"正在唱", finished:"已唱完", played:"唱过" }[entry.status]}`
        }));
      if (top.length) content += `<h2>${icon("chart")}本地常唱</h2>` + rows(top.slice(0,5).map(rankRow).join(""));
    }
    paint("#homeLists", content);
  }
  function renderArtists() {
    const counts = new Map();
    state.songs.forEach(song => {
      if (song.artist) counts.set(song.artist, (counts.get(song.artist) || 0) + 1);
    });
    const names = Array.from(counts.keys()).sort((a,b) => a.localeCompare(b,"zh"));
    paint("#artistGrid", names.length ? paged("artists", names, name =>
      `<button data-search="${encode(name)}" data-key="artist-${encode(name)}">${icon("artist")}<span>${encode(name)}</span><small>${counts.get(name)} 首</small></button>`) :
      `<p>曲库还没有歌手，选个名字搜歌吧。</p><h2>搜索建议</h2>${tiles(suggestions)}`);
  }
  let remoteSearchTimer;
  function renderSearchResults() {
    const query = $("#pageSearchInput").value.trim().toLowerCase();
    const local = state.songs.filter(s => [s.title,s.artist,s.sourceOwner,s.bvid].join(" ").toLowerCase().includes(query));
    const localVideos = new Set(local.map(song => song.bvid));
    const remote = state.remoteSongs.filter(song => !localVideos.has(song.bvid));
    const total = local.length + remote.length;
    const message = state.searchLoading ? "正在搜歌…" : state.searchError ||
      (query.length < 2 ? "输入至少两个字可搜索更多歌曲。" : `找到 ${total} 首`);
    setText("#searchConnection", message);
    let content = local.length ? `<h2>本地曲库</h2>${paged("local", local, song => songRow(song))}` : "";
    if (remote.length) content += `<h2>在线歌曲</h2>${paged("remote", remote, song => songRow(song))}`;
    if (!total && !state.searchLoading) content += empty(state.searchError ? "可换个歌名搜索本地曲库。" : "没搜到，换个歌名试试。", "重新搜歌");
    paint("#searchResults", content);
  }
  function search(value, immediate = false, saved = null) {
    clearTimeout(remoteSearchTimer);
    const query = value.trim(), token = ++state.searchRequestToken;
    pages.remote = pages.local = 1;
    state.searchError = "";
    state.remoteSongs = [];
    state.searchLoading = query.length >= 2;
    if ($("#pageSearchInput").value !== value) $("#pageSearchInput").value = value;
    navigate(query ? "search" : "home", { search:!saved, back:!!saved || !query, saved });
    if (!saved) $("#main-content").scrollTop = 0;
    if (!query) return;
    renderSearchResults();
    if (!state.searchLoading) return;
    remoteSearchTimer = setTimeout(async () => {
      try {
        const params = queryParams({ q:query, page:1, page_size:24 });
        const payload = await requestApi(`/api/bilibili/search?${params}`);
        if (token !== state.searchRequestToken) return;
        state.remoteSongs = payload.results.map(item => normalizeSong({
          ...item, remote:true, id:`remote-${item.bvid}-${item.page || 1}`
        }));
      } catch {
        if (token === state.searchRequestToken) state.searchError = "在线搜索失败，请检查网络后再搜。";
      } finally {
        if (token === state.searchRequestToken) {
          state.searchLoading = false;
          renderSearchResults();
        }
      }
    }, immediate ? 0 : 420);
  }
  const activeTask = task => ["running","waiting","queued","pending","cancelling"].includes(task.status);
  function renderLibrary() {
    const tasks = state.tasks.filter(t => activeTask(t) || t.canRetry || t.status === "failed");
    tasks.sort((a,b) => Number(activeTask(b)) - Number(activeTask(a)));
    paint("#taskList", !tasks.length ? `<p>暂无准备中的歌曲</p>` : paged("tasks", tasks, task => {
      const song = getSong(task.songId);
      const action = task.canRetry ? "retry" : task.canCancel ? "cancel" : "";
      const stage = { downloading:"下载中", separating:"生成伴奏", decoding:"读取音频", encoding:"保存中", validating:"检查中" };
      const progress = Math.min(100, Math.max(0, Number(task.progress) || 0));
      const message = activeTask(task) ? `${stage[task.phase] || "准备中"} · ${progress}%` : task.status === "cancelled" ? "已取消" : "准备失败";
      return `<article class="row"><div class="song-copy"><strong>${encode(song?.title || task.title || "歌曲已移除")}</strong>
        <small>${message}</small><div class="track"><i style="transform:scaleX(${progress/100})"></i></div></div>
        ${action && !isGuestRoom() ? `<button data-job-id="${encode(task.id)}" data-key="job-${encode(task.id)}" data-job-action="${action}">${action === "retry" ? "重试" : "取消"}</button>` : ""}</article>`;
    }));
    const songs = state.songs.slice();
    const sort = state.librarySort;
    if (sort === "title") songs.sort((a,b) => a.title.localeCompare(b.title,"zh"));
    if (sort === "artist") songs.sort((a,b) => artist(a).localeCompare(artist(b),"zh"));
    if (sort === "recent") songs.sort((a,b) => b.createdAt - a.createdAt);
    paint("#libraryList", songs.length ? paged("library", songs, song => songRow(song, { library:true })) :
      empty("曲库还没有歌，搜一首下载吧。"));
  }
  function renderQueue() {
    const pending = pendingQueueItems(), song = currentSong();
    setText("#queueCount", String(pending.length));
    const clear = $("#clearQueueButton");
    if (!pending.length && document.activeElement === clear) place($("#pageSearchInput"));
    clear.hidden = !pending.length;
    paint("#queueNow", song ? `<div class="row">${songInfo(song,"current",`${state.currentSinger} · ${artist(song)}`)}</div>` : `<p>还没开始演唱</p>`);
    paint("#queueList", pending.length ? paged("queue", pending, entry => {
      const item = getSong(entry.songId), id = encode(entry.id);
      const meta = `${entry.singer} · ${item && songHasPlayableMedia(item) ? "已就绪" : "未就绪"}`;
      return `<article class="row">${item ? songInfo(item,entry.id,meta) : "<strong>曲库中找不到这首歌</strong>"}
        <div class="actions">
        ${!isGuestRoom() && songHasPlayableMedia(item) ? `<button data-sing="${id}" data-key="sing-${id}">演唱</button>` : ""}
        ${!isGuestRoom() ? `<button data-priority="${id}" data-key="move-${id}">置顶</button>` : ""}
        ${!isGuestRoom() || entry.isOwn ? `<button data-remove="${id}" data-key="remove-${id}">删除</button>` : ""}
        </div></article>`;
    }) : empty("还没有待唱歌曲", "去点歌"));
    updateCurrentSongUi();
  }
  function renderView() {
    switch (state.activeView) {
      case "home": renderHome(); break;
      case "artists": renderArtists(); break;
      case "charts": {
        const items = ranked();
        paint("#chartList", items.length ? paged("ranking", items, rankRow) : empty("还没有开唱记录，点一首开始唱吧。"));
        break;
      }
      case "library": renderLibrary(); break;
      case "search": renderSearchResults(); break;
      case "settings": renderStorage(); break;
    }
  }
  function renderAll() {
    const count = state.tasks.filter(activeTask).length;
    setText("#taskBadge", String(count));
    $("#taskBadge").hidden = !count;
    renderView();
    renderQueue();
    updatePlayerUi();
  }

  async function requestApi(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {})
      }
    }).catch(() => { throw new Error("连接失败，请重试。"); });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      setText("#diagnostic", detail.error || String(response.status));
      const error = new Error(response.status === 403 ? "无权操作，请重新扫码。" : "请稍后重试。");
      error.status = response.status;
      error.payload = detail;
      throw error;
    }
    return response.json();
  }

  function activeMaxVideoHeight() {
    const value = Number(state.maxVideoHeight);
    return [480, 720, 1080].includes(value) ? value : 1080;
  }

  let toastTimer;
  function showToast(title, message = "", type = "success") {
    const toast = $("#toastRegion");
    (activeDialog() || document.body).appendChild(toast);
    clearTimeout(toastTimer);
    toast.textContent = [title, message === "Failed to fetch" ? "请检查连接后重试。" : message].filter(Boolean).join(" · ");
    toast.hidden = false;
    toastTimer = setTimeout(() => { toast.hidden = true; }, type === "warning" ? 3500 : 2100);
  }
  function connection(online, error) {
    state.apiAvailable = online;
    root.classList.remove("awaiting");
    $("#connection").hidden = online;
    if (!online) setText("#connection span", [401,403].includes(error?.status)
      ? isGuestRoom() ? "房间已过期，请重新扫码。" : "请在点歌机上打开，手机请扫码加入。"
      : "房间已离线，请检查连接。");
    $("#retryRoom").hidden = online;
    if (online && (document.activeElement === document.body || document.activeElement === $("#retryRoom"))) restore();
  }

  function applyPlayerSnapshot(player, { syncPosition = false } = {}) {
    if (!player || typeof player !== "object") return false;
    const syncedSong = player.songId ? getSong(player.songId) : null;
    if (!syncedSong) {
      resetCurrent();
      return false;
    }
    const songChanged = Boolean(
      syncedSong.id !== state.currentSongId ||
      (player.queueItemId && player.queueItemId !== state.currentQueueItemId)
    );
    const wasPlaying = state.playing;
    if (songChanged) state.loadedMediaSignature = "";
    state.currentSongId = syncedSong.id;
    state.duration = Number(syncedSong.durationSeconds || state.duration || 1);
    if (Object.prototype.hasOwnProperty.call(player, "queueItemId")) {
      state.currentQueueItemId = String(player.queueItemId || "");
    }
    if (Object.prototype.hasOwnProperty.call(player, "singer")) {
      state.currentSinger = String(player.singer || "本桌");
    }
    if (player.status) state.playing = player.status !== "paused";
    if (player.mode) state.originalMode = player.mode === "original";
    if (syncedSong && !syncedSong.media?.accompaniment) state.originalMode = true;
    if (syncedSong && !syncedSong.media?.original) state.originalMode = false;
    const local = !songChanged && engine.song && !isGuestRoom();
    // A room snapshot stores a command position, not a ticking clock. A queue
    // refresh or an echo of our own play command must never rewind the master.
    const position = Number(player.positionSeconds);
    if (songChanged || (syncPosition && (!local || !wasPlaying || !state.playing || roomSeek))) {
      if (Number.isFinite(position)) state.elapsed = Math.max(0, position);
    }
    if (local) {
      if (engine.setMode(state.originalMode ? "original" : "accompaniment") === false) {
        state.originalMode = engine.song.mode === "original";
      }
      if (wasPlaying && !state.playing) engine.pause();
      if (syncPosition && (roomSeek || !wasPlaying || !state.playing) && Number.isFinite(position)
          && Math.abs(engine.getPositionMs() / 1000 - position) > (roomSeek ? 0.5 : 0.1)) {
        engine.seekTo(position * 1000);
      }
      if (!wasPlaying && state.playing) engine.play();
    }
    roomSeek = false;
    return songChanged;
  }

  function applyRoomSnapshot(snapshot, { syncPlayer = false } = {}) {
    if (!snapshot || typeof snapshot !== "object") return false;
    if (snapshot.revision < state.roomRevision) return false;
    if (snapshot.history) state.history = snapshot.history.filter(item =>
      ["singing","played","finished"].includes(item.status));
    if (snapshot.ranking) state.ranking = snapshot.ranking;
    if (snapshot.room?.id) state.roomId = String(snapshot.room.id);
    const revision = Number(snapshot.revision ?? snapshot.room?.revision);
    if (Number.isInteger(revision) && revision >= 0) {
      state.roomRevision = revision;
    }
    const eventId = Number(snapshot.eventId);
    if (Number.isInteger(eventId) && eventId >= 0) {
      state.roomEventId = Math.max(state.roomEventId, eventId);
    }
    const playerChanged = syncPlayer
      ? applyPlayerSnapshot(snapshot.player, { syncPosition: true })
      : false;
    if (Array.isArray(snapshot.queue)) state.queue = snapshot.queue;
    return playerChanged;
  }

  function applyRoomCommand(payload, { syncPlayer = true } = {}) {
    const snapshot = payload?.snapshot || payload;
    return applyRoomSnapshot(snapshot, { syncPlayer });
  }

  let catalogSignature = "", taskSignature = "", lastSnapshot = "";
  function normalizeBootstrap(payload) {
    if (payload.revision < state.roomRevision) return;
    const songData = JSON.stringify(payload.songs);
    const taskData = JSON.stringify(payload.tasks);
    const version = JSON.stringify([payload.revision, payload.player, payload.queue, payload.history, payload.ranking]);
    const changed = catalogSignature !== songData || taskSignature !== taskData || lastSnapshot !== version;
    state.storage = payload.storage;
    if (state.activeView === "settings") renderStorage();
    if (!changed && !roomSeek) return;
    if (songData !== catalogSignature) indexSongs(payload.songs || []);
    state.tasks = payload.tasks || [];
    catalogSignature = songData;
    taskSignature = taskData;
    lastSnapshot = pendingControls ? "" : version;
    const playerChanged = applyRoomSnapshot(payload, { syncPlayer:!pendingControls });
    if (playerChanged && !isGuestRoom()) {
      loadPlayerMedia(currentSong());
      loadStoredLyrics(currentSong());
    }
    renderAll();
  }
  let bootstrapRequest;
  async function refreshBootstrap() {
    if (bootstrapRequest) return bootstrapRequest;
    bootstrapRequest = (async () => {
      const payload = await requestApi(roomApiPath("/snapshot"));
      if (!Array.isArray(payload.songs)) throw new Error("曲库加载失败");
      const recovered = !state.apiAvailable;
      connection(true);
      normalizeBootstrap(payload);
      connectRoomEvents();
      if (recovered && !isGuestRoom()) {
        updateJoinDialog();
        if (state.activeView === "settings") loadStorageVolumes({quiet:true});
      }
    })();
    try { await bootstrapRequest; }
    catch (error) { connection(false, error); throw error; }
    finally { bootstrapRequest = null; }
  }
  async function bootstrap() {
    try {
      await establishGuestRoomSession();
      await refreshBootstrap();
    } catch (error) {
      connection(false, error);
      renderAll();
    }
  }
  async function establishGuestRoomSession() {
    if (!isGuestRoom()) return;
    const url = new URL(window.location.href);
    const joinToken = url.searchParams.get("join");
    if (!joinToken) return;
    const payload = await requestApi(roomApiPath("/join"), {
      method: "POST",
      body: JSON.stringify({
        join_token: joinToken,
        display_name: "手机用户"
      })
    });
    if (payload?.snapshot) {
      normalizeBootstrap(payload.snapshot);
    }
    // A QR token is short-lived credentials, not a bookmark.  Once it has
    // exchanged for the HttpOnly room session cookie, remove it from history.
    url.searchParams.delete("join");
    window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
  }

  function scheduleRoomSnapshotRefresh() {
    if (roomSnapshotRefreshTimer) return;
    roomSnapshotRefreshTimer = window.setTimeout(() => {
      roomSnapshotRefreshTimer = null;
      if (bootstrapRequest) scheduleRoomSnapshotRefresh();
      else refreshBootstrap().catch(() => {});
    }, 80);
  }

  function connectRoomEvents() {
    if (!("WebSocket" in window)) return;
    if (!state.apiAvailable || roomSocket?.readyState === WebSocket.OPEN
      || roomSocket?.readyState === WebSocket.CONNECTING) return;
    window.clearTimeout(roomSocketReconnectTimer);
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const endpoint = new URL(
      roomApiPath(`/events?after=${encodeURIComponent(state.roomEventId || 0)}`),
      window.location.origin
    );
    endpoint.protocol = protocol;
    let socket;
    try {
      socket = new WebSocket(endpoint.toString());
    } catch {
      // Some embedded browsers allow HTTP but disable WebSockets. Keep polling.
      return;
    }
    roomSocket = socket;
    socket.addEventListener("message", (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (payload.type === "ready") {
          state.roomEventId = Math.max(state.roomEventId, Number(payload.eventId) || 0);
          if (Number(payload.revision) > state.roomRevision) scheduleRoomSnapshotRefresh();
          return;
        }
        if (payload.type === "event" && payload.event) {
          state.roomEventId = Math.max(state.roomEventId, Number(payload.event.id) || 0);

          if (payload.event.type === "player.changed" &&
              ["seek", "replay"].includes(payload.event.payload?.action)) roomSeek = true;
          scheduleRoomSnapshotRefresh();
        }
      } catch {
        // A malformed frame must not tear down the local player UI; the
        // ordinary snapshot fallback will repair state on the next interval.
      }
    });
    socket.addEventListener("close", () => {
      if (roomSocket === socket) roomSocket = null;
      if (!state.apiAvailable) return;
      roomSocketReconnectTimer = window.setTimeout(connectRoomEvents, 1500);
    });
    socket.addEventListener("error", () => socket.close());
  }

  function currentJoinUrl() {
    return String(state.joinUrl || "").trim();
  }

  function isLoopbackUrl(value) {
    if (!value) return true;
    try {
      return /^(localhost|127(?:\.\d{1,3}){3}|::1)$/i.test(new URL(value).hostname);
    } catch {
      return true;
    }
  }

  async function updateJoinDialog() {
    if (isGuestRoom()) return;
    setText(".join-hint", "正在获取二维码…");
    state.joinUrl = "";
    try {
      const payload = await requestApi("/api/room");
      state.joinUrl = String(payload.joinUrl || "");
      state.joinExpiresAt = Number(payload.expiresAt || 0) * 1000;
    } catch {
      // Leave the refresh action available.
    }
    const available = state.joinUrl && !isLoopbackUrl(state.joinUrl);
    if (!available) state.joinExpiresAt = Date.now() + 60000;
    const url = `/api/join-qr.svg?t=${Date.now()}`;
    const message = available ? "手机连上同一 Wi-Fi 后扫码加入。" : "请先连接 Wi-Fi，再刷新二维码。";
    setText("#joinSummary", message);
    setText(".join-hint", message);
    $("#copyJoinUrl").hidden = !available;
    for (const image of $$("#homeQr,.join-qr-image")) {
      image.hidden = !available;
      if (available) image.src = url;
    }
  }
  function openSongDialog(song) {
    if (!song) return;
    state.selectedSong = song;
    setText("#songDialogTitle", song.title);
    setText("#songDialogArtist", `${artist(song)} · ${duration(song)}`);
    const ready = songHasPlayableMedia(song);
    const preparing = state.tasks.some(t => t.songId === song.id && activeTask(t));
    setText("#songDialogQuality", ready ? "已就绪" : preparing ? "正在准备，完成后就能唱。" : "这首歌还没下载，约需几分钟。");
    $("#startSongButton").hidden = !ready;
    $("#openLyricsButton").hidden = song.remote;
    setText("#confirmAddSongButton", ready || preparing ? "点歌" : "下载并点歌");
    openDialog($("#songDialog"));
  }
  function reportRoomError(error) {
    if (error.payload?.snapshot) {
      applyConflict(error.payload.snapshot);
      showToast("已点有变化，请再试一次。", "", "warning");
    } else {
      if (!error.status) connection(false, error);
      showToast("操作未完成", error.message, "warning");
    }
  }
  function applyConflict(snapshot) {
    const changed = applyRoomCommand(snapshot);
    if (changed && !isGuestRoom()) {
      loadPlayerMedia(currentSong());
      loadStoredLyrics(currentSong());
    }
    renderAll();
  }
  const orders = new Set();
  async function orderSong(song, singer = "本桌") {
    if (!song || orders.has(song.id)) return;
    if (!state.apiAvailable) return showToast("房间已离线，请先重试。");
    orders.add(song.id);
    try {
      let target = song;
      if (!songHasPlayableMedia(song) && !state.tasks.some(t => t.songId === song.id && activeTask(t))) {
        showToast("正在准备", song.title);
        const imported = await requestApi("/api/imports", {
          method:"POST", body:JSON.stringify({
            source:song.bvid, page:Number(song.page || 1), title:song.title,
            artist:song.artist || "", withVideo:true, prepareStems:true,
            hasEmbeddedLyrics:Boolean(song.hasEmbeddedLyrics), maxVideoHeight:activeMaxVideoHeight()
          })
        });
        target = normalizeSong(imported.song);
        if (!byId.has(target.id)) state.songs.unshift(target);
        byId.set(target.id, target);
      }
      const payload = await requestApi(roomApiPath("/queue"), {
        method:"POST", body:JSON.stringify({ songId:target.id, singer, ...roomCommandFields() })
      });
      applyRoomCommand(payload, { syncPlayer:false });
      renderAll();
      if (activeDialog() === $("#songDialog") && state.selectedSong === song) closeDialog($("#songDialog"));
      showToast(songHasPlayableMedia(target) ? "已点歌" : "已点歌，正在准备", target.title);
      if (!songHasPlayableMedia(song)) refreshBootstrap().catch(() => {});
    } catch (error) { reportRoomError(error); }
    finally { orders.delete(song.id); }
  }
  async function editQueue(id, move = false) {
    if (!state.apiAvailable) return showToast("房间已离线，请先重试。");
    if (!id && !await confirmAction("清空所有待唱歌曲？正在唱的歌会继续播放。")) return;
    if (move && state.queue[0]?.id === id) return showToast("已经在第一位。");
    const path = roomApiPath("/queue" + (id ? "/" + encodeURIComponent(id) : ""));
    try {
      const payload = await requestApi(move ? path : `${path}?${roomCommandQuery()}`, move ?
        { method:"PATCH", body:JSON.stringify({ action:"priority", ...roomCommandFields() }) } : { method:"DELETE" });
      if (move) pages.queue = 1;
      applyRoomCommand(payload, { syncPlayer:false });
      renderQueue();
      showToast(move ? "已置顶" : id ? "已删除" : "已清空待唱");
    } catch (error) { reportRoomError(error); }
  }

  function formatStorageBytes(value) {
    const bytes = Math.max(0, Number(value) || 0);
    const units = ["B", "KB", "MB", "GB", "TB"];
    let amount = bytes;
    let unitIndex = 0;
    while (amount >= 1024 && unitIndex < units.length - 1) {
      amount /= 1024;
      unitIndex += 1;
    }
    const digits = unitIndex === 0 || amount >= 100 ? 0 : 1;
    return `${amount.toFixed(digits)} ${units[unitIndex]}`;
  }

  function renderStorage() {
    const data = state.storage;
    const offline = data?.mode === "offline" || data?.mounted === false;
    setText("#storageAvailable", offline ? "硬盘离线，请重新连接。" :
      data?.totalBytes ? formatStorageBytes(data.freeBytes) + " 可用" : "暂时无法读取存储空间。");
    setText("#storageDetails", data?.totalBytes ?
      `已下载 ${data.cachedSongCount || 0} 首 · 视频 ${formatStorageBytes(data.videoBytes)} · 音频 ${formatStorageBytes(data.audioBytes)}` : "");
  }
  function renderStorageVolumes() {
    const payload = state.storageVolumes;
    if (!payload) return;
    const container = $("#storageVolumeList");
    const active = payload.active || {};
    const selectedId = payload.selectedVolumeId || active.volumeId;
    setText("#storageDeviceSummary", active.displayName || "");
    if (!payload.supportsSelection) {
      paint("#storageVolumeList", "");
      return;
    }
    const volumes = Array.isArray(payload.volumes) ? payload.volumes : [];
    if (!volumes.length) {
      paint("#storageVolumeList", '<p>请连接硬盘后刷新设备。</p>');
      return;
    }
    const currentSongCount = Math.max(
      0,
      Number(active.cachedSongCount ?? state.storage?.cachedSongCount) || 0
    );
    paint("#storageVolumeList", volumes.map((volume) => {
      const id = String(volume.id || "");
      const current = id === selectedId;
      const writable = Boolean(volume.mounted && volume.writable);
      const songCount = Math.max(0, Number(volume.cachedSongCount) || 0);
      const type = volume.removable ? "外置硬盘" : "内置临时存储";
      const space = volume.totalBytes > 0
        ? `${formatStorageBytes(volume.freeBytes)} 可用 / ${formatStorageBytes(volume.totalBytes)}`
        : "暂时无法读取容量";
      let actions = '<span>当前使用</span>';
      if (!current) {
        const switchLabel = songCount > 0 ? "切换到此曲库" : "使用空曲库";
        const migrate = currentSongCount > 0 && songCount === 0 && volume.removable
          ? `<button class="primary" type="button" data-storage-volume="${encode(id)}" data-storage-action="migrate" data-storage-writable="${writable}">复制并切换</button>`
          : "";
        actions = `${migrate}<button type="button" data-storage-volume="${encode(id)}" data-storage-action="switch" data-storage-writable="${writable}">${switchLabel}</button>`;
      }
      return `<article class="storage-volume-card${current ? " is-current" : ""}">
        <div><strong>${encode(volume.displayName || type)}</strong><small>${type} · ${songCount} 首完整歌曲 · ${space}${writable ? "" : " · 当前不可写"}</small></div>
        <div class="storage-volume-actions">${actions}</div>
      </article>`;
    }).join(""));
    $$('[data-storage-action]', container).forEach((button) => {
      button.disabled = button.dataset.storageWritable !== "true";
      button.toggleAttribute("aria-busy", state.storageBusy);
    });
  }

  async function loadStorageVolumes({ quiet = false } = {}) {
    if (isGuestRoom()) return;
    try {
      state.storageVolumes = await requestApi("/api/storage/volumes");
      renderStorageVolumes();
    } catch (error) {
      if (!quiet) {
        showToast("无法读取存储设备", error.message, "warning");
      }
      const container = $("#storageVolumeList");
      if (container) {
        paint("#storageVolumeList", "<p>读取失败，请刷新设备。</p>");
      }
    }
  }

  async function changeStorageVolume(volumeId, action) {
    if (state.storageBusy) return;
    const volumes = state.storageVolumes?.volumes || [];
    const target = volumes.find((item) => String(item.id) === String(volumeId));
    if (!target) return;
    const migration = action === "migrate";
    const confirmed = await confirmAction(
      migration
        ? `把当前完整歌曲复制到“${target.displayName}”并切换吗？\n\n复制后会逐文件校验，原硬盘数据不会删除。`
        : `切换到“${target.displayName}”吗？\n\n这只切换曲库，不会复制或删除任何歌曲。`
    );
    if (!confirmed) return;
    state.storageBusy = true;
    renderStorageVolumes();
    showToast(
      migration ? "正在迁移曲库" : "正在切换曲库",
      migration ? "请保持两块硬盘连接，完成前不要退出应用。" : "正在切换硬盘。"
    );
    try {
      const result = await requestApi("/api/storage/select", {
        method: "POST",
        body: JSON.stringify({ volumeId, action })
      });
      if (!result.restartRequired) {
        showToast("存储位置未变化", "当前已经在使用这块存储设备。");
        return;
      }
      const copied = Number(result.migration?.songsCopied) || 0;
      showToast(
        migration ? `已校验复制 ${copied} 首歌曲` : "曲库位置已保存",
        "应用即将重启并载入所选硬盘。"
      );
      const bridge = window.EasyKtvAndroid;
      if (bridge && typeof bridge.restartForStorageChange === "function") {
        window.setTimeout(() => bridge.restartForStorageChange(), 500);
      } else {
        showToast("请重启应用", "关闭后重新打开，即可载入所选曲库。", "warning");
      }
    } catch (error) {
      showToast("存储操作未完成", error.message, "warning");
    } finally {
      state.storageBusy = false;
      renderStorageVolumes();
    }
  }

  function renderBilibiliAuth() {
    const auth = state.bilibiliAuth;
    setText("#bilibiliAccountTitle", auth.logged_in ? auth.username || "已登录" : "哔哩哔哩");
    setText("#bilibiliAccountDetail", auth.error ? "检查失败，请重试。" : auth.logged_in ? "已登录" : "登录后可下载账号支持的画质。");
    setText("#bilibiliLoginButton", auth.logged_in ? "重新扫码" : "扫码登录");
  }
  async function refreshBilibiliLoginStatus({ quiet = false } = {}) {
    if (isGuestRoom()) return null;
    try {
      const payload = await requestApi("/api/bilibili/login/status");
      state.bilibiliAuth = {

        ...(payload?.login || {})
      };

      renderBilibiliAuth();
      if (!quiet) {
        showToast(
          state.bilibiliAuth.logged_in ? "Bilibili 已登录" : "Bilibili 尚未登录",
          state.bilibiliAuth.logged_in
            ? "下载时会使用账号支持的画质。"
            : "可扫码登录。",
          state.bilibiliAuth.logged_in ? "success" : "warning"
        );
      }
      return payload;
    } catch (error) {
      state.bilibiliAuth = {

        logged_in: false,
        error: error.message || "无法连接 Bilibili 登录状态接口"
      };
      renderBilibiliAuth();
      if (!quiet) showToast("无法检查 Bilibili 状态", error.message, "warning");
      throw error;
    }
  }

  function setBilibiliLoginPollStatus(message, stateName = "waiting") {
    const element = $("#bilibiliLoginPollStatus");
    if (!element) return;
    element.classList.remove("is-error", "is-expired");
    if (stateName === "error") element.classList.add("is-error");
    if (stateName === "expired") element.classList.add("is-expired");
    const label = $("span", element);
    if (label) label.textContent = message;
  }

  function clearBilibiliLoginPollTimer() {
    if (!bilibiliLoginPollTimer) return;
    window.clearTimeout(bilibiliLoginPollTimer);
    bilibiliLoginPollTimer = null;
  }

  async function stopBilibiliLoginPolling({ cancel = false, quiet = true } = {}) {
    const shouldCancel = cancel && bilibiliLoginActive;
    bilibiliLoginActive = false;
    clearBilibiliLoginPollTimer();
    if (!shouldCancel) return;

    try {
      await requestApi("/api/bilibili/login/cancel", {
        method: "POST",
        body: "{}"
      });
    } catch (error) {
      if (!quiet) showToast("无法取消扫码登录", error.message, "warning");
    }
  }

  function setBilibiliLoginQrImage() {
    const image = $("#bilibiliLoginQrImage");
    if (!image) return;
    image.hidden = false;
    image.src = `/api/bilibili/login/qr.svg?t=${Date.now()}`;
  }

  function scheduleBilibiliLoginPoll(delay = BILIBILI_LOGIN_POLL_MS) {
    clearBilibiliLoginPollTimer();
    if (!bilibiliLoginActive) return;
    bilibiliLoginPollTimer = window.setTimeout(async () => {
      bilibiliLoginPollTimer = null;
      if (!bilibiliLoginActive || bilibiliLoginPollInFlight) return;
      bilibiliLoginPollInFlight = true;
      try {
        const payload = await requestApi("/api/bilibili/login/poll", {
          method: "POST",
          body: "{}"
        });
        if (!bilibiliLoginActive) return;
        const loginState = String(payload?.state || "waiting");
        setBilibiliLoginPollStatus(
          String(payload?.message || "正在等待扫码确认…"),
          loginState
        );
        if (loginState === "success") {
          bilibiliLoginActive = false;

          state.bilibiliAuth = {

            ...(payload.login || {})
          };
          renderBilibiliAuth();
          showToast(
            "Bilibili 登录成功",
            "下载时会使用账号支持的画质。"
          );
          window.setTimeout(() => closeDialog($("#bilibiliLoginDialog")), 900);
          return;
        }
        if (loginState === "expired") {
          bilibiliLoginActive = false;

          return;
        }
        scheduleBilibiliLoginPoll();
      } catch (error) {
        bilibiliLoginActive = false;

        setBilibiliLoginPollStatus("扫码失败，请刷新二维码。", "error");
        showToast("扫码登录已停止", error.message, "warning");
      } finally {
        bilibiliLoginPollInFlight = false;
      }
    }, delay);
  }

  async function startBilibiliQrLogin() {
    if (isGuestRoom()) return;
    const loginButton = $("#bilibiliLoginButton");
    const refreshButton = $("#bilibiliLoginRefreshButton");
    if (loginButton) loginButton.toggleAttribute("aria-busy", true);
    if (refreshButton) refreshButton.toggleAttribute("aria-busy", true);
    try {
      await stopBilibiliLoginPolling({ cancel: true });
      const payload = await requestApi("/api/bilibili/login/start", {
        method: "POST",
        body: "{}"
      });
      bilibiliLoginActive = true;

      setBilibiliLoginQrImage();
      setBilibiliLoginPollStatus(
        String(payload?.message || "请使用 Bilibili App 扫描二维码。"),
        "waiting_scan"
      );
      openDialog($("#bilibiliLoginDialog"));
      scheduleBilibiliLoginPoll(550);
    } catch (error) {
      setBilibiliLoginPollStatus("无法生成登录二维码", "error");
      showToast("无法生成 Bilibili 登录二维码", error.message, "warning");
    } finally {
      if (loginButton) loginButton.toggleAttribute("aria-busy", false);
      if (refreshButton) refreshButton.toggleAttribute("aria-busy", false);
    }
  }

  async function deleteLibrarySong(songId) {
    const song = getSong(songId);
    if (!song) return;
    if (!state.apiAvailable) {
      showToast("无法删除歌曲", "曲库服务暂未连接，请恢复连接后重试。", "warning");
      return;
    }
    if (songId === state.currentSongId) return showToast("正在唱的歌曲不能删除，请先切歌。");
    if (state.tasks.some(task => task.songId === songId && activeTask(task))) return showToast("歌曲还在准备，请先取消任务。");
    const confirmed = await confirmAction(
      `确定删除《${song.title}》吗？\n这会清理本地视频、音轨、歌词和相关处理记录，且不能恢复。`
    );
    if (!confirmed) return;

    const buttons = $$("[data-delete-song]").filter(
      (button) => button.dataset.deleteSong === songId
    );
    buttons.forEach((button) => {
      button.toggleAttribute("aria-busy", true);
      button.textContent = "删除中";
    });
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(songId)}`,
        { method: "DELETE" }
      );
      indexSongs(state.songs.filter(item => item.id !== songId));
      state.queue = state.queue.filter((item) => item.songId !== songId);
      state.tasks = state.tasks.filter((item) => item.songId !== songId);
      if (state.selectedSong?.id === songId) {
        state.selectedSong = null;
        closeDialog($("#songDialog"));
      }
      renderAll();
      updatePlayerUi();
      const removedQueue = Number(payload.removedQueue || 0);
      showToast(
        "歌曲已从曲库删除",
        removedQueue
          ? `已同时移除 ${removedQueue} 条待唱记录。`
          : "本地视频、音轨和歌词记录已清理。"
      );
      refreshBootstrap().catch(() => {});
    } catch (error) {
      buttons.forEach((button) => {
        button.toggleAttribute("aria-busy", false);
        button.textContent = "删除";
      });
      showToast("删除歌曲失败", error.message, "warning");
    }
  }

  async function manageImportJob(jobId, action) {
    if (!state.apiAvailable) {
      showToast("无法管理任务", "曲库服务暂未连接，请恢复连接后重试。", "warning");
      return;
    }
    const button = document.querySelector(
      `[data-job-action="${action}"][data-job-id="${CSS.escape(jobId)}"]`
    );
    if (button) {
      button.toggleAttribute("aria-busy", true);
      button.textContent = action === "retry" ? "重试中" : "取消中";
    }
    try {
      await requestApi(
        `/api/jobs/${encodeURIComponent(jobId)}/${action}`,
        { method: "POST", body: JSON.stringify({}) }
      );
      await refreshBootstrap();
      if (button?.isConnected) {
        button.toggleAttribute("aria-busy", false);
        button.textContent = action === "retry" ? "重试" : "取消";
      }
      showToast(action === "retry" ? "正在重试" : "正在取消");
    } catch (error) {
      if (button) {
        button.toggleAttribute("aria-busy", false);
        button.textContent = action === "retry" ? "重试" : "取消";
      }
      showToast("任务操作失败", error.message, "warning");
    }
  }

  function resetImportDialog() {
    state.importResource = null;
    const button = $("#inspectBvidButton");
    if (button) {
      button.toggleAttribute("aria-busy", false);
      button.textContent = "读取视频";
      delete button.dataset.importReady;
    }
    $("#importPreview").hidden = true;
    $("#importMetadata").hidden = true;
    $("#importOptions").hidden = true;
  }

  function openImportDialog() {
    resetImportDialog();
    $("#bvidInput").value = $("#importTitleInput").value = $("#importArtistInput").value = "";
    $("#importWithVideo").checked = true;
    $("#importPrepareStems").checked = true;
    $("#importEmbeddedLyrics").checked = false;
    openDialog($("#importDialog"));
    place($("#bvidInput"));
  }

  async function inspectBvid() {
    const input = ($("#bvidInput").value || "").trim();
    if (!input) {
      showToast("请输入 BV 号", "也可以粘贴完整的 Bilibili 视频地址", "warning");
      return;
    }
    const button = $("#inspectBvidButton");
    if (button.hasAttribute("aria-busy")) return;
    const preview = $("#importPreview");
    state.importResource = null;
    delete button.dataset.importReady;
    button.toggleAttribute("aria-busy", true);
    button.textContent = "正在读取…";
    preview.hidden = false;
    $("#importMetadata").hidden = true;
    $("#importOptions").hidden = true;
    preview.innerHTML = "<span>正在读取视频…</span>";
    try {
      const payload = await requestApi("/api/bilibili/inspect", {
        method: "POST",
        body: JSON.stringify({ source: input, page: 1 })
      });
      if (input !== $("#bvidInput").value.trim() || activeDialog() !== $("#importDialog")) return;
      state.importResource = payload;
      $("#importTitleInput").value = payload.title || payload.bvid;
      preview.textContent = `${payload.title} · ${payload.owner} · ${formatTime(payload.duration)}`;
      $("#importMetadata").hidden = false;
      $("#importOptions").hidden = false;
      button.textContent = "确认并开始处理";
      button.dataset.importReady = "true";
      place($("#importTitleInput"));
    } catch (error) {
      preview.textContent = "请检查视频链接和网络后重试。";
      button.textContent = "重新读取";
      showToast("视频读取失败", error.message, "warning");
    } finally {
      button.toggleAttribute("aria-busy", false);
    }
  }

  async function startImport() {
    const resource = state.importResource;
    if (!resource) {
      inspectBvid();
      return;
    }
    const button = $("#inspectBvidButton");
    if (button.hasAttribute("aria-busy")) return;
    button.toggleAttribute("aria-busy", true);
    button.textContent = "正在创建任务…";
    try {
      const payload = await requestApi("/api/imports", {
        method: "POST",
        body: JSON.stringify({
          source: resource.bvid,
          page: Number(resource.page || 1),
          title: ($("#importTitleInput").value || resource.title).trim(),
          artist: ($("#importArtistInput").value || "").trim(),
          withVideo: $("#importWithVideo").checked,
          prepareStems: $("#importPrepareStems").checked,
          hasEmbeddedLyrics: $("#importEmbeddedLyrics").checked,
          maxVideoHeight: activeMaxVideoHeight()
        })
      });
      state.remoteSongs = state.remoteSongs.filter(
        (song) => song.bvid !== resource.bvid
      );
      closeDialog($("#importDialog"));
      navigate("library");
      await refreshBootstrap();
      if (payload.song?.ready) {
        showToast("歌曲已经在本地曲库", `${payload.song.title} 可直接演唱`);
      } else {
        showToast("正在准备", "可在曲库查看进度");
      }
    } catch (error) {
      showToast("无法创建导入任务", error.message, "warning");
      button.toggleAttribute("aria-busy", false);
      button.textContent = "确认并开始处理";
    }
  }

  function renderLyricCandidates() {
    const container = $("#lyricsCandidates");
    if (!state.lyricCandidates.length) {
      container.textContent = "换个歌名试试，或粘贴带时间的歌词。";
      return;
    }
    container.innerHTML = state.lyricCandidates.map((candidate, index) => {
      const syncLabel = lyricTimingLabel(candidate);
      const preview = (candidate.lines || [])
        .slice(0, 2)
        .map((line) => line.text)
        .join(" / ");
      return `
        <article>
          <strong>${encode(candidate.title)} · ${encode(candidate.artist || "未知歌手")}</strong>
          <small>${encode(preview || candidate.album || "")}</small>
          <small>${encode([candidate.provider, syncLabel, candidate.recommended && "推荐", candidate.hasTranslation && "含翻译"].filter(Boolean).join(" · "))}</small>
          <button type="button" data-select-lyric="${index}">使用此歌词</button>
        </article>`;
    }).join("");
  }

  async function searchLyricsForSong() {
    const song = state.lyricSong || currentSong();
    const query = ($("#lyricsSearchInput").value || "").trim();
    if (!song || !query) {
      showToast("请输入歌词关键词", "请试试歌名和歌手。", "warning");
      return;
    }
    if ($("#lyricsSearchButton").hasAttribute("aria-busy")) return;
    const token = ++state.lyricSearchToken;
    const button = $("#lyricsSearchButton");
    button.toggleAttribute("aria-busy", true);
    button.textContent = "搜索中…";
    setText("#lyricsSearchStatus", "正在查找歌词…");
    $("#lyricsCandidates").textContent = "";
    try {
      const params = queryParams({
        q: query,
        title: song.title || "",
        artist: song.artist || "",
        duration: String(song.durationSeconds || 0)
      });
      const payload = await requestApi(`/api/lyrics/search?${params}`);
      if (token !== state.lyricSearchToken) return;
      state.lyricCandidates = payload.candidates || [];
      setText("#lyricsSearchStatus", "找到 " + state.lyricCandidates.length + " 份歌词");
      renderLyricCandidates();
    } catch (error) {
      if (token !== state.lyricSearchToken) return;
      state.lyricCandidates = [];
      setText("#lyricsSearchStatus", "歌词搜索失败，请重试。");
      renderLyricCandidates();
    } finally {
      if (token === state.lyricSearchToken) {
        button.toggleAttribute("aria-busy", false);
        button.textContent = "搜索";
      }
    }
  }

  async function selectLyricCandidate(index) {
    const song = state.lyricSong || currentSong();
    const candidate = state.lyricCandidates[index];
    if (!song || !candidate) return;
    const button = $(`[data-select-lyric="${index}"]`);
    if (button) {
      button.toggleAttribute("aria-busy", true);
      button.textContent = "保存中…";
    }
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(song.id)}/lyrics`,
        {
          method: "POST",
          body: JSON.stringify({ candidate })
        }
      );
      if (state.currentSongId === song.id) {
        state.lyrics = payload.lyrics;
        state.lyricsSongId = song.id;
        state.lyricsVisible = true;
        updateLyricsUi();
      }
      closeDialog($("#lyricsDialog"));
      showToast(
        "歌词已保存",
        `${candidate.provider} · ${lyricTimingLabel(payload.lyrics || candidate)}`
      );
    } catch (error) {
      showToast("歌词保存失败", error.message, "warning");
      if (button) {
        button.toggleAttribute("aria-busy", false);
        button.textContent = "使用此歌词";
      }
    }
  }

  async function saveManualLyrics() {
    const song = state.lyricSong || currentSong();
    const input = $("#lyricsManualInput");
    const button = $("#lyricsManualSaveButton");
    const status = $("#lyricsManualStatus");
    const lyric = (input?.value || "").trim();
    if (!song || !lyric) {
      showToast("请先粘贴歌词", "请使用带时间的歌词。", "warning");
      return;
    }
    if (button) {
      button.toggleAttribute("aria-busy", true);
      button.textContent = "解析并保存…";
    }
    if (status) status.textContent = "正在校验行级时间轴…";
    const candidate = {
      id: `manual:${song.id}:${Date.now()}`,
      provider: "手动导入",
      title: song.title || "手动歌词",
      artist: song.artist || "",
      album: "",
      duration: Number(song.durationSeconds || 0),
      lyric,
      translatedLyric: "",
      matchScore: 1
    };
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(song.id)}/lyrics`,
        {
          method: "POST",
          body: JSON.stringify({ candidate })
        }
      );
      if (state.currentSongId === song.id) {
        state.lyrics = payload.lyrics;
        state.lyricsSongId = song.id;
        state.lyricsVisible = true;
        updateLyricsUi();
      }
      closeDialog($("#lyricsDialog"));
      showToast(
        "歌词已保存",
        `手动导入 · ${lyricTimingLabel(payload.lyrics)}`
      );
    } catch (error) {
      if (status) status.textContent = error.message;
      showToast("歌词解析失败", error.message, "warning");
    } finally {
      if (button) {
        button.toggleAttribute("aria-busy", false);
        button.textContent = "保存并使用";
      }
    }
  }

  async function saveProviderWordLyrics() {
    const song = state.lyricSong || currentSong();
    const input = $("#lyricsProviderJsonInput");
    const button = $("#lyricsProviderJsonSaveButton");
    const status = $("#lyricsProviderJsonStatus");
    const raw = (input?.value || "").trim();
    if (!song || !raw) {
      showToast("请先粘贴逐字歌词", "需要包含每个字的时间", "warning");
      return;
    }
    let wordLyrics;
    try {
      wordLyrics = JSON.parse(raw);
    } catch {
      showToast("格式无效", "请粘贴完整的逐字歌词数据", "warning");
      return;
    }
    if (button) {
      button.toggleAttribute("aria-busy", true);
      button.textContent = "正在解析…";
    }
    if (status) status.textContent = "正在转换供应商逐字时间轴…";
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(song.id)}/lyrics/provider-word`,
        {
          method: "POST",
          body: JSON.stringify({
            provider: "ZEGO Online KTV",
            wordLyrics,
            title: song.title || "",
            artist: song.artist || "",
            duration: Number(song.durationSeconds || 0)
          })
        }
      );
      if (state.currentSongId === song.id) {
        state.lyrics = payload.lyrics;
        state.lyricsSongId = song.id;
        state.lyricsVisible = true;
        updateLyricsUi();
      }
      closeDialog($("#lyricsDialog"));
      showToast("逐字歌词已保存", "将按字显示进度");
    } catch (error) {
      if (status) status.textContent = error.message;
      showToast("逐字歌词解析失败", error.message, "warning");
    } finally {
      if (button) {
        button.toggleAttribute("aria-busy", false);
        button.textContent = "解析并使用";
      }
    }
  }

  function openLyricsDialog(song = currentSong()) {
    if (!song) return;

    state.lyricSong = song;
    state.lyricCandidates = [];
    $("#lyricsDialogTitle").textContent = `为《${song.title}》查找歌词`;
    $("#lyricsSearchInput").value = `${song.title} ${song.artist || ""}`.trim();
    $("#lyricsManualInput").value = "";
    $("#lyricsManualStatus").textContent = "请使用已获授权的歌词。";
    $("#lyricsProviderJsonInput").value = "";
    $("#lyricsProviderJsonStatus").textContent = "";
    setText("#lyricsSearchStatus", "");
    $("#lyricsCandidates").textContent = "";
    openDialog($("#lyricsDialog"));
    searchLyricsForSong();
  }

  function toggleLyricsVisibility() {
    if (!state.lyrics) {
      openLyricsDialog(currentSong());
      return;
    }
    state.lyricsVisible = !state.lyricsVisible;
    updateLyricsUi();
    showToast(
      state.lyricsVisible ? "外部歌词已显示" : "外部歌词已隐藏",
      state.lyricsVisible
        ? `${state.lyrics.provider} · ${lyricTimingLabel(state.lyrics)}`
        : "继续使用视频画面中的歌词"
    );
  }

  function formatTime(totalSeconds) {
    const safe = Math.max(0, Math.floor(totalSeconds));
    const minutes = Math.floor(safe / 60);
    const seconds = safe % 60;
    return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function lyricTimingLabel(lyrics) {
    if (lyrics?.wordTiming === "source" || lyrics?.syncType === "word") {
      return "逐字同步";
    }
    return lyrics?.syncType === "plain" ? "纯文本" : "逐行同步";
  }

  let hintTimer, cardTimer;
  const controlsHidden = () => $("#karaokePlayer").classList.contains("is-controls-hidden");
  function clearPlayerControlsAutoHide() {
    clearTimeout(playerControlsHideTimer);
    clearTimeout(hintTimer);
  }
  function setPlayerControlsHidden(hidden) {
    const player = $("#karaokePlayer");
    player.classList.toggle("is-controls-hidden", hidden);
    player.classList.toggle("show-hint", hidden);
    $$(".karaoke-topbar,.karaoke-controls", player).forEach(el => {
      el.inert = hidden;
      el.setAttribute("aria-hidden", String(hidden));
    });
  }
  function hidePlayerControls() {
    clearPlayerControlsAutoHide();
    if (!state.playerOpen || activeDialog()) return;
    setPlayerControlsHidden(true);
    $("#karaokePlayer").focus();
    hintTimer = setTimeout(() => $("#karaokePlayer").classList.remove("show-hint"), 10000);
  }
  function revealPlayerControls(focus = false) {
    if (!state.playerOpen || activeDialog()) return;
    clearPlayerControlsAutoHide();
    if (controlsHidden() || focus) {
      setPlayerControlsHidden(false);
      place($("#playerPlayButton"));
    }
    playerControlsHideTimer = setTimeout(hidePlayerControls, PLAYER_CONTROLS_IDLE_MS);
  }
  function updateCurrentSongUi() {
    const current = currentSong(), next = nextPlayableQueueEntry();
    const song = current || next?.song;
    setText("#nowTitle", song?.title || (state.queue.length ? "歌曲正在准备" : "还没点歌，去点一首"));
    setText("#nowArtist", song ? `${artist(song)}${current ? "" : " · 待唱"}` : "");
    setText("#playerSongLabel", current?.title || "");
    setText("#playerSingerLabel", current ? `${artist(current)} · 演唱人 ${state.currentSinger}` : "");
    setText(".player-next-meta strong", next ? `${next.song.title} · ${next.item.singer}` : "暂无待唱歌曲");
    setText("#playerDuration", formatTime(state.duration));
  }
  const measure = document.createElement("canvas").getContext("2d");
  function fitLyrics() {
    if (!state.playerOpen || !state.lyricsVisible) return;
    const stage = lyricView.stage;
    const style = getComputedStyle(stage), width = stage.clientWidth;
    const size = parseFloat(style.fontSize);
    measure.font = "700 " + size + "px " + style.fontFamily;
    for (const slot of lyricView.slots) {
      const text = slot.line?.text || "";
      const natural = measure.measureText(text).width || 1;
      const px = Math.max(15, Math.min(size, size * (width - 6) / natural));
      slot.element.style.fontSize = px + "px";
      // An exceptionally long unsplit line can exceed the width even at the
      // minimum type size. Let it wrap while keeping normal lines staggered.
      slot.element.classList.toggle("wrap", natural * px / size > width);
    }
  }
  function createLyricView() {
    const slots = ["#lyricCurrent", "#lyricNext"].map(selector => {
      const element = $(selector);
      return {
        element, text: $("span", element), mask: $(".lyric-mask", element),
        fill: $(".lyric-fill", element), line: null, active: false, progress: null
      };
    });
    return {
      stage: $("#lyricsStage"), countdown: $("#lyricCountdown"), dots: 0,
      button: $("#playerLyricsButton"), slots, lines: [], source: null
    };
  }

  function drawLyricSlot(slot, line, active, progress) {
    if (slot.line !== line) {
      slot.line = line;
      const text = line?.text || "";
      slot.element.dataset.text = text;
      slot.text.textContent = text;
      slot.fill.dataset.text = text;
    }
    if (slot.active !== active) {
      slot.active = active;
      slot.element.classList.toggle("is-active", active);
    }
    const value = active ? progress ?? 1 : 0;
    if (slot.progress === value) return;
    slot.progress = value;
    // Equal and opposite translations move the clipping edge over stationary glyphs.
    const shift = (1 - value) * 100;
    slot.mask.style.transform = `translate3d(${-shift}%,0,0)`;
    slot.fill.style.transform = `translate3d(${shift}%,0,0)`;
  }

  function drawLyrics() {
    lyricRequest = null;
    const view = lyricView;
    const time = engine.getPositionMs() / 1000 + state.lyricOffsetSeconds;
    const frame = window.KtvPlayback.lyricFrame(view.lines, time);
    const changed = view.slots[0].line !== frame.left || view.slots[1].line !== frame.right;
    drawLyricSlot(view.slots[0], frame.left, frame.active === 0, frame.progress);
    drawLyricSlot(view.slots[1], frame.right, frame.active === 1, frame.progress);
    if (changed) fitLyrics();
    const mode = frame.active < 0 ? "waiting" : frame.progress === null ? "line" : "word";
    if (view.mode !== mode) {
      view.mode = mode;
      view.stage.dataset.syncMode = mode;
    }
    if (view.dots !== frame.dots) {
      view.dots = frame.dots;
      view.countdown.dataset.dots = String(frame.dots);
    }
    syncLyricAnimation();
  }

  function syncLyricAnimation() {
    const running = state.playerOpen && state.playing && engine.isPlaying() &&
      state.lyricsVisible && lyricView.lines.length;
    if (running && lyricRequest === null) lyricRequest = requestAnimationFrame(drawLyrics);
    if (!running && lyricRequest !== null) {
      cancelAnimationFrame(lyricRequest);
      lyricRequest = null;
    }
  }

  function updateLyricsUi() {
    const view = lyricView;
    if (view.source !== state.lyrics) {
      view.source = state.lyrics;
      view.lines = state.lyrics?.lines?.length ? window.KtvPlayback.prepareLyrics(state.lyrics) : [];
    }
    view.button.setAttribute("aria-pressed", String(state.lyricsVisible));

    view.stage.classList.toggle("is-hidden", !state.lyricsVisible || !view.lines.length);
    $("#lyricsUnavailable").hidden = Boolean(view.lines.length || currentSong()?.hasEmbeddedLyrics);
    setText("#lyricsUnavailable", state.lyricsLoading ? "正在读取歌词…" : "暂无歌词，在「歌词微调」中选择歌词。");
    view.button.hidden = !state.lyrics;
    setText("#playerLyricsButton", state.lyricsVisible ? "隐藏歌词" : "显示歌词");
    if (state.playerOpen && state.lyricsVisible && view.lines.length) {
      if (lyricRequest !== null) cancelAnimationFrame(lyricRequest);
      drawLyrics();
      fitLyrics();
    } else syncLyricAnimation();
  }
  function updateProgressUi() {
    const fraction = Math.min(1, Math.max(0, state.elapsed / (state.duration || 1)));
    const transform = "scaleX(" + fraction + ")";
    $("#queueProgress").style.transform = transform;
    $("#playerProgress").style.transform = transform;
    setText("#playerElapsed", formatTime(state.elapsed));
  }
  function updatePlayerUi() {
    updateProgressUi();
    for (const id of ["queuePlayButton","playerPlayButton"]) {
      label(id, state.playing ? "暂停" : "播放", state.playing ? "pause" : "play");
    }
    for (const id of ["originalModeButton","playerOriginalButton"]) {
      const button = document.getElementById(id);
      const mode = state.originalMode ? "原唱" : "伴奏";
      if (button.dataset.mode === mode) continue;
      button.dataset.mode = mode;
      button.setAttribute("aria-label", "原唱/伴奏，当前" + mode);
      button.innerHTML = icon("mic") + "<span>" +
        (state.originalMode ? "<b>原唱</b>/伴奏" : "原唱/<b>伴奏</b>") + "</span>";
    }
    updateCurrentSongUi();
    updateLyricsUi();
  }
  function handleEngineEvent(event) {
    switch (event.type) {
      case "ready":
        if (event.durationMs > 0) state.duration = event.durationMs / 1000;
        $("#karaokePlayer").classList.toggle("has-video", Boolean(event.hasVideo));
        break;
      case "position":
        state.elapsed = event.positionMs / 1000;
        if (engine.native && state.playing !== event.playing) {
          state.playing = event.playing;
          break;
        }
        updateProgressUi();
        syncLyricAnimation();
        return;
      case "ended":
        handleActiveMediaEnded(event.loadId);
        return;
      case "error":
        if (event.fatal) {
          state.playing = false;
          state.loadedMediaSignature = "";
        } else if (engine.native || event.code === "video") {
          $("#karaokePlayer").classList.remove("has-video");
        } else {
          state.originalMode = engine.song.mode === "original";
        }
        setText("#diagnostic", event.message || "");
        showToast(event.fatal ? "播放失败，请按播放重试。" : "部分音轨或画面不可用。", "", "warning");
        break;
      case "focus":
        if (event.state === "lost") state.playing = false;
        break;
    }
    updatePlayerUi();
  }

  function loadPlayerMedia(song) {
    if (!songHasPlayableMedia(song)) {
      if (engine.song) engine.unload();
      state.loadedMediaSignature = "";
      state.playing = false;
      return;
    }
    const signature = `${song.id}:${JSON.stringify(song.media)}`;
    if (state.loadedMediaSignature === signature) return;
    state.loadedMediaSignature = signature;
    state.duration = Number(song.durationSeconds || state.duration || 1);
    state.elapsed = Math.max(0, Math.min(state.elapsed, state.duration));
    if (!song.media.accompaniment) state.originalMode = true;
    if (!song.media.original) state.originalMode = false;
    const video = engine.getCapabilities().video ? song.media.video || null : null;
    $("#karaokePlayer").classList.toggle("has-video", Boolean(video));
    engine.load({
      songId: song.id,
      original: song.media.original || null,
      accompaniment: song.media.accompaniment || null,
      video,
      positionMs: state.elapsed * 1000,
      autoplay: state.playing,
      mode: state.originalMode ? "original" : "accompaniment",
      volume: state.volume, pitch: state.pitch, tempo: state.tempo, gainDb: song.gainDb || 0
    });
    syncLyricAnimation();
  }

  function playPlayerMedia() {
    if (!state.loadedMediaSignature) {
      loadPlayerMedia(currentSong());
      if (state.lyricsSongId !== state.currentSongId) loadStoredLyrics(currentSong());
    } else {
      if (engine.ended) state.elapsed = 0;
      engine.play();
    }
  }

  function pausePlayerMedia() {
    state.elapsed = engine.getPositionMs() / 1000;
    engine.pause();
    syncLyricAnimation();
  }

  // Songs downloaded before automatic matching get their lyrics on first play.
  async function matchLyrics(song) {
    if (song.hasEmbeddedLyrics || isGuestRoom()) return null;
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(song.id)}/lyrics/auto`, { method:"POST", body:"{}" }
      );
      return payload.lyrics || null;
    } catch {
      return null; // Offline is normal. The player still offers manual choice.
    }
  }
  async function loadStoredLyrics(song) {
    state.lyricsLoading = Boolean(song && state.apiAvailable);
    state.lyricsSongId = song?.id || "";
    state.lyrics = null;
    state.lyricOffsetSeconds = lyricOffsetForSong(song?.id);
    updateLyricOffsetUi();
    state.lyricsVisible = false;
    updateLyricsUi();
    if (!song || !state.apiAvailable) return;
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(song.id)}/lyrics`
      );
      if (state.lyricsSongId !== song.id) return;
      state.lyrics = payload.lyrics || await matchLyrics(song);
      if (state.lyricsSongId !== song.id) return;
      state.lyricsVisible = Boolean(state.lyrics) && !song.hasEmbeddedLyrics;
    } catch {
      if (state.lyricsSongId === song.id) showToast("歌词读取失败，可在歌词微调中重新选择。");
    } finally {
      if (state.lyricsSongId === song.id) {
        state.lyricsLoading = false;
        updateLyricsUi();
      }
    }
  }

  // Serialize revisions for rapid remote commands. Do not seek a running
  // master to its own echoed command position.
  let playerWrites = Promise.resolve(), pendingControls = 0;
  function sendPlayerControl(action, extra = {}) {
    if (!state.apiAvailable || isGuestRoom()) return;
    const claimed = (action === "play" || action === "next") && extra.queueItemId;
    if (claimed) startingEntries.add(claimed);
    pendingControls++;
    playerWrites = playerWrites.then(async () => {
      try {
        const payload = await requestApi(roomApiPath("/player/commands"), {
          method:"POST", body:JSON.stringify({ action, ...extra, ...roomCommandFields() })
        });
        const player = payload.player || payload.snapshot?.player;
        if (player?.songId && player.songId === state.currentSongId && !state.currentQueueItemId) {
          state.currentQueueItemId = player.queueItemId;
        }
        applyRoomCommand(payload, { syncPlayer:false });
        renderAll();
      } catch (error) {
        lastSnapshot = "";
        reportRoomError(error);
      } finally {
        pendingControls--;
        if (claimed) {
          startingEntries.delete(claimed);
          renderQueue();
        }
      }
    });
    return playerWrites;
  }
  function resetCurrent() {
    if (engine.song) engine.unload();
    clearTimeout(cardTimer);
    $("#nextCard").hidden = true;
    state.loadedMediaSignature = state.currentSongId = state.currentQueueItemId = state.lyricsSongId = "";
    state.lyrics = null;
    state.lyricsVisible = state.playing = false;
    state.elapsed = state.duration = 0;
    if (state.playerOpen) {
      while (activeDialog()) closeDialog(activeDialog());
      closePlayer();
    }
  }
  function startSong(song, entry, automatic = false, singer = "本桌") {
    if (!songHasPlayableMedia(song) || isGuestRoom()) return false;
    if (!state.apiAvailable) {
      showToast("房间已离线，请先重试。");
      return false;
    }
    const switching = Boolean(currentSong());
    const fromQueueItemId = state.currentQueueItemId;
    state.loadedMediaSignature = "";
    state.currentSongId = song.id;
    state.currentQueueItemId = entry?.id || "";
    state.currentSinger = entry?.singer || singer;
    state.elapsed = 0;
    state.duration = Number(song.durationSeconds || 0);
    state.playing = true;
    loadPlayerMedia(song);
    loadStoredLyrics(song);
    renderQueue();
    updatePlayerUi();
    sendPlayerControl(switching ? "next" : "play", {
      songId:song.id, queueItemId:state.currentQueueItemId, singer:state.currentSinger,
      positionSeconds:0, newStart:!entry, ended:automatic, fromQueueItemId
    });
    if (switching) {
      clearTimeout(cardTimer);
      setText("#nextCard strong", song.title);
      setText("#nextCard span", `${artist(song)} · ${state.currentSinger}`);
      $("#nextCard").hidden = false;
      cardTimer = setTimeout(() => { $("#nextCard").hidden = true; }, 1800);
    }
    return true;
  }
  function playNextSong(automatic = false) {
    const next = nextPlayableQueueEntry();
    if (next) return startSong(next.song, next.item, automatic);
    if (!automatic) showToast(state.queue.length ? "歌曲还在准备，请到曲库查看。" : "还没有下一首，去点歌吧。");
    return false;
  }
  function togglePlayback() {
    if (isGuestRoom()) return;
    const song = currentSong();
    if (!song) {
      if (!playNextSong() && !state.queue.length) navigate("home", { search:true });
      return;
    }
    state.playing = !state.playing;
    if (state.playing) playPlayerMedia();
    else pausePlayerMedia();
    sendPlayerControl(state.playing ? "play" : "pause", {
      songId:song.id, queueItemId:state.currentQueueItemId, positionSeconds:state.elapsed
    });
    updatePlayerUi();
  }
  function stopPlayback(finished = false) {
    if (!currentSong()) return;
    sendPlayerControl(finished ? "finish" : "stop", { songId:state.currentSongId, queueItemId:state.currentQueueItemId });
    resetCurrent();
    renderAll();
    showToast(finished ? "已唱完，去点下一首吧。" : "已停止播放");
  }
  function handleActiveMediaEnded(loadId) {
    syncLyricAnimation();
    setTimeout(() => {
      if (engine.loadId === loadId && engine.ended && !playNextSong(true)) stopPlayback(true);
    }, 0);
  }
  function seekBy(seconds) {
    if (!currentSong()) return showToast("还没点歌，去点一首。");
    state.elapsed = Math.max(0, Math.min(state.duration || Infinity, engine.getPositionMs()/1000 + seconds));
    engine.seekTo(state.elapsed * 1000);
    updateProgressUi();
    updateLyricsUi();
    sendPlayerControl("seek", { positionSeconds:state.elapsed });
    showToast(formatTime(state.elapsed));
  }
  function replayCurrentSong() {
    if (!currentSong()) return showToast("还没点歌，去点一首。");
    state.elapsed = 0;
    engine.seekTo(0);
    sendPlayerControl("replay");
    if (!state.playing) togglePlayback();
    updatePlayerUi();
  }
  function toggleOriginalMode() {
    if (isGuestRoom()) return;
    const song = currentSong();
    if (!song) return showToast("请先播放一首歌曲。");
    const targetOriginal = !state.originalMode;
    const targetSource = targetOriginal
      ? song.media?.original
      : song.media?.accompaniment;
    if (!targetSource) {
      showToast(
        targetOriginal ? "原唱轨尚未就绪" : "伴奏轨尚未就绪",
        song.status === "downloaded" ? "这首歌只下载了原唱，请重新导入并选择生成伴奏。" : "请在曲库检查歌曲状态。",
        "warning"
      );
      return;
    }
    if (engine.song && engine.setMode(targetOriginal ? "original" : "accompaniment") === false) {
      showToast("该音轨无法播放", "请在曲库确认缓存文件是否完整。", "warning");
      return;
    }
    state.originalMode = targetOriginal;
    updatePlayerUi();
    const mode = state.originalMode ? "原唱模式" : "伴奏模式";
    showToast(`已切换到${mode}`, song.title);
    sendPlayerControl("mode", { mode: state.originalMode ? "original" : "accompaniment" });
  }

  function openPlayer() {
    if (isGuestRoom() || state.playerOpen) return;
    if (!currentSong() && !playNextSong()) {
      if (!state.queue.length) navigate("home", { search:true });
      return;
    }
    $("#toastRegion").hidden = true;
    playerReturnFocus = remember();
    state.playerOpen = true;
    $("#karaokePlayer").hidden = false;
    root.classList.add("singing");
    root.classList.toggle("is-native-video", Boolean(engine.native));
    engine.setVideoVisible(true);
    if (!state.playing) togglePlayback();
    updatePlayerUi();
    revealPlayerControls(true);
  }
  function closePlayer() {
    state.playerOpen = false;
    clearPlayerControlsAutoHide();
    syncLyricAnimation();
    engine.setVideoVisible(false);
    root.classList.remove("singing","is-native-video");
    $("#karaokePlayer").hidden = true;
    restore(playerReturnFocus);
  }
  function openAdjustment(name) {
    if (name === "lyrics" && !currentSong()) return;
    setText("#adjustTitle", { pitch:"升降调", tempo:"速度", lyrics:"歌词微调", volume:"音量" }[name]);
    $$("[data-adjust]").forEach(el => { el.hidden = el.dataset.adjust !== name; });
    openDialog($("#adjustDialog"));
    const group = $("[data-adjust]:not([hidden])");
    place(focusables(group)[0]);
  }
  function bindSoundControls() {
    const { pitch, tempo } = engine.getCapabilities();
    const update = () => {
      const value = `${state.pitch > 0 ? "+" : ""}${state.pitch}`;
      setText("#pitchLabel", value + " 半音");
      label("pitchButton", "升降调 " + value);
      label("playerPitchButton", "升降调 " + value);
      const percent = Math.round(state.tempo * 100) + "%";
      setText("#tempoLabel", percent);
      label("playerTempoButton", "速度 " + percent);
      label("playerVolumeButton", "音量 " + Math.round(state.volume*100) + "%");
    };
    setText("#pitchReason", pitch ? "可升降 6 个半音。" : engine.native ? "当前设备不支持升降调。" : "此浏览器不支持独立升降调。");
    setText("#tempoReason", tempo ? "左右键调整速度。" : "当前设备不支持变速。");
    for (const id of ["playerPitchDown","playerPitchUp"]) {
      const button = document.getElementById(id);
      button.disabled = !pitch;
      button.onclick = () => {
        const step = id === "playerPitchUp" ? 1 : -1;
        if (state.pitch === step * 6) return showToast(step > 0 ? "已是最高调。" : "已是最低调。");
        state.pitch += step;
        engine.setPitch(state.pitch);
        update();
      };
    }
    $("#playerTempo").disabled = !tempo;
    $("#playerTempo").oninput = event => {
      state.tempo = Number(event.target.value) / 100;
      engine.setTempo(state.tempo);
      update();
    };
    const volumes = $$(".player-volume input,#musicVolumeRange");
    volumes.forEach(input => input.oninput = () => {
      state.volume = Number(input.value) / 100;
      engine.setVolume(state.volume);
      volumes.forEach(control => {
        control.value = input.value;
        $("output", control.parentElement).textContent = input.value + "%";
      });
      update();
    });
    update();
  }

  function bindDialogs() {
    $$("[data-close-dialog]").forEach((button) => {
      button.addEventListener("click", () => closeDialog(button.closest("dialog")));
    });

    $$("dialog").forEach((dialog) => {
      dialog.addEventListener("click", (event) => {
        const box = dialog.getBoundingClientRect();
        const outside = event.clientX < box.left || event.clientX > box.right
          || event.clientY < box.top || event.clientY > box.bottom;
        if (outside && event.target === dialog && event.detail) closeDialog(dialog);
      });
      dialog.addEventListener("close", () => onDialogClosed(dialog));
      dialog.addEventListener("cancel", event => { event.preventDefault(); closeDialog(dialog); });
    });

    ["#openJoinButton", "#showJoinCodeButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", () => {
        updateJoinDialog();
        openDialog($("#joinDialog"));
      });
    });

    $("#importBvidButton").onclick = () => openImportDialog();

    $("#inspectBvidButton")?.addEventListener("click", (event) => {
      if (event.currentTarget.dataset.importReady === "true") {
        startImport();
        return;
      }
      inspectBvid();
    });

    $("#bilibiliLoginButton")?.addEventListener("click", startBilibiliQrLogin);
    $("#bilibiliRefreshButton")?.addEventListener("click", () => {
      refreshBilibiliLoginStatus().catch(() => {});
    });
    $("#bilibiliLoginRefreshButton")?.addEventListener("click", startBilibiliQrLogin);

    $("#bvidInput")?.addEventListener("input", () => {
      if (!state.importResource) return;
      resetImportDialog();
    });
    $("#bvidInput")?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      if ($("#inspectBvidButton").dataset.importReady === "true") startImport();
      else inspectBvid();
    });

    $("#lyricsSearchButton")?.addEventListener("click", searchLyricsForSong);
    $("#lyricsSearchInput")?.addEventListener("keydown", (event) => {
      if (event.key === "Enter") searchLyricsForSong();
    });
    $("#lyricsCandidates")?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-select-lyric]");
      if (button) selectLyricCandidate(Number(button.dataset.selectLyric));
    });
    $("#lyricsManualSaveButton")?.addEventListener("click", saveManualLyrics);
    $("#lyricsProviderJsonSaveButton")?.addEventListener("click", saveProviderWordLyrics);
    $("#playerLyricsPicker")?.addEventListener("click", () => {
      openLyricsDialog(currentSong());
    });

    $("#copyJoinUrl")?.addEventListener("click", async () => {
      const joinUrl = currentJoinUrl();
      if (!joinUrl || isLoopbackUrl(joinUrl)) {
        showToast("暂无局域网地址", "请先让机顶盒连接 Wi-Fi 或网线", "warning");
        return;
      }
      try {
        await navigator.clipboard.writeText(joinUrl);
        showToast("地址已复制", "在同一 Wi‑Fi 的手机浏览器打开即可");
      } catch {
        setText(".join-hint","复制失败，请使用二维码。");
      }
    });
  }

  function bindPlayer() {
    const player = $("#karaokePlayer");
    const notePlayerInteraction = () => revealPlayerControls();
    ["pointermove", "click"].forEach((eventName) => {
      player?.addEventListener(eventName, notePlayerInteraction, { passive: true });
    });

    engine = window.KtvPlayback.createPlaybackEngine(window, handleEngineEvent);
    lyricView = createLyricView();
    bindSoundControls();
    window.addEventListener("pagehide", event => {
      if (!event.persisted && engine.song) engine.unload();
    });
    ["#openPlayerButton", "#mobilePlayerButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", openPlayer);
    });
    $("#closePlayerButton").onclick = closePlayer;
    $("#playerSearch").onclick = () => { closePlayer(); search(""); };
    $("#playerQueue").onclick = () => { closePlayer(); navigate("queue"); };
    ["#queuePlayButton", "#playerPlayButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", togglePlayback);
    });
    ["#originalModeButton", "#playerOriginalButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", toggleOriginalMode);
    });
    $("#playerLyricsButton")?.addEventListener("click", toggleLyricsVisibility);
    $("#lyricSpeedUpButton")?.addEventListener("click", () => adjustLyricOffset(1));
    $("#lyricSlowDownButton")?.addEventListener("click", () => adjustLyricOffset(-1));
    $("#lyricOffsetResetButton")?.addEventListener("click", () => {
      setLyricOffset(0, { announce: true });
    });
    ["#nextButton", "#playerNextButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", () => playNextSong());
    });
    ["#replayButton", "#playerReplayButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", replayCurrentSong);
    });

    $("#clearQueueButton").onclick = () => editQueue("");
    $("#pitchButton").onclick = $("#playerPitchButton").onclick = () => openAdjustment("pitch");
    $("#playerTempoButton").onclick = () => openAdjustment("tempo");
    $("#playerOffsetButton").onclick = () => openAdjustment("lyrics");
    $("#playerVolumeButton").onclick = () => openAdjustment("volume");
    $("#confirmAction").onclick = () => {
      dialogStack[dialogStack.length-1].confirm(true);
      closeDialog($("#confirmDialog"));
    };
    $("#openLyricsButton").onclick = () => openLyricsDialog(state.selectedSong);
    const singer = () => $("#singerNameInput").value.trim() || "本桌";
    $("#confirmAddSongButton").onclick = () => orderSong(state.selectedSong, singer());
    $("#startSongButton").onclick = () => {
      closeDialog($("#songDialog"));
      if (startSong(state.selectedSong, null, false, singer())) openPlayer();
    };
  }

  function syncSettings() {
    $$("#themes button").forEach(el => el.setAttribute("aria-pressed", String(el.dataset.palette === root.dataset.preference)));
    $$("[data-lite-choice]").forEach(el => el.setAttribute("aria-pressed", String(el.dataset.liteChoice === root.dataset.lite)));
    $$("[data-quality]").forEach(el => el.setAttribute("aria-pressed", String(Number(el.dataset.quality) === state.maxVideoHeight)));
    setText("#liteStatus", root.classList.contains("lite") ? "已开启，减少动效和阴影。" : "已关闭，使用标准显示。");
    setText("#about", engine.native ? "使用电视播放器" : "使用浏览器播放器，暂不支持独立升降调。");
  }
  function bindSettings() {
    $("#refreshStorageButton")?.addEventListener("click", () => {
      loadStorageVolumes().catch(() => {});
    });
    $("#storageVolumeList")?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-storage-action]");
      if (!button) return;
      changeStorageVolume(
        button.dataset.storageVolume,
        button.dataset.storageAction
      );
    });

    $("#themes").onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      if (!window.ktvAppearance("theme", button.dataset.palette)) showToast("主题仅在本次生效。");
      syncSettings();
    };
    $$("[data-lite-choice]").forEach(button => button.onclick = () => {
      if (!window.ktvAppearance("lite", button.dataset.liteChoice)) showToast("轻量模式仅在本次生效。");
      syncSettings();
    });
    $$("[data-quality]").forEach(button => button.onclick = () => {
      state.maxVideoHeight = Number(button.dataset.quality);
      try { localStorage.setItem(VIDEO_HEIGHT_STORAGE_KEY, button.dataset.quality); }
      catch { showToast("下载画质仅在本次生效。"); }
      syncSettings();
    });
    syncSettings();
  }
  function bindNavigation() {
    document.addEventListener("keydown", handleKey, true);
    // Busy buttons stay focusable until the async operation settles.
    document.addEventListener("click", event => {
      if (!event.target.closest("button[aria-busy]")) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    document.addEventListener("pointerdown", () => root.classList.remove("remote"), true);
    document.addEventListener("focusin", event => {
      if (region(event.target) === $("#main-content") || (!wide.matches && region(event.target) === $("#queuePanel"))) {
        viewMemory.set(state.activeView, remember());
      }
    });
    document.addEventListener("error", event => {
      const image = event.target;
      if (image.tagName !== "IMG") return;
      image.hidden = true;
      if (image.id === "homeQr" || image.matches(".join-qr-image")) {
        setText(".join-hint","二维码加载失败，请刷新。");
        setText("#joinSummary","二维码加载失败，点击重试。");
      }
    }, true);
    $("#searchForm").onsubmit = event => {
      event.preventDefault();
      search($("#pageSearchInput").value, true);
    };
    const input = $("#pageSearchInput");
    input.addEventListener("input", event => { if (!event.isComposing) search(input.value); });
    input.addEventListener("compositionend", () => search(input.value));
    $("#retryRoom").onclick = bootstrap;
    $("#librarySort").onclick = () => {
      const sorts = { recent:"最近添加", title:"按歌名", artist:"按歌手" };
      const names = Object.keys(sorts);
      state.librarySort = names[(names.indexOf(state.librarySort) + 1) % names.length];
      pages.library = 1;
      label("librarySort", sorts[state.librarySort]);
      renderLibrary();
    };
    $("#appShell").addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      const d = button.dataset;
      const song = id => getSong(id) || state.remoteSongs.find(item => item.id === id);
      if (d.viewTarget) navigate(d.viewTarget);
      else if (d.search !== undefined) search(d.search,true);
      else if (d.song) openSongDialog(song(d.song));
      else if (d.order) orderSong(song(d.order));
      else if (d.deleteSong) deleteLibrarySong(d.deleteSong);
      else if (d.sing) {
        const entry = state.queue.find(row => row.id === d.sing);
        if (entry && startSong(getSong(entry.songId), entry)) openPlayer();
      }
      else if (d.remove) editQueue(d.remove);
      else if (d.priority) editQueue(d.priority, true);
      else if (d.jobAction) manageImportJob(d.jobId,d.jobAction);
      else if (d.page) {
        const container = button.parentElement.parentElement;
        pages[d.page] += Number(d.step);
        if (d.page === "queue") renderQueue();
        else renderView();
        place(focusables(container)[0]);
      }
    });
    function resize() {
      const saved = remember();
      if (wide.matches && state.activeView === "queue") state.activeView = "home";
      displayView();
      renderView();
      restore(saved);
    }
    wide.addListener(resize);
    phone.addListener(resize);
    window.addEventListener("resize", fitLyrics);
  }
  function init() {
    if (isGuestRoom()) document.body.classList.add("is-room-guest");
    $$("[data-icon]").forEach(el => el.insertAdjacentHTML("afterbegin",icon(el.dataset.icon)));
    bindNavigation();
    bindDialogs();
    bindPlayer();
    bindSettings();
    displayView();
    updateLyricOffsetUi();
    renderAll();
    if (root.classList.contains("tv")) root.classList.add("remote");
    place($(".nav-list [aria-current]"));
    bootstrap();
    setInterval(() => {
      if (document.hidden) return;
      if (!state.apiAvailable) bootstrap();
      else if (roomSocket?.readyState !== 1 || state.tasks.some(activeTask)) refreshBootstrap().catch(() => {});
    }, 4000);
    setInterval(() => {
      if (!document.hidden && state.apiAvailable && !isGuestRoom() && state.joinExpiresAt <= Date.now() + 5000) updateJoinDialog();
    }, 10000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) bootstrap();
    });
    window.addEventListener("online", bootstrap);
    window.addEventListener("offline", bootstrap);
  }
  init();
})();
