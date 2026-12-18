"""Serialize Operandi clients sharing the private Open Layout inbox."""
import errno
import os
import stat
from contextlib import contextmanager

from .lwo3 import LinkError

LOCK_NAME = "client.lock"
BUSY = "Another Operandi window is checking or updating Layout. Try again when it finishes"



def require_idle(host):
    """Read the host's generic idle modeling-session flag without yielding tools."""
    compatibility = "This Operandi build cannot verify tool readiness. Use a compatible host build before sending or updating Layout."
    if not callable(getattr(host, "query", None)):
        raise LinkError(compatibility)
    try:
        ready = host.query("operandi.tool.ready")
    except getattr(host, "CommandError", RuntimeError) as error:
        raise LinkError(compatibility) from error
    if ready is False:
        raise LinkError("Finish the active tool or selection before sending or updating Layout")
    if ready is not True:
        raise LinkError(compatibility)


def _acquire(fd):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def exclusive(inbox):
    """Hold the inbox lock until the operation finishes or the process exits."""
    path = os.path.join(inbox, LOCK_NAME)
    if os.path.islink(path):
        raise LinkError("The Open Layout inbox lock was redirected")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise LinkError("The Open Layout inbox lock must be a regular file")
        try:
            _acquire(fd)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                raise LinkError(BUSY) from error
            raise
        yield
    finally:
        # Keep one inode for all clients. Unlinking it would let a second
        # process open a different file while the first still holds its lock.
        os.close(fd)
