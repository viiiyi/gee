from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import build_config, get_app_support_dir
from app.services.download_manager import DownloadManager
from app.services.drive_client import DriveClient
from app.services.ee_client import EEClient
from app.ui.main_window import MainWindow


def main() -> int:
    config = build_config()
    app_support_dir = get_app_support_dir(config.app_name)
    drive_client_secret = app_support_dir / config.drive_client_secret_file

    ee_client = EEClient()
    drive_client = DriveClient(app_support_dir=app_support_dir, client_secret_path=drive_client_secret)
    download_manager = DownloadManager(
        drive_client=drive_client,
        downloads_dir=config.downloads_dir,
        s_limit=config.direct_download_limit,
    )

    app = QApplication(sys.argv)
    app.setApplicationName(config.app_name)

    window = MainWindow(config=config, ee_client=ee_client, download_manager=download_manager)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
