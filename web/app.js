(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const TV_FOCUS_SELECTOR = [
    "button:not([disabled])",
    "a[href]",
    "input:not([disabled])",
    "select:not([disabled])",
    "textarea:not([disabled])",
    '[tabindex]:not([tabindex="-1"])'
  ].join(",");
  const TV_DIRECTION_KEYS = {
    ArrowUp: "up",
    ArrowDown: "down",
    ArrowLeft: "left",
    ArrowRight: "right"
  };
  const TV_DIRECTION_KEY_CODES = {
    19: "up",
    20: "down",
    21: "left",
    22: "right"
  };
  const dialogReturnFocus = new WeakMap();
  let tvRemoteNavigationEnabled = false;

  function isRenderedFocusable(element) {
    if (!(element instanceof HTMLElement)) return false;
    if (element.matches(":disabled") || element.tabIndex < 0) return false;
    if (element.closest("[hidden], [inert], [aria-hidden=\"true\"]")) return false;
    const style = window.getComputedStyle(element);
    if (style.display === "none" || style.visibility === "hidden") return false;
    return element.getClientRects().length > 0;
  }

  function tvFocusables(root = document) {
    const elements = [];
    if (root instanceof HTMLElement && root.matches(TV_FOCUS_SELECTOR)) {
      elements.push(root);
    }
    elements.push(...$$(TV_FOCUS_SELECTOR, root));
    return [...new Set(elements)].filter(isRenderedFocusable);
  }

  function focusRect(element) {
    const rect = element.getBoundingClientRect();
    return {
      left: rect.left,
      right: rect.right,
      top: rect.top,
      bottom: rect.bottom,
      width: rect.width,
      height: rect.height,
      centerX: rect.left + rect.width / 2,
      centerY: rect.top + rect.height / 2
    };
  }

  function directionalScore(origin, candidate, direction) {
    const from = focusRect(origin);
    const to = focusRect(candidate);
    const epsilon = 3;
    let primary;
    let crossGap;
    let centerGap;
    if (direction === "right") {
      if (to.centerX <= from.centerX + epsilon) return null;
      primary = Math.max(0, to.left - from.right);
      crossGap = Math.max(0, to.top - from.bottom, from.top - to.bottom);
      centerGap = Math.abs(to.centerY - from.centerY);
    } else if (direction === "left") {
      if (to.centerX >= from.centerX - epsilon) return null;
      primary = Math.max(0, from.left - to.right);
      crossGap = Math.max(0, to.top - from.bottom, from.top - to.bottom);
      centerGap = Math.abs(to.centerY - from.centerY);
    } else if (direction === "down") {
      if (to.centerY <= from.centerY + epsilon) return null;
      primary = Math.max(0, to.top - from.bottom);
      crossGap = Math.max(0, to.left - from.right, from.left - to.right);
      centerGap = Math.abs(to.centerX - from.centerX);
    } else {
      if (to.centerY >= from.centerY - epsilon) return null;
      primary = Math.max(0, from.top - to.bottom);
      crossGap = Math.max(0, to.left - from.right, from.left - to.right);
      centerGap = Math.abs(to.centerX - from.centerX);
    }
    // Strongly prefer an item which overlaps on the perpendicular axis. This
    // prevents a left-column D-pad press from skipping the centre pane and
    // landing on the far-right queue merely because both controls share Y.
    return primary * 3 + crossGap * 6 + centerGap * 0.22;
  }

  function nearestDirectional(origin, candidates, direction) {
    return candidates
      .filter((candidate) => candidate !== origin)
      .map((candidate) => ({
        candidate,
        score: directionalScore(origin, candidate, direction)
      }))
      .filter((item) => item.score !== null)
      .sort((left, right) => left.score - right.score)[0]?.candidate || null;
  }

  function overlapsPerpendicularAxis(origin, candidate, direction) {
    const from = focusRect(origin);
    const to = focusRect(candidate);
    const tolerance = 18;
    if (direction === "left" || direction === "right") {
      return to.bottom >= from.top - tolerance
        && to.top <= from.bottom + tolerance;
    }
    return to.right >= from.left - tolerance
      && to.left <= from.right + tolerance;
  }

  function nearestEntry(origin, candidates) {
    const from = focusRect(origin);
    return candidates
      .map((candidate) => {
        const to = focusRect(candidate);
        return {
          candidate,
          score: Math.abs(to.centerY - from.centerY) * 2
            + Math.max(0, to.left - from.right) * 0.3
        };
      })
      .sort((left, right) => left.score - right.score)[0]?.candidate || null;
  }

  function scrollFocusedElementIntoView(element) {
    if (!(element instanceof HTMLElement)) return;
    // Walk only the element's actual scroll containers. Android 10 WebView's
    // scrollIntoView also shifts the document viewport for a nested sidebar,
    // which drags the unrelated centre and queue columns off-screen.
    // A safety inset keeps the TV focus ring fully visible, and synchronous
    // offsets keep held D-pad input responsive.
    let parent = element.parentElement;
    while (parent && parent !== document.body) {
      const vertical = parent.scrollHeight > parent.clientHeight + 1;
      const horizontal = parent.scrollWidth > parent.clientWidth + 1;
      if (vertical || horizontal) {
        const target = element.getBoundingClientRect();
        const viewport = parent.getBoundingClientRect();
        const margin = Math.min(36, Math.max(12, viewport.height * 0.08));
        let top = 0;
        let left = 0;
        if (vertical && target.top < viewport.top + margin) {
          top = target.top - viewport.top - margin;
        } else if (vertical && target.bottom > viewport.bottom - margin) {
          top = target.bottom - viewport.bottom + margin;
        }
        if (horizontal && target.left < viewport.left + margin) {
          left = target.left - viewport.left - margin;
        } else if (horizontal && target.right > viewport.right - margin) {
          left = target.right - viewport.right + margin;
        }
        // Android 10 WebView only applies part of the object-form scrollBy
        // request in some nested flex scrollers. Direct numeric offsets are
        // synchronous and supported by every WebView version we target.
        if (top) parent.scrollTop += top;
        if (left) parent.scrollLeft += left;
      }
      parent = parent.parentElement;
    }
  }

  function focusWithRemote(element) {
    if (!isRenderedFocusable(element)) return false;
    $$(".is-remote-focused").forEach((item) => {
      item.classList.remove("is-remote-focused");
    });
    element.classList.add("is-remote-focused");
    element.focus({ preventScroll: true });
    scrollFocusedElementIntoView(element);
    window.requestAnimationFrame(() => scrollFocusedElementIntoView(element));
    return true;
  }

  function focusRegion(element) {
    const dialog = element.closest?.("dialog[open]");
    if (dialog) return { name: "overlay", root: dialog };
    const player = element.closest?.("#karaokePlayer:not([hidden])");
    if (player) return { name: "overlay", root: player };
    if (element.closest?.("#sideNav")) return { name: "nav", root: $("#sideNav") };
    if (element.closest?.("#queuePanel")) return { name: "queue", root: $("#queuePanel") };
    return { name: "main", root: $(".main-column") };
  }

  function activeNavButton() {
    return $(".nav-item.is-active")
      || $(`.nav-item[data-view-target="${state?.activeView || "home"}"]`)
      || $(".nav-item");
  }

  function mainEntryCandidates() {
    const activeView = $(".view.is-active");
    const content = activeView ? tvFocusables(activeView) : [];
    return content.length ? content : tvFocusables($(".main-column"));
  }

  function remoteNavigationTarget(origin, direction) {
    const region = focusRegion(origin);
    if (region.name === "nav") {
      const items = tvFocusables(region.root);
      const index = items.indexOf(origin);
      if (direction === "down") return items[index + 1] || origin;
      if (direction === "up") return items[index - 1] || origin;
      if (direction === "right") return nearestEntry(origin, mainEntryCandidates());
      return origin;
    }

    let sameRegion = tvFocusables(region.root);
    if (direction === "left" || direction === "right") {
      // Horizontal presses should stay on the same visual row. Without this
      // guard, WebView-like geometry can interpret a card several rows below
      // as "left", producing a surprising diagonal jump and page scroll.
      sameRegion = sameRegion.filter((candidate) => (
        candidate === origin
        || overlapsPerpendicularAxis(origin, candidate, direction)
      ));
    }
    const localTarget = nearestDirectional(origin, sameRegion, direction);
    if (localTarget) return localTarget;

    if (region.name === "main" && direction === "left") {
      return activeNavButton();
    }
    if (region.name === "main" && direction === "right") {
      return nearestEntry(origin, tvFocusables($("#queuePanel")));
    }
    if (region.name === "queue" && direction === "left") {
      return nearestEntry(origin, mainEntryCandidates());
    }
    return null;
  }

  function keepsNativeArrowBehavior(element, direction) {
    if (!(element instanceof HTMLElement)) return false;
    if (element instanceof HTMLTextAreaElement || element.isContentEditable) return true;
    if (element instanceof HTMLSelectElement) return true;
    if (!(element instanceof HTMLInputElement)) return false;
    const type = (element.type || "text").toLowerCase();
    if (type === "range") return direction === "left" || direction === "right";
    return ["text", "search", "url", "email", "number", "password", "tel"]
      .includes(type) && (direction === "left" || direction === "right");
  }

  function handleTvRemoteKey(event) {
    if (!tvRemoteNavigationEnabled || event.ctrlKey || event.metaKey || event.altKey) return;
    const direction = TV_DIRECTION_KEYS[event.key]
      || TV_DIRECTION_KEY_CODES[event.keyCode];
    if (!direction) return;
    document.body.classList.add("is-using-remote");
    const active = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    if (!active || !isRenderedFocusable(active)) {
      event.preventDefault();
      focusWithRemote(activeNavButton());
      return;
    }
    if (keepsNativeArrowBehavior(active, direction)) return;
    const target = remoteNavigationTarget(active, direction);
    if (!target || target === active) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    focusWithRemote(target);
  }

  function configureTvRemoteNavigation() {
    tvRemoteNavigationEnabled = Boolean(window.EasyKtvAndroid)
      && window.innerWidth >= 900
      && window.innerHeight >= 500;
    if (!tvRemoteNavigationEnabled) return;
    document.body.classList.add("is-tv-runtime", "is-using-remote");
    const skipLink = $(".skip-link");
    if (skipLink) skipLink.tabIndex = -1;
    const brand = $(".brand");
    if (brand) brand.tabIndex = -1;
    document.addEventListener("keydown", handleTvRemoteKey, true);
    document.addEventListener("focusin", (event) => {
      if (!(event.target instanceof HTMLElement)) return;
      $$(".is-remote-focused").forEach((item) => {
        if (item !== event.target) item.classList.remove("is-remote-focused");
      });
      event.target.classList.add("is-remote-focused");
      scrollFocusedElementIntoView(event.target);
    });
    window.setTimeout(() => {
      const active = document.activeElement;
      if (
        !(active instanceof HTMLElement)
        || active === document.body
        || active.classList.contains("skip-link")
      ) {
        focusWithRemote(activeNavButton());
      }
    }, 450);
  }

  const demoSongs = [
    {
      id: "song-qhc",
      title: "青花瓷",
      artist: "周杰伦",
      duration: "04:04",
      durationSeconds: 244,
      category: ["all", "mandarin", "nostalgia"],
      tags: ["华语", "经典", "周杰伦", "国风"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "账号已注销",
      bvid: "BV1RH4y1h7An",
      coverUrl: "https://i1.hdslb.com/bfs/archive/0fcf9090aed9d6b16593c237999bdb1650019091.png",
      quality: "1080P · 222 kbps",
      plays: 186,
      size: "318 MB",
      added: "今天",
      colors: ["#183b62", "#5579da"]
    },
    {
      id: "song-hl",
      title: "后来",
      artist: "刘若英",
      duration: "05:41",
      durationSeconds: 341,
      category: ["all", "mandarin", "nostalgia"],
      tags: ["华语", "经典", "女声"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "音乐现场馆",
      bvid: "BV1zV411x7BH",
      coverUrl: "https://i2.hdslb.com/bfs/archive/4bd2d4cc597f5820378b757781680dc2e5496957.jpg",
      quality: "1080P · AAC",
      plays: 163,
      size: "402 MB",
      added: "昨天",
      colors: ["#37243f", "#b96a7b"]
    },
    {
      id: "song-hktk",
      title: "海阔天空",
      artist: "BEYOND",
      duration: "05:24",
      durationSeconds: 324,
      category: ["all", "cantonese", "nostalgia"],
      tags: ["粤语", "经典", "摇滚", "高音"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "经典音乐放映室",
      bvid: "BV1Px411G7k4",
      coverUrl: "https://i0.hdslb.com/bfs/archive/54c698749177f29792798eadea2afcbbdfb9e64f.jpg",
      quality: "720P · AAC",
      plays: 151,
      size: "356 MB",
      added: "3 天前",
      colors: ["#203240", "#4b9caa"]
    },
    {
      id: "song-xy",
      title: "小幸运",
      artist: "田馥甄",
      duration: "04:36",
      durationSeconds: 276,
      category: ["all", "mandarin"],
      tags: ["华语", "女声", "青春"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "影视音乐集",
      bvid: "BV1QL4y1t7z4",
      coverUrl: "https://i0.hdslb.com/bfs/archive/fee1f0abfac2ad76b39e04d5ea9f852870b0baa3.jpg",
      quality: "1080P · AAC",
      plays: 144,
      size: "327 MB",
      added: "4 天前",
      colors: ["#32402c", "#75a96b"]
    },
    {
      id: "song-r",
      title: "如愿",
      artist: "王菲",
      duration: "04:25",
      durationSeconds: 265,
      category: ["all", "mandarin"],
      tags: ["华语", "女声", "抒情", "高音"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "电影原声精选",
      bvid: "",
      quality: "1080P · AAC",
      plays: 137,
      size: "305 MB",
      added: "5 天前",
      colors: ["#2c2846", "#7d70c7"]
    },
    {
      id: "song-gj",
      title: "告白气球",
      artist: "周杰伦",
      duration: "03:35",
      durationSeconds: 215,
      category: ["all", "mandarin"],
      tags: ["华语", "甜歌", "周杰伦"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "华语音乐馆",
      bvid: "",
      quality: "1080P · AAC",
      plays: 129,
      size: "269 MB",
      added: "1 周前",
      colors: ["#56322e", "#da816e"]
    },
    {
      id: "song-nx",
      title: "年少有为",
      artist: "李荣浩",
      duration: "04:39",
      durationSeconds: 279,
      category: ["all", "mandarin"],
      tags: ["华语", "男声", "抒情"],
      ready: false,
      source: "Bilibili",
      sourceOwner: "现场音乐记录",
      bvid: "",
      quality: "等待处理",
      plays: 121,
      size: "—",
      added: "等待中",
      colors: ["#21384a", "#6388a3"]
    },
    {
      id: "song-wm",
      title: "屋顶",
      artist: "周杰伦 / 温岚",
      duration: "05:17",
      durationSeconds: 317,
      category: ["all", "mandarin", "duet", "nostalgia"],
      tags: ["华语", "对唱", "经典", "周杰伦"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "怀旧金曲社",
      bvid: "",
      quality: "720P · AAC",
      plays: 118,
      size: "344 MB",
      added: "1 周前",
      colors: ["#4b2e49", "#9f6e9d"]
    },
    {
      id: "song-nmd",
      title: "你最珍贵",
      artist: "张学友 / 高慧君",
      duration: "04:49",
      durationSeconds: 289,
      category: ["all", "mandarin", "duet", "nostalgia"],
      tags: ["华语", "对唱", "经典"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "经典对唱频道",
      bvid: "",
      quality: "1080P · AAC",
      plays: 112,
      size: "333 MB",
      added: "2 周前",
      colors: ["#3c3223", "#a98b52"]
    },
    {
      id: "song-hry",
      title: "红日",
      artist: "李克勤",
      duration: "04:51",
      durationSeconds: 291,
      category: ["all", "cantonese", "nostalgia"],
      tags: ["粤语", "经典", "励志"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "粤语金曲馆",
      bvid: "",
      quality: "720P · AAC",
      plays: 106,
      size: "297 MB",
      added: "2 周前",
      colors: ["#552d26", "#d2644d"]
    },
    {
      id: "song-gyg",
      title: "光阴的故事",
      artist: "罗大佑",
      duration: "03:55",
      durationSeconds: 235,
      category: ["all", "mandarin", "nostalgia"],
      tags: ["华语", "经典", "民谣"],
      ready: false,
      source: "Bilibili",
      sourceOwner: "岁月留声机",
      bvid: "",
      quality: "分离中 · 68%",
      plays: 98,
      size: "临时 241 MB",
      added: "处理中",
      colors: ["#3d392b", "#938554"]
    },
    {
      id: "song-xdh",
      title: "相爱很难",
      artist: "张学友 / 梅艳芳",
      duration: "03:44",
      durationSeconds: 224,
      category: ["all", "cantonese", "duet", "nostalgia"],
      tags: ["粤语", "对唱", "经典"],
      ready: true,
      source: "Bilibili",
      sourceOwner: "港乐现场",
      bvid: "",
      quality: "1080P · AAC",
      plays: 92,
      size: "289 MB",
      added: "3 周前",
      colors: ["#302744", "#7c6898"]
    }
  ];

  const demoQueue = [];

  const demoTasks = [];

  const artists = [
    { name: "周杰伦", initial: "Z", songs: 42, colors: ["#23436b", "#6d8fcb"], glow: "rgba(83, 134, 224, .23)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/9/9b/%E5%91%A8%E6%9D%B0%E5%80%AB_Jay_Chou_in_2026.jpg/500px-%E5%91%A8%E6%9D%B0%E5%80%AB_Jay_Chou_in_2026.jpg" },
    { name: "刘若英", initial: "L", songs: 18, colors: ["#513446", "#bd718d"], glow: "rgba(216, 104, 144, .18)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/7/7f/%E5%8A%89%E8%8B%A5%E8%8B%B1%E7%8D%B2%E5%BE%97%E7%AC%AC35%E5%B1%86%E9%87%91%E9%A6%AC%E7%8D%8E%E8%A9%95%E5%AF%A9%E5%9C%98%E7%89%B9%E5%88%A5%E7%8D%8E.jpg" },
    { name: "王菲", initial: "W", songs: 27, colors: ["#302d59", "#8d7bd4"], glow: "rgba(139, 117, 225, .2)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/f/fe/Faye_Wong_%28cropped%29.jpg/500px-Faye_Wong_%28cropped%29.jpg" },
    { name: "陈奕迅", initial: "C", songs: 36, colors: ["#334237", "#719679"], glow: "rgba(111, 176, 134, .18)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/3/3e/%E4%B8%8A%E6%B5%B7_%E5%92%AA%E5%92%95%E9%A2%81%E5%A5%96%E7%A4%BC%E7%BA%A2%E6%AF%AF_%281%29.jpg/500px-%E4%B8%8A%E6%B5%B7_%E5%92%AA%E5%92%95%E9%A2%81%E5%A5%96%E7%A4%BC%E7%BA%A2%E6%AF%AF_%281%29.jpg" },
    { name: "BEYOND", initial: "B", songs: 31, colors: ["#1f3d48", "#4c9db1"], glow: "rgba(66, 170, 195, .18)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/e/e7/Paul_Wong.JPG/500px-Paul_Wong.JPG" },
    { name: "张学友", initial: "Z", songs: 39, colors: ["#4c3d2a", "#ac8852"], glow: "rgba(218, 169, 93, .17)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/0/0e/%E5%BC%B5%E5%AD%B8%E5%8F%8B_Jacky_Cheung_2024.jpg/500px-%E5%BC%B5%E5%AD%B8%E5%8F%8B_Jacky_Cheung_2024.jpg" },
    { name: "田馥甄", initial: "T", songs: 16, colors: ["#354436", "#7ba47c"], glow: "rgba(109, 190, 128, .16)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/f/f1/Hebe_hsinchu_20151017.jpg/500px-Hebe_hsinchu_20151017.jpg" },
    { name: "李荣浩", initial: "L", songs: 21, colors: ["#27384a", "#667f9e"], glow: "rgba(96, 132, 184, .2)", portraitUrl: "https://upload.wikimedia.org/wikipedia/commons/thumb/b/b6/%E5%85%88%E7%94%9F%E5%8A%9B%E9%87%8F%E6%BC%94%E5%94%B1%E4%BC%9A%E2%80%94%E6%9D%8E%E8%8D%A3%E6%B5%A9_%283%29.jpg/500px-%E5%85%88%E7%94%9F%E5%8A%9B%E9%87%8F%E6%BC%94%E5%94%B1%E4%BC%9A%E2%80%94%E6%9D%8E%E8%8D%A3%E6%B5%A9_%283%29.jpg" }
  ];

  const LYRIC_OFFSET_STORAGE_KEY = "shengyu-ktv-lyric-offsets-v1";
  const VIDEO_HEIGHT_STORAGE_KEY = "shengyu-ktv-video-height-v1";
  const LYRIC_OFFSET_STEP_SECONDS = 0.2;
  const LYRIC_OFFSET_LIMIT_SECONDS = 6;
  const PLAYER_CONTROLS_IDLE_MS = 2_000;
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
    songs: demoSongs,
    remoteSongs: [],
    remoteTotal: 0,
    searchLoading: false,
    searchError: "",
    searchRequestToken: 0,
    queue: demoQueue,
    roomId: roomIdFromLocation(),
    roomRevision: 0,
    roomEventId: 0,
    sessionRole: "",
    sessionExpiresAt: 0,
    joinUrl: "",
    bilibiliAuth: { checked: false, logged_in: false, error: "" },
    bilibiliLoginPending: false,
    maxVideoHeight: readMaxVideoHeight(),
    tasks: demoTasks,
    storage: null,
    storageVolumes: null,
    storageBusy: false,
    activeView: "home",
    viewHistory: [],
    activeCategory: "all",
    activeArtistInitial: "all",
    readyFilter: "all",
    librarySort: "recent",
    libraryPage: 1,
    libraryPageSize: 12,
    selectedSong: null,
    currentSongId: "song-qhc",
    currentQueueItemId: "",
    currentSinger: "本桌",
    importResource: null,
    importSong: null,
    lyricSong: null,
    lyricCandidates: [],
    lyricSearchToken: 0,
    lyrics: null,
    lyricsSongId: "",
    lyricsVisible: false,
    lyricLineIndex: -1,
    lyricOffsets: readLyricOffsets(),
    lyricOffsetSeconds: 0,
    loadedMediaSignature: "",
    playing: false,
    originalMode: false,
    elapsed: 78,
    duration: 244,
    apiAvailable: false
  };

  let playerControlsHideTimer = null;
  let lastHandledMediaEndSongId = "";
  let playerControlRequestId = 0;
  let lastAppliedPlayerControl = 0;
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

  function roomCommandQuery() {
    return new URLSearchParams(roomCommandFields()).toString();
  }

  function normalizeSong(song) {
    const normalized = {
      category: ["all"],
      tags: ["Bilibili"],
      colors: ["#253c57", "#6987bd"],
      artist: "",
      sourceOwner: "",
      duration: "00:00",
      durationSeconds: 0,
      coverUrl: "",
      quality: "",
      ready: false,
      remote: false,
      media: {},
      hasEmbeddedLyrics: false,
      ...song
    };
    if (normalized.remote && normalized.cleanTitle) {
      normalized.originalTitle = normalized.title;
      normalized.title = normalized.cleanTitle;
    }
    if (
      String(normalized.id).startsWith("song-")
      && !normalized.media?.original
      && !normalized.media?.accompaniment
    ) {
      normalized.ready = false;
      normalized.demo = true;
      normalized.status = "catalog";
    }
    return normalized;
  }

  const getSong = (id) => state.songs.find((song) => song.id === id);
  const isGuestRoom = () => document.body.classList.contains("is-room-guest");
  const getRemoteSong = (bvid) => state.remoteSongs.find(
    (song) => song.bvid === bvid
  );
  const currentSong = () => getSong(state.currentSongId) || state.songs[0];
  const songHasPlayableMedia = (song) => Boolean(
    song?.media?.original || song?.media?.accompaniment
  );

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

  function pendingQueueItems() {
    const currentQueueItemId = String(state.currentQueueItemId || "");
    return state.queue.filter(
      (item) => String(item?.id || "") !== currentQueueItemId
    );
  }

  function queueEntryForSong(songId) {
    return pendingQueueItems().find((item) => item.songId === songId) || null;
  }

  function consumeQueueItemLocally(queueItemId) {
    const index = state.queue.findIndex((item) => item.id === queueItemId);
    if (index < 0) return null;
    return state.queue.splice(index, 1)[0];
  }

  function nextPlayableQueueEntry() {
    for (const item of pendingQueueItems()) {
      const song = getSong(item.songId);
      if (song?.ready && songHasPlayableMedia(song)) return { item, song };
    }
    return null;
  }

  function setPlayerControlsHidden(hidden) {
    const player = $("#karaokePlayer");
    if (!player) return;
    player.classList.toggle("is-controls-hidden", hidden);
    [$(".karaoke-topbar", player), $(".karaoke-controls", player)].forEach((element) => {
      if (!element) return;
      element.toggleAttribute("inert", hidden);
      element.setAttribute("aria-hidden", String(hidden));
    });
  }

  function clearPlayerControlsAutoHide() {
    if (!playerControlsHideTimer) return;
    window.clearTimeout(playerControlsHideTimer);
    playerControlsHideTimer = null;
  }

  function revealPlayerControls() {
    const player = $("#karaokePlayer");
    if (player?.hidden || !player?.classList.contains("is-visible")) return;
    clearPlayerControlsAutoHide();
    setPlayerControlsHidden(false);
    playerControlsHideTimer = window.setTimeout(() => {
      playerControlsHideTimer = null;
      if (!player.hidden && player.classList.contains("is-visible")) {
        setPlayerControlsHidden(true);
      }
    }, PLAYER_CONTROLS_IDLE_MS);
  }
  const encode = (value) => String(value ?? "")
    // Android 10's stock WebView 83 predates String.prototype.replaceAll.
    // Global regular expressions keep the same escaping behavior on old TVs.
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");

  function colorStyle(song) {
    return `--cover-a:${song.colors?.[0] || "#233b58"};--cover-b:${song.colors?.[1] || "#647bd0"}`;
  }

  function coverImage(song) {
    if (!song.coverUrl) return "";
    return `
      <img class="song-cover-image" src="${encode(song.coverUrl)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">
      <span class="song-cover-overlay" aria-hidden="true"></span>`;
  }

  function renderSongCard(song) {
    const statusClass = song.ready ? "ready" : "processing";
    const status = song.ready ? "伴奏就绪" : song.demo ? "需导入" : "需预处理";
    return `
      <article class="song-card" data-song-card="${encode(song.id)}" tabindex="0" aria-label="${encode(song.title)}，${encode(song.artist)}">
        <div class="song-cover ${song.coverUrl ? "has-image" : ""}" style="${colorStyle(song)}">
          ${coverImage(song)}
          <span class="cover-source">B站片源</span>
          <span class="song-status ${statusClass}">${status}</span>
          <span class="cover-initial">${encode(song.title.slice(0, 2))}</span>
        </div>
        <div class="song-card-body">
          <div class="song-card-copy">
            <strong>${encode(song.title)}</strong>
            <span>${encode(song.artist)} · ${encode(song.duration)}</span>
          </div>
          <button class="add-song-button" type="button" data-add-song="${encode(song.id)}" aria-label="点唱 ${encode(song.title)}">＋</button>
        </div>
      </article>`;
  }

  function renderRecommended(category = state.activeCategory) {
    const grid = $("#recommendedGrid");
    if (!grid) return;
    const filtered = state.songs
      .filter((song) => category === "all" ? true : song.category.includes(category))
      .slice(0, 4);
    grid.innerHTML = filtered.map(renderSongCard).join("");
  }

  function normalizedSearchText(song) {
    return [song.title, song.artist, song.bvid, ...(song.tags || [])].join(" ").toLowerCase();
  }

  function filteredLocalSongs() {
    const query = ($("#pageSearchInput")?.value || "").trim().toLowerCase();
    return state.songs.filter((song) => {
      const matchesQuery = !query || normalizedSearchText(song).includes(query);
      const matchesReady = state.readyFilter === "all"
        || (state.readyFilter === "ready" && song.ready)
        || (state.readyFilter === "remote" && !song.ready);
      return matchesQuery && matchesReady;
    });
  }

  function filteredRemoteSongs() {
    if (state.readyFilter === "ready") return [];
    const localBvids = new Set(
      state.songs.map((song) => song.bvid).filter(Boolean)
    );
    return state.remoteSongs.filter((song) => !localBvids.has(song.bvid));
  }

  function setSearchConnection(mode, message) {
    const element = $("#searchConnection");
    if (!element) return;
    element.classList.remove("is-live", "is-loading", "is-error");
    if (mode) element.classList.add(`is-${mode}`);
    element.innerHTML = `<i></i>${encode(message)}`;
  }

  function renderSearchRow(song) {
    const remote = song.remote === true;
    const guest = isGuestRoom();
    const tags = Array.isArray(song.tags) ? song.tags : [];
    const detail = song.artist || tags.slice(0, 2).join(" / ") || "B站视频";
    const status = remote
      ? "导入并生成伴奏"
      : song.demo
        ? "推荐样例，需从 B站导入"
      : song.ready
        ? "可立即演唱"
        : song.status === "failed"
          ? "处理失败，可重试"
          : "后台处理中";
    const action = remote
      ? guest
        ? `<button class="result-add" type="button" data-add-remote="${encode(song.bvid)}" aria-label="点唱 ${encode(song.title)}">＋</button>`
        : `<button class="result-add is-import" type="button" data-import-source="${encode(song.bvid)}" aria-label="导入 ${encode(song.title)}">↓</button>`
      : `<button class="result-add" type="button" data-add-song="${encode(song.id)}" aria-label="点唱 ${encode(song.title)}">＋</button>`;
    return `
      <article class="search-result ${remote ? "is-remote" : ""}"${remote ? ` data-remote-song="${encode(song.bvid)}"` : ""}>
        <div class="result-cover ${song.coverUrl ? "has-image" : ""}" style="${colorStyle(song)}">${coverImage(song)}</div>
        <div class="result-main">
          <strong>${encode(song.title)}</strong>
          <span>${encode(detail)}</span>
        </div>
        <div class="result-source">
          <strong>${encode(song.sourceOwner ? `UP · ${song.sourceOwner}` : "本地曲库")}</strong>
          <span>${encode(song.bvid || "本地媒体")}</span>
        </div>
        <span class="result-duration">${encode(song.duration)}</span>
        <span class="ready-state ${remote || !song.ready ? "remote" : ""}">${encode(status)}</span>
        ${action}
      </article>`;
  }

  function renderSearchResults() {
    const results = $("#searchResults");
    if (!results) return;
    const localSongs = filteredLocalSongs();
    const remoteSongs = filteredRemoteSongs();
    const songs = [...localSongs, ...remoteSongs];
    const readyCount = localSongs.filter((song) => song.ready).length;
    $("#resultCount").textContent = state.remoteSongs.length
      ? `本地 ${localSongs.length} 首 · B站 ${remoteSongs.length} 条 · ${readyCount} 首可立即演唱`
      : `本地 ${localSongs.length} 首 · ${readyCount} 首可立即演唱`;
    if (state.searchLoading && !songs.length) {
      results.innerHTML = `
        <div class="search-loading">
          <div><span></span><strong>正在搜索 B站全站片源…</strong></div>
        </div>`;
      return;
    }
    if (!songs.length) {
      results.innerHTML = `
        <div class="result-empty">
          <span>⌕</span>
          <strong>${state.searchError ? "B站搜索暂时不可用" : "没有找到匹配片源"}</strong>
          <small>${encode(state.searchError || "可以换一个关键词，或直接粘贴 BV 号读取片源。")}</small>
        </div>`;
      return;
    }
    const loadingRow = state.searchLoading
      ? `<div class="search-loading"><div><span></span><strong>仍在获取更多 B站结果…</strong></div></div>`
      : "";
    results.innerHTML = songs.map(renderSearchRow).join("") + loadingRow;
  }

  let remoteSearchTimer;

  async function searchBilibiliNow() {
    const query = ($("#pageSearchInput")?.value || "").trim();
    if (query.length < 2 && !/BV[0-9A-Za-z]{10}/i.test(query)) {
      state.remoteSongs = [];
      state.remoteTotal = 0;
      state.searchLoading = false;
      state.searchError = "";
      setSearchConnection("", "输入至少 2 个字，开始搜索 B站");
      renderSearchResults();
      return;
    }
    const token = ++state.searchRequestToken;
    state.searchLoading = true;
    state.searchError = "";
    setSearchConnection("loading", "正在连接 B站实时搜索");
    renderSearchResults();
    try {
      const params = new URLSearchParams({
        q: query,
        page: "1",
        page_size: "24"
      });
      const payload = await requestApi(`/api/bilibili/search?${params}`);
      if (token !== state.searchRequestToken) return;
      state.remoteSongs = (payload.results || []).map(normalizeSong);
      state.remoteTotal = Number(payload.total || state.remoteSongs.length);
      setSearchConnection(
        "live",
        `B站已连接 · 返回 ${state.remoteSongs.length} / ${state.remoteTotal} 条`
      );
    } catch (error) {
      if (token !== state.searchRequestToken) return;
      state.remoteSongs = [];
      state.remoteTotal = 0;
      state.searchError = error.message;
      setSearchConnection("error", "B站连接失败，可粘贴 BV 号重试");
    } finally {
      if (token === state.searchRequestToken) {
        state.searchLoading = false;
        renderSearchResults();
      }
    }
  }

  function scheduleBilibiliSearch({ immediate = false } = {}) {
    clearTimeout(remoteSearchTimer);
    remoteSearchTimer = window.setTimeout(
      searchBilibiliNow,
      immediate ? 0 : 420
    );
  }

  function resetGuestSearchAfterQueue() {
    if (!isGuestRoom()) return;
    clearTimeout(remoteSearchTimer);
    // Invalidate an older Bilibili request so it cannot repaint the just-reset
    // phone page after the user has already started looking for the next song.
    state.searchRequestToken += 1;
    state.searchLoading = false;
    state.searchError = "";
    state.remoteSongs = [];
    state.remoteTotal = 0;
    state.readyFilter = "all";
    state.selectedSong = null;
    const input = $("#pageSearchInput");
    if (input) input.value = "";
    if ($("#globalSearch")) $("#globalSearch").value = "";
    setSearchConnection("", "已加入后台准备，可继续搜索下一首歌");
    renderSearchResults();
    window.requestAnimationFrame(() => {
      input?.focus({ preventScroll: true });
    });
  }

  function renderCharts() {
    const list = $("#chartList");
    if (!list) return;
    list.innerHTML = [...state.songs]
      .sort((a, b) => Number(b.plays || 0) - Number(a.plays || 0))
      .slice(1, 8)
      .map((song, index) => {
        const rank = index + 2;
        const change = index % 3 === 1
          ? `<span class="rank-change down">↓ 1</span>`
          : `<span class="rank-change">↑ ${index % 2 + 1}</span>`;
        return `
          <article class="chart-row">
            <div class="chart-rank ${rank < 4 ? "top" : ""}">${String(rank).padStart(2, "0")}${change}</div>
            <div class="result-cover ${song.coverUrl ? "has-image" : ""}" style="${colorStyle(song)}">${coverImage(song)}</div>
            <div class="chart-song">
              <strong>${encode(song.title)}</strong>
              <small>${encode(song.artist)}</small>
            </div>
            <span class="ready-state ${song.ready ? "" : "remote"}">${song.ready ? "已就绪" : "需处理"}</span>
            <span class="chart-count">${Number(song.plays || 0)} 次</span>
            <button class="result-add" type="button" data-add-song="${encode(song.id)}" aria-label="点唱 ${encode(song.title)}">＋</button>
          </article>`;
      }).join("");
  }

  function renderArtists(initial = state.activeArtistInitial) {
    const grid = $("#artistGrid");
    if (!grid) return;
    const filtered = initial === "all"
      ? artists
      : artists.filter((artist) => artist.initial === initial);
    if (!filtered.length) {
      grid.innerHTML = `
        <div class="artist-empty">
          <span aria-hidden="true">${encode(initial)}</span>
          <strong>暂无该首字母歌手</strong>
          <small>试试其他字母，或返回“热门”查看全部歌手。</small>
        </div>`;
      return;
    }
    grid.innerHTML = filtered.map((artist, index) => `
      <button class="artist-card" type="button" data-artist="${encode(artist.name)}" style="--artist-a:${artist.colors[0]};--artist-b:${artist.colors[1]};--artist-glow:${artist.glow};--artist-index:${index}">
        <span class="artist-count">${artist.songs} 首</span>
        <span class="artist-portrait" aria-hidden="true">
          <span class="artist-fallback">${encode(artist.name === "BEYOND" ? "BE" : artist.name.slice(0, 2))}</span>
          <img class="artist-portrait-image" src="${encode(artist.portraitUrl)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">
        </span>
        <strong>${encode(artist.name)}</strong>
        <small>查看全部歌曲 →</small>
      </button>`).join("");
  }

  function librarySizeBytes(value) {
    const match = String(value || "")
      .trim()
      .toUpperCase()
      .match(/([\d.]+)\s*(B|KB|MB|GB|TB)\b/);
    if (!match) return 0;
    const multipliers = {
      B: 1,
      KB: 1024,
      MB: 1024 ** 2,
      GB: 1024 ** 3,
      TB: 1024 ** 4
    };
    return Number(match[1]) * (multipliers[match[2]] || 0);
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

  function storagePercentage(bytes, totalBytes) {
    if (!(totalBytes > 0)) return "0%";
    const percentage = Math.max(0, Math.min(100, Number(bytes) / totalBytes * 100));
    return `${percentage.toFixed(3)}%`;
  }

  function setStorageSegments(segments) {
    const ring = $("#storageRing");
    ["video", "audio", "other", "free"].forEach((name) => {
      const value = segments[name] || "0%";
      ring?.style.setProperty(`--storage-${name}`, value);
      const segment = $(`#storage${name[0].toUpperCase()}${name.slice(1)}Segment`);
      segment?.style.setProperty("--storage-segment", value);
    });
  }

  function renderStorage() {
    const freePercent = $("#storageFreePercent");
    const available = $("#storageAvailable");
    const details = $("#storageDetails");
    const summary = state.storage;
    const totalBytes = Math.max(0, Number(summary?.totalBytes) || 0);
    const mode = String(summary?.mode || "");
    const displayName = String(summary?.displayName || "当前存储");
    if (mode === "offline" || summary?.mounted === false) {
      setStorageSegments({});
      if (freePercent) freePercent.textContent = "离线";
      if (available) available.textContent = "已选择的曲库硬盘未连接";
      if (details) {
        details.textContent = `${displayName} 已离线；应用不会偷偷改用内置存储。重新插入原硬盘后重启即可恢复。`;
      }
      return;
    }
    if (!totalBytes) {
      setStorageSegments({});
      if (freePercent) freePercent.textContent = "—";
      if (available) {
        available.textContent = state.apiAvailable
          ? "暂时无法读取存储信息"
          : "本机服务未连接";
      }
      if (details) {
        details.textContent = "启动本机服务后会显示设备实际可用空间和曲库占用。";
      }
      return;
    }

    const freeBytes = Math.min(totalBytes, Math.max(0, Number(summary.freeBytes) || 0));
    const usedBytes = Math.min(
      totalBytes,
      Math.max(0, Number(summary.usedBytes) || totalBytes - freeBytes)
    );
    const videoBytes = Math.min(usedBytes, Math.max(0, Number(summary.videoBytes) || 0));
    const audioBytes = Math.min(
      Math.max(0, usedBytes - videoBytes),
      Math.max(0, Number(summary.audioBytes) || 0)
    );
    const otherBytes = Math.max(0, usedBytes - videoBytes - audioBytes);
    const availablePercent = freeBytes / totalBytes * 100;
    setStorageSegments({
      video: storagePercentage(videoBytes, totalBytes),
      audio: storagePercentage(audioBytes, totalBytes),
      other: storagePercentage(otherBytes, totalBytes),
      free: storagePercentage(freeBytes, totalBytes)
    });
    if (freePercent) freePercent.textContent = `${Math.round(availablePercent)}%`;
    if (available) available.textContent = `${formatStorageBytes(freeBytes)} 可用`;
    if (details) {
      const songCount = Math.max(0, Number(summary.cachedSongCount) || 0);
      const location = mode === "internal-temporary"
        ? `${displayName}（临时模式）`
        : displayName;
      details.textContent = `${location} · 已缓存 ${songCount} 首 · 视频 ${formatStorageBytes(videoBytes)} · 音轨 ${formatStorageBytes(audioBytes)} · 其他已用 ${formatStorageBytes(otherBytes)}`;
    }
    const titles = {
      video: `曲库视频：${formatStorageBytes(videoBytes)}`,
      audio: `曲库音轨：${formatStorageBytes(audioBytes)}`,
      other: `设备其他已用：${formatStorageBytes(otherBytes)}`,
      free: `可用空间：${formatStorageBytes(freeBytes)}`
    };
    Object.entries(titles).forEach(([name, title]) => {
      $(`#storage${name[0].toUpperCase()}${name.slice(1)}Segment`)?.setAttribute("title", title);
    });
  }

  function renderStorageVolumes() {
    const container = $("#storageVolumeList");
    const summary = $("#storageDeviceSummary");
    const retention = $("#storageRetentionNote p");
    if (!container || !summary) return;
    const payload = state.storageVolumes;
    if (!payload) {
      container.innerHTML = '<div class="storage-volume-empty">正在读取可用存储设备…</div>';
      return;
    }
    const active = payload.active && typeof payload.active === "object"
      ? payload.active
      : {};
    const selectedId = String(payload.selectedVolumeId || active.volumeId || "");
    const activeMode = String(active.mode || state.storage?.mode || "");
    const activeName = String(active.displayName || state.storage?.displayName || "当前曲库");
    const offline = activeMode === "offline" || active.mounted === false;
    const temporary = activeMode === "internal-temporary";
    summary.classList.toggle("is-offline", offline);
    summary.classList.toggle("is-warning", temporary && !offline);
    const summaryDetail = offline
      ? "原硬盘未连接。曲库保持离线，不会切换到内置存储，也不会接受新下载。"
      : temporary
        ? "当前没有使用外置硬盘；新导入受 2 GB 曲库上限和 1 GB 安全余量保护。"
        : "歌曲媒体、歌词、封面和清单保存在这块硬盘；小型索引留在设备内部。";
    summary.innerHTML = `<div><span>当前曲库</span><strong>${encode(activeName)}${offline ? " · 离线" : ""}</strong><small>${encode(summaryDetail)}</small></div>`;

    if (retention) {
      retention.textContent = active.supportsKeepOnUninstall === false
        ? "当前系统可能不支持卸载保留数据提示。卸载前请不要格式化硬盘，并先确认系统是否提供“保留应用数据”选项。"
        : "Android 10 及以上卸载本应用时，系统会询问是否保留应用数据。选择保留后，重新安装可从硬盘清单恢复歌曲；不同品牌系统的实际提示以设备为准。";
    }

    if (!payload.supportsSelection) {
      container.innerHTML = '<div class="storage-volume-empty">电脑开发模式使用当前 library 目录；多硬盘选择只在 Android 一体版中提供。</div>';
      return;
    }
    const volumes = Array.isArray(payload.volumes) ? payload.volumes : [];
    if (!volumes.length) {
      container.innerHTML = '<div class="storage-volume-empty">没有发现可写存储设备。请连接硬盘后点击“刷新设备”。</div>';
      return;
    }
    const currentSongCount = Math.max(
      0,
      Number(active.cachedSongCount ?? state.storage?.cachedSongCount) || 0
    );
    container.innerHTML = volumes.map((volume) => {
      const id = String(volume.id || "");
      const current = id === selectedId;
      const writable = Boolean(volume.mounted && volume.writable);
      const songCount = Math.max(0, Number(volume.cachedSongCount) || 0);
      const type = volume.removable ? "外置硬盘" : "内置临时存储";
      const space = volume.totalBytes > 0
        ? `${formatStorageBytes(volume.freeBytes)} 可用 / ${formatStorageBytes(volume.totalBytes)}`
        : "暂时无法读取容量";
      let actions = '<span class="storage-current-chip">当前使用</span>';
      if (!current) {
        const switchLabel = songCount > 0 ? "切换到此曲库" : "使用空曲库";
        const migrate = currentSongCount > 0 && songCount === 0 && volume.removable
          ? `<button class="primary-button small" type="button" data-storage-volume="${encode(id)}" data-storage-action="migrate" data-storage-writable="${writable}">复制并切换</button>`
          : "";
        actions = `${migrate}<button class="outline-button small" type="button" data-storage-volume="${encode(id)}" data-storage-action="switch" data-storage-writable="${writable}">${switchLabel}</button>`;
      }
      return `<article class="storage-volume-card${current ? " is-current" : ""}">
        <span class="storage-volume-icon" aria-hidden="true">${volume.removable ? "▤" : "▣"}</span>
        <div class="storage-volume-copy"><strong>${encode(volume.displayName || type)}</strong><small>${type} · ${songCount} 首完整歌曲 · ${space}${writable ? "" : " · 当前不可写"}</small></div>
        <div class="storage-volume-actions">${actions}</div>
      </article>`;
    }).join("");
    $$('[data-storage-action]', container).forEach((button) => {
      button.disabled = state.storageBusy || button.dataset.storageWritable !== "true";
    });
  }

  async function loadStorageVolumes({ quiet = false } = {}) {
    if (state.sessionRole && state.sessionRole !== "host") return;
    try {
      state.storageVolumes = await requestApi("/api/storage/volumes");
      renderStorageVolumes();
    } catch (error) {
      if (!quiet) {
        showToast("无法读取存储设备", error.message, "warning");
      }
      const container = $("#storageVolumeList");
      if (container) {
        container.innerHTML = `<div class="storage-volume-empty">${encode(error.message || "读取失败")}</div>`;
      }
    }
  }

  async function changeStorageVolume(volumeId, action) {
    if (state.storageBusy) return;
    const volumes = state.storageVolumes?.volumes || [];
    const target = volumes.find((item) => String(item.id) === String(volumeId));
    if (!target) return;
    const migration = action === "migrate";
    const confirmed = window.confirm(
      migration
        ? `把当前完整歌曲复制到“${target.displayName}”并切换吗？\n\n复制后会逐文件校验，原硬盘数据不会删除。`
        : `切换到“${target.displayName}”吗？\n\n这只切换曲库，不会复制或删除任何歌曲。`
    );
    if (!confirmed) return;
    state.storageBusy = true;
    renderStorageVolumes();
    showToast(
      migration ? "正在迁移曲库" : "正在切换曲库",
      migration ? "请保持两块硬盘连接，完成前不要退出应用。" : "正在保存硬盘 UUID。"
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

  function librarySongsForDisplay() {
    const songs = state.songs
      .filter((song) => song.ready && songHasPlayableMedia(song));
    if (state.librarySort === "artist") {
      return songs.sort((left, right) => (
        String(left.artist || "未标注歌手").localeCompare(
          String(right.artist || "未标注歌手"),
          "zh-Hans-CN"
        ) || String(left.title || "").localeCompare(String(right.title || ""), "zh-Hans-CN")
      ));
    }
    if (state.librarySort === "size") {
      return songs.sort((left, right) => (
        librarySizeBytes(right.size) - librarySizeBytes(left.size)
        || Number(right.updatedAt || 0) - Number(left.updatedAt || 0)
      ));
    }
    return songs.sort((left, right) => (
      Number(right.updatedAt || 0) - Number(left.updatedAt || 0)
    ));
  }

  function libraryArtistGroup(song) {
    return String(song.artist || "").trim() || "未标注歌手";
  }

  function renderLibraryPagination({ total, page, pageCount, start, end }) {
    const pagination = $("#libraryPagination");
    if (!pagination) return;
    if (!total) {
      pagination.hidden = true;
      pagination.innerHTML = "";
      return;
    }
    const firstVisiblePage = Math.max(1, Math.min(pageCount - 4, page - 2));
    const lastVisiblePage = Math.min(pageCount, firstVisiblePage + 4);
    const buttons = [];
    for (let number = firstVisiblePage; number <= lastVisiblePage; number += 1) {
      buttons.push(`
        <button class="library-page-button ${number === page ? "is-active" : ""}" type="button"
          data-library-page="${number}" aria-label="第 ${number} 页" aria-current="${number === page ? "page" : "false"}">${number}</button>`);
    }
    pagination.hidden = false;
    pagination.innerHTML = `
      <small>第 ${page} / ${pageCount} 页 · 显示 ${start + 1}–${end}，共 ${total} 首</small>
      <div class="library-page-controls">
        <button class="library-page-button" type="button" data-library-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button>
        ${buttons.join("")}
        <button class="library-page-button" type="button" data-library-page="${page + 1}" ${page >= pageCount ? "disabled" : ""}>下一页</button>
      </div>`;
  }

  function renderLibrary() {
    const table = $("#libraryTable");
    if (!table) return;
    const allSongs = librarySongsForDisplay();
    if (!allSongs.length) {
      table.innerHTML = `
        <div class="result-empty">
          <span>↓</span>
          <strong>本地曲库还是空的</strong>
          <small>从搜索结果导入 B站片源，完成视频缓存和伴奏生成后会显示在这里。</small>
        </div>`;
      renderLibraryPagination({ total: 0, page: 1, pageCount: 1, start: 0, end: 0 });
      return;
    }
    const pageSize = Math.max(1, Number(state.libraryPageSize) || 12);
    const pageCount = Math.max(1, Math.ceil(allSongs.length / pageSize));
    const page = Math.min(Math.max(1, Number(state.libraryPage) || 1), pageCount);
    state.libraryPage = page;
    const start = (page - 1) * pageSize;
    const songs = allSongs.slice(start, start + pageSize);
    let previousArtist = "";
    table.innerHTML = songs.map((song) => {
      const artistGroup = state.librarySort === "artist" ? libraryArtistGroup(song) : "";
      const groupHeading = artistGroup && artistGroup !== previousArtist
        ? `<h3 class="library-group-heading">歌手 · ${encode(artistGroup)}</h3>`
        : "";
      previousArtist = artistGroup || previousArtist;
      return `${groupHeading}
        <article class="library-row" data-song-card="${encode(song.id)}" tabindex="0">
          <div class="library-song">
            <div class="result-cover ${song.coverUrl ? "has-image" : ""}" style="${colorStyle(song)}">${coverImage(song)}</div>
            <div><strong>${encode(song.title)}</strong><small>${encode(song.artist)}</small></div>
          </div>
          <span class="library-cell">${encode(song.duration)}</span>
          <span class="library-cell">${encode(song.quality.split(" · ")[0])}</span>
          <span class="library-cell media-ok">${song.media?.video ? "视频 + 双音轨" : "双音轨"}</span>
          <span class="library-cell">${encode(song.size || "本地缓存")}</span>
          <button class="library-delete" type="button" data-delete-song="${encode(song.id)}" aria-label="删除 ${encode(song.title)}">删除</button>
        </article>`;
    }).join("");
    renderLibraryPagination({
      total: allSongs.length,
      page,
      pageCount,
      start,
      end: Math.min(start + pageSize, allSongs.length)
    });
  }

  function renderTasks() {
    const mediaProcessing = state.tasks.some(
      (task) => task.status === "running"
        && ["decoding", "separating", "encoding", "validating"].includes(task.phase)
    );
    document.documentElement.classList.toggle("is-media-processing", mediaProcessing);
    const list = $("#taskList");
    if (!list) return;
    if (!state.tasks.length) {
      list.innerHTML = `
        <div class="result-empty">
          <span>✓</span>
          <strong>当前没有处理任务</strong>
          <small>从搜索页导入 B站片源后，可在这里查看下载和音轨生成进度。</small>
        </div>`;
    } else {
      list.innerHTML = state.tasks.map((task) => {
      const song = getSong(task.songId) || state.songs[0];
      const canRetry = Boolean(task.canRetry) && String(task.id).startsWith("job-");
      const canCancel = Boolean(task.canCancel) && String(task.id).startsWith("job-");
      const action = canRetry
        ? `<button class="task-action" type="button" data-job-action="retry" data-job-id="${encode(task.id)}">重试</button>`
        : canCancel
          ? `<button class="task-action" type="button" data-job-action="cancel" data-job-id="${encode(task.id)}">取消</button>`
          : `<span class="task-action-placeholder" aria-hidden="true">—</span>`;
      return `
        <article class="task-row">
          <div class="result-cover ${song.coverUrl ? "has-image" : ""}" style="${colorStyle(song)}">${coverImage(song)}</div>
          <div class="task-main">
            <strong>${encode(song.title)}</strong>
            <small>${encode(song.artist)} · ${encode(song.bvid || "B站片源")} · 第 ${Number(task.attempt || 1)} 次</small>
          </div>
          <div class="task-progress-cell">
            <div class="task-progress-label"><span>${encode(task.stage)}</span><strong>${task.progress}%</strong></div>
            <div class="task-progress-track"><i style="width:${Math.max(0, Math.min(100, task.progress))}%"></i></div>
          </div>
          <span class="task-stage ${["failed", "cancelled"].includes(task.status) ? "failed" : ""}">${statusText(task.status)}</span>
          <span class="task-time">${encode(task.eta)}</span>
          ${action}
        </article>`;
      }).join("");
    }
    const running = state.tasks.filter((task) => task.status === "running").length;
    const counts = [
      running,
      state.tasks.filter((task) => task.status === "waiting").length,
      state.tasks.filter((task) => ["done", "completed"].includes(task.status)).length,
      state.tasks.filter((task) => ["failed", "cancelled"].includes(task.status)).length
    ];
    $$(".task-summary > div > strong").forEach((element, index) => {
      element.textContent = String(counts[index] || 0);
    });
    $("#taskBadge").textContent = String(running);
    $("#taskBadge").hidden = running === 0;
  }

  function statusText(status) {
    return {
      running: "处理中",
      waiting: "等待中",
      completed: "已完成",
      done: "已完成",
      failed: "需重试",
      cancelled: "已取消"
    }[status] || status;
  }

  function queueSong(queueItem) {
    return getSong(queueItem.songId) || state.songs[0];
  }

  function renderQueue() {
    const list = $("#queueList");
    if (!list) return;
    const pendingItems = pendingQueueItems();
    const queueCount = String(pendingItems.length);
    const desktopCount = $("#queueCount");
    if (desktopCount) desktopCount.textContent = queueCount;
    ["#mobileQueueCount", "#guestQueueCount"].forEach((selector) => {
      const badge = $(selector);
      if (!badge) return;
      badge.textContent = queueCount;
      badge.hidden = pendingItems.length === 0;
    });
    if (!pendingItems.length) {
      list.innerHTML = `
        <div class="queue-empty">
          <span>♫</span>
          <strong>还没有人点歌</strong>
          <small>从推荐或搜索里选一首吧。</small>
        </div>`;
      return;
    }
    list.innerHTML = pendingItems.map((item, index) => {
      const song = queueSong(item);
      const canManage = !isGuestRoom() || state.sessionRole === "host";
      const canRemove = canManage || Boolean(item.isOwn);
      return `
        <article class="queue-item" data-queue-id="${encode(item.id)}">
          <span class="queue-position">${String(index + 1).padStart(2, "0")}</span>
          <span class="queue-thumb" style="${colorStyle(song)}"></span>
          <div class="queue-copy">
            <strong>${encode(song.title)}</strong>
            <small><b>${encode(item.singer)}</b> · ${encode(song.artist)}</small>
          </div>
          <div class="queue-actions">
            ${canManage ? `<button type="button" data-move-queue="${encode(item.id)}" aria-label="优先演唱 ${encode(song.title)}">↑</button>` : ""}
            ${canRemove ? `<button type="button" data-remove-queue="${encode(item.id)}" aria-label="移除 ${encode(song.title)}">×</button>` : ""}
          </div>
        </article>`;
    }).join("");
  }

  function renderAll() {
    renderRecommended();
    renderSearchResults();
    renderCharts();
    renderArtists();
    renderStorage();
    renderStorageVolumes();
    renderLibrary();
    renderTasks();
    renderQueue();
  }

  async function requestApi(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {})
      }
    });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      const error = new Error(detail.error || `请求失败（${response.status}）`);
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

  function renderBilibiliAuth() {
    const auth = state.bilibiliAuth || {};
    const checked = Boolean(auth.checked);
    const loggedIn = Boolean(auth.logged_in);
    const error = String(auth.error || "");
    const accountTitle = $("#bilibiliAccountTitle");
    const accountDetail = $("#bilibiliAccountDetail");
    const chip = $("#bilibiliConnectionChip");
    const sourceStatus = $("#sourceStatusText");
    const loginButton = $("#bilibiliLoginButton");

    let chipText = "未检查登录状态";
    let title = "本地 Cookie 登录";
    let detail = "扫码后只在本机保存凭据，用于读取账号有权访问的 DASH 档位。";
    let sourceText = "Bilibili 可选登录";
    let chipState = "idle";

    if (error) {
      chipText = "状态暂时无法验证";
      title = "无法验证登录状态";
      detail = error;
      sourceText = "Bilibili 状态待重试";
      chipState = "error";
    } else if (checked && loggedIn) {
      const username = String(auth.username || "Bilibili 用户");
      const vip = Number(auth.vip_status) > 0 ? " · 大会员状态已验证" : " · 已验证登录";
      chipText = `已登录 · ${username}`;
      title = username;
      detail = `后续新建导入会按该账号可访问的音频和视频档位解析${vip}。`;
      sourceText = `Bilibili · ${username}`;
      chipState = "connected";
    } else if (checked) {
      chipText = "未登录";
      title = "尚未登录 Bilibili";
      detail = "可继续匿名导入；扫码后可读取该账号本来有权访问的 DASH 档位。";
      sourceText = "Bilibili 未登录";
      chipState = "idle";
    }

    if (accountTitle) accountTitle.textContent = title;
    if (accountDetail) accountDetail.textContent = detail;
    if (sourceStatus) sourceStatus.textContent = sourceText;
    if (loginButton) loginButton.textContent = loggedIn ? "重新扫码" : "扫码登录";
    if (chip) {
      chip.classList.remove("is-idle", "is-error");
      if (chipState === "idle") chip.classList.add("is-idle");
      if (chipState === "error") chip.classList.add("is-error");
      const label = $("span", chip);
      if (label) label.textContent = chipText;
    }
  }

  async function refreshBilibiliLoginStatus({ quiet = false } = {}) {
    if (isGuestRoom()) return null;
    try {
      const payload = await requestApi("/api/bilibili/login/status");
      state.bilibiliAuth = {
        checked: true,
        ...(payload?.login || {})
      };
      state.bilibiliLoginPending = Boolean(payload?.pending);
      renderBilibiliAuth();
      if (!quiet) {
        showToast(
          state.bilibiliAuth.logged_in ? "Bilibili 已登录" : "Bilibili 尚未登录",
          state.bilibiliAuth.logged_in
            ? "后续新建导入会使用该账号有权访问的档位。"
            : "需要更高可用档位时，可点击“扫码登录”。",
          state.bilibiliAuth.logged_in ? "success" : "warning"
        );
      }
      return payload;
    } catch (error) {
      state.bilibiliAuth = {
        checked: true,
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
    state.bilibiliLoginPending = false;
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
          state.bilibiliLoginPending = false;
          state.bilibiliAuth = {
            checked: true,
            ...(payload.login || {})
          };
          renderBilibiliAuth();
          showToast(
            "Bilibili 登录成功",
            "后续新建导入会按该账号可访问的最高档位选择音频和视频。"
          );
          window.setTimeout(() => closeDialog($("#bilibiliLoginDialog")), 900);
          return;
        }
        if (loginState === "expired") {
          bilibiliLoginActive = false;
          state.bilibiliLoginPending = false;
          return;
        }
        scheduleBilibiliLoginPoll();
      } catch (error) {
        bilibiliLoginActive = false;
        state.bilibiliLoginPending = false;
        setBilibiliLoginPollStatus(error.message || "扫码状态查询失败", "error");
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
    if (loginButton) loginButton.disabled = true;
    if (refreshButton) refreshButton.disabled = true;
    try {
      await stopBilibiliLoginPolling({ cancel: true });
      const payload = await requestApi("/api/bilibili/login/start", {
        method: "POST",
        body: "{}"
      });
      bilibiliLoginActive = true;
      state.bilibiliLoginPending = true;
      setBilibiliLoginQrImage();
      setBilibiliLoginPollStatus(
        String(payload?.message || "请使用 Bilibili App 扫描二维码。"),
        "waiting_scan"
      );
      openDialog($("#bilibiliLoginDialog"));
      scheduleBilibiliLoginPoll(550);
    } catch (error) {
      setBilibiliLoginPollStatus(error.message || "无法生成登录二维码", "error");
      showToast("无法生成 Bilibili 登录二维码", error.message, "warning");
    } finally {
      if (loginButton) loginButton.disabled = false;
      if (refreshButton) refreshButton.disabled = false;
    }
  }

  function applyQueueSnapshot(queue) {
    if (!Array.isArray(queue)) return;
    const currentQueueItemId = String(state.currentQueueItemId || "");
    state.queue = queue.filter(
      (item) => String(item?.id || "") !== currentQueueItemId
    );
  }

  function applyPlayerSnapshot(player, { syncPosition = false } = {}) {
    if (!player || typeof player !== "object") return false;
    const syncedSong = player.songId ? getSong(player.songId) : null;
    const songChanged = Boolean(
      syncedSong && syncedSong.id !== state.currentSongId
    );
    if (syncedSong) {
      state.currentSongId = syncedSong.id;
      state.duration = Number(syncedSong.durationSeconds || state.duration || 1);
    }
    if (Object.prototype.hasOwnProperty.call(player, "queueItemId")) {
      state.currentQueueItemId = String(player.queueItemId || "");
    }
    if (Object.prototype.hasOwnProperty.call(player, "singer")) {
      state.currentSinger = String(player.singer || "本桌");
    }
    if (player.status) state.playing = player.status !== "paused";
    if (player.mode) state.originalMode = player.mode === "original";
    if (songChanged || syncPosition) {
      const position = Number(player.positionSeconds);
      if (Number.isFinite(position)) state.elapsed = Math.max(0, position);
    }
    return songChanged;
  }

  function applyRoomSnapshot(snapshot, { syncPlayer = false } = {}) {
    if (!snapshot || typeof snapshot !== "object") return false;
    if (snapshot.room?.id) state.roomId = String(snapshot.room.id);
    const revision = Number(snapshot.revision ?? snapshot.room?.revision);
    if (Number.isInteger(revision) && revision >= 0) {
      state.roomRevision = revision;
    }
    const eventId = Number(snapshot.eventId);
    if (Number.isInteger(eventId) && eventId >= 0) {
      state.roomEventId = Math.max(state.roomEventId, eventId);
    }
    if (snapshot.session?.role) {
      state.sessionRole = String(snapshot.session.role);
      state.sessionExpiresAt = Number(snapshot.session.expiresAt || 0);
    }
    const playerChanged = syncPlayer
      ? applyPlayerSnapshot(snapshot.player, { syncPosition: true })
      : false;
    applyQueueSnapshot(snapshot.queue);
    return playerChanged;
  }

  function applyRoomCommand(payload, { syncPlayer = true } = {}) {
    const snapshot = payload?.snapshot || payload;
    return applyRoomSnapshot(snapshot, { syncPlayer });
  }

  function applyRoomConflict(error) {
    const snapshot = error?.payload?.snapshot;
    if (!snapshot) return false;
    const playerChanged = applyRoomSnapshot(snapshot, { syncPlayer: true });
    renderQueue();
    updatePlayerUi();
    if (playerChanged && !isGuestRoom()) {
      loadPlayerMedia(currentSong());
      loadStoredLyrics(currentSong());
    }
    showToast("歌单已更新", "另一台设备刚刚修改了房间状态，请确认后重试。", "warning");
    return true;
  }

  function normalizeBootstrap(payload, { syncPlayer = false } = {}) {
    if (!payload || !Array.isArray(payload.songs)) return;
    state.storage = payload.storage && typeof payload.storage === "object"
      ? payload.storage
      : null;
    const incomingById = new Map(payload.songs.map((song) => [song.id, song]));
    state.songs = demoSongs.map((fallback) => normalizeSong({
      ...fallback,
      ...(incomingById.get(fallback.id) || {})
    }));
    for (const song of payload.songs) {
      if (!state.songs.some((item) => item.id === song.id)) {
        state.songs.push(normalizeSong(song));
      }
    }
    if (Array.isArray(payload.tasks)) state.tasks = payload.tasks;
    const playerChanged = applyRoomSnapshot(payload, { syncPlayer });
    let legacyActiveQueueItemId = "";
    const hasQueueItemIdentity = Object.prototype.hasOwnProperty.call(
      payload.player || {},
      "queueItemId"
    );
    if (
      syncPlayer
      && !hasQueueItemIdentity
      && !state.currentQueueItemId
      && payload.player?.songId
      && Array.isArray(payload.queue)
    ) {
      const legacyActiveItem = payload.queue.find(
        (item) => item.songId === payload.player.songId
      );
      if (legacyActiveItem) {
        state.currentQueueItemId = legacyActiveItem.id;
        state.currentSinger = legacyActiveItem.singer || "本桌";
        legacyActiveQueueItemId = legacyActiveItem.id;
      }
    }
    applyQueueSnapshot(payload.queue);
    if (!payload.player?.songId && !songHasPlayableMedia(currentSong())) {
      const playable = state.songs.find(
        (song) => song.ready && songHasPlayableMedia(song)
      );
      if (playable) {
        state.currentSongId = playable.id;
        state.elapsed = 0;
      }
    }
    const song = currentSong();
    if (song) state.duration = Number(song.durationSeconds || state.duration);
    return { playerChanged, legacyActiveQueueItemId };
  }

  let bootstrapRequest;

  async function refreshBootstrap({ initial = false, syncPlayer } = {}) {
    if (bootstrapRequest) return bootstrapRequest;
    bootstrapRequest = (async () => {
      const payload = await requestApi(roomApiPath("/snapshot"));
      const hasLocalMedia = state.playing && Boolean(
        activeAudioElement()?.getAttribute("src")
          || $("#playerVideo")?.getAttribute("src")
      );
      const shouldSyncPlayer = syncPlayer ?? (
        initial
        || !hasLocalMedia
        || Boolean(
          payload.player?.songId
            && payload.player.songId !== state.currentSongId
        )
      );
      const {
        playerChanged = false,
        legacyActiveQueueItemId = ""
      } = normalizeBootstrap(payload, {
        syncPlayer: shouldSyncPlayer
      }) || {};
      state.apiAvailable = true;
      renderAll();
      if (initial && state.sessionRole === "host") {
        loadStorageVolumes({ quiet: true }).catch(() => {});
      }
      connectRoomEvents();
      if (playerChanged && !isGuestRoom()) {
        loadPlayerMedia(currentSong());
        loadStoredLyrics(currentSong());
        if (state.playing) playPlayerMedia();
      } else if (!$("#karaokePlayer")?.hidden) {
        loadPlayerMedia(currentSong());
      }
      updatePlayerUi();
      if (legacyActiveQueueItemId) {
        consumeQueueItemOnLegacyServer(legacyActiveQueueItemId, null);
      }
      return payload;
    })();
    try {
      return await bootstrapRequest;
    } finally {
      bootstrapRequest = null;
    }
  }

  async function bootstrap() {
    try {
      await establishGuestRoomSession();
      await refreshBootstrap({ initial: true });
    } catch {
      state.apiAvailable = false;
      renderAll();
      updatePlayerUi();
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
      normalizeBootstrap(payload.snapshot, { syncPlayer: true });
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
      refreshBootstrap({ syncPlayer: true }).catch(() => {});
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
    const socket = new WebSocket(endpoint.toString());
    roomSocket = socket;
    socket.addEventListener("message", (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (payload.type === "ready") {
          state.roomEventId = Math.max(state.roomEventId, Number(payload.eventId) || 0);
          state.roomRevision = Math.max(state.roomRevision, Number(payload.revision) || 0);
          return;
        }
        if (payload.type === "event" && payload.event) {
          state.roomEventId = Math.max(state.roomEventId, Number(payload.event.id) || 0);
          state.roomRevision = Math.max(state.roomRevision, Number(payload.event.revision) || 0);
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

  const mobileDrawerMedia = window.matchMedia("(max-width: 920px)");

  function syncMobileDrawers() {
    const menuOpen = $("#appShell")?.classList.contains("is-menu-open") ?? false;
    const queueOpen = $("#queuePanel")?.classList.contains("is-open") ?? false;
    const usesDrawer = mobileDrawerMedia.matches || isGuestRoom();
    const hasOpenDrawer = usesDrawer && (menuOpen || queueOpen);
    const backdrop = $("#mobileDrawerBackdrop");

    document.body.classList.toggle("has-mobile-drawer", hasOpenDrawer);
    backdrop?.classList.toggle("is-visible", hasOpenDrawer);
    backdrop?.setAttribute("aria-hidden", String(!hasOpenDrawer));
    if (backdrop) backdrop.tabIndex = hasOpenDrawer ? 0 : -1;

    $("#mobileMenuButton")?.setAttribute("aria-expanded", String(menuOpen));
    $("#mobileQueueButton")?.setAttribute("aria-expanded", String(queueOpen));
    $("#guestQueueButton")?.setAttribute("aria-expanded", String(queueOpen));
    $("#sideNav")?.setAttribute(
      "aria-hidden",
      String((mobileDrawerMedia.matches || isGuestRoom()) && !menuOpen)
    );
    $("#queuePanel")?.setAttribute(
      "aria-hidden",
      String((mobileDrawerMedia.matches || isGuestRoom()) && !queueOpen)
    );
  }

  function setMobileMenu(open) {
    if (open) $("#queuePanel")?.classList.remove("is-open");
    $("#appShell")?.classList.toggle("is-menu-open", open);
    syncMobileDrawers();
  }

  function setMobileQueue(open) {
    if (open) $("#appShell")?.classList.remove("is-menu-open");
    $("#queuePanel")?.classList.toggle("is-open", open);
    syncMobileDrawers();
  }

  function closeMobileDrawers() {
    $("#appShell")?.classList.remove("is-menu-open");
    $("#queuePanel")?.classList.remove("is-open");
    syncMobileDrawers();
  }

  function navigate(viewName, { focusSearch = false, fromBack = false } = {}) {
    if (isGuestRoom() && viewName !== "search") viewName = "search";
    const target = $(`[data-view="${viewName}"]`);
    if (!target) return;
    const previousView = state.activeView;
    if (!isGuestRoom() && previousView !== viewName && !fromBack) {
      if (viewName === "home") {
        state.viewHistory = [];
      } else if (previousView) {
        if (state.viewHistory[state.viewHistory.length - 1] !== previousView) {
          state.viewHistory.push(previousView);
        }
        if (state.viewHistory.length > 20) state.viewHistory.shift();
      }
    }
    state.activeView = viewName;
    $$(".view").forEach((view) => view.classList.toggle("is-active", view === target));
    $$("[data-view-target]").forEach((button) => {
      const active = button.dataset.viewTarget === viewName;
      button.classList.toggle("is-active", active);
      if (button.classList.contains("nav-item")) {
        button.toggleAttribute("aria-current", active);
      }
    });
    $$(".mobile-bottom-nav [data-view-target]").forEach((button) => {
      button.classList.toggle("is-active", button.dataset.viewTarget === viewName);
    });
    $(".main-content")?.scrollTo({ top: 0, behavior: "smooth" });
    setMobileMenu(false);
    if (focusSearch) {
      window.setTimeout(() => $("#pageSearchInput")?.focus(), 220);
    }
  }

  function openDialog(dialog) {
    if (!dialog) return;
    if (tvRemoteNavigationEnabled && document.activeElement instanceof HTMLElement) {
      dialogReturnFocus.set(dialog, document.activeElement);
    }
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
      $("#dialogBackdrop").hidden = false;
    }
    if (tvRemoteNavigationEnabled) {
      window.setTimeout(() => {
        const preferred = $("[autofocus]", dialog) || tvFocusables(dialog)[0];
        if (preferred) focusWithRemote(preferred);
      }, 0);
    }
  }

  function closeDialog(dialog) {
    if (!dialog) return;
    const cancelBilibiliLogin = (
      dialog.id === "bilibiliLoginDialog" && bilibiliLoginActive
    );
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
    $("#dialogBackdrop").hidden = true;
    if (tvRemoteNavigationEnabled) {
      const returnTarget = dialogReturnFocus.get(dialog);
      dialogReturnFocus.delete(dialog);
      if (isRenderedFocusable(returnTarget)) {
        window.setTimeout(() => focusWithRemote(returnTarget), 0);
      }
    }
    if (cancelBilibiliLogin) {
      stopBilibiliLoginPolling({ cancel: true }).catch(() => {});
    }
  }

  function navigateBackInsideApp() {
    if (isGuestRoom()) return false;
    while (state.viewHistory.length) {
      const previousView = state.viewHistory.pop();
      if (previousView && previousView !== state.activeView && $(`[data-view="${previousView}"]`)) {
        navigate(previousView, { fromBack: true });
        return true;
      }
    }
    if (state.activeView !== "home") {
      navigate("home", { fromBack: true });
      return true;
    }
    return false;
  }

  function handleAndroidBack() {
    const openDialogs = $$('dialog[open]');
    if (openDialogs.length) {
      closeDialog(openDialogs[openDialogs.length - 1]);
      return true;
    }
    const appShell = $("#appShell");
    const queuePanel = $("#queuePanel");
    if (appShell?.classList.contains("is-menu-open") || queuePanel?.classList.contains("is-open")) {
      closeMobileDrawers();
      return true;
    }
    const player = $("#karaokePlayer");
    if (player && !player.hidden) {
      closePlayer();
      return true;
    }
    return navigateBackInsideApp();
  }

  window.EasyKtvAndroidBack = Object.freeze({ handle: handleAndroidBack });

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

  function displayJoinUrl(value) {
    try {
      const url = new URL(value);
      return `${url.host}${url.pathname}`;
    } catch {
      return "未检测到局域网地址";
    }
  }

  function renderJoinDialog({ refreshQr = false, loading = false } = {}) {
    const value = currentJoinUrl();
    const available = Boolean(value) && !isLoopbackUrl(value);
    const label = $(".join-url strong");
    if (label) {
      label.textContent = loading ? "正在检测机顶盒局域网地址…" : displayJoinUrl(value);
    }
    const image = $(".join-qr-image");
    const shell = $(".join-qr-shell");
    shell?.classList.toggle("is-unavailable", !available);
    if (image) {
      image.hidden = !available;
      if (available && refreshQr) image.src = `/api/join-qr.svg?t=${Date.now()}`;
      if (!available) image.removeAttribute("src");
    }
    const copyButton = $("#copyJoinUrl");
    if (copyButton) copyButton.disabled = !available;
    const hint = $(".join-hint");
    if (hint) {
      hint.innerHTML = available
        ? "<i></i>手机和机顶盒连接同一 Wi-Fi 后扫码点歌；二维码包含短期加入凭据"
        : `<i></i>${loading ? "正在读取当前网络…" : "未连接可用的 Wi-Fi 或有线局域网，暂时无法扫码点歌"}`;
    }
  }

  async function updateJoinDialog() {
    state.joinUrl = "";
    renderJoinDialog({ loading: true });
    if (!state.apiAvailable) {
      renderJoinDialog();
      return;
    }
    try {
      const payload = await requestApi("/api/room");
      state.joinUrl = String(payload.joinUrl || "").trim();
      renderJoinDialog({ refreshQr: true });
    } catch {
      state.joinUrl = "";
      renderJoinDialog();
    }
  }

  function openSongDialog(songOrId) {
    const song = typeof songOrId === "string" ? getSong(songOrId) : songOrId;
    if (!song) return;
    const guest = isGuestRoom();
    state.selectedSong = song;
    $("#songDialogTitle").textContent = song.title;
    $("#songDialogArtist").textContent = `${song.artist} · ${song.duration}`;
    const cover = $("#songDialogCover");
    cover.style.setProperty("--cover-a", song.colors[0]);
    cover.style.setProperty("--cover-b", song.colors[1]);
    $("#songDialogQuality").innerHTML = guest
      ? song.ready
        ? `<span><i></i> 包厢可直接演唱</span><span>加入后将在大屏歌单显示</span>`
        : `<span style="color:#e7bf75"><i></i> 加入后自动准备</span><span>准备完成后进入包厢歌单</span>`
      : song.ready
        ? `<span><i></i> 伴奏已就绪</span><span>${encode(song.quality)}</span><span>本地可播放</span>`
        : song.demo
          ? `<span style="color:#e7bf75"><i></i> 推荐曲目样例</span><span>需要从 B站读取真实片源</span>`
          : `<span style="color:#e7bf75"><i></i> 需要后台生成伴奏</span><span>预计 2–4 分钟</span>`;
    const startButton = $("#startSongButton");
    if (startButton) {
      startButton.hidden = guest;
      startButton.disabled = !song.ready;
      startButton.textContent = song.ready ? "打开演唱屏" : "等待音轨就绪";
    }
    const lyricsButton = $("#openLyricsButton");
    if (lyricsButton) lyricsButton.hidden = guest;
    $("#confirmAddSongButton").textContent = guest
      ? (song.ready ? "＋ 加入已点" : "＋ 加入已点并准备")
      : song.ready
        ? "＋ 加入已点"
        : song.demo
          ? (song.bvid ? "读取 B站片源" : "去 B站搜索")
          : "＋ 处理并加入已点";
    openDialog($("#songDialog"));
    window.setTimeout(() => $("#singerNameInput")?.select(), 120);
  }

  async function addGuestRemoteSong(song) {
    if (!state.apiAvailable) {
      showToast("尚未连接包厢服务", "请确认手机与点歌机连接同一 Wi‑Fi 后重试。", "warning");
      return;
    }
    const button = $("#confirmAddSongButton");
    const label = button?.textContent || "＋ 加入已点并准备";
    const singer = ($("#singerNameInput")?.value || "本桌").trim().slice(0, 12);
    if (button) {
      button.disabled = true;
      button.textContent = "正在加入…";
    }
    try {
      const imported = await requestApi("/api/imports", {
        method: "POST",
        body: JSON.stringify({
          source: song.bvid,
          page: Number(song.page || 1),
          title: song.cleanTitle || song.title,
          artist: song.artist || song.sourceOwner || "",
          withVideo: true,
          prepareStems: true,
          hasEmbeddedLyrics: false,
          maxVideoHeight: activeMaxVideoHeight()
        })
      });
      const importedSong = imported.song ? normalizeSong(imported.song) : null;
      if (!importedSong?.id) throw new Error("包厢未返回可点唱的歌曲");
      const existingIndex = state.songs.findIndex((item) => item.id === importedSong.id);
      if (existingIndex >= 0) state.songs[existingIndex] = importedSong;
      else state.songs.push(importedSong);

      const queued = await requestApi(roomApiPath("/queue"), {
        method: "POST",
        body: JSON.stringify({
          songId: importedSong.id,
          singer,
          ...roomCommandFields()
        })
      });
      applyRoomCommand(queued, { syncPlayer: false });
      renderQueue();
      closeDialog($("#songDialog"));
      // ImportManager has already placed the download/separation work in its
      // background queue.  Do not make the phone stay on a waiting result.
      resetGuestSearchAfterQueue();
      showToast(
        "已加入已点歌曲",
        importedSong.ready ? `${singer} · ${importedSong.title}` : `${singer} · 正在准备 ${importedSong.title}`
      );
      refreshBootstrap().catch(() => {});
    } catch (error) {
      showToast("加入歌曲失败", error.message, "warning");
      if (button) {
        button.disabled = false;
        button.textContent = label;
      }
    }
  }

  async function addSelectedSong() {
    const song = state.selectedSong;
    if (!song) return;
    if (isGuestRoom() && (song.remote || (song.demo && song.bvid))) {
      await addGuestRemoteSong(song);
      return;
    }
    if (song.demo && !song.ready) {
      closeDialog($("#songDialog"));
      if (song.bvid) {
        openImportDialog(song.bvid, {
          ...song,
          cleanTitle: song.title,
          remote: true
        });
      } else {
        navigate("search", { focusSearch: true });
        $("#pageSearchInput").value = `${song.title} ${song.artist}`.trim();
        renderSearchResults();
        scheduleBilibiliSearch({ immediate: true });
      }
      return;
    }
    const singer = ($("#singerNameInput").value || "本桌").trim().slice(0, 12);
    const optimisticItem = {
      id: `queue-${Date.now()}`,
      songId: song.id,
      singer
    };
    state.queue.push(optimisticItem);
    renderQueue();
    closeDialog($("#songDialog"));
    showToast("已加入今晚歌单", `${singer} · ${song.title}`);

    if (!song.ready) {
      const task = {
        id: `task-${Date.now()}`,
        songId: song.id,
        stage: "等待处理",
        progress: 0,
        status: "waiting",
        eta: "队列末尾"
      };
      state.tasks.unshift(task);
      renderTasks();
    }

    if (state.apiAvailable) {
      try {
        const payload = await requestApi(roomApiPath("/queue"), {
          method: "POST",
          body: JSON.stringify({
            songId: song.id,
            singer,
            ...roomCommandFields()
          })
        });
        applyRoomCommand(payload, { syncPlayer: false });
        if (payload.item) {
          const index = state.queue.findIndex((item) => item.id === optimisticItem.id);
          if (index >= 0) state.queue[index] = payload.item;
        }
        renderQueue();
      } catch (error) {
        applyRoomConflict(error);
        showToast("本地服务未保存本次点歌", error.message, "warning");
      }
    }
  }

  async function removeQueueItem(queueId) {
    const candidate = state.queue.find((item) => item.id === queueId);
    if (isGuestRoom() && !candidate?.isOwn) return;
    const index = state.queue.findIndex((item) => item.id === queueId);
    if (index < 0) return;
    const [removed] = state.queue.splice(index, 1);
    renderQueue();
    showToast("已从歌单移除", queueSong(removed).title);
    if (state.apiAvailable) {
      try {
        const payload = await requestApi(
          `${roomApiPath(`/queue/${encodeURIComponent(queueId)}`)}?${roomCommandQuery()}`,
          { method: "DELETE" }
        );
        applyRoomCommand(payload, { syncPlayer: false });
        renderQueue();
      } catch (error) {
        if (!applyRoomConflict(error)) {
          state.queue.splice(index, 0, removed);
          renderQueue();
        }
        showToast("移除失败", error.message, "warning");
      }
    }
  }

  async function moveQueueItem(queueId) {
    if (isGuestRoom()) return;
    const index = state.queue.findIndex((item) => item.id === queueId);
    if (index <= 0) {
      showToast("已经是下一首", "无需再次优先");
      return;
    }
    const [item] = state.queue.splice(index, 1);
    state.queue.unshift(item);
    renderQueue();
    showToast("已优先", `${queueSong(item).title} 将在下一首播放`);
    if (state.apiAvailable) {
      requestApi(roomApiPath(`/queue/${encodeURIComponent(queueId)}`), {
        method: "PATCH",
        body: JSON.stringify({ action: "priority", ...roomCommandFields() })
      }).then((payload) => {
        applyRoomCommand(payload, { syncPlayer: false });
        renderQueue();
      }).catch((error) => {
        applyRoomConflict(error);
      });
    }
  }

  function clearQueue() {
    if (isGuestRoom()) return;
    if (!state.queue.length) return;
    state.queue = [];
    renderQueue();
    showToast("今晚歌单已清空", "正在播放的歌曲不会中断");
    if (state.apiAvailable) {
      requestApi(`${roomApiPath("/queue")}?${roomCommandQuery()}`, {
        method: "DELETE"
      }).then((payload) => {
        applyRoomCommand(payload, { syncPlayer: false });
        renderQueue();
      }).catch((error) => {
        applyRoomConflict(error);
      });
    }
  }

  function showToast(title, message, type = "success") {
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.innerHTML = `
      <span class="toast-icon">${type === "warning" ? "!" : "✓"}</span>
      <span><strong>${encode(title)}</strong><small>${encode(message)}</small></span>`;
    if (type === "warning") {
      $(".toast-icon", toast).style.cssText = "color:#ffc56e;background:rgba(255,197,110,.1)";
    }
    $("#toastRegion").append(toast);
    window.setTimeout(() => {
      toast.classList.add("is-leaving");
      window.setTimeout(() => toast.remove(), 240);
    }, 2800);
  }

  function formatTime(totalSeconds) {
    const safe = Math.max(0, Math.floor(totalSeconds));
    const minutes = Math.floor(safe / 60);
    const seconds = safe % 60;
    return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function lyricTimingLabel(lyrics) {
    if (lyrics?.wordTiming === "source" || lyrics?.syncType === "word") {
      return "真实逐字时间戳";
    }
    return lyrics?.syncType === "plain" ? "纯文本" : "逐行同步";
  }

  function updateCurrentSongUi() {
    const song = currentSong();
    if (!song) return;
    const artist = song.artist || song.sourceOwner || "未知歌手";
    const singer = state.currentSinger || "本桌";
    const durationText = song.duration || formatTime(song.durationSeconds || state.duration);
    const mode = state.originalMode ? "原唱模式" : "伴奏模式";
    const textValues = {
      "#heroNowTitle": song.title,
      "#heroNowArtist": `${artist} · ${mode}`,
      "#heroDuration": durationText,
      "#nowSinger": singer,
      "#nowTitle": song.title,
      "#nowArtist": artist,
      "#queueDuration": durationText,
      "#playerSingerLabel": `正在演唱 · ${singer}`,
      "#playerSongLabel": `${song.title} — ${artist}`,
      "#playerDuration": durationText
    };
    Object.entries(textValues).forEach(([selector, value]) => {
      const element = $(selector);
      if (element) element.textContent = value;
    });
    const nextEntry = nextPlayableQueueEntry();
    const nextLabel = $(".player-next-meta strong");
    if (nextLabel) {
      nextLabel.textContent = nextEntry
        ? `${nextEntry.song.title} · ${nextEntry.item.singer}`
        : "歌单中暂无下一首";
    }
  }

  function findTimedLineIndex(lines, time) {
    let low = 0;
    let high = lines.length - 1;
    let result = -1;
    while (low <= high) {
      const middle = Math.floor((low + high) / 2);
      if (Number(lines[middle].time) <= time + 0.04) {
        result = middle;
        low = middle + 1;
      } else {
        high = middle - 1;
      }
    }
    return result;
  }

  function translationAtTime(lines, time) {
    if (!Array.isArray(lines) || !lines.length) return "";
    const index = findTimedLineIndex(lines, time);
    if (index < 0 || Math.abs(Number(lines[index].time) - time) > 8) return "";
    return lines[index].text || "";
  }

  function wordProgressForLine(wordLines, line, time) {
    if (!Array.isArray(wordLines)) return null;
    const lineTime = Number(line?.time);
    const wordLine = wordLines.find(
      (item) => Math.abs(Number(item.time) - lineTime) < 0.02
    ) || wordLines.find(
      (item) => Math.abs(Number(item.time) - lineTime) < 0.8
    );
    if (!wordLine || !Array.isArray(wordLine.words) || !wordLine.words.length) {
      return null;
    }
    const totalCharacters = Math.max(1, [...String(wordLine.text || line.text)].length);
    let completedCharacters = 0;
    for (const word of wordLine.words) {
      const characters = [...String(word.text || "")].length;
      const start = Number(word.time);
      const end = Math.max(start, Number(word.end));
      if (time >= end) {
        completedCharacters += characters;
        continue;
      }
      break;
    }
    return Math.max(0, Math.min(100, completedCharacters / totalCharacters * 100));
  }

  function exactWordProgress(lyrics, line, time) {
    return wordProgressForLine(lyrics?.wordLines, line, time);
  }

  function setLyricSlot(element, line, { active = false, progress = 0 } = {}) {
    if (!element) return;
    const text = line?.text || "";
    element.dataset.text = text;
    const span = $("span", element);
    if (span) span.textContent = text;
    element.classList.toggle("is-active", active && Boolean(text));
    element.style.setProperty("--lyric-progress", `${active ? progress : 0}%`);
  }

  function updateLyricsUi() {
    const stage = $("#lyricsStage");
    const button = $("#playerLyricsButton");
    if (!stage) return;
    stage.classList.toggle("is-hidden", !state.lyricsVisible);
    button?.setAttribute("aria-pressed", String(state.lyricsVisible));
    const lines = state.lyrics?.lines;
    if (!state.lyricsVisible || !Array.isArray(lines) || !lines.length) {
      stage.classList.toggle("has-no-lyrics", state.lyricsVisible);
      delete stage.dataset.syncMode;
      setLyricSlot($("#lyricCurrent"), null);
      setLyricSlot($("#lyricNext"), null);
      if (state.lyricsVisible) {
        const song = currentSong();
        $("#lyricsUnavailable strong").textContent = song?.hasEmbeddedLyrics
          ? "视频画面已标记为自带歌词"
          : "当前没有外部歌词";
        $("#lyricsUnavailable small").textContent = song?.hasEmbeddedLyrics
          ? "若画面歌词不合适，仍可点击“选择歌词”加载外部歌词。"
          : "点击“选择歌词”，从真实歌词源中搜索并确认。";
      }
      return;
    }
    stage.classList.remove("has-no-lyrics");
    const lyricElapsed = Math.max(0, state.elapsed + state.lyricOffsetSeconds);
    const foundIndex = findTimedLineIndex(lines, lyricElapsed);
    state.lyricLineIndex = foundIndex;
    if (foundIndex < 0) {
      setLyricSlot($("#lyricCurrent"), null);
      setLyricSlot($("#lyricNext"), null);
      stage.dataset.syncMode = "waiting";
      return;
    }
    const current = lines[foundIndex] || { text: "", time: 0 };
    const activeOnLeft = foundIndex % 2 === 0;
    // Keep the two visual slots rolling independently: A + B, then C + B,
    // then C + D. When the currently sung side finishes, only that side is
    // replaced with the following lyric; the other side stays on screen.
    const leftLine = activeOnLeft
      ? lines[foundIndex] || null
      : lines[foundIndex + 1] || null;
    const rightLine = activeOnLeft
      ? lines[foundIndex + 1] || null
      : lines[foundIndex] || null;
    const sourceWordProgress = exactWordProgress(
      state.lyrics,
      current,
      lyricElapsed
    );
    const progress = sourceWordProgress ?? 100;
    setLyricSlot($("#lyricCurrent"), leftLine, {
      active: activeOnLeft,
      progress: activeOnLeft ? progress : 0
    });
    setLyricSlot($("#lyricNext"), rightLine, {
      active: !activeOnLeft,
      progress: activeOnLeft ? 0 : progress
    });
    stage.dataset.syncMode = sourceWordProgress !== null ? "word" : "line";
  }

  function updatePlayerUi() {
    const safeDuration = Math.max(1, Number(state.duration) || 1);
    const progress = Math.max(0, Math.min(100, (state.elapsed / safeDuration) * 100));
    ["#heroProgress", "#queueProgress", "#playerProgress"].forEach((selector) => {
      const element = $(selector);
      if (element) element.style.width = `${progress}%`;
    });
    ["#heroElapsed", "#queueElapsed", "#playerElapsed"].forEach((selector) => {
      const element = $(selector);
      if (element) element.textContent = formatTime(state.elapsed);
    });
    const symbol = state.playing ? "Ⅱ" : "▶";
    ["#queuePlayButton", "#playerPlayButton"].forEach((selector) => {
      const button = $(selector);
      if (button) {
        button.textContent = symbol;
        button.setAttribute("aria-label", state.playing ? "暂停" : "播放");
      }
    });
    ["#originalModeButton", "#playerOriginalButton"].forEach((selector) => {
      const button = $(selector);
      if (!button) return;
      button.setAttribute("aria-pressed", String(state.originalMode));
      button.style.color = state.originalMode ? "#c2d3ff" : "";
    });
    updateCurrentSongUi();
    updateLyricsUi();
  }

  function activeAudioElement() {
    const song = currentSong();
    if (!song) return null;
    if (state.originalMode || !song.media?.accompaniment) {
      return song.media?.original ? $("#playerOriginalAudio") : null;
    }
    return $("#playerAccompanimentAudio");
  }

  function isVideoClockActive() {
    const video = $("#playerVideo");
    return Boolean(
      video?.getAttribute("src")
      && !video.error
      && !video.paused
      && !video.ended
      && Number.isFinite(video.currentTime)
    );
  }

  function pausePlayerMedia() {
    $("#playerVideo")?.pause();
    $("#playerOriginalAudio")?.pause();
    $("#playerAccompanimentAudio")?.pause();
  }

  function playPlayerMedia() {
    const audio = activeAudioElement();
    const video = $("#playerVideo");
    if (audio?.src) {
      if (Number.isFinite(audio.duration) && state.elapsed > audio.duration) {
        state.elapsed = 0;
      }
      if (Math.abs((audio.currentTime || 0) - state.elapsed) > 0.35) {
        audio.currentTime = state.elapsed;
      }
      audio.play().catch(() => {
        state.playing = false;
        updatePlayerUi();
      });
    }
    if (video?.src) {
      if (Math.abs((video.currentTime || 0) - state.elapsed) > 0.45) {
        video.currentTime = state.elapsed;
      }
      video.play().catch(() => {});
    }
  }

  function setMediaSource(element, source) {
    if (!element) return;
    const next = source || "";
    if ((element.getAttribute("src") || "") === next) return;
    element.pause();
    if (next) element.setAttribute("src", next);
    else element.removeAttribute("src");
    element.load();
  }

  function loadPlayerMedia(song) {
    if (!song) return;
    const signature = `${song.id}:${JSON.stringify(song.media || {})}`;
    if (state.loadedMediaSignature === signature) {
      state.duration = Number(song.durationSeconds || state.duration || 1);
      updatePlayerUi();
      return;
    }
    state.loadedMediaSignature = signature;
    pausePlayerMedia();
    setMediaSource($("#playerOriginalAudio"), song.media?.original);
    setMediaSource($("#playerAccompanimentAudio"), song.media?.accompaniment);
    setMediaSource($("#playerVideo"), song.media?.video);
    const video = $("#playerVideo");
    if (video) {
      video.poster = song.coverUrl || "";
      video.muted = true;
    }
    $("#karaokePlayer")?.classList.toggle("has-video", Boolean(song.media?.video));
    state.duration = Number(song.durationSeconds || state.duration || 1);
    state.elapsed = Math.max(0, Math.min(state.elapsed, state.duration));
    if (!song.media?.accompaniment && song.media?.original) state.originalMode = true;
    updatePlayerUi();
  }

  function togglePlayback() {
    if (isGuestRoom()) return;
    const claimedQueueItem = !state.playing && !state.currentQueueItemId
      ? claimCurrentQueueEntry()
      : null;
    state.playing = !state.playing;
    if (state.playing) playPlayerMedia();
    else pausePlayerMedia();
    updatePlayerUi();
    const song = currentSong();
    showToast(
      state.playing ? "继续播放" : "已暂停",
      `${song?.title || "当前歌曲"} · ${song?.artist || song?.sourceOwner || "本桌"}`
    );
    const queueItemId = state.currentQueueItemId;
    sendPlayerControl(state.playing ? "play" : "pause", {
      songId: song?.id,
      queueItemId,
      singer: state.currentSinger,
      positionSeconds: state.elapsed
    }).then((payload) => {
      if (claimedQueueItem) {
        consumeQueueItemOnLegacyServer(queueItemId, payload);
      }
    });
  }

  function toggleOriginalMode() {
    if (isGuestRoom()) return;
    const song = currentSong();
    if (!song) return;
    const targetOriginal = !state.originalMode;
    const targetSource = targetOriginal
      ? song.media?.original
      : song.media?.accompaniment;
    if (!targetSource) {
      showToast(
        targetOriginal ? "原唱轨尚未就绪" : "伴奏轨尚未就绪",
        "请等待后台完成音轨生成后再切换。",
        "warning"
      );
      return;
    }
    const previous = activeAudioElement();
    const position = Number(previous?.currentTime || state.elapsed || 0);
    previous?.pause();
    state.originalMode = targetOriginal;
    state.elapsed = position;
    const next = activeAudioElement();
    if (next) next.currentTime = position;
    if (state.playing) playPlayerMedia();
    updatePlayerUi();
    const mode = state.originalMode ? "原唱模式" : "伴奏模式";
    showToast(`已切换到${mode}`, "两条本地音轨已在当前时间点对齐");
    sendPlayerControl("mode", { mode: state.originalMode ? "original" : "accompaniment" });
  }

  async function sendPlayerControl(action, extra = {}) {
    if (!state.apiAvailable) return null;
    const requestId = ++playerControlRequestId;
    try {
      const payload = await requestApi(roomApiPath("/player/commands"), {
        method: "POST",
        body: JSON.stringify({ action, ...extra, ...roomCommandFields() })
      });
      if (requestId < lastAppliedPlayerControl) return payload;
      lastAppliedPlayerControl = requestId;
      const playerChanged = applyRoomCommand(payload, {
        syncPlayer: action === "next" || action === "play"
      });
      renderQueue();
      if (playerChanged && !isGuestRoom()) {
        loadPlayerMedia(currentSong());
        loadStoredLyrics(currentSong());
        if (state.playing) playPlayerMedia();
      }
      updatePlayerUi();
      return payload;
    } catch (error) {
      applyRoomConflict(error);
      if (requestId >= lastAppliedPlayerControl) {
        refreshBootstrap({ syncPlayer: true }).catch(() => {});
      }
      return null;
    }
  }

  function consumeQueueItemOnLegacyServer(queueItemId, playerPayload) {
    // 0.5 player commands atomically move the selected entry from pending to
    // singing in SQLite.  This compatibility hook intentionally no longer
    // sends a second DELETE request, which used to race with another display.
    void queueItemId;
    void playerPayload;
  }

  async function deleteLibrarySong(songId) {
    const song = getSong(songId);
    if (!song) return;
    if (!state.apiAvailable) {
      showToast("无法删除歌曲", "曲库服务暂未连接，请恢复连接后重试。", "warning");
      return;
    }
    const confirmed = window.confirm(
      `确定删除《${song.title}》吗？\n这会清理本地视频、音轨、歌词和相关处理记录，且不能恢复。`
    );
    if (!confirmed) return;

    const buttons = $$("[data-delete-song]").filter(
      (button) => button.dataset.deleteSong === songId
    );
    buttons.forEach((button) => {
      button.disabled = true;
      button.textContent = "删除中";
    });
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(songId)}`,
        { method: "DELETE" }
      );
      state.songs = state.songs.filter((item) => item.id !== songId);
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
        button.disabled = false;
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
      button.disabled = true;
      button.textContent = action === "retry" ? "重试中" : "取消中";
    }
    try {
      const payload = await requestApi(
        `/api/jobs/${encodeURIComponent(jobId)}/${action}`,
        { method: "POST", body: JSON.stringify({}) }
      );
      await refreshBootstrap();
      const job = payload.job || {};
      showToast(
        action === "retry" ? "任务已重新排队" : "已请求取消任务",
        action === "retry"
          ? `第 ${Number(job.attempt || 1)} 次构建将从保留的 staging 检查点继续。`
          : (job.status === "cancelled"
            ? "任务已取消；已保留可续下载文件。"
            : "将在当前下载或分块边界安全停止。")
      );
    } catch (error) {
      if (button) {
        button.disabled = false;
        button.textContent = action === "retry" ? "重试" : "取消";
      }
      showToast("任务操作失败", error.message, "warning");
    }
  }

  async function loadStoredLyrics(song, { preserveVisibility = false } = {}) {
    state.lyricsSongId = song?.id || "";
    state.lyrics = null;
    state.lyricLineIndex = -1;
    state.lyricOffsetSeconds = lyricOffsetForSong(song?.id);
    updateLyricOffsetUi();
    if (!preserveVisibility) state.lyricsVisible = false;
    updateLyricsUi();
    if (!song || !state.apiAvailable) return;
    try {
      const payload = await requestApi(
        `/api/songs/${encodeURIComponent(song.id)}/lyrics`
      );
      if (state.lyricsSongId !== song.id) return;
      state.lyrics = payload.lyrics || null;
      if (!preserveVisibility) {
        state.lyricsVisible = Boolean(state.lyrics) && !song.hasEmbeddedLyrics;
      }
      updateLyricsUi();
    } catch {
      if (state.lyricsSongId === song.id) updateLyricsUi();
    }
  }

  function selectSongForPlayer(song, { queueItem = null } = {}) {
    if (!song) return;
    lastHandledMediaEndSongId = "";
    state.currentSongId = song.id;
    state.currentQueueItemId = queueItem?.id || "";
    state.currentSinger = queueItem?.singer || "本桌";
    state.elapsed = 0;
    state.duration = Number(song.durationSeconds || 1);
    state.playing = false;
    state.lyricOffsetSeconds = lyricOffsetForSong(song.id);
    state.originalMode = Boolean(
      song.media?.original && !song.media?.accompaniment
    );
    loadPlayerMedia(song);
    loadStoredLyrics(song);
  }

  function claimCurrentQueueEntry() {
    if (state.currentQueueItemId) return null;
    const item = queueEntryForSong(state.currentSongId);
    if (!item) return null;
    state.currentQueueItemId = item.id;
    state.currentSinger = item.singer || "本桌";
    consumeQueueItemLocally(item.id);
    renderQueue();
    return item;
  }

  function openPlayer() {
    if (isGuestRoom()) {
      showToast("这里是手机点歌端", "演唱画面仅在包厢大屏显示。", "warning");
      return;
    }
    const player = $("#karaokePlayer");
    const song = currentSong();
    if (!state.playing) claimCurrentQueueEntry();
    loadPlayerMedia(song);
    if (state.lyricsSongId !== song?.id) loadStoredLyrics(song);
    player.hidden = false;
    requestAnimationFrame(() => {
      player.classList.add("is-visible");
      revealPlayerControls();
    });
    document.body.style.overflow = "hidden";
    state.playing = true;
    playPlayerMedia();
    updatePlayerUi();
    const queueItemId = state.currentQueueItemId;
    sendPlayerControl("play", {
      songId: song?.id,
      queueItemId,
      singer: state.currentSinger,
      positionSeconds: state.elapsed
    }).then((payload) => {
      consumeQueueItemOnLegacyServer(queueItemId, payload);
    });
  }

  function closePlayer() {
    const player = $("#karaokePlayer");
    clearPlayerControlsAutoHide();
    setPlayerControlsHidden(false);
    player.classList.remove("is-visible");
    window.setTimeout(() => {
      player.hidden = true;
      document.body.style.overflow = "";
    }, 180);
  }

  function playNextSong({ automatic = false } = {}) {
    if (isGuestRoom()) return false;
    const nextEntry = nextPlayableQueueEntry();
    if (!nextEntry) {
      if (automatic) return false;
      showToast("暂无可切换歌曲", "歌单为空，或下一首仍在准备中", "warning");
      return;
    }
    const { item, song } = nextEntry;
    selectSongForPlayer(song, { queueItem: item });
    consumeQueueItemLocally(item.id);
    state.playing = true;
    playPlayerMedia();
    updatePlayerUi();
    const control = {
      songId: song.id,
      queueItemId: item.id,
      singer: item.singer,
      positionSeconds: 0
    };
    if (automatic) {
      sendPlayerControl("next", control).then((payload) => {
        consumeQueueItemOnLegacyServer(item.id, payload);
      });
      return true;
    }
    showToast("已切换下一首", `${song.title} · ${item.singer}`);
    sendPlayerControl("next", control).then((payload) => {
      consumeQueueItemOnLegacyServer(item.id, payload);
    });
    return true;
  }

  function replayCurrentSong() {
    if (isGuestRoom()) return;
    lastHandledMediaEndSongId = "";
    state.elapsed = 0;
    [$("#playerVideo"), $("#playerOriginalAudio"), $("#playerAccompanimentAudio")].forEach((media) => {
      if (media?.src) media.currentTime = 0;
    });
    if (state.playing) playPlayerMedia();
    updatePlayerUi();
    showToast("从头再唱", "时间轴已重新对齐");
    sendPlayerControl("replay");
  }

  function handleActiveMediaEnded(media) {
    const activeAudio = activeAudioElement();
    const video = $("#playerVideo");
    // In the MV player, the picture is the user-visible clock.  Prefer its
    // completion too, so a stalled accompaniment track cannot leave the MV
    // and lyrics on a different timeline.
    const hasUsableVideo = Boolean(video?.getAttribute("src") && !video.error);
    if (hasUsableVideo) {
      if (media !== video) return;
    } else if (activeAudio?.src) {
      if (media !== activeAudio) return;
    } else if (media !== video) {
      return;
    }

    const finishedSongId = state.currentSongId;
    if (!finishedSongId || lastHandledMediaEndSongId === finishedSongId) return;
    lastHandledMediaEndSongId = finishedSongId;

    // Let the browser finish its media event before replacing the current sources.
    window.setTimeout(() => {
      if (state.currentSongId !== finishedSongId) return;
      if (playNextSong({ automatic: true })) return;
      state.playing = false;
      state.elapsed = state.duration;
      pausePlayerMedia();
      updatePlayerUi();
      sendPlayerControl("pause", {
        songId: finishedSongId,
        positionSeconds: state.elapsed
      });
    }, 0);
  }

  function resetImportDialog() {
    state.importResource = null;
    state.importSong = null;
    const button = $("#inspectBvidButton");
    if (button) {
      button.disabled = false;
      button.textContent = "读取片源信息";
      delete button.dataset.importReady;
    }
    $("#importPreview").hidden = true;
    $("#importMetadata").hidden = true;
    $("#importOptions").hidden = true;
  }

  function openImportDialog(source = "", remoteSong = null) {
    if (isGuestRoom()) {
      showToast("手机点歌无需配置片源", "选择歌曲后，系统会自动准备并加入包厢歌单。", "warning");
      return;
    }
    resetImportDialog();
    state.importSong = remoteSong;
    $("#bvidInput").value = source || remoteSong?.bvid || "";
    $("#importTitleInput").value = remoteSong?.cleanTitle || remoteSong?.title || "";
    $("#importArtistInput").value = remoteSong?.artist || "";
    $("#importWithVideo").checked = true;
    $("#importPrepareStems").checked = true;
    $("#importEmbeddedLyrics").checked = false;
    openDialog($("#importDialog"));
    if (source || remoteSong?.bvid) {
      window.setTimeout(inspectBvid, 80);
    } else {
      window.setTimeout(() => $("#bvidInput")?.focus(), 120);
    }
  }

  async function inspectBvid() {
    const input = ($("#bvidInput").value || "").trim();
    if (!input) {
      showToast("请输入 BV 号", "也可以粘贴完整的 Bilibili 视频地址", "warning");
      return;
    }
    const button = $("#inspectBvidButton");
    const preview = $("#importPreview");
    state.importResource = null;
    delete button.dataset.importReady;
    button.disabled = true;
    button.textContent = "正在读取…";
    preview.hidden = false;
    $("#importMetadata").hidden = true;
    $("#importOptions").hidden = true;
    preview.innerHTML = "<span>正在连接 Bilibili 并读取分 P / DASH 档位…</span>";
    try {
      const payload = await requestApi("/api/bilibili/inspect", {
        method: "POST",
        body: JSON.stringify({ source: input, page: 1 })
      });
      state.importResource = payload;
      const suggestedTitle = state.importSong?.cleanTitle
        || state.importSong?.title
        || payload.title
        || payload.bvid;
      $("#importTitleInput").value = suggestedTitle;
      if (!$("#importArtistInput").value) {
        $("#importArtistInput").value = state.importSong?.artist || "";
      }
      preview.innerHTML = `
        <strong>${encode(payload.title)}</strong>
        <span>UP · ${encode(payload.owner)} · ${formatTime(payload.duration)} · ${payload.pages || 1} 个分 P</span>
        <span>${encode(payload.bvid)} · 视频 ${payload.video?.length || 0} 档 · 音频 ${payload.audio?.length || 0} 档</span>
        <span>${encode(payload.bestVideo || "未获取视频档位")} / ${encode(payload.bestAudio || "自动选择音频")}</span>`;
      $("#importMetadata").hidden = false;
      $("#importOptions").hidden = false;
      button.textContent = "确认并开始处理";
      button.dataset.importReady = "true";
      showToast("片源读取成功", "确认后将在后台下载并生成伴奏");
    } catch (error) {
      preview.innerHTML = `<strong>暂时无法读取</strong><span>${encode(error.message)}</span><span>你仍可在本地服务启动后重试。</span>`;
      button.textContent = "重新读取";
      showToast("片源读取失败", error.message, "warning");
    } finally {
      button.disabled = false;
    }
  }

  async function startImport() {
    const resource = state.importResource;
    if (!resource) {
      inspectBvid();
      return;
    }
    const button = $("#inspectBvidButton");
    button.disabled = true;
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
      navigate(payload.song?.ready ? "library" : "tasks");
      await refreshBootstrap();
      if (payload.song?.ready) {
        showToast("歌曲已经在本地曲库", `${payload.song.title} 可直接演唱`);
      } else {
        showToast("真实导入任务已创建", "正在后台缓存 B站视频、音频并生成 KTV 音轨");
      }
    } catch (error) {
      showToast("无法创建导入任务", error.message, "warning");
      button.disabled = false;
      button.textContent = "确认并开始处理";
    }
  }

  function renderLyricCandidates() {
    const container = $("#lyricsCandidates");
    if (!container) return;
    if (!state.lyricCandidates.length) {
      container.innerHTML = `
        <div class="result-empty compact">
          <span>词</span>
          <strong>没有找到可用的同步歌词</strong>
          <small>可调整为“歌曲名 歌手”后重试；视频自带歌词时无需强行叠加。</small>
        </div>`;
      return;
    }
    container.innerHTML = state.lyricCandidates.map((candidate, index) => {
      const syncLabel = lyricTimingLabel(candidate);
      const preview = (candidate.lines || [])
        .slice(0, 2)
        .map((line) => line.text)
        .join(" / ");
      return `
        <article class="lyrics-candidate">
          <div>
            <strong>${encode(candidate.title)} · ${encode(candidate.artist || "未知歌手")}</strong>
            <small>${encode(preview || candidate.album || "已获取歌词文本")}</small>
            <div class="lyrics-candidate-badges">
              <span>${encode(candidate.provider)}</span>
              <span class="${candidate.wordTiming === "source" || candidate.syncType === "word" ? "is-word" : ""}">${syncLabel}</span>
              <span>匹配 ${Math.round(Number(candidate.matchScore || 0) * 100)}%</span>
              ${candidate.preferredForKaraoke ? '<span class="is-recommended">逐字优先</span>' : ""}
              ${candidate.recommended ? '<span class="is-recommended">推荐</span>' : ""}
              ${candidate.hasTranslation ? "<span>含翻译</span>" : ""}
            </div>
          </div>
          <button type="button" data-select-lyric="${index}">使用此歌词</button>
        </article>`;
    }).join("");
  }

  async function searchLyricsForSong() {
    const song = state.lyricSong || currentSong();
    const query = ($("#lyricsSearchInput").value || "").trim();
    if (!song || !query) {
      showToast("请输入歌词关键词", "建议使用“歌曲名 歌手”", "warning");
      return;
    }
    const token = ++state.lyricSearchToken;
    const button = $("#lyricsSearchButton");
    button.disabled = true;
    button.textContent = "搜索中…";
    $("#lyricsSearchStatus").innerHTML = "<i></i><span>正在并行查询 QQ音乐、网易云音乐和 LRCLIB…</span>";
    $("#lyricsCandidates").innerHTML = `
      <div class="search-loading"><div><span></span><strong>正在比对标题、歌手和时长…</strong></div></div>`;
    try {
      const params = new URLSearchParams({
        q: query,
        title: song.title || "",
        artist: song.artist || "",
        duration: String(song.durationSeconds || 0)
      });
      const payload = await requestApi(`/api/lyrics/search?${params}`);
      if (token !== state.lyricSearchToken) return;
      state.lyricCandidates = payload.candidates || [];
      const failedProviders = Object.keys(payload.providerErrors || {});
      $("#lyricsSearchStatus").innerHTML = `
        <i></i><span>找到 ${state.lyricCandidates.length} 个候选；${
          failedProviders.length
            ? `${failedProviders.join("、")} 本次不可用，其他词源仍正常。`
            : "三个词源均已完成。"
        } 真实逐字时间戳会单独标识；普通歌词按完整行切换显示。</span>`;
      renderLyricCandidates();
    } catch (error) {
      if (token !== state.lyricSearchToken) return;
      state.lyricCandidates = [];
      $("#lyricsSearchStatus").innerHTML = `<i></i><span>${encode(error.message)}</span>`;
      renderLyricCandidates();
    } finally {
      if (token === state.lyricSearchToken) {
        button.disabled = false;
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
      button.disabled = true;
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
        button.disabled = false;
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
      showToast("请先粘贴歌词", "支持带行级时间的 LRC 或普通 LRC", "warning");
      return;
    }
    if (button) {
      button.disabled = true;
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
        button.disabled = false;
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
      showToast("请先粘贴逐字 JSON", "需要包含 lines、words、offset 和 duration", "warning");
      return;
    }
    let wordLyrics;
    try {
      wordLyrics = JSON.parse(raw);
    } catch {
      showToast("JSON 格式无效", "请粘贴供应商原始返回对象，不要只粘贴截图", "warning");
      return;
    }
    if (button) {
      button.disabled = true;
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
      showToast("逐字歌词已保存", "ZEGO 数据已转换为真实逐字时间轴");
    } catch (error) {
      if (status) status.textContent = error.message;
      showToast("逐字歌词解析失败", error.message, "warning");
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = "解析并使用";
      }
    }
  }

  function openLyricsDialog(song = currentSong()) {
    if (!song) return;
    if ($("#songDialog")?.open) closeDialog($("#songDialog"));
    state.lyricSong = song;
    state.lyricCandidates = [];
    $("#lyricsDialogTitle").textContent = `为《${song.title}》查找歌词`;
    $("#lyricsSearchInput").value = `${song.title} ${song.artist || ""}`.trim();
    $("#lyricsManualInput").value = "";
    $("#lyricsManualStatus").textContent = "仅使用你有权使用的歌词文件或文本。";
    $$(".lyrics-manual-import").forEach((item) => item.removeAttribute("open"));
    $("#lyricsSearchStatus").innerHTML = song.hasEmbeddedLyrics
      ? "<i></i><span>这个视频已标记为自带歌词；只有需要替换或补充时才选择外部歌词。</span>"
      : "<i></i><span>普通歌词会按完整行切换显示，不再估算逐字进度。</span>";
    $("#lyricsCandidates").innerHTML = "";
    openDialog($("#lyricsDialog"));
    window.setTimeout(searchLyricsForSong, 80);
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

  function bindNavigation() {
    document.addEventListener("click", (event) => {
      const target = event.target.closest("[data-view-target]");
      if (target) {
        navigate(target.dataset.viewTarget, { focusSearch: target.dataset.viewTarget === "search" });
      }
    });

    $("#mobileMenuButton")?.addEventListener("click", () => {
      const isOpen = $("#appShell")?.classList.contains("is-menu-open") ?? false;
      setMobileMenu(!isOpen);
    });
    $("#mobileDrawerBackdrop")?.addEventListener("click", closeMobileDrawers);
    if (typeof mobileDrawerMedia.addEventListener === "function") {
      mobileDrawerMedia.addEventListener("change", syncMobileDrawers);
    } else {
      mobileDrawerMedia.addListener(syncMobileDrawers);
    }

    $("#sourceStatusButton")?.addEventListener("click", () => {
      navigate("settings");
      $$(".settings-menu button").forEach((item) => {
        item.classList.toggle("is-active", item.dataset.settingTarget === "source");
      });
      $$(".settings-panel").forEach((panel) => {
        panel.classList.toggle("is-active", panel.dataset.settingPanel === "source");
      });
      refreshBilibiliLoginStatus({ quiet: true }).catch(() => {});
    });
  }

  function bindSongInteractions() {
    document.addEventListener("click", (event) => {
      const librarySort = event.target.closest("[data-library-sort]");
      if (librarySort) {
        event.preventDefault();
        state.librarySort = librarySort.dataset.librarySort || "recent";
        state.libraryPage = 1;
        $$('[data-library-sort]').forEach((button) => {
          const active = button === librarySort;
          button.classList.toggle("is-active", active);
          button.setAttribute("aria-pressed", String(active));
        });
        renderLibrary();
        return;
      }
      const libraryPage = event.target.closest("[data-library-page]");
      if (libraryPage && !libraryPage.disabled) {
        event.preventDefault();
        const nextPage = Number(libraryPage.dataset.libraryPage);
        if (Number.isFinite(nextPage) && nextPage > 0) {
          state.libraryPage = nextPage;
          renderLibrary();
          $("#libraryTitle")?.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        return;
      }
      const jobAction = event.target.closest("[data-job-action]");
      if (jobAction) {
        event.preventDefault();
        event.stopPropagation();
        manageImportJob(
          jobAction.dataset.jobId,
          jobAction.dataset.jobAction
        );
        return;
      }
      const deleteSong = event.target.closest("[data-delete-song]");
      if (deleteSong) {
        event.preventDefault();
        event.stopPropagation();
        deleteLibrarySong(deleteSong.dataset.deleteSong);
        return;
      }
      const remoteAddButton = event.target.closest("[data-add-remote]");
      if (remoteAddButton) {
        event.stopPropagation();
        const song = getRemoteSong(remoteAddButton.dataset.addRemote);
        if (song) openSongDialog(song);
        return;
      }
      const importButton = event.target.closest("[data-import-source]");
      if (importButton) {
        event.stopPropagation();
        const song = state.remoteSongs.find(
          (item) => item.bvid === importButton.dataset.importSource
        );
        if (isGuestRoom() && song) {
          openSongDialog(song);
          return;
        }
        openImportDialog(importButton.dataset.importSource, song || null);
        return;
      }
      const addButton = event.target.closest("[data-add-song]");
      if (addButton) {
        event.stopPropagation();
        openSongDialog(addButton.dataset.addSong);
        return;
      }
      const card = event.target.closest("[data-song-card]");
      if (card) openSongDialog(card.dataset.songCard);

      const remoteCard = event.target.closest("[data-remote-song]");
      if (remoteCard) {
        const song = getRemoteSong(remoteCard.dataset.remoteSong);
        if (song) openSongDialog(song);
        return;
      }

      const remove = event.target.closest("[data-remove-queue]");
      if (remove) removeQueueItem(remove.dataset.removeQueue);

      const move = event.target.closest("[data-move-queue]");
      if (move) moveQueueItem(move.dataset.moveQueue);

      const artist = event.target.closest("[data-artist]");
      if (artist) {
        navigate("search", { focusSearch: true });
        $("#pageSearchInput").value = artist.dataset.artist;
        renderSearchResults();
        scheduleBilibiliSearch({ immediate: true });
      }

      const query = event.target.closest("[data-query]");
      if (query) {
        $("#pageSearchInput").value = query.dataset.query;
        renderSearchResults();
        scheduleBilibiliSearch({ immediate: true });
      }

      const mood = event.target.closest("[data-search-preset]");
      if (mood) {
        navigate("search", { focusSearch: true });
        $("#pageSearchInput").value = mood.dataset.searchPreset;
        renderSearchResults();
        scheduleBilibiliSearch({ immediate: true });
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.target.closest?.("button, input, textarea, select")) return;
      const card = event.target.closest?.("[data-song-card]");
      if (card && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        openSongDialog(card.dataset.songCard);
      }
    });

    $("#confirmAddSongButton")?.addEventListener("click", addSelectedSong);
    $("#startSongButton")?.addEventListener("click", () => {
      if (isGuestRoom()) return;
      const song = state.selectedSong;
      if (!song?.ready) return;
      const queueItem = queueEntryForSong(song.id);
      selectSongForPlayer(song, { queueItem });
      if (queueItem) consumeQueueItemLocally(queueItem.id);
      closeDialog($("#songDialog"));
      openPlayer();
    });
    $("#openLyricsButton")?.addEventListener("click", () => {
      openLyricsDialog(state.selectedSong || currentSong());
    });
    $("#singerNameInput")?.addEventListener("keydown", (event) => {
      if (event.key === "Enter") addSelectedSong();
    });
  }

  function bindSearch() {
    $("#globalSearch")?.addEventListener("input", (event) => {
      const value = event.target.value;
      navigate("search");
      $("#pageSearchInput").value = value;
      renderSearchResults();
      scheduleBilibiliSearch();
    });

    $("#pageSearchInput")?.addEventListener("input", (event) => {
      if ($("#globalSearch")) $("#globalSearch").value = event.target.value;
      renderSearchResults();
      scheduleBilibiliSearch();
    });
    $("#pageSearchInput")?.addEventListener("keydown", (event) => {
      if (event.key === "Enter") scheduleBilibiliSearch({ immediate: true });
    });
    $("#pageSearchClear")?.addEventListener("click", () => {
      $("#pageSearchInput").value = "";
      if ($("#globalSearch")) $("#globalSearch").value = "";
      $("#pageSearchInput").focus();
      clearTimeout(remoteSearchTimer);
      state.searchRequestToken += 1;
      state.remoteSongs = [];
      state.remoteTotal = 0;
      state.searchLoading = false;
      state.searchError = "";
      setSearchConnection("", "输入至少 2 个字，开始搜索 B站");
      renderSearchResults();
    });

    $$(".filter-button[data-ready-filter]").forEach((button) => {
      button.addEventListener("click", () => {
        state.readyFilter = button.dataset.readyFilter;
        $$(".filter-button[data-ready-filter]").forEach((item) => item.classList.toggle("is-active", item === button));
        renderSearchResults();
      });
    });

    $$(".category-tab").forEach((button) => {
      button.addEventListener("click", () => {
        state.activeCategory = button.dataset.category;
        $$(".category-tab").forEach((item) => {
          const active = item === button;
          item.classList.toggle("is-active", active);
          item.setAttribute("aria-selected", String(active));
        });
        renderRecommended();
      });
    });

    document.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        $("#globalSearch")?.focus();
      }
    });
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
        if (outside) closeDialog(dialog);
      });
      dialog.addEventListener("close", () => {
        if (dialog.id === "bilibiliLoginDialog" && bilibiliLoginActive) {
          stopBilibiliLoginPolling({ cancel: true }).catch(() => {});
        }
      });
    });

    ["#openJoinButton", "#inviteRoomButton", "#roomButton", "#showJoinCodeButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", () => {
        updateJoinDialog();
        openDialog($("#joinDialog"));
      });
    });

    ["#importBvidButton", "#newImportButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", () => openImportDialog());
    });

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
    $("#bilibiliLoginCancelButton")?.addEventListener("click", () => {
      closeDialog($("#bilibiliLoginDialog"));
    });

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
        showToast("局域网地址", joinUrl);
      }
    });
  }

  function bindPlayer() {
    const player = $("#karaokePlayer");
    const notePlayerInteraction = () => revealPlayerControls();
    ["pointerdown", "pointermove", "touchstart", "focusin", "click"].forEach((eventName) => {
      player?.addEventListener(eventName, notePlayerInteraction, { passive: true });
    });

    const video = $("#playerVideo");
    video?.addEventListener("loadeddata", () => {
      $("#karaokePlayer").classList.add("has-video");
      if (Math.abs((video.currentTime || 0) - state.elapsed) > 0.35) {
        video.currentTime = state.elapsed;
      }
      if (state.playing) video.play().catch(() => {});
    });
    video?.addEventListener("timeupdate", () => {
      if (!isVideoClockActive()) return;
      if (!Number.isFinite(video.currentTime)) return;
      state.elapsed = video.currentTime;
      state.duration = Number.isFinite(video.duration) && video.duration > 0
        ? video.duration
        : state.duration;
      const audio = activeAudioElement();
      if (audio?.src && Math.abs((audio.currentTime || 0) - state.elapsed) > 0.32) {
        audio.currentTime = state.elapsed;
      }
      updatePlayerUi();
    });
    video?.addEventListener("ended", () => handleActiveMediaEnded(video));
    video?.addEventListener("error", () => {
      $("#karaokePlayer").classList.remove("has-video");
    });
    ["#playerOriginalAudio", "#playerAccompanimentAudio"].forEach((selector) => {
      const audio = $(selector);
      audio?.addEventListener("loadedmetadata", () => {
        if (audio !== activeAudioElement()) return;
        if (Number.isFinite(audio.duration) && audio.duration > 0) {
          state.duration = audio.duration;
        }
        if (Math.abs((audio.currentTime || 0) - state.elapsed) > 0.35) {
          audio.currentTime = Math.min(state.elapsed, audio.duration || state.elapsed);
        }
        updatePlayerUi();
      });
      audio?.addEventListener("timeupdate", () => {
        if (audio !== activeAudioElement() || !Number.isFinite(audio.currentTime)) return;
        // When an MV is actually moving, use its clock for the lyric timeline.
        // Falling back to audio keeps audio-only songs working as before.
        if (isVideoClockActive()) return;
        state.elapsed = audio.currentTime;
        if (Number.isFinite(audio.duration) && audio.duration > 0) {
          state.duration = audio.duration;
        }
        if (video?.src && Math.abs((video.currentTime || 0) - state.elapsed) > 0.32) {
          video.currentTime = state.elapsed;
        }
        updatePlayerUi();
      });
      audio?.addEventListener("ended", () => {
        handleActiveMediaEnded(audio);
      });
      audio?.addEventListener("error", () => {
        if (audio !== activeAudioElement() || !audio.getAttribute("src")) return;
        if (isVideoClockActive()) {
          showToast(
            "伴奏轨不可用",
            "MV 正在继续播放，歌词将按 MV 时间轴继续同步。",
            "warning"
          );
          return;
        }
        state.playing = false;
        updatePlayerUi();
        showToast("本地音轨无法播放", "请在任务页确认缓存文件是否完整。", "warning");
      });
    });
    ["#openPlayerButton", "#openPlayerWideButton", "#mobilePlayerButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", openPlayer);
    });
    $("#closePlayerButton")?.addEventListener("click", closePlayer);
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
      $(selector)?.addEventListener("click", playNextSong);
    });
    ["#replayButton", "#playerReplayButton"].forEach((selector) => {
      $(selector)?.addEventListener("click", replayCurrentSong);
    });
    const volume = $(".player-volume input");
    volume?.addEventListener("input", () => {
      const value = Number(volume.value) / 100;
      $("#playerOriginalAudio").volume = value;
      $("#playerAccompanimentAudio").volume = value;
    });
    $("#clearQueueButton")?.addEventListener("click", clearQueue);
    $("#mobileQueueButton")?.addEventListener("click", () => setMobileQueue(true));
    $("#guestQueueButton")?.addEventListener("click", () => setMobileQueue(true));
    $("#queueCloseButton")?.addEventListener("click", () => setMobileQueue(false));

    document.addEventListener("keydown", (event) => {
      if (isGuestRoom()) {
        if (event.key === "Escape" && document.body.classList.contains("has-mobile-drawer")) {
          closeMobileDrawers();
        }
        return;
      }
      if (!$("#karaokePlayer").hidden) revealPlayerControls();
      if (event.key === "Escape") {
        const drawerOpen = document.body.classList.contains("has-mobile-drawer");
        if (drawerOpen) {
          closeMobileDrawers();
        } else if (!$("#karaokePlayer").hidden) {
          closePlayer();
        }
      }
      if (event.code === "Space" && !["INPUT", "TEXTAREA", "BUTTON"].includes(document.activeElement?.tagName)) {
        event.preventDefault();
        togglePlayback();
      }
    });

    window.setInterval(() => {
      if (!state.playing || activeAudioElement()?.src || video?.src) return;
      state.elapsed += 1;
      if (state.elapsed >= state.duration) state.elapsed = 0;
      updatePlayerUi();
    }, 1000);
  }

  function bindSettings() {
    $$(".settings-menu button").forEach((button) => {
      button.addEventListener("click", () => {
        $$(".settings-menu button").forEach((item) => item.classList.toggle("is-active", item === button));
        $$(".settings-panel").forEach((panel) => {
          panel.classList.toggle("is-active", panel.dataset.settingPanel === button.dataset.settingTarget);
        });
        if (button.dataset.settingTarget === "source") {
          refreshBilibiliLoginStatus({ quiet: true }).catch(() => {});
        } else if (button.dataset.settingTarget === "storage") {
          loadStorageVolumes({ quiet: true }).catch(() => {});
        }
      });
    });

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

    const maxVideoHeight = $("#maxVideoHeightSelect");
    if (maxVideoHeight) {
      maxVideoHeight.value = String(activeMaxVideoHeight());
      maxVideoHeight.addEventListener("change", () => {
        const value = Number(maxVideoHeight.value);
        state.maxVideoHeight = [480, 720, 1080].includes(value) ? value : 1080;
        try {
          localStorage.setItem(VIDEO_HEIGHT_STORAGE_KEY, String(state.maxVideoHeight));
        } catch {
          // 浏览器禁止本地存储时，本次页面会话仍保留这个选择。
        }
        showSavedState();
      });
    }

    $$(".switch").forEach((button) => {
      button.addEventListener("click", () => {
        const enabled = !button.classList.contains("is-on");
        button.classList.toggle("is-on", enabled);
        button.setAttribute("aria-checked", String(enabled));
        showSavedState();
      });
    });

    $$(".segmented-control button").forEach((button) => {
      button.addEventListener("click", () => {
        $$("button", button.parentElement).forEach((item) => item.classList.toggle("is-active", item === button));
        showSavedState();
      });
    });

    $$('input[type="range"]').forEach((input) => {
      input.addEventListener("input", () => {
        const output = input.parentElement?.querySelector("output") || input.closest(".setting-row")?.querySelector("output");
        if (!output) return;
        const suffix = input.id === "crossfadeRange" ? " ms" : input.closest(".player-volume") ? "" : "%";
        output.textContent = `${input.value}${suffix}`;
        showSavedState();
      });
    });
  }

  let saveTimer;
  function showSavedState() {
    const element = $("#saveState");
    if (!element) return;
    element.innerHTML = "<i></i> 正在保存…";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      element.innerHTML = "<i></i> 设置已保存";
    }, 650);
  }

  function bindMisc() {
    $("#queueHistoryButton")?.addEventListener("click", () => showToast("已唱记录", "今晚已经唱完 7 首歌"));
    document.addEventListener("error", (event) => {
      const image = event.target;
      if (!(image instanceof HTMLImageElement)) return;
      if (image.classList.contains("song-cover-image")) {
        const container = image.parentElement;
        container?.classList.remove("has-image");
        container?.querySelector(".song-cover-overlay")?.remove();
        image.remove();
      } else if (image.classList.contains("artist-portrait-image")) {
        image.remove();
      }
    }, true);
    $$("[data-artist-initial]").forEach((button) => {
      button.addEventListener("click", () => {
        state.activeArtistInitial = button.dataset.artistInitial;
        $$("[data-artist-initial]").forEach((item) => {
          const active = item === button;
          item.classList.toggle("is-active", active);
          if (active) {
            item.setAttribute("aria-current", "true");
          } else {
            item.removeAttribute("aria-current");
          }
        });
        renderArtists();
      });
    });
  }

  function startTaskPolling() {
    window.setInterval(() => {
      if (
        document.hidden
        || !state.apiAvailable
        || !state.tasks.some(
          (task) => String(task.id).startsWith("job-")
            && ["waiting", "running"].includes(task.status)
        )
      ) {
        return;
      }
      refreshBootstrap().catch(() => {});
    }, 2400);
  }

  function startRoomPolling() {
    window.setInterval(() => {
      if (
        document.hidden
        || !state.apiAvailable
        || roomSocket?.readyState === WebSocket.OPEN
      ) return;
      refreshBootstrap().catch(() => {});
    }, 5000);
  }

  function configureGuestRoom() {
    if (!window.location.pathname.startsWith("/room/")) return;
    document.body.classList.add("is-room-guest");
    state.readyFilter = "all";
    $$(".filter-button[data-ready-filter]").forEach((button) => {
      button.classList.toggle("is-active", button.dataset.readyFilter === "all");
    });
    navigate("search");
    syncMobileDrawers();
  }

  function init() {
    configureTvRemoteNavigation();
    bindNavigation();
    bindSongInteractions();
    bindSearch();
    bindDialogs();
    bindPlayer();
    bindSettings();
    bindMisc();
    syncMobileDrawers();
    updateLyricOffsetUi();
    configureGuestRoom();
    renderBilibiliAuth();
    bootstrap();
    startTaskPolling();
    startRoomPolling();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
