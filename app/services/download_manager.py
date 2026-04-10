from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Callable

import ee
import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.models import DataType, ExportPlan, ExportStrategy, RasterExportRequest, TaskPhase, TaskStatus
from app.services.drive_client import DriveClient, DriveTaskMeta


class DownloadManager:
    def __init__(self, drive_client: DriveClient, downloads_dir: Path, s_limit: int = 10 * 10**6) -> None:
        self._drive_client = drive_client
        self._downloads_dir = downloads_dir
        self._s_limit = s_limit

    def plan_export(self, request: RasterExportRequest) -> ExportPlan:
        estimated_bytes = self._estimate_bytes(request)
        strategy = ExportStrategy.DIRECT.value if estimated_bytes < self._s_limit else ExportStrategy.DRIVE.value
        return ExportPlan(
            strategy=strategy,
            estimated_bytes=estimated_bytes,
            filename=request.make_filename(),
            scale=request.scale,
            region=request.region,
            epsg=request.epsg,
        )

    def execute(
        self,
        image: ee.Image,
        export_plan: ExportPlan,
        drive_folder: str,
        on_status: Callable[[TaskStatus], None] | None = None,
    ) -> TaskStatus:
        task_id = f"task-{int(time.time())}"
        export_region = self._normalize_export_region(export_plan.region)

        def emit(phase: TaskPhase, message: str, progress: float, local_path: str | None = None) -> None:
            if on_status:
                on_status(
                    TaskStatus(
                        id=task_id,
                        phase=phase.value,
                        progress=progress,
                        message=message,
                        local_path=local_path,
                    )
                )

        if export_plan.strategy == ExportStrategy.DIRECT.value:
            emit(TaskPhase.RUNNING, "正在生成直链下载地址", 0.1)
            url = image.getDownloadURL(self._build_direct_download_params(export_plan, export_region))
            emit(TaskPhase.DOWNLOADING, "正在下载文件", 0.5)
            local_path = self._download_url(url, export_plan.filename)
            emit(TaskPhase.COMPLETED, "下载完成", 1.0, str(local_path))
            return TaskStatus(task_id, TaskPhase.COMPLETED.value, 1.0, "下载完成", str(local_path))

        emit(TaskPhase.RUNNING, "正在提交导出任务到 Google Drive", 0.2)
        task_description = self._sanitize_task_description(export_plan.filename)
        ee_task = ee.batch.Export.image.toDrive(**self._build_drive_export_kwargs(image, export_plan, export_region, drive_folder, task_description))
        ee_task.start()

        emit(TaskPhase.RUNNING, "导出任务已提交，正在轮询 Earth Engine 状态", 0.4)
        poll_started = time.time()
        last_heartbeat = poll_started
        while ee_task.active():
            time.sleep(5)
            now = time.time()
            if now - last_heartbeat >= 120:
                waited = int(now - poll_started)
                emit(TaskPhase.RUNNING, f"Earth Engine 导出仍在运行，已等待 {waited} 秒", 0.45)
                last_heartbeat = now

        state = ee_task.status().get("state", "UNKNOWN")
        if state != "COMPLETED":
            msg = ee_task.status().get("error_message", f"Earth Engine 导出失败: {state}")
            emit(TaskPhase.FAILED, msg, 1.0)
            return TaskStatus(task_id, TaskPhase.FAILED.value, 1.0, msg, None)

        emit(TaskPhase.DOWNLOADING, "Earth Engine 任务完成，正在从 Drive 拉取文件", 0.8)
        downloaded = self._drive_client.wait_and_download(
            DriveTaskMeta(file_name=f"{export_plan.filename}.tif", drive_folder=drive_folder),
            target_dir=self._downloads_dir,
        )
        emit(TaskPhase.COMPLETED, "Drive 文件下载完成", 1.0, str(downloaded))
        return TaskStatus(task_id, TaskPhase.COMPLETED.value, 1.0, "Drive 文件下载完成", str(downloaded))

    def _download_url(self, url: str, filename: str) -> Path:
        self._downloads_dir.mkdir(parents=True, exist_ok=True)
        target = self._downloads_dir / f"{filename}.zip"

        @retry(
            stop=stop_after_attempt(3),
            wait=wait_exponential(multiplier=1, max=10),
            retry=retry_if_exception_type(requests.RequestException),
            reraise=True,
        )
        def fetch_once() -> None:
            with requests.get(url, stream=True, timeout=120) as response:
                response.raise_for_status()
                with target.open("wb") as fh:
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            fh.write(chunk)

        fetch_once()

        return target

    @staticmethod
    def _estimate_bytes(request: RasterExportRequest) -> int:
        # Assume float32 raster (4 bytes per pixel).
        if request.region is None:
            raise ValueError("导出区域为空：request.region 不能为空。")

        try:
            area_m2 = ee.Geometry(request.region).area(1).getInfo() or 0
        except Exception as exc:
            raise ValueError(f"导出区域无效，无法估算大小: {exc}") from exc

        pixel_count = max(int(float(area_m2) / (request.scale**2)), 1)
        return int(pixel_count * max(request.bands, 1) * 4)

    @staticmethod
    def _normalize_export_region(region: Any) -> Any:
        if isinstance(region, dict):
            if "coordinates" in region:
                return region["coordinates"]
            geometry = region.get("geometry")
            if isinstance(geometry, dict) and "coordinates" in geometry:
                return geometry["coordinates"]

        if hasattr(region, "coordinates"):
            try:
                return region.coordinates().getInfo()
            except Exception:
                return region

        return region

    @staticmethod
    def _sanitize_task_description(filename: str) -> str:
        # Earth Engine task description allows only a small ASCII set and <=100 chars.
        sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", filename)
        sanitized = re.sub(r"_+", "_", sanitized).strip("_")
        if not sanitized:
            sanitized = "gee_export"
        return sanitized[:100]

    @staticmethod
    def _build_direct_download_params(export_plan: ExportPlan, export_region: Any) -> dict[str, Any]:
        params: dict[str, Any] = {
            "name": export_plan.filename,
            "scale": export_plan.scale,
            "region": export_region,
            "format": DownloadManager._map_direct_format(export_plan.format),
        }
        if export_plan.epsg:
            params["crs"] = export_plan.epsg
        return params

    @staticmethod
    def _build_drive_export_kwargs(
        image: ee.Image,
        export_plan: ExportPlan,
        export_region: Any,
        drive_folder: str,
        task_description: str,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "image": image,
            "description": task_description,
            "folder": drive_folder,
            "fileNamePrefix": export_plan.filename,
            "scale": export_plan.scale,
            "region": export_region,
            "maxPixels": 1_000_000_000_000,
            "fileFormat": DownloadManager._map_drive_file_format(export_plan.format),
        }
        if export_plan.epsg:
            kwargs["crs"] = export_plan.epsg
        return kwargs

    @staticmethod
    def _map_direct_format(export_format: str) -> str:
        # getDownloadURL(format=...) uses download-specific format keywords.
        mapping = {
            "GeoTIFF": "GEO_TIFF",
            "GeoTIFF-ZIP": "ZIPPED_GEO_TIFF",
            "NPY": "NPY",
        }
        return mapping.get(export_format, "GEO_TIFF")

    @staticmethod
    def _map_drive_file_format(export_format: str) -> str:
        # Export.image.toDrive(fileFormat=...) uses export task format keywords.
        mapping = {
            "GeoTIFF": "GeoTIFF",
            "GeoTIFF-ZIP": "GeoTIFF",
            "TFRecord": "TFRecord",
        }
        return mapping.get(export_format, "GeoTIFF")
