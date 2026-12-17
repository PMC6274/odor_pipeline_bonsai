from datetime import date, datetime
from pathlib import Path
import json
import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox


# Layout of the YAML file: (section, [(key, style), ...]).
# Styles: plain, dq (double-quoted), sq (single-quoted), text (free text), num, int.
# A key of None writes a blank line.
SCHEMA = [
    ("Metadata", [
        ("ExperimentId", "plain"),
        ("SubjectId", "dq"),
        ("Operator", "plain"),
        ("SessionStart", "plain"),
        ("Notes", "text"),
    ]),
    ("Hardware", [
        ("Olfactometer1Port", "plain"),
        ("Olfactometer2Port", "plain"),
        ("Olfactometer3Port", "plain"),
        ("WhiteRabbitPort", "plain"),
        ("VacuumPort", "plain"),
    ]),
    ("Controls", [
        ("StartFlow", "dq"),
        ("DisableFlow", "dq"),
        ("StartPps", "dq"),
        ("EndPps", "dq"),
        ("StartExperiment", "dq"),
    ]),
    ("Protocol", [
        ("VacuumRateMlPerMinute", "num"),
        ("StimulusFile", "sq"),
        ("TrialCount", "int"),
        ("ChargeSeconds", "num"),
        ("DeliverySeconds", "num"),
        ("FlushSeconds", "num"),
        ("RechargeSeconds", "num"),
        ("FlowAdjustmentSeconds", "num"),
        ("TimeBeforeOdorSeconds", "num"),
        ("IsiMinimumSeconds", "num"),
        ("IsiMaximumSeconds", "num"),
        (None, None),
        ("MainFlow", "num"),
        ("ControlFlow", "num"),
        ("FlushFlow", "num"),
        *[(f"D{d}C{c}Flow", "num") for d in (1, 2, 3) for c in range(4)],
    ]),
    ("Output", [
        ("DataDirectory", "sq"),
        ("Webhook", "dq"),
    ]),
]

DEFAULTS = {
    "Operator": "PW",
    "Olfactometer1Port": "COM24",
    "Olfactometer2Port": "COM4",
    "Olfactometer3Port": "COM3",
    "WhiteRabbitPort": "COM9",
    "VacuumPort": "COM7",
    "StartFlow": "Shift+F",
    "DisableFlow": "Shift+D",
    "StartPps": "Shift+W",
    "EndPps": "Shift+Q",
    "StartExperiment": "Shift+Space",
    "VacuumRateMlPerMinute": "2000",
    "TrialCount": "0",
    "ChargeSeconds": "2",
    "DeliverySeconds": "4",
    "FlushSeconds": "0",
    "RechargeSeconds": "0",
    "FlowAdjustmentSeconds": "4",
    "TimeBeforeOdorSeconds": "0",
    "IsiMinimumSeconds": "50",
    "IsiMaximumSeconds": "54",
    "MainFlow": "499",
    "ControlFlow": "499",
    "FlushFlow": "1000",
    **{f"D{d}C{c}Flow": ("100" if d < 3 and c < 3 else "0") for d in (1, 2, 3) for c in range(4)},
    "Webhook": "",
}

STATE_FILE = Path.home() / ".experiment_yaml_generator.json"
USERPROFILE = "%USERPROFILE%"


# ---------------------------------------------------------------------------
# YAML reading / writing (no PyYAML needed)
# ---------------------------------------------------------------------------

def _unquote(value: str):
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return json.loads(value)
    return value


def parse_simple_yaml(text: str):
    """Read the two-level 'Section: / Key: value' layout used by these files."""
    data = {}
    section = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        key, _, value = raw.strip().partition(":")
        if raw[0] not in " \t":
            section = key.strip()
            data.setdefault(section, {})
        elif section is not None:
            data[section][key.strip()] = _unquote(value.strip())
    return data


_PLAIN_SAFE = re.compile(r"^[A-Za-z0-9_./+\-()][^#\n]*$")
_LOOKS_SPECIAL = re.compile(r"^(true|false|yes|no|on|off|null|~|[-+]?[0-9.]+)$", re.IGNORECASE)


def _dq(value: str):
    return json.dumps(value, ensure_ascii=False)


def format_value(value: str, style: str):
    value = "" if value is None else str(value)
    if style == "dq":
        return _dq(value)
    if style == "sq":
        return "'" + value.replace("'", "''") + "'"
    if style in ("num", "int"):
        return value
    # plain / text: leave unquoted only when it is unambiguous YAML
    if value == "":
        return '""'
    if style == "plain" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    if (
        _PLAIN_SAFE.match(value)
        and ": " not in value
        and not value.endswith(":")
        and not value.endswith(" ")
        and not _LOOKS_SPECIAL.match(value)
    ):
        return value
    return _dq(value)


def build_yaml(values: dict):
    lines = []
    for index, (section, keys) in enumerate(SCHEMA):
        if index:
            lines.append("")
        lines.append(f"{section}:")
        for key, style in keys:
            if key is None:
                lines.append("")
                continue
            lines.append(f"  {key}: {format_value(values.get(key, ''), style)}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_userprofile_path(path: str):
    """C:/Users/me/Documents/x -> %USERPROFILE%/Documents/x (when under the home folder)."""
    try:
        relative = Path(path).resolve().relative_to(Path.home().resolve())
        return f"{USERPROFILE}/{relative.as_posix()}"
    except ValueError:
        return Path(path).as_posix()


def expand_path(path: str):
    path = path.replace(USERPROFILE, str(Path.home()))
    return Path(os.path.expandvars(path)).expanduser()


def count_trials_in_txt(path: Path):
    pattern = re.compile(r"^\s*it\s*==\s*\d+")
    with path.open(encoding="utf-8") as stream:
        return sum(1 for line in stream if pattern.match(line))


TRIAL_PHASE_KEYS = [
    "ChargeSeconds",
    "DeliverySeconds",
    "FlushSeconds",
    "RechargeSeconds",
    "FlowAdjustmentSeconds",
    "TimeBeforeOdorSeconds",
]
ESTIMATE_PREFIX = "Est. time:"
_ESTIMATE_RE = re.compile(r"\s*;?\s*Est\. time:[^;]*(;|$)")


def estimate_trial_seconds(values: dict):
    """(min, mean, max) seconds per trial = all phases + ISI (min / mean / max)."""
    fixed = sum(float(values[key]) for key in TRIAL_PHASE_KEYS)
    isi_min = float(values["IsiMinimumSeconds"])
    isi_max = float(values["IsiMaximumSeconds"])
    return fixed + isi_min, fixed + (isi_min + isi_max) / 2, fixed + isi_max


def format_duration(seconds: float):
    minutes = int(round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


def _fmt_s(value: float):
    return f"{value:g}"


def estimate_text(values: dict):
    low, mean, high = estimate_trial_seconds(values)
    trials = int(float(values["TrialCount"]))
    per_trial = f"{_fmt_s(mean)} s/trial" + (f" ({_fmt_s(low)}-{_fmt_s(high)} s)" if low != high else "")
    total = f"~{format_duration(mean * trials)}"
    if low != high:
        total += f" ({format_duration(low * trials)} - {format_duration(high * trials)})"
    return f"{ESTIMATE_PREFIX} {per_trial}, {trials} trials = {total}"


def notes_with_estimate(notes: str, estimate: str):
    """Replace any earlier estimate in the notes, then append the new one."""
    cleaned = _ESTIMATE_RE.sub(lambda m: "" if m.group(1) == "" else "; ", notes).strip().strip(";").strip()
    return f"{cleaned}; {estimate}" if cleaned else estimate


def read_webhook_file(path_text: str):
    """First non-empty, non-# line of the text file, which should be the webhook URL."""
    path = expand_path(path_text)
    if not path.is_file():
        raise ValueError(f"Webhook file not found: {path}")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            if not line.lower().startswith(("http://", "https://")):
                raise ValueError(f"Webhook file does not start with http(s)://: {path.name}")
            return line
    raise ValueError(f"Webhook file is empty: {path.name}")


def split_experiment_id(experiment_id: str):
    """recording_20261215 -> ('recording', '2026-12-15')."""
    match = re.fullmatch(r"(.+)_(\d{8})", experiment_id or "")
    if not match:
        return experiment_id, None
    stamp = match.group(2)
    return match.group(1), f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}"


def stim_summary(txt_path: Path):
    """Short description of a stim list, from the flexible_stim_list settings .json if present."""
    settings_path = txt_path.with_name(f"{txt_path.stem}_settings.json")
    if not settings_path.exists():
        return None
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    conditions = [c for c in data.get("conditions", []) if c.get("include") and int(c.get("repeats") or 0) > 0]
    repeats = sorted({int(c["repeats"]) for c in conditions})
    repeat_text = f"x{repeats[0]}" if len(repeats) == 1 else f"x{repeats[0]}-{repeats[-1]}"
    odors = ",".join(data.get("odors", []))
    return (
        f"{len(data.get('odors', []))} odors ({odors}), {len(conditions)} conditions {repeat_text}, "
        f"{data.get('trial_count', '?')} trials, {data.get('order', '')}, seed {data.get('seed', '?')}"
    )


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class YamlGeneratorGui(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Experiment YAML Generator")
        self.resizable(False, False)

        self.vars = {key: tk.StringVar() for _, keys in SCHEMA for key, _ in keys if key}
        self.name_var = tk.StringVar(value="recording")
        self.session_folder_var = tk.StringVar()
        self.save_dir_var = tk.StringVar(value=str(Path.home() / "Documents"))
        self.experiment_id_var = tk.StringVar()
        self.filename_var = tk.StringVar()
        self.txt_info_var = tk.StringVar()
        self.status_var = tk.StringVar()
        self.show_webhook_var = tk.BooleanVar(value=False)
        self.estimate_var = tk.StringVar()
        self.add_estimate_var = tk.BooleanVar(value=True)
        self.webhook_file_var = tk.StringVar()
        self.webhook_info_var = tk.StringVar(value="No file: the webhook typed above is used.")

        self._build_layout()
        self.webhook_file_var.trace_add("write", self._webhook_file_changed)
        self._load_values(DEFAULTS)
        self.vars["SessionStart"].set(date.today().isoformat())

        for variable in (self.name_var, self.vars["SessionStart"]):
            variable.trace_add("write", self._update_ids)
        self.vars["StimulusFile"].trace_add("write", self._check_txt)
        self.vars["TrialCount"].trace_add("write", self._check_txt)
        for key in [*TRIAL_PHASE_KEYS, "IsiMinimumSeconds", "IsiMaximumSeconds", "TrialCount"]:
            self.vars[key].trace_add("write", self._update_estimate)

        self._load_last_template()
        self._update_estimate()
        self._update_ids()

    # -- layout -------------------------------------------------------------

    def _entry(self, parent, label, variable, row, column=0, width=14, **grid):
        tk.Label(parent, text=label).grid(row=row, column=column, sticky="w", pady=2)
        entry = tk.Entry(parent, textvariable=variable, width=width)
        entry.grid(row=row, column=column + 1, sticky="w", padx=(6, 14), pady=2, **grid)
        return entry

    def _build_layout(self):
        frame = tk.Frame(self, padx=12, pady=12)
        frame.grid(row=0, column=0)
        left = tk.Frame(frame)
        left.grid(row=0, column=0, sticky="n")
        right = tk.Frame(frame)
        right.grid(row=0, column=1, sticky="n", padx=(12, 0))

        # Session
        session = tk.LabelFrame(left, text="Session", padx=8, pady=6)
        session.grid(row=0, column=0, sticky="ew")
        self._entry(session, "Experiment name", self.name_var, 0)
        self._entry(session, "Session date (YYYY-MM-DD)", self.vars["SessionStart"], 1)
        tk.Button(session, text="Today", command=lambda: self.vars["SessionStart"].set(date.today().isoformat())).grid(
            row=1, column=2, sticky="w"
        )
        tk.Label(session, text="ExperimentId").grid(row=2, column=0, sticky="w", pady=2)
        tk.Label(session, textvariable=self.experiment_id_var, fg="#1a5fb4").grid(
            row=2, column=1, columnspan=2, sticky="w", padx=(6, 0)
        )
        self._entry(session, "Subject ID", self.vars["SubjectId"], 3)
        self._entry(session, "Operator", self.vars["Operator"], 4)
        tk.Label(session, text="Notes").grid(row=5, column=0, sticky="nw", pady=2)
        self.notes = tk.Text(session, width=46, height=4, wrap="word")
        self.notes.grid(row=5, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=2)

        # Files
        files = tk.LabelFrame(left, text="Files", padx=8, pady=6)
        files.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        tk.Label(files, text="Session folder").grid(row=0, column=0, sticky="w")
        tk.Entry(files, textvariable=self.session_folder_var, width=22).grid(row=0, column=1, sticky="w", padx=6)
        tk.Button(files, text="Fill paths", command=self._fill_paths).grid(row=0, column=2, sticky="w")
        tk.Label(files, text="→ Documents/<folder>/trials/<folder>.txt and Documents/<folder>/harp",
                 fg="#666666").grid(row=1, column=0, columnspan=3, sticky="w")

        tk.Label(files, text="Stimulus file").grid(row=2, column=0, sticky="w", pady=(6, 0))
        tk.Entry(files, textvariable=self.vars["StimulusFile"], width=44).grid(
            row=2, column=1, sticky="w", padx=6, pady=(6, 0)
        )
        tk.Button(files, text="Browse", command=self._choose_txt).grid(row=2, column=2, sticky="ew", pady=(6, 0))
        tk.Label(files, text="Trial count").grid(row=3, column=0, sticky="w", pady=2)
        count_row = tk.Frame(files)
        count_row.grid(row=3, column=1, columnspan=2, sticky="w", padx=6)
        tk.Entry(count_row, textvariable=self.vars["TrialCount"], width=8).grid(row=0, column=0)
        tk.Button(count_row, text="Count from file", command=self._count_from_txt).grid(row=0, column=1, padx=6)
        tk.Button(count_row, text="Add stim info to notes", command=self._notes_from_stim).grid(row=0, column=2)
        tk.Label(files, textvariable=self.txt_info_var, anchor="w", justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w"
        )
        tk.Label(files, text="Data directory").grid(row=5, column=0, sticky="w", pady=2)
        tk.Entry(files, textvariable=self.vars["DataDirectory"], width=44).grid(row=5, column=1, sticky="w", padx=6)
        tk.Button(files, text="Browse", command=self._choose_data_dir).grid(row=5, column=2, sticky="ew")

        # Hardware + controls
        hw = tk.LabelFrame(left, text="Hardware ports and controls", padx=8, pady=6)
        hw.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ports = ["Olfactometer1Port", "Olfactometer2Port", "Olfactometer3Port", "WhiteRabbitPort", "VacuumPort"]
        controls = ["StartFlow", "DisableFlow", "StartPps", "EndPps", "StartExperiment"]
        for row, (port, control) in enumerate(zip(ports, controls)):
            self._entry(hw, port.replace("Port", ""), self.vars[port], row, 0, width=8)
            self._entry(hw, control, self.vars[control], row, 2, width=12)

        # Protocol timing
        timing = tk.LabelFrame(right, text="Protocol (seconds unless noted)", padx=8, pady=6)
        timing.grid(row=0, column=0, sticky="ew")
        timing_keys = [
            ("Vacuum rate (ml/min)", "VacuumRateMlPerMinute"),
            ("Charge", "ChargeSeconds"),
            ("Delivery", "DeliverySeconds"),
            ("Flush", "FlushSeconds"),
            ("Recharge", "RechargeSeconds"),
            ("Flow adjustment", "FlowAdjustmentSeconds"),
            ("Time before odor", "TimeBeforeOdorSeconds"),
            ("ISI minimum", "IsiMinimumSeconds"),
            ("ISI maximum", "IsiMaximumSeconds"),
        ]
        for row, (label, key) in enumerate(timing_keys):
            self._entry(timing, label, self.vars[key], row, width=8)
        tk.Label(timing, textvariable=self.estimate_var, justify="left", fg="#1a5fb4", wraplength=260).grid(
            row=len(timing_keys), column=0, columnspan=2, sticky="w", pady=(6, 0)
        )
        tk.Label(timing, text="per trial = charge + delivery + flush + recharge\n"
                              "+ flow adjustment + time before odor + ISI",
                 justify="left", fg="#666666").grid(row=len(timing_keys) + 1, column=0, columnspan=2, sticky="w")
        tk.Checkbutton(timing, text="Add estimate to notes when saving", variable=self.add_estimate_var).grid(
            row=len(timing_keys) + 2, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        # Flows
        flows = tk.LabelFrame(right, text="Flows", padx=8, pady=6)
        flows.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        for row, key in enumerate(("MainFlow", "ControlFlow", "FlushFlow")):
            self._entry(flows, key, self.vars[key], row, width=8)
        grid = tk.Frame(flows)
        grid.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        tk.Label(grid, text="").grid(row=0, column=0)
        for c in range(4):
            tk.Label(grid, text=f"C{c}").grid(row=0, column=c + 1)
        for d in (1, 2, 3):
            tk.Label(grid, text=f"D{d}").grid(row=d, column=0, sticky="w")
            for c in range(4):
                tk.Entry(grid, textvariable=self.vars[f"D{d}C{c}Flow"], width=6).grid(row=d, column=c + 1, padx=2, pady=1)
        tk.Label(flows, text="Odors A-C = D1 C0-C2, D-F = D2 C0-C2", fg="#666666").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        # Output
        output = tk.LabelFrame(right, text="Output", padx=8, pady=6)
        output.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        tk.Label(output, text="Webhook").grid(row=0, column=0, sticky="w")
        self.webhook_entry = tk.Entry(output, textvariable=self.vars["Webhook"], width=26, show="•")
        self.webhook_entry.grid(row=0, column=1, sticky="w", padx=6)
        tk.Checkbutton(output, text="show", variable=self.show_webhook_var,
                       command=lambda: self.webhook_entry.config(show="" if self.show_webhook_var.get() else "•")
                       ).grid(row=0, column=2, sticky="w")
        tk.Label(output, text="Webhook file").grid(row=1, column=0, sticky="w", pady=(6, 0))
        tk.Entry(output, textvariable=self.webhook_file_var, width=26).grid(
            row=1, column=1, sticky="w", padx=6, pady=(6, 0)
        )
        file_buttons = tk.Frame(output)
        file_buttons.grid(row=1, column=2, sticky="w", pady=(6, 0))
        tk.Button(file_buttons, text="Browse", command=self._choose_webhook_file).grid(row=0, column=0)
        tk.Button(file_buttons, text="Clear", command=self._clear_webhook_file).grid(row=0, column=1, padx=(4, 0))
        tk.Label(output, textvariable=self.webhook_info_var, fg="#666666", wraplength=300, justify="left").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(2, 0)
        )

        # Save bar
        save = tk.Frame(frame)
        save.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        tk.Label(save, text="Save YAML to").grid(row=0, column=0, sticky="w")
        tk.Entry(save, textvariable=self.save_dir_var, width=60).grid(row=0, column=1, sticky="w", padx=6)
        tk.Button(save, text="Browse", command=self._choose_save_dir).grid(row=0, column=2, sticky="w")
        tk.Label(save, text="File name").grid(row=1, column=0, sticky="w", pady=(4, 0))
        tk.Label(save, textvariable=self.filename_var, fg="#1a5fb4").grid(row=1, column=1, sticky="w", padx=6, pady=(4, 0))

        actions = tk.Frame(frame)
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        tk.Button(actions, text="Save YAML", command=self._save).grid(row=0, column=0)
        tk.Button(actions, text="Load YAML...", command=self._choose_template).grid(row=0, column=1, padx=6)
        tk.Label(actions, textvariable=self.status_var, anchor="w", width=70).grid(row=0, column=2, sticky="w", padx=6)

    # -- values -------------------------------------------------------------

    def _load_values(self, values: dict):
        for key, value in values.items():
            if key in self.vars:
                self.vars[key].set("" if value is None else str(value))
        if "Notes" in values:
            self.notes.delete("1.0", "end")
            self.notes.insert("1.0", values["Notes"] or "")

    def _load_yaml_file(self, path: Path, keep_session=False):
        data = parse_simple_yaml(path.read_text(encoding="utf-8"))
        flat = {key: value for section in data.values() for key, value in section.items()}
        session_date = self.vars["SessionStart"].get()
        self._load_values(flat)
        name, _ = split_experiment_id(flat.get("ExperimentId", ""))
        if name:
            self.name_var.set(name)
        if keep_session:
            # Starting a new session from last time: new date, empty notes.
            self.vars["SessionStart"].set(session_date)
            self.notes.delete("1.0", "end")
        self.save_dir_var.set(str(path.parent))
        if self.webhook_file_var.get().strip():
            self._webhook_file_changed()  # the webhook file wins over the YAML's webhook
        self._update_ids()

    @staticmethod
    def _read_state():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write_state(self, **changes):
        state = self._read_state()
        state.update(changes)
        try:
            STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _load_last_template(self):
        state = self._read_state()
        try:
            last = Path(state["last_yaml"])
            if last.exists():
                self._load_yaml_file(last, keep_session=True)
                self.status_var.set(f"Started from last YAML: {last.name} (date set to today, notes cleared)")
        except Exception:
            pass
        if state.get("webhook_file"):
            self.webhook_file_var.set(state["webhook_file"])

    def _remember(self, path: Path):
        self._write_state(last_yaml=str(path))

    # -- webhook file -------------------------------------------------------

    def _choose_webhook_file(self):
        current = self.webhook_file_var.get().strip()
        selected = filedialog.askopenfilename(
            initialdir=str(expand_path(current).parent) if current else str(Path.home() / "Documents"),
            filetypes=[("Text", "*.txt"), ("All files", "*.*")],
        )
        if selected:
            self.webhook_file_var.set(to_userprofile_path(selected))

    def _clear_webhook_file(self):
        self.webhook_file_var.set("")

    def _webhook_file_changed(self, *_):
        path_text = self.webhook_file_var.get().strip()
        self._write_state(webhook_file=path_text)
        if not path_text:
            self.webhook_entry.config(state="normal")
            self.webhook_info_var.set("No file: the webhook typed above is used.")
            return
        self.webhook_entry.config(state="readonly")
        try:
            self.vars["Webhook"].set(read_webhook_file(path_text))
            self.webhook_info_var.set("✓ Webhook loaded from file (re-read on every save).")
        except ValueError as exc:
            self.webhook_info_var.set(f"⚠ {exc}")

    def _collect(self):
        values = {key: variable.get().strip() for key, variable in self.vars.items()}
        values["Notes"] = " ".join(line.strip() for line in self.notes.get("1.0", "end").strip().splitlines())
        values["ExperimentId"] = self.experiment_id_var.get()
        return values

    def _update_ids(self, *_):
        name = self.name_var.get().strip() or "experiment"
        try:
            stamp = datetime.strptime(self.vars["SessionStart"].get().strip(), "%Y-%m-%d").strftime("%Y%m%d")
        except ValueError:
            self.experiment_id_var.set("(date must be YYYY-MM-DD)")
            self.filename_var.set("")
            return
        self.experiment_id_var.set(f"{name}_{stamp}")
        self.filename_var.set(f"experiment-{stamp}_{name}.yaml")
        if not self.session_folder_var.get() or re.fullmatch(r"\d{4}-\d{2}-\d{2}-rec", self.session_folder_var.get()):
            self.session_folder_var.set(f"{self.vars['SessionStart'].get().strip()}-rec")

    def _update_estimate(self, *_):
        try:
            values = {key: self.vars[key].get() for key in self.vars}
            self.estimate_var.set(estimate_text(values).replace(ESTIMATE_PREFIX, "Estimated:"))
        except (ValueError, KeyError):
            self.estimate_var.set("Estimated: (fill in timing and trial count)")

    # -- files --------------------------------------------------------------

    def _fill_paths(self):
        folder = self.session_folder_var.get().strip()
        if not folder:
            return
        base = f"{USERPROFILE}/Documents/{folder}"
        self.vars["StimulusFile"].set(f"{base}/trials/{folder}.txt")
        self.vars["DataDirectory"].set(f"{base}/harp")

    def _choose_txt(self):
        current = expand_path(self.vars["StimulusFile"].get() or str(Path.home() / "Documents"))
        selected = filedialog.askopenfilename(
            initialdir=str(current.parent if current.suffix else current),
            filetypes=[("Stim list", "*.txt"), ("All files", "*.*")],
        )
        if selected:
            self.vars["StimulusFile"].set(to_userprofile_path(selected))
            self._count_from_txt()

    def _choose_data_dir(self):
        selected = filedialog.askdirectory(initialdir=str(expand_path(self.vars["DataDirectory"].get() or "~")))
        if selected:
            self.vars["DataDirectory"].set(to_userprofile_path(selected))

    def _choose_save_dir(self):
        selected = filedialog.askdirectory(initialdir=self.save_dir_var.get())
        if selected:
            self.save_dir_var.set(selected)

    def _txt_count(self):
        path = expand_path(self.vars["StimulusFile"].get().strip())
        if not path.is_file():
            return path, None
        return path, count_trials_in_txt(path)

    def _count_from_txt(self):
        path, count = self._txt_count()
        if count is None:
            messagebox.showwarning("Stimulus file not found", f"Could not find:\n{path}")
            return
        self.vars["TrialCount"].set(str(count))

    def _check_txt(self, *_):
        if not self.vars["StimulusFile"].get().strip():
            self.txt_info_var.set("")
            return
        try:
            path, count = self._txt_count()
        except (OSError, UnicodeDecodeError) as exc:
            self.txt_info_var.set(f"Could not read stimulus file: {exc}")
            return
        if count is None:
            self.txt_info_var.set("Stimulus file not found yet (OK if you will create it later).")
        elif self.vars["TrialCount"].get().strip() != str(count):
            self.txt_info_var.set(f"⚠ The stimulus file has {count} trials, but Trial count says otherwise.")
        else:
            self.txt_info_var.set(f"✓ Stimulus file has {count} trials.")

    def _notes_from_stim(self):
        path = expand_path(self.vars["StimulusFile"].get().strip())
        try:
            summary = stim_summary(path)
        except Exception as exc:
            summary = None
            messagebox.showwarning("Could not read stim settings", str(exc))
            return
        if not summary:
            messagebox.showinfo("No stim settings", f"No {path.stem}_settings.json next to the stimulus file.")
            return
        existing = self.notes.get("1.0", "end").strip()
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", f"{existing}; {summary}" if existing else summary)

    def _choose_template(self):
        selected = filedialog.askopenfilename(
            initialdir=self.save_dir_var.get(), filetypes=[("YAML", "*.yaml *.yml"), ("All files", "*.*")]
        )
        if not selected:
            return
        try:
            self._load_yaml_file(Path(selected))
            self._remember(Path(selected))
            self.status_var.set(f"Loaded {Path(selected).name}")
        except Exception as exc:
            messagebox.showerror("Could not load YAML", str(exc))

    # -- save ---------------------------------------------------------------

    def _validate(self, values):
        errors = []
        if not self.filename_var.get():
            errors.append("Session date must be YYYY-MM-DD.")
        for _, keys in SCHEMA:
            for key, style in keys:
                if style in ("num", "int"):
                    try:
                        number = float(values[key])
                        if style == "int" and number != int(number):
                            raise ValueError
                        if number < 0:
                            raise ValueError
                    except ValueError:
                        errors.append(f"{key} must be a {'whole ' if style == 'int' else ''}number, 0 or greater.")
        if not errors and float(values["IsiMinimumSeconds"]) > float(values["IsiMaximumSeconds"]):
            errors.append("ISI minimum is larger than ISI maximum.")
        if not values["SubjectId"]:
            errors.append("Subject ID is empty.")
        return errors

    def _save(self):
        if self.webhook_file_var.get().strip():
            try:
                self.vars["Webhook"].set(read_webhook_file(self.webhook_file_var.get().strip()))
            except ValueError as exc:
                messagebox.showerror("Webhook file", str(exc))
                return
        values = self._collect()
        errors = self._validate(values)
        if errors:
            messagebox.showerror("Please fix", "\n".join(errors))
            return

        _, count = self._txt_count()
        if count is not None and str(count) != values["TrialCount"]:
            if not messagebox.askyesno(
                "Trial count mismatch",
                f"The stimulus file has {count} trials but Trial count is {values['TrialCount']}.\n\nSave anyway?",
            ):
                return
        if count is None and not messagebox.askyesno(
            "Stimulus file not found",
            f"{values['StimulusFile']}\nwas not found on this computer.\n\nSave anyway?",
        ):
            return

        if self.add_estimate_var.get():
            values["Notes"] = notes_with_estimate(values["Notes"], estimate_text(values))
            self.notes.delete("1.0", "end")
            self.notes.insert("1.0", values["Notes"])

        save_dir = Path(self.save_dir_var.get()).expanduser()
        path = save_dir / self.filename_var.get()
        if path.exists() and not messagebox.askyesno("Overwrite?", f"{path.name} already exists. Replace it?"):
            return
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(build_yaml(values), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Could not save", str(exc))
            return
        self._remember(path)
        self.status_var.set(f"Saved {path}")


if __name__ == "__main__":
    YamlGeneratorGui().mainloop()
