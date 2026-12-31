"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  PlaybackClock, WebPlaybackEngine, NativePlaybackEngine, prepareLyrics, wordProgress, lyricFrame
} = require("../web/player-engine.js");

const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, a + " != " + b);

class Media extends EventTarget {
  constructor() {
    super();
    this.time = 0;
    this.duration = 60;
    this.readyState = 4;
    this.paused = true;
    this.seeks = [];
    this.starts = this.pauses = 0;
  }
  get currentTime() { return this.time; }
  set currentTime(value) { this.seeks.push(value); this.time = value; }
  play() { this.starts++; this.paused = false; return Promise.resolve(); }
  pause() { this.pauses++; this.paused = true; }
  load() { this.time = 0; this.ended = false; }
  setAttribute(key, value) { this[key] = value; }
  removeAttribute(key) { delete this[key]; }
  send(type) { this.dispatchEvent(new Event(type)); }
}

const track = {
  songId: "a", original: "/o", accompaniment: "/a", video: "/v",
  mode: "accompaniment", autoplay: true, volume: 0.8, tempo: 1
};

function web(t, options = {}, AudioContext) {
  const events = [];
  const media = { original: new Media(), accompaniment: new Media(), video: new Media() };
  let now = 0;
  const engine = new WebPlaybackEngine(media, event => events.push(event), () => now, AudioContext);
  t.after(() => engine.unload());
  engine.setVideoVisible(true);
  engine.load({ ...track, ...options });
  return { engine, events, ...media, advance(ms) { now += ms; } };
}

test("clock interpolates from the latest audio sample at its tempo and freezes while paused", () => {
  let now = 123;
  const clock = new PlaybackClock(() => now);
  clock.update(1000, true, 1.2);
  now += 200;
  near(clock.read(), 1240);
  clock.update(1300, true, 0.8);
  now += 75;
  near(clock.read(), 1360);
  clock.update(clock.read(), false);
  now += 5000;
  near(clock.read(), 1360);
});

test("native bridge filters stale callbacks, bounds controls, and renews loadId after ended", () => {
  let now = 0;
  const calls = [], events = [];
  const host = { KtvNativePlayer: {
    getCapabilities: () => JSON.stringify({ version: 1, pitch: true, tempo: true, video: true }),
    load: json => calls.push(JSON.parse(json)),
    setTempo: n => calls.push(n), setPitch: n => calls.push(n),
    setVolume: n => calls.push(n), setMode: m => calls.push(m),
    setVideoVisible: v => calls.push(v), unload: () => calls.push("unload")
  } };
  const engine = new NativePlaybackEngine(host, event => events.push(event), () => now);
  engine.load({ ...track, accompaniment: null });
  const stale = calls[0].loadId;
  assert.equal(calls[0].mode, "original");
  engine.load(track);
  const loadId = calls[1].loadId;
  assert.notEqual(stale, loadId);
  const send = host.__ktvNativePlayerEvent;
  send({ type: "ready", loadId, durationMs: 5000, hasVideo: true });
  send({ type: "position", loadId, positionMs: 10, playing: true, tempo: 1.1 });
  now += 200;
  send({ type: "position", loadId: stale, positionMs: 8000, playing: false });
  send({ type: "ended", loadId: stale });
  near(engine.getPositionMs(), 230);
  engine.setTempo(1.6);
  engine.setPitch(-7);
  engine.setVolume(-1);
  engine.setMode("original");
  engine.setVideoVisible(true);
  assert.deepEqual(calls.slice(2), [1.2, -6, 0, "original", true]);
  now += 100;
  near(engine.getPositionMs(), 350);
  send({ type: "error", loadId, fatal: false });
  now += 50;
  near(engine.getPositionMs(), 410);
  send({ type: "focus", loadId, state: "lost" });
  now += 500;
  near(engine.getPositionMs(), 410);
  send({ type: "ended", loadId });
  send({ type: "ended", loadId });
  engine.seekTo(0);
  assert.notEqual(calls.at(-1).loadId, loadId);
  assert.equal(calls.at(-1).pitch, -6);
  assert.equal(calls.at(-1).autoplay, false);
  send({ type: "ended", loadId });
  engine.unload();
  send({ type: "ended", loadId: engine.loadId });
  assert.equal(events.filter(event => event.type === "ended").length, 1);
});

test("video follows audio at the 40 and 500 ms boundaries and never seeks audio", t => {
  const { engine, accompaniment, original, video } = web(t);
  assert.equal(video.muted, true);
  engine.setTempo(1.1);
  assert.equal(original.preservesPitch, true);
  assert.equal(accompaniment.preservesPitch, true);
  near(original.playbackRate, 1.1);
  near(accompaniment.playbackRate, 1.1);
  accompaniment.time = original.time = 10;
  for (const [delta, rate] of [[0.039, 1], [0.04, 1.02], [0.5, 1.05], [-0.5, 0.95], [-0.01, 1]]) {
    video.time = 10 - delta;
    video.send("timeupdate");
    near(video.playbackRate, 1.1 * rate);
  }
  assert.deepEqual(video.seeks, []);
  video.time = 10.501;
  video.send("timeupdate");
  assert.deepEqual(video.seeks, [10]);
  assert.deepEqual(accompaniment.seeks, []);
  assert.deepEqual(original.seeks, []);
});

test("only the silent track is aligned and a not-yet-ready target cannot mute the master", t => {
  const { engine, original, accompaniment, advance } = web(t);
  accompaniment.time = 8;
  original.time = 7;
  accompaniment.send("playing");
  assert.deepEqual(original.seeks, [8]);
  assert.deepEqual(accompaniment.seeks, []);
  advance(50);
  near(engine.getPositionMs(), 8050);
  original.readyState = 2;
  engine.setMode("original");
  assert.equal(engine.fade, null);
  near(accompaniment.volume, 0.8);
  original.readyState = 4;
  original.send("playing");
  assert.ok(engine.fade);
  original.time = 5;
  accompaniment.send("timeupdate");
  assert.deepEqual(original.seeks, [8]);
  assert.deepEqual(accompaniment.seeks, []);
  accompaniment.send("waiting");
  advance(200);
  near(engine.getPositionMs(), 8000);
});

test("equal-power 80 ms fade runs both tracks without pausing or restarting either", t => {
  const { engine, original, accompaniment, advance } = web(t);
  assert.equal(original.volume, 0);
  near(accompaniment.volume, 0.8);
  engine.setMode("original");
  advance(40);
  engine.applyMix();
  near(original.volume, Math.SQRT1_2 * 0.8);
  near(accompaniment.volume, Math.SQRT1_2 * 0.8);
  engine.setVolume(0.5);
  near(original.volume ** 2 + accompaniment.volume ** 2, 0.25);
  advance(40);
  near(engine.mixAt(80), 0);
  engine.finishFade();
  assert.equal(engine.master, "original");
  assert.equal(accompaniment.volume, 0);
  near(original.volume, 0.5);
  for (const audio of [original, accompaniment]) {
    assert.equal(audio.starts, 1);
    assert.equal(audio.pauses, 0);
    assert.deepEqual(audio.seeks, []);
  }
  original.time = 10;
  original.send("timeupdate");
  assert.deepEqual(accompaniment.seeks, [10]);
  assert.deepEqual(original.seeks, []);
});

test("Web Audio schedules both gain envelopes over exactly 80 ms and settles without a frame loop", t => {
  class Context {
    currentTime = 2;
    createMediaElementSource() { return { connect() {} }; }
    createGain() {
      return { connect() {}, gain: {
        ramps: [],
        cancelScheduledValues() { this.ramps = []; },
        setValueAtTime(value) { this.value = value; },
        linearRampToValueAtTime(value, time) { this.ramps.push([value, time]); }
      } };
    }
  }
  const { engine, advance } = web(t, {}, Context);
  let complete;
  t.mock.method(global, "setTimeout", (callback, ms) => {
    near(ms, 80);
    complete = callback;
  });
  engine.setMode("original");
  const [up, down] = engine.channels;
  assert.equal(up.value, 0);
  near(down.value, 1);
  assert.ok(up.ramps.length >= 8);
  up.ramps.forEach(([value, time], index) => {
    near(down.ramps[index][1], time);
    near(value ** 2 + down.ramps[index][0] ** 2, 1);
  });
  near(up.ramps.at(-1)[1], 2.08);
  near(up.ramps.at(-1)[0], 1);
  near(down.ramps.at(-1)[0], 0);
  advance(80);
  complete();
  assert.equal(engine.fade, null);
  assert.equal(engine.master, "original");
  near(up.value, 1);
  near(down.value, 0);
});

test("failed standby track leaves video and master playing and rejects further switches", t => {
  const { engine, original, video, accompaniment, events } = web(t);
  engine.setMode("original");
  original.send("error");
  assert.equal(events.at(-1).fatal, false);
  assert.equal(engine.setMode("original"), false);
  assert.equal(engine.hasVideo, true);
  assert.ok(!video.paused && !accompaniment.paused);
  assert.equal(engine.song.mode, "accompaniment");
  near(accompaniment.volume, 0.8);
});

test("rapid reversal continues from the current mix and pause cancels the ramp", t => {
  const { engine, original, accompaniment, advance } = web(t);
  engine.setMode("original");
  advance(20);
  const before = engine.mixAt(20);
  near(before, 0.75);
  engine.setMode("accompaniment");
  near(engine.mixAt(20), before);
  advance(40);
  near(engine.mixAt(60), 0.875);
  engine.pause();
  assert.equal(engine.fade, null);
  assert.equal(original.volume, 0);
  near(accompaniment.volume, 0.8);
  assert.ok(original.paused && accompaniment.paused);
});

test("only the master ends the song, video errors are nonfatal and replay resets completion", t => {
  const { engine, events, original, accompaniment, video } = web(t);
  for (const element of [video, original]) {
    element.ended = true;
    element.send("ended");
  }
  video.send("error");
  assert.equal(events.at(-1).fatal, false);
  assert.ok(!accompaniment.paused);
  accompaniment.ended = true;
  accompaniment.send("ended");
  accompaniment.send("ended");
  assert.equal(events.filter(e => e.type === "ended").length, 1);
  engine.seekTo(0);
  engine.play();
  assert.equal(engine.ended, false);
  assert.equal(accompaniment.seeks.at(-1), 0);
  assert.equal(original.seeks.at(-1), 0);
  accompaniment.send("ended");
  assert.equal(events.filter(e => e.type === "ended").length, 2);
});

test("original-only songs need neither accompaniment nor video", t => {
  const { engine, original, accompaniment, video } = web(t, { video: null, accompaniment: null });
  assert.equal(engine.master, "original");
  assert.equal(original.starts, 1);
  assert.equal(accompaniment.starts, 0);
  assert.equal(video.starts, 0);
  assert.equal(engine.capabilities.pitch, false);
});

const lines = prepareLyrics({
  lines: [{ time: 4, text: "A🌊B" }, { time: 13, text: "C" }, { time: 16, text: "D" }, { time: 19, text: "E" }],
  wordLines: [{ time: 4, words: [
    { time: 4, end: 5, text: "A🌊" }, { time: 6, end: 7, text: "B" }
  ] }]
});

test("word sweep uses precomputed Unicode offsets, interpolates within words and holds rests", () => {
  assert.equal(lines[0].words[1].offset, 2);
  near(wordProgress(lines[0], 3), 0);
  near(wordProgress(lines[0], 4.5), 1 / 3);
  near(wordProgress(lines[0], 5.5), 2 / 3);
  near(wordProgress(lines[0], 6.5), 5 / 6);
  near(wordProgress(lines[0], 7), 1);
  assert.equal(wordProgress(lines[1], 14.5), null);
});

test("slots roll independently, line-only lyrics switch as a whole, countdown precedes long gaps", () => {
  for (const [time, a, b, active] of [[4, 0, 1, 0], [13, 2, 1, 1], [16, 2, 3, 0], [19, 4, 3, 1]]) {
    const frame = lyricFrame(lines, time);
    assert.equal(frame.left, lines[a]);
    assert.equal(frame.right, lines[b]);
    assert.equal(frame.active, active);
    assert.equal(frame.dots, 0);
    if (time >= 13) assert.equal(frame.progress, null);
  }
  assert.equal(lyricFrame(lines, 8).dots, 3);
  for (const start of [4, 13]) {
    for (const dots of [3, 2, 1]) {
      const frame = lyricFrame(lines, start - dots + 0.01);
      assert.equal(frame.dots, dots);
      assert.equal(frame.active, -1);
    }
  }
  const plain = prepareLyrics({ lines: [{ time: 0 }, { time: 5 }, { time: 11 }] });
  assert.equal(lyricFrame(plain, 3.1).dots, 0);
  assert.equal(lyricFrame(plain, 9.1).dots, 2);
});
