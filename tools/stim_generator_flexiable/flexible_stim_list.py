from pathlib import Path
import csv
import json
import random
import tkinter as tk
from tkinter import filedialog, messagebox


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


# ---------------------------------------------------------------------------
# Core logic (no GUI)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def _parse_int(text, name, minimum=0):
    try:
        value = int(str(text).strip())
    except ValueError:
        raise ValueError(f"{name} must be a whole number.") from None
    if value < minimum:
        raise ValueError(f"{name} must be {minimum} or greater.")
    return value


class MixStimListGui(tk.Tk):
    def __init__(self):
        super().__init__()

        self.title("Six Odor Stim List Generator")
        self.resizable(False, False)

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
        frame = tk.Frame(self, padx=14, pady=14)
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

        self.canvas = tk.Canvas(table_box, width=560, height=230, highlightthickness=0)
        scrollbar = tk.Scrollbar(table_box, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        scrollbar.grid(row=2, column=1, sticky="ns")
        self.table = tk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.table, anchor="nw")
        self.table.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Enter>", lambda _: self.canvas.bind_all("<MouseWheel>", self._on_wheel))
        self.canvas.bind("<Leave>", lambda _: self.canvas.unbind_all("<MouseWheel>"))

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

        actions = tk.Frame(frame)
        actions.grid(row=4, column=0, sticky="ew", pady=(10, 0))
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

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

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


if __name__ == "__main__":
    MixStimListGui().mainloop()
