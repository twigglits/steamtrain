"""Table models over the Core's change and suggestion records.

Rows are keyed (user, appid) because that is how the Core plans: it iterates
every Steam account on the machine, and a table that collapsed them would
understate what Apply actually writes. The account column is hidden when there
is only one account, which is the common case.

Display metadata comes from `game` records, joined by appid. Change records
carry none: after a revert the Core plans against its state file, which can
hold appids that are no longer installed, and those have no game record at all.
"""

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt

from . import client

COL_ACCOUNT = 0
COL_APPID = 1
COL_NAME = 2
COL_RUNTIME = 3
COL_CURRENT = 4
COL_PROPOSED = 5
COL_STATUS = 6

HEADERS = ["Steam account", "App ID", "Game", "Runtime",
           "Current launch options", "Proposed", "Status"]

# Every status is spelled out in words. Nothing here may be communicated by
# colour alone.
STATUS_TEXT = {
    "set": "Will change",
    "skip-unchanged": "Already applied",
    "skip-user-set": "Kept — you set this",
    "excluded": "Excluded",
}

STATUS_TOOLTIP = {
    "set": "steamtrain will write the proposed options for this game.",
    "skip-unchanged": "The current value already matches what steamtrain proposes.",
    "skip-user-set": "You set this value by hand. steamtrain never overwrites it.",
    "excluded": "This appid is in the `exclude` list, so steamtrain never touches it.",
}


# Learned suggestions (`steamtrain suggest`). Tiers, and why a suggestion does
# not apply here; keyed by the Core's codes, shown in words.
TIER_TEXT = {
    client.TIER_LIKELY: "Likely needed",
    client.TIER_POSSIBLE: "Possible fix",
    client.TIER_POPULAR: "Popular on your hardware",
}

TIER_TOOLTIP = {
    client.TIER_LIKELY: "Most ProtonDB reports for this game on hardware like yours use this.",
    client.TIER_POSSIBLE: "Some reports for this game use this. Try it if the game misbehaves.",
    client.TIER_POPULAR: "A performance or habit option many people use. It is not a fix.",
}

BLOCKED_TEXT = {
    "gate-vendor": "For another GPU vendor",
    "gate-kernel": "Needs a newer kernel",
    "gate-session": "Needs another session type",
    "gate-deck": "Not for this device",
    "gate-proton-variant": "Needs another Proton build",
    "gate-api": "The game has no renderer for this",
    "proton-applies": "Proton already does this for this game",
    "proton-ignores": "This Proton version ignores this setting",
    "gate-unknown": "Needs a newer steamtrain",
    "already-set": "Already in the launch options",
    "conflict": "Conflicts with a better match",
    "needs-local-value": "Needs your display settings",
    client.BLOCKED_NEEDS_PROGRAM: "Needs a program that is not installed",
    "unknown-flag": "Not in the suggestion data",
    "anti-cheat": "Mod hook in a game with anti-cheat",
}

# Helper programs a launch option can run the game through, keyed by the word
# the option starts with (the Core's `requires.program`): the name people know
# the program by, what it does for the game, and what to install to get it.
HELPERS = {
    "mangohud": (
        "MangoHud",
        "shows frame rate, temperatures and load on top of the game",
        "the “mangohud” package"),
    "gamemoderun": (
        "GameMode",
        "asks the system for its performance settings while the game runs",
        "the “gamemode” package"),
    "gamescope": (
        "gamescope",
        "runs the game in its own display server, at a set resolution and refresh rate",
        "the “gamescope” package"),
    "prime-run": (
        "prime-run",
        "runs the game on the NVIDIA card of a computer with two graphics cards",
        "the “nvidia-prime” package on Arch Linux; many other distributions do not have it"),
    "taskset": (
        "taskset",
        "keeps the game on the processor cores that suit it",
        "the “util-linux” package"),
}

# Why an option's program has to be there at all. Said wherever one is missing.
WHY_INSTALLED = ("Steam starts the game through the program, and cannot start "
                 "it through one that is missing")


def helper_name(program):
    """What to call a helper program; one this version does not know (from a
    newer Core) goes by the word in the launch options."""
    return HELPERS[program][0] if program in HELPERS else program


def helper_source(program):
    """What to install to get a helper program."""
    return HELPERS[program][2] if program in HELPERS else f"the program “{program}”"


class HelperNote:
    """One helper program the listed options need, for the panel's legend:
    the word in the launch options, the program behind it, and its state."""

    __slots__ = ("program", "installed")

    def __init__(self, program, installed):
        self.program = program
        self.installed = installed

    @property
    def mark(self):
        """Read with `sentence`, which says the same in words."""
        return "✓" if self.installed else "✗"

    @property
    def sentence(self):
        """What follows the program's word: what it does, and its state."""
        if self.program not in HELPERS:
            does = "runs a helper program of that name."
        else:
            name, what, _ = HELPERS[self.program]
            # gamescope, prime-run and taskset go by the word itself
            does = f"{what}." if name == self.program else f"runs {name}, which {what}."
        if self.installed:
            return f"{does} Installed."
        return (f"{does} Not installed, so steamtrain neither offers nor writes "
                f"it. Install {helper_source(self.program)}, then press Check again.")

    @property
    def text(self):
        return f"{self.mark}  {self.program} {self.sentence}"


def helper_notes(rows):
    """The helper programs `rows` need, each once, in the order they appear."""
    notes = {}
    for row in rows:
        if row.program and row.program not in notes:
            notes[row.program] = HelperNote(row.program, not row.program_missing)
    return list(notes.values())

DATA_STATUS_TEXT = {
    client.DATA_OK: "Suggestion data is current.",
    client.DATA_MISSING: "No suggestion data. Install the steamtrain-data package.",
    client.DATA_STALE: "Suggestion data is old. Update the steamtrain-data package.",
    client.DATA_UNSUPPORTED: "Suggestion data is newer than steamtrain. Update steamtrain.",
    client.DATA_INVALID: "Suggestion data is damaged. Reinstall the steamtrain-data package.",
}


class Row:
    __slots__ = ("user", "appid", "name", "runtime", "current", "proposed", "action")

    def __init__(self, user, appid, name, runtime, current, proposed, action):
        self.user = user
        self.appid = appid
        self.name = name
        self.runtime = runtime
        self.current = current
        self.proposed = proposed
        self.action = action

    @property
    def status_text(self):
        # An unrecognised action is shown verbatim rather than blanked: a newer
        # Core may know actions this interface does not.
        return STATUS_TEXT.get(self.action, self.action)

    @property
    def status_tooltip(self):
        return STATUS_TOOLTIP.get(
            self.action,
            f"Reported by steamtrain as {self.action!r}, which this version of "
            f"the interface does not recognise.")


def rows_from_run(run):
    """Build display rows by joining change records to game records."""
    games = run.games_by_appid()
    rows = []
    for change in run.of_kind(client.KIND_CHANGE):
        appid = change.get("appid", "")
        game = games.get(appid, {})
        rows.append(Row(
            user=change.get("user", ""),
            appid=appid,
            # Falls back to the appid, which is the expected case after a
            # revert against a game that is no longer installed.
            name=game.get("name") or appid,
            runtime=game.get("runtime", ""),
            current=change.get("current", ""),
            proposed=change.get("proposed", ""),
            action=change.get("action", ""),
        ))
    rows.sort(key=lambda r: (r.user, r.name.casefold(), r.appid))
    return rows


class GameTableModel(QAbstractTableModel):
    """Read-only. Editing rules and overrides stays in config.json."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []

    def set_rows(self, rows):
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    @property
    def accounts(self):
        return {row.user for row in self._rows}

    @property
    def multi_account(self):
        return len(self.accounts) > 1

    def counts_by_action(self):
        counts = {}
        for row in self._rows:
            counts[row.action] = counts.get(row.action, 0) + 1
        return counts

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return HEADERS[section]
        return section + 1

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if column == COL_ACCOUNT:
                return row.user
            if column == COL_APPID:
                return row.appid
            if column == COL_NAME:
                return row.name
            if column == COL_RUNTIME:
                return row.runtime
            if column == COL_CURRENT:
                return row.current or "(empty)"
            if column == COL_PROPOSED:
                return row.proposed or ("—" if row.action == "excluded" else "(empty)")
            if column == COL_STATUS:
                return row.status_text
            return None

        if role == Qt.ItemDataRole.ToolTipRole:
            if column == COL_STATUS:
                return row.status_tooltip
            if column in (COL_CURRENT, COL_PROPOSED):
                return self.data(index, Qt.ItemDataRole.DisplayRole)
            return None

        # Accessible text so a screen reader announces the meaning, not just
        # the visible cell; the status column is the load-bearing one.
        if role == Qt.ItemDataRole.AccessibleTextRole:
            if column == COL_STATUS:
                return f"{row.name}: {row.status_text}"
            return self.data(index, Qt.ItemDataRole.DisplayRole)

        return None


# ------------------------------------------------------------- suggestions

SUG_COL_GAME = 0
SUG_COL_OPTION = 1
SUG_COL_KIND = 2
SUG_COL_EVIDENCE = 3
SUG_COL_STATUS = 4

SUGGESTION_HEADERS = ["Game", "Launch option", "Kind", "Evidence", "Status"]


class SuggestionRow:
    """One `suggestion` record, with the game's name joined in."""

    __slots__ = ("appid", "name", "flag", "tier", "source", "token", "evidence",
                 "mod", "accepted", "blocked_by", "works_with", "game_updated",
                 "program", "program_installed")

    def __init__(self, record, name):
        self.appid = record.get("appid", "")
        self.name = name or self.appid
        self.flag = record.get("flag", "")
        self.tier = record.get("tier")
        self.source = record.get("source", "")
        self.token = record.get("token", "")
        self.evidence = record.get("evidence") or {}
        self.mod = record.get("mod")
        self.accepted = bool(record.get("accepted"))
        self.blocked_by = record.get("blocked_by")
        self.works_with = list(record.get("works_with") or [])
        self.game_updated = bool(record.get("game_updated"))
        # The program the option runs the game through, and whether it is
        # installed. Both None for an option that runs none.
        requires = record.get("requires")
        requires = requires if isinstance(requires, dict) else {}
        self.program = requires.get("program") or None
        self.program_installed = (bool(requires.get("installed"))
                                  if self.program else None)

    @property
    def applies(self):
        return self.blocked_by is None

    @property
    def program_missing(self):
        return self.program is not None and not self.program_installed

    @property
    def withheld(self):
        """Accepted, but left out of the launch options: the program it runs
        the game through is not installed, whatever else blocks it."""
        return self.accepted and self.program_missing

    @property
    def acceptable(self):
        """Nothing stops it applying here, and it is not accepted yet, or was
        accepted for an earlier build of the game (accepting again confirms
        it for this one)."""
        return self.applies and (not self.accepted or self.game_updated)

    @property
    def kind_text(self):
        if self.tier is None:
            text = "Accepted"
        else:
            # an unknown tier from a newer Core is shown verbatim
            text = TIER_TEXT.get(self.tier, self.tier)
        return f"{text} (for mods)" if self.mod else text

    @property
    def kind_tooltip(self):
        if self.tier is None:
            return "You accepted this earlier. This month's data no longer lists it for this game."
        tip = TIER_TOOLTIP.get(self.tier, "")
        if self.mod:
            tip += f" It loads a mod ({self.mod}); only use it if you mod this game."
        return tip.strip()

    @property
    def evidence_text(self):
        if self.source == client.SOURCE_ACCEPTED:
            return "accepted earlier; no longer in the data for this game"
        if self.source == client.SOURCE_COLD_START:
            return "a guess: no reports for this game yet"
        used = self.evidence.get("used", 0)
        reports = self.evidence.get("reports", 0)
        scope = self.evidence.get("scope", "")
        if not reports:
            return f"common on {scope}; not in this game's reports"
        since = self.evidence.get("since")
        return f"{used} of {reports} {scope} reports" + (f" since {since}" if since else "")

    @property
    def blocked_text(self):
        if self.blocked_by is None:
            return ""
        if self.blocked_by == client.BLOCKED_NEEDS_PROGRAM and self.program:
            return f"Needs {helper_name(self.program)}, which is not installed"
        text = BLOCKED_TEXT.get(self.blocked_by, self.blocked_by)
        if self.works_with:
            text += f" (works with {self.works_with[0]})"
        return text

    @property
    def status_text(self):
        if self.withheld:
            return f"Accepted, but not written: {helper_name(self.program)} is not installed"
        if self.accepted and self.applies and self.game_updated:
            return "Accepted; the game has updated since"
        if self.accepted:
            return ("Accepted" if self.applies
                    else f"Accepted, but no longer applies: {self.blocked_text}")
        return "Available" if self.applies else self.blocked_text

    @property
    def program_tooltip(self):
        """How the option maps to the program it needs, or "" when it runs
        none: the word in the launch options, the program, and its state."""
        if not self.program:
            return ""
        name = helper_name(self.program)
        state = "is installed" if not self.program_missing else "is not installed"
        if self.program in HELPERS and name != self.program:
            return (f"“{self.program}” in the launch options runs the game through "
                    f"{name}, which {HELPERS[self.program][1]}. {name} {state}.")
        if self.program in HELPERS:
            return (f"“{self.program}” in the launch options is a program that "
                    f"{HELPERS[self.program][1]}. It {state}.")
        return (f"“{self.program}” in the launch options is a program the game is "
                f"run through. It {state}.")

    @property
    def status_tooltip(self):
        if self.withheld:
            return (f"{self.program_tooltip} steamtrain leaves this option out of "
                    f"the launch options until it is: {WHY_INSTALLED}. Install "
                    f"{helper_source(self.program)} and press Check again, and the "
                    "next apply writes it. Or remove the option.")
        if self.accepted and self.applies and self.game_updated:
            return ("The game has updated since you accepted this, and the "
                    "update may have fixed what it was for. steamtrain still "
                    "writes it. Accept it again to keep it for this version, or "
                    "remove it.")
        if self.accepted and self.applies:
            return "steamtrain adds this to the game's launch options when it applies."
        if self.accepted:
            return ("steamtrain still writes this, because you accepted it. "
                    "Remove it if you no longer want it.")
        if self.applies:
            return ("Accept it to have steamtrain add it on the next apply. "
                    + self.program_tooltip).strip()
        if self.blocked_by == client.BLOCKED_NEEDS_PROGRAM and self.program:
            return (f"Not offered here: {self.program_tooltip} {WHY_INSTALLED}. "
                    f"Install {helper_source(self.program)}, then press Check again. "
                    f"(Reported by steamtrain as {self.blocked_by!r}.)")
        tip = (f"Not offered here: {self.blocked_text}. "
               f"(Reported by steamtrain as {self.blocked_by!r}.)")
        if self.works_with:
            tip += (" Installed Proton versions that would use it: "
                    + ", ".join(self.works_with) + ". You can choose one for "
                    "this game in Steam: Properties, Compatibility.")
        return tip


def suggestion_rows_from_run(run):
    """Display rows: one per suggestion record, named from its game record."""
    names = {appid: game.get("name") for appid, game in run.games_by_appid().items()}
    return [SuggestionRow(record, names.get(record.get("appid", "")))
            for record in run.of_kind(client.KIND_SUGGESTION)]


class SuggestionTableModel(QAbstractTableModel):
    """Read-only. Accepting goes through `steamtrain accept`, never here.

    Rows that do not apply here are hidden unless `show_blocked` is set; an
    accepted row is always shown, because it is written either way.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all = []
        self._rows = []
        self._show_blocked = False

    def set_rows(self, rows):
        self.beginResetModel()
        self._all = list(rows)
        self._refilter()
        self.endResetModel()

    def set_show_blocked(self, show):
        self.beginResetModel()
        self._show_blocked = bool(show)
        self._refilter()
        self.endResetModel()

    def _refilter(self):
        self._rows = [row for row in self._all
                      if row.applies or row.accepted or self._show_blocked]

    @property
    def all_rows(self):
        """Every row, shown or not."""
        return list(self._all)

    @property
    def hidden_count(self):
        return len(self._all) - len(self._rows)

    def stale_accepted(self):
        return [row for row in self._all if row.accepted and not row.applies]

    def updated_accepted(self):
        """Accepted rows that still apply, for a game that updated since."""
        return [row for row in self._all
                if row.accepted and row.applies and row.game_updated]

    def row(self, index):
        return self._rows[index]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(SUGGESTION_HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return SUGGESTION_HEADERS[section]
        return section + 1

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return {
                SUG_COL_GAME: row.name,
                SUG_COL_OPTION: row.token,
                SUG_COL_KIND: row.kind_text,
                SUG_COL_EVIDENCE: row.evidence_text,
                SUG_COL_STATUS: row.status_text,
            }.get(column)
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == SUG_COL_KIND:
                return row.kind_tooltip
            if column == SUG_COL_STATUS:
                return row.status_tooltip
            if column == SUG_COL_OPTION:
                tip = f"{row.token}\n({row.flag})"
                return f"{tip}\n{row.program_tooltip}" if row.program else tip
            return None
        if role == Qt.ItemDataRole.AccessibleTextRole:
            if column == SUG_COL_STATUS:
                return f"{row.name}, {row.token}: {row.status_text}"
            return self.data(index, Qt.ItemDataRole.DisplayRole)
        return None
