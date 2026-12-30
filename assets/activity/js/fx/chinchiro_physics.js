/**
 * 地下チンチロ・チンチロ卓向け 3D 剛体物理エンジン（クォータニオン回転・凹面漆丼・8 頂点衝突）。
 * 座標系: 丼底中心 (0, 0, 0), +Z が上。
 */

export const DIE_HALF = 0.22;
export const BOWL_RIM_R = 1.56;
export const BOWL_RIM_Z = 1.386;
export const BOWL_WALL_R = 1.52;

const GRAVITY = -28.0;
const INV_I = 1.5 / (DIE_HALF * DIE_HALF); // 立方体等方慣性モーメント I = (2/3) * m * h^2, m = 1
const FRAME_DT = 1 / 60;
const SUBSTEPS = 8;
const SUB_DT = FRAME_DT / SUBSTEPS;
const MAX_FRAMES = 185;
const SETTLE_STREAK = 8;

const CUBE_CORNERS = [
  [-DIE_HALF, -DIE_HALF, -DIE_HALF],
  [DIE_HALF, -DIE_HALF, -DIE_HALF],
  [-DIE_HALF, DIE_HALF, -DIE_HALF],
  [DIE_HALF, DIE_HALF, -DIE_HALF],
  [-DIE_HALF, -DIE_HALF, DIE_HALF],
  [DIE_HALF, -DIE_HALF, DIE_HALF],
  [-DIE_HALF, DIE_HALF, DIE_HALF],
  [DIE_HALF, DIE_HALF, DIE_HALF],
];

// ローカル面軸: 0=+X, 1=-X, 2=+Y, 3=-Y, 4=+Z, 5=-Z
const LOCAL_AXES = [
  [1, 0, 0],
  [-1, 0, 0],
  [0, 1, 0],
  [0, -1, 0],
  [0, 0, 1],
  [0, 0, -1],
];

// 標準右手系サイコロの基準配置 (+X=3, -X=4, +Y=2, -Y=5, +Z=1, -Z=6)
const STD_FACES = [3, 4, 2, 5, 1, 6];
const OPP_AXIS = [1, 0, 3, 2, 5, 4];

// クォータニオン [x, y, z, w]
export function quatNormalize(q) {
  const len = Math.hypot(q[0], q[1], q[2], q[3]);
  if (len < 1e-8) {
    return [0, 0, 0, 1];
  }
  const inv = 1 / len;
  return [q[0] * inv, q[1] * inv, q[2] * inv, q[3] * inv];
}

export function quatMul(a, b) {
  const ax = a[0];
  const ay = a[1];
  const az = a[2];
  const aw = a[3];
  const bx = b[0];
  const by = b[1];
  const bz = b[2];
  const bw = b[3];
  return [
    aw * bx + ax * bw + ay * bz - az * by,
    aw * by - ax * bz + ay * bw + az * bx,
    aw * bz + ax * by - ay * bx + az * bw,
    aw * bw - ax * bx - ay * by - az * bz,
  ];
}

export function quatFromAxisAngle(ax, ay, az, angle) {
  const len = Math.hypot(ax, ay, az) || 1;
  const s = Math.sin(angle * 0.5) / len;
  return [ax * s, ay * s, az * s, Math.cos(angle * 0.5)];
}

export function quatIntegrate(q, wx, wy, wz, dt) {
  const dq = [wx * dt * 0.5, wy * dt * 0.5, wz * dt * 0.5, 0];
  const prod = quatMul(dq, q);
  return quatNormalize([q[0] + prod[0], q[1] + prod[1], q[2] + prod[2], q[3] + prod[3]]);
}

export function quatNlerp(a, b, t) {
  let bx = b[0];
  let by = b[1];
  let bz = b[2];
  let bw = b[3];
  const dot = a[0] * bx + a[1] * by + a[2] * bz + a[3] * bw;
  if (dot < 0) {
    bx = -bx;
    by = -by;
    bz = -bz;
    bw = -bw;
  }
  const s = 1 - t;
  return quatNormalize([a[0] * s + bx * t, a[1] * s + by * t, a[2] * s + bz * t, a[3] * s + bw * t]);
}

// 3x3 行優先回転行列 [m00, m01, m02, m10, m11, m12, m20, m21, m22]
export function quatToMat3(q) {
  const x = q[0];
  const y = q[1];
  const z = q[2];
  const w = q[3];
  const xx = x * x;
  const yy = y * y;
  const zz = z * z;
  const xy = x * y;
  const xz = x * z;
  const yz = y * z;
  const wx = w * x;
  const wy = w * y;
  const wz = w * z;
  return [
    1 - 2 * (yy + zz),
    2 * (xy - wz),
    2 * (xz + wy),
    2 * (xy + wz),
    1 - 2 * (xx + zz),
    2 * (yz - wx),
    2 * (xz - wy),
    2 * (yz + wx),
    1 - 2 * (xx + yy),
  ];
}

function rotateVec(m, v) {
  return [
    m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
    m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
    m[6] * v[0] + m[7] * v[1] + m[8] * v[2],
  ];
}

function rotateVecInv(m, v) {
  return [
    m[0] * v[0] + m[3] * v[1] + m[6] * v[2],
    m[1] * v[0] + m[4] * v[1] + m[7] * v[2],
    m[2] * v[0] + m[5] * v[1] + m[8] * v[2],
  ];
}

export function bowlHeight(r) {
  const u = Math.min(1.06, r / BOWL_RIM_R);
  return 0.06 * r * r + 1.24 * Math.pow(u, 4.4);
}

function bowlSlope(r) {
  const u = Math.min(1.06, r / BOWL_RIM_R);
  return 0.12 * r + ((1.24 * 4.4) / BOWL_RIM_R) * Math.pow(u, 3.4);
}

export function bowlNormal(x, y) {
  const r = Math.hypot(x, y);
  if (r < 1e-6) {
    return [0, 0, 1];
  }
  const s = bowlSlope(r);
  const nx = (-s * x) / r;
  const ny = (-s * y) / r;
  const nz = 1;
  const inv = 1 / Math.hypot(nx, ny, nz);
  return [nx * inv, ny * inv, nz * inv];
}

// +Z を向いているローカル軸 topAxis に対し、右手系対面和 7 の 6 面出目配列 [0=+X..5=-Z] を返す
export function computeFaceMap(topAxis, targetValue) {
  const val = Math.max(1, Math.min(6, Number(targetValue) || 1));
  const opp = 7 - val;
  // 基準配置 STD_FACES 内で val が入っている軸を topAxis へ移す回転置換を求める
  const faceVals = [0, 0, 0, 0, 0, 0];
  faceVals[topAxis] = val;
  faceVals[OPP_AXIS[topAxis]] = opp;

  // 残りの 4 軸（右手系の順序を保つ 2 組の直交軸ペア）
  const remTarget = [];
  for (let i = 0; i < 6; i += 1) {
    if (i !== topAxis && i !== OPP_AXIS[topAxis]) {
      remTarget.push(i);
    }
  }
  // 基準配置で val に直交する残りの値（対面ペア順）
  const valIdx = STD_FACES.indexOf(val);
  const valAxis = LOCAL_AXES[valIdx];
  const targetAxis = LOCAL_AXES[topAxis];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

  // 基準の直交基底 (u0, v0, valAxis)
  const u0Idx = remTarget[0];
  const stdUIdx = STD_FACES.findIndex((_, idx) => idx !== valIdx && idx !== OPP_AXIS[valIdx]);
  const stdUAxis = LOCAL_AXES[stdUIdx];
  const stdVAxis = cross(valAxis, stdUAxis);
  const stdVIdx = LOCAL_AXES.findIndex((a) => dot(a, stdVAxis) > 0.9);

  const tgtUAxis = LOCAL_AXES[u0Idx];
  const tgtVAxis = cross(targetAxis, tgtUAxis);
  const tgtVIdx = LOCAL_AXES.findIndex((a) => dot(a, tgtVAxis) > 0.9);

  faceVals[u0Idx] = STD_FACES[stdUIdx];
  faceVals[OPP_AXIS[u0Idx]] = 7 - STD_FACES[stdUIdx];
  faceVals[tgtVIdx] = STD_FACES[stdVIdx];
  faceVals[OPP_AXIS[tgtVIdx]] = 7 - STD_FACES[stdVIdx];
  return faceVals;
}

function topAxisInfo(mat3) {
  let bestAxis = 4;
  let bestDot = -2;
  for (let i = 0; i < 6; i += 1) {
    const a = LOCAL_AXES[i];
    const worldZ = mat3[6] * a[0] + mat3[7] * a[1] + mat3[8] * a[2];
    if (worldZ > bestDot) {
      bestDot = worldZ;
      bestAxis = i;
    }
  }
  return { axis: bestAxis, dot: bestDot };
}

function applyContactImpulse(body, rx, ry, rz, nx, ny, nz, restitution, friction, outEvents, timeMs, kind) {
  const vx = body.vx + (body.wy * rz - body.wz * ry);
  const vy = body.vy + (body.wz * rx - body.wx * rz);
  const vz = body.vz + (body.wx * ry - body.wy * rx);
  const vn = vx * nx + vy * ny + vz * nz;
  if (vn >= 0) {
    return;
  }

  // r × n
  const cx = ry * nz - rz * ny;
  const cy = rz * nx - rx * nz;
  const cz = rx * ny - ry * nx;
  const kNormal = 1 + (cx * cx + cy * cy + cz * cz) * INV_I;
  const e = -vn > 1.1 ? restitution : 0;
  const jn = (-(1 + e) * vn) / kNormal;

  body.vx += jn * nx;
  body.vy += jn * ny;
  body.vz += jn * nz;
  body.wx += cx * jn * INV_I;
  body.wy += cy * jn * INV_I;
  body.wz += cz * jn * INV_I;

  // 接線クーロン摩擦
  const tvx = vx - vn * nx;
  const tvy = vy - vn * ny;
  const tvz = vz - vn * nz;
  const tLen = Math.hypot(tvx, tvy, tvz);
  if (tLen > 1e-4) {
    const tx = tvx / tLen;
    const ty = tvy / tLen;
    const tz = tvz / tLen;
    const tcx = ry * tz - rz * ty;
    const tcy = rz * tx - rx * tz;
    const tcz = rx * ty - ry * tx;
    const kTan = 1 + (tcx * tcx + tcy * tcy + tcz * tcz) * INV_I;
    const jt = Math.max(-friction * jn, Math.min(friction * jn, -tLen / kTan));
    body.vx += jt * tx;
    body.vy += jt * ty;
    body.vz += jt * tz;
    body.wx += tcx * jt * INV_I;
    body.wy += tcy * jt * INV_I;
    body.wz += tcz * jt * INV_I;
  }

  if (-vn > 0.28 && outEvents) {
    outEvents.push({
      timeMs,
      intensity: Math.max(0.07, Math.min(1, (-vn - 0.22) / 5.8)),
      x: body.x + rx,
      y: body.y + ry,
      z: body.z + rz,
      kind,
    });
  }
}

function applyPairImpulse(a, b, px, py, pz, nx, ny, nz, pen, outEvents, timeMs) {
  // 分離（位置補正）
  const corr = pen * 0.52;
  a.x -= nx * corr;
  a.y -= ny * corr;
  a.z -= nz * corr;
  b.x += nx * corr;
  b.y += ny * corr;
  b.z += nz * corr;

  const rax = px - a.x;
  const ray = py - a.y;
  const raz = pz - a.z;
  const rbx = px - b.x;
  const rby = py - b.y;
  const rbz = pz - b.z;

  const rvx = b.vx + (b.wy * rbz - b.wz * rby) - (a.vx + (a.wy * raz - a.wz * ray));
  const rvy = b.vy + (b.wz * rbx - b.wx * rbz) - (a.vy + (a.wz * rax - a.wx * raz));
  const rvz = b.vz + (b.wx * rby - b.wy * rbx) - (a.vz + (a.wx * ray - a.wy * rax));
  const vn = rvx * nx + rvy * ny + rvz * nz;
  if (vn >= 0) {
    return;
  }

  const acx = ray * nz - raz * ny;
  const acy = raz * nx - rax * nz;
  const acz = rax * ny - ray * nx;
  const bcx = rby * nz - rbz * ny;
  const bcy = rbz * nx - rbx * nz;
  const bcz = rbx * ny - rby * nx;
  const kNormal =
    2 + (acx * acx + acy * acy + acz * acz + bcx * bcx + bcy * bcy + bcz * bcz) * INV_I;
  const e = -vn > 0.9 ? 0.62 : 0;
  const jn = (-(1 + e) * vn) / kNormal;

  a.vx -= jn * nx;
  a.vy -= jn * ny;
  a.vz -= jn * nz;
  b.vx += jn * nx;
  b.vy += jn * ny;
  b.vz += jn * nz;
  a.wx -= acx * jn * INV_I;
  a.wy -= acy * jn * INV_I;
  a.wz -= acz * jn * INV_I;
  b.wx += bcx * jn * INV_I;
  b.wy += bcy * jn * INV_I;
  b.wz += bcz * jn * INV_I;

  // 接線摩擦
  const tvx = rvx - vn * nx;
  const tvy = rvy - vn * ny;
  const tvz = rvz - vn * nz;
  const tLen = Math.hypot(tvx, tvy, tvz);
  if (tLen > 1e-4) {
    const tx = tvx / tLen;
    const ty = tvy / tLen;
    const tz = tvz / tLen;
    const jt = Math.max(-0.25 * jn, Math.min(0.25 * jn, -tLen / kNormal));
    a.vx -= jt * tx;
    a.vy -= jt * ty;
    a.vz -= jt * tz;
    b.vx += jt * tx;
    b.vy += jt * ty;
    b.vz += jt * tz;
  }

  if (-vn > 0.26 && outEvents) {
    outEvents.push({
      timeMs,
      intensity: Math.max(0.08, Math.min(1, (-vn - 0.2) / 5.0)),
      x: px,
      y: py,
      z: pz,
      kind: "die",
    });
  }
}

function solveDiePair(a, b, ma, mb, outEvents, timeMs) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const dz = b.z - a.z;
  const d = Math.hypot(dx, dy, dz);
  const broad = DIE_HALF * 3.47;
  if (d > broad) {
    return;
  }

  let bestPen = 0;
  let bestP = null;
  let bestN = null;

  // A の 8 頂点を B のローカル空間へ変換
  for (let i = 0; i < 8; i += 1) {
    const ra = rotateVec(ma, CUBE_CORNERS[i]);
    const px = a.x + ra[0];
    const py = a.y + ra[1];
    const pz = a.z + ra[2];
    const loc = rotateVecInv(mb, [px - b.x, py - b.y, pz - b.z]);
    const ox = DIE_HALF - Math.abs(loc[0]);
    const oy = DIE_HALF - Math.abs(loc[1]);
    const oz = DIE_HALF - Math.abs(loc[2]);
    if (ox > 0 && oy > 0 && oz > 0) {
      let pen = ox;
      let ln = [loc[0] >= 0 ? -1 : 1, 0, 0];
      if (oy < pen) {
        pen = oy;
        ln = [0, loc[1] >= 0 ? -1 : 1, 0];
      }
      if (oz < pen) {
        pen = oz;
        ln = [0, 0, loc[2] >= 0 ? -1 : 1];
      }
      if (pen > bestPen) {
        bestPen = pen;
        bestP = [px, py, pz];
        bestN = rotateVec(mb, ln); // A→B 向き
      }
    }
  }

  // B の 8 頂点を A のローカル空間へ変換
  for (let i = 0; i < 8; i += 1) {
    const rb = rotateVec(mb, CUBE_CORNERS[i]);
    const px = b.x + rb[0];
    const py = b.y + rb[1];
    const pz = b.z + rb[2];
    const loc = rotateVecInv(ma, [px - a.x, py - a.y, pz - a.z]);
    const ox = DIE_HALF - Math.abs(loc[0]);
    const oy = DIE_HALF - Math.abs(loc[1]);
    const oz = DIE_HALF - Math.abs(loc[2]);
    if (ox > 0 && oy > 0 && oz > 0) {
      let pen = ox;
      let ln = [loc[0] >= 0 ? 1 : -1, 0, 0];
      if (oy < pen) {
        pen = oy;
        ln = [0, loc[1] >= 0 ? 1 : -1, 0];
      }
      if (oz < pen) {
        pen = oz;
        ln = [0, 0, loc[2] >= 0 ? 1 : -1];
      }
      if (pen > bestPen) {
        bestPen = pen;
        bestP = [px, py, pz];
        bestN = rotateVec(ma, ln); // A→B 向き
      }
    }
  }

  if (bestPen > 0 && bestP && bestN) {
    applyPairImpulse(a, b, bestP[0], bestP[1], bestP[2], bestN[0], bestN[1], bestN[2], bestPen, outEvents, timeMs);
    return;
  }

  // 中心距離下限バックアップ（エッジ同士のすり抜け防止）
  const minCenter = DIE_HALF * 2.02;
  if (d < minCenter && d > 1e-4) {
    const nx = dx / d;
    const ny = dy / d;
    const nz = dz / d;
    applyPairImpulse(
      a,
      b,
      a.x + dx * 0.5,
      a.y + dy * 0.5,
      a.z + dz * 0.5,
      nx,
      ny,
      nz,
      minCenter - d,
      outEvents,
      timeMs,
    );
  }
}

function makeInitialBodies(seedOffset = 0) {
  const side = Math.random() >= 0.5 ? 1 : -1;
  const roll = Math.random();
  const mode = roll < 0.5 ? "swirl" : roll < 0.75 ? "drop" : "bank";
  const bodies = [];

  for (let i = 0; i < 3; i += 1) {
    const q = quatNormalize([
      Math.random() - 0.5,
      Math.random() - 0.5,
      Math.random() - 0.5,
      Math.random() - 0.5,
    ]);
    const wx = (Math.random() < 0.5 ? -1 : 1) * (18 + Math.random() * 20);
    const wy = (Math.random() < 0.5 ? -1 : 1) * (18 + Math.random() * 20);
    const wz = (Math.random() < 0.5 ? -1 : 1) * (16 + Math.random() * 18);

    if (mode === "swirl") {
      // パターン 1: 壁沿い回し投げ（急曲面へ叩き込み 1〜2 周旋回させて落とす）
      const angle = (side > 0 ? 0.35 : Math.PI - 0.35) + (i - 1) * 0.24 + seedOffset * 0.21;
      const startR = 1.05 + Math.random() * 0.25;
      const tx = -Math.sin(angle) * side;
      const ty = Math.cos(angle) * side;
      const swirl = 5.6 + Math.random() * 2.6;
      const radialIn = 1.1 + Math.random() * 0.8;
      bodies.push({
        x: Math.cos(angle) * startR,
        y: Math.sin(angle) * startR,
        z: 3.1 + i * 0.38 + Math.random() * 0.24,
        vx: -Math.cos(angle) * radialIn + tx * swirl,
        vy: -Math.sin(angle) * radialIn + ty * swirl,
        vz: -(2.5 + Math.random() * 1.7),
        wx,
        wy,
        wz,
        q,
      });
    } else if (mode === "drop") {
      // パターン 2: 高所叩きつけ落とし（大きいバウンド＆空中 3 賽衝突）
      const angle = (i * (Math.PI * 2)) / 3 + seedOffset * 0.43 + Math.random() * 0.45;
      const startR = 0.55 + Math.random() * 0.45;
      bodies.push({
        x: Math.cos(angle) * startR,
        y: Math.sin(angle) * startR,
        z: 3.5 + i * 0.28 + Math.random() * 0.2,
        vx: -Math.cos(angle) * (1.2 + Math.random() * 1.4) + (Math.random() - 0.5) * 1.8,
        vy: -Math.sin(angle) * (1.2 + Math.random() * 1.4) + (Math.random() - 0.5) * 1.8,
        vz: -(4.2 + Math.random() * 2.2),
        wx,
        wy,
        wz,
        q,
      });
    } else {
      // パターン 3: 対角壁バウンド（対面急壁へ横切るように撃ち込む）
      const angle = (side > 0 ? 0.25 : Math.PI + 0.25) + seedOffset * 0.27;
      const oppX = -Math.cos(angle);
      const oppY = -Math.sin(angle);
      const perpX = -oppY;
      const perpY = oppX;
      const startR = 1.02 + Math.random() * 0.22;
      const across = 5.2 + Math.random() * 2.2;
      const lat = (i - 1) * 0.34;
      bodies.push({
        x: Math.cos(angle) * startR + perpX * lat,
        y: Math.sin(angle) * startR + perpY * lat,
        z: 3.15 + i * 0.32 + Math.random() * 0.2,
        vx: oppX * across + perpX * (Math.random() - 0.5) * 1.8,
        vy: oppY * across + perpY * (Math.random() - 0.5) * 1.8,
        vz: -(2.1 + Math.random() * 1.4),
        wx,
        wy,
        wz,
        q,
      });
    }
  }
  return bodies;
}

function stepPhysicsOnce(bodies, outEvents, timeMs) {
  for (const b of bodies) {
    b.vz += GRAVITY * SUB_DT;
    b.vx *= 0.99975;
    b.vy *= 0.99975;
    b.vz *= 0.99985;
    b.wx *= 0.9996;
    b.wy *= 0.9996;
    b.wz *= 0.9996;
    b.x += b.vx * SUB_DT;
    b.y += b.vy * SUB_DT;
    b.z += b.vz * SUB_DT;
    b.q = quatIntegrate(b.q, b.wx, b.wy, b.wz, SUB_DT);
  }

  for (let iter = 0; iter < 2; iter += 1) {
    const mats = bodies.map((b) => quatToMat3(b.q));
    for (let bi = 0; bi < bodies.length; bi += 1) {
      const b = bodies[bi];
      const m = mats[bi];
      let grounded = false;
      for (let ci = 0; ci < 8; ci += 1) {
        const rvec = rotateVec(m, CUBE_CORNERS[ci]);
        const px = b.x + rvec[0];
        const py = b.y + rvec[1];
        const pz = b.z + rvec[2];
        const pr = Math.hypot(px, py);
        const hFloor = bowlHeight(pr);
        if (pz < hFloor) {
          grounded = true;
          const n = bowlNormal(px, py);
          const pen = (hFloor - pz) * n[2];
          b.x += n[0] * pen * 0.78;
          b.y += n[1] * pen * 0.78;
          b.z += n[2] * pen * 0.78;
          const isSteep = pr > 1.05;
          applyContactImpulse(
            b,
            rvec[0],
            rvec[1],
            rvec[2],
            n[0],
            n[1],
            n[2],
            isSteep ? 0.62 : 0.52,
            isSteep ? 0.22 : 0.30,
            iter === 0 ? outEvents : null,
            timeMs,
            "bowl",
          );
        }
        if (pz < 2.4 && pr > BOWL_WALL_R) {
          const nx = -px / pr;
          const ny = -py / pr;
          const pen = pr - BOWL_WALL_R;
          b.x += nx * pen * 0.88;
          b.y += ny * pen * 0.88;
          applyContactImpulse(
            b,
            rvec[0],
            rvec[1],
            rvec[2],
            nx,
            ny,
            0.06,
            0.62,
            0.22,
            iter === 0 ? outEvents : null,
            timeMs,
            "bowl",
          );
        }
      }
      if (grounded) {
        const spd = Math.hypot(b.vx, b.vy, b.vz);
        const angSpd = Math.hypot(b.wx, b.wy, b.wz);
        // 接地かつ低速時のみ微小な転がり抵抗を与えてキレ良く止める
        if (spd < 1.25) {
          b.vx *= 0.994;
          b.vy *= 0.994;
          b.wx *= 0.994;
          b.wy *= 0.994;
          b.wz *= 0.994;
        }
        if (spd < 0.85 && angSpd < 2.5) {
          const top = topAxisInfo(m);
          if (top.dot < 0.94) {
            const la = LOCAL_AXES[top.axis];
            const wa = rotateVec(m, la);
            const bn = bowlNormal(b.x, b.y);
            const tx = wa[1] * bn[2] - wa[2] * bn[1];
            const ty = wa[2] * bn[0] - wa[0] * bn[2];
            const tz = wa[0] * bn[1] - wa[1] * bn[0];
            b.wx += tx * 18 * SUB_DT;
            b.wy += ty * 18 * SUB_DT;
            b.wz += tz * 18 * SUB_DT;
          }
        }
      }
    }

    solveDiePair(bodies[0], bodies[1], mats[0], mats[1], iter === 0 ? outEvents : null, timeMs);
    solveDiePair(bodies[0], bodies[2], mats[0], mats[2], iter === 0 ? outEvents : null, timeMs);
    solveDiePair(bodies[1], bodies[2], mats[1], mats[2], iter === 0 ? outEvents : null, timeMs);
  }
}

function runSingleSimulation(seedOffset) {
  const bodies = makeInitialBodies(seedOffset);
  const frames = [];
  const events = [];
  let quietCount = 0;

  for (let f = 0; f < MAX_FRAMES; f += 1) {
    const timeMs = f * FRAME_DT * 1000;
    for (let s = 0; s < SUBSTEPS; s += 1) {
      stepPhysicsOnce(bodies, events, timeMs + s * SUB_DT * 1000);
    }
    frames.push(bodies.map((b) => ({ pos: [b.x, b.y, b.z], quat: [b.q[0], b.q[1], b.q[2], b.q[3]] })));

    const maxLin = Math.max(...bodies.map((b) => Math.hypot(b.vx, b.vy, b.vz)));
    const maxAng = Math.max(...bodies.map((b) => Math.hypot(b.wx, b.wy, b.wz)));
    if (f > 62 && maxLin < 0.09 && maxAng < 0.28) {
      quietCount += 1;
      if (quietCount >= SETTLE_STREAK) {
        break;
      }
    } else {
      quietCount = 0;
    }
  }

  // 最終フレームの姿勢品質検証（全賽平坦＆底面圏内＆非重複）
  const last = frames[frames.length - 1];
  let valid = true;
  for (let i = 0; i < 3; i += 1) {
    const info = topAxisInfo(quatToMat3(last[i].quat));
    if (info.dot < 0.90 || Math.hypot(last[i].pos[0], last[i].pos[1]) > 1.12) {
      valid = false;
      break;
    }
    for (let j = i + 1; j < 3; j += 1) {
      if (Math.hypot(last[i].pos[0] - last[j].pos[0], last[i].pos[1] - last[j].pos[1]) < DIE_HALF * 2.02) {
        valid = false;
      }
    }
  }
  return { frames, events, valid };
}

function dedupeEvents(rawEvents) {
  const out = [];
  let lastBowl = -100;
  let lastDie = -100;
  for (const ev of rawEvents) {
    if (out.length >= 44) {
      break;
    }
    if (ev.kind === "die") {
      if (ev.timeMs - lastDie >= 18) {
        lastDie = ev.timeMs;
        out.push(ev);
      }
    } else if (ev.timeMs - lastBowl >= 22) {
      lastBowl = ev.timeMs;
      out.push(ev);
    }
  }
  return out;
}

export function simulateThrow(targetDice) {
  const targets = targetDice && targetDice.length === 3 ? targetDice.slice(0, 3) : [1, 2, 3];
  let best = null;
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const res = runSingleSimulation(attempt);
    best = res;
    if (res.valid) {
      break;
    }
  }

  const last = best.frames[best.frames.length - 1];
  const faceMaps = last.map((d, idx) => {
    const info = topAxisInfo(quatToMat3(d.quat));
    return computeFaceMap(info.axis, targets[idx]);
  });

  return {
    frames: best.frames,
    events: dedupeEvents(best.events),
    faceMaps,
    durationMs: Math.max(1150, (best.frames.length - 1) * FRAME_DT * 1000),
  };
}

export function buildSettledPose(targetDice) {
  const targets = targetDice && targetDice.length === 3 ? targetDice.slice(0, 3) : [4, 5, 6];
  const spots = [
    { x: -0.46, y: -0.22, yaw: -0.34 },
    { x: 0.06, y: 0.40, yaw: 0.24 },
    { x: 0.50, y: -0.26, yaw: 0.44 },
  ];
  const dice = spots.map((sp, idx) => {
    const r = Math.hypot(sp.x, sp.y);
    const n = bowlNormal(sp.x, sp.y);
    const qYaw = quatFromAxisAngle(0, 0, 1, sp.yaw);
    const tiltAxis = [-n[1], n[0], 0];
    const tiltSin = Math.hypot(tiltAxis[0], tiltAxis[1]);
    const qTilt = tiltSin > 1e-4 ? quatFromAxisAngle(tiltAxis[0], tiltAxis[1], 0, Math.asin(Math.min(1, tiltSin))) : [0, 0, 0, 1];
    const q = quatNormalize(quatMul(qTilt, qYaw));
    const m = quatToMat3(q);
    const top = topAxisInfo(m);
    const z = bowlHeight(r) + DIE_HALF * 0.99;
    return {
      pos: [sp.x, sp.y, z],
      quat: q,
      faceMap: computeFaceMap(top.axis, targets[idx]),
    };
  });
  return { dice };
}
