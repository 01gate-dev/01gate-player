# 01GATE Player

<p align="center">
  <img src="assets/01GATE.png" alt="01GATE" width="280" />
</p>

<p align="center">
  <strong>A modern Liquid Glass audio &amp; video player for Windows, macOS &amp; Linux — lightweight, transparent, ad-free, and open source.</strong>
</p>

<p align="center">
  <a href="https://01gate.com"><strong>01gate.com</strong></a> — one API key for top AI models · save 70%.
</p>

---

## Download v1.01 (Direct Links)

Pick the version for your OS — all binaries are compiled reproducibly from source via GitHub Actions:

| Platform | Direct Download | What It Does |
| :--- | :--- | :--- |
| **Windows Installer (Recommended)** | [**`01GATE_Player-Setup-x64.exe`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Setup-x64.exe) | **No Python required.** Launches the native green Liquid Glass Setup Wizard, installs without admin rights, creates Start Menu & Desktop shortcuts, registers file associations, and opens Windows Default Apps. |
| **Windows Source + Setup `.bat`** | [**`01GATE_Player-Source-Setup.zip`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Source-Setup.zip) | **~370 KB source archive.** Extract and double-click `01GATE_Player_Setup.bat` — automatically installs Python dependencies & builds `01GATE_Player.exe` locally via the Liquid Glass Setup Wizard (requires Python 3.10+). |
| **Windows Portable** | [**`01GATE_Player-Windows-x64.zip`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Windows-x64.zip) | **No installation.** Extract anywhere and run `01GATE_Player.exe` directly. |
| **macOS (Apple Silicon)** | [**`01GATE_Player-macOS-arm64.zip`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-macOS-arm64.zip) | Extract `01GATE Player.app` to `/Applications`. First launch (unsigned): `xattr -cr "/Applications/01GATE Player.app"`. |
| **Linux (x86_64)** | [**`01GATE_Player-Linux-x86_64.tar.gz`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Linux-x86_64.tar.gz) | Extract and run `./01GATE_Player/01GATE_Player`. |

*(All release files & SHA details: **[GitHub Releases v1.01](https://github.com/01gate-dev/01gate-player/releases/tag/v1.01)** · Official page: **[01gate.com/guides/soft/01gate-player/](https://01gate.com/guides/soft/01gate-player/)**)*

<p align="center">
  <img src="assets/screenshot.png" alt="01GATE Player — Liquid Glass UI" width="820" />
</p>

---

## Highlights

- **True Liquid Glass UI:** Four distinct glass finishes — glossy `LIQUID`, ultra-clean `CLEAR`, milky satin `FROSTED`, and smoked `DEEP` — plus a live **10%–100% Opacity Slider** popover (from crystal-clear glass to completely solid) with zero drag lag. Native Windows DWM Acrylic blur on Windows, smooth software Liquid Glass on macOS and Linux.
- **34 Curated Color Themes:** Greens (*British Racing Green*, *01GATE Mint*, *Menthol Ice*), Blues (*Tiffany Blue*, *Petronas Teal*, *Glacier*), Warms (*Papaya Orange*, *Coral Peach*, *Crimson Ruby*, *Amber Gold*, *Champagne*), Pinks (*Hot Barbie Pink*, *Sakura*), Purples, Neons (*Neon Mint*, *Cyber Yellow*), and Monochrome (*Pitch Black*, *Graphite Gray*, *Liquid Silver*, *Obsidian*, *Mocha Mousse*) — cycle with `T` or right-click the theme dot for the full palette.
- **Auto-Mini PiP (Always-on-Top):** When watching video in windowed mode and switching to another app (`Alt+Tab`), 01GATE Player automatically shrinks into a compact borderless Picture-in-Picture preview in a safe screen corner (away from window controls and browser tabs) and expands right back when you return.
- **YouTube-Style Speed & Seek Controls:** Dedicated **Back / Forward** buttons (`1× click = ±5s`, `double-click = ±30s`), compact **Speed Dropdown** (`0.5×`, `0.75×`, `1×`, `1.25×`, `1.5×`, `2×`, `3×`), fine 5% slider, plus **Hold Left Mouse Button** on video for temporary `2×` speed.
- **Smooth Audio & Smart Resume:** Soft de-click audio envelope eliminates pops/crackles on seek, pause, and track switch; automatically remembers exact playback positions across sessions.
- **Battery-Safe Display Keep-Awake:** Uses Windows `SetThreadExecutionState` so your laptop screen never dims while watching video on battery.
- **Zero Admin Rights Needed:** Installs cleanly into `%LOCALAPPDATA%\Programs\01GATE Player` on Windows with full file associations (video & audio) and standard *Installed Apps* uninstall support.

---

## Footprint, Resource Usage & Zero-Bloat Promise

- **Tiny Source Code:** The entire player is a single readable Python script (`01gate_player.py`, **~356 KB**, 8,632 lines); the full repository is under **410 KB**.
- **Standalone Build Size:** **~65–95 MB** compressed (**~140–190 MB** extracted) — includes the PyQt6 multimedia engine and an isolated FFmpeg fallback binary so it never touches or pollutes your system codecs.
- **Low RAM & CPU Usage (No Electron Overhead):**
  - *Idle / Audio playback:* **~55–90 MB RAM**, **< 1% CPU**.
  - *1080p Video playback:* **~110–190 MB RAM**, **~2–6% CPU** (hardware-accelerated via Qt6 / FFmpeg backend).
  - *When closed:* **0 MB RAM / 0% CPU** — no background services, no tray agents, no silent auto-updaters.
- **Zero Intrusive Ads & Zero Tracking:**
  - **No** banners, **no** pop-ups, **no** nag screens, **no** paywalls, **no** account login, **no** telemetry, and **no** background network calls.
  - The only mention of `01gate.com` is a quiet, non-intrusive card inside the optional **About (`F1`)** window.

---

## Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Space` | Play / Pause |
| `Hold LMB` (on video) | Hold for `2×` playback speed |
| `I` / `Ctrl+I` | Toggle Mini PiP / Toggle Auto-Mini on focus switch |
| `Alt+I` | Jump Mini PiP to the next safe screen corner |
| `G` / `Ctrl+↑` `Ctrl+↓` | Cycle Glass mode / Adjust Glass opacity (10%–100%) |
| `T` / `Shift+T` | Cycle 34 color themes (Right-click theme icon for palette) |
| `←` / `→` | Seek ±5s (`Shift` for ±30s) |
| `↑` / `↓` / `M` | Volume ±5% / Mute |
| `F` / `F11` / Double-click | Fullscreen |
| `P` | Toggle playlist |
| `Home` / `R` | Restart from `00:00` |
| `A` / `S` | Switch audio / subtitle tracks |
| `F1` / `L` | About & Shortcuts / Open error log |

---

## Installation

### Option 1 — Prebuilt Releases (No Python Required)
Direct downloads from **[Release v1.01](https://github.com/01gate-dev/01gate-player/releases/tag/v1.01)** (built automatically from source via GitHub Actions):

- **Windows Installer — Recommended:** [**`01GATE_Player-Setup-x64.exe`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Setup-x64.exe) — launches the native green Liquid Glass Setup Wizard (no admin rights, no Python required). Installs into `%LOCALAPPDATA%\Programs\01GATE Player`, creates Start Menu & Desktop shortcuts, registers video & audio file associations, opens Windows Default Apps, and adds a clean *Installed Apps* uninstaller.
- **Windows Portable:** [**`01GATE_Player-Windows-x64.zip`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Windows-x64.zip) — extract and run `01GATE_Player.exe` with no installation. Optional: run `01GATE_Player.exe --setup` to install or `01GATE_Player.exe --register-all` to register file associations.
- **macOS (Apple Silicon):** [**`01GATE_Player-macOS-arm64.zip`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-macOS-arm64.zip) — extract and move `01GATE Player.app` to `/Applications`. Because open-source builds are unsigned, if macOS warns about an unidentified developer on first launch, run once in Terminal:
  ```bash
  xattr -cr "/Applications/01GATE Player.app"
  ```
- **Linux (x86_64):** [**`01GATE_Player-Linux-x86_64.tar.gz`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Linux-x86_64.tar.gz) — extract and run `./01GATE_Player/01GATE_Player`.

### Option 2 — Build & Install From Source (Windows `.bat` Setup)
1. Install [Python 3.10+](https://www.python.org/downloads/) (*check "Add Python to PATH"*).
2. Download [**`01GATE_Player-Source-Setup.zip`**](https://github.com/01gate-dev/01gate-player/releases/download/v1.01/01GATE_Player-Source-Setup.zip), extract it, and double-click **`01GATE_Player_Setup.bat`** — the graphical Liquid Glass Setup Wizard automatically installs dependencies, builds a standalone `01GATE_Player.exe`, creates shortcuts, and registers file associations.

### Option 3 — Run Directly with Python (Windows / macOS / Linux)
```bash
pip install -r requirements.txt
python 01gate_player.py
```

---

## Transparency, Privacy & Security

- **100% Open Source & Readable:** The entire player lives in a single clean Python script (`01gate_player.py`) with zero obfuscation, zero embedded encoded blobs, zero telemetry, and zero background network calls.
- **Reproducible CI Builds:** Official Windows, macOS, and Linux binaries are compiled directly on GitHub Actions from the exact source in this repository (`.github/workflows/build.yml`).
- **Registry Access Explained (Windows only):** Registry writes are strictly limited to `HKEY_CURRENT_USER` (`HKCU`) — no administrator rights are requested — and only used for:
  - *Open With* / *Default Apps* file associations (`Software\Classes\01GATEPlayer.*`, `Software\01GATEPlayer\Capabilities`).
  - Standard *Installed Apps* uninstall entry (`Software\Microsoft\Windows\CurrentVersion\Uninstall\01GATEPlayer`).
  - Never modifies K-Lite, MPC-HC, or system codecs. Uninstalling removes every entry cleanly.

---

## Support & Donate

01GATE Player is completely free and open source. If you enjoy using it, you can support ongoing development (**USDT on BSC (BEP-20)** preferred; native coins are welcome too):

| Network | Accepted Assets | Address | QR |
| :--- | :--- | :--- | :---: |
| **BSC (BEP-20)** *(Recommended)* | USDT, USDC, BNB | `0xF85cC8f3E0eddCa2caE695c5d99797C2fb190a96` | <img src="assets/qr/bsc.png" width="96" alt="BSC BEP-20 QR" /> |
| **Tron (TRC-20)** | USDT, TRX | `TGXTMFL1YJaHA8zJByWKiKwvQFm47zsvgx` | <img src="assets/qr/tron.png" width="96" alt="Tron QR" /> |
| **TON** | USDT (TON), TON | `UQBK7pVCES5H8biGGyBjMqtRi6ZxMQBsi4i9lJFCYTas_yx5` | <img src="assets/qr/ton.png" width="96" alt="TON QR" /> |
| **Solana** | USDC, USDT, SOL | `5CLKB54axAe5xHrq9EYNLZcbUdCTTw2Xd3rTe38jPUUs` | <img src="assets/qr/solana.png" width="96" alt="Solana QR" /> |
| **BTC** | Bitcoin (BTC only) | `bc1q2ler7g2f5uptjj6tcetl86j34c3xfkf3lpf7m8` | <img src="assets/qr/btc.png" width="96" alt="BTC QR" /> |

*(Inside the player, open **About** (`F1`) to copy any address or display a scannable QR code generated directly from the address strings in source code.)*

---

## Links & License

- **AI API Gateway:** [01gate.com](https://01gate.com)
- **GitHub:** [github.com/01gate-dev](https://github.com/01gate-dev)
- **License:** [GNU GPL v3.0](LICENSE)
