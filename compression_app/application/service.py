"""Application use cases for compression and restoration."""

import os
import tempfile
from typing import cast

from compression_app.application.ports import BinaryArchive, CompressionEngine, Log
from compression_app.domain import CompressionCandidate, CompressionOptions, MediaKind, detect_kind


class CompressionService:
    """Coordinates compression use cases without depending on concrete tools."""

    def __init__(self, engine: CompressionEngine, archive: BinaryArchive) -> None:
        self._engine = engine
        self._archive = archive

    def process_file(
        self,
        path: str,
        options: CompressionOptions,
        log: Log,
        out_path: str | None = None,
    ) -> tuple[int, int]:
        mode = options["mode"]
        if mode == "Auto":
            kind = detect_kind(path)
        elif mode in ("texte", "image", "audio", "vidéo"):
            kind = cast(MediaKind, mode)
        else:
            raise ValueError(f"Type de média non pris en charge : {mode}")

        percentage = options["ratio"]
        if not 0 < percentage <= 100:
            raise ValueError("Le taux cible doit être compris entre 0 et 100 %.")

        ratio = percentage / 100
        original_size = os.path.getsize(path)
        if original_size == 0:
            raise ValueError("Impossible de compresser un fichier vide.")

        adaptive_label = "adaptatif" if options["adaptive"] else "manuel"
        log(
            f"\n=== {os.path.basename(path)}  [{kind}]  "
            f"{original_size / 1024:.1f} Ko  ({adaptive_label}) ==="
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            candidates = self._engine.create_candidates(
                path, kind, options, temp_dir, ratio, log
            )
            if not candidates:
                raise RuntimeError(
                    "Aucun codec n'a fonctionné (vérifiez ffmpeg et les modules)."
                )

            accepted = [candidate for candidate in candidates if candidate["ok"]]
            best: CompressionCandidate = max(
                accepted or candidates, key=lambda candidate: candidate["key"]
            )

            output_path = os.path.abspath(out_path or path + ".bin")
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            header: dict[str, object] = {
                "v": 1,
                "orig_name": os.path.basename(path),
                "kind": kind,
                "codec": best["codec"],
                "payload_ext": best["ext"],
                "orig_size": original_size,
                "lossless": best["lossless"],
            }
            self._archive.pack(output_path, header, best["file"])

        total_size = os.path.getsize(output_path)
        log(f"-> MEILLEUR : {best['label']}  |  {output_path}")
        log(
            f"   .bin = {total_size / original_size * 100:.1f} % de l'original "
            f"(cible {percentage:.0f} % : "
            f"{'OK' if total_size <= ratio * original_size else 'NON ATTEINT'})"
        )

        if kind == "image":
            ssim = best["key"][0]
            log(
                f"   SSIM >= {options['ssim_min']} : "
                f"{'OK' if ssim >= options['ssim_min'] else 'NON'}"
            )
        elif kind == "audio":
            psnr = best["key"][0]
            log(
                f"   PSNR >= {options['psnr_min']:.0f} dB : "
                f"{'OK' if psnr >= options['psnr_min'] else 'NON (codec perceptuel)'}"
            )
        elif kind == "vidéo":
            ssim = best["ssim"] or 0.0
            log(
                f"   SSIM vidéo >= {options['ssim_min']} : "
                f"{'OK' if ssim >= options['ssim_min'] else 'NON'}  "
                f"(mesuré à {options['meas']})"
            )
            if ssim < options["ssim_min"]:
                log(
                    "   Pistes : cible 40-50 %, audio 48-64 kb/s, hauteur 480/360, "
                    "ou vérifier le test quasi sans perte."
                )
            audio_psnr = best["apsnr"]
            if audio_psnr is not None:
                log(
                    f"   PSNR audio >= {options['psnr_min']:.0f} dB : "
                    f"{'OK' if audio_psnr >= options['psnr_min'] else 'NON (codec perceptuel)'}"
                )

        return original_size, total_size

    def process_folder(
        self, folder: str, options: CompressionOptions, log: Log
    ) -> None:
        output_dir = os.path.join(folder, "compresse_bin")
        original_total = 0
        compressed_total = 0

        for root, directories, files in os.walk(folder):
            directories[:] = [
                name for name in directories if name != "compresse_bin"
            ]
            for name in files:
                if name.lower().endswith(".bin"):
                    continue
                path = os.path.join(root, name)
                relative_path = os.path.relpath(path, folder)
                output_path = os.path.join(output_dir, relative_path + ".bin")
                try:
                    original_size, compressed_size = self.process_file(
                        path, options, log, output_path
                    )
                except Exception as error:
                    log(f"ERREUR {name} : {error}")
                    continue
                original_total += original_size
                compressed_total += compressed_size

        if original_total:
            log(
                f"\n##### TOTAL dossier : {compressed_total / original_total * 100:.1f} % "
                f"de l'original ({original_total / 1e6:.2f} Mo -> "
                f"{compressed_total / 1e6:.2f} Mo) #####"
            )

    def unpack_file(self, path: str, log: Log) -> str:
        return self._archive.unpack(path, log, self._engine.text_decompressors())
