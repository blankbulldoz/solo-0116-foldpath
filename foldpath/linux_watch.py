import ctypes
import errno
import os
import select
import sys

from .kernel_events import WATCH_MASK, unpack

class LinuxWatch:
    def __init__(self):
        if sys.platform != 'linux':
            raise RuntimeError('目录通知须在 Linux 上运行')
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        self.fd = self.checked(self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC))

    @staticmethod
    def checked(result):
        if result < 0:
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number))
        return result

    def add(self, directory_fd):
        return self.checked(self.libc.inotify_add_watch(self.fd, f'/proc/self/fd/{directory_fd}'.encode(), WATCH_MASK))

    def remove(self, watch):
        try:
            self.checked(self.libc.inotify_rm_watch(self.fd, watch))
        except OSError as error:
            if error.errno != errno.EINVAL:
                raise

    def readable(self, timeout):
        poll = select.poll()
        poll.register(self.fd, select.POLLIN)
        return bool(poll.poll(round(timeout * 1000)))

    def receive(self):
        try:
            block = os.read(self.fd, 16 * 1024)
        except BlockingIOError:
            return ()
        return tuple(unpack(block))

    def close(self):
        os.close(self.fd)
