"""Composition root for wiring application use cases to infrastructure."""

from compression_app.application.service import CompressionService
from compression_app.infrastructure.archive import FileBinaryArchive
from compression_app.infrastructure.media_engine import FFmpegEngine


def create_service() -> CompressionService:
    return CompressionService(FFmpegEngine(), FileBinaryArchive())


def main() -> None:
    from compression_app.presentation.gui import App

    App(create_service()).mainloop()
