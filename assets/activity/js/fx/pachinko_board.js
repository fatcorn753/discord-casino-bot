/**
 * 沼パチンコ 物理釘盤面 Canvas（打ち出し玉・真鍮釘反射・START チャッカー入賞演出）。
 */

export class PachinkoBoardCanvas {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas ? canvas.getContext("2d") : null;
    this._rafId = 0;
    this._stopped = false;
    this._lastTs = 0;
    this._balls = [];
    this._sparks = [];
    this._popups = [];
    this._pins = [];
    this._resolve = null;
    this._pinSoundAt = 0;
  }

  _resize() {
    if (!this.canvas) {
      return { w: 0, h: 0 };
    }
    const rect = this.canvas.getBoundingClientRect();
    const w = Math.max(240, Math.floor(rect.width || 680));
    const h = Math.max(150, Math.floor(rect.height || 280));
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
    this._buildPins(w, h);
    return { w, h };
  }

  _buildPins(w, h) {
    this._pins = [];
    const rows = 5;
    const topY = h * 0.25;
    const bottomY = h * 0.72;
    const rowStep = (bottomY - topY) / (rows - 1);
    for (let r = 0; r < rows; r += 1) {
      const cols = r % 2 === 0 ? 11 : 10;
      const sidePad = r % 2 === 0 ? w * 0.14 : w * 0.175;
      const colStep = (w - sidePad * 2) / Math.max(1, cols - 1);
      for (let c = 0; c < cols; c += 1) {
        const px = sidePad + c * colStep;
        const py = topY + r * rowStep;
        // 中央ヘソ入口の直上をわずかに開ける
        if (r === rows - 1 && Math.abs(px - w * 0.5) < w * 0.04) {
          continue;
        }
        this._pins.push({ x: px, y: py, r: Math.max(3, Math.min(4.8, w * 0.006)) });
      }
    }
  }

  play({ totalBalls = 100, targetStarts = 0, durationMs = 1850, onPinHit = null, onStartHit = null } = {}) {
    this.stop();
    if (!this.canvas || !this.ctx) {
      return Promise.resolve();
    }
    this._stopped = false;
    this._balls = [];
    this._sparks = [];
    this._popups = [];
    const { w, h } = this._resize();
    const heso = { x: w * 0.5, y: h * 0.84, w: Math.max(46, w * 0.095), h: 16 };
    const startCount = Math.max(0, Math.min(totalBalls, Number(targetStarts) || 0));
    const spawnTotal = Math.min(28, Math.max(14, startCount + 12));
    const winSlots = new Set();
    while (winSlots.size < Math.min(startCount, spawnTotal)) {
      winSlots.add(Math.floor(Math.random() * spawnTotal));
    }

    const state = {
      elapsed: 0,
      duration: Math.max(600, durationMs),
      spawned: 0,
      spawnTotal,
      totalBalls,
      scored: 0,
      targetStarts: startCount,
      flash: 0,
    };

    const spawnBall = (idx) => {
      const isWinner = winSlots.has(idx);
      const fromLeft = idx % 2 === 0;
      const sx = isWinner
        ? w * 0.5 + (Math.random() - 0.5) * (w * 0.24)
        : fromLeft
          ? w * (0.09 + Math.random() * 0.26)
          : w * (0.65 + Math.random() * 0.26);
      this._balls.push({
        x: sx,
        y: 18,
        vx: (w * 0.5 - sx) * (isWinner ? 0.8 : 0.2) + (Math.random() - 0.5) * 90,
        vy: 30 + Math.random() * 70,
        r: Math.max(5.2, Math.min(7.5, w * 0.01)),
        isWinner,
        alive: true,
        trail: [],
      });
    };

    return new Promise((resolve) => {
      this._resolve = resolve;
      this._lastTs = performance.now();

      const frame = (ts) => {
        if (this._stopped || !this.ctx) {
          this._finish();
          return;
        }
        const dt = Math.min(0.05, Math.max(0.004, (ts - this._lastTs) / 1000));
        this._lastTs = ts;
        state.elapsed += dt * 1000;
        const progress = Math.min(1, state.elapsed / state.duration);
        const expectedSpawn = Math.min(
          state.spawnTotal,
          Math.floor((progress / 0.72) * state.spawnTotal) + 1,
        );
        while (state.spawned < expectedSpawn && progress < 0.78) {
          spawnBall(state.spawned);
          state.spawned += 1;
        }

        const ctx = this.ctx;
        // 地下ダークグリーン釘盤面背景
        const bg = ctx.createRadialGradient(w * 0.5, h * 0.35, 10, w * 0.5, h * 0.5, w * 0.65);
        bg.addColorStop(0, "#173d31");
        bg.addColorStop(0.65, "#0d221c");
        bg.addColorStop(1, "#06100d");
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, w, h);

        // うっすらした格子とライトビーム
        ctx.strokeStyle = "rgba(216, 174, 83, 0.07)";
        ctx.lineWidth = 1;
        for (let x = w * 0.12; x < w * 0.9; x += w * 0.12) {
          ctx.beginPath();
          ctx.moveTo(x, 0);
          ctx.lineTo(x, h);
          ctx.stroke();
        }

        // 真鍮の釘を描画
        for (const pin of this._pins) {
          const g = ctx.createRadialGradient(pin.x - 1, pin.y - 1, 0.5, pin.x, pin.y, pin.r);
          g.addColorStop(0, "#fff7d6");
          g.addColorStop(0.55, "#d8ae53");
          g.addColorStop(1, "#5c3d0d");
          ctx.fillStyle = g;
          ctx.beginPath();
          ctx.arc(pin.x, pin.y, pin.r, 0, Math.PI * 2);
          ctx.fill();
        }

        // START チャッカー（ヘソ）
        state.flash = Math.max(0, state.flash - dt * 3.4);
        ctx.save();
        const hesoGlow = state.flash * 26;
        ctx.shadowColor = "#fde047";
        ctx.shadowBlur = 10 + hesoGlow;
        ctx.fillStyle = state.flash > 0.1 ? "#fef08a" : "#c8962e";
        ctx.strokeStyle = "#fff8d6";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.roundRect(heso.x - heso.w / 2, heso.y - heso.h / 2, heso.w, heso.h, 6);
        ctx.fill();
        ctx.stroke();
        ctx.shadowBlur = 0;
        ctx.fillStyle = "#161004";
        ctx.font = `bold ${Math.max(10, Math.round(h * 0.044))}px sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("START", heso.x, heso.y + 0.5);
        ctx.restore();

        // 玉物理ステップ
        for (const b of this._balls) {
          if (!b.alive) {
            continue;
          }
          b.trail.push({ x: b.x, y: b.y });
          if (b.trail.length > 5) {
            b.trail.shift();
          }
          b.vy += 640 * dt;
          if (b.isWinner && b.y > h * 0.34) {
            b.vx += (heso.x - b.x) * 4.4 * dt;
          }
          b.x += b.vx * dt;
          b.y += b.vy * dt;

          // 左右レール壁
          if (b.x < b.r + 14) {
            b.x = b.r + 14;
            b.vx = Math.abs(b.vx) * 0.72;
          } else if (b.x > w - b.r - 14) {
            b.x = w - b.r - 14;
            b.vx = -Math.abs(b.vx) * 0.72;
          }

          // 釘衝突
          for (const pin of this._pins) {
            const dx = b.x - pin.x;
            const dy = b.y - pin.y;
            const minD = b.r + pin.r;
            const d2 = dx * dx + dy * dy;
            if (d2 < minD * minD && d2 > 0.01) {
              const d = Math.sqrt(d2);
              const nx = dx / d;
              const ny = dy / d;
              b.x = pin.x + nx * minD;
              b.y = pin.y + ny * minD;
              const dot = b.vx * nx + b.vy * ny;
              if (dot < 0) {
                b.vx = (b.vx - 1.65 * dot * nx) * 0.8 + (Math.random() - 0.5) * 32;
                b.vy = (b.vy - 1.65 * dot * ny) * 0.78;
                this._sparks.push({ x: pin.x + nx * pin.r, y: pin.y + ny * pin.r, life: 0, maxLife: 0.22 });
                if (onPinHit && ts - this._pinSoundAt > 65) {
                  this._pinSoundAt = ts;
                  onPinHit();
                }
              }
            }
          }

          // ヘソ入賞判定
          if (
            b.isWinner &&
            b.y >= heso.y - heso.h &&
            b.y <= heso.y + heso.h &&
            Math.abs(b.x - heso.x) < heso.w * 0.62
          ) {
            b.alive = false;
            state.scored = Math.min(state.targetStarts, state.scored + 1);
            state.flash = 1;
            this._popups.push({ x: heso.x, y: heso.y - 14, text: "+1 START!", life: 0, maxLife: 0.65 });
            if (onStartHit) {
              onStartHit(state.scored);
            }
            continue;
          }
          if (b.y > h + 16) {
            b.alive = false;
          }

          // 軌跡
          for (let i = 0; i < b.trail.length; i += 1) {
            const tp = b.trail[i];
            ctx.fillStyle = b.isWinner
              ? `rgba(253, 224, 71, ${(i / b.trail.length) * 0.28})`
              : `rgba(226, 232, 240, ${(i / b.trail.length) * 0.22})`;
            ctx.beginPath();
            ctx.arc(tp.x, tp.y, b.r * (0.45 + (i / b.trail.length) * 0.45), 0, Math.PI * 2);
            ctx.fill();
          }

          // 銀球（当たり候補はほのかに金帯）
          const sg = ctx.createRadialGradient(b.x - b.r * 0.35, b.y - b.r * 0.35, 1, b.x, b.y, b.r);
          sg.addColorStop(0, "#ffffff");
          sg.addColorStop(0.55, b.isWinner ? "#fef08a" : "#cbd5e1");
          sg.addColorStop(1, b.isWinner ? "#a16207" : "#334155");
          ctx.fillStyle = sg;
          ctx.beginPath();
          ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
          ctx.fill();
        }

        // 火花
        this._sparks = this._sparks.filter((sp) => {
          sp.life += dt;
          if (sp.life >= sp.maxLife) {
            return false;
          }
          const a = 1 - sp.life / sp.maxLife;
          ctx.fillStyle = `rgba(254, 240, 138, ${a})`;
          ctx.beginPath();
          ctx.arc(sp.x, sp.y, 4 * a + 1, 0, Math.PI * 2);
          ctx.fill();
          return true;
        });

        // +1 START! ポップ
        this._popups = this._popups.filter((pp) => {
          pp.life += dt;
          if (pp.life >= pp.maxLife) {
            return false;
          }
          const p = pp.life / pp.maxLife;
          ctx.save();
          ctx.globalAlpha = 1 - p;
          ctx.fillStyle = "#fef08a";
          ctx.font = `bold ${Math.max(12, Math.round(h * 0.06))}px sans-serif`;
          ctx.textAlign = "center";
          ctx.fillText(pp.text, pp.x, pp.y - p * 34);
          ctx.restore();
          return true;
        });

        // 上部ライブカウンタ
        const launched = Math.min(state.totalBalls, Math.round(progress * state.totalBalls));
        const shownStarts = progress > 0.9 ? state.targetStarts : Math.min(state.targetStarts, state.scored);
        ctx.fillStyle = "rgba(8, 12, 10, 0.72)";
        ctx.beginPath();
        ctx.roundRect(14, 10, w - 28, 30, 8);
        ctx.fill();
        ctx.font = `bold ${Math.max(11, Math.round(h * 0.05))}px sans-serif`;
        ctx.textBaseline = "middle";
        ctx.textAlign = "left";
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(`打ち出し ${launched} / ${state.totalBalls}発`, 26, 25);
        ctx.textAlign = "right";
        ctx.fillStyle = shownStarts > 0 ? "#fde047" : "#94a3b8";
        ctx.fillText(`START入賞 ${shownStarts}発`, w - 26, 25);

        if (state.elapsed >= state.duration) {
          this._finish();
          return;
        }
        this._rafId = window.requestAnimationFrame(frame);
      };

      this._rafId = window.requestAnimationFrame(frame);
    });
  }

  _finish() {
    if (this._rafId) {
      window.cancelAnimationFrame(this._rafId);
      this._rafId = 0;
    }
    const resolve = this._resolve;
    this._resolve = null;
    if (resolve) {
      resolve();
    }
  }

  stop() {
    this._stopped = true;
    this._finish();
  }
}
