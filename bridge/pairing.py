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
LOCAL_LOGIN_CODE_TTL = 300.0
PAIRING_SESSION_TTL = 7200.0
MAX_PENDING_CODES = 16
MAX_SESSIONS = 64
MAX_FLOWS = 64
PAIRING_FLOW_TTL = 600.0


class PairingManager:
    def __init__(self, clock=time.monotonic, pairing_ttl=PAIRING_CODE_TTL,
                 session_ttl=PAIRING_SESSION_TTL):
        self._clock = clock
        self._pairing_ttl = float(pairing_ttl)
        self._session_ttl = float(session_ttl)
        self._lock = threading.RLock()
        self._pending = {}
        self._sessions = {}
        self._flows = {}

    def _cleanup(self, now):
        self._pending = {key: entry for key, entry in self._pending.items()
                         if self._pending_expiry(entry) > now}
        self._sessions = {key: expiry for key, expiry in self._sessions.items()
                          if expiry > now}
        self._flows = {key: entry for key, entry in self._flows.items()
                       if entry.get('expires', 0) > now}

    @staticmethod
    def _pending_expiry(entry):
        return entry.get('expires', 0) if isinstance(entry, dict) else entry

    def issue(self):
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            if len(self._pending) >= MAX_PENDING_CODES:
                oldest = min(self._pending,
                             key=lambda key: self._pending_expiry(self._pending[key]))
                self._pending.pop(oldest, None)
            while len(self._flows) >= MAX_FLOWS:
                oldest = min(self._flows,
                             key=lambda key: self._flows[key].get('expires', 0))
                self._flows.pop(oldest, None)
            code = secrets.token_urlsafe(18)
            flow_id = secrets.token_urlsafe(12)
            expiry = now + self._pairing_ttl
            self._pending[code] = {'expires': expiry, 'flow_id': flow_id,
                                   'issued': now}
            # The flow id is an opaque, non-secret lookup handle used only by
            # the local full-credential launcher to observe redemption state.
            # It cannot be used to redeem or authenticate anything.
            flow_ttl = max(PAIRING_FLOW_TTL, self._pairing_ttl + 60.0)
            self._flows[flow_id] = {'expires': now + flow_ttl,
                                    'state': 'pending', 'issued': now}
            return {'pairing_token': code, 'expires_in': int(self._pairing_ttl),
                    'flow_id': flow_id}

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
            entry = self._pending.pop(matched, None)
            flow_id = entry.get('flow_id') if isinstance(entry, dict) else None
            if flow_id and flow_id in self._flows:
                self._flows[flow_id]['state'] = 'redeemed'
                self._flows[flow_id]['redeemed_at'] = now
                self._flows[flow_id]['expires'] = now + PAIRING_FLOW_TTL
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

    def flow_status(self, flow_id):
        """Report only whether an opaque pairing flow was redeemed.

        The response never includes the pairing code, session token or any
        long-term credential. Unknown/expired/restarted flows are reported as
        ``unknown`` so a restarted Gateway cannot impersonate a live pairing.
        """
        if (not isinstance(flow_id, str) or not 8 <= len(flow_id) <= 64 or
                any(ch.isspace() for ch in flow_id)):
            return {'state': 'unknown'}
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            entry = self._flows.get(flow_id)
            if entry is None:
                return {'state': 'unknown'}
            return {'state': entry.get('state', 'pending'),
                    'flow_id': flow_id,
                    'expires_in': max(0, int(entry.get('expires', now) - now + 0.999))}

    def flow_count(self):
        with self._lock:
            self._cleanup(self._clock())
            return len(self._flows)

    def pending_count(self):
        with self._lock:
            self._cleanup(self._clock())
            return len(self._pending)

    def session_count(self):
        with self._lock:
            self._cleanup(self._clock())
            return len(self._sessions)
