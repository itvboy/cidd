"""Console progress for a single synchronous worker attempt."""
from contextlib import contextmanager
import shutil
import sys
import threading
import time


@contextmanager
def contract_progress(index: int, total: int, contract_id: str, *,
                      attempt: int = 1, started: float | None = None,
                      stream=None, interval: float = 1.0):
    stream = sys.stdout if stream is None else stream
    started = time.perf_counter() if started is None else started
    state = 'GENERATING' if attempt == 1 else f'RETRYING (attempt {attempt})'
    prefix = f'[{index:02d}/{total:02d}] {state} {contract_id}'
    interactive = bool(getattr(stream, 'isatty', lambda: False)())
    stop = threading.Event()
    width = 0

    def render():
        nonlocal width
        suffix = f' | {time.perf_counter() - started:.1f}s'
        limit = max(1, shutil.get_terminal_size((100, 24)).columns - 1)
        line = prefix + suffix
        if len(line) > limit:
            line = (prefix[:max(0, limit-len(suffix)-1)] + '~' + suffix)[:limit]
        stream.write('\r' + line.ljust(min(max(width, len(line)), limit)))
        stream.flush()
        width = len(line)

    def tick():
        while not stop.wait(interval):
            render()

    thread = None
    try:
        if interactive:
            render()
            thread = threading.Thread(target=tick, daemon=True)
            thread.start()
        else:
            print(prefix, file=stream, flush=True)
        yield
    finally:
        stop.set()
        if thread is not None:
            thread.join()
        if interactive:
            stream.write('\r' + ' ' * width + '\r')
            stream.flush()
