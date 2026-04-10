from __future__ import annotations

import io
import time
from dataclasses import dataclass
from pathlib import Path

@dataclass(slots=True)
class DriveTaskMeta:
    file_name: str
    drive_folder: str
    poll_interval_sec: int = 5
    timeout_sec: int = 900


class DriveClient:
    SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

    def __init__(self, app_support_dir: Path, client_secret_path: Path) -> None:
        self._app_support_dir = app_support_dir
        self._token_path = app_support_dir / "drive_token.json"
        self._client_secret_path = client_secret_path
        self._service = None

    def ensure_authorized(self) -> None:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        creds = None
        if self._token_path.exists():
            creds = Credentials.from_authorized_user_file(str(self._token_path), self.SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not self._client_secret_path.exists():
                    raise FileNotFoundError(
                        f"Drive client secret not found at {self._client_secret_path}. "
                        "Place OAuth desktop credentials JSON in this path."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(str(self._client_secret_path), self.SCOPES)
                creds = flow.run_local_server(port=0)
            self._token_path.write_text(creds.to_json())

        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)

    def wait_and_download(self, task_meta: DriveTaskMeta, target_dir: Path) -> Path:
        self.ensure_authorized()
        assert self._service is not None

        start = time.time()
        while True:
            file_id = self._find_file_id(task_meta.file_name, task_meta.drive_folder)
            if file_id:
                return self._download_file(file_id, task_meta.file_name, target_dir)

            if (time.time() - start) > task_meta.timeout_sec:
                raise TimeoutError(f"Timed out waiting for Drive file: {task_meta.file_name}")
            time.sleep(task_meta.poll_interval_sec)

    def _find_file_id(self, file_name: str, folder_name: str) -> str | None:
        assert self._service is not None

        folder_query = (
            f"mimeType = 'application/vnd.google-apps.folder' and name = '{folder_name}' and trashed = false"
        )
        folder_resp = self._service.files().list(q=folder_query, fields="files(id,name)", pageSize=1).execute()
        folders = folder_resp.get("files", [])
        folder_id = folders[0]["id"] if folders else None

        if folder_id:
            query = f"name = '{file_name}' and '{folder_id}' in parents and trashed = false"
        else:
            query = f"name = '{file_name}' and trashed = false"

        file_resp = self._service.files().list(q=query, fields="files(id,name)", pageSize=1).execute()
        files = file_resp.get("files", [])
        return files[0]["id"] if files else None

    def _download_file(self, file_id: str, file_name: str, target_dir: Path) -> Path:
        from googleapiclient.http import MediaIoBaseDownload

        assert self._service is not None
        target_dir.mkdir(parents=True, exist_ok=True)

        request = self._service.files().get_media(fileId=file_id)
        target_path = target_dir / file_name

        with target_path.open("wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()

        return target_path
