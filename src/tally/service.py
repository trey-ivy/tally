"""Poll business logic, independent of the Slack transport (Socket Mode or HTTP)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from typing import Any

from slack_sdk.errors import SlackApiError

from .parse import PollSpec
from .render import escape, poll_blocks, poll_text
from .store import Option, Poll, Store, VoteOutcome

log = logging.getLogger("tally")

_POST_ERRORS = {
    "not_in_channel": "I'm not a member of that channel. Invite me with `/invite @<app name>` and try again.",
    "channel_not_found": (
        "I can't post there. For private channels, invite me first with `/invite @<app name>`. "
        "Polls can't be posted in direct messages between other people."
    ),
    "is_archived": "That channel is archived.",
    "restricted_action": "Posting in that channel is restricted by a workspace admin.",
    "restricted_action_read_only_channel": "That channel is read-only.",
    "msg_too_long": "That poll is too long for a Slack message. Try shorter options.",
    "invalid_blocks": "Slack rejected the poll layout. Try shorter options.",
}


def _slack_error(exc: SlackApiError) -> str:
    try:
        return str(exc.response.get("error") or "unknown_error")
    except Exception:  # pragma: no cover
        return "unknown_error"


def _title(poll: Poll, limit: int = 60) -> str:
    """The poll question, shortened and bolded, to say which poll an ephemeral message is about."""
    q = poll.question if len(poll.question) <= limit else poll.question[: limit - 1].rstrip() + "…"
    return f"*{escape(q)}*"


class PollService:
    def __init__(self, store: Store, client: Any, anon_key: bytes, admin_users: frozenset[str] = frozenset(),
                 bot_user_id: str | None = None, bot_user_name: str | None = None):
        self.store = store
        self.bot_user_id = bot_user_id
        self.bot_user_name = bot_user_name
        self.client = client
        self._anon_key = anon_key
        self._admins = admin_users
        # Lock striping: serialise "vote -> re-render -> chat.update" per poll so
        # message updates are applied in order within this process.
        self._locks = [threading.Lock() for _ in range(64)]

    # ---------------------------------------------------------------- helpers
    def _lock(self, poll_id: str) -> threading.Lock:
        return self._locks[int(hashlib.blake2s(poll_id.encode(), digest_size=2).hexdigest(), 16) % 64]

    def voter_key(self, poll: Poll, user_id: str) -> str:
        """The identifier stored for a vote.

        Anonymous polls store HMAC-SHA256(key, poll_id:user_id). It is stable
        per (poll, user), so people can change their vote and can't vote twice,
        but it can't be reversed or linked across polls without the key.
        """
        if not poll.anonymous:
            return user_id
        digest = hmac.new(self._anon_key, f"{poll.id}:{user_id}".encode(), hashlib.sha256).hexdigest()
        return "anon:" + digest[:40]

    def can_manage(self, poll: Poll, user_id: str) -> bool:
        return user_id == poll.creator_id or user_id in self._admins

    def refresh(self, poll: Poll) -> None:
        if not poll.message_ts:
            return
        try:
            self.client.chat_update(
                channel=poll.channel_id, ts=poll.message_ts, text=poll_text(poll), blocks=poll_blocks(poll)
            )
        except SlackApiError as exc:
            err = _slack_error(exc)
            if err in ("message_not_found", "channel_not_found", "cant_update_message"):
                # The message is gone; nothing left to keep data for.
                log.info("poll %s: message gone (%s); deleting poll data", poll.id, err)
                self.store.delete(poll.id)
            else:
                log.warning("poll %s: chat.update failed: %s", poll.id, err)

    # ---------------------------------------------------------------- actions
    def _bot_ref(self, plain: bool) -> str:
        """How to name the bot in an invite hint. Modal errors are plain text, so no <@mention> there."""
        if plain:
            return f"@{self.bot_user_name}" if self.bot_user_name else "@Tally"
        return f"<@{self.bot_user_id}>" if self.bot_user_id else "@Tally"

    def create(self, spec: PollSpec, channel_id: str, creator_id: str, now: int | None = None,
               plain_errors: bool = False) -> tuple[Poll | None, str | None]:
        """Store and post a poll. Errors are mrkdwn unless ``plain_errors`` (for modal error text)."""
        now = now or int(time.time())
        poll = Poll(
            question=spec.question,
            options=[Option(text=o) for o in spec.options],
            creator_id=creator_id,
            channel_id=channel_id,
            anonymous=spec.anonymous,
            multiple=spec.multiple,
            max_choices=spec.max_choices if spec.multiple else 0,
            hide_results=spec.hide_results,
            closes_at=now + int(spec.close_in.total_seconds()) if spec.close_in else None,
        )
        self.store.create_poll(poll, now=now)
        try:
            resp = self.client.chat_postMessage(
                channel=channel_id, text=poll_text(poll), blocks=poll_blocks(poll),
                unfurl_links=False, unfurl_media=False,
            )
        except SlackApiError as exc:
            self.store.delete(poll.id)
            err = _slack_error(exc)
            log.info("poll %s: chat.postMessage failed: %s", poll.id, err)
            msg = _POST_ERRORS.get(err, f"Slack refused to post the poll (`{err}`).")
            msg = msg.replace("@<app name>", self._bot_ref(plain_errors))
            return None, msg.replace("`", "") if plain_errors else msg
        poll.channel_id, poll.message_ts = resp["channel"], resp["ts"]
        self.store.set_message(poll.id, poll.channel_id, poll.message_ts)
        log.info("poll %s: created (%d options)", poll.id, len(poll.options))
        return poll, None

    def vote(self, poll_id: str, idx: int, user_id: str) -> str | None:
        """Toggle a vote. Returns an ephemeral message for the voter, if any."""
        poll = self.store.get(poll_id)
        if poll is None:
            return "This poll no longer exists."
        key = self.voter_key(poll, user_id)
        with self._lock(poll_id):
            outcome = self.store.toggle_vote(poll_id, idx, key)
            if outcome in (VoteOutcome.ADDED, VoteOutcome.CHANGED, VoteOutcome.REMOVED):
                fresh = self.store.get(poll_id)
                if fresh is not None:
                    poll = fresh
                    self.refresh(poll)

        if outcome is VoteOutcome.NOT_FOUND:
            return "This poll no longer exists."
        if outcome is VoteOutcome.CLOSED:
            return "This poll is closed."
        if outcome is VoteOutcome.LIMIT_REACHED:
            return (f"You can pick up to {poll.max_choices} options. "
                    "Click one of your current choices to remove it first.")
        # Voters can't see their own name on anonymous or hidden polls, so confirm privately.
        # Ephemeral messages appear at the bottom of the channel, not under the poll, so each
        # one names the poll it belongs to.
        if poll.anonymous or poll.hide_results:
            mine = self._my_choices(poll, key)
            if outcome is VoteOutcome.REMOVED:
                removed = poll.options[idx].text if idx < len(poll.options) else "that option"
                rest = f"Your vote is now {mine}." if mine else "You have no vote now."
                return f"{_title(poll)}: removed your vote for *{escape(removed)}*. {rest}"
            return f"{_title(poll)}: your vote is now {mine}." if mine else f"{_title(poll)}: you have no vote now."
        return None

    def _my_choices(self, poll: Poll, key: str) -> str:
        mine = [poll.options[i].text for i in self.store.votes_by(poll.id, key) if i < len(poll.options)]
        return ", ".join(f"*{escape(m)}*" for m in mine)

    def _my_votes_text(self, poll: Poll, key: str) -> str:
        mine = self._my_choices(poll, key)
        return f"{_title(poll)}: your vote is {mine}." if mine else f"{_title(poll)}: you haven't voted on this poll."

    def menu(self, action: str, poll_id: str, user_id: str) -> str | None:
        poll = self.store.get(poll_id)
        if poll is None:
            return "This poll no longer exists."
        if action == "mine":
            return self._my_votes_text(poll, self.voter_key(poll, user_id))
        if action in ("close", "delete") and not self.can_manage(poll, user_id):
            return "Only the person who created this poll can do that."
        if action == "close":
            with self._lock(poll_id):
                if self.store.close(poll_id):
                    fresh = self.store.get(poll_id)
                    if fresh:
                        self.refresh(fresh)
                    log.info("poll %s: closed manually", poll_id)
            return None
        if action == "delete":
            if poll.message_ts:
                try:
                    self.client.chat_delete(channel=poll.channel_id, ts=poll.message_ts)
                except SlackApiError as exc:
                    err = _slack_error(exc)
                    if err != "message_not_found":
                        log.warning("poll %s: chat.delete failed: %s", poll_id, err)
                        return f"I couldn't delete the poll message (`{err}`)."
            self.store.delete(poll_id)
            log.info("poll %s: deleted", poll_id)
            return None
        return None

    # ---------------------------------------------------------------- housekeeping
    def tick(self, now: int | None = None, max_age_seconds: int | None = None) -> int:
        ids = self.store.claim_due(now=now, max_age_seconds=max_age_seconds)
        for pid in ids:
            poll = self.store.get(pid)
            if poll:
                with self._lock(pid):
                    self.refresh(poll)
                log.info("poll %s: closed on schedule", pid)
        return len(ids)

    def purge(self, retention_seconds: int, now: int | None = None) -> int:
        now = now or int(time.time())
        n = self.store.purge(closed_before=now - retention_seconds, abandoned_before=now - 3600)
        if n:
            log.info("retention: deleted %d closed poll(s)", n)
        return n
