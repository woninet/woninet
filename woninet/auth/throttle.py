"""Slow down password guessing, per client and per account."""

import threading
import time
from collections import deque

MAX_FAILURES = 10
FAILURE_WINDOW_SECONDS = 60
MAX_ACCOUNT_DELAY_SECONDS = 60
# Bounds the memory that requests with made-up names or addresses can use.
MAX_TRACKED = 1024


def _trim(history: dict) -> None:
    while len(history) > MAX_TRACKED:
        del history[next(iter(history))]  # the least recently used


class LoginThrottle:
    """
    Limit failed logins.

    A client may fail `MAX_FAILURES` times per window. An account that keeps
    failing from any client also gets a growing delay between attempts.

    A browser that has logged in before is counted on its own and is exempt
    from the account delay, so that someone guessing the password cannot keep
    the owner out. Every other client is identified by its address. The history
    is in memory and starts empty after a restart.
    """

    def __init__(self) -> None:
        """Initialize the empty attempt history."""
        self._lock = threading.Lock()
        self._clients: dict[str, deque[float]] = {}
        # Kept apart, so that made-up names cannot push out a real account.
        self._accounts: dict[str, tuple[int, float]] = {}
        self._unknown: dict[str, tuple[int, float]] = {}

    def start_attempt(
        self, client: str, username: str, known_account: bool, known_browser: bool
    ) -> int:
        """
        Count an attempt before the password is checked, so that parallel
        requests cannot pass the limit together.

        Returns:
            int: `0` if the attempt may proceed, otherwise the seconds to wait.
        """
        username = username.casefold()
        accounts = self._accounts if known_account else self._unknown
        with self._lock:
            now = time.monotonic()
            attempts = self._clients.pop(client, deque())
            while attempts and attempts[0] <= now - FAILURE_WINDOW_SECONDS:
                attempts.popleft()
            self._clients[client] = attempts  # most recently used goes last

            wait = 0.0
            if len(attempts) >= MAX_FAILURES:
                wait = attempts[0] + FAILURE_WINDOW_SECONDS - now
            failures, last = accounts.get(username, (0, 0.0))
            if not known_browser and failures >= MAX_FAILURES:
                delay = min(
                    2 ** min(failures - MAX_FAILURES, 10), MAX_ACCOUNT_DELAY_SECONDS
                )
                wait = max(wait, last + delay - now)
            if wait > 0:
                return int(wait) + 1

            attempts.append(now)
            accounts.pop(username, None)
            accounts[username] = (failures + 1, now)
            _trim(self._clients)
            _trim(accounts)
            return 0

    def succeed(self, client: str, username: str) -> None:
        """Forget the failures after a correct password."""
        with self._lock:
            self._clients.pop(client, None)
            self._accounts.pop(username.casefold(), None)
