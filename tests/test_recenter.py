"""Annotation vs simulator-centering loop tests with controlled solve results."""
import sys
import threading
import time
import unittest

import bridge.mount as mount_module
import bridge.recenter as recenter_module
from bridge.core import BridgeError


class FakeEpoch(object):
    def __init__(self, name):
        self.name = name

    def __str__(self):
        return self.name


class FakeEpochType(object):
    J2000 = FakeEpoch('J2000')
    JNOW = FakeEpoch('JNOW')


class FakePosition(object):
    def __init__(self, ra, dec, epoch, normalize):
        self.RightAscension = ra
        self.Declination = dec
        self.Epoch = epoch

    def AdjustToEpoch(self, epoch, normalize):
        return FakePosition(self.RightAscension, self.Declination, epoch, normalize)


class FakeMountControl(object):
    def __init__(self, ra=10.0, dec=0.0, allowed=True, tracking=True,
                 goto_state='succeeded', update_on_goto=True):
        self.state = {'ra_hours': ra, 'dec_deg': dec, 'epoch': 'JNOW', 'tracking': tracking}
        self.allowed = allowed
        self.goto_state = goto_state
        self.update_on_goto = update_on_goto
        self.starts = []
        self.stops = []
        self.current = None

    def _mount(self):
        return {'selected': True, 'identity': {'allowed': self.allowed, 'reason': 'fake simulator'},
                'state': dict(self.state)}

    def status(self, params):
        if self.current is not None and self.current['state'] not in recenter_module.TERMINAL:
            return {'job_id': self.current['id'], 'state': self.current['state'],
                    'error': self.current.get('error'), 'mount': self._mount()}
        return {'state': 'idle', 'mount': self._mount()}

    def start(self, params):
        self.starts.append(dict(params))
        if self.update_on_goto:
            self.state['ra_hours'] = params['ra_hours']
            self.state['dec_deg'] = params['dec_deg']
        self.current = {'id': 'mount-%d' % len(self.starts), 'state': self.goto_state, 'error': None}
        return {'job_id': self.current['id'], 'state': self.goto_state, 'error': None}

    def stop(self, params):
        self.stops.append(dict(params))
        if self.current is not None and params.get('job_id') == self.current['id']:
            self.current['state'] = 'cancelled'
        elif self.current is None:
            self.current = {'id': params.get('job_id'), 'state': 'cancelled', 'error': None}
        return {'state': 'cancelled', 'stopped': True}


def wait_terminal(controller, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = controller.status({})
        if status['state'] in recenter_module.TERMINAL:
            return status
        time.sleep(0.01)
    raise AssertionError('recenter did not reach a terminal state: %r' % controller.status({}))


class RecenterTests(unittest.TestCase):
    def setUp(self):
        self.saved = (mount_module._epoch_type, mount_module._position_type)
        mount_module._epoch_type = lambda: FakeEpochType
        mount_module._position_type = lambda: FakePosition

    def tearDown(self):
        mount_module._epoch_type, mount_module._position_type = self.saved

    def test_annotation_never_issues_mount_commands(self):
        mount = FakeMountControl(allowed=False)
        controller = recenter_module.RecenterController(
            mount, lambda: {'success': True, 'ra_hours': 10.0, 'dec_deg': 0.0, 'epoch': 'J2000'})
        controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                          'target_epoch': 'J2000', 'tolerance_arcsec': 1.0,
                          'mode': 'annotation'})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'succeeded')
        self.assertEqual(status['mode'], 'annotation')
        self.assertEqual(status['iterations'], 1)
        self.assertFalse(status['mount_commands_issued'])
        self.assertEqual(mount.starts, [])
        self.assertEqual(status['error_arcsec'], 0.0)

    def test_annotation_reports_tolerance_failure_without_movement(self):
        mount = FakeMountControl()
        controller = recenter_module.RecenterController(
            mount, lambda: {'success': True, 'ra_hours': 10.02, 'dec_deg': 0.0, 'epoch': 'J2000'})
        controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                          'target_epoch': 'J2000', 'tolerance_arcsec': 1.0,
                          'mode': 'annotation'})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'failed')
        self.assertIn('tolerance_not_met', status['error'])
        self.assertEqual(mount.starts, [])

    def test_centering_loop_converges_with_goto_correction(self):
        mount = FakeMountControl(ra=10.0, dec=0.0)

        def solve():
            return {'success': True, 'ra_hours': mount.state['ra_hours'] + 0.005,
                    'dec_deg': mount.state['dec_deg'], 'epoch': 'JNOW'}

        controller = recenter_module.RecenterController(mount, solve)
        controller.start({'target_ra_hours': 10.01, 'target_dec_deg': 0.0,
                          'target_epoch': 'JNOW', 'tolerance_arcsec': 1.0,
                          'max_iterations': 3, 'deadline_seconds': 30,
                          'mode': 'simulator_centering'})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'succeeded')
        self.assertEqual(status['iterations'], 2)
        self.assertEqual(len(mount.starts), 1)
        self.assertEqual(mount.starts[0]['epoch'], 'JNOW')
        self.assertAlmostEqual(mount.starts[0]['ra_hours'], 10.005, places=6)
        self.assertTrue(status['mount_commands_issued'])
        self.assertIsNotNone(status['mount_job_id'])
        self.assertEqual(status['error_arcsec'], 0.0)

    def test_simulator_guard_and_tracking_preconditions(self):
        solve = lambda: {'success': True, 'ra_hours': 10.0, 'dec_deg': 0.0, 'epoch': 'JNOW'}
        mount = FakeMountControl(allowed=False)
        controller = recenter_module.RecenterController(mount, solve)
        with self.assertRaises(BridgeError) as raised:
            controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                              'target_epoch': 'JNOW', 'mode': 'simulator_centering'})
        self.assertEqual(raised.exception.code, 'mount_not_allowed')
        self.assertEqual(mount.starts, [])

        mount = FakeMountControl(tracking=False)
        controller = recenter_module.RecenterController(mount, solve)
        with self.assertRaises(BridgeError) as raised:
            controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                              'target_epoch': 'JNOW', 'mode': 'simulator_centering'})
        self.assertEqual(raised.exception.code, 'tracking_required')
        self.assertEqual(mount.starts, [])

    def test_busy_and_targeted_cancel_do_not_touch_solve_cancel(self):
        mount = FakeMountControl()
        entered, release = threading.Event(), threading.Event()

        def solve():
            entered.set()
            release.wait(2)
            return {'success': True, 'ra_hours': 10.0, 'dec_deg': 0.0, 'epoch': 'J2000'}

        controller = recenter_module.RecenterController(mount, solve)
        controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                          'target_epoch': 'J2000', 'mode': 'annotation'})
        self.assertTrue(entered.wait(1))
        with self.assertRaises(BridgeError) as raised:
            controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                              'target_epoch': 'J2000', 'mode': 'annotation'})
        self.assertEqual(raised.exception.code, 'busy')
        job_id = controller.status({})['job_id']
        cancelled = controller.cancel({'job_id': job_id})
        self.assertIn(cancelled['state'], ('cancelling', 'cancelled'))
        release.set()
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'cancelled')
        self.assertEqual(mount.stops, [])
        self.assertEqual(mount.starts, [])

    def test_cancel_while_mount_task_running_stops_that_mount_job(self):
        mount = FakeMountControl(ra=10.0, goto_state='running', update_on_goto=False)
        controller = recenter_module.RecenterController(
            mount, lambda: {'success': True, 'ra_hours': 10.0, 'dec_deg': 0.0, 'epoch': 'JNOW'})
        controller.start({'target_ra_hours': 10.01, 'target_dec_deg': 0.0,
                          'target_epoch': 'JNOW', 'tolerance_arcsec': 1.0,
                          'max_iterations': 3, 'deadline_seconds': 30,
                          'mode': 'simulator_centering'})
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not controller.status({})['mount_job_id']:
            time.sleep(0.01)
        status = controller.status({})
        self.assertTrue(status['mount_job_id'])
        controller.cancel({'job_id': status['job_id']})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'cancelled')
        self.assertTrue(mount.stops)
        self.assertEqual(mount.stops[0]['job_id'], status['mount_job_id'])

    def test_max_iterations_and_deadline_are_terminal_failures(self):
        mount = FakeMountControl(ra=10.0, update_on_goto=False)
        controller = recenter_module.RecenterController(
            mount, lambda: {'success': True, 'ra_hours': 10.005, 'dec_deg': 0.0, 'epoch': 'JNOW'})
        controller.start({'target_ra_hours': 10.01, 'target_dec_deg': 0.0,
                          'target_epoch': 'JNOW', 'tolerance_arcsec': 1.0,
                          'max_iterations': 2, 'deadline_seconds': 30,
                          'mode': 'simulator_centering'})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'failed')
        self.assertIn('max_iterations', status['error'])

        mount = FakeMountControl()
        def slow_solve():
            time.sleep(1.2)
            return {'success': True, 'ra_hours': 10.0, 'dec_deg': 0.0, 'epoch': 'J2000'}
        controller = recenter_module.RecenterController(mount, slow_solve)
        controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                          'target_epoch': 'J2000', 'deadline_seconds': 1.0,
                          'mode': 'annotation'})
        status = wait_terminal(controller, timeout=3)
        self.assertEqual(status['state'], 'failed')
        self.assertIn('deadline_exceeded', status['error'])

    def test_solve_and_mount_device_failures_are_terminal(self):
        mount = FakeMountControl()
        controller = recenter_module.RecenterController(
            mount, lambda: {'success': False, 'error_message': 'simulated solve device failure'})
        controller.start({'target_ra_hours': 10.0, 'target_dec_deg': 0.0,
                          'target_epoch': 'J2000', 'mode': 'annotation'})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'failed')
        self.assertIn('solve_failed', status['error'])
        self.assertIn('simulated solve device failure', status['error'])
        self.assertEqual(mount.starts, [])

        mount = FakeMountControl(ra=10.0, goto_state='failed')
        controller = recenter_module.RecenterController(
            mount, lambda: {'success': True, 'ra_hours': 10.005, 'dec_deg': 0.0, 'epoch': 'JNOW'})
        controller.start({'target_ra_hours': 10.01, 'target_dec_deg': 0.0,
                          'target_epoch': 'JNOW', 'tolerance_arcsec': 1.0,
                          'max_iterations': 3, 'deadline_seconds': 30,
                          'mode': 'simulator_centering'})
        status = wait_terminal(controller)
        self.assertEqual(status['state'], 'failed')
        self.assertIn('mount_failed', status['error'])
        self.assertTrue(status['mount_commands_issued'])

    def test_angular_separation_and_pole_rejection(self):
        self.assertAlmostEqual(recenter_module.angular_separation_arcsec(0, 0, 1, 0), 54000.0, places=3)
        with self.assertRaises(BridgeError) as raised:
            recenter_module.offset_mount_position(1, 90, 1, 90, 1, 89)
        self.assertEqual(raised.exception.code, 'unsupported_geometry')


if __name__ == '__main__':
    unittest.main()
