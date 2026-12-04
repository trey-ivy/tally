"""Entrypoint: ``python -m tally``."""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterable
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from . import __version__
from .app import build_app
from .config import Config, ConfigError, load
from .service import PollService
from .store import Store

log = logging.getLogger("tally")


class _ThreadingServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class _QuietHandler(WSGIRequestHandler):
    # The stdlib handler logs client IP addresses for every request. We don't.
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


def make_wsgi(store: Store, slack_handler: Callable | None, socket_connected: Callable[[], bool] | None):
    def wsgi(environ: dict, start_response: Callable) -> Iterable[bytes]:
        path = environ.get("PATH_INFO", "")
        if path == "/healthz":
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"ok\n"]
        if path == "/readyz":
            problems = []
            try:
                store.ping()
            except Exception as exc:  # noqa: BLE001
                problems.append(f"database: {type(exc).__name__}")
            if socket_connected is not None and not socket_connected():
                problems.append("slack socket: disconnected")
            if problems:
                start_response("503 Service Unavailable", [("Content-Type", "text/plain")])
                return [("\n".join(problems) + "\n").encode()]
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"ready\n"]
        if slack_handler is not None and path == "/slack/events":
            return slack_handler(environ, start_response)
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"not found\n"]

    return wsgi


def housekeeping(stop: threading.Event, service: PollService, cfg: Config) -> None:
    max_age = int(cfg.max_poll_age.total_seconds()) if cfg.max_poll_age else None
    last_purge = 0.0
    while True:
        try:
            service.tick(max_age_seconds=max_age)
        except Exception:  # noqa: BLE001
            log.exception("scheduled close failed")
        if cfg.retention and time.monotonic() - last_purge > 3600:
            try:
                service.purge(int(cfg.retention.total_seconds()))
                last_purge = time.monotonic()
            except Exception:  # noqa: BLE001
                log.exception("retention purge failed")
        if stop.wait(cfg.tick_seconds):
            return


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    if level != "DEBUG":
        # Library debug logs include raw Slack payloads (user IDs, poll text). Keep them quiet.
        for name in ("slack_bolt", "slack_sdk", "tally.bolt"):
            logging.getLogger(name).setLevel(logging.WARNING)
    else:
        log.warning("DEBUG logging is on: raw Slack payloads (including user IDs) will be logged")


def main() -> int:
    try:
        cfg = load()
    except ConfigError as exc:
        print(f"tally: configuration error: {exc}", file=sys.stderr)
        return 2
    # Secrets now live in cfg; drop them from the environment so libraries don't
    # re-read them and child processes never inherit them.
    for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET", "TALLY_ANON_KEY"):
        os.environ.pop(name, None)
    setup_logging(cfg.log_level)
    log.info("tally %s starting in %s mode", __version__, cfg.mode)

    store = Store(cfg.database_url)
    store.migrate()

    app, service = build_app(cfg, store)
    try:
        auth = app.client.auth_test()
        service.bot_user_id, service.bot_user_name = auth.get("user_id"), auth.get("user")
    except Exception:  # noqa: BLE001
        log.warning("auth.test failed; invite hints will use a generic name")

    stop = threading.Event()
    socket_handler = None
    slack_wsgi = None
    if cfg.mode == "socket":
        from slack_bolt.adapter.socket_mode import SocketModeHandler

        socket_handler = SocketModeHandler(app, cfg.app_token)
        socket_handler.connect()
        connected = socket_handler.client.is_connected
        if connected():
            log.info("connected to Slack in Socket Mode")
        else:
            log.warning("Socket Mode connection not established yet; /readyz will report it")
    else:
        from slack_bolt.adapter.wsgi import SlackRequestHandler

        slack_wsgi = SlackRequestHandler(app, path="/slack/events")
        connected = None

    server = make_server(cfg.listen_host, cfg.listen_port, make_wsgi(store, slack_wsgi, connected),
                         server_class=_ThreadingServer, handler_class=_QuietHandler)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    hk = threading.Thread(target=housekeeping, args=(stop, service, cfg), name="housekeeping", daemon=True)
    hk.start()
    log.info("listening on %s:%d (health%s)", cfg.listen_host, cfg.listen_port,
             ", /slack/events" if slack_wsgi else "")

    def _shutdown(signum: int, _frame: Any) -> None:
        log.info("received %s, shutting down", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    stop.wait()

    if socket_handler is not None:
        socket_handler.close()
    server.shutdown()
    hk.join(timeout=5)
    log.info("bye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
