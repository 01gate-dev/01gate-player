from __future__ import annotations

import ctypes
import datetime
import faulthandler
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from typing import Dict, List, Optional, Tuple

# Disable Qt6 FFmpeg D3D11/DXVA hardware decoding on Windows to prevent driver crashes on video start.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "")
os.environ.setdefault("QT_DISABLE_HW_TEXTURES_CONVERSION", "1")

APP_NAME = "01GATE Player"
APP_SHORT_NAME = "01GATE"
APP_EXE_BASENAME = "01GATE_Player"
APP_SCRIPT_NAME = "01gate_player.py"
APP_VERSION = "1.01"
APP_USER_MODEL_ID = "01GATE.Player.Media.1"
IPC_SERVER_NAME = "01GATE_Player_SingleInstance_v1"

SITE_URL = "https://01gate.com"
GITHUB_PROFILE_URL = "https://github.com/01gate-dev"
LOGO_ASSET_RELPATH = os.path.join("assets", "01GATE.png")

# Donation wallet addresses shown in the About dialog under Keyboard Shortcuts.
# Format: (short_label, supported_networks_note, raw_wallet_address)
DONATION_WALLETS: List[Tuple[str, str, str]] = [
    ("BSC (BEP-20)", "USDT · USDC · BNB", "0xF85cC8f3E0eddCa2caE695c5d99797C2fb190a96"),
    ("Tron (TRC-20)", "USDT · TRX", "TGXTMFL1YJaHA8zJByWKiKwvQFm47zsvgx"),
    ("TON", "USDT (TON) · TON", "UQBK7pVCES5H8biGGyBjMqtRi6ZxMQBsi4i9lJFCYTas_yx5"),
    ("Solana", "USDC · USDT · SOL", "5CLKB54axAe5xHrq9EYNLZcbUdCTTw2Xd3rTe38jPUUs"),
    ("BTC", "Bitcoin (BTC only)", "bc1q2ler7g2f5uptjj6tcetl86j34c3xfkf3lpf7m8"),
]

SPEED_PRESETS = (
    (50, "0.5×"),
    (75, "0.75×"),
    (100, "1×"),
    (125, "1.25×"),
    (150, "1.5×"),
    (200, "2×"),
    (300, "3×"),
)
PIP_CORNER_LABELS = (
    "CORNER  BOTTOM-RIGHT",
    "CORNER  UPPER-RIGHT",
    "CORNER  BOTTOM-LEFT",
    "CORNER  UPPER-LEFT",
)

# Liquid Glass transparency presets (all 4 use true per-pixel alpha transparency):
#   liquid  - airy glossy Liquid Glass with specular refraction meniscus & bright Fresnel rim
#   clear   - ultra-clean crystal glass with minimal sheen and maximum see-through
#   frosted - translucent milky satin glass with fine frosted micro-grain texture
#   deep    - richer smoked tinted glass for high contrast while staying see-through
GLASS_MODES = ("liquid", "clear", "frosted", "deep")
GLASS_MODE_LABELS = {
    "liquid": "GLASS  LIQUID",
    "clear": "GLASS  CLEAR",
    "frosted": "GLASS  FROSTED",
    "deep": "GLASS  DEEP",
}
DEFAULT_GLASS_MODE = "liquid"
DEFAULT_GLASS_OPACITY = 30  # 10..100 (lower = more transparent)


def _normalize_glass_mode(mode: Optional[str]) -> str:
    if mode == "crystal":
        return "liquid"
    return mode if mode in GLASS_MODES else DEFAULT_GLASS_MODE


def _interp_opacity_curve(opacity_pct: int, v10: float, v30: float, v100: float) -> float:
    """Smooth piecewise interpolation anchored at 10% (ultra-airy), 30% (default), and 100% (solid)."""
    op = max(10.0, min(100.0, float(opacity_pct)))
    if op <= 30.0:
        t = (op - 10.0) / 20.0
        return v10 + (v30 - v10) * t
    t = (op - 30.0) / 70.0
    return v30 + (v100 - v30) * t


def _glass_root_alphas(mode: str, opacity_pct: int) -> Tuple[int, int, int]:
    """Return (a_top, a_mid, a_bot) alphas for LiquidGlassRoot across 10%..100%."""
    m = _normalize_glass_mode(mode)
    if m == "clear":
        a10, a30, a100 = (10, 12, 16), (28, 35, 43), (248, 252, 255)
    elif m == "liquid":
        a10, a30, a100 = (12, 16, 22), (34, 42, 52), (248, 252, 255)
    elif m == "frosted":
        a10, a30, a100 = (20, 26, 32), (44, 54, 64), (248, 252, 255)
    else:  # deep
        a10, a30, a100 = (40, 50, 62), (74, 86, 100), (255, 255, 255)
    return (
        max(10, min(255, round(_interp_opacity_curve(opacity_pct, a10[0], a30[0], a100[0])))),
        max(12, min(255, round(_interp_opacity_curve(opacity_pct, a10[1], a30[1], a100[1])))),
        max(16, min(255, round(_interp_opacity_curve(opacity_pct, a10[2], a30[2], a100[2])))),
    )


def _glass_surface_factor(mode: str, opacity_pct: int) -> float:
    """Return surface fill opacity multiplier for panels and buttons (0.14..1.00)."""
    m = _normalize_glass_mode(mode)
    if m == "clear":
        return _interp_opacity_curve(opacity_pct, 0.14, 0.24, 0.96)
    if m == "liquid":
        return _interp_opacity_curve(opacity_pct, 0.18, 0.29, 0.98)
    if m == "frosted":
        return _interp_opacity_curve(opacity_pct, 0.25, 0.36, 1.00)
    return _interp_opacity_curve(opacity_pct, 0.38, 0.50, 1.00)


# --- 01GATE Player Color Theme Collection (34 themes across 7 families) ---
COLOR_THEME_GROUPS = (
    ("GREENS", ("racing", "mint_01gate", "menthol", "emerald", "forest")),
    ("BLUES", ("tiffany", "petronas", "glacier", "sky_blue", "cobalt")),
    ("WARMS", ("orange", "coral", "crimson", "amber", "champagne")),
    ("PINKS", ("hot_pink", "sakura", "rose_quartz", "berry_pink", "cyber_pink")),
    ("PURPLES", ("lavender", "amethyst", "ultraviolet", "orchid")),
    ("NEONS", ("neon_mint", "neon_cyan", "neon_lime", "neon_magenta", "cyber_yellow")),
    ("MONOCHROME", ("pitch_black", "graphite", "silver", "obsidian", "mocha")),
)

COLOR_THEME_ORDER = tuple(
    tid for _, tids in COLOR_THEME_GROUPS for tid in tids
)
DEFAULT_COLOR_THEME = "racing"

COLOR_THEMES: Dict[str, Dict] = {
    # --- GREENS ---
    "racing": {
        "label": "BRITISH RACING",
        "swatch": "#1CA362",
        "accent": (0, 66, 37),
        "accent_hi": (22, 126, 76),
        "surface": (6, 28, 17),
        "deep": (2, 12, 7),
        "acrylic_bgr": 0x0C1604,
        "pip_border_bgr": 0x00344A3C,
        "text_muted": "#A5B5AC",
        "text_title": "#B8C4BD",
    },
    "mint_01gate": {
        "label": "01GATE MINT",
        "swatch": "#48F3A3",
        "accent": (10, 92, 58),
        "accent_hi": (72, 243, 163),
        "surface": (7, 34, 23),
        "deep": (3, 14, 10),
        "acrylic_bgr": 0x101A06,
        "pip_border_bgr": 0x00486A38,
        "text_muted": "#A8C8B8",
        "text_title": "#C8F5DE",
    },
    "emerald": {
        "label": "EMERALD",
        "swatch": "#10B981",
        "accent": (4, 80, 56),
        "accent_hi": (20, 185, 129),
        "surface": (6, 30, 22),
        "deep": (3, 13, 10),
        "acrylic_bgr": 0x101805,
        "pip_border_bgr": 0x00425C30,
        "text_muted": "#A4C2B6",
        "text_title": "#BCE2D2",
    },
    "forest": {
        "label": "FOREST MOSS",
        "swatch": "#5CA862",
        "accent": (28, 72, 34),
        "accent_hi": (88, 164, 96),
        "surface": (14, 28, 15),
        "deep": (6, 13, 7),
        "acrylic_bgr": 0x0A180B,
        "pip_border_bgr": 0x00325034,
        "text_muted": "#AAB8A8",
        "text_title": "#C2D2BF",
    },
    # --- PINKS ---
    "hot_pink": {
        "label": "HOT BARBIE PINK",
        "swatch": "#FF5EC4",
        "accent": (162, 28, 108),
        "accent_hi": (255, 98, 198),
        "surface": (58, 16, 42),
        "deep": (26, 7, 19),
        "acrylic_bgr": 0x240C36,
        "pip_border_bgr": 0x007C289C,
        "text_muted": "#F0B6DA",
        "text_title": "#FFD8F0",
    },
    "sakura": {
        "label": "SAKURA PINK",
        "swatch": "#F9A8D4",
        "accent": (104, 42, 76),
        "accent_hi": (244, 148, 200),
        "surface": (40, 18, 30),
        "deep": (18, 8, 14),
        "acrylic_bgr": 0x1A0C22,
        "pip_border_bgr": 0x00583268,
        "text_muted": "#D2B2C2",
        "text_title": "#F2D2E2",
    },
    "rose_quartz": {
        "label": "ROSE QUARTZ",
        "swatch": "#F472B6",
        "accent": (110, 28, 72),
        "accent_hi": (236, 102, 174),
        "surface": (42, 13, 28),
        "deep": (19, 6, 13),
        "acrylic_bgr": 0x180824,
        "pip_border_bgr": 0x00522466,
        "text_muted": "#CFAAB8",
        "text_title": "#F2C6DC",
    },
    "berry_pink": {
        "label": "BERRY ROSE",
        "swatch": "#E11D6D",
        "accent": (102, 14, 48),
        "accent_hi": (220, 42, 108),
        "surface": (40, 9, 22),
        "deep": (18, 4, 10),
        "acrylic_bgr": 0x140624,
        "pip_border_bgr": 0x00461E64,
        "text_muted": "#CCA4B2",
        "text_title": "#ECC0D0",
    },
    "cyber_pink": {
        "label": "CYBER PINK",
        "swatch": "#FF2A85",
        "accent": (118, 12, 62),
        "accent_hi": (255, 58, 144),
        "surface": (44, 8, 26),
        "deep": (20, 4, 12),
        "acrylic_bgr": 0x180528,
        "pip_border_bgr": 0x00581C74,
        "text_muted": "#D8A6BE",
        "text_title": "#FFC6E0",
    },
    # --- BLUES & CYANS ---
    "glacier": {
        "label": "GLACIER BLUE",
        "swatch": "#7DD3FC",
        "accent": (16, 68, 98),
        "accent_hi": (112, 206, 250),
        "surface": (11, 28, 40),
        "deep": (5, 13, 19),
        "acrylic_bgr": 0x241808,
        "pip_border_bgr": 0x006A4C2C,
        "text_muted": "#A6C2D2",
        "text_title": "#CBE8F8",
    },
    "sky_blue": {
        "label": "DEEP SKY",
        "swatch": "#0EA5E9",
        "accent": (8, 62, 104),
        "accent_hi": (28, 168, 238),
        "surface": (8, 24, 42),
        "deep": (4, 11, 20),
        "acrylic_bgr": 0x261406,
        "pip_border_bgr": 0x006E4822,
        "text_muted": "#A2BCCE",
        "text_title": "#C2E2F6",
    },
    "cobalt": {
        "label": "MIDNIGHT COBALT",
        "swatch": "#3888F2",
        "accent": (10, 46, 102),
        "accent_hi": (44, 122, 220),
        "surface": (10, 22, 46),
        "deep": (4, 10, 22),
        "acrylic_bgr": 0x241206,
        "pip_border_bgr": 0x006A4424,
        "text_muted": "#A2B2C8",
        "text_title": "#B4C4DA",
    },
    "petronas": {
        "label": "PETRONAS TEAL",
        "swatch": "#22C4B8",
        "accent": (6, 70, 68),
        "accent_hi": (28, 158, 150),
        "surface": (8, 30, 32),
        "deep": (3, 13, 15),
        "acrylic_bgr": 0x1C1804,
        "pip_border_bgr": 0x00524E22,
        "text_muted": "#A0BEBE",
        "text_title": "#B4CECE",
    },
    # --- PURPLES ---
    "lavender": {
        "label": "LAVENDER MIST",
        "swatch": "#C4B5FD",
        "accent": (68, 52, 118),
        "accent_hi": (176, 156, 246),
        "surface": (28, 22, 48),
        "deep": (13, 10, 22),
        "acrylic_bgr": 0x2A141A,
        "pip_border_bgr": 0x00724A56,
        "text_muted": "#BEB6D6",
        "text_title": "#DDD4FA",
    },
    "amethyst": {
        "label": "ROYAL AMETHYST",
        "swatch": "#9E62F0",
        "accent": (58, 24, 96),
        "accent_hi": (134, 74, 204),
        "surface": (26, 14, 44),
        "deep": (12, 6, 20),
        "acrylic_bgr": 0x240C18,
        "pip_border_bgr": 0x0062344C,
        "text_muted": "#B8AAC8",
        "text_title": "#C8B8DA",
    },
    "ultraviolet": {
        "label": "ULTRAVIOLET",
        "swatch": "#7C3AED",
        "accent": (54, 18, 118),
        "accent_hi": (124, 58, 237),
        "surface": (24, 10, 48),
        "deep": (11, 5, 22),
        "acrylic_bgr": 0x2A0916,
        "pip_border_bgr": 0x0072284A,
        "text_muted": "#B4A6D2",
        "text_title": "#D2C2F4",
    },
    "orchid": {
        "label": "DARK ORCHID",
        "swatch": "#D946EF",
        "accent": (88, 18, 102),
        "accent_hi": (212, 68, 236),
        "surface": (36, 10, 42),
        "deep": (16, 5, 20),
        "acrylic_bgr": 0x240820,
        "pip_border_bgr": 0x0068245E,
        "text_muted": "#C8A6CE",
        "text_title": "#EBC2F2",
    },
    # --- NEONS ---
    "neon_mint": {
        "label": "NEON MINT",
        "swatch": "#00FF88",
        "accent": (0, 96, 54),
        "accent_hi": (0, 255, 136),
        "surface": (4, 34, 20),
        "deep": (2, 14, 8),
        "acrylic_bgr": 0x0E1A04,
        "pip_border_bgr": 0x00467428,
        "text_muted": "#A4D4BA",
        "text_title": "#C6FFE2",
    },
    "neon_cyan": {
        "label": "NEON CYAN",
        "swatch": "#00F0FF",
        "accent": (0, 82, 98),
        "accent_hi": (0, 240, 255),
        "surface": (4, 28, 36),
        "deep": (2, 12, 16),
        "acrylic_bgr": 0x201804,
        "pip_border_bgr": 0x006E621C,
        "text_muted": "#A0D2DC",
        "text_title": "#C8F8FF",
    },
    "neon_lime": {
        "label": "ACID LIME",
        "swatch": "#B8FF00",
        "accent": (64, 86, 0),
        "accent_hi": (184, 255, 0),
        "surface": (24, 32, 6),
        "deep": (11, 14, 3),
        "acrylic_bgr": 0x041812,
        "pip_border_bgr": 0x001C644E,
        "text_muted": "#BCC89E",
        "text_title": "#E4FFAC",
    },
    "neon_magenta": {
        "label": "NEON PULSE",
        "swatch": "#FF0099",
        "accent": (114, 0, 68),
        "accent_hi": (255, 24, 160),
        "surface": (42, 6, 28),
        "deep": (19, 3, 13),
        "acrylic_bgr": 0x1A0426,
        "pip_border_bgr": 0x00601674,
        "text_muted": "#D8A4C2",
        "text_title": "#FFC4E6",
    },
    # --- MONOCHROME & METALS ---
    "pitch_black": {
        "label": "PITCH BLACK",
        "swatch": "#2E3136",
        "accent": (28, 30, 34),
        "accent_hi": (78, 82, 90),
        "surface": (11, 12, 14),
        "deep": (3, 3, 4),
        "acrylic_bgr": 0x060606,
        "pip_border_bgr": 0x00343434,
        "text_muted": "#9CA2AA",
        "text_title": "#D0D4DA",
    },
    "graphite": {
        "label": "GRAPHITE GRAY",
        "swatch": "#8E96A0",
        "accent": (72, 77, 84),
        "accent_hi": (144, 152, 162),
        "surface": (34, 37, 42),
        "deep": (16, 18, 21),
        "acrylic_bgr": 0x24211E,
        "pip_border_bgr": 0x0066605A,
        "text_muted": "#B6BCC4",
        "text_title": "#D8DEE6",
    },
    "silver": {
        "label": "LIQUID SILVER",
        "swatch": "#E5EBF2",
        "accent": (118, 126, 138),
        "accent_hi": (212, 220, 232),
        "surface": (56, 62, 70),
        "deep": (26, 29, 34),
        "acrylic_bgr": 0x36312C,
        "pip_border_bgr": 0x00968E84,
        "text_muted": "#CFD6DE",
        "text_title": "#F2F6FA",
    },
    "obsidian": {
        "label": "OBSIDIAN",
        "swatch": "#C6CED6",
        "accent": (50, 54, 62),
        "accent_hi": (126, 134, 148),
        "surface": (22, 24, 28),
        "deep": (9, 10, 12),
        "acrylic_bgr": 0x161412,
        "pip_border_bgr": 0x004E4A46,
        "text_muted": "#A8AEB6",
        "text_title": "#C2C8D0",
    },
    "amber": {
        "label": "AMBER GOLD",
        "swatch": "#E0A442",
        "accent": (86, 56, 14),
        "accent_hi": (184, 126, 42),
        "surface": (36, 24, 10),
        "deep": (16, 11, 4),
        "acrylic_bgr": 0x061420,
        "pip_border_bgr": 0x00244860,
        "text_muted": "#C4B69E",
        "text_title": "#D4C6AE",
    },
    "menthol": {
        "label": "MENTHOL ICE",
        "swatch": "#7CEFD4",
        "accent": (16, 94, 82),
        "accent_hi": (124, 239, 212),
        "surface": (10, 34, 30),
        "deep": (4, 15, 14),
        "acrylic_bgr": 0x1A1E08,
        "pip_border_bgr": 0x00586E34,
        "text_muted": "#A8CFC5",
        "text_title": "#D2FAF0",
    },
    "tiffany": {
        "label": "TIFFANY BLUE",
        "swatch": "#81D8D0",
        "accent": (18, 92, 90),
        "accent_hi": (129, 216, 208),
        "surface": (10, 34, 36),
        "deep": (4, 15, 16),
        "acrylic_bgr": 0x201E08,
        "pip_border_bgr": 0x00666A36,
        "text_muted": "#A8CACA",
        "text_title": "#D2F4F2",
    },
    # --- WARMS ---
    "orange": {
        "label": "PAPAYA ORANGE",
        "swatch": "#FF6B1A",
        "accent": (132, 46, 8),
        "accent_hi": (255, 118, 42),
        "surface": (44, 19, 7),
        "deep": (20, 8, 3),
        "acrylic_bgr": 0x061226,
        "pip_border_bgr": 0x001E447A,
        "text_muted": "#D8B4A0",
        "text_title": "#FFD8C2",
    },
    "coral": {
        "label": "CORAL PEACH",
        "swatch": "#FF7E67",
        "accent": (126, 48, 36),
        "accent_hi": (255, 134, 112),
        "surface": (44, 18, 15),
        "deep": (20, 8, 7),
        "acrylic_bgr": 0x0C1226,
        "pip_border_bgr": 0x00344278,
        "text_muted": "#D6B2AC",
        "text_title": "#FFD6CE",
    },
    "crimson": {
        "label": "CRIMSON RUBY",
        "swatch": "#F43F5E",
        "accent": (118, 16, 34),
        "accent_hi": (244, 68, 98),
        "surface": (42, 9, 16),
        "deep": (19, 4, 7),
        "acrylic_bgr": 0x100826,
        "pip_border_bgr": 0x003A2472,
        "text_muted": "#D4A6AE",
        "text_title": "#FFC8D2",
    },
    "champagne": {
        "label": "CHAMPAGNE",
        "swatch": "#E8CFA0",
        "accent": (94, 76, 46),
        "accent_hi": (228, 200, 148),
        "surface": (36, 30, 20),
        "deep": (16, 13, 9),
        "acrylic_bgr": 0x121C22,
        "pip_border_bgr": 0x00465E6E,
        "text_muted": "#C8BEA8",
        "text_title": "#F2E6CC",
    },
    "cyber_yellow": {
        "label": "CYBER YELLOW",
        "swatch": "#FFE600",
        "accent": (108, 94, 0),
        "accent_hi": (255, 230, 0),
        "surface": (38, 34, 6),
        "deep": (17, 15, 3),
        "acrylic_bgr": 0x041C22,
        "pip_border_bgr": 0x00166474,
        "text_muted": "#CFC89C",
        "text_title": "#FFF6B0",
    },
    "mocha": {
        "label": "MOCHA MOUSSE",
        "swatch": "#C29B7B",
        "accent": (84, 58, 42),
        "accent_hi": (194, 155, 123),
        "surface": (34, 24, 18),
        "deep": (15, 11, 8),
        "acrylic_bgr": 0x101620,
        "pip_border_bgr": 0x003E4C62,
        "text_muted": "#C4B4A8",
        "text_title": "#E8D8CC",
    },
}


def _normalize_color_theme(theme_id: Optional[str]) -> str:
    return theme_id if theme_id in COLOR_THEMES else DEFAULT_COLOR_THEME


def _get_theme(theme_id: Optional[str]) -> Dict:
    return COLOR_THEMES[_normalize_color_theme(theme_id)]


def _mix_rgb(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        max(0, min(255, round(c1[0] + (c2[0] - c1[0]) * t))),
        max(0, min(255, round(c1[1] + (c2[1] - c1[1]) * t))),
        max(0, min(255, round(c1[2] + (c2[2] - c1[2]) * t))),
    )


def _rgba(rgb: Tuple[int, int, int], alpha: int) -> QColor:
    return QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(alpha))))


def _safe_print(msg: str) -> None:
    try:
        if sys.stdout is not None:
            print(msg, flush=True)
    except Exception:
        pass

_LOG_LOCK = threading.Lock()


def _app_base_dir() -> str:
    """Return folder containing 01GATE_Player.exe (frozen) or 01gate_player.py."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _app_data_dir() -> str:
    r"""Persistent user data folder (%LOCALAPPDATA%GATE Player), migrating legacy APEX state if present."""
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        path = os.path.join(root, APP_NAME)
        legacy_state = os.path.join(root, "APEX", "state.json")
    else:
        path = os.path.join(os.path.expanduser("~"), ".01gate_player")
        legacy_state = os.path.join(os.path.expanduser("~"), ".apex_player", "state.json")
    try:
        os.makedirs(path, exist_ok=True)
        new_state = os.path.join(path, "state.json")
        if (not os.path.exists(new_state)) and os.path.exists(legacy_state):
            try:
                shutil.copy2(legacy_state, new_state)
            except Exception:
                pass
    except Exception:
        return tempfile.gettempdir()
    return path


def _resolve_log_path() -> str:
    """Store 01gate_player_errors.log next to the executable/script, or in AppData if read-only."""
    try:
        candidate = os.path.join(_app_base_dir(), "01gate_player_errors.log")
        with open(candidate, "a", encoding="utf-8"):
            pass
        return candidate
    except Exception:
        return os.path.join(_app_data_dir(), "01gate_player_errors.log")


LOG_PATH = _resolve_log_path()


def _trim_log_if_huge(max_bytes: int = 2 * 1024 * 1024) -> None:
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > max_bytes:
            with open(LOG_PATH, "rb") as f:
                f.seek(-max_bytes // 2, os.SEEK_END)
                tail = f.read()
            with open(LOG_PATH, "wb") as f:
                f.write(b"--- [01GATE Player] Log truncated ---\n")
                f.write(tail)
    except Exception:
        pass


def log_event(level: str, message: str) -> None:
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] [{level}] {message}\n"
    with _LOG_LOCK:
        try:
            with open(LOG_PATH, "a", encoding="utf-8", errors="replace") as f:
                f.write(line)
        except Exception:
            pass


def show_error_dialog(title: str, message: str) -> None:
    log_event("FATAL", f"{title}\n{message}")
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    sys.stderr.write(f"{title}\n{message}\n")


def find_ffmpeg_exe() -> Optional[str]:
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


_trim_log_if_huge()
try:
    _fault_log_handle = open(LOG_PATH, "a", encoding="utf-8", errors="replace")
    faulthandler.enable(_fault_log_handle)
except Exception:
    _fault_log_handle = None


def _global_excepthook(exc_type, exc_value, exc_tb):
    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    log_event("ERROR", f"Unhandled exception:\n{tb_text}")
    sys.__excepthook__(exc_type, exc_value, exc_tb)


sys.excepthook = _global_excepthook


try:
    if sys.platform == "win32":
        from ctypes import wintypes

    from PyQt6.QtCore import (
        PYQT_VERSION_STR,
        QT_VERSION_STR,
        QBuffer,
        QEvent,
        QIODevice,
        QPoint,
        QPointF,
        QRect,
        QRectF,
        QSize,
        QSizeF,
        Qt,
        QThread,
        QTimer,
        QUrl,
        QtMsgType,
        pyqtSignal,
        qInstallMessageHandler,
    )
    from PyQt6.QtGui import (
        QBrush,
        QColor,
        QCursor,
        QDesktopServices,
        QFont,
        QIcon,
        QImage,
        QKeySequence,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QPolygonF,
        QRadialGradient,
        QShortcut,
    )
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem
    from PyQt6.QtWidgets import (
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QDialog,
        QFileDialog,
        QFrame,
        QGraphicsScene,
        QGraphicsView,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QSizePolicy,
        QSlider,
        QVBoxLayout,
        QWidget,
    )
    try:
        from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    except Exception:
        QLocalServer = None  # type: ignore[assignment]
        QLocalSocket = None  # type: ignore[assignment]
except Exception:
    show_error_dialog(f"{APP_NAME} — Import Error", traceback.format_exc())
    sys.exit(1)


def _qt_message_handler(mode, context, message):
    try:
        if mode == QtMsgType.QtWarningMsg:
            log_event("QT_WARN", message)
        elif mode == QtMsgType.QtCriticalMsg:
            log_event("QT_CRIT", message)
        elif mode == QtMsgType.QtFatalMsg:
            log_event("QT_FATAL", message)
    except Exception:
        pass


AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus",
    ".aiff", ".alac", ".ape", ".wv", ".mka", ".amr", ".ac3", ".dts",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".webm", ".mov", ".wmv", ".flv", ".ts",
    ".m2ts", ".mts", ".m4v", ".mpg", ".mpeg", ".vob", ".3gp", ".ogv",
    ".asf", ".rmvb", ".divx", ".f4v",
}
PREFER_FFMPEG_EXTENSIONS = {".ape", ".wv", ".rmvb", ".dts", ".vob", ".f4v"}
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
TRACK_NAME_ROLE = Qt.ItemDataRole.UserRole + 1
TRACK_IS_VIDEO_ROLE = Qt.ItemDataRole.UserRole + 2


def format_time(ms: int) -> str:
    if ms < 0:
        ms = 0
    total_sec = ms // 1000
    minutes, seconds = divmod(total_sec, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"



# --- Хранилище позиций воспроизведения (длинные фильмы/подкасты) и настроек ---
class ResumeStore:
    r"""Persist video/audio resume positions, volume, theme, glass settings, and PiP bounds in %LOCALAPPDATA%\01GATE Player\state.json."""

    VIDEO_MIN_DURATION_MS = 45_000    # 45 seconds
    AUDIO_MIN_DURATION_MS = 600_000   # 10 minutes (short songs start at 0:00)
    MIN_SAVE_POS_MS = 3_000           # ignore first 3 seconds
    END_MARGIN_MS = 15_000            # last 15 seconds = finished
    END_RATIO = 0.96                  # >96% = finished
    MAX_ENTRIES = 300

    def __init__(self, state_path: Optional[str] = None):
        self.state_path = state_path or os.path.join(_app_data_dir(), "state.json")
        self.data: Dict = {"volume": 100, "glass_mode": DEFAULT_GLASS_MODE, "glass_opacity": DEFAULT_GLASS_OPACITY, "color_theme": DEFAULT_COLOR_THEME, "auto_pip": True, "pip_corner": 0, "pip_rect": None, "positions": {}}
        self._load()

    def _load(self) -> None:
        try:
            if os.path.exists(self.state_path):
                with open(self.state_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    vol = raw.get("volume", 100)
                    if isinstance(vol, int):
                        self.data["volume"] = max(0, min(100, vol))
                    gm = raw.get("glass_mode")
                    if isinstance(gm, str):
                        self.data["glass_mode"] = _normalize_glass_mode(gm)
                    go = raw.get("glass_opacity")
                    if isinstance(go, int):
                        self.data["glass_opacity"] = max(10, min(100, go))
                    ct = raw.get("color_theme")
                    if isinstance(ct, str):
                        self.data["color_theme"] = _normalize_color_theme(ct)
                    ap = raw.get("auto_pip")
                    if isinstance(ap, bool):
                        self.data["auto_pip"] = ap
                    pc = raw.get("pip_corner")
                    if isinstance(pc, int) and 0 <= pc <= 3:
                        self.data["pip_corner"] = pc
                    pip_r = raw.get("pip_rect")
                    if isinstance(pip_r, list) and len(pip_r) == 4 and all(isinstance(v, int) for v in pip_r):
                        self.data["pip_rect"] = pip_r
                    positions = raw.get("positions")
                    if isinstance(positions, dict):
                        self.data["positions"] = positions
        except Exception as exc:
            log_event("WARN", f"Failed to read state.json: {exc}")

    def _save(self) -> None:
        try:
            positions = self.data.get("positions", {})
            if len(positions) > self.MAX_ENTRIES:
                ordered = sorted(
                    positions.items(),
                    key=lambda kv: kv[1].get("updated", 0) if isinstance(kv[1], dict) else 0,
                    reverse=True,
                )
                self.data["positions"] = dict(ordered[: self.MAX_ENTRIES])

            parent = os.path.dirname(self.state_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = self.state_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.state_path)
        except Exception as exc:
            log_event("WARN", f"Failed to write state.json: {exc}")

    @staticmethod
    def _file_sig(file_path: str) -> Tuple[str, str, int]:
        norm = os.path.normcase(os.path.abspath(file_path))
        name = os.path.basename(file_path).lower()
        try:
            size = int(os.path.getsize(file_path))
        except Exception:
            size = 0
        key = f"{norm}|{size}"
        return key, name, size

    def get_saved_position(self, file_path: str) -> Optional[int]:
        if not file_path:
            return None
        key, name, size = self._file_sig(file_path)
        positions = self.data.get("positions", {})
        entry = positions.get(key)
        if entry is None and size > 0:
            for item in positions.values():
                if isinstance(item, dict) and item.get("name") == name and item.get("size") == size:
                    entry = item
                    break
        if not isinstance(entry, dict):
            return None
        pos = entry.get("pos")
        dur = entry.get("dur", 0)
        if not isinstance(pos, int) or pos < self.MIN_SAVE_POS_MS:
            return None
        if isinstance(dur, int) and dur > 0:
            end_margin = min(self.END_MARGIN_MS, int(dur * 0.06))
            if pos >= dur - end_margin or (pos / float(dur)) >= self.END_RATIO:
                return None
        return pos

    def update_position(
        self,
        file_path: str,
        position_ms: int,
        duration_ms: int,
        is_video: bool,
        force: bool = False,
        allow_clear_start: bool = False,
    ) -> None:
        if not file_path or duration_ms <= 0:
            return
        min_dur = self.VIDEO_MIN_DURATION_MS if is_video else self.AUDIO_MIN_DURATION_MS
        if duration_ms < min_dur:
            return

        key, name, size = self._file_sig(file_path)
        positions = self.data.setdefault("positions", {})

        end_margin = min(self.END_MARGIN_MS, int(duration_ms * 0.06))
        is_near_end = (position_ms >= duration_ms - end_margin) or (
            (position_ms / float(duration_ms)) >= self.END_RATIO
        )
        if is_near_end:
            if key in positions:
                del positions[key]
                self._save()
            return

        if position_ms < self.MIN_SAVE_POS_MS:
            # Никогда не стираем ранее сохранённую позицию случайным нулём при stop()/закрытии —
            # стираем только если пользователь сам явно перемотал в самое начало
            if allow_clear_start and key in positions:
                del positions[key]
                self._save()
            return

        prev = positions.get(key)
        if (not force) and isinstance(prev, dict) and abs(prev.get("pos", -99999) - position_ms) < 1500:
            return

        positions[key] = {
            "path": os.path.abspath(file_path),
            "name": name,
            "size": size,
            "pos": int(position_ms),
            "dur": int(duration_ms),
            "updated": int(time.time()),
        }
        self._save()

    def clear_position(self, file_path: str) -> None:
        if not file_path:
            return
        key, name, size = self._file_sig(file_path)
        positions = self.data.get("positions", {})
        removed = False
        if key in positions:
            del positions[key]
            removed = True
        elif size > 0:
            to_del = [
                k for k, v in positions.items()
                if isinstance(v, dict) and v.get("name") == name and v.get("size") == size
            ]
            for k in to_del:
                del positions[k]
                removed = True
        if removed:
            self._save()

    def get_volume(self) -> int:
        val = self.data.get("volume", 100)
        return max(0, min(100, int(val))) if isinstance(val, int) else 100

    def set_volume(self, volume: int) -> None:
        v = max(0, min(100, int(volume)))
        if self.data.get("volume") != v:
            self.data["volume"] = v
            self._save()

    def get_pip_rect(self) -> Optional[Tuple[int, int, int, int]]:
        r = self.data.get("pip_rect")
        if isinstance(r, list) and len(r) == 4 and all(isinstance(v, int) for v in r):
            return (r[0], r[1], r[2], r[3])
        return None

    def set_pip_rect(self, rect: Tuple[int, int, int, int]) -> None:
        new_r = [int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])]
        if self.data.get("pip_rect") != new_r:
            self.data["pip_rect"] = new_r
            self._save()

    def get_glass_mode(self) -> str:
        return _normalize_glass_mode(self.data.get("glass_mode"))

    def set_glass_mode(self, mode: str) -> None:
        m = _normalize_glass_mode(mode)
        if self.data.get("glass_mode") != m:
            self.data["glass_mode"] = m
            self._save()

    def get_glass_opacity(self) -> int:
        val = self.data.get("glass_opacity", DEFAULT_GLASS_OPACITY)
        return max(10, min(100, int(val))) if isinstance(val, int) else DEFAULT_GLASS_OPACITY

    def set_glass_opacity(self, opacity: int) -> None:
        v = max(10, min(100, int(opacity)))
        if self.data.get("glass_opacity") != v:
            self.data["glass_opacity"] = v
            self._save()

    def get_color_theme(self) -> str:
        return _normalize_color_theme(self.data.get("color_theme"))

    def set_color_theme(self, theme_id: str) -> None:
        t = _normalize_color_theme(theme_id)
        if self.data.get("color_theme") != t:
            self.data["color_theme"] = t
            self._save()

    def get_auto_pip(self) -> bool:
        val = self.data.get("auto_pip", True)
        return bool(val) if isinstance(val, bool) else True

    def set_auto_pip(self, enabled: bool) -> None:
        b = bool(enabled)
        if self.data.get("auto_pip") != b:
            self.data["auto_pip"] = b
            self._save()

    def get_pip_corner(self) -> int:
        val = self.data.get("pip_corner", 0)
        return int(val) if isinstance(val, int) and 0 <= val <= 3 else 0

    def set_pip_corner(self, corner: int) -> None:
        c = int(corner) % 4
        if self.data.get("pip_corner") != c:
            self.data["pip_corner"] = c
            self._save()


def export_app_ico(out_path: str) -> str:
    """Generate multi-resolution .ico (16..256 px, PNG-in-ICO) via PyQt6."""
    app = QApplication.instance()
    created_app = False
    if app is None:
        app = QApplication(["01gate_ico"])
        created_app = True

    icon = create_app_icon()
    frames: List[Tuple[int, bytes]] = []
    for sz in (16, 24, 32, 48, 64, 128, 256):
        pm = icon.pixmap(sz, sz)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pm.save(buf, "PNG")
        frames.append((sz, bytes(buf.data())))
        buf.close()

    count = len(frames)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = []
    blobs = []
    for sz, png_bytes in frames:
        w = 0 if sz >= 256 else sz
        h = 0 if sz >= 256 else sz
        entries.append(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png_bytes), offset))
        blobs.append(png_bytes)
        offset += len(png_bytes)

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(header + b"".join(entries) + b"".join(blobs))

    if created_app:
        app.quit()
    return out_path


# --- Безопасная регистрация ассоциаций файлов в Windows (только HKCU, без прав админа) ---
WIN_VIDEO_ASSOC_EXTS = [
    ".mp4", ".mkv", ".avi", ".webm", ".mov", ".wmv", ".flv", ".ts",
    ".m2ts", ".mts", ".m4v", ".mpg", ".mpeg", ".vob", ".3gp", ".ogv",
]
WIN_AUDIO_ASSOC_EXTS = [
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus",
    ".aiff", ".alac", ".mka", ".ac3", ".ape", ".wv",
]
WIN_VIDEO_MIME_TYPES = [
    "video/mp4", "video/x-matroska", "video/x-msvideo", "video/webm",
    "video/quicktime", "video/x-ms-wmv", "video/mpeg",
]
WIN_AUDIO_MIME_TYPES = [
    "audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav",
    "audio/flac", "audio/ogg", "audio/mp4", "audio/aac", "audio/opus",
]


def _win_notify_shell_assoc_changed() -> None:
    if sys.platform != "win32":
        return
    try:
        shell32 = ctypes.WinDLL("shell32")
        shell32.SHChangeNotify.argtypes = [ctypes.c_long, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        shell32.SHChangeNotify.restype = None
        shell32.SHChangeNotify(0x08000000, 0x0000, None, None)  # SHCNE_ASSOCCHANGED
    except Exception:
        pass


def register_windows_associations(
    include_audio: bool = True,
    open_settings: bool = True,
    target_path: Optional[str] = None,
    ico_override: Optional[str] = None,
) -> Tuple[bool, str]:
    """Register 01GATE Player in HKCU (Open With + Windows Default Apps).
    Does not require admin privileges and never modifies MPC-HC or K-Lite."""
    if sys.platform != "win32":
        return False, "File association is only supported on Windows."

    import winreg

    try:
        resolved_target = os.path.abspath(target_path) if target_path else None
        if resolved_target and resolved_target.lower().endswith(".exe"):
            open_cmd = f'"{resolved_target}" "%1"'
            icon_ref = f'"{ico_override}",0' if ico_override else f'"{resolved_target}",0'
            app_reg_name = os.path.basename(resolved_target)
        elif resolved_target:
            py_dir = os.path.dirname(os.path.abspath(sys.executable))
            pythonw = os.path.join(py_dir, "pythonw.exe")
            launcher = pythonw if os.path.exists(pythonw) else os.path.abspath(sys.executable)
            open_cmd = f'"{launcher}" "{resolved_target}" "%1"'
            ico_path = ico_override or os.path.join(_app_data_dir(), "01gate_player.ico")
            if not os.path.exists(ico_path):
                export_app_ico(ico_path)
            icon_ref = f'"{ico_path}",0'
            app_reg_name = os.path.basename(resolved_target)
        elif getattr(sys, "frozen", False):
            exe_path = os.path.abspath(sys.executable)
            open_cmd = f'"{exe_path}" "%1"'
            icon_ref = f'"{exe_path}",0'
            app_reg_name = os.path.basename(exe_path)
        else:
            script_path = os.path.abspath(__file__)
            py_dir = os.path.dirname(os.path.abspath(sys.executable))
            pythonw = os.path.join(py_dir, "pythonw.exe")
            launcher = pythonw if os.path.exists(pythonw) else os.path.abspath(sys.executable)
            open_cmd = f'"{launcher}" "{script_path}" "%1"'
            ico_path = os.path.join(_app_data_dir(), "01gate_player.ico")
            export_app_ico(ico_path)
            icon_ref = f'"{ico_path}",0'
            app_reg_name = APP_SCRIPT_NAME

        def _set_val(subkey: str, name: str, val: str, reg_type: int = winreg.REG_SZ) -> None:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, name, 0, reg_type, val)

        def _set_none(subkey: str, name: str) -> None:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, name, 0, winreg.REG_NONE, b"")

        _set_val(r"Software\Classes\01GATEPlayer.Video", "", "01GATE Player Video")
        _set_val(r"Software\Classes\01GATEPlayer.Video", "FriendlyTypeName", "01GATE Player Video")
        _set_val(r"Software\Classes\01GATEPlayer.Video\DefaultIcon", "", icon_ref)
        _set_val(r"Software\Classes\01GATEPlayer.Video\shell\open", "FriendlyAppName", APP_NAME)
        _set_val(r"Software\Classes\01GATEPlayer.Video\shell\open\command", "", open_cmd)

        if include_audio:
            _set_val(r"Software\Classes\01GATEPlayer.Audio", "", "01GATE Player Audio")
            _set_val(r"Software\Classes\01GATEPlayer.Audio", "FriendlyTypeName", "01GATE Player Audio")
            _set_val(r"Software\Classes\01GATEPlayer.Audio\DefaultIcon", "", icon_ref)
            _set_val(r"Software\Classes\01GATEPlayer.Audio\shell\open", "FriendlyAppName", APP_NAME)
            _set_val(r"Software\Classes\01GATEPlayer.Audio\shell\open\command", "", open_cmd)

        app_key = rf"Software\Classes\Applications\{app_reg_name}"
        _set_val(app_key, "FriendlyAppName", APP_NAME)
        _set_val(rf"{app_key}\DefaultIcon", "", icon_ref)
        _set_val(rf"{app_key}\shell\open\command", "", open_cmd)

        cap_key = r"Software\01GATEPlayer\Capabilities"
        _set_val(cap_key, "ApplicationName", APP_NAME)
        _set_val(cap_key, "ApplicationDescription", "01GATE Player — Liquid Glass Media Player (01gate.com)")
        _set_val(cap_key, "ApplicationIcon", icon_ref)

        for ext in WIN_VIDEO_ASSOC_EXTS:
            _set_val(rf"{cap_key}\FileAssociations", ext, "01GATEPlayer.Video")
            _set_val(rf"{app_key}\SupportedTypes", ext, "")
            _set_none(rf"Software\Classes\{ext}\OpenWithProgids", "01GATEPlayer.Video")

        for mime in WIN_VIDEO_MIME_TYPES:
            _set_val(rf"{cap_key}\MIMEAssociations", mime, "01GATEPlayer.Video")

        if include_audio:
            for ext in WIN_AUDIO_ASSOC_EXTS:
                _set_val(rf"{cap_key}\FileAssociations", ext, "01GATEPlayer.Audio")
                _set_val(rf"{app_key}\SupportedTypes", ext, "")
                _set_none(rf"Software\Classes\{ext}\OpenWithProgids", "01GATEPlayer.Audio")
            for mime in WIN_AUDIO_MIME_TYPES:
                _set_val(rf"{cap_key}\MIMEAssociations", mime, "01GATEPlayer.Audio")

        _set_val(r"Software\RegisteredApplications", APP_NAME, cap_key)
        _win_notify_shell_assoc_changed()
        log_event("INFO", f"Registered Windows file associations (include_audio={include_audio}, cmd={open_cmd})")

        if open_settings:
            try:
                os.startfile(f"ms-settings:defaultapps?registeredAppUser={APP_NAME}")
            except Exception:
                try:
                    os.startfile("ms-settings:defaultapps")
                except Exception:
                    pass

        return True, open_cmd
    except Exception as exc:
        log_event("ERROR", f"Failed to register Windows associations: {exc}")
        return False, str(exc)


def unregister_windows_associations() -> Tuple[bool, str]:
    """Remove all 01GATE Player HKCU registry entries without affecting MPC-HC or system codecs."""
    if sys.platform != "win32":
        return False, "Only supported on Windows."

    import winreg

    def _delete_tree(root, subkey: str) -> None:
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_ALL_ACCESS) as k:
                while True:
                    try:
                        child = winreg.EnumKey(k, 0)
                        _delete_tree(root, f"{subkey}\\{child}")
                    except OSError:
                        break
            winreg.DeleteKey(root, subkey)
        except OSError:
            pass

    def _delete_value(root, subkey: str, val_name: str) -> None:
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, val_name)
        except OSError:
            pass

    try:
        _delete_value(winreg.HKEY_CURRENT_USER, r"Software\RegisteredApplications", APP_NAME)
        _delete_tree(winreg.HKEY_CURRENT_USER, r"Software\01GATEPlayer")
        _delete_tree(winreg.HKEY_CURRENT_USER, r"Software\Classes\01GATEPlayer.Video")
        _delete_tree(winreg.HKEY_CURRENT_USER, r"Software\Classes\01GATEPlayer.Audio")
        _delete_tree(winreg.HKEY_CURRENT_USER, rf"Software\Classes\Applications\{APP_EXE_BASENAME}.exe")
        _delete_tree(winreg.HKEY_CURRENT_USER, rf"Software\Classes\Applications\{APP_SCRIPT_NAME}")

        for ext in WIN_VIDEO_ASSOC_EXTS:
            _delete_value(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{ext}\OpenWithProgids", "01GATEPlayer.Video")
        for ext in WIN_AUDIO_ASSOC_EXTS:
            _delete_value(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{ext}\OpenWithProgids", "01GATEPlayer.Audio")

        _win_notify_shell_assoc_changed()
        log_event("INFO", "Unregistered Windows file associations for 01GATE Player.")
        return True, "OK"
    except Exception as exc:
        log_event("ERROR", f"Failed to unregister Windows associations: {exc}")
        return False, str(exc)


def _send_ipc_payload(payload_obj: Dict) -> bool:
    if QLocalSocket is None:
        return False
    try:
        sock = QLocalSocket()
        sock.connectToServer(IPC_SERVER_NAME)
        if not sock.waitForConnected(180):
            return False
        payload = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8") + b"\n"
        sock.write(payload)
        sock.flush()
        sock.waitForBytesWritten(350)
        sock.disconnectFromServer()
        return True
    except Exception:
        return False


def _send_to_existing_instance(paths: List[str]) -> bool:
    """Forward file paths to an already running 01GATE Player instance via local socket."""
    return _send_ipc_payload({"paths": paths})


def _request_running_player_quit() -> None:
    """Gracefully close any running 01GATE Player instance without touching the current installer."""
    _send_ipc_payload({"cmd": "quit"})
    time.sleep(0.35)
    if sys.platform == "win32":
        try:
            my_pid = os.getpid()
            subprocess.run(
                ["taskkill", "/F", "/FI", f"IMAGENAME eq {APP_EXE_BASENAME}.exe", "/FI", f"PID ne {my_pid}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
                timeout=4,
            )
        except Exception:
            pass


# --- Универсальный фоновый декодер через полный FFmpeg (запасной вариант для редких кодеков) ---
class CodecTranscodeWorker(QThread):
    finished_ok = pyqtSignal(str, str)       # original_path, converted_path
    finished_err = pyqtSignal(str, str)      # original_path, error_text

    def __init__(self, ffmpeg_exe: str, src_path: str, dst_path: str, is_video: bool, parent=None):
        super().__init__(parent)
        self.ffmpeg_exe = ffmpeg_exe
        self.src_path = src_path
        self.dst_path = dst_path
        self.is_video = is_video
        self._proc: Optional[subprocess.Popen] = None
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def run(self):
        try:
            tmp_out = self.dst_path + ".part"
            if self.is_video:
                cmd = [
                    self.ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", self.src_path,
                    "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21",
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                    "-movflags", "+faststart",
                    "-f", "mp4", tmp_out,
                ]
            else:
                cmd = [
                    self.ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", self.src_path,
                    "-vn", "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
                    "-f", "wav", tmp_out,
                ]

            creationflags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
            _, stderr_data = self._proc.communicate()
            rc = self._proc.returncode
            self._proc = None

            if self._cancelled:
                try:
                    if os.path.exists(tmp_out):
                        os.remove(tmp_out)
                except Exception:
                    pass
                return

            if rc == 0 and os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 0:
                if os.path.exists(self.dst_path):
                    os.remove(self.dst_path)
                os.replace(tmp_out, self.dst_path)
                self.finished_ok.emit(self.src_path, self.dst_path)
            else:
                err_txt = (stderr_data or b"").decode("utf-8", errors="replace").strip() or f"ffmpeg exit code {rc}"
                try:
                    if os.path.exists(tmp_out):
                        os.remove(tmp_out)
                except Exception:
                    pass
                self.finished_err.emit(self.src_path, err_txt)
        except Exception as exc:
            self.finished_err.emit(self.src_path, str(exc))


# --- Безопасный Win32 / DWM Acrylic Blur + мгновенный TopMost (без мигания окна) ---
if sys.platform == "win32":
    class _ACCENT_POLICY(ctypes.Structure):
        _fields_ = [
            ("AccentState", ctypes.c_int),
            ("AccentFlags", ctypes.c_int),
            ("GradientColor", ctypes.c_uint),
            ("AnimationId", ctypes.c_int),
        ]

    class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
        _fields_ = [
            ("Attribute", ctypes.c_int),
            ("Data", ctypes.c_void_p),
            ("SizeOfData", ctypes.c_size_t),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

    _set_wca = getattr(_user32, "SetWindowCompositionAttribute", None)
    if _set_wca is not None:
        _set_wca.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
        _set_wca.restype = wintypes.BOOL

    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL

    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

    _dwmapi.DwmSetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    _kernel32.SetThreadExecutionState.restype = wintypes.DWORD


_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002


def set_windows_keep_awake(keep_display: bool, keep_system: bool) -> None:
    """Prevent display dimming and system sleep on Windows while playing media."""
    if sys.platform != "win32":
        return
    try:
        flags = _ES_CONTINUOUS
        if keep_system:
            flags |= _ES_SYSTEM_REQUIRED
        if keep_display:
            flags |= _ES_DISPLAY_REQUIRED
        _kernel32.SetThreadExecutionState(flags)
    except Exception as exc:
        log_event("WARN", f"SetThreadExecutionState failed: {exc}")


def restore_window_no_activate(widget: QWidget) -> None:
    """Restore window without stealing foreground focus from another app."""
    if sys.platform == "win32":
        try:
            _user32.ShowWindow(int(widget.winId()), 4)  # SW_SHOWNOACTIVATE
            return
        except Exception as exc:
            log_event("WARN", f"ShowWindow(SW_SHOWNOACTIVATE) failed: {exc}")
    widget.showNormal()


def set_window_topmost(widget: QWidget, topmost: bool) -> None:
    """Toggle always-on-top smoothly without recreating the window."""
    if sys.platform == "win32":
        try:
            hwnd = int(widget.winId())
            insert_after = ctypes.c_void_p(-1 if topmost else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
            flags = 0x0002 | 0x0001 | 0x0010  # SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            _user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags)
            return
        except Exception as exc:
            log_event("WARN", f"SetWindowPos topmost={topmost} failed: {exc}")
    widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, topmost)
    widget.show()


def set_windows_acrylic_blur(
    hwnd: int,
    blur_enabled: bool = True,
    round_corners: Optional[bool] = None,
    border_color_bgr: Optional[int] = None,
    glass_mode: str = DEFAULT_GLASS_MODE,
    glass_opacity: int = DEFAULT_GLASS_OPACITY,
    color_theme: str = DEFAULT_COLOR_THEME,
) -> Tuple[bool, bool]:
    """Configure Windows 10/11 DWM rounded corners & border while preserving true Qt alpha transparency.

    Keeping AccentState = 0 avoids Windows 11's opaque DWM fallback on WA_TranslucentBackground
    windows (and Battery Saver / disabled Transparency Effects) so all 4 glass modes stay genuinely
    see-through with zero window-drag lag.
    """
    if sys.platform != "win32":
        return False, False

    if round_corners is None:
        round_corners = blur_enabled

    has_corners = False
    try:
        build = sys.getwindowsversion().build

        dark = ctypes.c_int(1)
        _dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))

        if build >= 22000:
            pref = ctypes.c_int(2 if round_corners else 1)  # 2=ROUND, 1=DONOTROUND
            hr_c = _dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            has_corners = (hr_c == 0) and round_corners

            bcol = ctypes.c_uint(0xFFFFFFFE if border_color_bgr is None else border_color_bgr)
            _dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(bcol), ctypes.sizeof(bcol))

        if _set_wca is not None:
            policy = _ACCENT_POLICY()
            policy.AccentState = 0  # ACCENT_DISABLED -> pure per-pixel Qt alpha compositing
            policy.AccentFlags = 0
            policy.GradientColor = 0
            policy.AnimationId = 0

            data = _WINDOWCOMPOSITIONATTRIBDATA()
            data.Attribute = 19  # WCA_ACCENT_POLICY
            data.Data = ctypes.addressof(policy)
            data.SizeOfData = ctypes.sizeof(policy)
            _set_wca(hwnd, ctypes.byref(data))
    except Exception as exc:
        log_event("WARN", f"DWM/Glass call failed: {exc}")

    return False, has_corners


_WORDMARK_PIXMAP_CACHE: Optional[QPixmap] = None


def _resolve_logo_asset_path() -> Optional[str]:
    """Locate assets/01GATE.png next to the script, executable, or PyInstaller bundle."""
    candidates: List[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, LOGO_ASSET_RELPATH))
        candidates.append(os.path.join(meipass, "01GATE.png"))
    base = _app_base_dir()
    candidates.append(os.path.join(base, LOGO_ASSET_RELPATH))
    candidates.append(os.path.join(base, "_internal", LOGO_ASSET_RELPATH))
    candidates.append(os.path.join(base, "01GATE.png"))
    for p in candidates:
        if os.path.isfile(p):
            return os.path.abspath(p)
    return None


def _theme_wordmark_tint(color_theme: str, brighten: bool = False) -> QColor:
    """Return a crisp, legible accent color for the '01' digits matching the active theme."""
    tid = _normalize_color_theme(color_theme)
    if tid == "pitch_black":
        col = QColor("#8E96A3")
    else:
        col = QColor(_get_theme(tid)["swatch"])
    if brighten:
        col = col.lighter(118)
    return col


def get_brand_wordmark_pixmap(
    target_height: int,
    opacity: float = 1.0,
    color_theme: Optional[str] = None,
    brighten: bool = False,
) -> QPixmap:
    """Load assets/01GATE.png, recolor the '01' digits to match color_theme, and scale smoothly."""
    global _WORDMARK_PIXMAP_CACHE
    if _WORDMARK_PIXMAP_CACHE is None:
        pm = QPixmap()
        logo_path = _resolve_logo_asset_path()
        if logo_path:
            pm.load(logo_path)
        _WORDMARK_PIXMAP_CACHE = pm
    if _WORDMARK_PIXMAP_CACHE.isNull():
        return QPixmap()

    work_pm = _WORDMARK_PIXMAP_CACHE
    if color_theme is not None:
        tinted = work_pm.copy()
        # In assets/01GATE.png, '01' sits at x=5..169 and 'GATE' starts at x=199 (split at 28.5%)
        split_x = max(1, int(round(tinted.width() * 0.285)))
        tint_col = _theme_wordmark_tint(color_theme, brighten=brighten)
        p_tint = QPainter(tinted)
        p_tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p_tint.fillRect(0, 0, split_x, tinted.height(), tint_col)
        p_tint.end()
        work_pm = tinted

    scaled = work_pm.scaledToHeight(
        max(10, int(target_height)),
        Qt.TransformationMode.SmoothTransformation,
    )
    if opacity >= 0.99:
        return scaled
    faded = QPixmap(scaled.size())
    faded.fill(Qt.GlobalColor.transparent)
    p = QPainter(faded)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.setOpacity(max(0.1, min(1.0, float(opacity))))
    p.drawPixmap(0, 0, scaled)
    p.end()
    return faded


def create_app_icon(color_theme: str = DEFAULT_COLOR_THEME) -> QIcon:
    """Classic Liquid Glass Play-triangle icon used in Taskbar, Explorer, Shortcuts, and Setup."""
    th = _get_theme(color_theme)
    c_top = _mix_rgb(th["surface"], th["accent_hi"], 0.35)
    c_mid = _mix_rgb(th["deep"], th["accent"], 0.45)
    c_bot = th["deep"]
    d_in = _mix_rgb(th["deep"], th["accent"], 0.32)
    d_mid = _mix_rgb(th["deep"], (0, 0, 0), 0.18)
    d_out = _mix_rgb(th["deep"], (0, 0, 0), 0.55)

    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        s = float(size)
        pad = s * 0.05
        outer = QRectF(pad, pad, s - 2.0 * pad, s - 2.0 * pad)
        radius = s * 0.25

        bg_grad = QLinearGradient(0.0, pad, 0.0, s - pad)
        bg_grad.setColorAt(0.0, _rgba(c_top, 255))
        bg_grad.setColorAt(0.52, _rgba(c_mid, 255))
        bg_grad.setColorAt(1.0, _rgba(c_bot, 255))

        painter.setBrush(QBrush(bg_grad))
        rim_grad = QLinearGradient(outer.topLeft(), outer.bottomRight())
        rim_grad.setColorAt(0.0, QColor(255, 255, 255, 195))
        rim_grad.setColorAt(0.45, QColor(255, 255, 255, 65))
        rim_grad.setColorAt(1.0, QColor(255, 255, 255, 125))
        painter.setPen(QPen(QBrush(rim_grad), max(1.0, s * 0.034)))
        painter.drawRoundedRect(outer, radius, radius)

        if size >= 24:
            clip_path = QPainterPath()
            clip_path.addRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), radius - 1.0, radius - 1.0)
            painter.save()
            painter.setClipPath(clip_path)
            sheen = QLinearGradient(0.0, pad, 0.0, s * 0.50)
            sheen.setColorAt(0.0, QColor(255, 255, 255, 72))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(sheen))
            painter.drawEllipse(QRectF(-s * 0.15, -s * 0.30, s * 1.30, s * 0.78))
            painter.restore()

        inset = s * 0.18
        dial_rect = QRectF(inset, inset, s - 2.0 * inset, s - 2.0 * inset)
        dial_grad = QRadialGradient(s * 0.48, s * 0.46, s * 0.38)
        dial_grad.setColorAt(0.0, _rgba(d_in, 255))
        dial_grad.setColorAt(0.7, _rgba(d_mid, 255))
        dial_grad.setColorAt(1.0, _rgba(d_out, 255))

        painter.setBrush(QBrush(dial_grad))
        painter.setPen(QPen(QColor(255, 255, 255, 62), max(0.85, s * 0.022)))
        painter.drawEllipse(dial_rect)

        cx = s * 0.52
        cy = s * 0.50
        r = s * 0.175
        tri_grad = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
        tri_grad.setColorAt(0.0, QColor("#F5F8F6"))
        tri_grad.setColorAt(1.0, QColor("#B4C0B9"))

        painter.setBrush(QBrush(tri_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        play_poly = QPolygonF([
            QPointF(cx - 0.68 * r, cy - 0.96 * r),
            QPointF(cx + 1.02 * r, cy),
            QPointF(cx - 0.68 * r, cy + 0.96 * r),
        ])
        painter.drawPolygon(play_poly)

        painter.end()
        icon.addPixmap(pixmap)

    return icon

_FROST_NOISE_PIXMAP: Optional[QPixmap] = None


def _get_frost_noise_pixmap() -> QPixmap:
    """Build and cache a lightweight 64x64 translucent micro-grain texture for Frosted glass."""
    global _FROST_NOISE_PIXMAP
    if _FROST_NOISE_PIXMAP is None:
        size = 64
        img = QImage(size, size, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        # Deterministic fast hash -> delicate cool-white frosted crystal grain
        for y in range(size):
            for x in range(size):
                h = ((x * 374761393 + y * 668265263) ^ ((x + 17) * (y + 31) * 1274126177)) & 0xFFFFFFFF
                h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
                v = (h >> 24) & 0xFF
                if v > 140:
                    a = (v - 140) // 4  # 1..28 subtle frost sparkle
                    img.setPixelColor(x, y, QColor(242, 249, 255, a))
                elif v < 42:
                    a = (42 - v) // 5   # 1..8 subtle depth grain
                    img.setPixelColor(x, y, QColor(10, 16, 22, a))
        _FROST_NOISE_PIXMAP = QPixmap.fromImage(img)
    return _FROST_NOISE_PIXMAP


class LiquidGlassRoot(QWidget):
    """Root window surface with 4 genuinely transparent Liquid Glass optical finishes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.corner_radius = 10.0
        self.has_os_blur = False
        self.is_opaque_cinema = False
        self.glass_mode = DEFAULT_GLASS_MODE
        self.glass_opacity = DEFAULT_GLASS_OPACITY
        self.color_theme = DEFAULT_COLOR_THEME
        self.setMouseTracking(True)

    def set_glass_state(
        self,
        corner_radius: float,
        has_os_blur: bool,
        is_opaque_cinema: bool,
        glass_mode: str = DEFAULT_GLASS_MODE,
        glass_opacity: int = DEFAULT_GLASS_OPACITY,
        color_theme: str = DEFAULT_COLOR_THEME,
    ):
        self.corner_radius = corner_radius
        self.has_os_blur = has_os_blur
        self.is_opaque_cinema = is_opaque_cinema
        self.glass_mode = _normalize_glass_mode(glass_mode)
        self.glass_opacity = max(10, min(100, int(glass_opacity)))
        self.color_theme = _normalize_color_theme(color_theme)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect())

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        if self.is_opaque_cinema:
            painter.fillRect(rect, QColor("#020503"))
            painter.end()
            return

        painter.fillRect(rect, QColor(0, 0, 0, 0))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        r = self.corner_radius
        inner = rect.adjusted(0.6, 0.6, -0.6, -0.6)
        path = QPainterPath()
        if r > 0.5:
            path.addRoundedRect(inner, r, r)
        else:
            path.addRect(inner)

        painter.save()
        painter.setClipPath(path)

        op = self.glass_opacity / 100.0
        m = self.glass_mode
        a_top, a_mid, a_bot = _glass_root_alphas(m, self.glass_opacity)

        th = _get_theme(self.color_theme)
        c_top = _mix_rgb(th["surface"], th["accent"], 0.16 if m in ("liquid", "deep") else 0.10)
        c_mid = _mix_rgb(th["deep"], th["surface"], 0.52)
        c_bot = th["deep"]
        c_caustic = _mix_rgb(th["accent"], th["accent_hi"], 0.36 if m == "liquid" else 0.28)

        base_grad = QLinearGradient(0.0, 0.0, rect.width() * 0.22, rect.height())
        base_grad.setColorAt(0.0, _rgba(c_top, min(255, a_top)))
        base_grad.setColorAt(0.50, _rgba(c_mid, min(255, a_mid)))
        base_grad.setColorAt(1.0, _rgba(c_bot, min(255, a_bot)))
        painter.fillRect(rect, base_grad)

        if m == "frosted":
            # Translucent milky satin frost haze + tiled micro-grain crystal texture
            frost_haze = QLinearGradient(0.0, 0.0, rect.width() * 0.45, rect.height())
            haze_a1 = round(16 + 26 * op)
            haze_a2 = round(10 + 18 * op)
            frost_haze.setColorAt(0.0, QColor(238, 246, 255, haze_a1))
            frost_haze.setColorAt(0.55, QColor(225, 238, 248, haze_a2))
            frost_haze.setColorAt(1.0, QColor(215, 230, 242, haze_a1))
            painter.fillRect(rect, frost_haze)

            noise_pm = _get_frost_noise_pixmap()
            painter.save()
            painter.setOpacity(0.55 + 0.35 * op)
            painter.drawTiledPixmap(self.rect(), noise_pm)
            painter.restore()

        # Glossy curved-glass top meniscus highlight
        top_band = max(36.0, rect.height() * (0.14 if m == "liquid" else 0.11))
        if m == "liquid":
            sheen_top_a = 72
        elif m == "frosted":
            sheen_top_a = 52
        elif m == "deep":
            sheen_top_a = 38
        else:  # clear
            sheen_top_a = 30
        top_sheen = QLinearGradient(0.0, 0.0, 0.0, top_band)
        top_sheen.setColorAt(0.0, QColor(255, 255, 255, sheen_top_a))
        top_sheen.setColorAt(0.34, QColor(255, 255, 255, sheen_top_a // 3))
        top_sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(QRectF(0.0, 0.0, rect.width(), top_band), top_sheen)

        # Diagonal glass refraction glint
        diag_glint = QRadialGradient(
            rect.width() * 0.15,
            rect.height() * 0.04,
            max(rect.width(), rect.height()) * 0.80,
        )
        glint_a = 42 if m == "liquid" else (28 if m == "frosted" else (22 if m == "deep" else 16))
        diag_glint.setColorAt(0.0, QColor(255, 255, 255, glint_a))
        diag_glint.setColorAt(0.42, QColor(255, 255, 255, glint_a // 4))
        diag_glint.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(rect, diag_glint)

        # Luminous theme caustic in bottom-right corner
        bot_depth = QRadialGradient(
            rect.width() * 0.85,
            rect.height() * 1.02,
            max(rect.width(), rect.height()) * 0.62,
        )
        caustic_a = round(34 + 34 * op) if m == "liquid" else (
            round(22 + 24 * op) if m == "clear" else (
                round(28 + 30 * op) if m == "frosted" else round(50 + 42 * op)
            )
        )
        bot_depth.setColorAt(0.0, _rgba(c_caustic, caustic_a))
        bot_depth.setColorAt(1.0, _rgba(c_caustic, 0))
        painter.fillRect(rect, bot_depth)

        painter.restore()

        # Inner liquid refraction bevel line in LIQUID mode
        if m == "liquid" and r > 1.5:
            bevel = inner.adjusted(1.4, 1.4, -1.4, -1.4)
            bevel_path = QPainterPath()
            bevel_path.addRoundedRect(bevel, max(1.0, r - 1.4), max(1.0, r - 1.4))
            bevel_grad = QLinearGradient(bevel.topLeft(), bevel.bottomRight())
            bevel_grad.setColorAt(0.0, QColor(255, 255, 255, 58))
            bevel_grad.setColorAt(0.35, QColor(255, 255, 255, 10))
            bevel_grad.setColorAt(1.0, QColor(255, 255, 255, 30))
            painter.setPen(QPen(QBrush(bevel_grad), 0.9))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(bevel_path)

        # Crisp Fresnel glass edge highlight
        if m == "liquid":
            rim_tl, rim_br = 196, 118
        elif m == "frosted":
            rim_tl, rim_br = 162, 96
        elif m == "clear":
            rim_tl, rim_br = 136, 76
        else:  # deep
            rim_tl, rim_br = 132, 76

        rim_grad = QLinearGradient(inner.topLeft(), inner.bottomRight())
        rim_grad.setColorAt(0.0, QColor(255, 255, 255, rim_tl))
        rim_grad.setColorAt(0.24, QColor(255, 255, 255, 56 if m == "liquid" else 38))
        rim_grad.setColorAt(0.76, QColor(255, 255, 255, 34 if m == "liquid" else 24))
        rim_grad.setColorAt(1.0, QColor(255, 255, 255, rim_br))
        painter.setPen(QPen(QBrush(rim_grad), 1.3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        painter.end()

class LiquidGlassPanel(QFrame):
    """Floating Liquid Glass panel/capsule with adjustable transparency."""

    def __init__(self, variant: str = "card", parent=None):
        super().__init__(parent)
        self.variant = variant  # "card" | "capsule" | "video"
        self.corner_radius = 14.0
        self.hud_mode = False
        self.glass_mode = DEFAULT_GLASS_MODE
        self.glass_opacity = DEFAULT_GLASS_OPACITY
        self.color_theme = DEFAULT_COLOR_THEME
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_corner_radius(self, radius: float):
        if abs(self.corner_radius - radius) > 0.1:
            self.corner_radius = radius
            self.update()

    def set_hud_mode(self, enabled: bool):
        if self.hud_mode != enabled:
            self.hud_mode = enabled
            self.update()

    def set_glass_style(self, mode: str, opacity: int, color_theme: Optional[str] = None):
        m = _normalize_glass_mode(mode)
        op = max(10, min(100, int(opacity)))
        ct = self.color_theme if color_theme is None else _normalize_color_theme(color_theme)
        if self.glass_mode != m or self.glass_opacity != op or self.color_theme != ct:
            self.glass_mode = m
            self.glass_opacity = op
            self.color_theme = ct
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        r = min(self.corner_radius, rect.height() / 2.0, rect.width() / 2.0)

        path = QPainterPath()
        if r > 0.5:
            path.addRoundedRect(rect, r, r)
        else:
            path.addRect(rect)

        painter.save()
        painter.setClipPath(path)

        k = _glass_surface_factor(self.glass_mode, self.glass_opacity)
        is_airy = self.glass_mode in ("liquid", "clear")
        th = _get_theme(self.color_theme)
        c_surf = th["surface"]
        c_deep = th["deep"]

        if self.variant == "video":
            painter.fillRect(rect, QColor(2, 5, 3, 255 if self.hud_mode else 245))
        elif self.hud_mode:
            fill_grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            fill_grad.setColorAt(0.0, QColor(255, 255, 255, 26))
            fill_grad.setColorAt(0.28, _rgba(c_surf, 48))
            fill_grad.setColorAt(1.0, _rgba(c_deep, 68))
            painter.fillRect(rect, fill_grad)
        elif self.variant == "capsule":
            fill_grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            top_white_a = 40 if self.glass_mode == "frosted" else (34 if self.glass_mode == "liquid" else 22)
            fill_grad.setColorAt(0.0, QColor(245, 250, 255, top_white_a))
            fill_grad.setColorAt(0.28, _rgba(c_surf, max(12, round(102 * k))))
            fill_grad.setColorAt(1.0, _rgba(c_deep, max(18, round(130 * k))))
            painter.fillRect(rect, fill_grad)
        else:
            fill_grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            top_white_a = 36 if self.glass_mode == "frosted" else (30 if self.glass_mode == "liquid" else 18)
            fill_grad.setColorAt(0.0, QColor(245, 250, 255, top_white_a))
            fill_grad.setColorAt(0.26, _rgba(c_surf, max(10, round(94 * k))))
            fill_grad.setColorAt(1.0, _rgba(c_deep, max(16, round(124 * k))))
            painter.fillRect(rect, fill_grad)

        if self.variant != "video":
            sheen_h = rect.height() * 0.45
            sheen = QLinearGradient(0.0, rect.top(), 0.0, rect.top() + sheen_h)
            top_a = 30 if self.hud_mode else (40 if is_airy else 24)
            sheen.setColorAt(0.0, QColor(255, 255, 255, top_a))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), sheen_h), sheen)

            bot_shadow = QLinearGradient(0.0, rect.bottom() - 7.0, 0.0, rect.bottom())
            bot_shadow.setColorAt(0.0, QColor(0, 0, 0, 0))
            bot_shadow.setColorAt(1.0, QColor(0, 0, 0, 18 if (self.hud_mode or is_airy) else 42))
            painter.fillRect(QRectF(rect.left(), rect.bottom() - 7.0, rect.width(), 7.0), bot_shadow)

        painter.restore()

        if r > 0.5:
            rim_tl = 142 if (self.hud_mode or is_airy) else 98
            rim_br = 84 if (self.hud_mode or is_airy) else 56
            rim_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, rim_tl))
            rim_grad.setColorAt(0.32, QColor(255, 255, 255, 42 if is_airy else 30))
            rim_grad.setColorAt(0.74, QColor(255, 255, 255, 26 if is_airy else 18))
            rim_grad.setColorAt(1.0, QColor(255, 255, 255, rim_br))
            painter.setPen(QPen(QBrush(rim_grad), 1.15))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        painter.end()


class LiquidGlassButton(QPushButton):
    """Liquid Glass button with vector icons, text labels, and scroll wheel support."""

    wheelDelta = pyqtSignal(int)
    rightClicked = pyqtSignal()
    singleClicked = pyqtSignal()
    doubleClicked = pyqtSignal()

    def __init__(
        self,
        icon_name: str,
        variant: str = "deck",  # "deck" | "play" | "add" | "subtle" | "win" | "flat_icon" | "overlay"
        icon_radius: float = 11.0,
        color_idle: str = "#D4DDD8",
        color_hover: str = "#FFFFFF",
        color_pressed: str = "#93A39A",
        color_active: Optional[str] = None,
        label_text: str = "",
        split_double_click: bool = False,
        parent=None,
    ):
        super().__init__("", parent)
        self.icon_name = icon_name
        self.label_text = label_text
        self.label_font_size = 11
        self.variant = variant
        self.icon_radius = icon_radius
        self.corner_radius = 11.0
        self.hud_mode = False
        self.glass_mode = DEFAULT_GLASS_MODE
        self.glass_opacity = DEFAULT_GLASS_OPACITY
        self.color_theme = DEFAULT_COLOR_THEME
        self.color_idle = QColor(color_idle)
        self.color_hover = QColor(color_hover)
        self.color_pressed = QColor(color_pressed)
        self.color_active = QColor(color_active) if color_active else QColor(color_hover)
        self._hovered = False
        self._hover_pos = QPointF(-1.0, -1.0)
        self._split_double_click = bool(split_double_click)
        self._suppress_next_release = False
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(230)
        self._single_click_timer.timeout.connect(self.singleClicked.emit)

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFlat(True)

    def set_icon_name(self, icon_name: str):
        if self.icon_name != icon_name:
            self.icon_name = icon_name
            self.update()

    def set_icon_radius(self, radius: float):
        if abs(self.icon_radius - radius) > 0.1:
            self.icon_radius = radius
            self.update()

    def set_corner_radius(self, radius: float):
        if abs(self.corner_radius - radius) > 0.1:
            self.corner_radius = radius
            self.update()

    def set_label_font_size(self, px: int):
        if self.label_font_size != px:
            self.label_font_size = px
            self.update()

    def set_hud_mode(self, enabled: bool):
        if self.hud_mode != enabled:
            self.hud_mode = enabled
            self.update()

    def set_glass_style(self, mode: str, opacity: int, color_theme: Optional[str] = None):
        m = _normalize_glass_mode(mode)
        op = max(10, min(100, int(opacity)))
        ct = self.color_theme if color_theme is None else _normalize_color_theme(color_theme)
        if self.glass_mode != m or self.glass_opacity != op or self.color_theme != ct:
            self.glass_mode = m
            self.glass_opacity = op
            self.color_theme = ct
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.rightClicked.emit()
            event.accept()
            return
        if self._split_double_click and event.button() == Qt.MouseButton.LeftButton:
            self._suppress_next_release = False
            self.setDown(True)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._split_double_click and event.button() == Qt.MouseButton.LeftButton:
            was_down = self.isDown()
            self.setDown(False)
            self.update()
            if self._suppress_next_release:
                self._suppress_next_release = False
                event.accept()
                return
            if was_down and self.rect().contains(event.position().toPoint()):
                self._single_click_timer.start()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._split_double_click and event.button() == Qt.MouseButton.LeftButton:
            self._single_click_timer.stop()
            self._suppress_next_release = True
            self.setDown(True)
            self.update()
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        dy = event.angleDelta().y()
        if dy != 0 and (self.icon_name in ("glass", "theme") or self.objectName() == "speedDropBtn"):
            self.wheelDelta.emit(1 if dy > 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._hover_pos = event.position()
        self.update()
        super().enterEvent(event)

    def mouseMoveEvent(self, event):
        if self._hovered:
            self._hover_pos = event.position()
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _palette_for_state(self) -> Tuple[QColor, QColor, int, int]:
        active = bool(self.property("active"))
        down = self.isDown()
        hov = self._hovered

        th = _get_theme(self.color_theme)
        acc = th["accent"]
        acc_hi = th["accent_hi"]
        surf = th["surface"]
        deep = th["deep"]

        p_hi = _mix_rgb(acc, acc_hi, 0.28)
        p_hov = _mix_rgb(acc, acc_hi, 0.16)
        p_idle = _mix_rgb(surf, acc, 0.72)
        p_mid = _mix_rgb(deep, acc, 0.52)
        p_down_t = _mix_rgb(deep, acc, 0.36)
        p_down_b = _mix_rgb(deep, (0, 0, 0), 0.20)
        s_hov = _mix_rgb(surf, acc, 0.42)
        s_mid = _mix_rgb(deep, surf, 0.65)
        s_low = _mix_rgb(deep, surf, 0.38)

        if self.hud_mode and self.variant in ("play", "deck", "subtle"):
            if self.variant == "play":
                if down:
                    return _rgba(p_down_t, 126), _rgba(p_down_b, 142), 88, 52
                if active or hov:
                    return _rgba(p_hi, 102), _rgba(p_mid, 118), 148, 86
                return _rgba(p_idle, 86), _rgba(s_mid, 104), 124, 72
            elif self.variant == "subtle":
                if down:
                    return _rgba(s_low, 108), _rgba(deep, 122), 76, 44
                if active:
                    return _rgba(p_idle, 112), _rgba(p_mid, 128), 162, 96
                if hov:
                    return _rgba(s_hov, 96), _rgba(s_mid, 112), 138, 82
                return _rgba(s_low, 56), _rgba(deep, 70), 96, 56
            else:
                if down:
                    return _rgba(s_low, 112), _rgba(deep, 126), 74, 44
                if hov:
                    return _rgba(s_hov, 92), _rgba(s_mid, 108), 136, 78
                return _rgba(surf, 68), _rgba(deep, 82), 108, 62

        if self.variant == "play":
            if down:
                return _rgba(p_down_t, 190), _rgba(p_down_b, 208), 80, 48
            if active:
                if hov:
                    return _rgba(p_hi, 168), _rgba(p_mid, 188), 154, 88
                return _rgba(acc, 158), _rgba(p_mid, 180), 136, 76
            if hov:
                return _rgba(p_hov, 162), _rgba(p_mid, 184), 146, 82
            return _rgba(p_idle, 146), _rgba(s_mid, 170), 116, 66

        if self.variant in ("deck", "add"):
            if down:
                return _rgba(s_low, 176), _rgba(deep, 194), 68, 40
            if hov:
                return _rgba(s_hov, 146), _rgba(s_mid, 168), 132, 74
            return _rgba(surf, 124), _rgba(deep, 148), 102, 58

        if self.variant == "win":
            if down:
                return _rgba(s_low, 164), _rgba(deep, 180), 62, 36
            if active:
                return _rgba(p_idle, 156), _rgba(s_mid, 174), 140, 82
            if hov:
                return _rgba(s_hov, 142), _rgba(s_mid, 164), 124, 68
            return _rgba(s_mid, 88), _rgba(deep, 108), 82, 46

        if self.variant == "overlay":
            if down:
                return _rgba(s_low, 155), _rgba(deep, 172), 92, 54
            if hov:
                return _rgba(s_hov, 138), _rgba(s_mid, 156), 156, 90
            return _rgba(s_mid, 94), _rgba(deep, 114), 118, 68

        if down:
            return _rgba(s_low, 168), _rgba(deep, 184), 60, 34
        if active:
            return _rgba(p_idle, 164), _rgba(p_mid, 184), 152, 90
        if hov:
            return _rgba(s_hov, 134), _rgba(s_mid, 156), 116, 64
        return _rgba(s_low, 96), _rgba(deep, 118), 82, 46

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self.variant != "flat_icon":
            rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
            r = min(self.corner_radius, rect.height() / 2.0, rect.width() / 2.0)

            path = QPainterPath()
            path.addRoundedRect(rect, r, r)

            top_fill, bot_fill, rim_tl_a, rim_br_a = self._palette_for_state()

            is_airy = self.glass_mode in ("liquid", "clear")
            if (not self.hud_mode) and self.variant != "overlay":
                scale_a = _glass_surface_factor(self.glass_mode, self.glass_opacity)
                if self.variant == "play":
                    scale_a = min(1.0, scale_a + 0.10)
                top_fill = QColor(top_fill.red(), top_fill.green(), top_fill.blue(), max(14, round(top_fill.alpha() * scale_a)))
                bot_fill = QColor(bot_fill.red(), bot_fill.green(), bot_fill.blue(), max(18, round(bot_fill.alpha() * scale_a)))
                if is_airy:
                    rim_tl_a = min(200, round(rim_tl_a * 1.32))
                    rim_br_a = min(138, round(rim_br_a * 1.28))

            painter.save()
            painter.setClipPath(path)

            fill_grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            fill_grad.setColorAt(0.0, top_fill)
            fill_grad.setColorAt(1.0, bot_fill)
            painter.fillRect(rect, fill_grad)

            sheen_h = rect.height() * 0.48
            sheen = QLinearGradient(0.0, rect.top(), 0.0, rect.top() + sheen_h)
            base_sheen = 48 if is_airy else 30
            sheen_alpha = 16 if self.isDown() else (58 if self._hovered else base_sheen)
            sheen.setColorAt(0.0, QColor(255, 255, 255, sheen_alpha))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), sheen_h), sheen)

            bot_h = max(4.0, rect.height() * 0.20)
            bot_sh = QLinearGradient(0.0, rect.bottom() - bot_h, 0.0, rect.bottom())
            bot_sh.setColorAt(0.0, QColor(0, 0, 0, 0))
            bot_sh.setColorAt(1.0, QColor(0, 0, 0, 24 if self.hud_mode else 44))
            painter.fillRect(QRectF(rect.left(), rect.bottom() - bot_h, rect.width(), bot_h), bot_sh)

            if self._hovered and self._hover_pos.x() >= 0.0:
                glint_r = max(rect.width(), rect.height()) * 0.65
                glint = QRadialGradient(self._hover_pos, glint_r)
                glint.setColorAt(0.0, QColor(255, 255, 255, 42 if not self.isDown() else 18))
                glint.setColorAt(0.55, QColor(255, 255, 255, 10))
                glint.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.fillRect(rect, glint)

            painter.restore()

            rim_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, rim_tl_a))
            rim_grad.setColorAt(0.38, QColor(255, 255, 255, int(rim_tl_a * 0.26)))
            rim_grad.setColorAt(0.75, QColor(255, 255, 255, int(rim_br_a * 0.34)))
            rim_grad.setColorAt(1.0, QColor(255, 255, 255, rim_br_a))

            painter.setPen(QPen(QBrush(rim_grad), 1.05))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        if self.isDown():
            color = self.color_pressed
        elif self._hovered:
            color = self.color_hover
        elif bool(self.property("active")):
            color = self.color_active
        else:
            color = self.color_idle

        cx = self.width() / 2.0
        cy = self.height() / 2.0 + (0.7 if self.isDown() and self.variant != "flat_icon" else 0.0)
        if self.label_text:
            font = QFont("Cascadia Mono", self.label_font_size)
            font.setPixelSize(self.label_font_size)
            font.setWeight(QFont.Weight.Bold if bool(self.property("active")) else QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(color)
            y_off = 0.7 if self.isDown() else 0.0
            painter.drawText(QRectF(0.0, y_off, float(self.width()), float(self.height())), Qt.AlignmentFlag.AlignCenter, self.label_text)
        else:
            self._draw_icon(painter, cx, cy, self.icon_radius, color)
        painter.end()

    def _draw_icon(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor):
        if self.icon_name == "play":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            poly = QPolygonF([
                QPointF(cx - 0.62 * r, cy - 0.92 * r),
                QPointF(cx + 0.98 * r, cy),
                QPointF(cx - 0.62 * r, cy + 0.92 * r),
            ])
            painter.drawPolygon(poly)

        elif self.icon_name == "pause":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            bar_w = 0.46 * r
            bar_h = 1.72 * r
            gap = 0.24 * r
            rad = max(1.0, 0.13 * r)
            painter.drawRoundedRect(QRectF(cx - gap - bar_w, cy - bar_h / 2.0, bar_w, bar_h), rad, rad)
            painter.drawRoundedRect(QRectF(cx + gap, cy - bar_h / 2.0, bar_w, bar_h), rad, rad)

        elif self.icon_name == "prev":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            bar_w = 0.28 * r
            bar_h = 1.62 * r
            rad = max(0.8, 0.10 * r)
            painter.drawRoundedRect(QRectF(cx - 0.90 * r, cy - bar_h / 2.0, bar_w, bar_h), rad, rad)
            poly = QPolygonF([
                QPointF(cx + 0.88 * r, cy - 0.82 * r),
                QPointF(cx - 0.46 * r, cy),
                QPointF(cx + 0.88 * r, cy + 0.82 * r),
            ])
            painter.drawPolygon(poly)

        elif self.icon_name == "next":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            poly = QPolygonF([
                QPointF(cx - 0.88 * r, cy - 0.82 * r),
                QPointF(cx + 0.46 * r, cy),
                QPointF(cx - 0.88 * r, cy + 0.82 * r),
            ])
            painter.drawPolygon(poly)
            bar_w = 0.28 * r
            bar_h = 1.62 * r
            rad = max(0.8, 0.10 * r)
            painter.drawRoundedRect(QRectF(cx + 0.62 * r, cy - bar_h / 2.0, bar_w, bar_h), rad, rad)

        elif self.icon_name in ("seek_back", "seek_fwd"):
            is_fwd = self.icon_name == "seek_fwd"
            pen_w = max(1.3, 0.17 * r)
            arc_pen = QPen(color, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(arc_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            arc_r = 0.86 * r
            arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)
            if is_fwd:
                # Clockwise sweep leaving opening at top-right for arrowhead
                painter.drawArc(arc_rect, 62 * 16, -295 * 16)
                tip = QPointF(cx + arc_r * 0.48, cy - arc_r * 0.88)
                a1 = QPointF(tip.x() - 0.36 * r, tip.y() - 0.10 * r)
                a2 = QPointF(tip.x() - 0.08 * r, tip.y() + 0.34 * r)
            else:
                # Counter-clockwise sweep leaving opening at top-left for arrowhead
                painter.drawArc(arc_rect, 118 * 16, 295 * 16)
                tip = QPointF(cx - arc_r * 0.48, cy - arc_r * 0.88)
                a1 = QPointF(tip.x() + 0.36 * r, tip.y() - 0.10 * r)
                a2 = QPointF(tip.x() + 0.08 * r, tip.y() + 0.34 * r)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawPolygon(QPolygonF([tip, a1, a2]))
            # Crisp centered "5"
            f = QFont("Cascadia Mono")
            f.setPixelSize(max(7, round(0.92 * r)))
            f.setWeight(QFont.Weight.Bold)
            painter.setFont(f)
            painter.setPen(color)
            painter.drawText(QRectF(cx - arc_r, cy - arc_r + 0.06 * r, arc_r * 2.0, arc_r * 2.0), Qt.AlignmentFlag.AlignCenter, "5")

        elif self.icon_name == "theme":
            # Минималистичный цветовой индикатор: тонкое кольцо + сияющая точка активной темы
            swatch_col = QColor(_get_theme(self.color_theme)["swatch"])
            pen = QPen(color, max(1.25, 0.20 * r), Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ring_r = 0.88 * r
            painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)
            dot_r = 0.48 * r
            dot_grad = QRadialGradient(QPointF(cx - 0.16 * r, cy - 0.16 * r), dot_r * 1.45)
            dot_grad.setColorAt(0.0, swatch_col.lighter(135))
            dot_grad.setColorAt(0.65, swatch_col)
            dot_grad.setColorAt(1.0, swatch_col.darker(125))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(dot_grad))
            painter.drawEllipse(QPointF(cx, cy), dot_r, dot_r)

        elif self.icon_name == "glass":
            pen = QPen(color, max(1.3, 0.21 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            drop = QPainterPath()
            drop.moveTo(cx, cy - 0.92 * r)
            drop.cubicTo(cx + 0.88 * r, cy + 0.02 * r, cx + 0.82 * r, cy + 0.92 * r, cx, cy + 0.92 * r)
            drop.cubicTo(cx - 0.82 * r, cy + 0.92 * r, cx - 0.88 * r, cy + 0.02 * r, cx, cy - 0.92 * r)
            painter.drawPath(drop)
            painter.drawArc(QRectF(cx - 0.42 * r, cy - 0.08 * r, 0.84 * r, 0.72 * r), 200 * 16, 70 * 16)

        elif self.icon_name == "minus":
            pen = QPen(color, max(1.4, 0.26 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 0.72 * r, cy), QPointF(cx + 0.72 * r, cy))

        elif self.icon_name == "plus":
            pen = QPen(color, max(1.4, 0.26 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 0.72 * r, cy), QPointF(cx + 0.72 * r, cy))
            painter.drawLine(QPointF(cx, cy - 0.72 * r), QPointF(cx, cy + 0.72 * r))

        elif self.icon_name == "corner_swap":
            # Перемещение мини-превью в другой безопасный угол экрана
            pen = QPen(color, max(1.25, 0.20 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            w = 1.88 * r
            h = 1.42 * r
            outer = QRectF(cx - w / 2.0, cy - h / 2.0, w, h)
            painter.drawRoundedRect(outer, 0.22 * r, 0.22 * r)
            # Точка в одном углу и стрелка в противоположный
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawEllipse(QPointF(outer.left() + 0.42 * r, outer.top() + 0.38 * r), 0.20 * r, 0.20 * r)
            painter.drawRoundedRect(
                QRectF(outer.right() - 0.74 * r, outer.bottom() - 0.56 * r, 0.54 * r, 0.38 * r),
                0.10 * r,
                0.10 * r,
            )

        elif self.icon_name == "pip_enter":
            # Иконка Picture-in-Picture (мини-окно в углу + индикатор авто-режима)
            pen = QPen(color, max(1.3, 0.21 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            w = 1.92 * r
            h = 1.44 * r
            outer = QRectF(cx - w / 2.0, cy - h / 2.0, w, h)
            painter.drawRoundedRect(outer, 0.22 * r, 0.22 * r)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            iw = 0.86 * r
            ih = 0.62 * r
            inner = QRectF(outer.right() - iw - 0.20 * r, outer.bottom() - ih - 0.20 * r, iw, ih)
            painter.drawRoundedRect(inner, 0.14 * r, 0.14 * r)
            if bool(self.property("auto_pip")):
                dot_col = QColor(_get_theme(self.color_theme)["swatch"])
                painter.setBrush(QBrush(dot_col))
                painter.drawEllipse(QPointF(outer.left() + 0.36 * r, outer.top() + 0.36 * r), 0.21 * r, 0.21 * r)

        elif self.icon_name == "pip_exit":
            # Иконка выхода из мини-окна обратно в обычный плеер (стрелка разворачивания)
            pen = QPen(color, max(1.35, 0.21 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            w = 1.92 * r
            h = 1.44 * r
            outer = QRectF(cx - w / 2.0, cy - h / 2.0, w, h)
            painter.drawRoundedRect(outer, 0.22 * r, 0.22 * r)
            # Диагональная стрелка из правого нижнего угла вверх-влево
            x0, y0 = cx + 0.44 * r, cy + 0.30 * r
            x1, y1 = cx - 0.42 * r, cy - 0.30 * r
            painter.drawLine(QPointF(x0, y0), QPointF(x1, y1))
            painter.drawLine(QPointF(x1, y1), QPointF(x1 + 0.44 * r, y1))
            painter.drawLine(QPointF(x1, y1), QPointF(x1, y1 + 0.40 * r))

        elif self.icon_name == "speed":
            pen = QPen(color, max(1.35, 0.20 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            arc_r = 0.92 * r
            arc_rect = QRectF(cx - arc_r, cy - arc_r + 0.14 * r, 2.0 * arc_r, 2.0 * arc_r)
            painter.drawArc(arc_rect, -20 * 16, 220 * 16)
            painter.drawLine(QPointF(cx, cy + 0.22 * r), QPointF(cx + 0.56 * r, cy - 0.36 * r))
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(cx, cy + 0.22 * r), 0.18 * r, 0.18 * r)

        elif self.icon_name in ("vol_high", "vol_low", "vol_mute"):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            speaker = QPolygonF([
                QPointF(cx - 0.88 * r, cy - 0.34 * r),
                QPointF(cx - 0.44 * r, cy - 0.34 * r),
                QPointF(cx + 0.04 * r, cy - 0.78 * r),
                QPointF(cx + 0.04 * r, cy + 0.78 * r),
                QPointF(cx - 0.44 * r, cy + 0.34 * r),
                QPointF(cx - 0.88 * r, cy + 0.34 * r),
            ])
            painter.drawPolygon(speaker)

            pen = QPen(color, max(1.3, 0.19 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.icon_name == "vol_mute":
                painter.drawLine(QPointF(cx + 0.32 * r, cy - 0.34 * r), QPointF(cx + 0.90 * r, cy + 0.34 * r))
                painter.drawLine(QPointF(cx + 0.90 * r, cy - 0.34 * r), QPointF(cx + 0.32 * r, cy + 0.34 * r))
            else:
                r1 = 0.42 * r
                painter.drawArc(QRectF(cx - 0.08 * r, cy - r1, 2.0 * r1, 2.0 * r1), -48 * 16, 96 * 16)
                if self.icon_name == "vol_high":
                    r2 = 0.74 * r
                    painter.drawArc(QRectF(cx - 0.34 * r, cy - r2, 2.0 * r2, 2.0 * r2), -48 * 16, 96 * 16)

        elif self.icon_name == "add":
            pen = QPen(color, max(1.5, 0.26 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 0.80 * r, cy), QPointF(cx + 0.80 * r, cy))
            painter.drawLine(QPointF(cx, cy - 0.80 * r), QPointF(cx, cy + 0.80 * r))

        elif self.icon_name == "remove":
            pen = QPen(color, max(1.25, 0.19 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(cx - 0.30 * r, cy - 0.88 * r), QPointF(cx + 0.30 * r, cy - 0.88 * r))
            painter.drawLine(QPointF(cx - 0.86 * r, cy - 0.58 * r), QPointF(cx + 0.86 * r, cy - 0.58 * r))
            body = QPolygonF([
                QPointF(cx - 0.62 * r, cy - 0.58 * r),
                QPointF(cx - 0.48 * r, cy + 0.88 * r),
                QPointF(cx + 0.48 * r, cy + 0.88 * r),
                QPointF(cx + 0.62 * r, cy - 0.58 * r),
            ])
            painter.drawPolyline(body)
            painter.drawLine(QPointF(cx - 0.20 * r, cy - 0.22 * r), QPointF(cx - 0.16 * r, cy + 0.52 * r))
            painter.drawLine(QPointF(cx + 0.20 * r, cy - 0.22 * r), QPointF(cx + 0.16 * r, cy + 0.52 * r))

        elif self.icon_name == "clear":
            pen = QPen(color, max(1.25, 0.20 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 0.92 * r, cy - 0.64 * r), QPointF(cx + 0.86 * r, cy - 0.64 * r))
            painter.drawLine(QPointF(cx - 0.92 * r, cy - 0.04 * r), QPointF(cx + 0.34 * r, cy - 0.04 * r))
            painter.drawLine(QPointF(cx - 0.92 * r, cy + 0.56 * r), QPointF(cx - 0.06 * r, cy + 0.56 * r))
            xc = cx + 0.58 * r
            yc = cy + 0.44 * r
            xr = 0.36 * r
            painter.drawLine(QPointF(xc - xr, yc - xr), QPointF(xc + xr, yc + xr))
            painter.drawLine(QPointF(xc + xr, yc - xr), QPointF(xc - xr, yc + xr))

        elif self.icon_name == "playlist":
            pen = QPen(color, max(1.3, 0.20 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 0.82 * r, cy - 0.56 * r), QPointF(cx + 0.82 * r, cy - 0.56 * r))
            painter.drawLine(QPointF(cx - 0.82 * r, cy), QPointF(cx + 0.82 * r, cy))
            painter.drawLine(QPointF(cx - 0.82 * r, cy + 0.56 * r), QPointF(cx + 0.44 * r, cy + 0.56 * r))

        elif self.icon_name == "fullscreen":
            pen = QPen(color, max(1.4, 0.22 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            d = 0.78 * r
            arm = 0.42 * r
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                px, py = cx + sx * d, cy + sy * d
                painter.drawLine(QPointF(px, py), QPointF(px - sx * arm, py))
                painter.drawLine(QPointF(px, py), QPointF(px, py - sy * arm))

        elif self.icon_name == "fullscreen_exit":
            pen = QPen(color, max(1.4, 0.22 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            d = 0.32 * r
            arm = 0.44 * r
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                px, py = cx + sx * d, cy + sy * d
                painter.drawLine(QPointF(px, py), QPointF(px + sx * arm, py))
                painter.drawLine(QPointF(px, py), QPointF(px, py + sy * arm))

        elif self.icon_name == "win_min":
            pen = QPen(color, max(1.4, 0.24 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 0.82 * r, cy + 0.12 * r), QPointF(cx + 0.82 * r, cy + 0.12 * r))

        elif self.icon_name == "win_max":
            pen = QPen(color, max(1.35, 0.22 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            side = 1.48 * r
            painter.drawRoundedRect(QRectF(cx - side / 2.0, cy - side / 2.0, side, side), 1.4, 1.4)

        elif self.icon_name == "win_restore":
            pen = QPen(color, max(1.3, 0.21 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            side = 1.18 * r
            off = 0.26 * r
            front = QRectF(cx - side / 2.0 - off, cy - side / 2.0 + off, side, side)
            painter.drawRoundedRect(front, 1.2, 1.2)
            bx0 = cx - side / 2.0 + off
            by0 = cy - side / 2.0 - off
            bx1 = bx0 + side
            by1 = by0 + side
            painter.drawLine(QPointF(bx0, by0 + 0.26 * side), QPointF(bx0, by0))
            painter.drawLine(QPointF(bx0, by0), QPointF(bx1, by0))
            painter.drawLine(QPointF(bx1, by0), QPointF(bx1, by1))
            painter.drawLine(QPointF(bx1, by1), QPointF(bx1 - 0.26 * side, by1))

        elif self.icon_name == "win_close":
            pen = QPen(color, max(1.45, 0.24 * r), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            d = 0.72 * r
            painter.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
            painter.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))


class LiquidGlassSlider(QSlider):
    """Vector slider with crisp circular glass thumb and zero clipping."""

    def __init__(self, orientation, wheel_step: int = 0, parent=None):
        super().__init__(orientation, parent)
        self.wheel_step = wheel_step
        self.groove_height = 7.0
        self.handle_diameter = 16.0
        self.hud_mode = False
        self.color_theme = DEFAULT_COLOR_THEME
        self._hovered = False
        self._dragging = False

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.apply_scale(1.0)

    def apply_scale(self, s: float):
        self.groove_height = max(4.0, 7.0 * s)
        self.handle_diameter = max(11.5, 16.0 * s)
        self.setFixedHeight(max(18, int(round(self.handle_diameter + 7.0))))
        self.update()

    def set_hud_mode(self, enabled: bool):
        if self.hud_mode != enabled:
            self.hud_mode = enabled
            self.update()

    def set_color_theme(self, theme_id: str):
        ct = _normalize_color_theme(theme_id)
        if self.color_theme != ct:
            self.color_theme = ct
            self.update()

    def _track_bounds(self) -> Tuple[float, float]:
        pad = self.handle_diameter / 2.0 + 3.0
        left = pad
        right = max(left + 1.0, float(self.width()) - pad)
        return left, right

    def _pos_to_val(self, x: float) -> int:
        left, right = self._track_bounds()
        ratio = max(0.0, min(1.0, (x - left) / (right - left)))
        span = self.maximum() - self.minimum()
        if span <= 0:
            return self.minimum()
        return self.minimum() + int(round(ratio * span))

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            self._dragging = True
            val = self._pos_to_val(event.position().x())
            self.setValue(val)
            self.sliderPressed.emit()
            self.sliderMoved.emit(val)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton) and self.maximum() > self.minimum():
            val = self._pos_to_val(event.position().x())
            self.setValue(val)
            self.sliderMoved.emit(val)
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.sliderReleased.emit()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        if self.wheel_step != 0:
            delta = event.angleDelta().y()
            if delta != 0:
                step = self.wheel_step if delta > 0 else -self.wheel_step
                new_val = max(self.minimum(), min(self.maximum(), self.value() + step))
                self.setValue(new_val)
                self.sliderMoved.emit(new_val)
                event.accept()
                return
        super().wheelEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        left, right = self._track_bounds()
        cy = self.height() / 2.0
        gh = self.groove_height
        gr = gh / 2.0

        span = self.maximum() - self.minimum()
        ratio = 0.0 if span <= 0 else max(0.0, min(1.0, (self.value() - self.minimum()) / float(span)))
        knob_x = left + ratio * (right - left)

        th = _get_theme(self.color_theme)
        groove_rect = QRectF(left - gr, cy - gr, (right - left) + gh, gh)
        groove_bg = _rgba(th["deep"], 92 if self.hud_mode else 116)
        groove_rim = QColor(255, 255, 255, 68 if self.hud_mode else 62)
        painter.setBrush(QBrush(groove_bg))
        painter.setPen(QPen(groove_rim, 1.0))
        painter.drawRoundedRect(groove_rect, gr, gr)

        fill_w = max(0.0, knob_x - groove_rect.left())
        if fill_w > 1.0:
            fill_rect = QRectF(groove_rect.left() + 0.5, groove_rect.top() + 0.5, fill_w, gh - 1.0)
            fill_grad = QLinearGradient(fill_rect.left(), 0.0, fill_rect.right(), 0.0)
            alpha_f = 198 if self.hud_mode else 240
            fill_grad.setColorAt(0.0, _rgba(th["accent"], alpha_f))
            fill_grad.setColorAt(1.0, _rgba(th["accent_hi"], alpha_f))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(fill_grad))
            painter.drawRoundedRect(fill_rect, max(1.0, gr - 0.5), max(1.0, gr - 0.5))

        d = self.handle_diameter + (1.2 if (self._hovered or self._dragging) else 0.0)
        hr = d / 2.0

        shadow_grad = QRadialGradient(QPointF(knob_x, cy + 1.2), hr + 2.2)
        shadow_grad.setColorAt(0.55, QColor(0, 0, 0, 95))
        shadow_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(shadow_grad))
        painter.drawEllipse(QPointF(knob_x, cy + 1.2), hr + 2.2, hr + 2.2)

        knob_grad = QRadialGradient(QPointF(knob_x - hr * 0.28, cy - hr * 0.28), d * 0.78)
        if self._hovered or self._dragging:
            knob_grad.setColorAt(0.0, QColor("#FFFFFF"))
            knob_grad.setColorAt(0.58, QColor("#E2EAE5"))
            knob_grad.setColorAt(1.0, QColor("#98ABA0"))
        else:
            knob_grad.setColorAt(0.0, QColor("#FFFFFF"))
            knob_grad.setColorAt(0.55, QColor("#CDD7D1"))
            knob_grad.setColorAt(1.0, QColor("#7E9186"))

        painter.setBrush(QBrush(knob_grad))
        painter.setPen(QPen(QColor(255, 255, 255, 225), 1.0))
        painter.drawEllipse(QPointF(knob_x, cy), hr, hr)

        painter.end()


class DeckVideoContainer(LiquidGlassPanel):
    """Stable video surface supporting windowed, Fullscreen, and Mini PiP modes."""

    clicked = pyqtSignal()
    doubleClicked = pyqtSignal()
    pipRequested = pyqtSignal()
    wheelVolume = pyqtSignal(int)
    holdSpeedStarted = pyqtSignal()
    holdSpeedEnded = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(variant="video", parent=parent)
        self.is_fullscreen_mode = False
        self.is_pip_mode = False
        self.is_auto_pip_mode = False
        self._scale = 1.0
        self._press_pos: Optional[QPointF] = None
        self._dragged = False
        self._hold_active = False

        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(2, 2, 2, 2)
        self._layout.setSpacing(0)

        self.scene = QGraphicsScene(self)
        self.video_item: Optional[QGraphicsVideoItem] = None

        self.view = QGraphicsView(self.scene, self)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.view.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.view.setStyleSheet("QGraphicsView { background: #020503; border: none; }")
        self.view.setMouseTracking(True)
        self.view.viewport().setMouseTracking(True)
        self.view.viewport().installEventFilter(self)
        self._layout.addWidget(self.view)

        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(180)
        self._click_timer.timeout.connect(self.clicked.emit)

        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(240)
        self._hold_timer.timeout.connect(self._on_hold_timeout)

        # Плавающие кнопки поверх видео в обычном оконном режиме (правый нижний угол)
        self.btn_pip = LiquidGlassButton(
            "pip_enter",
            variant="overlay",
            icon_radius=7.5,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#93A39A",
            parent=self,
        )
        self.btn_pip.setToolTip("Mini PiP window always on top (I)")
        self.btn_pip.clicked.connect(self.pipRequested.emit)
        self.btn_pip.hide()

        self.btn_fs = LiquidGlassButton(
            "fullscreen",
            variant="overlay",
            icon_radius=7.5,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#93A39A",
            parent=self,
        )
        self.btn_fs.setToolTip("Fullscreen (F / double-click)")
        self.btn_fs.clicked.connect(self.doubleClicked.emit)
        self.btn_fs.hide()

    def ensure_video_item(self) -> QGraphicsVideoItem:
        if self.video_item is None:
            self.video_item = QGraphicsVideoItem()
            self.video_item.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.scene.addItem(self.video_item)
            self._sync_video_size()
        return self.video_item

    def apply_scale(self, s: float):
        self._scale = s
        if self.is_fullscreen_mode or self.is_pip_mode:
            self.set_corner_radius(0.0)
            self.set_hud_mode(True)
            self._layout.setContentsMargins(0, 0, 0, 0)
        else:
            self.set_corner_radius(max(8.0, 12.0 * s))
            self.set_hud_mode(False)
            self._layout.setContentsMargins(2, 2, 2, 2)

        btn_s = max(28, round(36 * s))
        for btn in (self.btn_pip, self.btn_fs):
            btn.setFixedSize(btn_s, btn_s)
            btn.set_corner_radius(max(6.0, 9.0 * s))
            btn.set_icon_radius(max(5.5, 7.8 * s))
        self._position_overlay()
        self._sync_video_size()

    def set_fullscreen_mode(self, enabled: bool):
        self.is_fullscreen_mode = enabled
        self.btn_fs.set_icon_name("fullscreen_exit" if enabled else "fullscreen")
        self.btn_fs.setToolTip("Exit fullscreen (Esc)" if enabled else "Fullscreen (F)")
        if enabled:
            self.btn_pip.hide()
        self.apply_scale(self._scale)

    def set_pip_mode(self, enabled: bool, auto: bool = False):
        self.is_pip_mode = enabled
        self.is_auto_pip_mode = enabled and auto
        self.cancel_pointer_interaction()
        self.setMinimumHeight(110 if enabled else 180)
        if enabled:
            self.btn_pip.hide()
            self.btn_fs.hide()
        self.apply_scale(self._scale)

    def cancel_pointer_interaction(self):
        self._hold_timer.stop()
        self._click_timer.stop()
        was_holding = self._hold_active
        self._hold_active = False
        self._press_pos = None
        self._dragged = False
        if was_holding:
            self.holdSpeedEnded.emit()

    def _on_hold_timeout(self):
        if (
            self._press_pos is not None
            and (not self._dragged)
            and bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        ):
            self._hold_active = True
            self.holdSpeedStarted.emit()

    def _sync_video_size(self):
        vp = self.view.viewport().size()
        w = max(1, vp.width())
        h = max(1, vp.height())
        self.scene.setSceneRect(0.0, 0.0, float(w), float(h))
        if self.video_item is not None:
            self.video_item.setPos(0.0, 0.0)
            self.video_item.setSize(QSizeF(float(w), float(h)))

    def _position_overlay(self):
        margin = max(10, round(14 * self._scale))
        gap = max(6, round(8 * self._scale))
        fs_x = max(margin, self.width() - self.btn_fs.width() - margin)
        if self.is_fullscreen_mode:
            fs_y = margin
        else:
            fs_y = max(margin, self.height() - self.btn_fs.height() - margin)
        self.btn_fs.move(fs_x, fs_y)
        self.btn_pip.move(max(margin, fs_x - self.btn_pip.width() - gap), fs_y)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_video_size()
        self._position_overlay()

    def enterEvent(self, event):
        if not self.is_fullscreen_mode and not self.is_pip_mode:
            self.btn_pip.show()
            self.btn_pip.raise_()
            self.btn_fs.show()
            self.btn_fs.raise_()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self.is_fullscreen_mode and not self.is_pip_mode:
            self.btn_pip.hide()
            self.btn_fs.hide()
        super().leaveEvent(event)

    def eventFilter(self, watched, event):
        if watched is self.view.viewport():
            etype = event.type()
            if etype == QEvent.Type.Resize:
                self._sync_video_size()
            elif etype == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._click_timer.stop()
                    self._press_pos = event.position()
                    self._dragged = False
                    self._hold_active = False
                    self._hold_timer.start()
                    return True
            elif etype == QEvent.Type.MouseMove:
                if (
                    self.is_pip_mode
                    and (not self._hold_active)
                    and self._press_pos is not None
                    and (event.buttons() & Qt.MouseButton.LeftButton)
                ):
                    delta = event.position() - self._press_pos
                    if abs(delta.x()) + abs(delta.y()) >= 6.0:
                        self._hold_timer.stop()
                        self._dragged = True
                        self._press_pos = None
                        self._click_timer.stop()
                        win = self.window()
                        wh = win.windowHandle() if win is not None else None
                        if wh is not None:
                            wh.startSystemMove()
                        return True
            elif etype == QEvent.Type.MouseButtonRelease:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._hold_timer.stop()
                    if self._hold_active:
                        self._hold_active = False
                        self._press_pos = None
                        self._dragged = False
                        self.holdSpeedEnded.emit()
                        return True
                    was_click = (self._press_pos is not None) and (not self._dragged)
                    self._press_pos = None
                    self._dragged = False
                    if was_click:
                        self._click_timer.start()
                    return True
            elif etype == QEvent.Type.MouseButtonDblClick:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._hold_timer.stop()
                    self._click_timer.stop()
                    if self._hold_active:
                        self._hold_active = False
                        self.holdSpeedEnded.emit()
                    self._press_pos = None
                    self._dragged = True
                    self.doubleClicked.emit()
                    return True
            elif etype == QEvent.Type.Wheel:
                delta = event.angleDelta().y()
                if delta != 0:
                    self.wheelVolume.emit(5 if delta > 0 else -5)
                    return True
        return super().eventFilter(watched, event)


class GlassOsdBadge(QLabel):
    """Floating Liquid Glass OSD status pill."""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._scale = 1.0
        self.color_theme = DEFAULT_COLOR_THEME
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(1300)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def set_color_theme(self, theme_id: str):
        ct = _normalize_color_theme(theme_id)
        if self.color_theme != ct:
            self.color_theme = ct
            self.update()

    def apply_scale(self, s: float):
        self._scale = s
        font_sz = max(10, round(12.5 * s))
        self.setFont(QFont("Cascadia Mono", font_sz, QFont.Weight.DemiBold))
        if self.isVisible():
            self._recenter()

    def show_message(self, text: str, duration_ms: int = 1300):
        self.setText(text)
        pad_h = max(14, round(22 * self._scale))
        pad_v = max(6, round(9 * self._scale))
        fm = self.fontMetrics()
        w = fm.horizontalAdvance(text) + 2 * pad_h
        h = fm.height() + 2 * pad_v
        self.setFixedSize(w, h)
        self._recenter()
        self.show()
        self.raise_()
        if duration_ms > 0:
            self._timer.start(duration_ms)
        else:
            self._timer.stop()

    def _recenter(self):
        p = self.parentWidget()
        if p is None:
            return
        x = max(8, (p.width() - self.width()) // 2)
        y = max(12, min(round(52 * self._scale), max(12, p.height() // 4)))
        self.move(x, y)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        r = rect.height() / 2.0
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)

        th = _get_theme(self.color_theme)
        fill = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
        fill.setColorAt(0.0, _rgba(th["surface"], 184))
        fill.setColorAt(1.0, _rgba(th["deep"], 204))
        painter.fillPath(path, fill)

        rim = QLinearGradient(rect.topLeft(), rect.bottomRight())
        rim.setColorAt(0.0, QColor(255, 255, 255, 118))
        rim.setColorAt(1.0, QColor(255, 255, 255, 52))
        painter.setPen(QPen(QBrush(rim), 1.05))
        painter.drawPath(path)

        painter.setPen(QColor("#F0F5F2"))
        painter.setFont(self.font())
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class TitleBarWidget(QWidget):
    """Liquid Glass title bar for 01GATE Player with unified hover-glow brand badge."""

    def __init__(self, window: "ApexMediaPlayer", app_icon: Optional[QIcon] = None):
        super().__init__(window)
        self._window = window
        self._app_icon = app_icon
        self._brand_press_pos: Optional[QPointF] = None
        self._brand_dragged = False
        self._brand_hovered = False
        self._color_theme = DEFAULT_COLOR_THEME
        self._wm_height = 14
        self._wm_idle_pm = QPixmap()
        self._wm_hover_pm = QPixmap()
        self.setObjectName("titleBar")
        self.setMouseTracking(True)

        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)

        # Clickable brand badge (01GATE logo + PLAYER) — no extra square icon; highlights as one unit
        self.brand_box = QFrame(self)
        self.brand_box.setObjectName("brandBox")
        self.brand_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self.brand_box.setToolTip("About 01GATE Player · Shortcuts · 01gate.com (F1)")
        self.brand_box.setMouseTracking(True)
        self.brand_box.setProperty("hovered", False)
        self.brand_box.installEventFilter(self)

        self.brand_layout = QHBoxLayout(self.brand_box)
        self.brand_layout.setContentsMargins(6, 2, 7, 2)
        self.brand_layout.setSpacing(6)

        self.wordmark_label = QLabel()
        self.wordmark_label.setObjectName("titleWordmark")
        self.wordmark_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.title_label = QLabel("PLAYER")
        self.title_label.setObjectName("titleText")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.brand_layout.addWidget(self.wordmark_label)
        self.brand_layout.addWidget(self.title_label)

        self.btn_theme = LiquidGlassButton(
            "theme",
            variant="win",
            icon_radius=6.0,
            color_idle="#C6D0CA",
            color_hover="#FFFFFF",
            color_pressed="#8A9890",
        )
        self.btn_theme.setToolTip("Color theme: Click / Wheel (T) · Right-click for palette")
        self.btn_theme.clicked.connect(lambda: window.cycle_color_theme(1))
        self.btn_theme.wheelDelta.connect(lambda d: window.cycle_color_theme(1 if d > 0 else -1))
        self.btn_theme.rightClicked.connect(window.open_theme_picker)

        self.btn_glass = LiquidGlassButton(
            "glass",
            variant="win",
            icon_radius=6.0,
            color_idle="#BAC7C0",
            color_hover="#FFFFFF",
            color_pressed="#82948A",
            color_active="#FFFFFF",
        )
        self.btn_glass.setToolTip("Glass & Opacity: Click — slider & modes · Right-click — cycle (G) · Wheel — opacity")
        self.btn_glass.clicked.connect(window.open_glass_picker)
        self.btn_glass.rightClicked.connect(window.cycle_glass_mode)
        self.btn_glass.wheelDelta.connect(lambda d: window.change_glass_opacity(d * 5))

        self.btn_pip = LiquidGlassButton(
            "pip_enter",
            variant="win",
            icon_radius=6.2,
            color_idle="#BAC7C0",
            color_hover="#FFFFFF",
            color_pressed="#82948A",
            color_active="#FFFFFF",
        )
        self.btn_pip.setToolTip("Mini PiP window (I) · Right-click — Auto-Mini on focus switch (Ctrl+I)")
        self.btn_pip.clicked.connect(window.toggle_pip)
        self.btn_pip.rightClicked.connect(window.toggle_auto_pip)

        self.btn_min = LiquidGlassButton(
            "win_min",
            variant="win",
            icon_radius=6.0,
            color_idle="#BAC7C0",
            color_hover="#FFFFFF",
            color_pressed="#82948A",
        )
        self.btn_min.setToolTip("Minimize to taskbar")
        self.btn_min.clicked.connect(window.handle_minimize_request)

        self.btn_max = LiquidGlassButton(
            "win_max",
            variant="win",
            icon_radius=6.0,
            color_idle="#BAC7C0",
            color_hover="#FFFFFF",
            color_pressed="#82948A",
        )
        self.btn_max.setToolTip("Maximize")
        self.btn_max.clicked.connect(window.toggle_maximize)

        self.btn_close = LiquidGlassButton(
            "win_close",
            variant="win",
            icon_radius=6.0,
            color_idle="#BAC7C0",
            color_hover="#FFFFFF",
            color_pressed="#82948A",
        )
        self.btn_close.setToolTip("Close")
        self.btn_close.clicked.connect(window.close)

        self.row.addWidget(self.brand_box)
        self.row.addStretch(1)
        self.row.addWidget(self.btn_theme)
        self.row.addWidget(self.btn_glass)
        self.row.addWidget(self.btn_pip)
        self.row.addWidget(self.btn_min)
        self.row.addWidget(self.btn_max)
        self.row.addWidget(self.btn_close)

    def set_app_icon(self, app_icon: QIcon):
        self._app_icon = app_icon

    def set_color_theme(self, theme_id: str):
        ct = _normalize_color_theme(theme_id)
        if self._color_theme != ct or self._wm_hover_pm.isNull():
            self._color_theme = ct
            self._rebuild_wordmark_pixmaps()

    def _rebuild_wordmark_pixmaps(self):
        self._wm_hover_pm = get_brand_wordmark_pixmap(
            self._wm_height, opacity=1.0, color_theme=self._color_theme, brighten=True
        )
        self._wm_idle_pm = get_brand_wordmark_pixmap(
            self._wm_height, opacity=0.72, color_theme=self._color_theme, brighten=False
        )
        if not self._wm_hover_pm.isNull():
            self.wordmark_label.setPixmap(self._wm_hover_pm if self._brand_hovered else self._wm_idle_pm)
            self.wordmark_label.setFixedSize(self._wm_hover_pm.size())
            self.wordmark_label.show()
            self.title_label.setText("PLAYER")
        else:
            self.wordmark_label.hide()
            self.title_label.setText(APP_NAME)

    def _sync_brand_hover_visuals(self):
        self.title_label.setProperty("hovered", self._brand_hovered)
        self._window._repolish(self.title_label)
        if not self._wm_hover_pm.isNull():
            self.wordmark_label.setPixmap(self._wm_hover_pm if self._brand_hovered else self._wm_idle_pm)

    def apply_scale(self, s: float):
        wm_h = max(11, round(14.5 * s))
        self._wm_height = wm_h
        self._rebuild_wordmark_pixmaps()

        pad_x = max(2, round(3 * s))
        pad_y = max(1, round(2 * s))
        self.brand_layout.setContentsMargins(pad_x, pad_y, pad_x + 2, pad_y)
        self.brand_layout.setSpacing(max(5, round(7 * s)))

        btn_w = max(25, round(35 * s))
        btn_h = max(21, round(26 * s))
        btn_ir = max(4.2, 5.8 * s)
        btn_cr = max(5.0, 7.5 * s)
        for btn in (self.btn_theme, self.btn_glass, self.btn_pip, self.btn_min, self.btn_max, self.btn_close):
            btn.setFixedSize(btn_w, btn_h)
            btn.set_icon_radius(btn_ir if btn is not self.btn_pip else max(4.6, 6.2 * s))
            btn.set_corner_radius(btn_cr)

        self.row.setSpacing(max(5, round(7 * s)))
        self.setFixedHeight(max(btn_h + 2, wm_h + 2 * pad_y + 4))

    def set_maximized_icon(self, is_maximized: bool):
        self.btn_max.set_icon_name("win_restore" if is_maximized else "win_max")
        self.btn_max.setToolTip("Restore" if is_maximized else "Maximize")

    def eventFilter(self, watched, event):
        if watched is self.brand_box:
            etype = event.type()
            if etype == QEvent.Type.Enter:
                self._brand_hovered = True
                self._sync_brand_hover_visuals()
            elif etype == QEvent.Type.Leave:
                self._brand_hovered = False
                self._sync_brand_hover_visuals()
            elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._brand_press_pos = event.globalPosition()
                self._brand_dragged = False
                return True
            elif etype == QEvent.Type.MouseMove and self._brand_press_pos is not None:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    d = event.globalPosition() - self._brand_press_pos
                    if abs(d.x()) + abs(d.y()) >= 5.0:
                        self._brand_dragged = True
                        self._brand_press_pos = None
                        wh = self._window.windowHandle()
                        if wh is not None:
                            wh.startSystemMove()
                        return True
            elif etype == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                was_click = (self._brand_press_pos is not None) and (not self._brand_dragged)
                self._brand_press_pos = None
                self._brand_dragged = False
                if was_click:
                    self._window.open_about_dialog()
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            local_in_win = self._window.mapFromGlobal(event.globalPosition().toPoint())
            if not self._window.isMaximized() and self._window.hit_test_edges(local_in_win) is not None:
                event.ignore()
                return
            wh = self._window.windowHandle()
            if wh is not None:
                wh.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._window.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

class PlaylistWidget(QListWidget):
    """Media playlist supporting file/folder Drag & Drop and reordering."""

    def __init__(self, on_files_dropped, parent=None):
        super().__init__(parent)
        self.on_files_dropped = on_files_dropped
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [
                url.toLocalFile()
                for url in event.mimeData().urls()
                if url.isLocalFile()
            ]
            if paths:
                self.on_files_dropped(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class ApexMediaPlayer(QMainWindow):
    BASE_WIDTH = 540.0
    BASE_HEIGHT = 640.0
    RESIZE_MARGIN = 7

    def __init__(self, app_icon: Optional[QIcon] = None):
        super().__init__()
        self._app_icon = app_icon
        self._dwm_applied = False
        self._has_os_blur = False
        self._has_dwm_corners = False
        self._video_output_attached = False

        # Универсальный FFmpeg-кодек и кэш перекодирования
        self.ffmpeg_exe = find_ffmpeg_exe()
        self._cache_dir = os.path.join(tempfile.gettempdir(), f"01gate_codec_cache_{os.getpid()}")
        self._transcode_cache: Dict[str, str] = {}
        self._transcode_attempted: set[str] = set()
        self._transcode_worker: Optional[CodecTranscodeWorker] = None
        self._active_source_path: Optional[str] = None
        self._active_is_video = False
        self._play_req_id = 0

        # Хранилище позиций в видео/длинном аудио и сохранённых настроек
        self.resume_store = ResumeStore()
        self._pending_resume_pos: Optional[int] = None
        self._pending_resume_path: Optional[str] = None
        self._resume_verify_pos: Optional[int] = None
        self._resume_verify_path: Optional[str] = None
        self._resume_verify_attempts = 0
        self._last_known_pos = 0
        self._last_known_dur = 0
        self._cleaned_up = False

        # Плавная огибающая звука (убирает похрустывания/щелчки при перемотке, паузе и смене трека)
        self._fade_gain = 1.0
        self._fade_start_gain = 1.0
        self._fade_target_gain = 1.0
        self._fade_step = 0
        self._fade_total_steps = 1
        self._fade_on_done = None
        self._pending_key_seek_pos: Optional[int] = None

        self.glass_mode = self.resume_store.get_glass_mode()
        self.glass_opacity = self.resume_store.get_glass_opacity()
        self.color_theme = self.resume_store.get_color_theme()
        self._themed_icons: Dict[str, QIcon] = {}
        self.speed_percent = 100
        self._is_hold_speed_active = False
        self._speed_before_hold = 100
        self.volume_percent = self.resume_store.get_volume()
        self.is_muted = (self.volume_percent == 0)
        self.current_item: Optional[QListWidgetItem] = None
        self.is_seeking = False
        self.is_adjusting_volume = False
        self.video_mode = False
        self.audio_playlist_visible = True
        self.video_playlist_visible = False

        # Состояния Fullscreen и мини-режима PiP (включая Авто-превью как на iPhone)
        self.is_video_fullscreen = False
        self.is_pip_mode = False
        self.is_audio_pinned = False
        self.auto_pip_enabled = self.resume_store.get_auto_pip()
        self.pip_corner = self.resume_store.get_pip_corner()
        self._is_auto_pip = False
        self._auto_pip_cooldown_until = 0.0
        self._was_maximized_before_fs = False
        self._return_to_pip_after_fs = False
        self._was_maximized_before_pip = False
        self._normal_geo_before_pip: Optional[QRect] = None
        saved_pip = self.resume_store.get_pip_rect()
        self._pip_geometry: Optional[QRect] = QRect(*saved_pip) if saved_pip else None
        self._pip_user_positioned = saved_pip is not None
        self._applying_pip_geo = False
        self._normal_geo_before_video: Optional[QSize] = None
        self._audio_height_with_playlist: Optional[int] = None
        self._current_scale = -1.0

        self.setWindowTitle(APP_NAME)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if app_icon is not None:
            self.setWindowIcon(app_icon)

        self.setMinimumSize(320, 215)
        self.resize(int(self.BASE_WIDTH), int(self.BASE_HEIGHT))
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        # Движок QtMultimedia (аудио + видео)
        self.player = QMediaPlayer()
        self.audio_output = QAudioOutput()
        self.audio_output.setVolume(1.0)
        self.player.setAudioOutput(self.audio_output)

        self.player.positionChanged.connect(self.on_position_changed)
        self.player.durationChanged.connect(self.on_duration_changed)
        self.player.playbackStateChanged.connect(self.on_state_changed)
        self.player.mediaStatusChanged.connect(self.on_media_status_changed)
        self.player.hasVideoChanged.connect(self.on_has_video_changed)
        self.player.errorOccurred.connect(self.on_player_error)
        if hasattr(self.player, "seekableChanged"):
            self.player.seekableChanged.connect(self.on_seekable_changed)

        self._fs_idle_timer = QTimer(self)
        self._fs_idle_timer.setSingleShot(True)
        self._fs_idle_timer.setInterval(2400)
        self._fs_idle_timer.timeout.connect(self._hide_fullscreen_controls)

        self._pip_idle_timer = QTimer(self)
        self._pip_idle_timer.setSingleShot(True)
        self._pip_idle_timer.setInterval(2000)
        self._pip_idle_timer.timeout.connect(self._hide_pip_controls)

        # Автосохранение позиции каждые 4 секунды во время воспроизведения
        self._resume_save_timer = QTimer(self)
        self._resume_save_timer.setInterval(4000)
        self._resume_save_timer.timeout.connect(self._save_current_position)

        # Поддержка не гаснущего экрана на ноутбуке от батареи (heartbeat каждые 25 сек)
        self._awake_timer = QTimer(self)
        self._awake_timer.setInterval(25000)
        self._awake_timer.timeout.connect(self._on_awake_heartbeat)

        # Таймеры мягкого de-click фейда звука
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(10)
        self._fade_timer.timeout.connect(self._on_fade_tick)

        self._fade_settle_timer = QTimer(self)
        self._fade_settle_timer.setSingleShot(True)
        self._fade_settle_timer.timeout.connect(self._on_fade_settle_done)

        self._key_seek_timer = QTimer(self)
        self._key_seek_timer.setSingleShot(True)
        self._key_seek_timer.setInterval(45)
        self._key_seek_timer.timeout.connect(self._flush_key_seek)

        self._resume_verify_timer = QTimer(self)
        self._resume_verify_timer.setSingleShot(True)
        self._resume_verify_timer.setInterval(120)
        self._resume_verify_timer.timeout.connect(self._verify_pending_resume)

        # Таймер Авто-превью при переключении на другое окно (120 мс защита от случайных кликов)
        self._auto_pip_timer = QTimer(self)
        self._auto_pip_timer.setSingleShot(True)
        self._auto_pip_timer.setInterval(120)
        self._auto_pip_timer.timeout.connect(self._on_auto_pip_deactivate_timeout)

        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.applicationStateChanged.connect(self._on_app_state_changed)

        self._ipc_server = None

        self._build_ui()
        # Привязываем видеовыход один раз на старте, пока движок QMediaPlayer полностью свободен
        # (вызов setVideoOutput во время активного воспроизведения музыки вызывает зависание в Qt6 FFmpeg)
        self._ensure_video_output()
        self.apply_volume(source_slider=None)
        self._sync_playlist_visibility(adjust_window=False)
        self._apply_scale(1.0)
        self._setup_shortcuts()

    def start_ipc_server(self):
        if QLocalServer is None:
            return
        try:
            QLocalServer.removeServer(IPC_SERVER_NAME)
            server = QLocalServer(self)
            if server.listen(IPC_SERVER_NAME):
                server.newConnection.connect(self._on_ipc_connection)
                self._ipc_server = server
        except Exception as exc:
            log_event("WARN", f"IPC server failed: {exc}")

    def _on_ipc_connection(self):
        if self._ipc_server is None:
            return
        while self._ipc_server.hasPendingConnections():
            sock = self._ipc_server.nextPendingConnection()
            if sock is None:
                continue
            if sock.waitForReadyRead(400):
                raw = bytes(sock.readAll()).decode("utf-8", errors="replace").strip()
                try:
                    msg = json.loads(raw)
                    paths = msg.get("paths") or []
                except Exception:
                    paths = []
                if msg.get("cmd") == "quit":
                    QTimer.singleShot(0, self.close)
                elif paths:
                    self.open_external_files(paths)
                else:
                    self._bring_to_front()
            sock.disconnectFromServer()
            sock.deleteLater()

    def _bring_to_front(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def open_external_files(self, paths: List[str]):
        """Open files launched externally from Windows Explorer."""
        valid = [os.path.abspath(p) for p in paths if os.path.exists(p)]
        if not valid:
            self._bring_to_front()
            return

        target_item: Optional[QListWidgetItem] = None
        first_norm = os.path.normcase(valid[0])

        for idx in range(self.playlist.count()):
            it = self.playlist.item(idx)
            it_path = it.data(Qt.ItemDataRole.UserRole)
            if it_path and os.path.normcase(os.path.abspath(it_path)) == first_norm:
                target_item = it
                break

        if target_item is None:
            before = self.playlist.count()
            self.add_paths(valid, auto_play=False)
            if self.playlist.count() > before:
                target_item = self.playlist.item(before)

        if target_item is not None:
            self.play_item(target_item)
        self._bring_to_front()

    # --- Плавный De-click звука (исключает хруст при перемотке, паузе и смене трека) ---
    def _sync_audio_output(self):
        base = 0.0 if self.is_muted else (self.volume_percent / 100.0)
        # Квадратичная огибающая звучит максимально мягко и без щелчков
        gain = max(0.0, min(1.0, self._fade_gain))
        eff = base * gain * gain
        if self.is_muted or base <= 0.0001 or eff <= 0.0002:
            self.audio_output.setVolume(0.0)
            self.audio_output.setMuted(True)
        else:
            self.audio_output.setMuted(False)
            self.audio_output.setVolume(eff)

    def _start_audio_fade(self, target_gain: float, duration_ms: int, on_done=None):
        self._fade_settle_timer.stop()
        self._fade_timer.stop()
        target = max(0.0, min(1.0, float(target_gain)))
        self._fade_on_done = on_done

        if duration_ms <= 0 or abs(self._fade_gain - target) < 0.01:
            self._fade_gain = target
            self._sync_audio_output()
            cb = self._fade_on_done
            self._fade_on_done = None
            if cb is not None:
                cb()
            return

        self._fade_start_gain = self._fade_gain
        self._fade_target_gain = target
        self._fade_total_steps = max(2, int(round(duration_ms / 10.0)))
        self._fade_step = 0
        self._fade_timer.start()

    def _on_fade_tick(self):
        self._fade_step += 1
        t = min(1.0, self._fade_step / float(self._fade_total_steps))
        self._fade_gain = self._fade_start_gain + (self._fade_target_gain - self._fade_start_gain) * t
        self._sync_audio_output()
        if self._fade_step >= self._fade_total_steps:
            self._fade_timer.stop()
            self._fade_gain = self._fade_target_gain
            self._sync_audio_output()
            cb = self._fade_on_done
            self._fade_on_done = None
            if cb is not None:
                cb()

    def _silence_and_settle_fade_in(self, settle_ms: int = 65, fade_in_ms: int = 60):
        self._fade_timer.stop()
        self._fade_on_done = None
        self._fade_gain = 0.0
        self._sync_audio_output()
        self._fade_settle_fade_ms = fade_in_ms
        self._fade_settle_timer.start(max(15, settle_ms))

    def _on_fade_settle_done(self):
        if self.is_seeking or self._pending_resume_pos is not None:
            return
        fade_ms = getattr(self, "_fade_settle_fade_ms", 60)
        self._start_audio_fade(1.0, fade_ms)

    # --- Защита экрана от гашения и сна ноутбука во время видео/аудио ---
    def _update_power_keep_awake(self):
        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if is_playing and self.video_mode:
            set_windows_keep_awake(keep_display=True, keep_system=True)
            if not self._awake_timer.isActive():
                self._awake_timer.start()
        elif is_playing:
            set_windows_keep_awake(keep_display=False, keep_system=True)
            if not self._awake_timer.isActive():
                self._awake_timer.start()
        else:
            self._awake_timer.stop()
            set_windows_keep_awake(keep_display=False, keep_system=False)

    def _on_awake_heartbeat(self):
        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if is_playing:
            set_windows_keep_awake(keep_display=self.video_mode, keep_system=True)
        else:
            self._awake_timer.stop()
            set_windows_keep_awake(keep_display=False, keep_system=False)

    def _save_current_position(
        self,
        override_pos: Optional[int] = None,
        force: bool = False,
        allow_clear_start: bool = False,
    ):
        if not self._active_source_path:
            return
        # Если старое видео ещё ждёт отложенного resume — не перетираем его сохранённую позицию нулём!
        if self._pending_resume_pos is not None and override_pos is None:
            return

        dur = self.player.duration()
        if dur <= 0:
            dur = self._last_known_dur
        if override_pos is not None:
            pos = int(override_pos)
        else:
            live_pos = self.player.position()
            # Если плеер уже остановлен и сбросил live_pos в 0 — берём последнюю известную позицию
            pos = live_pos if live_pos > 0 else self._last_known_pos

        if dur > 0:
            self.resume_store.update_position(
                self._active_source_path,
                pos,
                dur,
                self._active_is_video,
                force=force,
                allow_clear_start=allow_clear_start,
            )

    def _persist_ui_prefs(self):
        self.resume_store.set_volume(self.volume_percent)
        if self._pip_geometry is not None and self._pip_user_positioned:
            r = self._pip_geometry
            self.resume_store.set_pip_rect((r.x(), r.y(), r.width(), r.height()))

    def cleanup(self):
        if self._cleaned_up:
            return
        self._cleaned_up = True

        self._resume_save_timer.stop()
        self._awake_timer.stop()
        self._fade_timer.stop()
        self._fade_settle_timer.stop()
        self._key_seek_timer.stop()
        self._resume_verify_timer.stop()
        self._auto_pip_timer.stop()

        # ВАЖНО: сохраняем позицию ДО player.stop(), иначе Qt сбросит position() в 0!
        self._save_current_position(force=True)
        self._persist_ui_prefs()

        set_windows_keep_awake(keep_display=False, keep_system=False)

        self._fade_gain = 0.0
        self._sync_audio_output()
        self.player.stop()

        if self._ipc_server is not None:
            try:
                self._ipc_server.close()
            except Exception:
                pass
            self._ipc_server = None
        if self._transcode_worker is not None and self._transcode_worker.isRunning():
            self._transcode_worker.cancel()
            self._transcode_worker.wait(1000)
        try:
            if os.path.isdir(self._cache_dir):
                shutil.rmtree(self._cache_dir, ignore_errors=True)
        except Exception:
            pass

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            QTimer.singleShot(0, self._enable_acrylic_glass)

    def _get_themed_icon(self, theme_id: str) -> QIcon:
        t = _normalize_color_theme(theme_id)
        if t not in self._themed_icons:
            self._themed_icons[t] = create_app_icon(t)
        return self._themed_icons[t]

    def _apply_glass_mode_to_widgets(self):
        mode = self.glass_mode
        op = self.glass_opacity
        theme = self.color_theme

        for panel in (self.display_panel, self.speed_capsule, self.volume_capsule, self.pip_bottom_bar):
            panel.set_glass_style(mode, op, theme)
        for btn in (
            self.title_bar.btn_theme,
            self.title_bar.btn_glass,
            self.title_bar.btn_pip,
            self.title_bar.btn_min,
            self.title_bar.btn_max,
            self.title_bar.btn_close,
            self.btn_prev,
            self.btn_seek_back,
            self.btn_play,
            self.btn_seek_fwd,
            self.btn_next,
            self.btn_speed_readout,
            self.btn_vol_minus,
            self.btn_vol_plus,
            self.btn_add,
            self.btn_toggle_list,
            self.btn_remove,
            self.btn_clear,
            self.video_view.btn_pip,
            self.video_view.btn_fs,
            self.pip_btn_corner,
            self.pip_btn_restore,
            self.pip_btn_fs,
            self.pip_btn_close,
            self.pip_btn_prev,
            self.pip_btn_play,
            self.pip_btn_next,
        ):
            btn.set_glass_style(mode, op, theme)
        for sl in (self.seek_slider, self.speed_slider, self.volume_slider, self.pip_seek_slider, self.pip_volume_slider):
            sl.set_color_theme(theme)
        self.osd.set_color_theme(theme)

        self.title_bar.btn_glass.setProperty("active", mode in ("liquid", "clear"))
        self.title_bar.btn_glass.update()
        self.title_bar.btn_pip.setProperty("auto_pip", self.auto_pip_enabled)
        self.title_bar.btn_pip.update()

        icon = self._get_themed_icon(theme)
        self.title_bar.set_app_icon(icon)
        self.title_bar.set_color_theme(theme)
        self.setWindowIcon(icon)

    def _apply_live_glass(self):
        self._apply_glass_mode_to_widgets()
        if self.is_pip_mode:
            set_windows_acrylic_blur(
                int(self.winId()),
                blur_enabled=False,
                round_corners=True,
                border_color_bgr=None,
                glass_mode=self.glass_mode,
                glass_opacity=self.glass_opacity,
                color_theme=self.color_theme,
            )
        elif not self.is_video_fullscreen:
            self._has_os_blur, self._has_dwm_corners = set_windows_acrylic_blur(
                int(self.winId()),
                blur_enabled=True,
                round_corners=True,
                glass_mode=self.glass_mode,
                glass_opacity=self.glass_opacity,
                color_theme=self.color_theme,
            )
        self._apply_scale(self._current_scale if self._current_scale > 0 else 1.0)
        self._refresh_root_glass()

    def set_color_theme(self, theme_id: str, show_osd: bool = True):
        self.color_theme = _normalize_color_theme(theme_id)
        self.resume_store.set_color_theme(self.color_theme)
        self._apply_live_glass()
        if show_osd:
            self.osd.show_message(_get_theme(self.color_theme)["label"], 1400)

    def cycle_color_theme(self, step: int = 1):
        idx = COLOR_THEME_ORDER.index(self.color_theme) if self.color_theme in COLOR_THEME_ORDER else 0
        next_id = COLOR_THEME_ORDER[(idx + step) % len(COLOR_THEME_ORDER)]
        self.set_color_theme(next_id, show_osd=True)

    def open_theme_picker(self):
        self._auto_pip_timer.stop()
        dlg = ThemePickerPopup(self, self.color_theme, self.glass_mode, self.glass_opacity)
        anchor = self.title_bar.btn_theme.mapToGlobal(QPoint(0, self.title_bar.btn_theme.height() + 6))
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        x = max(avail.left() + 8, min(avail.right() - dlg.width() - 8, anchor.x() - dlg.width() + self.title_bar.btn_theme.width()))
        y = max(avail.top() + 8, min(avail.bottom() - dlg.height() - 8, anchor.y()))
        dlg.move(x, y)
        dlg.exec()

    def open_about_dialog(self):
        self._auto_pip_timer.stop()
        dlg = About01GateDialog(
            app_icon=self._get_themed_icon(self.color_theme),
            color_theme=self.color_theme,
            glass_mode=self.glass_mode,
            glass_opacity=self.glass_opacity,
            parent=self,
        )
        geo = self.frameGeometry()
        dlg.move(geo.center() - dlg.rect().center())
        dlg.exec()

    def set_glass_mode(self, mode: str, show_osd: bool = True):
        m = _normalize_glass_mode(mode)
        self.glass_mode = m
        self.resume_store.set_glass_mode(self.glass_mode)
        self._apply_live_glass()
        if show_osd:
            label = GLASS_MODE_LABELS.get(self.glass_mode, "GLASS")
            self.osd.show_message(f"{label}  {self.glass_opacity}%", 1400)

    def set_glass_opacity(self, opacity: int, show_osd: bool = True, persist: bool = True):
        new_op = max(10, min(100, int(opacity)))
        self.glass_opacity = new_op
        if persist:
            self.resume_store.set_glass_opacity(self.glass_opacity)
        self._apply_live_glass()
        if show_osd:
            label = GLASS_MODE_LABELS.get(self.glass_mode, "GLASS")
            self.osd.show_message(f"{label}  {self.glass_opacity}%", 1200)

    def open_glass_picker(self):
        self._auto_pip_timer.stop()
        dlg = GlassControlPopup(self, self.color_theme, self.glass_mode, self.glass_opacity)
        anchor = self.title_bar.btn_glass.mapToGlobal(QPoint(0, self.title_bar.btn_glass.height() + 6))
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        x = max(avail.left() + 8, min(avail.right() - dlg.width() - 8, anchor.x() - dlg.width() + self.title_bar.btn_glass.width()))
        y = max(avail.top() + 8, min(avail.bottom() - dlg.height() - 8, anchor.y()))
        dlg.move(x, y)
        dlg.exec()

    def cycle_glass_mode(self):
        idx = GLASS_MODES.index(self.glass_mode) if self.glass_mode in GLASS_MODES else 0
        next_mode = GLASS_MODES[(idx + 1) % len(GLASS_MODES)]
        self.set_glass_mode(next_mode, show_osd=True)

    def change_glass_opacity(self, delta: int):
        new_op = max(10, min(100, self.glass_opacity + delta))
        if new_op == self.glass_opacity:
            self.osd.show_message(f"{GLASS_MODE_LABELS.get(self.glass_mode, 'GLASS')}  {self.glass_opacity}%", 1000)
            return
        self.set_glass_opacity(new_op, show_osd=True, persist=True)

    def _enable_acrylic_glass(self):
        self._apply_glass_mode_to_widgets()
        self._has_os_blur, self._has_dwm_corners = set_windows_acrylic_blur(
            int(self.winId()),
            blur_enabled=True,
            round_corners=True,
            glass_mode=self.glass_mode,
            glass_opacity=self.glass_opacity,
            color_theme=self.color_theme,
        )
        log_event(
            "INFO",
            f"Window ready: theme={self.color_theme}, glass={self.glass_mode}({self.glass_opacity}%), "
            f"blur={self._has_os_blur}, corners={self._has_dwm_corners}, ffmpeg={self.ffmpeg_exe or 'built-in'}",
        )
        self._refresh_root_glass()

    def _refresh_root_glass(self):
        s = self._current_scale if self._current_scale > 0 else 1.0
        if self.is_video_fullscreen or self.is_pip_mode:
            self.window_frame.set_glass_state(0.0, self._has_os_blur, True, self.glass_mode, self.glass_opacity, self.color_theme)
        elif self.isMaximized():
            self.window_frame.set_glass_state(0.0, self._has_os_blur, False, self.glass_mode, self.glass_opacity, self.color_theme)
        else:
            radius = 8.0 if self._has_dwm_corners else max(10.0, 14.0 * s)
            self.window_frame.set_glass_state(radius, self._has_os_blur, False, self.glass_mode, self.glass_opacity, self.color_theme)

    def _set_dock_hud_mode(self, enabled: bool):
        for panel in (self.display_panel, self.speed_capsule, self.volume_capsule):
            panel.set_hud_mode(enabled)
        for btn in (
            self.btn_prev,
            self.btn_seek_back,
            self.btn_play,
            self.btn_seek_fwd,
            self.btn_next,
            self.btn_speed_readout,
            self.btn_vol_minus,
            self.btn_vol_plus,
        ):
            btn.set_hud_mode(enabled)
        for sl in (self.seek_slider, self.speed_slider, self.volume_slider):
            sl.set_hud_mode(enabled)

    # --- Позиционирование HUD для полного экрана и мини-режима PiP ---
    def _position_fullscreen_dock(self):
        if not self.is_video_fullscreen:
            return
        w = self.window_frame.width()
        h = self.window_frame.height()
        if w <= 0 or h <= 0:
            return

        side_margin = max(18, int(w * 0.018))
        hud_w = max(360, w - 2 * side_margin)
        self.dock_container.setFixedWidth(hud_w)
        self.dock_container.adjustSize()
        hud_h = self.dock_container.sizeHint().height()
        self.dock_container.resize(hud_w, hud_h)

        bottom_margin = max(14, int(h * 0.02))
        x = side_margin
        y = max(16, h - hud_h - bottom_margin)
        self.dock_container.move(x, y)
        self.dock_container.raise_()
        if self.osd.isVisible():
            self.osd.raise_()

    def _position_pip_overlays(self):
        if not self.is_pip_mode:
            return
        w = self.window_frame.width()
        h = self.window_frame.height()
        if w <= 0 or h <= 0:
            return

        # Адаптируем размер кнопок PiP HUD под текущую ширину мини-окна (220px..600px+)
        ps = max(0.70, min(1.08, w / 380.0))
        top_btn_s = max(24, round(29 * ps))
        top_ir = max(5.2, 6.4 * ps)
        top_r = max(6.0, 7.5 * ps)
        for btn in (self.pip_btn_corner, self.pip_btn_restore, self.pip_btn_fs, self.pip_btn_close):
            btn.setFixedSize(top_btn_s, top_btn_s)
            btn.set_icon_radius(top_ir)
            btn.set_corner_radius(top_r)

        self.pip_top_layout.setSpacing(max(4, round(6 * ps)))
        self.pip_top_bar.adjustSize()
        pad = max(8, round(10 * ps))
        self.pip_top_bar.move(max(pad, w - self.pip_top_bar.width() - pad), pad)

        # Нижняя стеклянная полоска PiP (прогресс + Play/Pause/Prev/Next + звук + время)
        slider_scale = max(0.68, 0.80 * ps)
        self.pip_seek_slider.apply_scale(slider_scale)
        self.pip_volume_slider.apply_scale(max(0.65, 0.74 * ps))

        ctrl_h = max(22, round(27 * ps))
        ctrl_w = max(24, round(31 * ps))
        play_w = max(34, round(46 * ps))
        ctrl_r = max(6.0, 8.0 * ps)

        self.pip_btn_prev.setFixedSize(ctrl_w, ctrl_h)
        self.pip_btn_prev.set_corner_radius(ctrl_r)
        self.pip_btn_prev.set_icon_radius(max(5.2, 6.8 * ps))

        self.pip_btn_play.setFixedSize(play_w, ctrl_h)
        self.pip_btn_play.set_corner_radius(ctrl_r)
        self.pip_btn_play.set_icon_radius(max(6.2, 8.2 * ps))

        self.pip_btn_next.setFixedSize(ctrl_w, ctrl_h)
        self.pip_btn_next.set_corner_radius(ctrl_r)
        self.pip_btn_next.set_icon_radius(max(5.2, 6.8 * ps))

        vol_icon_s = max(18, round(21 * ps))
        self.pip_btn_vol_icon.setFixedSize(vol_icon_s, vol_icon_s)
        self.pip_btn_vol_icon.set_icon_radius(max(5.2, 7.0 * ps))

        vol_min_w = max(46, round(62 * ps))
        vol_max_w = max(78, round(128 * ps))
        self.pip_volume_slider.setMinimumWidth(vol_min_w)
        self.pip_volume_slider.setMaximumWidth(vol_max_w)

        self.pip_ctrl_row.setSpacing(max(4, round(6 * ps)))
        # Время показываем, когда хватает ширины, чтобы ползунок громкости оставался удобным
        self.pip_time_label.setVisible(w >= 335)
        self.pip_bottom_layout.setContentsMargins(pad, max(5, round(6 * ps)), pad, max(6, round(7 * ps)))
        self.pip_bottom_layout.setSpacing(max(3, round(4 * ps)))
        self.pip_bottom_bar.set_corner_radius(max(8.0, 11.0 * ps))

        bar_w = max(180, w - 2 * pad)
        self.pip_bottom_bar.setFixedWidth(bar_w)
        self.pip_bottom_bar.adjustSize()
        bar_h = self.pip_bottom_bar.sizeHint().height()
        self.pip_bottom_bar.resize(bar_w, bar_h)
        self.pip_bottom_bar.move(pad, max(pad, h - bar_h - pad))

        if self.pip_top_bar.isVisible():
            self.pip_top_bar.raise_()
        if self.pip_bottom_bar.isVisible():
            self.pip_bottom_bar.raise_()
        if self.osd.isVisible():
            self.osd.raise_()

    def _reveal_pip_controls(self):
        if not self.is_pip_mode:
            return
        self._position_pip_overlays()
        if not self.pip_top_bar.isVisible():
            self.pip_top_bar.show()
            self.pip_top_bar.raise_()
        if not self.pip_bottom_bar.isVisible():
            self.pip_bottom_bar.show()
            self.pip_bottom_bar.raise_()
        self._pip_idle_timer.start()

    def _hide_pip_controls(self, force: bool = False):
        if not self.is_pip_mode:
            return
        if self.is_seeking or self.is_adjusting_volume:
            self._pip_idle_timer.start()
            return
        if not force:
            if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                return
            pos = QCursor.pos()
            for bar in (self.pip_top_bar, self.pip_bottom_bar):
                if bar.isVisible() and bar.rect().contains(bar.mapFromGlobal(pos)):
                    self._pip_idle_timer.start()
                    return
        self.pip_top_bar.hide()
        self.pip_bottom_bar.hide()

    # --- Переключение мини-режима PiP (поверх всех окон, как на YouTube) ---
    def toggle_pip(self):
        if self.is_pip_mode:
            self.exit_pip()
            return

        if not self.video_mode:
            # В аудиорежиме тумблер сворачивает плейлист и закрепляет мини-бар поверх всех окон
            self.is_audio_pinned = not self.is_audio_pinned
            set_window_topmost(self, self.is_audio_pinned)
            self.title_bar.btn_pip.setProperty("active", self.is_audio_pinned)
            self.title_bar.btn_pip.update()
            if self.is_audio_pinned and self.audio_playlist_visible:
                self.audio_playlist_visible = False
                self._sync_playlist_visibility(adjust_window=True)
            self.osd.show_message("ON TOP" if self.is_audio_pinned else "UNPINNED", 1200)
            return

        if self.is_video_fullscreen:
            self._return_to_pip_after_fs = False
            self._exit_fullscreen_core(restore_window=False)

        self.enter_pip()

    def toggle_auto_pip(self):
        self.auto_pip_enabled = not self.auto_pip_enabled
        self.resume_store.set_auto_pip(self.auto_pip_enabled)
        self.title_bar.btn_pip.setProperty("auto_pip", self.auto_pip_enabled)
        self.title_bar.btn_pip.update()
        self.osd.show_message("AUTO MINI  ON" if self.auto_pip_enabled else "AUTO MINI  OFF", 1400)

    def handle_minimize_request(self):
        # Кнопка «Свернуть» (—) всегда честно сворачивает плеер в панель задач, не путаясь с мини-режимом
        self._auto_pip_timer.stop()
        self._auto_pip_cooldown_until = time.monotonic() + 0.8
        self.end_hold_speed()
        self.showMinimized()

    def _on_app_state_changed(self, state):
        if state == Qt.ApplicationState.ApplicationInactive:
            self._on_focus_lost()
        elif state == Qt.ApplicationState.ApplicationActive:
            self._on_focus_gained()

    def _on_focus_lost(self):
        self.end_hold_speed()
        if (
            self.auto_pip_enabled
            and self.video_mode
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            and not self.is_pip_mode
            and not self.isMinimized()
            and not self.isMaximized()
            and not self.is_video_fullscreen
            and time.monotonic() >= self._auto_pip_cooldown_until
        ):
            if not self._auto_pip_timer.isActive():
                self._auto_pip_timer.start()

    def _on_focus_gained(self):
        self._auto_pip_timer.stop()
        if self.is_pip_mode and self._is_auto_pip:
            QTimer.singleShot(40, self._expand_from_auto_pip_if_external_activate)

    def _on_auto_pip_deactivate_timeout(self):
        if (
            not self.auto_pip_enabled
            or not self.video_mode
            or self.is_pip_mode
            or self.isMinimized()
            or self.isMaximized()
            or self.is_video_fullscreen
            or self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
        ):
            return
        if time.monotonic() < self._auto_pip_cooldown_until:
            return
        # Skip if a modal dialog is open or this window still has focus
        if QApplication.activeModalWidget() is not None:
            return
        if sys.platform == "win32":
            try:
                fg_hwnd = int(_user32.GetForegroundWindow())
                if fg_hwnd == int(self.winId()):
                    return
            except Exception:
                if self.isActiveWindow() or QApplication.activeWindow() is not None:
                    return
        else:
            if self.isActiveWindow() or QApplication.activeWindow() is not None:
                return
        log_event("INFO", "Auto-Mini triggered on switching to another window.")
        self.enter_pip(auto=True)

    def _safe_corner_rect(self, corner: int, pip_w: int, pip_h: int) -> QRect:
        """Compute safe screen corner rect so Mini PiP avoids window controls and browser tabs."""
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        margin_x = 18
        margin_bottom = 18
        # Отступ сверху ~92 px оставляет полностью свободными кнопки — □ ×, вкладки браузера и адресную строку
        safe_top_offset = min(96, max(64, int(avail.height() * 0.088)))

        c = int(corner) % 4
        if c == 0:  # Bottom-right above taskbar
            x = avail.right() - pip_w - margin_x
            y = avail.bottom() - pip_h - margin_bottom
        elif c == 1:  # Upper-right below window controls
            x = avail.right() - pip_w - margin_x
            y = avail.top() + safe_top_offset
        elif c == 2:  # Bottom-left above taskbar
            x = avail.left() + margin_x
            y = avail.bottom() - pip_h - margin_bottom
        else:  # Upper-left below tabs
            x = avail.left() + margin_x
            y = avail.top() + safe_top_offset

        x = max(avail.left() + 8, min(avail.right() - pip_w - 8, x))
        y = max(avail.top() + 8, min(avail.bottom() - pip_h - 8, y))
        return QRect(x, y, pip_w, pip_h)

    def cycle_pip_corner(self):
        if not self.is_pip_mode:
            return
        self.pip_corner = (self.pip_corner + 1) % 4
        self.resume_store.set_pip_corner(self.pip_corner)
        cur = self.geometry()
        target = self._safe_corner_rect(self.pip_corner, cur.width(), cur.height())
        self._applying_pip_geo = True
        try:
            self.setGeometry(target)
        finally:
            self._applying_pip_geo = False
        self._pip_geometry = QRect(target)
        self._pip_user_positioned = True
        self.resume_store.set_pip_rect((target.x(), target.y(), target.width(), target.height()))
        self._position_pip_overlays()
        self.osd.show_message(PIP_CORNER_LABELS[self.pip_corner], 1100)

    def _compute_default_pip_rect(self, auto_compact: bool = False) -> QRect:
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)

        aspect = 16.0 / 9.0
        if self.video_view.video_item is not None:
            ns = self.video_view.video_item.nativeSize()
            if ns.width() > 0 and ns.height() > 0:
                aspect = max(0.5, min(2.6, ns.width() / ns.height()))

        if auto_compact:
            # Компактное превью как на iPhone (~16% ширины экрана, не мешает кнопкам других программ)
            pip_w = min(304, max(236, int(avail.width() * 0.165)))
            pip_h = max(132, min(230, round(pip_w / aspect)))
        else:
            pip_w = min(384, max(276, int(avail.width() * 0.21)))
            pip_h = max(144, min(300, round(pip_w / aspect)))

        if self._pip_geometry is not None and self._pip_user_positioned:
            r = QRect(self._pip_geometry)
            r.setWidth(max(220, min(avail.width() - 40, r.width())))
            r.setHeight(max(124, min(avail.height() - 40, r.height())))
            x = max(avail.left() + 8, min(avail.right() - r.width() - 8, r.x()))
            y = max(avail.top() + 8, min(avail.bottom() - r.height() - 8, r.y()))
            return QRect(x, y, r.width(), r.height())

        return self._safe_corner_rect(self.pip_corner, pip_w, pip_h)

    def enter_pip(self, auto: bool = False):
        if self.is_pip_mode or not self.video_mode:
            return

        self._auto_pip_timer.stop()
        was_minimized = self.isMinimized()
        self._was_maximized_before_pip = self.isMaximized()
        if not self._was_maximized_before_pip and not was_minimized:
            self._normal_geo_before_pip = self.geometry()
        elif auto:
            restore_window_no_activate(self)
        else:
            self.showNormal()

        self.is_pip_mode = True
        self._is_auto_pip = auto
        self.video_view.set_pip_mode(True, auto=auto)

        # Прячем весь лишний интерфейс — остаётся только чистое видео
        self.title_bar.hide()
        self.dock_container.hide()
        self.playlist.hide()
        self.list_actions_container.hide()
        self.compact_spacer.hide()

        self.setMinimumSize(220, 124)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)
        self.main_layout.activate()

        target = self._compute_default_pip_rect(auto_compact=auto)
        self._applying_pip_geo = True
        try:
            self.setGeometry(target)
        finally:
            self._applying_pip_geo = False

        # Disable Acrylic and DWM colored border for a clean borderless rounded PiP window
        set_windows_acrylic_blur(
            int(self.winId()),
            blur_enabled=False,
            round_corners=True,
            border_color_bgr=None,
            glass_mode=self.glass_mode,
            glass_opacity=self.glass_opacity,
            color_theme=self.color_theme,
        )
        set_window_topmost(self, True)

        self._refresh_root_glass()
        self._position_pip_overlays()
        QTimer.singleShot(0, self.video_view._sync_video_size)
        QTimer.singleShot(0, self._position_pip_overlays)
        QTimer.singleShot(35, lambda: self.is_pip_mode and set_window_topmost(self, True))

        if auto:
            # В авто-превью не всплываем кнопками, чтобы сразу было чистое мини-видео (кнопки появятся по наведению)
            self.pip_top_bar.hide()
            self.pip_bottom_bar.hide()
        else:
            self._reveal_pip_controls()
            self.osd.show_message("MINI MODE", 900)

    def exit_pip(self, restore_geometry: bool = True):
        if not self.is_pip_mode:
            return

        self._auto_pip_timer.stop()
        self._pip_idle_timer.stop()
        self._auto_pip_cooldown_until = time.monotonic() + 0.35
        if self._pip_user_positioned:
            self._pip_geometry = self.geometry()
        self.pip_top_bar.hide()
        self.pip_bottom_bar.hide()

        self.is_pip_mode = False
        self._is_auto_pip = False
        self.video_view.set_pip_mode(False)
        set_window_topmost(self, False)
        self.setMinimumSize(320, 215)

        self.title_bar.show()
        self.dock_container.show()
        self.list_actions_container.show()
        self._sync_playlist_visibility(adjust_window=False)

        if restore_geometry:
            if self._was_maximized_before_pip:
                self.showMaximized()
            elif self._normal_geo_before_pip is not None:
                self.setGeometry(self._normal_geo_before_pip)

        self._has_os_blur, self._has_dwm_corners = set_windows_acrylic_blur(
            int(self.winId()), blur_enabled=True, round_corners=True, glass_mode=self.glass_mode, glass_opacity=self.glass_opacity, color_theme=self.color_theme
        )
        self._recompute_scale(force=True)
        self._refresh_root_glass()
        self._bring_to_front()
        QTimer.singleShot(0, self.video_view._sync_video_size)

    def _expand_from_auto_pip_if_external_activate(self):
        if not (self.is_pip_mode and self._is_auto_pip):
            return
        # If the mouse button is physically pressed inside the mini window (click to pause/play,
        # hold 2x, drag, or overlay button), keep mini mode active.
        if self.frameGeometry().contains(QCursor.pos()) and bool(
            QApplication.mouseButtons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton)
        ):
            return
        self.exit_pip()

    def changeEvent(self, event):
        super().changeEvent(event)
        etype = event.type()
        if etype == QEvent.Type.WindowStateChange:
            self.title_bar.set_maximized_icon(self.isMaximized())
            if self.isMaximized() or self.isFullScreen():
                self.unsetCursor()
            if self.isMinimized():
                self._auto_pip_timer.stop()
                self.end_hold_speed()
            self._refresh_root_glass()
        elif etype == QEvent.Type.ActivationChange:
            # В Qt именно ActivationChange (а не WindowActivate/WindowDeactivate) приходит в changeEvent!
            if self.isActiveWindow():
                self._on_focus_gained()
            else:
                self._on_focus_lost()

    def toggle_maximize(self):
        if self.is_video_fullscreen:
            self.exit_fullscreen()
            return
        if self.is_pip_mode:
            self.exit_pip()
            return
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def toggle_fullscreen(self):
        if self.is_video_fullscreen:
            self.exit_fullscreen()
        elif self.video_mode:
            self.enter_fullscreen()

    def on_video_clicked(self):
        self.toggle_play()

    def on_video_double_clicked(self):
        if self.is_pip_mode:
            self.exit_pip()
        else:
            self.toggle_fullscreen()

    def on_escape_pressed(self):
        if self.is_video_fullscreen:
            self.exit_fullscreen()
        elif self.is_pip_mode:
            self.exit_pip()

    def enter_fullscreen(self):
        if self.is_video_fullscreen or not self.video_mode:
            return

        if self.is_pip_mode:
            self._return_to_pip_after_fs = True
            self._pip_idle_timer.stop()
            self._pip_geometry = self.geometry()
            self.pip_top_bar.hide()
            self.pip_bottom_bar.hide()
            self.is_pip_mode = False
            self.video_view.set_pip_mode(False)
            set_window_topmost(self, False)
            self.setMinimumSize(320, 215)
        else:
            self._return_to_pip_after_fs = False

        self._was_maximized_before_fs = self.isMaximized()
        self.is_video_fullscreen = True
        self.video_view.set_fullscreen_mode(True)

        set_windows_acrylic_blur(int(self.winId()), blur_enabled=False, round_corners=False)

        self.title_bar.hide()
        self.playlist.hide()
        self.list_actions_container.hide()
        self.compact_spacer.hide()

        self.main_layout.removeWidget(self.dock_container)
        self.dock_container.setParent(self.window_frame)
        self._set_dock_hud_mode(True)

        self.showFullScreen()
        self._recompute_scale(force=True)
        self._refresh_root_glass()
        self._position_fullscreen_dock()
        self.dock_container.show()
        self.dock_container.raise_()
        self.video_view.btn_fs.show()
        self.video_view.btn_fs.raise_()
        QTimer.singleShot(0, self._position_fullscreen_dock)
        self._fs_idle_timer.start()

    def _exit_fullscreen_core(self, restore_window: bool = True):
        if not self.is_video_fullscreen:
            return
        self._fs_idle_timer.stop()
        self.is_video_fullscreen = False
        self.unsetCursor()
        self.video_view.set_fullscreen_mode(False)
        self.video_view.btn_fs.hide()

        self._set_dock_hud_mode(False)
        self.dock_container.setMinimumWidth(0)
        self.dock_container.setMaximumWidth(16777215)
        self.main_layout.insertWidget(2, self.dock_container)

        if restore_window:
            if self._was_maximized_before_fs:
                self.showMaximized()
            else:
                self.showNormal()

    def exit_fullscreen(self):
        if not self.is_video_fullscreen:
            return

        back_to_pip = self._return_to_pip_after_fs
        self._return_to_pip_after_fs = False

        self._exit_fullscreen_core(restore_window=True)

        if back_to_pip and self.video_mode:
            self.enter_pip()
            return

        self.title_bar.show()
        self.dock_container.show()
        self.list_actions_container.show()
        self._sync_playlist_visibility(adjust_window=False)

        self._has_os_blur, self._has_dwm_corners = set_windows_acrylic_blur(
            int(self.winId()), blur_enabled=True, round_corners=True, glass_mode=self.glass_mode, glass_opacity=self.glass_opacity, color_theme=self.color_theme
        )
        self._recompute_scale(force=True)
        self._refresh_root_glass()

    def _hide_fullscreen_controls(self):
        if not self.is_video_fullscreen:
            return
        if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            return
        if self.is_seeking:
            self._fs_idle_timer.start()
            return
        if self.dock_container.isVisible():
            local_pt = self.dock_container.mapFromGlobal(QCursor.pos())
            if self.dock_container.rect().contains(local_pt):
                self._fs_idle_timer.start()
                return
        self.dock_container.hide()
        self.video_view.btn_fs.hide()
        self.setCursor(Qt.CursorShape.BlankCursor)

    def _reveal_fullscreen_controls(self):
        if not self.is_video_fullscreen:
            return
        self.unsetCursor()
        self._position_fullscreen_dock()
        if not self.dock_container.isVisible():
            self.dock_container.show()
            self.dock_container.raise_()
        if not self.video_view.btn_fs.isVisible():
            self.video_view.btn_fs.show()
            self.video_view.btn_fs.raise_()
        self._fs_idle_timer.start()

    def hit_test_edges(self, pos: QPoint):
        m = self.RESIZE_MARGIN
        w = self.width()
        h = self.height()
        edges = None
        if pos.x() <= m:
            edges = Qt.Edge.LeftEdge
        elif pos.x() >= w - m:
            edges = Qt.Edge.RightEdge
        if pos.y() <= m:
            edges = Qt.Edge.TopEdge if edges is None else (edges | Qt.Edge.TopEdge)
        elif pos.y() >= h - m:
            edges = Qt.Edge.BottomEdge if edges is None else (edges | Qt.Edge.BottomEdge)
        return edges

    def _cursor_for_edges(self, edges):
        left = bool(edges & Qt.Edge.LeftEdge)
        right = bool(edges & Qt.Edge.RightEdge)
        top = bool(edges & Qt.Edge.TopEdge)
        bottom = bool(edges & Qt.Edge.BottomEdge)
        if (left and top) or (right and bottom):
            return Qt.CursorShape.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return Qt.CursorShape.SizeBDiagCursor
        if left or right:
            return Qt.CursorShape.SizeHorCursor
        if top or bottom:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    def eventFilter(self, watched, event):
        if isinstance(watched, QWidget) and watched.window() is self:
            etype = event.type()
            if etype == QEvent.Type.MouseMove:
                if self.is_video_fullscreen:
                    self._reveal_fullscreen_controls()
                else:
                    if self.is_pip_mode:
                        self._reveal_pip_controls()
                    if not self.isMaximized() and event.buttons() == Qt.MouseButton.NoButton:
                        pos = self.mapFromGlobal(event.globalPosition().toPoint())
                        edges = self.hit_test_edges(pos)
                        if edges is not None and not isinstance(watched, (QPushButton, QSlider)):
                            self.setCursor(self._cursor_for_edges(edges))
                        else:
                            self.unsetCursor()
            elif etype == QEvent.Type.MouseButtonPress:
                if (
                    event.button() == Qt.MouseButton.LeftButton
                    and not self.isMaximized()
                    and not self.is_video_fullscreen
                    and not isinstance(watched, (QPushButton, QSlider))
                ):
                    pos = self.mapFromGlobal(event.globalPosition().toPoint())
                    edges = self.hit_test_edges(pos)
                    if edges is not None:
                        wh = self.windowHandle()
                        if wh is not None:
                            wh.startSystemResize(edges)
                            return True
            elif etype == QEvent.Type.MouseButtonRelease:
                if event.button() == Qt.MouseButton.LeftButton and self._is_hold_speed_active:
                    self.video_view.cancel_pointer_interaction()
                    self.end_hold_speed()
            elif etype == QEvent.Type.Leave and watched is self:
                if not self.is_video_fullscreen:
                    self.unsetCursor()
                if self.is_pip_mode:
                    if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                        self._hide_pip_controls(force=True)
        return super().eventFilter(watched, event)

    def _build_ui(self):
        self.window_frame = LiquidGlassRoot()
        self.setCentralWidget(self.window_frame)

        self.main_layout = QVBoxLayout(self.window_frame)

        # 0. Стеклянная шапка окна
        self.title_bar = TitleBarWidget(self, app_icon=self._app_icon)
        self.main_layout.addWidget(self.title_bar)

        # 1. Видеоэкран
        self.video_view = DeckVideoContainer()
        self.video_view.hide()
        self.video_view.clicked.connect(self.on_video_clicked)
        self.video_view.doubleClicked.connect(self.on_video_double_clicked)
        self.video_view.pipRequested.connect(self.toggle_pip)
        self.video_view.wheelVolume.connect(self.change_volume)
        self.video_view.holdSpeedStarted.connect(self.start_hold_speed)
        self.video_view.holdSpeedEnded.connect(self.end_hold_speed)
        self.main_layout.addWidget(self.video_view, 3)

        # 2. Док-панель управления
        self.dock_container = QWidget()
        self.dock_container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.dock_layout = QVBoxLayout(self.dock_container)
        self.dock_layout.setContentsMargins(0, 0, 0, 0)

        self.display_panel = LiquidGlassPanel(variant="card")
        self.display_layout = QVBoxLayout(self.display_panel)

        self.track_label = QLabel("—")
        self.track_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.track_label.setWordWrap(True)
        self.track_label.setObjectName("trackTitle")
        self.display_layout.addWidget(self.track_label)

        self.seek_row = QHBoxLayout()

        self.time_current = QLabel("00:00")
        self.time_current.setObjectName("timeLabel")
        self.time_total = QLabel("00:00")
        self.time_total.setObjectName("timeLabel")
        self.time_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.seek_slider = LiquidGlassSlider(Qt.Orientation.Horizontal)
        self.seek_slider.sliderPressed.connect(self.on_seek_start)
        self.seek_slider.sliderReleased.connect(self.on_seek_end)
        self.seek_slider.sliderMoved.connect(self.on_seek_move)

        self.seek_row.addWidget(self.time_current)
        self.seek_row.addWidget(self.seek_slider, 1)
        self.seek_row.addWidget(self.time_total)
        self.display_layout.addLayout(self.seek_row)

        self.dock_layout.addWidget(self.display_panel)

        # Магнитофонные клавиши: Назад / Play-Pause / Вперёд
        self.transport_row = QHBoxLayout()

        self.btn_prev = LiquidGlassButton(
            "prev",
            variant="deck",
            icon_radius=12.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#8E9F96",
        )
        self.btn_prev.setToolTip("Previous track (Ctrl+Left)")
        self.btn_prev.clicked.connect(self.play_prev)

        self.btn_play = LiquidGlassButton(
            "play",
            variant="play",
            icon_radius=15.0,
            color_idle="#EDF2EF",
            color_hover="#FFFFFF",
            color_pressed="#A5B5AC",
            color_active="#FFFFFF",
        )
        self.btn_play.setToolTip("Play / Pause (Space)")
        self.btn_play.clicked.connect(self.toggle_play)

        self.btn_seek_back = LiquidGlassButton(
            "seek_back",
            variant="deck",
            icon_radius=12.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#8E9F96",
            split_double_click=True,
        )
        self.btn_seek_back.setToolTip("Back 5s · Double-click: -30s (Left Arrow)")
        self.btn_seek_back.singleClicked.connect(lambda: self.seek_relative(-5000))
        self.btn_seek_back.doubleClicked.connect(lambda: self.seek_relative(-30000))

        self.btn_seek_fwd = LiquidGlassButton(
            "seek_fwd",
            variant="deck",
            icon_radius=12.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#8E9F96",
            split_double_click=True,
        )
        self.btn_seek_fwd.setToolTip("Forward 5s · Double-click: +30s (Right Arrow)")
        self.btn_seek_fwd.singleClicked.connect(lambda: self.seek_relative(5000))
        self.btn_seek_fwd.doubleClicked.connect(lambda: self.seek_relative(30000))

        self.btn_next = LiquidGlassButton(
            "next",
            variant="deck",
            icon_radius=12.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#8E9F96",
        )
        self.btn_next.setToolTip("Next track (Ctrl+Right)")
        self.btn_next.clicked.connect(lambda: self.play_next(auto=False))

        self.transport_row.addWidget(self.btn_prev, 1)
        self.transport_row.addWidget(self.btn_seek_back, 1)
        self.transport_row.addWidget(self.btn_play, 2)
        self.transport_row.addWidget(self.btn_seek_fwd, 1)
        self.transport_row.addWidget(self.btn_next, 1)
        self.dock_layout.addLayout(self.transport_row)

        # Два ползунка в стиле верхнего: Скорость (±5%) и Громкость
        self.sliders_row = QHBoxLayout()

        self.speed_capsule = LiquidGlassPanel(variant="capsule")
        self.speed_layout = QHBoxLayout(self.speed_capsule)

        self.btn_speed_icon = LiquidGlassButton(
            "speed",
            variant="flat_icon",
            icon_radius=8.5,
            color_idle="#98A89F",
            color_hover="#FFFFFF",
            color_pressed="#708077",
        )
        self.btn_speed_icon.setToolTip("Reset speed to 100% (0)")
        self.btn_speed_icon.clicked.connect(self.reset_speed)

        self.speed_slider = LiquidGlassSlider(Qt.Orientation.Horizontal, wheel_step=1)
        self.speed_slider.setRange(5, 60)  # 25%..300% in 5% steps
        self.speed_slider.setValue(20)     # 100%
        self.speed_slider.setSingleStep(1)
        self.speed_slider.setPageStep(1)
        self.speed_slider.setToolTip("Playback speed (5% step, scroll or - / +)")
        self.speed_slider.sliderMoved.connect(self.on_speed_slider_moved)

        self.btn_speed_readout = LiquidGlassButton(
            "",
            variant="subtle",
            color_idle="#C6D4CC",
            color_hover="#FFFFFF",
            color_pressed="#8A9C92",
            color_active="#FFFFFF",
            label_text="1× ▾",
        )
        self.btn_speed_readout.setObjectName("speedDropBtn")
        self.btn_speed_readout.setToolTip("Playback speed presets · Scroll for 5% step")
        self.btn_speed_readout.clicked.connect(self.open_speed_picker)
        self.btn_speed_readout.wheelDelta.connect(lambda d: self.change_speed(5 if d > 0 else -5))

        self.speed_layout.addWidget(self.btn_speed_icon)
        self.speed_layout.addWidget(self.speed_slider, 1)
        self.speed_layout.addWidget(self.btn_speed_readout)

        self.volume_capsule = LiquidGlassPanel(variant="capsule")
        self.volume_layout = QHBoxLayout(self.volume_capsule)

        self.btn_vol_icon = LiquidGlassButton(
            "vol_high",
            variant="flat_icon",
            icon_radius=8.5,
            color_idle="#98A89F",
            color_hover="#FFFFFF",
            color_pressed="#708077",
        )
        self.btn_vol_icon.setToolTip("Mute / Unmute (M)")
        self.btn_vol_icon.clicked.connect(self.toggle_mute)

        self.btn_vol_minus = LiquidGlassButton(
            "minus",
            variant="subtle",
            icon_radius=5.4,
            color_idle="#C6D2CB",
            color_hover="#FFFFFF",
            color_pressed="#8A9C92",
        )
        self.btn_vol_minus.setAutoRepeat(True)
        self.btn_vol_minus.setAutoRepeatDelay(320)
        self.btn_vol_minus.setAutoRepeatInterval(75)
        self.btn_vol_minus.setToolTip("Volume -5% (Down)")
        self.btn_vol_minus.clicked.connect(lambda: self.change_volume(-5))

        self.volume_slider = LiquidGlassSlider(Qt.Orientation.Horizontal, wheel_step=5)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setSingleStep(5)
        self.volume_slider.setPageStep(5)
        self.volume_slider.setToolTip("Volume (scroll or Up / Down)")
        self.volume_slider.sliderMoved.connect(self.on_volume_slider_moved)

        self.btn_vol_plus = LiquidGlassButton(
            "plus",
            variant="subtle",
            icon_radius=5.4,
            color_idle="#C6D2CB",
            color_hover="#FFFFFF",
            color_pressed="#8A9C92",
        )
        self.btn_vol_plus.setAutoRepeat(True)
        self.btn_vol_plus.setAutoRepeatDelay(320)
        self.btn_vol_plus.setAutoRepeatInterval(75)
        self.btn_vol_plus.setToolTip("Volume +5% (Up)")
        self.btn_vol_plus.clicked.connect(lambda: self.change_volume(5))

        self.btn_vol_readout = QPushButton("100%")
        self.btn_vol_readout.setObjectName("miniReadout")
        self.btn_vol_readout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_vol_readout.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_vol_readout.setToolTip("Mute / Unmute (M)")
        self.btn_vol_readout.clicked.connect(self.toggle_mute)

        self.volume_layout.addWidget(self.btn_vol_icon)
        self.volume_layout.addWidget(self.btn_vol_minus)
        self.volume_layout.addWidget(self.volume_slider, 1)
        self.volume_layout.addWidget(self.btn_vol_plus)
        self.volume_layout.addWidget(self.btn_vol_readout)

        self.sliders_row.addWidget(self.speed_capsule, 1)
        self.sliders_row.addWidget(self.volume_capsule, 1)
        self.dock_layout.addLayout(self.sliders_row)



        self.main_layout.addWidget(self.dock_container)

        # 3. Очередь треков и видео
        self.playlist = PlaylistWidget(self.add_paths)
        self.playlist.itemDoubleClicked.connect(self.play_item)
        self.main_layout.addWidget(self.playlist, 2)

        # 4. Компактная нижняя панель инструментов
        self.list_actions_container = QWidget()
        self.list_actions_container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.list_actions = QHBoxLayout(self.list_actions_container)
        self.list_actions.setContentsMargins(0, 0, 0, 0)

        self.btn_add = LiquidGlassButton(
            "add",
            variant="add",
            icon_radius=8.5,
            color_idle="#DCE4DF",
            color_hover="#FFFFFF",
            color_pressed="#97A89E",
        )
        self.btn_add.setToolTip("Add audio / video files")
        self.btn_add.clicked.connect(self.open_file_dialog)

        self.btn_toggle_list = LiquidGlassButton(
            "playlist",
            variant="subtle",
            icon_radius=8.0,
            color_idle="#7A8C82",
            color_hover="#FFFFFF",
            color_pressed="#5F7067",
            color_active="#EEF5F1",
        )
        self.btn_toggle_list.setToolTip("Show / Hide playlist (P)")
        self.btn_toggle_list.clicked.connect(self.toggle_playlist)

        self.btn_remove = LiquidGlassButton(
            "remove",
            variant="subtle",
            icon_radius=8.0,
            color_idle="#A3B3AA",
            color_hover="#FFFFFF",
            color_pressed="#76877D",
        )
        self.btn_remove.setToolTip("Remove selected (Delete)")
        self.btn_remove.clicked.connect(self.remove_selected)

        self.btn_clear = LiquidGlassButton(
            "clear",
            variant="subtle",
            icon_radius=8.0,
            color_idle="#A3B3AA",
            color_hover="#FFFFFF",
            color_pressed="#76877D",
        )
        self.btn_clear.setToolTip("Clear playlist")
        self.btn_clear.clicked.connect(self.clear_playlist)

        self.list_actions.addWidget(self.btn_add, 2)
        self.list_actions.addWidget(self.btn_toggle_list, 1)
        self.list_actions.addWidget(self.btn_remove, 1)
        self.list_actions.addWidget(self.btn_clear, 1)
        self.main_layout.addWidget(self.list_actions_container)

        # 5. Пружина для компактного аудиорежима без плейлиста
        self.compact_spacer = QWidget()
        self.compact_spacer.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.compact_spacer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.compact_spacer.hide()
        self.main_layout.addWidget(self.compact_spacer, 1)

        # --- Парящие мини-оверлеи для режима PiP (показываются только при наведении мыши) ---
        self.pip_top_bar = QWidget(self.window_frame)
        self.pip_top_bar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.pip_top_layout = QHBoxLayout(self.pip_top_bar)
        self.pip_top_layout.setContentsMargins(0, 0, 0, 0)
        self.pip_top_layout.setSpacing(6)

        self.pip_btn_corner = LiquidGlassButton(
            "corner_swap",
            variant="overlay",
            icon_radius=6.2,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#93A39A",
        )
        self.pip_btn_corner.setToolTip("Move to next safe corner (Alt+I)")
        self.pip_btn_corner.clicked.connect(self.cycle_pip_corner)

        self.pip_btn_restore = LiquidGlassButton(
            "pip_exit",
            variant="overlay",
            icon_radius=6.5,
            color_idle="#E2EBE6",
            color_hover="#FFFFFF",
            color_pressed="#93A39A",
        )
        self.pip_btn_restore.setToolTip("Return to full player (I / Esc / double-click)")
        self.pip_btn_restore.clicked.connect(self.exit_pip)

        self.pip_btn_fs = LiquidGlassButton(
            "fullscreen",
            variant="overlay",
            icon_radius=6.2,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#93A39A",
        )
        self.pip_btn_fs.setToolTip("Fullscreen (F)")
        self.pip_btn_fs.clicked.connect(self.enter_fullscreen)

        self.pip_btn_close = LiquidGlassButton(
            "win_close",
            variant="overlay",
            icon_radius=6.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#93A39A",
        )
        self.pip_btn_close.setToolTip("Close")
        self.pip_btn_close.clicked.connect(self.close)

        self.pip_top_layout.addWidget(self.pip_btn_corner)
        self.pip_top_layout.addWidget(self.pip_btn_restore)
        self.pip_top_layout.addWidget(self.pip_btn_fs)
        self.pip_top_layout.addWidget(self.pip_btn_close)
        self.pip_top_bar.hide()

        self.pip_bottom_bar = LiquidGlassPanel(variant="card", parent=self.window_frame)
        self.pip_bottom_bar.set_hud_mode(True)
        self.pip_bottom_layout = QVBoxLayout(self.pip_bottom_bar)
        self.pip_bottom_layout.setContentsMargins(10, 6, 10, 7)
        self.pip_bottom_layout.setSpacing(4)

        self.pip_seek_slider = LiquidGlassSlider(Qt.Orientation.Horizontal)
        self.pip_seek_slider.set_hud_mode(True)
        self.pip_seek_slider.sliderPressed.connect(self.on_seek_start)
        self.pip_seek_slider.sliderMoved.connect(self.on_seek_move)
        self.pip_seek_slider.sliderReleased.connect(self.on_pip_seek_end)
        self.pip_bottom_layout.addWidget(self.pip_seek_slider)

        self.pip_ctrl_row = QHBoxLayout()
        self.pip_ctrl_row.setContentsMargins(0, 0, 0, 0)
        self.pip_ctrl_row.setSpacing(6)

        self.pip_btn_prev = LiquidGlassButton(
            "prev",
            variant="deck",
            icon_radius=7.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#8E9F96",
        )
        self.pip_btn_prev.set_hud_mode(True)
        self.pip_btn_prev.setToolTip("Previous track (Ctrl+Left)")
        self.pip_btn_prev.clicked.connect(self.play_prev)

        self.pip_btn_play = LiquidGlassButton(
            "play",
            variant="play",
            icon_radius=8.5,
            color_idle="#EDF2EF",
            color_hover="#FFFFFF",
            color_pressed="#A5B5AC",
            color_active="#FFFFFF",
        )
        self.pip_btn_play.set_hud_mode(True)
        self.pip_btn_play.setToolTip("Play / Pause (Space / click)")
        self.pip_btn_play.clicked.connect(self.toggle_play)

        self.pip_btn_next = LiquidGlassButton(
            "next",
            variant="deck",
            icon_radius=7.0,
            color_idle="#D4DDD8",
            color_hover="#FFFFFF",
            color_pressed="#8E9F96",
        )
        self.pip_btn_next.set_hud_mode(True)
        self.pip_btn_next.setToolTip("Next track (Ctrl+Right)")
        self.pip_btn_next.clicked.connect(lambda: self.play_next(auto=False))

        self.pip_btn_vol_icon = LiquidGlassButton(
            "vol_high",
            variant="flat_icon",
            icon_radius=7.0,
            color_idle="#A8B8AF",
            color_hover="#FFFFFF",
            color_pressed="#76877D",
        )
        self.pip_btn_vol_icon.setToolTip("Mute / Unmute (M)")
        self.pip_btn_vol_icon.clicked.connect(self.toggle_mute)

        self.pip_volume_slider = LiquidGlassSlider(Qt.Orientation.Horizontal, wheel_step=5)
        self.pip_volume_slider.set_hud_mode(True)
        self.pip_volume_slider.setRange(0, 100)
        self.pip_volume_slider.setValue(100)
        self.pip_volume_slider.setSingleStep(5)
        self.pip_volume_slider.setPageStep(5)
        self.pip_volume_slider.setToolTip("Volume (scroll or Up / Down)")
        self.pip_volume_slider.sliderPressed.connect(self.on_pip_volume_start)
        self.pip_volume_slider.sliderMoved.connect(self.on_pip_volume_slider_moved)
        self.pip_volume_slider.sliderReleased.connect(self.on_pip_volume_end)

        self.pip_time_label = QLabel("00:00")
        self.pip_time_label.setObjectName("pipTimeLabel")
        self.pip_time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.pip_ctrl_row.addWidget(self.pip_btn_prev)
        self.pip_ctrl_row.addWidget(self.pip_btn_play)
        self.pip_ctrl_row.addWidget(self.pip_btn_next)
        self.pip_ctrl_row.addStretch(1)
        self.pip_ctrl_row.addWidget(self.pip_btn_vol_icon)
        self.pip_ctrl_row.addWidget(self.pip_volume_slider, 1)
        self.pip_ctrl_row.addWidget(self.pip_time_label)
        self.pip_bottom_layout.addLayout(self.pip_ctrl_row)
        self.pip_bottom_bar.hide()

        # Плавающий OSD-индикатор поверх всего окна
        self.osd = GlassOsdBadge(self.window_frame)

    def _is_compact_audio(self) -> bool:
        return (
            (not self.video_mode)
            and (not self.audio_playlist_visible)
            and (not self.is_video_fullscreen)
            and (not self.is_pip_mode)
        )

    def _recompute_scale(self, force: bool = False):
        if self.is_pip_mode:
            pip_s = max(0.72, min(1.05, self.width() / 380.0))
            self.osd.apply_scale(pip_s)
            self._position_pip_overlays()
            return

        if self.is_video_fullscreen:
            raw_scale = min(self.width() / 1280.0, self.height() / 720.0)
            clamped = max(0.84, min(1.08, raw_scale * 0.90))
        elif self._is_compact_audio():
            raw_scale = min(self.width() / self.BASE_WIDTH, self.height() / 275.0)
            clamped = max(0.60, min(1.80, raw_scale))
        else:
            raw_scale = min(self.width() / self.BASE_WIDTH, self.height() / self.BASE_HEIGHT)
            clamped = max(0.60, min(2.20, raw_scale))

        quantized = round(clamped * 40.0) / 40.0
        if force or abs(quantized - self._current_scale) >= 0.024:
            self._apply_scale(quantized)
        elif self.is_video_fullscreen:
            self._position_fullscreen_dock()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._recompute_scale(force=False)
        if self.is_video_fullscreen:
            self._position_fullscreen_dock()
        elif self.is_pip_mode:
            if not self._applying_pip_geo:
                self._pip_geometry = self.geometry()
                self._pip_user_positioned = True
            self._position_pip_overlays()
        if self.osd.isVisible():
            self.osd._recenter()

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.is_pip_mode and not self._applying_pip_geo:
            self._pip_geometry = self.geometry()
            self._pip_user_positioned = True

    def _apply_scale(self, s: float):
        self._current_scale = s
        compact = self._is_compact_audio() or s <= 0.78

        if self.is_video_fullscreen or self.is_pip_mode:
            self.main_layout.setContentsMargins(0, 0, 0, 0)
            self.main_layout.setSpacing(0)
            self.dock_layout.setContentsMargins(0, 0, 0, 0)
        else:
            m = max(9, round((13 if compact else 16) * s))
            mt = max(7, round((9 if compact else 11) * s))
            sp = max(6, round((8 if compact else 11) * s))
            self.main_layout.setContentsMargins(m, mt, m, m)
            self.main_layout.setSpacing(sp)
            self.dock_layout.setContentsMargins(0, 0, 0, 0)

        dock_sp = max(6, round((8 if (self.is_video_fullscreen or compact) else 10) * s))
        self.dock_layout.setSpacing(dock_sp)

        self.title_bar.apply_scale(s)
        self.video_view.apply_scale(s)
        self.osd.apply_scale(s)
        self._refresh_root_glass()

        dp_h = max(10, round(14 * s))
        dp_v = max(7, round((9 if (self.is_video_fullscreen or compact) else 11) * s))
        self.display_layout.setContentsMargins(dp_h, dp_v, dp_h, dp_v)
        self.display_layout.setSpacing(max(4, round(7 * s)))
        self.seek_row.setSpacing(max(6, round(10 * s)))

        panel_r = max(8.0, 13.0 * s)
        key_r = max(6.5, 10.0 * s)
        self.display_panel.set_corner_radius(panel_r)

        self.transport_row.setSpacing(max(6, round(10 * s)))
        if self.is_video_fullscreen:
            transport_h = max(36, round(44 * s))
        elif compact:
            transport_h = max(36, round(48 * s))
        else:
            transport_h = max(38, round(54 * s))
        for btn in (self.btn_prev, self.btn_seek_back, self.btn_play, self.btn_seek_fwd, self.btn_next):
            btn.setFixedHeight(transport_h)
            btn.set_corner_radius(key_r)

        nav_ir = max(6.8, (9.8 if (self.is_video_fullscreen or compact) else 11.2) * s)
        seek_ir = max(7.4, (10.8 if (self.is_video_fullscreen or compact) else 12.2) * s)
        self.btn_prev.set_icon_radius(nav_ir)
        self.btn_seek_back.set_icon_radius(seek_ir)
        self.btn_play.set_icon_radius(max(8.5, (12.0 if (self.is_video_fullscreen or compact) else 14.0) * s))
        self.btn_seek_fwd.set_icon_radius(seek_ir)
        self.btn_next.set_icon_radius(nav_ir)

        for sl in (self.seek_slider, self.speed_slider, self.volume_slider):
            sl.apply_scale(s)

        self.sliders_row.setSpacing(max(6, round(9 * s)))
        capsule_h = max(30, round((36 if (self.is_video_fullscreen or compact) else 40) * s))
        cap_ph = max(6, round(9 * s))
        cap_sp = max(3, round(5 * s))
        icon_btn_s = max(16, round(21 * s))
        icon_ir = max(5.2, 7.5 * s)
        step_btn_s = max(18, min(capsule_h - 8, round(23 * s)))
        step_ir = max(4.2, 5.4 * s)
        readout_w = max(30, round(39 * s))

        self.speed_capsule.setFixedHeight(capsule_h)
        self.speed_capsule.set_corner_radius(capsule_h / 2.0)
        self.speed_layout.setContentsMargins(cap_ph + 2, 0, cap_ph + 2, 0)
        self.speed_layout.setSpacing(max(4, round(6 * s)))
        self.btn_speed_icon.setFixedSize(icon_btn_s, icon_btn_s)
        self.btn_speed_icon.set_icon_radius(icon_ir)
        drop_h = max(20, min(capsule_h - 8, round(26 * s)))
        drop_w = max(48, round(58 * s))
        self.btn_speed_readout.setFixedSize(drop_w, drop_h)
        self.btn_speed_readout.set_corner_radius(drop_h / 2.0)
        self.btn_speed_readout.set_label_font_size(max(10, round(11.5 * s)))

        self.volume_capsule.setFixedHeight(capsule_h)
        self.volume_capsule.set_corner_radius(capsule_h / 2.0)
        self.volume_layout.setContentsMargins(cap_ph, 0, cap_ph, 0)
        self.volume_layout.setSpacing(cap_sp)
        self.btn_vol_icon.setFixedSize(icon_btn_s, icon_btn_s)
        self.btn_vol_icon.set_icon_radius(icon_ir)
        for sbtn in (self.btn_vol_minus, self.btn_vol_plus):
            sbtn.setFixedSize(step_btn_s, step_btn_s)
            sbtn.set_corner_radius(step_btn_s / 2.0)
            sbtn.set_icon_radius(step_ir)
        self.btn_vol_readout.setFixedWidth(readout_w)

        self.list_actions.setSpacing(max(5, round(8 * s)))
        action_h = max(24, round((29 if compact else 33) * s))
        action_r = max(5.5, 8.0 * s)
        action_ir = max(5.5, (7.6 if compact else 8.4) * s)
        for btn in (self.btn_add, self.btn_toggle_list, self.btn_remove, self.btn_clear):
            btn.setFixedHeight(action_h)
            btn.set_corner_radius(action_r)
            btn.set_icon_radius(action_ir)

        font_base = max(11, round(14.5 * s))
        font_bar = max(10, round(13 * s))
        font_title = max(12, round((15.0 if (self.is_video_fullscreen or compact) else 17.0) * s))
        font_time = max(10, round(12.5 * s))
        time_min_w = max(34, round(44 * s))
        font_mini = max(10, round(12.0 * s))
        font_list = max(11, round(14.0 * s))

        list_r = max(7, round(11 * s))
        item_r = max(5, round(7 * s))
        item_pv = max(5, round(9 * s))
        item_ph = max(8, round(12 * s))
        list_pad = max(4, round(5 * s))

        sb_w = max(7, round(9.0 * s))
        sb_r = sb_w // 2
        sb_min_h = max(20, round(26 * s))

        th = _get_theme(self.color_theme)
        gf = _glass_surface_factor(self.glass_mode, self.glass_opacity)
        list_bg_a = max(12, min(220, round(148 * gf)))
        list_rim_a = 86 if self.glass_mode in ("liquid", "clear") else (60 if self.glass_mode == "frosted" else 48)
        d_r, d_g, d_b = th["deep"]
        a_r, a_g, a_b = th["accent"]
        s_r, s_g, s_b = th["surface"]
        text_muted = th["text_muted"]
        text_title = th["text_title"]

        self.setStyleSheet(f"""
            QMainWindow {{
                background: transparent;
            }}
            QWidget {{
                background: transparent;
                color: #D8E0DC;
                font-family: "Segoe UI", "Ubuntu", sans-serif;
                font-size: {font_base}px;
            }}
            QFrame#brandBox {{
                background: transparent;
                border: none;
            }}
            QLabel#titleText {{
                background: transparent;
                font-family: "Cascadia Mono", "Consolas", "Segoe UI", sans-serif;
                font-size: {font_bar}px;
                font-weight: 600;
                letter-spacing: 2.5px;
                color: {text_muted};
            }}
            QLabel#titleText[hovered="true"] {{
                color: #FFFFFF;
            }}
            QLabel#trackTitle {{
                background: transparent;
                font-size: {font_title}px;
                font-weight: 600;
                color: #F2F6F4;
                padding: 1px 4px;
            }}
            QLabel#timeLabel {{
                background: transparent;
                font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
                font-size: {font_time}px;
                color: {text_muted};
                min-width: {time_min_w}px;
            }}
            QLabel#pipTimeLabel {{
                background: transparent;
                font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
                font-size: 11px;
                font-weight: 600;
                color: #D2DCD6;
            }}
            QPushButton#miniReadout {{
                background: transparent;
                border: none;
                text-align: right;
                font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
                font-size: {font_mini}px;
                font-weight: 600;
                color: {text_muted};
                padding: 0px;
            }}
            QPushButton#miniReadout:hover {{
                color: #FFFFFF;
            }}
            QPushButton#miniReadout[modified="true"] {{
                color: #FFFFFF;
            }}
            QListWidget {{
                background-color: rgba({d_r}, {d_g}, {d_b}, {list_bg_a});
                border: 1px solid rgba(255, 255, 255, {list_rim_a});
                border-radius: {list_r}px;
                padding: {list_pad}px;
                font-size: {font_list}px;
                outline: none;
            }}
            QListWidget::item {{
                padding: {item_pv}px {item_ph}px;
                border-radius: {item_r}px;
                margin-bottom: 2px;
                color: #C4CECA;
                background: transparent;
            }}
            QListWidget::item:hover {{
                background-color: rgba(255, 255, 255, 18);
                color: #FFFFFF;
            }}
            QListWidget::item:selected {{
                background-color: rgba({a_r}, {a_g}, {a_b}, 152);
                border: 1px solid rgba(255, 255, 255, 76);
                color: #FFFFFF;
            }}
            QScrollBar:vertical {{
                background: rgba(0, 0, 0, 44);
                width: {sb_w}px;
                margin: 4px 2px 4px 2px;
                border-radius: {sb_r}px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(255, 255, 255, 52);
                min-height: {sb_min_h}px;
                border-radius: {sb_r}px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: rgba(255, 255, 255, 92);
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
            QToolTip {{
                background-color: rgba({s_r}, {s_g}, {s_b}, 240);
                color: #F2F6F4;
                border: 1px solid rgba(255, 255, 255, 76);
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 12px;
            }}
        """)

        self.playlist.scheduleDelayedItemsLayout()
        if self.is_video_fullscreen:
            self._position_fullscreen_dock()

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_Space), self).activated.connect(self.toggle_play)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self).activated.connect(self.play_selected)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self).activated.connect(self.play_selected)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self).activated.connect(self.remove_selected)

        # Скорость ±5%
        QShortcut(QKeySequence(Qt.Key.Key_Plus), self).activated.connect(lambda: self.change_speed(5))
        QShortcut(QKeySequence(Qt.Key.Key_Equal), self).activated.connect(lambda: self.change_speed(5))
        QShortcut(QKeySequence(Qt.Key.Key_BracketRight), self).activated.connect(lambda: self.change_speed(5))
        QShortcut(QKeySequence(Qt.Key.Key_Minus), self).activated.connect(lambda: self.change_speed(-5))
        QShortcut(QKeySequence(Qt.Key.Key_BracketLeft), self).activated.connect(lambda: self.change_speed(-5))
        QShortcut(QKeySequence(Qt.Key.Key_0), self).activated.connect(self.reset_speed)
        QShortcut(QKeySequence(Qt.Key.Key_Backspace), self).activated.connect(self.reset_speed)

        # Перемотка и треки (в стиле MPC-HC)
        QShortcut(QKeySequence(Qt.Key.Key_Left), self).activated.connect(lambda: self.seek_relative(-5000))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self).activated.connect(lambda: self.seek_relative(5000))
        QShortcut(QKeySequence("Shift+Left"), self).activated.connect(lambda: self.seek_relative(-30000))
        QShortcut(QKeySequence("Shift+Right"), self).activated.connect(lambda: self.seek_relative(30000))
        QShortcut(QKeySequence("Ctrl+Left"), self).activated.connect(self.play_prev)
        QShortcut(QKeySequence("Ctrl+Right"), self).activated.connect(lambda: self.play_next(auto=False))

        # Громкость, Mute, Мини-окно PiP, Полный экран, Дорожки, Плейлист, Лог ошибок
        QShortcut(QKeySequence(Qt.Key.Key_Up), self).activated.connect(lambda: self.change_volume(5))
        QShortcut(QKeySequence(Qt.Key.Key_Down), self).activated.connect(lambda: self.change_volume(-5))
        QShortcut(QKeySequence(Qt.Key.Key_M), self).activated.connect(self.toggle_mute)
        QShortcut(QKeySequence(Qt.Key.Key_I), self).activated.connect(self.toggle_pip)
        QShortcut(QKeySequence("Ctrl+I"), self).activated.connect(self.toggle_auto_pip)
        QShortcut(QKeySequence("Alt+I"), self).activated.connect(self.cycle_pip_corner)
        QShortcut(QKeySequence(Qt.Key.Key_G), self).activated.connect(self.cycle_glass_mode)
        QShortcut(QKeySequence(Qt.Key.Key_T), self).activated.connect(lambda: self.cycle_color_theme(1))
        QShortcut(QKeySequence("Shift+T"), self).activated.connect(lambda: self.cycle_color_theme(-1))
        QShortcut(QKeySequence("Ctrl+Up"), self).activated.connect(lambda: self.change_glass_opacity(5))
        QShortcut(QKeySequence("Ctrl+Down"), self).activated.connect(lambda: self.change_glass_opacity(-5))
        QShortcut(QKeySequence(Qt.Key.Key_F), self).activated.connect(self.toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key.Key_F11), self).activated.connect(self.toggle_fullscreen)
        QShortcut(QKeySequence("Alt+Return"), self).activated.connect(self.toggle_fullscreen)
        QShortcut(QKeySequence("Alt+Enter"), self).activated.connect(self.toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.on_escape_pressed)
        QShortcut(QKeySequence(Qt.Key.Key_P), self).activated.connect(self.toggle_playlist)
        QShortcut(QKeySequence(Qt.Key.Key_A), self).activated.connect(self.cycle_audio_track)
        QShortcut(QKeySequence(Qt.Key.Key_S), self).activated.connect(self.cycle_subtitle_track)
        QShortcut(QKeySequence(Qt.Key.Key_Home), self).activated.connect(self.restart_from_beginning)
        QShortcut(QKeySequence(Qt.Key.Key_R), self).activated.connect(self.restart_from_beginning)
        QShortcut(QKeySequence(Qt.Key.Key_L), self).activated.connect(self.open_error_log)
        QShortcut(QKeySequence(Qt.Key.Key_F1), self).activated.connect(self.open_about_dialog)
        QShortcut(QKeySequence(Qt.Key.Key_F12), self).activated.connect(self.open_error_log)

    def open_error_log(self):
        try:
            if not os.path.exists(LOG_PATH):
                log_event("INFO", "Log file created on user request.")
            if sys.platform == "win32":
                os.startfile(LOG_PATH)
            else:
                subprocess.Popen(["xdg-open", LOG_PATH])
            self.osd.show_message("LOG OPENED")
        except Exception as exc:
            log_event("ERROR", f"Failed to open log file: {exc}")

    def _repolish(self, widget: QWidget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    # --- Drag & Drop ---
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.add_paths(paths)
            event.acceptProposedAction()

    # --- Работа со списком ---
    def open_file_dialog(self):
        media_glob = " ".join(f"*{ext}" for ext in sorted(MEDIA_EXTENSIONS))
        audio_glob = " ".join(f"*{ext}" for ext in sorted(AUDIO_EXTENSIONS))
        video_glob = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(
            self,
            f"{APP_NAME} — Media Files",
            "",
            f"Media ({media_glob});;Video ({video_glob});;Audio ({audio_glob});;All (*)",
        )
        if files:
            self.add_paths(files)

    def add_paths(self, paths: List[str], auto_play: bool = True) -> int:
        added = 0
        first_new_item: Optional[QListWidgetItem] = None
        for path in paths:
            if os.path.isdir(path):
                for entry in sorted(os.listdir(path)):
                    full = os.path.join(path, entry)
                    if os.path.isfile(full) and os.path.splitext(full)[1].lower() in MEDIA_EXTENSIONS:
                        item = self._append_track(full)
                        if first_new_item is None:
                            first_new_item = item
                        added += 1
            elif os.path.isfile(path) and os.path.splitext(path)[1].lower() in MEDIA_EXTENSIONS:
                item = self._append_track(path)
                if first_new_item is None:
                    first_new_item = item
                added += 1

        if added > 0 and self.playlist.count() > 0:
            if auto_play and self.is_pip_mode and first_new_item is not None and bool(first_new_item.data(TRACK_IS_VIDEO_ROLE)):
                self.play_item(first_new_item)
            elif self.current_item is None:
                self.playlist.setCurrentRow(0)
                if auto_play and added == 1 and first_new_item is not None and bool(first_new_item.data(TRACK_IS_VIDEO_ROLE)):
                    self.play_item(first_new_item)
        return added

    def _append_track(self, file_path: str) -> QListWidgetItem:
        name = os.path.basename(file_path)
        ext = os.path.splitext(file_path)[1].lower()
        is_video = ext in VIDEO_EXTENSIONS
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, file_path)
        item.setData(TRACK_NAME_ROLE, name)
        item.setData(TRACK_IS_VIDEO_ROLE, is_video)
        self.playlist.addItem(item)
        return item

    def _sync_playlist_visibility(self, adjust_window: bool = False):
        visible = self.video_playlist_visible if self.video_mode else self.audio_playlist_visible
        if not self.is_video_fullscreen and not self.is_pip_mode:
            self.playlist.setVisible(visible)
            self.compact_spacer.setVisible((not self.video_mode) and (not visible))

        self.btn_toggle_list.setProperty("active", visible)
        self.btn_toggle_list.setToolTip("Hide playlist (P)" if visible else "Show playlist (P)")
        self.btn_toggle_list.update()

        if (
            adjust_window
            and not self.video_mode
            and not self.isMaximized()
            and not self.is_video_fullscreen
            and not self.is_pip_mode
        ):
            if not visible:
                self._audio_height_with_playlist = self.height()
                self._recompute_scale(force=True)
                self.compact_spacer.hide()
                self.main_layout.activate()
                exact_h = max(self.minimumHeight(), self.window_frame.sizeHint().height())
                self.compact_spacer.show()
                self.resize(self.width(), exact_h)
            elif self._audio_height_with_playlist is not None:
                self.resize(self.width(), max(self._audio_height_with_playlist, int(self.BASE_HEIGHT)))
                self._audio_height_with_playlist = None
                self._recompute_scale(force=True)

    def toggle_playlist(self):
        if self.is_video_fullscreen or self.is_pip_mode:
            return
        if self.video_mode:
            self.video_playlist_visible = not self.video_playlist_visible
            self._sync_playlist_visibility(adjust_window=False)
            QTimer.singleShot(0, self.video_view._sync_video_size)
        else:
            self.audio_playlist_visible = not self.audio_playlist_visible
            self._sync_playlist_visibility(adjust_window=True)

    def _ensure_video_output(self):
        if not self._video_output_attached:
            v_item = self.video_view.ensure_video_item()
            self.player.setVideoOutput(v_item)
            self._video_output_attached = True

    def _set_video_mode(self, enabled: bool):
        if self.video_mode == enabled:
            return
        self.video_mode = enabled
        if enabled:
            if self.is_audio_pinned:
                self.is_audio_pinned = False
                set_window_topmost(self, False)
                self.title_bar.btn_pip.setProperty("active", False)
                self.title_bar.btn_pip.update()

            self._ensure_video_output()
            self.video_view.show()
            self._sync_playlist_visibility(adjust_window=False)
            if not self.isMaximized() and not self.is_video_fullscreen and not self.is_pip_mode:
                if self.width() < 780 or self.height() < 600:
                    self._normal_geo_before_video = self.size()
                    self.resize(max(self.width(), 860), max(self.height(), 640))
            QTimer.singleShot(0, self.video_view._sync_video_size)
        else:
            if self.is_video_fullscreen:
                self.exit_fullscreen()
            if self.is_pip_mode:
                self.exit_pip()
            self.video_view.hide()
            self._sync_playlist_visibility(adjust_window=False)
            if self._normal_geo_before_video is not None and not self.isMaximized():
                self.resize(self._normal_geo_before_video)
                self._normal_geo_before_video = None
        self._update_power_keep_awake()

    def remove_selected(self):
        item = self.playlist.currentItem()
        if not item:
            return
        if item is self.current_item:
            self._play_req_id += 1
            self._save_current_position()
            self._pending_resume_pos = None
            self._pending_resume_path = None
            self._cancel_transcode()
            self.player.stop()
            self.player.setSource(QUrl())
            self.current_item = None
            self._active_source_path = None
            self.track_label.setText("—")
            self.seek_slider.setValue(0)
            self.pip_seek_slider.setValue(0)
            self.time_current.setText("00:00")
            self.time_total.setText("00:00")
            self.pip_time_label.setText("00:00")
            self._set_video_mode(False)
        row = self.playlist.row(item)
        self.playlist.takeItem(row)

    def clear_playlist(self):
        self._play_req_id += 1
        self._save_current_position()
        self._pending_resume_pos = None
        self._pending_resume_path = None
        self._cancel_transcode()
        self.player.stop()
        self.player.setSource(QUrl())
        self.current_item = None
        self._active_source_path = None
        self.playlist.clear()
        self.track_label.setText("—")
        self.seek_slider.setValue(0)
        self.pip_seek_slider.setValue(0)
        self.time_current.setText("00:00")
        self.time_total.setText("00:00")
        self.pip_time_label.setText("00:00")
        self._set_video_mode(False)

    # --- Автоматический кодек-фолбэк через полный FFmpeg ---
    def _cancel_transcode(self):
        if self._transcode_worker is not None:
            if self._transcode_worker.isRunning():
                self._transcode_worker.cancel()
                self._transcode_worker.wait(500)
            self._transcode_worker = None

    def _start_ffmpeg_fallback(self, src_path: str, is_video: bool, reason: str):
        if not self.ffmpeg_exe:
            log_event("ERROR", f"Codec fallback unavailable (no ffmpeg) for {src_path}: {reason}")
            self.osd.show_message("CODEC ERR — PRESS L", 2600)
            return

        if src_path in self._transcode_cache and os.path.exists(self._transcode_cache[src_path]):
            cached = self._transcode_cache[src_path]
            self.player.stop()
            self.player.setSource(QUrl.fromLocalFile(cached))
            self.player.play()
            return

        if src_path in self._transcode_attempted:
            log_event("ERROR", f"Playback failed even after FFmpeg fallback for {src_path}: {reason}")
            self.osd.show_message("ERR — PRESS L FOR LOG", 2600)
            return

        self._transcode_attempted.add(src_path)
        self._cancel_transcode()
        os.makedirs(self._cache_dir, exist_ok=True)
        digest = hashlib.md5(src_path.encode("utf-8", errors="ignore")).hexdigest()[:12]
        out_ext = ".mp4" if is_video else ".wav"
        dst_path = os.path.join(self._cache_dir, f"01gate_{digest}{out_ext}")

        log_event("INFO", f"Invoking FFmpeg codec fallback for '{src_path}' (reason: {reason})")
        self.osd.show_message("DECODING CODEC...", duration_ms=0)
        self.player.stop()

        worker = CodecTranscodeWorker(self.ffmpeg_exe, src_path, dst_path, is_video, self)
        worker.finished_ok.connect(self._on_transcode_ok)
        worker.finished_err.connect(self._on_transcode_err)
        self._transcode_worker = worker
        worker.start()

    def _on_transcode_ok(self, original_path: str, converted_path: str):
        self._transcode_cache[original_path] = converted_path
        log_event("INFO", f"FFmpeg codec conversion succeeded: {original_path} -> {converted_path}")
        if self._active_source_path == original_path:
            self.osd.show_message("CODEC READY", 1100)
            self.player.setSource(QUrl.fromLocalFile(converted_path))
            self.player.play()

    def _on_transcode_err(self, original_path: str, err_text: str):
        log_event("ERROR", f"FFmpeg codec conversion failed for '{original_path}': {err_text}")
        if self._active_source_path == original_path:
            self.track_label.setText("ERR: unsupported format (press L for log)")
            self.osd.show_message("ERR — PRESS L FOR LOG", 2600)

    # --- Воспроизведение ---
    def _highlight_item(self, item: Optional[QListWidgetItem]):
        if self.current_item is not None and self.playlist.row(self.current_item) != -1:
            base_name = self.current_item.data(TRACK_NAME_ROLE) or self.current_item.text()
            self.current_item.setText(base_name)
            font = self.current_item.font()
            font.setBold(False)
            self.current_item.setFont(font)
            self.current_item.setForeground(QColor("#BDC9C2"))

        self.current_item = item

        if item is not None:
            base_name = item.data(TRACK_NAME_ROLE) or item.text()
            item.setText(f"▸  {base_name}")
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            item.setForeground(QColor("#FFFFFF"))
            self.playlist.setCurrentItem(item)

    def play_selected(self):
        item = self.playlist.currentItem()
        if item is not None:
            self.play_item(item)

    def restart_from_beginning(self):
        if not self._active_source_path:
            return
        self.resume_store.clear_position(self._active_source_path)
        self._last_known_pos = 0
        self.seek_slider.setValue(0)
        self.pip_seek_slider.setValue(0)
        self.time_current.setText("00:00")
        self.pip_time_label.setText("00:00")
        self._perform_clean_seek(0)
        self.osd.show_message("START  00:00", 1200)

    def _try_apply_pending_resume(self):
        pos = self._pending_resume_pos
        target_path = self._pending_resume_path
        if pos is None or target_path != self._active_source_path:
            return

        dur = self.player.duration()
        if dur <= 0:
            return

        # Ждём, пока FFmpeg реально разрешит перемотку (иначе Qt6 тихо игнорирует setPosition!)
        status = self.player.mediaStatus()
        is_ready = status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia)
        if not self.player.isSeekable() and not is_ready:
            return

        self._pending_resume_pos = None
        self._pending_resume_path = None
        if pos >= dur - 5000:
            self.resume_store.clear_position(target_path)
            self._silence_and_settle_fade_in(50, 60)
            return

        # Держим звук в тишине на момент прыжка, затем проверяем, что позиция реально встала
        self._fade_gain = 0.0
        self._sync_audio_output()
        self.player.setPosition(pos)
        self._last_known_pos = pos
        self._last_known_dur = dur
        self.seek_slider.setValue(pos)
        self.pip_seek_slider.setValue(pos)
        t_str = format_time(pos)
        self.time_current.setText(t_str)
        self.pip_time_label.setText(t_str)
        self.osd.show_message(f"RESUME  {t_str}", 1800)

        self._resume_verify_pos = pos
        self._resume_verify_path = target_path
        self._resume_verify_attempts = 0
        self._resume_verify_timer.start(110)

    def _verify_pending_resume(self):
        target_pos = self._resume_verify_pos
        target_path = self._resume_verify_path
        if target_pos is None or target_path != self._active_source_path:
            return

        cur = self.player.position()
        if abs(cur - target_pos) <= 5000:
            self._resume_verify_pos = None
            self._resume_verify_path = None
            self._silence_and_settle_fade_in(35, 65)
            return

        self._resume_verify_attempts += 1
        if self._resume_verify_attempts <= 6:
            self.player.setPosition(target_pos)
            self._resume_verify_timer.start(130)
        else:
            self._resume_verify_pos = None
            self._resume_verify_path = None
            self._silence_and_settle_fade_in(35, 65)

    def _begin_playback(self, req_id: int, play_path: str):
        if req_id != self._play_req_id:
            return
        if not os.path.exists(play_path):
            return
        if self.video_mode:
            self.video_view._sync_video_size()
        self._fade_gain = 0.0
        self._sync_audio_output()
        self.player.setSource(QUrl.fromLocalFile(play_path))
        self.player.play()
        # Если файл не ждёт resume — плавно поднимаем звук после короткой стабилизации буфера
        if self._pending_resume_pos is None:
            self._silence_and_settle_fade_in(70, 65)

    def _finish_play_item_switch(
        self,
        req_id: int,
        path: str,
        is_video: bool,
        base_name: str,
        item: QListWidgetItem,
        was_active: bool,
        prev_was_video: bool,
    ):
        if req_id != self._play_req_id:
            return

        # Полная остановка происходит уже в тишине — без щелчков и похрустываний
        self._fade_gain = 0.0
        self._sync_audio_output()
        self.player.stop()

        if was_active and (prev_was_video != is_video):
            self.player.setSource(QUrl())

        self._active_source_path = path
        self._active_is_video = is_video
        self._last_known_pos = 0
        self._last_known_dur = 0
        self._resume_verify_timer.stop()
        self._resume_verify_pos = None
        self._resume_verify_path = None
        self._pending_key_seek_pos = None
        self._key_seek_timer.stop()

        saved_pos = self.resume_store.get_saved_position(path)
        self._pending_resume_pos = saved_pos
        self._pending_resume_path = path if saved_pos is not None else None

        self._highlight_item(item)
        self.track_label.setText(base_name)
        self._set_video_mode(is_video)

        ext = os.path.splitext(path)[1].lower()
        if path in self._transcode_cache and os.path.exists(self._transcode_cache[path]):
            play_path = self._transcode_cache[path]
        elif ext in PREFER_FFMPEG_EXTENSIONS and self.ffmpeg_exe:
            self._start_ffmpeg_fallback(path, is_video, f"pre-decode {ext}")
            return
        else:
            play_path = path

        delay_ms = 25 if (was_active and is_video and not prev_was_video) else 0
        QTimer.singleShot(delay_ms, lambda rid=req_id, p=play_path: self._begin_playback(rid, p))

    def play_item(self, item: QListWidgetItem):
        path = item.data(Qt.ItemDataRole.UserRole)
        if not path or not os.path.exists(path):
            log_event("ERROR", f"File not found: {path}")
            self.osd.show_message("FILE NOT FOUND", 1800)
            return

        # 1. Сохраняем позицию предыдущего файла ДО любых изменений
        self.end_hold_speed()
        self._save_current_position(force=True)
        self._cancel_transcode()
        self._play_req_id += 1
        req_id = self._play_req_id

        was_active = self.player.playbackState() != QMediaPlayer.PlaybackState.StoppedState
        prev_was_video = self._active_is_video
        base_name = item.data(TRACK_NAME_ROLE) or os.path.basename(path)
        is_video = bool(item.data(TRACK_IS_VIDEO_ROLE))

        do_switch = lambda: self._finish_play_item_switch(
            req_id, path, is_video, base_name, item, was_active, prev_was_video
        )

        # Если звук сейчас играет — мягко убираем громкость за 24 мс перед остановкой, чтобы не было хруста
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState and self._fade_gain > 0.05 and not self.is_muted:
            self._start_audio_fade(0.0, 24, on_done=do_switch)
        else:
            do_switch()

    def toggle_play(self):
        state = self.player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._save_current_position(force=True)
            if self._fade_gain > 0.05 and not self.is_muted:
                self._start_audio_fade(0.0, 24, on_done=self.player.pause)
            else:
                self.player.pause()
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self._fade_gain = 0.0
            self._sync_audio_output()
            self.player.setPlaybackRate(self.speed_percent / 100.0)
            self.player.play()
            self._start_audio_fade(1.0, 50)
        else:
            if self.playlist.count() == 0:
                return
            item = self.playlist.currentItem() or self.playlist.item(0)
            self.play_item(item)

    def play_next(self, auto: bool = False):
        count = self.playlist.count()
        if count == 0:
            return

        current_row = self.playlist.row(self.current_item) if self.current_item else -1
        next_row = current_row + 1

        if next_row >= count:
            if auto:
                return
            next_row = 0

        self.play_item(self.playlist.item(next_row))

    def play_prev(self):
        count = self.playlist.count()
        if count == 0:
            return

        current_row = self.playlist.row(self.current_item) if self.current_item else 0
        prev_row = (current_row - 1) % count
        self.play_item(self.playlist.item(prev_row))

    def _perform_clean_seek(self, target_pos: int):
        self._pending_resume_pos = None
        self._pending_resume_path = None
        self._resume_verify_timer.stop()
        self._resume_verify_pos = None
        self._resume_verify_path = None

        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

        def _do_jump():
            self._last_known_pos = target_pos
            self.player.setPosition(target_pos)
            self._save_current_position(override_pos=target_pos, force=True, allow_clear_start=True)
            if is_playing:
                self._silence_and_settle_fade_in(65, 60)
            else:
                self._fade_gain = 1.0
                self._sync_audio_output()

        if is_playing and self._fade_gain > 0.05 and not self.is_muted:
            self._start_audio_fade(0.0, 20, on_done=_do_jump)
        else:
            _do_jump()

    def _flush_key_seek(self):
        target = self._pending_key_seek_pos
        self._pending_key_seek_pos = None
        if target is None:
            return
        self._perform_clean_seek(target)

    def seek_relative(self, delta_ms: int):
        duration = self.player.duration()
        if duration <= 0:
            return
        base_pos = self._pending_key_seek_pos if self._pending_key_seek_pos is not None else self.player.position()
        new_pos = max(0, min(duration, base_pos + delta_ms))
        self._pending_key_seek_pos = new_pos

        # Сразу мягко приглушаем звук и обновляем ползунок; при серии нажатий перемотка схлопнется в один чистый прыжок
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState and self._fade_gain > 0.05 and not self.is_muted:
            self._start_audio_fade(0.0, 18)

        self.seek_slider.setValue(new_pos)
        self.pip_seek_slider.setValue(new_pos)
        t_str = format_time(new_pos)
        self.time_current.setText(t_str)
        self.pip_time_label.setText(t_str)
        sign = "+" if delta_ms > 0 else "−"
        self.osd.show_message(f"{sign}{abs(delta_ms) // 1000}s   {t_str}")
        self._key_seek_timer.start()

    # --- Speed (dropdown presets + 5% slider + hold LMB for 2x) ---
    def _format_speed_label(self, pct: int) -> str:
        return f"{pct / 100.0:g}× ▾"

    def _update_speed_readout(self, pct: int):
        self.btn_speed_readout.label_text = self._format_speed_label(pct)
        self.btn_speed_readout.setProperty("active", pct != 100)
        self.btn_speed_readout.update()

    def open_speed_picker(self):
        self._auto_pip_timer.stop()
        dlg = SpeedControlPopup(self, self.color_theme, self.speed_percent)
        anchor = self.btn_speed_readout.mapToGlobal(QPoint(0, 0))
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        x = max(avail.left() + 8, min(avail.right() - dlg.width() - 8, anchor.x() + self.btn_speed_readout.width() - dlg.width()))
        # Prefer opening cleanly above the capsule so it never covers controls below
        y_above = anchor.y() - dlg.height() - 6
        y = y_above if y_above >= avail.top() + 8 else min(avail.bottom() - dlg.height() - 8, anchor.y() + self.btn_speed_readout.height() + 6)
        dlg.move(x, y)
        dlg.exec()

    def set_speed_preset(self, pct: int):
        self._is_hold_speed_active = False
        self.speed_percent = max(25, min(300, int(pct)))
        self.apply_speed(from_slider=False)
        rate_str = f"{self.speed_percent / 100.0:g}×"
        self.osd.show_message(f"SPEED  {rate_str}", 1100)

    def start_hold_speed(self):
        if not self.video_mode:
            return
        if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            return
        if self._is_hold_speed_active:
            return
        self._is_hold_speed_active = True
        self._speed_before_hold = self.speed_percent
        self.player.setPlaybackRate(2.0)
        self._update_speed_readout(200)
        self.osd.show_message("»  2×", duration_ms=0)

    def end_hold_speed(self):
        if not self._is_hold_speed_active:
            return
        self._is_hold_speed_active = False
        self.speed_percent = self._speed_before_hold
        self.apply_speed(from_slider=False)
        rate_str = f"{self.speed_percent / 100.0:g}×"
        self.osd.show_message(rate_str, 550)

    def on_speed_slider_moved(self, step_val: int):
        self._is_hold_speed_active = False
        new_speed = max(25, min(300, step_val * 5))
        if new_speed != self.speed_percent:
            self.speed_percent = new_speed
            self.apply_speed(from_slider=True)

    def change_speed(self, delta: int):
        self._is_hold_speed_active = False
        self.speed_percent = max(25, min(300, self.speed_percent + delta))
        self.apply_speed(from_slider=False)
        self.osd.show_message(f"SPEED  {self.speed_percent / 100.0:g}×")

    def reset_speed(self):
        self._is_hold_speed_active = False
        self.speed_percent = 100
        self.apply_speed(from_slider=False)
        self.osd.show_message("SPEED  1×")

    def apply_speed(self, from_slider: bool = False):
        self.player.setPlaybackRate(self.speed_percent / 100.0)
        if not from_slider:
            self.speed_slider.blockSignals(True)
            self.speed_slider.setValue(self.speed_percent // 5)
            self.speed_slider.blockSignals(False)
        self._update_speed_readout(self.speed_percent)

    # --- Громкость (ползунок 0–100% + Mute в основном и мини-режиме) ---
    def on_volume_slider_moved(self, val: int):
        self.volume_percent = max(0, min(100, val))
        self.is_muted = (self.volume_percent == 0)
        self.apply_volume(source_slider=self.volume_slider)

    def on_pip_volume_start(self):
        self.is_adjusting_volume = True

    def on_pip_volume_slider_moved(self, val: int):
        self.volume_percent = max(0, min(100, val))
        self.is_muted = (self.volume_percent == 0)
        self.apply_volume(source_slider=self.pip_volume_slider)
        if self.is_pip_mode:
            self._pip_idle_timer.start()

    def on_pip_volume_end(self):
        self.is_adjusting_volume = False
        if self.is_pip_mode:
            self._pip_idle_timer.start()

    def change_volume(self, delta: int):
        self.volume_percent = max(0, min(100, self.volume_percent + delta))
        self.is_muted = (self.volume_percent == 0)
        self.apply_volume(source_slider=None)
        self.osd.show_message("MUTED" if self.is_muted else f"VOL  {self.volume_percent}%")

    def toggle_mute(self):
        if self.is_muted and self.volume_percent == 0:
            self.volume_percent = 50
            self.is_muted = False
        else:
            self.is_muted = not self.is_muted
        self.apply_volume(source_slider=None)
        self.osd.show_message("MUTED" if self.is_muted else f"VOL  {self.volume_percent}%")

    def apply_volume(self, source_slider: Optional[QSlider] = None):
        self._sync_audio_output()
        slider_val = 0 if self.is_muted else self.volume_percent

        for sl in (self.volume_slider, self.pip_volume_slider):
            if sl is not source_slider:
                sl.blockSignals(True)
                sl.setValue(slider_val)
                sl.blockSignals(False)

        if self.is_muted or self.volume_percent == 0:
            icon_name = "vol_mute"
            readout = "0%"
        elif self.volume_percent < 50:
            icon_name = "vol_low"
            readout = f"{self.volume_percent}%"
        else:
            icon_name = "vol_high"
            readout = f"{self.volume_percent}%"

        self.btn_vol_icon.set_icon_name(icon_name)
        self.pip_btn_vol_icon.set_icon_name(icon_name)
        self.btn_vol_readout.setText(readout)

    # --- Дорожки в видео (MKV/MP4) ---
    def cycle_audio_track(self):
        if not hasattr(self.player, "audioTracks"):
            return
        tracks = self.player.audioTracks()
        if len(tracks) <= 1:
            self.osd.show_message("AUDIO  1 / 1")
            return
        cur = self.player.activeAudioTrack()
        nxt = (cur + 1) % len(tracks)
        self.player.setActiveAudioTrack(nxt)
        self.osd.show_message(f"AUDIO  {nxt + 1} / {len(tracks)}")

    def cycle_subtitle_track(self):
        if not hasattr(self.player, "subtitleTracks"):
            return
        tracks = self.player.subtitleTracks()
        if not tracks:
            self.osd.show_message("SUBS  NONE")
            return
        cur = self.player.activeSubtitleTrack()
        if cur < 0:
            nxt = 0
        elif cur + 1 < len(tracks):
            nxt = cur + 1
        else:
            nxt = -1
        self.player.setActiveSubtitleTrack(nxt)
        if nxt < 0:
            self.osd.show_message("SUBS  OFF")
        else:
            self.osd.show_message(f"SUBS  {nxt + 1} / {len(tracks)}")

    # --- Сигналы плеера ---
    def on_has_video_changed(self, has_video: bool):
        if not has_video:
            return
        # Игнорируем встроенные обложки альбомов в MP3/FLAC/M4A (FFmpeg помечает их как video stream)
        if self._active_source_path:
            ext = os.path.splitext(self._active_source_path)[1].lower()
            if ext in AUDIO_EXTENSIONS:
                return
        self._set_video_mode(True)

    def on_seekable_changed(self, seekable: bool):
        if seekable and self._pending_resume_pos is not None:
            QTimer.singleShot(20, self._try_apply_pending_resume)

    def on_state_changed(self, state):
        is_playing = state == QMediaPlayer.PlaybackState.PlayingState
        icon_name = "pause" if is_playing else "play"
        for btn in (self.btn_play, self.pip_btn_play):
            btn.set_icon_name(icon_name)
            btn.setProperty("active", is_playing)
            btn.update()

        self._update_power_keep_awake()

        if is_playing:
            if not self._resume_save_timer.isActive():
                self._resume_save_timer.start()
        else:
            self.end_hold_speed()
            self._resume_save_timer.stop()
            if state == QMediaPlayer.PlaybackState.PausedState:
                self._save_current_position(force=True)

        if self.is_video_fullscreen:
            if is_playing:
                self._fs_idle_timer.start()
            else:
                self._fs_idle_timer.stop()
                self._reveal_fullscreen_controls()
        elif self.is_pip_mode:
            if is_playing:
                self._pip_idle_timer.start()
            else:
                self._pip_idle_timer.stop()
                self._reveal_pip_controls()

    def on_media_status_changed(self, status):
        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            if self.speed_percent != 100:
                QTimer.singleShot(0, lambda: self.player.setPlaybackRate(self.speed_percent / 100.0))
            if self._pending_resume_pos is not None:
                QTimer.singleShot(25, self._try_apply_pending_resume)
            elif self._fade_gain < 0.99 and not self.is_seeking and self._resume_verify_pos is None and not self._fade_timer.isActive() and not self._fade_settle_timer.isActive():
                self._silence_and_settle_fade_in(50, 60)
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._active_source_path:
                self.resume_store.clear_position(self._active_source_path)
            self._last_known_pos = 0
            QTimer.singleShot(0, lambda: self.play_next(auto=True))

    def on_player_error(self, error, error_string):
        src = self._active_source_path
        log_event("ERROR", f"QMediaPlayer error ({error}) on '{src}': {error_string}")
        if src and self.ffmpeg_exe and src not in self._transcode_attempted:
            self._start_ffmpeg_fallback(src, self._active_is_video, f"{error}: {error_string}")
        elif error_string:
            self.track_label.setText(f"ERR: {error_string}")
            self.osd.show_message("ERR — PRESS L FOR LOG", 2400)

    def on_duration_changed(self, duration: int):
        if duration > 0:
            self._last_known_dur = duration
        self.seek_slider.setRange(0, duration)
        self.pip_seek_slider.setRange(0, duration)
        self.time_total.setText(format_time(duration))
        if duration > 0 and self._pending_resume_pos is not None:
            QTimer.singleShot(25, self._try_apply_pending_resume)

    def on_position_changed(self, position: int):
        if self._pending_resume_pos is not None and self.player.duration() > 0:
            self._try_apply_pending_resume()
            return
        if self._resume_verify_pos is not None:
            return
        if position > 0:
            self._last_known_pos = position
        if not self.is_seeking and self._pending_key_seek_pos is None:
            self.seek_slider.setValue(position)
            self.pip_seek_slider.setValue(position)
            t_str = format_time(position)
            self.time_current.setText(t_str)
            self.pip_time_label.setText(t_str)

    def on_seek_start(self):
        self.is_seeking = True
        self._pending_resume_pos = None
        self._pending_resume_path = None
        self._resume_verify_timer.stop()
        self._resume_verify_pos = None
        self._resume_verify_path = None
        # Мягко приглушаем звук на время перетаскивания ползунка, чтобы убрать любой хруст
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState and not self.is_muted:
            self._start_audio_fade(0.0, 22)

    def on_seek_move(self, position: int):
        t_str = format_time(position)
        self.time_current.setText(t_str)
        self.pip_time_label.setText(t_str)

    def on_seek_end(self):
        self.is_seeking = False
        val = self.seek_slider.value()
        self.pip_seek_slider.setValue(val)
        self._perform_clean_seek(val)

    def on_pip_seek_end(self):
        self.is_seeking = False
        val = self.pip_seek_slider.value()
        self.seek_slider.setValue(val)
        self._perform_clean_seek(val)



# ===========================================================================
#   ABOUT CARD, THEME PALETTE PICKER, GUI SETUP WIZARD & UNINSTALLER
# ===========================================================================
UNINSTALL_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\01GATEPlayer"


def _default_install_dir() -> str:
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(local_app, "Programs", APP_NAME)
    return os.path.join(os.path.expanduser("~"), APP_NAME)


def _is_temp_staging_dir(path: str) -> bool:
    try:
        norm = os.path.normcase(os.path.abspath(path))
        tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        return norm.startswith(tmp + os.sep) or "01gate_setup_sfx_" in norm
    except Exception:
        return False


def _get_existing_install_dir() -> Optional[str]:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY, 0, winreg.KEY_READ) as k:
                val, _ = winreg.QueryValueEx(k, "InstallLocation")
                if isinstance(val, str) and val.strip():
                    reg_dir = os.path.abspath(val.strip())
                    if os.path.isdir(reg_dir) and not _is_temp_staging_dir(reg_dir):
                        return reg_dir
        except Exception:
            pass
    if getattr(sys, "frozen", False):
        return None
    cand = _app_base_dir()
    if _is_temp_staging_dir(cand):
        return None
    if os.path.exists(os.path.join(cand, f"{APP_EXE_BASENAME}.exe")) or os.path.exists(
        os.path.join(cand, f"Uninstall_{APP_EXE_BASENAME}.bat")
    ):
        return cand
    return None


def _create_windows_shortcut(
    lnk_path: str,
    target_path: str,
    arguments: str = "",
    working_dir: str = "",
    icon_location: str = "",
    description: str = "",
) -> bool:
    if sys.platform != "win32":
        return False
    try:
        parent = os.path.dirname(os.path.abspath(lnk_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        env = os.environ.copy()
        env["G01_SC_LNK"] = os.path.abspath(lnk_path)
        env["G01_SC_TARGET"] = os.path.abspath(target_path)
        env["G01_SC_ARGS"] = arguments
        env["G01_SC_WORKDIR"] = os.path.abspath(working_dir) if working_dir else os.path.dirname(os.path.abspath(target_path))
        env["G01_SC_ICON"] = icon_location or f"{os.path.abspath(target_path)},0"
        env["G01_SC_DESC"] = description or APP_NAME

        ps_cmd = (
            "$ws = New-Object -ComObject WScript.Shell; "
            "$sc = $ws.CreateShortcut($env:G01_SC_LNK); "
            "$sc.TargetPath = $env:G01_SC_TARGET; "
            "if ($env:G01_SC_ARGS) { $sc.Arguments = $env:G01_SC_ARGS }; "
            "$sc.WorkingDirectory = $env:G01_SC_WORKDIR; "
            "$sc.IconLocation = $env:G01_SC_ICON; "
            "$sc.Description = $env:G01_SC_DESC; "
            "$sc.Save()"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
            timeout=15,
        )
        return res.returncode == 0
    except Exception as exc:
        log_event("WARN", f"Failed to create shortcut {lnk_path}: {exc}")
        return False


def _windows_desktop_dir() -> str:
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                capture_output=True,
                text=True,
                creationflags=0x08000000,
                timeout=8,
            )
            p = res.stdout.strip()
            if p and os.path.isdir(p):
                return p
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def _windows_start_menu_app_dir() -> str:
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", APP_NAME)


def _estimate_dir_kb(folder: str) -> int:
    total = 0
    try:
        for root, _, files in os.walk(folder):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                except Exception:
                    pass
    except Exception:
        pass
    return max(1024, total // 1024)


def _register_windows_uninstaller(install_dir: str, exe_or_script: str, ico_path: str, is_exe: bool) -> None:
    if sys.platform != "win32":
        return
    import winreg

    install_dir = os.path.abspath(install_dir)
    uninst_bat = os.path.join(install_dir, f"Uninstall_{APP_EXE_BASENAME}.bat")

    if is_exe:
        uninst_cmd = f'"{exe_or_script}" --uninstall'
        bat_text = (
            "@echo off\r\n"
            "setlocal\r\n"
            f'start "" "%~dp0{APP_EXE_BASENAME}.exe" --uninstall\r\n'
        )
    else:
        py_dir = os.path.dirname(os.path.abspath(sys.executable))
        pythonw = os.path.join(py_dir, "pythonw.exe")
        launcher = pythonw if os.path.exists(pythonw) else os.path.abspath(sys.executable)
        uninst_cmd = f'"{launcher}" "{exe_or_script}" --uninstall'
        bat_text = (
            "@echo off\r\n"
            "setlocal\r\n"
            f'start "" "{launcher}" "%~dp0{APP_SCRIPT_NAME}" --uninstall\r\n'
        )

    with open(uninst_bat, "w", encoding="utf-8") as f:
        f.write(bat_text)

    icon_ref = f'"{exe_or_script}",0' if is_exe else f'"{ico_path}",0'
    size_kb = _estimate_dir_kb(install_dir)

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
        winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, "01GATE (01gate.com)")
        winreg.SetValueEx(k, "URLInfoAbout", 0, winreg.REG_SZ, SITE_URL)
        winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, icon_ref)
        winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, install_dir)
        winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ, uninst_cmd)
        winreg.SetValueEx(k, "QuietUninstallString", 0, winreg.REG_SZ, uninst_cmd)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, int(size_kb))
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)


def _unregister_windows_uninstaller() -> None:
    if sys.platform != "win32":
        return
    try:
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY)
    except OSError:
        pass


def _is_safe_folder_to_delete(folder: str) -> bool:
    """Ensure the uninstaller can never delete a system or user root folder."""
    if not folder:
        return False
    norm = os.path.normcase(os.path.abspath(folder)).rstrip("\\/")
    if len(norm) <= 3:
        return False

    forbidden = set()
    for env_key in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "WINDIR", "TEMP"):
        v = os.environ.get(env_key)
        if v:
            forbidden.add(os.path.normcase(os.path.abspath(v)).rstrip("\\/"))
    for sub in ("Desktop", "Downloads", "Documents", "Programs"):
        forbidden.add(os.path.normcase(os.path.join(os.path.expanduser("~"), sub)).rstrip("\\/"))
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        forbidden.add(os.path.normcase(os.path.join(local_app, "Programs")).rstrip("\\/"))

    if norm in forbidden:
        return False

    markers = (f"{APP_EXE_BASENAME}.exe", APP_SCRIPT_NAME, f"Uninstall_{APP_EXE_BASENAME}.bat")
    return any(os.path.exists(os.path.join(folder, m)) for m in markers)


def _schedule_install_dir_cleanup(install_dir: str) -> None:
    """Delete install directory ~1.5s after process exit so the executable file handle is released."""
    if sys.platform != "win32" or not install_dir or not os.path.isdir(install_dir):
        return
    try:
        if _is_safe_folder_to_delete(install_dir):
            allowed_names = {
                f"{APP_EXE_BASENAME.lower()}.exe",
                "_internal",
                "assets",
                "01gate_player.ico",
                APP_SCRIPT_NAME.lower(),
                f"{APP_EXE_BASENAME.lower()}.bat",
                f"uninstall_{APP_EXE_BASENAME.lower()}.bat",
                "01gate_player_errors.log",
            }
            entries = {e.lower() for e in os.listdir(install_dir)}
            if entries.issubset(allowed_names):
                cmd = f'ping 127.0.0.1 -n 3 >nul & rmdir /s /q "{install_dir}"'
            else:
                del_parts = []
                for name in (
                    f"{APP_EXE_BASENAME}.exe",
                    "01gate_player.ico",
                    APP_SCRIPT_NAME,
                    f"{APP_EXE_BASENAME}.bat",
                    f"Uninstall_{APP_EXE_BASENAME}.bat",
                    "01gate_player_errors.log",
                ):
                    p = os.path.join(install_dir, name)
                    if os.path.exists(p):
                        del_parts.append(f'del /f /q "{p}"')
                for sub_d in ("_internal", "assets"):
                    p_d = os.path.join(install_dir, sub_d)
                    if os.path.isdir(p_d):
                        del_parts.append(f'rmdir /s /q "{p_d}"')
                if not del_parts:
                    return
                cmd = "ping 127.0.0.1 -n 3 >nul & " + " & ".join(del_parts)

            subprocess.Popen(
                ["cmd.exe", "/c", cmd],
                cwd=tempfile.gettempdir(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 | 0x00000008,  # CREATE_NO_WINDOW | DETACHED_PROCESS
                close_fds=True,
            )
    except Exception as exc:
        log_event("WARN", f"Failed to schedule cleanup: {exc}")


class SetupWorker(QThread):
    progress = pyqtSignal(int, str)
    log_line = pyqtSignal(str)
    finished_ok = pyqtSignal(str, bool)  # launched_target_path, is_exe
    finished_err = pyqtSignal(str)

    def __init__(
        self,
        source_script: str,
        install_dir: str,
        build_exe: bool,
        create_desktop: bool,
        create_start_menu: bool,
        register_assoc: bool,
        install_codecs: bool,
        ico_path: str,
        parent=None,
    ):
        super().__init__(parent)
        self.source_script = os.path.abspath(source_script)
        self.install_dir = os.path.abspath(install_dir)
        self.build_exe = build_exe
        self.create_desktop = create_desktop
        self.create_start_menu = create_start_menu
        self.register_assoc = register_assoc
        self.install_codecs = install_codecs
        self.ico_path = os.path.abspath(ico_path)

    def _run_cmd(self, cmd: List[str], cwd: Optional[str] = None) -> int:
        creationflags = 0x08000000 if sys.platform == "win32" else 0
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = line.rstrip()
            if clean:
                self.log_line.emit(clean)
        proc.wait()
        return proc.returncode

    def _python_exe(self) -> str:
        exe = os.path.abspath(sys.executable)
        if exe.lower().endswith("pythonw.exe"):
            cand = os.path.join(os.path.dirname(exe), "python.exe")
            if os.path.exists(cand):
                return cand
        return exe

    def run(self):
        staging_dir = os.path.join(tempfile.gettempdir(), f"01gate_setup_stage_{os.getpid()}")
        try:
            is_frozen = getattr(sys, "frozen", False)
            py_exe = "" if is_frozen else self._python_exe()
            self.progress.emit(6, "Closing running instances of 01GATE Player...")
            self.log_line.emit(f"Install dir: {self.install_dir}")
            _request_running_player_quit()

            os.makedirs(self.install_dir, exist_ok=True)
            final_ico = os.path.join(self.install_dir, "01gate_player.ico")
            shutil.copy2(self.ico_path, final_ico)

            if is_frozen:
                src_root = os.path.dirname(os.path.abspath(sys.executable))
                self.progress.emit(28, f"Installing {APP_NAME} files...")
                self.log_line.emit(f"Source bundle: {src_root}")
                if os.path.normcase(os.path.abspath(src_root)) != os.path.normcase(os.path.abspath(self.install_dir)):
                    old_internal = os.path.join(self.install_dir, "_internal")
                    if os.path.isdir(old_internal):
                        shutil.rmtree(old_internal, ignore_errors=True)
                    entries = os.listdir(src_root)
                    total = max(1, len(entries))
                    for idx, entry in enumerate(entries, start=1):
                        src_e = os.path.join(src_root, entry)
                        dst_e = os.path.join(self.install_dir, entry)
                        if os.path.isdir(src_e):
                            shutil.copytree(src_e, dst_e, dirs_exist_ok=True)
                        else:
                            shutil.copy2(src_e, dst_e)
                        self.progress.emit(28 + int(52 * idx / total), f"Copying {entry}...")
                target_app = os.path.join(self.install_dir, f"{APP_EXE_BASENAME}.exe")
                is_exe = True
                self.progress.emit(82, "Files installed.")
            elif self.install_codecs:
                self.progress.emit(16, "Checking universal FFmpeg codec pack...")
                has_ff = find_ffmpeg_exe() is not None
                if not has_ff:
                    self.log_line.emit("Installing imageio-ffmpeg...")
                    rc = self._run_cmd([py_exe, "-m", "pip", "install", "imageio-ffmpeg"])
                    if rc != 0:
                        self.log_line.emit("Warning: failed to download imageio-ffmpeg; continuing with built-in codecs.")

            if not is_frozen and self.build_exe:
                self.progress.emit(28, "Checking PyInstaller...")
                rc_chk = self._run_cmd([py_exe, "-c", "import PyInstaller"])
                if rc_chk != 0:
                    self.progress.emit(34, "Installing PyInstaller (one-time)...")
                    rc_inst = self._run_cmd([py_exe, "-m", "pip", "install", "pyinstaller"])
                    if rc_inst != 0:
                        raise RuntimeError("Failed to install PyInstaller. Check your internet connection or uncheck standalone EXE.")

                self.progress.emit(45, f"Building standalone {APP_EXE_BASENAME}.exe (30-60 sec)...")
                os.makedirs(staging_dir, exist_ok=True)
                dist_dir = os.path.join(staging_dir, "dist")
                work_dir = os.path.join(staging_dir, "work")

                cmd = [
                    py_exe, "-m", "PyInstaller",
                    "--noconfirm", "--clean", "--windowed", "--onedir",
                    "--name", APP_EXE_BASENAME,
                    "--icon", final_ico,
                    "--distpath", dist_dir,
                    "--workpath", work_dir,
                    "--specpath", staging_dir,
                ]
                logo_src = _resolve_logo_asset_path()
                if logo_src:
                    sep = ";" if sys.platform == "win32" else ":"
                    cmd += ["--add-data", f"{logo_src}{sep}assets"]
                if self.install_codecs and find_ffmpeg_exe() is not None:
                    cmd += ["--collect-binaries", "imageio_ffmpeg"]

                for excl in (
                    "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets",
                    "PyQt6.QtQml", "PyQt6.QtQuick", "PyQt6.Qt3DCore",
                    "PyQt6.QtDesigner", "PyQt6.QtSql", "PyQt6.QtBluetooth",
                    "PyQt6.QtNfc", "PyQt6.QtPositioning", "PyQt6.QtSensors",
                    "PyQt6.QtSerialPort", "PyQt6.QtTest", "PyQt6.QtPdf",
                    "tkinter", "matplotlib", "numpy", "pandas",
                ):
                    cmd += ["--exclude-module", excl]

                cmd.append(self.source_script)
                rc_build = self._run_cmd(cmd, cwd=staging_dir)
                built_root = os.path.join(dist_dir, APP_EXE_BASENAME)
                built_exe = os.path.join(built_root, f"{APP_EXE_BASENAME}.exe")
                if rc_build != 0 or not os.path.exists(built_exe):
                    raise RuntimeError(f"Building {APP_EXE_BASENAME}.exe failed. Open Details above to inspect the log.")

                self.progress.emit(78, "Copying files to install folder...")
                old_internal = os.path.join(self.install_dir, "_internal")
                if os.path.isdir(old_internal):
                    shutil.rmtree(old_internal, ignore_errors=True)
                for entry in os.listdir(built_root):
                    src_e = os.path.join(built_root, entry)
                    dst_e = os.path.join(self.install_dir, entry)
                    if os.path.isdir(src_e):
                        shutil.copytree(src_e, dst_e, dirs_exist_ok=True)
                    else:
                        shutil.copy2(src_e, dst_e)

                target_app = os.path.join(self.install_dir, f"{APP_EXE_BASENAME}.exe")
                is_exe = True
            elif not is_frozen:
                self.progress.emit(55, "Copying 01GATE Player files...")
                dst_py = os.path.join(self.install_dir, APP_SCRIPT_NAME)
                if os.path.normcase(self.source_script) != os.path.normcase(dst_py):
                    shutil.copy2(self.source_script, dst_py)
                logo_src = _resolve_logo_asset_path()
                if logo_src:
                    dst_assets = os.path.join(self.install_dir, "assets")
                    os.makedirs(dst_assets, exist_ok=True)
                    dst_logo = os.path.join(dst_assets, "01GATE.png")
                    if os.path.normcase(logo_src) != os.path.normcase(dst_logo):
                        shutil.copy2(logo_src, dst_logo)
                pyw = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
                launcher = pyw if os.path.exists(pyw) else py_exe
                with open(os.path.join(self.install_dir, f"{APP_EXE_BASENAME}.bat"), "w", encoding="utf-8") as f:
                    f.write(f'@echo off\r\nstart "" "{launcher}" "%~dp0{APP_SCRIPT_NAME}" %*\r\n')
                target_app = dst_py
                is_exe = False

            self.progress.emit(86, "Creating shortcuts...")
            script_launcher = ""
            if not is_exe and py_exe:
                pyw_exe = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
                script_launcher = pyw_exe if os.path.exists(pyw_exe) else py_exe

            if self.create_desktop:
                desktop_lnk = os.path.join(_windows_desktop_dir(), f"{APP_NAME}.lnk")
                if is_exe:
                    _create_windows_shortcut(desktop_lnk, target_app, "", self.install_dir, f"{target_app},0", APP_NAME)
                else:
                    _create_windows_shortcut(desktop_lnk, script_launcher, f'"{target_app}"', self.install_dir, f"{final_ico},0", APP_NAME)

            if self.create_start_menu:
                sm_dir = _windows_start_menu_app_dir()
                os.makedirs(sm_dir, exist_ok=True)
                app_lnk = os.path.join(sm_dir, f"{APP_NAME}.lnk")
                un_lnk = os.path.join(sm_dir, f"Uninstall {APP_NAME}.lnk")
                if is_exe:
                    _create_windows_shortcut(app_lnk, target_app, "", self.install_dir, f"{target_app},0", APP_NAME)
                    _create_windows_shortcut(un_lnk, target_app, "--uninstall", self.install_dir, f"{target_app},0", f"Uninstall {APP_NAME}")
                else:
                    _create_windows_shortcut(app_lnk, script_launcher, f'"{target_app}"', self.install_dir, f"{final_ico},0", APP_NAME)
                    _create_windows_shortcut(un_lnk, script_launcher, f'"{target_app}" --uninstall', self.install_dir, f"{final_ico},0", f"Uninstall {APP_NAME}")

            self.progress.emit(92, "Registering in Windows Installed Apps...")
            _register_windows_uninstaller(self.install_dir, target_app, final_ico, is_exe=is_exe)

            if self.register_assoc:
                self.progress.emit(96, "Registering video & audio file associations...")
                register_windows_associations(
                    include_audio=True,
                    open_settings=False,
                    target_path=target_app,
                    ico_override=final_ico,
                )

            self.progress.emit(100, "Done!")
            self.finished_ok.emit(target_app, is_exe)
        except Exception as exc:
            log_event("ERROR", f"Setup failed: {exc}\n{traceback.format_exc()}")
            self.finished_err.emit(str(exc))
        finally:
            try:
                if os.path.isdir(staging_dir):
                    shutil.rmtree(staging_dir, ignore_errors=True)
            except Exception:
                pass


class _GlassWizardBase(QDialog):
    """Frameless Liquid Glass dialog base shared by About, Setup, and Uninstall windows."""

    def __init__(
        self,
        title: str,
        width: int,
        height: int,
        app_icon: QIcon,
        color_theme: str = DEFAULT_COLOR_THEME,
        glass_mode: str = "liquid",
        glass_opacity: int = 38,
        parent=None,
    ):
        super().__init__(parent)
        self._app_icon = app_icon
        self._color_theme = _normalize_color_theme(color_theme)
        self._glass_mode = _normalize_glass_mode(glass_mode)
        self._glass_opacity = max(10, min(100, int(glass_opacity)))
        self._dwm_applied = False
        self.setWindowTitle(title)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(app_icon)
        self.setFixedSize(width, height)

        th = _get_theme(self._color_theme)
        acc_r, acc_g, acc_b = th["accent"]
        ahi_r, ahi_g, ahi_b = th["accent_hi"]
        surf_r, surf_g, surf_b = th["surface"]
        deep_r, deep_g, deep_b = th["deep"]
        swatch = th["swatch"]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.root = LiquidGlassRoot()
        outer.addWidget(self.root)

        self.body_layout = QVBoxLayout(self.root)
        self.body_layout.setContentsMargins(20, 14, 20, 18)
        self.body_layout.setSpacing(11)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        title_lbl = QLabel(title)
        title_lbl.setObjectName("wizTitle")
        title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.btn_win_close = LiquidGlassButton(
            "win_close", variant="win", icon_radius=5.8,
            color_idle="#BAC7C0", color_hover="#FFFFFF", color_pressed="#82948A",
        )
        self.btn_win_close.set_glass_style(self._glass_mode, self._glass_opacity, self._color_theme)
        self.btn_win_close.setFixedSize(34, 26)
        self.btn_win_close.set_corner_radius(7.0)
        self.btn_win_close.clicked.connect(self.reject)

        hdr.addWidget(title_lbl)
        hdr.addStretch(1)
        hdr.addWidget(self.btn_win_close)
        self.body_layout.addLayout(hdr)

        self.setStyleSheet(f"""
            QDialog, QWidget {{
                background: transparent;
                color: #E2EAE5;
                font-family: "Segoe UI", sans-serif;
                font-size: 13.5px;
            }}
            QLabel#wizTitle {{
                font-family: "Cascadia Mono", "Consolas", "Segoe UI", sans-serif;
                font-size: 13px;
                font-weight: 700;
                letter-spacing: 2px;
                color: #D4E0D9;
            }}
            QLabel#wizSub {{
                color: #AEBDB5;
                font-size: 12.8px;
            }}
            QLabel#wizStatus {{
                color: #EDF5F0;
                font-size: 13.5px;
                font-weight: 600;
            }}
            QLabel#wizKey {{
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-size: 11.5px;
                font-weight: 600;
                color: {swatch};
            }}
            QLabel#wizKeyDesc {{
                font-size: 11.8px;
                color: #C8D6CE;
            }}
            QPushButton#wizLink {{
                background: transparent;
                border: none;
                color: #9CB4A7;
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-size: 11.5px;
                padding: 2px 4px;
            }}
            QPushButton#wizLink:hover {{
                color: #48F3A3;
                text-decoration: underline;
            }}
            QLineEdit {{
                background-color: rgba({deep_r}, {deep_g}, {deep_b}, 190);
                border: 1px solid rgba(255, 255, 255, 82);
                border-radius: 8px;
                padding: 4px 10px;
                color: #F0F5F2;
                font-size: 12.8px;
            }}
            QLineEdit:focus {{
                border: 1px solid rgba(255, 255, 255, 135);
            }}
            QCheckBox {{
                spacing: 8px;
                color: #DCE6E0;
                font-size: 13px;
                padding: 2px 0px;
            }}
            QCheckBox::indicator {{
                width: 16px;
                height: 16px;
                border-radius: 5px;
                border: 1px solid rgba(255, 255, 255, 95);
                background: rgba({deep_r}, {deep_g}, {deep_b}, 110);
            }}
            QCheckBox::indicator:checked {{
                background: rgba({acc_r}, {acc_g}, {acc_b}, 225);
                border: 1px solid rgba(255, 255, 255, 195);
            }}
            QPushButton#wizPrimary {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 rgba({acc_r}, {acc_g}, {acc_b}, 190),
                    stop:1 rgba({deep_r}, {deep_g}, {deep_b}, 215));
                border: 1px solid rgba(255, 255, 255, 150);
                border-radius: 10px;
                padding: 8px 18px;
                color: #FFFFFF;
                font-size: 13.5px;
                font-weight: 600;
            }}
            QPushButton#wizPrimary:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 rgba({ahi_r}, {ahi_g}, {ahi_b}, 190),
                    stop:1 rgba({acc_r}, {acc_g}, {acc_b}, 215));
                border: 1px solid rgba(255, 255, 255, 215);
            }}
            QPushButton#wizPrimary:disabled {{
                background: rgba(10, 28, 18, 80);
                color: rgba(255, 255, 255, 95);
                border: 1px solid rgba(255, 255, 255, 45);
            }}
            QPushButton#wizSecondary {{
                background: rgba({surf_r}, {surf_g}, {surf_b}, 115);
                border: 1px solid rgba(255, 255, 255, 82);
                border-radius: 10px;
                padding: 8px 14px;
                color: #DCE6E0;
                font-size: 13px;
                font-weight: 500;
            }}
            QPushButton#wizSecondary:hover {{
                background: rgba({acc_r}, {acc_g}, {acc_b}, 150);
                border: 1px solid rgba(255, 255, 255, 145);
                color: #FFFFFF;
            }}
            QPushButton#wizDanger {{
                background: rgba(88, 22, 22, 130);
                border: 1px solid rgba(255, 170, 170, 110);
                border-radius: 10px;
                padding: 8px 16px;
                color: #FFEAEA;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton#wizDanger:hover {{
                background: rgba(120, 30, 30, 165);
                border: 1px solid rgba(255, 200, 200, 165);
            }}
            QProgressBar {{
                background: rgba({deep_r}, {deep_g}, {deep_b}, 125);
                border: 1px solid rgba(255, 255, 255, 68);
                border-radius: 6px;
                height: 11px;
                text-align: center;
                color: transparent;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba({acc_r}, {acc_g}, {acc_b}, 235),
                    stop:1 rgba({ahi_r}, {ahi_g}, {ahi_b}, 245));
                border-radius: 5px;
            }}
            QPlainTextEdit {{
                background: rgba({deep_r}, {deep_g}, {deep_b}, 135);
                border: 1px solid rgba(255, 255, 255, 52);
                border-radius: 8px;
                color: #B4C4BB;
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-size: 11px;
                padding: 6px;
            }}
        """)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            QTimer.singleShot(0, self._apply_glass)

    def _apply_glass(self):
        has_blur, has_corners = set_windows_acrylic_blur(
            int(self.winId()),
            blur_enabled=True,
            round_corners=True,
            glass_mode=self._glass_mode,
            glass_opacity=self._glass_opacity,
            color_theme=self._color_theme,
        )
        self.root.set_glass_state(
            8.0 if has_corners else 14.0,
            has_blur,
            False,
            self._glass_mode,
            self._glass_opacity,
            self._color_theme,
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 48:
            wh = self.windowHandle()
            if wh is not None:
                wh.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)


# ===========================================================================
#   PURE-PYTHON QR CODE ENCODER (ISO/IEC 18004, Byte mode, ECC M, V1..V6)
# ===========================================================================
_QR_V_SPECS = {
    1: (21, 16, 10, 1, ()),
    2: (25, 28, 16, 1, (6, 18)),
    3: (29, 44, 26, 1, (6, 22)),
    4: (33, 64, 18, 2, (6, 26)),
    5: (37, 86, 24, 2, (6, 30)),
    6: (41, 108, 16, 4, (6, 34)),
}

_QR_GF_EXP = [0] * 512
_QR_GF_LOG = [0] * 256
_qr_x = 1
for _qr_i in range(255):
    _QR_GF_EXP[_qr_i] = _qr_x
    _QR_GF_LOG[_qr_x] = _qr_i
    _qr_x <<= 1
    if _qr_x & 0x100:
        _qr_x ^= 0x11D
for _qr_i in range(255, 512):
    _QR_GF_EXP[_qr_i] = _QR_GF_EXP[_qr_i - 255]


def _qr_gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _QR_GF_EXP[_QR_GF_LOG[a] + _QR_GF_LOG[b]]


def _qr_rs_gen_poly(deg: int) -> List[int]:
    poly = [1]
    for i in range(deg):
        nxt = [0] * (len(poly) + 1)
        root = _QR_GF_EXP[i]
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _qr_gf_mul(coef, root)
        poly = nxt
    return poly


def _qr_rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _qr_rs_gen_poly(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _qr_gf_mul(gen[j], factor)
    return buf[len(data):]


def _qr_bch_format_bits(mask: int) -> int:
    fmt = (0 << 3) | (mask & 7)  # ECC Level M = 00
    d = fmt << 10
    gen = 0x537
    for i in range(14, 9, -1):
        if d & (1 << i):
            d ^= gen << (i - 10)
    return ((fmt << 10) | d) ^ 0x5412


def _qr_mask_fn(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _qr_penalty(mat: List[List[int]]) -> int:
    n = len(mat)
    score = 0
    for row in mat:
        run = 1
        for x in range(1, n):
            if row[x] == row[x - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for x in range(n):
        run = 1
        for y in range(1, n):
            if mat[y][x] == mat[y - 1][x]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for y in range(n - 1):
        for x in range(n - 1):
            c = mat[y][x]
            if c == mat[y][x + 1] == mat[y + 1][x] == mat[y + 1][x + 1]:
                score += 3
    p1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    p2 = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for y in range(n):
        r = tuple(mat[y])
        for x in range(n - 10):
            seg = r[x:x + 11]
            if seg == p1 or seg == p2:
                score += 40
    for x in range(n):
        col = tuple(mat[y][x] for y in range(n))
        for y in range(n - 10):
            seg = col[y:y + 11]
            if seg == p1 or seg == p2:
                score += 40
    dark = sum(sum(r) for r in mat)
    pct = (dark * 100) // (n * n)
    prev5 = (pct // 5) * 5
    next5 = prev5 + 5
    score += min(abs(prev5 - 50) // 5, abs(next5 - 50) // 5) * 10
    return score


def generate_qr_matrix(text: str) -> List[List[int]]:
    """Generate an ISO/IEC 18004 QR code matrix (Byte mode, ECC M, Versions 1..6)."""
    payload = text.encode("utf-8")
    chosen_v = None
    for v in range(1, 7):
        _, total_data, _, _, _ = _QR_V_SPECS[v]
        if len(payload) + 2 <= total_data:
            chosen_v = v
            break
    if chosen_v is None:
        raise ValueError(f"QR payload too long ({len(payload)} bytes)")

    size, total_data, ec_per_blk, num_blocks, align_pos = _QR_V_SPECS[chosen_v]
    bits: List[int] = []

    def _push(val: int, width: int):
        for i in range(width - 1, -1, -1):
            bits.append((val >> i) & 1)

    _push(0b0100, 4)
    _push(len(payload), 8)
    for b in payload:
        _push(b, 8)
    _push(0, min(4, total_data * 8 - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = [0] * (len(bits) // 8)
    for i in range(len(data_cw)):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i * 8 + j]
        data_cw[i] = byte
    pad_bytes = (0xEC, 0x11)
    pi = 0
    while len(data_cw) < total_data:
        data_cw.append(pad_bytes[pi & 1])
        pi += 1

    blk_len = total_data // num_blocks
    data_blocks = [data_cw[i * blk_len:(i + 1) * blk_len] for i in range(num_blocks)]
    ec_blocks = [_qr_rs_encode(blk, ec_per_blk) for blk in data_blocks]

    interleaved: List[int] = []
    for i in range(blk_len):
        for blk in data_blocks:
            interleaved.append(blk[i])
    for i in range(ec_per_blk):
        for eblk in ec_blocks:
            interleaved.append(eblk[i])

    stream_bits: List[int] = []
    for b in interleaved:
        for i in range(7, -1, -1):
            stream_bits.append((b >> i) & 1)

    base = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: int):
        if 0 <= r < size and 0 <= c < size:
            base[r][c] = val
            func[r][c] = True

    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    if not (0 <= dr <= 6 and 0 <= dc <= 6):
                        _set_func(r, c, 0)
                    else:
                        dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                        _set_func(r, c, 1 if dark else 0)

    for i in range(8, size - 8):
        bit = 1 if (i % 2 == 0) else 0
        _set_func(6, i, bit)
        _set_func(i, 6, bit)

    for r_ctr in align_pos:
        for c_ctr in align_pos:
            if (r_ctr == 6 and c_ctr == 6) or (r_ctr == 6 and c_ctr == size - 7) or (r_ctr == size - 7 and c_ctr == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    _set_func(r_ctr + dr, c_ctr + dc, 1 if max(abs(dr), abs(dc)) in (0, 2) else 0)

    for i in range(9):
        if not func[8][i]:
            _set_func(8, i, 0)
        if not func[i][8]:
            _set_func(i, 8, 0)
    for i in range(8):
        _set_func(8, size - 1 - i, 0)
        _set_func(size - 1 - i, 8, 0)
    _set_func(size - 8, 8, 1)

    bi = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    base[r][c] = stream_bits[bi] if bi < len(stream_bits) else 0
                    bi += 1
        col -= 2
        upward = not upward

    best_mat = base
    best_score = None
    tl_coords = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _qr_mask_fn(mask, r, c):
                    cand[r][c] ^= 1
        fmt = _qr_bch_format_bits(mask)
        for bit_idx, (r, c) in enumerate(tl_coords):
            cand[r][c] = (fmt >> (14 - bit_idx)) & 1
        for i in range(7):
            cand[size - 1 - i][8] = (fmt >> (14 - i)) & 1
        for i in range(8):
            cand[8][size - 8 + i] = (fmt >> (7 - i)) & 1
        sc = _qr_penalty(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_mat = cand

    return best_mat


def render_qr_pixmap(text: str, pixel_size: int = 236, quiet_modules: int = 4) -> QPixmap:
    """Render a crisp, high-contrast QR code QPixmap directly from text with a white quiet zone."""
    mat = generate_qr_matrix(text)
    n = len(mat)
    total = n + quiet_modules * 2
    module_px = max(2, pixel_size // total)
    img_px = total * module_px

    pm = QPixmap(img_px, img_px)
    pm.fill(QColor("#FFFFFF"))
    painter = QPainter(pm)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0B0F0D"))
    for r in range(n):
        row = mat[r]
        y = (r + quiet_modules) * module_px
        for c in range(n):
            if row[c]:
                painter.drawRect((c + quiet_modules) * module_px, y, module_px, module_px)
    painter.end()
    return pm


class DonateQrDialog(_GlassWizardBase):
    """Opaque high-contrast QR code popup for scanning donation wallet addresses from a phone."""

    def __init__(
        self,
        label: str,
        networks_note: str,
        address: str,
        app_icon: QIcon,
        color_theme: str = DEFAULT_COLOR_THEME,
        parent=None,
    ):
        super().__init__(
            f"QR  ·  {label.upper()}",
            396,
            474,
            app_icon,
            color_theme=color_theme,
            glass_mode="deep",
            glass_opacity=100,
            parent=parent,
        )

        net_lbl = QLabel(networks_note)
        net_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        net_lbl.setWordWrap(True)
        net_lbl.setStyleSheet("color: #DCE8E1; font-size: 12.2px; font-weight: 500;")
        self.body_layout.addWidget(net_lbl)

        qr_holder = QFrame()
        qr_holder.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border-radius: 14px; border: 1px solid rgba(255, 255, 255, 220); }"
        )
        qr_lay = QVBoxLayout(qr_holder)
        qr_lay.setContentsMargins(12, 12, 12, 12)
        qr_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        qr_lbl = QLabel()
        qr_pm = render_qr_pixmap(address, pixel_size=244, quiet_modules=3)
        qr_lbl.setPixmap(qr_pm)
        qr_lbl.setFixedSize(qr_pm.size())
        qr_lay.addWidget(qr_lbl)

        holder_row = QHBoxLayout()
        holder_row.addStretch(1)
        holder_row.addWidget(qr_holder)
        holder_row.addStretch(1)
        self.body_layout.addLayout(holder_row)

        addr_edit = QLineEdit(address)
        addr_edit.setReadOnly(True)
        addr_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        addr_edit.setFixedHeight(32)
        addr_edit.setCursorPosition(0)
        addr_edit.setStyleSheet(
            "font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 10.2px; padding: 3px 8px;"
        )
        self.body_layout.addWidget(addr_edit)

        self.body_layout.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_copy = QPushButton("Copy Address")
        self.btn_copy.setObjectName("wizPrimary")
        self.btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy.clicked.connect(lambda: self._copy_addr(address))

        btn_close = QPushButton("Close")
        btn_close.setObjectName("wizSecondary")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(self.btn_copy, 1)
        btn_row.addWidget(btn_close)
        self.body_layout.addLayout(btn_row)

    def _copy_addr(self, address: str):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(address)
        self.btn_copy.setText("Copied!")
        QTimer.singleShot(1400, lambda: self.btn_copy.setText("Copy Address"))


class About01GateDialog(_GlassWizardBase):
    """Compact Liquid Glass About, Keyboard Shortcuts, and Donate card for 01GATE Player."""

    def __init__(
        self,
        app_icon: QIcon,
        color_theme: str = DEFAULT_COLOR_THEME,
        glass_mode: str = "liquid",
        glass_opacity: int = 38,
        parent=None,
    ):
        super().__init__(
            "ABOUT",
            616,
            548,
            app_icon,
            color_theme=color_theme,
            glass_mode="deep",
            glass_opacity=max(94, glass_opacity),
            parent=parent,
        )

        # Tighten shared wizard outer spacing for a crisp, compact About card
        self.body_layout.setContentsMargins(16, 10, 16, 12)
        self.body_layout.setSpacing(7)
        self.btn_win_close.setFixedSize(30, 24)

        # Brand hero + version grouped tightly with minimal vertical gap
        hero_box = QWidget()
        hero_box_lay = QVBoxLayout(hero_box)
        hero_box_lay.setContentsMargins(0, 0, 0, 2)
        hero_box_lay.setSpacing(2)

        hero_row = QHBoxLayout()
        hero_row.setContentsMargins(0, 0, 0, 0)
        hero_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_row.setSpacing(8)

        wm_pm = get_brand_wordmark_pixmap(22, opacity=1.0, color_theme=self._color_theme)
        if not wm_pm.isNull():
            wm_lbl = QLabel()
            wm_lbl.setPixmap(wm_pm)
            wm_lbl.setFixedSize(wm_pm.size())
            hero_row.addWidget(wm_lbl)

        player_lbl = QLabel("PLAYER")
        player_lbl.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", sans-serif;'
            "font-size: 15px; font-weight: 600; letter-spacing: 2.5px; color: #DCE6E0;"
        )
        hero_row.addWidget(player_lbl)
        hero_box_lay.addLayout(hero_row)

        ver_lbl = QLabel(f"Version {APP_VERSION}  ·  Free & Open Source  ·  Liquid Glass Media Player")
        ver_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ver_lbl.setObjectName("wizSub")
        ver_lbl.setStyleSheet("font-size: 11.8px; color: #A6B8AE;")
        hero_box_lay.addWidget(ver_lbl)
        self.body_layout.addWidget(hero_box)

        # Compact 01gate.com & GitHub card
        gw_card = LiquidGlassPanel(variant="card")
        gw_card.set_corner_radius(11.0)
        gw_card.set_glass_style(self._glass_mode, max(44, self._glass_opacity), self._color_theme)
        gw_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        gw_lay = QVBoxLayout(gw_card)
        gw_lay.setContentsMargins(12, 8, 12, 9)
        gw_lay.setSpacing(6)

        gw_desc = QLabel("01gate.com — one API key for top AI models · save 70%.")
        gw_desc.setWordWrap(True)
        gw_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        gw_desc.setStyleSheet("color: #DCE8E1; font-size: 12.2px;")
        gw_lay.addWidget(gw_desc)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        btn_site = QPushButton("01gate.com")
        btn_site.setObjectName("wizPrimary")
        btn_site.setFixedHeight(30)
        btn_site.setStyleSheet("padding: 4px 14px; font-size: 12.5px;")
        btn_site.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_site.setToolTip(SITE_URL)
        btn_site.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SITE_URL)))

        btn_gh = QPushButton("GitHub")
        btn_gh.setObjectName("wizSecondary")
        btn_gh.setFixedHeight(30)
        btn_gh.setStyleSheet("padding: 4px 14px; font-size: 12.5px;")
        btn_gh.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_gh.setToolTip(GITHUB_PROFILE_URL)
        btn_gh.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(GITHUB_PROFILE_URL)))

        btn_row.addWidget(btn_site, 1)
        btn_row.addWidget(btn_gh, 1)
        gw_lay.addLayout(btn_row)
        self.body_layout.addWidget(gw_card)

        # Keyboard shortcuts reference card
        kb_card = LiquidGlassPanel(variant="card")
        kb_card.set_corner_radius(11.0)
        kb_card.set_glass_style(self._glass_mode, max(44, self._glass_opacity), self._color_theme)
        kb_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        kb_lay = QVBoxLayout(kb_card)
        kb_lay.setContentsMargins(12, 7, 12, 8)
        kb_lay.setSpacing(4)

        kb_hdr = QLabel("KEYBOARD SHORTCUTS")
        kb_hdr.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace;'
            "font-size: 10.5px; font-weight: 700; letter-spacing: 2px; color: #9BB0A5;"
        )
        kb_lay.addWidget(kb_hdr)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)

        shortcuts = [
            ("Space", "Play / Pause"),
            ("Hold LMB", "Hold for 2× speed"),
            ("I  /  Ctrl+I", "Mini PiP / Auto-Mini"),
            ("Alt+I", "Move PiP corner"),
            ("G  /  Ctrl+↑↓", "Glass mode / Opacity"),
            ("T  /  R-Click", "Cycle themes / Palette"),
            ("←/→ or ↺5/↻5", "5s (Dbl/Shift: 30s)"),
            ("F  /  P", "Fullscreen / Playlist"),
            ("Home  /  R", "Restart from 00:00"),
            ("A  /  S  /  L", "Audio / Subs / Log"),
        ]
        for idx, (key_txt, desc_txt) in enumerate(shortcuts):
            col_group = idx % 2
            row_i = idx // 2
            k_lbl = QLabel(key_txt)
            k_lbl.setObjectName("wizKey")
            d_lbl = QLabel(desc_txt)
            d_lbl.setObjectName("wizKeyDesc")
            grid.addWidget(k_lbl, row_i, col_group * 2)
            grid.addWidget(d_lbl, row_i, col_group * 2 + 1)

        kb_lay.addLayout(grid)
        self.body_layout.addWidget(kb_card)

        # Donate section directly below keyboard shortcuts (addresses + live QR codes)
        dn_card = LiquidGlassPanel(variant="card")
        dn_card.set_corner_radius(11.0)
        dn_card.set_glass_style(self._glass_mode, max(44, self._glass_opacity), self._color_theme)
        dn_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        dn_lay = QVBoxLayout(dn_card)
        dn_lay.setContentsMargins(12, 7, 12, 8)
        dn_lay.setSpacing(4)

        dn_hdr_row = QHBoxLayout()
        dn_hdr_row.setContentsMargins(0, 0, 0, 0)
        dn_hdr = QLabel("DONATE")
        dn_hdr.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace;'
            "font-size: 10.5px; font-weight: 700; letter-spacing: 2px; color: #9BB0A5;"
        )
        dn_hint = QLabel("USDT preferred on BSC (BEP-20)  ·  native coins welcome")
        dn_hint.setStyleSheet("font-size: 10.2px; color: #92A89C;")
        dn_hdr_row.addWidget(dn_hdr)
        dn_hdr_row.addStretch(1)
        dn_hdr_row.addWidget(dn_hint)
        dn_lay.addLayout(dn_hdr_row)

        for label, net_note, addr in DONATION_WALLETS:
            w_row = QHBoxLayout()
            w_row.setSpacing(6)

            lbl_box = QWidget()
            lbl_box.setFixedWidth(104)
            lbl_lay = QVBoxLayout(lbl_box)
            lbl_lay.setContentsMargins(0, 0, 0, 0)
            lbl_lay.setSpacing(0)

            w_lbl = QLabel(label)
            w_lbl.setObjectName("wizKey")
            w_lbl.setToolTip(net_note)

            w_sub = QLabel(net_note)
            w_sub.setStyleSheet("font-size: 9.0px; color: #8CA296;")
            w_sub.setToolTip(net_note)

            lbl_lay.addWidget(w_lbl)
            lbl_lay.addWidget(w_sub)

            w_edit = QLineEdit(addr)
            w_edit.setReadOnly(True)
            w_edit.setCursorPosition(0)
            w_edit.setFixedHeight(26)
            w_edit.setToolTip(f"{label} ({net_note})\n{addr}")
            w_edit.setStyleSheet(
                "font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 10.4px; padding: 2px 7px;"
            )

            qr_btn = QPushButton("QR")
            qr_btn.setObjectName("wizSecondary")
            qr_btn.setFixedSize(40, 26)
            qr_btn.setStyleSheet("padding: 1px 4px; font-size: 10.8px; font-weight: 600;")
            qr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            qr_btn.setToolTip(f"Show QR code for {label}")
            qr_btn.clicked.connect(
                lambda _c=False, lb=label, nn=net_note, a=addr: self._open_qr_dialog(lb, nn, a)
            )

            w_btn = QPushButton("Copy")
            w_btn.setObjectName("wizSecondary")
            w_btn.setFixedSize(54, 26)
            w_btn.setStyleSheet("padding: 1px 6px; font-size: 10.8px;")
            w_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            w_btn.clicked.connect(lambda _c=False, a=addr, b=w_btn: self._copy_wallet(a, b))

            w_row.addWidget(lbl_box)
            w_row.addWidget(w_edit, 1)
            w_row.addWidget(qr_btn)
            w_row.addWidget(w_btn)
            dn_lay.addLayout(w_row)

        self.body_layout.addWidget(dn_card)

        # Compact footer row
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 1, 0, 0)
        foot_lbl = QLabel("01gate.com  ·  github.com/01gate-dev")
        foot_lbl.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace; font-size: 10.8px; color: #8A9D93;'
        )
        btn_close = QPushButton("Close")
        btn_close.setObjectName("wizSecondary")
        btn_close.setFixedHeight(28)
        btn_close.setStyleSheet("padding: 3px 14px; font-size: 12px;")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)

        foot.addWidget(foot_lbl)
        foot.addStretch(1)
        foot.addWidget(btn_close)
        self.body_layout.addLayout(foot)

        # Fit dialog tightly to its exact natural height (handles 100%-150% DPI scaling cleanly)
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)
        self.body_layout.activate()
        lay = self.layout()
        natural_h = lay.heightForWidth(616) if (lay is not None and lay.hasHeightForWidth()) else self.body_layout.sizeHint().height()
        if natural_h <= 0:
            natural_h = self.body_layout.sizeHint().height()
        self.setFixedSize(616, max(480, natural_h))

    def _open_qr_dialog(self, label: str, networks_note: str, address: str):
        dlg = DonateQrDialog(
            label=label,
            networks_note=networks_note,
            address=address,
            app_icon=self._app_icon,
            color_theme=self._color_theme,
            parent=self,
        )
        geo = self.frameGeometry()
        dlg.move(geo.center() - dlg.rect().center())
        dlg.exec()

    def _copy_wallet(self, address: str, btn: QPushButton):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(address)
        btn.setText("Copied")
        QTimer.singleShot(1400, lambda b=btn: b.setText("Copy"))

class _SwatchButton(QPushButton):
    """Circular glowing swatch dot for the right-click Color Theme Palette popup."""

    def __init__(self, theme_id: str, is_selected: bool, parent=None):
        super().__init__("", parent)
        self.theme_id = theme_id
        self.is_selected = is_selected
        self.swatch_color = QColor(_get_theme(theme_id)["swatch"])
        self._hovered = False
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(_get_theme(theme_id)["label"])
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self.is_selected or self._hovered:
            ring_pen = QPen(QColor("#FFFFFF" if self.is_selected else "#C8D6CE"), 1.6 if self.is_selected else 1.2)
            painter.setPen(ring_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), 11.2, 11.2)

        r = 8.4 if (self.is_selected or self._hovered) else 7.6
        grad = QRadialGradient(QPointF(cx - 2.4, cy - 2.4), r * 1.6)
        grad.setColorAt(0.0, self.swatch_color.lighter(135))
        grad.setColorAt(0.65, self.swatch_color)
        grad.setColorAt(1.0, self.swatch_color.darker(130))
        painter.setPen(QPen(QColor(255, 255, 255, 115), 0.9))
        painter.setBrush(QBrush(grad))
        painter.drawEllipse(QPointF(cx, cy), r, r)
        painter.end()


class ThemePickerPopup(QDialog):
    """Compact Liquid Glass color palette popup triggered by right-clicking the theme button."""

    def __init__(self, player: "ApexMediaPlayer", active_theme: str, glass_mode: str, glass_opacity: int):
        super().__init__(player)
        self._player = player
        self._active_theme = _normalize_color_theme(active_theme)
        self._glass_mode = _normalize_glass_mode(glass_mode)
        self._glass_opacity = max(92, min(100, int(glass_opacity)))
        self._dwm_applied = False

        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.root = LiquidGlassRoot()
        outer.addWidget(self.root)

        lay = QVBoxLayout(self.root)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(7)

        hdr = QLabel("COLOR THEMES")
        hdr.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace;'
            "font-size: 11px; font-weight: 700; letter-spacing: 2px; color: #C6D4CC;"
        )
        lay.addWidget(hdr)

        for group_name, theme_ids in COLOR_THEME_GROUPS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            glbl = QLabel(group_name)
            glbl.setFixedWidth(84)
            glbl.setStyleSheet(
                'font-family: "Cascadia Mono", "Consolas", monospace;'
                "font-size: 10px; font-weight: 600; color: #9BB0A5;"
            )
            row.addWidget(glbl)
            for tid in theme_ids:
                sw = _SwatchButton(tid, tid == self._active_theme, self)
                sw.clicked.connect(lambda _c=False, t=tid: self._choose(t))
                row.addWidget(sw)
            row.addStretch(1)
            lay.addLayout(row)

        self.adjustSize()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            has_blur, has_corners = set_windows_acrylic_blur(
                int(self.winId()),
                blur_enabled=True,
                round_corners=True,
                glass_mode=self._glass_mode,
                glass_opacity=self._glass_opacity,
                color_theme=self._active_theme,
            )
            self.root.set_glass_state(
                8.0 if has_corners else 12.0,
                has_blur,
                False,
                "deep",
                self._glass_opacity,
                self._active_theme,
            )

    def _choose(self, theme_id: str):
        self._player.set_color_theme(theme_id, show_osd=True)
        self.accept()


class GlassControlPopup(QDialog):
    """Compact Liquid Glass mode & live opacity slider popover triggered by the droplet button."""

    _MODE_ITEMS = (
        ("liquid", "Liquid"),
        ("clear", "Clear"),
        ("frosted", "Frosted"),
        ("deep", "Deep"),
    )
    _OPACITY_PRESETS = (15, 30, 60, 85, 100)

    def __init__(self, player: "ApexMediaPlayer", color_theme: str, glass_mode: str, glass_opacity: int):
        super().__init__(player)
        self._player = player
        self._color_theme = _normalize_color_theme(color_theme)
        self._glass_mode = _normalize_glass_mode(glass_mode)
        self._glass_opacity = max(10, min(100, int(glass_opacity)))
        self._dwm_applied = False

        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.root = LiquidGlassRoot()
        outer.addWidget(self.root)

        lay = QVBoxLayout(self.root)
        lay.setContentsMargins(14, 12, 14, 13)
        lay.setSpacing(9)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr = QLabel("GLASS & OPACITY")
        hdr.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace;'
            "font-size: 11px; font-weight: 700; letter-spacing: 2px; color: #C6D4CC;"
        )
        self.val_lbl = QLabel(f"{self._glass_opacity}%")
        self.val_lbl.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace;'
            f"font-size: 12px; font-weight: 700; color: {_get_theme(self._color_theme)['swatch']};"
        )
        hdr_row.addWidget(hdr)
        hdr_row.addStretch(1)
        hdr_row.addWidget(self.val_lbl)
        lay.addLayout(hdr_row)

        # 4 glass mode selector pills
        modes_row = QHBoxLayout()
        modes_row.setContentsMargins(0, 0, 0, 0)
        modes_row.setSpacing(6)
        self._mode_buttons: Dict[str, LiquidGlassButton] = {}
        for mid, mlabel in self._MODE_ITEMS:
            btn = LiquidGlassButton(
                "",
                variant="subtle",
                color_idle="#B8C8BF",
                color_hover="#FFFFFF",
                color_pressed="#8A9C92",
                color_active="#FFFFFF",
                label_text=mlabel,
            )
            btn.setFixedSize(64, 28)
            btn.set_corner_radius(8.0)
            btn.set_label_font_size(11)
            btn.set_glass_style("deep", 92, self._color_theme)
            btn.setProperty("active", mid == self._glass_mode)
            btn.clicked.connect(lambda _c=False, m=mid: self._select_mode(m))
            self._mode_buttons[mid] = btn
            modes_row.addWidget(btn)
        lay.addLayout(modes_row)

        # Live opacity slider (10% = ultra-transparent .. 100% = solid opaque)
        sl_row = QHBoxLayout()
        sl_row.setContentsMargins(0, 2, 0, 0)
        sl_row.setSpacing(8)
        min_lbl = QLabel("10%")
        min_lbl.setStyleSheet('font-family: "Cascadia Mono", "Consolas", monospace; font-size: 10px; color: #90A49A;')
        max_lbl = QLabel("100%")
        max_lbl.setStyleSheet('font-family: "Cascadia Mono", "Consolas", monospace; font-size: 10px; color: #90A49A;')

        self.opacity_slider = LiquidGlassSlider(Qt.Orientation.Horizontal, wheel_step=5)
        self.opacity_slider.setRange(10, 100)
        self.opacity_slider.setValue(self._glass_opacity)
        self.opacity_slider.setSingleStep(5)
        self.opacity_slider.setPageStep(10)
        self.opacity_slider.set_color_theme(self._color_theme)
        self.opacity_slider.apply_scale(0.92)
        self.opacity_slider.setFixedHeight(22)
        self.opacity_slider.setToolTip("Adjust window opacity (10% = clear glass, 100% = solid)")
        self.opacity_slider.sliderMoved.connect(self._on_slider_moved)
        self.opacity_slider.sliderReleased.connect(self._on_slider_released)

        sl_row.addWidget(min_lbl)
        sl_row.addWidget(self.opacity_slider, 1)
        sl_row.addWidget(max_lbl)
        lay.addLayout(sl_row)

        # Quick opacity preset pills
        pre_row = QHBoxLayout()
        pre_row.setContentsMargins(0, 0, 0, 0)
        pre_row.setSpacing(5)
        self._preset_buttons: Dict[int, LiquidGlassButton] = {}
        for pct in self._OPACITY_PRESETS:
            pbtn = LiquidGlassButton(
                "",
                variant="subtle",
                color_idle="#A6B8AE",
                color_hover="#FFFFFF",
                color_pressed="#82948A",
                color_active="#FFFFFF",
                label_text=f"{pct}%",
            )
            pbtn.setFixedHeight(23)
            pbtn.set_corner_radius(7.0)
            pbtn.set_label_font_size(10)
            pbtn.set_glass_style("deep", 92, self._color_theme)
            pbtn.setProperty("active", pct == self._glass_opacity)
            pbtn.clicked.connect(lambda _c=False, v=pct: self._apply_preset(v))
            self._preset_buttons[pct] = pbtn
            pre_row.addWidget(pbtn, 1)
        lay.addLayout(pre_row)

        self.setFixedWidth(296)
        self.adjustSize()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            has_blur, has_corners = set_windows_acrylic_blur(
                int(self.winId()),
                blur_enabled=True,
                round_corners=True,
                glass_mode="deep",
                glass_opacity=94,
                color_theme=self._color_theme,
            )
            self.root.set_glass_state(
                8.0 if has_corners else 12.0,
                has_blur,
                False,
                "deep",
                94,
                self._color_theme,
            )

    def _sync_highlights(self):
        for mid, btn in self._mode_buttons.items():
            btn.setProperty("active", mid == self._glass_mode)
            btn.update()
        for pct, btn in self._preset_buttons.items():
            btn.setProperty("active", pct == self._glass_opacity)
            btn.update()
        self.val_lbl.setText(f"{self._glass_opacity}%")

    def _select_mode(self, mode: str):
        self._glass_mode = _normalize_glass_mode(mode)
        self._sync_highlights()
        self._player.set_glass_mode(self._glass_mode, show_osd=False)

    def _on_slider_moved(self, val: int):
        v = max(10, min(100, int(val)))
        if v == self._glass_opacity:
            return
        self._glass_opacity = v
        self._sync_highlights()
        self._player.set_glass_opacity(v, show_osd=False, persist=False)

    def _on_slider_released(self):
        v = max(10, min(100, int(self.opacity_slider.value())))
        self._glass_opacity = v
        self._sync_highlights()
        self._player.set_glass_opacity(v, show_osd=False, persist=True)

    def _apply_preset(self, pct: int):
        self._glass_opacity = max(10, min(100, int(pct)))
        self.opacity_slider.blockSignals(True)
        self.opacity_slider.setValue(self._glass_opacity)
        self.opacity_slider.blockSignals(False)
        self._sync_highlights()
        self._player.set_glass_opacity(self._glass_opacity, show_osd=False, persist=True)

    def closeEvent(self, event):
        self._player.resume_store.set_glass_opacity(self._glass_opacity)
        super().closeEvent(event)


class SpeedControlPopup(QDialog):
    """Compact Liquid Glass playback speed selector popup (0.5x, 0.75x, 1x, 1.25x, 1.5x, 2x, 3x)."""

    def __init__(self, player: "ApexMediaPlayer", color_theme: str, current_pct: int):
        super().__init__(player)
        self._player = player
        self._color_theme = _normalize_color_theme(color_theme)
        self._current_pct = int(current_pct)
        self._dwm_applied = False

        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.root = LiquidGlassRoot()
        outer.addWidget(self.root)

        lay = QVBoxLayout(self.root)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(4)

        hdr = QLabel("SPEED")
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", monospace;'
            "font-size: 10px; font-weight: 700; letter-spacing: 2px; color: #9CB2A6; padding-bottom: 2px;"
        )
        lay.addWidget(hdr)

        for pct, label in SPEED_PRESETS:
            btn = LiquidGlassButton(
                "",
                variant="subtle",
                color_idle="#C6D4CC",
                color_hover="#FFFFFF",
                color_pressed="#8A9C92",
                color_active="#FFFFFF",
                label_text=f"{label}  ·  Normal" if pct == 100 else label,
            )
            btn.setFixedSize(118, 28)
            btn.set_corner_radius(8.0)
            btn.set_label_font_size(11)
            btn.set_glass_style("deep", 94, self._color_theme)
            btn.setProperty("active", pct == self._current_pct)
            btn.clicked.connect(lambda _c=False, p=pct: self._pick(p))
            lay.addWidget(btn)

        self.adjustSize()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            has_blur, has_corners = set_windows_acrylic_blur(
                int(self.winId()),
                blur_enabled=True,
                round_corners=True,
                glass_mode="deep",
                glass_opacity=95,
                color_theme=self._color_theme,
            )
            self.root.set_glass_state(
                8.0 if has_corners else 12.0,
                has_blur,
                False,
                "deep",
                95,
                self._color_theme,
            )

    def _pick(self, pct: int):
        self._player.set_speed_preset(pct)
        self.accept()


class _GlassCheckBox(QCheckBox):
    """Crisp vector-painted checkbox so checked ticks are always sharp and unmistakable."""

    def __init__(self, text: str, theme_id: str = DEFAULT_COLOR_THEME, parent=None):
        super().__init__(text, parent)
        self._theme_id = _normalize_color_theme(theme_id)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        box_s = 16.0
        cy = self.height() / 2.0
        box = QRectF(1.0, cy - box_s / 2.0, box_s, box_s)
        th = _get_theme(self._theme_id)

        if self.isChecked():
            fill = _rgba(th["accent"], 240) if self.isEnabled() else _rgba(th["accent"], 150)
            border = QColor(255, 255, 255, 195 if self.isEnabled() else 105)
        else:
            fill = _rgba(th["deep"], 180)
            border = QColor(255, 255, 255, 110 if self.isEnabled() else 60)

        painter.setBrush(QBrush(fill))
        painter.setPen(QPen(border, 1.15))
        painter.drawRoundedRect(box, 4.5, 4.5)

        if self.isChecked():
            tick_col = QColor(255, 255, 255, 255 if self.isEnabled() else 165)
            tick_pen = QPen(tick_col, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(tick_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            p1 = QPointF(box.left() + 3.6, box.top() + 8.3)
            p2 = QPointF(box.left() + 6.8, box.top() + 11.7)
            p3 = QPointF(box.left() + 12.6, box.top() + 4.7)
            painter.drawPolyline(QPolygonF([p1, p2, p3]))

        text_col = QColor("#E0EAE4") if self.isEnabled() else QColor("#8DA096")
        painter.setPen(text_col)
        painter.setFont(self.font())
        text_rect = QRectF(box.right() + 9.0, 0.0, max(0.0, self.width() - box.right() - 10.0), float(self.height()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        painter.end()


class ApexSetupWizard(_GlassWizardBase):
    """Human-friendly Liquid Glass Setup Wizard for 01GATE Player (English UI)."""

    def __init__(self, source_script: str, app_icon: QIcon):
        super().__init__(f"{APP_SHORT_NAME}  PLAYER  SETUP", 584, 535, app_icon, color_theme="racing", glass_mode="deep", glass_opacity=100)
        self.source_script = os.path.abspath(source_script)
        self.worker: Optional[SetupWorker] = None
        self.installed_target: Optional[str] = None
        self.installed_is_exe = False
        self.existing_dir = _get_existing_install_dir()

        # Brand wordmark header inside setup
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        wm_pm = get_brand_wordmark_pixmap(22, opacity=1.0, color_theme=self._color_theme)
        if not wm_pm.isNull():
            wm_lbl = QLabel()
            wm_lbl.setPixmap(wm_pm)
            wm_lbl.setFixedSize(wm_pm.size())
            brand_row.addWidget(wm_lbl)
        pl_lbl = QLabel(f"PLAYER  v{APP_VERSION}")
        pl_lbl.setStyleSheet(
            'font-family: "Cascadia Mono", "Consolas", sans-serif;'
            "font-size: 13px; font-weight: 600; letter-spacing: 2px; color: #C2D2C9;"
        )
        brand_row.addWidget(pl_lbl)
        brand_row.addStretch(1)
        self.body_layout.addLayout(brand_row)

        sub = QLabel(
            "Liquid Glass audio & video player with Auto-Mini PiP, 34 themes, and smooth playback controls.\n"
            "Installs for the current user — no administrator rights required."
        )
        sub.setObjectName("wizSub")
        sub.setWordWrap(True)
        self.body_layout.addWidget(sub)

        self.options_card = LiquidGlassPanel(variant="card")
        self.options_card.set_corner_radius(12.0)
        self.options_card.set_glass_style("deep", 95, self._color_theme)
        card_lay = QVBoxLayout(self.options_card)
        card_lay.setContentsMargins(14, 12, 14, 12)
        card_lay.setSpacing(8)

        dir_lbl = QLabel("Install folder:")
        dir_lbl.setObjectName("wizSub")
        card_lay.addWidget(dir_lbl)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.dir_edit = QLineEdit(self.existing_dir or _default_install_dir())
        self.dir_edit.setFixedHeight(36)
        self.dir_edit.setCursorPosition(0)
        self.dir_edit.setToolTip(self.dir_edit.text())
        self.dir_edit.textChanged.connect(lambda txt: self.dir_edit.setToolTip(txt))
        self.btn_browse = QPushButton("Browse...")
        self.btn_browse.setObjectName("wizSecondary")
        self.btn_browse.setFixedHeight(36)
        self.btn_browse.setMinimumWidth(96)
        self.btn_browse.setStyleSheet("padding: 0px 14px;")
        self.btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(self.btn_browse)
        card_lay.addLayout(dir_row)

        self.cb_exe = _GlassCheckBox(f"Build standalone {APP_EXE_BASENAME}.exe (no console window, native icon)")
        self.cb_exe.setChecked(True)
        self.cb_desktop = _GlassCheckBox("Create Desktop shortcut")
        self.cb_desktop.setChecked(True)
        self.cb_start = _GlassCheckBox(f"Add to Start Menu ({APP_NAME} + Uninstall)")
        self.cb_start.setChecked(True)
        self.cb_assoc = _GlassCheckBox("Register video & audio file associations (mp4, mkv, avi, mp3, wav...)")
        self.cb_assoc.setChecked(True)
        self.cb_codecs = _GlassCheckBox("Install isolated FFmpeg codec pack (never touches K-Lite)")
        self.cb_codecs.setChecked(True)

        for cb in (self.cb_exe, self.cb_desktop, self.cb_start, self.cb_assoc, self.cb_codecs):
            cb.setFixedHeight(24)
            card_lay.addWidget(cb)

        if getattr(sys, "frozen", False):
            self.cb_exe.hide()
            self.cb_codecs.hide()

        self.body_layout.addWidget(self.options_card)

        self.progress_box = QWidget()
        prog_lay = QVBoxLayout(self.progress_box)
        prog_lay.setContentsMargins(0, 2, 0, 0)
        prog_lay.setSpacing(6)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("wizStatus")
        self.status_lbl.setWordWrap(True)
        self.prog_bar = QProgressBar()
        self.prog_bar.setRange(0, 100)
        self.prog_bar.setValue(0)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFixedHeight(88)
        self.log_view.hide()

        self.cb_launch_after = _GlassCheckBox(f"Launch {APP_NAME} when setup finishes")
        self.cb_launch_after.setFixedHeight(24)
        self.cb_launch_after.setChecked(True)
        self.cb_launch_after.hide()

        self.cb_open_defaults = _GlassCheckBox("Open Windows Default Apps settings")
        self.cb_open_defaults.setFixedHeight(24)
        self.cb_open_defaults.setChecked(True)
        self.cb_open_defaults.hide()

        prog_lay.addWidget(self.status_lbl)
        prog_lay.addWidget(self.prog_bar)
        prog_lay.addWidget(self.log_view)
        prog_lay.addWidget(self.cb_launch_after)
        prog_lay.addWidget(self.cb_open_defaults)
        self.progress_box.hide()
        self.body_layout.addWidget(self.progress_box)

        self.body_layout.addStretch(1)

        # Subtle clickable project links in setup footer (never auto-opens browser)
        link_row = QHBoxLayout()
        link_row.setContentsMargins(0, 0, 0, 0)
        link_row.setSpacing(4)
        lbl_by = QLabel("by")
        lbl_by.setStyleSheet("color: #7E9488; font-size: 11.5px;")
        btn_lnk_site = QPushButton("01gate.com")
        btn_lnk_site.setObjectName("wizLink")
        btn_lnk_site.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_lnk_site.setToolTip(f"Unified AI API Gateway — {SITE_URL}")
        btn_lnk_site.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SITE_URL)))
        lbl_dot = QLabel("·")
        lbl_dot.setStyleSheet("color: #7E9488; font-size: 11.5px;")
        btn_lnk_gh = QPushButton("github.com/01gate-dev")
        btn_lnk_gh.setObjectName("wizLink")
        btn_lnk_gh.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_lnk_gh.setToolTip(GITHUB_PROFILE_URL)
        btn_lnk_gh.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(GITHUB_PROFILE_URL)))
        link_row.addWidget(lbl_by)
        link_row.addWidget(btn_lnk_site)
        link_row.addWidget(lbl_dot)
        link_row.addWidget(btn_lnk_gh)
        link_row.addStretch(1)
        self.body_layout.addLayout(link_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_details = QPushButton("Details")
        self.btn_details.setObjectName("wizSecondary")
        self.btn_details.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_details.clicked.connect(self._toggle_details)
        self.btn_details.hide()

        self.btn_uninstall_existing = QPushButton("Uninstall")
        self.btn_uninstall_existing.setObjectName("wizDanger")
        self.btn_uninstall_existing.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_uninstall_existing.clicked.connect(self._run_uninstall_from_setup)
        self.btn_uninstall_existing.setVisible(self.existing_dir is not None)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("wizSecondary")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_install = QPushButton("Update" if self.existing_dir else "Install")
        self.btn_install.setObjectName("wizPrimary")
        self.btn_install.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install.clicked.connect(self._start_install)

        self.btn_finish = QPushButton("Finish")
        self.btn_finish.setObjectName("wizPrimary")
        self.btn_finish.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_finish.clicked.connect(self._finish_and_launch)
        self.btn_finish.hide()

        btn_row.addWidget(self.btn_details)
        btn_row.addWidget(self.btn_uninstall_existing)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_install)
        btn_row.addWidget(self.btn_finish)
        self.body_layout.addLayout(btn_row)
        self._sync_wizard_height()

    def _browse_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, f"Choose {APP_NAME} install folder", self.dir_edit.text())
        if chosen:
            if os.path.basename(chosen).lower() != APP_NAME.lower():
                chosen = os.path.join(chosen, APP_NAME)
            self.dir_edit.setText(chosen)

    def _sync_wizard_height(self):
        frozen = getattr(sys, "frozen", False)
        if not self.options_card.isVisible():
            h = 445 if self.log_view.isVisible() else 345
        elif self.progress_box.isVisible():
            h = (648 if frozen else 708) if self.log_view.isVisible() else (546 if frozen else 606)
        else:
            h = 475 if frozen else 535
        self.setFixedSize(self.width(), h)

    def _toggle_details(self):
        vis = not self.log_view.isVisible()
        self.log_view.setVisible(vis)
        self.btn_details.setText("Hide Log" if vis else "Details")
        self._sync_wizard_height()

    def _run_uninstall_from_setup(self):
        dlg = ApexUninstallDialog(self._app_icon, install_dir=self.existing_dir)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.existing_dir = None
            self.btn_uninstall_existing.hide()
            self.btn_install.setText("Install")

    def _start_install(self):
        target_dir = self.dir_edit.text().strip()
        if not target_dir:
            return

        tmp_ico = os.path.join(tempfile.gettempdir(), f"01gate_setup_icon_{os.getpid()}.ico")
        try:
            export_app_ico(tmp_ico)
        except Exception as exc:
            self.status_lbl.setText(f"Icon export error: {exc}")
            return

        self.options_card.setEnabled(False)
        self.btn_install.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_win_close.setEnabled(False)
        self.btn_uninstall_existing.hide()
        self.progress_box.show()
        self.btn_details.show()
        self.status_lbl.setText("Preparing installation...")
        self.prog_bar.setValue(3)
        self._sync_wizard_height()

        self.worker = SetupWorker(
            source_script=self.source_script,
            install_dir=target_dir,
            build_exe=self.cb_exe.isChecked(),
            create_desktop=self.cb_desktop.isChecked(),
            create_start_menu=self.cb_start.isChecked(),
            register_assoc=self.cb_assoc.isChecked(),
            install_codecs=self.cb_codecs.isChecked(),
            ico_path=tmp_ico,
            parent=self,
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.log_line.connect(self.log_view.appendPlainText)
        self.worker.finished_ok.connect(self._on_ok)
        self.worker.finished_err.connect(self._on_err)
        self.worker.start()

    def _on_progress(self, pct: int, text: str):
        self.prog_bar.setValue(pct)
        self.status_lbl.setText(text)

    def _on_ok(self, target_path: str, is_exe: bool):
        self.installed_target = target_path
        self.installed_is_exe = is_exe
        self.options_card.hide()
        self.prog_bar.setValue(100)
        self.status_lbl.setText(f"{APP_NAME} installed successfully!\n{target_path}")
        self.cb_launch_after.show()
        self.cb_open_defaults.setVisible(self.cb_assoc.isChecked())
        self.btn_install.hide()
        self.btn_cancel.hide()
        self.btn_finish.show()
        self.btn_win_close.setEnabled(True)
        self._sync_wizard_height()

    def _on_err(self, err_text: str):
        self.options_card.setEnabled(True)
        self.btn_install.setEnabled(True)
        self.btn_cancel.setEnabled(True)
        self.btn_win_close.setEnabled(True)
        self.status_lbl.setText(f"Installation error: {err_text}")
        self.log_view.show()
        self.btn_details.setText("Hide Log")
        self._sync_wizard_height()

    def _finish_and_launch(self):
        if self.cb_open_defaults.isVisible() and self.cb_open_defaults.isChecked():
            try:
                os.startfile(f"ms-settings:defaultapps?registeredAppUser={APP_NAME}")
            except Exception:
                try:
                    os.startfile("ms-settings:defaultapps")
                except Exception:
                    pass

        if self.cb_launch_after.isChecked() and self.installed_target and os.path.exists(self.installed_target):
            try:
                if self.installed_is_exe:
                    subprocess.Popen(
                        [self.installed_target],
                        cwd=os.path.dirname(self.installed_target),
                        close_fds=True,
                    )
                else:
                    py_dir = os.path.dirname(os.path.abspath(sys.executable))
                    pyw = os.path.join(py_dir, "pythonw.exe")
                    launcher = pyw if os.path.exists(pyw) else os.path.abspath(sys.executable)
                    subprocess.Popen(
                        [launcher, self.installed_target],
                        cwd=os.path.dirname(self.installed_target),
                        close_fds=True,
                    )
            except Exception as exc:
                log_event("WARN", f"Failed to auto-launch {APP_NAME} after setup: {exc}")

        self.accept()


class ApexUninstallDialog(_GlassWizardBase):
    """Liquid Glass uninstaller for 01GATE Player (also invoked from Windows Installed Apps)."""

    def __init__(self, app_icon: QIcon, install_dir: Optional[str] = None):
        super().__init__(f"UNINSTALL  {APP_SHORT_NAME}", 475, 290, app_icon, color_theme="racing", glass_mode="deep", glass_opacity=100)
        self.install_dir = install_dir or _get_existing_install_dir() or _app_base_dir()
        self._did_uninstall = False

        self.msg_lbl = QLabel(
            f"Uninstall {APP_NAME} from this computer?\n\n"
            f"Folder: {self.install_dir}\n"
            "Your videos, music, and system K-Lite codecs will not be affected."
        )
        self.msg_lbl.setObjectName("wizSub")
        self.msg_lbl.setWordWrap(True)
        self.body_layout.addWidget(self.msg_lbl)

        self.cb_wipe_data = _GlassCheckBox("Also remove saved playback positions, settings, and logs")
        self.cb_wipe_data.setFixedHeight(24)
        self.cb_wipe_data.setChecked(False)
        self.body_layout.addWidget(self.cb_wipe_data)

        self.body_layout.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("wizSecondary")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_remove = QPushButton(f"Uninstall {APP_SHORT_NAME}")
        self.btn_remove.setObjectName("wizDanger")
        self.btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_remove.clicked.connect(self._perform_uninstall)

        self.btn_done = QPushButton("Close")
        self.btn_done.setObjectName("wizPrimary")
        self.btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_done.clicked.connect(self.accept)
        self.btn_done.hide()

        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_remove)
        btn_row.addWidget(self.btn_done)
        self.body_layout.addLayout(btn_row)

    def _perform_uninstall(self):
        self.btn_remove.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.cb_wipe_data.setEnabled(False)
        self.msg_lbl.setText(f"Uninstalling {APP_NAME}...")
        QApplication.processEvents()

        try:
            _request_running_player_quit()
            unregister_windows_associations()
            _unregister_windows_uninstaller()

            desktop_lnk = os.path.join(_windows_desktop_dir(), f"{APP_NAME}.lnk")
            if os.path.exists(desktop_lnk):
                try:
                    os.remove(desktop_lnk)
                except Exception:
                    pass

            sm_dir = _windows_start_menu_app_dir()
            if os.path.isdir(sm_dir):
                shutil.rmtree(sm_dir, ignore_errors=True)

            if self.cb_wipe_data.isChecked():
                data_dir = _app_data_dir()
                if os.path.isdir(data_dir):
                    shutil.rmtree(data_dir, ignore_errors=True)

            self._did_uninstall = True
            self.msg_lbl.setText(
                f"{APP_NAME} has been uninstalled.\n"
                "Shortcuts and Windows registry entries have been cleaned up."
            )
            self.cb_wipe_data.hide()
            self.btn_cancel.hide()
            self.btn_remove.hide()
            self.btn_done.show()
        except Exception as exc:
            self.msg_lbl.setText(f"Uninstall error: {exc}")
            self.btn_cancel.setEnabled(True)

    def done(self, result):
        if self._did_uninstall and self.install_dir:
            _schedule_install_dir_cleanup(self.install_dir)
        super().done(result)


def main():
    args = sys.argv[1:]

    if "--export-ico" in args:
        idx = args.index("--export-ico")
        out_path = args[idx + 1] if idx + 1 < len(args) else os.path.join(_app_base_dir(), "01gate_player.ico")
        export_app_ico(out_path)
        _safe_print(f"[{APP_NAME}] Icon exported: {out_path}")
        sys.exit(0)

    if "--register-video" in args or "--register-all" in args:
        inc_audio = "--register-all" in args
        open_cfg = "--no-settings" not in args
        ok, info = register_windows_associations(include_audio=inc_audio, open_settings=open_cfg)
        if ok:
            _safe_print(f"[{APP_NAME}] Registered successfully: {info}")
            sys.exit(0)
        else:
            _safe_print(f"[{APP_NAME}] Registration failed: {info}")
            sys.exit(1)

    if "--unregister" in args:
        ok, info = unregister_windows_associations()
        if ok:
            _safe_print(f"[{APP_NAME}] Unregistered Windows file associations.")
            sys.exit(0)
        else:
            _safe_print(f"[{APP_NAME}] Unregister failed: {info}")
            sys.exit(1)

    if "--setup" in args:
        if sys.platform == "win32":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
            except Exception:
                pass
        app = QApplication(sys.argv)
        app_icon = create_app_icon()
        app.setWindowIcon(app_icon)
        wiz = ApexSetupWizard(source_script=os.path.abspath(__file__), app_icon=app_icon)
        wiz.exec()
        sys.exit(0)

    if "--uninstall" in args:
        if sys.platform == "win32":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
            except Exception:
                pass
        app = QApplication(sys.argv)
        app_icon = create_app_icon()
        app.setWindowIcon(app_icon)
        dlg = ApexUninstallDialog(app_icon=app_icon)
        dlg.exec()
        sys.exit(0)

    file_args = [a for a in args if not a.startswith("--")]

    log_event(
        "INFO",
        f"=== {APP_NAME} v{APP_VERSION} start | frozen={getattr(sys, 'frozen', False)} | Python {sys.version.split()[0]} | PyQt {PYQT_VERSION_STR} | Qt {QT_VERSION_STR} | Log: {LOG_PATH} ===",
    )
    qInstallMessageHandler(_qt_message_handler)

    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass

    app = QApplication(sys.argv)

    if file_args and _send_to_existing_instance(file_args):
        sys.exit(0)

    app_icon = create_app_icon()
    app.setWindowIcon(app_icon)

    window = ApexMediaPlayer(app_icon=app_icon)
    window.start_ipc_server()
    app.aboutToQuit.connect(window.cleanup)
    app.installEventFilter(window)
    window.show()
    if file_args:
        window.open_external_files(file_args)
    rc = app.exec()
    log_event("INFO", f"=== {APP_NAME} exit (code={rc}) ===")
    sys.exit(rc)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        show_error_dialog(f"{APP_NAME} — Startup Error", traceback.format_exc())
        sys.exit(1)
