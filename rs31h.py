# -*- coding: utf-8 -*-
# Copyright (c) Patrice Branchereau
# Version : 1.2.3

import hashlib
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import wave
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# Modules lourds : chargés plus tard, derrière l'écran d'attente (voir load_heavy_modules)
pygame = None
MutagenFile = None
hid = None
HAS_MUTAGEN = False
HAS_HID = False


def load_heavy_modules():
    global pygame, MutagenFile, hid, HAS_MUTAGEN, HAS_HID
    import pygame as _pygame
    pygame = _pygame
    try:
        from mutagen import File as _MutagenFile
        MutagenFile = _MutagenFile
        HAS_MUTAGEN = True
    except ImportError:
        HAS_MUTAGEN = False
    try:
        import hid as _hid
        hid = _hid
        HAS_HID = True
    except ImportError:
        HAS_HID = False

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except ImportError:
    HAS_DND = False

WhisperModel = None
HAS_WHISPER = False


def find_local_model(name):
    """Cherche un modèle de transcription présent sur le disque (utilisable sans internet).
    Emplacements : <dossier du programme>\\models\\<nom>  puis  %APPDATA%\\OlympusAFPA\\models\\<nom>."""
    for base in (os.path.join(APP_DIR, "models"), os.path.join(DATA_DIR, "models")):
        path = os.path.join(base, name)
        if os.path.isfile(os.path.join(path, "model.bin")):
            return path
    return None


def load_whisper():
    """Charge faster-whisper à la demande (import lent) ; renvoie True si disponible."""
    global WhisperModel, HAS_WHISPER
    if WhisperModel is not None:
        return True
    try:
        from faster_whisper import WhisperModel as _WhisperModel
    except ImportError:
        return False
    WhisperModel = _WhisperModel
    HAS_WHISPER = True
    return True


APP_VERSION = "1.2.3"
COPYRIGHT_TEXT = f"v{APP_VERSION} — © Patrice Branchereau — Pour AFPA, tous droits réservés"
OLYMPUS_VID = 0x07B4


def get_app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = get_app_dir()


def get_data_dir():
    """Dossier des données de l'utilisateur (historique, réglages) : %APPDATA%\\OlympusAFPA.
    Il ne dépend pas de l'emplacement du programme (OneDrive, clé USB, dossier déplacé...).
    Repli sur le dossier du programme si ce dossier n'est pas utilisable."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "OlympusAFPA")
    try:
        os.makedirs(path, exist_ok=True)
        test = os.path.join(path, ".write_test")
        with open(test, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(test)
        return path
    except Exception:
        return APP_DIR


DATA_DIR = get_data_dir()


def data_file(name):
    """Chemin d'un fichier de données ; reprend l'ancien fichier situé à côté du programme s'il existe."""
    dst = os.path.join(DATA_DIR, name)
    src = os.path.join(APP_DIR, name)
    if DATA_DIR != APP_DIR and not os.path.exists(dst) and os.path.exists(src):
        try:
            shutil.copy2(src, dst)
        except Exception:
            pass
    return dst


HISTORY_FILE = data_file("historique_rs31h.json")
CONFIG_FILE = data_file("config_rs31h.json")
SUPPORTED_EXTS = (".wav", ".mp3", ".m4a")

DEFAULT_CONFIG = {
    "rewind": "HID:2:04",
    "play": "HID:2:02",
    "pause": "HID:2:02",
    "forward": "HID:2:01",
    "skip_seconds": 5,
    "hid_index": -1,
}


class OlympusRS31HApp:
    def __init__(self, root):
        self.root = root
        self.root.title(f"Lecteur Olympus RS31H (.WAV / .MP3 / .M4A) — v{APP_VERSION}")
        self.root.geometry("880x620")
        self.root.minsize(750, 520)

        pygame.mixer.init()

        self.config = self.load_config()
        self.history = self.load_history()
        self.current_path = None
        self.duration_sec = 0.0
        self.base_pos_sec = 0.0
        self.play_start_tick = None
        self.is_playing = False
        self.is_paused = False
        self.is_scrubbing_track = False

        self.active_bindings = []
        self.hid_device = None
        self.last_hid_report = None
        self.capture_target_var = None

        self.whisper_model = None
        self.whisper_model_name = None
        self.temp_wavs = set()  # WAV temporaires créés pour lire les .m4a
        self._last_hist_save = 0.0
        self._hist_err_shown = False

        self.build_ui()
        self.apply_shortcuts()

        # Taille de fenêtre adaptée au contenu (écrans à mise à l'échelle 125 % / 150 %)
        self.root.update_idletasks()
        min_w = max(750, self.root.winfo_reqwidth())
        min_h = self.root.winfo_reqheight()
        self.root.minsize(min_w, min_h)
        self.root.geometry(f"{max(880, min_w)}x{max(620, min_h + 120)}")

        self.open_hid_device()
        self.refresh_table()
        self.poll_loops()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------------- Configuration Pedalier & HID ----------------
    def load_config(self):
        cfg = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        cfg.update(loaded)
            except Exception:
                pass
        return cfg

    def save_config(self):
        try:
            os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
        except Exception as e:
            messagebox.showerror("Erreur", f"Impossible d'enregistrer la configuration :\n{e}")

    def find_hid_devices(self):
        if not HAS_HID:
            return []
        try:
            return hid.enumerate()
        except Exception:
            return []

    def close_hid_device(self):
        if self.hid_device is not None:
            try:
                self.hid_device.close()
            except Exception:
                pass
            self.hid_device = None
        self.last_hid_report = None

    def open_hid_device(self):
        self.close_hid_device()
        if not HAS_HID:
            return

        devices = self.find_hid_devices()
        if not devices:
            return

        target_info = None
        chosen_idx = int(self.config.get("hid_index", -1))

        if 0 <= chosen_idx < len(devices):
            target_info = devices[chosen_idx]
        else:
            for d in devices:
                if d.get("vendor_id") == OLYMPUS_VID and d.get("path"):
                    target_info = d
                    break

        if not target_info or not target_info.get("path"):
            return

        try:
            dev = hid.device()
            dev.open_path(target_info["path"])
            dev.set_nonblocking(True)
            self.hid_device = dev
        except Exception:
            self.hid_device = None

    @staticmethod
    def extract_hid_tokens(data):
        tokens = []
        if not data:
            return tokens
        for idx, val in enumerate(data):
            if val != 0:
                tokens.append(f"HID:{idx}:{val:02X}")
        return tokens

    def toggle_play_pause(self):
        if not self.current_path:
            messagebox.showinfo("Aucun fichier", "Chargez d'abord un fichier .wav, .mp3 ou .m4a.")
            return
        if self.is_playing:
            self.pause()
        else:
            self.play()

    def trigger_action_name(self, action):
        step = int(self.config.get("skip_seconds", 5))
        if action == "rewind":
            self.seek_relative(-step)
        elif action == "play":
            self.toggle_play_pause()
        elif action == "pause":
            if self.is_playing:
                self.pause()
            else:
                self.play()
        elif action == "forward":
            self.seek_relative(step)

    def apply_shortcuts(self):
        for seq in self.active_bindings:
            try:
                self.root.unbind(seq)
            except Exception:
                pass
        self.active_bindings.clear()

        actions = ["rewind", "play", "pause", "forward"]
        for act in actions:
            code = str(self.config.get(act, "")).strip()
            if not code or code.startswith("HID:"):
                continue
            seq = f"<{code}>"
            try:
                self.root.bind(seq, lambda e, a=act: self.trigger_action_name(a))
                self.active_bindings.append(seq)
            except tk.TclError:
                pass

        self.update_control_labels()

    def update_control_labels(self):
        step = int(self.config.get("skip_seconds", 5))
        self.ctrl_frame.config(text="Commandes Pédale RS31H")
        self.btn_rewind.config(text=f"<< Arrière (-{step}s)")
        self.btn_play.config(text="Lecture / Pause")
        self.btn_pause.config(text="Pause")
        self.btn_forward.config(text=f"Avant (+{step}s) >>")

    def open_pedal_config_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Configuration du pédalier Olympus RS31H")
        win.geometry("500x410")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        ttk.Label(
            win,
            text=(
                "Cliquez dans un champ puis appuyez sur la pédale RS31H correspondante\n"
                "(2e appui sur Lecture = Pause automatique) :"
            ),
            justify="left",
        ).pack(fill="x", padx=16, pady=(12, 8))

        hid_frame = ttk.Frame(win)
        hid_frame.pack(fill="x", padx=16, pady=(0, 8))
        ttk.Label(hid_frame, text="Interface HID :").pack(side="left", padx=(0, 8))

        all_devs = self.find_hid_devices()
        dev_labels = ["Auto (Olympus VID 0x07B4)"]
        dev_indices = [-1]
        for idx, d in enumerate(all_devs):
            vid = d.get("vendor_id", 0)
            pid = d.get("product_id", 0)
            prod = d.get("product_string") or "HID"
            up = d.get("usage_page", 0)
            us = d.get("usage", 0)
            mark = " [Olympus]" if vid == OLYMPUS_VID else ""
            dev_labels.append(f"[{idx}] {prod} (0x{vid:04x}:0x{pid:04x} P:0x{up:02x} U:0x{us:02x}){mark}")
            dev_indices.append(idx)

        combo_var = tk.StringVar()
        cur_hid_idx = int(self.config.get("hid_index", -1))
        if cur_hid_idx in dev_indices:
            combo_var.set(dev_labels[dev_indices.index(cur_hid_idx)])
        else:
            combo_var.set(dev_labels[0])

        combo = ttk.Combobox(hid_frame, textvariable=combo_var, values=dev_labels, state="readonly")
        combo.pack(side="left", fill="x", expand=True)

        def on_device_change(event=None):
            sel_label = combo_var.get()
            if sel_label in dev_labels:
                self.config["hid_index"] = dev_indices[dev_labels.index(sel_label)]
                self.open_hid_device()

        combo.bind("<<ComboboxSelected>>", on_device_change)

        form = ttk.Frame(win)
        form.pack(fill="x", padx=16, pady=4)
        form.columnconfigure(1, weight=1)

        temp_keys = {
            "rewind": tk.StringVar(value=self.config.get("rewind", DEFAULT_CONFIG["rewind"])),
            "play": tk.StringVar(value=self.config.get("play", DEFAULT_CONFIG["play"])),
            "pause": tk.StringVar(value=self.config.get("pause", DEFAULT_CONFIG["pause"])),
            "forward": tk.StringVar(value=self.config.get("forward", DEFAULT_CONFIG["forward"])),
        }
        step_var = tk.IntVar(value=int(self.config.get("skip_seconds", 5)))

        rows = [
            ("Arrière (Recul) :", "rewind"),
            ("Lecture / Pause :", "play"),
            ("Pause dédiée :", "pause"),
            ("Avant (Avance) :", "forward"),
        ]

        lbl_capture_hint = ttk.Label(
            win,
            text="Astuce : cliquez dans un champ puis actionnez la pédale.",
            foreground="#335c81",
        )
        lbl_capture_hint.pack(fill="x", padx=16, pady=(4, 0))

        def set_active_capture(var, name_fr):
            self.capture_target_var = var
            lbl_capture_hint.config(text=f"En écoute pour « {name_fr} » : appuyez sur la pédale ou une touche...")

        def capture_key(event, var, entry_widget):
            if event.keysym in ("Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R"):
                return "break"
            var.set(event.keysym)
            entry_widget.selection_range(0, tk.END)
            return "break"

        for idx, (label_text, key_name) in enumerate(rows):
            ttk.Label(form, text=label_text).grid(row=idx, column=0, sticky="w", pady=5, padx=(0, 10))
            ent = ttk.Entry(
                form,
                textvariable=temp_keys[key_name],
                justify="center",
                font=("Segoe UI", 10, "bold"),
            )
            ent.grid(row=idx, column=1, sticky="ew", pady=5)
            ent.bind("<FocusIn>", lambda e, v=temp_keys[key_name], n=label_text: set_active_capture(v, n))
            ent.bind("<KeyPress>", lambda e, v=temp_keys[key_name], w=ent: capture_key(e, v, w))

        ttk.Label(form, text="Saut Avant/Arrière (sec) :").grid(row=4, column=0, sticky="w", pady=8, padx=(0, 10))
        spin = ttk.Spinbox(form, from_=1, to=60, textvariable=step_var, width=8)
        spin.grid(row=4, column=1, sticky="w", pady=8)

        btns = ttk.Frame(win)
        btns.pack(fill="x", padx=16, pady=(14, 12))

        def reset_defaults():
            temp_keys["rewind"].set(DEFAULT_CONFIG["rewind"])
            temp_keys["play"].set(DEFAULT_CONFIG["play"])
            temp_keys["pause"].set(DEFAULT_CONFIG["pause"])
            temp_keys["forward"].set(DEFAULT_CONFIG["forward"])
            step_var.set(DEFAULT_CONFIG["skip_seconds"])
            combo_var.set(dev_labels[0])

        def save_and_close():
            chosen = [v.get().strip() for v in temp_keys.values() if v.get().strip()]
            if len(chosen) != 4:
                messagebox.showwarning(
                    "Touches manquantes",
                    "Assignez une commande ou touche valide à chacune des 4 actions.",
                    parent=win,
                )
                return
            try:
                sec = max(1, min(60, int(step_var.get())))
            except Exception:
                sec = 5

            sel_label = combo_var.get()
            hid_idx = dev_indices[dev_labels.index(sel_label)] if sel_label in dev_labels else -1

            self.config["rewind"] = temp_keys["rewind"].get().strip()
            self.config["play"] = temp_keys["play"].get().strip()
            self.config["pause"] = temp_keys["pause"].get().strip()
            self.config["forward"] = temp_keys["forward"].get().strip()
            self.config["skip_seconds"] = sec
            self.config["hid_index"] = hid_idx

            self.capture_target_var = None
            self.save_config()
            self.open_hid_device()
            self.apply_shortcuts()
            win.destroy()

        def on_dialog_close():
            self.capture_target_var = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", on_dialog_close)

        ttk.Button(btns, text="Par défaut RS31H", command=reset_defaults).pack(side="left")
        ttk.Button(btns, text="Annuler", command=on_dialog_close).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Enregistrer", command=save_and_close).pack(side="right")

        win.update_idletasks()
        win.geometry(f"{max(500, win.winfo_reqwidth())}x{max(410, win.winfo_reqheight())}")

    def show_about(self):
        messagebox.showinfo(
            "À propos",
            f"Lecteur Audio Olympus RS31H (.WAV / .MP3 / .M4A)\n"
            f"Version : {APP_VERSION}\n\n"
            "Patrice Branchereau\n"
            "Pour AFPA — Tous droits réservés",
        )

    # ---------------- Historique JSON ----------------
    def load_history(self):
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data
            except Exception:
                pass
        return []

    def save_history(self):
        try:
            os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(self.history, f, indent=2, ensure_ascii=False)
            self._hist_err_shown = False
        except Exception as e:
            # Un seul message d'erreur (et non un par écriture)
            if not getattr(self, "_hist_err_shown", False):
                self._hist_err_shown = True
                messagebox.showerror("Erreur", f"Impossible d'enregistrer la liste :\n{e}")

    # ---------------- Interface Principale ----------------
    def build_ui(self):
        pad = {"padx": 12, "pady": 6}

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("FileProg.Horizontal.TProgressbar", thickness=14, troughcolor="#e4e8ee", background="#2563eb")
        style.configure("TrackProg.Horizontal.TProgressbar", thickness=10, troughcolor="#eef1f5", background="#0d9488")

        menubar = tk.Menu(self.root)
        menu_pedale = tk.Menu(menubar, tearoff=0)
        menu_pedale.add_command(label="Configurer le pédalier RS31H...", command=self.open_pedal_config_dialog)
        menu_pedale.add_command(label="Reconnecter le pédalier", command=self.open_hid_device)
        menubar.add_cascade(label="Pédalier", menu=menu_pedale)

        menu_aide = tk.Menu(menubar, tearoff=0)
        menu_aide.add_command(label="À propos", command=self.show_about)
        menubar.add_cascade(label="Aide", menu=menu_aide)
        self.root.config(menu=menubar)

        top_frame = ttk.LabelFrame(self.root, text="Fichier audio actif (WAV / MP3 / M4A)")
        top_frame.pack(fill="x", **pad)

        self.lbl_file = ttk.Label(
            top_frame,
            text="Aucun fichier chargé — Cliquez sur 'Ajouter des fichiers' ou glissez un .wav / .mp3 / .m4a",
            font=("Segoe UI", 10, "bold"),
        )
        self.lbl_file.pack(fill="x", padx=10, pady=(8, 4))

        if HAS_DND:
            self.lbl_file.drop_target_register(DND_FILES)
            self.lbl_file.dnd_bind("<<Drop>>", self.on_drop_files)

        top_btns = ttk.Frame(top_frame)
        top_btns.pack(fill="x", padx=10, pady=(0, 8))

        ttk.Button(top_btns, text="Ajouter des fichiers (.wav / .mp3 / .m4a)", command=self.pick_files).pack(side="left")
        ttk.Button(top_btns, text="Configurer le pédalier", command=self.open_pedal_config_dialog).pack(side="right")

        prog_frame = ttk.LabelFrame(self.root, text="Progression du fichier et de la piste audio")
        prog_frame.pack(fill="x", **pad)

        file_header = ttk.Frame(prog_frame)
        file_header.pack(fill="x", padx=10, pady=(6, 2))
        ttk.Label(file_header, text="Progression du fichier", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.lbl_file_pct = ttk.Label(file_header, text="0.0% lu — Arrêté", font=("Segoe UI", 9, "bold"))
        self.lbl_file_pct.pack(side="right")

        self.file_progress_var = tk.DoubleVar(value=0.0)
        self.file_progress = ttk.Progressbar(
            prog_frame,
            style="FileProg.Horizontal.TProgressbar",
            variable=self.file_progress_var,
            maximum=100.0,
        )
        self.file_progress.pack(fill="x", padx=10, pady=(0, 8))

        track_header = ttk.Frame(prog_frame)
        track_header.pack(fill="x", padx=10, pady=(0, 2))
        ttk.Label(track_header, text="Piste audio", font=("Segoe UI", 9)).pack(side="left")
        self.lbl_track_time = ttk.Label(track_header, text="00:00 / 00:00", font=("Segoe UI", 9))
        self.lbl_track_time.pack(side="right")

        self.track_progress_var = tk.DoubleVar(value=0.0)
        self.track_progress = ttk.Progressbar(
            prog_frame,
            style="TrackProg.Horizontal.TProgressbar",
            variable=self.track_progress_var,
            maximum=100.0,
        )
        self.track_progress.pack(fill="x", padx=10, pady=(0, 4))

        self.track_scrubber_var = tk.DoubleVar(value=0.0)
        self.track_scrubber = ttk.Scale(
            prog_frame,
            from_=0.0,
            to=100.0,
            orient="horizontal",
            variable=self.track_scrubber_var,
            command=self.on_track_scrub,
        )
        self.track_scrubber.pack(fill="x", padx=10, pady=(0, 8))
        self.track_scrubber.bind("<ButtonPress-1>", self.on_scrub_start)
        self.track_scrubber.bind("<ButtonRelease-1>", self.on_scrub_end)

        self.ctrl_frame = ttk.LabelFrame(self.root, text="Commandes Pédale RS31H")
        self.ctrl_frame.pack(fill="x", **pad)

        btn_grid = ttk.Frame(self.ctrl_frame)
        btn_grid.pack(fill="x", padx=10, pady=8)
        for col in range(4):
            btn_grid.columnconfigure(col, weight=1)

        self.btn_rewind = ttk.Button(
            btn_grid,
            text="<< Arrière",
            command=lambda: self.seek_relative(-int(self.config.get("skip_seconds", 5))),
        )
        self.btn_rewind.grid(row=0, column=0, padx=4, sticky="ew")

        self.btn_play = ttk.Button(btn_grid, text="Lecture / Pause", command=self.toggle_play_pause)
        self.btn_play.grid(row=0, column=1, padx=4, sticky="ew")

        self.btn_pause = ttk.Button(btn_grid, text="Pause", command=self.pause)
        self.btn_pause.grid(row=0, column=2, padx=4, sticky="ew")

        self.btn_forward = ttk.Button(
            btn_grid,
            text="Avant >>",
            command=lambda: self.seek_relative(int(self.config.get("skip_seconds", 5))),
        )
        self.btn_forward.grid(row=0, column=3, padx=4, sticky="ew")

        list_frame = ttk.LabelFrame(self.root, text="Fichiers utilisés et progression (%)")
        list_frame.pack(fill="both", expand=True, **pad)

        columns = ("name", "percent", "path")
        self.tree = ttk.Treeview(list_frame, columns=columns, show="headings", selectmode="browse", height=5)
        self.tree.heading("name", text="Fichier")
        self.tree.heading("percent", text="% Lu")
        self.tree.heading("path", text="Chemin")

        self.tree.column("name", width=230, anchor="w")
        self.tree.column("percent", width=90, anchor="center")
        self.tree.column("path", width=480, anchor="w")

        if HAS_DND:
            self.tree.drop_target_register(DND_FILES)
            self.tree.dnd_bind("<<Drop>>", self.on_drop_files)

        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=8)
        scrollbar.pack(side="right", fill="y", padx=(0, 10), pady=8)

        self.tree.bind("<Double-1>", self.on_row_double_click)

        # Menu contextuel (clic droit) sur la ligne sélectionnée
        self.row_menu = tk.Menu(self.root, tearoff=0)
        self.row_menu.add_command(label="Charger", command=self.load_selected_row)
        self.row_menu.add_command(label="Transcrire...", command=self.open_transcription_dialog)
        self.row_menu.add_command(label="Retirer de la liste", command=self.remove_selected_from_list)
        self.row_menu.add_separator()
        self.row_menu.add_command(label="Supprimer du disque...", command=self.delete_selected_from_disk)
        self.tree.bind("<Button-3>", self.on_row_right_click)   # Windows / Linux
        self.tree.bind("<Button-2>", self.on_row_right_click)   # macOS
        self.tree.bind("<Control-Button-1>", self.on_row_right_click)  # macOS (Ctrl+clic)

        action_frame = ttk.Frame(self.root)
        action_frame.pack(fill="x", padx=12, pady=(0, 6))

        ttk.Button(action_frame, text="Charger la sélection", command=self.load_selected_row).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(action_frame, text="Retirer de la liste", command=self.remove_selected_from_list).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(action_frame, text="Supprimer du disque", command=self.delete_selected_from_disk).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(action_frame, text="Transcription du fichier", command=self.open_transcription_dialog).pack(
            side="right"
        )

        footer = ttk.Frame(self.root)
        footer.pack(fill="x", padx=12, pady=(2, 8))
        ttk.Separator(footer, orient="horizontal").pack(fill="x", pady=(0, 4))
        ttk.Label(
            footer,
            text=COPYRIGHT_TEXT,
            font=("Segoe UI", 8),
            foreground="#555555",
            anchor="e",
        ).pack(fill="x")

        # Le bas de la fenêtre (boutons + pied de page) est réservé en priorité :
        # c'est la liste qui se réduit si la fenêtre est trop petite, jamais les boutons.
        for w in (action_frame, footer, list_frame):
            w.pack_forget()
        footer.pack(side="bottom", fill="x", padx=12, pady=(2, 8))
        action_frame.pack(side="bottom", fill="x", padx=12, pady=(0, 6))
        list_frame.pack(fill="both", expand=True, **pad)

    # ---------------- Navigation sur la piste audio ----------------
    def on_scrub_start(self, event=None):
        if self.current_path and self.duration_sec > 0:
            self.is_scrubbing_track = True

    def on_track_scrub(self, value_str):
        if not self.is_scrubbing_track or not self.current_path or self.duration_sec <= 0:
            return
        try:
            pct = float(value_str)
        except Exception:
            return
        pos = max(0.0, min(self.duration_sec, (pct / 100.0) * self.duration_sec))
        self.lbl_track_time.config(text=f"{self.format_time(pos)} / {self.format_time(self.duration_sec)}")
        self.track_progress_var.set(pct)

    def on_scrub_end(self, event=None):
        if not self.is_scrubbing_track:
            return
        self.is_scrubbing_track = False
        if not self.current_path or self.duration_sec <= 0:
            return
        pct = max(0.0, min(100.0, float(self.track_scrubber_var.get())))
        target_pos = (pct / 100.0) * self.duration_sec
        was_playing = self.is_playing
        self.base_pos_sec = target_pos
        if was_playing:
            self.play(from_pos=target_pos)
        else:
            self.is_paused = True
            self.update_history_percent(self.current_path, pct)
            self.update_progress_display(target_pos, "Pause")
            self.refresh_table()

    # ---------------- Boucle HID + Progression Audio ----------------
    def poll_hid(self):
        if self.hid_device is None and HAS_HID:
            self.open_hid_device()

        if self.hid_device is not None:
            try:
                while True:
                    data = self.hid_device.read(64)
                    if not data:
                        break
                    if data != self.last_hid_report:
                        self.last_hid_report = list(data)
                        tokens = self.extract_hid_tokens(data)
                        if tokens:
                            tok = tokens[0]
                            if self.capture_target_var is not None:
                                self.capture_target_var.set(tok)
                            else:
                                k_rew = str(self.config.get("rewind", "")).strip()
                                k_play = str(self.config.get("play", "")).strip()
                                k_pause = str(self.config.get("pause", "")).strip()
                                k_fwd = str(self.config.get("forward", "")).strip()

                                if tok == k_rew:
                                    self.trigger_action_name("rewind")
                                elif tok == k_play:
                                    self.toggle_play_pause()
                                elif tok == k_pause:
                                    self.pause()
                                elif tok == k_fwd:
                                    self.trigger_action_name("forward")
            except Exception:
                self.close_hid_device()

    def poll_loops(self):
        try:
            self.poll_hid()

            if self.current_path and not self.is_scrubbing_track:
                pos = self.get_current_position()
                state = "Arrêté"

                if self.is_playing:
                    if self.duration_sec > 0 and pos >= self.duration_sec - 0.15:
                        self.is_playing = False
                        self.is_paused = False
                        pos = self.duration_sec
                        self.base_pos_sec = pos
                        self.update_history_percent(self.current_path, 100.0)
                        self.refresh_table()
                        state = "Arrêté"
                    else:
                        if self.duration_sec > 0:
                            self.update_history_percent(self.current_path, (pos / self.duration_sec) * 100.0, save=False)
                            now = time.monotonic()
                            if now - self._last_hist_save > 3.0:  # écriture sur disque toutes les 3 s seulement
                                self._last_hist_save = now
                                self.save_history()
                        state = "Lecture"
                elif self.is_paused:
                    state = "Pause"

                self.update_progress_display(pos, state)
        except Exception:
            pass
        finally:
            self.root.after(40, self.poll_loops)

    # ---------------- Gestion Audio & Fichiers ----------------
    def parse_dropped_paths(self, raw_data):
        items = self.root.tk.splitlist(raw_data)
        valid = []
        for p in items:
            p = p.strip("{}")
            if os.path.isfile(p) and p.lower().endswith(SUPPORTED_EXTS):
                valid.append(os.path.abspath(p))
        return valid

    def on_drop_files(self, event):
        files = self.parse_dropped_paths(event.data)
        if not files:
            messagebox.showwarning("Format non supporté", "Déposez uniquement des fichiers .wav, .mp3 ou .m4a.")
            return
        for f in files:
            self.ensure_in_history(f, 0.0)
        self.refresh_table()
        self.load_audio(files[0], start_playing=True)

    def pick_files(self):
        paths = filedialog.askopenfilenames(
            title="Choisir des fichiers audio",
            filetypes=[("Fichiers Audio (*.wav, *.mp3, *.m4a)", "*.wav *.mp3 *.m4a")],
        )
        if not paths:
            return
        valid = [os.path.abspath(p) for p in paths if p.lower().endswith(SUPPORTED_EXTS)]
        for f in valid:
            self.ensure_in_history(f, 0.0)
        self.refresh_table()
        if valid:
            self.load_audio(valid[0], start_playing=True)

    def ensure_in_history(self, path, default_pct=0.0):
        for entry in self.history:
            if os.path.abspath(entry["path"]) == os.path.abspath(path):
                return entry
        new_entry = {
            "path": os.path.abspath(path),
            "name": os.path.basename(path),
            "percent": round(float(default_pct), 1),
        }
        self.history.insert(0, new_entry)
        self.save_history()
        return new_entry

    def update_history_percent(self, path, pct, save=True):
        pct = max(0.0, min(100.0, float(pct)))
        for entry in self.history:
            if os.path.abspath(entry["path"]) == os.path.abspath(path):
                entry["percent"] = round(pct, 1)
                break
        if save:
            self.save_history()

    @staticmethod
    def convert_to_wav(src, dst, progress_cb=None):
        """Décode un fichier audio (ex. .m4a) en WAV mono 44,1 kHz 16 bits via PyAV."""
        import av  # installé avec faster-whisper ; ImportError si absent

        rate = 44100
        with av.open(src) as container:
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
            with wave.open(dst, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(rate)

                def write_frames(out):
                    if out is None:
                        return
                    if not isinstance(out, (list, tuple)):
                        out = [out]
                    for rf in out:
                        wf.writeframes(bytes(rf.planes[0])[: rf.samples * 2])

                for n, frame in enumerate(container.decode(stream)):
                    write_frames(resampler.resample(frame))
                    if progress_cb and n % 200 == 0:
                        progress_cb()
                write_frames(resampler.resample(None))

    def get_playable_path(self, path):
        """Renvoie un fichier lisible par pygame (convertit les .m4a en WAV temporaire)."""
        if not path.lower().endswith(".m4a"):
            return path

        try:
            st = os.stat(path)
            ident = f"{os.path.abspath(path)}|{st.st_mtime_ns}|{st.st_size}"
        except Exception:
            ident = os.path.abspath(path)
        key = hashlib.md5(ident.encode("utf-8")).hexdigest()

        cache_dir = os.path.join(tempfile.gettempdir(), "RS31H_cache")
        wav_path = os.path.join(cache_dir, key + ".wav")
        if os.path.exists(wav_path) and os.path.getsize(wav_path) > 44:
            self.temp_wavs.add(wav_path)
            return wav_path

        previous_label = self.lbl_file.cget("text")
        self.lbl_file.config(text=f"Conversion de {os.path.basename(path)} pour la lecture, patientez...")
        self.root.config(cursor="watch")
        self.root.update_idletasks()

        tmp_path = wav_path + ".part"
        try:
            os.makedirs(cache_dir, exist_ok=True)
            self.convert_to_wav(path, tmp_path, progress_cb=self.root.update_idletasks)
            os.replace(tmp_path, wav_path)
        except ImportError:
            messagebox.showerror(
                "Module manquant",
                "La lecture des fichiers .m4a nécessite le module « av ».\n\n"
                "Installez-le avec :\n    py -m pip install av",
            )
            self.lbl_file.config(text=previous_label)
            return None
        except Exception as e:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            messagebox.showerror("Erreur de conversion", f"Impossible de lire ce fichier .m4a :\n{e}")
            self.lbl_file.config(text=previous_label)
            return None
        finally:
            self.root.config(cursor="")

        self.temp_wavs.add(wav_path)
        return wav_path

    def get_audio_duration(self, path, fallback_path=None):
        if HAS_MUTAGEN:
            try:
                audio_meta = MutagenFile(path)
                if audio_meta is not None and getattr(audio_meta, "info", None):
                    length = float(getattr(audio_meta.info, "length", 0.0) or 0.0)
                    if length > 0:
                        return length
            except Exception:
                pass
        try:
            sound = pygame.mixer.Sound(fallback_path or path)
            length = float(sound.get_length() or 0.0)
            if length > 0:
                return length
        except Exception:
            pass
        return 0.0

    def load_audio(self, path, start_playing=False):
        if not os.path.exists(path):
            messagebox.showerror("Fichier introuvable", f"Le fichier n'existe plus :\n{path}")
            return

        if self.current_path and self.current_path != path and self.duration_sec > 0:
            cur = self.get_current_position()
            self.update_history_percent(self.current_path, (cur / self.duration_sec) * 100.0)

        play_path = self.get_playable_path(path)
        if play_path is None:
            return

        try:
            pygame.mixer.music.stop()
            pygame.mixer.music.load(play_path)
        except Exception as e:
            messagebox.showerror("Erreur audio", f"Impossible de charger le fichier :\n{e}")
            return

        self.current_path = os.path.abspath(path)
        self.duration_sec = self.get_audio_duration(self.current_path, play_path)
        entry = self.ensure_in_history(self.current_path, 0.0)
        saved_pct = float(entry.get("percent", 0.0))
        self.base_pos_sec = (saved_pct / 100.0) * self.duration_sec if self.duration_sec > 0 else 0.0

        self.lbl_file.config(text=f"Fichier : {os.path.basename(self.current_path)}")
        self.is_playing = False
        self.is_paused = False

        if start_playing:
            self.play(from_pos=self.base_pos_sec)
        else:
            self.update_progress_display(self.base_pos_sec, "Prêt")

        self.refresh_table()

    def get_current_position(self):
        if not self.current_path:
            return 0.0
        if self.is_playing and self.play_start_tick is not None:
            # CORRECTION : time.monotonic() au lieu de pygame.time.get_ticks()
            # (get_ticks renvoie toujours 0 sans pygame.init())
            elapsed = time.monotonic() - self.play_start_tick
            pos = self.base_pos_sec + elapsed
            if self.duration_sec > 0:
                pos = min(pos, self.duration_sec)
            return max(0.0, pos)
        return max(0.0, min(self.base_pos_sec, self.duration_sec if self.duration_sec > 0 else self.base_pos_sec))

    def play(self, from_pos=None):
        if not self.current_path:
            return

        target = self.get_current_position() if from_pos is None else float(from_pos)
        if self.duration_sec > 0 and target >= self.duration_sec:
            target = 0.0

        try:
            pygame.mixer.music.play(loops=0, start=target)
            self.base_pos_sec = target
            self.play_start_tick = time.monotonic()
            self.is_playing = True
            self.is_paused = False
        except Exception:
            try:
                pygame.mixer.music.play(loops=0)
                self.base_pos_sec = 0.0
                self.play_start_tick = time.monotonic()
                self.is_playing = True
                self.is_paused = False
            except Exception as e:
                messagebox.showerror("Erreur lecture", f"Lecture impossible :\n{e}")

    def pause(self):
        if not self.current_path or not self.is_playing:
            return
        self.base_pos_sec = self.get_current_position()
        pygame.mixer.music.pause()
        self.is_playing = False
        self.is_paused = True
        self.play_start_tick = None
        if self.duration_sec > 0:
            self.update_history_percent(self.current_path, (self.base_pos_sec / self.duration_sec) * 100.0)
        self.refresh_table()

    def seek_relative(self, delta_sec):
        if not self.current_path:
            return
        pos = self.get_current_position() + delta_sec
        if pos < 0.0:
            pos = 0.0
        if self.duration_sec > 0:
            pos = min(pos, self.duration_sec)

        was_playing = self.is_playing
        self.base_pos_sec = pos
        if was_playing:
            self.play(from_pos=pos)
        else:
            self.is_paused = True
            if self.duration_sec > 0:
                self.update_history_percent(self.current_path, (pos / self.duration_sec) * 100.0)
            self.refresh_table()

    def format_time(self, sec):
        sec = max(0, int(sec))
        return f"{sec // 60:02d}:{sec % 60:02d}"

    def update_progress_display(self, pos, state_label):
        pct = (pos / self.duration_sec * 100.0) if self.duration_sec > 0 else 0.0
        pct = max(0.0, min(100.0, pct))
        self.file_progress_var.set(pct)
        self.track_progress_var.set(pct)
        if not self.is_scrubbing_track:
            self.track_scrubber_var.set(pct)
        self.lbl_file_pct.config(text=f"{pct:.1f}% lu — {state_label}")
        self.lbl_track_time.config(text=f"{self.format_time(pos)} / {self.format_time(self.duration_sec)}")

    def refresh_table(self):
        selected_path = self.get_selected_path()
        for row in self.tree.get_children():
            self.tree.delete(row)

        for idx, entry in enumerate(self.history):
            pct = float(entry.get("percent", 0.0))
            iid = str(idx)
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(entry.get("name", ""), f"{pct:.1f}%", entry.get("path", "")),
            )
            if selected_path and os.path.abspath(entry.get("path", "")) == os.path.abspath(selected_path):
                self.tree.selection_set(iid)

    def get_selected_path(self):
        sel = self.tree.selection()
        if not sel:
            return None
        idx = int(sel[0])
        if 0 <= idx < len(self.history):
            return self.history[idx]["path"]
        return None

    def on_row_right_click(self, event):
        row_id = self.tree.identify_row(event.y)
        if not row_id:
            return "break"
        self.tree.selection_set(row_id)
        self.tree.focus(row_id)
        try:
            self.row_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.row_menu.grab_release()
        return "break"

    def on_row_double_click(self, event):
        path = self.get_selected_path()
        if path:
            self.load_audio(path, start_playing=True)

    def load_selected_row(self):
        path = self.get_selected_path()
        if not path:
            messagebox.showinfo("Sélection", "Sélectionnez un fichier dans la liste.")
            return
        self.load_audio(path, start_playing=True)

    def remove_selected_from_list(self):
        path = self.get_selected_path()
        if not path:
            messagebox.showinfo("Sélection", "Sélectionnez un fichier à retirer de la liste.")
            return

        if self.current_path and os.path.abspath(self.current_path) == os.path.abspath(path):
            pygame.mixer.music.stop()
            self.current_path = None
            self.is_playing = False
            self.is_paused = False
            self.lbl_file.config(text="Aucun fichier chargé")
            self.update_progress_display(0.0, "Arrêté")

        self.history = [e for e in self.history if os.path.abspath(e["path"]) != os.path.abspath(path)]
        self.save_history()
        self.refresh_table()

    def delete_selected_from_disk(self):
        path = self.get_selected_path()
        if not path:
            messagebox.showinfo("Sélection", "Sélectionnez un fichier à supprimer du disque.")
            return

        if not os.path.exists(path):
            messagebox.showwarning(
                "Fichier introuvable",
                f"Ce fichier n'existe déjà plus sur le disque :\n{path}\n\n"
                "Utilisez « Retirer de la liste » pour le supprimer de l'historique.",
            )
            return

        # Informations affichées pour contrôle
        pct = 0.0
        for e in self.history:
            if os.path.abspath(e["path"]) == os.path.abspath(path):
                pct = float(e.get("percent", 0.0))
                break
        try:
            size_mb = os.path.getsize(path) / (1024 * 1024)
        except Exception:
            size_mb = 0.0

        # 1re confirmation (réponse par défaut : Non)
        confirm = messagebox.askyesno(
            "Confirmation de suppression physique",
            "Supprimer DÉFINITIVEMENT ce fichier du disque ?\n"
            "(il ne sera pas placé dans la corbeille)\n\n"
            f"Fichier : {os.path.basename(path)}\n"
            f"Dossier : {os.path.dirname(path)}\n"
            f"Taille : {size_mb:.2f} Mo\n"
            f"Progression de lecture : {pct:.1f}%",
            icon="warning",
            default="no",
        )
        if not confirm:
            return

        # 2e confirmation si le fichier n'a pas été écouté en entier
        if pct < 100.0:
            confirm2 = messagebox.askyesno(
                "Fichier non écouté en entier",
                f"Ce fichier n'a été lu qu'à {pct:.1f}%.\n\n"
                "Êtes-vous vraiment sûr de vouloir le supprimer ?",
                icon="warning",
                default="no",
            )
            if not confirm2:
                return

        if self.current_path and os.path.abspath(self.current_path) == os.path.abspath(path):
            pygame.mixer.music.stop()
            pygame.mixer.music.unload()
            self.current_path = None
            self.is_playing = False
            self.is_paused = False
            self.lbl_file.config(text="Aucun fichier chargé")
            self.update_progress_display(0.0, "Arrêté")

        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception as e:
            messagebox.showerror("Erreur de suppression", f"Impossible de supprimer le fichier :\n{e}")
            return

        self.history = [e for e in self.history if os.path.abspath(e["path"]) != os.path.abspath(path)]
        self.save_history()
        self.refresh_table()

    # ---------------- Transcription (hors ligne, faster-whisper) ----------------
    def open_transcription_dialog(self):
        path = self.get_selected_path() or self.current_path
        if not path:
            messagebox.showinfo("Transcription", "Chargez ou sélectionnez d'abord un fichier audio.")
            return
        if not os.path.exists(path):
            messagebox.showerror("Fichier introuvable", f"Le fichier n'existe plus :\n{path}")
            return
        self.root.config(cursor="watch")
        self.root.update_idletasks()
        try:
            whisper_ok = load_whisper()
        finally:
            self.root.config(cursor="")
        if not whisper_ok:
            messagebox.showerror(
                "Module manquant",
                "La transcription nécessite le module faster-whisper.\n\n"
                "Installez-le avec :\n    pip install faster-whisper",
            )
            return

        win = tk.Toplevel(self.root)
        win.title(f"Transcription — {os.path.basename(path)}")
        win.geometry("760x560")
        win.minsize(600, 420)
        win.transient(self.root)

        q = queue.Queue()
        cancel = threading.Event()
        state = {"running": False, "closed": False}

        # --- Options ---
        model_choices = {
            "Très rapide, moins précis (tiny)": "tiny",
            "Rapide (base)": "base",
            "Équilibré, recommandé (small)": "small",
            "Très précis, plus lent (medium)": "medium",
        }
        lang_choices = {
            "Français": "fr",
            "Anglais": "en",
            "Russe": "ru",
            "Détection automatique": "auto",
        }

        # Si des modèles sont installés sur le poste, on ne propose que ceux-là
        local_choices = {lbl: c for lbl, c in model_choices.items() if find_local_model(c)}
        has_local = bool(local_choices)
        if has_local:
            model_choices = local_choices

        def label_for(choices, code, default_code):
            for lbl, c in choices.items():
                if c == code:
                    return lbl
            for lbl, c in choices.items():
                if c == default_code:
                    return lbl
            return next(iter(choices))

        top = ttk.Frame(win)
        top.pack(fill="x", padx=12, pady=(10, 4))

        ttk.Label(top, text="Qualité :").pack(side="left")
        model_var = tk.StringVar(
            value=label_for(model_choices, self.config.get("whisper_model", "small"), "small")
        )
        ttk.Combobox(
            top, textvariable=model_var, values=list(model_choices.keys()), state="readonly", width=30
        ).pack(side="left", padx=(4, 16))

        ttk.Label(top, text="Langue parlée :").pack(side="left")
        lang_var = tk.StringVar(
            value=label_for(lang_choices, self.config.get("whisper_lang", "fr"), "fr")
        )
        ttk.Combobox(
            top, textvariable=lang_var, values=list(lang_choices.keys()), state="readonly", width=20
        ).pack(side="left", padx=(4, 0))

        top2 = ttk.Frame(win)
        top2.pack(fill="x", padx=12, pady=(0, 2))

        ts_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top2, text="Ajouter l'heure (minutes:secondes) devant chaque phrase", variable=ts_var).pack(
            side="left"
        )

        btn_start = ttk.Button(top2, text="Lancer la transcription")
        btn_start.pack(side="right")

        ttk.Label(
            win,
            text=(
                "Plus la qualité est élevée, plus le texte est fidèle mais plus le calcul est long. "
                + ("Les modèles sont installés sur ce poste : aucun accès internet n'est nécessaire."
                   if has_local else
                   "Le premier lancement d'une qualité nécessite internet (téléchargement unique).")
            ),
            foreground="#666666",
            wraplength=720,
            justify="left",
        ).pack(fill="x", padx=12, pady=(2, 0))

        status_var = tk.StringVar(value="Prêt.")
        ttk.Label(win, textvariable=status_var, foreground="#335c81").pack(fill="x", padx=12, pady=(4, 2))

        progress = ttk.Progressbar(win, mode="determinate", maximum=100.0)
        progress.pack(fill="x", padx=12, pady=(0, 6))

        # --- Zone de texte ---
        text_frame = ttk.Frame(win)
        text_frame.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        txt = tk.Text(text_frame, wrap="word", font=("Segoe UI", 10), undo=True, height=8)
        sb = ttk.Scrollbar(text_frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # --- Boutons du bas ---
        bottom = ttk.Frame(win)
        bottom.pack(fill="x", padx=12, pady=(0, 10))

        def copy_text():
            content = txt.get("1.0", "end-1c")
            if not content.strip():
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
            status_var.set("Texte copié dans le presse-papiers.")

        def save_text():
            content = txt.get("1.0", "end-1c")
            if not content.strip():
                messagebox.showinfo("Transcription", "Aucun texte à enregistrer.", parent=win)
                return
            base = os.path.splitext(os.path.basename(path))[0]
            target = filedialog.asksaveasfilename(
                parent=win,
                title="Enregistrer la transcription",
                defaultextension=".txt",
                initialfile=base + ".txt",
                initialdir=os.path.dirname(path),
                filetypes=[("Fichier texte", "*.txt")],
            )
            if not target:
                return
            try:
                with open(target, "w", encoding="utf-8") as f:
                    f.write(content)
                status_var.set(f"Enregistré : {target}")
            except Exception as e:
                messagebox.showerror("Erreur", f"Impossible d'enregistrer :\n{e}", parent=win)

        def on_close_win():
            state["closed"] = True
            cancel.set()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", on_close_win)

        ttk.Button(bottom, text="Copier", command=copy_text).pack(side="left", padx=(0, 8))
        ttk.Button(bottom, text="Enregistrer en .txt", command=save_text).pack(side="left")
        ttk.Button(bottom, text="Fermer", command=on_close_win).pack(side="right")

        # Boutons du bas réservés en priorité (jamais coupés si la fenêtre est petite)
        text_frame.pack_forget()
        bottom.pack_forget()
        bottom.pack(side="bottom", fill="x", padx=12, pady=(0, 10))
        text_frame.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        win.update_idletasks()
        win.minsize(600, win.winfo_reqheight())
        win.geometry(f"{max(760, win.winfo_reqwidth())}x{max(560, win.winfo_reqheight() + 150)}")

        # --- Traitement en arrière-plan ---
        def worker(model_name, lang, with_ts):
            try:
                if self.whisper_model is None or self.whisper_model_name != model_name:
                    local_path = find_local_model(model_name)
                    if local_path:
                        q.put(("status", f"Chargement du modèle « {model_name} »..."))
                    else:
                        q.put(("status", f"Téléchargement du modèle « {model_name} » (accès internet requis)..."))
                    try:
                        self.whisper_model = WhisperModel(local_path or model_name, device="cpu", compute_type="int8")
                    except Exception as load_err:
                        if local_path:
                            raise
                        raise RuntimeError(
                            f"Le modèle « {model_name} » n'est pas installé sur ce poste et n'a pas pu être "
                            "téléchargé (accès internet absent ou bloqué par l'entreprise).\n\n"
                            "Choisissez une autre qualité, ou demandez à votre administrateur d'ajouter le modèle "
                            f"dans le dossier :\n{os.path.join(DATA_DIR, 'models', model_name)}\n\n"
                            f"Détail technique : {load_err}"
                        )
                    self.whisper_model_name = model_name

                q.put(("status", "Transcription en cours..."))
                lang_arg = None if lang == "auto" else lang
                try:
                    segments, info = self.whisper_model.transcribe(
                        path, language=lang_arg, vad_filter=True, beam_size=5
                    )
                except Exception as vad_err:
                    # Cas d'un .exe PyInstaller où silero_vad_*.onnx n'a pas été embarqué :
                    # on relance sans détection de silences.
                    msg = str(vad_err).lower()
                    if "silero" in msg or "no_suchfile" in msg or "onnx" in msg:
                        q.put(("status", "Détection de silences indisponible, transcription sans filtre..."))
                        segments, info = self.whisper_model.transcribe(
                            path, language=lang_arg, vad_filter=False, beam_size=5
                        )
                    else:
                        raise
                total = float(getattr(info, "duration", 0.0) or 0.0)

                for seg in segments:
                    if cancel.is_set():
                        q.put(("cancelled", None))
                        return
                    line = seg.text.strip()
                    if not line:
                        continue
                    if with_ts:
                        line = f"[{self.format_time(seg.start)}] {line}"
                    q.put(("seg", (line, float(seg.end), total)))
                q.put(("done", None))
            except Exception as e:
                q.put(("error", str(e)))

        def finish_ui(message):
            state["running"] = False
            btn_start.config(text="Lancer la transcription")
            status_var.set(message)

        def poll_queue():
            if state["closed"]:
                return
            try:
                while True:
                    kind, payload = q.get_nowait()
                    if kind == "status":
                        status_var.set(payload)
                    elif kind == "seg":
                        line, end, total = payload
                        txt.insert("end", line + "\n")
                        txt.see("end")
                        if total > 0:
                            progress["value"] = min(100.0, end / total * 100.0)
                            status_var.set(f"Transcription en cours... {progress['value']:.0f}%")
                    elif kind == "done":
                        progress["value"] = 100.0
                        finish_ui("Transcription terminée. Vous pouvez corriger le texte avant de l'enregistrer.")
                    elif kind == "cancelled":
                        finish_ui("Transcription annulée.")
                    elif kind == "error":
                        finish_ui("Erreur pendant la transcription.")
                        messagebox.showerror("Erreur de transcription", payload, parent=win)
            except queue.Empty:
                pass
            if state["running"] or not q.empty():
                win.after(100, poll_queue)

        def start_or_cancel():
            if state["running"]:
                cancel.set()
                status_var.set("Annulation en cours...")
                return

            model_code = model_choices.get(model_var.get(), "small")
            lang_code = lang_choices.get(lang_var.get(), "fr")
            self.config["whisper_model"] = model_code
            self.config["whisper_lang"] = lang_code
            self.save_config()

            cancel.clear()
            txt.delete("1.0", "end")
            progress["value"] = 0.0
            state["running"] = True
            btn_start.config(text="Annuler")
            threading.Thread(
                target=worker,
                args=(model_code, lang_code, ts_var.get()),
                daemon=True,
            ).start()
            win.after(100, poll_queue)

        btn_start.config(command=start_or_cancel)

    def on_close(self):
        self.save_history()
        self.close_hid_device()
        try:
            pygame.mixer.music.stop()
            pygame.mixer.music.unload()
        except Exception:
            pass
        for tmp in list(self.temp_wavs):
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
        self.root.destroy()


def show_splash(root):
    """Petite fenêtre d'attente avec curseur sablier. Renvoie (fenêtre, fonction_statut)."""
    splash = tk.Toplevel(root)
    splash.overrideredirect(True)
    splash.config(cursor="watch")

    w, h = 440, 140
    x = (splash.winfo_screenwidth() - w) // 2
    y = (splash.winfo_screenheight() - h) // 2
    splash.geometry(f"{w}x{h}+{x}+{y}")

    frame = tk.Frame(splash, bg="#ffffff", highlightbackground="#2563eb", highlightthickness=2, cursor="watch")
    frame.pack(fill="both", expand=True)

    tk.Label(
        frame, text="\u231B  Lecteur Olympus RS31H", font=("Segoe UI", 14, "bold"),
        bg="#ffffff", fg="#1e3a5f", cursor="watch",
    ).pack(pady=(18, 4))

    status_var = tk.StringVar(value="Démarrage en cours...")
    tk.Label(
        frame, textvariable=status_var, font=("Segoe UI", 10),
        bg="#ffffff", fg="#444444", cursor="watch",
    ).pack()

    tk.Label(
        frame, text=f"v{APP_VERSION}", font=("Segoe UI", 8),
        bg="#ffffff", fg="#888888", cursor="watch",
    ).pack(pady=(6, 0))

    def set_status(text):
        status_var.set(text)
        splash.update()

    splash.update()
    return splash, set_status


if __name__ == "__main__":
    if HAS_DND:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    root.withdraw()
    root.config(cursor="watch")

    splash, set_status = show_splash(root)
    try:
        set_status("Chargement du moteur audio...")
        load_heavy_modules()
        set_status("Initialisation de l'interface...")
        app = OlympusRS31HApp(root)
    finally:
        splash.destroy()
        root.config(cursor="")

    root.deiconify()
    root.lift()
    root.mainloop()