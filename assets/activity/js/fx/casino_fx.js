/**
 * 帝愛・地下カジノ Activity 共通 FX エンジン（Web Audio 効果音・パーティクル Canvas・数値アニメ）。
 */

const MUTE_KEY = "teiai_casino_muted";
const VOLUME_KEY = "teiai_casino_volume";
const AMBIENT_KEY = "teiai_casino_ambient";

export class CasinoAudio {
  constructor() {
    this._ctx = null;
    this._master = null;
    this._masterGain = null;
    this._reverb = null;
    this._driveCurves = new Map();
    this._muted = false;
    this._volume = 0.85;
    this._ambientEnabled = false;
    this._ambientNodes = null;
    try {
      this._muted = window.localStorage.getItem(MUTE_KEY) === "1";
      const rawVol = window.localStorage.getItem(VOLUME_KEY);
      if (rawVol !== null) {
        const parsed = Number(rawVol);
        if (Number.isFinite(parsed)) {
          this._volume = Math.max(0, Math.min(1, parsed));
        }
      }
      this._ambientEnabled = window.localStorage.getItem(AMBIENT_KEY) === "1";
    } catch {
      this._muted = false;
      this._volume = 0.85;
      this._ambientEnabled = false;
    }
  }

  isMuted() {
    return this._muted;
  }

  getVolume() {
    return this._volume;
  }

  setVolume(value) {
    const next = Math.max(0, Math.min(1, Number(value)));
    this._volume = Number.isFinite(next) ? next : 0.85;
    try {
      window.localStorage.setItem(VOLUME_KEY, this._volume.toFixed(2));
    } catch {
      // localStorage 非対応時は無視
    }
    this._applyMasterGain();
    return this._volume;
  }

  _applyMasterGain() {
    if (!this._ctx || !this._masterGain) {
      return;
    }
    const target = this._muted ? 0 : 0.9 * this._volume;
    try {
      this._masterGain.gain.setTargetAtTime(target, this._ctx.currentTime, 0.025);
    } catch {
      this._masterGain.gain.value = target;
    }
  }

  setMuted(muted) {
    this._muted = Boolean(muted);
    try {
      window.localStorage.setItem(MUTE_KEY, this._muted ? "1" : "0");
    } catch {
      // localStorage 非対応時は無視
    }
    this._applyMasterGain();
    this._syncAmbientGain();
  }

  toggleMute() {
    this.setMuted(!this._muted);
    if (!this._muted) {
      this.playClick();
      if (this._ambientEnabled) {
        this._startAmbient();
      }
    }
    return this._muted;
  }

  isAmbientEnabled() {
    return this._ambientEnabled;
  }

  setAmbient(enabled) {
    this._ambientEnabled = Boolean(enabled);
    try {
      window.localStorage.setItem(AMBIENT_KEY, this._ambientEnabled ? "1" : "0");
    } catch {
      // localStorage 非対応時は無視
    }
    if (this._ambientEnabled && !this._muted) {
      this._startAmbient();
    } else {
      this._syncAmbientGain();
    }
    return this._ambientEnabled;
  }

  toggleAmbient() {
    const next = this.setAmbient(!this._ambientEnabled);
    if (next && !this._muted) {
      this.playClick();
    }
    return next;
  }

  _syncAmbientGain() {
    if (!this._ctx || !this._ambientNodes) {
      return;
    }
    const target = this._ambientEnabled && !this._muted ? 1 : 0;
    try {
      this._ambientNodes.gain.gain.setTargetAtTime(target, this._ctx.currentTime, 0.25);
    } catch {
      this._ambientNodes.gain.gain.value = target;
    }
  }

  _startAmbient() {
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    if (this._ambientNodes) {
      this._syncAmbientGain();
      return;
    }
    try {
      const bus = ctx.createGain();
      bus.gain.setValueAtTime(0.0001, ctx.currentTime);
      bus.connect(this._master || ctx.destination);

      // 低域ブラウン調ノイズ（地下室の空調・遠方のコンクリート鳴り）
      const noiseLen = Math.max(1024, Math.floor(ctx.sampleRate * 3));
      const noiseBuf = ctx.createBuffer(1, noiseLen, ctx.sampleRate);
      const nd = noiseBuf.getChannelData(0);
      let brown = 0;
      for (let i = 0; i < noiseLen; i += 1) {
        const white = Math.random() * 2 - 1;
        brown = (brown + 0.024 * white) / 1.024;
        nd[i] = Math.max(-1, Math.min(1, brown * 3.1));
      }
      const noiseSrc = ctx.createBufferSource();
      noiseSrc.buffer = noiseBuf;
      noiseSrc.loop = true;

      const noiseLp = ctx.createBiquadFilter();
      noiseLp.type = "lowpass";
      noiseLp.frequency.value = 170;
      noiseLp.Q.value = 0.8;

      const lfo = ctx.createOscillator();
      const lfoDepth = ctx.createGain();
      lfo.type = "sine";
      lfo.frequency.value = 0.09;
      lfoDepth.gain.value = 38;
      lfo.connect(lfoDepth);
      lfoDepth.connect(noiseLp.frequency);

      const noiseGain = ctx.createGain();
      noiseGain.gain.value = 0.065;
      noiseSrc.connect(noiseLp);
      noiseLp.connect(noiseGain);
      noiseGain.connect(bus);

      // 極薄 D1 / A1 地下サブドローン
      const droneLp = ctx.createBiquadFilter();
      droneLp.type = "lowpass";
      droneLp.frequency.value = 110;
      const droneGain = ctx.createGain();
      droneGain.gain.value = 0.02;
      droneLp.connect(droneGain);
      droneGain.connect(bus);

      const osc1 = ctx.createOscillator();
      osc1.type = "sine";
      osc1.frequency.value = 36.71;
      osc1.connect(droneLp);

      const osc2 = ctx.createOscillator();
      osc2.type = "triangle";
      osc2.frequency.value = 55.0;
      const osc2Amp = ctx.createGain();
      osc2Amp.gain.value = 0.36;
      osc2.connect(osc2Amp);
      osc2Amp.connect(droneLp);

      noiseSrc.start();
      lfo.start();
      osc1.start();
      osc2.start();

      this._ambientNodes = { gain: bus, sources: [noiseSrc, lfo, osc1, osc2] };
      this._syncAmbientGain();
    } catch {
      this._ambientNodes = null;
    }
  }

  stopAmbient() {
    if (!this._ambientNodes) {
      return;
    }
    const nodes = this._ambientNodes;
    this._ambientNodes = null;
    for (const src of nodes.sources) {
      try {
        src.stop();
      } catch {
        // 停止済みソースは無視
      }
    }
    try {
      nodes.gain.disconnect();
    } catch {
      // 切断済みは無視
    }
  }

  _buildImpulseResponse(ctx, seconds = 1.15, decay = 2.8) {
    const len = Math.max(512, Math.floor(ctx.sampleRate * seconds));
    const preDelay = Math.floor(ctx.sampleRate * 0.014);
    const buf = ctx.createBuffer(2, len, ctx.sampleRate);
    for (let ch = 0; ch < 2; ch += 1) {
      const out = buf.getChannelData(ch);
      let lp = 0;
      for (let i = preDelay; i < len; i += 1) {
        const progress = (i - preDelay) / Math.max(1, len - preDelay);
        const env = (1 - progress) ** decay;
        const white = (Math.random() * 2 - 1) * env;
        lp += 0.16 * (white - lp);
        out[i] = lp;
      }
    }
    return buf;
  }

  _makeDriveCurve(amount = 2.4) {
    const key = Number(amount).toFixed(2);
    const cached = this._driveCurves.get(key);
    if (cached) {
      return cached;
    }
    const samples = 512;
    const curve = new Float32Array(samples);
    const k = Math.max(0.5, amount);
    for (let i = 0; i < samples; i += 1) {
      const x = (i * 2) / (samples - 1) - 1;
      // 非対称ソフトサチュレーション（暗い倍音で映画的 BRAAM に厚みを付与）
      const biased = x >= 0 ? Math.tanh(x * k) : Math.tanh(x * k * 1.12);
      curve[i] = biased / Math.tanh(k * 1.12);
    }
    this._driveCurves.set(key, curve);
    return curve;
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
          comp.threshold.value = -14;
          comp.knee.value = 14;
          comp.ratio.value = 4.5;
          comp.attack.value = 0.003;
          comp.release.value = 0.22;
          const masterGain = ctx.createGain();
          masterGain.gain.value = this._muted ? 0 : 0.9 * this._volume;
          comp.connect(masterGain);
          masterGain.connect(ctx.destination);
          this._master = comp;
          this._masterGain = masterGain;

          const convolver = ctx.createConvolver();
          convolver.buffer = this._buildImpulseResponse(ctx, 1.15, 2.8);
          const wetLp = ctx.createBiquadFilter();
          wetLp.type = "lowpass";
          wetLp.frequency.value = 1150;
          const wetGain = ctx.createGain();
          wetGain.gain.value = 0.36;
          convolver.connect(wetLp);
          wetLp.connect(wetGain);
          wetGain.connect(this._master);
          this._reverb = convolver;
        } catch {
          this._master = ctx.destination;
          this._reverb = null;
        }
      }
      if (this._ctx.state === "suspended" && typeof this._ctx.resume === "function") {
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

  _modalPing(partials, { delay = 0, sendWet = 0.22 } = {}) {
    // 固定周波数の物理共鳴モードを励起（ピッチスライドなし＝陶器・象牙・漆・鋼鉄）
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const now = ctx.currentTime + delay;
      const bus = ctx.createGain();
      bus.gain.setValueAtTime(1, now);
      this._routeNode(ctx, bus, sendWet);
      for (const p of partials) {
        const osc = ctx.createOscillator();
        const amp = ctx.createGain();
        const decay = Math.max(0.012, p.decay || 0.04);
        osc.type = "sine";
        osc.frequency.setValueAtTime(Math.max(20, p.freq), now);
        amp.gain.setValueAtTime(0.0001, now);
        amp.gain.linearRampToValueAtTime(Math.max(0.0002, p.gain || 0.05), now + 0.0012);
        amp.gain.exponentialRampToValueAtTime(0.0001, now + decay);
        osc.connect(amp);
        amp.connect(bus);
        osc.start(now);
        osc.stop(now + decay + 0.02);
      }
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  _fmMetal(
    carrierFreq,
    ratio,
    modIndex,
    duration,
    {
      gain = 0.09,
      delay = 0,
      filterFreq = 2200,
      filterEndFreq = null,
      attack = 0.003,
      sendWet = 0.45,
    } = {},
  ) {
    // 2 オペレータ FM 非整数倍音シンセ（鉄鐘・破断鎖・擦弦金属ノイズ）
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const now = ctx.currentTime + delay;
      const dur = Math.max(0.03, duration);
      const cf = Math.max(20, carrierFreq);
      const carrier = ctx.createOscillator();
      const mod = ctx.createOscillator();
      const modGain = ctx.createGain();
      const filter = ctx.createBiquadFilter();
      const amp = ctx.createGain();

      carrier.type = "sine";
      carrier.frequency.setValueAtTime(cf, now);
      mod.type = "sine";
      mod.frequency.setValueAtTime(Math.max(20, cf * ratio), now);

      const peakMod = Math.max(1, cf * modIndex);
      modGain.gain.setValueAtTime(peakMod, now);
      modGain.gain.exponentialRampToValueAtTime(0.5, now + dur * 0.88);

      filter.type = "lowpass";
      filter.frequency.setValueAtTime(Math.max(60, filterFreq), now);
      if (filterEndFreq !== null) {
        filter.frequency.exponentialRampToValueAtTime(Math.max(60, filterEndFreq), now + dur);
      }
      filter.Q.setValueAtTime(0.9, now);

      const atk = Math.min(attack, dur * 0.45);
      amp.gain.setValueAtTime(0.0001, now);
      amp.gain.linearRampToValueAtTime(Math.max(0.0002, gain), now + Math.max(0.0015, atk));
      amp.gain.exponentialRampToValueAtTime(0.0001, now + dur);

      mod.connect(modGain);
      modGain.connect(carrier.frequency);
      carrier.connect(filter);
      filter.connect(amp);
      this._routeNode(ctx, amp, sendWet);

      mod.start(now);
      carrier.start(now);
      mod.stop(now + dur + 0.04);
      carrier.stop(now + dur + 0.04);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  _braam(
    freqs,
    duration,
    {
      gain = 0.085,
      delay = 0,
      filterStart = 1800,
      filterEnd = 260,
      drive = 2.4,
      attack = 0.025,
      sendWet = 0.62,
    } = {},
  ) {
    // 映画劇伴調の暗い飽和ブラス／重低音ドローン（WaveShaper + 動的 LPF）
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const now = ctx.currentTime + delay;
      const dur = Math.max(0.08, duration);
      const mixer = ctx.createGain();
      const perOsc = Math.max(0.001, 1 / Math.max(1, freqs.length));
      mixer.gain.setValueAtTime(perOsc, now);

      let chain = mixer;
      try {
        const shaper = ctx.createWaveShaper();
        shaper.curve = this._makeDriveCurve(drive);
        shaper.oversample = "2x";
        chain.connect(shaper);
        chain = shaper;
      } catch {
        // WaveShaper 非対応環境では素通し
      }

      const filter = ctx.createBiquadFilter();
      filter.type = "lowpass";
      filter.frequency.setValueAtTime(Math.max(80, filterStart), now);
      filter.frequency.exponentialRampToValueAtTime(Math.max(60, filterEnd), now + dur);
      filter.Q.setValueAtTime(1.15, now);

      const amp = ctx.createGain();
      const atk = Math.min(attack, dur * 0.4);
      amp.gain.setValueAtTime(0.0001, now);
      amp.gain.linearRampToValueAtTime(Math.max(0.0002, gain), now + Math.max(0.004, atk));
      amp.gain.exponentialRampToValueAtTime(0.0001, now + dur);

      chain.connect(filter);
      filter.connect(amp);
      this._routeNode(ctx, amp, sendWet);

      freqs.forEach((f, idx) => {
        for (const detune of [-7, 7]) {
          const osc = ctx.createOscillator();
          osc.type = "sawtooth";
          osc.frequency.setValueAtTime(Math.max(20, f), now);
          osc.detune.setValueAtTime(detune + (idx % 2 === 0 ? -1.5 : 1.5), now);
          osc.connect(mixer);
          osc.start(now);
          osc.stop(now + dur + 0.04);
        }
      });
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  _subDrop(startFreq, endFreq, duration, { gain = 0.14, delay = 0, sendWet = 0.35 } = {}) {
    // 胸に響く映画的重低音インパクト
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const now = ctx.currentTime + delay;
      const dur = Math.max(0.04, duration);
      const osc = ctx.createOscillator();
      const filter = ctx.createBiquadFilter();
      const amp = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(Math.max(20, startFreq), now);
      osc.frequency.exponentialRampToValueAtTime(Math.max(20, endFreq), now + dur);
      filter.type = "lowpass";
      filter.frequency.setValueAtTime(180, now);
      amp.gain.setValueAtTime(0.0001, now);
      amp.gain.linearRampToValueAtTime(Math.max(0.0002, gain), now + 0.006);
      amp.gain.exponentialRampToValueAtTime(0.0001, now + dur);
      osc.connect(filter);
      filter.connect(amp);
      this._routeNode(ctx, amp, sendWet);
      osc.start(now);
      osc.stop(now + dur + 0.03);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  _noise(
    duration,
    {
      filterType = "bandpass",
      filterFreq = 1800,
      filterEndFreq = null,
      q = 1.6,
      gain = 0.05,
      delay = 0,
      attack = 0.002,
      sendWet = 0.2,
    } = {},
  ) {
    const ctx = this._ensureContext();
    if (!ctx) {
      return;
    }
    try {
      const dur = Math.max(0.01, duration);
      const sampleCount = Math.max(64, Math.floor(ctx.sampleRate * dur));
      const buffer = ctx.createBuffer(1, sampleCount, ctx.sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0; i < sampleCount; i += 1) {
        data[i] = (Math.random() * 2 - 1) * (1 - i / sampleCount);
      }
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      const filter = ctx.createBiquadFilter();
      const now = ctx.currentTime + delay;
      filter.type = filterType;
      filter.frequency.setValueAtTime(Math.max(40, filterFreq), now);
      if (filterEndFreq !== null) {
        filter.frequency.exponentialRampToValueAtTime(Math.max(40, filterEndFreq), now + dur);
      }
      filter.Q.setValueAtTime(q, now);
      const amp = ctx.createGain();
      const atk = Math.min(attack, dur * 0.45);
      amp.gain.setValueAtTime(0.0001, now);
      amp.gain.linearRampToValueAtTime(Math.max(0.0002, gain), now + Math.max(0.001, atk));
      amp.gain.exponentialRampToValueAtTime(0.0001, now + dur);
      src.connect(filter);
      filter.connect(amp);
      this._routeNode(ctx, amp, sendWet);
      src.start(now);
      src.stop(now + dur + 0.03);
    } catch {
      // 音声出力失敗時は黙って続行
    }
  }

  playClick() {
    // 無機質な鋼鉄ラッチ／シャッターの乾いた機械音
    this._noise(0.016, { filterType: "bandpass", filterFreq: 1650, q: 7.0, gain: 0.11, sendWet: 0.1 });
    this._noise(0.014, { filterType: "bandpass", filterFreq: 4100, q: 5.0, gain: 0.065, sendWet: 0.1 });
    this._modalPing([{ freq: 118, decay: 0.024, gain: 0.085 }], { sendWet: 0.08 });
  }

  playChip() {
    // 重いクレイ／セラミック製カジノプラークの硬質衝突
    this._noise(0.015, { filterType: "highpass", filterFreq: 4600, q: 1.0, gain: 0.085, sendWet: 0.18 });
    this._modalPing(
      [
        { freq: 2420, decay: 0.038, gain: 0.072 },
        { freq: 3780, decay: 0.028, gain: 0.045 },
        { freq: 5410, decay: 0.02, gain: 0.026 },
        { freq: 140, decay: 0.032, gain: 0.055 },
      ],
      { sendWet: 0.22 },
    );
  }

  playCard() {
    // 厚手の黒札を滑らせ、重く卓に伏せる実写フォーリー
    this._noise(0.058, { filterType: "bandpass", filterFreq: 950, filterEndFreq: 2200, q: 2.0, gain: 0.24, sendWet: 0.22 });
    this._noise(0.036, { filterType: "lowpass", filterFreq: 420, q: 0.9, gain: 0.28, delay: 0.024, sendWet: 0.24 });
    this._noise(0.02, { filterType: "bandpass", filterFreq: 3100, q: 2.6, gain: 0.19, delay: 0.024, sendWet: 0.18 });
  }

  playReelTick() {
    // 重い機械式ソレノイド・ラチェットの乾いた刻み
    this._noise(0.015, { filterType: "bandpass", filterFreq: 720, q: 3.2, gain: 0.26, sendWet: 0.1 });
    this._noise(0.013, { filterType: "bandpass", filterFreq: 2300, q: 3.8, gain: 0.16, sendWet: 0.08 });
    this._modalPing([{ freq: 145, decay: 0.018, gain: 0.07 }], { sendWet: 0.08 });
  }

  playReelStop(colIndex = 0) {
    // 鉄閂が落ちる冷徹なロック衝撃
    this._subDrop(78 + colIndex * 6, 34, 0.15, { gain: 0.15, sendWet: 0.34 });
    this._fmMetal(360 + colIndex * 32, 2.76, 3.2, 0.09, { gain: 0.085, filterFreq: 1800, filterEndFreq: 520, sendWet: 0.32 });
    this._noise(0.055, { filterType: "bandpass", filterFreq: 950 + colIndex * 80, q: 1.8, gain: 0.09, sendWet: 0.24 });
  }

  playReach() {
    // 「ざわ…ざわ…」地下空間の鼓動＋不協和擦弦金属＋這い寄る息ノイズ
    this._subDrop(54, 30, 0.18, { gain: 0.15, delay: 0, sendWet: 0.48 });
    this._subDrop(54, 30, 0.19, { gain: 0.13, delay: 0.28, sendWet: 0.52 });
    this._fmMetal(293.66, 1.414, 1.4, 0.9, { gain: 0.052, filterFreq: 1400, filterEndFreq: 420, attack: 0.24, sendWet: 0.65 });
    this._fmMetal(311.13, 1.414, 1.2, 0.9, { gain: 0.046, delay: 0.04, filterFreq: 1300, filterEndFreq: 380, attack: 0.28, sendWet: 0.65 });
    this._noise(0.85, { filterType: "bandpass", filterFreq: 620, filterEndFreq: 1280, q: 2.8, gain: 0.07, attack: 0.22, sendWet: 0.65 });
  }

  playDiceBounce(intensity = 0.7, kind = "bowl", radial = 0.5) {
    // 近接・極乾の磁器どんぶり＋高密度レジン／象牙サイコロの実写モーダル音響
    const k = Math.max(0.08, Math.min(1, intensity));
    if (kind === "die") {
      const jit = 0.988 + Math.random() * 0.024;
      this._noise(0.004, { filterType: "bandpass", filterFreq: 4600, q: 1.2, gain: 0.22 * k, sendWet: 0.04 });
      this._modalPing(
        [
          { freq: 2860 * jit, decay: 0.012, gain: 0.12 * k },
          { freq: 4390 * jit, decay: 0.012, gain: 0.075 * k },
          { freq: 6240 * jit, decay: 0.012, gain: 0.042 * k },
        ],
        { sendWet: 0.04 },
      );
      return;
    }

    const r = Math.max(0, Math.min(1, Number.isFinite(radial) ? radial : 0.5));
    const jit = 0.994 + Math.random() * 0.012;
    const baseDamp = 0.75 + 0.6 * r;
    const glazeScale = 0.55 + 0.95 * r;
    const footScale = 1.15 - 0.5 * r;

    this._noise(0.005, { filterType: "highpass", filterFreq: 2800, q: 0.9, gain: 0.24 * k, sendWet: 0.08 });
    this._noise(0.004, { filterType: "bandpass", filterFreq: 5200, q: 1.4, gain: 0.19 * k * glazeScale, sendWet: 0.08 });
    this._modalPing(
      [
        { freq: 320 * jit, decay: Math.max(0.02, 0.028 * footScale), gain: 0.082 * k * footScale },
        { freq: 1095 * jit, decay: Math.max(0.022, 0.036 * baseDamp), gain: 0.095 * k },
        { freq: 2040 * jit, decay: Math.max(0.02, 0.042 * baseDamp), gain: 0.068 * k * glazeScale },
        { freq: 3180 * jit, decay: Math.max(0.018, 0.046 * baseDamp), gain: 0.048 * k * glazeScale },
        { freq: 4680 * jit, decay: Math.max(0.015, 0.052 * baseDamp), gain: 0.03 * k * glazeScale },
      ],
      { sendWet: 0.08 },
    );
    if (k > 0.55) {
      // 強いバウンド直後の角転がりマイクロ・クリック
      const microDelay = 0.008 + Math.random() * 0.005;
      this._noise(0.004, { filterType: "bandpass", filterFreq: 4900, q: 1.4, gain: 0.085 * k, delay: microDelay, sendWet: 0.06 });
      this._modalPing(
        [
          { freq: 1095 * jit, decay: 0.022, gain: 0.033 * k },
          { freq: 2040 * jit, decay: 0.02, gain: 0.024 * k * glazeScale },
        ],
        { delay: microDelay, sendWet: 0.06 },
      );
    }
  }

  playPachinkoPin() {
    // 沼の冷たい鋼鉄釘・真鍮ピン反響
    this._modalPing(
      [
        { freq: 2950 + Math.random() * 700, decay: 0.024, gain: 0.038 },
        { freq: 5120 + Math.random() * 1080, decay: 0.015, gain: 0.02 },
      ],
      { sendWet: 0.25 },
    );
  }

  playPachinkoStart() {
    // 鋼球の入賞落下音＋一撃の冷たい鉄鐘
    this._subDrop(95, 42, 0.11, { gain: 0.12, sendWet: 0.3 });
    this._noise(0.016, { filterType: "bandpass", filterFreq: 1900, q: 4.0, gain: 0.068, sendWet: 0.24 });
    this._fmMetal(146.83, 2.756, 2.1, 0.56, { gain: 0.095, filterFreq: 1400, filterEndFreq: 380, delay: 0.02, sendWet: 0.55 });
  }

  playPushSmash() {
    // 地下金庫の重扉を叩きつける衝撃＋単発ダーク BRAAM
    this._subDrop(82, 24, 0.52, { gain: 0.19, sendWet: 0.55 });
    this._noise(0.24, { filterType: "lowpass", filterFreq: 420, q: 1.0, gain: 0.14, sendWet: 0.52 });
    this._braam([55, 73.42, 110], 0.58, { gain: 0.115, filterStart: 1500, filterEnd: 220, drive: 2.8, attack: 0.014, sendWet: 0.62 });
  }

  playRouletteTick() {
    // 極乾の木製・象牙フレット刻み音
    this._noise(0.014, { filterType: "bandpass", filterFreq: 1950, q: 4.2, gain: 0.22, sendWet: 0.14 });
    this._noise(0.012, { filterType: "bandpass", filterFreq: 3500, q: 4.0, gain: 0.15, sendWet: 0.12 });
    this._modalPing([{ freq: 820, decay: 0.016, gain: 0.065 }], { sendWet: 0.12 });
  }

  playWin(tier = "medium") {
    // アルペジオ完全排除：冷徹な鉄鐘・映画的ダーク BRAAM による勝利宣告
    if (tier === "jackpot") {
      this._subDrop(74, 24, 0.42, { gain: 0.17, delay: 0, sendWet: 0.58 });
      this._fmMetal(73.42, 2.756, 2.4, 0.65, { gain: 0.095, filterFreq: 1200, filterEndFreq: 280, sendWet: 0.6 });
      this._braam([36.71, 73.42, 110.0, 146.83, 220.0], 1.45, {
        gain: 0.14,
        delay: 0.22,
        filterStart: 2200,
        filterEnd: 300,
        drive: 3.0,
        attack: 0.02,
        sendWet: 0.72,
      });
      this._fmMetal(440.0, 2.756, 2.2, 1.4, { gain: 0.068, delay: 0.22, filterFreq: 2400, filterEndFreq: 420, sendWet: 0.78 });
      return;
    }
    if (tier === "big") {
      this._braam([73.42, 110.0, 146.83], 0.95, { gain: 0.12, filterStart: 1700, filterEnd: 260, drive: 2.4, attack: 0.018, sendWet: 0.64 });
      this._fmMetal(293.66, 2.756, 2.0, 1.05, { gain: 0.075, filterFreq: 2000, filterEndFreq: 380, sendWet: 0.65 });
      return;
    }
    if (tier === "small") {
      this._fmMetal(146.83, 2.756, 1.8, 0.55, { gain: 0.095, filterFreq: 1500, filterEndFreq: 360, sendWet: 0.5 });
      this._modalPing([{ freq: 2420, decay: 0.032, gain: 0.032 }], { sendWet: 0.2 });
      return;
    }
    this._subDrop(74, 44, 0.26, { gain: 0.14, sendWet: 0.45 });
    this._fmMetal(146.83, 2.01, 1.6, 0.78, { gain: 0.088, filterFreq: 1650, filterEndFreq: 320, sendWet: 0.58 });
    this._fmMetal(220.0, 2.756, 1.4, 0.72, { gain: 0.07, filterFreq: 1800, filterEndFreq: 360, sendWet: 0.58 });
  }

  playLose() {
    // 断頭台・鉄格子の閉鎖＋不協和弔鐘
    this._subDrop(64, 22, 0.58, { gain: 0.18, sendWet: 0.62 });
    this._noise(0.24, { filterType: "lowpass", filterFreq: 280, q: 0.9, gain: 0.12, sendWet: 0.55 });
    this._fmMetal(73.42, 1.414, 2.4, 1.05, { gain: 0.09, delay: 0.03, filterFreq: 880, filterEndFreq: 180, sendWet: 0.72 });
    this._fmMetal(103.83, 1.414, 1.8, 0.95, { gain: 0.078, delay: 0.05, filterFreq: 780, filterEndFreq: 160, sendWet: 0.72 });
  }

  playGekokujo() {
    // 鉄鎖破断（多段金属リンク）→ 地下衝撃波 → フリジアン不協和から唸る飽和ブラス＆鋼鐘
    this._noise(0.065, { filterType: "bandpass", filterFreq: 3600, q: 4.5, gain: 0.11, sendWet: 0.42 });
    this._fmMetal(1680, 2.756, 4.2, 0.14, { gain: 0.088, filterFreq: 4200, filterEndFreq: 1100, sendWet: 0.46 });
    this._fmMetal(2140, 2.756, 3.6, 0.11, { gain: 0.06, delay: 0.045, filterFreq: 4400, filterEndFreq: 1200, sendWet: 0.44 });
    this._noise(0.05, { filterType: "bandpass", filterFreq: 3200, q: 4.0, gain: 0.065, delay: 0.095, sendWet: 0.44 });

    this._subDrop(74, 22, 0.65, { gain: 0.19, delay: 0.11, sendWet: 0.64 });
    this._braam([73.42, 77.78, 146.83], 0.32, {
      gain: 0.115,
      delay: 0.11,
      filterStart: 1900,
      filterEnd: 480,
      drive: 3.2,
      attack: 0.015,
      sendWet: 0.62,
    });
    this._braam([73.42, 110.0, 146.83, 220.0], 1.05, {
      gain: 0.135,
      delay: 0.26,
      filterStart: 2400,
      filterEnd: 320,
      drive: 3.0,
      attack: 0.02,
      sendWet: 0.72,
    });
    this._fmMetal(293.66, 2.756, 2.8, 0.95, { gain: 0.075, delay: 0.26, filterFreq: 2200, filterEndFreq: 400, sendWet: 0.72 });
  }

  playGunshot({ hit = false } = {}) {
    // 乾いたリボルバー撃発＋地下反響＋真鍮薬莢のコンクリート落下音
    this._noise(0.085, { filterType: "bandpass", filterFreq: 1850, filterEndFreq: 520, q: 1.0, gain: 0.34, sendWet: 0.56 });
    this._noise(0.24, { filterType: "lowpass", filterFreq: 680, filterEndFreq: 150, q: 0.8, gain: 0.26, sendWet: 0.64 });
    this._subDrop(142, 28, 0.22, { gain: 0.22, sendWet: 0.45 });
    // 遅延薬莢リング
    this._modalPing(
      [
        { freq: 4120, decay: 0.028, gain: 0.048 },
        { freq: 6380, decay: 0.02, gain: 0.03 },
      ],
      { delay: 0.29, sendWet: 0.28 },
    );
    this._modalPing(
      [
        { freq: 4160, decay: 0.018, gain: 0.026 },
        { freq: 6420, decay: 0.014, gain: 0.016 },
      ],
      { delay: 0.39, sendWet: 0.22 },
    );
    if (hit) {
      // 命中時の重い衝撃＋冷徹な鉄鐘
      this._subDrop(90, 22, 0.55, { gain: 0.22, delay: 0.03, sendWet: 0.62 });
      this._fmMetal(98.0, 1.414, 2.5, 0.92, { gain: 0.095, delay: 0.05, filterFreq: 1120, filterEndFreq: 210, sendWet: 0.72 });
    }
  }

  playWatchTick() {
    // 利根川のアンティーク懐中時計：脱進機チクタク＋真鍮ケースのスナップ
    this._noise(0.012, { filterType: "bandpass", filterFreq: 3800, q: 5.5, gain: 0.14, sendWet: 0.16 });
    this._modalPing(
      [
        { freq: 3120, decay: 0.016, gain: 0.068 },
        { freq: 5280, decay: 0.012, gain: 0.036 },
      ],
      { sendWet: 0.18 },
    );
    this._noise(0.01, { filterType: "bandpass", filterFreq: 2950, q: 6.0, gain: 0.11, delay: 0.18, sendWet: 0.14 });
    this._modalPing(
      [
        { freq: 2680, decay: 0.014, gain: 0.055 },
        { freq: 4720, decay: 0.011, gain: 0.028 },
      ],
      { delay: 0.18, sendWet: 0.16 },
    );
  }

  playCardClash({ outcome = "draw" } = {}) {
    // 2枚の札が同時に卓を叩く衝撃＋勝敗に応じた重厚アクセント
    this._noise(0.04, { filterType: "lowpass", filterFreq: 480, q: 0.9, gain: 0.3, sendWet: 0.28 });
    this._noise(0.022, { filterType: "bandpass", filterFreq: 2800, q: 2.2, gain: 0.22, sendWet: 0.22 });
    if (outcome === "slave") {
      this._fmMetal(1640, 2.756, 3.8, 0.16, { gain: 0.088, delay: 0.03, filterFreq: 3900, filterEndFreq: 950, sendWet: 0.5 });
      this._subDrop(78, 22, 0.58, { gain: 0.2, delay: 0.06, sendWet: 0.6 });
      this._braam([73.42, 77.78, 146.83], 0.82, {
        gain: 0.135,
        delay: 0.08,
        filterStart: 2200,
        filterEnd: 280,
        drive: 3.1,
        attack: 0.016,
        sendWet: 0.68,
      });
      return;
    }
    if (outcome === "emperor") {
      this._subDrop(72, 30, 0.38, { gain: 0.16, delay: 0.04, sendWet: 0.5 });
      this._fmMetal(146.83, 2.756, 2.2, 0.95, { gain: 0.095, delay: 0.05, filterFreq: 1600, filterEndFreq: 320, sendWet: 0.65 });
      this._fmMetal(220.0, 2.01, 1.5, 0.82, { gain: 0.072, delay: 0.08, filterFreq: 1750, filterEndFreq: 360, sendWet: 0.62 });
      return;
    }
    this._modalPing([{ freq: 210, decay: 0.045, gain: 0.075 }], { delay: 0.04, sendWet: 0.2 });
  }

  playShieldClang() {
    // 鍛造鉄板の防御響き（黒札・用心棒）
    this._noise(0.025, { filterType: "bandpass", filterFreq: 2400, q: 3.8, gain: 0.16, sendWet: 0.36 });
    this._fmMetal(420, 2.756, 3.0, 0.42, { gain: 0.095, filterFreq: 2800, filterEndFreq: 680, sendWet: 0.54 });
    this._fmMetal(612, 1.58, 2.0, 0.34, { gain: 0.068, delay: 0.01, filterFreq: 3100, filterEndFreq: 740, sendWet: 0.52 });
    this._subDrop(118, 48, 0.18, { gain: 0.12, sendWet: 0.34 });
  }

  playElimination() {
    // 鉄門閉鎖＋冷徹な不協和弔鐘（脱落）
    this._subDrop(68, 22, 0.48, { gain: 0.19, sendWet: 0.58 });
    this._noise(0.18, { filterType: "lowpass", filterFreq: 320, q: 1.0, gain: 0.14, sendWet: 0.48 });
    this._fmMetal(82.41, 1.414, 2.3, 0.85, { gain: 0.085, delay: 0.02, filterFreq: 960, filterEndFreq: 210, sendWet: 0.68 });
  }

  playRebelRevive() {
    // 火花着火＋金属膨張＋地下金庫鼓動（反逆者・再起札復活）
    this._noise(0.11, { filterType: "bandpass", filterFreq: 3200, filterEndFreq: 1400, q: 2.6, gain: 0.14, sendWet: 0.42 });
    this._subDrop(62, 26, 0.46, { gain: 0.18, delay: 0.06, sendWet: 0.56 });
    this._braam([73.42, 110.0, 146.83], 0.85, {
      gain: 0.12,
      delay: 0.1,
      filterStart: 1950,
      filterEnd: 340,
      drive: 2.6,
      attack: 0.04,
      sendWet: 0.66,
    });
    this._fmMetal(329.63, 2.756, 2.1, 0.72, { gain: 0.072, delay: 0.12, filterFreq: 2400, filterEndFreq: 480, sendWet: 0.68 });
  }

  playAllIn() {
    // 5連セラミックチップ崩れ＋フェルト滑走＋重低音
    this._noise(0.16, { filterType: "bandpass", filterFreq: 860, filterEndFreq: 1900, q: 1.8, gain: 0.2, sendWet: 0.24 });
    const offsets = [0, 0.032, 0.068, 0.105, 0.15];
    offsets.forEach((d, idx) => {
      const jit = 0.96 + idx * 0.025;
      this._noise(0.014, { filterType: "highpass", filterFreq: 4400, q: 1.0, gain: 0.075, delay: d, sendWet: 0.2 });
      this._modalPing(
        [
          { freq: 2380 * jit, decay: 0.036, gain: 0.068 },
          { freq: 3740 * jit, decay: 0.026, gain: 0.042 },
          { freq: 5260 * jit, decay: 0.018, gain: 0.024 },
        ],
        { delay: d, sendWet: 0.22 },
      );
    });
    this._subDrop(86, 32, 0.28, { gain: 0.16, delay: 0.11, sendWet: 0.42 });
  }

  playFold() {
    // 抑えた下降フェルト滑走（フォールド）
    this._noise(0.09, { filterType: "bandpass", filterFreq: 1850, filterEndFreq: 680, q: 1.9, gain: 0.18, sendWet: 0.18 });
    this._noise(0.045, { filterType: "lowpass", filterFreq: 340, q: 0.9, gain: 0.16, delay: 0.045, sendWet: 0.18 });
  }

  playDangerAlert() {
    // 緊張の二重鼓動＋遠方でくぐもる鉄製警鐘（倍プッシュ）
    this._subDrop(56, 28, 0.19, { gain: 0.18, delay: 0, sendWet: 0.46 });
    this._subDrop(56, 28, 0.21, { gain: 0.16, delay: 0.25, sendWet: 0.5 });
    this._fmMetal(233.08, 1.414, 2.0, 0.62, {
      gain: 0.062,
      delay: 0.04,
      filterFreq: 1200,
      filterEndFreq: 360,
      attack: 0.08,
      sendWet: 0.62,
    });
    this._fmMetal(220.0, 1.414, 1.8, 0.58, {
      gain: 0.056,
      delay: 0.29,
      filterFreq: 1080,
      filterEndFreq: 300,
      attack: 0.08,
      sendWet: 0.62,
    });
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
