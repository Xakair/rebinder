"""Terminal progress: a live bar for page reading and a spinner for steps that take a while.
Falls back to plain lines when stdout is not a terminal (logs, pipes)."""
import shutil
import sys
import threading
import time
from contextlib import contextmanager

TTY = sys.stdout.isatty()
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_lock = threading.Lock()


def _width():
    return shutil.get_terminal_size((100, 20)).columns - 1


def _line(text):
    """Overwrite the current terminal line."""
    with _lock:
        sys.stdout.write("\r" + text[:_width()].ljust(_width()))
        sys.stdout.flush()


def _clock(s):
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


@contextmanager
def step(label):
    """with step("Writing EPUB"): ...   ->   '⠹ Writing EPUB  0:03' while running, '✓ Writing EPUB  0:04' after."""
    t0 = time.time()
    stop = threading.Event()

    def spin():
        k = 0
        while not stop.wait(0.1):
            _line(f"{SPIN[k % len(SPIN)]} {label}  {_clock(time.time() - t0)}")
            k += 1
    th = threading.Thread(target=spin, daemon=True) if TTY else None
    if th:
        th.start()
    else:
        print(f"{label} ...", flush=True)
    ok = False
    try:
        yield
        ok = True
    finally:
        if th:
            stop.set()
            th.join()
            _line(f"{'✓' if ok else '✗'} {label}  {_clock(time.time() - t0)}")
            sys.stdout.write("\n")
        elif ok:
            print(f"  done in {_clock(time.time() - t0)}", flush=True)


class Bar:
    """Bar(n, "Reading pages"); bar.update(note="page 12"); bar.note("page 40: cut off"); bar.close()"""

    def __init__(self, total, label):
        self.total, self.label, self.done = total, label, 0
        self.t0 = time.time()
        self.last_print = -1
        self.extra = ""
        self._stop = threading.Event()
        if TTY:                                  # keep the clock ticking between updates
            self._th = threading.Thread(target=self._tick, daemon=True)
            self._th.start()
        self._draw()

    def _tick(self):
        while not self._stop.wait(0.5):
            self._draw()

    def _draw(self):
        el = time.time() - self.t0
        pct = self.done / self.total if self.total else 1
        rate = self.done / el if el > 0 and self.done else 0
        eta = _clock((self.total - self.done) / rate) if rate else "--:--"
        stats = f"{self.done}/{self.total} {pct * 100:3.0f}%  {_clock(el)} elapsed, {eta} left"
        if rate:
            stats += f"  {1 / rate:.1f}s/page"
        if TTY:
            room = max(10, min(30, _width() - len(self.label) - 70))     # fixed width: no jitter
            fill = int(room * pct)
            _line(f"{self.label}  {'█' * fill}{'░' * (room - fill)}  {stats}  {self.extra}")
        else:
            step = max(1, self.total // 20)          # a line every 5%
            if self.done == self.total or self.done // step != self.last_print // step:
                self.last_print = self.done
                print(f"  {self.label}: {stats}", flush=True)

    def update(self, n=1, note=""):
        self.done += n
        self.extra = note
        self._draw()

    def note(self, msg):
        """A message that stays on screen above the bar."""
        if TTY:
            with _lock:
                sys.stdout.write("\r" + " " * _width() + "\r" + msg + "\n")
            self._draw()
        else:
            print("  " + msg, flush=True)

    def close(self):
        self._stop.set()
        if TTY:
            self._th.join()
            self.extra = ""
            self._draw()
            sys.stdout.write("\n")
            sys.stdout.flush()
