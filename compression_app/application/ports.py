"""Interfaces implemented by infrastructure adapters."""

from collections.abc import Callable, Mapping
from typing import Protocol

from compression_app.domain import CompressionCandidate, CompressionOptions, MediaKind

Log = Callable[[str], None]
Decompressor = Callable[[bytes], bytes]


class CompressionEngine(Protocol):
    def create_candidates(
        self,
        path: str,
        kind: MediaKind,
        options: CompressionOptions,
        temp_dir: str,
        ratio: float,
        log: Log,
    ) -> list[CompressionCandidate]: ...

    def text_decompressors(self) -> Mapping[str, Decompressor]: ...


class BinaryArchive(Protocol):
    def pack(self, output_path: str, header: dict[str, object], payload_path: str) -> None: ...

    def unpack(
        self,
        path: str,
        log: Log,
        decompressors: Mapping[str, Decompressor],
    ) -> str: ...
