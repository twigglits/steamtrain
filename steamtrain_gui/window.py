"""The settings window: the only surface steamtrain has, and the only thing
that can run it.

There is no tray icon and no background presence. Scheduled runs are a timer
inside this process, so "is steamtrain running?" has one answer a person can
check without a terminal: the window is open, or it is not. Close it and
nothing of steamtrain is left running.
"""

from html import escape

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox, QProgressBar,
    QPushButton, QRadioButton, QTableView, QTabWidget, QVBoxLayout, QWidget,
)

from . import client, models
from .qtclient import CoreRunner

# Half an hour, the interval the systemd timer this replaces used: long enough
# that a scheduled run costs nothing noticeable, short enough to catch a game
# installed while you were playing another one.
SCHEDULE_INTERVAL_MS = 30 * 60 * 1000

VENDOR_LABELS = [
    ("auto", "Detect automatically"),
    ("nvidia", "NVIDIA"),
    ("amd", "AMD"),
    ("intel", "Intel"),
]


class Banner(QLabel):
    """A plain-language explanation of why something is blocked.

    Carries an icon and words, never colour alone - the state has to survive
    being read by someone who cannot distinguish the shade.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setContentsMargins(8, 8, 8, 8)
        self.hide()

    def show_message(self, text, severity="info"):
        prefix = {"info": "ℹ", "warning": "⚠", "error": "✖"}.get(severity, "ℹ")
        self.setText(f"{prefix}  {text}")
        self.setAccessibleName(f"{severity}: {text}")
        self.show()

    def clear_message(self):
        self.clear()
        self.hide()


class FirstRunDialog(QDialog):
    """Confirm what steamtrain detected, or correct the GPU vendor.

    Shown only when no config file exists yet, which the Core reports as
    `config_exists` rather than the interface guessing from a path.
    """

    def __init__(self, profile, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Welcome to steamtrain")
        self._profile = profile or {}
        self._buttons = []

        layout = QVBoxLayout(self)
        intro = QLabel(
            "steamtrain sets Steam launch options to suit <b>this</b> machine. "
            "Here is what it detected — correct the GPU if it got it wrong.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        detected = QGroupBox("Detected")
        form = QFormLayout(detected)
        gpu = self._profile.get("gpu_name") or "unknown"
        driver = self._profile.get("gpu_driver") or ""
        form.addRow("System:", QLabel(self._profile.get("distro", "unknown")))
        form.addRow("Session:", QLabel(
            f"{self._profile.get('desktop', 'unknown')} "
            f"({self._profile.get('session', 'unknown')})"))
        form.addRow("Graphics:", QLabel(
            f"{gpu} [{self._profile.get('gpu_vendor', 'unknown')}]"
            + (f" {driver}" if driver else "")))
        form.addRow("Helpers:", QLabel(
            f"gamemode: {'yes' if self._profile.get('has_gamemode') else 'no'}   "
            f"MangoHud: {'yes' if self._profile.get('has_mangohud') else 'no'}"))
        layout.addWidget(detected)

        choice = QGroupBox("Graphics vendor")
        choice_layout = QVBoxLayout(choice)
        detected_vendor = self._profile.get("gpu_vendor", "unknown")
        for value, label in VENDOR_LABELS:
            button = QRadioButton(label)
            button.setProperty("vendor", value)
            if value == "auto":
                button.setChecked(True)
                if detected_vendor != "unknown":
                    button.setText(f"{label} — currently {detected_vendor}")
            choice_layout.addWidget(button)
            self._buttons.append(button)
        if detected_vendor == "unknown":
            warn = QLabel("Autodetection failed. Pick the GPU that drives your games.")
            warn.setWordWrap(True)
            choice_layout.addWidget(warn)
        layout.addWidget(choice)

        note = QLabel(
            "Nothing is written to Steam yet. You choose when to apply, and "
            "steamtrain never overwrites options you set yourself.")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def chosen_vendor(self):
        for button in self._buttons:
            if button.isChecked():
                return button.property("vendor")
        return "auto"


class MigrationDialog(QDialog):
    """Blocking explanation of a legacy install, with a one-click repair.

    Lists every path before removing anything: a dialog that deletes files it
    did not name is not consent.
    """

    def __init__(self, finding, parent=None):
        super().__init__(parent)
        self.setWindowTitle("An old steamtrain install is in the way")
        self._finding = finding

        layout = QVBoxLayout(self)
        explain = QLabel(
            "<b>The steamtrain you installed is not the one running.</b><br><br>"
            "An older install under your home directory takes precedence over "
            "the packaged one, so the package cannot do anything until it is "
            "removed. This is silent otherwise — nothing would have told you.")
        explain.setWordWrap(True)
        layout.addWidget(explain)

        layout.addWidget(QLabel("These will be removed:"))
        for path in finding.get("paths", []):
            item = QLabel(f"    {path}")
            item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(item)

        keep = QLabel(
            "Your settings and history are <b>not</b> touched: "
            "<code>~/.config/steamtrain</code> and "
            "<code>~/.local/state/steamtrain</code> are left exactly as they are, "
            "so options steamtrain already set stay revertible.")
        keep.setWordWrap(True)
        layout.addWidget(keep)

        buttons = QDialogButtonBox()
        self.migrate_button = buttons.addButton(
            "Remove old install", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Not now", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _listed(names):
    """'A', 'A and B', 'A, B and C'."""
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


class SuggestionsPanel(QWidget):
    """Launch options other players use for each game, and accepting them.

    Shows what `steamtrain suggest` reports and asks the window to run
    `steamtrain accept`; it never writes anything itself. Accepted options are
    written by the next apply, like everything else steamtrain sets.
    """

    acceptRequested = pyqtSignal(list)   # [(appid, [flag, ...]), ...]
    removeRequested = pyqtSignal(list)
    refreshRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy = False
        self._loaded = False
        layout = QVBoxLayout(self)

        self.summary = QLabel("Suggestions have not been checked yet.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.machine = QLabel("")
        self.machine.setWordWrap(True)
        self.machine.setToolTip(
            "What steamtrain detected on this computer and uses to pick and fill "
            "in suggestions.")
        layout.addWidget(self.machine)

        # What the listed options need installed, and which word in the
        # launch options stands for which program. Shown whenever an option
        # needs one, also while its row is hidden, because a missing program
        # is the one reason the user can do something about.
        self.helpers = QLabel("")
        self.helpers.setWordWrap(True)
        self.helpers.setTextFormat(Qt.TextFormat.RichText)
        self.helpers.setFrameShape(QFrame.Shape.StyledPanel)
        self.helpers.setContentsMargins(8, 6, 8, 6)
        self.helpers.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.helpers.hide()
        layout.addWidget(self.helpers)

        self.show_blocked = QCheckBox("Also show options that don't apply here, with the reason")
        self.show_blocked.toggled.connect(self._on_show_blocked)
        layout.addWidget(self.show_blocked)

        self.model = models.SuggestionTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        # Status gets the spare width: it says whether and why an option
        # applies, and must not be the column that gets cut off.
        header = self.table.horizontalHeader()
        for column in (models.SUG_COL_GAME, models.SUG_COL_OPTION, models.SUG_COL_KIND,
                       models.SUG_COL_EVIDENCE):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(models.SUG_COL_STATUS, QHeaderView.ResizeMode.Stretch)
        self.table.selectionModel().selectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, stretch=1)

        row = QHBoxLayout()
        self.accept_button = QPushButton("Accept selected")
        self.accept_button.setToolTip(
            "Add the selected options to these games. steamtrain writes them on "
            "the next apply. Accepting an option again after the game updated "
            "keeps it for the new version.")
        self.accept_button.clicked.connect(lambda: self._request(self.acceptRequested, True))
        self.remove_button = QPushButton("Remove selected")
        self.remove_button.setToolTip("Stop adding the selected accepted options.")
        self.remove_button.clicked.connect(lambda: self._request(self.removeRequested, False))
        self.refresh_button = QPushButton("Check again")
        self.refresh_button.clicked.connect(self.refreshRequested.emit)
        row.addWidget(self.accept_button)
        row.addWidget(self.remove_button)
        row.addStretch(1)
        row.addWidget(self.refresh_button)
        layout.addLayout(row)

        note = QLabel(
            "Suggestions come from ProtonDB reports by people with hardware like "
            "yours. Nothing changes until you accept an option and steamtrain "
            "applies, and options you set yourself are never touched.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._update_buttons()

    @property
    def loaded(self):
        return self._loaded

    def set_busy(self, busy):
        self._busy = busy
        self._update_buttons()

    def selected_rows(self):
        return [self.model.row(index.row())
                for index in self.table.selectionModel().selectedRows()]

    def _request(self, signal, accept):
        by_game = {}
        for row in self.selected_rows():
            if (row.acceptable if accept else row.accepted):
                by_game.setdefault(row.appid, []).append(row.flag)
        if by_game:
            signal.emit(sorted(by_game.items()))

    def _update_buttons(self, *_):
        rows = self.selected_rows()
        self.accept_button.setEnabled(not self._busy and any(r.acceptable for r in rows))
        self.remove_button.setEnabled(not self._busy and any(r.accepted for r in rows))
        self.refresh_button.setEnabled(not self._busy)

    def _on_show_blocked(self, checked):
        self.model.set_show_blocked(checked)
        self._update_buttons()

    def set_run(self, run):
        """Show one `suggest` run."""
        self._loaded = True
        self.model.set_rows(models.suggestion_rows_from_run(run))
        self._update_buttons()
        result = run.result or {}
        data = result.get("data") or {}
        status = data.get("status")
        local = result.get("local") or {}
        self.machine.setText(self._describe_machine(result.get("gpu_key"), local))
        self._show_helpers(models.helper_notes(self.model.all_rows))
        if status not in (client.DATA_OK, client.DATA_STALE):
            self.summary.setText(models.DATA_STATUS_TEXT.get(
                status, f"No suggestions (steamtrain reported {status!r})."))
            return
        rows = self.model.all_rows
        games = len({row.appid for row in rows})
        applicable = sum(1 for row in rows if row.acceptable)
        accepted = sum(1 for row in rows if row.accepted)
        parts = [f"{_plural(applicable, 'option')} to consider across "
                 f"{_plural(games, 'game')}, {accepted} accepted"]
        if self.model.hidden_count:
            parts.append(f"{self.model.hidden_count} that don't apply here hidden")
        text = "; ".join(parts) + "."
        through = data.get("through")
        if through:
            text += f" Reports up to {through}."
        if status == client.DATA_STALE:
            text += " " + models.DATA_STATUS_TEXT[client.DATA_STALE]
        updated = self.model.updated_accepted()
        if updated:
            text += (f"\nℹ  {_plural(len(updated), 'accepted option')} "
                     f"{'is' if len(updated) == 1 else 'are'} for a game that has "
                     "updated since. Accept again to keep, or remove.")
        stale = [row for row in self.model.stale_accepted() if not row.withheld]
        if stale:
            text += (f"\n⚠  {_plural(len(stale), 'accepted option')} no longer "
                     "apply on this computer. steamtrain still writes them; see "
                     "Status, and remove them if you no longer want them.")
        withheld = [row for row in self.model.stale_accepted() if row.withheld]
        if withheld:
            names = sorted({models.helper_name(row.program) for row in withheld})
            text += (f"\n⚠  {_plural(len(withheld), 'accepted option')} "
                     f"{'is' if len(withheld) == 1 else 'are'} left out of the "
                     f"launch options until {_listed(names)} "
                     f"{'is' if len(names) == 1 else 'are'} installed.")
        self.summary.setText(text)

    def _show_helpers(self, notes):
        """The legend: one line per helper program the options need."""
        if not notes:
            self.helpers.clear()
            self.helpers.hide()
            return
        intro = ("Some launch options start with the name of a helper program "
                 "and run the game through it. steamtrain only offers one "
                 f"whose program is installed: {models.WHY_INSTALLED}.")
        lines = [escape(intro)] + [
            f"{note.mark}&nbsp; <b><code>{escape(note.program)}</code></b> "
            f"{escape(note.sentence)}" for note in notes]
        self.helpers.setText("<br>".join(lines))
        # read out as written, without the markup
        self.helpers.setAccessibleName(" ".join([intro] + [note.text for note in notes]))
        self.helpers.show()

    @staticmethod
    def _describe_machine(gpu_key, local):
        parts = []
        if gpu_key:
            parts.append(f"GPU: {gpu_key}"
                         + (f" ({local['gpu_series']})" if local.get("gpu_series") else ""))
        if local.get("cpu_class"):
            parts.append(f"CPU: {local['cpu_class']}")
        display = local.get("display") or {}
        if display.get("width"):
            parts.append(f"display: {display['width']}×{display['height']} "
                         f"at {display.get('refresh')} Hz")
        return ("This computer: " + ", ".join(parts)) if parts else ""


class MainWindow(QMainWindow):
    quitRequested = pyqtSignal()

    def __init__(self, gui_version, core_version, parent=None):
        super().__init__(parent)
        self.setWindowTitle("steamtrain")
        self.resize(1000, 640)

        self._gui_version = gui_version
        self._core_version = core_version
        self._degraded = False
        self._last_run = None
        # The command of the run in flight, and runs waiting for it to end:
        # one Core command at a time, each result handled by what started it.
        self._command = None
        self._queue = []
        self._accept_notes = []

        self.runner = CoreRunner(self)
        self.runner.finished.connect(self._on_run_finished)
        self.runner.failed.connect(self._on_run_failed)
        self.runner.record.connect(self._on_record)
        self.runner.busyChanged.connect(self._on_busy_changed)

        # Scheduled runs are this timer and nothing else, and it runs for as
        # long as the window does. There is no switch because opening the
        # window is the switch: one fact, visible on screen, with no stored
        # preference that could disagree with it.
        self.schedule = QTimer(self)
        self.schedule.setInterval(SCHEDULE_INTERVAL_MS)
        self.schedule.timeout.connect(self._scheduled_run)
        self.schedule.start()

        self._build()
        self._update_schedule_row()
        # Deferred rather than called here: starting a worker before the event
        # loop exists races with teardown if the process never reaches exec().
        QTimer.singleShot(0, self.refresh)

    # ---------------------------------------------------------------- build

    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        self.banner = Banner()
        layout.addWidget(self.banner)

        layout.addWidget(self._build_status())
        layout.addLayout(self._build_actions())

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.hide()
        layout.addWidget(self.progress)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, stretch=1)

        self.model = models.GameTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setSectionResizeMode(
            models.COL_NAME, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            models.COL_CURRENT, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            models.COL_PROPOSED, QHeaderView.ResizeMode.Stretch)
        # Status is short and load-bearing: it must never be the column that
        # gets truncated, because it is what tells the user whether their own
        # hand-set value is being preserved.
        self.table.horizontalHeader().setSectionResizeMode(
            models.COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        self.tabs.addTab(self.table, "Launch options")

        self.suggestions = SuggestionsPanel()
        self.suggestions.refreshRequested.connect(self.check_suggestions)
        self.suggestions.acceptRequested.connect(lambda items: self._accept(items, False))
        self.suggestions.removeRequested.connect(lambda items: self._accept(items, True))
        self.tabs.addTab(self.suggestions, "Suggestions")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._build_shortcuts()

    def _build_status(self):
        box = QGroupBox("Status")
        form = QFormLayout(box)

        self.schedule_label = QLabel("")
        self.schedule_label.setWordWrap(True)
        self.schedule_label.setToolTip(
            "Newly installed games get their launch options every 30 minutes "
            "while this window is open. Close it and nothing of steamtrain "
            "runs.")
        form.addRow("Scheduled runs:", self.schedule_label)

        self.steam_label = QLabel("—")
        form.addRow("Steam:", self.steam_label)

        self.managed_label = QLabel("—")
        form.addRow("Managed options:", self.managed_label)

        core = self._core_version or "unknown"
        self.version_label = QLabel(f"interface {self._gui_version}, core {core}")
        self.version_label.setToolTip(
            "Packages installed from a release file do not update themselves. "
            "Quote these versions when reporting a problem.")
        form.addRow("Version:", self.version_label)
        return box

    def _build_actions(self):
        row = QHBoxLayout()
        self.dry_run_button = QPushButton("Dry run")
        self.dry_run_button.setToolTip("Show what would change. Writes nothing.")
        self.dry_run_button.clicked.connect(self.dry_run)

        self.apply_button = QPushButton("Apply now")
        self.apply_button.setToolTip("Write the proposed launch options.")
        self.apply_button.clicked.connect(self.apply_now)

        self.revert_button = QPushButton("Revert")
        self.revert_button.setToolTip(
            "Clear every option steamtrain set, back to empty.")
        self.revert_button.clicked.connect(self.revert)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)

        row.addWidget(self.dry_run_button)
        row.addWidget(self.apply_button)
        row.addWidget(self.revert_button)
        row.addStretch(1)
        row.addWidget(self.refresh_button)
        return row

    def _build_shortcuts(self):
        for text, sequence, slot in (
            ("&Refresh", QKeySequence.StandardKey.Refresh, self.refresh),
            ("&Apply now", QKeySequence("Ctrl+Return"), self.apply_now),
            ("&Dry run", QKeySequence("Ctrl+D"), self.dry_run),
            ("&Quit", QKeySequence.StandardKey.Quit, self.quitRequested.emit),
        ):
            action = QAction(text, self)
            action.setShortcut(sequence)
            action.triggered.connect(slot)
            self.addAction(action)

    # -------------------------------------------------------------- actions

    def refresh(self):
        self._start(["scan"], "Reading your library…")

    def dry_run(self):
        self._start(["apply", "--dry-run"], "Working out what would change…")

    def apply_now(self):
        self._start(["apply"], "Writing launch options…")

    def revert(self):
        managed = len(self._managed())
        confirm = QMessageBox(self)
        confirm.setWindowTitle("Revert launch options")
        confirm.setIcon(QMessageBox.Icon.Question)
        confirm.setText(
            f"Clear the launch options steamtrain set for {managed} "
            f"{'game' if managed == 1 else 'games'}?")
        confirm.setInformativeText(
            "Options you set yourself are not touched. steamtrain can set "
            "them again afterwards.")
        confirm.setStandardButtons(
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes)
        confirm.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if confirm.exec() == QMessageBox.StandardButton.Yes:
            self._start(["revert"], "Reverting…")

    def check_suggestions(self):
        self._start(["suggest"], "Checking suggestions for your games…")

    def _accept(self, items, remove):
        """Accept (or remove) flags, one `steamtrain accept` per game, then a
        dry run and a fresh check to show the result. Nothing reaches Steam
        until the user applies."""
        if self.runner.busy or self._degraded:
            return
        self._accept_notes = []
        for appid, flags in items:
            self._queue.append(
                (["accept", appid, *flags, *(["--remove"] if remove else [])],
                 "Removing…" if remove else "Accepting…"))
        # a dry run shows the resulting launch options in the other tab,
        # before anything is written
        self._queue.append((["apply", "--dry-run"], "Working out what would change…"))
        self._queue.append((["suggest"], "Checking suggestions for your games…"))
        self._start_next()

    def _start_next(self):
        if self._queue and not self.runner.busy:
            args, text = self._queue.pop(0)
            self._start(args, text)

    def _on_tab_changed(self, index):
        if self.tabs.widget(index) is self.suggestions and not self.suggestions.loaded:
            if self.runner.busy:
                self._queue.append((["suggest"], "Checking suggestions for your games…"))
            else:
                self.check_suggestions()

    def _start(self, args, busy_text):
        if self._degraded:
            return
        self.progress.setRange(0, 0)
        self.progress.setFormat(busy_text)
        self.progress.show()
        if self.runner.start(args):
            self._command = args[0]
        else:
            self.progress.hide()

    def _managed(self):
        if self._last_run is None:
            return {}
        result = self._last_run.result or {}
        return result.get("managed", {}) or {}

    # --------------------------------------------------------------- events

    def _on_record(self, record):
        if record.get("kind") == client.KIND_PROGRESS:
            total = record.get("total") or 0
            done = record.get("done") or 0
            if total:
                self.progress.setRange(0, total)
                self.progress.setValue(done)
                self.progress.setFormat(f"%v of %m (%p%)")

    def _on_busy_changed(self, busy):
        for button in (self.dry_run_button, self.apply_button,
                       self.revert_button, self.refresh_button):
            button.setEnabled(not busy and not self._degraded)
        self.suggestions.set_busy(busy or self._degraded)
        if not busy:
            self.progress.hide()
        self._apply_guardrail_state()

    def _on_run_finished(self, run):
        command, self._command = self._command, None
        if command == "suggest":
            self.suggestions.set_run(run)
            self._show_accept_notes()
        elif command == "accept":
            self._note_accept(run)
        else:
            self._on_launch_run(run)
        # after the dispatch above, so a queued run cannot be mistaken for
        # the one that just ended
        QTimer.singleShot(0, self._start_next)

    def _note_accept(self, run):
        """Collect what one `accept` did, shown once suggestions refresh."""
        result = run.result or {}
        for item in result.get("refused") or []:
            reason = models.BLOCKED_TEXT.get(item.get("reason"), item.get("reason"))
            self._accept_notes.append(
                (f"{item.get('flag')} was not accepted: {reason}.", "warning"))
        if run.ok and result.get("added"):
            self._accept_notes.append((
                f"Accepted {', '.join(result['added'])}. steamtrain adds "
                f"{'it' if len(result['added']) == 1 else 'them'} on the next "
                "apply (Apply now, or the scheduled run).", "info"))
        elif run.ok:
            self._accept_notes.append((
                "Removed. The next apply takes it out of the launch options.", "info"))
        elif not result.get("refused"):
            self._accept_notes.append(
                (run.message or "steamtrain could not accept that.", "error"))

    def _show_accept_notes(self):
        if not self._accept_notes:
            return
        worst = max((severity for _, severity in self._accept_notes),
                    key=["info", "warning", "error"].index)
        self.banner.show_message(" ".join(text for text, _ in self._accept_notes), worst)
        self._accept_notes = []

    def _on_launch_run(self, run):
        self._last_run = run
        self.model.set_rows(models.rows_from_run(run))
        self.table.setColumnHidden(models.COL_ACCOUNT, not self.model.multi_account)

        result = run.result or {}
        if run.blocked:
            self.banner.show_message(
                run.message or "steamtrain declined to write.", "warning")
        elif not run.ok:
            self.banner.show_message(
                run.message or "steamtrain reported a problem.", "error")
        else:
            self.banner.clear_message()

        if "managed" in result:
            count = len(result["managed"])
            self.managed_label.setText(
                f"{count} {'option' if count == 1 else 'options'}")
        elif "counts" in result:
            counts = result["counts"]
            self.managed_label.setText(
                ", ".join(f"{models.STATUS_TEXT.get(k, k).lower()}: {v}"
                          for k, v in counts.items() if v))

        if "steam_running" in result:
            self._set_steam_running(bool(result["steam_running"]))

    def _on_run_failed(self, message):
        self._command = None
        self._queue.clear()
        self.banner.show_message(message, "error")

    def _set_steam_running(self, running):
        self.steam_label.setText("running" if running else "not running")
        self._steam_running = running
        self._apply_guardrail_state()

    def _apply_guardrail_state(self):
        running = getattr(self, "_steam_running", False)
        if running and not self.runner.busy:
            self.apply_button.setEnabled(False)
            self.revert_button.setEnabled(False)
            self.apply_button.setToolTip(
                "Steam is running. It rewrites its config when it exits, which "
                "would discard anything written now. Close Steam to enable this.")
            if not self.banner.isVisible():
                self.banner.show_message(
                    "Steam is running, so launch options cannot be written yet. "
                    "Close Steam and try again — the scheduled run retries "
                    "automatically.", "info")
        elif not self.runner.busy and not self._degraded:
            self.apply_button.setEnabled(True)
            self.revert_button.setEnabled(True)
            self.apply_button.setToolTip("Write the proposed launch options.")

    # ------------------------------------------------------------- scheduling

    def _update_schedule_row(self):
        # Says what is happening, not what was configured: this row is read
        # back from the timer, so it cannot claim a run that is not coming.
        text = ("every 30 minutes, for as long as this window stays open"
                if self.schedule.isActive() else
                "stopped — press Apply when you want a run")
        self.schedule_label.setText(text)
        self.schedule_label.setAccessibleName(f"Scheduled runs: {text}")

    def _scheduled_run(self):
        """Apply, unless the user is already driving the Core by hand.

        Skipped rather than queued: the next tick is half an hour away and
        applying twice would only repeat work that is idempotent anyway.
        """
        if self.runner.busy or self._degraded:
            return
        self.apply_now()

    # ------------------------------------------------------------- degraded

    def closeEvent(self, event):
        # Closing is the off switch for scheduled runs, so stop the timer here
        # rather than relying on teardown order.
        self.schedule.stop()
        self.runner.wait()
        super().closeEvent(event)

    def set_degraded(self, reason):
        """Read-only mode after a declined migration."""
        self._degraded = True
        self.banner.show_message(reason, "warning")
        for button in (self.dry_run_button, self.apply_button,
                       self.revert_button, self.refresh_button):
            button.setEnabled(False)
        self.suggestions.set_busy(True)
        self.schedule.stop()
        self._update_schedule_row()
