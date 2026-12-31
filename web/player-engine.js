// Media and bridge positions are in milliseconds. Lyric timestamps are in seconds.
(() => {
  "use strict";

  const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
  const other = mode => mode === "original" ? "accompaniment" : "original";
  const modes = ["original", "accompaniment"];
  const fadeMs = 80;

  class PlaybackClock {
    constructor(now = () => performance.now()) {
      this.now = now;
      this.update(0, false, 1);
    }

    update(positionMs, playing, tempo = this.tempo) {
      this.positionMs = Math.max(0, positionMs);
      this.playing = playing;
      this.tempo = tempo;
      this.anchor = this.now();
    }

    read() {
      return this.positionMs + (this.playing ? (this.now() - this.anchor) * this.tempo : 0);
    }
  }

  class PlaybackEngine {
    constructor(onEvent, now) {
      this.onEvent = onEvent;
      this.clock = new PlaybackClock(now);
      this.loadId = 0;
      this.song = null;
      this.ended = false;
    }

    getCapabilities() {
      return this.capabilities;
    }

    isPlaying() {
      return this.clock.playing;
    }

    getPositionMs() {
      return Math.min(this.durationMs || Infinity, this.clock.read());
    }

    begin(options) {
      const mode = options[options.mode] ? options.mode
        : options.accompaniment ? "accompaniment" : "original";
      this.song = {
        original: null, accompaniment: null, video: null, positionMs: 0,
        autoplay: false, volume: 1, pitch: 0, tempo: 1, gainDb: 0,
        ...options, mode, loadId: ++this.loadId
      };
      this.durationMs = 0;
      this.ended = false;
      this.clock.update(this.song.positionMs, false, this.song.tempo);
    }

    receive(event) {
      if (!this.song || event.loadId !== this.loadId || this.ended) return;
      switch (event.type) {
        case "ready":
          this.durationMs = event.durationMs;
          break;
        case "position":
          this.clock.update(event.positionMs, event.playing, event.tempo);
          break;
        case "ended":
          this.ended = true;
          this.clock.update(this.durationMs || this.getPositionMs(), false);
          break;
        case "error":
          if (event.fatal) this.clock.update(this.getPositionMs(), false);
          break;
        case "focus":
          if (event.state === "lost") this.clock.update(this.getPositionMs(), false);
          break;
      }
      this.onEvent(event);
    }

    reset() {
      this.song = null;
      this.ended = false;
      this.clock.update(0, false, 1);
    }
  }

  class NativePlaybackEngine extends PlaybackEngine {
    constructor(host, onEvent, now) {
      super(onEvent, now);
      this.bridge = host.KtvNativePlayer;
      this.capabilities = JSON.parse(this.bridge.getCapabilities());
      this.native = true;
      host.__ktvNativePlayerEvent = event => this.receive(event);
    }

    load(options) {
      this.begin(options);
      this.bridge.load(JSON.stringify(this.song));
    }

    play() {
      if (!this.song) return;
      if (this.ended) this.load({ ...this.song, positionMs: 0, autoplay: true });
      else this.bridge.play();
    }

    pause() {
      this.clock.update(this.getPositionMs(), false);
      this.bridge.pause();
    }

    seekTo(positionMs) {
      if (!this.song) return;
      // The bridge emits ended only once per load, including repeated queue entries.
      if (this.ended) {
        this.load({ ...this.song, positionMs, autoplay: false });
        return;
      }
      this.clock.update(positionMs, this.clock.playing);
      this.bridge.seekTo(positionMs);
    }

    setMode(mode) {
      if (!this.song?.[mode] || mode === this.song.mode) return;
      this.song.mode = mode;
      this.bridge.setMode(mode);
    }

    setPitch(semitones) {
      if (!this.capabilities.pitch) return;
      const pitch = clamp(Math.round(semitones), -6, 6);
      if (this.song) this.song.pitch = pitch;
      this.bridge.setPitch(pitch);
    }

    setTempo(rate) {
      if (!this.capabilities.tempo) return;
      const tempo = clamp(rate, 0.8, 1.2);
      if (this.song) this.song.tempo = tempo;
      this.clock.update(this.getPositionMs(), this.clock.playing, tempo);
      this.bridge.setTempo(tempo);
    }

    setVolume(value) {
      const volume = clamp(value, 0, 1);
      if (this.song) this.song.volume = volume;
      this.bridge.setVolume(volume);
    }

    setVideoVisible(visible) {
      this.bridge.setVideoVisible(visible);
    }

    unload() {
      this.reset();
      this.bridge.unload();
    }
  }

  // The video rate correction is relative to the user's tempo.
  function followVideo(video, seconds, tempo) {
    if (video.seeking || video.error || video.ended) return;
    // Round to microseconds to avoid binary floating-point boundary jitter.
    const driftMs = Math.round((seconds - video.currentTime) * 1e6) / 1000;
    let factor = 1;
    if (Math.abs(driftMs) > 500) video.currentTime = seconds;
    else if (Math.abs(driftMs) >= 40) factor += clamp(driftMs / 2000, -0.05, 0.05);
    if (video.playbackRate !== tempo * factor) video.playbackRate = tempo * factor;
  }

  function gains(mix) {
    return [mix === 1 ? 0 : Math.cos(mix * Math.PI / 2), Math.sin(mix * Math.PI / 2)];
  }

  class WebPlaybackEngine extends PlaybackEngine {
    constructor(media, onEvent, now, AudioContext) {
      super(onEvent, now);
      this.media = media;
      this.AudioContext = AudioContext;
      this.capabilities = { version: 1, pitch: false, tempo: true, video: true };
      this.videoVisible = false;
      this.attempt = 0;
      this.media.video.muted = true;
      this.listeners = [];
    }

    emit(type, data = {}) {
      this.receive({ ...data, type, loadId: this.loadId });
    }

    listen(element, events, callback) {
      const id = this.loadId;
      const handler = event => {
        if (this.song && this.loadId === id) callback(event);
      };
      for (const name of events) {
        element.addEventListener(name, handler);
        this.listeners.push(() => element.removeEventListener(name, handler));
      }
    }

    load(options) {
      this.unload();
      this.begin(options);
      this.master = this.song.mode;
      this.failed = new Set();
      this.hasVideo = Boolean(this.song.video);
      this.mix = modes.indexOf(this.master);
      this.applyMix();
      for (const key of [...modes, "video"]) {
        if (!this.song[key]) continue;
        const element = this.media[key];
        this.listen(element, ["error"], () => this.fail(key));
        if (key === "video") {
          this.listen(element, ["playing", "timeupdate"], () => this.syncVideo());
        } else {
          element.preservesPitch = true;
          if ("webkitPreservesPitch" in element) element.webkitPreservesPitch = true;
          if ("mozPreservesPitch" in element) element.mozPreservesPitch = true;
          this.listen(element, ["loadedmetadata", "durationchange"], () => {
            if (key === this.master && element.duration > 0 && Number.isFinite(element.duration)) {
              this.emit("ready", { durationMs: element.duration * 1000, hasVideo: this.hasVideo });
            }
          });
          this.listen(element, ["playing", "timeupdate", "seeked", "waiting", "seeking", "pause"], event => {
            if (key === this.master) {
              const advancing = this.playing && !element.paused && !element.seeking &&
                element.readyState >= 3 && event.type !== "waiting" && event.type !== "pause";
              this.sample(advancing);
              if (advancing) {
                this.syncSilent();
                this.syncVideo();
              }
            } else if (this.playing && (event.type === "playing" || event.type === "seeked")) {
              this.syncSilent();
            }
          });
          this.listen(element, ["ended"], () => {
            if (this.playing && key === this.master && element.ended) {
              this.pause();
              this.emit("ended");
            }
          });
        }
        element.preload = "auto";
        element.setAttribute("src", this.song[key]);
        element.load();
        element.playbackRate = this.song.tempo;
        if (this.song.positionMs) element.currentTime = this.song.positionMs / 1000;
      }
      if (this.song.autoplay) this.play();
    }

    sample(playing) {
      const audio = this.media[this.master];
      this.emit("position", {
        positionMs: audio.currentTime * 1000, playing, tempo: this.song.tempo
      });
    }

    // Schedule on the audio thread where available, including on phones that
    // ignore HTMLMediaElement.volume. Fall back to a short element-volume ramp.
    connectMixer() {
      if (!this.AudioContext || this.context) return;
      try {
        this.context = new this.AudioContext();
      } catch {
        // Some embedded browsers expose the constructor but deny new contexts.
        this.AudioContext = null;
        return;
      }
      this.output = this.context.createGain();
      this.output.connect(this.context.destination);
      this.channels = modes.map(key => {
        const channel = this.context.createGain();
        const element = this.media[key];
        this.context.createMediaElementSource(element).connect(channel);
        channel.connect(this.output);
        element.volume = 1;
        return channel.gain;
      });
      this.applyMix();
    }

    start(key) {
      if (!this.song[key] || this.failed.has(key)) return;
      const attempt = this.attempt;
      const element = this.media[key];
      element.play().catch(error => {
        if (attempt !== this.attempt || !this.playing || !element.paused) return;
        if (key === "video" && !this.videoVisible) return;
        this.fail(key, error.name === "NotAllowedError");
      });
    }

    play() {
      if (!this.song || this.playing) return;
      if (this.ended) this.seekTo(0);
      this.playing = true;
      this.attempt++;
      this.connectMixer();
      if (this.context?.state === "suspended") this.context.resume().catch(() => {});
      for (const key of modes) this.start(key);
      if (this.videoVisible) this.start("video");
    }

    pause() {
      if (!this.song) return;
      this.playing = false;
      this.attempt++;
      this.finishFade();
      for (const element of Object.values(this.media)) element.pause();
      this.sample(false);
    }

    seekTo(positionMs) {
      if (!this.song) return;
      this.ended = false;
      this.finishFade();
      for (const key of [...modes, "video"]) {
        if (this.song[key] && !this.failed.has(key)) this.media[key].currentTime = positionMs / 1000;
      }
      this.sample(false);
    }

    syncVideo() {
      if (this.videoVisible && this.hasVideo && this.playing && this.media.video.readyState >= 1) {
        followVideo(this.media.video, this.media[this.master].currentTime, this.song.tempo);
      }
    }

    syncSilent() {
      // During a fade BOTH channels are audible. Neither may be corrected.
      if (this.fade) return;
      const key = other(this.master);
      if (!this.song[key] || this.failed.has(key)) return;
      const silent = this.media[key];
      if (silent.seeking || silent.readyState < 2 || silent.paused) return;
      const seconds = this.media[this.master].currentTime;
      if (Math.abs(silent.currentTime - seconds) > 0.04) {
        silent.currentTime = seconds;
        return;
      }
      if (key === this.song.mode && silent.readyState >= 3) this.beginFade();
    }

    setMode(mode) {
      if (!this.song?.[mode] || this.failed.has(mode)) return false;
      if (mode === this.song.mode) return;
      this.song.mode = mode;
      if (!this.playing) this.finishFade();
      else if (this.fade) this.beginFade();
      else this.syncSilent();
    }

    mixAt(now) {
      if (!this.fade) return this.mix;
      const { start, from, to } = this.fade;
      return from + (to - from) * clamp((now - start) / fadeMs, 0, 1);
    }

    beginFade() {
      const start = this.clock.now();
      const from = this.mixAt(start);
      clearTimeout(this.fadeTimer);
      this.fade = { start, from, to: modes.indexOf(this.song.mode) };
      if (this.channels) {
        const time = this.context.currentTime;
        this.channels.forEach((param, index) => {
          param.cancelScheduledValues(time);
          param.setValueAtTime(gains(from)[index], time);
          for (let i = 1; i <= 16; i++) {
            const ms = fadeMs * i / 16;
            param.linearRampToValueAtTime(gains(this.mixAt(start + ms))[index], time + ms / 1000);
          }
        });
      }
      const tick = () => {
        const now = this.clock.now();
        if (now >= start + fadeMs) this.finishFade();
        else {
          if (!this.channels) this.applyMix();
          this.fadeTimer = setTimeout(tick, this.channels ? start + fadeMs - now : 8);
        }
      };
      tick();
    }

    finishFade() {
      clearTimeout(this.fadeTimer);
      this.fade = null;
      this.master = this.song.mode;
      this.mix = modes.indexOf(this.master);
      this.applyMix();
    }

    applyMix() {
      const volume = this.song.volume * Math.pow(10, this.song.gainDb / 20);
      const levels = gains(this.mixAt(this.clock.now()));
      if (this.channels) {
        this.output.gain.value = volume;
        if (!this.fade) this.channels.forEach((param, index) => {
          param.cancelScheduledValues(0);
          param.value = levels[index];
        });
      } else {
        modes.forEach((key, index) => {
          this.media[key].volume = clamp(levels[index] * volume, 0, 1);
        });
      }
    }

    setVolume(value) {
      if (!this.song) return;
      this.song.volume = clamp(value, 0, 1);
      this.applyMix();
    }

    setPitch() {
      throw new Error("浏览器不支持独立变调");
    }

    setTempo(rate) {
      if (!this.song) return;
      this.song.tempo = clamp(rate, 0.8, 1.2);
      this.clock.update(this.getPositionMs(), this.clock.playing, this.song.tempo);
      for (const element of Object.values(this.media)) element.playbackRate = this.song.tempo;
    }

    setVideoVisible(visible) {
      this.videoVisible = visible;
      if (!visible) this.media.video.pause();
      else if (this.playing && this.hasVideo) {
        this.syncVideo();
        this.start("video");
      }
    }

    fail(key, blocked = false) {
      if (this.failed.has(key)) return;
      const fatal = key === this.master;
      if (!blocked || !fatal) this.failed.add(key);
      if (key === "video") this.hasVideo = false;
      if (fatal) this.pause();
      else if (key === this.song.mode) {
        this.song.mode = this.master;
        this.finishFade();
      }
      const message = blocked ? "请点击播放重试" : key === "video" ? "视频不可用，音频继续播放"
        : key === "original" ? "原唱轨无法播放" : "伴奏轨无法播放";
      this.emit("error", { fatal, code: key, message });
    }

    unload() {
      this.attempt++;
      this.playing = false;
      clearTimeout(this.fadeTimer);
      this.fade = null;
      this.listeners.forEach(remove => remove());
      this.listeners = [];
      if (this.song) {
        for (const element of Object.values(this.media)) {
          element.pause();
          element.removeAttribute("src");
          element.load();
        }
      }
      this.reset();
    }
  }

  function createPlaybackEngine(host, onEvent) {
    if (host.KtvNativePlayer) return new NativePlaybackEngine(host, onEvent);
    const get = id => host.document.getElementById(id);
    return new WebPlaybackEngine({
      original: get("playerOriginalAudio"),
      accompaniment: get("playerAccompanimentAudio"),
      video: get("playerVideo")
    }, onEvent, undefined, host.AudioContext || host.webkitAudioContext);
  }

  // Compute code-point offsets once. A line without source word timings
  // deliberately has no sweep, even if a nearby line is word-timed.
  function prepareLyrics(lyrics) {
    const wordLines = Array.isArray(lyrics.wordLines) && lyrics.wordTiming !== "none"
      ? lyrics.wordLines : [];
    return lyrics.lines.map(line => {
      const time = Number(line.time);
      const source = wordLines.find(item => Math.abs(item.time - time) < 0.02)
        || wordLines.find(item => item.text === line.text && Math.abs(item.time - time) < 0.8);
      let count = 0;
      const words = [];
      for (const word of source?.words || []) {
        const start = Number(word.time);
        const end = Number(word.end);
        const length = Array.from(word.text || "").length;
        if (!length || !Number.isFinite(start) || !Number.isFinite(end)) continue;
        words.push({ start, end: Math.max(start, end), offset: count, length });
        count += length;
      }
      const end = words.length ? words[words.length - 1].end : Number(line.end) || time;
      return { time, end, text: line.text, words, count };
    });
  }

  function wordProgress(line, time) {
    if (!line.count) return null;
    for (const word of line.words) {
      if (time >= word.end) continue;
      const fraction = time <= word.start ? 0 : (time - word.start) / (word.end - word.start);
      return (word.offset + word.length * fraction) / line.count;
    }
    return 1;
  }

  function lyricFrame(lines, time) {
    let low = 0;
    let high = lines.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (lines[mid].time <= time) low = mid + 1;
      else high = mid;
    }
    const current = lines[low - 1];
    const next = lines[low];
    // LRC supplies only starts, so use consecutive starts for line-only gaps.
    const waiting = next && (!current || (next.time - current.end > 5 &&
      time >= current.end && (current.end > current.time || next.time - time <= 3)));
    const index = waiting ? low : low - 1;
    const active = waiting || !current ? -1 : index % 2;
    return {
      left: lines[index + (index % 2)], right: lines[index + 1 - (index % 2)],
      active, dots: waiting ? Math.min(3, Math.ceil(next.time - time)) : 0,
      progress: waiting || !current ? null : wordProgress(current, time)
    };
  }

  const api = {
    PlaybackClock, WebPlaybackEngine, NativePlaybackEngine, createPlaybackEngine,
    prepareLyrics, wordProgress, lyricFrame
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else window.KtvPlayback = api;
})();
