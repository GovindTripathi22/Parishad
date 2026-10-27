"""
Parishad — Dimensional Unit Conversion & Multi-Parameter Fact Extractor.

Extracts all changed parameters independently with dimensional unit normalization:
- 54000 mV == 54 V
- 2000 kbps == 2 Mbps
- 60 minutes == 1 hour
- 125 °F == 51.67 °C
- 3.5 bar == 50.76 psi
- 1000 ms == 1 s
Detects ambiguous candidate values and returns INSUFFICIENT_EVIDENCE when appropriate.
Supports unified git diff parsing and domain-aware unit inference.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field as PyField


# ── Dimensional Unit Conversions ─────────────────────────────────────────────
# Maps normalized unit token -> (dimension, canonical_unit, to_canonical_fn)
_UNIT_CONVERSIONS: Dict[str, Tuple[str, str, Callable[[float], float]]] = {
    # Voltage
    "v": ("voltage", "V", lambda x: x),
    "volt": ("voltage", "V", lambda x: x),
    "volts": ("voltage", "V", lambda x: x),
    "mv": ("voltage", "V", lambda x: x / 1000.0),
    "millivolt": ("voltage", "V", lambda x: x / 1000.0),
    "millivolts": ("voltage", "V", lambda x: x / 1000.0),
    "kv": ("voltage", "V", lambda x: x * 1000.0),
    # Temperature
    "c": ("temperature", "C", lambda x: x),
    "°c": ("temperature", "C", lambda x: x),
    "celsius": ("temperature", "C", lambda x: x),
    "f": ("temperature", "C", lambda x: (x - 32.0) * 5.0 / 9.0),
    "°f": ("temperature", "C", lambda x: (x - 32.0) * 5.0 / 9.0),
    "fahrenheit": ("temperature", "C", lambda x: (x - 32.0) * 5.0 / 9.0),
    # Data rate
    "bps": ("data_rate", "Mbps", lambda x: x / 1_000_000.0),
    "kbps": ("data_rate", "Mbps", lambda x: x / 1000.0),
    "mbps": ("data_rate", "Mbps", lambda x: x),
    "gbps": ("data_rate", "Mbps", lambda x: x * 1000.0),
    # Time / Duration
    "ms": ("duration", "s", lambda x: x / 1000.0),
    "millisecond": ("duration", "s", lambda x: x / 1000.0),
    "milliseconds": ("duration", "s", lambda x: x / 1000.0),
    "s": ("duration", "s", lambda x: x),
    "sec": ("duration", "s", lambda x: x),
    "secs": ("duration", "s", lambda x: x),
    "second": ("duration", "s", lambda x: x),
    "seconds": ("duration", "s", lambda x: x),
    "min": ("duration", "min", lambda x: x),
    "mins": ("duration", "min", lambda x: x),
    "minute": ("duration", "min", lambda x: x),
    "minutes": ("duration", "min", lambda x: x),
    "hr": ("duration", "min", lambda x: x * 60.0),
    "hrs": ("duration", "min", lambda x: x * 60.0),
    "hour": ("duration", "min", lambda x: x * 60.0),
    "hours": ("duration", "min", lambda x: x * 60.0),
    "day": ("window_days", "days", lambda x: x),
    "days": ("window_days", "days", lambda x: x),
    # Pressure
    "bar": ("pressure", "bar", lambda x: x),
    "psi": ("pressure", "bar", lambda x: x / 14.5037738),
    "kpa": ("pressure", "bar", lambda x: x / 100.0),
    # Percentage & Counts
    "%": ("percentage", "%", lambda x: x),
    "percent": ("percentage", "%", lambda x: x),
    "pct": ("percentage", "%", lambda x: x),
    "defects": ("count", "defects", lambda x: x),
    "defect": ("count", "defects", lambda x: x),
    # Currency
    "$": ("currency", "USD", lambda x: x),
    "usd": ("currency", "USD", lambda x: x),
    "dollars": ("currency", "USD", lambda x: x),
    "dollar": ("currency", "USD", lambda x: x),
    # Current / Power / Frequency
    "a": ("current", "A", lambda x: x),
    "amp": ("current", "A", lambda x: x),
    "amps": ("current", "A", lambda x: x),
    "ampere": ("current", "A", lambda x: x),
    "ma": ("current", "A", lambda x: x / 1000.0),
    "w": ("power", "W", lambda x: x),
    "kw": ("power", "W", lambda x: x * 1000.0),
    "hz": ("frequency", "Hz", lambda x: x),
    "khz": ("frequency", "Hz", lambda x: x * 1000.0),
    "mhz": ("frequency", "Hz", lambda x: x * 1_000_000.0),
    "ghz": ("frequency", "Hz", lambda x: x * 1_000_000_000.0),
    # Mechanical
    "rpm": ("rotation", "RPM", lambda x: x),
    # Storage
    "gb": ("storage", "GB", lambda x: x),
    "mb": ("storage", "MB", lambda x: x),
    "tb": ("storage", "TB", lambda x: x),
}

_NUMBER_WITH_UNIT_RE = re.compile(
    r"(?:(?P<prefix_curr>\$)\s*(?P<curr_val>-?\d+(?:,\d{3})*(?:\.\d+)?))"
    r"|(?:\b(?P<val>-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(?P<unit>°?[A-Za-z%]+)\b)"
)


@dataclass
class ExtractedFact:
    fact_id: str = ""
    raw_value: float = 0.0
    canonical_value: float = 0.0
    raw_unit: str = ""
    canonical_unit: str = ""
    dimension: str = "generic"
    parameter_hint: str = "general_parameter"
    relation: str = "exact"
    source_span: Tuple[int, int] = (0, 0)
    context_snippet: str = ""
    is_baseline_reference: bool = False

    # Backwards-compatibility properties
    value: float = 0.0
    unit: str = ""
    display_unit: str = ""
    label: str = ""
    source_text: str = ""
    confidence: float = 0.95

    def __post_init__(self):
        if not self.value and self.raw_value:
            self.value = self.raw_value
        if not self.unit and self.canonical_unit:
            self.unit = self.canonical_unit
        if not self.display_unit:
            self.display_unit = self.raw_unit or self.canonical_unit
        if not self.label and self.parameter_hint:
            self.label = f"{self.parameter_hint} ({self.raw_value} {self.display_unit})".strip()
        if not self.source_text and self.context_snippet:
            self.source_text = self.context_snippet

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ExtractionBundle:
    facts: List[ExtractedFact] = field(default_factory=list)
    proposed_changes: List[ExtractedFact] = field(default_factory=list)
    is_ambiguous: bool = False
    ambiguity_reason: Optional[str] = None
    ambiguous_spans: List[str] = field(default_factory=list)


class ExtractionResult(BaseModel):
    """Backwards-compatible aggregated extraction model for callers."""
    has_signal: bool = PyField(False, description="True when at least one numeric fact was found.")
    all_facts: list[Any] = PyField(default_factory=list, description="Every numeric fact found.")
    proposed_fact: Optional[Any] = PyField(None, description="The resolved candidate fact.")
    change_detected: bool = PyField(False, description="True when a change transition was detected.")
    old_fact: Optional[Any] = PyField(None, description="The old value in a change.")
    new_fact: Optional[Any] = PyField(None, description="The new value in a change.")
    is_ambiguous: bool = PyField(False, description="True if multiple conflicting candidate parameters exist.")
    ambiguity_reason: Optional[str] = PyField(None, description="Diagnostic reason for ambiguity.")

    model_config = {"arbitrary_types_allowed": True}

    @property
    def facts(self) -> list[Any]:
        return self.all_facts


def normalize_unit_and_value(value: float, raw_unit: str) -> Tuple[str, str, float]:
    """Normalize arbitrary unit and value to (dimension, canonical_unit, canonical_value)."""
    if not raw_unit:
        return "generic", "", round(float(value), 4)
    key = raw_unit.strip().lower()
    if key in _UNIT_CONVERSIONS:
        dim, canon_unit, conv = _UNIT_CONVERSIONS[key]
        return dim, canon_unit, round(conv(float(value)), 4)
    return "generic", raw_unit.strip(), round(float(value), 4)


def _infer_relation(context: str) -> str:
    low = context.lower()
    if any(k in low for k in ("at most", "maximum", "max ", "not exceed", "<=", "upper limit", "cap at")):
        return "max"
    if any(k in low for k in ("at least", "minimum", "min ", "no less than", ">=", "floor")):
        return "min"
    if any(k in low for k in ("between", "range", "tolerance", "±")):
        return "range"
    return "exact"


def _is_baseline_clause(clause: str) -> bool:
    low = clause.lower()
    if re.search(r"\b(?:from|currently|current|existing|baseline|was|instead of)\s+[^,;.]*$", low):
        return True
    return False


def _extract_parameter_hint(clause: str) -> str:
    low = clause.lower()
    keywords = [
        "voltage", "thermal", "shutdown", "temperature", "can-fd", "baud", "speed",
        "bitrate", "refund", "window", "timeout", "latency", "pressure", "current",
        "frequency", "power", "battery", "overvoltage", "cutoff", "sla", "retention",
        "pump", "cooling", "defect", "defects", "jitter", "oscillator",
    ]
    matched = [k for k in keywords if k in low]
    return "_".join(matched[:2]) if matched else "general_parameter"


class FactExtractor:
    """Deterministic multi-parameter numeric & dimensional extractor with ambiguity detection."""

    def extract_bundle(self, text: str) -> ExtractionBundle:
        if not text:
            return ExtractionBundle()

        facts: List[ExtractedFact] = []
        for idx, match in enumerate(_NUMBER_WITH_UNIT_RE.finditer(text)):
            start, end = match.span()
            if match.group("prefix_curr"):
                raw_val = float(match.group("curr_val").replace(",", ""))
                raw_unit = "$"
            else:
                raw_val = float(match.group("val").replace(",", ""))
                raw_unit = match.group("unit") or ""

            dim, canon_unit, canon_val = normalize_unit_and_value(raw_val, raw_unit)
            if dim == "generic" and raw_unit.lower() in {"v1", "v2", "v3", "v4", "id", "pr", "sec"}:
                if raw_unit.lower().startswith("v") and "." in text[start:end + 3]:
                    continue

            left_ctx = text[max(0, start - 55):start]
            window_ctx = text[max(0, start - 55):min(len(text), end + 55)].strip()
            is_base = _is_baseline_clause(left_ctx)
            if re.search(r"\b(?:to|into|become|set\s+to|target\s+is|raised\s+to|reduced\s+to|changed\s+to)\s*$", left_ctx.lower()):
                is_base = False

            fact_id = "FACT-" + hashlib.sha1(f"{idx}:{start}:{raw_val}:{raw_unit}".encode()).hexdigest()[:8].upper()
            param_hint = _extract_parameter_hint(window_ctx)
            f_obj = ExtractedFact(
                fact_id=fact_id,
                raw_value=raw_val,
                canonical_value=canon_val,
                raw_unit=raw_unit,
                canonical_unit=canon_unit,
                dimension=dim,
                parameter_hint=param_hint,
                relation=_infer_relation(window_ctx),
                source_span=(start, end),
                context_snippet=window_ctx,
                is_baseline_reference=is_base,
                value=raw_val,
                unit=canon_unit,
                display_unit=raw_unit,
                label=f"{param_hint.replace('_', ' ').title()} ({raw_val} {raw_unit})".strip(),
                source_text=match.group(0),
                confidence=0.95,
            )
            facts.append(f_obj)

        by_dimension: Dict[str, List[ExtractedFact]] = {}
        for f in facts:
            by_dimension.setdefault(f.dimension, []).append(f)

        proposed: List[ExtractedFact] = []
        ambiguous = False
        ambiguity_reason: Optional[str] = None
        ambiguous_spans: List[str] = []

        for dim, group in by_dimension.items():
            non_baseline = [g for g in group if not g.is_baseline_reference]
            if len(non_baseline) == 1:
                proposed.append(non_baseline[0])
            elif len(non_baseline) > 1:
                transition_targets = [
                    g for g in non_baseline
                    if re.search(
                        r"\b(?:to|into|become|set\s+to|target\s+is|raised\s+to|reduced\s+to|changed\s+to|increased\s+to)\s*[:=]?\s*$",
                        text[max(0, g.source_span[0] - 35):g.source_span[0]].lower(),
                    )
                ]
                if len(transition_targets) == 1:
                    proposed.append(transition_targets[0])
                else:
                    target_pool = transition_targets if len(transition_targets) > 1 else non_baseline
                    hints = [g.parameter_hint for g in target_pool]
                    if len(set(hints)) == len(target_pool) and "general_parameter" not in hints:
                        proposed.extend(target_pool)
                    else:
                        ambiguous = True
                        ambiguous_spans.extend([f"{g.raw_value} {g.raw_unit} ('{g.context_snippet}')" for g in target_pool])
                        ambiguity_reason = (
                            f"INSUFFICIENT_EVIDENCE: Multiple competing {dim} values detected ({', '.join(f'{g.raw_value}{g.raw_unit}' for g in target_pool)}) "
                            f"without unambiguous target binding. Please specify which parameter is being modified."
                        )

        return ExtractionBundle(
            facts=facts,
            proposed_changes=proposed,
            is_ambiguous=ambiguous,
            ambiguity_reason=ambiguity_reason,
            ambiguous_spans=ambiguous_spans,
        )


_default_extractor = FactExtractor()


# ── Domain Unit Inference from Parameter/Variable Name (for git diffs) ─────────
_PARAM_UNIT_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"(?:OVERVOLT|UNDERVOLT|VOLT|VOLTAGE|V_LIMIT|VMAX|VMIN|_V\b|^V\b)", re.IGNORECASE), "V", "V"),
    (re.compile(r"(?:TEMP|THERMAL|CELSIUS|DEG_?C)", re.IGNORECASE), "°C", "°C"),
    (re.compile(r"(?:FAHRENHEIT|DEG_?F)", re.IGNORECASE), "°F", "°F"),
    (re.compile(r"(?:CAN_?FD|BAUD|BITRATE|BANDWIDTH|MBPS)", re.IGNORECASE), "Mbps", "Mbps"),
    (re.compile(r"(?:KBPS)", re.IGNORECASE), "kbps", "kbps"),
    (re.compile(r"(?:GBPS)", re.IGNORECASE), "Gbps", "Gbps"),
    (re.compile(r"(?:LATENCY|TIMEOUT|DELAY|PERIOD_?MS|_MS\b|^MS\b)", re.IGNORECASE), "ms", "ms"),
    (re.compile(r"(?:REFUND|WINDOW|DAYS?|_DAYS?\b)", re.IGNORECASE), "days", "days"),
    (re.compile(r"(?:SLA|HOURS?|_HRS?\b)", re.IGNORECASE), "hours", "hours"),
    (re.compile(r"(?:BUDGET|COST|PRICE|USD|DOLLAR|\$)", re.IGNORECASE), "USD", "$"),
    (re.compile(r"(?:MEMORY|RAM|POD_MEM|ALLOC|_GB\b)", re.IGNORECASE), "GB", "GB"),
    (re.compile(r"(?:RPM|ROTATION)", re.IGNORECASE), "RPM", "RPM"),
    (re.compile(r"(?:CURRENT|AMPERE|_AMPS?\b)", re.IGNORECASE), "A", "A"),
    (re.compile(r"(?:DEFECT|DEFECTS)", re.IGNORECASE), "defects", "defects"),
]


def infer_domain_unit(param_name: str) -> tuple[str, str]:
    if not param_name:
        return "", ""
    for pat, canon, disp in _PARAM_UNIT_PATTERNS:
        if pat.search(param_name):
            return canon, disp
    return "", ""


def is_git_diff(text: str) -> bool:
    if not text:
        return False
    if "diff --git" in text:
        return True
    if re.search(r"^@@\s+-\d+,\d+\s+\+\d+,\d+\s+@@", text, re.MULTILINE):
        return True
    if re.search(r"^---\s+[ab]/", text, re.MULTILINE) and re.search(r"^\+\+\+\s+[ab]/", text, re.MULTILINE):
        return True
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    has_minus = any(line.startswith("-") and not line.startswith("---") for line in lines)
    has_plus = any(line.startswith("+") and not line.startswith("+++") for line in lines)
    return has_minus and has_plus and any(line.startswith("@@") or "diff" in line or line.startswith("index ") for line in lines)


def extract_facts_from_diff(diff_text: str) -> ExtractionResult:
    if not diff_text or not diff_text.strip():
        return ExtractionResult()

    re_define = re.compile(r"#define\s+([A-Za-z0-9_]+)\s+([0-9]+(?:\.[0-9]+)?)[fF]?", re.IGNORECASE)
    re_const = re.compile(r"(?:const|let|var|val|float|double|int\w*|static|final)\s+([A-Za-z0-9_]+)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)[fF]?", re.IGNORECASE)
    re_assign = re.compile(r"[\"']?([A-Za-z0-9_]+)[\"']?\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)[fF]?", re.IGNORECASE)

    def parse_line_constant(line: str) -> tuple[str, float] | None:
        clean = line.strip().lstrip("+-").strip()
        m = re_define.search(clean) or re_const.search(clean) or re_assign.search(clean)
        if m:
            param_name = m.group(1)
            try:
                val = float(m.group(2))
                return param_name, val
            except ValueError:
                return None
        return None

    old_map: dict[str, float] = {}
    new_map: dict[str, float] = {}
    lines = diff_text.splitlines()

    for line in lines:
        if line.startswith("---") or line.startswith("+++"):
            continue
        if line.startswith("-"):
            res = parse_line_constant(line)
            if res:
                old_map[res[0]] = res[1]
        elif line.startswith("+"):
            res = parse_line_constant(line)
            if res:
                new_map[res[0]] = res[1]

    changed_vars = [k for k in new_map if k in old_map and old_map[k] != new_map[k]]
    if not changed_vars:
        changed_vars = [k for k in new_map if k in old_map] or list(new_map.keys())

    all_facts: list[ExtractedFact] = []
    old_fact: ExtractedFact | None = None
    new_fact: ExtractedFact | None = None
    change_detected = False

    for var_name in changed_vars:
        old_val = old_map.get(var_name)
        new_val = new_map.get(var_name)

        canon_unit, disp_unit = infer_domain_unit(var_name)
        pretty_label = " ".join(word.capitalize() for word in var_name.split("_") if word)

        if old_val is not None:
            o_fact = ExtractedFact(
                value=old_val,
                unit=canon_unit,
                display_unit=disp_unit,
                label=f"{pretty_label} ({old_val} {disp_unit})".strip(),
                source_text=f"-{var_name} {old_val}",
                confidence=0.96,
            )
            all_facts.append(o_fact)
            if not old_fact:
                old_fact = o_fact

        if new_val is not None:
            n_fact = ExtractedFact(
                value=new_val,
                unit=canon_unit,
                display_unit=disp_unit,
                label=f"{pretty_label} ({new_val} {disp_unit})".strip(),
                source_text=f"+{var_name} {new_val}",
                confidence=0.96,
            )
            all_facts.append(n_fact)
            if not new_fact:
                new_fact = n_fact

        if old_val is not None and new_val is not None and old_val != new_val:
            change_detected = True

    if not all_facts:
        return ExtractionResult()

    proposed = new_fact or (all_facts[-1] if all_facts else None)

    return ExtractionResult(
        has_signal=len(all_facts) > 0,
        all_facts=all_facts,
        proposed_fact=proposed,
        change_detected=change_detected,
        old_fact=old_fact,
        new_fact=new_fact,
        is_ambiguous=len(changed_vars) > 1,
        ambiguity_reason=f"Multiple modified constants in diff: {', '.join(changed_vars)}" if len(changed_vars) > 1 else None,
    )


# ── Backwards-Compatible Public API ──────────────────────────────────────────

_CHANGE_RE = re.compile(
    r"from\s+"
    r"(\$?\s*-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"\s*([°]?[A-Za-z%]+)?"
    r"\s+to\s+"
    r"(\$?\s*-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"\s*([°]?[A-Za-z%]+)?",
    re.IGNORECASE,
)


def extract_facts(text: str) -> ExtractionResult:
    """Extract numeric facts from free-form text or git diff."""
    if not text or not text.strip():
        return ExtractionResult()

    if is_git_diff(text):
        diff_res = extract_facts_from_diff(text)
        if diff_res.has_signal:
            return diff_res

    # Use FactExtractor bundle
    bundle = _default_extractor.extract_bundle(text)
    if not bundle.facts:
        return ExtractionResult()

    # Check for "from X to Y" pattern
    old_fact: Optional[ExtractedFact] = None
    new_fact: Optional[ExtractedFact] = None
    change_detected = False

    change_m = _CHANGE_RE.search(text)
    if change_m:
        raw_old = float(change_m.group(1).replace("$", "").replace(",", "").strip())
        unit_old = (change_m.group(2) or ("USD" if "$" in change_m.group(1) else "")).strip()
        raw_new = float(change_m.group(3).replace("$", "").replace(",", "").strip())
        unit_new = (change_m.group(4) or unit_old or ("USD" if "$" in change_m.group(3) else "")).strip()

        _, c_unit_old, _ = normalize_unit_and_value(raw_old, unit_old)
        _, c_unit_new, _ = normalize_unit_and_value(raw_new, unit_new)

        old_fact = ExtractedFact(
            value=raw_old,
            unit=c_unit_old,
            display_unit=unit_old,
            label=f"Baseline ({raw_old} {unit_old})",
            source_text=f"from {raw_old} {unit_old}",
        )
        new_fact = ExtractedFact(
            value=raw_new,
            unit=c_unit_new,
            display_unit=unit_new,
            label=f"Proposed ({raw_new} {unit_new})",
            source_text=f"to {raw_new} {unit_new}",
        )
        change_detected = True

    # Choose proposed fact: from change, or proposed_changes from bundle, or last fact
    proposed = new_fact
    if not proposed:
        if bundle.proposed_changes:
            proposed = bundle.proposed_changes[0]
        elif bundle.facts:
            non_base = [f for f in bundle.facts if not f.is_baseline_reference]
            proposed = non_base[-1] if non_base else bundle.facts[-1]

    is_ambiguous = bundle.is_ambiguous
    ambiguity_reason = bundle.ambiguity_reason
    if change_detected and len(_CHANGE_RE.findall(text)) == 1:
        is_ambiguous = False
        ambiguity_reason = None

    return ExtractionResult(
        has_signal=len(bundle.facts) > 0,
        all_facts=bundle.facts,
        proposed_fact=proposed,
        change_detected=change_detected,
        old_fact=old_fact,
        new_fact=new_fact,
        is_ambiguous=is_ambiguous,
        ambiguity_reason=ambiguity_reason,
    )
