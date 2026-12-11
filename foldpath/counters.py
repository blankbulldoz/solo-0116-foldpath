from dataclasses import dataclass
from pathlib import Path
import os
import resource

@dataclass
class Counters:
    reads: int = 0
    notices: int = 0
    overflows: int = 0
    failure: str | None = None


def process(watch_fd):
    data = Path(f'/proc/self/fdinfo/{watch_fd}').read_text()
    stat = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return {'pid': os.getpid(), 'start_ticks': int(stat[19]), 'watch_fd': watch_fd,
            'open_fds': len(os.listdir('/proc/self/fd')) - 1,
            'kernel_watches': sum(line.startswith('inotify wd:') for line in data.splitlines()),
            'cpu_ms': round((usage.ru_utime + usage.ru_stime) * 1000, 2), 'peak_kib': usage.ru_maxrss}
