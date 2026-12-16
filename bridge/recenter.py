"""Annotation vs simulator-centering task framework.

This module is deliberately solver-agnostic.  The live adapter has no moving
sky simulator this round, so the loop is exercised with injected controlled
solve results in tests; the live command reports solve_unavailable rather than
pretending a fixed Test Camera image follows the mount.
"""
import math
import threading
import time
import uuid

from bridge.core import BridgeError

TERMINAL = ('succeeded', 'failed', 'cancelled')
MODES = ('annotation', 'simulator_centering')


def _wrap_hours(value):
    return value % 24.0


def angular_separation_arcsec(ra1_hours, dec1_deg, ra2_hours, dec2_deg):
    ra1 = math.radians(float(ra1_hours) * 15.0)
    ra2 = math.radians(float(ra2_hours) * 15.0)
    dec1 = math.radians(float(dec1_deg))
    dec2 = math.radians(float(dec2_deg))
    d_ra = ra2 - ra1
    d_dec = dec2 - dec1
    a = (math.sin(d_dec / 2.0) ** 2 +
         math.cos(dec1) * math.cos(dec2) * math.sin(d_ra / 2.0) ** 2)
    a = max(0.0, min(1.0, a))
    return 2.0 * math.asin(math.sqrt(a)) * 180.0 / math.pi * 3600.0


def offset_mount_position(current_ra, current_dec, solved_ra, solved_dec,
                          target_ra, target_dec):
    """Small-angle correction: current + (target - solved)."""
    cos_current = math.cos(math.radians(float(current_dec)))
    cos_solved = math.cos(math.radians(float(solved_dec)))
    if abs(cos_current) < 1e-6 or abs(cos_solved) < 1e-6:
        raise BridgeError('unsupported_geometry', 'Recenter correction is undefined at the pole')
    delta_ra_deg = _wrap_hours(float(target_ra) - float(solved_ra)) * 15.0 * cos_solved
    desired_ra = _wrap_hours(float(current_ra) + delta_ra_deg / (15.0 * cos_current))
    desired_dec = float(current_dec) + (float(target_dec) - float(solved_dec))
    if not -90.0 <= desired_dec <= 90.0:
        raise BridgeError('out_of_range', 'Corrected declination is outside [-90, 90]')
    return desired_ra, desired_dec


def _epoch_name(value, field):
    if not isinstance(value, str) or value.strip().upper() not in ('J2000', 'JNOW'):
        raise BridgeError('invalid_params', '%s must be J2000 or JNOW' % field)
    return value.strip().upper()


def _finite_number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise BridgeError('invalid_params', '%s must be a finite number' % field)
    return float(value)


class RecenterController(object):
    def __init__(self, mount, solve_provider=None, trace=None):
        self.mount = mount
        self.solve_provider = solve_provider
        self.trace = trace or (lambda stage: None)
        self.lock = threading.RLock()
        self.current = None

    def _validate_target(self, params):
        if 'target_ra_hours' not in params or 'target_dec_deg' not in params:
            raise BridgeError('invalid_params', 'target_ra_hours and target_dec_deg are required')
        target_epoch = _epoch_name(params.get('target_epoch', 'J2000'), 'target_epoch')
        tolerance = _finite_number(params.get('tolerance_arcsec', 30.0), 'tolerance_arcsec')
        if not 0.1 <= tolerance <= 3600.0:
            raise BridgeError('invalid_params', 'tolerance_arcsec must be 0.1..3600')
        max_iterations = params.get('max_iterations', 3)
        if (isinstance(max_iterations, bool) or not isinstance(max_iterations, int) or
                not 1 <= max_iterations <= 10):
            raise BridgeError('invalid_params', 'max_iterations must be 1..10')
        deadline = _finite_number(params.get('deadline_seconds', 120.0), 'deadline_seconds')
        if not 1.0 <= deadline <= 600.0:
            raise BridgeError('invalid_params', 'deadline_seconds must be 1..600')
        mode = params.get('mode', 'simulator_centering')
        if mode not in MODES:
            raise BridgeError('invalid_params', 'mode must be annotation or simulator_centering')
        from bridge.mount import _validate_coordinates
        ra, dec = _validate_coordinates(params['target_ra_hours'], params['target_dec_deg'])
        return {'ra_hours': ra, 'dec_deg': dec, 'epoch': target_epoch,
                'tolerance_arcsec': tolerance, 'max_iterations': max_iterations,
                'deadline_seconds': deadline, 'mode': mode}

    def _solve(self):
        if self.solve_provider is None:
            raise BridgeError('solve_unavailable', 'No controlled solve provider is connected in this round')
        result = self.solve_provider()
        if not isinstance(result, dict) or not result.get('success', True):
            raise BridgeError('solve_failed', str(result.get('error_message') if isinstance(result, dict) else result))
        if 'ra_hours' not in result or 'dec_deg' not in result or 'epoch' not in result:
            raise BridgeError('invalid_solve', 'Solve result requires ra_hours, dec_deg and epoch')
        from bridge.mount import _validate_coordinates
        ra, dec = _validate_coordinates(result['ra_hours'], result['dec_deg'])
        return {'ra_hours': ra, 'dec_deg': dec,
                'epoch': _epoch_name(result['epoch'], 'solve epoch'),
                'raw': result}

    def _finish(self, job, state, error=None):
        with self.lock:
            if job['state'] in TERMINAL:
                return
            job['state'] = state
            job['error'] = error
            job['finished'] = time.monotonic()

    def _record(self, job, **entry):
        entry['elapsed_seconds'] = round(time.monotonic() - job['started'], 3)
        with self.lock:
            job['history'].append(entry)

    def _public(self, job=None):
        job = job or self.current
        if job is None:
            return {'state': 'idle'}
        with self.lock:
            remaining = max(0.0, job['deadline'] - time.monotonic())
            return {
                'job_id': job['id'], 'state': job['state'], 'mode': job['mode'],
                'target': job['target'], 'target_epoch': job['target_epoch'],
                'tolerance_arcsec': job['tolerance_arcsec'],
                'max_iterations': job['max_iterations'], 'iterations': job['iterations'],
                'error_arcsec': job.get('error_arcsec'), 'last_solve': job.get('last_solve'),
                'mount_commands_issued': job['mount_commands_issued'],
                'mount_job_id': job.get('mount_job_id'),
                'deadline_seconds': job['deadline_seconds'],
                'deadline_remaining_seconds': round(remaining, 3),
                'elapsed_seconds': round((job.get('finished') or time.monotonic()) - job['started'], 3),
                'error': job.get('error'), 'history': list(job['history']),
            }

    def start(self, params):
        allowed = {'target_ra_hours', 'target_dec_deg', 'target_epoch', 'tolerance_arcsec',
                   'max_iterations', 'deadline_seconds', 'mode'}
        if set(params) - allowed:
            raise BridgeError('invalid_params', 'Unsupported recenter parameters')
        target = self._validate_target(params)
        if self.solve_provider is None:
            raise BridgeError('solve_unavailable', 'No controlled solve provider is connected in this round')
        if not self.lock.acquire(False):
            raise BridgeError('busy', 'A recenter task is already active')
        try:
            if self.current is not None and self.current['state'] not in TERMINAL:
                raise BridgeError('busy', 'A recenter task is already active')
            if target['mode'] == 'simulator_centering':
                mount_status = self.mount.status({})
                selected = mount_status.get('mount') or {}
                if not selected.get('selected'):
                    raise BridgeError('mount_not_selected', 'No mount is selected')
                identity = selected.get('identity') or {}
                if not identity.get('allowed'):
                    raise BridgeError('mount_not_allowed', identity.get('reason', 'Mount is not an ASCOM / ASCOM Alpaca mount'))
                state = selected.get('state') or {}
                if not state.get('tracking'):
                    raise BridgeError('tracking_required',
                                      'Mount tracking is False; simulator centering was refused')
                if mount_status.get('state') not in TERMINAL and mount_status.get('state') != 'idle':
                    raise BridgeError('busy', 'A mount task is already active')
            now = time.monotonic()
            job = {'id': str(uuid.uuid4()), 'state': 'running', 'mode': target['mode'],
                   'target': {'ra_hours': target['ra_hours'], 'dec_deg': target['dec_deg']},
                   'target_epoch': target['epoch'], 'tolerance_arcsec': target['tolerance_arcsec'],
                   'max_iterations': target['max_iterations'], 'iterations': 0,
                   'deadline_seconds': target['deadline_seconds'], 'deadline': now + target['deadline_seconds'],
                   'started': now, 'finished': None, 'cancel_event': threading.Event(),
                   'mount_commands_issued': False, 'mount_job_id': None,
                   'error_arcsec': None, 'last_solve': None, 'history': [], 'error': None}
            self.current = job
            thread = threading.Thread(target=self._run, args=(job,), name='recenter-task', daemon=True)
            thread.start()
            return self._public(job)
        finally:
            self.lock.release()

    def _check_cancel_or_deadline(self, job):
        if job['cancel_event'].is_set():
            self._finish(job, 'cancelled')
            return 'cancelled'
        if time.monotonic() > job['deadline']:
            self._finish(job, 'failed', 'deadline_exceeded: recenter deadline expired')
            return 'deadline'
        return None

    def _run(self, job):
        try:
            if job['mode'] == 'annotation':
                self._run_annotation(job)
            else:
                self._run_centering(job)
        except BridgeError as error:
            self._finish(job, 'failed', '%s: %s' % (error.code, str(error)))
        except Exception as error:
            self._finish(job, 'failed', str(error))

    def _run_annotation(self, job):
        from bridge.mount import convert_coordinates
        if self._check_cancel_or_deadline(job):
            return
        solved = self._solve()
        if self._check_cancel_or_deadline(job):
            return
        target = convert_coordinates(job['target']['ra_hours'], job['target']['dec_deg'],
                                     job['target_epoch'], job['target_epoch'])
        solved_in_target = convert_coordinates(solved['ra_hours'], solved['dec_deg'],
                                               solved['epoch'], job['target_epoch'])
        error = angular_separation_arcsec(target['ra_hours'], target['dec_deg'],
                                          solved_in_target['ra_hours'], solved_in_target['dec_deg'])
        with self.lock:
            job['iterations'] = 1
            job['error_arcsec'] = round(error, 3)
            job['last_solve'] = solved
        self._record(job, iteration=1, solve=solved, error_arcsec=round(error, 3), action='annotation-only')
        if error <= job['tolerance_arcsec']:
            self._finish(job, 'succeeded')
        else:
            self._finish(job, 'failed', 'tolerance_not_met: annotation mode never moves the mount')

    def _wait_mount(self, job, mount_job_id):
        while True:
            if job['cancel_event'].is_set():
                try:
                    self.mount.stop({'job_id': mount_job_id})
                except BridgeError:
                    pass
                self._finish(job, 'cancelled')
                return 'cancelled'
            if time.monotonic() > job['deadline']:
                try:
                    self.mount.stop({'job_id': mount_job_id})
                except BridgeError:
                    pass
                self._finish(job, 'failed', 'deadline_exceeded: mount task did not finish')
                return 'deadline'
            status = self.mount.status({'job_id': mount_job_id})
            state = status.get('state')
            if state in TERMINAL:
                self._record(job, iteration=job['iterations'], mount_job_id=mount_job_id,
                             mount_state=state, action='goto-finished')
                if state != 'succeeded':
                    self._finish(job, 'failed', 'mount_%s: %s' % (state, status.get('error')))
                    return state
                return 'succeeded'
            time.sleep(0.2)

    def _run_centering(self, job):
        from bridge.mount import convert_coordinates
        while job['iterations'] < job['max_iterations']:
            if self._check_cancel_or_deadline(job):
                return
            mount_status = self.mount.status({})
            mount = mount_status.get('mount') or {}
            state = mount.get('state') or {}
            if not state:
                raise BridgeError('mount_not_available', 'Mount state is unavailable')
            mount_epoch = state.get('epoch')
            if not mount_epoch or str(mount_epoch).upper() == 'UNKNOWN':
                raise BridgeError('mount_epoch_unknown', 'Mount epoch is unavailable')
            solved = self._solve()
            if self._check_cancel_or_deadline(job):
                return
            target_mount = convert_coordinates(job['target']['ra_hours'], job['target']['dec_deg'],
                                               job['target_epoch'], mount_epoch)
            solved_mount = convert_coordinates(solved['ra_hours'], solved['dec_deg'],
                                               solved['epoch'], mount_epoch)
            error = angular_separation_arcsec(target_mount['ra_hours'], target_mount['dec_deg'],
                                              solved_mount['ra_hours'], solved_mount['dec_deg'])
            with self.lock:
                job['iterations'] += 1
                job['error_arcsec'] = round(error, 3)
                job['last_solve'] = solved
            self._record(job, iteration=job['iterations'], mount=mount,
                         solve=solved, error_arcsec=round(error, 3), action='measured')
            if error <= job['tolerance_arcsec']:
                self._finish(job, 'succeeded')
                return
            if job['iterations'] >= job['max_iterations']:
                self._finish(job, 'failed', 'max_iterations: error remains %.3f arcsec' % error)
                return
            desired_ra, desired_dec = offset_mount_position(
                state['ra_hours'], state['dec_deg'], solved_mount['ra_hours'],
                solved_mount['dec_deg'], target_mount['ra_hours'], target_mount['dec_deg'])
            remaining = job['deadline'] - time.monotonic()
            if remaining < 1.0:
                self._finish(job, 'failed', 'deadline_exceeded: no time for another mount move')
                return
            if self._check_cancel_or_deadline(job):
                return
            result = self.mount.start({'ra_hours': desired_ra, 'dec_deg': desired_dec,
                                       'epoch': mount_epoch,
                                       'timeout_seconds': max(1, min(60, int(remaining)))})
            with self.lock:
                job['mount_commands_issued'] = True
                job['mount_job_id'] = result.get('job_id')
            self._record(job, iteration=job['iterations'], mount_job_id=result.get('job_id'),
                         desired={'ra_hours': desired_ra, 'dec_deg': desired_dec, 'epoch': mount_epoch},
                         action='goto-started')
            if result.get('state') in TERMINAL:
                if result.get('state') != 'succeeded':
                    self._finish(job, 'failed', 'mount_%s: %s' % (result.get('state'), result.get('error')))
                    return
            else:
                outcome = self._wait_mount(job, result['job_id'])
                if outcome != 'succeeded':
                    return

    def status(self, params):
        allowed = {'job_id'}
        if set(params) - allowed:
            raise BridgeError('invalid_params', 'Unsupported recenter status parameters')
        with self.lock:
            job = self.current
            if job is None:
                return self._public()
            if params.get('job_id') is not None and params['job_id'] != job['id']:
                raise BridgeError('job_not_found', 'Recenter job not found')
            return self._public(job)

    def cancel(self, params):
        if set(params) != {'job_id'}:
            raise BridgeError('invalid_params', 'job_id is required to cancel')
        job_id = params['job_id']
        with self.lock:
            job = self.current
            if job is None or job['id'] != job_id:
                raise BridgeError('job_not_found', 'Recenter job not found')
            job['cancel_event'].set()
            if job['state'] not in TERMINAL:
                job['state'] = 'cancelling'
            mount_job_id = job.get('mount_job_id')
        # Cancel only this recenter's mount move.  Never call solve.cancel:
        # camera-solve cancellation has a separate lifecycle.
        if mount_job_id:
            try:
                self.mount.stop({'job_id': mount_job_id})
            except BridgeError:
                pass
        return self.status({'job_id': job_id})
