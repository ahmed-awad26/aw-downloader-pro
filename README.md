# ⬇ AW Downloader Pro — v5.0

> **Zero external dependencies** — pure Python stdlib server + full-featured Web UI.
> Runs on Termux with a single `python3 server.py`.

**by [Ahmed Awad](https://github.com/ahmed-awad26)**

---

## 🚀 Quick Start

```bash
# 1. Clone from GitHub
git clone https://github.com/ahmed-awad26/aw-downloader-pro
cd aw-downloader-pro

# 2. Install
bash install.sh

# 3. Run
source ~/.bashrc
awdl
```

Open the URL shown (e.g. `http://192.168.1.5:8765`) in Chrome.

---

## ✨ Features

| Category | Features |
|---|---|
| **Downloads** | YouTube · Facebook · Instagram · TikTok · Twitter · Vimeo · 1000+ sites |
| **Channels** | Uploads · Playlists · All+Dedup · Uncategorized · Latest · Custom PL |
| **File hosts** | Google Drive · Dropbox · Mega.nz · MediaFire · OneDrive · GoFile |
| **Quality** | Best · 4K · 1080p · 720p · 480p · 360p · MP3 · M4A · FLAC |
| **Probe** | Title · duration · thumbnail · available qualities before download |
| **Bulk mode** | Multiple URLs with checkbox selection |
| **Queue** | Parallel async queue, configurable concurrency |
| **Archive** | Master archive prevents re-downloading |
| **Web UI** | Animated background (Stellar Wind + Quantum Particles + Deep Glow) |
| **Media player** | Stream video/audio/images directly in browser |
| **Library** | Browse, search, delete downloaded folders |
| **Settings** | All yt-dlp options: metadata, subtitles, proxy, cookies, SponsorBlock… |
| **Termux** | Packages · storage · environment · script runner · tool installer |
| **AI Classifier** | Auto-organize files into YouTube/Facebook folder structure |
| **WebSocket** | Real-time progress, speed, ETA updates |

---

## 📁 Files

```
aw-downloader-pro/
├── server.py        ← Complete backend + frontend (single file, no deps)
├── install.sh       ← Full installer
├── run.sh           ← Server launcher
├── update.sh        ← Updater
├── awdl_config.json ← Auto-created on first run
└── README.md
```

---

## ⚙ Usage

```bash
awdl              # Start (foreground)
awdl --bg         # Start in background
awdl stop         # Stop background server
awdl status       # Check if running
awdl log          # View server log
awdl restart      # Restart server
bash update.sh    # Update yt-dlp + pull GitHub
```

---

## 🌐 API

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Web UI |
| `/api/system` | GET | System info + IP + disk |
| `/api/settings` | GET/POST | Settings CRUD |
| `/api/downloads/start` | POST | Start download |
| `/api/downloads/bulk` | POST | Bulk download |
| `/api/downloads/probe` | POST | Probe URL |
| `/api/jobs` | GET | List all jobs |
| `/api/jobs/{id}/log` | GET | Job log |
| `/api/jobs/{id}/cancel` | POST | Cancel job |
| `/api/library` | GET | File browser |
| `/api/library/stream/{path}` | GET | Stream media |
| `/api/archive/count` | GET | Archive entries |
| `/api/archive/clear` | POST | Clear archive |
| `/api/termux/tools` | GET | Check tools |
| `/api/termux/packages` | GET | List packages |
| `/api/termux/run-script` | POST | Run bash script |
| `/api/classifier/scan` | POST | AI file organizer |
| `/ws` | WS | Real-time events |

---

## 📄 License

MIT © Ahmed Awad
