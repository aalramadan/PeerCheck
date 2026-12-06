"""Templates, the files that set the rules of a venue and the options of every check."""

from __future__ import annotations

import dataclasses
import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PAGE_NUMBER_POLICIES = ("ignore", "warning", "error")
TOP_KEYS = {"name", "source", "file_pattern", "id_column", "format", "checks"}
# The paper sizes that a template may name in place of the height and the width in points.
PAPER_SIZES = {"letter": (792.0, 612.0), "a4": (842.0, 595.0)}
STYLES = ("IEEE", "ACM")
# The sections that a template may hold under checks. An unknown one is most likely a misspelled key.
CHECK_NAMES = ("layout", "anonymity", "hidden_text", "references", "fonts", "margins", "line_numbers",
               "images", "accessibility", "title", "density", "active_content", "cocodet", "editlens", "duplicates",
               "citations", "short_reviews", "canary", "conflicts")
# The shipped template that applies when a command names no --template.
DEFAULT = "default"
# Submission systems name a downloaded PDF with its number after paper or submission, such as CONF_2027_paper_12.pdf
# or conf27-paper12.pdf. A name may also be the number alone, such as 12.pdf.
PAPER_NUMBER = (re.compile(r"(?:paper|submission)[\W_]*(\d+)", re.IGNORECASE),
                re.compile(r"^#?(\d+)\.pdf$", re.IGNORECASE))
FORMAT_KEYS = {
    "style", "paper_size", "paper_size_tolerance", "columns", "main_pages", "reference_pages", "margins",
    "margin_tolerance", "body_font_max", "body_font_min", "leading_min", "reference_font_min", "page_numbers",
    "required_headings", "require_abstract", "exempt_sections", "exempt_pages_max",
}
# The rules that PeerCheck reads from the batch of PDFs where a template leaves them out.
# The keys of earlier templates and the keys that took their place. A template may still hold the earlier key.
RENAMED_CHECKS = {"sigsoft": "anonymity"}
DETECTED_FORMAT_KEYS = ("style", "paper_size", "columns")
# A wheel holds the shipped templates in peercheck/templates/, and a source checkout keeps them in templates/ beside src/.
_PACKAGE = Path(__file__).resolve().parent
PROFILES = _PACKAGE / "templates" if (_PACKAGE / "templates").is_dir() else _PACKAGE.parent / "templates"
# Options of the checks that hold a list of strings.
LIST_OPTIONS = {"anonymity": ("allowed_hosts",), "hidden_text": ("extra_phrases",)}
# The settings that decide between two readings of a batch and therefore take true or false and nothing else.
SWITCH_OPTIONS = {"anonymity": ("required",)}


class ProfileError(ValueError):
    """A profile that misses a key, holds an unknown key, or sets a wrong value."""


@dataclass(frozen=True)
class FormatRules:
    """Page, paper, margin, font, and heading limits of a venue.

    A venue sets only the rules it states. Each other rule keeps its default or stays None, which leaves the rule
    unchecked. The style, the paper size, and the columns that stay None come from the batch of PDFs."""

    style: str | None
    paper_size: tuple[float, float] | None
    paper_size_tolerance: float
    columns: int | None
    main_pages: int | None
    reference_pages: int | None
    margins: tuple[float, float, float, float] | None
    margin_tolerance: float
    body_font_max: float | None
    body_font_min: float | None
    leading_min: float | None
    reference_font_min: float | None
    page_numbers: str
    required_headings: tuple[str, ...]
    require_abstract: bool
    exempt_sections: tuple[str, ...] = ()
    exempt_pages_max: float | None = None
    # The rules among style, paper_size, and columns that come from the batch, whose findings are warnings.
    from_batch: tuple[str, ...] = ()


@dataclass(frozen=True)
class Profile:
    """Everything PeerCheck needs to know about one venue."""

    key: str
    name: str
    source: str
    file_pattern: str | None
    id_column: str | None
    format: FormatRules
    checks: dict[str, dict[str, Any]]

    def paper_id(self, filename: str) -> int | None:
        """Return the paper number in a file name, or None if the name holds none."""
        return paper_number(filename, self.file_pattern)

    def options(self, check: str) -> dict[str, Any]:
        """Return the options of one check, empty if the profile sets none."""
        return self.checks.get(check) or {}

    def runs(self, check: str) -> bool:
        """Return whether a check runs, which holds while its key stands in the template."""
        return check in self.checks

    def undetected(self) -> tuple[str, ...]:
        """Return the format rules that the template leaves to the batch of PDFs."""
        return tuple(name for name in DETECTED_FORMAT_KEYS if getattr(self.format, name) is None)

    def with_format(self, **rules) -> Profile:
        """Return the profile with some format rules set, such as the ones read from the batch."""
        return dataclasses.replace(self, format=dataclasses.replace(self.format, **rules))


def paper_number(filename: str, pattern: str | None = None) -> int | None:
    """Return the paper number in a file name through a pattern of a profile, else through the forms of the systems.

    The number after the last paper or submission of the name counts, since a year may follow an earlier one, as in
    submission_2027_paper_12.pdf."""
    for regex in (re.compile(pattern, re.IGNORECASE),) if pattern else PAPER_NUMBER:
        matches = regex.findall(filename)
        if matches:
            return int(matches[-1])
    return None


def available() -> list[str]:
    """Return the keys of the filled profiles that ship with PeerCheck."""
    return sorted(item.stem for item in PROFILES.glob("*.yaml") if item.stem != DEFAULT)


def load(name_or_path: str) -> Profile:
    """Load a shipped profile by its key, such as icse-2027, or a profile file by its path."""
    path = Path(name_or_path)
    if path.suffix in (".yaml", ".yml"):
        key, missing = path.stem, f"template file not found: {name_or_path}"
    else:
        path, key, missing = PROFILES / f"{name_or_path}.yaml", name_or_path, f"unknown template {name_or_path!r}"
    if not path.is_file():
        raise ProfileError(f"{missing}; shipped templates: {', '.join(available())}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise ProfileError(f"template {key}: the file is not saved as UTF-8") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        raise ProfileError(f"template {key}: {f'line {mark.line + 1}' if mark else 'the file'} is no valid YAML "
                           f"({getattr(exc, 'problem', None) or exc})") from exc
    return parse(data, key)


def parse(data: Any, key: str) -> Profile:
    """Check the keys and the values of a loaded profile and return the profile."""
    if data is None:
        raise ProfileError(f"template {key} holds no values; copy templates/{DEFAULT}.yaml and set the rules of the venue")
    if not isinstance(data, dict):
        raise ProfileError(f"template {key}: the file must hold a mapping")
    _keys(data, TOP_KEYS, f"template {key}")
    rules = {} if data.get("format") is None else data["format"]
    if not isinstance(rules, dict):
        raise ProfileError(f"template {key}: format must be a mapping")
    _keys(rules, FORMAT_KEYS, f"template {key}, format")
    pattern = None if data.get("file_pattern") is None else str(data["file_pattern"])
    if pattern is not None:
        try:
            groups = re.compile(pattern).groups
        except re.error as exc:
            raise ProfileError(f"template {key}: file_pattern does not compile ({exc})") from exc
        if groups != 1:
            raise ProfileError(f"template {key}: file_pattern needs exactly one group for the paper ID")
    if rules.get("page_numbers", "ignore") not in PAGE_NUMBER_POLICIES:
        raise ProfileError(f"template {key}: page_numbers must be one of {', '.join(PAGE_NUMBER_POLICIES)}")
    # A template without the section checks runs the checks of the default template.
    checks = (data["checks"] or {}) if "checks" in data else _default_checks()
    if not isinstance(checks, dict):
        raise ProfileError(f"template {key}: checks must be a mapping")
    _keys(checks, {*CHECK_NAMES, *RENAMED_CHECKS}, f"template {key}, checks")
    for old, new in RENAMED_CHECKS.items():
        if old in checks:
            checks = {new: None, **{name: options for name, options in checks.items() if name != old}}
    return Profile(
        key=key,
        name=str(data.get("name") or key),
        source=str(data.get("source") or ""),
        file_pattern=pattern,
        id_column=None if data.get("id_column") is None else str(data["id_column"]),
        format=FormatRules(
            style=_style(rules.get("style"), key),
            paper_size=_paper_size(rules.get("paper_size"), key),
            paper_size_tolerance=_number(rules, "paper_size_tolerance", key, 5),
            columns=_number(rules, "columns", key, kind=int),
            main_pages=_number(rules, "main_pages", key, kind=int),
            reference_pages=_number(rules, "reference_pages", key, kind=int),
            margins=None if rules.get("margins") is None else _numbers(rules["margins"], 4, key, "margins"),
            margin_tolerance=_number(rules, "margin_tolerance", key, 18),
            body_font_max=_number(rules, "body_font_max", key),
            body_font_min=_number(rules, "body_font_min", key),
            leading_min=_number(rules, "leading_min", key),
            reference_font_min=_number(rules, "reference_font_min", key),
            page_numbers=str(rules.get("page_numbers", "ignore")),
            required_headings=tuple(
                h.lower() for h in strings(rules.get("required_headings"), f"template {key}: required_headings")),
            require_abstract=bool(rules.get("require_abstract", True)),
            exempt_sections=tuple(
                s.lower() for s in strings(rules.get("exempt_sections"), f"template {key}: exempt_sections")),
            exempt_pages_max=_number(rules, "exempt_pages_max", key),
        ),
        checks={str(name): _check_options(str(name), options, f"template {key}: checks.{name}")
                for name, options in checks.items()},
    )


def strings(value: Any, where: str) -> tuple[str, ...]:
    """Return a list of a profile as strings, where one string is a list of one and nothing an empty list."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)) and all(isinstance(item, (str, int, float)) for item in value):
        return tuple(str(item) for item in value)
    raise ProfileError(f"{where} must be a string or a list of strings")


def _check_options(name: str, options: Any, where: str) -> dict[str, Any]:
    """Return the options of one check, which hold no switch, since a commented-out key turns the check off."""
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise ProfileError(f"{where} must hold settings or nothing; a # before the key {name} turns the check off")
    if "enabled" in options:
        raise ProfileError(f"{where}.enabled is no setting; a # before the key {name} turns the check off")
    for option in SWITCH_OPTIONS.get(name, ()):
        if options.get(option) is not None and not isinstance(options[option], bool):
            raise ProfileError(f"{where}.{option} must be true or false")
    lists = {option: list(strings(options[option], f"{where}.{option}"))
             for option in LIST_OPTIONS.get(name, ()) if option in options}
    return {**options, **lists}


def _keys(data: dict, allowed: set[str], where: str) -> None:
    """Refuse a key that the template may not hold, with the allowed key that is closest to it."""
    unknown = sorted(str(name) for name in set(data) - allowed)
    if unknown:
        close = {name: difflib.get_close_matches(name, sorted(allowed), n=1) for name in unknown}
        named = ", ".join(f"{name} (did you mean {close[name][0]}?)" if close[name] else name for name in unknown)
        raise ProfileError(f"{where}: unknown keys {named}")


def _default_checks() -> dict[str, dict[str, Any]]:
    return load(DEFAULT).checks


def _style(value: Any, key: str) -> str | None:
    """Return the style of a template in capitals, or None for a style that the batch of PDFs gives."""
    if value is None:
        return None
    if str(value).upper() not in STYLES:
        raise ProfileError(f"template {key}: style must be one of {', '.join(STYLES)}, not {value!r}")
    return str(value).upper()


def _paper_size(value: Any, key: str) -> tuple[float, float] | None:
    """Return a paper size as its height and width in points, from a name such as letter or from two numbers."""
    if value is None:
        return None
    if isinstance(value, str):
        if value.lower() not in PAPER_SIZES:
            raise ProfileError(f"template {key}: paper_size must be {' or '.join(PAPER_SIZES)}, or the height and "
                               f"the width in points, not {value!r}")
        return PAPER_SIZES[value.lower()]
    return _numbers(value, 2, key, "paper_size")


def _numbers(value: Any, size: int, key: str, name: str) -> tuple:
    try:
        numbers = tuple(float(v) for v in value) if isinstance(value, (list, tuple)) else ()
    except (TypeError, ValueError):
        numbers = ()
    if len(numbers) != size:
        raise ProfileError(f"template {key}: {name} must list {size} numbers")
    return numbers


def _number(rules: dict, name: str, key: str, default: float | None = None, kind: type = float) -> float | None:
    """Return a format rule as a number: its default without a value, or None for a rule without one."""
    value = default if rules.get(name) is None else rules[name]
    if value is None:
        return None
    try:
        return kind(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProfileError(f"template {key}: {name} must be a number, not {value!r}") from exc
