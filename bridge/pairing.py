"""Short-lived, one-time LAN pairing codes and sessions.

Pairing codes are separate from the long-lived Bridge token. A code is
single-use and expires quickly; redeeming it creates a temporary in-memory
session credential accepted by the Control Gateway. Restarting the Gateway
invalidates every pending code and session.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time

PAIRING_CODE_TTL = 600.0
PAIRING_SESSION_TTL = 7200.0
MAX_PENDING_CODES = 16
MAX_SESSIONS = 64


class PairingManager:
    def __init__(self, clock=time.monotonic, pairing_ttl=PAIRING_CODE_TTL,
                 session_ttl=PAIRING_SESSION_TTL):
        self._clock = clock
        self._pairing_ttl = float(pairing_ttl)
        self._session_ttl = float(session_ttl)
        self._lock = threading.RLock()
        self._pending = {}
        self._sessions = {}

    def _cleanup(self, now):
        self._pending = {key: expiry for key, expiry in self._pending.items()
                         if expiry > now}
        self._sessions = {key: expiry for key, expiry in self._sessions.items()
                          if expiry > now}

    def issue(self):
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            if len(self._pending) >= MAX_PENDING_CODES:
                oldest = min(self._pending, key=self._pending.get)
                self._pending.pop(oldest, None)
            code = secrets.token_urlsafe(18)
            self._pending[code] = now + self._pairing_ttl
            return {'pairing_token': code, 'expires_in': int(self._pairing_ttl)}

    def redeem(self, code):
        if not isinstance(code, str) or not 16 <= len(code) <= 128:
            return None
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            matched = None
            for candidate in self._pending:
                if hmac.compare_digest(candidate.encode('utf-8'), code.encode('utf-8')):
                    matched = candidate
                    break
            if matched is None:
                return None
            self._pending.pop(matched, None)
            if len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions, key=self._sessions.get)
                self._sessions.pop(oldest, None)
            session = secrets.token_urlsafe(24)
            self._sessions[session] = now + self._session_ttl
            return {'session_token': session, 'expires_in': int(self._session_ttl)}

    def session_valid(self, candidate):
        if not isinstance(candidate, str) or not 16 <= len(candidate) <= 128:
            return False
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            for token in self._sessions:
                if hmac.compare_digest(token.encode('utf-8'), candidate.encode('utf-8')):
                    return True
            return False

    def pending_count(self):
        with self._lock:
            self._cleanup(self._clock())
            return len(self._pending)

    def session_count(self):
        with self._lock:
            self._cleanup(self._clock())
            return len(self._sessions)
