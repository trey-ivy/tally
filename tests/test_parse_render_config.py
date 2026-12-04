from __future__ import annotations

import json
from datetime import timedelta

import pytest

from tally.config import ConfigError, load, parse_duration
from tally.parse import ParseError, parse_command
from tally.render import create_modal, escape, parse_modal, poll_blocks
from tally.store import Option, Poll

# ----------------------------------------------------------------------------- parse


def test_basic_poll():
    c = parse_command('"Lunch?" "Pizza" "Tacos"')
    assert c.kind == "create"
    assert c.spec.question == "Lunch?"
    assert c.spec.options == ["Pizza", "Tacos"]
    assert not (c.spec.anonymous or c.spec.multiple or c.spec.hide_results)


def test_smart_quotes_and_flags():
    c = parse_command("“Which days?” “Mon” “Tue” “Wed” --multiple -a --close-in 2h")
    s = c.spec
    assert s.options == ["Mon", "Tue", "Wed"]
    assert s.multiple and s.anonymous
    assert s.close_in == timedelta(hours=2)


def test_limit_implies_multiple_and_bare_words():
    s = parse_command('"Pick" "A" "B" "C" "D" --limit=2 anonymous hidden').spec
    assert s.multiple and s.max_choices == 2 and s.anonymous and s.hide_results
    s = parse_command('"Pick" "A" "B" "C" --multiple=2').spec
    assert s.multiple and s.max_choices == 2


def test_limit_of_one_is_single_choice():
    s = parse_command('"Pick" "A" "B" "C" --limit 1').spec
    assert not s.multiple and s.max_choices == 0


def test_escaped_quote_inside_option():
    s = parse_command(r'"Say \"hi\"?" "yes" "no"').spec
    assert s.question == 'Say "hi"?'


@pytest.mark.parametrize("text,kind,prefill", [
    ("", "modal", ""),
    ("help", "help", ""),
    ("Lunch plans?", "modal", "Lunch plans?"),
])
def test_modal_and_help(text, kind, prefill):
    c = parse_command(text)
    assert c.kind == kind and c.prefill == prefill


@pytest.mark.parametrize("text", [
    '"Q?" "only one"',
    '"Q?" "a" "A"',
    '"Q?" "a" "b" --bogus',
    '"Q?" "a" "b" stray',
    '"Q?" "a" "b',
    '"Q?" "a" "b" --close-in',
    '"Q?" "a" "b" --close-in 2years',
    '"Q?" "a" "b" --close-in 400d',
    '"Q?" "a" "b" --limit zero',
    '"Q?" ' + " ".join(f'"o{i}"' for i in range(21)),
])
def test_parse_errors(text):
    with pytest.raises(ParseError):
        parse_command(text)


def test_durations():
    assert parse_duration("1d12h") == timedelta(hours=36)
    assert parse_duration("1w") == timedelta(days=7)
    with pytest.raises(ValueError):
        parse_duration("12")


# ----------------------------------------------------------------------------- render


def _poll(n=3, **kw):
    p = Poll(question="Lunch?", options=[Option(f"Opt {i}") for i in range(n)], creator_id="UCREATOR",
             channel_id="C1", id="pid123", message_ts="1.1", **kw)
    return p


def _all_text(blocks) -> str:
    return json.dumps(blocks)


def test_render_limits_with_max_options_and_voters():
    p = _poll(20)
    for o in p.options:
        o.voters = [f"U{i:08d}" for i in range(200)]
    blocks = poll_blocks(p)
    assert len(blocks) <= 50
    action_ids = [b["accessory"]["action_id"] for b in blocks if "accessory" in b]
    assert len(action_ids) == len(set(action_ids)) == 20
    block_ids = [b["block_id"] for b in blocks]
    assert len(block_ids) == len(set(block_ids))
    for b in blocks:
        if b["type"] == "section":
            assert len(b["text"]["text"]) <= 3000
    assert len(json.dumps(blocks)) < 40000


def test_render_anonymous_never_shows_voters():
    p = _poll(anonymous=True)
    p.options[0].voters = ["anon:abc", "anon:def"]
    text = _all_text(poll_blocks(p))
    assert "anon:" not in text and "<@anon" not in text
    assert "2 votes" in text


def test_render_hidden_results_hide_counts_and_names():
    p = _poll(hide_results=True)
    p.options[0].voters = ["U1", "U2"]
    text = _all_text(poll_blocks(p))
    assert "<@U1>" not in text and "votes" not in text and "%" not in text
    assert "2 people voted" in text
    assert "until the creator closes the poll" in text  # no deadline: say how it closes
    p.closes_at = 1700000000
    assert "Results hidden until the poll closes" in _all_text(poll_blocks(p))
    p.closed, p.closed_at = True, 1700000000
    text = _all_text(poll_blocks(p))
    assert "<@U1>" in text and "2 votes" in text


def test_render_closed_has_no_vote_buttons():
    p = _poll(closed=True, closed_at=1700000000)
    blocks = poll_blocks(p)
    assert not any("accessory" in b for b in blocks)
    menu = blocks[-1]["elements"][0]["options"]
    assert [o["value"].split(":")[0] for o in menu] == ["mine", "delete"]


def test_escape_prevents_mentions():
    p = _poll()
    p.question = "<!channel> & <@U1>"
    text = poll_blocks(p)[0]["text"]["text"]
    assert "<!channel>" not in text and "&lt;!channel&gt; &amp; &lt;@U1&gt;" in text
    assert escape("a<b") == "a&lt;b"


def test_modal_roundtrip():
    view = create_modal("C123", "Lunch?")
    assert view["blocks"][0]["element"]["initial_value"] == "Lunch?"
    values = {
        "question": {"value": {"type": "plain_text_input", "value": "Lunch?"}},
        "options": {"value": {"type": "plain_text_input", "value": "- Pizza\n\nTacos\n• Sushi\n"}},
        "channel": {"value": {"type": "conversations_select", "selected_conversation": "C123"}},
        "settings": {"value": {"type": "checkboxes", "selected_options": [{"value": "multiple"}]}},
        "limit": {"value": {"type": "number_input", "value": "2"}},
        "close": {"value": {"type": "static_select", "selected_option": {"value": "1d"}}},
    }
    spec, channel, errors = parse_modal(values)
    assert errors == {}
    assert channel == "C123"
    assert spec.options == ["Pizza", "Tacos", "Sushi"]
    assert spec.multiple and spec.max_choices == 2 and spec.close_in == timedelta(days=1)


def test_modal_errors():
    values = {
        "question": {"value": {"value": "Q"}},
        "options": {"value": {"value": "only one"}},
        "channel": {"value": {"selected_conversation": None}},
    }
    spec, _, errors = parse_modal(values)
    assert spec is None and set(errors) == {"channel"}
    values["channel"]["value"]["selected_conversation"] = "C1"
    spec, _, errors = parse_modal(values)
    assert spec is None and "options" in errors


# ----------------------------------------------------------------------------- config

BASE = {"SLACK_BOT_TOKEN": "xoxb-1", "SLACK_APP_TOKEN": "xapp-1", "TALLY_ANON_KEY": "k" * 32}


def test_config_socket_mode_defaults():
    cfg = load(dict(BASE))
    assert cfg.mode == "socket"
    assert cfg.retention == timedelta(days=30)
    assert cfg.max_poll_age is None
    assert cfg.command == "/poll"


def test_config_http_mode_and_files(tmp_path):
    secret = tmp_path / "s"
    secret.write_text("shh\n")
    env = {"SLACK_BOT_TOKEN": "xoxb-1", "SLACK_SIGNING_SECRET_FILE": str(secret), "TALLY_ANON_KEY": "k" * 40,
           "TALLY_RETENTION": "0", "TALLY_ADMIN_USERS": "U1, U2", "TALLY_COMMAND": "vote"}
    cfg = load(env)
    assert cfg.mode == "http" and cfg.signing_secret == "shh"
    assert cfg.retention is None and cfg.admin_users == {"U1", "U2"} and cfg.command == "/vote"


@pytest.mark.parametrize("override", [
    {"SLACK_BOT_TOKEN": "xoxp-user"},
    {"SLACK_APP_TOKEN": "", "SLACK_SIGNING_SECRET": ""},
    {"TALLY_ANON_KEY": "short"},
    {"TALLY_RETENTION": "soon"},
])
def test_config_errors(override):
    with pytest.raises(ConfigError):
        load({**BASE, **override})
