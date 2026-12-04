"""Slack wiring: slash command, button clicks, overflow menu and modal submission."""

from __future__ import annotations

import logging
import time

from slack_bolt import App
from slack_sdk import WebClient
from slack_sdk.http_retry.builtin_handlers import ConnectionErrorRetryHandler, RateLimitErrorRetryHandler

from .config import Config
from .parse import ParseError, parse_command
from .render import MENU_ACTION, MODAL_CALLBACK, VOTE_ACTION_RE, create_modal, help_text, parse_modal
from .service import PollService
from .store import Store

log = logging.getLogger("tally")


def make_client(token: str, base_url: str | None = None) -> WebClient:
    kwargs = {"base_url": base_url} if base_url else {}
    client = WebClient(token=token, timeout=10, **kwargs)
    client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=2))
    client.retry_handlers.append(ConnectionErrorRetryHandler(max_retry_count=2))
    return client


def _unescape(text: str) -> str:
    # Slack HTML-escapes &, < and > in slash command text.
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def build_app(cfg: Config, store: Store, client: WebClient | None = None,
              token_verification: bool = True) -> tuple[App, PollService]:
    client = client or make_client(cfg.bot_token, cfg.slack_api_url)
    app = App(
        client=client,
        signing_secret=cfg.signing_secret or "",
        request_verification_enabled=cfg.mode == "http",
        token_verification_enabled=token_verification,
        logger=logging.getLogger("tally.bolt"),
    )
    service = PollService(store, client, cfg.anon_key, cfg.admin_users)

    @app.command(cfg.command)
    def on_command(ack, command, client, respond):
        try:
            parsed = parse_command(_unescape(command.get("text") or ""))
        except ParseError as exc:
            ack(f":warning: {exc}")
            return
        if parsed.kind == "help":
            ack(help_text(cfg.command))
            return
        if parsed.kind == "modal":
            ack()
            client.views_open(
                trigger_id=command["trigger_id"],
                view=create_modal(command.get("channel_id") or "", parsed.prefill),
            )
            return
        ack()
        _, err = service.create(parsed.spec, command["channel_id"], command["user_id"])
        if err:
            respond(text=f":warning: {err}", response_type="ephemeral")

    @app.action(VOTE_ACTION_RE)
    def on_vote(ack, body, action, respond):
        ack()
        poll_id, _, idx = (action.get("value") or "").rpartition(":")
        if not poll_id or not idx.isdigit():
            return
        msg = service.vote(poll_id, int(idx), body["user"]["id"])
        if msg:
            respond(text=msg, response_type="ephemeral", replace_original=False)

    @app.action(MENU_ACTION)
    def on_menu(ack, body, action, respond):
        ack()
        verb, _, poll_id = ((action.get("selected_option") or {}).get("value") or "").partition(":")
        if not poll_id:
            return
        msg = service.menu(verb, poll_id, body["user"]["id"])
        if msg:
            respond(text=msg, response_type="ephemeral", replace_original=False)

    @app.view(MODAL_CALLBACK)
    def on_submit(ack, body, view):
        spec, channel, errors = parse_modal(view["state"]["values"])
        if errors or spec is None or channel is None:
            ack(response_action="errors", errors=errors)
            return
        # The poll is posted before acking so that Slack errors (e.g. a private channel the
        # bot isn't in) can be shown inside the dialog. Slack requires the ack within 3 s.
        started = time.monotonic()
        _, err = service.create(spec, channel, body["user"]["id"], plain_errors=True)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if elapsed_ms > 2000:
            log.warning("builder submission took %d ms (Slack requires an ack within 3000 ms)", elapsed_ms)
        log.info("TEMP builder submission acked after %d ms", elapsed_ms)  # TEMP: remove after manual test
        if err:
            ack(response_action="errors", errors={"channel": err})
            return
        ack()

    @app.error
    def on_error(error, body):
        # Never log the request body: it contains user IDs and poll content.
        log.error("unhandled error (%s): %s", (body or {}).get("type", "?"), type(error).__name__,
                  exc_info=error)

    return app, service
