/**
 * 地下チンチロ・チンチロ卓 3D 漆丼 物理投擲アニメーションエンジン（Canvas + 3D Blender 賽）。
 */

const BASE_LAYOUT = [
  { x: -0.145, y: 0.055, rot: -0.24 },
  { x: 0.015, y: -0.12, rot: 0.19 },
  { x: 0.14, y: 0.085, rot: 0.31 },
];

export class ChinchiroBowlAnimator {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas ? canvas.getContext("2d") : null;
    this._imageCache = new Map();
    this._ripples = [];
    this._rafId = 0;
    this._stopped = false;
    this._resolve = null;
    this._currentDice = [4, 5, 6];
    this._currentMat = "ivory";
    this._lastBounceAt = 0;
  }

  _dieUrl(mat, face) {
    const f = Math.max(1, Math.min(6, Number(face) || 1));
    return `assets/visual/3d/dice_${mat}_${f}.png`;
  }

  _loadImage(mat, face) {
    const key = `${mat}_${face}`;
    let entry = this._imageCache.get(key);
    if (entry) {
      return entry;
    }
    const img = new window.Image();
    img.src = this._dieUrl(mat, face);
    entry = { img, loaded: false };
    img.addEventListener("load", () => {
      entry.loaded = true;
      if (!this._rafId && this.canvas) {
        this._drawStatic();
      }
    });
    this._imageCache.set(key, entry);
    return entry;
  }

  _resize() {
    if (!this.canvas) {
      return 360;
    }
    const rect = this.canvas.getBoundingClientRect();
    const size = Math.max(220, Math.round(rect.width || 360));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const px = Math.floor(size * dpr);
    if (this.canvas.width !== px || this.canvas.height !== px) {
      this.canvas.width = px;
      this.canvas.height = px;
    }
    if (this.ctx) {
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    return size;
  }

  _drawDie(ctx, cx, cy, size, dieSize, face, mat, rot, z = 0) {
    const entry = this._loadImage(mat, face);
    const lift = Math.max(0, z);
    const scale = 1 + lift * 0.0042;
    const drawSize = dieSize * scale;

    // 高度に応じた接地影
    ctx.save();
    ctx.translate(cx + lift * 0.2, cy + lift * 0.28 + dieSize * 0.14);
    ctx.scale(1 + lift * 0.0025, 0.52);
    const shadowAlpha = Math.max(0.14, 0.48 - lift * 0.003);
    const sg = ctx.createRadialGradient(0, 0, dieSize * 0.06, 0, 0, dieSize * 0.56);
    sg.addColorStop(0, `rgba(0, 0, 0, ${shadowAlpha})`);
    sg.addColorStop(1, "rgba(0, 0, 0, 0)");
    ctx.fillStyle = sg;
    ctx.beginPath();
    ctx.arc(0, 0, dieSize * 0.56, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    // サイコロ本体
    ctx.save();
    ctx.translate(cx, cy - lift * 0.55);
    ctx.rotate(rot);
    if (entry.loaded) {
      ctx.drawImage(entry.img, -drawSize / 2, -drawSize / 2, drawSize, drawSize);
    } else {
      ctx.fillStyle = "#efe7d6";
      ctx.strokeStyle = "#8a611c";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.roundRect(-drawSize * 0.42, -drawSize * 0.42, drawSize * 0.84, drawSize * 0.84, 8);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#181410";
      ctx.font = `bold ${Math.round(drawSize * 0.4)}px sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(String(face), 0, 1);
    }
    ctx.restore();
  }

  _drawRipples(ctx, cx, cy, dt) {
    this._ripples = this._ripples.filter((rp) => {
      rp.life += dt;
      if (rp.life >= rp.maxLife) {
        return false;
      }
      const p = rp.life / rp.maxLife;
      ctx.save();
      ctx.strokeStyle = `rgba(249, 230, 172, ${(1 - p) * 0.45})`;
      ctx.lineWidth = Math.max(1, 3 * (1 - p));
      ctx.beginPath();
      ctx.arc(cx + rp.x, cy + rp.y, 8 + p * 34, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      return true;
    });
  }

  _drawStatic() {
    if (!this.ctx || !this.canvas) {
      return;
    }
    const size = this._resize();
    const ctx = this.ctx;
    ctx.clearRect(0, 0, size, size);
    const cx = size * 0.5;
    const cy = size * 0.5;
    const dieSize = size * 0.19;
    this._currentDice.slice(0, 3).forEach((face, idx) => {
      const slot = BASE_LAYOUT[idx] || { x: 0, y: 0, rot: 0 };
      this._drawDie(ctx, cx + slot.x * size, cy + slot.y * size, size, dieSize, face, this._currentMat, slot.rot, 0);
    });
  }

  setStaticDice(dice, mat = "ivory") {
    this.cancel();
    this._currentDice = dice && dice.length ? dice.slice(0, 3) : [4, 5, 6];
    this._currentMat = mat || "ivory";
    for (let f = 1; f <= 6; f += 1) {
      this._loadImage(this._currentMat, f);
    }
    this._drawStatic();
  }

  toss({ finalDice = [1, 2, 3], mat = "ivory", durationMs = 980, onBounce = null } = {}) {
    this.cancel();
    if (!this.canvas || !this.ctx) {
      return Promise.resolve();
    }
    this._stopped = false;
    this._currentMat = mat || "ivory";
    const targetDice = finalDice && finalDice.length === 3 ? finalDice.slice(0, 3) : [1, 2, 3];
    this._currentDice = targetDice;
    for (let f = 1; f <= 6; f += 1) {
      this._loadImage(this._currentMat, f);
    }

    const size = this._resize();
    const cx = size * 0.5;
    const cy = size * 0.5;
    const dieSize = size * 0.19;
    const wallR = size * 0.285;
    const dieR = dieSize * 0.34;
    const fromRight = Math.random() >= 0.5;

    const bodies = targetDice.map((finalFace, idx) => {
      const slot = BASE_LAYOUT[idx];
      const ang = idx * 2.1 + Math.random() * 0.6;
      return {
        x: (fromRight ? size * 0.34 : -size * 0.34) + (idx - 1) * 18,
        y: -size * 0.36 + idx * 14,
        z: 96 + idx * 14,
        vx: (fromRight ? -1 : 1) * (size * (0.62 + Math.random() * 0.28)) + Math.cos(ang) * 40,
        vy: size * (0.48 + Math.random() * 0.26),
        vz: 110 + idx * 35,
        rot: Math.random() * Math.PI * 2,
        vrot: (Math.random() - 0.5) * 18,
        face: 1 + ((idx * 2 + Math.floor(Math.random() * 6)) % 6),
        finalFace,
        targetX: slot.x * size + (Math.random() - 0.5) * size * 0.025,
        targetY: slot.y * size + (Math.random() - 0.5) * size * 0.025,
        targetRot: slot.rot + (Math.random() - 0.5) * 0.25,
      };
    });

    this._ripples = [];
    const startedAt = performance.now();
    let lastTs = startedAt;
    let faceTimer = 0;

    return new Promise((resolve) => {
      this._resolve = resolve;

      const step = (ts) => {
        if (this._stopped || !this.ctx) {
          this._finish();
          return;
        }
        const dt = Math.min(0.04, Math.max(0.004, (ts - lastTs) / 1000));
        lastTs = ts;
        const elapsed = ts - startedAt;
        const progress = Math.min(1, elapsed / durationMs);
        faceTimer += dt;

        const bounceSound = (intensity) => {
          if (onBounce && ts - this._lastBounceAt > 70) {
            this._lastBounceAt = ts;
            onBounce(intensity);
          }
        };

        for (const b of bodies) {
          if (progress < 0.7) {
            b.vz -= 980 * dt;
            b.z += b.vz * dt;
            if (b.z <= 0) {
              b.z = 0;
              if (Math.abs(b.vz) > 45) {
                b.vz = -b.vz * 0.5;
                this._ripples.push({ x: b.x, y: b.y, life: 0, maxLife: 0.36 });
                bounceSound(Math.min(1, Math.abs(b.vz) / 360));
              } else {
                b.vz = 0;
              }
            }
            b.x += b.vx * dt;
            b.y += b.vy * dt;
            b.vx *= 0.962;
            b.vy *= 0.962;
            b.rot += b.vrot * dt;
            b.vrot *= 0.955;

            // 漆丼内側円壁バウンド
            const dist = Math.hypot(b.x, b.y);
            const maxD = wallR - dieR;
            if (dist > maxD && dist > 0.01) {
              const nx = b.x / dist;
              const ny = b.y / dist;
              b.x = nx * maxD;
              b.y = ny * maxD;
              const dot = b.vx * nx + b.vy * ny;
              if (dot > 0) {
                b.vx -= 1.62 * dot * nx;
                b.vy -= 1.62 * dot * ny;
                this._ripples.push({ x: b.x, y: b.y, life: 0, maxLife: 0.32 });
                bounceSound(0.65);
              }
            }
          } else {
            // 終盤はサーバ確定出目へロックしつつ自然な静止位置へ吸着
            const settleK = Math.min(1, dt * 11);
            b.x += (b.targetX - b.x) * settleK;
            b.y += (b.targetY - b.y) * settleK;
            b.z *= Math.max(0, 1 - dt * 16);
            b.rot += (b.targetRot - b.rot) * settleK;
            b.face = b.finalFace;
          }
        }

        // サイコロ同士の重なり防止（弾性押し出し）
        if (progress < 0.85) {
          for (let i = 0; i < bodies.length; i += 1) {
            for (let j = i + 1; j < bodies.length; j += 1) {
              const a = bodies[i];
              const b = bodies[j];
              const dx = b.x - a.x;
              const dy = b.y - a.y;
              const minSep = dieR * 2.15;
              const d = Math.hypot(dx, dy);
              if (d < minSep && d > 0.01) {
                const nx = dx / d;
                const ny = dy / d;
                const overlap = (minSep - d) * 0.5;
                a.x -= nx * overlap;
                a.y -= ny * overlap;
                b.x += nx * overlap;
                b.y += ny * overlap;
                const rvx = b.vx - a.vx;
                const rvy = b.vy - a.vy;
                const vn = rvx * nx + rvy * ny;
                if (vn < 0) {
                  a.vx += vn * nx * 0.72;
                  a.vy += vn * ny * 0.72;
                  b.vx -= vn * nx * 0.72;
                  b.vy -= vn * ny * 0.72;
                  bounceSound(0.5);
                }
              }
            }
          }
        }

        if (progress < 0.68 && faceTimer > 0.068) {
          faceTimer = 0;
          for (const b of bodies) {
            b.face = 1 + Math.floor(Math.random() * 6);
          }
        }

        const ctx = this.ctx;
        ctx.clearRect(0, 0, size, size);
        this._drawRipples(ctx, cx, cy, dt);
        const sorted = [...bodies].sort((a, b) => a.y - b.y);
        for (const b of sorted) {
          this._drawDie(ctx, cx + b.x, cy + b.y, size, dieSize, b.face, this._currentMat, b.rot, b.z);
        }

        if (progress >= 1) {
          this._finish();
          this._drawStatic();
          return;
        }
        this._rafId = window.requestAnimationFrame(step);
      };

      this._rafId = window.requestAnimationFrame(step);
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

  cancel() {
    this._stopped = true;
    this._finish();
  }

  destroy() {
    this.cancel();
    this._imageCache.clear();
  }
}
