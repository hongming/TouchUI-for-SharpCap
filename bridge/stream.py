"""One producer and a single latest-frame slot shared by all HTTP viewers."""
import datetime
import json
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def _frame_age_ms(frame_end_utc):
    # SharpCap and the Gateway run on the same Windows host, so this age uses
    # one clock.  Browser-side age would need clock alignment and is not
    # claimed here.
    text = str(frame_end_utc or '')
    if not text:
        return None
    text = text.rstrip('Z')
    if '.' in text:
        base, fraction = text.split('.', 1)
        text = base + '.' + fraction[:6]
    try:
        end = datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    now = datetime.datetime.now(datetime.timezone.utc)
    return round((now - end).total_seconds() * 1000, 1)


class LatestFrames:
    def __init__(self, capture, fps=5, max_viewers=4, on_idle=None):
        self.capture = capture
        self.on_idle = on_idle
        self.interval = 1 / fps
        self.max_viewers = max_viewers
        self.condition = threading.Condition()
        self.viewers = 0
        self.latest = None
        self.sequence = 0
        self.polls = 0
        self.error = None
        self.errors = 0
        self.transient_errors = 0
        self.last_transient = None
        self.closed = False
        self.thread = None
        self._last_session_id = None

    @contextmanager
    def subscribe(self):
        with self.condition:
            if self.closed or self.viewers >= self.max_viewers:
                raise RuntimeError('Preview viewer limit reached or publisher stopped')
            if self.viewers == 0:
                # A new observer must wait for a current acquisition rather
                # than receiving a potentially old frame from a prior session.
                self.latest = None
            self.viewers += 1
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
            self.condition.notify_all()
        try:
            yield self
        finally:
            callback = None
            with self.condition:
                self.viewers -= 1
                if self.viewers == 0:
                    # No subscriber means there is no live frame.  Keep the
                    # sequence for diagnostics but drop the cached payload.
                    self.latest = None
                    callback = self.on_idle
                self.condition.notify_all()
            if callback is not None:
                # Productized preview sessions are finite resources.  Stop the
                # camera-side session when the last HTTP viewer leaves; the
                # callback runs outside the condition lock and must not block
                # the viewer's final response for long.
                try:
                    callback()
                except Exception:
                    pass

    def wait(self, after=0, timeout=5):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or
                                    (self.latest is not None and self.sequence > after), timeout)
            if self.latest is None or self.sequence <= after:
                return None
            return self.sequence, self.latest

    def last_session_id(self):
        with self.condition:
            return self._last_session_id

    def status(self):
        with self.condition:
            return {'viewers': self.viewers, 'sequence': self.sequence, 'polls': self.polls,
                    'error': self.error, 'errors': self.errors, 'target_poll_fps': 1 / self.interval,
                    'latest': None if self.latest is None else self.latest[1],
                    'available': self.latest is not None and self.error is None and self.viewers > 0,
                    'seconds_since_publish': None if self.latest is None else
                    round(time.monotonic() - self.latest[2], 3)}

    def failure(self):
        with self.condition:
            return self.error

    def stop(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        if self.thread is not None:
            self.thread.join(timeout=6)

    def _run(self):
        previous_identity = None
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.viewers > 0)
                if self.closed:
                    return
            started = time.monotonic()
            try:
                jpeg, metadata = self.capture()
                identity = json.dumps(metadata.get('frame_identity'), sort_keys=True)
                with self.condition:
                    self.polls += 1
                    self.error = None
                    self.transient_errors = 0
                    # A capture that finishes after the last subscriber leaves
                    # must not become a future "live" frame in status.
                    if self.viewers > 0 and (self.latest is None or identity != previous_identity):
                        self.sequence += 1
                        self.latest = (jpeg, metadata, time.monotonic())
                        session_id = metadata.get('preview_session_id')
                        if session_id is not None:
                            self._last_session_id = session_id
                        previous_identity = identity
                        self.condition.notify_all()
            except Exception as error:
                text = str(error)
                if 'control_priority' in text or 'Bridge preview failed: busy' in text:
                    # A manual-move admission or a solve briefly owns the
                    # SharpCap dispatcher.  Both are transient: keep the
                    # stream and the cached frame instead of declaring the
                    # preview dead.
                    with self.condition:
                        self.polls += 1
                        self.condition.notify_all()
                    continue
                transient_timeout = 'timed out' in text.lower()
                if transient_timeout and self.transient_errors < 2:
                    # A busy dispatcher can stretch one export past the
                    # transport timeout.  Keep the last frame and the stream
                    # alive for at most two consecutive timeouts; a third
                    # means the producer is not merely slow.
                    with self.condition:
                        self.polls += 1
                        self.transient_errors += 1
                        self.last_transient = text
                        self.condition.notify_all()
                else:
                    with self.condition:
                        self.polls += 1
                        # A failed acquisition invalidates the cached frame.
                        # Do not let a reconnect or a heartbeat present it as
                        # live.
                        self.latest = None
                        self.error = text
                        self.errors += 1
                        self.condition.notify_all()
            # One request at a time; when capture is slow, skip missed ticks.
            delay = max(0, self.interval - (time.monotonic() - started))
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.viewers == 0, timeout=delay)
                if self.closed:
                    return


def bridge_capture(token, port, artifact_directory, exchange):
    root = Path(artifact_directory).resolve()

    def capture():
        started = time.monotonic()
        # A 4K export can queue behind a solve or a manual move; a 5 s
        # transport timeout used to tear down an otherwise healthy stream.
        response = exchange('127.0.0.1', port, {'id': str(uuid.uuid4()), 'token': token,
                                               'command': 'preview.snapshot', 'params': {}},
                            timeout=12.0)
        exchange_ms = (time.monotonic() - started) * 1000
        if not response.get('ok'):
            raise RuntimeError('Bridge preview failed: %s' % response.get('error', {}).get('code', 'unknown'))
        metadata = response['result']
        if metadata.get('backend') != 'GetDisplayedFrame' or not metadata.get('frame_identity'):
            raise ValueError('Continuous preview requires displayed-frame metadata')
        path = Path(metadata.get('path', '')).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            raise ValueError('Bridge returned an unexpected preview path')
        # Each request has its own file; no other export overwrites it.
        read_started = time.monotonic()
        with path.open('rb') as stream:
            jpeg = stream.read(2 * 1024 * 1024 + 1)
        read_ms = (time.monotonic() - read_started) * 1000
        if len(jpeg) > 2 * 1024 * 1024 or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
            raise ValueError('Invalid or oversized preview JPEG')
        if metadata.get('jpeg_bytes') != len(jpeg):
            raise ValueError('Preview size does not match metadata')
        metadata = dict(metadata)
        metadata['gateway_exchange_ms'] = round(exchange_ms, 1)
        metadata['gateway_read_ms'] = round(read_ms, 1)
        age = _frame_age_ms(metadata.get('frame_end_utc'))
        if age is not None:
            metadata['gateway_frame_age_ms'] = age
        metadata['gateway_capture_ms'] = round((time.monotonic() - started) * 1000, 1)
        # HTTP clients receive bytes from memory, never hold the source file open.
        return jpeg, metadata
    return capture
