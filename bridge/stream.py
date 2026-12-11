"""One producer and a single latest-frame slot shared by all HTTP viewers."""
import datetime
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path

from bridge.frame_identity import (SOURCE_STATE_PENDING, canonical,
                                   classify_source)


def frame_age_ms(frame_end_utc):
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
        self.captures = 0
        self.cache_hits = 0
        self.duplicate_captures = 0
        self.source_frames = 0
        self.source_sequence = 0
        self.presentation_refreshes = 0
        self.presentation_sequence = 0
        self.source_state = SOURCE_STATE_PENDING
        self.source_age_ms = None
        self.source_quality = None
        self.source_stale_after_ms = None
        self.source_expected_interval_ms = None
        self.last_publish_frame_age_ms = None
        self.last_publish_delay_ms = None
        self._last_source_at = None
        self._last_source_quality = None
        # Recent measured intervals between new source identities.  A slow
        # simulator or a networked camera can deliver frames well after its
        # exposure completes; the stall window follows what was observed
        # instead of trusting the exposure alone.  Per session only.
        self._source_intervals = deque(maxlen=5)
        self._current_exposure_ms = None
        self._exposure_high_water_ms = None
        self.error = None
        self.errors = 0
        self.transient_errors = 0
        self.last_transient = None
        self.closed = False
        self.thread = None
        self._last_session_id = None

    def _reset_source_tracking_locked(self):
        """Clear state that belongs to a previous viewer/session.

        The sequence counters are cumulative diagnostics; the last observed
        source, age, exposure and quality are session-local.  Without this a
        new viewer could inherit a 30 s exposure threshold (or a stalled age)
        from the previous session before its first frame arrives.
        """
        self._last_source_at = None
        self._last_source_quality = None
        self._current_exposure_ms = None
        self._exposure_high_water_ms = None
        self._source_intervals.clear()

    @contextmanager
    def subscribe(self):
        with self.condition:
            if self.closed or self.viewers >= self.max_viewers:
                raise RuntimeError('Preview viewer limit reached or publisher stopped')
            if self.viewers == 0:
                # A new observer must wait for a current acquisition rather
                # than receiving a potentially old frame from a prior session.
                self.latest = None
                self._reset_source_tracking_locked()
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
                    # sequence for diagnostics but drop the cached payload and
                    # all session-local source state.
                    self.latest = None
                    self._reset_source_tracking_locked()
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

    def _source_snapshot_locked(self, now=None):
        now = time.monotonic() if now is None else now
        age = None if self._last_source_at is None else max(0.0, now - self._last_source_at)
        observed = max(self._source_intervals) if self._source_intervals else None
        info = classify_source(self._last_source_quality, age,
                               self._exposure_high_water_ms, self.interval,
                               observed_interval=observed,
                               startup_grace=not self._source_intervals)
        state = 'error' if self.error is not None else info['state']
        return {'state': state,
                'quality': self._last_source_quality,
                'age_ms': None if age is None else round(age * 1000, 1),
                'exposure_ms': self._current_exposure_ms,
                'exposure_known': bool(self._current_exposure_ms is not None),
                'expected_interval_ms': info['expected_interval_ms'],
                'stale_after_ms': info['stale_after_ms'],
                'observed_interval_ms': info['observed_interval_ms']}

    def status(self):
        with self.condition:
            now = time.monotonic()
            source = self._source_snapshot_locked(now)
            return {'viewers': self.viewers, 'sequence': self.sequence,
                    'publish_sequence': self.sequence,
                    'source_sequence': self.source_sequence,
                    'presentation_sequence': self.presentation_sequence,
                    'polls': self.polls, 'captures': self.captures,
                    'source_frames': self.source_frames,
                    'presentation_refreshes': self.presentation_refreshes,
                    'duplicate_captures': self.duplicate_captures,
                    'cache_hits': self.cache_hits,
                    'source_state': source['state'],
                    'source_age_ms': source['age_ms'],
                    'source_quality': source['quality'],
                    'source_exposure_ms': source['exposure_ms'],
                    'source_exposure_known': source['exposure_known'],
                    'source_expected_interval_ms': source['expected_interval_ms'],
                    'source_stale_after_ms': source['stale_after_ms'],
                    'source_observed_interval_ms': source['observed_interval_ms'],
                    'last_publish_frame_age_ms': self.last_publish_frame_age_ms,
                    'last_publish_delay_ms': self.last_publish_delay_ms,
                    'error': self.error, 'errors': self.errors, 'target_poll_fps': 1 / self.interval,
                    'latest': None if self.latest is None else self.latest[1],
                    'available': self.latest is not None and self.error is None and self.viewers > 0,
                    'seconds_since_publish': None if self.latest is None else
                    round(now - self.latest[2], 3)}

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
        previous_source = None
        previous_presentation = None
        previous_publish = None
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.viewers > 0)
                if self.closed:
                    return
            started = time.monotonic()
            try:
                jpeg, metadata = self.capture()
                # An adapter that explicitly reports source_identity=None has
                # no usable acquisition identity (missing timestamp); do not
                # fall back to the cache identity, or a presentation refresh
                # would be misreported as a new acquisition.  Only older
                # adapters/tests without the key use the legacy fallback.
                if 'source_identity' in metadata:
                    source = metadata.get('source_identity')
                    source_key = None if source is None else canonical(source)
                else:
                    source_key = canonical(metadata.get('frame_identity'))
                presentation = metadata.get('presentation_identity')
                presentation_key = None if presentation is None else canonical(presentation)
                publish_key = (source_key, presentation_key)
                # ``None`` is not a confirmed acquisition identity.  A
                # transition to/from a missing timestamp must not increase the
                # source counter or be presented as a new camera frame.
                new_source = source_key is not None and source_key != previous_source
                presentation_changed = presentation_key != previous_presentation
                now = time.monotonic()
                quality = metadata.get('source_identity_quality')
                if (quality is None and 'source_identity' in metadata and
                        metadata.get('source_identity') is None):
                    # An explicit None with no quality marker still means the
                    # adapter could not confirm acquisition identity.
                    quality = 'missing'
                current_exposure = metadata.get('exposure_ms_configured',
                                                 metadata.get('exposure_ms'))
                previous_exposure = self._current_exposure_ms
                exposure_changed = (previous_exposure is not None and
                                    current_exposure is not None and
                                    abs(float(current_exposure) - float(previous_exposure)) > 1e-6)
                if current_exposure is None:
                    self._current_exposure_ms = None
                    self._exposure_high_water_ms = None
                else:
                    try:
                        current_exposure = float(current_exposure)
                    except (TypeError, ValueError):
                        current_exposure = None
                    self._current_exposure_ms = current_exposure
                    if current_exposure is None:
                        self._exposure_high_water_ms = None
                    elif new_source or self._exposure_high_water_ms is None:
                        # A new acquisition is the safe point to lower the
                        # expected interval after an auto-exposure change.
                        self._exposure_high_water_ms = current_exposure
                    else:
                        # Do not shrink the window while waiting on an exposure
                        # that has already been announced; a 30 s -> 50 ms
                        # change must not immediately look stalled.
                        self._exposure_high_water_ms = max(
                            self._exposure_high_water_ms, current_exposure)
                with self.condition:
                    self.polls += 1
                    self.captures += 1
                    if bool(metadata.get('reused')):
                        self.cache_hits += 1
                    self.error = None
                    self.transient_errors = 0
                    if exposure_changed and not new_source:
                        # The cadence itself changed: an exposure write can
                        # legitimately hold the next frame longer than the old
                        # threshold.  Re-baseline the age at the announced
                        # change so the new window, not the old one, decides.
                        self._last_source_at = now
                    if exposure_changed:
                        # The previous cadence belongs to the old exposure.
                        # Learn it again rather than widening the next window
                        # with the exposure-change gap.
                        self._source_intervals.clear()
                    if new_source:
                        if not exposure_changed and self._last_source_at is not None:
                            measured = now - self._last_source_at
                            if 0.001 <= measured <= 120.0:
                                self._source_intervals.append(measured)
                        self.source_sequence += 1
                        self.source_frames += 1
                        self._last_source_at = now
                        self._last_source_quality = quality or 'timestamp'
                    elif source_key is not None and self._last_source_at is None:
                        # First observation for a new viewer/session: seed the
                        # age without claiming a new source sequence.
                        self._last_source_at = now
                        self._last_source_quality = quality or 'timestamp'
                    elif quality is not None:
                        self._last_source_quality = quality
                    if presentation_changed:
                        self.presentation_sequence += 1
                        self.presentation_refreshes += 1
                    # A capture that finishes after the last subscriber leaves
                    # must not become a future "live" frame in status.  A
                    # presentation-only change is a real publish; a repeated
                    # source with unchanged display is duplicate work and is
                    # not sent as a new MJPEG part.
                    if self.viewers > 0 and (self.latest is None or publish_key != previous_publish):
                        self.sequence += 1
                        published = dict(metadata)
                        published['publish_sequence'] = self.sequence
                        published['source_sequence'] = self.source_sequence
                        published['presentation_sequence'] = self.presentation_sequence
                        published['new_source'] = bool(new_source)
                        published['presentation_changed'] = bool(presentation_changed)
                        published_at = time.monotonic()
                        published_frame_age = frame_age_ms(metadata.get('frame_end_utc'))
                        published['publish_frame_age_ms'] = published_frame_age
                        capture_done = metadata.get('gateway_capture_done_monotonic')
                        publish_delay = (None if capture_done is None else
                                         round((published_at - capture_done) * 1000, 1))
                        published['gateway_publish_delay_ms'] = publish_delay
                        published.pop('gateway_capture_done_monotonic', None)
                        self.last_publish_frame_age_ms = published_frame_age
                        self.last_publish_delay_ms = publish_delay
                        self.latest = (jpeg, published, published_at)
                        session_id = metadata.get('preview_session_id')
                        if session_id is not None:
                            self._last_session_id = session_id
                        previous_source = source_key
                        previous_presentation = presentation_key
                        previous_publish = publish_key
                        self.condition.notify_all()
                    else:
                        self.duplicate_captures += 1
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
        age = frame_age_ms(metadata.get('frame_end_utc'))
        if age is not None:
            metadata['gateway_frame_age_ms'] = age
        metadata['gateway_capture_ms'] = round((time.monotonic() - started) * 1000, 1)
        metadata['gateway_capture_done_monotonic'] = time.monotonic()
        # HTTP clients receive bytes from memory, never hold the source file open.
        return jpeg, metadata
    return capture
