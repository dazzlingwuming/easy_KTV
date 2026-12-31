// Offline UI smoke test. Use an installed playwright-core and optionally CHROME_PATH.
// Run with node tools/check-ui.js. Set LEGACY=1 to run all views on the Chrome 58 bundles.
// All requests are intercepted in memory, including player commands and room snapshots.
"use strict";
const { chromium } = require("playwright-core");
const path = require("node:path");
const assert = require("node:assert/strict");
const sizes = [[960,540],[1280,720],[1920,1080],[390,844],[844,390],[768,1024]];
const songs = Array.from({length: 48}, (_, i) => ({
  id: "test-" + i, title: "测试歌曲 " + (i + 1) + (i === 1 ? "很长的歌名".repeat(12) : ""),
  artist: "歌手 " + (i % 6), durationSeconds: 192, ready: true,
  media: { original: "/test-a", accompaniment: "/test-b" }
}));
function room(empty) {
  const orders = songs.slice(1,23).map((song, i) => ({
    id: "entry-" + i, songId: song.id, singer: "演唱人", status: "pending", isOwn: i === 1
  }));
  return {
    revision: 1, session: {role: "host"}, room: {id: "03"},
    songs: empty ? [] : songs, queue: empty ? [] : orders,
    player: empty ? {status: "paused",songId: ""} : {
      status: "paused",songId: songs[0].id, singer: "演唱人",queueItemId:"current",positionSeconds: 1
    },
    history: empty ? [] : orders.map(row => ({...row,status:"finished"})),
    ranking: empty ? [] : orders.map((row,i) => ({songId:row.songId,count:5-i})),
    tasks: empty ? [] : [{id:"job-1",songId:"test-2",status:"failed",canRetry:true},
      {id:"job-2",songId:"test-3",status:"running",progress:23,canCancel:true}],
    storage: {totalBytes:1e10,freeBytes:3e9}
  };
}

function installBridge() {
  delete window.WebSocket;
  if (location.search === "?web") {
    localStorage.clear();
    Object.defineProperty(navigator,"deviceMemory",{value:2});
    return;
  }
  window.calls = [];
  window.KtvNativePlayer = {
    getCapabilities: () => JSON.stringify({pitch:true,tempo:true,video:true,version:1}),
    load: json => { window.loaded = JSON.parse(json); },
    play() {}, pause() {}, setMode() {}, setVideoVisible() {}, unload() {},
    seekTo(ms) { window.calls.push(["seek",ms]); },
    setPitch(n) { window.calls.push(["pitch",n]); },
    setVolume(n) { window.calls.push(["volume",n]); },
    setTempo(n) { window.calls.push(["tempo",n]); }
  };
}

function audit() {
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden" &&
    (el.matches("summary") || !el.closest("details:not([open])"));

  const issue = new Set();
  function luminance(rgb) {
    const parts = rgb.match(/[\d.]+/g).slice(0,3).map(v => v/255).map(c =>
      c <= .04045 ? c/12.92 : Math.pow((c+.055)/1.055,2.4));
    return parts[0]*.2126 + parts[1]*.7152 + parts[2]*.0722;
  }
  function contrast(el) {
    let bg;
    for (let node = el; node; node = node.parentElement) {
      bg = getComputedStyle(node).backgroundColor;
      if (!bg.startsWith("rgba")) break;
    }
    const fg = getComputedStyle(el).color;
    const a = luminance(bg), b = luminance(fg);
    return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
  }

  const root = document.activeElement.closest("dialog") ||
    document.querySelector("#karaokePlayer:not([hidden])") || document.getElementById("appShell");
  const name = el => el.id || el.dataset.key || el.className || el.innerText.slice(0,16);
  if (document.documentElement.scrollWidth > innerWidth) issue.add("document width");
  for (const el of root.querySelectorAll("*")) {
    if (!visible(el) || !(el instanceof HTMLElement)) continue;
    if (([...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) || el.matches("input,textarea")) && contrast(el) < 4.5)
      issue.add("contrast " + name(el) + " " + contrast(el).toFixed(2));
    if (el.matches(".song-copy strong,#nowTitle,#playerSongLabel,.player-next-meta strong") && parseFloat(getComputedStyle(el).fontSize) < 17)
      issue.add("title " + name(el));
    if (parseFloat(getComputedStyle(el).fontSize) < (innerWidth >= 900 ? 15 : 12)) issue.add("small " + name(el));
    if (el.clientWidth && el.scrollWidth > el.clientWidth + 1 &&
        !el.matches("input,textarea,.lyric-fill,.lyric-mask") && getComputedStyle(el).textOverflow !== "ellipsis") issue.add("wide " + name(el));
    if (el.matches("button,input,select,summary") && !el.disabled) {
      const r = el.getBoundingClientRect(), min = innerWidth >= 900 && innerHeight >= 500 ? 48 : 44;
      if (r.width < min || r.height < min) issue.add("target " + name(el));
    }
  }
  const buttons = [...root.querySelectorAll("button,input,select,textarea,summary")]
    .filter(el => visible(el) && !el.disabled && !el.closest("[inert]"));
  for (let i=0; i<buttons.length; i++) {
    const a = buttons[i].getBoundingClientRect();
    for (const other of buttons.slice(i+1)) {
      if (buttons[i].closest("main,aside,footer,dialog") !== other.closest("main,aside,footer,dialog")) continue;
      const b = other.getBoundingClientRect();
      if (Math.min(a.bottom,b.bottom) - Math.max(a.top,b.top) > 1 &&
          Math.min(a.right,b.right) - Math.max(a.left,b.left) > 1) issue.add("overlap " + name(buttons[i]) + " " + name(other));
    }
  }
  const scroll = [root,...root.querySelectorAll("*")].filter(e => e.scrollHeight > e.clientHeight)
    .map(el => [el,el.scrollTop]);
  const focus = document.activeElement;
  const visited = new Set();
  const pending = [buttons.includes(focus) ? focus : buttons[0]];
  while (pending.length) {
    const el = pending.shift();
    if (!el || visited.has(el)) continue;
    visited.add(el);
    for (const key of ["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"]) {
      el.focus();
      const value = el.value;
      el.dispatchEvent(new KeyboardEvent("keydown",{key,bubbles:true,cancelable:true}));
      const dest = document.activeElement;
      if (el.type === "range") {
        el.value = value;
        el.dispatchEvent(new Event("input"));
      }
      if (buttons.includes(dest) && !visited.has(dest)) pending.push(dest);
      if (dest !== el && buttons.includes(dest)) {
        const rect = dest.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.left + rect.width/2, rect.top + rect.height/2);
        if (!dest.contains(hit)) issue.add("covered " + name(dest));
        if (rect.top < -1 || rect.bottom > innerHeight+1 || rect.left < -1 || rect.right > innerWidth+1)
          issue.add("offscreen " + name(dest));
        const area = dest.closest("[data-region],dialog");
        if (area) {
          const outer = area.getBoundingClientRect();
          if (rect.top < outer.top-1 || rect.bottom > outer.bottom+1) issue.add("clipped " + name(dest));
        }
      }
    }
  }
  for (const button of buttons) if (!visited.has(button)) issue.add("unreachable " + name(button));
  focus.focus();
  for (const [el,y] of scroll) el.scrollTop = y;
  return [...issue];
}

async function main() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || process.env.CHROMIUM,args:["--disable-background-networking"]});
  let checked = 0, errors = 0;
  try {
    const page = await browser.newPage({reducedMotion:"reduce"});
    page.setDefaultTimeout(3000);
    page.on("pageerror", err => { console.error(err.stack); errors++; });
    await page.addInitScript(installBridge);
    let snapshot = room(true);
    let offline = false, searchFailure = false, legacy = Boolean(process.env.LEGACY);
    const commands = [];
    // A few seconds of PCM silence exercise the actual HTML media elements
    // without an external server, codec dependencies or any song assets.
    const silence = Buffer.alloc(44 + 16000 * 12);
    silence.write("RIFF",0);
    silence.writeUInt32LE(silence.length - 8,4);
    silence.write("WAVEfmt ",8);
    silence.writeUInt32LE(16,16);
    silence.writeUInt16LE(1,20);
    silence.writeUInt16LE(1,22);
    silence.writeUInt32LE(8000,24);
    silence.writeUInt32LE(16000,28);
    silence.writeUInt16LE(2,32);
    silence.writeUInt16LE(16,34);
    silence.write("data",36);
    silence.writeUInt32LE(silence.length - 44,40);
    await page.route("**/*", async route => {
      const request = route.request(), url = new URL(request.url());
      const p = url.pathname;
      const json = value => route.fulfill({json:value});
      if (url.hostname !== "ui.test") return route.abort();
      if (p === "/" || p.startsWith("/room/") || /^\/(?:app|player-engine|compat|styles)(?:\.legacy)?\.(css|js)$/.test(p)) {
        let file = p === "/" || p.startsWith("/room/") ? "index.html" : p.slice(1);
        if (legacy && /^(app|player-engine)\.js$/.test(file)) file = file.replace(".js",".legacy.js");
        return route.fulfill({path:path.resolve(__dirname,"../web",file)});
      }
      if (offline) return route.abort();
      if (p === "/test-a" || p === "/test-b")
        return route.fulfill({contentType:"audio/wav",body:silence});
      if (p.endsWith("/snapshot")) return json(snapshot);
      if (p.endsWith("/player/commands")) {
        const data = request.postDataJSON();
        commands.push(data);
        if (data.action === "stop" || data.action === "finish") snapshot.player = {status:"paused",songId:""};
        else if (["play","pause","next"].includes(data.action)) {
          snapshot.player = {...snapshot.player,...data,status:data.action === "pause" ? "paused" : "playing"};
          snapshot.queue = snapshot.queue.filter(entry => entry.id !== data.queueItemId);
        }
        return json(snapshot);
      }
      if (p.endsWith("/lyrics")) return json({lyrics:{lines:[
        {time:0,text:"第一行测试文字"}, {time:4,text:"第二行测试文字"},{time:20,text:"这是一行比较长的测试文字用于确认在小屏幕上也能完整显示"}]}});

      if (p.endsWith("/login/start")) return json({state:"waiting_scan"});
      if (p.endsWith("/login/poll")) return json({state:"waiting"});
      if (p.endsWith("/inspect")) return json({title:"导入测试", owner:"用户", bvid:"test", duration:60});
      if (p.endsWith("/lyrics/search")) return json({candidates:[{title:"测试",artist:"演唱人",lines:[]}]});
      if (p.endsWith("/imports")) return json({song:songs[0]});
      if (p.endsWith("/queue") && request.method() === "POST") {
        const data = request.postDataJSON();
        snapshot.queue.push({id:"order",songId:data.songId,singer:data.singer,isOwn:true});
        return json(snapshot);
      }
      if (p.endsWith("/search") && searchFailure) return route.fulfill({status:503,json:{error:"offline"}});
      if (p.endsWith("/search")) return json({results:[{id:"remote",title:"在线搜索结果",remote:true,bvid:"test"}]});
      if (p === "/api/room") return json({joinUrl:"http://ui.test/room/03"});
      if (p.endsWith(".svg")) return route.fulfill({contentType:"image/svg+xml",
        body:'<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144"></svg>'});
      if (p.endsWith("/volumes")) return json({supportsSelection:true,volumes:[
        {id:"usb",removable:true,mounted:true,writable:true,displayName:"外置硬盘"}]});
      if (p.includes("/queue/")) {
        const id = p.split("/").pop();
        const item = snapshot.queue.find(entry => entry.id === id);
        snapshot.queue = snapshot.queue.filter(entry => entry !== item);
        if (request.method() === "PATCH") snapshot.queue.unshift(item);
        return json(snapshot);
      }
      return json({});
    });
    const click = selector => page.locator(selector+":visible").first().click();
    const key = name => page.keyboard.press(name);
    const activeId = () => page.evaluate(() => document.activeElement.id);
    for (const [width,height] of sizes) {
      await page.setViewportSize({width,height});
      const check = async view => {
        const issues = await page.evaluate(audit);
        checked++;
        if (issues.length) { errors++; console.error(width,view,issues.length,issues.slice(0,6)); }
        if (process.env.UI_SHOTS && ["first","library","player","settings","queue","history"].includes(view)) {
          await page.screenshot({path:path.join(process.env.UI_SHOTS,width+"-"+view+".png")});
        }
      };
      snapshot = room(true);
      await page.goto("http://ui.test/");
      await page.waitForSelector("#homeLists button");
      await check("first");
      await click("#openJoinButton");
      await check("QR");
      await key("Escape");
      assert.equal(await activeId(),"openJoinButton");
      await click("#homeLists [data-search]");
      await page.waitForSelector("[data-order]");
      await check("results");
      await click("#searchResults [data-song]");
      await check("download");
      await key("Enter");
      await page.waitForSelector("#songDialog",{state:"hidden"});
      assert.equal(snapshot.queue[0].songId,songs[0].id);
      searchFailure = true;
      await click("#pageSearchButton");
      await page.waitForFunction(() => document.querySelector("#searchConnection").textContent.includes("失败"));
      await check("search error");
      searchFailure = false;
      await click('[data-view-target="library"]');
      await check("empty");
      snapshot = room(false);
      await page.reload();
      await page.waitForSelector("#homeLists [data-song]");
      await check("history");
      await click('[data-view-target="charts"]');
      await check("ranking");
      await click('[data-view-target="library"]');
      await check("library");
      await click("#libraryList [data-song]");
      await check("song");
      await click("#openLyricsButton");
      await check("lyrics");
      await key("Escape");
      assert.equal(await activeId(),"openLyricsButton");
      await key("Escape");
      await click("#importBvidButton");
      await check("import");
      await page.fill("#bvidInput","test");
      await click("#inspectBvidButton");
      await page.waitForSelector("#importOptions");
      await check("import details");
      await key("Escape");
      await page.locator("#libraryList [data-delete-song]").nth(4).click();
      await page.waitForSelector("#confirmDialog[open]");
      await check("confirm");
      await key("Escape");
      await click('[data-view-target="home"]');
      await click('[data-view-target="artists"]');
      await check("artists");
      await click("#artistGrid [data-search]");
      await check("artist");
      await key("Escape");
      await click('[data-view-target="settings"]');
      await page.waitForSelector("[data-storage-action]");
      await check("settings");
      for (const theme of ["night","peach","ocean","auto","fresh"]) {
        await click('[data-palette="'+theme+'"]');
        await check(theme);
      }
      await click('[data-lite-choice="off"]');
      assert.equal(await page.evaluate(() => document.documentElement.classList.contains("lite")),false);
      await click('[data-lite-choice="auto"]');
      assert.equal(await page.evaluate(() => document.documentElement.classList.contains("lite")),true);
      await click("#bilibiliLoginButton");
      await page.waitForSelector("#bilibiliLoginDialog[open]");
      await check("login");
      await key("Escape");
      await click('[data-view-target="queue"]');
      await check("queue");
      await click("#clearQueueButton");
      await check("clear confirmation");
      await key("Escape");
      assert.equal(await activeId(),"clearQueueButton");
      assert.equal(snapshot.queue.length,22);
      await click('[data-priority="entry-1"]');
      await page.waitForFunction(() => document.querySelector("[data-sing]").dataset.sing === "entry-1");
      assert.equal(await page.evaluate(() => document.activeElement.dataset.priority),"entry-1");
      await click('[data-remove="entry-2"]');
      await page.waitForSelector('[data-remove="entry-2"]',{state:"detached"});
      assert.notEqual(await page.evaluate(() => document.activeElement.tagName),"BODY");
      await click("#openPlayerButton");
      await page.waitForSelector("#lyricCurrent span");
      await check("player");
      await click("#playerOriginalButton");
      if (width >= 900) assert(await page.locator("#lyricCurrent").evaluate(el => parseFloat(getComputedStyle(el).fontSize)>=40));
      for (const adj of ["pitch","tempo","lyrics","volume"]) {
        await click({pitch:"#playerPitchButton",tempo:"#playerTempoButton",lyrics:"#playerOffsetButton",volume:"#playerVolumeButton"}[adj]);
        await check(adj);
        if (adj === "pitch") {
          await click("#playerPitchUp");
          assert.equal(await page.textContent("#pitchLabel"),"+1 半音");
          await click("#playerPitchDown");
        }
        if (adj === "tempo" || adj === "volume") {
          await key("ArrowRight");
          assert.equal(await page.textContent(adj === "tempo" ? "#tempoLabel" : ".player-volume output"),adj === "tempo" ? "105%" : "83%");
          await key("ArrowLeft");
        }
        if (adj === "lyrics") {
          await click("#playerLyricsPicker");
          await check("player lyrics");
          await key("Escape");
          assert.equal(await activeId(),"playerLyricsPicker");
        }
        await key("Escape");
      }
      await page.evaluate(() => window.__ktvNativePlayerEvent({type:"position",loadId:window.loaded.loadId,positionMs:20000,playing:true}));
      await page.waitForFunction(() => document.querySelector("#lyricCurrent span").textContent.length > 15);
      await check("long lyrics");
      await page.evaluate(() => window.__ktvNativePlayerEvent({type:"position",loadId:window.loaded.loadId,positionMs:1000,playing:false}));
      await key("Escape");
      assert(await page.locator("#karaokePlayer").evaluate(el => el.classList.contains("is-controls-hidden")));
      await key("ArrowRight");
      assert.equal(await page.evaluate(() => window.calls.filter(c => c[0]==="seek").pop()[1]),6000);
      await key("ArrowLeft");
      assert.equal(await page.evaluate(() => window.calls.filter(c => c[0]==="seek").pop()[1]),1000);
      await key("Enter");
      assert.equal(await activeId(),"playerPlayButton");
      await key("Escape"); await key("Escape");
      assert.equal(await activeId(),"openPlayerButton");

      const media = name => page.evaluate(key => document.dispatchEvent(new KeyboardEvent("keydown",{key,bubbles:true})),name);
      const stopped = page.waitForResponse(r=>r.url().endsWith("/player/commands") &&
        r.request().postDataJSON().action==="stop");
      for (const name of ["MediaPlay","MediaPause","MediaPlay","MediaPlayPause","MediaTrackNext","MediaStop"]) await media(name);
      await page.waitForFunction(()=>!document.querySelector("#playerSongLabel").textContent);
      await stopped;
      assert.deepEqual(commands.slice(-5).map(c => c.action),["pause","play","pause","next","stop"]);
      snapshot = room(false);
      await page.goto("http://ui.test/room/03");
      await page.waitForSelector("#homeLists [data-song]");
      await check("guest");
      assert.equal(await page.locator(".bar-actions").isVisible(),false);
      assert.equal(await page.locator("#openJoinButton").isVisible(),false);
      await click('[data-view-target="queue"]');
      await check("guest queue");
      await click("[data-remove]");
      await page.waitForSelector("[data-remove]",{state:"detached"});
      assert.notEqual(await page.evaluate(() => document.activeElement.tagName),"BODY");
      offline = true;
      await page.reload();
      await page.waitForSelector("#retryRoom");
      await check("offline");
      offline = false;
      await click("#retryRoom");
      await page.waitForSelector("#homeLists [data-song]");
      console.log(width+"x"+height+" done");

    }
    await page.setViewportSize({width:960,height:540});
    snapshot = room(false);
    await page.goto("http://ui.test/");
    await page.waitForSelector("#homeLists [data-song]");
    assert(await page.locator("html").evaluate(el => el.classList.contains("lite")));
    await click('[data-view-target="settings"]');
    await click('[data-lite-choice="off"]');
    await click('[data-palette="night"]');
    await page.reload();
    await page.waitForSelector("#homeLists [data-song]");
    assert(await page.locator("html").evaluate(el => el.dataset.theme === "night" && !el.classList.contains("lite")));
    await click('[data-view-target="library"]');
    await page.focus("#libraryList [data-order]");
    await page.evaluate(() => { window.previousButton = document.activeElement; });
    await page.waitForResponse(r=>r.url().endsWith("/snapshot"),{timeout:6000});
    assert(await page.evaluate(() => document.activeElement === window.previousButton));
    await click("#openPlayerButton");
    await page.waitForSelector("#karaokePlayer.is-controls-hidden",{timeout:7500});
    await key("Enter"); await key("Enter");
    assert.equal(await page.textContent("#playerPlayButton"),"播放");
    await key("Enter");
    assert.equal(await page.textContent("#playerPlayButton"),"暂停");

    legacy = true;
    snapshot = room(false);
    snapshot.queue = snapshot.queue.slice(0,1);
    snapshot.player.status = "playing";
    await page.reload();
    await page.waitForSelector("#homeLists [data-song]");
    await click("#openPlayerButton");
    const end = () => page.evaluate(() => window.__ktvNativePlayerEvent({loadId:window.loaded.loadId,type:"ended"}));
    await end();
    await page.waitForSelector("#nextCard");
    await page.waitForFunction(() => window.loaded.songId === "test-1");
    await page.waitForSelector("#nextCard",{state:"hidden"});
    await end();
    await page.waitForSelector("#karaokePlayer",{state:"hidden"});
    await page.waitForTimeout(200);
    assert.deepEqual(commands.slice(-2).map(c => c.action),["next","finish"]);
    assert.equal(commands.at(-2).ended,true);
    assert.equal(commands.at(-2).fromQueueItemId,"current");
    assert.equal(commands.at(-1).queueItemId,"entry-0");
    // Web engine and automatic lite detection without the native bridge.
    snapshot = room(true);
    await page.goto("http://ui.test/?web");
    await page.waitForSelector("#homeLists button");
    assert(await page.locator("html").evaluate(el => el.classList.contains("lite")));
    assert.equal(await page.locator(".nav-list [data-view-target]").count(),6);
    // The web engine reports independent pitch as unavailable. No live media is needed.
    snapshot = room(false);
    await page.reload();
    await page.waitForSelector("#homeLists [data-song]");
    await click("#pitchButton");
    assert(await page.locator("#playerPitchDown").isDisabled());
    assert.match(await page.textContent("#pitchReason"),/不支持/);
    await key("Escape");
    await click("#openPlayerButton");
    await page.waitForFunction(() => {
      const audio = document.querySelector("#playerAccompanimentAudio");
      return !audio.paused && audio.currentTime > 1;
    });
    await click("#playerOriginalButton");
    await page.waitForFunction(() => document.querySelector("#playerOriginalButton").dataset.mode === "原唱");
    await click("#playerPlayButton");
    await page.waitForFunction(() => [...document.querySelectorAll("audio")].every(el => el.paused));
    assert.equal(errors,0);
    console.log(checked+" checks passed");
  } finally { await browser.close(); }
}
main().catch(error => {console.error(error); process.exitCode=1;});
