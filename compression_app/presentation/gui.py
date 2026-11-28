"""Tkinter presentation layer."""

import os
import queue
import shutil
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import filedialog, messagebox, ttk

from compression_app.application.service import CompressionService
from compression_app.domain import AUDIO_CODECS, IMAGE_FORMATS, VIDEO_CODECS, CompressionOptions

BACKGROUND = "#f3f5fa"
SURFACE = "#ffffff"
TEXT = "#182230"
MUTED = "#667085"
ACCENT = "#4f46e5"
ACCENT_DARK = "#4338ca"
BORDER = "#dfe4ec"


class App(tk.Tk):
    """Desktop interface for the compression application."""

    def __init__(self, service: CompressionService) -> None:
        super().__init__()
        self.title("ThyranCompress")
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        window_width = min(1120, max(720, screen_width - 60))
        window_height = min(920, max(540, screen_height - 100))
        self.geometry(f"{window_width}x{window_height}")
        self.minsize(720, 540)
        self.configure(background=BACKGROUND)

        self.q: queue.Queue[str] = queue.Queue()
        self.service = service
        self._configure_styles()
        self._create_variables()
        self._build_interface()
        self.path.trace_add("write", self._update_selection_summary)
        self.after(100, self.poll)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure("TFrame", background=BACKGROUND)
        style.configure("Surface.TFrame", background=SURFACE)
        style.configure(
            "TLabel",
            background=BACKGROUND,
            foreground=TEXT,
            font=("TkDefaultFont", 10),
        )
        style.configure(
            "Surface.TLabel",
            background=SURFACE,
            foreground=TEXT,
            font=("TkDefaultFont", 10),
        )
        style.configure(
            "Muted.TLabel",
            background=BACKGROUND,
            foreground=MUTED,
            font=("TkDefaultFont", 9),
        )
        style.configure(
            "SurfaceMuted.TLabel",
            background=SURFACE,
            foreground=MUTED,
            font=("TkDefaultFont", 9),
        )
        style.configure(
            "Brand.TLabel",
            background=BACKGROUND,
            foreground=TEXT,
            font=("TkDefaultFont", 22, "bold"),
        )
        style.configure(
            "Logo.TLabel",
            background=ACCENT,
            foreground="#ffffff",
            font=("TkDefaultFont", 13, "bold"),
            padding=(11, 8),
        )
        style.configure(
            "Section.TLabelframe",
            background=SURFACE,
            bordercolor=BORDER,
            relief="solid",
            borderwidth=1,
            padding=14,
        )
        style.configure(
            "Section.TLabelframe.Label",
            background=SURFACE,
            foreground=TEXT,
            font=("TkDefaultFont", 10, "bold"),
        )
        style.configure(
            "TButton",
            padding=(11, 7),
            font=("TkDefaultFont", 10),
        )
        style.configure(
            "Primary.TButton",
            background=ACCENT,
            foreground="#ffffff",
            padding=(15, 9),
            font=("TkDefaultFont", 10, "bold"),
            borderwidth=0,
        )
        style.map(
            "Primary.TButton",
            background=[("active", ACCENT_DARK), ("disabled", "#a5a9c8")],
            foreground=[("disabled", "#f7f7fb")],
        )
        style.configure(
            "TCheckbutton",
            background=SURFACE,
            foreground=TEXT,
            font=("TkDefaultFont", 10),
        )
        style.map("TCheckbutton", background=[("active", SURFACE)])
        style.configure(
            "TCombobox",
            padding=5,
            fieldbackground=SURFACE,
            background=SURFACE,
        )
        style.configure("TSpinbox", padding=5, fieldbackground=SURFACE)
        style.configure(
            "Horizontal.TProgressbar",
            troughcolor="#e8eaf2",
            background=ACCENT,
            bordercolor="#e8eaf2",
            lightcolor=ACCENT,
            darkcolor=ACCENT,
        )
        style.configure(
            "TNotebook",
            background=BACKGROUND,
            borderwidth=0,
            tabmargins=(0, 0, 0, 0),
        )
        style.configure(
            "TNotebook.Tab",
            background="#e8eaf2",
            foreground=MUTED,
            padding=(16, 8),
            font=("TkDefaultFont", 10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", SURFACE), ("active", "#f8f9fc")],
            foreground=[("selected", ACCENT), ("active", TEXT)],
        )

    def _create_variables(self) -> None:
        self.path = tk.StringVar()
        self.selection_summary = tk.StringVar(value="Choisis un fichier ou un dossier à traiter.")
        self.status = tk.StringVar(value="Prêt")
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

    def _build_interface(self) -> None:
        page = ttk.Frame(self)
        page.pack(fill="both", expand=True)

        self._main_canvas = tk.Canvas(
            page,
            background=BACKGROUND,
            borderwidth=0,
            highlightthickness=0,
        )
        self._main_canvas.pack(side="left", fill="both", expand=True)
        self._page_scrollbar = ttk.Scrollbar(
            page, orient="vertical", command=self._main_canvas.yview
        )
        self._page_scrollbar.pack(side="right", fill="y")
        self._main_canvas.configure(yscrollcommand=self._page_scrollbar.set)

        content = ttk.Frame(self._main_canvas, padding=(22, 18))
        self._content_window = self._main_canvas.create_window(
            (0, 0), window=content, anchor="nw"
        )
        content.bind("<Configure>", self._update_scroll_region)
        self._main_canvas.bind("<Configure>", self._resize_content)
        self.bind_all("<MouseWheel>", self._on_mousewheel)
        self.bind_all("<Button-4>", self._on_mousewheel)
        self.bind_all("<Button-5>", self._on_mousewheel)

        self._build_header(content)
        self._build_source_picker(content)
        self._build_options(content)
        self._build_actions(content)
        self._build_log(content)
        self._build_status(content)

    def _update_scroll_region(self, _event: tk.Event) -> None:
        self._main_canvas.configure(scrollregion=self._main_canvas.bbox("all"))

    def _resize_content(self, event: tk.Event) -> None:
        self._main_canvas.itemconfigure(self._content_window, width=event.width)

    def _on_mousewheel(self, event: tk.Event) -> str:
        widget = event.widget
        while widget is not None:
            if widget is self.txt:
                if getattr(event, "num", None) == 4:
                    self.txt.yview_scroll(-3, "units")
                elif getattr(event, "num", None) == 5:
                    self.txt.yview_scroll(3, "units")
                else:
                    delta = int(getattr(event, "delta", 0))
                    if delta:
                        self.txt.yview_scroll(-1 if delta > 0 else 1, "units")
                return "break"
            widget = getattr(widget, "master", None)

        if getattr(event, "num", None) == 4:
            self._main_canvas.yview_scroll(-3, "units")
        elif getattr(event, "num", None) == 5:
            self._main_canvas.yview_scroll(3, "units")
        else:
            delta = int(getattr(event, "delta", 0))
            if delta:
                self._main_canvas.yview_scroll(-1 if delta > 0 else 1, "units")
        return "break"

    def _build_header(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent)
        header.pack(fill="x", pady=(0, 18))

        ttk.Label(header, text="TC", style="Logo.TLabel").pack(side="left", padx=(0, 13))
        title_block = ttk.Frame(header)
        title_block.pack(side="left", fill="x", expand=True)
        ttk.Label(title_block, text="ThyranCompress", style="Brand.TLabel").pack(anchor="w")
        ttk.Label(
            title_block,
            text="Compression adaptative de fichiers • images • audio • vidéo",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 0))

    def _build_source_picker(self, parent: ttk.Frame) -> None:
        source = ttk.LabelFrame(parent, text="  1  ·  Source  ", style="Section.TLabelframe")
        source.pack(fill="x", pady=(0, 12))
        source.columnconfigure(0, weight=1)

        ttk.Entry(source, textvariable=self.path).grid(
            row=0, column=0, sticky="ew", padx=(0, 8)
        )
        ttk.Button(source, text="Parcourir les fichiers", command=self.pick_file).grid(
            row=0, column=1, padx=(0, 7)
        )
        ttk.Button(source, text="Choisir un dossier", command=self.pick_dir).grid(
            row=0, column=2
        )
        ttk.Label(
            source,
            textvariable=self.selection_summary,
            style="SurfaceMuted.TLabel",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))

    def _build_options(self, parent: ttk.Frame) -> None:
        options = ttk.Notebook(parent)
        options.pack(fill="x", pady=(0, 12))
        tabs = (
            ("Général", self._build_general_options),
            ("Codecs", self._build_codec_options),
            ("Qualité", self._build_quality_options),
            ("Vidéo", self._build_video_options),
        )
        for title, build_tab in tabs:
            tab = ttk.Frame(options, padding=8)
            tab.columnconfigure(0, weight=1)
            options.add(tab, text=title)
            build_tab(tab)

    def _build_general_options(self, parent: ttk.Frame) -> None:
        section = ttk.LabelFrame(
            parent, text="  2  ·  Mode de compression  ", style="Section.TLabelframe"
        )
        section.grid(row=0, column=0, sticky="nsew")
        section.columnconfigure(1, weight=1)

        self._add_combo(section, 0, "Type de média", self.mode, ["Auto", "texte", "image", "audio", "vidéo"])
        self._add_spin(section, 1, "Taille cible (% de l'original)", self.ratio, 5, 95, 1)
        ttk.Checkbutton(
            section,
            text="Mode adaptatif — choisir automatiquement",
            variable=self.adaptive,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(9, 0))
        ttk.Label(
            section,
            text="Décoche cette option pour imposer les codecs ci-dessous.",
            style="SurfaceMuted.TLabel",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

    def _build_codec_options(self, parent: ttk.Frame) -> None:
        section = ttk.LabelFrame(
            parent, text="  Codecs manuels  ", style="Section.TLabelframe"
        )
        section.grid(row=0, column=0, sticky="nsew")
        section.columnconfigure(1, weight=1)

        self._add_combo(section, 0, "Texte", self.tcodec, ["xz", "bzip2", "Brotli", "LZ4", "7-Zip"])
        self._add_combo(section, 1, "Image", self.icodec, IMAGE_FORMATS)
        self._add_combo(section, 2, "Audio", self.acodec, list(AUDIO_CODECS))
        self._add_combo(section, 3, "Vidéo", self.vcodec, list(VIDEO_CODECS))
        ttk.Label(
            section,
            text="Les codecs sont utilisés quand le mode adaptatif est désactivé.",
            style="SurfaceMuted.TLabel",
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(7, 0))

    def _build_quality_options(self, parent: ttk.Frame) -> None:
        section = ttk.LabelFrame(
            parent, text="  Qualité et mesures  ", style="Section.TLabelframe"
        )
        section.grid(row=0, column=0, sticky="nsew")
        section.columnconfigure(1, weight=1)

        self._add_spin(section, 0, "SSIM minimum (image / vidéo)", self.ssim_min, 0.5, 1.0, 0.01)
        self._add_spin(section, 1, "PSNR audio minimum (dB)", self.psnr_min, 10, 80, 1)
        self._add_combo(section, 2, "Résolution de mesure vidéo", self.meas, ["320x240", "640x360", "1280x720"])
        ttk.Label(
            section,
            text="Ces seuils sont affichés dans le bilan, pas imposés à la sélection.",
            style="SurfaceMuted.TLabel",
            wraplength=420,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(7, 0))

    def _build_video_options(self, parent: ttk.Frame) -> None:
        section = ttk.LabelFrame(
            parent, text="  Options vidéo  ", style="Section.TLabelframe"
        )
        section.grid(row=0, column=0, sticky="nsew")
        section.columnconfigure(1, weight=1)

        self._add_combo(
            section, 0, "Hauteur (manuel)", self.height, ["source", "1080", "720", "540", "480", "360"]
        )
        self._add_spin(section, 1, "Débit audio vidéo (kb/s)", self.vakbps, 24, 256, 8)
        self._add_spin(section, 2, "Extrait de présélection (s)", self.clip, 0, 60, 5)
        self._add_spin(section, 3, "Débruitage (manuel, 0–2)", self.denoise, 0, 2, 1)
        ttk.Checkbutton(
            section, text="Encodage vidéo en 2 passes", variable=self.twopass
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(7, 0))
        ttk.Checkbutton(
            section,
            text="Vérifier la mesure (test quasi sans perte)",
            variable=self.sanity,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))

    def _build_actions(self, parent: ttk.Frame) -> None:
        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(2, 12))

        self.compress_button = ttk.Button(
            actions,
            text="Compresser en .bin",
            style="Primary.TButton",
            command=self.start,
        )
        self.compress_button.pack(side="left")
        self.unpack_button = ttk.Button(
            actions, text="Restaurer / extraire un .bin…", command=self.start_unpack
        )
        self.unpack_button.pack(side="left", padx=(9, 0))
        self.progress = ttk.Progressbar(
            actions, mode="indeterminate", length=180, maximum=100
        )
        self.progress.pack(side="right", fill="x", expand=True, padx=(18, 0))

    def _build_log(self, parent: ttk.Frame) -> None:
        section = ttk.LabelFrame(
            parent, text="  Journal d'activité  ", style="Section.TLabelframe"
        )
        section.pack(fill="both", expand=True)
        section.columnconfigure(0, weight=1)
        section.rowconfigure(0, weight=1)

        log_frame = ttk.Frame(section, style="Surface.TFrame")
        log_frame.grid(row=0, column=0, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.txt = tk.Text(
            log_frame,
            wrap="word",
            font=("TkFixedFont", 10),
            background="#fbfcfe",
            foreground=TEXT,
            insertbackground=TEXT,
            selectbackground="#dce4ff",
            relief="flat",
            padx=12,
            pady=10,
            borderwidth=0,
            height=7,
        )
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=scrollbar.set)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.txt.bind(sequence, self._on_mousewheel)
        self.txt.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.txt.tag_configure("success", foreground="#087443")
        self.txt.tag_configure("error", foreground="#b42318")
        self.txt.tag_configure("heading", foreground=ACCENT, font=("TkFixedFont", 10, "bold"))

        ttk.Button(section, text="Effacer le journal", command=self.clear_log).grid(
            row=1, column=0, sticky="e", pady=(9, 0)
        )

    def _build_status(self, parent: ttk.Frame) -> None:
        footer = ttk.Frame(parent)
        footer.pack(fill="x", pady=(9, 0))
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        ttk.Label(
            footer,
            text="Les fichiers sources restent inchangés.",
            style="Muted.TLabel",
        ).pack(side="right")

    @staticmethod
    def _add_combo(
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.StringVar,
        values: list[str],
    ) -> None:
        ttk.Label(parent, text=label, style="Surface.TLabel").grid(
            row=row, column=0, sticky="w", padx=(0, 12), pady=4
        )
        ttk.Combobox(
            parent,
            textvariable=variable,
            values=values,
            state="readonly",
            width=18,
        ).grid(row=row, column=1, sticky="ew", pady=4)

    @staticmethod
    def _add_spin(
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.Variable,
        minimum: int | float,
        maximum: int | float,
        increment: int | float,
    ) -> None:
        ttk.Label(parent, text=label, style="Surface.TLabel").grid(
            row=row, column=0, sticky="w", padx=(0, 12), pady=4
        )
        ttk.Spinbox(
            parent,
            textvariable=variable,
            from_=minimum,
            to=maximum,
            increment=increment,
            width=10,
        ).grid(row=row, column=1, sticky="ew", pady=4)

    def _update_selection_summary(self, *_: str) -> None:
        path = self.path.get().strip()
        if not path:
            self.selection_summary.set("Choisis un fichier ou un dossier à traiter.")
            return
        if os.path.isdir(path):
            self.selection_summary.set(
                "Dossier sélectionné · traitement récursif · résultats dans « compresse_bin »"
            )
        elif os.path.isfile(path):
            self.selection_summary.set("Fichier sélectionné · le résultat sera enregistré à côté.")
        else:
            self.selection_summary.set("Chemin saisi · vérifie qu'il existe avant de lancer.")

    def pick_file(self) -> None:
        path = filedialog.askopenfilename(title="Choisir un fichier à compresser")
        if path:
            self.path.set(path)

    def pick_dir(self) -> None:
        path = filedialog.askdirectory(title="Choisir un dossier à compresser")
        if path:
            self.path.set(path)

    def opts(self) -> CompressionOptions:
        return CompressionOptions(
            mode=self.mode.get(),
            adaptive=self.adaptive.get(),
            tcodec=self.tcodec.get(),
            icodec=self.icodec.get(),
            acodec=self.acodec.get(),
            vcodec=self.vcodec.get(),
            ratio=self.ratio.get(),
            psnr_min=self.psnr_min.get(),
            ssim_min=self.ssim_min.get(),
            meas=self.meas.get(),
            twopass=self.twopass.get(),
            vakbps=self.vakbps.get(),
            denoise=self.denoise.get(),
            height=self.height.get(),
            clip=self.clip.get(),
            sanity=self.sanity.get(),
        )

    def log(self, message: str) -> None:
        self.q.put(message)

    def clear_log(self) -> None:
        self.txt.delete("1.0", "end")

    def _append_log(self, message: str) -> None:
        if message.startswith("ERREUR") or " échec :" in message:
            tag = "error"
        elif message.startswith("-> MEILLEUR"):
            tag = "success"
        elif message.startswith("===") or message.startswith("#####"):
            tag = "heading"
        else:
            tag = None
        self.txt.insert("end", message + "\n", tag)
        self.txt.see("end")

    def poll(self) -> None:
        try:
            while True:
                message = self.q.get_nowait()
                if message == "__DONE__":
                    self.progress.stop()
                    self._set_busy(False)
                    self.status.set("Terminé")
                else:
                    self._append_log(message)
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        self.compress_button.configure(state=state)
        self.unpack_button.configure(state=state)
        if busy:
            self.progress.start(12)
            self.status.set("Traitement en cours…")
        else:
            self.progress.stop()

    def busy(self, target: Callable[..., object], *args: object) -> None:
        self._set_busy(True)

        def worker() -> None:
            try:
                target(*args)
            except Exception as error:
                self.log(f"ERREUR : {error}")
            finally:
                self.log("__DONE__")

        threading.Thread(target=worker, daemon=True).start()

    def start(self) -> None:
        path = self.path.get().strip()
        if not os.path.exists(path):
            messagebox.showwarning(
                "Source manquante",
                "Choisis un fichier ou un dossier valide avant de lancer la compression.",
                parent=self,
            )
            return
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.log("Attention : ffmpeg/ffprobe introuvables, audio et vidéo échoueront.")

        options = self.opts()
        if os.path.isdir(path):
            self.busy(self.service.process_folder, path, options, self.log)
        else:
            self.busy(self.service.process_file, path, options, self.log)

    def start_unpack(self) -> None:
        path = filedialog.askopenfilename(
            title="Choisir une archive à restaurer",
            filetypes=[("Archives ThyranCompress", "*.bin"), ("Tous les fichiers", "*.*")],
        )
        if path:
            self.busy(self.service.unpack_file, path, self.log)
