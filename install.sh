#!/data/data/com.termux/files/usr/bin/bash
# ═══════════════════════════════════════════════════════════════
#   AW Downloader Pro v5.0 — Termux Installer
#   Zero external Python dependencies — pure stdlib server
#   Author: Ahmed Awad (github.com/ahmed-awad26)
# ═══════════════════════════════════════════════════════════════
set -e

C='\033[0;36m'; W='\033[1;37m'; G='\033[0;32m'
R='\033[0;31m'; Y='\033[1;33m'; D='\033[2m'; RST='\033[0m'

ok()   { printf "  ${G}✔${RST}  %s\n" "$1"; }
err()  { printf "  ${R}✘${RST}  %s\n" "$1"; exit 1; }
warn() { printf "  ${Y}⚠${RST}  %s\n" "$1"; }
info() { printf "  ${D}·  %s${RST}\n" "$1"; }
step() { printf "\n  ${C}──${RST} ${W}%s${RST}\n" "$1"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

clear
printf "${C}\n"
printf "  ╔══════════════════════════════════════════════════════╗\n"
printf "  ║   ${W}⬇  AW Downloader Pro  v5.0${C}                        ║\n"
printf "  ║   ${D}Full-stack · Zero external deps · Pure Python${RST}${C}     ║\n"
printf "  ╚══════════════════════════════════════════════════════╝${RST}\n\n"

# ── 1. Storage ───────────────────────────────────────────────
step "Storage Permission"
printf "\n  ${Y}Grant storage access when the dialog appears.${RST}\n"
printf "  ${D}Press ENTER to continue...${RST} "; read -r
termux-setup-storage 2>/dev/null || true
sleep 2

for _d in "$HOME/storage/shared" "/sdcard" "/storage/emulated/0"; do
  [ -d "$_d" ] && [ -w "$_d" ] && { SDCARD="$_d"; break; }
done
SDCARD="${SDCARD:-$HOME/downloads}"
DOWNLOAD_ROOT="$SDCARD/Download/AW-DL"
mkdir -p "$DOWNLOAD_ROOT"
ok "Download root: $DOWNLOAD_ROOT"

# ── 2. System packages ───────────────────────────────────────
step "System Packages"
DEBIAN_FRONTEND=noninteractive pkg update -y 2>&1 | tail -1

PKGS=(python ffmpeg git curl wget)
for pkg in "${PKGS[@]}"; do
  printf "  ${D}▸ Installing %s...${RST}\r" "$pkg"
  DEBIAN_FRONTEND=noninteractive pkg install -y "$pkg" 2>/dev/null 1>/dev/null \
    || warn "Could not install $pkg (may already exist)"
done
ok "System packages ready"
info "Python: $(python3 --version 2>/dev/null || echo 'not found')"
info "ffmpeg: $(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f3 || echo 'not found')"

# ── 3. yt-dlp ────────────────────────────────────────────────
step "Installing yt-dlp"
pip install --upgrade yt-dlp --break-system-packages 2>&1 | tail -2 \
  || pip install --upgrade yt-dlp 2>&1 | tail -2
ok "yt-dlp: v$(yt-dlp --version 2>/dev/null || echo 'not found')"

# ── 4. Optional megatools ────────────────────────────────────
step "Optional: megatools (Mega.nz support)"
printf "  ${D}Install? [y/N]:${RST} "; read -r mega_ans
if [[ "$mega_ans" =~ ^[Yy]$ ]]; then
  DEBIAN_FRONTEND=noninteractive pkg install -y megatools 2>/dev/null \
    && ok "megatools installed" || warn "megatools not available"
else
  info "Skipped"
fi

# ── 5. Config ────────────────────────────────────────────────
step "Configuration"
CONFIG="$SCRIPT_DIR/awdl_config.json"
if [ ! -f "$CONFIG" ]; then
  python3 -c "
import json
cfg = {
  'download_root': '$DOWNLOAD_ROOT',
  'web_port': 8765,
  'web_autostart': False,
  'concurrent_frags': 4,
  'retries': 10,
  'fragment_retries': 20,
  'retry_sleep': 5,
  'max_concurrent_jobs': 3,
  'merge_format': 'mp4',
  'output_template': '%(title)s [%(id)s].%(ext)s',
  'embed_metadata': True,
  'embed_thumbnail': False,
  'embed_subs': False,
  'sub_langs': 'en,ar',
  'clean_junk': True,
  'notifications': True,
  'sponsorblock': False,
  'geo_bypass': False,
  'prefer_free_fmts': False,
  'keep_video': False,
}
with open('$CONFIG','w') as f:
    json.dump(cfg, f, indent=2)
print('Config saved')
"
  ok "Config created: $CONFIG"
else
  # Update download_root in existing config
  python3 -c "
import json
with open('$CONFIG') as f: cfg=json.load(f)
cfg['download_root']='$DOWNLOAD_ROOT'
with open('$CONFIG','w') as f: json.dump(cfg,f,indent=2)
"
  ok "Config updated: $CONFIG"
fi

# ── 6. Permissions ───────────────────────────────────────────
step "Permissions"
chmod +x "$SCRIPT_DIR/server.py" 2>/dev/null || true
chmod +x "$SCRIPT_DIR/run.sh"    2>/dev/null || true
chmod +x "$SCRIPT_DIR/update.sh" 2>/dev/null || true
ok "Permissions set"

# ── 7. Global shortcut ───────────────────────────────────────
step "Global Shortcut 'awdl'"
BIN_DIR="$HOME/.local/bin"
mkdir -p "$BIN_DIR"
cat > "$BIN_DIR/awdl" << SH
#!/data/data/com.termux/files/usr/bin/bash
exec bash "$SCRIPT_DIR/run.sh" "\$@"
SH
chmod +x "$BIN_DIR/awdl"

if ! echo "$PATH" | grep -q "$BIN_DIR"; then
  echo "export PATH=\"\$PATH:$BIN_DIR\"" >> "$HOME/.bashrc"
  info "Added $BIN_DIR to PATH in .bashrc"
fi
ok "Type 'awdl' from anywhere"

# ── 8. Boot auto-start (optional) ───────────────────────────
step "Auto-start on Termux Boot (optional)"
printf "  ${D}Start Web UI automatically when Termux opens? [y/N]:${RST} "; read -r boot_ans
if [[ "$boot_ans" =~ ^[Yy]$ ]]; then
  mkdir -p "$HOME/.termux/boot"
  cat > "$HOME/.termux/boot/awdl.sh" << SH
#!/data/data/com.termux/files/usr/bin/bash
cd "$SCRIPT_DIR"
bash run.sh --bg >> "$HOME/.awdl_boot.log" 2>&1
SH
  chmod +x "$HOME/.termux/boot/awdl.sh"
  ok "Boot script installed — install Termux:Boot app to enable"
else
  info "Skipped"
fi

# ── Verify ───────────────────────────────────────────────────
step "Verification"
python3 -c "
import http.server, json, asyncio, subprocess, threading, pathlib, re, os
print('  stdlib: OK')
" && ok "Python stdlib check passed"

[ -f "$SCRIPT_DIR/server.py" ] && ok "server.py found" || err "server.py missing!"

# ── Done ─────────────────────────────────────────────────────
printf "\n"
printf "  ${G}╔══════════════════════════════════════════════════════╗${RST}\n"
printf "  ${G}║   ✔  Installation Complete!                          ║${RST}\n"
printf "  ${G}╠══════════════════════════════════════════════════════╣${RST}\n"
printf "  ${G}║${RST}   ${D}Start:${RST}    ${W}awdl${RST}   ${D}or${RST}  ${W}bash run.sh${RST}              ${G}║${RST}\n"
printf "  ${G}║${RST}   ${D}Web UI:${RST}   Opens in browser automatically           ${G}║${RST}\n"
printf "  ${G}║${RST}   ${D}Saves to${RST}  ${C}%-44s${RST}${G}║${RST}\n" "${DOWNLOAD_ROOT:0:44}"
printf "  ${G}╚══════════════════════════════════════════════════════╝${RST}\n\n"
printf "  ${D}Run:${RST}  source ~/.bashrc  ${D}then${RST}  awdl\n\n"
