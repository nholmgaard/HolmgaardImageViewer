#!/usr/bin/env python3
"""HolmgaardImageViewer — entry point."""

import sys
from pathlib import Path

# Allow running directly from the project root
sys.path.insert(0, str(Path(__file__).parent))

from PySide6.QtWidgets import QApplication

from src.settings_manager import SettingsManager
from src.viewer_window import ViewerWindow


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("HolmgaardImageViewer")
    app.setOrganizationName("Holmgaard")

    settings = SettingsManager()
    window = ViewerWindow(settings)
    window.showFullScreen()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
