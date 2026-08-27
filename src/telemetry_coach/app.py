"""Entry point: `python -m telemetry_coach.app` or the `telemetry-coach` script."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from telemetry_coach.ui.main_window import MainWindow

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DB_PATH = DATA_DIR / "telemetry.sqlite"
LAPS_DIR = DATA_DIR / "laps"


def main() -> None:
    app = QApplication(sys.argv)
    window = MainWindow(DB_PATH, LAPS_DIR)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
