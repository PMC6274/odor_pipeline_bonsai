"""Odor Session Tool: stim list generator + experiment YAML generator in one window."""
from datetime import date, datetime
from pathlib import Path
import csv
import json
import os
import random
import re
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


# ===========================================================================
# Stim list: core logic
# ===========================================================================

ODOR_VALUES = [1, 2, 3, 5, 6, 7]
ODOR_LABELS = "ABCDEF"
DEFAULT_NO_ODOR_CARRIER_PER_LINE = 499
DEFAULT_ODOR_FLOW = 100
DEFAULT_REPEATS = 10

ORDER_BLOCK = "Block-shuffled"
ORDER_FULL = "Fully shuffled"
ORDER_FIXED = "Fixed order"
ORDERS = [ORDER_BLOCK, ORDER_FULL, ORDER_FIXED]

SETTINGS_VERSION = 1


def code_to_states(code: int):
    # 0-63 -> A-F, MSB to LSB.
    return [int(bit) for bit in f"{code:06b}"]


def states_to_type(states):
    return "".join(str(state) for state in states)


def states_to_txt_values(states):
    return [
        odor_value if state else 0
        for state, odor_value in zip(states, ODOR_VALUES)
    ]


def side_counts(states):
    # Physical layout:
    # A-C are device 1 odors; D-F are device 2 odors.
    # Channel 4 is not used on either device.
    side1_count = states[0] + states[1] + states[2]
    side2_count = states[3] + states[4] + states[5]
    return side1_count, side2_count


def carrier_out(no_odor_carrier_per_line: int, odor_flow: int, side_odor_count: int):
    # Keep each side total balanced:
    # side odor flow + side carrier = no_odor_carrier_per_line.
    value = no_odor_carrier_per_line - odor_flow * side_odor_count
    if value < 0:
        raise ValueError(
            f"Carrier flow would be negative: no_odor_carrier_per_line={no_odor_carrier_per_line}, "
            f"odor_flow={odor_flow}, side_odor_count={side_odor_count}."
        )
    return value


def condition_label(code: int):
    states = code_to_states(code)
    names = [label for label, state in zip(ODOR_LABELS, states) if state]
    return "+".join(names) if names else "blank"


def odor_count(code: int):
    return bin(code).count("1")


def candidate_codes(selected_odors, mixture_sizes):
    """All codes that use only the selected odors and have an allowed mixture size.

    Sorted by mixture size, then A-first (blank, A, B, C, A+B, A+C, B+C, A+B+C ...).
    """
    selected = sorted(set(selected_odors))
    if any(index not in range(6) for index in selected):
        raise ValueError("Odor indices must be between 0 and 5 (A-F).")
    mask = sum(1 << (5 - index) for index in selected)
    sizes = set(mixture_sizes)
    codes = [code for code in range(64) if code & mask == code and odor_count(code) in sizes]
    return sorted(codes, key=lambda code: (odor_count(code), -code))


def payload_values(code: int, no_odor_carrier_per_line: int, odor_flow: int):
    states = code_to_states(code)
    side1_count, side2_count = side_counts(states)
    return [
        *states_to_txt_values(states),
        carrier_out(no_odor_carrier_per_line, odor_flow, side1_count),
        carrier_out(no_odor_carrier_per_line, odor_flow, side2_count),
    ]


def longest_run(codes):
    best = run = 0
    previous = None
    for code in codes:
        run = run + 1 if code == previous else 1
        best = max(best, run)
        previous = code
    return best


def _shuffle_block(codes, previous, rng, max_run):
    for _ in range(1000):
        candidate = codes.copy()
        rng.shuffle(candidate)
        if not max_run or longest_run(previous[-max_run:] + candidate) <= max_run:
            return candidate
    raise ValueError(
        f"Could not shuffle the blocks with at most {max_run} of the same condition in a row. "
        "Raise the limit or include more conditions."
    )


def _full_shuffle(conditions, rng, max_run):
    if not max_run:
        codes = [code for code, repeats in conditions for _ in range(repeats)]
        rng.shuffle(codes)
        return codes

    total = sum(repeats for _, repeats in conditions)
    for _ in range(2000):
        left = {code: repeats for code, repeats in conditions}
        sequence = []
        run = 0
        for _ in range(total):
            choices = [
                code for code, count in left.items()
                if count > 0 and not (sequence and code == sequence[-1] and run >= max_run)
            ]
            if not choices:
                break
            pick = rng.choices(choices, weights=[left[code] for code in choices])[0]
            run = run + 1 if sequence and pick == sequence[-1] else 1
            sequence.append(pick)
            left[pick] -= 1
        else:
            return sequence
    raise ValueError(
        f"Could not build a fully shuffled order with at most {max_run} of the same condition "
        "in a row. Raise the limit or make the repeat counts more even."
    )


def build_sequence(conditions, order=ORDER_BLOCK, rng=None, max_run=0):
    """Build the trial order.

    conditions: list of (code, repeats) in display order.
    Returns a list of (block, code). "block" is the repetition number of that
    condition (1..repeats). In block-shuffled and fixed order, block k holds
    every condition that has at least k repeats.
    """
    rng = rng or random.Random()
    conditions = [(code, repeats) for code, repeats in conditions if repeats > 0]
    if not conditions:
        raise ValueError("No conditions selected (or all repeat counts are 0).")
    if max_run < 0:
        raise ValueError("Max in a row must be 0 (no limit) or greater.")

    if order == ORDER_FULL:
        trials = []
        seen = {}
        for code in _full_shuffle(conditions, rng, max_run):
            seen[code] = seen.get(code, 0) + 1
            trials.append((seen[code], code))
        return trials

    if order not in (ORDER_BLOCK, ORDER_FIXED):
        raise ValueError(f"Unknown order: {order}")

    trials = []
    n_blocks = max(repeats for _, repeats in conditions)
    for block in range(1, n_blocks + 1):
        codes = [code for code, repeats in conditions if repeats >= block]
        if order == ORDER_BLOCK:
            codes = _shuffle_block(codes, [code for _, code in trials], rng, max_run)
        trials.extend((block, code) for code in codes)

    if order == ORDER_FIXED and max_run and longest_run([c for _, c in trials]) > max_run:
        raise ValueError(
            f"Fixed order has more than {max_run} of the same condition in a row. "
            "Raise the limit or include more conditions."
        )
    return trials


def write_bonsai_and_csv(trials, txt_path: Path, csv_path: Path,
                         no_odor_carrier_per_line: int, odor_flow: int):
    if no_odor_carrier_per_line < 0:
        raise ValueError("No-odor carrier / line must be 0 or greater.")
    if odor_flow < 0:
        raise ValueError("Odor flow must be 0 or greater.")

    txt_lines = []
    csv_rows = []

    for trial_idx, (block, code) in enumerate(trials, start=1):
        states = code_to_states(code)
        txt_values = states_to_txt_values(states)
        odor_number = sum(states)
        side1_count, side2_count = side_counts(states)
        carrier1_out = carrier_out(no_odor_carrier_per_line, odor_flow, side1_count)
        carrier2_out = carrier_out(no_odor_carrier_per_line, odor_flow, side2_count)
        payload_list = [*txt_values, carrier1_out, carrier2_out]
        payload = ",".join(str(value) for value in payload_list)
        spacing = "  " if trial_idx < 10 else " "
        txt_lines.append(f'it == {trial_idx}{spacing}? "{payload}" :')

        total_odor_flow = odor_number * odor_flow
        flow = odor_flow if odor_number > 0 else 0
        type_str = states_to_type(states)
        a, b, c, d, e, f = states

        csv_rows.append([
            trial_idx,
            block,
            a,
            b,
            c,
            d,
            e,
            f,
            type_str,
            code,
            odor_number,
            flow,
            total_odor_flow,
            carrier1_out,
            carrier2_out,
            carrier1_out + side1_count * odor_flow,
            carrier2_out + side2_count * odor_flow,
            payload,
        ])

    fallback = ",".join(["0", "0", "0", "0", "0", "0", str(no_odor_carrier_per_line), str(no_odor_carrier_per_line)])
    txt_lines.append(f'"{fallback}"')
    txt_path.write_text("\n".join(txt_lines), encoding="utf-8")

    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow([
            "trial",
            "block",
            "A",
            "B",
            "C",
            "D",
            "E",
            "F",
            "type",
            "code",
            "odor_number",
            "flow",
            "total_odor_flow",
            "carrier1_out",
            "carrier2_out",
            "side1_total_flow",
            "side2_total_flow",
            "payload",
        ])
        writer.writerows(csv_rows)

    return len(csv_rows)


def _parse_int(text, name, minimum=0):
    try:
        value = int(str(text).strip())
    except ValueError:
        raise ValueError(f"{name} must be a whole number.") from None
    if value < minimum:
        raise ValueError(f"{name} must be {minimum} or greater.")
    return value


# ===========================================================================
# Experiment YAML: core logic
# ===========================================================================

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
STIM_PREFIX = "Stim:"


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


def notes_with_segment(notes: str, prefix: str, text: str):
    """Remove any earlier 'prefix ...' segment from the notes, then append the new text."""
    parts = [part.strip() for part in notes.split(";")]
    kept = [part for part in parts if part and not part.startswith(prefix)]
    return "; ".join([*kept, text])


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
        f"{STIM_PREFIX} {len(data.get('odors', []))} odors ({odors}), {len(conditions)} conditions {repeat_text}, "
        f"{data.get('trial_count', '?')} trials, {data.get('order', '')}, seed {data.get('seed', '?')}"
    )



# ===========================================================================
# Tabs
# ===========================================================================

class ScrollFrame(tk.Frame):
    """A frame whose content scrolls (both directions) when the window is smaller than the content."""

    def __init__(self, master):
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, width=200, height=200)
        self.canvas.scroll_container = True
        vbar = tk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        hbar = tk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        vbar.grid(row=0, column=1, sticky="ns")
        hbar.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.inner = tk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))


def _tab_with_footer(tab):
    """Give a tab a scrolling body and a footer that always stays visible."""
    tab.rowconfigure(0, weight=1)
    tab.columnconfigure(0, weight=1)
    tab.scroll = ScrollFrame(tab)
    tab.scroll.grid(row=0, column=0, sticky="nsew")
    tab.footer = tk.Frame(tab, padx=12, pady=8, relief="groove", bd=1)
    tab.footer.grid(row=1, column=0, sticky="ew")


class StimListTab(tk.Frame):
    def __init__(self, master, on_generated=None):
        super().__init__(master)
        self.on_generated = on_generated

        output_dir = Path.home() / "Documents" / "odor_stimuli"
        self.odor_vars = [tk.BooleanVar(value=True) for _ in ODOR_LABELS]
        self.size_vars = [tk.BooleanVar(value=True) for _ in range(7)]
        self.repeats_var = tk.StringVar(value=str(DEFAULT_REPEATS))
        self.order_var = tk.StringVar(value=ORDER_BLOCK)
        self.max_run_var = tk.StringVar(value="0")
        self.carrier_var = tk.StringVar(value=str(DEFAULT_NO_ODOR_CARRIER_PER_LINE))
        self.odor_flow_var = tk.StringVar(value=str(DEFAULT_ODOR_FLOW))
        self.seed_var = tk.StringVar(value="")
        self.prefix_var = tk.StringVar(value="six_odor_all64mix_type_conc_up")
        self.output_dir_var = tk.StringVar(value=str(output_dir))
        self.save_settings_var = tk.BooleanVar(value=True)
        self.summary_var = tk.StringVar()
        self.warning_var = tk.StringVar()
        self.status_var = tk.StringVar()

        # Per-condition state, kept even while a condition is hidden.
        self.cond_include = {}
        self.cond_repeats = {}
        self.row_widgets = []
        self.payload_labels = {}
        self.visible_codes = []
        self._suspend = False

        self._build_layout()

        for variable in [*self.odor_vars, *self.size_vars]:
            variable.trace_add("write", self._rebuild_conditions)
        self.repeats_var.trace_add("write", self._apply_default_repeats)
        for variable in [self.order_var, self.max_run_var, self.carrier_var, self.odor_flow_var]:
            variable.trace_add("write", self._refresh)

        self._rebuild_conditions()

    # -- layout -------------------------------------------------------------

    def _build_layout(self):
        _tab_with_footer(self)
        frame = tk.Frame(self.scroll.inner, padx=14, pady=14)
        frame.grid(row=0, column=0, sticky="nsew")

        # Conditions setup
        setup = tk.LabelFrame(frame, text="1. Conditions", padx=10, pady=8)
        setup.grid(row=0, column=0, sticky="ew")

        for side, indices in enumerate((range(3), range(3, 6))):
            tk.Label(setup, text=f"Side {side + 1} odors").grid(row=side, column=0, sticky="w")
            for column, index in enumerate(indices, start=1):
                tk.Checkbutton(
                    setup, text=ODOR_LABELS[index], variable=self.odor_vars[index]
                ).grid(row=side, column=column, sticky="w", padx=(10, 0))

        tk.Label(setup, text="Mixture size").grid(row=2, column=0, sticky="w", pady=(6, 0))
        sizes = tk.Frame(setup)
        sizes.grid(row=2, column=1, columnspan=6, sticky="w", pady=(6, 0))
        for size in range(7):
            text = "0 (blank)" if size == 0 else str(size)
            tk.Checkbutton(sizes, text=text, variable=self.size_vars[size]).grid(
                row=0, column=size, sticky="w", padx=(10 if size else 6, 0)
            )

        tk.Label(setup, text="Repeats per condition").grid(row=3, column=0, sticky="w", pady=(6, 0))
        tk.Spinbox(setup, from_=0, to=9999, width=6, textvariable=self.repeats_var).grid(
            row=3, column=1, columnspan=2, sticky="w", padx=(10, 0), pady=(6, 0)
        )
        tk.Label(
            setup, text="(sets every row; edit rows below for unequal counts)", fg="#666666"
        ).grid(row=3, column=3, columnspan=4, sticky="w", pady=(6, 0))

        # Condition table
        table_box = tk.LabelFrame(frame, text="2. Condition list", padx=10, pady=8)
        table_box.grid(row=1, column=0, sticky="ew", pady=(10, 0))

        buttons = tk.Frame(table_box)
        buttons.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        tk.Button(buttons, text="Use all", command=lambda: self._set_all_include(True)).grid(row=0, column=0)
        tk.Button(buttons, text="Use none", command=lambda: self._set_all_include(False)).grid(
            row=0, column=1, padx=(6, 0)
        )

        header = tk.Frame(table_box)
        header.grid(row=1, column=0, sticky="w")
        self._table_columns(header, ("Use", "Condition", "Type", "Repeats", "Payload (A..F,carrier1,carrier2)"),
                            bold=True)

        self.canvas = tk.Canvas(table_box, width=560, height=200, highlightthickness=0)
        self.canvas.scroll_container = True
        scrollbar = tk.Scrollbar(table_box, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        scrollbar.grid(row=2, column=1, sticky="ns")
        self.table = tk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.table, anchor="nw")
        self.table.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))

        tk.Label(table_box, textvariable=self.summary_var, anchor="w", font=("TkDefaultFont", 10, "bold")).grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(6, 0)
        )
        tk.Label(table_box, textvariable=self.warning_var, anchor="w", justify="left", fg="#b00020").grid(
            row=4, column=0, columnspan=2, sticky="ew"
        )

        # Order and flows
        settings = tk.LabelFrame(frame, text="3. Order, flows and output", padx=10, pady=8)
        settings.grid(row=2, column=0, sticky="ew", pady=(10, 0))

        tk.Label(settings, text="Order").grid(row=0, column=0, sticky="w")
        tk.OptionMenu(settings, self.order_var, *ORDERS).grid(row=0, column=1, sticky="ew", padx=(8, 18))
        tk.Label(settings, text="Max same in a row (0 = no limit)").grid(row=0, column=2, sticky="w")
        tk.Spinbox(settings, from_=0, to=999, width=6, textvariable=self.max_run_var).grid(
            row=0, column=3, sticky="w", padx=(8, 0)
        )

        tk.Label(settings, text="No-odor carrier / line").grid(row=1, column=0, sticky="w", pady=(8, 0))
        tk.Spinbox(settings, from_=0, to=9999, width=8, textvariable=self.carrier_var).grid(
            row=1, column=1, sticky="w", padx=(8, 18), pady=(8, 0)
        )
        tk.Label(settings, text="Odor flow / odor").grid(row=1, column=2, sticky="w", pady=(8, 0))
        tk.Spinbox(settings, from_=0, to=9999, width=6, textvariable=self.odor_flow_var).grid(
            row=1, column=3, sticky="w", padx=(8, 0), pady=(8, 0)
        )

        tk.Label(settings, text="Seed (blank = random)").grid(row=2, column=0, sticky="w", pady=(8, 0))
        tk.Entry(settings, width=12, textvariable=self.seed_var).grid(
            row=2, column=1, sticky="w", padx=(8, 18), pady=(8, 0)
        )
        tk.Checkbutton(
            settings, text="Also save settings .json (seed, conditions)", variable=self.save_settings_var
        ).grid(row=2, column=2, columnspan=2, sticky="w", pady=(8, 0))

        tk.Label(settings, text="File prefix").grid(row=3, column=0, sticky="w", pady=(8, 0))
        tk.Entry(settings, width=48, textvariable=self.prefix_var).grid(
            row=3, column=1, columnspan=3, sticky="ew", padx=(8, 0), pady=(8, 0)
        )

        tk.Label(settings, text="Output folder").grid(row=4, column=0, sticky="w", pady=(8, 0))
        tk.Entry(settings, width=48, textvariable=self.output_dir_var).grid(
            row=4, column=1, columnspan=2, sticky="ew", padx=(8, 8), pady=(8, 0)
        )
        tk.Button(settings, text="Browse", command=self._choose_output_dir).grid(
            row=4, column=3, sticky="ew", pady=(8, 0)
        )

        explanation = (
            "Output TXT payload: A,B,C,D,E,F,carrier1_out,carrier2_out\n"
            "Each side stays balanced: side odor flow + side carrier = no-odor carrier / line.\n"
            "CSV 'block' = repetition number of that condition. Block-shuffled: each block holds every\n"
            "condition once (conditions with fewer repeats drop out of the later blocks)."
        )
        tk.Label(frame, text=explanation, justify="left", fg="#555555").grid(
            row=3, column=0, sticky="w", pady=(10, 0)
        )

        actions = self.footer
        tk.Button(actions, text="Generate TXT + CSV", command=self._generate).grid(row=0, column=0, sticky="w")
        tk.Button(actions, text="Load settings...", command=self._load_settings).grid(
            row=0, column=1, sticky="w", padx=(8, 0)
        )
        tk.Label(actions, textvariable=self.status_var, anchor="w", width=52).grid(
            row=0, column=2, sticky="w", padx=(12, 0)
        )

    @staticmethod
    def _table_columns(parent, texts, bold=False, row=0):
        widths = (4, 10, 8, 8, 34)
        font = ("TkDefaultFont", 9, "bold") if bold else None
        labels = []
        for column, (text, width) in enumerate(zip(texts, widths)):
            label = tk.Label(parent, text=text, width=width, anchor="w", font=font)
            label.grid(row=row, column=column, sticky="w")
            labels.append(label)
        return labels

    # -- condition table ----------------------------------------------------

    def _selected_odors(self):
        return [index for index, variable in enumerate(self.odor_vars) if variable.get()]

    def _selected_sizes(self):
        return [size for size, variable in enumerate(self.size_vars) if variable.get()]

    def _cond_vars(self, code):
        if code not in self.cond_include:
            include = tk.BooleanVar(value=True)
            repeats = tk.StringVar(value=self.repeats_var.get())
            include.trace_add("write", self._refresh)
            repeats.trace_add("write", self._refresh)
            self.cond_include[code] = include
            self.cond_repeats[code] = repeats
        return self.cond_include[code], self.cond_repeats[code]

    def _rebuild_conditions(self, *_):
        if self._suspend:
            return
        for widget in self.row_widgets:
            widget.destroy()
        self.row_widgets = []
        self.payload_labels = {}

        self.visible_codes = candidate_codes(self._selected_odors(), self._selected_sizes())
        mono = ("Courier New", 9)
        self._suspend = True  # Tk fires variable traces while widgets are being created
        try:
            self._build_rows(mono)
        finally:
            self._suspend = False

        self.canvas.yview_moveto(0)
        self._refresh()

    def _build_rows(self, mono):
        for row, code in enumerate(self.visible_codes):
            include, repeats = self._cond_vars(code)
            widgets = [
                tk.Checkbutton(self.table, variable=include, width=1),
                tk.Label(self.table, text=condition_label(code), width=10, anchor="w"),
                tk.Label(self.table, text=states_to_type(code_to_states(code)), width=8, anchor="w", font=mono),
                tk.Spinbox(self.table, from_=0, to=9999, width=6, textvariable=repeats),
                tk.Label(self.table, width=34, anchor="w", font=mono),
            ]
            for column, widget in enumerate(widgets):
                widget.grid(row=row, column=column, sticky="w", padx=(0, 6))
            self.row_widgets.extend(widgets)
            self.payload_labels[code] = widgets[4]

    def _apply_default_repeats(self, *_):
        if self._suspend:
            return
        value = self.repeats_var.get()
        self._suspend = True
        try:
            for variable in self.cond_repeats.values():
                variable.set(value)
        finally:
            self._suspend = False
        self._refresh()

    def _set_all_include(self, value):
        self._suspend = True
        try:
            for code in self.visible_codes:
                self.cond_include[code].set(value)
        finally:
            self._suspend = False
        self._refresh()

    def _refresh(self, *_):
        if self._suspend:
            return
        warnings = []
        try:
            carrier = _parse_int(self.carrier_var.get(), "No-odor carrier / line")
            flow = _parse_int(self.odor_flow_var.get(), "Odor flow")
        except ValueError as exc:
            carrier = flow = None
            warnings.append(str(exc))
        try:
            _parse_int(self.max_run_var.get(), "Max same in a row")
        except ValueError as exc:
            warnings.append(str(exc))
        if not self._selected_odors():
            warnings.append("Select at least one odor.")
        if not self._selected_sizes():
            warnings.append("Select at least one mixture size.")

        n_conditions = total = max_repeats = 0
        negative = []
        for code in self.visible_codes:
            label = self.payload_labels.get(code)
            included = self.cond_include[code].get()
            try:
                repeats = _parse_int(self.cond_repeats[code].get(), f"Repeats for {condition_label(code)}")
            except ValueError as exc:
                repeats = 0
                if included:
                    warnings.append(str(exc))

            color = "#000000" if included and repeats else "#999999"
            if carrier is None:
                text = ""
            else:
                try:
                    text = ",".join(str(v) for v in payload_values(code, carrier, flow))
                except ValueError:
                    text = "carrier < 0"
                    color = "#b00020"
                    if included and repeats:
                        negative.append(condition_label(code))
            if label is not None:
                label.config(text=text, fg=color)

            if included and repeats:
                n_conditions += 1
                total += repeats
                max_repeats = max(max_repeats, repeats)

        if negative:
            shown = ", ".join(negative[:6]) + (" ..." if len(negative) > 6 else "")
            warnings.append(f"Carrier flow would be negative for: {shown}. Lower odor flow or raise carrier.")

        summary = f"{n_conditions} conditions  ·  {total} trials"
        if self.order_var.get() != ORDER_FULL and n_conditions:
            summary += f"  ·  {max_repeats} blocks"
        self.summary_var.set(summary)
        self.warning_var.set("\n".join(warnings[:4]))

    # -- actions ------------------------------------------------------------

    def _choose_output_dir(self):
        selected = filedialog.askdirectory(initialdir=self.output_dir_var.get())
        if selected:
            self.output_dir_var.set(selected)

    def _collect_conditions(self):
        conditions = []
        for code in self.visible_codes:
            if not self.cond_include[code].get():
                continue
            repeats = _parse_int(self.cond_repeats[code].get(), f"Repeats for {condition_label(code)}")
            if repeats:
                conditions.append((code, repeats))
        return conditions

    def _generate(self):
        try:
            carrier = _parse_int(self.carrier_var.get(), "No-odor carrier / line")
            odor_flow = _parse_int(self.odor_flow_var.get(), "Odor flow")
            max_run = _parse_int(self.max_run_var.get(), "Max same in a row")
            order = self.order_var.get()
            conditions = self._collect_conditions()
            if not conditions:
                raise ValueError("No conditions to generate: tick at least one row with repeats above 0.")
            for code, _ in conditions:
                payload_values(code, carrier, odor_flow)  # raises if a carrier goes negative

            seed_text = self.seed_var.get().strip()
            seed_was_random = seed_text == ""
            seed = random.SystemRandom().randrange(1, 2**31) if seed_was_random else int(seed_text)

            prefix = self.prefix_var.get().strip()
            if not prefix:
                raise ValueError("File prefix cannot be empty.")
            output_dir = Path(self.output_dir_var.get()).expanduser()
            txt_path = output_dir / f"{prefix}.txt"
            csv_path = output_dir / f"{prefix}.csv"
            json_path = output_dir / f"{prefix}_settings.json"
            targets = [txt_path, csv_path] + ([json_path] if self.save_settings_var.get() else [])
            existing = [path.name for path in targets if path.exists()]
            if existing and not messagebox.askyesno(
                "Overwrite files?",
                "These files already exist and will be replaced:\n\n" + "\n".join(existing),
            ):
                self.status_var.set("Cancelled.")
                return

            trials = build_sequence(conditions, order=order, rng=random.Random(seed), max_run=max_run)
            output_dir.mkdir(parents=True, exist_ok=True)
            trial_count = write_bonsai_and_csv(trials, txt_path, csv_path, carrier, odor_flow)

            if self.save_settings_var.get():
                settings = self._settings_dict()
                settings.update(seed=seed, seed_was_random=seed_was_random, trial_count=trial_count)
                json_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

            self.status_var.set(f"Saved {trial_count} trials ({order}), seed {seed}")
            if self.on_generated:
                repeats = sorted({r for _, r in conditions})
                repeat_text = f"x{repeats[0]}" if len(repeats) == 1 else f"x{repeats[0]}-{repeats[-1]}"
                odors = [ODOR_LABELS[i] for i in self._selected_odors()]
                summary = (
                    f"{STIM_PREFIX} {len(odors)} odors ({','.join(odors)}), {len(conditions)} conditions "
                    f"{repeat_text}, {trial_count} trials, {order}, seed {seed}"
                )
                self.on_generated(txt_path, trial_count, summary)
        except Exception as exc:
            messagebox.showerror("Could not generate files", str(exc))

    def _settings_dict(self):
        return {
            "version": SETTINGS_VERSION,
            "odors": [ODOR_LABELS[index] for index in self._selected_odors()],
            "mixture_sizes": self._selected_sizes(),
            "default_repeats": self.repeats_var.get(),
            "conditions": [
                {
                    "label": condition_label(code),
                    "type": states_to_type(code_to_states(code)),
                    "code": code,
                    "include": self.cond_include[code].get(),
                    "repeats": self.cond_repeats[code].get(),
                }
                for code in self.visible_codes
            ],
            "order": self.order_var.get(),
            "max_in_a_row": self.max_run_var.get(),
            "no_odor_carrier_per_line": self.carrier_var.get(),
            "odor_flow": self.odor_flow_var.get(),
            "file_prefix": self.prefix_var.get(),
        }

    def apply_session_folder(self, folder: str):
        self.output_dir_var.set(str(Path.home() / "Documents" / folder / "trials"))
        self.prefix_var.set(folder)

    def _load_settings(self):
        path = filedialog.askopenfilename(
            initialdir=self.output_dir_var.get(),
            filetypes=[("Settings", "*_settings.json"), ("JSON", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self._suspend = True
            try:
                odors = set(data.get("odors", list(ODOR_LABELS)))
                for label, variable in zip(ODOR_LABELS, self.odor_vars):
                    variable.set(label in odors)
                sizes = set(data.get("mixture_sizes", range(7)))
                for size, variable in enumerate(self.size_vars):
                    variable.set(size in sizes)
                self.repeats_var.set(str(data.get("default_repeats", DEFAULT_REPEATS)))
                for item in data.get("conditions", []):
                    include, repeats = self._cond_vars(int(item["code"]))
                    include.set(bool(item.get("include", True)))
                    repeats.set(str(item.get("repeats", DEFAULT_REPEATS)))
                if data.get("order") in ORDERS:
                    self.order_var.set(data["order"])
                self.max_run_var.set(str(data.get("max_in_a_row", 0)))
                self.carrier_var.set(str(data.get("no_odor_carrier_per_line", DEFAULT_NO_ODOR_CARRIER_PER_LINE)))
                self.odor_flow_var.set(str(data.get("odor_flow", DEFAULT_ODOR_FLOW)))
                if "seed" in data:
                    self.seed_var.set(str(data["seed"]))
                if data.get("file_prefix"):
                    self.prefix_var.set(data["file_prefix"])
            finally:
                self._suspend = False
            self._rebuild_conditions()
            self.status_var.set(f"Loaded {Path(path).name}")
        except Exception as exc:
            self._suspend = False
            messagebox.showerror("Could not load settings", str(exc))


class YamlTab(tk.Frame):
    def __init__(self, master, session_folder_var):
        super().__init__(master)

        self.vars = {key: tk.StringVar() for _, keys in SCHEMA for key, _ in keys if key}
        self.name_var = tk.StringVar(value="recording")
        self.session_folder_var = session_folder_var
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
        _tab_with_footer(self)
        frame = tk.Frame(self.scroll.inner, padx=12, pady=12)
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
        output = tk.LabelFrame(left, text="Output", padx=8, pady=6)
        output.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        tk.Label(output, text="Webhook").grid(row=0, column=0, sticky="w")
        self.webhook_entry = tk.Entry(output, textvariable=self.vars["Webhook"], width=40, show="•")
        self.webhook_entry.grid(row=0, column=1, sticky="w", padx=6)
        tk.Checkbutton(output, text="show", variable=self.show_webhook_var,
                       command=lambda: self.webhook_entry.config(show="" if self.show_webhook_var.get() else "•")
                       ).grid(row=0, column=2, sticky="w")
        tk.Label(output, text="Webhook file").grid(row=1, column=0, sticky="w", pady=(6, 0))
        tk.Entry(output, textvariable=self.webhook_file_var, width=40).grid(
            row=1, column=1, sticky="w", padx=6, pady=(6, 0)
        )
        file_buttons = tk.Frame(output)
        file_buttons.grid(row=1, column=2, sticky="w", pady=(6, 0))
        tk.Button(file_buttons, text="Browse", command=self._choose_webhook_file).grid(row=0, column=0)
        tk.Button(file_buttons, text="Clear", command=self._clear_webhook_file).grid(row=0, column=1, padx=(4, 0))
        tk.Label(output, textvariable=self.webhook_info_var, fg="#666666", wraplength=480, justify="left").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(2, 0)
        )

        # Save bar
        save = tk.Frame(self.footer)
        save.grid(row=0, column=0, sticky="ew")
        tk.Label(save, text="Save YAML to").grid(row=0, column=0, sticky="w")
        tk.Entry(save, textvariable=self.save_dir_var, width=60).grid(row=0, column=1, sticky="w", padx=6)
        tk.Button(save, text="Browse", command=self._choose_save_dir).grid(row=0, column=2, sticky="w")
        tk.Label(save, text="File name").grid(row=1, column=0, sticky="w", pady=(4, 0))
        tk.Label(save, textvariable=self.filename_var, fg="#1a5fb4").grid(row=1, column=1, sticky="w", padx=6, pady=(4, 0))

        actions = tk.Frame(self.footer)
        actions.grid(row=1, column=0, sticky="ew", pady=(6, 0))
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
        self._set_notes_segment(STIM_PREFIX, summary)

    def _set_notes_segment(self, prefix, text):
        existing = " ".join(line.strip() for line in self.notes.get("1.0", "end").strip().splitlines())
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", notes_with_segment(existing, prefix, text))

    def set_stimulus(self, txt_path: Path, trial_count: int, summary: str):
        """Called when the stim list tab has just written a TXT."""
        self.vars["StimulusFile"].set(to_userprofile_path(str(txt_path)))
        self.vars["TrialCount"].set(str(trial_count))
        self._set_notes_segment(STIM_PREFIX, summary)
        self.status_var.set(f"Stimulus file, trial count and stim info taken from {txt_path.name}")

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
            values["Notes"] = notes_with_segment(values["Notes"], ESTIMATE_PREFIX, estimate_text(values))
            self.notes.delete("1.0", "end")
            self.notes.insert("1.0", values["Notes"])

        save_dir = Path(self.save_dir_var.get()).expanduser()
        path = save_dir / self.filename_var.get()
        if path.exists() and not messagebox.askyesno("Overwrite?", f"{path.name} already exists. Replace it?"):
            return
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(build_yaml(values), encoding="utf-8")
            try:
                expand_path(values["DataDirectory"]).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass  # Bonsai can still create it
        except OSError as exc:
            messagebox.showerror("Could not save", str(exc))
            return
        self._remember(path)
        self.status_var.set(f"Saved {path}")


# ---------------------------------------------------------------------------
# Combined window
# ---------------------------------------------------------------------------

def documents_dir():
    return Path.home() / "Documents"


def open_in_file_browser(path: Path):
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 - opens Explorer
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class OdorSessionApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Odor Session Tool")
        self.resizable(True, True)
        self.minsize(640, 420)
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)
        self.session_folder_var = tk.StringVar()
        self.header_status_var = tk.StringVar()
        self.folder_state_var = tk.StringVar()

        header = tk.Frame(self, padx=14, pady=8)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text="Session folder", font=("TkDefaultFont", 10, "bold")).grid(row=0, column=0, sticky="w")
        tk.Entry(header, textvariable=self.session_folder_var, width=24).grid(row=0, column=1, sticky="w", padx=6)
        buttons = tk.Frame(header)
        buttons.grid(row=0, column=2, sticky="w")
        tk.Button(buttons, text="Use for both tabs", command=self._apply_session).grid(row=0, column=0)
        tk.Button(buttons, text="New session folder", command=self._new_session).grid(row=0, column=1, padx=(4, 0))
        tk.Button(buttons, text="Create folders", command=self._create_folders).grid(row=0, column=2, padx=(4, 0))
        tk.Button(buttons, text="Open", command=self._open_folder).grid(row=0, column=3, padx=(4, 0))
        tk.Label(header, textvariable=self.folder_state_var, fg="#666666").grid(row=0, column=3, sticky="w", padx=8)
        tk.Label(
            header,
            text="Documents/<folder>/trials/<folder>.txt (stim list)  ·  Documents/<folder>/harp (data)  ·  "
                 "Documents/<folder> (YAML)",
            fg="#666666",
        ).grid(row=1, column=0, columnspan=4, sticky="w")
        tk.Label(header, textvariable=self.header_status_var, fg="#1a5fb4").grid(
            row=2, column=0, columnspan=4, sticky="w"
        )

        self.notebook = ttk.Notebook(self)
        self.notebook.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 6))
        self.yaml_tab = YamlTab(self.notebook, self.session_folder_var)
        self.stim_tab = StimListTab(self.notebook, on_generated=self._stim_generated)
        self.notebook.add(self.stim_tab, text="  1. Stim list  ")
        self.notebook.add(self.yaml_tab, text="  2. Experiment YAML  ")

        self.session_folder_var.trace_add("write", self._update_folder_state)
        self._apply_session(quiet=True)  # new session: point both tabs at today's folder
        self._update_folder_state()

        self.bind_all("<MouseWheel>", self._on_wheel)
        self.bind_all("<Button-4>", self._on_wheel)
        self.bind_all("<Button-5>", self._on_wheel)
        self._fit_to_screen()

    # -- window size / scrolling -------------------------------------------

    def _fit_to_screen(self):
        """Open at the full content size, but never larger than the screen."""
        self.update_idletasks()
        tabs = (self.stim_tab, self.yaml_tab)
        content_w = max(tab.scroll.inner.winfo_reqwidth() for tab in tabs) + 40
        content_h = max(tab.scroll.inner.winfo_reqheight() + tab.footer.winfo_reqheight() for tab in tabs)
        width = content_w
        height = self.winfo_children()[0].winfo_reqheight() + content_h + 70
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        width = min(width, screen_w - 40)
        height = min(height, screen_h - 100)  # room for the taskbar and title bar
        self.geometry(f"{width}x{height}+10+10")
        if width < content_w or height < content_h:
            self.header_status_var.set("Window is smaller than the content: scroll, resize or maximize it.")

    def _on_wheel(self, event):
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return
        if event.num == 4:
            step = -1
        elif event.num == 5:
            step = 1
        else:
            step = -1 if event.delta > 0 else 1
        horizontal = bool(event.state & 0x0001)  # Shift + wheel
        while widget is not None:
            if getattr(widget, "scroll_container", False):
                view = widget.xview() if horizontal else widget.yview()
                if view != (0.0, 1.0):  # only scroll a canvas that actually overflows
                    (widget.xview_scroll if horizontal else widget.yview_scroll)(step, "units")
                    return
            widget = widget.master

    # -- session folder ----------------------------------------------------

    def _folder(self):
        return self.session_folder_var.get().strip()

    def _update_folder_state(self, *_):
        folder = self._folder()
        if not folder:
            self.folder_state_var.set("")
        elif (documents_dir() / folder).exists():
            self.folder_state_var.set("✓ folder exists")
        else:
            self.folder_state_var.set("new (created when you generate / save)")

    def _apply_session(self, quiet=False):
        folder = self._folder()
        if not folder:
            return
        self.stim_tab.apply_session_folder(folder)
        self.yaml_tab._fill_paths()
        self.yaml_tab.save_dir_var.set(str(documents_dir() / folder))
        if not quiet:
            self.header_status_var.set(f"Both tabs now use {folder}")

    def _new_session(self):
        """Next unused name for today: 2026-12-17-rec, then -rec2, -rec3, ..."""
        base = f"{date.today().isoformat()}-rec"
        name, number = base, 1
        while (documents_dir() / name).exists():
            number += 1
            name = f"{base}{number}"
        self.session_folder_var.set(name)
        self._apply_session(quiet=True)
        self._create_folders()

    def _create_folders(self):
        folder = self._folder()
        if not folder:
            messagebox.showwarning("Session folder", "Type a session folder name first.")
            return
        if re.search(r'[<>:"/\\|?*]', folder):
            messagebox.showerror("Session folder", 'A folder name cannot contain < > : " / \\ | ? *')
            return
        root = documents_dir() / folder
        try:
            for path in (root / "trials", root / "harp"):
                path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Could not create folders", str(exc))
            return
        self._apply_session(quiet=True)
        self._update_folder_state()
        self.header_status_var.set(f"Created {root} (trials, harp) and pointed both tabs at it")

    def _open_folder(self):
        root = documents_dir() / self._folder()
        if not root.exists():
            if not messagebox.askyesno("Open folder", f"{root} does not exist yet. Create it?"):
                return
            self._create_folders()
        open_in_file_browser(root)

    def _stim_generated(self, txt_path, trial_count, summary):
        self.yaml_tab.set_stimulus(Path(txt_path), trial_count, summary)
        self._update_folder_state()
        self.header_status_var.set(f"{trial_count} trials sent to the YAML tab")
        self.notebook.select(self.yaml_tab)


def _enable_windows_dpi_awareness():
    """Sharp text on scaled (125 % / 150 %) Windows displays instead of a blurry, oversized window."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


if __name__ == "__main__":
    _enable_windows_dpi_awareness()
    OdorSessionApp().mainloop()
