/**
 * 地下チンチロ・チンチロ卓 3D 漆丼コントローラ（3D 剛体物理シミュレーション + WebGL 3D 描画）。
 */
import { Chinchiro3DRenderer } from "./chinchiro_gl.js";
import { buildSettledPose, quatNlerp, simulateThrow } from "./chinchiro_physics.js";

const FRAME_MS = 1000 / 60;

export class ChinchiroBowlAnimator {
  constructor(canvas, materialsConfig = null) {
    this.canvas = canvas;
    this.renderer = new Chinchiro3DRenderer(canvas, materialsConfig);
    if (canvas && canvas.parentElement) {
      canvas.parentElement.dataset.webgl = String(this.renderer.mode === "webgl");
    }
    this._rafId = 0;
    this._stopped = false;
    this._resolve = null;
    this._ripples = [];
    this._shakePower = 0;
    this._currentDice = [4, 5, 6];
    this._currentMat = "ivory";
  }

  setStaticDice(dice, mat = "ivory") {
    this.cancel();
    this._currentDice = dice && dice.length === 3 ? dice.slice(0, 3) : [4, 5, 6];
    this._currentMat = mat || "ivory";
    const pose = buildSettledPose(this._currentDice);
    this.renderer.render(pose.dice, this._currentMat, []);
  }

  toss({ finalDice = [1, 2, 3], mat = "ivory", onBounce = null } = {}) {
    this.cancel();
    this._stopped = false;
    this._currentDice = finalDice && finalDice.length === 3 ? finalDice.slice(0, 3) : [1, 2, 3];
    this._currentMat = mat || "ivory";

    const sim = simulateThrow(this._currentDice);
    const frames = sim.frames;
    const events = sim.events;
    const faceMaps = sim.faceMaps;
    if (!frames || !frames.length) {
      return Promise.resolve();
    }
    const totalMs = Math.max(FRAME_MS, (frames.length - 1) * FRAME_MS);

    this._ripples = [];
    this._shakePower = 0;
    let eventIdx = 0;
    let startedAt = null;
    let lastTs = null;

    return new Promise((resolve) => {
      this._resolve = resolve;

      const step = (ts) => {
        try {
          if (this._stopped) {
            this._finish();
            return;
          }
          if (startedAt === null) {
            startedAt = ts;
            lastTs = ts;
          }
          const dt = Math.min(0.05, Math.max(0.001, (ts - lastTs) / 1000));
          lastTs = ts;
          const elapsed = Math.max(0, ts - startedAt);
          const clampedMs = Math.min(elapsed, totalMs);

          while (eventIdx < events.length && events[eventIdx].timeMs <= clampedMs) {
            const ev = events[eventIdx];
            eventIdx += 1;
            if (ev.kind === "bowl" && ev.intensity > 0.22) {
              this._ripples.push({ x: ev.x, y: ev.y, life: 0, maxLife: 0.48 });
              if (ev.intensity > 0.55) {
                this._shakePower = Math.max(this._shakePower, Math.min(1, ev.intensity) * 0.09);
              }
            }
            if (onBounce) {
              const radial = Math.min(1, Math.hypot(ev.x || 0, ev.y || 0) / 1.56);
              onBounce(ev.intensity, ev.kind, radial);
            }
          }

          // フレーム間補間（120Hz ディスプレイでも滑らか）
          const maxIdx = frames.length - 1;
          const fPos = Math.max(0, Math.min(maxIdx, clampedMs / FRAME_MS));
          const f0 = Math.min(maxIdx, Math.floor(fPos));
          const f1 = Math.min(maxIdx, f0 + 1);
          const alpha = Math.max(0, Math.min(1, fPos - f0));

          const interpDice = [0, 1, 2].map((i) => {
            const a = frames[f0][i];
            const b = frames[f1][i];
            return {
              pos: [
                a.pos[0] + (b.pos[0] - a.pos[0]) * alpha,
                a.pos[1] + (b.pos[1] - a.pos[1]) * alpha,
                a.pos[2] + (b.pos[2] - a.pos[2]) * alpha,
              ],
              quat: quatNlerp(a.quat, b.quat, alpha),
              faceMap: faceMaps[i],
            };
          });

          this._ripples = this._ripples.filter((rp) => {
            rp.life += dt;
            return rp.life < rp.maxLife;
          });

          this._shakePower = Math.max(0, this._shakePower - dt * 1.15);
          const shakeOffset =
            this._shakePower > 0.002
              ? [(Math.random() - 0.5) * 2 * this._shakePower, (Math.random() - 0.5) * 2 * this._shakePower]
              : [0, 0];

          this.renderer.render(interpDice, this._currentMat, this._ripples, shakeOffset);

          if (elapsed >= totalMs) {
            this._finish();
            return;
          }
          this._rafId = window.requestAnimationFrame(step);
        } catch (_err) {
          this._finish();
        }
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
    if (this.renderer) {
      this.renderer.destroy();
    }
  }
}
