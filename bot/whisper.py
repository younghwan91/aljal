"""A speech model that exists only while audio is being worked on: loaded on first use, dropped after `idle` seconds."""
from __future__ import annotations

import gc
import threading
import time
from typing import Callable

IDLE_SECONDS = 600


class IdleModel:
    def __init__(self, loader: Callable[[], object], idle: float = IDLE_SECONDS,
                 clock: Callable[[], float] = time.monotonic, timer: bool = True):
        self._loader = loader
        self._idle = idle
        self._clock = clock
        self._timer_on = timer
        self._lock = threading.RLock()
        self._model = None
        self._last = 0.0
        self._busy = 0
        self._timer: threading.Timer | None = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def use(self, fn: Callable[[object], object]):
        """Run fn(model), loading the model first when needed. Calls are serialized (one transcription at a time)."""
        with self._lock:
            if self._model is None:
                self._model = self._loader()
            self._busy += 1
            try:
                return fn(self._model)
            finally:
                self._busy -= 1
                self._last = self._clock()
                self._arm()

    def sweep(self) -> None:
        """Drop the model when it has been idle long enough (the timer calls this)."""
        with self._lock:
            if self._model is not None and not self._busy and self._clock() - self._last >= self._idle:
                self._model = None
                gc.collect()

    def _arm(self) -> None:
        if not self._timer_on:
            return
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(self._idle + 1, self.sweep)
        self._timer.daemon = True
        self._timer.start()
