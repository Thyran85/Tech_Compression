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
import re
import shutil
import struct
import subprocess
import tempfile

import numpy as np
from PIL import Image
import pillow_jxl  # noqa: F401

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
from compression_app.domain import (
    AUDIO_CODECS,
    DN,
    IMAGE_FORMATS,
    IMG_EXT,
    MEASUREMENT_SIZE,
    CompressionCandidate,
    CompressionOptions,
    MediaKind,
    parse_measurement_size,
    X265_P,
)
from compression_app.application.ports import Decompressor, Log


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


def frames(path, maxframes=150, step=15, measurement_size=MEASUREMENT_SIZE):
    FW, FH = measurement_size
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


def diag_shift(orig, comp, log, measurement_size=MEASUREMENT_SIZE):
    a = list(frames(orig, 40, 1, measurement_size))
    b = list(frames(comp, 40, 1, measurement_size))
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


def video_metrics(orig, comp, ss=0.0, t=None, measurement_size=MEASUREMENT_SIZE):
    """SSIM + PSNR (luma) calculés par ffmpeg à la résolution choisie, synchronisés par timestamps.
    ss/t : extrait de la source (secondes) ; comp est déjà l'extrait."""
    W, H = measurement_size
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


def sanity_check(path, log, measurement_size=MEASUREMENT_SIZE):
    """Encode 5 s quasi sans perte : le SSIM doit être ~0,98+. Sinon la MESURE est fausse."""
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "s.mkv")
        run(["ffmpeg", "-y", "-v", "error", "-t", "5", "-i", path, "-an", "-c:v", "libx265",
             "-crf", "14", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le"]
            + passthrough_args() + [out])
        ss, ps = video_metrics(path, out, 0, 5, measurement_size)
        a = list(frames(path, 40, 1, measurement_size))
        b = list(frames(out, 40, 1, measurement_size))
        n = min(len(a), len(b))
        mine = float(np.mean([ssim2(a[i], b[i]) for i in range(n)])) if n else float("nan")
        log(f"  TEST QUASI SANS PERTE (5 s, CRF 14) : SSIM ffmpeg={ss:.4f} PSNR={ps:.1f} dB | SSIM par index={mine:.4f}")
        log("  -> attendu >= 0.98. Si c'est nettement plus bas, la mesure est fausse (rotation/HDR/VFR), pas le codec.")
        if mine < 0.9:
            try:
                diag_shift(path, out, log, measurement_size)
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
                ok=ok and len(comp) <= ratio * len(data), lossless=ok, key=(-len(comp), 0.0),
                info=f"MSE={f(mse)} PSNR={f(ps, 1)} dB SSIM={f(ss, 4)} sans perte={'oui' if ok else 'NON'}",
                ssim=None, apsnr=None)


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
                ok=size1 <= size0 * ratio, lossless=False, key=(ss, 0.0),
                info=f"q={q} MAE={f(mae)} MSE={f(mse)} PSNR={f(ps, 2)} dB SSIM={f(ss, 4)}",
                ssim=ss, apsnr=None)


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
                ok=size1 <= size0 * ratio, lossless=False, key=(ps, 0.0),
                info=f"MAE={f(mae, 5)} MSE={f(mse, 8)} PSNR={f(ps, 2)} dB",
                ssim=None, apsnr=None)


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
              height=None, log=None, clip=0, measurement_size=MEASUREMENT_SIZE):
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
    ssim, psnr = video_metrics(path, final, ss, t, measurement_size)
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


def video_search(path, o, ratio, td, log, size0, measurement_size=MEASUREMENT_SIZE):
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
                c = enc_video(
                    path, g[0], ac, ratio, td, False, ak, g[1], g[2], log,
                    clip=clip, measurement_size=measurement_size,
                )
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
            c = enc_video(
                path, g[0], ac, ratio, td, o["twopass"], ak, g[1], g[2], log,
                measurement_size=measurement_size,
            )
            cands.append(c)
            log(f"  {vlabel(g):22s} {c['size'] / size0 * 100:6.1f} %  {'OK ' if c['ok'] else 'trop gros'} | {c['info']}")
        except Exception as e:
            log(f"  {vlabel(g):22s} échec : {str(e).splitlines()[0][:160]}")
    return cands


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


_FPS_MODE = None


class FFmpegEngine:
    """Infrastructure adapter for media encoders and external tools."""

    def create_candidates(
        self,
        path: str,
        kind: MediaKind,
        options: CompressionOptions,
        temp_dir: str,
        ratio: float,
        log: Log,
    ) -> list[CompressionCandidate]:
        size0 = os.path.getsize(path)
        if kind == "texte":
            available = list(text_algos())
            names = (
                available
                if options["adaptive"] or options["tcodec"] not in available
                else [options["tcodec"]]
            )
            make_candidate = lambda name, directory: enc_text(path, name, ratio, directory)
        elif kind == "image":
            names = IMAGE_FORMATS if options["adaptive"] else [options["icodec"]]
            make_candidate = lambda name, directory: enc_image(path, name, ratio, directory)
        elif kind == "audio":
            names = list(AUDIO_CODECS) + ["FLAC"] if options["adaptive"] else [options["acodec"]]
            make_candidate = lambda name, directory: enc_audio(path, name, ratio, directory)
        elif kind == "vidéo":
            measurement_size = parse_measurement_size(options["meas"])
            try:
                duration = probe_duration(path)
                log(
                    f"  débit source ~{size0 * 8 / duration / 1000:.0f} kb/s -> "
                    f"cible ~{size0 * 8 * ratio / duration / 1000:.0f} kb/s "
                    f"(audio {options['vakbps']:.0f} kb/s inclus) | "
                    f"mesure {measurement_size[0]}x{measurement_size[1]}"
                )
            except Exception:
                pass
            if options["sanity"]:
                try:
                    sanity_check(path, log, measurement_size)
                except Exception as error:
                    log(f"  sanity_check échoué : {str(error).splitlines()[0][:200]}")
            return video_search(
                path, options, ratio, temp_dir, log, size0, measurement_size
            )
        else:
            raise ValueError(f"Type de média non pris en charge : {kind}")

        return run_candidates(names, make_candidate, temp_dir, size0, log)

    def text_decompressors(self) -> dict[str, Decompressor]:
        return {name: algorithm[1] for name, algorithm in text_algos().items()}
