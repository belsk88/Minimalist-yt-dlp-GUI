"""
Minimalist yt-dlp GUI - interface minimalista com orbe animado para o yt-dlp (pywebview).

Requisitos: Python 3.8+, pywebview (>= 5), yt-dlp e ffmpeg (no PATH).
    pip install pywebview

No Windows 10/11 a janela usa o WebView2 (já vem instalado no Windows 11).

Para gerar o .exe (com o icon.ico na mesma pasta do script):
    pip install pyinstaller
    pyinstaller --onefile --noconsole --clean --collect-all webview --icon icon.ico --add-data "icon.ico;." --name "Minimalist yt-dlp GUI" minimalist_ytdlp_gui.py
(o --collect-all webview inclui os arquivos de suporte do pywebview; sem ele o .exe pode falhar ao abrir)
"""
import base64
import hashlib
import importlib.util
import json
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

try:
    import webview
except ImportError:
    try:
        import tkinter as _tk
        from tkinter import messagebox as _mb
        _r = _tk.Tk()
        _r.withdraw()
        _mb.showerror("Minimalist yt-dlp GUI", "Falta instalar o pywebview.\n\nRode no terminal:\n    pip install pywebview")
    except Exception:
        print("Falta instalar o pywebview:  pip install pywebview")
    sys.exit(1)

APP_TITLE = "Minimalist yt-dlp GUI"
FRAMELESS = True  # False = usa a barra de título normal do Windows
BG = "#0b0c10"
CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".minimalist_ytdlp_gui.json")
LEGACY_CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".baixador_ytdlp.json")
IS_WIN = os.name == "nt"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WIN else 0

QUALITIES = {"Melhor": None, "1080p": 1080, "720p": 720, "480p": 480, "360p": 360}

RE_PERCENT = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
RE_SPEED = re.compile(r"\bat\s+(\S+/s)")
RE_ETA = re.compile(r"\bETA\s+(\S+)")
RE_ITEM = re.compile(r"\[download\] Downloading (?:item|video) (\d+) of (\d+)")
RE_FMT = re.compile(r"Downloading \d+ format\(s\):\s*(\S+)")
RE_POST = re.compile(r"^\[(Merger|VideoConvertor|ExtractAudio|VideoRemuxer|Fixup\w*)\]")

WINDOW = None
RUN = {"proc": None, "cancelled": False, "running": False}

# Pasta do usuário onde as ferramentas são guardadas (não precisa de admin)
if IS_WIN:
    TOOLS_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                             "Minimalist yt-dlp GUI", "tools")
    LEGACY_TOOLS_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                    "Baixador", "tools")
else:
    TOOLS_DIR = os.path.join(os.path.expanduser("~"), ".local", "share", "minimalist-ytdlp-gui", "tools")
    LEGACY_TOOLS_DIR = os.path.join(os.path.expanduser("~"), ".local", "share", "baixador", "tools")
CAN_DOWNLOAD = IS_WIN  # os links abaixo são builds para Windows

YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
YTDLP_SUMS_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
FFMPEG_ZIPS = [  # tenta na ordem; os dois trazem ffmpeg.exe e ffprobe.exe em .../bin/
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/latest/download/ffmpeg-master-latest-win64-gpl.zip",
]


# ====================================================================
#  Utilidades
# ====================================================================
def load_config():
    for path in (CONFIG_FILE, LEGACY_CONFIG_FILE):  # o antigo só se o novo não existir
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            continue
    return {}


def save_config(data):
    try:
        cfg = load_config()
        cfg.update(data)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
    except Exception:
        pass


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_path(name):
    """Arquivo que acompanha o programa (ex.: icon.ico), no .py ou embutido no .exe."""
    for base in (getattr(sys, "_MEIPASS", None), app_dir()):
        if base and os.path.isfile(os.path.join(base, name)):
            return os.path.join(base, name)
    return None


def find_tool(name):
    """Procura um programa (yt-dlp, ffmpeg...) na ordem:
    1) pasta do programa, 2) subpastas tools/ e bin/, 3) embutido no .exe, 4) PATH.
    Assim o usuário não precisa instalar nada se as ferramentas vierem junto."""
    exe = name + (".exe" if IS_WIN else "")
    base = app_dir()
    dirs = [base, os.path.join(base, "tools"), os.path.join(base, "bin"), TOOLS_DIR, LEGACY_TOOLS_DIR]
    if getattr(sys, "_MEIPASS", None):
        dirs.append(sys._MEIPASS)
    for d in dirs:
        p = os.path.join(d, exe)
        if os.path.isfile(p):
            return p
    return shutil.which(name)


def find_ytdlp():
    exe = find_tool("yt-dlp")
    if exe:
        return [exe]
    if not getattr(sys, "frozen", False) and importlib.util.find_spec("yt_dlp"):
        return [sys.executable, "-m", "yt_dlp"]
    return None


def build_format(height):
    """Prefere H.264/AAC já prontos (sem reconverter), com fallbacks."""
    h = f"[height<={height}]" if height else ""
    return (
        f"bv*{h}[vcodec^=avc1]+ba[acodec^=mp4a]/"
        f"bv*{h}[vcodec^=avc1]+ba/"
        f"b{h}[ext=mp4]/"
        f"bv*{h}+ba/b{h}"
    )


def fmt_duration(seconds):
    if not seconds:
        return ""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def emit(event):
    """Envia um evento do Python para a página."""
    if WINDOW is None:
        return
    try:
        WINDOW.evaluate_js(f"window.onEvent({json.dumps(event)})")
    except Exception:
        pass


def fetch_thumb(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read(6_000_000)
            ctype = resp.headers.get_content_type() or "image/jpeg"
        if not ctype.startswith("image/"):
            ctype = "image/jpeg"
        return f"data:{ctype};base64," + base64.b64encode(data).decode()
    except Exception:
        return None


def read_clipboard():
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes
            user32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.GetClipboardData.argtypes = [wintypes.UINT]
            user32.GetClipboardData.restype = ctypes.c_void_p
            k32.GlobalLock.argtypes = [ctypes.c_void_p]
            k32.GlobalLock.restype = ctypes.c_void_p
            k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            if not user32.OpenClipboard(None):
                return ""
            try:
                handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
                if not handle:
                    return ""
                ptr = k32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    k32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        except Exception:
            return ""
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        try:
            return r.clipboard_get()
        finally:
            r.destroy()
    except Exception:
        return ""


def folder_dialog_type():
    fd = getattr(webview, "FileDialog", None)
    if fd is not None and hasattr(fd, "FOLDER"):
        return fd.FOLDER
    return webview.FOLDER_DIALOG


def build_command(ytdlp, url, s):
    out = os.path.join(s["folder"], "%(title)s.%(ext)s")
    cmd = ytdlp + ["--newline", "--no-colors", "--no-playlist", "-o", out]
    ff = find_tool("ffmpeg")
    if ff:
        cmd += ["--ffmpeg-location", os.path.dirname(ff)]
    if s.get("mode") == "audio":
        cmd += ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
    elif s.get("force"):
        # Baixa em MKV e reconverte, assim o ffmpeg sempre recodifica.
        cmd += [
            "-f", "bv*+ba/b", "--merge-output-format", "mkv",
            "--recode-video", "mp4",
            "--postprocessor-args",
            "VideoConvertor:-c:v libx264 -pix_fmt yuv420p -c:a aac",
        ]
    else:
        cmd += ["-f", build_format(QUALITIES.get(s.get("quality"))),
                "--merge-output-format", "mp4"]
    cmd.append(url)
    return cmd


def parse_line(line, st):
    """Interpreta uma linha do yt-dlp e devolve eventos para a página."""
    evs = []
    m = RE_ITEM.search(line)
    if m:
        st.update(item=int(m.group(1)), items=int(m.group(2)), n=1, si=-1)
        evs.append({"t": "item", "i": st["item"], "n": st["items"]})
        return evs
    m = RE_FMT.search(line)
    if m:
        st["n"] = m.group(1).count("+") + 1
        st["si"] = -1
        return evs
    if line.startswith("[download] Destination:"):
        st["si"] += 1
        return evs
    m = RE_PERCENT.search(line)
    if m:
        pct = float(m.group(1))
        frac = (max(st["si"], 0) + pct / 100) / st["n"]
        overall = ((st["item"] - 1) + frac) / st["items"] * 100
        s = RE_SPEED.search(line)
        e = RE_ETA.search(line)
        evs.append({"t": "progress", "pct": round(overall, 2),
                    "speed": s.group(1) if s else "", "eta": e.group(1) if e else ""})
        return evs
    if RE_POST.match(line):
        evs.append({"t": "post"})
    return evs


def kill_tree(proc):
    if IS_WIN:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       creationflags=NO_WINDOW, capture_output=True)
    else:
        proc.terminate()


def run_process(cmd, kind):
    st = {"n": 1, "si": -1, "item": 1, "items": 1}
    last_error = ""
    code = -1
    last_emit = 0.0
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", creationflags=NO_WINDOW,
        )
        RUN["proc"] = proc
        for raw in proc.stdout:
            line = raw.rstrip()
            if line.startswith("ERROR"):
                last_error = line
            if kind != "download":
                continue
            for ev in parse_line(line, st):
                if ev["t"] == "progress":
                    now = time.time()
                    if now - last_emit < 0.08 and ev["pct"] < 99.9:
                        continue
                    last_emit = now
                emit(ev)
        code = proc.wait()
    except Exception as e:
        last_error = str(e)
    cancelled = RUN["cancelled"]
    RUN.update(running=False, proc=None)
    err = re.sub(r"^ERROR:\s*", "", last_error)[:160]
    emit({"t": "done", "kind": kind, "code": code, "cancelled": cancelled, "error": err})


# ====================================================================
#  Instalação automática das ferramentas (primeiro uso, sem admin)
# ====================================================================
class SetupCancelled(Exception):
    pass


def fmt_speed(bps):
    return f"{bps / 1048576:.1f}MiB/s"


def fmt_eta(sec):
    m, sec = divmod(int(sec), 60)
    return f"{m:02d}:{sec:02d}"


def download_file(url, dest, report):
    """Baixa url para dest (via arquivo .part). report(frac, velocidade, eta)."""
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            got, t0 = 0, time.time()
            while True:
                if RUN["cancelled"]:
                    raise SetupCancelled()
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
                bps = got / max(time.time() - t0, 0.001)
                frac = min(got / total, 1.0) if total else 0.0
                eta = fmt_eta((total - got) / bps) if total and bps else ""
                report(frac, fmt_speed(bps), eta)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def install_ytdlp(report):
    dest = os.path.join(TOOLS_DIR, "yt-dlp.exe")
    download_file(YTDLP_URL, dest, report)
    expected = ""
    try:  # verificação de integridade (se a lista de hashes estiver disponível)
        for line in fetch_text(YTDLP_SUMS_URL).splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].lstrip("*") == "yt-dlp.exe":
                expected = parts[0].lower()
                break
    except Exception:
        expected = ""
    if expected and sha256_of(dest) != expected:
        os.remove(dest)
        raise RuntimeError("Falha na verificação de integridade do yt-dlp.")


def install_ffmpeg(report, on_extract):
    last = None
    zpath = os.path.join(TOOLS_DIR, "ffmpeg-download.zip")
    for url in FFMPEG_ZIPS:
        try:
            download_file(url, zpath, report)
            on_extract()
            with zipfile.ZipFile(zpath) as z:
                found = {}
                for name in z.namelist():
                    low = name.lower()
                    for tool in ("ffmpeg.exe", "ffprobe.exe"):
                        if low.endswith("/bin/" + tool):
                            found[tool] = name
                if "ffmpeg.exe" not in found:
                    raise RuntimeError("ffmpeg.exe não encontrado no pacote.")
                for tool, name in found.items():
                    with z.open(name) as src, open(os.path.join(TOOLS_DIR, tool), "wb") as dst:
                        shutil.copyfileobj(src, dst)
            return
        except SetupCancelled:
            raise
        except Exception as e:
            last = e
        finally:
            try:
                os.remove(zpath)
            except OSError:
                pass
    raise RuntimeError(f"Não foi possível baixar o ffmpeg ({last})")


def run_setup():
    err, code = "", 0
    try:
        os.makedirs(TOOLS_DIR, exist_ok=True)
        need_y, need_f = not find_ytdlp(), not find_tool("ffmpeg")
        both = need_y and need_f
        spans = {"ytdlp": (0, 10 if both else 100), "ffmpeg": (10 if both else 0, 90 if both else 100)}

        def reporter(key, label):
            base, span = spans[key]
            last = [0.0]

            def report(frac, speed="", eta=""):
                now = time.time()
                if now - last[0] < 0.1 and frac < 1.0:
                    return
                last[0] = now
                emit({"t": "progress", "pct": round(base + span * frac, 2),
                      "speed": speed, "eta": eta, "label": label})
            return report

        if need_y:
            install_ytdlp(reporter("ytdlp", "Baixando yt-dlp"))
        if need_f:
            base, span = spans["ffmpeg"]
            install_ffmpeg(
                reporter("ffmpeg", "Baixando ffmpeg"),
                lambda: emit({"t": "progress", "pct": base + span, "speed": "", "eta": "",
                              "label": "Extraindo ffmpeg…"}),
            )
    except SetupCancelled:
        pass
    except Exception as e:
        code, err = 1, str(e)[:160]
    cancelled = RUN["cancelled"]
    RUN.update(running=False, proc=None)
    emit({"t": "done", "kind": "setup", "code": code, "cancelled": cancelled, "error": err})


# ====================================================================
#  API exposta para a página
# ====================================================================
class Api:
    def init(self):
        cfg = load_config()
        q = cfg.get("quality_v4", "Melhor")
        return {
            "ytdlp": bool(find_ytdlp()),
            "ffmpeg": bool(find_tool("ffmpeg")),
            "folder": cfg.get("folder") or os.path.join(os.path.expanduser("~"), "Videos"),
            "mode": cfg.get("mode_v4", "video"),
            "quality": q if q in QUALITIES else "Melhor",
            "qualities": list(QUALITIES),
            "force": bool(cfg.get("force", False)),
            "frameless": FRAMELESS,
            "needs_setup": (not find_ytdlp()) or (not find_tool("ffmpeg")),
            "can_download": CAN_DOWNLOAD,
        }

    def read_clipboard(self):
        return (read_clipboard() or "").strip()

    def fetch_info(self, url):
        yt = find_ytdlp()
        if not yt:
            return {"ok": False}
        try:
            r = subprocess.run(
                yt + ["-J", "--no-playlist", "--flat-playlist", "--no-warnings", url],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=40, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
            )
            if r.returncode != 0 or not r.stdout.strip():
                return {"ok": False}
            info = json.loads(r.stdout)
        except Exception:
            return {"ok": False}

        if info.get("_type") == "playlist":
            n = info.get("playlist_count") or len(info.get("entries") or [])
            title = info.get("title") or "Playlist"
            meta = f"Playlist  ·  {n} vídeos"
            entries = info.get("entries") or []
            first = (entries[0] or {}) if entries else {}
        else:
            title = info.get("title") or "Sem título"
            meta = "  ·  ".join(p for p in (info.get("uploader") or info.get("channel"),
                                             fmt_duration(info.get("duration"))) if p)
            first = info
        thumb_url = info.get("thumbnail") or first.get("thumbnail")
        if not thumb_url:
            thumbs = info.get("thumbnails") or first.get("thumbnails") or []
            urls = [t.get("url") for t in thumbs if t.get("url")]
            thumb_url = urls[-1] if urls else None
        return {"ok": True, "title": title, "meta": meta,
                "thumb": fetch_thumb(thumb_url) if thumb_url else None}

    def start(self, url, s):
        if RUN["running"]:
            return {"ok": False, "error": "Já existe uma tarefa em andamento."}
        yt = find_ytdlp()
        if not yt:
            return {"ok": False, "error": "yt-dlp não encontrado (pip install yt-dlp)."}
        folder = (s.get("folder") or "").strip()
        if not folder:
            return {"ok": False, "error": "Escolha a pasta de destino."}
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            return {"ok": False, "error": f"Pasta inválida: {e}"}
        save_config({"folder": folder, "mode_v4": s.get("mode"),
                     "quality_v4": s.get("quality"), "force": bool(s.get("force"))})
        RUN.update(running=True, cancelled=False)
        threading.Thread(target=run_process, args=(build_command(yt, url, s), "download"),
                         daemon=True).start()
        return {"ok": True}

    def cancel(self):
        if RUN["running"]:
            RUN["cancelled"] = True
        proc = RUN["proc"]
        if proc and proc.poll() is None:
            kill_tree(proc)
        return True

    def setup(self):
        if RUN["running"]:
            return {"ok": False, "error": "Já existe uma tarefa em andamento."}
        if not CAN_DOWNLOAD:
            return {"ok": False, "error": "Instale yt-dlp e ffmpeg manualmente neste sistema."}
        RUN.update(running=True, cancelled=False, proc=None)
        threading.Thread(target=run_setup, daemon=True).start()
        return {"ok": True}

    def update_ytdlp(self):
        if RUN["running"]:
            return {"ok": False}
        yt = find_ytdlp()
        if not yt:
            return {"ok": False}
        cmd = ([sys.executable, "-m", "pip", "install", "-U", "yt-dlp"]
               if len(yt) > 1 else yt + ["-U"])
        RUN.update(running=True, cancelled=False)
        threading.Thread(target=run_process, args=(cmd, "update"), daemon=True).start()
        return {"ok": True}

    def save_settings(self, s):
        save_config({"folder": s.get("folder"), "mode_v4": s.get("mode"),
                     "quality_v4": s.get("quality"), "force": bool(s.get("force"))})
        return True

    def choose_folder(self, current):
        try:
            res = WINDOW.create_file_dialog(
                folder_dialog_type(),
                directory=current if current and os.path.isdir(current) else "",
            )
            return res[0] if res else None
        except Exception:
            return None

    def open_folder(self, folder):
        if not folder or not os.path.isdir(folder):
            return False
        if IS_WIN:
            os.startfile(folder)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
        return True

    def minimize(self):
        WINDOW.minimize()

    def close(self):
        self.cancel()
        WINDOW.destroy()


# ====================================================================
#  Interface (HTML + CSS + JS)
# ====================================================================
HTML = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>Minimalist yt-dlp GUI</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{
  color-scheme: dark;
  --bg:#0b0c10; --card:#13151c; --card2:#1b1e28; --line:#262a3a;
  --text:#f1f2f7; --muted:#80869a; --accent:#7c5cff;
  --d:216px;
}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{height:100%;margin:0}
body{
  background:radial-gradient(900px 500px at 50% 38%, #171a26 0%, var(--bg) 62%);
  color:var(--text); font-family:"Segoe UI Variable","Segoe UI",system-ui,sans-serif;
  overflow:hidden; user-select:none; -webkit-user-select:none;
}
svg.i{width:100%;height:100%;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}

/* ---------- barra superior ---------- */
.drag{position:fixed;top:0;left:0;right:0;height:44px;z-index:10;display:flex;justify-content:flex-end;align-items:center;padding:0 10px;gap:4px}
.framed .drag{display:none}
.wbtn{width:30px;height:30px;border:0;border-radius:50%;background:transparent;color:var(--muted);display:grid;place-items:center;cursor:pointer;padding:6px;transition:background .2s,color .2s}
.wbtn:hover{background:#1d2130;color:#fff}
#close:hover{background:#e5484d;color:#fff}

/* ---------- layout ---------- */
main{position:absolute;inset:44px 0 0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:30px;padding-bottom:26px}
.framed main{inset:0}

/* ---------- orbe ---------- */
.orb-wrap{display:grid;place-items:center}
.orb-wrap.shake{animation:shake .5s cubic-bezier(.36,.07,.19,.97)}
@keyframes shake{10%,90%{transform:translateX(-2px)}20%,80%{transform:translateX(4px)}30%,50%,70%{transform:translateX(-7px)}40%,60%{transform:translateX(7px)}}
.orb{
  --glow:124,92,255; --s:1; --p:0;
  appearance:none;border:0;padding:0;margin:0;outline:0;background:none;color:#fff;
  width:var(--d);height:var(--d);border-radius:50%;position:relative;cursor:pointer;
  transform:scale(var(--s));will-change:transform;
  box-shadow:0 0 0 1.5px #262a3a,0 0 0 0 rgba(var(--glow),0),0 22px 50px rgba(0,0,0,.55);
  transition:box-shadow .3s ease;
}
.orb:hover,.orb:focus-visible{
  box-shadow:0 0 0 1.5px rgba(var(--glow),.85),0 0 28px rgba(var(--glow),.38),0 22px 50px rgba(0,0,0,.55);
}
.orb[data-state=downloading],.orb[data-state=processing]{
  box-shadow:0 0 0 1.5px rgba(var(--glow),.55),0 0 22px rgba(var(--glow),.2),0 22px 50px rgba(0,0,0,.55);
}
.orb[data-state=processing]{animation:breathe 1.4s ease-in-out infinite}
@keyframes breathe{50%{box-shadow:0 0 0 1.5px rgba(var(--glow),.9),0 0 36px rgba(var(--glow),.5),0 22px 50px rgba(0,0,0,.55)}}
.orb[data-state=done],.orb[data-state=error]{
  box-shadow:0 0 0 1.5px rgba(var(--glow),.75),0 0 26px rgba(var(--glow),.28),0 22px 50px rgba(0,0,0,.55);
}
.core{position:absolute;inset:0;border-radius:50%;overflow:hidden;background:radial-gradient(circle at 30% 24%,#1f2333,#12141b 70%)}
.orb[data-state=loading] .core{animation:pulse 1.2s ease-in-out infinite}
@keyframes pulse{50%{filter:brightness(1.35)}}

.thumb{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:none;opacity:0;transition:opacity .5s ease,filter .6s ease}
.hasimg .thumb{display:block}
.thumb.loaded{opacity:1}
.orb[data-state=downloading] #base,.orb[data-state=processing] #base{filter:grayscale(1) brightness(.26)}

.fill{position:absolute;left:0;right:0;bottom:0;height:calc(var(--p) * 1%);overflow:hidden;opacity:0;transition:opacity .3s;
  background:linear-gradient(180deg,#a592ff,#6a4bf0)}
.orb[data-state=downloading] .fill,.orb[data-state=processing] .fill,.orb[data-state=done] .fill{opacity:1}
.fill .thumb{inset:auto;left:0;bottom:0;width:var(--d);height:var(--d);transition:opacity .5s ease}
.wave{
  position:absolute;left:0;right:0;bottom:calc(var(--p) * 1% - 6px);height:12px;opacity:0;pointer-events:none;
  background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='60' height='12' viewBox='0 0 60 12'%3E%3Cpath d='M0 6Q15 0 30 6T60 6V12H0Z' fill='%23b9adff' fill-opacity='.6'/%3E%3C/svg%3E") repeat-x;
  background-size:60px 12px;animation:wave 1.6s linear infinite;transition:opacity .3s;
}
@keyframes wave{to{background-position-x:60px}}
.orb[data-state=downloading]:not(.p0) .wave{opacity:1}

.scrim{position:absolute;inset:0;background:rgba(8,9,13,.5);opacity:0;transition:opacity .25s}
.hasimg:hover .scrim,.orb[data-state=done]:not(.settled) .scrim{opacity:1}
.orb[data-state=empty]:hover .scrim,.orb[data-state=loading]:hover .scrim{opacity:0}

svg.i.ic{position:absolute;left:50%;top:50%;width:46px;height:46px;margin:-23px 0 0 -23px;opacity:0;transform:scale(.7);
  transition:opacity .25s,transform .4s cubic-bezier(.34,1.56,.64,1);pointer-events:none;filter:drop-shadow(0 2px 10px rgba(0,0,0,.5))}
.orb[data-state=empty] .ic-arrow,.orb[data-state=loading] .ic-arrow{opacity:.42;transform:scale(1)}
.orb[data-state=empty]:hover .ic-arrow{opacity:.8}
.orb:not(.hasimg)[data-state=ready] .ic-arrow,.orb:not(.hasimg)[data-state=error] .ic-arrow{opacity:.7;transform:scale(1)}
.orb[data-state=ready]:hover .ic-arrow,.orb[data-state=error]:hover .ic-arrow{opacity:1;transform:scale(1)}
.orb[data-state=downloading]:hover .ic-x,.orb[data-state=processing]:hover .ic-x{opacity:1;transform:scale(1)}
.orb[data-state=done]:not(.settled) .ic-check{opacity:1;transform:scale(1.15)}
.orb[data-state=done].settled:hover .ic-folder{opacity:1;transform:scale(1)}

.pct{position:absolute;inset:0;display:grid;place-items:center;font-size:42px;font-weight:600;letter-spacing:-.02em;
  text-shadow:0 2px 20px rgba(0,0,0,.65);opacity:0;transition:opacity .25s;pointer-events:none;font-variant-numeric:tabular-nums}
.orb[data-state=downloading] .pct,.orb[data-state=processing] .pct{opacity:1}
.orb[data-state=processing] .pct{animation:pulse 1.2s ease-in-out infinite;font-size:30px;letter-spacing:.1em}
.orb[data-state=downloading]:hover .pct,.orb[data-state=processing]:hover .pct{opacity:0}

/* ---------- barra de endereço ---------- */
.bar{
  display:flex;align-items:center;width:min(420px,86vw);height:56px;border-radius:28px;background:var(--card);
  padding:0 9px 0 24px;box-shadow:0 0 0 1px var(--line);transition:box-shadow .3s ease;
}
.bar:hover,.bar:focus-within{box-shadow:0 0 0 1px rgba(124,92,255,.75),0 0 24px rgba(124,92,255,.2)}
.bar.flash{animation:flash .6s ease}
@keyframes flash{30%{box-shadow:0 0 0 1px rgba(229,72,77,.9),0 0 26px rgba(229,72,77,.35)}}
.bar input{flex:1;min-width:0;background:none;border:0;outline:0;color:var(--text);font:15px "Segoe UI Variable","Segoe UI",system-ui,sans-serif;
  user-select:text;-webkit-user-select:text}
.bar input::placeholder{color:var(--muted)}
.bar input:read-only{opacity:.6}
.ibtn{--s:1;width:38px;height:38px;padding:9px;border:0;border-radius:50%;background:transparent;color:var(--muted);display:grid;place-items:center;
  cursor:pointer;transform:scale(var(--s));will-change:transform;transition:color .2s,background .2s,box-shadow .25s}
.ibtn:hover{color:#fff;background:#1d2130;box-shadow:0 0 0 1px rgba(124,92,255,.6),0 0 14px rgba(124,92,255,.25)}

/* ---------- legenda ---------- */
.cap{max-width:400px;min-height:42px;text-align:center;opacity:0;transform:translateY(4px);transition:opacity .3s,transform .3s}
.cap.on{opacity:1;transform:none}
.cap .t{display:block;font-size:14px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:400px}
.cap .m{display:block;font-size:12.5px;color:var(--muted);margin-top:3px}
.cap.err .t{color:#ff7b80}
.cap.ok .t{color:#4ad9a3}

/* ---------- ajustes ---------- */
#scrim{position:fixed;inset:0;background:rgba(5,6,9,.55);backdrop-filter:blur(6px);opacity:0;pointer-events:none;transition:opacity .25s;z-index:20}
#pop{position:fixed;left:50%;bottom:26px;width:min(380px,90vw);padding:16px 18px;border-radius:22px;background:var(--card);z-index:21;
  box-shadow:0 0 0 1px var(--line),0 30px 80px rgba(0,0,0,.6);opacity:0;pointer-events:none;
  transform:translate(-50%,18px) scale(.96);transition:transform .4s cubic-bezier(.34,1.4,.64,1),opacity .25s}
body.pop-open #scrim{opacity:1;pointer-events:auto}
body.pop-open #pop{opacity:1;pointer-events:auto;transform:translate(-50%,0) scale(1)}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:44px}
.row+.row{border-top:1px solid #1c1f2b}
.lbl{font-size:13px;color:var(--muted)}
.seg{display:flex;background:var(--card2);border-radius:999px;padding:3px}
.seg button{border:0;background:transparent;color:var(--muted);font:600 13px inherit;padding:7px 16px;border-radius:999px;cursor:pointer;transition:background .25s,color .25s}
.seg button.on{background:var(--accent);color:#fff}
select{background:var(--card2);color:var(--text);border:0;border-radius:12px;padding:8px 12px;font:13px inherit;outline:0;cursor:pointer}
select:disabled{opacity:.4;cursor:default}
.sw{appearance:none;-webkit-appearance:none;width:42px;height:24px;border-radius:12px;background:#2a2f42;position:relative;cursor:pointer;transition:background .25s;flex:none;margin:0}
.sw::after{content:"";position:absolute;top:3px;left:3px;width:18px;height:18px;border-radius:50%;background:#fff;transition:transform .35s cubic-bezier(.34,1.56,.64,1)}
.sw:checked{background:var(--accent)}
.sw:checked::after{transform:translateX(18px)}
.fbtn{width:100%;margin-top:6px;border:0;border-radius:14px;background:var(--card2);color:var(--muted);font:13px inherit;text-align:left;padding:11px 14px;cursor:pointer;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis;transition:background .2s,color .2s}
.fbtn:hover{background:#252a3b;color:#fff}
.link{display:block;margin:10px auto 0;border:0;background:none;color:var(--muted);font:12px inherit;cursor:pointer;padding:6px 10px;border-radius:8px}
.link:hover{color:#fff;background:var(--card2)}
</style>
</head>
<body>

<div class="drag pywebview-drag-region">
  <button class="wbtn" id="min" title="Minimizar"><svg class="i" viewBox="0 0 24 24"><path d="M5 12h14"/></svg></button>
  <button class="wbtn" id="close" title="Fechar"><svg class="i" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
</div>

<main>
  <div class="orb-wrap" id="orbWrap">
    <button class="orb" id="orb" data-state="empty" aria-label="Baixar">
      <div class="core">
        <img id="base" class="thumb" alt="">
        <div class="fill"><img id="full" class="thumb" alt=""></div>
        <div class="wave"></div>
        <div class="scrim"></div>
        <svg class="i ic ic-arrow" viewBox="0 0 24 24"><path d="M12 4v12m0 0l-5-5m5 5l5-5M5 20h14"/></svg>
        <svg class="i ic ic-x" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>
        <svg class="i ic ic-check" viewBox="0 0 24 24"><path d="M5 13l4 4L19 7"/></svg>
        <svg class="i ic ic-folder" viewBox="0 0 24 24"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2z"/></svg>
        <div class="pct" id="pct">0%</div>
      </div>
    </button>
  </div>

  <div class="bar" id="bar">
    <input id="url" type="text" placeholder="Cole o link do vídeo" spellcheck="false" autocomplete="off">
    <button class="ibtn" id="paste" title="Colar"><svg class="i" viewBox="0 0 24 24"><rect x="8" y="3" width="8" height="4" rx="1"/><path d="M16 5h2a2 2 0 012 2v12a2 2 0 01-2 2H6a2 2 0 01-2-2V7a2 2 0 012-2h2"/></svg></button>
    <button class="ibtn" id="gear" title="Ajustes"><svg class="i" viewBox="0 0 24 24"><path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/></svg></button>
  </div>

  <div class="cap" id="cap"><span class="t" id="capT"></span><span class="m" id="capS"></span></div>
</main>

<div id="scrim"></div>
<section id="pop">
  <div class="row"><span class="lbl">Formato</span>
    <div class="seg" id="seg"><button data-mode="video">Vídeo</button><button data-mode="audio">Áudio</button></div></div>
  <div class="row"><span class="lbl">Qualidade</span><select id="quality"></select></div>
  <div class="row"><span class="lbl">Reconverter para H.264 + AAC</span><input type="checkbox" class="sw" id="force"></div>
  <div class="row" style="display:block;padding-top:8px"><span class="lbl">Salvar em</span><button class="fbtn" id="folderBtn"></button></div>
  <button class="link" id="upd">Atualizar yt-dlp</button>
</section>

<script>
const $ = s => document.querySelector(s);
const orb = $('#orb'), orbWrap = $('#orbWrap'), urlEl = $('#url'), bar = $('#bar');
const base = $('#base'), full = $('#full'), pctEl = $('#pct');
const cap = $('#cap'), capT = $('#capT'), capS = $('#capS');
const URL_RE = /^https?:\/\/\S+/i;

let state = 'empty', settings = {folder:'', mode:'video', quality:'Melhor', force:false};
let infoToken = 0, debounceT = null, settleT = null, ytdlpOk = true;
let needsSetup = false, canDownload = false;
let shown = 0, target = 0, rafFill = null;

/* ================= física de mola ================= */
class Spring {
  constructor(el, k = 320, c = 19){
    this.el = el; this.k = k; this.c = c;
    this.x = 1; this.v = 0; this.target = 1; this.raf = null; this.last = 0;
    this.step = this.step.bind(this);
  }
  to(t){
    this.target = t;
    if(!this.raf){ this.last = performance.now(); this.raf = requestAnimationFrame(this.step); }
  }
  kick(v){ this.v += v; this.to(this.target); }
  step(now){
    const dt = Math.min((now - this.last) / 1000, 1/30); this.last = now;
    const n = 4, h = dt / n;
    for(let i = 0; i < n; i++){
      const a = -this.k * (this.x - this.target) - this.c * this.v;
      this.v += a * h; this.x += this.v * h;
    }
    if(Math.abs(this.x - this.target) < 0.0005 && Math.abs(this.v) < 0.005){
      this.x = this.target; this.v = 0; this.raf = null;
      this.el.style.setProperty('--s', this.x); return;
    }
    this.el.style.setProperty('--s', this.x.toFixed(4));
    this.raf = requestAnimationFrame(this.step);
  }
}
function interactive(el, hoverScale, pressScale){
  const sp = new Spring(el); let hover = false, down = false;
  const upd = () => sp.to(down ? pressScale : (hover ? hoverScale : 1));
  el.addEventListener('pointerenter', () => { hover = true; upd(); });
  el.addEventListener('pointerleave', () => { hover = false; down = false; upd(); });
  el.addEventListener('pointerdown',  () => { down = true; upd(); });
  window.addEventListener('pointerup', () => { if(down){ down = false; sp.v += 1.4; upd(); } });
  return sp;
}
const orbSpring = interactive(orb, 1.03, 0.93);
interactive($('#paste'), 1.08, 0.86);
interactive($('#gear'),  1.08, 0.86);

/* ================= preenchimento do círculo ================= */
function render(){
  orb.style.setProperty('--p', shown.toFixed(2));
  orb.classList.toggle('p0', shown < 0.6);
  if(state === 'downloading') pctEl.textContent = Math.round(shown) + '%';
  else if(state === 'processing') pctEl.textContent = '•••';
  else if(state === 'done') pctEl.textContent = '100%';
}
function loop(){
  const d = target - shown;
  if(Math.abs(d) < 0.05){ shown = target; render(); rafFill = null; return; }
  shown += d * 0.1; render(); rafFill = requestAnimationFrame(loop);
}
function setTarget(t){ target = t; if(!rafFill) rafFill = requestAnimationFrame(loop); }
function resetFill(){ shown = 0; target = 0; render(); }

/* ================= estado / legenda ================= */
const busy = () => state === 'downloading' || state === 'processing';
function setState(s){
  state = s; orb.dataset.state = s;
  urlEl.readOnly = busy();
  const glow = s === 'error' ? '229,72,77' : s === 'done' ? '48,196,141' : '124,92,255';
  orb.style.setProperty('--glow', glow);
  clearTimeout(settleT);
  orb.classList.remove('settled');
  if(s === 'done'){
    orbSpring.kick(2.2);
    settleT = setTimeout(() => orb.classList.add('settled'), 1800);
  }
  if(s === 'error'){
    orbWrap.classList.remove('shake'); void orbWrap.offsetWidth; orbWrap.classList.add('shake');
  }
  render();
}
function setCaption(main, sub = '', tone = ''){
  capT.textContent = main || ''; capS.textContent = sub || '';
  cap.className = 'cap' + (main ? ' on' : '') + (tone ? ' ' + tone : '');
}
function setThumb(src){
  base.classList.remove('loaded'); full.classList.remove('loaded');
  if(src){
    base.onload = () => base.classList.add('loaded');
    full.onload = () => full.classList.add('loaded');
    base.src = src; full.src = src; orb.classList.add('hasimg');
    orbSpring.kick(1.6);
  } else {
    base.removeAttribute('src'); full.removeAttribute('src'); orb.classList.remove('hasimg');
  }
}
function flashBar(){ bar.classList.remove('flash'); void bar.offsetWidth; bar.classList.add('flash'); }

/* ================= URL / prévia ================= */
function onUrlInput(){
  clearTimeout(debounceT);
  const u = urlEl.value.trim(), tok = ++infoToken;
  resetFill(); setThumb(null);
  if(!URL_RE.test(u)){ setState('empty'); setCaption(''); return; }
  setState('loading'); setCaption('');
  debounceT = setTimeout(async () => {
    let r; try { r = await pywebview.api.fetch_info(u); } catch(e){ r = {ok:false}; }
    if(tok !== infoToken || busy()) return;
    if(r.ok){ setThumb(r.thumb); setCaption(r.title, r.meta); }
    else setCaption('Sem prévia', 'O download ainda pode funcionar', '');
    setState('ready');
  }, 600);
}
urlEl.addEventListener('input', onUrlInput);
urlEl.addEventListener('keydown', e => {
  if(e.key === 'Enter'){ e.preventDefault(); if(!busy()) start(); }
});

async function pasteClip(){
  let t = '';
  try { t = await pywebview.api.read_clipboard(); } catch(e){}
  if(t){ urlEl.value = t; onUrlInput(); }
  urlEl.focus();
}
$('#paste').addEventListener('click', pasteClip);

/* ================= download ================= */
async function start(){
  if(needsSetup && canDownload){ runSetup(); return; }
  const u = urlEl.value.trim();
  if(!URL_RE.test(u)){ flashBar(); urlEl.focus(); return; }
  if(!ytdlpOk){ setCaption('yt-dlp não encontrado', 'Instale com: pip install yt-dlp', 'err'); setState('error'); return; }
  clearTimeout(debounceT); infoToken++;
  resetFill(); setState('downloading'); setCaption('Iniciando…');
  const r = await pywebview.api.start(u, settings);
  if(!r.ok){ setState('error'); setCaption('Não foi possível iniciar', r.error, 'err'); }
}
async function runSetup(){
  resetFill(); setThumb(null); setState('downloading');
  setCaption('Preparando o primeiro uso', 'baixando as ferramentas necessárias…');
  const r = await pywebview.api.setup();
  if(!r.ok){ setState('error'); setCaption('Não foi possível preparar', r.error || '', 'err'); }
}
async function autofill(){
  let clip = ''; try { clip = await pywebview.api.read_clipboard(); } catch(e){}
  if(URL_RE.test(clip) && !urlEl.value){ urlEl.value = clip; onUrlInput(); }
}
function orbClick(){
  switch(state){
    case 'empty':       pasteClip(); break;
    case 'downloading':
    case 'processing':  pywebview.api.cancel(); setCaption('Cancelando…'); break;
    case 'done':        pywebview.api.open_folder(settings.folder); break;
    case 'error':       if(needsSetup && canDownload) runSetup(); else start(); break;
    default:            start();
  }
}
orb.addEventListener('click', orbClick);

window.onEvent = ev => {
  switch(ev.t){
    case 'progress':
      if(state === 'processing') setState('downloading');
      setTarget(Math.max(target, ev.pct));
      setCaption(ev.label || 'Baixando', [ev.speed, ev.eta ? 'faltam ' + ev.eta : ''].filter(Boolean).join('  ·  '));
      break;
    case 'item':
      setCaption('Playlist', `item ${ev.i} de ${ev.n}`);
      break;
    case 'post':
      setState('processing'); setCaption('Finalizando', 'juntando áudio e vídeo…');
      break;
    case 'done': {
      const hasUrl = URL_RE.test(urlEl.value.trim());
      if(ev.kind === 'setup'){
        if(ev.cancelled){
          setTarget(0); setState('error'); setCaption('Preparação cancelada', 'toque no círculo para tentar de novo');
        } else if(ev.code === 0){
          needsSetup = false; ytdlpOk = true; resetFill(); setState('empty');
          setCaption('Tudo pronto', 'pode colar o link', 'ok'); autofill();
        } else {
          setTarget(0); setState('error'); setCaption('Falha ao baixar as ferramentas', ev.error, 'err');
        }
      } else if(ev.kind === 'update'){
        setState(hasUrl ? 'ready' : 'empty');
        setCaption(ev.code === 0 ? 'yt-dlp atualizado' : 'Falha ao atualizar', ev.code === 0 ? '' : ev.error, ev.code === 0 ? 'ok' : 'err');
      } else if(ev.cancelled){
        setState(hasUrl ? 'ready' : 'empty'); setTarget(0); setCaption('Cancelado', 'toque para tentar de novo');
      } else if(ev.code === 0){
        setTarget(100); setState('done'); setCaption('Concluído', 'toque no círculo para abrir a pasta', 'ok');
      } else {
        setTarget(0); setState('error');
        setCaption('Algo deu errado', ev.error || ('código ' + ev.code), 'err');
      }
      break;
    }
  }
};

/* ================= ajustes ================= */
function shortPath(p){ return p.length > 46 ? '…' + p.slice(-44) : p; }
function applySettingsUI(){
  document.querySelectorAll('#seg button').forEach(b => b.classList.toggle('on', b.dataset.mode === settings.mode));
  $('#quality').value = settings.quality;
  $('#force').checked = !!settings.force;
  const audio = settings.mode === 'audio';
  $('#quality').disabled = audio; $('#force').disabled = audio;
  $('#folderBtn').textContent = shortPath(settings.folder || '');
}
const persist = () => pywebview.api.save_settings(settings);
document.querySelectorAll('#seg button').forEach(b => b.addEventListener('click', () => {
  settings.mode = b.dataset.mode; applySettingsUI(); persist();
}));
$('#quality').addEventListener('change', e => { settings.quality = e.target.value; persist(); });
$('#force').addEventListener('change', e => { settings.force = e.target.checked; persist(); });
$('#folderBtn').addEventListener('click', async () => {
  const p = await pywebview.api.choose_folder(settings.folder);
  if(p){ settings.folder = p; applySettingsUI(); persist(); }
});
$('#upd').addEventListener('click', async () => {
  if(busy()) return;
  document.body.classList.remove('pop-open');
  setCaption('Atualizando yt-dlp…');
  const r = await pywebview.api.update_ytdlp();
  if(!r.ok) setCaption('Não foi possível atualizar', '', 'err');
});
const openPop = o => document.body.classList.toggle('pop-open', o);
$('#gear').addEventListener('click', () => openPop(true));
$('#scrim').addEventListener('click', () => openPop(false));
window.addEventListener('keydown', e => { if(e.key === 'Escape') openPop(false); });

$('#min').addEventListener('click', () => pywebview.api.minimize());
$('#close').addEventListener('click', () => pywebview.api.close());

/* ================= início ================= */
window.addEventListener('pywebviewready', async () => {
  const cfg = await pywebview.api.init();
  settings = {folder: cfg.folder, mode: cfg.mode, quality: cfg.quality, force: cfg.force};
  ytdlpOk = cfg.ytdlp;
  if(!cfg.frameless) document.body.classList.add('framed');
  const sel = $('#quality');
  cfg.qualities.forEach(q => { const o = document.createElement('option'); o.value = o.textContent = q; sel.appendChild(o); });
  applySettingsUI();
  needsSetup = cfg.needs_setup; canDownload = cfg.can_download;
  if(needsSetup && canDownload){ runSetup(); return; }
  if(!cfg.ytdlp) setCaption('yt-dlp não encontrado', 'Instale com: pip install yt-dlp', 'err');
  else if(!cfg.ffmpeg) setCaption('ffmpeg não encontrado', 'Instale com: winget install ffmpeg', 'err');
  autofill();
});
</script>
</body>
</html>
"""


def apply_window_icon():
    """Força o icon.ico na janela/barra de tarefas do Windows (roda após a janela abrir)."""
    if not IS_WIN:
        return
    icon = resource_path("icon.ico")
    if not icon:
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t,
                                        ctypes.c_void_p]
        hwnd = None
        for _ in range(60):  # espera a janela existir (até ~6 s)
            hwnd = user32.FindWindowW(None, APP_TITLE)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
        big = user32.LoadImageW(None, icon, IMAGE_ICON, user32.GetSystemMetrics(11),
                                user32.GetSystemMetrics(11), LR_LOADFROMFILE)
        small = user32.LoadImageW(None, icon, IMAGE_ICON, user32.GetSystemMetrics(49),
                                  user32.GetSystemMetrics(49), LR_LOADFROMFILE)
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, 1, big)    # ICON_BIG
        if small:
            user32.SendMessageW(hwnd, WM_SETICON, 0, small)  # ICON_SMALL
    except Exception:
        pass


def on_closing():
    proc = RUN.get("proc")
    if proc and proc.poll() is None:
        RUN["cancelled"] = True
        kill_tree(proc)


if __name__ == "__main__":
    multiprocessing.freeze_support()  # evita janelas infinitas no .exe
    if IS_WIN:  # identidade própria na barra de tarefas (senão agrupa como "Python")
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "MinimalistYtdlpGUI.App")
        except Exception:
            pass
    WINDOW = webview.create_window(
        APP_TITLE, html=HTML, js_api=Api(),
        width=480, height=600, min_size=(420, 560),
        frameless=FRAMELESS, easy_drag=False, resizable=True,
        background_color=BG,
    )
    try:
        WINDOW.events.closing += on_closing
    except Exception:
        pass
    icon = resource_path("icon.ico")
    try:
        webview.start(apply_window_icon, icon=icon) if icon else webview.start(apply_window_icon)
    except TypeError:  # versões do pywebview sem o parâmetro icon
        webview.start(apply_window_icon)
