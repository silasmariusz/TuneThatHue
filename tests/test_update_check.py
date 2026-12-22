"""The update check: what it sends, how often it asks, and what it offers."""

from __future__ import annotations

import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import update_check as uc

DAY = 24 * 3600
FEED = {
    "version": "0.9.13",
    "url": "https://pub.nasutils.net/tunethathue/download/TuneThatHue_0.9.13.qpkg",
    "sha256": "a" * 64,
    "notes": "- One change.",
}


class Server:
    """Stands in for the two feeds: answers from a dict, counts the questions."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def __call__(self, url: str, user_agent: str) -> bytes:
        self.asked.append(url)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()


def not_found(url: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, 404, "Not Found", None, None)


def check(tmp_path: Path, server: Server, clock: list[float], version: str = "0.9.12") -> uc.UpdateCheck:
    return uc.UpdateCheck(version, tmp_path / "update.json", ("one", "two"), server, lambda: clock[0])


def test_request_carries_name_and_version_only(tmp_path: Path) -> None:
    """The real request over a socket: every byte of it is looked at."""
    seen: list[tuple[str, str, dict[str, str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append((self.command, self.path, dict(self.headers.items())))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(FEED).encode())

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{server.server_port}"
    try:
        update = uc.UpdateCheck("0.9.12", tmp_path / "update.json", (f"http://{host}/tunethathue/latest.json",))
        assert update.ask()
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [(
        "GET",
        "/tunethathue/latest.json",
        {"Accept-Encoding": "identity", "Host": host, "User-Agent": "TuneThatHue/0.9.12", "Connection": "close"},
    )]
    info = update.info()
    assert info == {"version": "0.9.13", "url": FEED["url"], "notes": "- One change.", "current": "0.9.12"}


def test_asks_once_in_14_days_across_restarts(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    server = Server({"one": FEED})
    assert check(tmp_path, server, clock).wait_s() == 0
    assert check(tmp_path, server, clock).ask()
    for day in range(14):
        clock[0] = 1_800_000_000.0 + day * DAY
        restarted = check(tmp_path, server, clock)
        assert restarted.wait_s() == (14 - day) * DAY
        assert restarted.info()["version"] == "0.9.13"
    clock[0] = 1_800_000_000.0 + 14 * DAY
    assert check(tmp_path, server, clock).wait_s() == 0
    assert server.asked == ["one"]


def test_a_clock_set_back_does_not_stop_the_check(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    server = Server({"one": FEED})
    check(tmp_path, server, clock).ask()
    clock[0] -= 400 * DAY
    assert check(tmp_path, server, clock).wait_s() == 0


@pytest.mark.parametrize("first", [not_found("one"), OSError("no route"), b"<html>", {**FEED, "sha256": "x"}])
def test_second_host_when_the_first_gives_no_feed(tmp_path: Path, first: object) -> None:
    server = Server({"one": first, "two": FEED})
    update = check(tmp_path, server, [1_800_000_000.0])
    assert update.ask()
    assert server.asked == ["one", "two"]
    assert update.info()["version"] == "0.9.13"


def test_offline_is_tried_again_and_forgets_nothing(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    check(tmp_path, Server({"one": FEED}), clock).ask()
    clock[0] += 14 * DAY
    offline = check(tmp_path, Server({"one": OSError("down"), "two": OSError("down")}), clock)
    assert not offline.ask()
    assert offline.wait_s() == 0
    assert offline.info()["version"] == "0.9.13"


def test_a_server_without_a_feed_is_not_asked_again_at_once(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    update = check(tmp_path, Server({"one": not_found("one"), "two": not_found("two")}), clock)
    assert update.ask()
    assert update.info() is None
    assert update.wait_s() == 14 * DAY


@pytest.mark.parametrize(
    ("running", "offered"),
    [("0.9.12", True), ("0.9.9", True), ("0.9.13", False), ("0.9.13.0", False), ("0.10.0", False)],
)
def test_nothing_is_offered_after_the_upgrade(tmp_path: Path, running: str, offered: bool) -> None:
    clock = [1_800_000_000.0]
    check(tmp_path, Server({"one": FEED}), clock).ask()
    assert bool(check(tmp_path, Server({}), clock, version=running).info()) is offered


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {**FEED, "version": "0.9.13-beta"},
        {**FEED, "version": "0.9.13\n"},
        {**FEED, "version": 1},
        {**FEED, "url": "http://pub.nasutils.net/x.qpkg"},
        {**FEED, "url": "javascript:alert(1)"},
        {**FEED, "sha256": ""},
    ],
)
def test_bad_feeds(bad: object) -> None:
    assert uc.read_feed(bad) is None


@pytest.mark.parametrize("damaged", ["", "[]", "{}", '{"asked": "x"}', '{"asked": 1, "feed": {"version": 7}}'])
def test_a_damaged_state_file_means_ask_again(tmp_path: Path, damaged: str) -> None:
    (tmp_path / "update.json").write_text(damaged)
    update = check(tmp_path, Server({}), [1_800_000_000.0])
    assert update.wait_s() == 0
    assert update.info() is None


def test_package_version(tmp_path: Path) -> None:
    path = tmp_path / "VERSION"
    assert uc.package_version(path) == ""
    path.write_text("0.9.12\n")
    assert uc.package_version(path) == "0.9.12"
    path.write_text("dev build\n")
    assert uc.package_version(path) == ""
