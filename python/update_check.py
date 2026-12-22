"""
Is a newer TuneThatHue out? The QNAP package asks once every 14 days (D3).

One GET of a small JSON file on our download server, `latest.json`:

    {"version": "0.9.13", "url": "https://...", "sha256": "...", "notes": "..."}

The request carries the program's name and version in its User-Agent and nothing else:
no query, no cookie, no identifier. Nothing is downloaded or installed; the panel shows
the version, what changed and the package's link, and App Center installs it.

The answer is kept in a file that survives a restart and an upgrade, so a NAS that
restarts every day still asks once in 14 days. The file holds what the server said, not
whether it is news: that is worked out against the running version each time the panel
asks, so nothing is offered after the upgrade to the announced version.

Only the QNAP package runs this. The build writes its version to `VERSION` beside
`python/`, and the service script names the state file; without either, nothing is asked.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import ssl
import sysconfig
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

# One folder on our server under two names; the second is asked when the first gives no feed.
FEEDS = (
    "https://pub.nasutils.net/tunethathue/latest.json",
    "https://pub.qnaputilities.com/tunethathue/latest.json",
)
ASK_EVERY_S = 14 * 24 * 3600
# No server could be reached (the NAS is offline, or its network is not up yet at boot).
RETRY_S = 6 * 3600
# The wait is cut into naps, so it follows the wall clock when the NAS's clock is set.
NAP_S = 3600
TIMEOUT_S = 20
MAX_BYTES = 64 * 1024

VERSION_FILE = Path(__file__).resolve().parents[1] / "VERSION"

_VERSION = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){0,4}", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)


def package_version(path: Path = VERSION_FILE) -> str:
    """Return the version the package was built as, or "" outside the QNAP package."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""
    return text if _VERSION.fullmatch(text) else ""


def version_key(version: str) -> tuple[int, ...]:
    """Return the version's numbers in order, so 0.9.10 comes after 0.9.9 and 1.0 equals 1.0.0."""
    numbers = [int(part) for part in version.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def read_feed(data: Any) -> dict[str, str] | None:
    """Return the feed's version, url and notes, or None when it breaks a rule."""
    if not isinstance(data, dict):
        return None
    version, url, sha256 = data.get("version"), data.get("url"), data.get("sha256")
    notes = data.get("notes", "")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        return None
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        return None
    return {"version": version, "url": url, "notes": notes if isinstance(notes, str) else ""}


def _tls() -> ssl.SSLContext:
    """
    Return a verifying TLS context.

    The bundled Python looks for the certificate authorities where its builder kept them,
    which a NAS need not have, so the bundle that ships inside the runtime's pip is added.
    """
    context = ssl.create_default_context()
    bundle = Path(sysconfig.get_paths()["purelib"]) / "pip/_vendor/certifi/cacert.pem"
    if bundle.is_file():
        context.load_verify_locations(cafile=str(bundle))
    return context


def fetch(url: str, user_agent: str) -> bytes:
    """GET one feed. Raises HTTPError when the server answered with an error."""
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})  # noqa: S310
    context = _tls() if url.startswith("https:") else None
    with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=context) as answer:  # noqa: S310
        return answer.read(MAX_BYTES)


class UpdateCheck:
    """Ask for the newest version every 14 days and remember the answer."""

    def __init__(
        self,
        version: str,
        state: Path,
        feeds: tuple[str, ...] = FEEDS,
        get: Callable[[str, str], bytes] = fetch,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.version = version
        self.state = state
        self.feeds = feeds
        self._get = get
        self._now = now
        self._asked = 0.0
        self._feed: dict[str, str] | None = None
        self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self.state.read_text(encoding="utf-8"))
            self._asked = float(saved["asked"])
            feed = saved.get("feed")
            # through the same rules as an answer: the file may be damaged
            self._feed = read_feed({**feed, "sha256": "0" * 64}) if isinstance(feed, dict) else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._asked, self._feed = 0.0, None

    def _save(self) -> None:
        part = self.state.with_name(self.state.name + ".part")
        try:
            part.write_text(json.dumps({"asked": int(self._asked), "feed": self._feed}), encoding="utf-8")
            os.replace(part, self.state)
        except OSError as err:
            print(f"[update] could not save {self.state}: {err}")

    def wait_s(self) -> float:
        """Return the seconds until the next question; 0 when it is due."""
        since = self._now() - self._asked
        # a time in the future means the clock was set back since
        return 0.0 if since < 0 else max(0.0, ASK_EVERY_S - since)

    def ask(self) -> bool:
        """Ask now. Return False when no server could be reached."""
        answered = False
        reason = ""
        for url in self.feeds:
            try:
                raw = self._get(url, f"TuneThatHue/{self.version}")
            except urllib.error.HTTPError as err:
                answered, reason = True, f"{url} answered {err.code}"
                continue
            except Exception as err:  # noqa: BLE001 - a check must never stop the lights
                reason = f"{url}: {err}"
                continue
            answered = True
            try:
                feed = read_feed(json.loads(raw))
            except (ValueError, RecursionError):
                feed = None
            if feed is None:
                reason = f"{url} is not a valid feed"
                continue
            self._feed = feed
            break
        else:
            print(f"[update] no answer about a newer version: {reason}")
        if answered:
            self._asked = self._now()
            self._save()
        info = self.info()
        if answered and info:
            print(f"[update] version {info['version']} is out; this is {self.version}")
        return answered

    def info(self) -> dict[str, str] | None:
        """Return the newer version for the panel, or None when there is none."""
        if self._feed is None or version_key(self._feed["version"]) <= version_key(self.version):
            return None
        return {**self._feed, "current": self.version}

    async def run(self) -> None:
        """Ask whenever 14 days have passed since the last answer."""
        while True:
            wait = self.wait_s()
            if wait > 0:
                await asyncio.sleep(min(wait, NAP_S))
            elif not await asyncio.to_thread(self.ask):
                await asyncio.sleep(RETRY_S)
