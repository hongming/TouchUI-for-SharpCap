"""Launcher-side USB touch display session tests."""
import os
import tempfile
import threading
import time
import unittest

import bridge.usb_link as usb_link
from bridge.usb_session import UsbTouchDisplaySession, default_store_path

try:
    import pty
    HAVE_PTY = True
except ImportError:          # Windows: no pty module; session loopback class is skipped
    HAVE_PTY = False


@unittest.skipUnless(HAVE_PTY, 'POSIX pty required')
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store_path = os.path.join(self.directory.name, 'usb_devices.json')
        self.master, self.slave = pty.openpty()
        self.master2, self.slave2 = pty.openpty()
        self.slave_path = os.ttyname(self.slave)
        self.session = UsbTouchDisplaySession(
            store_path=self.store_path, token_loader=lambda: 'token-0123456789abcdef',
            transport_factory=lambda path: usb_link.PosixSerialTransport(path, 115200))
        self.assertEqual(set(usb_link.DEVICE_ALLOWED_COMMANDS) - {'sky.annotation.targets'} <=
                         usb_link.CONTROL_ALLOWED_COMMANDS, True)

    def tearDown(self):
        self.session.stop()
        for fd in (self.master, self.slave, self.master2, self.slave2):
            try:
                os.close(fd)
            except OSError:
                pass
        self.directory.cleanup()

    def reader(self, master):
        decoder = usb_link.FrameDecoder()
        deadline = time.time() + 3.0
        while time.time() < deadline:
            import select
            ready, _, _ = select.select([master], [], [], 0.05)
            if ready:
                for payload in decoder.feed(os.read(master, 65536)):
                    return usb_link.parse_frame(payload)
        raise AssertionError('no frame')

    def test_start_pair_confirm_revoke(self):
        self.assertTrue(self.session.start(port=self.slave_path))
        self.assertTrue(self.session.running)
        self.assertEqual(self.session.port, self.slave_path)
        os.write(self.master, usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1,
            b'{"device_id":"p4-device-00000001","fw":"test"}'))
        frame_type, _seq, _flags, body = self.reader(self.master)
        self.assertEqual(frame_type, usb_link.FRAME_RESP)
        pending = self.session.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['device_id'], 'p4-device-00000001')
        self.assertTrue(self.session.confirm('p4-device-00000001', 'Scope screen'))
        frame_type, _seq, _flags, body = self.reader(self.master)
        self.assertEqual(frame_type, usb_link.FRAME_EVENT)
        self.assertIn(b'"paired"', body)
        self.assertIn('p4-device-00000001', self.session.paired())
        self.assertTrue(self.session.revoke('p4-device-00000001'))
        frame_type, _seq, _flags, body = self.reader(self.master)
        self.assertIn(b'"revoked"', body)
        self.assertEqual(self.session.paired(), {})

    def test_start_fails_without_token(self):
        session = UsbTouchDisplaySession(
            store_path=self.store_path, token_loader=lambda: (_ for _ in ()).throw(ValueError('no token')),
            transport_factory=lambda path: usb_link.PosixSerialTransport(path, 115200))
        self.assertFalse(session.start(port=self.slave_path))
        self.assertFalse(session.running)
        self.assertEqual(session.pending(), [])
        self.assertEqual(session.paired(), {})
        self.assertFalse(session.confirm('x'))

    def test_revoke_works_when_relay_stopped(self):
        store = usb_link.DeviceStore(self.store_path)
        store.add('p4-device-00000001', 'Scope', b'k' * 32)
        self.assertTrue(self.session.revoke('p4-device-00000001'))
        self.assertEqual(self.session.paired(), {})

    def test_default_store_path_uses_data_dir(self):
        old = os.environ.get('LOCALAPPDATA')
        os.environ['LOCALAPPDATA'] = self.directory.name
        try:
            self.assertTrue(default_store_path().startswith(self.directory.name))
            self.assertTrue(default_store_path().endswith('usb_devices.json'))
        finally:
            if old is None:
                del os.environ['LOCALAPPDATA']
            else:
                os.environ['LOCALAPPDATA'] = old


if __name__ == '__main__':
    unittest.main()
