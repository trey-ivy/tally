"""End-to-end: signed Slack HTTP requests -> Bolt -> service -> fake Slack Web API."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import time
from urllib.parse import urlencode

import pytest
from slack_bolt.adapter.wsgi import SlackRequestHandler

from tally.__main__ import make_wsgi
from tally.app import build_app, make_client
from tally.config import load
from tally.parse import PollSpec

from .fakeslack import FakeSlack

SECRET = "test-signing-secret"


@pytest.fixture(scope="module")
def slack():
    s = FakeSlack()
    yield s
    s.close()


@pytest.fixture
def env(slack, store):
    slack.reset()
    cfg = load({"SLACK_BOT_TOKEN": "xoxb-test", "SLACK_SIGNING_SECRET": SECRET, "TALLY_ANON_KEY": "x" * 32,
                "TALLY_ADMIN_USERS": "UADMIN"})
    app, service = build_app(cfg, store, client=make_client(cfg.bot_token, slack.api_url),
                             token_verification=False)
    wsgi = make_wsgi(store, SlackRequestHandler(app), None)
    return wsgi, service, store, slack


def call(wsgi, body: str, ctype="application/x-www-form-urlencoded", secret=SECRET, path="/slack/events"):
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:{body}".encode(), hashlib.sha256).hexdigest()
    raw = body.encode()
    environ = {
        "REQUEST_METHOD": "POST", "PATH_INFO": path, "QUERY_STRING": "", "CONTENT_TYPE": ctype,
        "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw), "SERVER_NAME": "t", "SERVER_PORT": "80",
        "wsgi.url_scheme": "http", "SERVER_PROTOCOL": "HTTP/1.1",
        "HTTP_X_SLACK_REQUEST_TIMESTAMP": ts, "HTTP_X_SLACK_SIGNATURE": sig,
    }
    out = {}

    def start_response(status, headers):
        out["status"] = int(status.split()[0])

    data = b"".join(wsgi(environ, start_response))
    return out["status"], data.decode()


def slash(wsgi, slack, text, user="UCREATOR", channel="C1"):
    return call(wsgi, urlencode({
        "command": "/poll", "text": text, "user_id": user, "channel_id": channel, "team_id": "T1",
        "trigger_id": "trig", "response_url": slack.response_url, "token": "x",
    }))


def click(wsgi, slack, value, user, action_id="vote_0", overflow=False):
    action = {"action_id": action_id, "block_id": "b", "type": "button", "value": value}
    if overflow:
        action = {"action_id": "poll_menu", "block_id": "menu", "type": "overflow",
                  "selected_option": {"value": value}}
    payload = {
        "type": "block_actions", "user": {"id": user}, "team": {"id": "T1"}, "api_app_id": "A1",
        "channel": {"id": "C1"}, "container": {"type": "message", "message_ts": "1", "channel_id": "C1"},
        "message": {"ts": "1"}, "response_url": slack.response_url, "trigger_id": "t", "actions": [action],
        "token": "x",
    }
    return call(wsgi, urlencode({"payload": json.dumps(payload)}))


def last_blocks(slack, method="chat.update"):
    return json.dumps(slack.of(method)[-1]["blocks"])


def posted_poll(slack, store, index=0):
    """Wait for the poll to be posted *and* fully stored, then return (post params, poll_id).

    Fake Slack records chat.postMessage when the request arrives, but the app stores the
    message timestamp only after the response, in a background thread. Waiting for both
    keeps the tests deterministic on slow CI runners.
    """
    post = slack.wait_for("chat.postMessage", index + 1)[index]
    poll_id = next(b["accessory"]["value"] for b in post["blocks"] if "accessory" in b).split(":")[0]
    deadline = time.time() + 5
    while time.time() < deadline:
        poll = store.get(poll_id)
        if poll is not None and poll.message_ts:
            return post, poll_id
        time.sleep(0.02)
    raise AssertionError(f"poll {poll_id} was never stored with a message timestamp")


def test_rejects_bad_signature(env):
    wsgi, *_ = env
    status, _ = call(wsgi, "command=/poll&text=x", secret="wrong")
    assert status == 401


def test_health_endpoints(env):
    wsgi, *_ = env
    assert call(wsgi, "", path="/healthz")[0] == 200
    assert call(wsgi, "", path="/readyz")[0] == 200
    assert call(wsgi, "", path="/nope")[0] == 404


def test_full_poll_lifecycle(env):
    wsgi, service, store, slack = env
    status, _ = slash(wsgi, slack, '"Lunch?" "Pizza" "Tacos"')
    assert status == 200
    post, poll_id = posted_poll(slack, store)
    assert post["channel"] == "C1" and "Lunch?" in json.dumps(post["blocks"])
    assert store.get(poll_id).message_ts

    click(wsgi, slack, f"{poll_id}:0", "UALICE")
    slack.wait_for("chat.update", 1)
    assert "<@UALICE>" in last_blocks(slack)

    click(wsgi, slack, f"{poll_id}:1", "UALICE", action_id="vote_1")  # change vote
    slack.wait_for("chat.update", 2)
    assert store.get(poll_id).options[1].voters == ["UALICE"]
    assert store.get(poll_id).options[0].voters == []

    # Non-creator cannot close
    click(wsgi, slack, f"close:{poll_id}", "UBOB", overflow=True)
    msg = slack.wait_for("response_url")[-1]
    assert "Only the person" in msg["text"] and msg["response_type"] == "ephemeral"
    assert not store.get(poll_id).closed

    # Admin can close
    click(wsgi, slack, f"close:{poll_id}", "UADMIN", overflow=True)
    slack.wait_for("chat.update", 3)
    assert store.get(poll_id).closed
    assert '"accessory"' not in last_blocks(slack)

    click(wsgi, slack, f"{poll_id}:0", "UBOB")
    assert "closed" in slack.wait_for("response_url", 2)[-1]["text"]

    # Creator deletes
    click(wsgi, slack, f"delete:{poll_id}", "UCREATOR", overflow=True)
    slack.wait_for("chat.delete")
    deadline = time.time() + 3
    while store.get(poll_id) is not None and time.time() < deadline:
        time.sleep(0.02)
    assert store.get(poll_id) is None


def test_anonymous_poll_stores_no_user_ids(env):
    wsgi, service, store, slack = env
    slash(wsgi, slack, '"Secret?" "Yes" "No" --anonymous')
    post, poll_id = posted_poll(slack, store)
    click(wsgi, slack, f"{poll_id}:0", "UALICE")
    slack.wait_for("chat.update")
    confirm = slack.wait_for("response_url")[-1]
    assert confirm["text"] == "*Secret?*: your vote is now *Yes*."
    poll = store.get(poll_id)
    stored = poll.options[0].voters[0]
    assert stored.startswith("anon:") and "UALICE" not in stored
    assert "UALICE" not in last_blocks(slack) and "1 vote" in last_blocks(slack)
    # A different poll yields an unlinkable identifier for the same user.
    other = service.voter_key(type(poll)(**{**poll.__dict__, "id": "other"}), "UALICE")
    assert other != stored


def test_limit_message(env):
    wsgi, service, store, slack = env
    slash(wsgi, slack, '"Pick" "A" "B" "C" --limit 1 --multiple=2')
    post, poll_id = posted_poll(slack, store)
    for i in range(3):
        click(wsgi, slack, f"{poll_id}:{i}", "UALICE", action_id=f"vote_{i}")
        time.sleep(0.1)
    msg = slack.wait_for("response_url")[-1]
    assert "up to 2" in msg["text"]
    assert store.votes_by(poll_id, "UALICE") == [0, 1]


def test_post_failure_reports_and_cleans_up(env):
    wsgi, service, store, slack = env
    slack.fail["chat.postMessage"] = "not_in_channel"
    slash(wsgi, slack, '"Q" "a" "b"')
    msg = slack.wait_for("response_url")[0]
    assert "/invite" in msg["text"]
    assert store.purge(closed_before=0, abandoned_before=2**40) == 0  # nothing left behind


def test_parse_error_is_ephemeral_ack(env):
    wsgi, service, store, slack = env
    status, body = slash(wsgi, slack, '"Q" "only"')
    assert status == 200 and "at least two" in body
    status, body = slash(wsgi, slack, "help")
    assert "--anonymous" in body


def test_modal_flow(env):
    wsgi, service, store, slack = env
    slash(wsgi, slack, "")
    view = slack.wait_for("views.open")[0]["view"]
    assert view["callback_id"] == "tally_create"

    def submit(values):
        payload = {"type": "view_submission", "user": {"id": "UCREATOR"}, "team": {"id": "T1"},
                   "api_app_id": "A1", "token": "x", "trigger_id": "t",
                   "view": {"id": "V1", "type": "modal", "callback_id": "tally_create", "private_metadata": "C1",
                            "state": {"values": values}}}
        return call(wsgi, urlencode({"payload": json.dumps(payload)}))

    values = {
        "question": {"value": {"value": "Offsite?"}},
        "options": {"value": {"value": "Yes"}},
        "channel": {"value": {"selected_conversation": "C9"}},
    }
    status, body = submit(values)
    assert json.loads(body)["response_action"] == "errors"

    values["options"]["value"]["value"] = "Yes\nNo"
    values["settings"] = {"value": {"selected_options": [{"value": "hide"}]}}
    status, body = submit(values)
    assert status == 200 and body == ""
    post = slack.wait_for("chat.postMessage")[0]
    assert post["channel"] == "C9" and "Results hidden" in json.dumps(post["blocks"])

    slack.fail["chat.postMessage"] = "channel_not_found"
    status, body = submit(values)
    resp = json.loads(body)
    assert resp["response_action"] == "errors" and "invite" in resp["errors"]["channel"]


def test_invite_hint_is_plain_in_modal_and_a_mention_in_messages(env):
    # Modal error text is plain text: a raw <@U...> would be shown literally.
    wsgi, service, store, slack = env
    service.bot_user_id, service.bot_user_name = "UBOT", "tally"
    slack.fail["chat.postMessage"] = "channel_not_found"
    spec = PollSpec(question="Q", options=["a", "b"])
    _, plain = service.create(spec, "C1", "UCREATOR", plain_errors=True)
    assert "/invite @tally" in plain and "<@" not in plain and "`" not in plain
    _, mrkdwn = service.create(spec, "C1", "UCREATOR")
    assert "/invite <@UBOT>" in mrkdwn


def test_scheduled_close_and_retention(env):
    wsgi, service, store, slack = env
    slash(wsgi, slack, '"Q" "a" "b" --close-in 1h')
    post, poll_id = posted_poll(slack, store)
    assert service.tick() == 0
    assert service.tick(now=int(time.time()) + 3601) == 1
    assert store.get(poll_id).closed
    assert ":lock: Closed" in last_blocks(slack)
    assert service.purge(retention_seconds=86400) == 0
    assert service.purge(retention_seconds=86400, now=int(time.time()) + 2 * 86400 + 3600) == 1
    assert store.get(poll_id) is None


def test_message_deleted_in_slack_drops_data(env):
    wsgi, service, store, slack = env
    slash(wsgi, slack, '"Q" "a" "b"')
    post, poll_id = posted_poll(slack, store)
    slack.fail["chat.update"] = "message_not_found"
    click(wsgi, slack, f"{poll_id}:0", "UALICE")
    slack.wait_for("chat.update")
    deadline = time.time() + 3
    while store.get(poll_id) is not None and time.time() < deadline:
        time.sleep(0.02)
    assert store.get(poll_id) is None


def test_my_vote_text_escapes_option_text(env):
    wsgi, service, store, slack = env
    poll, _ = service.create(PollSpec(question="Q", options=["<!channel> hi", "a & b"], anonymous=True), "C1", "UC")
    msg = service.vote(poll.id, 0, "UALICE")
    assert msg == "*Q*: your vote is now *&lt;!channel&gt; hi*."


def test_private_feedback_names_the_poll_and_explains_removals(env):
    wsgi, service, store, slack = env
    poll, _ = service.create(PollSpec(question="Guess", options=["A", "B"], hide_results=True), "C1", "UC")
    assert service.vote(poll.id, 0, "UALICE") == "*Guess*: your vote is now *A*."
    assert service.vote(poll.id, 1, "UALICE") == "*Guess*: your vote is now *B*."
    assert service.vote(poll.id, 1, "UALICE") == "*Guess*: removed your vote for *B*. You have no vote now."
    assert service.menu("mine", poll.id, "UALICE") == "*Guess*: you haven't voted on this poll."

    multi, _ = service.create(PollSpec(question="Pick", options=["A", "B", "C"], multiple=True, anonymous=True),
                              "C1", "UC")
    service.vote(multi.id, 0, "UALICE")
    assert service.vote(multi.id, 2, "UALICE") == "*Pick*: your vote is now *A*, *C*."
    assert service.vote(multi.id, 0, "UALICE") == "*Pick*: removed your vote for *A*. Your vote is now *C*."
    assert service.menu("mine", multi.id, "UALICE") == "*Pick*: your vote is *C*."

    # Public, visible-results polls show the vote in the message itself: no private reply.
    public, _ = service.create(PollSpec(question="Open", options=["A", "B"]), "C1", "UC")
    assert service.vote(public.id, 0, "UALICE") is None


def test_private_feedback_shortens_long_questions(env):
    wsgi, service, store, slack = env
    question = "Where & when should we hold the very long and detailed planning offsite next year?"
    poll, _ = service.create(PollSpec(question=question, options=["A", "B"], anonymous=True), "C1", "UC")
    msg = service.vote(poll.id, 0, "UALICE")
    title = msg.split("*:")[0].lstrip("*")
    assert title.endswith("…") and len(title.replace("&amp;", "&")) == 60
    assert title.startswith("Where &amp; when")
