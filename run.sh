#!/data/data/com.termux/files/usr/bin/bash
# ═══════════════════════════════════════════════════════════════
#   AW Downloader Pro v5.0 — Run Script
# ═══════════════════════════════════════════════════════════════

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$HOME/.awdl_server.pid"
LOG_FILE="$HOME/.awdl_server.log"
CONFIG="$SCRIPT_DIR/awdl_config.json"

C='\033[0;36m'; W='\033[1;37m'; G='\033[0;32m'
R='\033[0;31m'; Y='\033[1;33m'; D='\033[2m'; RST='\033[0m'

get_port() {
  python3 -c "import json; d=json.load(open('$CONFIG')); print(d.get('web_port',8765))" 2>/dev/null || echo 8765
}

get_ip() {
  python3 -c "
import socket
try:
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
    s.connect(('8.8.8.8',80)); print(s.getsockname()[0]); s.close()
except: print('localhost')
" 2>/dev/null || echo "localhost"
}

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

stop_server() {
  if is_running; then
    kill "$(cat "$PID_FILE")" 2>/dev/null
    rm -f "$PID_FILE"
    printf "  ${G}✔ Server stopped${RST}\n"
  else
    printf "  ${D}Server is not running${RST}\n"
  fi
}

start_bg() {
  if is_running; then
    printf "  ${Y}Already running (PID: $(cat "$PID_FILE"))${RST}\n"; return
  fi
  cd "$SCRIPT_DIR"
  python3 server.py >> "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  sleep 2
  if is_running; then
    local PORT; PORT=$(get_port)
    local IP;   IP=$(get_ip)
    printf "  ${G}✔ Server started${RST}  →  http://${IP}:${PORT}\n"
  else
    printf "  ${R}✘ Server failed. Check: $LOG_FILE${RST}\n"
  fi
}

start_fg() {
  if is_running; then
    local PORT; PORT=$(get_port); local IP; IP=$(get_ip)
    printf "  ${Y}⚠ Already running → http://${IP}:${PORT}${RST}\n"
    return
  fi
  local PORT; PORT=$(get_port); local IP; IP=$(get_ip)
  clear
  printf "${C}\n"
  printf "  ╔══════════════════════════════════════════════════════╗\n"
  printf "  ║   ${W}⬇  AW Downloader Pro  v5.0${C}                        ║\n"
  printf "  ╠══════════════════════════════════════════════════════╣\n"
  printf "  ║                                                      ║\n"
  printf "  ║   ${G}◉ Web UI:${C}  http://%-34s║\n" "${IP}:${PORT}"
  printf "  ║   ${G}◉ Local:${C}   http://localhost:%-26s║\n" "${PORT}"
  printf "  ║                                                      ║\n"
  printf "  ║   ${D}Open in Chrome on any device on your WiFi${RST}${C}        ║\n"
  printf "  ║   ${D}Press Ctrl+C to stop${RST}${C}                             ║\n"
  printf "  ║                                                      ║\n"
  printf "  ╚══════════════════════════════════════════════════════╝${RST}\n\n"

  # Try to open browser
  command -v termux-open-url &>/dev/null && \
    termux-open-url "http://localhost:${PORT}" &>/dev/null & true

  trap 'stop_server; exit 0' INT TERM EXIT
  cd "$SCRIPT_DIR"
  python3 server.py
}

case "${1:-}" in
  stop)      stop_server ;;
  restart)   stop_server; sleep 1; start_fg ;;
  --bg|--background|-b)  start_bg ;;
  status)
    if is_running; then
      PORT=$(get_port); IP=$(get_ip)
      printf "  ${G}● Running${RST}  PID: $(cat "$PID_FILE")  →  http://${IP}:${PORT}\n"
    else
      printf "  ${R}○ Stopped${RST}\n"
    fi ;;
  log)  tail -50 "$LOG_FILE" 2>/dev/null || printf "  ${D}No log file${RST}\n" ;;
  *)  start_fg ;;
esac
