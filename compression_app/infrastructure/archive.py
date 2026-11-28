"""Binary archive adapter for the application's .bin format."""

import json
import os
import re
import shutil
import struct
from collections.abc import Mapping
from pathlib import Path

from compression_app.domain import MAGIC
from compression_app.application.ports import Decompressor, Log


class ArchiveFormatError(ValueError):
    """Raised when a .bin file is malformed or unsupported."""


def pack_bin(output_path: str, header: dict[str, object], payload_path: str) -> None:
    encoded_header = json.dumps(header, ensure_ascii=False).encode("utf-8")
    if len(encoded_header) > 0xFFFFFFFF:
        raise ValueError("L'en-tête du fichier .bin est trop volumineux.")
    with open(output_path, "wb") as output_file:
        output_file.write(MAGIC)
        output_file.write(struct.pack(">I", len(encoded_header)))
        output_file.write(encoded_header)
        with open(payload_path, "rb") as payload_file:
            shutil.copyfileobj(payload_file, output_file)


def unpack_bin(
    path: str,
    log: Log,
    decompressors: Mapping[str, Decompressor],
) -> str:
    with open(path, "rb") as fi:
        if fi.read(4) != MAGIC:
            raise ArchiveFormatError("Ce fichier n'est pas un .bin de ce programme.")
        header_length = fi.read(4)
        if len(header_length) != 4:
            raise ArchiveFormatError("En-tête .bin incomplet.")
        header_size = struct.unpack(">I", header_length)[0]
        encoded_header = fi.read(header_size)
        if len(encoded_header) != header_size:
            raise ArchiveFormatError("En-tête .bin incomplet.")
        try:
            header = json.loads(encoded_header.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ArchiveFormatError("L'en-tête .bin n'est pas un JSON valide.") from error
        if not isinstance(header, dict):
            raise ArchiveFormatError("L'en-tête .bin doit être un objet JSON.")

        required_fields = ("orig_name", "kind", "codec", "payload_ext")
        if any(not isinstance(header.get(field), str) for field in required_fields):
            raise ArchiveFormatError("L'en-tête .bin ne contient pas les champs requis.")

        folder = os.path.dirname(os.path.abspath(path))
        original_name = Path(header["orig_name"].replace("\\", "/")).name
        if not original_name:
            raise ArchiveFormatError("Nom d'origine invalide dans l'en-tête .bin.")
        stem, original_extension = os.path.splitext(original_name)
        codec = header["codec"]

        if header["kind"] == "texte":
            if codec not in decompressors:
                raise ArchiveFormatError(
                    f"Codec de décompression indisponible : {codec}."
                )
            payload = fi.read()
            decoded = decompressors[codec](payload)
            output_path = os.path.join(
                folder, stem + "_restaure" + original_extension
            )
            with open(output_path, "wb") as output_file:
                output_file.write(decoded)
            log(f"Restauré sans perte ({codec}) : {output_path}")
        else:
            payload_extension = header["payload_ext"]
            if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", payload_extension):
                raise ArchiveFormatError("Extension de payload invalide.")
            output_path = os.path.join(
                folder, stem + "_restaure" + payload_extension
            )
            with open(output_path, "wb") as output_file:
                shutil.copyfileobj(fi, output_file)
            log(f"Extrait ({codec}, format avec perte, lisible directement) : {output_path}")
    return output_path


class FileBinaryArchive:
    """Filesystem adapter for packing and restoring .bin archives."""

    def pack(
        self, output_path: str, header: dict[str, object], payload_path: str
    ) -> None:
        pack_bin(output_path, header, payload_path)

    def unpack(
        self,
        path: str,
        log: Log,
        decompressors: Mapping[str, Decompressor],
    ) -> str:
        return unpack_bin(path, log, decompressors)
