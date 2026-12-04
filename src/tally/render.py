"""Block Kit rendering for poll messages, the builder modal and help text."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from .parse import MAX_OPTION_LEN, MAX_OPTIONS, MAX_QUESTION_LEN, ParseError, PollSpec, validate
from .store import Poll

VOTE_ACTION_PREFIX = "vote_"
VOTE_ACTION_RE = re.compile(r"^vote_\d+$")
MENU_ACTION = "poll_menu"
MODAL_CALLBACK = "tally_create"

BAR_WIDTH = 12
MAX_MENTIONS = 30
_NUMBERS = [":one:", ":two:", ":three:", ":four:", ":five:", ":six:", ":seven:", ":eight:", ":nine:",
            ":keycap_ten:"]


def escape(text: str) -> str:
    """Escape Slack mrkdwn control characters so user text can't inject mentions or links."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _date(ts: int) -> str:
    return f"<!date^{int(ts)}^{{date_short_pretty}} at {{time}}|{int(ts)}>"


def _bar(frac: float) -> str:
    filled = max(0, min(BAR_WIDTH, round(frac * BAR_WIDTH)))
    return "█" * filled + "░" * (BAR_WIDTH - filled)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _label(i: int) -> str:
    return _NUMBERS[i] if i < len(_NUMBERS) else f"*{i + 1}.*"


def results_visible(poll: Poll) -> bool:
    return poll.closed or not poll.hide_results


def poll_text(poll: Poll) -> str:
    """Plain-text fallback used for notifications and screen readers."""
    prefix = "Poll closed" if poll.closed else "Poll"
    return f"{prefix}: {poll.question}"


def poll_blocks(poll: Poll) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "block_id": "question",
            "text": {"type": "mrkdwn", "text": f":bar_chart: *{escape(poll.question)}*"},
        }
    ]

    meta: list[str] = []
    if poll.anonymous:
        meta.append(":bust_in_silhouette: Anonymous")
    if poll.multiple:
        meta.append(f"Choose up to {poll.max_choices}" if poll.max_choices else "Choose any")
    else:
        meta.append("Choose one")
    if poll.hide_results and not poll.closed:
        meta.append(":see_no_evil: Results hidden until the poll closes" if poll.closes_at
                    else ":see_no_evil: Results hidden until the creator closes the poll (⋯ menu)")
    if poll.closed:
        meta.append(f":lock: Closed {_date(poll.closed_at)}" if poll.closed_at else ":lock: Closed")
    elif poll.closes_at:
        meta.append(f":alarm_clock: Closes {_date(poll.closes_at)}")
    blocks.append({"type": "context", "block_id": "meta",
                   "elements": [{"type": "mrkdwn", "text": "  ·  ".join(meta)}]})
    blocks.append({"type": "divider", "block_id": "div_top"})

    show = results_visible(poll)
    total = poll.total_votes
    for i, opt in enumerate(poll.options):
        lines = [f"{_label(i)} *{escape(opt.text)}*"]
        if show:
            pct = round(100 * opt.count / total) if total else 0
            lines.append(f"`{_bar(opt.count / total if total else 0)}` {pct}%  ·  {_plural(opt.count, 'vote')}")
            if not poll.anonymous and opt.voters:
                shown = " ".join(f"<@{v}>" for v in opt.voters[:MAX_MENTIONS])
                extra = len(opt.voters) - MAX_MENTIONS
                lines.append(shown + (f" +{extra} more" if extra > 0 else ""))
        block: dict[str, Any] = {
            "type": "section",
            "block_id": f"opt_{i}",
            "text": {"type": "mrkdwn", "text": "\n".join(lines)},
        }
        if not poll.closed:
            block["accessory"] = {
                "type": "button",
                "action_id": f"{VOTE_ACTION_PREFIX}{i}",
                "text": {"type": "plain_text", "text": "Vote", "emoji": False},
                "value": f"{poll.id}:{i}",
            }
        blocks.append(block)

    blocks.append({"type": "divider", "block_id": "div_bottom"})
    n = poll.voter_count
    footer = "1 person voted" if n == 1 else f"{n} people voted"
    blocks.append({
        "type": "context",
        "block_id": "footer",
        "elements": [{"type": "mrkdwn", "text": f"{footer}  ·  Poll by <@{poll.creator_id}>"}],
    })

    menu = [("mine", "Show my vote")]
    if not poll.closed:
        menu.append(("close", "Close poll"))
    menu.append(("delete", "Delete poll"))
    blocks.append({
        "type": "actions",
        "block_id": "menu",
        "elements": [{
            "type": "overflow",
            "action_id": MENU_ACTION,
            "options": [
                {"text": {"type": "plain_text", "text": label}, "value": f"{action}:{poll.id}"}
                for action, label in menu
            ],
        }],
    })
    return blocks


def help_text(command: str) -> str:
    c = command
    return "\n".join([
        "*Tally: simple, private polls*",
        f"`{c}` opens the poll builder.",
        f'`{c} "Question?" "Option 1" "Option 2" ...` creates a poll right away.',
        "",
        "*Options* (add after the quoted text):",
        "• `--anonymous`  hide who voted for what (even from the server's database)",
        "• `--multiple`  let people pick more than one option",
        "• `--limit 2`  let people pick up to 2 options",
        "• `--hide-results`  show results only once the poll closes",
        "• `--close-in 2h`  close automatically (`30m`, `2h`, `3d`, `1w`)",
        "",
        f'Example: `{c} "Team lunch?" "Pizza" "Tacos" "Sushi" --anonymous --close-in 1d`',
        "Use the ⋯ menu on a poll to see your vote, close it, or delete it.",
    ])


# ----------------------------------------------------------------------------- modal

_CLOSE_CHOICES = [
    ("never", "Never (close manually)", None),
    ("1h", "In 1 hour", timedelta(hours=1)),
    ("4h", "In 4 hours", timedelta(hours=4)),
    ("1d", "In 1 day", timedelta(days=1)),
    ("3d", "In 3 days", timedelta(days=3)),
    ("1w", "In 1 week", timedelta(weeks=1)),
]


def _opt(value: str, text: str) -> dict[str, Any]:
    return {"text": {"type": "plain_text", "text": text}, "value": value}


def create_modal(channel_id: str, prefill: str = "") -> dict[str, Any]:
    question: dict[str, Any] = {
        "type": "plain_text_input", "action_id": "value", "max_length": MAX_QUESTION_LEN,
        "placeholder": {"type": "plain_text", "text": "Where should we go for lunch?"},
    }
    if prefill:
        question["initial_value"] = prefill
    channel: dict[str, Any] = {
        "type": "conversations_select", "action_id": "value",
        "filter": {"include": ["public", "private"], "exclude_bot_users": True},
    }
    if channel_id:
        channel["initial_conversation"] = channel_id
    else:
        channel["default_to_current_conversation"] = True
    return {
        "type": "modal",
        "callback_id": MODAL_CALLBACK,
        "private_metadata": channel_id or "",
        "title": {"type": "plain_text", "text": "Create a poll"},
        "submit": {"type": "plain_text", "text": "Post poll"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {"type": "input", "block_id": "question", "label": {"type": "plain_text", "text": "Question"},
             "element": question},
            {"type": "input", "block_id": "options", "label": {"type": "plain_text", "text": "Options"},
             "hint": {"type": "plain_text", "text": f"One option per line, 2 to {MAX_OPTIONS}."},
             "element": {"type": "plain_text_input", "action_id": "value", "multiline": True,
                         "placeholder": {"type": "plain_text", "text": "Pizza\nTacos\nSushi"}}},
            {"type": "input", "block_id": "channel", "label": {"type": "plain_text", "text": "Post in"},
             "element": channel},
            {"type": "input", "block_id": "settings", "optional": True,
             "label": {"type": "plain_text", "text": "Settings"},
             "element": {"type": "checkboxes", "action_id": "value", "options": [
                 {**_opt("anonymous", "Anonymous"), "description": {
                     "type": "plain_text", "text": "Nobody, including admins, can see who voted for what."}},
                 {**_opt("multiple", "Allow multiple choices")},
                 {**_opt("hide", "Hide results until the poll closes")},
             ]}},
            {"type": "input", "block_id": "limit", "optional": True,
             "label": {"type": "plain_text", "text": "Max choices per person"},
             "hint": {"type": "plain_text", "text": "Only used with multiple choices. Leave empty for no limit."},
             "element": {"type": "number_input", "action_id": "value", "is_decimal_allowed": False,
                         "min_value": "1", "max_value": str(MAX_OPTIONS)}},
            {"type": "input", "block_id": "close", "optional": True,
             "label": {"type": "plain_text", "text": "Close automatically"},
             "element": {"type": "static_select", "action_id": "value",
                         "initial_option": _opt("never", "Never (close manually)"),
                         "options": [_opt(v, t) for v, t, _ in _CLOSE_CHOICES]}},
        ],
    }


def parse_modal(values: dict[str, Any]) -> tuple[PollSpec | None, str | None, dict[str, str]]:
    """Turn a view_submission state into (spec, channel_id, errors)."""
    def val(block: str) -> dict[str, Any]:
        return (values.get(block) or {}).get("value") or {}

    errors: dict[str, str] = {}
    question = (val("question").get("value") or "").strip()
    options = [line.strip(" \t-•*") for line in (val("options").get("value") or "").splitlines()]
    options = [o for o in options if o]
    channel = val("channel").get("selected_conversation")
    settings = {o["value"] for o in (val("settings").get("selected_options") or [])}
    limit_raw = val("limit").get("value")
    close_val = ((val("close").get("selected_option") or {}).get("value")) or "never"

    if not channel:
        errors["channel"] = "Pick a channel to post the poll in."
    if any(len(o) > MAX_OPTION_LEN for o in options):
        errors["options"] = f"Keep each option under {MAX_OPTION_LEN} characters."

    spec = PollSpec(
        question=question,
        options=options,
        anonymous="anonymous" in settings,
        multiple="multiple" in settings,
        hide_results="hide" in settings,
        close_in=next((d for v, _, d in _CLOSE_CHOICES if v == close_val), None),
    )
    if spec.multiple and limit_raw:
        try:
            spec.max_choices = int(limit_raw)
        except ValueError:
            errors["limit"] = "Enter a whole number."
    if not errors:
        try:
            validate(spec)
        except ParseError as exc:
            msg = str(exc)
            block = "question" if "question" in msg.lower() else "options"
            errors[block] = msg
    return (None if errors else spec), channel, errors
