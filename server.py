"""
SABOR Convert - servidor local
Converte qualquer formato de audio/video/imagem para qualquer outro usando FFmpeg.
Interface em ui/index.html (estilo menu de console, aberta numa janela do navegador).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

FROZEN = getattr(sys, "frozen", False)  # rodando como .exe (PyInstaller)
# RES_DIR: arquivos que vêm junto com o programa (ui, ffmpeg)
RES_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_DIR = RES_DIR
# DATA_DIR: onde o programa pode gravar (config, cache, dados da janela)
DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "SABORConvert"
DATA_DIR.mkdir(parents=True, exist_ok=True)
UI_DIR = (RES_DIR / "ui").resolve()  # resolve(): evita 404 quando o Temp tem nome curto (ex.: JOAOSI~1)
CONFIG_FILE = DATA_DIR / "config.json"
MUXER_CACHE = DATA_DIR / "muxers_cache.json"
UPLOAD_DIR = Path(tempfile.gettempdir()) / "sabor_convert_uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW


# ---------------------------------------------------------------- FFmpeg
def find_ffmpeg():
    for folder in (RES_DIR, Path(sys.executable).parent):
        local = folder / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if local.exists():
            return str(local)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


FFMPEG = find_ffmpeg()


def run_quiet(args, timeout=60):
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, creationflags=NO_WINDOW)


# ---------------------------------------------------------------- formatos
FORMATS = {
    "video": ["mp4", "mkv", "webm", "avi", "mov", "flv", "wmv", "mpeg", "ts", "m4v", "3gp", "ogv"],
    "audio": ["mp3", "wav", "ogg", "flac", "aac", "m4a", "opus", "wma", "aiff", "ac3", "amr", "mka", "alac"],
    "image": ["png", "jpg", "webp", "bmp", "tiff", "gif", "ico", "tga"],
}
AUDIO_EXT = set(FORMATS["audio"]) | {"mp2", "au", "oga", "spx", "caf", "dts", "w64", "voc", "aif"}
IMAGE_EXT = set(FORMATS["image"]) | {"jpeg", "tif", "pgm", "ppm", "pbm", "pcx", "sgi", "dpx", "jp2", "exr"}
VIDEO_EXT = set(FORMATS["video"]) | {"mpg", "mts", "m2ts", "vob", "asf", "f4v", "mxf", "nut", "y4m", "dv", "3g2"}


def category_of(ext):
    ext = ext.lower()
    if ext == "gif":
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    return "other"


def load_muxers():
    """Lista TODOS os formatos de saida que o FFmpeg conhece (com extensoes)."""
    if MUXER_CACHE.exists():
        try:
            data = json.loads(MUXER_CACHE.read_text("utf-8"))
            if data.get("ffmpeg") == FFMPEG:
                return data["list"]
        except Exception:
            pass
    if not FFMPEG:
        return []
    out = run_quiet([FFMPEG, "-hide_banner", "-muxers"]).stdout
    names = []
    for line in out.splitlines():
        m = re.match(r"^\s*E\S*\s+(\S+)\s+(.*)$", line)
        if m and m.group(1) != "=":
            names.append((m.group(1), m.group(2).strip()))
    result, seen = [], set()
    for name, desc in names:
        try:
            h = run_quiet([FFMPEG, "-hide_banner", "-h", f"muxer={name.split(',')[0]}"], timeout=10).stdout
        except Exception:
            continue
        m = re.search(r"Common extensions:\s*([^.\n]+(?:\.[^\n]*)?)\.?\s*$", h, re.M)
        if not m:
            continue
        for ext in [e.strip().strip(".") for e in m.group(1).split(",")]:
            if ext and re.fullmatch(r"[a-z0-9_]+", ext) and ext not in seen:
                seen.add(ext)
                result.append({"ext": ext, "desc": desc, "muxer": name.split(",")[0]})
    result.sort(key=lambda r: r["ext"])
    try:
        MUXER_CACHE.write_text(json.dumps({"ffmpeg": FFMPEG, "list": result}), "utf-8")
    except Exception:
        pass
    return result


MUXERS = []
MUXERS_READY = threading.Event()


def _load_muxers_bg():
    global MUXERS
    try:
        MUXERS = load_muxers()
    finally:
        MUXERS_READY.set()


# ---------------------------------------------------------------- config
def default_outdir():
    d = Path.home() / "Downloads" / "SABOR Convert"
    return str(d)


def load_config():
    cfg = {"outdir": default_outdir(), "save_mode": "folder"}  # save_mode: "folder" ou "same"
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text("utf-8")))
        except Exception:
            pass
    return cfg


def save_config():
    try:
        CONFIG_FILE.write_text(json.dumps(CONFIG, indent=2), "utf-8")
    except Exception:
        pass


CONFIG = load_config()


# ---------------------------------------------------------------- probe
def parse_time(s):
    m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def probe(path):
    info = {"duration": None, "has_video": False, "has_audio": False, "is_image": False, "has_cover": False,
            "format": "", "width": None, "height": None, "vcodec": "", "acodec": "", "ok": False}
    if not FFMPEG:
        return info
    try:
        err = run_quiet([FFMPEG, "-hide_banner", "-i", str(path)], timeout=30).stderr
    except Exception:
        return info
    m = re.search(r"Input #0, ([^,]+(?:,[^,]+)*?), from", err)
    if m:
        info["format"] = m.group(1)
        info["ok"] = True
    m = re.search(r"Duration: (\d+:\d+:\d+(?:\.\d+)?)", err)
    if m:
        info["duration"] = parse_time(m.group(1))
    tracks = []
    cur = None  # faixa de áudio cujo bloco "Metadata" estamos lendo
    for line in err.splitlines():
        if cur is not None and "Stream #" not in line:
            mm = re.match(r"\s+(title|handler_name)\s*:\s*(.+)$", line)
            if mm:
                val = mm.group(2).strip()
                generic = val.lower() in ("soundhandler", "sound media handler", "core media audio", "")
                if mm.group(1) == "title" or (not cur["title"] and not generic):
                    cur["title"] = val
            continue
        if "Stream #" not in line:
            continue
        cur = None
        if "Audio:" in line:
            lm = re.search(r"Stream #\d+:\d+(?:\[[^\]]*\])?\((\w+)\)", line)
            am = re.search(r"Audio: (\w+)", line)
            ch = re.search(r"Hz, ([^,]+)", line)
            cur = {"index": len(tracks), "codec": am.group(1) if am else "",
                   "lang": (lm.group(1) if lm else "") if not (lm and lm.group(1) == "und") else "",
                   "channels": ch.group(1).strip() if ch else "", "title": "",
                   "default": "(default)" in line}
            tracks.append(cur)
        if "Video:" in line and "attached pic" in line:
            info["has_cover"] = True
        if "Video:" in line and "attached pic" not in line:
            info["has_video"] = True
            vm = re.search(r"Video: (\w+)", line)
            if vm and not info["vcodec"]:
                info["vcodec"] = vm.group(1)
            dm = re.search(r", (\d{2,5})x(\d{2,5})", line)
            if dm and not info["width"]:
                info["width"], info["height"] = int(dm.group(1)), int(dm.group(2))
        if "Audio:" in line:
            info["has_audio"] = True
            am = re.search(r"Audio: (\w+)", line)
            if am and not info["acodec"]:
                info["acodec"] = am.group(1)
    info["audio_tracks"] = tracks
    fmt = info["format"]
    if info["has_video"] and not info["has_audio"] and (
            fmt.endswith("_pipe") or fmt.startswith("image2") or fmt in ("png", "bmp", "tiff", "ico")):
        info["is_image"] = True
    return info


# ---------------------------------------------------------------- comando
EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def video_scale(opts, even=True):
    res = str(opts.get("resolution") or "orig")
    if res.isdigit():
        return f"scale=-2:{res}"
    return EVEN if even else None


# ---------------------------------------------------------------- capa (thumbnail) no áudio
COVER_DIRECT = {"mp3", "m4a", "alac", "flac"}   # aceitam a capa como stream "attached_pic"
COVER_OGG = {"ogg", "oga", "opus"}              # capa via tag METADATA_BLOCK_PICTURE
COVER_EXTS = COVER_DIRECT | COVER_OGG


def extract_thumb(src, info, opts, workdir):
    """Tira a capa do arquivo: a capa embutida (se houver) ou um quadro do vídeo."""
    out = Path(workdir) / "capa.jpg"
    if info.get("has_cover"):
        args = ["-i", src, "-map", "0:v:0", "-frames:v", "1"]
    elif info.get("has_video") and not info.get("is_image"):
        start = float(opts.get("start") or 0)
        dur = info.get("duration") or 0
        t = start if start > 0 else (min(dur * 0.1, 30) if dur > 2 else 0)
        args = ["-ss", f"{t:.2f}", "-i", src, "-map", "0:v:0", "-frames:v", "1"]
    else:
        return None
    args += ["-vf", "scale='min(1280,iw)':-2", "-q:v", "3", "-update", "1", str(out)]
    try:
        run_quiet([FFMPEG, "-hide_banner", "-y", "-loglevel", "error"] + args, timeout=60)
    except Exception:
        return None
    return str(out) if out.exists() and out.stat().st_size > 0 else None


def jpeg_size(data):
    """Lê largura/altura de um JPEG (marcador SOF)."""
    i = 2
    while i < len(data) - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + seg
    return 0, 0


def ogg_cover_metadata(src, thumb, workdir):
    """Cria um arquivo ffmetadata com as tags do original + a capa (formato FLAC picture em base64)."""
    import base64
    import struct
    meta = Path(workdir) / "meta.txt"
    try:
        run_quiet([FFMPEG, "-hide_banner", "-y", "-loglevel", "error", "-i", src, "-f", "ffmetadata", str(meta)])
        text = meta.read_text("utf-8") if meta.exists() else ";FFMETADATA1\n"
    except Exception:
        text = ";FFMETADATA1\n"
    # mantém só as tags globais (antes da primeira seção [STREAM]/[CHAPTER])
    text = re.split(r"^\[", text, maxsplit=1, flags=re.M)[0]
    data = Path(thumb).read_bytes()
    w, h = jpeg_size(data)
    mime, desc = b"image/jpeg", b"Cover (front)"
    block = (struct.pack(">I", 3) + struct.pack(">I", len(mime)) + mime + struct.pack(">I", len(desc)) + desc
             + struct.pack(">IIII", w, h, 24, 0) + struct.pack(">I", len(data)) + data)
    b64 = base64.b64encode(block).decode()
    esc = re.sub(r"([=;#\\\n])", r"\\\1", b64)
    meta.write_text(text.rstrip("\n") + "\nMETADATA_BLOCK_PICTURE=" + esc + "\n", "utf-8")
    return str(meta)


def audio_plan(info, opts):
    """Como tratar as faixas de áudio: ('default'|'mix'|'single'|'separate', [faixas escolhidas])."""
    n = len(info.get("audio_tracks") or [])
    a = opts.get("audio") or {}
    sel = [t for t in (a.get("tracks") or []) if isinstance(t, int) and 0 <= t < n] or list(range(n))
    mode = a.get("mode") or "default"
    if mode == "mix" and len(sel) < 2:
        mode = "single" if sel else "default"
    if mode == "separate" and len(sel) == 1:
        mode = "single"
    return mode, sel


def mix_graph(sel, out="[aout]"):
    """Junta as faixas escolhidas numa só (sem baixar o volume de cada uma)."""
    ins = "".join(f"[0:a:{t}]" for t in sel)
    return f"{ins}amix=inputs={len(sel)}:duration=longest:normalize=0{out}"


def build_command(src, dst, ext, info, opts, thumb=None, workdir=None):
    ext = ext.lower()
    cat = category_of(ext)
    q = opts.get("quality", "media")  # alta / media / baixa
    start = float(opts.get("start") or 0)
    end = float(opts.get("end") or 0)
    pre, post = [], []

    if start > 0:
        pre += ["-ss", f"{start:.3f}"]
    if end > 0 and end > start:
        post += ["-t", f"{end - start:.3f}"]

    amode, asel = audio_plan(info, opts)
    if opts.get("copy") and amode != "mix":
        if amode in ("single", "separate"):
            maps = ["-map", "0:v?", "-map", "0:s?"] + [x for t in asel for x in ("-map", f"0:a:{t}")]
        else:
            maps = ["-map", "0"]
        return pre + ["-i", src] + post + maps + ["-c", "copy", dst]

    # ------------------------------------------------ AUDIO
    if cat == "audio":
        if not info["has_audio"]:
            raise ValueError("Este arquivo não tem áudio para extrair.")
        abr = {"alta": "320k", "media": "192k", "baixa": "128k"}[q]
        if amode == "mix":
            a = ["-vn", "-filter_complex", mix_graph(asel), "-map", "[aout]"]
        elif amode in ("single", "separate"):
            a = ["-vn", "-map", f"0:a:{asel[0]}"]
        else:
            a = ["-vn", "-map", "0:a:0"]
        if ext == "mp3":
            a += ["-c:a", "libmp3lame", "-b:a", abr]
        elif ext in ("ogg", "oga"):
            a += ["-c:a", "libvorbis", "-q:a", {"alta": "8", "media": "5", "baixa": "3"}[q]]
        elif ext == "opus":
            a += ["-c:a", "libopus", "-b:a", {"alta": "192k", "media": "128k", "baixa": "64k"}[q]]
        elif ext in ("aac", "m4a"):
            a += ["-c:a", "aac", "-b:a", abr]
        elif ext == "alac":
            a += ["-c:a", "alac", "-f", "ipod"]
        elif ext == "wma":
            a += ["-c:a", "wmav2", "-b:a", abr]
        elif ext == "ac3":
            a += ["-c:a", "ac3", "-b:a", {"alta": "448k", "media": "384k", "baixa": "192k"}[q]]
        elif ext == "amr":
            a += ["-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1"]
        elif ext == "flac":
            # frame_size fixo: algumas faixas AAC chegam com blocos minúsculos que o encoder FLAC recusa
            a += ["-c:a", "flac", "-frame_size", "4096"]
        elif ext in ("wav", "aiff", "aif"):
            a += ["-c:a", "pcm_s16le" if ext == "wav" else "pcm_s16be"]

        # capa: o thumbnail do vídeo (ou a capa original) vai junto no áudio
        if thumb and ext in COVER_DIRECT:
            a = [x for x in a if x != "-vn"]
            cov = ["-map", "1:v:0", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic",
                   "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
            if ext == "mp3":
                cov += ["-id3v2_version", "3"]
            return pre + ["-i", src, "-i", thumb] + post + a + cov + [dst]
        if thumb and ext in COVER_OGG and workdir:
            meta = ogg_cover_metadata(src, thumb, workdir)
            return pre + ["-i", src, "-i", meta] + post + a + ["-map_metadata", "1", dst]
        return pre + ["-i", src] + post + a + [dst]

    # ------------------------------------------------ IMAGEM
    if cat == "image":
        if ext == "gif" and info["has_video"] and not info["is_image"]:
            fps = {"alta": 20, "media": 12, "baixa": 8}[q]
            width = {"alta": 640, "media": 480, "baixa": 320}[q]
            res = str(opts.get("resolution") or "orig")
            sc = f"scale=-2:{res}" if res.isdigit() else f"scale='min({width},iw)':-2"
            if not (end > start or info["duration"] is None) and (info["duration"] or 0) > 15:
                post = ["-t", "15"]  # gif longo demais: limita a 15 s
            vf = f"fps={fps},{sc}:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"
            return pre + ["-i", src] + post + ["-filter_complex", vf, "-loop", "0", dst]

        filters = []
        if ext == "ico":
            filters.append("scale='min(256,iw)':'min(256,ih)':force_original_aspect_ratio=decrease")
        res = str(opts.get("resolution") or "orig")
        if res.isdigit() and ext != "ico":
            filters.append(f"scale=-2:{res}")
        extra = []
        if ext in ("jpg", "jpeg"):
            extra = ["-q:v", {"alta": "2", "media": "4", "baixa": "8"}[q]]
            filters.append("format=yuvj444p")
        elif ext == "webp":
            extra = ["-quality", {"alta": "95", "media": "80", "baixa": "60"}[q]]

        if not info["has_video"] and info["has_audio"]:
            # audio -> imagem: desenha a forma de onda
            fc = "showwavespic=s=1600x400:colors=0x34BEED|0x1E8FD0"
            if filters:
                fc += "," + ",".join(filters)
            return pre + ["-i", src] + post + ["-filter_complex", fc, "-frames:v", "1"] + extra + [dst]

        if not info["is_image"] and start == 0 and (info["duration"] or 0) > 2:
            pre = ["-ss", "1"]  # evita frame preto inicial
        vf = ["-vf", ",".join(filters)] if filters else []
        return pre + ["-i", src] + vf + ["-frames:v", "1", "-update", "1"] + extra + [dst]

    # ------------------------------------------------ VIDEO
    if cat == "video":
        crf264 = {"alta": "18", "media": "23", "baixa": "28"}[q]
        abr = {"alta": "256k", "media": "160k", "baixa": "96k"}[q]
        if ext in ("webm",):
            v = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", {"alta": "24", "media": "32", "baixa": "40"}[q],
                 "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1"]
            a = ["-c:a", "libopus", "-b:a", abr]
        elif ext == "avi":
            v = ["-c:v", "mpeg4", "-q:v", {"alta": "2", "media": "4", "baixa": "7"}[q], "-vtag", "xvid"]
            a = ["-c:a", "libmp3lame", "-b:a", abr]
        elif ext == "wmv":
            v = ["-c:v", "wmv2", "-q:v", {"alta": "2", "media": "4", "baixa": "7"}[q]]
            a = ["-c:a", "wmav2", "-b:a", abr]
        elif ext in ("mpeg", "mpg", "vob"):
            v = ["-c:v", "mpeg2video", "-q:v", {"alta": "2", "media": "4", "baixa": "7"}[q]]
            a = ["-c:a", "mp2", "-b:a", "192k"]
        elif ext == "ogv":
            v = ["-c:v", "libtheora", "-q:v", {"alta": "9", "media": "7", "baixa": "5"}[q]]
            a = ["-c:a", "libvorbis", "-q:a", "5"]
        elif ext in ("mp4", "m4v", "mov", "mkv", "ts", "flv", "3gp", "3g2", "mts", "m2ts", "f4v"):
            v = ["-c:v", "libx264", "-preset", "veryfast", "-crf", crf264, "-pix_fmt", "yuv420p"]
            a = ["-c:a", "aac", "-b:a", abr]
            if ext in ("mp4", "m4v", "mov"):
                v += ["-movflags", "+faststart"]
            if ext == "3gp":
                a = ["-c:a", "aac", "-b:a", "96k", "-ac", "1"]
        else:
            v, a = [], []  # deixa o FFmpeg escolher

        sc = video_scale(opts)
        if info["is_image"]:
            secs = str(opts.get("image_seconds") or 5)
            return (["-loop", "1", "-i", src, "-t", secs, "-r", "30", "-vf", sc] + v + ["-an", dst])
        if not info["has_video"] and info["has_audio"]:
            h = int(opts.get("resolution")) if str(opts.get("resolution") or "").isdigit() else 720
            w = int(h * 16 / 9) // 2 * 2
            waves = f"showwaves=s={w}x{h}:mode=cline:rate=30:colors=0x34BEED,format=yuv420p[v]"
            if amode == "mix":
                fc = mix_graph(asel, "[am]") + ";[am]asplit[aw][aout];[aw]" + waves
                amap = ["-map", "[aout]"]
            else:
                t = asel[0] if amode in ("single", "separate") else 0
                fc = f"[0:a:{t}]" + waves
                amap = ["-map", f"0:a:{t}"]
            return pre + ["-i", src] + post + ["-filter_complex", fc, "-map", "[v]"] + amap + v + a + ["-shortest", dst]
        if not info["has_video"]:
            raise ValueError("Este arquivo não tem vídeo nem áudio reconhecível.")
        vf = ["-vf", sc] if sc and v else []
        if amode == "mix":
            amap = ["-filter_complex", mix_graph(asel), "-map", "[aout]"]
        elif amode in ("single", "separate"):
            amap = [x for t in asel for x in ("-map", f"0:a:{t}")]
        else:
            amap = ["-map", "0:a?"]  # padrão: mantém todas as faixas
        return pre + ["-i", src] + post + ["-map", "0:v:0"] + amap + vf + v + (a if info["has_audio"] else ["-an"]) + [dst]

    # ------------------------------------------------ QUALQUER OUTRO
    fmt = []
    mux = opts.get("muxer")
    if mux:
        fmt = ["-f", mux]
    return pre + ["-i", src] + post + fmt + [dst]


# ---------------------------------------------------------------- fila
JOBS = {}
JOB_ORDER = []
JOB_LOCK = threading.Lock()
QUEUE = []
QUEUE_CV = threading.Condition()


def unique_path(folder, stem, ext):
    p = Path(folder) / f"{stem}.{ext}"
    i = 1
    while p.exists():
        p = Path(folder) / f"{stem} ({i}).{ext}"
        i += 1
    return p


def worker():
    while True:
        with QUEUE_CV:
            while not QUEUE:
                QUEUE_CV.wait()
            jid = QUEUE.pop(0)
        job = JOBS.get(jid)
        if not job or job["status"] == "cancelado":
            continue
        run_job(job)


def is_uploaded(path):
    """True se o arquivo é uma cópia enviada pela janela (não sabemos onde está o original)."""
    try:
        return UPLOAD_DIR.resolve() in Path(path).resolve().parents
    except Exception:
        return False


# ---------------------------------------------------------------- arrastar e soltar (caminho real)
# A interface manda cada arquivo solto ao WebView2 com chrome.webview.postMessageWithAdditionalObjects
# ("FilesDropped"); o pywebview coloca (nome, caminho real) em _dnd_state["paths"]. Aqui só lemos de lá.


def _dnd_paths():
    try:
        from webview.dom import _dnd_state
        return _dnd_state["paths"]
    except Exception:
        return []


def take_dropped(names, wait=2.5):
    """Espera os caminhos reais dos itens soltos. Devolve (itens, nomes_sem_caminho)."""
    import urllib.parse
    names = list(names)
    found = {}
    deadline = time.time() + (wait if WINDOW is not None else 0)
    while True:
        paths = _dnd_paths()
        for entry in list(paths):
            n = urllib.parse.unquote(entry[0])
            if n in names and n not in found:
                found[n] = urllib.parse.unquote(entry[1])
                try:
                    paths.remove(entry)
                except ValueError:
                    pass
        if len(found) == len(set(names)) or time.time() >= deadline:
            break
        time.sleep(0.05)
    items = []
    for n, p in found.items():
        if os.path.isdir(p):
            items += scan_folder(p)
        else:
            info = probe(p)
            if info["ok"]:
                items.append({"path": p, "name": os.path.basename(p), "info": info})
    missing = [n for n in names if n not in found]
    return items, missing


def run_ffmpeg(job, args, dur):
    """Roda o FFmpeg atualizando o progresso. Retorna (código, últimas linhas de erro)."""
    cmd = [FFMPEG, "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats"] + args
    job["cmd"] = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    job["proc"] = proc
    err_lines = []
    t = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)
    t.start()
    for line in proc.stdout:
        k, _, v = line.strip().partition("=")
        if k == "out_time_us" and v.isdigit() and dur > 0:
            job["progress"] = min(0.99, int(v) / 1e6 / dur)
        elif k == "progress" and v == "end":
            job["progress"] = 1.0
    proc.wait()
    t.join(timeout=2)
    job.pop("proc", None)
    return proc.returncode, err_lines


def run_job(job):
    job["status"] = "convertendo"
    job["started"] = time.time()
    src = job["path"]
    ext = job["to"]
    opts = job["opts"]
    workdir = tempfile.mkdtemp(prefix="sabor_")
    try:
        info = probe(src)
        if not info["ok"]:
            raise ValueError("O FFmpeg não reconheceu este arquivo como mídia.")
        if CONFIG.get("save_mode") == "same" and not is_uploaded(src):
            outdir = Path(src).parent  # salva junto do arquivo original
        else:
            outdir = Path(CONFIG["outdir"])
            if job.get("subdir"):  # conversão de pasta: mantém a estrutura de subpastas
                outdir = outdir / job["subdir"]
        outdir.mkdir(parents=True, exist_ok=True)
        dst = unique_path(outdir, Path(job["name"]).stem, ext)

        thumb = None
        if opts.get("cover", True) and ext in COVER_EXTS and not opts.get("copy"):
            thumb = extract_thumb(src, info, opts, workdir)
        job["cover"] = bool(thumb)

        dur = info["duration"] or 0
        start = float(opts.get("start") or 0)
        end = float(opts.get("end") or 0)
        if end > start:
            dur = end - start
        elif start:
            dur = max(0.1, dur - start)
        if info["is_image"] and category_of(ext) == "video":
            dur = float(opts.get("image_seconds") or 5)
        if ext == "gif" and dur > 15 and not end:
            dur = 15
        job["duration"] = dur

        attempts = [thumb, None] if thumb else [None]
        for th in attempts:  # se a capa der problema, tenta de novo sem ela
            args = build_command(src, str(dst), ext, info, opts, thumb=th, workdir=workdir)
            code, err_lines = run_ffmpeg(job, args, dur)
            if job["status"] == "cancelado":
                try:
                    dst.unlink()
                except Exception:
                    pass
                return
            if code == 0 and dst.exists() and dst.stat().st_size > 0:
                job["cover"] = bool(th)
                break
            try:
                if dst.exists():
                    dst.unlink()
            except Exception:
                pass
        else:
            tail = [l.strip() for l in err_lines if l.strip()][-6:]
            msg = "\n".join(tail) or "Falha desconhecida"
            if "Unable to choose an output format" in msg or "Unable to find a suitable output format" in msg:
                msg = f"O FFmpeg não conhece o formato '.{ext}'. Escolha um formato da lista 'Todos'."
            raise RuntimeError(msg)
        job["progress"] = 1.0
        job["out"] = str(dst)
        job["size"] = dst.stat().st_size
        job["status"] = "pronto"
    except Exception as e:
        job["status"] = "erro"
        job["error"] = str(e)
    finally:
        job["ended"] = time.time()
        job.pop("proc", None)
        shutil.rmtree(workdir, ignore_errors=True)


def expand_tracks(item, to, opts):
    """Aplica a escolha de faixas do item. Áudio + 'separado' vira um arquivo por faixa."""
    audio = item.get("audio")
    if not audio:
        return [(item["name"], opts)]
    opts = dict(opts, audio=audio)
    if audio.get("mode") != "separate" or category_of(to) != "audio":
        return [(item["name"], opts)]
    info = probe(item["path"])
    mode, sel = audio_plan(info, opts)
    if mode != "separate":
        return [(item["name"], opts)]
    stem, ext = os.path.splitext(item["name"])
    out = []
    for t in sel:
        title = (info["audio_tracks"][t].get("title") or "").strip()
        title = re.sub(r'[\\/:*?"<>|]', "", title)[:40]
        name = f"{stem} - faixa {t + 1}" + (f" ({title})" if title else "") + ext
        out.append((name, dict(opts, audio={"mode": "single", "tracks": [t]})))
    return out


def add_job(path, name, to, opts, subdir=""):
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "path": path, "name": name, "to": to.lower().lstrip("."), "opts": opts or {},
           "subdir": subdir, "status": "na fila", "progress": 0.0, "out": None, "error": None,
           "created": time.time()}
    with JOB_LOCK:
        JOBS[jid] = job
        JOB_ORDER.append(jid)
    with QUEUE_CV:
        QUEUE.append(jid)
        QUEUE_CV.notify()
    return jid


def public_job(j):
    return {k: v for k, v in j.items() if k not in ("proc",)}


# ---------------------------------------------------------------- dialogos nativos
WINDOW = None  # janela pywebview (quando aberta)


def native_dialog(kind):
    """Abre o seletor de arquivos/pasta do Windows."""
    if WINDOW is not None:
        import webview
        try:
            if kind == "files":
                r = WINDOW.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True)
                return list(r or [])
            start_dir = CONFIG["outdir"] if kind == "folder" else ""
            r = WINDOW.create_file_dialog(webview.FileDialog.FOLDER, directory=start_dir)
            if isinstance(r, (list, tuple)):
                r = r[0] if r else None
            return r
        except Exception:
            return None
    if FROZEN:
        return None
    # modo navegador: tkinter em processo separado
    code = {
        "files": "import tkinter as t,tkinter.filedialog as f,json;r=t.Tk();r.withdraw();r.attributes('-topmost',1);"
                 "print(json.dumps(list(f.askopenfilenames(title='Escolha arquivos para converter'))))",
        "folder": "import tkinter as t,tkinter.filedialog as f,json;r=t.Tk();r.withdraw();r.attributes('-topmost',1);"
                  "print(json.dumps(f.askdirectory(title='Pasta onde salvar as conversões')))",
        "srcfolder": "import tkinter as t,tkinter.filedialog as f,json;r=t.Tk();r.withdraw();r.attributes('-topmost',1);"
                     "print(json.dumps(f.askdirectory(title='Escolha a pasta com os arquivos para converter')))",
    }[kind]
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[:-5] + ".exe"
    try:
        r = subprocess.run([exe, "-c", code], capture_output=True, text=True, timeout=600,
                           creationflags=NO_WINDOW)
        return json.loads(r.stdout.strip() or "null")
    except Exception:
        return None


# extensões de mídia procuradas ao converter uma pasta inteira
MEDIA_EXT = AUDIO_EXT | IMAGE_EXT | VIDEO_EXT | {
    "m4b", "wv", "ape", "tta", "dsf", "dff", "mpc", "ra", "rm", "rmvb", "divx", "ogm", "mp2v", "m2v",
    "heic", "avif", "jfif", "svg", "psd", "webm", "mkv", "weba", "aifc", "mod", "xm", "s3m", "it"}
MAX_FOLDER_FILES = 5000


def scan_folder(folder):
    """Procura arquivos de mídia na pasta e subpastas. Retorna itens prontos para a lista."""
    from concurrent.futures import ThreadPoolExecutor
    root = Path(folder)
    outdir = Path(CONFIG["outdir"]).resolve()
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        d = Path(dirpath)
        try:
            if d.resolve() == outdir or outdir in d.resolve().parents:
                dirnames[:] = []  # não reconverte a própria pasta de saída
                continue
        except OSError:
            pass
        dirnames[:] = [x for x in dirnames if not x.startswith(".")]
        for fn in sorted(filenames):
            if Path(fn).suffix.lower().lstrip(".") in MEDIA_EXT:
                found.append(d / fn)
                if len(found) >= MAX_FOLDER_FILES:
                    break
        if len(found) >= MAX_FOLDER_FILES:
            break

    def item(f):
        rel_parent = f.parent.relative_to(root)
        sub = Path(root.name) / rel_parent if str(rel_parent) != "." else Path(root.name)
        return {"path": str(f), "name": f.name, "subdir": str(sub), "info": probe(f)}

    with ThreadPoolExecutor(max_workers=8) as ex:
        items = list(ex.map(item, found))
    return [i for i in items if i["info"]["ok"]]


def safe_subdir(sub):
    parts = [x for x in Path(sub or "").parts if x not in ("..", ".") and not Path(x).anchor and ":" not in x]
    return str(Path(*parts)) if parts else ""


def open_in_explorer(path, select=False):
    path = str(path)
    if os.name == "nt":
        if select and os.path.exists(path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R" if select else "", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path) if select else path])


# ---------------------------------------------------------------- HTTP
LAST_PING = [time.time()]
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "application/javascript",
        ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".wav": "audio/wav"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p == "/api/ping":
            LAST_PING[0] = time.time()
            return self.send_json({"ok": True, "app": "sabor"})
        if p == "/api/info":
            return self.send_json({"ffmpeg": bool(FFMPEG), "outdir": CONFIG["outdir"], "formats": FORMATS,
                                   "save_mode": CONFIG.get("save_mode", "folder"), "native": WINDOW is not None,
                                   "muxers_ready": MUXERS_READY.is_set()})
        if p == "/api/muxers":
            MUXERS_READY.wait(timeout=60)
            return self.send_json(MUXERS)
        if p == "/api/jobs":
            with JOB_LOCK:
                return self.send_json([public_job(JOBS[i]) for i in JOB_ORDER])
        if p == "/api/download":
            jid = parse_qs(u.query).get("id", [""])[0]
            j = JOBS.get(jid)
            if not j or not j.get("out") or not os.path.exists(j["out"]):
                return self.send_json({"error": "não encontrado"}, 404)
            size = os.path.getsize(j["out"])
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{os.path.basename(j['out'])}")
            self.end_headers()
            with open(j["out"], "rb") as f:
                shutil.copyfileobj(f, self.wfile)
            return
        # arquivos estaticos
        rel = unquote(p).lstrip("/") or "index.html"
        ui = UI_DIR.resolve()
        f = (ui / rel).resolve()
        if ui not in f.parents or not f.is_file():
            self.send_response(404)
            self.end_headers()
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(f.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path
        if p == "/api/upload":
            name = os.path.basename(parse_qs(u.query).get("name", ["arquivo"])[0]) or "arquivo"
            n = int(self.headers.get("Content-Length") or 0)
            folder = UPLOAD_DIR / uuid.uuid4().hex[:8]
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / name
            with open(dest, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            return self.send_json({"path": str(dest), "name": name, "info": probe(dest)})
        if p == "/api/dropped":
            items, missing = take_dropped(self.read_json().get("names", []))
            return self.send_json({"items": items, "missing": missing})
        if p == "/api/settings":
            body = self.read_json()
            if body.get("save_mode") in ("folder", "same"):
                CONFIG["save_mode"] = body["save_mode"]
                save_config()
            return self.send_json({"outdir": CONFIG["outdir"], "save_mode": CONFIG["save_mode"]})
        if p == "/api/pickfolder":
            folder = native_dialog("srcfolder")
            if not folder:
                return self.send_json({"folder": None, "files": []})
            return self.send_json({"folder": folder, "files": scan_folder(folder)})
        if p == "/api/pick":
            files = native_dialog("files") or []
            return self.send_json([{"path": f, "name": os.path.basename(f), "info": probe(f)} for f in files])
        if p == "/api/convert":
            body = self.read_json()
            ids = []
            for item in body.get("items", []):
                for name, opts in expand_tracks(item, body["to"], body.get("opts") or {}):
                    ids.append(add_job(item["path"], name, body["to"], opts, safe_subdir(item.get("subdir"))))
            return self.send_json({"ids": ids})
        if p == "/api/cancel":
            jid = self.read_json().get("id")
            j = JOBS.get(jid)
            if j and j["status"] in ("na fila", "convertendo"):
                j["status"] = "cancelado"
                proc = j.get("proc")
                if proc:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            return self.send_json({"ok": True})
        if p == "/api/clear":
            with JOB_LOCK:
                for jid in list(JOB_ORDER):
                    if JOBS[jid]["status"] in ("pronto", "erro", "cancelado"):
                        JOB_ORDER.remove(jid)
                        JOBS.pop(jid, None)
            return self.send_json({"ok": True})
        if p == "/api/outdir":
            folder = native_dialog("folder")
            if folder:
                CONFIG["outdir"] = folder
                save_config()
            return self.send_json({"outdir": CONFIG["outdir"]})
        if p == "/api/open":
            body = self.read_json()
            j = JOBS.get(body.get("id") or "")
            try:
                if j and j.get("out"):
                    open_in_explorer(j["out"], select=True)
                else:
                    Path(CONFIG["outdir"]).mkdir(parents=True, exist_ok=True)
                    open_in_explorer(CONFIG["outdir"])
            except Exception as e:
                return self.send_json({"error": str(e)}, 500)
            return self.send_json({"ok": True})
        if p == "/api/quit":
            self.send_json({"ok": True})
            threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
            return
        self.send_json({"error": "rota desconhecida"}, 404)


def watchdog():
    """Fecha o servidor quando a janela do app é fechada (sem pings) e nada está convertendo."""
    while True:
        time.sleep(5)
        busy = any(j["status"] in ("na fila", "convertendo") for j in JOBS.values())
        if not busy and time.time() - LAST_PING[0] > 25:
            os._exit(0)


def open_window(url):
    """Abre a interface numa janela própria (modo app do Edge/Chrome), ou no navegador padrão."""
    candidates = []
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""),
                     os.environ.get("LOCALAPPDATA", "")):
            candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                           Path(base) / "Google/Chrome/Application/chrome.exe"]
    for c in candidates:
        if c.exists():
            prof = Path(tempfile.gettempdir()) / "sabor_convert_profile"
            subprocess.Popen([str(c), f"--app={url}", "--window-size=1280,800",
                              f"--user-data-dir={prof}", "--no-first-run",
                              "--autoplay-policy=no-user-gesture-required"])
            return
    webbrowser.open(url)


class AppServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def is_our_server(url):
    """Confere que quem responde na porta é mesmo o SABOR Convert."""
    import urllib.request
    try:
        with urllib.request.urlopen(url + "api/ping", timeout=3) as r:
            return json.loads(r.read()).get("app") == "sabor"
    except Exception:
        return False


def main():
    port = int(os.environ.get("SABOR_PORT", "0")) or 8765
    srv = None
    for p in range(port, port + 20):
        try:
            srv = AppServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if not srv:
        message_box("SABOR Convert", "Não consegui abrir uma porta local (8765–8784 estão em uso).")
        return
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=_load_muxers_bg, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"SABOR Convert rodando em {url}")
    if not FFMPEG:
        print("ATENÇÃO: FFmpeg não encontrado. Rode:  py -m pip install imageio-ffmpeg")
    if "--no-window" in sys.argv:
        srv.serve_forever()
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not is_our_server(url):
        message_box("SABOR Convert", f"Outro programa está respondendo em {url} e impede o SABOR Convert de abrir.\n"
                    "Feche esse programa (ou reinicie o PC) e tente de novo.")
        os._exit(1)
    if "--browser" not in sys.argv and webview2_installed():
        try:
            run_webview(url)
            return
        except Exception as e:
            print("pywebview falhou, usando o navegador:", e)
    elif "--browser" not in sys.argv:
        message_box("SABOR Convert",
                    "O componente Microsoft Edge WebView2 não está instalado, então o programa vai abrir "
                    "no navegador.\n\nPara usar a janela própria, instale o WebView2 Runtime "
                    "(a página da Microsoft vai abrir agora).")
        webbrowser.open("https://developer.microsoft.com/microsoft-edge/webview2/")
    threading.Thread(target=watchdog, daemon=True).start()
    open_window(url)
    while True:
        time.sleep(3600)


def webview2_installed():
    if os.name != "nt":
        return True
    import winreg
    guid = r"{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    keys = [(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{guid}")]
    for root, k in keys:
        try:
            with winreg.OpenKey(root, k) as h:
                v, _ = winreg.QueryValueEx(h, "pv")
                if v and v != "0.0.0.0":
                    return True
        except OSError:
            continue
    return False


def message_box(title, text):
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    else:
        print(text)


def kill_all_jobs():
    for j in JOBS.values():
        if j["status"] in ("na fila", "convertendo"):
            j["status"] = "cancelado"
            p = j.get("proc")
            if p:
                try:
                    p.kill()
                except Exception:
                    pass


def run_webview(url):
    """Abre a interface numa janela própria (pywebview + WebView2)."""
    global WINDOW
    import webview
    # permite tocar o som de abertura sem precisar clicar antes
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--autoplay-policy=no-user-gesture-required"
    WINDOW = webview.create_window("SABOR Convert", url, width=1280, height=800, min_size=(900, 600),
                                   background_color="#F4F4F4", text_select=False)

    def on_closing():
        busy = any(j["status"] in ("na fila", "convertendo") for j in JOBS.values())
        if busy:
            ok = WINDOW.create_confirmation_dialog(
                "Sair do SABOR Convert", "Ainda há conversões em andamento. Sair e cancelá-las?")
            if not ok:
                return False
        return True

    WINDOW.events.closing += on_closing

    # faz o WebView2/pywebview aceitar a mensagem "FilesDropped" (caminhos reais dos arquivos soltos)
    try:
        from webview.dom import _dnd_state
        _dnd_state["num_listeners"] = max(1, _dnd_state["num_listeners"])
    except Exception as e:
        print("drop nativo indisponível:", e)

    icon = RES_DIR / "icone.ico"
    webview.start(gui="edgechromium", private_mode=False, storage_path=str(DATA_DIR / "webview"),
                  icon=str(icon) if icon.exists() else None)
    kill_all_jobs()
    os._exit(0)


if __name__ == "__main__":
    main()
