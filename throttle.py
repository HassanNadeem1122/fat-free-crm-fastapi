# throttle.py
# ---------------------------------------------------------------------------
# Stops people from guessing passwords.
# Rails equivalent: none. Upstream doesn't turn on Devise's :lockable.
#
# Two counts are kept, both over the last five minutes:
#   - 10 attempts from one address on one email, against guessing a password
#   - 100 attempts from one address, against trying one password on many emails
#
# An email is never locked for everybody. Otherwise anyone could keep somebody
# out just by typing their address wrong ten times. That also means someone
# with many addresses gets 10 attempts from each of them.
#
# The counts are in memory. They start again with the process, and each worker
# has its own.
# ---------------------------------------------------------------------------

import ipaddress
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

PER_EMAIL = 10
PER_ADDRESS = 100
WINDOW_SECONDS = 300
MOST_KEYS = 10_000

Key = tuple[str, str | None]


def network_of(address: str) -> str:
    """One customer usually gets a whole /64 of IPv6, so that counts as one address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 4:
        return address
    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ipaddress.IPv6Network((ip.packed, 64), strict=False))


class LoginThrottle:
    """
    Counts an attempt before the password is checked and takes it back if the
    login works. Counting only afterwards would let a burst of requests at the
    same moment all get through.

    Nothing here awaits, so on the event loop no two calls overlap.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._attempts: OrderedDict[Key, deque[float]] = OrderedDict()

    def begin(self, address: str, email: str) -> int | None:
        """Counts an attempt. If there were too many, returns the seconds to wait instead."""
        now = self.clock()
        address = network_of(address)
        limits = [((address, email), PER_EMAIL), ((address, None), PER_ADDRESS)]

        waits = []
        for key, most in limits:
            times = self._recent(key, now)
            if len(times) >= most:
                waits.append(times[0] + WINDOW_SECONDS - now)
        if waits:
            # Refused attempts aren't counted, so waiting always helps.
            return max(1, math.ceil(max(waits)))

        for key, _ in limits:
            self._attempts.setdefault(key, deque()).append(now)
            self._attempts.move_to_end(key)
        while len(self._attempts) > MOST_KEYS:
            self._attempts.popitem(last=False)
        return None

    def succeeded(self, address: str, email: str) -> None:
        """Forgets the attempts on this email, and takes one back from the address."""
        address = network_of(address)
        self._attempts.pop((address, email), None)
        times = self._attempts.get((address, None))
        if times:
            times.pop()

    def clear(self) -> None:
        self._attempts.clear()

    def _recent(self, key: Key, now: float) -> deque[float]:
        times = self._attempts.get(key)
        if times is None:
            return deque()
        while times and times[0] <= now - WINDOW_SECONDS:
            times.popleft()
        if not times:
            del self._attempts[key]
        return times


login_throttle = LoginThrottle()
