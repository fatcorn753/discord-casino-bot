/**
 * ゼロ依存リアルタイム WebGL 3D ベベルサイコロレンダラ（Blender 漆丼カメラ・照明・5 素材整合）。
 * WebGL 非対応環境では同一 3D 剛体座標を用いた Canvas2D ソフトウェア 3D 描画へ自動フォールバック。
 */
import { DIE_HALF, bowlHeight, quatToMat3 } from "./chinchiro_physics.js";

const DEFAULT_MATS = {
  ivory: { body: "#ebe2cc", pip: "#181515", one: "#b81d29", rim: "#fff9e6", metallic: 0.06, shininess: 48 },
  gold: { body: "#e0aa36", pip: "#1e1208", one: "#b41d26", rim: "#fff2b2", metallic: 0.72, shininess: 86 },
  ruby: { body: "#9c1228", pip: "#f7f2e8", one: "#f7ca44", rim: "#ff8ca0", metallic: 0.18, shininess: 96 },
  obsidian: { body: "#1d1f28", pip: "#e6b340", one: "#d92638", rim: "#9fb0cc", metallic: 0.42, shininess: 76 },
  frost: { body: "#9fd4ee", pip: "#11284a", one: "#c41e32", rim: "#ffffff", metallic: 0.12, shininess: 82 },
};

const PIP_COORDS = {
  1: [[0, 0]],
  2: [[-0.5, -0.5], [0.5, 0.5]],
  3: [[-0.5, -0.5], [0, 0], [0.5, 0.5]],
  4: [[-0.5, -0.5], [0.5, -0.5], [-0.5, 0.5], [0.5, 0.5]],
  5: [[-0.5, -0.5], [0.5, -0.5], [0, 0], [-0.5, 0.5], [0.5, 0.5]],
  6: [[-0.5, -0.56], [0.5, -0.56], [-0.5, 0], [0.5, 0], [-0.5, 0.56], [0.5, 0.56]],
};

function hexToRgb01(hex) {
  const s = String(hex || "#ebe2cc").replace("#", "");
  const n = parseInt(s, 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

function normalize3(v) {
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / len, v[1] / len, v[2] / len];
}

function cross3(a, b) {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}

function dot3(a, b) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function perspectiveMat(fovDeg, aspect, near, far) {
  const f = 1 / Math.tan((fovDeg * Math.PI) / 360);
  const nf = 1 / (near - far);
  return new Float32Array([
    f / aspect, 0, 0, 0,
    0, f, 0, 0,
    0, 0, (far + near) * nf, -1,
    0, 0, 2 * far * near * nf, 0,
  ]);
}

function lookAtMat(eye, center, up) {
  const z = normalize3([eye[0] - center[0], eye[1] - center[1], eye[2] - center[2]]);
  const x = normalize3(cross3(up, z));
  const y = cross3(z, x);
  return new Float32Array([
    x[0], y[0], z[0], 0,
    x[1], y[1], z[1], 0,
    x[2], y[2], z[2], 0,
    -dot3(x, eye), -dot3(y, eye), -dot3(z, eye), 1,
  ]);
}

function modelFromPosQuat(pos, quat) {
  const m = quatToMat3(quat);
  // WebGL 列優先 4x4 行列
  return new Float32Array([
    m[0], m[3], m[6], 0,
    m[1], m[4], m[7], 0,
    m[2], m[5], m[8], 0,
    pos[0], pos[1], pos[2], 1,
  ]);
}

function mulMat4(a, b) {
  const out = new Float32Array(16);
  for (let c = 0; c < 4; c += 1) {
    for (let r = 0; r < 4; r += 1) {
      out[c * 4 + r] =
        a[0 * 4 + r] * b[c * 4 + 0] +
        a[1 * 4 + r] * b[c * 4 + 1] +
        a[2 * 4 + r] * b[c * 4 + 2] +
        a[3 * 4 + r] * b[c * 4 + 3];
    }
  }
  return out;
}

// 丸角ベベル立方体メッシュ（6 面 × 8×8 分割、12 辺フィレット + 8 球面角）
function buildRoundedCubeMesh(half = DIE_HALF, bevelFrac = 0.22, segs = 8) {
  const inner = 1 - bevelFrac;
  const positions = [];
  const normals = [];
  const uvs = [];
  const faceIds = [];
  const indices = [];

  // faceId: 0=+X, 1=-X, 2=+Y, 3=-Y, 4=+Z, 5=-Z（n, right, up が右手系外向き）
  const faces = [
    { id: 0, n: [1, 0, 0], u: [0, 1, 0], v: [0, 0, 1] },
    { id: 1, n: [-1, 0, 0], u: [0, -1, 0], v: [0, 0, 1] },
    { id: 2, n: [0, 1, 0], u: [-1, 0, 0], v: [0, 0, 1] },
    { id: 3, n: [0, -1, 0], u: [1, 0, 0], v: [0, 0, 1] },
    { id: 4, n: [0, 0, 1], u: [1, 0, 0], v: [0, 1, 0] },
    { id: 5, n: [0, 0, -1], u: [1, 0, 0], v: [0, -1, 0] },
  ];

  const stride = segs + 1;
  for (const face of faces) {
    const base = positions.length / 3;
    for (let j = 0; j <= segs; j += 1) {
      const vt = j / segs;
      const sv = vt * 2 - 1;
      for (let i = 0; i <= segs; i += 1) {
        const ut = i / segs;
        const su = ut * 2 - 1;
        const px = face.n[0] + face.u[0] * su + face.v[0] * sv;
        const py = face.n[1] + face.u[1] * su + face.v[1] * sv;
        const pz = face.n[2] + face.u[2] * su + face.v[2] * sv;

        const cx = Math.max(-inner, Math.min(inner, px));
        const cy = Math.max(-inner, Math.min(inner, py));
        const cz = Math.max(-inner, Math.min(inner, pz));
        const dx = px - cx;
        const dy = py - cy;
        const dz = pz - cz;
        const dl = Math.hypot(dx, dy, dz) || 1;
        const nx = dx / dl;
        const ny = dy / dl;
        const nz = dz / dl;

        positions.push((cx + nx * bevelFrac) * half, (cy + ny * bevelFrac) * half, (cz + nz * bevelFrac) * half);
        normals.push(nx, ny, nz);
        uvs.push(ut, 1 - vt);
        faceIds.push(face.id);
      }
    }
    for (let j = 0; j < segs; j += 1) {
      for (let i = 0; i < segs; i += 1) {
        const a = base + j * stride + i;
        const b = a + 1;
        const c = a + stride;
        const d = c + 1;
        indices.push(a, b, d, a, d, c);
      }
    }
  }

  return {
    positions: new Float32Array(positions),
    normals: new Float32Array(normals),
    uvs: new Float32Array(uvs),
    faceIds: new Float32Array(faceIds),
    indices: new Uint16Array(indices),
  };
}

function buildPipAtlasCanvas(matSpec) {
  const tile = 256;
  const cvs = document.createElement("canvas");
  cvs.width = tile * 6;
  cvs.height = tile;
  const ctx = cvs.getContext("2d");

  for (let face = 1; face <= 6; face += 1) {
    const ox = (face - 1) * tile;
    ctx.save();
    ctx.translate(ox, 0);
    ctx.fillStyle = matSpec.body;
    ctx.fillRect(0, 0, tile, tile);

    // 面ごとの微細な縁陰影（ベベル境目が立体的に見える）
    const grad = ctx.createRadialGradient(tile * 0.5, tile * 0.5, tile * 0.16, tile * 0.5, tile * 0.5, tile * 0.72);
    grad.addColorStop(0, "rgba(255,255,255,0.06)");
    grad.addColorStop(1, "rgba(0,0,0,0.16)");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, tile, tile);

    const pipR = face === 1 ? tile * 0.165 : tile * 0.088;
    const fill = face === 1 ? matSpec.one : matSpec.pip;
    for (const [px, py] of PIP_COORDS[face]) {
      const cx = tile * 0.5 + px * tile * 0.52;
      const cy = tile * 0.5 + py * tile * 0.52;

      // 彫り込みの縁シャドウ
      ctx.beginPath();
      ctx.arc(cx, cy, pipR * 1.12, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(0,0,0,0.28)";
      ctx.fill();

      // 本体エナメル塗り
      const pg = ctx.createRadialGradient(cx - pipR * 0.25, cy - pipR * 0.28, pipR * 0.1, cx, cy, pipR);
      pg.addColorStop(0, fill);
      pg.addColorStop(0.85, fill);
      pg.addColorStop(1, "rgba(0,0,0,0.35)");
      ctx.beginPath();
      ctx.arc(cx, cy, pipR, 0, Math.PI * 2);
      ctx.fillStyle = pg;
      ctx.fill();

      // 漆っぽい小さなハイライト
      ctx.beginPath();
      ctx.arc(cx - pipR * 0.3, cy - pipR * 0.32, pipR * 0.24, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(255,255,255,0.32)";
      ctx.fill();
    }
    ctx.restore();
  }
  return cvs;
}

const DICE_VERT = `
attribute vec3 aPos;
attribute vec3 aNormal;
attribute vec2 aUv;
attribute float aFaceId;

uniform mat4 uViewProj;
uniform mat4 uModel;

varying vec3 vWorldPos;
varying vec3 vNormal;
varying vec2 vUv;
varying float vFaceId;

void main() {
  vec4 wp = uModel * vec4(aPos, 1.0);
  vWorldPos = wp.xyz;
  vNormal = normalize(mat3(uModel[0].xyz, uModel[1].xyz, uModel[2].xyz) * aNormal);
  vUv = aUv;
  vFaceId = aFaceId;
  gl_Position = uViewProj * wp;
}
`;

const DICE_FRAG = `
precision mediump float;

varying vec3 vWorldPos;
varying vec3 vNormal;
varying vec2 vUv;
varying float vFaceId;

uniform sampler2D uAtlas;
uniform vec3 uEye;
uniform vec3 uRimColor;
uniform float uMetallic;
uniform float uShininess;
uniform float uFaceVals[6];

void main() {
  int fid = int(vFaceId + 0.5);
  float val = uFaceVals[0];
  if (fid == 1) val = uFaceVals[1];
  else if (fid == 2) val = uFaceVals[2];
  else if (fid == 3) val = uFaceVals[3];
  else if (fid == 4) val = uFaceVals[4];
  else if (fid == 5) val = uFaceVals[5];

  vec2 uv = clamp(vUv, 0.015, 0.985);
  vec2 atlasUv = vec2((val - 1.0 + uv.x) / 6.0, uv.y);
  vec3 albedo = texture2D(uAtlas, atlasUv).rgb;

  vec3 N = normalize(vNormal);
  vec3 V = normalize(uEye - vWorldPos);
  vec3 L1 = normalize(vec3(-1.8, 1.9, 5.2));
  vec3 L2 = normalize(vec3(2.4, -1.8, 3.8));
  vec3 H1 = normalize(L1 + V);
  vec3 H2 = normalize(L2 + V);

  float d1 = max(dot(N, L1), 0.0);
  float d2 = max(dot(N, L2), 0.0);
  float s1 = pow(max(dot(N, H1), 0.0), uShininess);
  float s2 = pow(max(dot(N, H2), 0.0), uShininess * 0.7) * 0.55;
  float fresnel = pow(1.0 - max(dot(N, V), 0.0), 3.2);

  // 赤漆丼からの温かいバウンス光（下面・側面を照らす）
  float bounce = max(-N.z, 0.0) * 0.65 + (1.0 - abs(N.z)) * 0.25;
  vec3 ambient = albedo * (0.28 + 0.14 * max(N.z, 0.0)) + albedo * vec3(0.55, 0.10, 0.08) * bounce;
  vec3 diff = albedo * (d1 * vec3(1.0, 0.93, 0.80) * 0.86 + d2 * vec3(0.86, 0.92, 1.0) * 0.34);
  vec3 specColor = mix(vec3(1.0, 0.97, 0.90), albedo * 1.2 + vec3(0.25), uMetallic);
  vec3 spec = specColor * (s1 * (0.55 + 0.55 * uMetallic) + s2 * 0.45);
  vec3 rim = uRimColor * fresnel * (0.22 + 0.25 * uMetallic);

  vec3 col = ambient + diff + spec + rim;
  gl_FragColor = vec4(col, 1.0);
}
`;

const DISC_VERT = `
attribute vec2 aQuad;
uniform mat4 uViewProj;
uniform vec3 uCenter;
uniform float uRadius;
varying vec2 vLocal;

void main() {
  vLocal = aQuad;
  vec3 wp = uCenter + vec3(aQuad * uRadius, 0.0);
  gl_Position = uViewProj * vec4(wp, 1.0);
}
`;

const DISC_FRAG = `
precision mediump float;
varying vec2 vLocal;
uniform vec3 uColor;
uniform float uAlpha;
uniform float uRingMode;

void main() {
  float d = length(vLocal);
  if (uRingMode > 0.5) {
    float band = smoothstep(0.68, 0.82, d) * (1.0 - smoothstep(0.88, 1.0, d));
    gl_FragColor = vec4(uColor * band * uAlpha, band * uAlpha);
    return;
  }
  float soft = (1.0 - smoothstep(0.12, 1.0, d)) * uAlpha;
  gl_FragColor = vec4(uColor * soft, soft);
}
`;

function compileShader(gl, type, src) {
  const sh = gl.createShader(type);
  gl.shaderSource(sh, src);
  gl.compileShader(sh);
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
    const info = gl.getShaderInfoLog(sh) || "shader compile error";
    gl.deleteShader(sh);
    throw new Error(info);
  }
  return sh;
}

function linkProgram(gl, vsSrc, fsSrc) {
  const prog = gl.createProgram();
  const vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    const info = gl.getProgramInfoLog(prog) || "program link error";
    gl.deleteProgram(prog);
    throw new Error(info);
  }
  return prog;
}

export class Chinchiro3DRenderer {
  constructor(canvas, materialsConfig = null) {
    this.canvas = canvas;
    this.materials = { ...DEFAULT_MATS, ...(materialsConfig || {}) };
    this.mode = "none";
    this.gl = null;
    this.ctx2d = null;
    this._texCache = new Map();
    this._eye = [0, -0.55, 7.6];
    this._target = [0, 0, 0.15];
    this._view = lookAtMat(this._eye, this._target, [0, 1, 0]);
    this._proj = perspectiveMat(28.5, 1, 0.5, 30);
    this._viewProj = mulMat4(this._proj, this._view);

    this._initContext();
  }

  _initContext() {
    if (!this.canvas) {
      return;
    }
    let gl = null;
    try {
      const opts = { alpha: true, antialias: true, premultipliedAlpha: true };
      gl = this.canvas.getContext("webgl", opts) || this.canvas.getContext("experimental-webgl", opts);
    } catch {
      gl = null;
    }
    if (gl) {
      try {
        this.gl = gl;
        this._setupWebGL(gl);
        this.mode = "webgl";
        return;
      } catch {
        this.gl = null;
      }
    }
    // WebGL が利用できない環境のみ Canvas2D を取得（同一 Canvas 競合回避）
    this.ctx2d = this.canvas.getContext("2d");
    this.mode = this.ctx2d ? "canvas2d" : "none";
  }

  _setupWebGL(gl) {
    this._diceProg = linkProgram(gl, DICE_VERT, DICE_FRAG);
    this._discProg = linkProgram(gl, DISC_VERT, DISC_FRAG);

    const mesh = buildRoundedCubeMesh(DIE_HALF, 0.22, 8);
    this._indexCount = mesh.indices.length;

    const makeBuf = (target, data) => {
      const buf = gl.createBuffer();
      gl.bindBuffer(target, buf);
      gl.bufferData(target, data, gl.STATIC_DRAW);
      return buf;
    };

    this._posBuf = makeBuf(gl.ARRAY_BUFFER, mesh.positions);
    this._normBuf = makeBuf(gl.ARRAY_BUFFER, mesh.normals);
    this._uvBuf = makeBuf(gl.ARRAY_BUFFER, mesh.uvs);
    this._faceBuf = makeBuf(gl.ARRAY_BUFFER, mesh.faceIds);
    this._idxBuf = makeBuf(gl.ELEMENT_ARRAY_BUFFER, mesh.indices);
    this._quadBuf = makeBuf(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]));

    this._diceLoc = {
      aPos: gl.getAttribLocation(this._diceProg, "aPos"),
      aNormal: gl.getAttribLocation(this._diceProg, "aNormal"),
      aUv: gl.getAttribLocation(this._diceProg, "aUv"),
      aFaceId: gl.getAttribLocation(this._diceProg, "aFaceId"),
      uViewProj: gl.getUniformLocation(this._diceProg, "uViewProj"),
      uModel: gl.getUniformLocation(this._diceProg, "uModel"),
      uAtlas: gl.getUniformLocation(this._diceProg, "uAtlas"),
      uEye: gl.getUniformLocation(this._diceProg, "uEye"),
      uRimColor: gl.getUniformLocation(this._diceProg, "uRimColor"),
      uMetallic: gl.getUniformLocation(this._diceProg, "uMetallic"),
      uShininess: gl.getUniformLocation(this._diceProg, "uShininess"),
      uFaceVals: gl.getUniformLocation(this._diceProg, "uFaceVals"),
    };

    this._discLoc = {
      aQuad: gl.getAttribLocation(this._discProg, "aQuad"),
      uViewProj: gl.getUniformLocation(this._discProg, "uViewProj"),
      uCenter: gl.getUniformLocation(this._discProg, "uCenter"),
      uRadius: gl.getUniformLocation(this._discProg, "uRadius"),
      uColor: gl.getUniformLocation(this._discProg, "uColor"),
      uAlpha: gl.getUniformLocation(this._discProg, "uAlpha"),
      uRingMode: gl.getUniformLocation(this._discProg, "uRingMode"),
    };

    gl.enable(gl.DEPTH_TEST);
    gl.enable(gl.CULL_FACE);
    gl.cullFace(gl.BACK);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.clearColor(0, 0, 0, 0);
  }

  _getAtlasTexture(gl, matName) {
    const key = this.materials[matName] ? matName : "ivory";
    let tex = this._texCache.get(key);
    if (tex) {
      return tex;
    }
    const cvs = buildPipAtlasCanvas(this.materials[key]);
    tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    // 1536x256 は WebGL 1.0 で非 2 のべき乗 (NPOT) のためミップマップ禁止（黒テクスチャ回避）
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, cvs);
    this._texCache.set(key, tex);
    return tex;
  }

  _resize() {
    const rect = this.canvas.getBoundingClientRect();
    const w = Math.max(220, Math.round(rect.width || 380));
    const h = Math.max(220, Math.round(rect.height || 380));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const pw = Math.floor(w * dpr);
    const ph = Math.floor(h * dpr);
    if (this.canvas.width !== pw || this.canvas.height !== ph) {
      this.canvas.width = pw;
      this.canvas.height = ph;
    }
    this._proj = perspectiveMat(28.5, w / h, 0.5, 30);
    this._viewProj = mulMat4(this._proj, this._view);
    if (this.gl) {
      this.gl.viewport(0, 0, pw, ph);
    } else if (this.ctx2d) {
      this.ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    return { w, h };
  }

  render(diceList, matName = "ivory", ripples = []) {
    if (this.mode === "webgl" && this.gl) {
      this._renderWebGL(diceList, matName, ripples);
    } else if (this.mode === "canvas2d" && this.ctx2d) {
      this._renderCanvas2D(diceList, matName, ripples);
    }
  }

  _renderWebGL(diceList, matName, ripples) {
    const gl = this.gl;
    this._resize();
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

    const key = this.materials[matName] ? matName : "ivory";
    const matSpec = this.materials[key];
    const rimRgb = hexToRgb01(matSpec.rim);

    // 1. ソフト接地影 + 波紋（深度書き込みオフ）
    gl.useProgram(this._discProg);
    gl.depthMask(false);
    gl.uniformMatrix4fv(this._discLoc.uViewProj, false, this._viewProj);
    gl.bindBuffer(gl.ARRAY_BUFFER, this._quadBuf);
    gl.enableVertexAttribArray(this._discLoc.aQuad);
    gl.vertexAttribPointer(this._discLoc.aQuad, 2, gl.FLOAT, false, 0, 0);

    for (const rp of ripples || []) {
      const p = rp.life / rp.maxLife;
      if (p >= 1) {
        continue;
      }
      const rz = bowlHeight(Math.hypot(rp.x, rp.y)) + 0.014;
      gl.uniform3f(this._discLoc.uCenter, rp.x, rp.y, rz);
      gl.uniform1f(this._discLoc.uRadius, 0.14 + p * 0.44);
      gl.uniform3f(this._discLoc.uColor, 0.98, 0.88, 0.58);
      gl.uniform1f(this._discLoc.uAlpha, (1 - p) * 0.52);
      gl.uniform1f(this._discLoc.uRingMode, 1.0);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }

    for (const d of diceList) {
      const sx = d.pos[0] + 0.055;
      const sy = d.pos[1] - 0.055;
      const floorZ = bowlHeight(Math.hypot(d.pos[0], d.pos[1]));
      const hAbove = Math.max(0, d.pos[2] - floorZ - DIE_HALF);
      const radius = DIE_HALF * (1.42 + hAbove * 0.42);
      const alpha = Math.max(0.16, 0.52 - hAbove * 0.2);
      gl.uniform3f(this._discLoc.uCenter, sx, sy, floorZ + 0.01);
      gl.uniform1f(this._discLoc.uRadius, radius);
      gl.uniform3f(this._discLoc.uColor, 0.0, 0.0, 0.0);
      gl.uniform1f(this._discLoc.uAlpha, alpha);
      gl.uniform1f(this._discLoc.uRingMode, 0.0);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }

    gl.disableVertexAttribArray(this._discLoc.aQuad);
    gl.depthMask(true);

    // 2. 3D ベベルサイコロ本体
    gl.useProgram(this._diceProg);
    gl.uniformMatrix4fv(this._diceLoc.uViewProj, false, this._viewProj);
    gl.uniform3f(this._diceLoc.uEye, this._eye[0], this._eye[1], this._eye[2]);
    gl.uniform3f(this._diceLoc.uRimColor, rimRgb[0], rimRgb[1], rimRgb[2]);
    gl.uniform1f(this._diceLoc.uMetallic, matSpec.metallic ?? 0.1);
    gl.uniform1f(this._diceLoc.uShininess, matSpec.shininess ?? 56);

    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this._getAtlasTexture(gl, key));
    gl.uniform1i(this._diceLoc.uAtlas, 0);

    const bindAttr = (buf, loc, size) => {
      if (loc < 0) {
        return;
      }
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, size, gl.FLOAT, false, 0, 0);
    };
    bindAttr(this._posBuf, this._diceLoc.aPos, 3);
    bindAttr(this._normBuf, this._diceLoc.aNormal, 3);
    bindAttr(this._uvBuf, this._diceLoc.aUv, 2);
    bindAttr(this._faceBuf, this._diceLoc.aFaceId, 1);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, this._idxBuf);

    for (const d of diceList) {
      gl.uniformMatrix4fv(this._diceLoc.uModel, false, modelFromPosQuat(d.pos, d.quat));
      gl.uniform1fv(this._diceLoc.uFaceVals, new Float32Array(d.faceMap));
      gl.drawElements(gl.TRIANGLES, this._indexCount, gl.UNSIGNED_SHORT, 0);
    }
  }

  // WebGL 不可環境向けソフトウェア 3D フォールバック
  _renderCanvas2D(diceList, matName, ripples) {
    const ctx = this.ctx2d;
    const { w, h } = this._resize();
    ctx.clearRect(0, 0, w, h);
    const matSpec = this.materials[matName] || DEFAULT_MATS.ivory;

    const project = (wp) => {
      const x = wp[0];
      const y = wp[1];
      const z = wp[2];
      const vp = this._viewProj;
      const cx = vp[0] * x + vp[4] * y + vp[8] * z + vp[12];
      const cy = vp[1] * x + vp[5] * y + vp[9] * z + vp[13];
      const cw = vp[3] * x + vp[7] * y + vp[11] * z + vp[15];
      return { x: (cx / cw * 0.5 + 0.5) * w, y: (0.5 - cy / cw * 0.5) * h, z: cw };
    };

    for (const rp of ripples || []) {
      const p = rp.life / rp.maxLife;
      if (p >= 1) {
        continue;
      }
      const pt = project([rp.x, rp.y, bowlHeight(Math.hypot(rp.x, rp.y)) + 0.01]);
      ctx.strokeStyle = `rgba(249,230,172,${(1 - p) * 0.45})`;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 10 + p * 36, 0, Math.PI * 2);
      ctx.stroke();
    }

    const faceDefs = [
      { id: 0, n: [1, 0, 0], c: [[1, -1, -1], [1, 1, -1], [1, 1, 1], [1, -1, 1]] },
      { id: 1, n: [-1, 0, 0], c: [[-1, 1, -1], [-1, -1, -1], [-1, -1, 1], [-1, 1, 1]] },
      { id: 2, n: [0, 1, 0], c: [[1, 1, -1], [-1, 1, -1], [-1, 1, 1], [1, 1, 1]] },
      { id: 3, n: [0, -1, 0], c: [[-1, -1, -1], [1, -1, -1], [1, -1, 1], [-1, -1, 1]] },
      { id: 4, n: [0, 0, 1], c: [[-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]] },
      { id: 5, n: [0, 0, -1], c: [[-1, 1, -1], [1, 1, -1], [1, -1, -1], [-1, -1, -1]] },
    ];
    const light = normalize3([-1.8, 1.9, 5.2]);
    const sorted = [...diceList].sort((a, b) => a.pos[2] - b.pos[2] || b.pos[1] - a.pos[1]);

    for (const d of sorted) {
      const m = quatToMat3(d.quat);
      const tf = (v) => [
        d.pos[0] + (m[0] * v[0] + m[1] * v[1] + m[2] * v[2]) * DIE_HALF,
        d.pos[1] + (m[3] * v[0] + m[4] * v[1] + m[5] * v[2]) * DIE_HALF,
        d.pos[2] + (m[6] * v[0] + m[7] * v[1] + m[8] * v[2]) * DIE_HALF,
      ];
      const shPt = project([d.pos[0] + 0.05, d.pos[1] - 0.05, bowlHeight(Math.hypot(d.pos[0], d.pos[1])) + 0.01]);
      ctx.fillStyle = "rgba(0,0,0,0.38)";
      ctx.beginPath();
      ctx.arc(shPt.x, shPt.y, w * 0.09, 0, Math.PI * 2);
      ctx.fill();

      const quads = [];
      for (const fd of faceDefs) {
        const wn = [
          m[0] * fd.n[0] + m[1] * fd.n[1] + m[2] * fd.n[2],
          m[3] * fd.n[0] + m[4] * fd.n[1] + m[5] * fd.n[2],
          m[6] * fd.n[0] + m[7] * fd.n[1] + m[8] * fd.n[2],
        ];
        const centerW = [d.pos[0] + wn[0] * DIE_HALF, d.pos[1] + wn[1] * DIE_HALF, d.pos[2] + wn[2] * DIE_HALF];
        const toEye = [this._eye[0] - centerW[0], this._eye[1] - centerW[1], this._eye[2] - centerW[2]];
        if (dot3(wn, toEye) <= 0) {
          continue;
        }
        const pts = fd.c.map((v) => project(tf(v)));
        quads.push({ pts, wn, val: d.faceMap[fd.id], depth: pts.reduce((s, p) => s + p.z, 0) / 4 });
      }
      quads.sort((a, b) => b.depth - a.depth);
      for (const q of quads) {
        const shade = 0.55 + Math.max(0, dot3(q.wn, light)) * 0.45;
        const rgb = hexToRgb01(matSpec.body);
        ctx.fillStyle = `rgb(${Math.round(rgb[0] * 255 * shade)},${Math.round(rgb[1] * 255 * shade)},${Math.round(rgb[2] * 255 * shade)})`;
        ctx.strokeStyle = "rgba(0,0,0,0.35)";
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(q.pts[0].x, q.pts[0].y);
        for (let i = 1; i < 4; i += 1) {
          ctx.lineTo(q.pts[i].x, q.pts[i].y);
        }
        ctx.closePath();
        ctx.fill();
        ctx.stroke();

        const cx = q.pts.reduce((s, p) => s + p.x, 0) / 4;
        const cy = q.pts.reduce((s, p) => s + p.y, 0) / 4;
        ctx.fillStyle = q.val === 1 ? matSpec.one : matSpec.pip;
        ctx.font = `bold ${Math.round(w * 0.048)}px sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(q.val), cx, cy);
      }
    }
  }

  destroy() {
    if (this.gl) {
      const gl = this.gl;
      for (const tex of this._texCache.values()) {
        gl.deleteTexture(tex);
      }
      this._texCache.clear();
      for (const b of [this._posBuf, this._normBuf, this._uvBuf, this._faceBuf, this._idxBuf, this._quadBuf]) {
        if (b) {
          gl.deleteBuffer(b);
        }
      }
      if (this._diceProg) {
        gl.deleteProgram(this._diceProg);
      }
      if (this._discProg) {
        gl.deleteProgram(this._discProg);
      }
      this.gl = null;
    }
    this.ctx2d = null;
  }
}
