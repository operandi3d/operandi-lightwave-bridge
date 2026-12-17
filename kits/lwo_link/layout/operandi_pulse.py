"""A small native main-loop timer for the Layout companion, Python 2.7 and 3.

Start and stop pulses on Layout's UI thread. The companion must stop its
pulse when the master is removed, before its host context is released.
"""
import atexit
import ctypes
import operator
import sys
import threading
import traceback


_backend = None
_MAX_INTERVAL_MS = 0x7fffffff
_WIN32_MIN_INTERVAL_MS = 10
_TICK_MASK = 0xffffffff
_GA_ROOTOWNER = 3
# GUI_INMOVESIZE | GUI_INMENUMODE | GUI_SYSTEMMENUMODE | GUI_POPUPMENUMODE
_GUI_BUSY = 0x1e


def _function(library, name, result, *args):
    fn = getattr(library, name)
    fn.restype = result
    fn.argtypes = args
    return fn


def preview_supported():
    """Check the running app bundle, independent of its installation path."""
    if sys.platform != "darwin":
        return False
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    pointer = ctypes.c_void_p
    bundle = _function(cf, "CFBundleGetMainBundle", pointer)()
    if not bundle:
        return False
    version = _function(cf, "CFBundleGetValueForInfoDictionaryKey", pointer, pointer, pointer)(
        bundle, pointer.in_dll(cf, "kCFBundleVersionKey"))
    if not version:
        return False
    as_string = _function(cf, "CFStringGetCString", ctypes.c_bool, pointer, ctypes.c_char_p,
                          ctypes.c_long, ctypes.c_uint32)
    buffer = ctypes.create_string_buffer(64)
    utf8 = 0x08000100
    return as_string(version, buffer, len(buffer), utf8) and buffer.value == b"2025.0.5"


class _Pulse(object):
    def __init__(self, backend, callback):
        self._backend = backend
        self._callback = callback
        self._key = None
        self._window = None
        self._ready_at = None

    def stop(self):
        """Stop future calls, including when invoked inside the callback."""
        if self._key is None:
            return
        self._backend.check_thread()
        self._backend.stop(self)


class _Backend(object):
    def __init__(self):
        self.pulses = {}
        self._dispatching = False

    def dispatch(self, key, timestamp=None):
        pulse = self.pulses.get(key)
        if pulse is None or self._dispatching or not self.ready(pulse, timestamp):
            return
        self._dispatching = True
        try:
            if not pulse._callback():
                pulse.stop()
        except BaseException:
            pulse.stop()
            traceback.print_exc()
        finally:
            self._dispatching = False

    def ready(self, pulse, timestamp):
        return True

    def stop(self, pulse):
        key = pulse._key
        self.cancel(key)
        del self.pulses[key]
        pulse._key = None
        pulse._callback = None

    def shutdown(self):
        for pulse in list(self.pulses.values()):
            pulse.stop()


class _MacLoop(_Backend):
    def __init__(self):
        super(_MacLoop, self).__init__()
        self.library = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        pointer, time, index = ctypes.c_void_p, ctypes.c_double, ctypes.c_long
        callback_type = ctypes.CFUNCTYPE(None, pointer, pointer)
        self._trampoline = callback_type(self._fire)
        bind = self._bind
        self.main = bind("CFRunLoopGetMain", pointer)()
        self.mode = pointer.in_dll(self.library, "kCFRunLoopDefaultMode")
        self._current = bind("CFRunLoopGetCurrent", pointer)
        self._now = bind("CFAbsoluteTimeGetCurrent", time)
        self._create = bind("CFRunLoopTimerCreate", pointer, pointer, time, time,
                            index, index, callback_type, pointer)
        self._add = bind("CFRunLoopAddTimer", None, pointer, pointer, pointer)
        self._invalidate = bind("CFRunLoopTimerInvalidate", None, pointer)
        self._release = bind("CFRelease", None, pointer)

    def _bind(self, name, result, *args):
        return _function(self.library, name, result, *args)

    def _fire(self, key, context):
        self.dispatch(key)

    def check_thread(self):
        if self._current() != self.main:
            raise RuntimeError("Use the timer on the Layout main thread")

    def add(self, pulse, interval_ms):
        seconds = interval_ms / 1000.0
        key = self._create(None, self._now() + seconds, seconds, 0, 0,
                           self._trampoline, None)
        if not key:
            raise RuntimeError("Cannot create the Layout run loop timer")
        self.pulses[key] = pulse
        pulse._key = key
        self._add(self.main, key, self.mode)

    def cancel(self, key):
        self._invalidate(key)
        self._release(key)


class _WinLoop(_Backend):
    def __init__(self):
        super(_WinLoop, self).__init__()
        from ctypes import wintypes as w

        class GuiThreadInfo(ctypes.Structure):
            _fields_ = [("size", w.DWORD), ("flags", w.DWORD),
                        ("active", w.HWND), ("focus", w.HWND), ("capture", w.HWND),
                        ("menu_owner", w.HWND), ("move_size", w.HWND), ("caret", w.HWND),
                        ("caret_rect", w.RECT)]

        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        pointer_size = ctypes.c_size_t
        callback_type = ctypes.WINFUNCTYPE(None, w.HWND, w.UINT, pointer_size, w.DWORD)
        # KillTimer can leave a queued WM_TIMER holding this address. Keep
        # one trampoline for the entire interpreter, including between pulses.
        self._trampoline = callback_type(self._fire)
        self._set_timer = _function(user, "SetTimer", pointer_size, w.HWND, pointer_size,
                                    w.UINT, callback_type)
        self._kill_timer = _function(user, "KillTimer", w.BOOL, w.HWND, pointer_size)
        self._active_window = _function(user, "GetActiveWindow", w.HWND)
        self._ancestor = _function(user, "GetAncestor", w.HWND, w.HWND, w.UINT)
        self._enabled = _function(user, "IsWindowEnabled", w.BOOL, w.HWND)
        self._gui_info = _function(user, "GetGUIThreadInfo", w.BOOL, w.DWORD,
                                   ctypes.POINTER(GuiThreadInfo))
        self._info = GuiThreadInfo()
        self._info.size = ctypes.sizeof(self._info)
        self._thread = _function(kernel, "GetCurrentThreadId", w.DWORD)
        self._ticks = _function(kernel, "GetTickCount", w.DWORD)
        self._owner = self._thread()

    def check_thread(self):
        if self._thread() != self._owner:
            raise RuntimeError("Use the timer on the Layout UI thread")

    def _fire(self, window, message, key, timestamp):
        self.dispatch(key, timestamp)

    def add(self, pulse, interval_ms):
        active = self._active_window()
        pulse._window = self._ancestor(active, _GA_ROOTOWNER) if active else None
        interval_ms = max(interval_ms, _WIN32_MIN_INTERVAL_MS)
        pulse._ready_at = (self._ticks() + interval_ms) & _TICK_MASK
        key = self._set_timer(None, 0, interval_ms, self._trampoline)
        if not key:
            raise ctypes.WinError(ctypes.get_last_error())
        self.pulses[key] = pulse
        pulse._key = key

    def ready(self, pulse, timestamp):
        # Ignore messages queued for a canceled timer whose ID was reused.
        if pulse._ready_at is not None:
            if ((timestamp - pulse._ready_at) & _TICK_MASK) > _MAX_INTERVAL_MS:
                return False
            pulse._ready_at = None
        ok = self._gui_info(self._owner, ctypes.byref(self._info))
        if ok:
            if self._info.flags & _GUI_BUSY:
                return False
            if pulse._window is None and self._info.active:
                pulse._window = self._ancestor(self._info.active, _GA_ROOTOWNER)
        return not pulse._window or bool(self._enabled(pulse._window))

    def cancel(self, key):
        # Even a failure to kill would dispatch only to an inactive key.
        self._kill_timer(None, key)


def start(callback, interval_ms=250):
    """Call callback periodically on the UI thread until it returns false."""
    global _backend
    if not callable(callback):
        raise TypeError("The timer callback must be callable")
    interval_ms = operator.index(interval_ms)
    if not 0 < interval_ms <= _MAX_INTERVAL_MS:
        raise ValueError("Choose a positive timer interval in milliseconds")
    if _backend is None:
        if sys.platform == "darwin":
            backend = _MacLoop()
        elif sys.platform == "win32":
            # Layout's master is invoked on the UI thread. Refuse a Python
            # worker thread as the initial owner even before it has a queue.
            current = threading.current_thread()
            if hasattr(threading, "main_thread"):
                is_main = current is threading.main_thread()
            else:
                is_main = isinstance(current, threading._MainThread)
            if not is_main:
                raise RuntimeError("Use the timer on the Layout UI thread")
            backend = _WinLoop()
        else:
            raise RuntimeError("The Layout timer is available on macOS and Windows")
        backend.check_thread()
        atexit.register(backend.shutdown)
        _backend = backend
    _backend.check_thread()
    pulse = _Pulse(_backend, callback)
    _backend.add(pulse, interval_ms)
    return pulse
