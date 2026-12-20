import unittest
from types import SimpleNamespace as NS

from bridge.core import BridgeError
from bridge.solve import SolveController, serialize_result


class Task:
    IsCompleted = IsCanceled = IsFaulted = False
    @property
    def Result(self):
        if not self.IsCompleted:
            raise AssertionError('Do not block on Result before completion')
        return NS(Success=True, StarsFound=100, Downscaled=False, HiRes=False,
                  FieldSizeDegrees=NS(Width=1.2, Height=0.9), Orientation=None,
                  ErrorMessage=None, SolvedPosition=NS(RightAscension=83.8, Declination=-5.4, Epoch='J2000'))


class Source:
    def __init__(self):
        self.cancelled = self.disposed = False
    def Cancel(self):
        self.cancelled = True
    def Dispose(self):
        self.disposed = True
    @property
    def IsCancellationRequested(self):
        return self.cancelled


class SolveTests(unittest.TestCase):
    def setUp(self):
        self.app = NS(SelectedCamera=NS(IsTestCamera=True, Capturing=False),
                      Mounts=NS(SelectedMount=None), BlindSolver=NS(IsAvailable=True))
        self.task, self.source = Task(), Source()
        self.starts = 0
        def start(solver):
            self.starts += 1
            return self.task, self.source
        self.controller = SolveController(self.app, lambda callback: callback(),
                                          lambda: {'camera': 'test', 'controls': {}}, start)

    def test_running_status_does_not_read_task_result(self):
        started = self.controller.start({})
        self.assertEqual(started['state'], 'running')
        self.assertEqual(self.controller.status({'job_id': started['job_id']})['state'], 'running')
        with self.assertRaises(BridgeError):
            self.controller.start({})
        self.assertEqual(self.starts, 1)

    def test_completed_result_and_disposal(self):
        self.controller.start({})
        self.task.IsCompleted = True
        result = self.controller.status({})
        self.assertEqual(result['state'], 'succeeded')
        self.assertEqual(result['result']['stars_found'], 100)
        self.assertTrue(self.source.disposed)
        self.assertFalse(result['sync_requested'])

    def test_cancel_is_targeted_and_nonblocking(self):
        started = self.controller.start({})
        with self.assertRaises(BridgeError):
            self.controller.cancel({'job_id': 'wrong'})
        self.assertFalse(self.source.cancelled)
        self.assertEqual(self.controller.cancel({'job_id': started['job_id']})['state'], 'cancelling')
        self.assertTrue(self.source.cancelled)
        self.task.IsCompleted = self.task.IsCanceled = True
        self.assertEqual(self.controller.status({})['state'], 'cancelled')
        self.assertTrue(self.source.disposed)

    def test_guardrails_before_native_start(self):
        for owner, name, value in [(self.app.SelectedCamera, 'IsTestCamera', False),
                                    (self.app.SelectedCamera, 'Capturing', True),
                                    (self.app.Mounts, 'SelectedMount', object()),
                                    (self.app.BlindSolver, 'IsAvailable', False)]:
            previous = getattr(owner, name)
            setattr(owner, name, value)
            with self.assertRaises(BridgeError):
                self.controller.start({})
            self.assertEqual(self.starts, 0)
            setattr(owner, name, previous)

    def test_extra_capture_busy_guard_refuses_start(self):
        busy = {'value': True}
        self.controller.extra_busy = lambda: busy['value']
        with self.assertRaises(BridgeError) as caught:
            self.controller.start({})
        self.assertEqual(caught.exception.code, 'busy')
        self.assertEqual(self.starts, 0)
        busy['value'] = False
        self.assertEqual(self.controller.start({})['state'], 'running')
        self.assertEqual(self.starts, 1)

    def test_arbitrary_parameters_rejected(self):
        with self.assertRaises(BridgeError):
            self.controller.start({'script': 'anything'})
        self.assertEqual(self.starts, 0)

    def test_nonfinite_coordinates_are_structured_failure(self):
        self.task.IsCompleted = True
        result = self.task.Result
        result.SolvedPosition.RightAscension = float('nan')
        result.Orientation = float('nan')
        output = serialize_result(result)
        self.assertFalse(output['success'])
        self.assertIsNone(output['position']['right_ascension_raw'])
        import json
        json.dumps(output, allow_nan=False)

    def test_faulted_task_reports_error_and_releases_cancellation_source(self):
        self.controller.start({})
        self.task.IsCompleted = self.task.IsFaulted = True
        self.task.Exception = NS(GetBaseException=lambda: NS(Message='solver failed'))
        result = self.controller.status({})
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['error'], 'solver failed')
        self.assertTrue(self.source.disposed)

    def test_status_is_idle_without_starting_native_work(self):
        self.assertEqual(self.controller.status({}), {'state': 'idle'})
        self.assertEqual(self.starts, 0)
        self.assertFalse(self.controller.has_active_snapshot())

    def test_native_timeout_cancellation_is_visible_while_task_is_pending(self):
        self.controller.start({})
        self.source.cancelled = True
        self.assertEqual(self.controller.status({})['state'], 'cancelling')
        self.assertFalse(self.source.disposed)

    def test_native_null_result_is_not_a_serialization_exception(self):
        result = serialize_result(None)
        self.assertFalse(result['success'])
        self.assertEqual(result['error_code'], 'no_result')
        self.assertIsNone(result['position'])

    def test_native_swallowed_cancellation_with_null_result(self):
        class NullTask(Task):
            @property
            def Result(self):
                return None
        self.task = NullTask()
        self.controller.starter = lambda solver: (self.task, self.source)
        started = self.controller.start({})
        self.controller.cancel({'job_id': started['job_id']})
        self.task.IsCompleted = True
        result = self.controller.status({})
        self.assertEqual(result['state'], 'cancelled')
        self.assertIsNone(result['error'])
        self.assertTrue(self.source.disposed)
