"""Small reusable QObject worker for blocking core operations."""

from __future__ import annotations

from collections.abc import Callable
import logging

from PySide6.QtCore import QObject, Signal, Slot


class TaskWorker(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(
        self,
        task: Callable[[], object],
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        super().__init__()
        self._task = task
        self._logger = logger or logging.getLogger(__name__)

    @Slot()
    def run(self) -> None:
        try:
            result = self._task()
        except Exception as exc:  # The core layer already provides safe messages.
            self._logger.exception("Background task failed")
            self.failed.emit(str(exc) or exc.__class__.__name__)
        else:
            self.succeeded.emit(result)
        finally:
            self.finished.emit()
