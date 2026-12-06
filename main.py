#!/usr/bin/env python3
"""WiFi Lab application entry point."""

from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
from types import TracebackType

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from core.configuration import ConfigurationError, load_config
from core.lab_controller import LabControllerError
from gui.main_window import MainWindow


PROJECT_ROOT = Path(__file__).resolve().parent


def configure_logging() -> logging.Logger:
    log_directory = PROJECT_ROOT / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_directory / "application.log",
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    return logging.getLogger("wifi_lab")


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WiFi Lab school demonstration")
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config.json",
        help="path to the JSON configuration file",
    )
    return parser.parse_args(argv)


def load_stylesheet(path: Path, logger: logging.Logger) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not load stylesheet %s: %s", path, exc)
        return ""


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(list(argv if argv is not None else sys.argv[1:]))
    logger = configure_logging()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("WiFi Lab")
    app.setOrganizationName("WiFi Lab")
    icon_path = PROJECT_ROOT / "assets" / "icon.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyleSheet(load_stylesheet(PROJECT_ROOT / "assets" / "style.qss", logger))

    try:
        config = load_config(arguments.config)
        window = MainWindow(
            config,
            asset_directory=PROJECT_ROOT / "assets",
            logger=logger,
        )
    except (ConfigurationError, LabControllerError) as exc:
        logger.exception("Application configuration failed")
        QMessageBox.critical(None, "WiFi Lab configuration error", str(exc))
        return 2

    def report_unhandled(
        exception_type: type[BaseException],
        exception: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        logger.critical(
            "Unhandled exception", exc_info=(exception_type, exception, traceback)
        )
        QMessageBox.critical(
            window,
            "WiFi Lab error",
            "An unexpected error occurred. Details were written to logs/application.log.",
        )

    sys.excepthook = report_unhandled
    window.show()
    logger.info("WiFi Lab started")
    result = app.exec()
    logger.info("WiFi Lab stopped with code %d", result)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
