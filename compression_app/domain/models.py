"""Stable data contracts and media classification rules."""

from os.path import splitext
from typing import Literal, TypedDict

MAGIC = b"CMB1"

VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".m4v", ".ts"}
AUDIO_EXT = {
    ".wav", ".flac", ".mp3", ".aac", ".m4a", ".ogg", ".opus", ".wma", ".ac3", ".amr", ".aiff"
}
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
MEASUREMENT_SIZE = (640, 360)

DN = {
    0: None,
    1: "hqdn3d=0:0:3:3",
    2: "atadenoise=0a=0.02:0b=0.04:1a=0.02:1b=0.04",
}
X265_P = "aq-mode=2:bframes=4:rc-lookahead=30:ref=3"

MediaKind = Literal["texte", "image", "audio", "vidéo"]
CompressionScore = tuple[float, float]


class CompressionOptions(TypedDict):
    mode: str
    adaptive: bool
    tcodec: str
    icodec: str
    acodec: str
    vcodec: str
    ratio: float
    psnr_min: float
    ssim_min: float
    meas: str
    twopass: bool
    vakbps: float
    denoise: int
    height: str
    clip: int
    sanity: bool


class CompressionCandidate(TypedDict):
    label: str
    codec: str
    file: str
    ext: str
    size: int
    ok: bool
    lossless: bool
    key: CompressionScore
    info: str
    ssim: float | None
    apsnr: float | None


def detect_kind(path: str) -> MediaKind:
    extension = splitext(path)[1].lower()
    if extension in VIDEO_EXT:
        return "vidéo"
    if extension in AUDIO_EXT:
        return "audio"
    if extension in IMAGE_EXT:
        return "image"
    return "texte"


def parse_measurement_size(value: str) -> tuple[int, int]:
    try:
        width_text, height_text = value.lower().split("x", maxsplit=1)
        width, height = int(width_text), int(height_text)
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("La résolution de mesure doit être au format largeur x hauteur.") from error
    if width <= 0 or height <= 0:
        raise ValueError("La largeur et la hauteur de mesure doivent être positives.")
    return width, height
