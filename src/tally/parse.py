"""Parsing of the slash command text into a poll specification.

Examples::

    /poll "Where should we eat?" "Pizza" "Tacos" "Sushi"
    /poll "Which days work?" "Mon" "Tue" "Wed" --multiple --anonymous
    /poll "Ship it?" "Yes" "No" --hide-results --close-in 2h
    /poll "Pick two" "A" "B" "C" "D" --limit 2
    /poll                 -> opens the poll builder dialog
    /poll Lunch plans?    -> opens the dialog with the question pre-filled
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from .config import parse_duration

MAX_OPTIONS = 20
MAX_QUESTION_LEN = 300
MAX_OPTION_LEN = 150
MIN_CLOSE = timedelta(minutes=1)
MAX_CLOSE = timedelta(days=365)

# Slack clients (especially macOS) frequently auto-convert quotes.
_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "″": '"', "＂": '"'})


class ParseError(ValueError):
    pass


@dataclass
class PollSpec:
    question: str
    options: list[str]
    anonymous: bool = False
    multiple: bool = False
    max_choices: int = 0
    hide_results: bool = False
    close_in: timedelta | None = None


@dataclass
class Command:
    kind: str  # "create" | "modal" | "help"
    spec: PollSpec | None = None
    prefill: str = ""
    warnings: list[str] = field(default_factory=list)


def tokenize(text: str) -> list[tuple[str, bool]]:
    """Split on whitespace, honouring double quotes. Returns (token, was_quoted)."""
    text = text.translate(_QUOTES)
    tokens: list[tuple[str, bool]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == '"':
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                buf.append(text[i])
                i += 1
            if i >= n:
                raise ParseError("Unmatched quote. Wrap the question and every option in double quotes.")
            i += 1  # closing quote
            tokens.append(("".join(buf).strip(), True))
            continue
        start = i
        while i < n and not text[i].isspace() and text[i] != '"':
            i += 1
        tokens.append((text[start:i], False))
    return tokens


_FLAG_ALIASES = {
    "anonymous": "anonymous", "anon": "anonymous", "a": "anonymous",
    "multiple": "multiple", "multi": "multiple", "m": "multiple",
    "hide-results": "hide", "hidden": "hide", "hide": "hide", "secret": "hide",
    "limit": "limit", "max": "limit",
    "close-in": "close", "closes-in": "close", "close": "close", "deadline": "close", "for": "close",
}
_BARE_WORDS = {"anonymous", "anon", "multiple", "multi", "hidden"}
_NEEDS_VALUE = {"limit", "close"}


def parse_command(text: str) -> Command:
    text = (text or "").strip()
    if not text:
        return Command(kind="modal")
    if text.lower() in ("help", "-h", "--help", "?"):
        return Command(kind="help")

    tokens = tokenize(text)
    if not any(quoted for _, quoted in tokens):
        # Free text with no quotes: treat it as the question and open the dialog.
        return Command(kind="modal", prefill=text[:MAX_QUESTION_LEN])

    strings: list[str] = []
    flags: dict[str, str | bool] = {}
    i = 0
    while i < len(tokens):
        tok, quoted = tokens[i]
        i += 1
        if quoted:
            strings.append(tok)
            continue
        raw = tok
        if tok.startswith("-"):
            tok = tok.lstrip("-")
        elif tok.lower() not in _BARE_WORDS:
            raise ParseError(
                f"I didn't understand `{raw}`. Wrap the question and each option in double quotes, "
                'e.g. `/poll "Lunch?" "Pizza" "Tacos"`.'
            )
        name, eq, value = tok.partition("=")
        key = _FLAG_ALIASES.get(name.lower())
        if key is None:
            raise ParseError(f"Unknown option `{raw}`. Try `help` for the list of options.")
        if key == "multiple" and eq:
            key = "limit"
        if key in _NEEDS_VALUE and not eq:
            if i < len(tokens) and not tokens[i][0].startswith("-"):
                value = tokens[i][0]
                i += 1
            else:
                raise ParseError(f"`{raw}` needs a value, e.g. `{raw} 2`.")
        flags[key] = value if key in _NEEDS_VALUE or key == "limit" else True

    if not strings or not strings[0]:
        raise ParseError("Your poll needs a question.")
    question, options = strings[0], [o for o in strings[1:] if o]
    spec = PollSpec(question=question, options=options)
    spec.anonymous = bool(flags.get("anonymous"))
    spec.hide_results = bool(flags.get("hide"))
    spec.multiple = bool(flags.get("multiple")) or "limit" in flags
    if "limit" in flags:
        try:
            spec.max_choices = int(str(flags["limit"]))
        except ValueError as exc:
            raise ParseError("The choice limit must be a whole number, e.g. `--limit 2`.") from exc
        if spec.max_choices < 1:
            raise ParseError("The choice limit must be at least 1.")
    if "close" in flags:
        try:
            spec.close_in = parse_duration(str(flags["close"]))
        except ValueError as exc:
            raise ParseError("Durations look like `30m`, `2h`, `3d` or `1w`.") from exc
    validate(spec)
    return Command(kind="create", spec=spec)


def validate(spec: PollSpec) -> None:
    spec.question = spec.question.strip()
    spec.options = [o.strip() for o in spec.options if o.strip()]
    if not spec.question:
        raise ParseError("Your poll needs a question.")
    if len(spec.question) > MAX_QUESTION_LEN:
        raise ParseError(f"Keep the question under {MAX_QUESTION_LEN} characters.")
    if len(spec.options) < 2:
        raise ParseError("Add at least two options.")
    if len(spec.options) > MAX_OPTIONS:
        raise ParseError(f"A poll can have at most {MAX_OPTIONS} options.")
    for o in spec.options:
        if len(o) > MAX_OPTION_LEN:
            raise ParseError(f"Keep each option under {MAX_OPTION_LEN} characters.")
    seen: set[str] = set()
    for o in spec.options:
        if o.casefold() in seen:
            raise ParseError(f"The option “{o}” appears more than once.")
        seen.add(o.casefold())
    if spec.max_choices >= len(spec.options):
        spec.max_choices = 0  # a limit >= number of options is no limit at all
    if spec.max_choices == 1:
        spec.multiple, spec.max_choices = False, 0
    if spec.close_in is not None and not (MIN_CLOSE <= spec.close_in <= MAX_CLOSE):
        raise ParseError("A poll can close between 1 minute and 365 days from now.")
