"""Exercise a native timer on an isolated Python thread's main loop."""
import ctypes
import gc
import os
import sys
import threading
import time
import unittest
import weakref

try:
    from StringIO import StringIO
except ImportError:
    from io import StringIO

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "kits", "lwo_link", "layout"))
import operandi_pulse


def _pump(seconds):
    backend = operandi_pulse._backend
    if sys.platform == "darwin":
        run = backend._bind("CFRunLoopRunInMode", ctypes.c_int32,
                            ctypes.c_void_p, ctypes.c_double, ctypes.c_bool)
        run(backend.mode, seconds, False)
    else:
        from ctypes import wintypes as w

        user = ctypes.WinDLL("user32", use_last_error=True)
        bind = operandi_pulse._function
        peek = bind(user, "PeekMessageW", w.BOOL, ctypes.POINTER(w.MSG),
                    w.HWND, w.UINT, w.UINT, w.UINT)
        dispatch = bind(user, "DispatchMessageW", ctypes.c_ssize_t, ctypes.POINTER(w.MSG))
        msg = w.MSG()
        end = time.time() + seconds
        while time.time() < end:
            # Only this test process's timer messages. No windows are opened.
            if peek(ctypes.byref(msg), None, 0x113, 0x113, 1):
                dispatch(ctypes.byref(msg))
            else:
                time.sleep(.002)


@unittest.skipUnless(sys.platform in ("darwin", "win32"), "Native timer platform")
class PulseTests(unittest.TestCase):
    def test_repeats_on_the_main_thread_and_stops(self):
        current = threading.current_thread()
        calls = []

        def callback():
            calls.append(threading.current_thread())
            return len(calls) < 3

        pulse = operandi_pulse.start(callback, 10)
        self.addCleanup(pulse.stop)
        _pump(.35)
        self.assertEqual(calls, [current] * 3)
        self.assertFalse(operandi_pulse._backend.pulses)

    def test_keeps_active_callback_alive_and_releases_it_on_stop(self):
        callback = lambda: True
        ref = weakref.ref(callback)
        pulse = operandi_pulse.start(callback, 10)
        self.addCleanup(pulse.stop)
        del callback
        gc.collect()
        self.assertIsNotNone(ref())
        pulse.stop()
        pulse.stop()
        gc.collect()
        self.assertIsNone(ref())

    def test_stop_inside_callback_and_skip_nested_dispatch(self):
        calls = []
        other = operandi_pulse.start(lambda: calls.append("nested"), 1000)
        self.addCleanup(other.stop)

        def callback():
            calls.append("main")
            # Equivalent to a nested native modal loop dispatching a timer.
            backend = operandi_pulse._backend
            backend.dispatch(other._key, other._ready_at)
            pulse.stop()
            return True

        pulse = operandi_pulse.start(callback, 10)
        self.addCleanup(pulse.stop)
        _pump(.2)
        self.assertEqual(calls, ["main"])

    def test_refuses_background_start(self):
        errors = []

        def attempt():
            try:
                operandi_pulse.start(lambda: False)
            except RuntimeError as error:
                errors.append(str(error))

        worker = threading.Thread(target=attempt)
        worker.start()
        worker.join()
        self.assertEqual(len(errors), 1)

    def test_rejects_invalid_interval(self):
        with self.assertRaises(ValueError):
            operandi_pulse.start(lambda: False, 0)

    def test_releases_all_timers_on_shutdown(self):
        one = operandi_pulse.start(lambda: True, 10)
        two = operandi_pulse.start(lambda: True, 10)
        self.addCleanup(one.stop)
        self.addCleanup(two.stop)
        operandi_pulse._backend.shutdown()
        self.assertFalse(operandi_pulse._backend.pulses)
        self.assertIsNone(one._key)
        self.assertIsNone(two._key)

    @unittest.skipUnless(sys.platform == "win32", "Win32 message queue")
    def test_ignores_late_messages_and_reused_ids(self):
        calls = []
        pulse = operandi_pulse.start(lambda: calls.append("new"), 1000)
        self.addCleanup(pulse.stop)
        backend = operandi_pulse._backend
        backend.dispatch(pulse._key, (pulse._ready_at - 1) & 0xffffffff)
        self.assertEqual(calls, [])
        pulse.stop()
        backend.dispatch(987, 0)
        self.assertEqual(calls, [])

    def test_callback_error_stops_the_timer(self):
        def callback():
            raise ValueError("test callback failure")

        pulse = operandi_pulse.start(callback, 1000)
        self.addCleanup(pulse.stop)
        original = sys.stderr
        try:
            sys.stderr = StringIO()
            operandi_pulse._backend.dispatch(pulse._key, pulse._ready_at)
            self.assertIn("test callback failure", sys.stderr.getvalue())
        finally:
            sys.stderr = original
        self.assertIsNone(pulse._key)
