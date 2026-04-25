#!/usr/bin/env python3
"""
AW Downloader Pro v5.0
Self-contained server — zero external dependencies (pure Python stdlib).
Features: FastAPI-style routing, WebSocket, async queue, all yt-dlp options.
"""

import asyncio, base64, glob, gzip, hashlib, json, mimetypes, os, re, shutil
import signal, socket, subprocess, sys, threading, time, traceback, uuid, zipfile
from dataclasses import dataclass, field, asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote, quote
from typing import Dict, List, Optional

# ═══════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════
BASE_DIR    = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "awdl_config.json"

DEFAULT_CFG = {
    "download_root":       "",
    "web_port":            8765,
    "web_autostart":       False,
    "concurrent_frags":    4,
    "retries":             10,
    "fragment_retries":    20,
    "retry_sleep":         5,
    "max_concurrent_jobs": 3,
    "merge_format":        "mp4",
    "output_template":     "%(title)s [%(id)s].%(ext)s",
    "embed_metadata":      True,
    "embed_thumbnail":     False,
    "write_thumbnail":     False,
    "embed_subs":          False,
    "sub_langs":           "en,ar",
    "write_description":   False,
    "rate_limit":          "",
    "proxy":               "",
    "cookies_file":        "",
    "cookies_browser":     "",
    "sleep_interval":      "",
    "max_sleep_interval":  "",
    "sponsorblock":        False,
    "geo_bypass":          False,
    "prefer_free_fmts":    False,
    "keep_video":          False,
    "clean_junk":          True,
    "notifications":       True,
    "playlist_start":      "",
    "playlist_end":        "",
    "date_after":          "",
    "date_before":         "",
    "no_playlist":         False,
}

def _auto_root():
    for p in [
        os.path.expanduser("~/storage/shared/Download/AW-DL"),
        "/sdcard/Download/AW-DL",
        os.path.expanduser("~/downloads/AW-DL"),
    ]:
        parent = str(Path(p).parent)
        if os.path.isdir(parent):
            return p
    return str(BASE_DIR / "downloads")

def load_cfg() -> dict:
    cfg = dict(DEFAULT_CFG)
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text())
            cfg.update({k: v for k, v in saved.items() if k in cfg})
        except Exception:
            pass
    if not cfg["download_root"]:
        cfg["download_root"] = _auto_root()
    Path(cfg["download_root"]).mkdir(parents=True, exist_ok=True)
    return cfg

def save_cfg(cfg: dict):
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))

CFG = load_cfg()

# ═══════════════════════════════════════════════════════════════
# URL DETECTION
# ═══════════════════════════════════════════════════════════════
def detect_type(url: str) -> str:
    if re.search(r'youtube\.com/(@[^/?]+|channel/|c/|user/)', url): return "channel"
    if re.search(r'youtube\.com/playlist\?list=|list=PL[A-Za-z0-9_-]+', url): return "playlist"
    if re.search(r'youtube\.com/watch\?|youtube\.com/shorts/|youtu\.be/', url): return "video"
    if re.search(r'facebook\.com/(watch|videos|reel|profile|groups|pages)|fb\.watch', url): return "facebook"
    if re.search(r'instagram\.com/(reel|p|tv)/', url): return "instagram"
    if re.search(r'tiktok\.com/@.+/video/', url): return "tiktok"
    if re.search(r'twitter\.com|x\.com', url): return "twitter"
    if re.search(r'vimeo\.com/\d+', url): return "vimeo"
    if re.search(r'drive\.google\.com', url): return "gdrive"
    if re.search(r'dropbox\.com/(s|sh|scl)/', url): return "dropbox"
    if re.search(r'mega\.nz|mega\.co\.nz', url): return "mega"
    if re.search(r'mediafire\.com/(file|download)/', url): return "mediafire"
    if re.search(r'1drv\.ms|onedrive\.live\.com', url): return "onedrive"
    if re.search(r'gofile\.io|pixeldrain\.com|sendspace\.com|wetransfer\.com', url): return "fileshare"
    if re.search(r'\.(zip|rar|7z|pdf|mp3|wav|flac|apk|exe|epub|mobi)([?#]|$)', url, re.I): return "directfile"
    return "other"

FILE_HOSTS = {"gdrive","dropbox","mega","mediafire","onedrive","fileshare","directfile"}

# ═══════════════════════════════════════════════════════════════
# COMMAND BUILDER
# ═══════════════════════════════════════════════════════════════
def build_cmd(url: str, quality: str, dl_mode: str, out_dir: str,
              options: dict = None, custom_pl: str = "") -> List[str]:
    o   = options or {}
    url_type = detect_type(url)

    def opt(key, fallback=""):
        v = o.get(key)
        if v is not None and v != "": return str(v)
        v = CFG.get(key)
        if v is not None and v != "" and v is not False: return str(v)
        return str(fallback)

    def flag(key):
        v = o.get(key, CFG.get(key, False))
        return str(v).lower() in ("true", "1", "yes")

    QUALITY_MAP = {
        "best":  "bestvideo+bestaudio/best",
        "2160":  "bestvideo[height<=2160]+bestaudio/best[height<=2160]",
        "1080":  "bestvideo[height<=1080]+bestaudio/best[height<=1080]",
        "720":   "bestvideo[height<=720]+bestaudio/best[height<=720]",
        "480":   "bestvideo[height<=480]+bestaudio/best[height<=480]",
        "360":   "bestvideo[height<=360]+bestaudio/best[height<=360]",
        "mp3":   "bestaudio/best",
        "m4a":   "bestaudio/best",
        "flac":  "bestaudio/best",
    }
    fmt = QUALITY_MAP.get(quality, QUALITY_MAP["1080"])
    audio_only = quality in ("mp3", "m4a", "flac")

    Path(out_dir).mkdir(parents=True, exist_ok=True)
    master_arc = str(Path(CFG["download_root"]) / ".master_archive")
    tmpl_base  = "%(title)s.%(ext)s" if audio_only else opt("output_template", "%(title)s [%(id)s].%(ext)s")
    out_tmpl   = os.path.join(out_dir, tmpl_base)

    args = [
        "yt-dlp",
        "--ignore-errors", "--no-abort-on-error", "--continue",
        "--download-archive", master_arc,
        "--newline",
        "--retries",              opt("retries", "10"),
        "--fragment-retries",     opt("fragment_retries", "20"),
        "--retry-sleep",          opt("retry_sleep", "5"),
        "--concurrent-fragments", opt("concurrent_frags", "4"),
        "-o", out_tmpl,
    ]

    if audio_only:
        args += ["-x", "--audio-format", quality, "--audio-quality", "0"]
        if flag("keep_video"): args += ["--keep-video"]
    else:
        args += ["-f", fmt, "--merge-output-format", opt("merge_format", "mp4")]
        if flag("prefer_free_fmts"): args += ["--prefer-free-formats"]

    if flag("embed_metadata"):   args += ["--add-metadata"]
    if flag("embed_thumbnail") and not audio_only: args += ["--embed-thumbnail"]
    if flag("write_thumbnail"):  args += ["--write-thumbnail"]
    if flag("embed_subs"):
        args += ["--write-subs", "--embed-subs", "--sub-langs", opt("sub_langs", "en,ar")]
    if flag("write_description"): args += ["--write-description"]
    if flag("geo_bypass"):        args += ["--geo-bypass"]
    if flag("sponsorblock"):      args += ["--sponsorblock-remove", "sponsor,intro,outro,selfpromo"]
    if flag("no_playlist"):       args += ["--no-playlist"]

    for k, a in [("rate_limit","--limit-rate"), ("proxy","--proxy"),
                  ("date_after","--dateafter"), ("date_before","--datebefore"),
                  ("playlist_start","--playlist-start"), ("playlist_end","--playlist-end"),
                  ("sleep_interval","--sleep-interval"), ("max_sleep_interval","--max-sleep-interval")]:
        v = opt(k)
        if v: args += [a, v]

    ck = opt("cookies_file")
    if ck and os.path.exists(ck): args += ["--cookies", ck]
    ckb = opt("cookies_browser")
    if ckb: args += ["--cookies-from-browser", ckb]

    # File hosts — use simple yt-dlp
    if url_type in FILE_HOSTS:
        return ["yt-dlp", "--ignore-errors", "--retries", "5", "--newline",
                "-o", os.path.join(out_dir, "%(title)s.%(ext)s"), url]

    # Channel routing
    if url_type == "channel":
        base = url.rstrip("/")
        if dl_mode == "uploads":    return args + [base + "/videos"]
        if dl_mode == "playlists":  return args + ["--yes-playlist", base + "/playlists"]
        if dl_mode == "latest":
            cutoff = o.get("date_after") or "today-30days"
            if "--dateafter" not in args: args += ["--dateafter", cutoff]
            return args + [base + "/videos"]
        if dl_mode == "custom_playlist" and custom_pl:
            return args + [custom_pl]
        return args + [base + "/videos"]  # all / fallback

    return args + [url]

# ═══════════════════════════════════════════════════════════════
# PROBE
# ═══════════════════════════════════════════════════════════════
def probe_url_sync(url: str) -> dict:
    try:
        r = subprocess.run(
            ["yt-dlp", "--dump-single-json", "--no-warnings",
             "--no-playlist", "--flat-playlist", url],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode == 0 and r.stdout.strip():
            d = json.loads(r.stdout)
            formats = d.get("formats", [])
            seen, fmts = set(), []
            for f in reversed(formats):
                h = f.get("height")
                if h and h not in seen:
                    seen.add(h)
                    fmts.append({"id": f.get("format_id",""), "height": h,
                                  "ext": f.get("ext",""),
                                  "filesize": f.get("filesize") or f.get("filesize_approx")})
            return {
                "ok": True,
                "title":       d.get("title",""),
                "duration":    d.get("duration_string") or str(d.get("duration","--")),
                "thumbnail":   d.get("thumbnail",""),
                "uploader":    d.get("uploader",""),
                "view_count":  d.get("view_count"),
                "upload_date": d.get("upload_date",""),
                "url_type":    detect_type(url),
                "formats":     fmts[:10],
            }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Probe timed out (30s)"}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": False, "error": "yt-dlp returned no data"}

# ═══════════════════════════════════════════════════════════════
# JOB QUEUE
# ═══════════════════════════════════════════════════════════════
ANSI_RE = re.compile(r'\033\[[0-9;]*[a-zA-Z]')

@dataclass
class Job:
    id:           str
    url:          str
    url_type:     str
    quality:      str
    dl_mode:      str
    out_dir:      str
    options:      dict = field(default_factory=dict)
    custom_pl:    str  = ""
    status:       str  = "queued"    # queued running done error cancelled
    progress:     float= 0.0
    speed:        str  = "--"
    eta:          str  = "--"
    current_file: str  = ""
    downloaded:   int  = 0
    skipped:      int  = 0
    errors:       int  = 0
    pid:          Optional[int] = None
    start_time:   Optional[float] = None
    end_time:     Optional[float] = None
    log:          List[str] = field(default_factory=list)

    def elapsed(self):
        if not self.start_time: return 0.0
        return (self.end_time or time.time()) - self.start_time

    def to_dict(self, log=False):
        d = {k: v for k, v in asdict(self).items() if k != "log"}
        d["elapsed"] = round(self.elapsed(), 1)
        if log: d["log"] = self.log[-300:]
        return d


class Queue:
    def __init__(self):
        self._jobs: Dict[str, Job] = {}
        self._q: List[str] = []
        self._lock = threading.Lock()
        self._workers: List[threading.Thread] = []
        self._running = False

    def start(self):
        self._running = True
        n = int(CFG.get("max_concurrent_jobs", 3))
        for i in range(n):
            t = threading.Thread(target=self._worker, daemon=True)
            t.start()
            self._workers.append(t)

    def stop(self):
        self._running = False

    def all_jobs(self):
        with self._lock:
            return [j.to_dict() for j in self._jobs.values()]

    def get_job(self, jid):
        return self._jobs.get(jid)

    def get_log(self, jid):
        j = self._jobs.get(jid)
        return j.log[-400:] if j else []

    def enqueue(self, url, quality, dl_mode, options=None, custom_pl="") -> str:
        url_type = detect_type(url)
        root = CFG["download_root"]
        safe = re.sub(r'[^\w\-]', '_', re.sub(r'https?://(www\.)?', '', url))[:48]

        # Platform-aware folder
        if url_type in ("channel", "playlist", "video"):
            out = os.path.join(root, "YouTube", safe)
        elif url_type == "facebook":
            out = os.path.join(root, "Facebook", safe)
        elif url_type in ("instagram","tiktok","twitter"):
            out = os.path.join(root, url_type.capitalize(), safe)
        else:
            out = os.path.join(root, safe)

        Path(out).mkdir(parents=True, exist_ok=True)
        jid = "job_" + uuid.uuid4().hex[:8]
        job = Job(id=jid, url=url, url_type=url_type, quality=quality,
                  dl_mode=dl_mode, out_dir=out, options=options or {}, custom_pl=custom_pl)
        with self._lock:
            self._jobs[jid] = job
            self._q.append(jid)
        broadcast({"type": "job_added", "job": job.to_dict()})
        return jid

    def cancel(self, jid) -> bool:
        job = self._jobs.get(jid)
        if not job: return False
        if job.pid:
            try: os.kill(job.pid, signal.SIGTERM)
            except: pass
        with self._lock:
            job.status = "cancelled"
            job.end_time = time.time()
        broadcast({"type": "job_update", "job": job.to_dict()})
        return True

    def _worker(self):
        while self._running:
            jid = None
            with self._lock:
                for qjid in self._q:
                    j = self._jobs.get(qjid)
                    if j and j.status == "queued":
                        j.status = "running"
                        jid = qjid
                        break
            if jid:
                self._run(self._jobs[jid])
            else:
                time.sleep(0.5)

    def _run(self, job: Job):
        job.start_time = time.time()
        broadcast({"type": "job_update", "job": job.to_dict()})
        try:
            cmd = build_cmd(job.url, job.quality, job.dl_mode, job.out_dir,
                            job.options, job.custom_pl)
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True,
                                    bufsize=1, env=os.environ.copy())
            job.pid = proc.pid
            for raw in proc.stdout:
                line = ANSI_RE.sub('', raw.rstrip())
                with self._lock:
                    job.log.append(line)
                    if len(job.log) > 600: job.log = job.log[-500:]
                    self._parse(job, line)
                if len(job.log) % 4 == 0:
                    broadcast({"type": "job_progress", "job": job.to_dict()})
            proc.wait()
            job.status = "done" if proc.returncode == 0 else "error"
            if proc.returncode == 0: job.progress = 100.0
        except Exception as e:
            job.status = "error"
            job.log.append(f"[error] {e}")
        finally:
            job.end_time = time.time()
            job.pid = None
            if CFG.get("clean_junk", True):
                _clean_junk(job.out_dir)
            if CFG.get("notifications", True):
                _notify(job)
            broadcast({"type": "job_done", "job": job.to_dict()})

    @staticmethod
    def _parse(job: Job, line: str):
        m = re.search(r'\[download\]\s+(\d+\.?\d*)%', line)
        if m: job.progress = min(100.0, float(m.group(1)))
        if '[download] Destination:' in line:
            job.current_file = os.path.basename(line.split('Destination:')[-1].strip())
        if 'has already been downloaded' in line: job.skipped += 1
        if re.match(r'^\[download\] 100', line): job.downloaded += 1; job.progress = 100.0
        if re.match(r'^ERROR', line): job.errors += 1
        m2 = re.search(r'ETA\s+(\d+:\d+)', line)
        if m2: job.eta = m2.group(1)
        m3 = re.search(r'at\s+([\d.]+[KMG]iB/s)', line)
        if m3: job.speed = m3.group(1)


def _clean_junk(out_dir: str):
    for pat in ["*.webp","*.json","*.description","*.part","*.ytdl"]:
        for f in glob.glob(os.path.join(out_dir, pat)):
            try: os.remove(f)
            except: pass

def _notify(job: Job):
    try:
        status = "Complete" if job.status == "done" else "Failed"
        subprocess.Popen(["termux-notification", "--title", f"AW — {status}",
                          "--content", job.current_file or job.url[:50]],
                         stderr=subprocess.DEVNULL)
    except: pass


QUEUE = Queue()

# ═══════════════════════════════════════════════════════════════
# WEBSOCKET HUB  (raw ws over HTTP upgrade)
# ═══════════════════════════════════════════════════════════════
_ws_clients: Dict[str, socket.socket] = {}
_ws_lock = threading.Lock()

def _ws_encode(data: str) -> bytes:
    payload = data.encode("utf-8")
    n = len(payload)
    if n <= 125:
        header = bytes([0x81, n])
    elif n <= 65535:
        header = bytes([0x81, 126, (n >> 8) & 0xFF, n & 0xFF])
    else:
        header = bytes([0x81, 127] + [(n >> (56-8*i)) & 0xFF for i in range(8)])
    return header + payload

def _ws_decode(data: bytes):
    if len(data) < 2: return None
    masked = bool(data[1] & 0x80)
    plen   = data[1] & 0x7F
    idx    = 2
    if plen == 126:   plen = int.from_bytes(data[2:4],'big'); idx=4
    elif plen == 127: plen = int.from_bytes(data[2:10],'big'); idx=10
    if masked:
        mask = data[idx:idx+4]; idx += 4
        payload = bytes([data[idx+i] ^ mask[i%4] for i in range(plen)])
    else:
        payload = data[idx:idx+plen]
    return payload.decode("utf-8", errors="replace")

def _ws_handshake(sock: socket.socket, key: str):
    import hashlib, base64
    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    accept = base64.b64encode(hashlib.sha1((key+magic).encode()).digest()).decode()
    resp = (f"HTTP/1.1 101 Switching Protocols\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n")
    sock.sendall(resp.encode())

def broadcast(data: dict):
    msg = _ws_encode(json.dumps(data))
    dead = []
    with _ws_lock:
        clients = list(_ws_clients.items())
    for cid, sock in clients:
        try:
            sock.sendall(msg)
        except:
            dead.append(cid)
    with _ws_lock:
        for cid in dead:
            _ws_clients.pop(cid, None)

def _ws_client_thread(sock: socket.socket, cid: str):
    with _ws_lock:
        _ws_clients[cid] = sock
    try:
        # Send connected
        sock.sendall(_ws_encode(json.dumps({"type":"connected","client_id":cid})))
        sock.settimeout(30)
        while True:
            try:
                data = sock.recv(4096)
                if not data: break
                txt = _ws_decode(data)
                if txt:
                    try:
                        msg = json.loads(txt)
                        if msg.get("type") == "ping":
                            sock.sendall(_ws_encode(json.dumps({"type":"pong"})))
                    except: pass
            except socket.timeout:
                # Send ping keepalive
                try: sock.sendall(_ws_encode(json.dumps({"type":"ping"})))
                except: break
            except: break
    finally:
        with _ws_lock:
            _ws_clients.pop(cid, None)
        try: sock.close()
        except: pass

# ═══════════════════════════════════════════════════════════════
# LIBRARY HELPERS
# ═══════════════════════════════════════════════════════════════
VIDEO_EXTS = {".mp4",".mkv",".webm",".avi",".mov",".m4v",".flv"}
AUDIO_EXTS = {".mp3",".m4a",".flac",".wav",".ogg",".aac",".opus"}
IMAGE_EXTS = {".jpg",".jpeg",".png",".webp",".gif"}

def fmt_size(b: int) -> str:
    b = int(b or 0)
    for u in ["B","KB","MB","GB","TB"]:
        if b < 1024: return f"{b:.1f} {u}" if u!="B" else f"{b} B"
        b //= 1024
    return f"{b} TB"

def scan_dir(root: Path, rel_root: Path, depth=0) -> dict:
    node = {"name": root.name, "path": str(root.relative_to(rel_root)),
            "type": "folder", "children": [], "files": [], "total_size": 0}
    if not root.exists(): return node
    try:
        for item in sorted(root.iterdir()):
            if item.name.startswith("."): continue
            if item.is_dir() and depth < 4:
                sub = scan_dir(item, rel_root, depth+1)
                node["total_size"] += sub["total_size"]
                node["children"].append(sub)
            elif item.is_file():
                ext = item.suffix.lower()
                if ext in (".log",".part",".ytdl"): continue
                sz = item.stat().st_size
                node["total_size"] += sz
                ftype = ("video" if ext in VIDEO_EXTS else
                         "audio" if ext in AUDIO_EXTS else
                         "image" if ext in IMAGE_EXTS else "other")
                node["files"].append({
                    "name": item.name, "path": str(item.relative_to(rel_root)),
                    "size_h": fmt_size(sz), "ext": ext.lstrip("."), "type": ftype,
                })
    except PermissionError: pass
    node["total_size_h"] = fmt_size(node["total_size"])
    node["file_count"] = (len(node["files"]) +
                          sum(c.get("file_count",0) for c in node["children"]))
    return node

def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80)); ip = s.getsockname()[0]; s.close(); return ip
    except: return "localhost"

def run_cmd(cmd: List[str], timeout=30) -> dict:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return {"ok": r.returncode==0, "stdout": r.stdout.strip(),
                "stderr": r.stderr.strip(), "returncode": r.returncode}
    except subprocess.TimeoutExpired: return {"ok":False,"error":"timed out"}
    except FileNotFoundError: return {"ok":False,"error":f"command not found: {cmd[0]}"}
    except Exception as e: return {"ok":False,"error":str(e)}

# ═══════════════════════════════════════════════════════════════
# HTTP HANDLER
# ═══════════════════════════════════════════════════════════════
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin","*")
        self.send_header("Access-Control-Allow-Methods","GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers","Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html: str):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length",0))
        raw = self.rfile.read(n) if n else b""
        try: return json.loads(raw)
        except: return {}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin","*")
        self.send_header("Access-Control-Allow-Methods","GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers","Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        p  = parsed.path
        qs = parse_qs(parsed.query)

        # WebSocket upgrade
        if self.headers.get("Upgrade","").lower() == "websocket":
            key = self.headers.get("Sec-WebSocket-Key","")
            _ws_handshake(self.connection, key)
            cid = uuid.uuid4().hex[:8]
            t = threading.Thread(target=_ws_client_thread,
                                 args=(self.connection, cid), daemon=True)
            t.start(); return

        # SPA root
        if p in ("/", "/index.html"):
            self._html(HTML); return

        # API routes
        if p == "/api/system":
            self._json(_system_info()); return

        if p == "/api/settings":
            self._json(CFG); return

        if p == "/api/jobs":
            self._json(QUEUE.all_jobs()); return

        if re.match(r'^/api/jobs/[^/]+/log$', p):
            jid = p.split("/")[3]
            self._json({"log": QUEUE.get_log(jid)}); return

        if re.match(r'^/api/jobs/[^/]+$', p):
            jid = p.split("/")[3]
            j = QUEUE.get_job(jid)
            if j: self._json(j.to_dict(log=True))
            else: self._json({"error":"not found"}, 404)
            return

        if p == "/api/library":
            root = Path(CFG["download_root"])
            result = []
            if root.exists():
                for d in sorted(root.iterdir()):
                    if not d.name.startswith(".") and d.is_dir():
                        result.append(scan_dir(d, root))
            self._json(result); return

        if p == "/api/library/disk":
            root = Path(CFG["download_root"])
            total = sum(f.stat().st_size for f in root.rglob("*")
                        if f.is_file()) if root.exists() else 0
            try:
                stat = shutil.disk_usage(str(root))
                self._json({"used":fmt_size(total),"free":fmt_size(stat.free),"total":fmt_size(stat.total)})
            except: self._json({"used":fmt_size(total)})
            return

        if p.startswith("/api/library/stream/"):
            file_path = unquote(p[len("/api/library/stream/"):])
            full = Path(CFG["download_root"]) / file_path
            if not full.exists() or not str(full).startswith(CFG["download_root"]):
                self._json({"error":"not found"}, 404); return
            mime, _ = mimetypes.guess_type(str(full))
            mime = mime or "application/octet-stream"
            size = full.stat().st_size
            # Range support
            range_hdr = self.headers.get("Range","")
            if range_hdr:
                m = re.match(r'bytes=(\d*)-(\d*)', range_hdr)
                start = int(m.group(1)) if m.group(1) else 0
                end   = int(m.group(2)) if m.group(2) else size-1
                end   = min(end, size-1)
                length = end - start + 1
                self.send_response(206)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges","bytes")
                self.end_headers()
                with open(str(full), "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk: break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(size))
                self.send_header("Accept-Ranges","bytes")
                self.end_headers()
                with open(str(full), "rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk: break
                        self.wfile.write(chunk)
            return

        if p == "/api/probe":
            url = qs.get("url",[""])[0]
            if url:
                t = threading.Thread(target=lambda: None)
                result = probe_url_sync(url)
                self._json(result)
            else: self._json({"ok":False,"error":"no url"})
            return

        if p == "/api/archive/count":
            arc = Path(CFG["download_root"]) / ".master_archive"
            count = 0
            if arc.exists():
                with open(arc) as f: count = sum(1 for _ in f)
            self._json({"count":count}); return

        if p == "/api/archive/export":
            arc = Path(CFG["download_root"]) / ".master_archive"
            content = arc.read_bytes() if arc.exists() else b""
            self.send_response(200)
            self.send_header("Content-Type","text/plain")
            self.send_header("Content-Disposition","attachment; filename=master_archive.txt")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers(); self.wfile.write(content); return

        if p == "/api/termux/info":
            self._json(_termux_info()); return
        if p == "/api/termux/tools":
            self._json(_check_tools()); return
        if p == "/api/termux/storage":
            self._json(_storage_info()); return
        if p == "/api/termux/env":
            safe = ["HOME","PREFIX","PATH","SHELL","TMPDIR","TERM","LANG",
                    "USER","ANDROID_ROOT","EXTERNAL_STORAGE","TERMUX_VERSION"]
            self._json({k: os.environ.get(k,"") for k in safe}); return
        if p == "/api/termux/packages":
            r = run_cmd(["pkg","list-installed"])
            pkgs = []
            for line in r.get("stdout","").splitlines():
                if "/" in line:
                    parts = line.split("/")
                    pkgs.append({"name":parts[0],"version":parts[1] if len(parts)>1 else ""})
            self._json({"packages":pkgs,"count":len(pkgs)}); return
        if p == "/api/termux/services":
            self._json(_services()); return
        if p == "/api/termux/permissions":
            self._json(_permissions()); return

        if p == "/api/classifier/status":
            self._json({"running": _CLASSIFY_RUNNING}); return

        self._json({"error":"not found"},404)

    def do_POST(self):
        p = urlparse(self.path).path
        body = self._body()

        if p == "/api/downloads/start":
            url = body.get("url","").strip()
            if not url: self._json({"error":"url required"},400); return
            jid = QUEUE.enqueue(url, body.get("quality","1080"),
                                body.get("dl_mode","uploads"),
                                body.get("options",{}),
                                body.get("custom_pl_url",""))
            self._json({"job_id":jid,"status":"queued"}); return

        if p == "/api/downloads/bulk":
            ids = []
            for url in body.get("urls",[]):
                url = url.strip()
                if url:
                    jid = QUEUE.enqueue(url, body.get("quality","1080"),
                                        body.get("dl_mode","uploads"),
                                        body.get("options",{}))
                    ids.append(jid)
            self._json({"job_ids":ids,"count":len(ids)}); return

        if p == "/api/downloads/probe":
            url = body.get("url","").strip()
            if not url: self._json({"ok":False,"error":"no url"},400); return
            # Run in thread to avoid blocking
            result = {}
            def do_probe():
                nonlocal result
                result.update(probe_url_sync(url))
            t = threading.Thread(target=do_probe); t.start(); t.join(timeout=35)
            self._json(result if result else {"ok":False,"error":"probe timeout"}); return

        if re.match(r'^/api/jobs/[^/]+/cancel$', p):
            jid = p.split("/")[3]
            ok = QUEUE.cancel(jid)
            self._json({"cancelled":ok}); return

        if p == "/api/settings":
            for k,v in body.items():
                if k in CFG:
                    # Type coercion
                    if isinstance(CFG[k], bool): CFG[k] = bool(v) if not isinstance(v,bool) else v
                    elif isinstance(CFG[k], int):
                        try: CFG[k] = int(v)
                        except: pass
                    else: CFG[k] = v
            save_cfg(CFG)
            self._json({"saved":True,"settings":CFG}); return

        if p == "/api/settings/reset":
            for k,v in DEFAULT_CFG.items():
                if k not in ("download_root","web_port"):
                    CFG[k] = v
            save_cfg(CFG)
            self._json({"reset":True,"settings":CFG}); return

        if p == "/api/termux/packages/install":
            pkg = body.get("package","").strip()
            if not pkg: self._json({"ok":False,"error":"no package"},400); return
            r = run_cmd(["pkg","install","-y",pkg], timeout=120)
            self._json(r); return

        if p == "/api/termux/packages/update":
            r = run_cmd(["pkg","update","-y"], timeout=180)
            self._json(r); return

        if p == "/api/termux/packages/upgrade":
            r = run_cmd(["pkg","upgrade","-y"], timeout=300)
            self._json(r); return

        if p == "/api/termux/tools/install":
            tool = body.get("tool","").strip()
            TOOL_MAP = {
                "yt-dlp":    ["pip","install","--upgrade","yt-dlp","--break-system-packages"],
                "ffmpeg":    ["pkg","install","-y","ffmpeg"],
                "megatools": ["pkg","install","-y","megatools"],
                "aria2c":    ["pkg","install","-y","aria2"],
                "rclone":    ["pkg","install","-y","rclone"],
                "termux-api":["pkg","install","-y","termux-api"],
            }
            if tool not in TOOL_MAP: self._json({"ok":False,"error":"unknown tool"},400); return
            r = run_cmd(TOOL_MAP[tool], timeout=180)
            self._json(r); return

        if p == "/api/termux/storage/setup":
            r = run_cmd(["termux-setup-storage"], timeout=15)
            self._json(r); return

        if p == "/api/termux/run-script":
            script = body.get("script","").strip()
            if not script: self._json({"ok":False,"error":"no script"},400); return
            r = run_cmd(["bash","-c",script], timeout=60)
            self._json(r); return

        if p == "/api/termux/env":
            key   = body.get("key","").strip()
            value = body.get("value","").strip()
            if not key: self._json({"ok":False,"error":"no key"},400); return
            bashrc = Path(os.environ.get("HOME",str(Path.home()))) / ".bashrc"
            with open(str(bashrc),"a") as f:
                f.write(f'\nexport {key}="{value}"\n')
            self._json({"ok":True,"key":key}); return

        if p == "/api/archive/clear":
            arc = Path(CFG["download_root"]) / ".master_archive"
            if arc.exists(): arc.unlink()
            self._json({"cleared":True}); return

        if p.startswith("/api/library/folder/") and p.endswith("/delete"):
            fname = unquote(p.split("/api/library/folder/")[1].rstrip("/delete"))
            fpath = Path(CFG["download_root"]) / fname
            if fpath.exists() and str(fpath).startswith(CFG["download_root"]):
                shutil.rmtree(fpath)
                self._json({"deleted":True})
            else: self._json({"error":"not found"},404)
            return

        if p == "/api/classifier/scan":
            apply_ = body.get("apply", False)
            threading.Thread(target=_run_classifier, args=(apply_,), daemon=True).start()
            self._json({"started":True,"apply":apply_}); return

        self._json({"error":"not found"},404)

    def do_DELETE(self):
        p = urlparse(self.path).path
        if p.startswith("/api/library/folder/"):
            fname = unquote(p[len("/api/library/folder/"):])
            fpath = Path(CFG["download_root"]) / fname
            if fpath.exists() and str(fpath).startswith(CFG["download_root"]):
                shutil.rmtree(fpath)
                self._json({"deleted":True})
            else: self._json({"error":"not found"},404)
            return
        self._json({"error":"not found"},404)


# ═══════════════════════════════════════════════════════════════
# SYSTEM HELPERS
# ═══════════════════════════════════════════════════════════════
def _run1(cmd):
    try:
        return subprocess.check_output(cmd,stderr=subprocess.DEVNULL,
                                       text=True,timeout=5).strip().splitlines()[0]
    except: return "not found"

def _system_info() -> dict:
    ip   = get_local_ip()
    port = CFG.get("web_port",8765)
    root = Path(CFG["download_root"])
    total = sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) if root.exists() else 0
    active = [j for j in QUEUE.all_jobs() if j["status"] in ("running","queued")]
    return {
        "ytdlp":   _run1(["yt-dlp","--version"]),
        "ffmpeg":  _run1(["ffmpeg","-version"]),
        "python":  _run1(["python3","--version"]),
        "ip": ip, "web_url": f"http://{ip}:{port}",
        "disk_used": fmt_size(total),
        "disk_used_bytes": total,
        "download_root": CFG["download_root"],
        "active_jobs": len(active),
        "total_jobs": len(QUEUE.all_jobs()),
        "settings": CFG,
        "ws_clients": len(_ws_clients),
    }

def _termux_info() -> dict:
    prefix = os.environ.get("PREFIX","/data/data/com.termux/files/usr")
    return {
        "is_termux": os.path.exists(prefix),
        "prefix": prefix,
        "home": str(Path.home()),
        "python_version": sys.version,
        "environment": {k: os.environ.get(k,"") for k in
                        ["HOME","PREFIX","PATH","SHELL","TERMUX_VERSION","ANDROID_ROOT"]},
    }

def _check_tools() -> dict:
    tools = ["yt-dlp","ffmpeg","python3","curl","wget","git",
             "megatools","termux-api","aria2c","rclone"]
    result = {}
    for t in tools:
        try:
            r = subprocess.run(["which",t],capture_output=True,timeout=3)
            result[t] = {"installed": r.returncode==0,
                         "path": r.stdout.decode().strip()}
        except: result[t] = {"installed":False,"path":""}
    return {"tools": result}

def _storage_info() -> dict:
    mounts = []
    for path in [os.path.expanduser("~/storage/shared"),"/sdcard","/storage/emulated/0"]:
        accessible = os.path.isdir(path) and os.access(path, os.R_OK|os.W_OK)
        mounts.append({"path":path,"accessible":accessible})
    return {"mounts":mounts,"storage_setup":os.path.isdir(os.path.expanduser("~/storage/shared"))}

def _services() -> dict:
    svcs = []
    try:
        r = subprocess.run(["pgrep","-fl","python"],capture_output=True,text=True,timeout=3)
        for line in r.stdout.splitlines():
            if "server.py" in line or "uvicorn" in line:
                svcs.append({"name":"AW Web Server","running":True,"info":line[:60]})
        r2 = subprocess.run(["pgrep","-fl","yt-dlp"],capture_output=True,text=True,timeout=3)
        for line in r2.stdout.splitlines():
            svcs.append({"name":"yt-dlp","running":True,"info":line[:60]})
    except: pass
    return {"services":svcs}

def _permissions() -> dict:
    perms = {}
    for name, cmd in [("battery",["termux-battery-status"]),
                       ("notification",["termux-notification-list"]),
                       ("camera",["termux-camera-info"])]:
        try:
            p = subprocess.run(cmd,capture_output=True,timeout=3)
            perms[name] = p.returncode == 0
        except: perms[name] = False
    return {"permissions":perms}

# ═══════════════════════════════════════════════════════════════
# AI CLASSIFIER
# ═══════════════════════════════════════════════════════════════
_CLASSIFY_RUNNING = False

def _run_classifier(apply_: bool):
    global _CLASSIFY_RUNNING
    _CLASSIFY_RUNNING = True
    root = Path(CFG["download_root"])
    platform_dirs = {"YouTube","Facebook","Instagram","TikTok","Other"}
    results = []
    media_exts = {".mp4",".mkv",".webm",".mp3",".m4a",".flac",".wav"}

    for f in root.rglob("*"):
        if not f.is_file(): continue
        if f.suffix.lower() not in media_exts: continue
        if f.name.startswith("."): continue
        parts = f.relative_to(root).parts
        if parts[0] in platform_dirs: continue

        broadcast({"type":"classifier_progress","file":f.name,"message":f"Analyzing: {f.name[:50]}"})

        clean = re.sub(r'\[.*?\]','',f.stem)
        clean = re.sub(r'\.(mp4|mkv|webm|mp3|m4a|flac)$','',clean,flags=re.I).strip()
        if not clean: continue

        try:
            r = subprocess.run(
                ["yt-dlp","--dump-single-json","--no-warnings",
                 "--no-playlist",f"ytsearch1:{clean}"],
                capture_output=True,text=True,timeout=20,
            )
            if r.returncode==0 and r.stdout.strip():
                d = json.loads(r.stdout)
                entries = d.get("entries",[d])
                if entries:
                    e = entries[0]
                    channel  = re.sub(r'[/\\:*?"<>|]','_',(e.get("uploader") or e.get("channel") or "Unknown"))[:40]
                    playlist = re.sub(r'[/\\:*?"<>|]','_',(e.get("playlist") or ""))[:40]
                    dest_dir = root / "YouTube" / channel
                    if playlist: dest_dir = dest_dir / playlist
                    dest_dir.mkdir(parents=True,exist_ok=True)
                    new_path = dest_dir / f.name
                    item = {
                        "file": f.name,
                        "from": str(f.relative_to(root)),
                        "to":   str(new_path.relative_to(root)),
                        "channel": channel, "playlist": playlist,
                        "url": e.get("webpage_url",""),
                    }
                    results.append(item)
                    if apply_:
                        try: shutil.move(str(f), str(new_path))
                        except Exception as err:
                            broadcast({"type":"classifier_error","file":f.name,"error":str(err)})
        except: pass

    _CLASSIFY_RUNNING = False
    broadcast({"type":"classifier_done","results":results,"applied":apply_})


# ═══════════════════════════════════════════════════════════════
# HTML — Complete single-file SPA
# ═══════════════════════════════════════════════════════════════
HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AW Downloader Pro</title>
<style>
:root{
  --bg:#04050a;--bg2:#080c14;--surf:#0c1220;--surf2:#111827;--surf3:#1a2235;
  --b:#1e2d45;--b2:#263447;
  --acc:#3b82f6;--acc2:#60a5fa;--acc3:#93c5fd;
  --pur:#8b5cf6;--pur2:#a78bfa;
  --cy:#06b6d4;--cy2:#22d3ee;
  --gr:#10b981;--gr2:#34d399;
  --re:#ef4444;--re2:#f87171;
  --ye:#f59e0b;--ye2:#fbbf24;
  --pk:#ec4899;
  --tx:#e2e8f0;--tx2:#94a3b8;--tx3:#64748b;
  --mono:'Courier New',monospace;
  --sans:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
  --r:12px;--rs:8px;--rxs:5px;
}
*{box-sizing:border-box;margin:0;padding:0}
html{font-size:14px}
body{background:var(--bg);color:var(--tx);font-family:var(--sans);min-height:100vh;overflow-x:hidden}
::-webkit-scrollbar{width:5px;height:5px}
::-webkit-scrollbar-thumb{background:var(--b2);border-radius:3px}
input,select,textarea{
  background:var(--surf2);border:1px solid var(--b2);border-radius:var(--rs);
  color:var(--tx);padding:8px 11px;font-size:.875rem;font-family:var(--sans);
  width:100%;outline:none;transition:border-color .2s,box-shadow .2s;
}
input:focus,select:focus,textarea:focus{border-color:var(--acc);box-shadow:0 0 0 3px #3b82f620}
input::placeholder,textarea::placeholder{color:var(--tx3)}
select{cursor:pointer;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6'%3E%3Cpath d='M0 0l5 6 5-6z' fill='%2364748b'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 10px center;padding-right:28px;-webkit-appearance:none;appearance:none}
textarea{resize:vertical;min-height:64px;line-height:1.5}
button{font-family:var(--sans);font-weight:600;cursor:pointer;border:none;border-radius:var(--rs);transition:all .15s;display:inline-flex;align-items:center;gap:5px;white-space:nowrap}
button:active{transform:scale(.97)}
button:disabled{opacity:.5;cursor:not-allowed;transform:none!important}
.btn{padding:8px 16px;font-size:.83rem}
.btn-p{background:var(--acc);color:#fff}.btn-p:hover{background:var(--acc2);box-shadow:0 0 18px #3b82f650}
.btn-g{background:var(--surf2);color:var(--tx);border:1px solid var(--b2)}.btn-g:hover{border-color:var(--tx3)}
.btn-d{background:#ef444418;color:var(--re);border:1px solid #ef444328}.btn-d:hover{background:var(--re);color:#fff}
.btn-pu{background:#a78bfa20;color:var(--pur2);border:1px solid #a78bfa30}.btn-pu:hover{background:var(--pur);color:#fff}
.btn-xs{padding:3px 9px;font-size:.7rem;border-radius:5px}
.btn-sm{padding:6px 12px;font-size:.78rem}
.btn-lg{padding:12px 24px;font-size:1rem;font-weight:700}
.btn-block{width:100%;justify-content:center}
/* Sidebar */
#app{display:grid;grid-template-columns:190px 1fr;min-height:100vh;position:relative;z-index:10}
aside{background:rgba(8,12,20,.9);border-right:1px solid var(--b);display:flex;flex-direction:column;position:sticky;top:0;height:100vh;overflow-y:auto}
.logo{padding:16px;border-bottom:1px solid var(--b);display:flex;align-items:center;gap:9px}
.logo-icon{width:30px;height:30px;border-radius:8px;background:linear-gradient(135deg,var(--acc),var(--pur));display:flex;align-items:center;justify-content:center;font-size:.9rem;flex-shrink:0}
.logo-name{font-weight:800;font-size:.9rem;color:#fff;line-height:1.1}
.logo-ver{font-size:.6rem;color:var(--tx3);font-family:var(--mono)}
nav{flex:1;padding:8px 6px;display:flex;flex-direction:column;gap:2px}
.nav-btn{width:100%;text-align:left;display:flex;align-items:center;gap:9px;padding:9px 10px;border-radius:8px;background:transparent;color:var(--tx3);font-size:.82rem;font-weight:500;cursor:pointer;border:1px solid transparent;transition:all .15s}
.nav-btn:hover{background:var(--surf);color:var(--tx2)}
.nav-btn.active{background:rgba(59,130,246,.12);border-color:rgba(59,130,246,.25);color:var(--acc2);font-weight:700}
.nav-icon{width:18px;text-align:center;font-size:.95rem}
.nav-badge{margin-left:auto;background:var(--acc);color:#fff;border-radius:20px;padding:1px 7px;font-size:.6rem;font-weight:800}
.sidebar-status{padding:10px 12px;border-top:1px solid var(--b);font-size:.65rem;display:flex;flex-direction:column;gap:4px;color:var(--tx3)}
.dot{display:inline-block;width:6px;height:6px;border-radius:50%}
.dot-green{background:var(--gr);box-shadow:0 0 6px var(--gr)}
.dot-red{background:var(--re)}
/* Main */
main{display:flex;flex-direction:column;overflow:hidden}
.topbar{height:48px;background:rgba(8,12,20,.8);border-bottom:1px solid var(--b);display:flex;align-items:center;padding:0 18px;gap:12px;position:sticky;top:0;z-index:50;backdrop-filter:blur(12px)}
.topbar-title{font-weight:700;font-size:.88rem;color:var(--tx2)}
.topbar-right{margin-left:auto;display:flex;align-items:center;gap:12px;font-size:.68rem;color:var(--tx3)}
.content{flex:1;padding:18px;overflow-y:auto;max-width:860px;margin:0 auto;width:100%}
/* Cards */
.card{background:var(--surf);border:1px solid var(--b);border-radius:var(--r);overflow:hidden;margin-bottom:14px}
.card-h{padding:11px 15px;border-bottom:1px solid var(--b);display:flex;align-items:center;gap:8px}
.card-title{font-size:.62rem;font-weight:800;color:var(--tx3);text-transform:uppercase;letter-spacing:.1em;flex:1}
.card-b{padding:13px 15px}
/* Section */
.sec-title{display:flex;align-items:center;gap:10px;font-size:.6rem;font-weight:800;color:var(--tx3);text-transform:uppercase;letter-spacing:.12em;padding-bottom:7px;margin-bottom:8px}
.sec-title::after{content:'';flex:1;height:1px;background:var(--b)}
/* Grid */
.grid-2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.grid-3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px}
.span2{grid-column:1/-1}
.field{display:flex;flex-direction:column;gap:4px}
.field-lbl{font-size:.63rem;font-weight:800;color:var(--tx3);text-transform:uppercase;letter-spacing:.07em}
.field-hint{font-size:.63rem;color:var(--tx3);margin-top:2px;line-height:1.35}
/* Fgroup */
.fgroup{background:var(--surf2);border:1px solid var(--b2);border-radius:var(--r);overflow:hidden;margin-bottom:10px}
.frow{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:11px 13px;border-bottom:1px solid var(--b)}
.frow:last-child{border-bottom:none}
.frow.s1{grid-template-columns:1fr}
.frow.s3{grid-template-columns:1fr 1fr 1fr}
/* Toggle */
.toggle-row{display:flex;align-items:center;justify-content:space-between;padding:9px 0;border-bottom:1px solid var(--b)}
.toggle-row:last-child{border-bottom:none}
.toggle-lbl{flex:1;padding-right:12px}
.toggle-name{font-size:.8rem;font-weight:600;color:var(--tx)}
.toggle-desc{font-size:.68rem;color:var(--tx3);margin-top:1px}
.sw{position:relative;display:inline-block;width:38px;height:21px;flex-shrink:0;cursor:pointer}
.sw input{opacity:0;width:0;height:0}
.sl{position:absolute;inset:0;background:var(--b2);border-radius:21px;transition:.2s;border:1px solid var(--b2)}
.sl::before{content:'';position:absolute;height:15px;width:15px;left:2px;bottom:2px;background:var(--tx3);border-radius:50%;transition:.2s}
.sw input:checked+.sl{background:#3b82f628;border-color:var(--acc)}
.sw input:checked+.sl::before{transform:translateX(17px);background:var(--acc)}
/* Pills */
.pills{display:flex;flex-wrap:wrap;gap:6px}
.pill{padding:5px 12px;border-radius:20px;font-size:.73rem;font-weight:700;cursor:pointer;border:1px solid var(--b2);background:var(--surf2);color:var(--tx3);transition:all .15s;font-family:var(--sans)}
.pill:hover{border-color:var(--tx3);color:var(--tx)}
.pill.active{border-color:var(--acc);color:var(--acc2);background:rgba(59,130,246,.15);box-shadow:0 0 10px #3b82f630}
.pill.audio.active{border-color:var(--pur);color:var(--pur2);background:rgba(139,92,246,.15)}
/* Progress */
.prog-track{height:3px;background:var(--b);border-radius:2px;overflow:hidden;margin:7px 0}
.prog-fill{height:100%;border-radius:2px;transition:width .5s ease;background:linear-gradient(90deg,var(--acc),var(--acc2))}
.prog-fill.done{background:linear-gradient(90deg,var(--gr),var(--gr2))}
.prog-fill.error{background:var(--re)}
/* Job */
.job{background:var(--surf2);border:1px solid var(--b2);border-radius:var(--r);padding:13px;margin-bottom:10px}
.job-top{display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:6px}
.job-name{font-weight:700;font-size:.83rem;color:#fff;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:70%}
.job-url{font-size:.68rem;color:var(--tx3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:2px;max-width:85%}
.status-pill{padding:2px 9px;border-radius:20px;font-size:.62rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase;flex-shrink:0}
.sp-queued{background:rgba(245,158,11,.2);color:var(--ye2);border:1px solid rgba(245,158,11,.35)}
.sp-running{background:rgba(59,130,246,.2);color:var(--acc2);border:1px solid rgba(59,130,246,.35)}
.sp-done{background:rgba(16,185,129,.2);color:var(--gr2);border:1px solid rgba(16,185,129,.35)}
.sp-error{background:rgba(239,68,68,.2);color:var(--re2);border:1px solid rgba(239,68,68,.35)}
.sp-cancelled{background:var(--surf);color:var(--tx3);border:1px solid var(--b)}
.job-stats{display:flex;flex-wrap:wrap;gap:10px;font-size:.68rem;color:var(--tx3);margin-bottom:7px}
.job-stats b{color:var(--tx)}
.job-act{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.logbox{display:none;margin-top:8px;padding:9px;background:var(--bg2);border:1px solid var(--b);border-radius:6px;font-family:var(--mono);font-size:.65rem;max-height:170px;overflow-y:auto;white-space:pre-wrap;word-break:break-all;line-height:1.55}
.logbox.open{display:block}
.logbox .le{color:var(--re2)}.logbox .lk{color:var(--gr2)}.logbox .li{color:var(--acc3)}
/* Badge */
.badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:20px;font-size:.63rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase}
.badge-blue{background:rgba(59,130,246,.15);color:var(--acc2);border:1px solid rgba(59,130,246,.3)}
.badge-green{background:rgba(16,185,129,.15);color:var(--gr2);border:1px solid rgba(16,185,129,.3)}
.badge-red{background:rgba(239,68,68,.15);color:var(--re2);border:1px solid rgba(239,68,68,.3)}
.badge-yellow{background:rgba(245,158,11,.15);color:var(--ye2);border:1px solid rgba(245,158,11,.3)}
.badge-purple{background:rgba(139,92,246,.15);color:var(--pur2);border:1px solid rgba(139,92,246,.3)}
.badge-gray{background:var(--surf3);color:var(--tx3);border:1px solid var(--b)}
/* Stats tiles */
.stat-tile{background:var(--surf);border:1px solid var(--b);border-radius:var(--r);padding:10px 13px;flex:1;min-width:80px}
.stat-val{font-size:1.35rem;font-weight:800;margin-bottom:2px}
.stat-lbl{font-size:.68rem;color:var(--tx3)}
/* Folder */
.folder{background:var(--surf);border:1px solid var(--b);border-radius:var(--r);overflow:hidden;margin-bottom:8px}
.folder-hd{display:flex;align-items:center;gap:10px;padding:10px 13px;cursor:pointer;transition:background .12s;user-select:none}
.folder-hd:hover{background:rgba(255,255,255,.03)}
.folder-arrow{font-size:.6rem;color:var(--tx3);transition:transform .2s;flex-shrink:0}
.folder.open .folder-arrow{transform:rotate(90deg)}
.folder-name{font-weight:700;font-size:.82rem;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.folder-meta{font-size:.68rem;color:var(--tx3);white-space:nowrap;flex-shrink:0}
.folder-files{display:none;border-top:1px solid var(--b)}
.folder.open .folder-files{display:block}
.frow-file{display:flex;align-items:center;gap:9px;padding:7px 13px;font-size:.75rem;border-bottom:1px solid rgba(30,45,69,.4);cursor:pointer;transition:background .12s}
.frow-file:hover{background:rgba(255,255,255,.03)}
.frow-file:last-child{border-bottom:none}
.fext{width:30px;height:20px;border-radius:4px;display:flex;align-items:center;justify-content:center;font-size:.55rem;font-weight:800;flex-shrink:0}
.fext-video{background:rgba(59,130,246,.2);color:var(--acc2)}
.fext-audio{background:rgba(16,185,129,.2);color:var(--gr2)}
.fext-image{background:rgba(139,92,246,.2);color:var(--pur2)}
.fext-other{background:rgba(245,158,11,.2);color:var(--ye2)}
/* Info tiles */
.info-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:14px}
.info-tile{background:var(--surf2);border:1px solid var(--b2);border-radius:8px;padding:10px 12px}
.info-k{font-size:.6rem;font-weight:800;color:var(--tx3);text-transform:uppercase;letter-spacing:.08em;margin-bottom:3px}
.info-v{font-size:.78rem;color:var(--tx);font-family:var(--mono);word-break:break-all}
.info-v.ok{color:var(--gr2)}.info-v.bad{color:var(--re2)}
/* Tab nav */
.tabs{display:flex;gap:1px;border-bottom:1px solid var(--b);margin-bottom:14px}
.tab{padding:7px 13px;font-size:.78rem;font-weight:700;cursor:pointer;background:transparent;border:none;border-bottom:2px solid transparent;color:var(--tx3);transition:all .15s;font-family:var(--sans);text-transform:capitalize}
.tab:hover{color:var(--tx2)}
.tab.active{color:var(--acc2);border-bottom-color:var(--acc)}
/* Empty */
.empty{padding:44px 20px;text-align:center;color:var(--tx3)}
.empty-icon{font-size:2.4rem;opacity:.3;margin-bottom:8px}
.empty-text{font-size:.8rem}
/* Probe */
.probe-result{margin-top:10px;padding:11px 13px;background:var(--surf2);border:1px solid var(--b2);border-radius:var(--rs);display:none}
.probe-result.show{display:block}
.probe-info{display:flex;gap:12px}
.probe-thumb{width:80px;height:50px;object-fit:cover;border-radius:6px;flex-shrink:0}
.probe-row{display:flex;gap:8px;padding:2px 0;font-size:.73rem}
.probe-k{color:var(--tx3);min-width:58px;font-weight:700}
/* Url type badge */
.type-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:20px;font-size:.62rem;font-weight:800;letter-spacing:.05em;background:var(--surf2);color:var(--tx3);border:1px solid var(--b2);transition:all .3s}
/* Bulk */
.bulk-item{display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:6px;font-size:.75rem;border:1px solid var(--b);background:var(--surf2);margin-bottom:5px;transition:all .15s}
.bulk-item.sel{background:rgba(59,130,246,.07);border-color:rgba(59,130,246,.25)}
/* Media player overlay */
#player-overlay{display:none;position:fixed;inset:0;background:rgba(0,0,0,.92);z-index:500;flex-direction:column;align-items:center;justify-content:center;padding:20px;backdrop-filter:blur(8px)}
#player-overlay.show{display:flex}
#player-wrap{width:100%;max-width:860px}
#player-header{display:flex;align-items:center;gap:10px;margin-bottom:12px}
#player-title{flex:1;font-weight:700;font-size:.88rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
video,audio{width:100%;border-radius:var(--r);background:#000;outline:none}
/* Toast */
#toast-stack{position:fixed;bottom:18px;right:14px;z-index:9999;display:flex;flex-direction:column;gap:7px;pointer-events:none;max-width:300px}
.toast{background:var(--surf);border:1px solid var(--b2);border-radius:var(--r);padding:9px 14px;display:flex;align-items:flex-start;gap:8px;box-shadow:0 6px 24px rgba(0,0,0,.6);animation:slideIn .25s ease;pointer-events:auto}
.toast.out{animation:slideOut .25s ease forwards}
@keyframes slideIn{from{opacity:0;transform:translateX(24px)}to{opacity:1;transform:none}}
@keyframes slideOut{from{opacity:1;transform:none}to{opacity:0;transform:translateX(24px)}}
.toast-ok{border-color:rgba(16,185,129,.4)}.toast-ok .t-icon{color:var(--gr2)}
.toast-err{border-color:rgba(239,68,68,.4)}.toast-err .t-icon{color:var(--re2)}
.toast-info{border-color:rgba(59,130,246,.4)}.toast-info .t-icon{color:var(--acc2)}
.t-icon{font-size:1rem;flex-shrink:0;margin-top:1px}
.t-body{flex:1}.t-title{font-weight:700;font-size:.8rem;color:var(--tx)}
.t-msg{font-size:.72rem;color:var(--tx3);margin-top:2px;line-height:1.3}
/* BG canvas */
#bg-stellar,#bg-quantum{position:fixed;inset:0;pointer-events:none;z-index:1;width:100%;height:100%}
#bg-stellar{z-index:1;opacity:.7}#bg-quantum{z-index:2;opacity:.45}
.deep-glow{position:fixed;inset:0;z-index:0;pointer-events:none;background:radial-gradient(ellipse 80% 60% at 20% 30%,rgba(139,92,246,.08) 0%,transparent 60%),radial-gradient(ellipse 60% 80% at 80% 70%,rgba(6,182,212,.06) 0%,transparent 60%),radial-gradient(ellipse 50% 50% at 50% 50%,rgba(236,72,153,.04) 0%,transparent 70%)}
/* Web URL banner */
.web-url-banner{background:linear-gradient(135deg,rgba(59,130,246,.12),rgba(139,92,246,.12));border:1px solid rgba(59,130,246,.25);border-radius:var(--r);padding:14px 18px;display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:14px}
/* Responsive */
@media(max-width:600px){
  #app{grid-template-columns:1fr}
  aside{display:none}
  .grid-2,.grid-3{grid-template-columns:1fr}
  .frow,.frow.s3{grid-template-columns:1fr}
  .info-grid{grid-template-columns:1fr}
}
/* Spinner */
.spin{display:inline-block;width:14px;height:14px;border:2px solid rgba(59,130,246,.3);border-top:2px solid var(--acc);border-radius:50%;animation:rot .7s linear infinite}
@keyframes rot{to{transform:rotate(360deg)}}
.hidden{display:none!important}
</style>
</head>
<body>
<div class="deep-glow"></div>
<canvas id="bg-stellar"></canvas>
<canvas id="bg-quantum"></canvas>

<div id="app">
<!-- ── Sidebar ── -->
<aside>
  <div class="logo">
    <div class="logo-icon">⬇</div>
    <div><div class="logo-name">AW Downloader</div><div class="logo-ver">Pro v5.0</div></div>
  </div>
  <nav>
    <button class="nav-btn active" onclick="showPage('download')" data-page="download">
      <span class="nav-icon">⬇</span>Download
    </button>
    <button class="nav-btn" onclick="showPage('jobs')" data-page="jobs">
      <span class="nav-icon">⚡</span>Jobs
      <span class="nav-badge hidden" id="jobs-badge">0</span>
    </button>
    <button class="nav-btn" onclick="showPage('library')" data-page="library">
      <span class="nav-icon">📁</span>Library
    </button>
    <button class="nav-btn" onclick="showPage('settings')" data-page="settings">
      <span class="nav-icon">⚙</span>Settings
    </button>
    <button class="nav-btn" onclick="showPage('termux')" data-page="termux">
      <span class="nav-icon">🖥</span>Termux
    </button>
    <button class="nav-btn" onclick="showPage('system')" data-page="system">
      <span class="nav-icon">ℹ</span>System
    </button>
  </nav>
  <div class="sidebar-status">
    <div><span class="dot" id="ws-dot" style="background:var(--re)"></span> <span id="ws-label">Connecting…</span></div>
    <div id="sb-ip" style="font-family:var(--mono)"></div>
    <div id="sb-disk"></div>
    <div id="sb-arch"></div>
  </div>
</aside>

<!-- ── Main ── -->
<main>
  <div class="topbar">
    <span class="topbar-title" id="topbar-title">⬇ Download</span>
    <div class="topbar-right">
      <span id="h-ytdlp" style="font-family:var(--mono)"></span>
      <span><span class="dot" id="ws-dot2" style="background:var(--re)"></span> <span id="ws-label2">Offline</span></span>
    </div>
  </div>
  <div class="content">

  <!-- ══ DOWNLOAD ══ -->
  <div id="page-download">
    <div class="card">
      <div class="card-h">
        <span class="card-title">URL</span>
        <span class="type-badge" id="type-badge">paste a URL</span>
        <button class="btn btn-g btn-xs" style="margin-left:8px" onclick="toggleBulk()">📋 Bulk</button>
      </div>
      <div class="card-b">
        <div style="display:flex;gap:8px;align-items:flex-start">
          <textarea id="url-input" rows="2"
            placeholder="YouTube · Facebook · Instagram · Drive · Mega · direct link…"
            oninput="onUrlInput(this.value)"
            ondrop="handleDrop(event)"
            ondragover="event.preventDefault()"
            style="flex:1;padding-right:8px"></textarea>
          <div style="display:flex;flex-direction:column;gap:5px;flex-shrink:0">
            <button class="btn btn-g btn-xs" onclick="doProbe()" id="probe-btn">🔍 Probe</button>
            <button class="btn btn-g btn-xs hidden" id="add-bulk-btn" onclick="addToBulk()">+ Add</button>
          </div>
        </div>
        <!-- Probe result -->
        <div class="probe-result" id="probe-result">
          <div class="probe-info" id="probe-info"></div>
          <div id="probe-formats" style="margin-top:10px"></div>
        </div>
        <!-- Bulk list -->
        <div id="bulk-list" class="hidden" style="margin-top:10px"></div>
      </div>
    </div>

    <!-- Quality -->
    <div class="card" id="quality-card">
      <div class="card-h"><span class="card-title">🎬 Quality</span></div>
      <div class="card-b">
        <div class="pills" id="quality-pills">
          <div class="pill" data-q="best" onclick="selQ(this)">◈ Best</div>
          <div class="pill" data-q="2160" onclick="selQ(this)">4K</div>
          <div class="pill active" data-q="1080" onclick="selQ(this)">1080p</div>
          <div class="pill" data-q="720" onclick="selQ(this)">720p</div>
          <div class="pill" data-q="480" onclick="selQ(this)">480p</div>
          <div class="pill" data-q="360" onclick="selQ(this)">360p</div>
          <div class="pill audio" data-q="mp3" onclick="selQ(this)">♫ MP3</div>
          <div class="pill audio" data-q="m4a" onclick="selQ(this)">♫ M4A</div>
          <div class="pill audio" data-q="flac" onclick="selQ(this)">♫ FLAC</div>
        </div>
      </div>
    </div>

    <!-- Channel mode -->
    <div class="card hidden" id="mode-card">
      <div class="card-h"><span class="card-title">📡 Channel Mode</span></div>
      <div class="card-b">
        <div class="pills" id="mode-pills">
          <div class="pill active" data-m="uploads" onclick="selMode(this)">📺 Uploads</div>
          <div class="pill" data-m="playlists" onclick="selMode(this)">📋 Playlists</div>
          <div class="pill" data-m="all" onclick="selMode(this)">🔀 All+Dedup</div>
          <div class="pill" data-m="all_uncategorized" onclick="selMode(this)">✦ +Uncat</div>
          <div class="pill" data-m="latest" onclick="selMode(this)">🕐 Latest</div>
          <div class="pill" data-m="custom_playlist" onclick="selMode(this)">🔗 Custom PL</div>
        </div>
        <div id="custom-pl-wrap" class="hidden" style="margin-top:10px">
          <input type="url" id="custom-pl-input" placeholder="https://youtube.com/playlist?list=…">
        </div>
        <div id="latest-date-wrap" class="hidden" style="margin-top:10px">
          <div class="field">
            <label class="field-lbl">Download videos after date (YYYYMMDD)</label>
            <input type="text" id="latest-date-input" placeholder="20240101">
          </div>
        </div>
      </div>
    </div>

    <!-- Advanced -->
    <div class="card">
      <div class="card-h" style="cursor:pointer" onclick="toggleAdv()">
        <span class="card-title">⚙ Advanced Options</span>
        <span style="margin-left:auto;font-size:.68rem;color:var(--tx3)" id="adv-arrow">▼ expand</span>
      </div>
      <div id="adv-body" class="hidden">
        <div class="card-b">
          <div class="grid-2" style="gap:10px;margin-bottom:12px">
            <div class="field"><label class="field-lbl">Rate Limit</label><input type="text" id="ao-rate" placeholder="2M  500K"></div>
            <div class="field"><label class="field-lbl">Concurrent Fragments</label><input type="number" id="ao-frags" placeholder="4" min="1" max="16"></div>
            <div class="field"><label class="field-lbl">Playlist Start #</label><input type="number" id="ao-pls" placeholder="1" min="1"></div>
            <div class="field"><label class="field-lbl">Playlist End #</label><input type="number" id="ao-ple" placeholder="50" min="1"></div>
            <div class="field"><label class="field-lbl">Date After (YYYYMMDD)</label><input type="text" id="ao-da" placeholder="20240101"></div>
            <div class="field"><label class="field-lbl">Date Before (YYYYMMDD)</label><input type="text" id="ao-db" placeholder="20241231"></div>
            <div class="field"><label class="field-lbl">Cookies File</label><input type="text" id="ao-ck" placeholder="/sdcard/cookies.txt"></div>
            <div class="field"><label class="field-lbl">Proxy</label><input type="text" id="ao-px" placeholder="socks5://127.0.0.1:1080"></div>
            <div class="field span2"><label class="field-lbl">Output Template</label><input type="text" id="ao-tmpl" placeholder="%(title)s [%(id)s].%(ext)s"></div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:10px">
            <label style="display:flex;align-items:center;gap:5px;font-size:.78rem;cursor:pointer"><input type="checkbox" id="ao-et" style="width:auto"> Embed thumbnail</label>
            <label style="display:flex;align-items:center;gap:5px;font-size:.78rem;cursor:pointer"><input type="checkbox" id="ao-sb" style="width:auto"> SponsorBlock</label>
            <label style="display:flex;align-items:center;gap:5px;font-size:.78rem;cursor:pointer"><input type="checkbox" id="ao-subs" style="width:auto"> Embed subtitles</label>
            <label style="display:flex;align-items:center;gap:5px;font-size:.78rem;cursor:pointer"><input type="checkbox" id="ao-np" style="width:auto"> Single video only</label>
            <label style="display:flex;align-items:center;gap:5px;font-size:.78rem;cursor:pointer"><input type="checkbox" id="ao-geo" style="width:auto"> Geo bypass</label>
          </div>
        </div>
      </div>
    </div>

    <button class="btn btn-p btn-lg btn-block" id="dl-btn" onclick="startDL()"
      style="border-radius:var(--r);box-shadow:0 0 20px #3b82f640;margin-bottom:6px">
      ⬇ Start Download
    </button>
  </div>

  <!-- ══ JOBS ══ -->
  <div id="page-jobs" class="hidden">
    <div style="display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap" id="job-stats-row"></div>
    <div class="card">
      <div class="card-h">
        <span class="card-title">⚡ Active &amp; Recent</span>
        <button class="btn btn-g btn-xs" onclick="clearDone()" style="margin-left:auto">Clear done</button>
      </div>
      <div class="card-b" style="padding-top:6px" id="jobs-list">
        <div class="empty"><div class="empty-icon">🌀</div><div class="empty-text">No downloads yet</div></div>
      </div>
    </div>
  </div>

  <!-- ══ LIBRARY ══ -->
  <div id="page-library" class="hidden">
    <div style="display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap" id="lib-stats-row"></div>
    <div class="card">
      <div class="card-h">
        <span class="card-title">📁 Files</span>
        <div style="margin-left:auto;display:flex;gap:6px">
          <button class="btn btn-g btn-xs" onclick="loadLibrary()">↻</button>
          <a href="/api/archive/export" download><button class="btn btn-pu btn-xs">⬇ Export Archive</button></a>
        </div>
      </div>
      <div class="card-b" style="padding-top:8px">
        <input type="text" placeholder="Search folders…" id="lib-search" oninput="filterLibrary(this.value)" style="margin-bottom:12px">
        <div id="lib-list"><div class="empty"><div class="empty-icon">📭</div><div class="empty-text">No downloads yet</div></div></div>
      </div>
    </div>
  </div>

  <!-- ══ SETTINGS ══ -->
  <div id="page-settings" class="hidden">

    <div class="card">
      <div class="card-h"><span class="card-title">⚙ General</span></div>
      <div class="card-b">
        <div class="sec-title">Paths</div>
        <div class="fgroup">
          <div class="frow s1">
            <div class="field"><label class="field-lbl">Download Root Folder</label><input type="text" id="s-root" placeholder="/sdcard/Download/AW-DL"><span class="field-hint">Where all files are saved</span></div>
          </div>
          <div class="frow">
            <div class="field"><label class="field-lbl">Web UI Port</label><input type="number" id="s-port" min="1024" max="65535"><span class="field-hint">Restart after change</span></div>
            <div class="field"><label class="field-lbl">Output Template</label><input type="text" id="s-tmpl"><span class="field-hint">yt-dlp %(title)s tokens</span></div>
          </div>
        </div>
        <div class="sec-title">Web UI</div>
        <div class="fgroup"><div style="padding:0 13px">
          <div class="toggle-row">
            <div class="toggle-lbl"><div class="toggle-name">Auto-start Web UI with TUI</div><div class="toggle-desc">Launches automatically when running awdl in Termux</div></div>
            <label class="sw"><input type="checkbox" id="s-autostart" onchange="settingChanged()"><span class="sl"></span></label>
          </div>
        </div></div>
      </div>
    </div>

    <div class="card">
      <div class="card-h"><span class="card-title">⬇ Download Engine</span></div>
      <div class="card-b">
        <div class="sec-title">Performance</div>
        <div class="fgroup">
          <div class="frow s3">
            <div class="field"><label class="field-lbl">Concurrent Fragments</label><input type="number" id="s-frags" min="1" max="16"></div>
            <div class="field"><label class="field-lbl">Retries</label><input type="number" id="s-ret" min="1" max="50"></div>
            <div class="field"><label class="field-lbl">Fragment Retries</label><input type="number" id="s-fret" min="1" max="50"></div>
          </div>
          <div class="frow s3">
            <div class="field"><label class="field-lbl">Retry Sleep (s)</label><input type="number" id="s-rsleep" min="1" max="60"></div>
            <div class="field"><label class="field-lbl">Sleep Between DL</label><input type="text" id="s-sleep" placeholder="e.g. 2"></div>
            <div class="field"><label class="field-lbl">Max Sleep</label><input type="text" id="s-msleep" placeholder="e.g. 5"></div>
          </div>
          <div class="frow">
            <div class="field"><label class="field-lbl">Max Concurrent Jobs</label><input type="number" id="s-maxjobs" min="1" max="10"></div>
            <div class="field"><label class="field-lbl">Rate Limit</label><input type="text" id="s-rate" placeholder="2M  500K  empty=unlimited"></div>
          </div>
          <div class="frow">
            <div class="field"><label class="field-lbl">Merge Format</label><select id="s-merge"><option value="mp4">mp4</option><option value="mkv">mkv</option><option value="webm">webm</option><option value="">auto</option></select></div>
            <div class="field"><label class="field-lbl">Date After (YYYYMMDD)</label><input type="text" id="s-da" placeholder="20240101"></div>
          </div>
          <div class="frow">
            <div class="field"><label class="field-lbl">Date Before (YYYYMMDD)</label><input type="text" id="s-db" placeholder="20241231"></div>
            <div class="field"><label class="field-lbl">Playlist Start/End</label>
              <div style="display:flex;gap:6px"><input type="number" id="s-pls" placeholder="start"><input type="number" id="s-ple" placeholder="end"></div>
            </div>
          </div>
        </div>
        <div class="sec-title">Metadata &amp; Embedding</div>
        <div class="fgroup"><div style="padding:0 13px">
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Embed metadata</div><div class="toggle-desc">--add-metadata (title, artist, date…)</div></div><label class="sw"><input type="checkbox" id="s-emeta" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Embed thumbnail</div><div class="toggle-desc">--embed-thumbnail</div></div><label class="sw"><input type="checkbox" id="s-ethumb" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Write thumbnail file</div><div class="toggle-desc">Save cover art separately</div></div><label class="sw"><input type="checkbox" id="s-wthumb" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Embed subtitles</div><div class="toggle-desc">--write-subs --embed-subs</div></div><label class="sw"><input type="checkbox" id="s-subs" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Write description</div><div class="toggle-desc">Save .description file</div></div><label class="sw"><input type="checkbox" id="s-wdesc" onchange="settingChanged()"><span class="sl"></span></label></div>
        </div>
        <div class="frow s1" style="padding:10px 13px 12px">
          <div class="field"><label class="field-lbl">Subtitle Languages</label><input type="text" id="s-slangs" placeholder="en,ar"></div>
        </div></div>
        <div class="sec-title">Network</div>
        <div class="fgroup">
          <div class="frow">
            <div class="field"><label class="field-lbl">Proxy</label><input type="text" id="s-proxy" placeholder="socks5://127.0.0.1:1080"></div>
            <div class="field"><label class="field-lbl">Cookies File</label><input type="text" id="s-ck" placeholder="/sdcard/cookies.txt"></div>
          </div>
          <div class="frow s1">
            <div class="field"><label class="field-lbl">Cookies from Browser</label><select id="s-ckb"><option value="">None</option><option value="chrome">Chrome</option><option value="firefox">Firefox</option><option value="chromium">Chromium</option></select></div>
          </div>
        </div>
        <div class="sec-title">Extra Features</div>
        <div class="fgroup"><div style="padding:0 13px">
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">SponsorBlock</div><div class="toggle-desc">Remove sponsor, intro, outro, selfpromo</div></div><label class="sw"><input type="checkbox" id="s-sb" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Geo Bypass</div><div class="toggle-desc">--geo-bypass</div></div><label class="sw"><input type="checkbox" id="s-geo" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Prefer Free Formats</div><div class="toggle-desc">webm/opus over mp4/aac</div></div><label class="sw"><input type="checkbox" id="s-pff" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Keep Video After Audio Extract</div><div class="toggle-desc">--keep-video</div></div><label class="sw"><input type="checkbox" id="s-kv" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Clean Junk Files</div><div class="toggle-desc">Auto-delete .webp .json .description .part</div></div><label class="sw"><input type="checkbox" id="s-cj" onchange="settingChanged()"><span class="sl"></span></label></div>
          <div class="toggle-row"><div class="toggle-lbl"><div class="toggle-name">Termux Notifications</div><div class="toggle-desc">Notify on download complete (needs termux-api)</div></div><label class="sw"><input type="checkbox" id="s-notif" onchange="settingChanged()"><span class="sl"></span></label></div>
        </div></div>
      </div>
    </div>

    <div class="card">
      <div class="card-h"><span class="card-title">🗃 Archive</span></div>
      <div class="card-b" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">
        <div>
          <div style="font-weight:700;font-size:.85rem">Master Archive</div>
          <div style="font-size:.72rem;color:var(--tx3);margin-top:3px"><span id="arc-count" style="color:var(--acc2);font-weight:700">—</span> entries — prevents re-downloading</div>
        </div>
        <div style="display:flex;gap:7px">
          <a href="/api/archive/export" download><button class="btn btn-g btn-sm">⬇ Export</button></a>
          <button class="btn btn-d btn-sm" onclick="clearArchive()">🗑 Clear</button>
        </div>
      </div>
    </div>

    <div style="display:flex;gap:10px;flex-wrap:wrap">
      <button class="btn btn-p" onclick="saveSettings()" id="save-btn" style="flex:1">💾 Save Settings</button>
      <button class="btn btn-g" onclick="resetSettings()">↺ Defaults</button>
    </div>
  </div>

  <!-- ══ TERMUX ══ -->
  <div id="page-termux" class="hidden">
    <div class="tabs" id="termux-tabs">
      <button class="tab active" onclick="selTermuxTab('tools')">Tools</button>
      <button class="tab" onclick="selTermuxTab('packages')">Packages</button>
      <button class="tab" onclick="selTermuxTab('storage')">Storage</button>
      <button class="tab" onclick="selTermuxTab('environment')">Env</button>
      <button class="tab" onclick="selTermuxTab('scripts')">Scripts</button>
    </div>
    <div id="termux-tools-tab">
      <div class="card">
        <div class="card-h"><span class="card-title">🔧 Required Tools</span></div>
        <div class="card-b" id="tools-list"><div class="spin"></div></div>
      </div>
      <div class="card">
        <div class="card-h"><span class="card-title">⬆ Updates</span></div>
        <div class="card-b" style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-g btn-sm" onclick="runPkgCmd('update')">pkg update</button>
          <button class="btn btn-g btn-sm" onclick="runPkgCmd('upgrade')">pkg upgrade</button>
          <button class="btn btn-g btn-sm" onclick="installTool('yt-dlp')">Update yt-dlp</button>
        </div>
      </div>
    </div>
    <div id="termux-packages-tab" class="hidden">
      <div class="card">
        <div class="card-h"><span class="card-title">📦 Installed Packages</span></div>
        <div class="card-b">
          <input type="text" placeholder="Search packages…" id="pkg-search" oninput="filterPkgs(this.value)" style="margin-bottom:10px">
          <div id="pkg-list" style="max-height:300px;overflow-y:auto;font-family:var(--mono);font-size:.73rem"></div>
          <div style="display:flex;gap:8px;margin-top:10px">
            <input type="text" id="pkg-install-input" placeholder="Package name…" style="flex:1">
            <button class="btn btn-p btn-sm" onclick="installPkg()">Install</button>
          </div>
        </div>
      </div>
    </div>
    <div id="termux-storage-tab" class="hidden">
      <div class="card">
        <div class="card-h"><span class="card-title">💾 Storage</span></div>
        <div class="card-b">
          <div id="storage-list"></div>
          <button class="btn btn-p btn-sm" style="margin-top:12px" onclick="setupStorage()">📱 Setup Storage Permission</button>
        </div>
      </div>
    </div>
    <div id="termux-environment-tab" class="hidden">
      <div class="card">
        <div class="card-h"><span class="card-title">🔑 Environment Variables</span></div>
        <div class="card-b">
          <div id="env-list" style="font-family:var(--mono);font-size:.73rem;max-height:250px;overflow-y:auto;margin-bottom:12px"></div>
          <div style="display:flex;gap:8px">
            <input type="text" id="env-key" placeholder="KEY" style="flex:.6">
            <input type="text" id="env-val" placeholder="VALUE" style="flex:1">
            <button class="btn btn-p btn-sm" onclick="addEnv()">Add</button>
          </div>
        </div>
      </div>
    </div>
    <div id="termux-scripts-tab" class="hidden">
      <div class="card">
        <div class="card-h"><span class="card-title">📜 Script Runner</span></div>
        <div class="card-b">
          <div style="background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.2);border-radius:6px;padding:7px 10px;font-size:.74rem;color:var(--ye2);margin-bottom:10px">⚠ Scripts run in Termux. Use with caution.</div>
          <textarea id="script-input" rows="6" placeholder="#!/bin/bash&#10;yt-dlp --version" style="font-family:var(--mono);font-size:.78rem;margin-bottom:10px"></textarea>
          <button class="btn btn-p btn-sm" onclick="runScript()" id="run-script-btn">▶ Run Script</button>
          <div id="script-output" class="hidden" style="margin-top:10px;padding:10px;background:var(--bg2);border:1px solid var(--b);border-radius:6px;font-family:var(--mono);font-size:.7rem;max-height:180px;overflow-y:auto;white-space:pre-wrap"></div>
        </div>
      </div>
    </div>
  </div>

  <!-- ══ SYSTEM ══ -->
  <div id="page-system" class="hidden">
    <div class="web-url-banner">
      <span style="font-size:1.3rem">🌐</span>
      <div style="flex:1">
        <div style="font-size:.68rem;color:var(--tx3);font-weight:700;text-transform:uppercase;letter-spacing:.08em;margin-bottom:3px">Open from any device on the same WiFi</div>
        <div style="font-size:1rem;font-weight:800;color:var(--acc2);font-family:var(--mono)" id="sys-weburl">loading…</div>
      </div>
      <button class="btn btn-p btn-sm" onclick="copyWebUrl()">📋 Copy</button>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">ℹ System Info</span><button class="btn btn-g btn-xs" onclick="loadSystem()" style="margin-left:auto">↻</button></div>
      <div class="card-b">
        <div class="info-grid" id="sysinfo-grid"></div>
      </div>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">🧠 AI File Classifier</span></div>
      <div class="card-b">
        <p style="font-size:.82rem;color:var(--tx2);line-height:1.6;margin-bottom:14px">
          Scans unorganized downloaded files and identifies their original YouTube channel/playlist
          using yt-dlp search, then moves them into the correct folder structure automatically.
        </p>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-pu btn-sm" onclick="runClassifier(false)">🔍 Scan Only</button>
          <button class="btn btn-p btn-sm" onclick="runClassifier(true)">🧠 Scan &amp; Organize</button>
        </div>
        <div id="classifier-status" class="hidden" style="margin-top:10px;font-size:.8rem;color:var(--tx3);display:flex;align-items:center;gap:8px">
          <span class="spin"></span> Analyzing files… this may take a while
        </div>
      </div>
    </div>
  </div>

  </div><!-- /content -->
</main>
</div><!-- /app -->

<!-- Media player overlay -->
<div id="player-overlay" onclick="if(event.target===this)closePlayer()">
  <div id="player-wrap">
    <div id="player-header">
      <span id="player-title"></span>
      <span id="player-size" style="font-size:.73rem;color:var(--tx3)"></span>
      <button class="btn btn-g btn-xs" onclick="closePlayer()">✕ Close</button>
    </div>
    <div id="player-content"></div>
  </div>
</div>

<!-- Toast stack -->
<div id="toast-stack"></div>

<script>
// ═══════════════════════════════════════════════════════════════
// STATE
// ═══════════════════════════════════════════════════════════════
let curPage='download', selQuality='1080', selDlMode='uploads';
let jobs={}, dismissed=new Set(), logOpen={}, logCache={};
let library=[], allPkgs=[];
let settings={}, settingsDirty=false;
let ws=null, wsConnected=false;
let bulkMode=false, bulkUrls=[], bulkSel=new Set();

// ═══════════════════════════════════════════════════════════════
// NAVIGATION
// ═══════════════════════════════════════════════════════════════
const PAGE_TITLES={download:'⬇ Download',jobs:'⚡ Jobs',library:'📁 Library',
  settings:'⚙ Settings',termux:'🖥 Termux',system:'ℹ System'};

function showPage(name){
  document.querySelectorAll('[id^=page-]').forEach(el=>el.classList.add('hidden'));
  document.querySelectorAll('.nav-btn').forEach(b=>b.classList.remove('active'));
  const pg=document.getElementById('page-'+name);
  if(pg){pg.classList.remove('hidden');}
  document.querySelectorAll(`.nav-btn[data-page="${name}"]`).forEach(b=>b.classList.add('active'));
  document.getElementById('topbar-title').textContent=PAGE_TITLES[name]||name;
  curPage=name;
  if(name==='library')loadLibrary();
  if(name==='settings')loadSettingsForm();
  if(name==='termux'){loadTools();loadStorage();loadEnv();}
  if(name==='system')loadSystem();
}

// ═══════════════════════════════════════════════════════════════
// TOAST
// ═══════════════════════════════════════════════════════════════
function toast(title,msg,type='ok',dur=3200){
  const stack=document.getElementById('toast-stack');
  const el=document.createElement('div');
  el.className=`toast toast-${type}`;
  const icons={ok:'✓',err:'✗',info:'ℹ'};
  el.innerHTML=`<span class="t-icon">${icons[type]||'·'}</span><div class="t-body"><div class="t-title">${esc(title)}</div>${msg?`<div class="t-msg">${esc(String(msg).slice(0,80))}</div>`:''}</div>`;
  stack.appendChild(el);
  setTimeout(()=>{el.classList.add('out');setTimeout(()=>el.remove(),260);},dur);
}

// ═══════════════════════════════════════════════════════════════
// WEBSOCKET
// ═══════════════════════════════════════════════════════════════
function initWS(){
  const proto=location.protocol==='https:'?'wss':'ws';
  ws=new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen=()=>{
    wsConnected=true;
    setWsDot(true);
  };
  ws.onclose=()=>{
    wsConnected=false;setWsDot(false);
    setTimeout(initWS,3000);
  };
  ws.onmessage=e=>{
    try{
      const msg=JSON.parse(e.data);
      if(msg.type==='job_added'||msg.type==='job_update'||msg.type==='job_progress'){
        jobs[msg.job.id]=msg.job;
        if(curPage==='jobs')renderJobs();
        updateJobsBadge();
      }else if(msg.type==='job_done'){
        jobs[msg.job.id]=msg.job;
        if(curPage==='jobs')renderJobs();
        updateJobsBadge();
        const s=msg.job.status;
        toast(s==='done'?'Download Complete':'Download Failed',
              msg.job.current_file||msg.job.url.slice(0,50),
              s==='done'?'ok':'err');
        loadArchiveCount();
      }else if(msg.type==='classifier_progress'){
        toast('Classifier',msg.message,'info',1500);
      }else if(msg.type==='classifier_done'){
        document.getElementById('classifier-status').classList.add('hidden');
        toast('Classification Done',`${msg.results?.length||0} files identified`,'ok');
      }
    }catch(e){}
  };
}

function setWsDot(ok){
  const cls=ok?'dot-green':'';
  const lbl=ok?'Live':'Offline';
  ['ws-dot','ws-dot2'].forEach(id=>{
    const el=document.getElementById(id);
    if(el){el.className='dot '+(ok?'dot-green':'');el.style.background=ok?'':'var(--re)';}
  });
  ['ws-label','ws-label2'].forEach(id=>{
    const el=document.getElementById(id);if(el)el.textContent=lbl;
  });
}

// ═══════════════════════════════════════════════════════════════
// API HELPERS
// ═══════════════════════════════════════════════════════════════
async function api(path,opts={}){
  const r=await fetch('/api'+path,{
    headers:{'Content-Type':'application/json'},...opts
  });
  const d=await r.json();
  if(!r.ok) throw new Error(d.error||d.detail||r.statusText);
  return d;
}

// ═══════════════════════════════════════════════════════════════
// URL DETECTION
// ═══════════════════════════════════════════════════════════════
function detectType(url){
  if(/youtube\.com\/(@|channel\/|c\/|user\/)/.test(url))return'channel';
  if(/youtube\.com\/playlist/.test(url))return'playlist';
  if(/youtube\.com\/watch|youtu\.be\//.test(url))return'video';
  if(/facebook\.com\/(watch|videos|reel|profile|groups|pages)|fb\.watch/.test(url))return'facebook';
  if(/instagram\.com\/(reel|p|tv)\//.test(url))return'instagram';
  if(/tiktok\.com\/@.+\/video\//.test(url))return'tiktok';
  if(/twitter\.com|x\.com/.test(url))return'twitter';
  if(/vimeo\.com\/\d+/.test(url))return'vimeo';
  if(/drive\.google|dropbox\.com|mega\.nz|mediafire\.com|gofile\.io|pixeldrain|sendspace|wetransfer/.test(url))return'file';
  if(/\.(zip|rar|7z|apk|exe|pdf|epub|mp3|flac|wav)($|\?)/i.test(url))return'file';
  if(url.startsWith('http'))return'other';
  return'';
}
const TYPE_BADGE_CLASSES={channel:'badge-blue',playlist:'badge-purple',video:'badge-green',
  facebook:'badge-blue',instagram:'badge-purple',tiktok:'badge-blue',
  twitter:'badge-blue',vimeo:'badge-blue',file:'badge-yellow',other:'badge-gray'};
const TYPE_BADGE_LABELS={channel:'📺 Channel',playlist:'📋 Playlist',video:'🎬 Video',
  facebook:'📘 Facebook',instagram:'📷 Instagram',tiktok:'🎵 TikTok',
  twitter:'🐦 Twitter',vimeo:'🎬 Vimeo',file:'📄 File',other:'🌐 Other'};

function onUrlInput(val){
  const t=detectType(val.trim());
  const badge=document.getElementById('type-badge');
  badge.textContent=TYPE_BADGE_LABELS[t]||'paste a URL';
  badge.className='type-badge '+(TYPE_BADGE_CLASSES[t]||'');
  document.getElementById('mode-card').classList.toggle('hidden',t!=='channel');
  document.getElementById('quality-card').classList.toggle('hidden',t==='file');
}

function handleDrop(e){
  e.preventDefault();
  const text=e.dataTransfer.getData('text');
  if(text){const el=document.getElementById('url-input');el.value=(el.value?el.value+'\n':'')+text;onUrlInput(el.value);}
}

function selQ(el){
  document.querySelectorAll('#quality-pills .pill').forEach(p=>p.classList.remove('active'));
  el.classList.add('active');selQuality=el.dataset.q;
}

function selMode(el){
  document.querySelectorAll('#mode-pills .pill').forEach(p=>p.classList.remove('active'));
  el.classList.add('active');selDlMode=el.dataset.m;
  document.getElementById('custom-pl-wrap').classList.toggle('hidden',selDlMode!=='custom_playlist');
  document.getElementById('latest-date-wrap').classList.toggle('hidden',selDlMode!=='latest');
}

function toggleAdv(){
  const b=document.getElementById('adv-body');
  const a=document.getElementById('adv-arrow');
  const open=!b.classList.contains('hidden');
  b.classList.toggle('hidden',open);
  a.textContent=open?'▼ expand':'▲ collapse';
}

function toggleBulk(){
  bulkMode=!bulkMode;
  document.getElementById('add-bulk-btn').classList.toggle('hidden',!bulkMode);
  document.getElementById('bulk-list').classList.toggle('hidden',!bulkMode);
}

function addToBulk(){
  const lines=document.getElementById('url-input').value.split('\n').map(l=>l.trim()).filter(Boolean);
  lines.forEach(u=>{if(!bulkUrls.includes(u)){bulkUrls.push(u);bulkSel.add(bulkUrls.length-1);}});
  document.getElementById('url-input').value='';
  renderBulkList();
}

function renderBulkList(){
  const el=document.getElementById('bulk-list');
  if(!bulkUrls.length){el.innerHTML='';return;}
  const selAll=bulkSel.size===bulkUrls.length;
  el.innerHTML=`
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:.73rem;color:var(--tx3)">
      <span>${bulkSel.size}/${bulkUrls.length} selected</span>
      <button class="btn btn-g btn-xs" onclick="toggleSelAll()">${selAll?'Deselect all':'Select all'}</button>
      <button class="btn btn-d btn-xs" onclick="bulkUrls=[];bulkSel=new Set();renderBulkList()">Clear</button>
    </div>
    ${bulkUrls.map((u,i)=>{
      const t=detectType(u);const bc=TYPE_BADGE_CLASSES[t]||'badge-gray';const bl=TYPE_BADGE_LABELS[t]||'Other';
      return `<div class="bulk-item ${bulkSel.has(i)?'sel':''}">
        <input type="checkbox" ${bulkSel.has(i)?'checked':''} onchange="togBulk(${i})" style="width:auto">
        <span class="badge ${bc}" style="font-size:.58rem">${bl}</span>
        <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.75rem;color:var(--tx2)">${esc(u)}</span>
        <button onclick="bulkUrls.splice(${i},1);bulkSel.delete(${i});renderBulkList()" style="background:none;border:none;color:var(--tx3);cursor:pointer;font-size:.75rem;padding:2px">✕</button>
      </div>`;
    }).join('')}`;
}
function togBulk(i){if(bulkSel.has(i))bulkSel.delete(i);else bulkSel.add(i);renderBulkList();}
function toggleSelAll(){if(bulkSel.size===bulkUrls.length)bulkSel=new Set();else bulkUrls.forEach((_,i)=>bulkSel.add(i));renderBulkList();}

// ═══════════════════════════════════════════════════════════════
// PROBE
// ═══════════════════════════════════════════════════════════════
async function doProbe(){
  const url=document.getElementById('url-input').value.trim();
  if(!url){toast('Enter a URL first','','err');return;}
  const btn=document.getElementById('probe-btn');
  btn.disabled=true;btn.innerHTML='<span class="spin"></span>';
  document.getElementById('probe-result').classList.remove('show');
  try{
    const d=await api('/probe?url='+encodeURIComponent(url),'');
    if(d.ok){
      const res=document.getElementById('probe-result');res.classList.add('show');
      let infoHtml=`<div style="flex:1;min-width:0">`;
      if(d.title) infoHtml+=`<div style="font-weight:700;font-size:.85rem;margin-bottom:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(d.title)}</div>`;
      infoHtml+=`<div style="display:flex;flex-wrap:wrap;gap:8px;font-size:.71rem;color:var(--tx3)">`;
      if(d.uploader)  infoHtml+=`<span>👤 ${esc(d.uploader)}</span>`;
      if(d.duration)  infoHtml+=`<span>⏱ ${esc(d.duration)}</span>`;
      if(d.upload_date)infoHtml+=`<span>📅 ${esc(d.upload_date)}</span>`;
      if(d.view_count)infoHtml+=`<span>👁 ${Number(d.view_count).toLocaleString()}</span>`;
      infoHtml+=`</div></div>`;
      let fullInfo=`<div class="probe-info">`;
      if(d.thumbnail) fullInfo+=`<img class="probe-thumb" src="${esc(d.thumbnail)}" onerror="this.style.display='none'">`;
      fullInfo+=infoHtml+`</div>`;
      document.getElementById('probe-info').outerHTML=fullInfo;

      // Formats
      let fmtHtml='';
      if(d.formats&&d.formats.length){
        fmtHtml=`<div style="margin-top:8px"><div style="font-size:.63rem;font-weight:800;color:var(--tx3);text-transform:uppercase;letter-spacing:.08em;margin-bottom:5px">Available Qualities</div><div style="display:flex;flex-wrap:wrap;gap:5px">`;
        d.formats.forEach(f=>{
          const lbl=f.height?`${f.height}p`:f.id;
          const sel=selQuality===String(f.height)||selQuality===f.id;
          const sz=f.filesize?` (${fmtBytes(f.filesize)})`:'';
          fmtHtml+=`<button onclick="selQualityFromProbe('${f.height||f.id}')" style="padding:4px 10px;border-radius:20px;font-size:.7rem;font-weight:700;cursor:pointer;font-family:var(--sans);background:${sel?'rgba(59,130,246,.2)':'var(--surf3)'};border:1px solid ${sel?'var(--acc)':'var(--b)'};color:${sel?'var(--acc2)':'var(--tx3)'}">${esc(lbl)}<span style="color:var(--tx3);font-size:.65rem">${sz}</span></button>`;
        });
        fmtHtml+=`</div></div>`;
      }
      document.getElementById('probe-formats').innerHTML=fmtHtml;
      toast('Probe complete','','ok');
    }else{
      toast('Probe failed',d.error||'','err');
    }
  }catch(e){toast('Probe error',e.message,'err');}
  btn.disabled=false;btn.innerHTML='🔍 Probe';
}

function selQualityFromProbe(q){
  selQuality=String(q);
  document.querySelectorAll('#quality-pills .pill').forEach(p=>{
    p.classList.toggle('active',p.dataset.q===selQuality);
  });
  doProbe();
}

// ═══════════════════════════════════════════════════════════════
// START DOWNLOAD
// ═══════════════════════════════════════════════════════════════
function collectAdv(){
  const v=id=>document.getElementById(id)?.value?.trim()||'';
  const c=id=>document.getElementById(id)?.checked;
  const o={};
  if(v('ao-rate'))     o.rate_limit=v('ao-rate');
  if(v('ao-frags'))    o.concurrent_frags=v('ao-frags');
  if(v('ao-pls'))      o.playlist_start=v('ao-pls');
  if(v('ao-ple'))      o.playlist_end=v('ao-ple');
  if(v('ao-da'))       o.date_after=v('ao-da');
  if(v('ao-db'))       o.date_before=v('ao-db');
  if(v('ao-ck'))       o.cookies_file=v('ao-ck');
  if(v('ao-px'))       o.proxy=v('ao-px');
  if(v('ao-tmpl'))     o.output_template=v('ao-tmpl');
  if(c('ao-et'))       o.embed_thumbnail='true';
  if(c('ao-sb'))       o.sponsorblock='true';
  if(c('ao-subs'))     o.embed_subs='true';
  if(c('ao-np'))       o.no_playlist='true';
  if(c('ao-geo'))      o.geo_bypass='true';
  if(selDlMode==='latest'){const da=document.getElementById('latest-date-input').value.trim();if(da)o.date_after=da;}
  return o;
}

async function startDL(){
  const btn=document.getElementById('dl-btn');
  btn.disabled=true;btn.innerHTML='<span class="spin"></span> Starting…';
  try{
    if(bulkMode&&bulkUrls.length){
      const urls=bulkUrls.filter((_,i)=>bulkSel.has(i));
      if(!urls.length){toast('No URLs selected','','err');return;}
      const d=await api('/downloads/bulk',{method:'POST',body:JSON.stringify({urls,quality:selQuality,dl_mode:selDlMode,options:collectAdv()})});
      toast(`${d.count} jobs queued`,'','ok');
      bulkUrls=[];bulkSel=new Set();renderBulkList();
    }else{
      const url=document.getElementById('url-input').value.trim();
      if(!url){toast('Enter a URL','','err');return;}
      const d=await api('/downloads/start',{method:'POST',body:JSON.stringify({
        url,quality:selQuality,dl_mode:selDlMode,
        custom_pl_url:document.getElementById('custom-pl-input').value.trim(),
        options:collectAdv()
      })});
      toast('Download started!','','ok');
      document.getElementById('url-input').value='';
      document.getElementById('probe-result').classList.remove('show');
      document.getElementById('type-badge').textContent='paste a URL';
      document.getElementById('type-badge').className='type-badge';
    }
    showPage('jobs');
  }catch(e){toast('Error',e.message,'err');}
  btn.disabled=false;btn.innerHTML='⬇ Start Download';
}

// ═══════════════════════════════════════════════════════════════
// JOBS
// ═══════════════════════════════════════════════════════════════
function updateJobsBadge(){
  const active=Object.values(jobs).filter(j=>j.status==='running'||j.status==='queued').length;
  const badge=document.getElementById('jobs-badge');
  badge.classList.toggle('hidden',active===0);
  badge.textContent=active;
}

function fmtT(s){if(!s)return'—';const e=Math.round(s);if(e<60)return e+'s';return Math.floor(e/60)+'m '+(e%60)+'s';}
function esc(s){return String(s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function fmtBytes(b){b=parseInt(b||0);const u=['B','KB','MB','GB'];let i=0;while(b>=1024&&i<3){b/=1024;i++;}return b.toFixed(1)+' '+u[i];}

async function toggleLog(id){
  const box=document.getElementById('lb-'+id);if(!box)return;
  logOpen[id]=!logOpen[id];
  box.classList.toggle('open',logOpen[id]);
  const btn=document.getElementById('lbtn-'+id);if(btn)btn.textContent=logOpen[id]?'▲ Log':'▼ Log';
  if(logOpen[id])await refreshLog(id);
}
async function refreshLog(id){
  if(!logOpen[id])return;
  try{
    const d=await api('/jobs/'+id+'/log');
    const box=document.getElementById('lb-'+id);if(!box)return;
    box.innerHTML=d.log.map(l=>{
      const c=/^ERROR/i.test(l)?'le':/100%|Done|complete/i.test(l)?'lk':/^\[download\]/.test(l)?'li':'';
      return`<span class="${c}">${esc(l)}\n</span>`;
    }).join('')||'<span style="opacity:.4">(no output yet)</span>';
    box.scrollTop=box.scrollHeight;
  }catch(e){}
}

function renderJobs(){
  const list=Object.values(jobs).filter(j=>!dismissed.has(j.id));
  const el=document.getElementById('jobs-list');
  // Stats
  const all=Object.values(jobs);
  document.getElementById('job-stats-row').innerHTML=
    [{l:'Active',v:all.filter(j=>j.status==='running'||j.status==='queued').length,c:'var(--acc2)'},
     {l:'Done',  v:all.filter(j=>j.status==='done').length,  c:'var(--gr2)'},
     {l:'Errors',v:all.filter(j=>j.status==='error').length, c:'var(--re2)'},
     {l:'Total', v:all.length,                               c:'var(--tx2)'},
    ].map(s=>`<div class="stat-tile"><div class="stat-val" style="color:${s.c}">${s.v}</div><div class="stat-lbl">${s.l}</div></div>`).join('');

  if(!list.length){
    el.innerHTML='<div class="empty"><div class="empty-icon">🌀</div><div class="empty-text">No downloads yet</div></div>';
    return;
  }
  const order={running:0,queued:1,error:2,done:3,cancelled:4};
  list.sort((a,b)=>(order[a.status]||9)-(order[b.status]||9));
  el.innerHTML=list.map(j=>{
    const pct=Math.min(100,Math.round(j.progress||0));
    const active=j.status==='running'||j.status==='queued';
    const spCls={'running':'sp-running','queued':'sp-queued','done':'sp-done','error':'sp-error','cancelled':'sp-cancelled'}[j.status]||'sp-queued';
    const pfCls=j.status==='done'?'done':j.status==='error'?'error':'';
    return`<div class="job" id="job-${j.id}">
      <div class="job-top">
        <div style="flex:1;min-width:0">
          <div class="job-name">${esc(j.current_file||j.url_type+' download')}</div>
          <div class="job-url">${esc(j.url)}</div>
        </div>
        <span class="status-pill ${spCls}">${j.status}</span>
      </div>
      <div class="prog-track"><div class="prog-fill ${pfCls}" style="width:${pct}%"></div></div>
      <div class="job-stats">
        <span><b>${pct}%</b></span>
        <span>↓ <b>${j.downloaded||0}</b></span>
        <span>↷ <b>${j.skipped||0}</b></span>
        ${j.errors?`<span style="color:var(--re2)">✘ <b>${j.errors}</b></span>`:''}
        ${j.speed&&j.speed!=='--'?`<span>⚡ <b>${esc(j.speed)}</b></span>`:''}
        ${j.eta&&j.eta!=='--'?`<span>ETA <b>${esc(j.eta)}</b></span>`:''}
        <span>⏱ <b>${fmtT(j.elapsed)}</b></span>
        <span>Q: <b>${esc(j.quality||'—')}</b></span>
      </div>
      ${j.current_file?`<div style="font-size:.7rem;color:var(--tx3);font-family:var(--mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:4px 7px;background:var(--surf3);border-radius:4px;margin-bottom:7px">📄 ${esc(j.current_file)}</div>`:''}
      <div class="job-act">
        ${active?`<button class="btn btn-d btn-xs" onclick="cancelJob('${j.id}')">✕ Cancel</button>`:''}
        <button class="btn btn-g btn-xs" id="lbtn-${j.id}" onclick="toggleLog('${j.id}')">${logOpen[j.id]?'▲ Log':'▼ Log'}</button>
        ${!active?`<button class="btn btn-g btn-xs" onclick="dismissed.add('${j.id}');renderJobs()">✕</button>`:''}
        ${j.out_dir?`<span style="margin-left:auto;font-size:.65rem;color:var(--tx3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">📁 ${esc(j.out_dir.split('/').slice(-2).join('/'))}</span>`:''}
      </div>
      <div class="logbox ${logOpen[j.id]?'open':''}" id="lb-${j.id}"></div>
    </div>`;
  }).join('');
  list.forEach(j=>{if(logOpen[j.id])refreshLog(j.id);});
}

async function cancelJob(id){
  try{await api('/jobs/'+id+'/cancel',{method:'POST'});toast('Cancelled','','info');}
  catch(e){toast('Cancel failed',e.message,'err');}
}
function clearDone(){
  Object.values(jobs).filter(j=>j.status!=='running'&&j.status!=='queued').forEach(j=>dismissed.add(j.id));
  renderJobs();toast('Cleared','','info');
}

// ═══════════════════════════════════════════════════════════════
// LIBRARY
// ═══════════════════════════════════════════════════════════════
async function loadLibrary(){
  document.getElementById('lib-list').innerHTML='<div class="empty"><div class="spin"></div></div>';
  try{library=await api('/library');}catch(e){toast('Library error',e.message,'err');return;}
  renderLibrary(library);
  // Stats
  const totalFiles=library.reduce((s,f)=>s+(f.file_count||0),0);
  document.getElementById('lib-stats-row').innerHTML=
    [{l:'Folders',v:library.length,c:'var(--acc2)'},{l:'Files',v:totalFiles,c:'var(--gr2)'}]
    .map(s=>`<div class="stat-tile"><div class="stat-val" style="color:${s.c}">${s.v}</div><div class="stat-lbl">${s.l}</div></div>`).join('');
}

function filterLibrary(q){
  renderLibrary(q?library.filter(f=>f.name.toLowerCase().includes(q.toLowerCase())):library);
}

const expandedFolders=new Set();
function renderLibrary(items){
  const el=document.getElementById('lib-list');
  if(!items.length){el.innerHTML='<div class="empty"><div class="empty-icon">📭</div><div class="empty-text">No downloads yet</div></div>';return;}
  el.innerHTML=items.map(f=>renderFolder(f)).join('');
}

function renderFolder(f,indent=0){
  const open=expandedFolders.has(f.path);
  const files=(f.files||[]).map(fi=>{
    const ec=`fext-${fi.type||'other'}`;const canPlay=fi.type==='video'||fi.type==='audio'||fi.type==='image';
    return`<div class="frow-file" ${canPlay?`onclick="playFile('${esc(fi.path)}','${esc(fi.name)}','${esc(fi.type)}','${esc(fi.size_h)}')"`:''}>
      <div class="fext ${ec}">${esc((fi.ext||'?').toUpperCase())}</div>
      <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(fi.name)}</span>
      <span style="color:var(--tx3);font-size:.65rem">${esc(fi.size_h)}</span>
      ${canPlay?'<span style="color:var(--acc);font-size:.72rem">▶</span>':''}
    </div>`;
  }).join('');
  const children=(f.children||[]).map(c=>renderFolder(c,indent+1)).join('');
  const padLeft=indent*12;
  return`<div class="folder ${open?'open':''}" id="fldr-${esc(f.path||f.name)}" style="margin-left:${padLeft}px;margin-right:0">
    <div class="folder-hd" onclick="togFolder('${esc(f.path||f.name)}')">
      <span class="folder-arrow">▶</span>
      <span class="folder-name">📁 ${esc(f.name)}</span>
      <span class="folder-meta">${f.file_count||0} files · ${f.total_size_h||'0 B'}</span>
      <button class="btn btn-d btn-xs" style="margin-left:8px" onclick="event.stopPropagation();delFolder('${esc(f.name)}')">🗑</button>
    </div>
    <div class="folder-files">${children}${files||'<div style="padding:11px 13px;font-size:.73rem;color:var(--tx3)">Empty</div>'}</div>
  </div>`;
}

function togFolder(path){
  if(expandedFolders.has(path))expandedFolders.delete(path);else expandedFolders.add(path);
  const el=document.getElementById('fldr-'+path);if(el)el.classList.toggle('open',expandedFolders.has(path));
}
async function delFolder(name){
  if(!confirm(`Delete "${name}" and all its files?`))return;
  try{await api('/library/folder/'+encodeURIComponent(name),{method:'DELETE'});toast('Deleted','','ok');loadLibrary();}
  catch(e){toast('Delete failed',e.message,'err');}
}

// ═══════════════════════════════════════════════════════════════
// MEDIA PLAYER
// ═══════════════════════════════════════════════════════════════
function playFile(path,name,type,size){
  const url='/api/library/stream/'+path.split('/').map(encodeURIComponent).join('/');
  document.getElementById('player-title').textContent=name;
  document.getElementById('player-size').textContent=size;
  let html='';
  if(type==='video') html=`<video controls autoplay style="max-height:70vh"><source src="${esc(url)}"></video>`;
  else if(type==='audio') html=`<div style="padding:32px;text-align:center;background:var(--surf);border-radius:var(--r)"><div style="font-size:3rem;margin-bottom:12px">🎵</div><audio controls autoplay style="width:100%"><source src="${esc(url)}"></audio></div>`;
  else if(type==='image') html=`<img src="${esc(url)}" style="max-width:100%;max-height:80vh;border-radius:var(--r);display:block;margin:0 auto">`;
  document.getElementById('player-content').innerHTML=html;
  document.getElementById('player-overlay').classList.add('show');
}
function closePlayer(){
  document.getElementById('player-overlay').classList.remove('show');
  document.getElementById('player-content').innerHTML='';
}

// ═══════════════════════════════════════════════════════════════
// SETTINGS
// ═══════════════════════════════════════════════════════════════
async function loadSettingsForm(){
  try{settings=await api('/settings');}catch(e){return;}
  const s=settings;
  const set=(id,v)=>{const el=document.getElementById(id);if(el&&v!==undefined)el.value=v||'';};
  const chk=(id,v)=>{const el=document.getElementById(id);if(el)el.checked=!!v;};
  set('s-root',s.download_root);set('s-port',s.web_port);set('s-tmpl',s.output_template);
  set('s-frags',s.concurrent_frags);set('s-ret',s.retries);set('s-fret',s.fragment_retries);
  set('s-rsleep',s.retry_sleep);set('s-sleep',s.sleep_interval);set('s-msleep',s.max_sleep_interval);
  set('s-rate',s.rate_limit);set('s-merge',s.merge_format);
  set('s-maxjobs',s.max_concurrent_jobs);
  set('s-proxy',s.proxy);set('s-ck',s.cookies_file);set('s-ckb',s.cookies_browser);
  set('s-slangs',s.sub_langs);set('s-da',s.date_after);set('s-db',s.date_before);
  set('s-pls',s.playlist_start);set('s-ple',s.playlist_end);
  chk('s-autostart',s.web_autostart);chk('s-emeta',s.embed_metadata);chk('s-ethumb',s.embed_thumbnail);
  chk('s-wthumb',s.write_thumbnail);chk('s-subs',s.embed_subs);chk('s-wdesc',s.write_description);
  chk('s-sb',s.sponsorblock);chk('s-geo',s.geo_bypass);chk('s-pff',s.prefer_free_fmts);
  chk('s-kv',s.keep_video);chk('s-cj',s.clean_junk);chk('s-notif',s.notifications);
  settingsDirty=false;
  loadArchiveCount();
}

function settingChanged(){settingsDirty=true;}

async function saveSettings(){
  const v=id=>document.getElementById(id)?.value?.trim()||'';
  const cb=id=>document.getElementById(id)?.checked||false;
  const payload={
    download_root:v('s-root'),web_port:parseInt(v('s-port'))||8765,output_template:v('s-tmpl'),
    web_autostart:cb('s-autostart'),concurrent_frags:parseInt(v('s-frags'))||4,
    retries:parseInt(v('s-ret'))||10,fragment_retries:parseInt(v('s-fret'))||20,
    retry_sleep:parseInt(v('s-rsleep'))||5,sleep_interval:v('s-sleep'),
    max_sleep_interval:v('s-msleep'),rate_limit:v('s-rate'),merge_format:v('s-merge'),
    max_concurrent_jobs:parseInt(v('s-maxjobs'))||3,
    proxy:v('s-proxy'),cookies_file:v('s-ck'),cookies_browser:v('s-ckb'),
    sub_langs:v('s-slangs'),date_after:v('s-da'),date_before:v('s-db'),
    playlist_start:v('s-pls'),playlist_end:v('s-ple'),
    embed_metadata:cb('s-emeta'),embed_thumbnail:cb('s-ethumb'),write_thumbnail:cb('s-wthumb'),
    embed_subs:cb('s-subs'),write_description:cb('s-wdesc'),sponsorblock:cb('s-sb'),
    geo_bypass:cb('s-geo'),prefer_free_fmts:cb('s-pff'),keep_video:cb('s-kv'),
    clean_junk:cb('s-cj'),notifications:cb('s-notif'),
  };
  const btn=document.getElementById('save-btn');
  btn.disabled=true;btn.innerHTML='<span class="spin"></span> Saving…';
  try{
    await api('/settings',{method:'POST',body:JSON.stringify(payload)});
    toast('Settings saved','','ok');settingsDirty=false;
  }catch(e){toast('Save failed',e.message,'err');}
  btn.disabled=false;btn.innerHTML='💾 Save Settings';
}

async function resetSettings(){
  if(!confirm('Reset all settings to defaults?'))return;
  try{await api('/settings/reset',{method:'POST'});toast('Settings reset','','info');loadSettingsForm();}
  catch(e){toast('Reset failed',e.message,'err');}
}

async function clearArchive(){
  if(!confirm('Clear master archive? All videos can be re-downloaded.'))return;
  try{await api('/archive/clear',{method:'POST'});toast('Archive cleared','','ok');loadArchiveCount();}
  catch(e){toast('Failed',e.message,'err');}
}
async function loadArchiveCount(){
  try{const d=await api('/archive/count');document.getElementById('arc-count').textContent=d.count.toLocaleString();document.getElementById('sb-arch').textContent='🗃 '+d.count.toLocaleString()+' archived';}catch(e){}
}

// ═══════════════════════════════════════════════════════════════
// TERMUX
// ═══════════════════════════════════════════════════════════════
const TERMUX_TABS=['tools','packages','storage','environment','scripts'];

function selTermuxTab(tab){
  TERMUX_TABS.forEach(t=>{
    document.getElementById('termux-'+t+'-tab').classList.toggle('hidden',t!==tab);
  });
  document.querySelectorAll('#termux-tabs .tab').forEach(b=>{
    b.classList.toggle('active',b.textContent.toLowerCase().trim()===tab);
  });
  if(tab==='packages')loadPkgs();
  if(tab==='environment')loadEnv();
  if(tab==='storage')loadStorage();
}

const TOOLS_INFO=[
  {id:'yt-dlp',    label:'yt-dlp',       icon:'📥',desc:'Download engine (1000+ sites)'},
  {id:'ffmpeg',    label:'FFmpeg',        icon:'🎬',desc:'Video/audio merge & convert'},
  {id:'megatools', label:'megatools',     icon:'☁', desc:'Mega.nz downloads'},
  {id:'aria2c',    label:'aria2c',        icon:'⚡',desc:'Fast parallel downloader'},
  {id:'rclone',    label:'rclone',        icon:'🔄',desc:'Cloud storage sync'},
  {id:'termux-api',label:'termux-api',    icon:'📱',desc:'Notifications & device access'},
  {id:'curl',      label:'curl',          icon:'🌐',desc:'HTTP transfers'},
  {id:'wget',      label:'wget',          icon:'🌐',desc:'File downloader'},
  {id:'git',       label:'git',           icon:'📋',desc:'Version control'},
];

async function loadTools(){
  const el=document.getElementById('tools-list');
  el.innerHTML='<div class="spin"></div>';
  try{
    const d=await api('/termux/tools');
    el.innerHTML=TOOLS_INFO.map(t=>{
      const info=d.tools?.[t.id]||{};
      const ok=info.installed;
      return`<div style="display:flex;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid var(--b)">
        <span style="font-size:1.1rem;width:26px;text-align:center">${t.icon}</span>
        <div style="flex:1">
          <div style="font-weight:700;font-size:.83rem">${esc(t.label)}</div>
          <div style="font-size:.7rem;color:var(--tx3)">${esc(t.desc)}</div>
          ${ok&&info.path?`<div style="font-size:.62rem;color:var(--tx3);font-family:var(--mono)">${esc(info.path)}</div>`:''}
        </div>
        <span class="badge ${ok?'badge-green':'badge-red'}">${ok?'✓ OK':'✗ Missing'}</span>
        ${!ok?`<button class="btn btn-p btn-xs" onclick="installTool('${t.id}')">Install</button>`:''}
      </div>`;
    }).join('');
  }catch(e){el.innerHTML=`<span style="color:var(--re2)">${esc(e.message)}</span>`;}
}

async function installTool(tool){
  toast(`Installing ${tool}…`,'','info',2000);
  try{
    const d=await api('/termux/tools/install',{method:'POST',body:JSON.stringify({tool})});
    toast(d.ok?`${tool} installed`:`${tool} failed`,d.stdout?.slice(0,60)||d.error||'',d.ok?'ok':'err');
    loadTools();
  }catch(e){toast('Install failed',e.message,'err');}
}

async function runPkgCmd(cmd){
  toast(`Running pkg ${cmd}…`,'','info',2000);
  try{
    const d=await api('/termux/packages/'+cmd,{method:'POST'});
    toast(d.ok?'Done':cmd+' failed',d.stdout?.slice(0,60)||d.error||'',d.ok?'ok':'err');
  }catch(e){toast('Failed',e.message,'err');}
}

let allPkgsList=[];
async function loadPkgs(){
  const el=document.getElementById('pkg-list');el.innerHTML='<div class="spin"></div>';
  try{const d=await api('/termux/packages');allPkgsList=d.packages||[];renderPkgs(allPkgsList);}
  catch(e){el.innerHTML=`<span style="color:var(--re2)">${esc(e.message)}</span>`;}
}
function filterPkgs(q){renderPkgs(q?allPkgsList.filter(p=>p.name.includes(q)):allPkgsList);}
function renderPkgs(list){
  document.getElementById('pkg-list').innerHTML=list.map(p=>
    `<div style="display:flex;justify-content:space-between;padding:5px 6px;border-bottom:1px solid rgba(30,45,69,.4)">
      <span style="color:var(--acc2)">${esc(p.name)}</span>
      <span style="color:var(--tx3)">${esc(p.version)}</span>
    </div>`).join('')||'<span style="color:var(--tx3)">No packages found</span>';
}
async function installPkg(){
  const pkg=document.getElementById('pkg-install-input').value.trim();
  if(!pkg)return;
  toast(`Installing ${pkg}…`,'','info',2000);
  try{
    const d=await api('/termux/packages/install',{method:'POST',body:JSON.stringify({package:pkg})});
    toast(d.ok?`${pkg} installed`:`Failed`,d.stdout?.slice(0,60)||d.error||'',d.ok?'ok':'err');
    loadPkgs();
  }catch(e){toast('Failed',e.message,'err');}
}

async function loadStorage(){
  const el=document.getElementById('storage-list');if(!el)return;
  try{
    const d=await api('/termux/storage');
    el.innerHTML=d.mounts.map(m=>`
      <div style="display:flex;align-items:center;gap:12px;padding:9px 0;border-bottom:1px solid var(--b)">
        <span class="dot" style="background:${m.accessible?'var(--gr)':'var(--re)'};box-shadow:${m.accessible?'0 0 6px var(--gr)':'none'};flex-shrink:0"></span>
        <span style="font-family:var(--mono);font-size:.78rem;flex:1">${esc(m.path)}</span>
        <span style="font-size:.72rem;color:${m.accessible?'var(--gr2)':'var(--re2)'}">${m.accessible?'✓ Accessible':'✗ No access'}</span>
      </div>`).join('');
  }catch(e){}
}
async function setupStorage(){
  toast('Setting up storage…','Grant permission in dialog','info',3000);
  try{await api('/termux/storage/setup',{method:'POST'});}catch(e){}
}

async function loadEnv(){
  const el=document.getElementById('env-list');if(!el)return;
  try{
    const d=await api('/termux/env');
    el.innerHTML=Object.entries(d).map(([k,v])=>`
      <div style="display:flex;gap:12px;padding:5px 0;border-bottom:1px solid rgba(30,45,69,.4)">
        <span style="color:var(--pur2);min-width:150px;flex-shrink:0">${esc(k)}</span>
        <span style="color:var(--tx2);word-break:break-all">${esc(v)||'—'}</span>
      </div>`).join('');
  }catch(e){}
}
async function addEnv(){
  const key=document.getElementById('env-key').value.trim();
  const value=document.getElementById('env-val').value.trim();
  if(!key)return;
  try{
    await api('/termux/env',{method:'POST',body:JSON.stringify({key,value})});
    toast(`Added: ${key}`,'','ok');
    document.getElementById('env-key').value='';document.getElementById('env-val').value='';
    loadEnv();
  }catch(e){toast('Failed',e.message,'err');}
}

async function runScript(){
  const script=document.getElementById('script-input').value.trim();
  if(!script)return;
  const btn=document.getElementById('run-script-btn');
  btn.disabled=true;btn.innerHTML='<span class="spin"></span> Running…';
  try{
    const d=await api('/termux/run-script',{method:'POST',body:JSON.stringify({script})});
    const out=document.getElementById('script-output');
    out.classList.remove('hidden');
    out.style.color=d.ok?'var(--gr2)':'var(--re2)';
    out.textContent=(d.stdout||d.stderr||d.error||'(no output)');
  }catch(e){toast('Script failed',e.message,'err');}
  btn.disabled=false;btn.innerHTML='▶ Run Script';
}

// ═══════════════════════════════════════════════════════════════
// SYSTEM
// ═══════════════════════════════════════════════════════════════
async function loadSystem(){
  try{
    const d=await api('/system');
    // web url banner
    document.getElementById('sys-weburl').textContent=d.web_url||'—';
    // info grid
    document.getElementById('sysinfo-grid').innerHTML=[
      {k:'yt-dlp',  v:d.ytdlp,  ok:d.ytdlp!=='not found'},
      {k:'ffmpeg',  v:d.ffmpeg?.split('\n')[0]?.split(' ').slice(0,3).join(' '), ok:d.ffmpeg!=='not found'},
      {k:'python',  v:d.python, ok:d.python!=='not found'},
      {k:'local IP',v:d.ip,     ok:true,c:'var(--cy2)'},
      {k:'web port',v:d.settings?.web_port||8765, ok:true,c:'var(--acc2)'},
      {k:'disk used',v:d.disk_used, ok:false,c:'var(--ye2)'},
      {k:'active jobs',v:d.active_jobs,ok:false,c:'var(--acc2)'},
      {k:'ws clients',v:d.ws_clients,ok:false,c:'var(--tx2)'},
    ].map(i=>`<div class="info-tile"><div class="info-k">${esc(i.k)}</div><div class="info-v ${i.c?'':''}${i.ok?'ok':''}" style="${i.c?'color:'+i.c:''}">${esc(i.v||'—')}</div></div>`).join('')
    +`<div class="info-tile" style="grid-column:1/-1"><div class="info-k">download root</div><div class="info-v" style="color:var(--tx2)">${esc(d.download_root)}</div></div>`;
    // sidebar
    document.getElementById('sb-ip').textContent=d.ip+':'+(d.settings?.web_port||8765);
    document.getElementById('sb-disk').textContent='💾 '+d.disk_used;
    document.getElementById('h-ytdlp').textContent=d.ytdlp!=='not found'?'yt-dlp '+d.ytdlp:'yt-dlp missing';
  }catch(e){}
}

function copyWebUrl(){
  const url=document.getElementById('sys-weburl').textContent;
  navigator.clipboard?.writeText(url).then(()=>toast('Copied!','','ok')).catch(()=>toast('Copy failed','','err'));
}

async function runClassifier(apply){
  document.getElementById('classifier-status').classList.remove('hidden');
  try{
    await api('/classifier/scan',{method:'POST',body:JSON.stringify({apply})});
    toast('Classifier started','Scanning files in background…','info',3000);
  }catch(e){
    document.getElementById('classifier-status').classList.add('hidden');
    toast('Failed',e.message,'err');
  }
}

// ═══════════════════════════════════════════════════════════════
// ANIMATED BACKGROUND
// ═══════════════════════════════════════════════════════════════
(function(){
  const stellarC=document.getElementById('bg-stellar');
  const quantumC=document.getElementById('bg-quantum');
  const mouse={x:innerWidth/2,y:innerHeight/2};
  window.addEventListener('mousemove',e=>{mouse.x=e.clientX;mouse.y=e.clientY;});

  // Stellar Wind
  function initStellar(){
    const ctx=stellarC.getContext('2d');
    let W,H;
    function resize(){W=stellarC.width=innerWidth;H=stellarC.height=innerHeight;}
    resize();window.addEventListener('resize',resize);
    const COLS=['#93c5fd','#c4b5fd','#ffffff','#67e8f9','#a5f3fc'];
    const stars=Array.from({length:220},()=>mkStar());
    function mkStar(){
      const a=Math.random()*Math.PI*2,d=Math.random()*Math.min(W,H)*.06;
      return{x:W/2+Math.cos(a)*d,y:H/2+Math.sin(a)*d,a,spd:.3+Math.random()*1.2,
             sz:.5+Math.random()*1.5,alpha:0,life:0,maxLife:80+Math.random()*120,
             col:COLS[Math.floor(Math.random()*COLS.length)],trail:[]};
    }
    function draw(){
      ctx.fillStyle='rgba(4,5,10,0.18)';ctx.fillRect(0,0,W,H);
      const dx=mouse.x-W/2,dy=mouse.y-H/2;
      const sm=1+(Math.sqrt(dx*dx+dy*dy)/(Math.max(W,H)/2))*1.8;
      for(const s of stars){
        s.life++;
        s.alpha=s.life<10?s.life/10:s.life>s.maxLife-20?(s.maxLife-s.life)/20:1;
        s.trail.push({x:s.x,y:s.y});if(s.trail.length>14)s.trail.shift();
        s.x+=Math.cos(s.a)*s.spd*sm;s.y+=Math.sin(s.a)*s.spd*sm;
        if(s.trail.length>1){
          ctx.beginPath();ctx.moveTo(s.trail[0].x,s.trail[0].y);
          for(let i=1;i<s.trail.length;i++)ctx.lineTo(s.trail[i].x,s.trail[i].y);
          ctx.strokeStyle=s.col;ctx.globalAlpha=s.alpha*.5;ctx.lineWidth=s.sz*.6;ctx.stroke();
        }
        ctx.beginPath();ctx.arc(s.x,s.y,s.sz,0,Math.PI*2);
        ctx.fillStyle=s.col;ctx.globalAlpha=s.alpha;ctx.fill();ctx.globalAlpha=1;
        if(s.life>=s.maxLife||s.x<0||s.x>W||s.y<0||s.y>H)Object.assign(s,mkStar());
      }
      requestAnimationFrame(draw);
    }
    draw();
  }

  // Quantum Particles
  function initQuantum(){
    const ctx=quantumC.getContext('2d');
    let W,H;
    function resize(){W=quantumC.width=innerWidth;H=quantumC.height=innerHeight;}
    resize();window.addEventListener('resize',resize);
    const NEON=['#3b82f6','#8b5cf6','#06b6d4','#ec4899','#10b981','#f59e0b'];
    const pts=Array.from({length:65},()=>({
      x:Math.random()*W,y:Math.random()*H,
      vx:(Math.random()-.5)*.6,vy:(Math.random()-.5)*.6,
      r:1+Math.random()*2.2,col:NEON[Math.floor(Math.random()*NEON.length)]
    }));
    const D=130;
    function draw(){
      ctx.clearRect(0,0,W,H);
      for(const p of pts){
        p.x+=p.vx;p.y+=p.vy;
        if(p.x<0||p.x>W)p.vx*=-1;if(p.y<0||p.y>H)p.vy*=-1;
        const dx=p.x-mouse.x,dy=p.y-mouse.y,dm=Math.sqrt(dx*dx+dy*dy);
        if(dm<80){p.vx+=(dx/dm)*.04;p.vy+=(dy/dm)*.04;}
        p.vx*=.999;p.vy*=.999;
      }
      for(let i=0;i<pts.length;i++)for(let j=i+1;j<pts.length;j++){
        const a=pts[i],b=pts[j],dx=a.x-b.x,dy=a.y-b.y,d=Math.sqrt(dx*dx+dy*dy);
        if(d<D){
          const g=ctx.createLinearGradient(a.x,a.y,b.x,b.y);
          g.addColorStop(0,a.col);g.addColorStop(1,b.col);
          ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);
          ctx.strokeStyle=g;ctx.globalAlpha=(1-d/D)*.5;ctx.lineWidth=.8;ctx.stroke();ctx.globalAlpha=1;
        }
      }
      for(const p of pts){
        ctx.beginPath();ctx.arc(p.x,p.y,p.r,0,Math.PI*2);
        ctx.fillStyle=p.col;ctx.shadowBlur=8;ctx.shadowColor=p.col;ctx.fill();ctx.shadowBlur=0;
      }
      requestAnimationFrame(draw);
    }
    draw();
  }

  initStellar();initQuantum();
})();

// ═══════════════════════════════════════════════════════════════
// POLLING & INIT
// ═══════════════════════════════════════════════════════════════
async function pollJobs(){
  try{
    const list=await api('/jobs');
    list.forEach(j=>{jobs[j.id]=j;});
    if(curPage==='jobs')renderJobs();
    updateJobsBadge();
  }catch(e){}
}

// Init
initWS();
loadSystem();
loadSettingsForm();
pollJobs();
loadArchiveCount();
setInterval(pollJobs,2500);
setInterval(loadSystem,15000);
setInterval(loadArchiveCount,20000);
</script>
</body>
</html>
"""

# ═══════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════
def main():
    global CFG
    import argparse
    parser = argparse.ArgumentParser(description="AW Downloader Pro v5.0")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--root", type=str, default=None)
    args = parser.parse_args()

    if args.port: CFG["web_port"] = args.port
    if args.root: CFG["download_root"] = args.root; Path(args.root).mkdir(parents=True, exist_ok=True)

    QUEUE.start()
    port = CFG["web_port"]
    ip   = get_local_ip()

    print(f"\n  ╔══════════════════════════════════════════════════╗")
    print(f"  ║   ⬇  AW Downloader Pro  v5.0                    ║")
    print(f"  ╠══════════════════════════════════════════════════╣")
    print(f"  ║                                                  ║")
    print(f"  ║   ◉ Web UI:  http://{ip}:{port:<27}║")
    print(f"  ║   ◉ Local:   http://localhost:{port:<22}║")
    print(f"  ║                                                  ║")
    print(f"  ║   Downloads: {CFG['download_root'][:38]:<38}║")
    print(f"  ║                                                  ║")
    print(f"  ║   Press Ctrl+C to stop                          ║")
    print(f"  ╚══════════════════════════════════════════════════╝\n")

    try:
        server = HTTPServer(("0.0.0.0", port), Handler)
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  ✔ Server stopped.")
    finally:
        QUEUE.stop()

if __name__ == "__main__":
    main()
