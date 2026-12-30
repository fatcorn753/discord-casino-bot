/**
 * 帝愛・地下カジノ Activity 共通 FX エンジン（Web Audio 効果音・パーティクル Canvas・数値アニメ）。
 */

const MUTE_KEY = "teiai_casino_muted";

export class CasinoAudio {
  constructor() {
    this._ctx = null;
    this._master = null;
    this._reverb = null;
    this._muted = false;
    try {
      this._muted = window.localStorage.getItem(MUTE_KEY) === "1";
    } catch {
      this._muted = false;
    }
  }

  isMuted() {
    return this._muted;
  }

  setMuted(muted) {
    this._muted = Boolean(muted);
    try {
      window.localStorage.setItem(MUTE_KEY, this._muted ? "1" : "0");
    } catch {
      // localStorage 非対応時は無視
    }
  }

  toggleMute() {
    this.setMuted(!this._muted);
    if (!this._muted) {
      this.playClick();
    }
    return this._muted;
  }

  _buildImpulseResponse(ctx, seconds = 0.58, decay = 3.2) {
    const len = Math.max(256, Math.floor(ctx.sampleRate * seconds));
    const buf = ctx.createBuffer(2, len, ctx.sampleRate);
    for (let ch = 0; ch < 2; ch += 1) {
      const out = buf.getChannelData(ch);
      let lp = 0;
      for (let i = 0; i < len; i += 1) {
        const env = (1 - i / len) ** decay;
        const white = (Math.random() * 2 - 1) * env;
        lp += 0.24 * (white - lp);
        out[i] = lp;
      }
    }
    return buf;
  }

  _ensureContext() {
    if (this._muted) {
      return null;
    }
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) {
        return null;
      }
      if (!this._ctx) {
        const ctx = new AudioCtx();
        this._ctx = ctx;
        this._master = ctx.destination;
        this._reverb = null;
        try {
          const comp = ctx.createDynamicsCompressor();
          comp.threshold.value = -16;
          comp.knee.value = 12;
          comp.ratio.value = 4;
          comp.attack.value = 0.004;
          comp.release.value = 0.18;
          const masterGain = ctx.createGain();
          masterGain.gain.value = 0.88;
          comp.connect(masterGain);
          masterGain.connect(ctx.destination);
          this._master = comp;

          const convolver = ctx.createConvolver();
          convolver.buffer = this._buildImpulseResponse(ctx, 0.58, 3.2);
          const wetLp = ctx.createBiquadFilter();
          wetLp.type = "lowpass";
          wetLp.frequency.value = 1500;
          const wetGain = ctx.createGain();
          wetGain.gain.value = 0.28;
          convolver.connect(wetLp);
          wetLp.connect(wetGain);
          wetGain.connect(this._master);
          this._reverb = convolver;
        } catch {
          this._master = ctx.destination;
          this._reverb = null;
        }
      }
      if (this._ctx.state === "suspended") {
        this._ctx.resume().catch(() => {});
      }
      return this._ctx;
    } catch {
      return null;
    }
  }

  _routeNode(ctx, node, sendWet = 0) {
    node.connect(this._master || ctx.destination);
    if (this._reverb && sendWet > 0) {
      const send = ctx.createGain();
      send.gain.value = sendWet;
      node.connect(send);
      send.connect(this._reverb);
    }
  }

  _tone(
    freq,
    duration,
    {
      type = "sine",
      gain = 0.08,
      endFreq = null,
      delay = 0,
      filterFreq = 2200,
      filterType = "lowpass",
      q = 0.8,
      detune = 0,
      attack = 0.01,
      sendWet = 0.25,
    } = {},
  ) {
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const now = ctx.currentTime + delay;
      const osc = ctx.createOscillator();
      const filter = ctx.createBiquadFilter();
      const amp = ctx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, now);
      if (detune) {
        osc.detune.setValueAtTime(detune, now);
      }
      if (endFreq !== null) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(20, endFreq), now + duration);
      }
      filter.type = filterType;
      filter.frequency.setValueAtTime(filterFreq, now);
      filter.Q.setValueAtTime(q, now);
      const atk = Math.min(attack, duration * 0.45);
      amp.gain.setValueAtTime(0.0001, now);
      amp.gain.linearRampToValueAtTime(gain, now + Math.max(0.002, atk));
      amp.gain.exponentialRampToValueAtTime(0.0001, now + duration);
      osc.connect(filter);
      filter.connect(amp);
      this._routeNode(ctx, amp, sendWet);
      osc.start(now);
      osc.stop(now + duration + 0.03);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  _noise(
    duration,
    {
      filterType = "bandpass",
      filterFreq = 1800,
      q = 1.6,
      gain = 0.05,
      delay = 0,
      sendWet = 0.2,
    } = {},
  ) {
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const sampleCount = Math.max(64, Math.floor(ctx.sampleRate * duration));
      const buffer = ctx.createBuffer(1, sampleCount, ctx.sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0; i < sampleCount; i += 1) {
        data[i] = (Math.random() * 2 - 1) * (1 - i / sampleCount);
      }
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      const filter = ctx.createBiquadFilter();
      filter.type = filterType;
      filter.frequency.value = filterFreq;
      filter.Q.value = q;
      const amp = ctx.createGain();
      const now = ctx.currentTime + delay;
      amp.gain.setValueAtTime(gain, now);
      amp.gain.exponentialRampToValueAtTime(0.0001, now + duration);
      src.connect(filter);
      filter.connect(amp);
      this._routeNode(ctx, amp, sendWet);
      src.start(now);
      src.stop(now + duration + 0.03);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  playClick() {
    // 冷たい金属リレー／ラッチの切替音
    this._noise(0.024, { filterType: "bandpass", filterFreq: 2400, q: 4.5, gain: 0.06, sendWet: 0.14 });
    this._tone(190, 0.048, { type: "triangle", gain: 0.055, endFreq: 78, filterFreq: 680, attack: 0.003, sendWet: 0.16 });
  }

  playChip() {
    // 重厚なセラミック製カジノプラークの硬質な接触音
    this._tone(2380, 0.038, { type: "sine", gain: 0.042, endFreq: 2150, filterFreq: 4800, attack: 0.002, sendWet: 0.24 });
    this._tone(3190, 0.032, { type: "triangle", gain: 0.028, endFreq: 2860, filterFreq: 5200, attack: 0.002, sendWet: 0.22 });
    this._noise(0.022, { filterType: "highpass", filterFreq: 4200, q: 1.2, gain: 0.036, sendWet: 0.18 });
    this._tone(160, 0.055, { type: "sine", gain: 0.05, endFreq: 85, filterFreq: 420, attack: 0.003, sendWet: 0.14 });
  }

  playCard() {
    // 厚手の黒札を卓に叩きつける鋭い摩擦・着卓音
    this._noise(0.075, { filterType: "bandpass", filterFreq: 1450, q: 2.0, gain: 0.068, sendWet: 0.26 });
    this._tone(145, 0.06, { type: "triangle", gain: 0.052, endFreq: 58, filterFreq: 480, attack: 0.003, sendWet: 0.18 });
    this._noise(0.02, { filterType: "bandpass", filterFreq: 2900, q: 3.5, gain: 0.042, delay: 0.012, sendWet: 0.18 });
  }

  playReelTick() {
    // 重く圧迫感のある機械式ドラムラチェット
    this._tone(210, 0.032, { type: "sawtooth", gain: 0.03, endFreq: 115, filterFreq: 720, attack: 0.002, sendWet: 0.12 });
    this._noise(0.014, { filterType: "bandpass", filterFreq: 2600, q: 4.0, gain: 0.022, sendWet: 0.1 });
  }

  playReelStop(colIndex = 0) {
    // 鉄閂が落ちるような冷徹なロック音
    const base = 110 + colIndex * 14;
    this._tone(base, 0.15, { type: "triangle", gain: 0.115, endFreq: 36, filterFreq: 460, attack: 0.003, sendWet: 0.34 });
    this._tone(base * 2.7, 0.07, { type: "square", gain: 0.028, endFreq: base * 1.6, filterFreq: 1100, attack: 0.002, sendWet: 0.28 });
    this._noise(0.075, { filterType: "bandpass", filterFreq: 680 + colIndex * 90, q: 1.8, gain: 0.065, sendWet: 0.26 });
  }

  playReach() {
    // 「ざわ…ざわ…」を想起させる D フリジアン／トライトーンの冷酷なうねり
    this._tone(73.42, 0.68, { type: "sawtooth", gain: 0.068, endFreq: 71.5, filterFreq: 420, detune: -7, attack: 0.08, sendWet: 0.55 });
    this._tone(73.42, 0.68, { type: "sawtooth", gain: 0.056, endFreq: 73.8, filterFreq: 460, detune: 8, attack: 0.1, sendWet: 0.55 });
    this._tone(146.83, 0.42, { type: "sawtooth", gain: 0.05, endFreq: 155.56, filterFreq: 950, q: 1.5, attack: 0.04, delay: 0.06, sendWet: 0.55 });
    this._tone(207.65, 0.48, { type: "sawtooth", gain: 0.046, endFreq: 196.0, filterFreq: 920, q: 1.4, attack: 0.06, delay: 0.18, sendWet: 0.58 });
    this._noise(0.56, { filterType: "bandpass", filterFreq: 520, q: 2.2, gain: 0.036, delay: 0.02, sendWet: 0.55 });
  }

  playDiceBounce(intensity = 0.7, kind = "bowl") {
    const k = Math.max(0.18, Math.min(1, intensity));
    if (kind === "die") {
      // 象牙・骨賽同士の乾いた硬質衝突
      const freq = 1650 + Math.random() * 580;
      this._tone(freq, 0.032, { type: "triangle", gain: 0.072 * k, endFreq: freq * 0.52, filterFreq: 4200, attack: 0.002, sendWet: 0.28 });
      this._noise(0.024, { filterType: "bandpass", filterFreq: 3300, q: 3.2, gain: 0.05 * k, sendWet: 0.24 });
      return;
    }
    // 漆丼の深く冷たい共鳴胴鳴り
    const freq = 420 + Math.random() * 200;
    this._tone(freq, 0.072, { type: "triangle", gain: 0.082 * k, endFreq: 185, filterFreq: 1200, attack: 0.002, sendWet: 0.36 });
    this._tone(freq * 2.15, 0.042, { type: "sine", gain: 0.032 * k, endFreq: freq * 1.15, filterFreq: 2400, attack: 0.002, sendWet: 0.3 });
    this._noise(0.045, { filterType: "bandpass", filterFreq: 1120, q: 2.2, gain: 0.05 * k, sendWet: 0.28 });
  }

  playPachinkoPin() {
    // 沼の冷たい鋼鉄釘・真鍮ピン反響
    const freq = 2650 + Math.random() * 750;
    this._tone(freq, 0.028, { type: "sine", gain: 0.02, endFreq: freq * 0.88, filterFreq: 5600, attack: 0.002, sendWet: 0.22 });
    this._tone(4100 + Math.random() * 1000, 0.018, { type: "sine", gain: 0.009, endFreq: 3500, filterFreq: 6200, attack: 0.002, sendWet: 0.18 });
  }

  playPachinkoStart() {
    // スタート入賞の重い落とし込み＋虚無の五度
    this._tone(130, 0.12, { type: "triangle", gain: 0.09, endFreq: 55, filterFreq: 480, attack: 0.003, sendWet: 0.3 });
    this._tone(293.66, 0.22, { type: "triangle", gain: 0.055, filterFreq: 1200, attack: 0.008, delay: 0.03, sendWet: 0.48 });
    this._tone(440.0, 0.28, { type: "triangle", gain: 0.052, filterFreq: 1350, attack: 0.01, delay: 0.09, sendWet: 0.52 });
  }

  playPushSmash() {
    // 地下金庫の重扉を叩きつけるような地震級インパクト
    this._tone(95, 0.38, { type: "sawtooth", gain: 0.14, endFreq: 26, filterFreq: 340, attack: 0.003, sendWet: 0.52 });
    this._noise(0.24, { filterType: "lowpass", filterFreq: 640, q: 1.0, gain: 0.11, sendWet: 0.48 });
    this._tone(146.83, 0.32, { type: "sawtooth", gain: 0.06, endFreq: 140, filterFreq: 860, detune: -6, attack: 0.008, delay: 0.02, sendWet: 0.52 });
    this._tone(207.65, 0.34, { type: "sawtooth", gain: 0.052, endFreq: 196, filterFreq: 820, detune: 6, attack: 0.01, delay: 0.02, sendWet: 0.52 });
  }

  playRouletteTick() {
    // 乾いた木製・真鍮フレットの冷たい刻み音
    this._noise(0.018, { filterType: "bandpass", filterFreq: 2100, q: 5.0, gain: 0.044, sendWet: 0.18 });
    this._tone(640, 0.026, { type: "triangle", gain: 0.038, endFreq: 310, filterFreq: 1500, attack: 0.002, sendWet: 0.16 });
  }

  playWin(tier = "medium") {
    // 帝愛調の冷徹な D マイナー／フリジアン勝利和音（明るい長調を排除）
    if (tier === "jackpot") {
      this._tone(73.42, 0.95, { type: "sawtooth", gain: 0.095, endFreq: 73.42, filterFreq: 320, attack: 0.01, sendWet: 0.55 });
      const seq = [
        [146.83, 0.0],
        [174.61, 0.1],
        [220.0, 0.2],
        [233.08, 0.32],
        [220.0, 0.44],
        [293.66, 0.56],
      ];
      for (const [f, d] of seq) {
        this._tone(f, 0.48, { type: "sawtooth", gain: 0.06, filterFreq: 1080, detune: -6, delay: d, sendWet: 0.52 });
        this._tone(f * 2, 0.44, { type: "triangle", gain: 0.034, filterFreq: 1900, detune: 5, delay: d, sendWet: 0.48 });
      }
      this._tone(880.0, 0.72, { type: "sine", gain: 0.028, filterFreq: 2800, delay: 0.56, sendWet: 0.62 });
      this._tone(1174.66, 0.78, { type: "sine", gain: 0.022, filterFreq: 3200, delay: 0.62, sendWet: 0.62 });
      return;
    }
    if (tier === "big") {
      this._tone(73.42, 0.72, { type: "sawtooth", gain: 0.08, filterFreq: 340, attack: 0.01, sendWet: 0.5 });
      const notes = [293.66, 349.23, 440.0, 587.33];
      notes.forEach((f, idx) => {
        this._tone(f, 0.36, { type: "sawtooth", gain: 0.052, filterFreq: 1120, detune: idx % 2 ? 5 : -5, delay: idx * 0.085, sendWet: 0.48 });
      });
      this._tone(880.0, 0.46, { type: "sine", gain: 0.026, filterFreq: 2600, delay: 0.28, sendWet: 0.56 });
      return;
    }
    if (tier === "small") {
      this._tone(293.66, 0.18, { type: "triangle", gain: 0.062, filterFreq: 1180, sendWet: 0.38 });
      this._tone(440.0, 0.26, { type: "triangle", gain: 0.058, filterFreq: 1320, delay: 0.075, sendWet: 0.42 });
      return;
    }
    this._tone(146.83, 0.44, { type: "sawtooth", gain: 0.055, filterFreq: 560, attack: 0.01, sendWet: 0.42 });
    const notes = [293.66, 349.23, 440.0];
    notes.forEach((f, idx) => {
      this._tone(f, 0.28, { type: "triangle", gain: 0.058, filterFreq: 1280, delay: idx * 0.08, sendWet: 0.44 });
    });
  }

  playLose() {
    // 鉄格子の閉鎖音＋短二度・トライトーン下降の冷酷な葬送ブラス
    this._tone(82.41, 0.42, { type: "triangle", gain: 0.115, endFreq: 28, filterFreq: 280, attack: 0.004, sendWet: 0.55 });
    this._tone(155.56, 0.36, { type: "sawtooth", gain: 0.062, endFreq: 146.83, filterFreq: 520, detune: -6, attack: 0.018, delay: 0.04, sendWet: 0.58 });
    this._tone(103.83, 0.58, { type: "sawtooth", gain: 0.066, endFreq: 73.42, filterFreq: 500, detune: 6, attack: 0.025, delay: 0.14, sendWet: 0.62 });
    this._noise(0.28, { filterType: "bandpass", filterFreq: 860, q: 3.0, gain: 0.042, delay: 0.02, sendWet: 0.52 });
  }

  playGekokujo() {
    // 鎖引きちぎり＋地下金庫衝撃波＋冷徹なフリジアン反逆ブラス（債務者2周目・下剋上）
    this._noise(0.09, { filterType: "bandpass", filterFreq: 3400, q: 4.5, gain: 0.09, sendWet: 0.45 });
    this._tone(1480, 0.09, { type: "square", gain: 0.036, endFreq: 620, filterFreq: 3200, attack: 0.002, sendWet: 0.44 });
    this._tone(2110, 0.075, { type: "triangle", gain: 0.042, endFreq: 980, filterFreq: 3200, attack: 0.002, delay: 0.025, sendWet: 0.42 });

    this._tone(68, 0.55, { type: "sawtooth", gain: 0.15, endFreq: 24, filterFreq: 260, attack: 0.005, delay: 0.065, sendWet: 0.6 });
    this._noise(0.26, { filterType: "lowpass", filterFreq: 580, q: 1.0, gain: 0.095, delay: 0.065, sendWet: 0.52 });

    this._tone(155.56, 0.24, { type: "sawtooth", gain: 0.072, endFreq: 146.83, filterFreq: 1050, detune: -6, attack: 0.015, delay: 0.09, sendWet: 0.62 });
    this._tone(220.0, 0.52, { type: "sawtooth", gain: 0.06, filterFreq: 1050, detune: 5, attack: 0.018, delay: 0.11, sendWet: 0.62 });
    this._tone(293.66, 0.58, { type: "sawtooth", gain: 0.058, filterFreq: 1080, detune: -5, attack: 0.018, delay: 0.13, sendWet: 0.62 });
    this._tone(349.23, 0.46, { type: "sawtooth", gain: 0.052, filterFreq: 1180, detune: 6, attack: 0.02, delay: 0.24, sendWet: 0.62 });
  }
}

export class CasinoFxCanvas {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas ? canvas.getContext("2d") : null;
    this._particles = [];
    this._rings = [];
    this._timers = [];
    this._rafId = 0;
    this._lastTs = 0;
    this._destroyed = false;
  }

  _resize() {
    if (!this.canvas || !this.canvas.parentElement) {
      return { w: 0, h: 0 };
    }
    const rect = this.canvas.parentElement.getBoundingClientRect();
    const w = Math.max(1, Math.floor(rect.width));
    const h = Math.max(1, Math.floor(rect.height));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const pw = Math.floor(w * dpr);
    const ph = Math.floor(h * dpr);
    if (this.canvas.width !== pw || this.canvas.height !== ph) {
      this.canvas.width = pw;
      this.canvas.height = ph;
    }
    if (this.ctx) {
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    return { w, h };
  }

  _kick() {
    if (this._destroyed || this._rafId || !this.ctx) {
      return;
    }
    this._lastTs = performance.now();
    this._rafId = window.requestAnimationFrame((ts) => this._step(ts));
  }

  burstWin({ x = null, y = null, intensity = "medium", colors = null } = {}) {
    if (!this.canvas || this._destroyed) {
      return;
    }
    const { w, h } = this._resize();
    if (!w || !h) {
      return;
    }
    const ox = x === null ? w * 0.5 : x;
    const oy = y === null ? h * 0.42 : y;
    const palette = colors || ["#fde047", "#f59e0b", "#fef9c3", "#38bdf8", "#fb7185"];
    const count = intensity === "big" ? 72 : intensity === "small" ? 24 : 46;
    const speedMax = intensity === "big" ? 560 : intensity === "small" ? 310 : 420;
    for (let i = 0; i < count; i += 1) {
      const ang = Math.random() * Math.PI * 2;
      const spd = 90 + Math.random() * speedMax;
      const shapeRoll = Math.random();
      this._particles.push({
        x: ox,
        y: oy,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd - (110 + Math.random() * 140),
        size: 4 + Math.random() * 6,
        rot: Math.random() * Math.PI * 2,
        vrot: (Math.random() - 0.5) * 12,
        life: 0,
        maxLife: 0.75 + Math.random() * 0.75,
        color: palette[i % palette.length],
        shape: shapeRoll < 0.4 ? "coin" : shapeRoll < 0.75 ? "diamond" : "spark",
      });
    }
    this.shockwave({ x: ox, y: oy, color: palette[0], maxRadius: intensity === "big" ? 240 : 150 });
    this._kick();
  }

  burstJackpot() {
    if (!this.canvas || this._destroyed) {
      return;
    }
    const { w, h } = this._resize();
    if (!w || !h) {
      return;
    }
    const goldPalette = ["#fffbeb", "#fde047", "#f59e0b", "#eab308", "#fb7185", "#38bdf8"];
    const points = [
      { x: w * 0.5, y: h * 0.42, delay: 0 },
      { x: w * 0.22, y: h * 0.56, delay: 140 },
      { x: w * 0.78, y: h * 0.56, delay: 260 },
      { x: w * 0.5, y: h * 0.34, delay: 420 },
    ];
    for (const pt of points) {
      if (pt.delay === 0) {
        this.burstWin({ x: pt.x, y: pt.y, intensity: "big", colors: goldPalette });
      } else {
        const tid = window.setTimeout(() => {
          this.burstWin({ x: pt.x, y: pt.y, intensity: "big", colors: goldPalette });
        }, pt.delay);
        this._timers.push(tid);
      }
    }
  }

  shockwave({ x = null, y = null, color = "#fde047", maxRadius = 190 } = {}) {
    if (!this.canvas || this._destroyed) {
      return;
    }
    const { w, h } = this._resize();
    if (!w || !h) {
      return;
    }
    this._rings.push({
      x: x === null ? w * 0.5 : x,
      y: y === null ? h * 0.5 : y,
      color,
      radius: 14,
      maxRadius,
      life: 0,
      maxLife: 0.48,
    });
    this._kick();
  }

  _step(ts) {
    if (this._destroyed || !this.ctx || !this.canvas) {
      this._rafId = 0;
      return;
    }
    const dt = Math.min(0.05, Math.max(0.001, (ts - this._lastTs) / 1000));
    this._lastTs = ts;
    const { w, h } = this._resize();
    const ctx = this.ctx;
    ctx.clearRect(0, 0, w, h);

    const aliveRings = [];
    for (const ring of this._rings) {
      ring.life += dt;
      const p = ring.life / ring.maxLife;
      if (p >= 1) {
        continue;
      }
      const ease = 1 - (1 - p) ** 3;
      const r = ring.radius + (ring.maxRadius - ring.radius) * ease;
      ctx.save();
      ctx.globalAlpha = Math.max(0, (1 - p) * 0.85);
      ctx.strokeStyle = ring.color;
      ctx.lineWidth = Math.max(1.5, 8 * (1 - p));
      ctx.beginPath();
      ctx.arc(ring.x, ring.y, r, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      aliveRings.push(ring);
    }
    this._rings = aliveRings;

    const aliveParticles = [];
    for (const pt of this._particles) {
      pt.life += dt;
      if (pt.life >= pt.maxLife) {
        continue;
      }
      pt.vy += 680 * dt;
      pt.vx *= 0.985;
      pt.x += pt.vx * dt;
      pt.y += pt.vy * dt;
      pt.rot += pt.vrot * dt;
      const alpha = Math.max(0, 1 - (pt.life / pt.maxLife) ** 1.4);
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.translate(pt.x, pt.y);
      ctx.rotate(pt.rot);
      ctx.fillStyle = pt.color;
      if (pt.shape === "coin") {
        ctx.scale(1, 0.55 + Math.abs(Math.sin(pt.rot * 2)) * 0.45);
        ctx.beginPath();
        ctx.arc(0, 0, pt.size, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = "rgba(255,255,255,0.6)";
        ctx.lineWidth = 1;
        ctx.stroke();
      } else if (pt.shape === "diamond") {
        const s = pt.size;
        ctx.beginPath();
        ctx.moveTo(0, -s);
        ctx.lineTo(s * 0.72, 0);
        ctx.lineTo(0, s);
        ctx.lineTo(-s * 0.72, 0);
        ctx.closePath();
        ctx.fill();
      } else {
        ctx.fillRect(-pt.size * 0.9, -pt.size * 0.28, pt.size * 1.8, pt.size * 0.56);
      }
      ctx.restore();
      aliveParticles.push(pt);
    }
    this._particles = aliveParticles;

    if (this._particles.length || this._rings.length) {
      this._rafId = window.requestAnimationFrame((next) => this._step(next));
    } else {
      ctx.clearRect(0, 0, w, h);
      this._rafId = 0;
    }
  }

  clear() {
    for (const tid of this._timers) {
      window.clearTimeout(tid);
    }
    this._timers = [];
    this._particles = [];
    this._rings = [];
    if (this._rafId) {
      window.cancelAnimationFrame(this._rafId);
      this._rafId = 0;
    }
    if (this.ctx && this.canvas) {
      this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    }
  }

  destroy() {
    this._destroyed = true;
    this.clear();
  }
}

export function animateCounter(el, fromVal, toVal, { durationMs = 520, format = null } = {}) {
  if (!el) {
    return;
  }
  const start = Number(fromVal);
  const end = Number(toVal);
  const fmt = format || ((v) => `${Math.round(v).toLocaleString()} P`);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start === end || durationMs <= 0) {
    el.textContent = fmt(end);
    return;
  }
  const token = String((Number(el.dataset.animToken) || 0) + 1);
  el.dataset.animToken = token;
  let startedAt = null;
  const tick = (ts) => {
    if (el.dataset.animToken !== token) {
      return;
    }
    if (startedAt === null) {
      startedAt = ts;
    }
    const p = Math.max(0, Math.min(1, (ts - startedAt) / durationMs));
    const eased = 1 - (1 - p) ** 3;
    el.textContent = fmt(start + (end - start) * eased);
    if (p < 1) {
      window.requestAnimationFrame(tick);
    }
  };
  window.requestAnimationFrame(tick);
}
