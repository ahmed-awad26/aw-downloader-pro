#!/data/data/com.termux/files/usr/bin/bash
# AW Downloader Pro v5.0 — Updater
C='\033[0;36m'; G='\033[0;32m'; Y='\033[1;33m'; D='\033[2m'; RST='\033[0m'
ok()   { printf "  ${G}✔${RST}  %s\n" "$1"; }
warn() { printf "  ${Y}⚠${RST}  %s\n" "$1"; }
step() { printf "\n  ${C}[%s/3]${RST} %s\n" "$1" "$2"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
printf "\n  ${C}AW Downloader Pro — Update${RST}\n"

step 1 "Updating yt-dlp"
pip install --upgrade yt-dlp --break-system-packages 2>/dev/null \
  || pip install --upgrade yt-dlp 2>/dev/null
ok "yt-dlp → v$(yt-dlp --version 2>/dev/null)"

step 2 "Updating system packages"
DEBIAN_FRONTEND=noninteractive pkg upgrade -y 2>&1 | grep -E "upgraded|error" | tail -2
ok "System packages updated"

step 3 "Pulling from GitHub"
cd "$SCRIPT_DIR"
if git remote get-url origin &>/dev/null; then
  git pull --rebase 2>&1 | tail -3 && ok "Code updated from GitHub"
else
  warn "No GitHub remote — only yt-dlp & packages updated"
  printf "  ${D}To add: git remote add origin https://github.com/ahmed-awad26/aw-downloader-pro${RST}\n"
fi

printf "\n  ${G}✔ Update complete!${RST}\n\n"
