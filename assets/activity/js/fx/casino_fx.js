/**
 * 帝愛・地下カジノ Activity 共通 FX エンジン（Web Audio 効果音・パーティクル Canvas・数値アニメ）。
 */

const MUTE_KEY = "teiai_casino_muted";

export class CasinoAudio {
  constructor() {
    this._ctx = null;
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
        this._ctx = new AudioCtx();
      }
      if (this._ctx.state === "suspended") {
        this._ctx.resume().catch(() => {});
      }
      return this._ctx;
    } catch {
      return null;
    }
  }

  _tone(freq, duration, { type = "sine", gain = 0.08, endFreq = null, delay = 0 } = {}) {
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const now = ctx.currentTime + delay;
      const osc = ctx.createOscillator();
      const amp = ctx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, now);
      if (endFreq !== null) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(20, endFreq), now + duration);
      }
      amp.gain.setValueAtTime(0.0001, now);
      amp.gain.linearRampToValueAtTime(gain, now + Math.min(0.015, duration * 0.3));
      amp.gain.exponentialRampToValueAtTime(0.0001, now + duration);
      osc.connect(amp);
      amp.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + duration + 0.02);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  _noise(duration, { gain = 0.05, filterFreq = 1800, delay = 0 } = {}) {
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
      filter.type = "bandpass";
      filter.frequency.value = filterFreq;
      const amp = ctx.createGain();
      const now = ctx.currentTime + delay;
      amp.gain.setValueAtTime(gain, now);
      amp.gain.exponentialRampToValueAtTime(0.0001, now + duration);
      src.connect(filter);
      filter.connect(amp);
      amp.connect(ctx.destination);
      src.start(now);
      src.stop(now + duration + 0.02);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  playClick() {
    this._tone(680, 0.055, { type: "triangle", gain: 0.05, endFreq: 420 });
  }

  playChip() {
    this._tone(1650, 0.045, { type: "sine", gain: 0.055, endFreq: 2200 });
    this._noise(0.035, { gain: 0.04, filterFreq: 3200 });
  }

  playCard() {
    this._noise(0.07, { gain: 0.055, filterFreq: 1600 });
    this._tone(240, 0.05, { type: "triangle", gain: 0.03, endFreq: 120 });
  }

  playReelTick() {
    this._tone(520, 0.028, { type: "square", gain: 0.022, endFreq: 360 });
  }

  playReelStop(colIndex = 0) {
    const base = 180 + colIndex * 45;
    this._tone(base, 0.11, { type: "triangle", gain: 0.09, endFreq: 72 });
    this._noise(0.06, { gain: 0.05, filterFreq: 950 });
  }

  playReach() {
    this._tone(330, 0.22, { type: "sawtooth", gain: 0.045, endFreq: 345, delay: 0 });
    this._tone(494, 0.24, { type: "sawtooth", gain: 0.045, endFreq: 523, delay: 0.12 });
    this._tone(659, 0.36, { type: "triangle", gain: 0.06, endFreq: 740, delay: 0.26 });
  }

  playDiceBounce(intensity = 0.7, kind = "bowl") {
    const k = Math.max(0.18, Math.min(1, intensity));
    if (kind === "die") {
      const freq = 1450 + Math.random() * 650;
      this._tone(freq, 0.036, { type: "triangle", gain: 0.068 * k, endFreq: freq * 0.56 });
      this._noise(0.028, { gain: 0.048 * k, filterFreq: 3100 });
      return;
    }
    const freq = 720 + Math.random() * 380;
    this._tone(freq, 0.055, { type: "triangle", gain: 0.072 * k, endFreq: freq * 0.42 });
    this._noise(0.048, { gain: 0.052 * k, filterFreq: 1380 });
  }

  playPachinkoPin() {
    const freq = 2000 + Math.random() * 900;
    this._tone(freq, 0.026, { type: "sine", gain: 0.018, endFreq: freq * 0.75 });
  }

  playPachinkoStart() {
    this._tone(880, 0.09, { type: "sine", gain: 0.07, endFreq: 1320 });
    this._tone(1320, 0.14, { type: "triangle", gain: 0.07, delay: 0.06 });
  }

  playPushSmash() {
    this._tone(140, 0.26, { type: "sawtooth", gain: 0.11, endFreq: 42 });
    this._noise(0.18, { gain: 0.09, filterFreq: 720 });
    this._tone(587, 0.18, { type: "triangle", gain: 0.06, endFreq: 1174, delay: 0.04 });
  }

  playRouletteTick() {
    this._tone(1420, 0.022, { type: "triangle", gain: 0.032, endFreq: 760 });
  }

  playWin(tier = "medium") {
    if (tier === "jackpot") {
      const notes = [523, 659, 784, 1047, 1319, 1568];
      notes.forEach((f, idx) => {
        this._tone(f, 0.34, { type: "triangle", gain: 0.08, delay: idx * 0.075 });
        this._tone(f * 0.5, 0.34, { type: "sine", gain: 0.04, delay: idx * 0.075 });
      });
      return;
    }
    if (tier === "big") {
      const notes = [523, 659, 784, 1047];
      notes.forEach((f, idx) => {
        this._tone(f, 0.28, { type: "triangle", gain: 0.075, delay: idx * 0.08 });
      });
      return;
    }
    if (tier === "small") {
      this._tone(523, 0.16, { type: "triangle", gain: 0.055 });
      this._tone(659, 0.22, { type: "triangle", gain: 0.055, delay: 0.07 });
      return;
    }
    this._tone(523, 0.18, { type: "triangle", gain: 0.065 });
    this._tone(659, 0.2, { type: "triangle", gain: 0.065, delay: 0.07 });
    this._tone(784, 0.28, { type: "triangle", gain: 0.075, delay: 0.14 });
  }

  playLose() {
    this._tone(311, 0.22, { type: "triangle", gain: 0.055, endFreq: 247 });
    this._tone(233, 0.32, { type: "sine", gain: 0.055, endFreq: 165, delay: 0.14 });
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
