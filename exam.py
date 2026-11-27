#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Compresseur ADAPTATIF -> sortie .bin  (cible : 30 % de l'original)

  Texte / autres : xz, bzip2, Brotli, LZ4, 7-Zip
  Image          : AVIF, JPEG-XL, PNG-8
  Audio          : Opus, AC-3, WMA, DTS, AMR, FLAC
  Vidéo          : {H.265, AV1, AV1-AOM, VP9, VP8} x {hauteur source/1080/720/540/480} x {sans / débruitage temporel}
                   -> présélection rapide sur un extrait, puis encodage complet des 2 finalistes
                   -> SSIM/PSNR mesurés par ffmpeg (synchronisation par timestamps)

Dépendances :
    pip install numpy pillow scikit-image brotli lz4 pillow-jxl-plugin
    ffmpeg + ffprobe dans le PATH (libx265, libsvtav1, libaom-av1 recommandés) ; 7z optionnel
"""
import bz2
import json
import lzma
import math
import os
import queue
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image

try:
    from skimage.metrics import structural_similarity as sk_ssim
except Exception:
    sk_ssim = None
try:
    import brotli
except Exception:
    brotli = None
try:
    import lz4.frame as lz4f
except Exception:
    lz4f = None
try:
    import pillow_jxl  # noqa: F401
except Exception:
    pass

MAGIC = b"CMB1"
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".m4v", ".ts"}
AUDIO_EXT = {".wav", ".flac", ".mp3", ".aac", ".m4a", ".ogg", ".opus", ".wma", ".ac3", ".amr", ".aiff"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".avif", ".jxl"}

AUDIO_CODECS = {
    "Opus": ("libopus", ".opus", 6, 510, ["-ar", "48000"]),
    "AC-3": ("ac3", ".ac3", 32, 640, ["-ar", "48000", "-ac", "2"]),
    "WMA": ("wmav2", ".wma", 32, 320, ["-ar", "48000", "-ac", "2"]),
    "DTS": ("dca", ".dts", 256, 1509, ["-strict", "-2", "-ar", "48000", "-ac", "2"]),
    "AMR": ("libopencore_amrnb", ".amr", 12.2, 12.2, ["-ar", "8000", "-ac", "1"]),
}
VIDEO_CODECS = ["H.265", "AV1", "AV1-AOM", "VP9", "VP8"]
IMAGE_FORMATS = ["AVIF", "JPEG-XL", "PNG-8"]
IMG_EXT = {"AVIF": ".avif", "JPEG-XL": ".jxl", "PNG-8": ".png"}
MEAS = (640, 360)  # résolution de mesure vidéo (modifiable dans l'interface)

# Débruitage purement temporel (zéro flou spatial -> préserve le SSIM face à la source nette)
DN = {
    0: None,
    1: "hqdn3d=0:0:3:3",
    2: "atadenoise=0a=0.02:0b=0.04:1a=0.02:1b=0.04",
}
# aq-mode=2 aligné avec -tune ssim
X265_P = "aq-mode=2:bframes=4:rc-lookahead=30:ref=3"


# ------------------------------------------------------------------ métriques
def psnr_from_mse(mse, peak):
    return float("inf") if mse <= 0 else 10 * math.log10(peak ** 2 / mse)


def ssim_global(a, b, L=255.0):
    a = a.astype(np.float64).ravel()
    b = b.astype(np.float64).ravel()
    c1, c2 = (0.01 * L) ** 2, (0.03 * L) ** 2
    ma, mb = a.mean(), b.mean()
    cov = ((a - ma) * (b - mb)).mean()
    return ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma ** 2 + mb ** 2 + c1) * (a.var() + b.var() + c2))


def basic_stats(a, b, peak):
    d = a.astype(np.float64) - b.astype(np.float64)
    mse = float(np.mean(d ** 2))
    return float(np.mean(np.abs(d))), mse, psnr_from_mse(mse, peak)


def f(x, nd=3):
    return "inf" if x == float("inf") else f"{x:.{nd}f}"


# ------------------------------------------------------------------ ffmpeg
def run(cmd, cwd=None):
    p = subprocess.run(cmd, capture_output=True, cwd=cwd)
    if p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])}...\n{p.stderr.decode('utf-8', 'replace')[-1200:]}")
    return p


def probe_duration(path):
    p = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    return float(p.stdout.decode().strip())


def has_audio(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                        "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                       capture_output=True)
    return b"audio" in p.stdout


def decode_audio(path):
    p = run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"])
    return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float64) / 32768.0


def audio_stats(orig, comp):
    a, b = decode_audio(orig), decode_audio(comp)
    n = min(len(a), len(b))
    if n == 0:
        raise RuntimeError("Audio vide après décodage.")
    return basic_stats(a[:n], b[:n], 1.0)


_FPS_MODE = None


def passthrough_args():
    global _FPS_MODE
    if _FPS_MODE is None:
        try:
            h = subprocess.run(["ffmpeg", "-hide_banner", "-h", "full"], capture_output=True).stdout
            _FPS_MODE = b"-fps_mode" in h
        except Exception:
            _FPS_MODE = False
    return ["-fps_mode", "passthrough"] if _FPS_MODE else ["-vsync", "0"]


def probe_video(path):
    p = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,nb_frames,"
             "color_space,color_transfer,color_primaries,color_range:stream_side_data=rotation",
             "-of", "json", path])
    return json.loads(p.stdout.decode())["streams"][0]


def describe_video(s):
    rot = ""
    for sd in s.get("side_data_list", []):
        if "rotation" in sd:
            rot = f" rotation={sd['rotation']}"
    return (f"{s.get('codec_name')} {s.get('width')}x{s.get('height')} {s.get('pix_fmt')} "
            f"{s.get('r_frame_rate')} (moy {s.get('avg_frame_rate')}) transfert={s.get('color_transfer')} "
            f"plage={s.get('color_range')}{rot}")


def display_height(src):
    """Hauteur affichée (ffmpeg applique la rotation avant les filtres)."""
    h, w = int(src.get("height") or 0), int(src.get("width") or 0)
    for sd in src.get("side_data_list", []):
        if abs(int(sd.get("rotation", 0))) in (90, 270):
            return w
    return h


def ssim2(a, b):
    return sk_ssim(a, b, data_range=255) if sk_ssim else ssim_global(a, b)


def frames(path, maxframes=150, step=15):
    FW, FH = MEAS
    vf = f"scale={FW}:{FH},format=gray"
    if step > 1:
        vf = f"select='not(mod(n,{step}))'," + vf
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-an", "-vf", vf] + passthrough_args() + \
          ["-frames:v", str(maxframes), "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        while True:
            buf = p.stdout.read(FW * FH)
            if len(buf) < FW * FH:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(FH, FW)
    finally:
        p.kill()
        p.wait()


def diag_shift(orig, comp, log):
    a, b = list(frames(orig, 40, 1)), list(frames(comp, 40, 1))
    n = min(len(a), len(b))
    if n < 10:
        return
    res = {}
    for sh in range(-3, 4):
        v = [ssim2(a[i], b[i + sh]) for i in range(n) if 0 <= i + sh < n]
        if len(v) >= 5:
            res[sh] = float(np.mean(v))
    best = max(res, key=res.get)
    log("   Diagnostic alignement (SSIM par décalage) : " + ", ".join(f"{k:+d}:{v:.3f}" for k, v in res.items()))
    log("   -> " + ("images bien alignées." if best == 0 else f"DÉCALAGE de {best:+d} image(s) détecté."))


def video_metrics(orig, comp, ss=0.0, t=None):
    """SSIM + PSNR (luma) calculés par ffmpeg à la résolution MEAS, synchronisés par timestamps.
    ss/t : extrait de la source (secondes) ; comp est déjà l'extrait."""
    W, H = MEAS
    pre = (["-ss", f"{ss:.2f}"] if t else []) + (["-t", str(t)] if t else [])
    fc = (f"[0:v:0]scale={W}:{H}:flags=bicubic,format=gray,settb=AVTB,setpts=N/30/TB,split[a1][a2];"
          f"[1:v:0]scale={W}:{H}:flags=bicubic,format=gray,settb=AVTB,setpts=N/30/TB,split[b1][b2];"
          "[a1][b1]ssim[s];[a2][b2]psnr[p]")
    cmd = ["ffmpeg", "-hide_banner", "-v", "info"] + pre + ["-i", orig, "-i", comp,
           "-filter_complex", fc,
           "-map", "[s]", "-an", "-f", "null", "-",
           "-map", "[p]", "-an", "-f", "null", "-"]
    err = run(cmd).stderr.decode("utf-8", "replace")
    s = re.findall(r"SSIM Y:[0-9.]+ \([^)]*\) All:([0-9.]+)", err) or re.findall(r"All:([0-9.]+)", err)
    p = re.findall(r"average:([0-9.]+|inf)", err)
    if not s:
        raise RuntimeError("Mesure SSIM ffmpeg introuvable : " + err[-400:])
    ssim = float(s[-1])
    psnr = float(p[-1]) if p else 0.0
    return ssim, psnr


def sanity_check(path, log):
    """Encode 5 s quasi sans perte : le SSIM doit être ~0,98+. Sinon la MESURE est fausse."""
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "s.mkv")
        run(["ffmpeg", "-y", "-v", "error", "-t", "5", "-i", path, "-an", "-c:v", "libx265",
             "-crf", "14", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le"]
            + passthrough_args() + [out])
        ss, ps = video_metrics(path, out, 0, 5)
        a, b = list(frames(path, 40, 1)), list(frames(out, 40, 1))
        n = min(len(a), len(b))
        mine = float(np.mean([ssim2(a[i], b[i]) for i in range(n)])) if n else float("nan")
        log(f"  TEST QUASI SANS PERTE (5 s, CRF 14) : SSIM ffmpeg={ss:.4f} PSNR={ps:.1f} dB | SSIM par index={mine:.4f}")
        log("  -> attendu >= 0.98. Si c'est nettement plus bas, la mesure est fausse (rotation/HDR/VFR), pas le codec.")
        if mine < 0.9:
            try:
                diag_shift(path, out, log)
            except Exception as e:
                log(f"  (diag impossible : {e})")


def image_stats(orig, comp):
    a = np.asarray(Image.open(orig).convert("RGB"))
    im = Image.open(comp).convert("RGB")
    if im.size != (a.shape[1], a.shape[0]):
        im = im.resize((a.shape[1], a.shape[0]))
    b = np.asarray(im)
    mae, mse, ps = basic_stats(a, b, 255.0)
    ss = sk_ssim(a, b, channel_axis=2, data_range=255) if sk_ssim else ssim_global(a, b)
    return mae, mse, ps, float(ss)


# ------------------------------------------------------------------ 7-Zip
def find_7z():
    for n in ("7z", "7zz", "7za"):
        if shutil.which(n):
            return shutil.which(n)
    return None


def seven_compress(data):
    with tempfile.TemporaryDirectory() as td:
        src, arc = os.path.join(td, "in.bin"), os.path.join(td, "a.7z")
        open(src, "wb").write(data)
        run([find_7z(), "a", "-mx=9", "-m0=lzma2", arc, src])
        return open(arc, "rb").read()


def seven_decompress(data):
    with tempfile.TemporaryDirectory() as td:
        arc = os.path.join(td, "a.7z")
        open(arc, "wb").write(data)
        return run([find_7z(), "e", "-so", arc]).stdout


def text_algos():
    al = {"xz": (lambda d: lzma.compress(d, preset=9 | lzma.PRESET_EXTREME), lzma.decompress, ".xz"),
          "bzip2": (lambda d: bz2.compress(d, 9), bz2.decompress, ".bz2")}
    if brotli:
        al["Brotli"] = (lambda d: brotli.compress(d, quality=11, lgwin=24), brotli.decompress, ".br")
    if lz4f:
        al["LZ4"] = (lambda d: lz4f.compress(d, compression_level=16), lz4f.decompress, ".lz4")
    if find_7z():
        al["7-Zip"] = (seven_compress, seven_decompress, ".7z")
    return al


# ------------------------------------------------------------------ encodeurs
def clamp_kbps(codec, kbps):
    _, _, lo, hi, _ = AUDIO_CODECS[codec]
    return max(lo, min(hi, kbps))


def enc_text(path, name, ratio, td):
    data = open(path, "rb").read()
    comp_f, dec_f, ext = text_algos()[name]
    comp = comp_f(data)
    dec = dec_f(comp)
    a0 = np.frombuffer(data, dtype=np.uint8)
    a1 = np.frombuffer(dec, dtype=np.uint8)
    n = min(len(a0), len(a1))
    _, mse, ps = basic_stats(a0[:n], a1[:n], 255.0)
    ss = ssim_global(a0[:n], a1[:n])
    out = os.path.join(td, "t_" + name + ext)
    open(out, "wb").write(comp)
    ok = dec == data
    return dict(label=name, codec=name, file=out, ext=ext, size=len(comp),
                ok=ok and len(comp) <= ratio * len(data), lossless=ok, key=-len(comp),
                info=f"MSE={f(mse)} PSNR={f(ps, 1)} dB SSIM={f(ss, 4)} sans perte={'oui' if ok else 'NON'}")


def enc_image(path, fmt_name, ratio, td):
    size0 = os.path.getsize(path)
    img = Image.open(path).convert("RGB")
    out = os.path.join(td, "i_" + fmt_name.replace("-", "") + IMG_EXT[fmt_name])

    def save(q):
        if fmt_name == "PNG-8":
            img.quantize(256, dither=Image.FLOYDSTEINBERG).save(out, optimize=True)
        else:
            img.save(out, "AVIF" if fmt_name == "AVIF" else "JXL", quality=q)
        return os.path.getsize(out)

    q = 0
    if fmt_name == "PNG-8":
        save(0)
    else:
        lo, hi, best = 1, 100, None
        while lo <= hi:
            mid = (lo + hi) // 2
            if save(mid) <= size0 * ratio:
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        q = best or 1
        save(q)
    size1 = os.path.getsize(out)
    mae, mse, ps, ss = image_stats(path, out)
    return dict(label=fmt_name, codec=fmt_name, file=out, ext=IMG_EXT[fmt_name], size=size1,
                ok=size1 <= size0 * ratio, lossless=False, key=ss,
                info=f"q={q} MAE={f(mae)} MSE={f(mse)} PSNR={f(ps, 2)} dB SSIM={f(ss, 4)}")


def enc_audio(path, codec, ratio, td):
    size0 = os.path.getsize(path)
    dur = probe_duration(path)
    if codec == "FLAC":
        ext = ".flac"
        out = os.path.join(td, "a_FLAC.flac")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", path, "-vn", "-map", "0:a:0",
               "-c:a", "flac", "-compression_level", "8", out]
    else:
        enc, ext, _, _, extra = AUDIO_CODECS[codec]
        kbps = clamp_kbps(codec, size0 * 8 * ratio / dur / 1000 * 0.97)
        out = os.path.join(td, "a_" + codec.replace("-", "") + ext)
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", path, "-vn", "-map", "0:a:0",
               "-c:a", enc, "-b:a", f"{kbps}k"] + extra + [out]
    run(cmd)
    size1 = os.path.getsize(out)
    mae, mse, ps = audio_stats(path, out)
    return dict(label=codec, codec=codec, file=out, ext=ext, size=size1,
                ok=size1 <= size0 * ratio, lossless=False, key=ps,
                info=f"MAE={f(mae, 5)} MSE={f(mse, 8)} PSNR={f(ps, 2)} dB")


# ------------------------------------------------------------------ vidéo
def video_args(vcodec, vbps, twopass, pix, svt_full=True, fast=False):
    b = ["-b:v", str(int(vbps)), "-pix_fmt", pix]
    cpu = "1" if twopass else ("4" if fast else "2")
    if vcodec == "H.265":
        xp = [] if (twopass or fast) else ["-x265-params", X265_P]
        preset = "fast" if fast else ("medium" if twopass else "medium")
        return ["-c:v", "libx265", "-preset", preset, "-tune", "ssim"] + xp + b
    if vcodec == "AV1":
        sp = ["-svtav1-params", "tune=2:enable-tf=1:scd=1:enable-qm=1:qm-min=0:lookahead=120"] if svt_full else []
        return ["-c:v", "libsvtav1", "-preset", "8" if fast else "4", "-g", "240"] + sp + b
    if vcodec == "AV1-AOM":
        acpu = "6" if fast else "4"
        return ["-c:v", "libaom-av1", "-cpu-used", acpu, "-row-mt", "1",
                "-tiles", "2x2", "-tune", "ssim", "-lag-in-frames", "48"] + b
    if vcodec == "VP9":
        prof = ["-profile:v", "2"] if "10" in pix else []
        return ["-c:v", "libvpx-vp9", "-deadline", "good", "-cpu-used", cpu, "-row-mt", "1",
                "-auto-alt-ref", "1", "-lag-in-frames", "25", "-aq-mode", "0"] + prof + b
    return ["-c:v", "libvpx", "-deadline", "good", "-cpu-used", cpu,
            "-auto-alt-ref", "1", "-lag-in-frames", "25"] + b


def pass_args(vcodec, n):
    if vcodec == "H.265":
        return ["-x265-params", f"pass={n}:stats=x265_stats.log:{X265_P}"]
    return ["-pass", str(n), "-passlogfile", "vpx_stats"]


def color_args(src):
    out = []
    for key, opt in (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                     ("color_space", "-colorspace"), ("color_range", "-color_range")):
        v = src.get(key)
        if v and v not in ("unknown", "unspecified"):
            out += [opt, v]
    return out


def vlabel(g):
    return f"{g[0]}@{g[2] or 'src'}+dn{g[1]}"


def enc_video(path, vcodec, acodec, ratio, td, twopass=True, akbps=64, denoise=0,
              height=None, log=None, clip=0):
    """clip > 0 : encode seulement un extrait central de `clip` secondes, 1 passe, preset rapide
    (présélection). Le débit visé reste celui du fichier complet."""
    log = log or (lambda m: None)
    size0 = os.path.getsize(path)
    dur = probe_duration(path)
    audio = has_audio(path)
    src = probe_video(path)
    fast = bool(clip) and clip < dur
    t = clip if fast else None
    ss = max(0.0, (dur - clip) / 2) if fast else 0.0
    deff = t or dur
    size_ref = size0 * deff / dur
    target = ratio * size_ref

    if vcodec == "VP8" and "10" in (src.get("pix_fmt") or ""):
        raise RuntimeError("VP8 ne gère pas le 10 bits.")
    if vcodec == "VP8":
        pixlist = ["yuv420p"]
    elif (src.get("pix_fmt") or "").startswith("yuvj"):
        pixlist = ["yuv420p", "yuv420p10le"]
    else:
        pixlist = ["yuv420p10le", "yuv420p"]
    combos = [(p, s) for p in pixlist for s in ((True, False) if vcodec == "AV1" else (True,))]

    aargs, abps = [], 0
    if audio:
        enc, _, _, _, extra = AUDIO_CODECS[acodec]
        akb = clamp_kbps(acodec, akbps)
        abps = akb * 1000
        aargs = ["-map", "0:a:0", "-c:a", enc, "-b:a", f"{akb}k"] + extra

    tag = f"v_{vcodec.replace('.', '')}_{height or 'src'}_dn{denoise}_{acodec.replace('-', '')}{'_clip' if fast else ''}"
    out = os.path.join(td, tag + ".mkv")
    keep = os.path.join(td, tag + "_ok.mkv")
    two = twopass and not fast and vcodec != "AV1"

    chain = []
    dh = display_height(src)
    if height and dh and height < dh:
        chain.append(f"scale=-2:{height}:flags=lanczos")   # d'abord réduire, ensuite débruiter (plus rapide)
    if denoise:
        chain.append(DN[denoise])
    vf = ["-vf", ",".join(chain)] if chain else []
    inp = (["-ss", f"{ss:.2f}", "-t", str(t)] if fast else []) + ["-i", path]
    base = ["ffmpeg", "-y", "-v", "error"] + inp + ["-map", "0:v:0"] + vf + color_args(src) + passthrough_args()
    vbps = max(50_000, size_ref * 8 * ratio / deff * 0.97 - abps)

    chosen = []

    def encode(vb):
        err = None
        for pc in (chosen or combos):
            try:
                va = video_args(vcodec, vb, two, pc[0], pc[1], fast)
                if two:
                    run(base + va + pass_args(vcodec, 1) + ["-an", "-f", "null", os.devnull], cwd=td)
                    run(base + va + pass_args(vcodec, 2) + aargs + [out], cwd=td)
                else:
                    run(base + va + aargs + [out], cwd=td)
                if not chosen:
                    chosen.append(pc)
                return
            except RuntimeError as e:
                err = e
                if chosen:
                    break
        raise err

    have_ok = False
    for _ in range(2 if fast else 3):
        encode(vbps)
        r = os.path.getsize(out) / target
        if r <= 1.0:
            shutil.copy(out, keep)
            have_ok = True
        if 0.90 <= r <= 1.0:
            break
        vbps = max(50_000, vbps / r * 0.985)
    final = keep if have_ok else out
    size1 = os.path.getsize(final)
    if not fast:
        try:
            log("    source : " + describe_video(src))
            log("    sortie : " + describe_video(probe_video(final)) + f" [{chosen[0][0]}]")
        except Exception:
            pass
    ssim, psnr = video_metrics(path, final, ss, t)
    mse = 255.0 ** 2 / (10 ** (psnr / 10)) if psnr else float("nan")
    info = f"V: MSE={f(mse, 1)} PSNR={f(psnr, 2)} dB SSIM={f(ssim, 4)}"
    aps = 0.0
    if audio and not fast:
        amae, amse, aps = audio_stats(path, final)
        info += f" | A: MAE={f(amae, 5)} MSE={f(amse, 8)} PSNR={f(aps, 2)} dB"
    label = f"{vlabel((vcodec, denoise, height))}+{acodec if audio else 'sans audio'}"
    return dict(label=label, codec=f"{vcodec}+{acodec}", file=final, ext=".mkv", size=size1,
                ok=size1 <= target, lossless=False, key=(round(ssim, 4), aps), info=info,
                ssim=ssim, apsnr=aps if audio and not fast else None)


def video_search(path, o, ratio, td, log, size0):
    """Présélection rapide sur un extrait, puis encodage complet des 2 finalistes."""
    dur = probe_duration(path)
    ac, ak = o["acodec"], o["vakbps"]
    if o["adaptive"]:
        grid = [(v, dn, h) for v in ("H.265", "AV1") for h in (None, 1080, 720, 540, 480) for dn in (0, 1)]
    else:
        h = int(o["height"]) if str(o["height"]).isdigit() else None
        grid = [(o["vcodec"], int(o["denoise"]), h)]

    clip = int(o["clip"])
    finalists = grid
    if o["adaptive"] and clip > 0 and dur > clip * 1.5:
        log(f"  PRÉSÉLECTION : {len(grid)} combinaisons sur un extrait central de {clip} s (1 passe, rapide)")
        scr = []
        for g in grid:
            try:
                c = enc_video(path, g[0], ac, ratio, td, False, ak, g[1], g[2], log, clip=clip)
                scr.append((g, c))
                log(f"   {vlabel(g):22s} {'OK ' if c['ok'] else 'gros'} | {c['info']}")
                try:
                    os.remove(c["file"])
                except OSError:
                    pass
            except Exception as e:
                log(f"   {vlabel(g):22s} échec : {str(e).splitlines()[0][:140]}")
        if scr:
            pool = [x for x in scr if x[1]["ok"]] or scr
            pool.sort(key=lambda x: x[1]["ssim"], reverse=True)
            finalists = [g for g, _ in pool[:2]]
            log("  -> finalistes : " + ", ".join(vlabel(g) for g in finalists))

    log(f"  ENCODAGE COMPLET ({'2 passes' if o['twopass'] else '1 passe'}) :")
    cands = []
    for g in finalists:
        try:
            log(f"  test {vlabel(g)} ...")
            c = enc_video(path, g[0], ac, ratio, td, o["twopass"], ak, g[1], g[2], log)
            cands.append(c)
            log(f"  {vlabel(g):22s} {c['size'] / size0 * 100:6.1f} %  {'OK ' if c['ok'] else 'trop gros'} | {c['info']}")
        except Exception as e:
            log(f"  {vlabel(g):22s} échec : {str(e).splitlines()[0][:160]}")
    return cands


# ------------------------------------------------------------------ conteneur .bin
def pack_bin(out, header, payload_file):
    h = json.dumps(header, ensure_ascii=False).encode("utf-8")
    with open(out, "wb") as fo:
        fo.write(MAGIC)
        fo.write(struct.pack(">I", len(h)))
        fo.write(h)
        with open(payload_file, "rb") as p:
            shutil.copyfileobj(p, fo)


def unpack_bin(path, log):
    with open(path, "rb") as fi:
        if fi.read(4) != MAGIC:
            raise RuntimeError("Ce fichier n'est pas un .bin de ce programme.")
        n = struct.unpack(">I", fi.read(4))[0]
        h = json.loads(fi.read(n).decode("utf-8"))
        folder = os.path.dirname(os.path.abspath(path))
        stem, oext = os.path.splitext(h["orig_name"])
        if h["kind"] == "texte":
            payload = fi.read()
            dec = text_algos()[h["codec"]][1](payload)
            out = os.path.join(folder, stem + "_restaure" + oext)
            with open(out, "wb") as fo:
                fo.write(dec)
            log(f"Restauré sans perte ({h['codec']}) : {out}")
        else:
            out = os.path.join(folder, stem + "_restaure" + h["payload_ext"])
            with open(out, "wb") as fo:
                shutil.copyfileobj(fi, fo)
            log(f"Extrait ({h['codec']}, format avec perte, lisible directement) : {out}")


# ------------------------------------------------------------------ pipeline adaptatif
def detect_kind(path):
    e = os.path.splitext(path)[1].lower()
    if e in VIDEO_EXT:
        return "vidéo"
    if e in AUDIO_EXT:
        return "audio"
    if e in IMAGE_EXT:
        return "image"
    return "texte"


def run_candidates(names, mk, td, size0, log):
    cands = []
    for n in names:
        try:
            log(f"  test {n} ...")
            c = mk(n, td)
            cands.append(c)
            log(f"  {n:20s} {c['size'] / size0 * 100:6.1f} %  {'OK ' if c['ok'] else 'trop gros'} | {c['info']}")
        except Exception as e:
            log(f"  {n:20s} échec : {str(e).splitlines()[0][:160]}")
    return cands


def process_file(path, o, log, out_path=None):
    global MEAS
    MEAS = tuple(int(x) for x in o["meas"].split("x"))
    kind = o["mode"] if o["mode"] != "Auto" else detect_kind(path)
    ratio = o["ratio"] / 100
    size0 = os.path.getsize(path)
    adaptive = o["adaptive"]
    log(f"\n=== {os.path.basename(path)}  [{kind}]  {size0 / 1024:.1f} Ko  "
        f"({'adaptatif' if adaptive else 'manuel'}) ===")

    names = mk = None
    if kind == "texte":
        avail = list(text_algos())
        names = avail if adaptive or o["tcodec"] not in avail else [o["tcodec"]]
        mk = lambda n, td: enc_text(path, n, ratio, td)
    elif kind == "image":
        names = IMAGE_FORMATS if adaptive else [o["icodec"]]
        mk = lambda n, td: enc_image(path, n, ratio, td)
    elif kind == "audio":
        names = list(AUDIO_CODECS) + ["FLAC"] if adaptive else [o["acodec"]]
        mk = lambda n, td: enc_audio(path, n, ratio, td)
    else:
        try:
            d = probe_duration(path)
            log(f"  débit source ~{size0 * 8 / d / 1000:.0f} kb/s -> cible ~{size0 * 8 * ratio / d / 1000:.0f} kb/s "
                f"(audio {o['vakbps']:.0f} kb/s inclus) | mesure {MEAS[0]}x{MEAS[1]}")
        except Exception:
            pass

    with tempfile.TemporaryDirectory() as td:
        if kind == "vidéo":
            if o["sanity"]:
                try:
                    sanity_check(path, log)
                except Exception as e:
                    log(f"  sanity_check échoué : {str(e).splitlines()[0][:200]}")
            cands = video_search(path, o, ratio, td, log, size0)
        else:
            cands = run_candidates(names, mk, td, size0, log)
        if not cands:
            raise RuntimeError("Aucun codec n'a fonctionné (vérifiez ffmpeg et les modules).")
        good = [c for c in cands if c["ok"]] or cands
        best = max(good, key=lambda c: c["key"])

        out = os.path.abspath(out_path or path + ".bin")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        header = dict(v=1, orig_name=os.path.basename(path), kind=kind, codec=best["codec"],
                      payload_ext=best["ext"], orig_size=size0, lossless=best.get("lossless", False))
        pack_bin(out, header, best["file"])

    total = os.path.getsize(out)
    log(f"-> MEILLEUR : {best['label']}  |  {out}")
    log(f"   .bin = {total / size0 * 100:.1f} % de l'original "
        f"(cible {o['ratio']:.0f} % : {'OK' if total <= ratio * size0 else 'NON ATTEINT'})")
    if kind == "image":
        log(f"   SSIM >= {o['ssim_min']} : {'OK' if best['key'] >= o['ssim_min'] else 'NON'}")
    if kind == "audio":
        log(f"   PSNR >= {o['psnr_min']:.0f} dB : "
            f"{'OK' if best['key'] >= o['psnr_min'] else 'NON (codec perceptuel)'}")
    if kind == "vidéo":
        okv = best["ssim"] >= o["ssim_min"]
        log(f"   SSIM vidéo >= {o['ssim_min']} : {'OK' if okv else 'NON'}  (mesuré à {MEAS[0]}x{MEAS[1]})")
        if not okv:
            log("   Pistes : cible 40-50 %, audio 48-64 kb/s, hauteur 480/360, ou vérifier le test quasi sans perte.")
        if best["apsnr"] is not None:
            log(f"   PSNR audio >= {o['psnr_min']:.0f} dB : "
                f"{'OK' if best['apsnr'] >= o['psnr_min'] else 'NON (codec perceptuel)'}")
    return size0, total


def process_folder(folder, o, log):
    outdir = os.path.join(folder, "compresse_bin")
    t0 = t1 = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != "compresse_bin"]
        for name in files:
            if name.lower().endswith(".bin"):
                continue
            p = os.path.join(root, name)
            rel = os.path.relpath(p, folder)
            try:
                a, b = process_file(p, o, log, os.path.join(outdir, rel + ".bin"))
                t0 += a
                t1 += b
            except Exception as e:
                log(f"ERREUR {name} : {e}")
    if t0:
        log(f"\n##### TOTAL dossier : {t1 / t0 * 100:.1f} % de l'original "
            f"({t0 / 1e6:.2f} Mo -> {t1 / 1e6:.2f} Mo) #####")


# ------------------------------------------------------------------ interface
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Compresseur adaptatif -> .bin")
        self.geometry("920x700")
        self.q = queue.Queue()

        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        self.path = tk.StringVar()
        ttk.Label(top, text="Fichier / dossier :").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.path, width=62).grid(row=0, column=1, padx=5)
        ttk.Button(top, text="Fichier...", command=self.pick_file).grid(row=0, column=2, padx=2)
        ttk.Button(top, text="Dossier...", command=self.pick_dir).grid(row=0, column=3, padx=2)

        o = ttk.LabelFrame(self, text="Options", padding=10)
        o.pack(fill="x", padx=10)
        self.mode = tk.StringVar(value="Auto")
        self.adaptive = tk.BooleanVar(value=True)
        self.tcodec = tk.StringVar(value="xz")
        self.icodec = tk.StringVar(value="AVIF")
        self.acodec = tk.StringVar(value="Opus")
        self.vcodec = tk.StringVar(value="H.265")
        self.ratio = tk.DoubleVar(value=30)
        self.psnr_min = tk.DoubleVar(value=35)
        self.ssim_min = tk.DoubleVar(value=0.95)
        self.meas = tk.StringVar(value="640x360")
        self.twopass = tk.BooleanVar(value=True)
        self.vakbps = tk.DoubleVar(value=64)
        self.denoise = tk.IntVar(value=0)
        self.height = tk.StringVar(value="source")
        self.clip = tk.IntVar(value=10)
        self.sanity = tk.BooleanVar(value=True)

        def combo(r, c, label, var, values):
            ttk.Label(o, text=label).grid(row=r, column=c, sticky="w", padx=4, pady=3)
            ttk.Combobox(o, textvariable=var, values=values, state="readonly", width=12).grid(row=r, column=c + 1, padx=4)

        def spin(r, c, label, var, a, b, s):
            ttk.Label(o, text=label).grid(row=r, column=c, sticky="w", padx=4, pady=3)
            ttk.Spinbox(o, textvariable=var, from_=a, to=b, increment=s, width=8).grid(row=r, column=c + 1, padx=4)

        combo(0, 0, "Type :", self.mode, ["Auto", "texte", "image", "audio", "vidéo"])
        ttk.Checkbutton(o, text="Adaptatif (tester toutes les combinaisons)",
                        variable=self.adaptive).grid(row=0, column=2, columnspan=3, sticky="w", padx=8)
        combo(1, 0, "Texte :", self.tcodec, ["xz", "bzip2", "Brotli", "LZ4", "7-Zip"])
        combo(1, 2, "Image :", self.icodec, IMAGE_FORMATS)
        combo(1, 4, "Audio :", self.acodec, list(AUDIO_CODECS))
        combo(2, 0, "Vidéo :", self.vcodec, list(VIDEO_CODECS))
        spin(2, 2, "Cible (% orig.) :", self.ratio, 5, 95, 1)
        combo(2, 4, "Hauteur (manuel) :", self.height, ["source", "1080", "720", "540", "480", "360"])
        spin(3, 0, "PSNR audio min :", self.psnr_min, 10, 80, 1)
        spin(3, 2, "SSIM min :", self.ssim_min, 0.5, 1.0, 0.01)
        spin(3, 4, "Débruitage 0-2 (manuel) :", self.denoise, 0, 2, 1)
        combo(4, 0, "Mesure vidéo :", self.meas, ["320x240", "640x360", "1280x720"])
        spin(4, 2, "Audio vidéo (kb/s) :", self.vakbps, 24, 256, 8)
        spin(4, 4, "Extrait présélection (s) :", self.clip, 0, 60, 5)
        ttk.Checkbutton(o, text="Vidéo 2 passes (finalistes)",
                        variable=self.twopass).grid(row=5, column=0, columnspan=2, sticky="w", padx=4)
        ttk.Checkbutton(o, text="Test de mesure (5 s quasi sans perte)",
                        variable=self.sanity).grid(row=5, column=2, columnspan=3, sticky="w", padx=4)

        b = ttk.Frame(self, padding=10)
        b.pack(fill="x")
        self.b1 = ttk.Button(b, text="Compresser -> .bin", command=self.start)
        self.b1.pack(side="left")
        self.b2 = ttk.Button(b, text="Décompresser un .bin...", command=self.start_unpack)
        self.b2.pack(side="left", padx=8)
        self.bar = ttk.Progressbar(b, mode="indeterminate", length=220)
        self.bar.pack(side="left", padx=10)

        self.txt = tk.Text(self, wrap="word", font=("Consolas", 10))
        self.txt.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.after(100, self.poll)

    def pick_file(self):
        p = filedialog.askopenfilename()
        if p:
            self.path.set(p)

    def pick_dir(self):
        p = filedialog.askdirectory()
        if p:
            self.path.set(p)

    def opts(self):
        return dict(mode=self.mode.get(), adaptive=self.adaptive.get(), tcodec=self.tcodec.get(),
                    icodec=self.icodec.get(), acodec=self.acodec.get(), vcodec=self.vcodec.get(),
                    ratio=self.ratio.get(), psnr_min=self.psnr_min.get(), ssim_min=self.ssim_min.get(),
                    meas=self.meas.get(), twopass=self.twopass.get(), vakbps=self.vakbps.get(),
                    denoise=self.denoise.get(), height=self.height.get(), clip=self.clip.get(),
                    sanity=self.sanity.get())

    def log(self, m):
        self.q.put(m)

    def poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m == "__DONE__":
                    self.bar.stop()
                    self.b1.config(state="normal")
                    self.b2.config(state="normal")
                else:
                    self.txt.insert("end", m + "\n")
                    self.txt.see("end")
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def busy(self, target, *args):
        self.b1.config(state="disabled")
        self.b2.config(state="disabled")
        self.bar.start(12)

        def w():
            try:
                target(*args)
            except Exception as e:
                self.log(f"ERREUR : {e}")
            finally:
                self.log("__DONE__")
        threading.Thread(target=w, daemon=True).start()

    def start(self):
        p = self.path.get()
        if not os.path.exists(p):
            messagebox.showwarning("Chemin", "Choisissez un fichier ou un dossier valide.")
            return
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.log("Attention : ffmpeg/ffprobe introuvables, audio et vidéo échoueront.")
        o = self.opts()
        if os.path.isdir(p):
            self.busy(process_folder, p, o, self.log)
        else:
            self.busy(process_file, p, o, self.log)

    def start_unpack(self):
        p = filedialog.askopenfilename(filetypes=[("Fichiers .bin", "*.bin")])
        if p:
            self.busy(unpack_bin, p, self.log)


if __name__ == "__main__":
    App().mainloop()
