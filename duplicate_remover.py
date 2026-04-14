import sys
import os
import shutil
from pathlib import Path
from collections import defaultdict

from PIL import Image
import imagehash

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QLineEdit, QFileDialog, QSlider, QComboBox,
    QProgressBar, QTextEdit, QGroupBox, QCheckBox, QSplitter, QFrame,
    QSizePolicy, QSpacerItem
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QSize
from PyQt5.QtGui import QFont, QColor, QPalette, QIcon


SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tiff", ".gif"}


# ─── Worker Thread ────────────────────────────────────────────────────────────

class ScanWorker(QThread):
    progress     = pyqtSignal(int)          # 0–100
    log          = pyqtSignal(str)
    stats        = pyqtSignal(int, int, float)  # scanned, dups, mb_saved
    finished     = pyqtSignal()
    error        = pyqtSignal(str)

    def __init__(self, folder, threshold, action, recursive, hash_algo):
        super().__init__()
        self.folder     = folder
        self.threshold  = threshold
        self.action     = action        # "move" | "delete" | "report"
        self.recursive  = recursive
        self.hash_algo  = hash_algo     # "phash" | "dhash" | "ahash"
        self._abort     = False

    def abort(self):
        self._abort = True

    def _get_hash(self, path):
        img = Image.open(path).convert("RGB")
        if self.hash_algo == "dhash":
            return imagehash.dhash(img)
        elif self.hash_algo == "ahash":
            return imagehash.average_hash(img)
        else:
            return imagehash.phash(img)

    def run(self):
        try:
            folder = Path(self.folder)
            review_dir = folder / "_duplicates_review"

            # Collect all image files
            glob = "**/*" if self.recursive else "*"
            all_files = [
                p for p in folder.glob(glob)
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
                and "_duplicates_review" not in str(p)
            ]

            total = len(all_files)
            if total == 0:
                self.log.emit("No supported images found in folder.")
                self.finished.emit()
                return

            self.log.emit(f"Found {total} images. Building hash index...")

            # Hash all images
            hashes = {}
            for i, path in enumerate(all_files):
                if self._abort:
                    self.log.emit("Aborted by user.")
                    self.finished.emit()
                    return
                try:
                    hashes[path] = self._get_hash(path)
                except Exception as e:
                    self.log.emit(f"  [skip] {path.name} — {e}")
                self.progress.emit(int((i + 1) / total * 50))

            self.log.emit(f"Hashing done. Comparing {len(hashes)} images...")

            # Find duplicates
            paths   = list(hashes.keys())
            visited = set()
            groups  = []

            for i in range(len(paths)):
                if self._abort:
                    self.log.emit("Aborted by user.")
                    self.finished.emit()
                    return
                if paths[i] in visited:
                    continue
                group = [paths[i]]
                for j in range(i + 1, len(paths)):
                    if paths[j] in visited:
                        continue
                    diff = hashes[paths[i]] - hashes[paths[j]]
                    if diff <= self.threshold:
                        group.append(paths[j])
                        visited.add(paths[j])
                if len(group) > 1:
                    visited.add(paths[i])
                    groups.append(group)
                self.progress.emit(50 + int((i + 1) / len(paths) * 45))

            # Count duplicates (keep 1 per group)
            dup_files = [f for g in groups for f in g[1:]]
            total_bytes = sum(f.stat().st_size for f in dup_files if f.exists())
            mb_saved = total_bytes / (1024 * 1024)

            self.log.emit(f"Found {len(groups)} duplicate group(s) → {len(dup_files)} duplicate files")
            self.log.emit(f"Estimated space savings: {mb_saved:.1f} MB")

            if self.action == "report":
                self.log.emit("─── Dry run report ───")
                for g in groups:
                    self.log.emit(f"  Keep:   {g[0].name}")
                    for dup in g[1:]:
                        self.log.emit(f"  Dup:    {dup.name}")
                self.log.emit("No files were modified (report-only mode).")

            elif self.action == "move":
                review_dir.mkdir(exist_ok=True)
                moved = 0
                for dup in dup_files:
                    if self._abort:
                        break
                    dest = review_dir / dup.name
                    # Avoid name collision
                    if dest.exists():
                        stem, suffix = dup.stem, dup.suffix
                        counter = 1
                        while dest.exists():
                            dest = review_dir / f"{stem}_{counter}{suffix}"
                            counter += 1
                    shutil.move(str(dup), str(dest))
                    moved += 1
                self.log.emit(f"Moved {moved} files → {review_dir}")

            elif self.action == "delete":
                deleted = 0
                for dup in dup_files:
                    if self._abort:
                        break
                    dup.unlink(missing_ok=True)
                    deleted += 1
                self.log.emit(f"Deleted {deleted} duplicate files.")

            self.progress.emit(100)
            self.stats.emit(total, len(dup_files), mb_saved)
            self.log.emit("✓ Done.")

        except Exception as e:
            self.error.emit(str(e))
        finally:
            self.finished.emit()


# ─── Main Window ──────────────────────────────────────────────────────────────

class DuplicateRemover(QMainWindow):
    def __init__(self):
        super().__init__()
        self.worker = None
        self.setWindowTitle("Duplicate Photo Remover")
        self.setMinimumSize(720, 600)
        self._build_ui()
        self._apply_theme()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        # ── Title
        title = QLabel("Duplicate Photo Remover")
        title.setObjectName("title")
        root.addWidget(title)

        sub = QLabel("Scans a folder and removes visually duplicate images using perceptual hashing.")
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # ── Folder selection
        folder_box = QGroupBox("Folder")
        fl = QHBoxLayout(folder_box)
        self.folder_input = QLineEdit()
        self.folder_input.setPlaceholderText("Select a folder containing photos...")
        fl.addWidget(self.folder_input)
        browse_btn = QPushButton("Browse")
        browse_btn.setObjectName("browse")
        browse_btn.clicked.connect(self._browse)
        fl.addWidget(browse_btn)
        root.addWidget(folder_box)

        # ── Settings
        settings_box = QGroupBox("Settings")
        sl = QVBoxLayout(settings_box)

        # Hash algo
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Hash algorithm"))
        self.algo_combo = QComboBox()
        self.algo_combo.addItems(["phash — perceptual (recommended)", "dhash — difference", "ahash — average"])
        row1.addWidget(self.algo_combo, 1)
        sl.addLayout(row1)

        # Threshold
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Sensitivity threshold"))
        self.thresh_slider = QSlider(Qt.Horizontal)
        self.thresh_slider.setRange(0, 20)
        self.thresh_slider.setValue(8)
        self.thresh_slider.setTickInterval(2)
        self.thresh_slider.setTickPosition(QSlider.TicksBelow)
        self.thresh_slider.valueChanged.connect(self._update_thresh_label)
        row2.addWidget(self.thresh_slider, 1)
        self.thresh_label = QLabel("8  (medium)")
        self.thresh_label.setObjectName("thresh_label")
        self.thresh_label.setMinimumWidth(110)
        row2.addWidget(self.thresh_label)
        sl.addLayout(row2)

        hint = QLabel("0 = exact match only  ·  ≤6 strict  ·  8–10 medium  ·  ≥14 loose (may catch resized/recompressed)")
        hint.setObjectName("hint")
        sl.addWidget(hint)

        # Action + subfolders
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Action on duplicates"))
        self.action_combo = QComboBox()
        self.action_combo.addItems([
            "Move to _duplicates_review folder (safe)",
            "Delete immediately",
            "Report only (dry run)"
        ])
        row3.addWidget(self.action_combo, 1)
        sl.addLayout(row3)

        self.recursive_cb = QCheckBox("Include subfolders recursively")
        self.recursive_cb.setChecked(True)
        sl.addWidget(self.recursive_cb)

        root.addWidget(settings_box)

        # ── Stats bar
        stats_row = QHBoxLayout()
        self.stat_scanned = self._stat_card("—", "photos scanned")
        self.stat_dups    = self._stat_card("—", "duplicates found")
        self.stat_saved   = self._stat_card("—", "MB freed")
        stats_row.addWidget(self.stat_scanned[0])
        stats_row.addWidget(self.stat_dups[0])
        stats_row.addWidget(self.stat_saved[0])
        root.addLayout(stats_row)

        # ── Progress
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        root.addWidget(self.progress_bar)

        # ── Log
        log_box = QGroupBox("Log")
        ll = QVBoxLayout(log_box)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setObjectName("log")
        self.log_view.setPlaceholderText("Output will appear here...")
        ll.addWidget(self.log_view)
        root.addWidget(log_box, 1)

        # ── Buttons
        btn_row = QHBoxLayout()
        self.run_btn = QPushButton("▶  Run Scan")
        self.run_btn.setObjectName("run")
        self.run_btn.clicked.connect(self._run)
        self.stop_btn = QPushButton("■  Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        clear_btn = QPushButton("Clear log")
        clear_btn.clicked.connect(self.log_view.clear)
        btn_row.addWidget(self.run_btn)
        btn_row.addWidget(self.stop_btn)
        btn_row.addStretch()
        btn_row.addWidget(clear_btn)
        root.addLayout(btn_row)

    def _stat_card(self, val, label):
        frame = QFrame()
        frame.setObjectName("stat_card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        val_lbl = QLabel(val)
        val_lbl.setObjectName("stat_val")
        lbl = QLabel(label)
        lbl.setObjectName("stat_lbl")
        layout.addWidget(val_lbl)
        layout.addWidget(lbl)
        return frame, val_lbl, lbl

    def _apply_theme(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background: #0f0f11;
                color: #e8e6e1;
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
            }
            QLabel#title {
                font-size: 22px;
                font-weight: 600;
                color: #f0ede8;
            }
            QLabel#subtitle {
                color: #7a7870;
                font-size: 13px;
                margin-bottom: 4px;
            }
            QGroupBox {
                border: 1px solid #2a2a2e;
                border-radius: 8px;
                margin-top: 8px;
                padding: 10px;
                color: #a0a0a0;
                font-size: 12px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
                color: #6b6968;
                font-size: 11px;
                text-transform: uppercase;
                letter-spacing: 1px;
            }
            QLineEdit, QComboBox, QTextEdit {
                background: #18181b;
                border: 1px solid #2e2e33;
                border-radius: 6px;
                padding: 6px 10px;
                color: #e8e6e1;
                selection-background-color: #3a3a4a;
            }
            QLineEdit:focus, QComboBox:focus {
                border-color: #5a5af0;
            }
            QComboBox::drop-down {
                border: none;
                width: 24px;
            }
            QComboBox::down-arrow {
                width: 10px;
                height: 10px;
            }
            QSlider::groove:horizontal {
                height: 4px;
                background: #2e2e33;
                border-radius: 2px;
            }
            QSlider::handle:horizontal {
                background: #5a5af0;
                width: 16px;
                height: 16px;
                margin: -6px 0;
                border-radius: 8px;
            }
            QSlider::sub-page:horizontal {
                background: #5a5af0;
                border-radius: 2px;
            }
            QProgressBar {
                border: 1px solid #2e2e33;
                border-radius: 6px;
                background: #18181b;
                height: 20px;
                text-align: center;
                color: #e8e6e1;
            }
            QProgressBar::chunk {
                background: #5a5af0;
                border-radius: 5px;
            }
            QFrame#stat_card {
                background: #18181b;
                border: 1px solid #2a2a2e;
                border-radius: 8px;
            }
            QLabel#stat_val {
                font-size: 24px;
                font-weight: 600;
                color: #f0ede8;
            }
            QLabel#stat_lbl {
                font-size: 11px;
                color: #5a5a60;
            }
            QLabel#thresh_label {
                color: #5a5af0;
                font-weight: 600;
                font-size: 12px;
            }
            QLabel#hint {
                color: #4a4a50;
                font-size: 11px;
                font-style: italic;
            }
            QPushButton {
                background: #1e1e22;
                border: 1px solid #2e2e33;
                border-radius: 6px;
                padding: 7px 16px;
                color: #c8c6c1;
                font-size: 13px;
            }
            QPushButton:hover {
                background: #28282e;
                border-color: #4a4a55;
            }
            QPushButton:disabled {
                color: #3a3a40;
                border-color: #22222a;
            }
            QPushButton#run {
                background: #5a5af0;
                border-color: #5a5af0;
                color: #ffffff;
                font-weight: 600;
            }
            QPushButton#run:hover {
                background: #6e6ef5;
            }
            QPushButton#browse {
                min-width: 80px;
            }
            QTextEdit#log {
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 12px;
                color: #8a9a8a;
                background: #0c0c0e;
                border-color: #1e1e22;
            }
            QCheckBox {
                color: #a0a09a;
                spacing: 6px;
            }
            QCheckBox::indicator {
                width: 14px;
                height: 14px;
                border: 1px solid #3a3a40;
                border-radius: 3px;
                background: #18181b;
            }
            QCheckBox::indicator:checked {
                background: #5a5af0;
                border-color: #5a5af0;
            }
        """)

    def _update_thresh_label(self, val):
        if val == 0:
            desc = "exact only"
        elif val <= 4:
            desc = "strict"
        elif val <= 10:
            desc = "medium"
        elif val <= 15:
            desc = "loose"
        else:
            desc = "very loose"
        self.thresh_label.setText(f"{val}  ({desc})")

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Photo Folder")
        if folder:
            self.folder_input.setText(folder)

    def _log(self, msg):
        self.log_view.append(msg)

    def _run(self):
        folder = self.folder_input.text().strip()
        if not folder or not os.path.isdir(folder):
            self._log("⚠  Please select a valid folder first.")
            return

        threshold = self.thresh_slider.value()
        algo_map  = {0: "phash", 1: "dhash", 2: "ahash"}
        algo      = algo_map[self.algo_combo.currentIndex()]
        action_map = {0: "move", 1: "delete", 2: "report"}
        action    = action_map[self.action_combo.currentIndex()]
        recursive = self.recursive_cb.isChecked()

        # Reset UI
        self.progress_bar.setValue(0)
        self.stat_scanned[1].setText("—")
        self.stat_dups[1].setText("—")
        self.stat_saved[1].setText("—")
        self.log_view.clear()
        self._log(f"Starting scan: {folder}")
        self._log(f"Algorithm: {algo}  |  Threshold: {threshold}  |  Action: {action}  |  Recursive: {recursive}")
        self._log("─" * 50)

        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

        self.worker = ScanWorker(folder, threshold, action, recursive, algo)
        self.worker.progress.connect(self.progress_bar.setValue)
        self.worker.log.connect(self._log)
        self.worker.stats.connect(self._update_stats)
        self.worker.error.connect(lambda e: self._log(f"ERROR: {e}"))
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _stop(self):
        if self.worker:
            self.worker.abort()

    def _update_stats(self, scanned, dups, mb):
        self.stat_scanned[1].setText(str(scanned))
        self.stat_dups[1].setText(str(dups))
        self.stat_saved[1].setText(f"{mb:.1f}")

    def _on_finished(self):
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)


# ─── Entry ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = DuplicateRemover()
    win.show()
    sys.exit(app.exec_())
