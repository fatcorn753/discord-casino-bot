#!/usr/bin/env python3
"""帝愛・地下カジノの高精細 SVG 素材を透過 PNG スプライトへ焼き込むビルドスクリプト。

使い方:
    uv run python scripts/build_visual_assets.py

依存:
    /opt/homebrew/bin/rsvg-convert（librsvg）。生成済み PNG は assets/visual/ にコミットし、
    本番ランタイムは Pillow のみで動作する（scripts/ は deploy.sh で除外）。
"""

from __future__ import annotations

import math
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "visual"

GOLD_DEFS = """
  <linearGradient id="gold" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#F7E3A8"/>
    <stop offset="32%" stop-color="#DFB65C"/>
    <stop offset="68%" stop-color="#A87C2D"/>
    <stop offset="100%" stop-color="#F2D78C"/>
  </linearGradient>
  <linearGradient id="goldV" x1="0%" y1="0%" x2="0%" y2="100%">
    <stop offset="0%" stop-color="#FFF0BF"/>
    <stop offset="45%" stop-color="#D7AB4E"/>
    <stop offset="100%" stop-color="#8A611C"/>
  </linearGradient>
  <linearGradient id="goldSoft" x1="0%" y1="0%" x2="100%" y2="0%">
    <stop offset="0%" stop-color="#A57B2E"/>
    <stop offset="50%" stop-color="#F6E2A5"/>
    <stop offset="100%" stop-color="#8F6722"/>
  </linearGradient>
  <linearGradient id="crimson" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#E54659"/>
    <stop offset="50%" stop-color="#9E1A2B"/>
    <stop offset="100%" stop-color="#4A0912"/>
  </linearGradient>
  <linearGradient id="crimsonV" x1="0%" y1="0%" x2="0%" y2="100%">
    <stop offset="0%" stop-color="#F05668"/>
    <stop offset="55%" stop-color="#9C192A"/>
    <stop offset="100%" stop-color="#510A15"/>
  </linearGradient>
  <linearGradient id="obsidian" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#343843"/>
    <stop offset="48%" stop-color="#17191F"/>
    <stop offset="100%" stop-color="#090A0D"/>
  </linearGradient>
  <linearGradient id="ivory" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#FFFDF7"/>
    <stop offset="60%" stop-color="#EFE6D0"/>
    <stop offset="100%" stop-color="#D4C39F"/>
  </linearGradient>
  <linearGradient id="steel" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#E2E8F0"/>
    <stop offset="45%" stop-color="#8B97A8"/>
    <stop offset="100%" stop-color="#334155"/>
  </linearGradient>
  <linearGradient id="emerald" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#34D399"/>
    <stop offset="50%" stop-color="#0F7657"/>
    <stop offset="100%" stop-color="#05382A"/>
  </linearGradient>
  <linearGradient id="amethyst" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#C084FC"/>
    <stop offset="50%" stop-color="#7E22CE"/>
    <stop offset="100%" stop-color="#3B0764"/>
  </linearGradient>
  <linearGradient id="amber" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="#FDE68A"/>
    <stop offset="45%" stop-color="#F59E0B"/>
    <stop offset="100%" stop-color="#92400E"/>
  </linearGradient>
  <radialGradient id="haloGold" cx="50%" cy="45%" r="50%">
    <stop offset="0%" stop-color="#F7DF95" stop-opacity="0.72"/>
    <stop offset="55%" stop-color="#C9983A" stop-opacity="0.22"/>
    <stop offset="100%" stop-color="#C9983A" stop-opacity="0"/>
  </radialGradient>
  <radialGradient id="haloRed" cx="50%" cy="48%" r="52%">
    <stop offset="0%" stop-color="#E11D48" stop-opacity="0.58"/>
    <stop offset="60%" stop-color="#7F1D1D" stop-opacity="0.18"/>
    <stop offset="100%" stop-color="#450A0A" stop-opacity="0"/>
  </radialGradient>
"""


def _svg(width: int, height: int, body: str, *, extra_defs: str = "") -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">\n<defs>{GOLD_DEFS}{extra_defs}</defs>\n{body}\n</svg>\n'
    )


def _render_svg(rsvg: str, svg_text: str, dst: Path, width: int, height: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [rsvg, "-w", str(width), "-h", str(height), "-f", "png", "-o", str(dst)],
        input=svg_text.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"rsvg-convert failed for {dst}: {proc.stderr.decode('utf-8', 'replace')}")


def _crest_teiai() -> str:
    ticks = []
    for i in range(24):
        ang = math.radians(i * 15)
        r0 = 104 if i % 3 == 0 else 108
        r1 = 114
        x0, y0 = 128 + math.cos(ang) * r0, 128 + math.sin(ang) * r0
        x1, y1 = 128 + math.cos(ang) * r1, 128 + math.sin(ang) * r1
        sw = 2.6 if i % 3 == 0 else 1.2
        ticks.append(
            f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="#DFB65C" stroke-width="{sw}"/>'
        )
    return _svg(
        256,
        256,
        f"""
        <circle cx="128" cy="128" r="118" fill="none" stroke="url(#gold)" stroke-width="2.5" opacity="0.9"/>
        <circle cx="128" cy="128" r="102" fill="none" stroke="url(#gold)" stroke-width="1.4" opacity="0.7"/>
        {"".join(ticks)}
        <polygon points="128,36 212,128 128,220 44,128" fill="none" stroke="url(#gold)" stroke-width="3.2"/>
        <polygon points="128,50 198,128 128,206 58,128" fill="url(#obsidian)" fill-opacity="0.35" stroke="url(#gold)" stroke-width="1.5"/>
        <path d="M92 92 L164 92 L164 106 L136 106 L136 168 L120 168 L120 106 L92 106 Z" fill="url(#goldV)"/>
        <polygon points="128,62 140,78 128,88 116,78" fill="url(#gold)"/>
        <circle cx="128" cy="184" r="6" fill="url(#gold)"/>
        <path d="M74 128 L86 122 L86 134 Z M182 128 L170 122 L170 134 Z" fill="url(#gold)"/>
        """,
    )


def _corner_filigree() -> str:
    return _svg(
        160,
        160,
        """
        <path d="M12 148 L12 20 Q12 12 20 12 L148 12" fill="none" stroke="url(#gold)" stroke-width="4.5" stroke-linecap="round"/>
        <path d="M24 126 L24 30 Q24 24 30 24 L126 24" fill="none" stroke="url(#gold)" stroke-width="2" opacity="0.88"/>
        <path d="M36 96 L36 36 L96 36" fill="none" stroke="url(#gold)" stroke-width="1.4" opacity="0.65"/>
        <polygon points="24,10 32,24 24,38 16,24" fill="url(#gold)" transform="rotate(45 24 24)"/>
        <path d="M40 24 Q62 24 72 40 Q52 40 40 24 Z" fill="url(#gold)" opacity="0.85"/>
        <path d="M24 40 Q24 62 40 72 Q40 52 24 40 Z" fill="url(#gold)" opacity="0.85"/>
        <circle cx="52" cy="52" r="4.5" fill="url(#gold)"/>
        <circle cx="116" cy="24" r="3" fill="url(#gold)"/>
        <circle cx="24" cy="116" r="3" fill="url(#gold)"/>
        <circle cx="144" cy="12" r="3.5" fill="url(#gold)"/>
        <circle cx="12" cy="144" r="3.5" fill="url(#gold)"/>
        """,
    )


def _chip(base_grad: str, rim_color: str, accent: str) -> str:
    stripes = []
    for i in range(8):
        ang = i * 45
        stripes.append(
            f'<rect x="42" y="4" width="12" height="11" rx="2" fill="{rim_color}" transform="rotate({ang} 48 48)"/>'
        )
    return _svg(
        96,
        96,
        f"""
        <circle cx="48" cy="50" r="44" fill="#000000" opacity="0.45"/>
        <circle cx="48" cy="48" r="44" fill="url(#{base_grad})" stroke="{accent}" stroke-width="2"/>
        {"".join(stripes)}
        <circle cx="48" cy="48" r="33" fill="none" stroke="{accent}" stroke-width="1.6" stroke-dasharray="4 3"/>
        <circle cx="48" cy="48" r="27" fill="url(#obsidian)" stroke="{accent}" stroke-width="2"/>
        <polygon points="48,29 63,48 48,67 33,48" fill="none" stroke="{accent}" stroke-width="1.8"/>
        <text x="48" y="54" text-anchor="middle" font-family="serif" font-weight="700" font-size="18" fill="{accent}">P</text>
        <ellipse cx="38" cy="30" rx="18" ry="8" fill="#FFFFFF" opacity="0.14"/>
        """,
    )


def _card_back() -> str:
    lines = []
    for i in range(-10, 26):
        offset = i * 16
        lines.append(
            f'<line x1="{offset}" y1="22" x2="{offset + 296}" y2="318" stroke="#D8AE53" stroke-width="0.8" opacity="0.22"/>'
        )
        lines.append(
            f'<line x1="{offset + 296}" y1="22" x2="{offset}" y2="318" stroke="#D8AE53" stroke-width="0.8" opacity="0.22"/>'
        )
    return _svg(
        240,
        340,
        f"""
        <defs>
          <clipPath id="innerClip"><rect x="18" y="18" width="204" height="304" rx="10"/></clipPath>
        </defs>
        <rect x="2" y="2" width="236" height="336" rx="16" fill="url(#obsidian)" stroke="url(#gold)" stroke-width="3"/>
        <rect x="11" y="11" width="218" height="318" rx="12" fill="#180D12" stroke="url(#gold)" stroke-width="1.8"/>
        <g clip-path="url(#innerClip)">
          <rect x="18" y="18" width="204" height="304" fill="#2A0E17"/>
          {"".join(lines)}
        </g>
        <rect x="18" y="18" width="204" height="304" rx="10" fill="none" stroke="url(#gold)" stroke-width="1.4" opacity="0.9"/>
        <polygon points="120,74 176,170 120,266 64,170" fill="#12090D" stroke="url(#gold)" stroke-width="2.6"/>
        <polygon points="120,88 164,170 120,252 76,170" fill="none" stroke="url(#gold)" stroke-width="1.2" opacity="0.75"/>
        <circle cx="120" cy="170" r="30" fill="#1B0A10" stroke="url(#gold)" stroke-width="2"/>
        <path d="M104 156 L136 156 L136 163 L123.5 163 L123.5 188 L116.5 188 L116.5 163 L104 163 Z" fill="url(#goldV)"/>
        <circle cx="120" cy="50" r="4" fill="url(#gold)"/>
        <circle cx="120" cy="290" r="4" fill="url(#gold)"/>
        <path d="M30 30 L52 30 M30 30 L30 52 M210 30 L188 30 M210 30 L210 52 M30 310 L52 310 M30 310 L30 288 M210 310 L188 310 M210 310 L210 288" stroke="#DFB65C" stroke-width="2" stroke-linecap="round"/>
        """,
    )


def _suit(name: str) -> str:
    if name == "spade":
        body = (
            '<path d="M64 12 C42 38 14 58 14 82 C14 98 27 108 42 108 C52 108 59 102 62 96 '
            'L54 118 L74 118 L66 96 C69 102 76 108 86 108 C101 108 114 98 114 82 C114 58 86 38 64 12 Z" '
            'fill="url(#obsidian)" stroke="#D4AD58" stroke-width="2.6" stroke-linejoin="round"/>'
            '<path d="M64 26 C50 44 29 60 28 77" fill="none" stroke="#FFFFFF" stroke-width="3" opacity="0.16" stroke-linecap="round"/>'
        )
    elif name == "heart":
        body = (
            '<path d="M64 112 C48 96 14 70 14 44 C14 25 28 14 45 14 C55 14 61 20 64 28 '
            'C67 20 73 14 83 14 C100 14 114 25 114 44 C114 70 80 96 64 112 Z" '
            'fill="url(#crimsonV)" stroke="#5E0B18" stroke-width="2.2" stroke-linejoin="round"/>'
            '<ellipse cx="42" cy="36" rx="12" ry="7" fill="#FFFFFF" opacity="0.22" transform="rotate(-28 42 36)"/>'
        )
    elif name == "diamond":
        body = (
            '<polygon points="64,10 108,64 64,118 20,64" fill="url(#crimsonV)" stroke="#5E0B18" stroke-width="2.2" stroke-linejoin="round"/>'
            '<polygon points="64,18 96,64 64,64" fill="#FFFFFF" opacity="0.16"/>'
            '<polygon points="64,18 32,64 64,64" fill="#FFD1D8" opacity="0.26"/>'
        )
    else:
        body = (
            '<g fill="url(#obsidian)" stroke="#D4AD58" stroke-width="2.4" stroke-linejoin="round">'
            '<circle cx="64" cy="36" r="21"/>'
            '<circle cx="38" cy="70" r="21"/>'
            '<circle cx="90" cy="70" r="21"/>'
            '<path d="M64 64 L52 116 L76 116 Z"/>'
            "</g>"
            '<circle cx="57" cy="29" r="7" fill="#FFFFFF" opacity="0.15"/>'
        )
    return _svg(128, 128, body)


def _ecard(kind: str) -> str:
    if kind == "emperor":
        frame_grad = "gold"
        bg_top, bg_bot = "#3A2B12", "#0E0B07"
        halo = "haloGold"
        title = "皇帝"
        sub = "EMPEROR"
        emblem = """
          <path d="M66 204 L52 126 L98 158 L130 98 L162 158 L208 126 L194 204 Z" fill="url(#goldV)" stroke="#4A320C" stroke-width="2.5" stroke-linejoin="round"/>
          <rect x="64" y="202" width="132" height="22" rx="4" fill="url(#gold)" stroke="#4A320C" stroke-width="2"/>
          <circle cx="130" cy="92" r="8" fill="#FFF2BF"/>
          <circle cx="50" cy="122" r="6" fill="#FFF2BF"/>
          <circle cx="210" cy="122" r="6" fill="#FFF2BF"/>
          <polygon points="130,152 142,172 130,192 118,172" fill="url(#crimson)" stroke="#F6E2A5" stroke-width="1.5"/>
          <circle cx="94" cy="180" r="6" fill="url(#crimson)" stroke="#F6E2A5" stroke-width="1.2"/>
          <circle cx="166" cy="180" r="6" fill="url(#crimson)" stroke="#F6E2A5" stroke-width="1.2"/>
        """
        rays = "".join(
            f'<line x1="130" y1="162" x2="{130 + math.cos(math.radians(a)) * 108:.1f}" '
            f'y2="{162 + math.sin(math.radians(a)) * 108:.1f}" stroke="#F5D987" stroke-width="1.5" opacity="0.22"/>'
            for a in range(0, 360, 18)
        )
    elif kind == "citizen":
        frame_grad = "steel"
        bg_top, bg_bot = "#2A2B31", "#101116"
        halo = "haloGold"
        title = "市民"
        sub = "CITIZEN"
        rays = '<circle cx="130" cy="162" r="78" fill="none" stroke="#E5DEC8" stroke-width="1.4" opacity="0.28"/>'
        emblem = """
          <rect x="127" y="100" width="6" height="120" rx="3" fill="url(#ivory)"/>
          <rect x="98" y="216" width="64" height="8" rx="4" fill="url(#ivory)"/>
          <rect x="70" y="129" width="120" height="6" rx="3" fill="url(#gold)"/>
          <polygon points="130,100 140,116 130,126 120,116" fill="url(#gold)"/>
          <path d="M84 134 L62 178 L106 178 Z" fill="none" stroke="#EFE6D0" stroke-width="2.4"/>
          <path d="M60 178 Q84 200 108 178 Z" fill="url(#ivory)"/>
          <path d="M176 134 L154 178 L198 178 Z" fill="none" stroke="#EFE6D0" stroke-width="2.4"/>
          <path d="M152 178 Q176 200 200 178 Z" fill="url(#ivory)"/>
        """
    else:
        frame_grad = "crimson"
        bg_top, bg_bot = "#3D0E16", "#0D0608"
        halo = "haloRed"
        title = "奴隷"
        sub = "SLAVE"
        rays = "".join(
            f'<line x1="{x}" y1="44" x2="{x}" y2="270" stroke="#7F1D1D" stroke-width="3" opacity="0.35"/>'
            for x in (68, 99, 130, 161, 192)
        )
        emblem = """
          <g transform="rotate(-16 130 162)">
            <rect x="52" y="142" width="60" height="28" rx="14" fill="none" stroke="url(#steel)" stroke-width="8"/>
            <rect x="148" y="156" width="60" height="28" rx="14" fill="none" stroke="url(#steel)" stroke-width="8"/>
            <path d="M108 156 L124 140 M136 184 L152 168" stroke="#E54659" stroke-width="5" stroke-linecap="round"/>
            <polygon points="130,122 135,148 156,134 142,156 164,162 140,168 148,194 130,174 112,196 118,170 96,160 120,154 110,132 126,148" fill="#FDE68A" stroke="#DC2626" stroke-width="1.5"/>
          </g>
        """

    return _svg(
        260,
        370,
        f"""
        <linearGradient id="ebg_{kind}" x1="0%" y1="0%" x2="0%" y2="100%">
          <stop offset="0%" stop-color="{bg_top}"/>
          <stop offset="100%" stop-color="{bg_bot}"/>
        </linearGradient>
        <rect x="4" y="4" width="252" height="362" rx="18" fill="url(#ebg_{kind})" stroke="url(#{frame_grad})" stroke-width="4"/>
        <rect x="14" y="14" width="232" height="342" rx="12" fill="none" stroke="url(#{frame_grad})" stroke-width="1.4" opacity="0.82"/>
        <circle cx="130" cy="162" r="110" fill="url(#{halo})"/>
        {rays}
        {emblem}
        <line x1="42" y1="258" x2="218" y2="258" stroke="#D8AE53" stroke-width="1.8" opacity="0.85"/>
        <text x="130" y="308" text-anchor="middle" font-family="Zen Old Mincho, serif" font-weight="700" font-size="44" fill="url(#{frame_grad if kind != "citizen" else "ivory"})">{title}</text>
        <text x="130" y="336" text-anchor="middle" font-family="sans-serif" font-weight="700" font-size="14" letter-spacing="4" fill="#D4C9B0" opacity="0.9">{sub}</text>
        <text x="34" y="48" font-family="serif" font-weight="700" font-size="20" fill="url(#{frame_grad})">E</text>
        <text x="226" y="48" text-anchor="end" font-family="serif" font-weight="700" font-size="20" fill="url(#{frame_grad})">E</text>
        """,
    )


def _kurofuda_emblem(rank: int) -> str:
    art: dict[int, str] = {
        1: (  # 債務者: 足枷と鎖
            '<ellipse cx="70" cy="86" rx="34" ry="18" fill="none" stroke="url(#steel)" stroke-width="8"/>'
            '<rect x="52" y="42" width="36" height="22" rx="10" fill="none" stroke="url(#steel)" stroke-width="6"/>'
            '<rect x="67" y="18" width="6" height="26" rx="3" fill="#CBD5E1"/>'
            '<circle cx="98" cy="86" r="6" fill="url(#crimson)"/>'
        ),
        2: (  # 黒服: ハットとサングラス
            '<path d="M36 58 L48 26 L92 26 L104 58 Z" fill="url(#obsidian)" stroke="url(#gold)" stroke-width="2.5"/>'
            '<ellipse cx="70" cy="60" rx="48" ry="10" fill="url(#obsidian)" stroke="url(#gold)" stroke-width="2.5"/>'
            '<path d="M40 53 Q70 59 100 53" stroke="#E54659" stroke-width="3.5" fill="none"/>'
            '<rect x="36" y="76" width="28" height="20" rx="6" fill="#090A0D" stroke="url(#gold)" stroke-width="2.2"/>'
            '<rect x="76" y="76" width="28" height="20" rx="6" fill="#090A0D" stroke="url(#gold)" stroke-width="2.2"/>'
            '<rect x="64" y="82" width="12" height="4" rx="1" fill="#DFB65C"/>'
            '<line x1="42" y1="82" x2="54" y2="90" stroke="#FFFFFF" stroke-width="2" opacity="0.3"/>'
            '<line x1="82" y1="82" x2="94" y2="90" stroke="#FFFFFF" stroke-width="2" opacity="0.3"/>'
        ),
        3: (  # 密偵: 隻眼
            '<path d="M16 70 Q70 22 124 70 Q70 118 16 70 Z" fill="#1A1220" stroke="url(#gold)" stroke-width="3.5"/>'
            '<circle cx="70" cy="70" r="23" fill="url(#crimson)" stroke="url(#gold)" stroke-width="2"/>'
            '<circle cx="70" cy="70" r="10" fill="#0B090C"/>'
            '<circle cx="62" cy="62" r="4.5" fill="#FFF7D6" opacity="0.85"/>'
            '<path d="M70 20 L70 30 M46 28 L52 36 M94 28 L88 36 M70 120 L70 110" stroke="#DFB65C" stroke-width="2.6" stroke-linecap="round"/>'
        ),
        4: (  # 用心棒: 紋章盾
            '<path d="M70 18 L112 32 L106 78 C100 102 86 116 70 124 C54 116 40 102 34 78 L28 32 Z" fill="url(#obsidian)" stroke="url(#gold)" stroke-width="3.5"/>'
            '<path d="M70 30 L100 40 L95 76 C91 93 81 104 70 111 C59 104 49 93 45 76 L40 40 Z" fill="#1E293B" stroke="url(#steel)" stroke-width="1.8"/>'
            '<rect x="68" y="36" width="4" height="68" fill="#DFB65C"/>'
            '<rect x="48" y="66" width="44" height="4" fill="#DFB65C"/>'
            '<polygon points="70,56 80,68 70,80 60,68" fill="url(#gold)"/>'
        ),
        5: (  # 取り立て屋: 頭蓋骨と鎌
            '<path d="M40 60 C40 34 52 20 70 20 C88 20 100 34 100 60 C100 74 92 84 86 88 L86 106 L54 106 L54 88 C48 84 40 74 40 60 Z" fill="url(#ivory)" stroke="#2A1215" stroke-width="2.8"/>'
            '<ellipse cx="56" cy="60" rx="9" ry="11" fill="#1F0A0D"/>'
            '<ellipse cx="84" cy="60" rx="9" ry="11" fill="#1F0A0D"/>'
            '<polygon points="70,70 64,82 76,82" fill="#1F0A0D"/>'
            '<line x1="61" y1="94" x2="61" y2="106" stroke="#1F0A0D" stroke-width="2.5"/>'
            '<line x1="70" y1="94" x2="70" y2="106" stroke="#1F0A0D" stroke-width="2.5"/>'
            '<line x1="79" y1="94" x2="79" y2="106" stroke="#1F0A0D" stroke-width="2.5"/>'
            '<circle cx="56" cy="60" r="3" fill="url(#crimson)"/>'
            '<circle cx="84" cy="60" r="3" fill="url(#crimson)"/>'
        ),
        6: (  # 班長: 二つのサイコロ
            '<g transform="rotate(-14 52 72)"><rect x="28" y="48" width="48" height="48" rx="9" fill="url(#ivory)" stroke="url(#gold)" stroke-width="2.4"/><circle cx="52" cy="72" r="7" fill="url(#crimson)"/></g>'
            '<g transform="rotate(14 88 64)"><rect x="64" y="40" width="48" height="48" rx="9" fill="url(#obsidian)" stroke="url(#gold)" stroke-width="2.4"/><circle cx="77" cy="53" r="4" fill="url(#gold)"/><circle cx="99" cy="53" r="4" fill="url(#gold)"/><circle cx="88" cy="64" r="4" fill="url(#gold)"/><circle cx="77" cy="75" r="4" fill="url(#gold)"/><circle cx="99" cy="75" r="4" fill="url(#gold)"/></g>'
        ),
        7: (  # 策士: フクロウ
            '<path d="M40 32 L54 44 L86 44 L100 32 L96 66 C100 88 90 112 70 120 C50 112 40 88 44 66 Z" fill="url(#obsidian)" stroke="url(#gold)" stroke-width="3"/>'
            '<circle cx="56" cy="66" r="13" fill="#1E1B18" stroke="url(#gold)" stroke-width="2.2"/>'
            '<circle cx="84" cy="66" r="13" fill="#1E1B18" stroke="url(#gold)" stroke-width="2.2"/>'
            '<circle cx="56" cy="66" r="5" fill="#FDE047"/>'
            '<circle cx="84" cy="66" r="5" fill="#FDE047"/>'
            '<polygon points="70,74 63,86 77,86" fill="url(#gold)"/>'
            '<path d="M52 98 Q70 90 88 98" fill="none" stroke="url(#gold)" stroke-width="2"/>'
        ),
        8: (  # 内通者: 鍵と密書（札束）
            '<rect x="26" y="46" width="88" height="48" rx="6" fill="url(#emerald)" stroke="url(#gold)" stroke-width="2.8"/>'
            '<rect x="58" y="46" width="24" height="48" fill="url(#gold)" opacity="0.9"/>'
            '<circle cx="70" cy="70" r="14" fill="#0B2E22" stroke="#F6E2A5" stroke-width="2"/>'
            '<text x="70" y="76" text-anchor="middle" font-family="serif" font-weight="700" font-size="18" fill="#F6E2A5">P</text>'
            '<path d="M22 30 L118 30 M118 30 L106 20 M118 30 L106 40" stroke="#DFB65C" stroke-width="3.4" stroke-linecap="round"/>'
            '<path d="M118 110 L22 110 M22 110 L34 100 M22 110 L34 120" stroke="#E54659" stroke-width="3.4" stroke-linecap="round"/>'
        ),
        9: (  # 会長: 黄金帝冠
            '<circle cx="70" cy="68" r="52" fill="url(#haloGold)"/>'
            '<path d="M28 96 L20 44 L48 64 L70 28 L92 64 L120 44 L112 96 Z" fill="url(#goldV)" stroke="#4A320C" stroke-width="2.5" stroke-linejoin="round"/>'
            '<rect x="28" y="94" width="84" height="16" rx="4" fill="url(#gold)" stroke="#4A320C" stroke-width="2"/>'
            '<polygon points="70,56 79,71 70,86 61,71" fill="url(#crimson)" stroke="#FFF0BF" stroke-width="1.5"/>'
            '<circle cx="70" cy="24" r="5" fill="#FFF4C4"/>'
        ),
        10: (  # 反逆者: 深紅の炎と割れた冠
            '<circle cx="70" cy="70" r="54" fill="url(#haloRed)"/>'
            '<path d="M70 16 C88 38 106 58 104 82 C102 104 88 120 70 120 C52 120 38 104 36 82 C34 58 52 38 70 16 Z" fill="url(#crimsonV)" stroke="url(#gold)" stroke-width="2.4"/>'
            '<path d="M70 40 C80 56 90 68 88 86 C86 100 79 110 70 110 C61 110 54 100 52 86 C50 68 60 56 70 40 Z" fill="url(#goldV)"/>'
            '<path d="M70 66 C76 76 79 84 78 93 C77 100 74 104 70 104 C66 104 63 100 62 93 C61 84 64 76 70 66 Z" fill="#FFF7D6"/>'
        ),
    }
    return _svg(140, 140, art[rank])


def _watch_tonegawa() -> str:
    marks = "".join(
        f'<line x1="{48 + math.cos(math.radians(a)) * 28:.1f}" y1="{53 + math.sin(math.radians(a)) * 28:.1f}" '
        f'x2="{48 + math.cos(math.radians(a)) * 33:.1f}" y2="{53 + math.sin(math.radians(a)) * 33:.1f}" stroke="#2A1D0A" stroke-width="2"/>'
        for a in range(0, 360, 30)
    )
    return _svg(
        96,
        96,
        f"""
        <circle cx="48" cy="14" r="7" fill="none" stroke="url(#gold)" stroke-width="3.2"/>
        <rect x="42" y="16" width="12" height="8" rx="2" fill="url(#gold)"/>
        <circle cx="48" cy="53" r="38" fill="url(#gold)" stroke="#52370E" stroke-width="2.5"/>
        <circle cx="48" cy="53" r="32" fill="url(#ivory)" stroke="#7F5B20" stroke-width="1.6"/>
        {marks}
        <line x1="48" y1="53" x2="48" y2="33" stroke="#1F1912" stroke-width="3.2" stroke-linecap="round"/>
        <line x1="48" y1="53" x2="64" y2="57" stroke="#9E1A2B" stroke-width="2.2" stroke-linecap="round"/>
        <circle cx="48" cy="53" r="3.6" fill="#2A1D0A"/>
        <ellipse cx="38" cy="39" rx="14" ry="7" fill="#FFFFFF" opacity="0.28" transform="rotate(-24 38 39)"/>
        """,
    )


def _badge_icon(name: str) -> str:
    if name == "crown_gold":
        return _svg(
            96,
            96,
            '<path d="M16 70 L10 30 L34 48 L48 20 L62 48 L86 30 L80 70 Z" fill="url(#goldV)" stroke="#4A320C" stroke-width="2.5" stroke-linejoin="round"/>'
            '<rect x="16" y="68" width="64" height="12" rx="3" fill="url(#gold)" stroke="#4A320C" stroke-width="2"/>'
            '<polygon points="48,42 54,53 48,64 42,53" fill="url(#crimson)"/>',
        )
    if name == "shield_iron":
        return _svg(
            96,
            96,
            '<path d="M48 10 L82 22 L76 58 C71 75 60 84 48 90 C36 84 25 75 20 58 L14 22 Z" fill="url(#steel)" stroke="url(#gold)" stroke-width="3"/>'
            '<path d="M48 20 L72 28 L68 55 C64 68 56 75 48 80 C40 75 32 68 28 55 L24 28 Z" fill="#1E293B"/>'
            '<rect x="46.5" y="24" width="3" height="50" fill="#DFB65C"/>'
            '<rect x="30" y="46.5" width="36" height="3" fill="#DFB65C"/>',
        )
    if name == "lock_crimson":
        return _svg(
            96,
            96,
            '<path d="M30 44 L30 30 C30 16 66 16 66 30 L66 44" fill="none" stroke="url(#gold)" stroke-width="7" stroke-linecap="round"/>'
            '<rect x="20" y="42" width="56" height="44" rx="8" fill="url(#crimsonV)" stroke="url(#gold)" stroke-width="3"/>'
            '<circle cx="48" cy="60" r="6" fill="url(#gold)"/>'
            '<rect x="45" y="64" width="6" height="12" rx="2" fill="url(#gold)"/>',
        )
    # bullet_brass
    return _svg(
        64,
        96,
        '<path d="M18 42 C18 22 25 8 32 8 C39 8 46 22 46 42 Z" fill="url(#goldV)" stroke="#52370E" stroke-width="2"/>'
        '<rect x="16" y="42" width="32" height="40" rx="2" fill="url(#gold)" stroke="#52370E" stroke-width="2"/>'
        '<rect x="14" y="80" width="36" height="8" rx="2" fill="#8A611C" stroke="#3D2807" stroke-width="1.5"/>'
        '<line x1="24" y1="20" x2="24" y2="76" stroke="#FFF7D6" stroke-width="3" opacity="0.35"/>',
    )


def _slot_icons() -> dict[str, str]:
    return {
        "seven": _svg(
            128,
            128,
            '<circle cx="64" cy="64" r="56" fill="url(#haloGold)"/>'
            '<path d="M26 26 L104 26 L104 42 L62 106 L38 106 L78 44 L26 44 Z" fill="url(#crimsonV)" stroke="url(#gold)" stroke-width="4.5" stroke-linejoin="round"/>'
            '<path d="M32 31 L98 31" stroke="#FFF0BF" stroke-width="3" opacity="0.65"/>',
        ),
        "diamond": _svg(
            128,
            128,
            '<circle cx="64" cy="64" r="54" fill="url(#haloGold)" opacity="0.5"/>'
            '<polygon points="34,26 94,26 114,52 64,108 14,52" fill="#38BDF8" stroke="#E0F2FE" stroke-width="3" stroke-linejoin="round"/>'
            '<polygon points="34,26 94,26 78,52 50,52" fill="#BAE6FD"/>'
            '<polygon points="14,52 50,52 64,108" fill="#0284C7"/>'
            '<polygon points="78,52 114,52 64,108" fill="#0369A1"/>'
            '<polygon points="50,52 78,52 64,108" fill="#0EA5E9"/>',
        ),
        "bell": _svg(
            128,
            128,
            '<circle cx="64" cy="20" r="7" fill="url(#gold)"/>'
            '<path d="M64 24 C40 24 30 44 28 74 L18 92 L110 92 L100 74 C98 44 88 24 64 24 Z" fill="url(#goldV)" stroke="#52370E" stroke-width="3" stroke-linejoin="round"/>'
            '<circle cx="64" cy="99" r="11" fill="#A17224" stroke="#52370E" stroke-width="2.5"/>'
            '<path d="M44 40 Q38 56 36 74" fill="none" stroke="#FFF7D6" stroke-width="5" opacity="0.45" stroke-linecap="round"/>',
        ),
        "grape": _svg(
            128,
            128,
            '<path d="M64 30 Q68 14 82 14" fill="none" stroke="#4ADE80" stroke-width="5" stroke-linecap="round"/>'
            '<path d="M58 26 Q42 18 36 30 Q50 38 62 32 Z" fill="#22C55E"/>'
            '<g fill="url(#amethyst)" stroke="#2E1065" stroke-width="2.5">'
            '<circle cx="44" cy="48" r="16"/><circle cx="64" cy="44" r="16"/><circle cx="84" cy="48" r="16"/>'
            '<circle cx="48" cy="70" r="16"/><circle cx="78" cy="70" r="16"/><circle cx="64" cy="92" r="16"/>'
            "</g>"
            '<circle cx="38" cy="42" r="4" fill="#FFFFFF" opacity="0.35"/>'
            '<circle cx="58" cy="38" r="4" fill="#FFFFFF" opacity="0.35"/>'
            '<circle cx="78" cy="42" r="4" fill="#FFFFFF" opacity="0.35"/>',
        ),
        "lemon": _svg(
            128,
            128,
            '<g transform="rotate(-24 64 64)">'
            '<ellipse cx="64" cy="64" rx="46" ry="32" fill="url(#amber)" stroke="#713F12" stroke-width="3"/>'
            '<circle cx="18" cy="64" r="8" fill="#FDE047" stroke="#713F12" stroke-width="2.5"/>'
            '<circle cx="110" cy="64" r="8" fill="#FDE047" stroke="#713F12" stroke-width="2.5"/>'
            '<ellipse cx="56" cy="50" rx="22" ry="9" fill="#FEF9C3" opacity="0.5"/>'
            "</g>",
        ),
        "cherry": _svg(
            128,
            128,
            '<path d="M44 72 Q52 28 74 18 M84 74 Q82 34 74 18" fill="none" stroke="#4ADE80" stroke-width="5" stroke-linecap="round"/>'
            '<path d="M74 18 Q92 14 102 26 Q86 34 74 26 Z" fill="#22C55E"/>'
            '<circle cx="44" cy="84" r="24" fill="url(#crimsonV)" stroke="#4A0912" stroke-width="3"/>'
            '<circle cx="84" cy="86" r="24" fill="url(#crimsonV)" stroke="#4A0912" stroke-width="3"/>'
            '<circle cx="36" cy="76" r="6" fill="#FFFFFF" opacity="0.35"/>'
            '<circle cx="76" cy="78" r="6" fill="#FFFFFF" opacity="0.35"/>',
        ),
        "beer": _svg(
            128,
            128,
            '<path d="M84 48 L104 48 Q112 48 112 58 L112 80 Q112 90 104 90 L84 90" fill="none" stroke="#E2E8F0" stroke-width="9"/>'
            '<rect x="28" y="38" width="58" height="72" rx="8" fill="url(#amber)" stroke="#E2E8F0" stroke-width="3.5"/>'
            '<path d="M24 40 C24 22 44 18 50 28 C58 14 78 18 80 30 C92 26 94 42 86 46 L26 46 Z" fill="#FFFDF7" stroke="#CBD5E1" stroke-width="2"/>'
            '<line x1="42" y1="54" x2="42" y2="96" stroke="#FEF9C3" stroke-width="4" opacity="0.45" stroke-linecap="round"/>'
            '<line x1="60" y1="54" x2="60" y2="96" stroke="#FEF9C3" stroke-width="4" opacity="0.32" stroke-linecap="round"/>',
        ),
        "ticket": _svg(
            128,
            128,
            '<g transform="rotate(-12 64 64)">'
            '<path d="M16 40 L112 40 L112 56 A8 8 0 0 0 112 72 L112 88 L16 88 L16 72 A8 8 0 0 0 16 56 Z" fill="url(#goldV)" stroke="#52370E" stroke-width="3"/>'
            '<line x1="82" y1="42" x2="82" y2="86" stroke="#52370E" stroke-width="2" stroke-dasharray="5 4"/>'
            '<text x="48" y="70" text-anchor="middle" font-family="serif" font-weight="700" font-size="22" fill="#3D2408">外出</text>'
            "</g>",
        ),
        "steak": _svg(
            128,
            128,
            '<path d="M22 70 C22 40 48 26 82 32 C108 38 114 66 98 86 C84 104 42 104 26 86 Z" fill="#7C2D12" stroke="#FDBA74" stroke-width="3"/>'
            '<path d="M32 68 C32 46 52 36 80 41 C98 45 102 64 90 79 C79 92 46 92 34 78 Z" fill="#B91C1C"/>'
            '<path d="M44 50 L62 82 M60 46 L78 80 M76 48 L92 74" stroke="#450A0A" stroke-width="5" stroke-linecap="round"/>',
        ),
        "cheers": _svg(
            128,
            128,
            '<g transform="rotate(-14 48 70)"><rect x="30" y="34" width="34" height="54" rx="6" fill="url(#amber)" stroke="#F8FAFC" stroke-width="3"/><rect x="28" y="28" width="38" height="14" rx="6" fill="#FFFDF7"/></g>'
            '<g transform="rotate(14 82 70)"><rect x="64" y="34" width="34" height="54" rx="6" fill="url(#amber)" stroke="#F8FAFC" stroke-width="3"/><rect x="62" y="28" width="38" height="14" rx="6" fill="#FFFDF7"/></g>'
            '<polygon points="64,10 68,20 78,24 68,28 64,38 60,28 50,24 60,20" fill="#FEF08A"/>',
        ),
        "yakitori": _svg(
            128,
            128,
            '<line x1="22" y1="106" x2="106" y2="22" stroke="#D6C39A" stroke-width="6" stroke-linecap="round"/>'
            '<ellipse cx="52" cy="76" rx="18" ry="12" fill="#92400E" stroke="#451A03" stroke-width="2.5" transform="rotate(-45 52 76)"/>'
            '<ellipse cx="70" cy="58" rx="18" ry="12" fill="#B45309" stroke="#451A03" stroke-width="2.5" transform="rotate(-45 70 58)"/>'
            '<ellipse cx="88" cy="40" rx="16" ry="11" fill="#92400E" stroke="#451A03" stroke-width="2.5" transform="rotate(-45 88 40)"/>',
        ),
        "peanut": _svg(
            128,
            128,
            '<g transform="rotate(-32 64 64)">'
            '<path d="M24 64 C24 44 46 38 64 52 C82 38 104 44 104 64 C104 84 82 90 64 76 C46 90 24 84 24 64 Z" fill="#D9B077" stroke="#784B1D" stroke-width="3"/>'
            '<path d="M34 60 Q48 56 58 64 M70 64 Q82 56 94 60" fill="none" stroke="#9E6E35" stroke-width="2" stroke-linecap="round"/>'
            "</g>",
        ),
        "spin": _svg(
            128,
            128,
            "".join(
                f'<rect x="18" y="{y}" width="92" height="10" rx="5" fill="url(#gold)" opacity="{op}"/>'
                for y, op in ((16, 0.25), (34, 0.5), (52, 0.85), (70, 0.5), (88, 0.25), (106, 0.14))
            ),
        ),
    }


def main() -> None:
    rsvg = shutil.which("rsvg-convert")
    if not rsvg:
        raise SystemExit("rsvg-convert が見つかりません（brew install librsvg）")
    assets: list[tuple[str, str, int, int]] = [
        ("crest_teiai.png", _crest_teiai(), 256, 256),
        ("corner_filigree.png", _corner_filigree(), 160, 160),
        ("chip_gold.png", _chip("gold", "#FFF7D6", "#F7E3A8"), 96, 96),
        ("chip_crimson.png", _chip("crimson", "#FFF1F2", "#E5B968"), 96, 96),
        ("chip_obsidian.png", _chip("obsidian", "#DFB65C", "#DFB65C"), 96, 96),
        ("card_back_luxury.png", _card_back(), 240, 340),
        ("suit_spade.png", _suit("spade"), 128, 128),
        ("suit_heart.png", _suit("heart"), 128, 128),
        ("suit_diamond.png", _suit("diamond"), 128, 128),
        ("suit_club.png", _suit("club"), 128, 128),
        ("ecard_emperor.png", _ecard("emperor"), 260, 370),
        ("ecard_citizen.png", _ecard("citizen"), 260, 370),
        ("ecard_slave.png", _ecard("slave"), 260, 370),
        ("watch_tonegawa.png", _watch_tonegawa(), 96, 96),
        ("crown_gold.png", _badge_icon("crown_gold"), 96, 96),
        ("shield_iron.png", _badge_icon("shield_iron"), 96, 96),
        ("lock_crimson.png", _badge_icon("lock_crimson"), 96, 96),
        ("bullet_brass.png", _badge_icon("bullet_brass"), 64, 96),
    ]
    for rank in range(1, 11):
        assets.append((f"kurofuda_emblem_{rank}.png", _kurofuda_emblem(rank), 140, 140))
    for name, svg in _slot_icons().items():
        assets.append((f"slot_icons/{name}.png", svg, 128, 128))

    for rel, svg, w, h in assets:
        _render_svg(rsvg, svg, OUT / rel, w, h)
    print(f"Generated {len(assets)} visual assets under {OUT}")


if __name__ == "__main__":
    main()
