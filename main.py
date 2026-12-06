#!/usr/bin/env python3
"""WiFi Lab application entry point."""

from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
from types import TracebackType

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


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(list(argv if argv is not None else sys.argv[1:]))
    logger = configure_logging()

    if sys.version_info < (3, 10):
        version = ".".join(str(part) for part in sys.version_info[:3])
        message = (
            f"WiFi Lab needs Python 3.10 or newer (found {version}). "
            "See the portable Python setup in README.md, then run ./launch.sh."
        )
        logger.error(message)
        print(message, file=sys.stderr)
        return 2

    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        message = "Tkinter is required. On Kali, run: sudo apt install python3-tk"
        logger.error(message)
        print(message, file=sys.stderr)
        return 2

    from core.configuration import ConfigurationError, load_config
    from core.lab_controller import LabControllerError
    from gui.main_window import MainWindow

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        logger.exception("Could not open the desktop window")
        print(f"Could not open WiFi Lab from this session: {exc}", file=sys.stderr)
        return 2
    root.withdraw()

    try:
        config = load_config(arguments.config)
        window = MainWindow(root, config, assets=PROJECT_ROOT / "assets", logger=logger)
    except (ConfigurationError, LabControllerError) as exc:
        logger.exception("Application configuration failed")
        messagebox.showerror("WiFi Lab configuration error", str(exc), parent=root)
        root.destroy()
        return 2

    def report_unhandled(
        exception_type: type[BaseException],
        exception: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        logger.critical(
            "Unhandled exception", exc_info=(exception_type, exception, traceback)
        )
        messagebox.showerror(
            "WiFi Lab error",
            "An unexpected error occurred. Details were written to logs/application.log.",
            parent=root,
        )

    window.root.report_callback_exception = report_unhandled
    window.root.deiconify()
    logger.info("WiFi Lab started")
    window.root.mainloop()
    logger.info("WiFi Lab stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
