from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from app.models import ExportPlan
from app.models import DataType, RasterExportRequest
from app.services.download_manager import DownloadManager


class DummyDriveClient:
    def wait_and_download(self, task_meta, target_dir):
        return Path(target_dir) / task_meta.file_name


class DummyImage:
    def __init__(self):
        self.last_params = None

    def getDownloadURL(self, params):
        self.last_params = params
        return "https://example.com/fake.zip"


def test_plan_export_uses_direct_under_limit(monkeypatch):
    req = RasterExportRequest(
        data_type=DataType.IMAGERY,
        dataset="COPERNICUS/S2_SR_HARMONIZED",
        region={"type": "Polygon", "coordinates": []},
        scale=10,
        bands=4,
        filename_prefix="imagery",
    )
    manager = DownloadManager(drive_client=DummyDriveClient(), downloads_dir=None, s_limit=1_000_000)  # type: ignore[arg-type]
    monkeypatch.setattr(manager, "_estimate_bytes", lambda _: 999_999)

    plan = manager.plan_export(req)
    assert plan.strategy == "direct"


def test_plan_export_uses_drive_over_limit(monkeypatch):
    req = RasterExportRequest(
        data_type=DataType.DEM,
        dataset="NASA/NASADEM_HGT/001",
        region={"type": "Polygon", "coordinates": []},
        scale=30,
        bands=1,
        filename_prefix="dem",
    )
    manager = DownloadManager(drive_client=DummyDriveClient(), downloads_dir=None, s_limit=1_000_000)  # type: ignore[arg-type]
    monkeypatch.setattr(manager, "_estimate_bytes", lambda _: 1_000_001)

    plan = manager.plan_export(req)
    assert plan.strategy == "drive"


def test_direct_download_params_omit_null_crs():
    plan = ExportPlan(
        strategy="direct",
        estimated_bytes=1,
        filename="demo",
        scale=10,
        region={"type": "Polygon", "coordinates": []},
        epsg=None,
    )

    params = DownloadManager._build_direct_download_params(plan, export_region=[[0, 0], [1, 0], [1, 1]])
    assert "crs" not in params


def test_drive_export_kwargs_include_crs_only_when_present():
    base_plan = ExportPlan(
        strategy="drive",
        estimated_bytes=1,
        filename="demo",
        scale=30,
        region={"type": "Polygon", "coordinates": []},
        epsg=None,
    )

    kwargs_no_crs = DownloadManager._build_drive_export_kwargs(
        image=object(),
        export_plan=base_plan,
        export_region=[[0, 0], [1, 0], [1, 1]],
        drive_folder="exports",
        task_description="demo_task",
    )
    assert "crs" not in kwargs_no_crs

    kwargs_with_crs = DownloadManager._build_drive_export_kwargs(
        image=object(),
        export_plan=replace(base_plan, epsg="EPSG:4326"),
        export_region=[[0, 0], [1, 0], [1, 1]],
        drive_folder="exports",
        task_description="demo_task",
    )
    assert kwargs_with_crs["crs"] == "EPSG:4326"


def test_execute_direct_omits_crs_when_epsg_is_none(monkeypatch, tmp_path):
    image = DummyImage()
    manager = DownloadManager(drive_client=DummyDriveClient(), downloads_dir=tmp_path)
    plan = ExportPlan(
        strategy="direct",
        estimated_bytes=1,
        filename="demo",
        scale=10,
        region={"type": "Polygon", "coordinates": []},
        epsg=None,
    )

    monkeypatch.setattr(manager, "_download_url", lambda url, filename: tmp_path / f"{filename}.zip")
    status = manager.execute(image=image, export_plan=plan, drive_folder="exports")

    assert status.phase == "completed"
    assert image.last_params is not None
    assert "crs" not in image.last_params


def test_execute_drive_omits_crs_when_epsg_is_none(monkeypatch, tmp_path):
    captured = {}

    class FakeTask:
        def start(self):
            return None

        def active(self):
            return False

        def status(self):
            return {"state": "COMPLETED"}

    class FakeEE:
        class batch:
            class Export:
                class image:
                    @staticmethod
                    def toDrive(**kwargs):
                        captured.update(kwargs)
                        return FakeTask()

    import app.services.download_manager as dm_module

    monkeypatch.setattr(dm_module, "ee", FakeEE)
    manager = DownloadManager(drive_client=DummyDriveClient(), downloads_dir=tmp_path)
    plan = ExportPlan(
        strategy="drive",
        estimated_bytes=2,
        filename="中国_landcover_demo",
        scale=10,
        region={"type": "Polygon", "coordinates": []},
        epsg=None,
    )

    status = manager.execute(image=object(), export_plan=plan, drive_folder="exports")
    assert status.phase == "completed"
    assert "crs" not in captured
    assert captured["description"] != plan.filename


def test_export_format_mapping_for_direct_and_drive():
    assert DownloadManager._map_direct_format("GeoTIFF") == "GEO_TIFF"
    assert DownloadManager._map_direct_format("GeoTIFF-ZIP") == "ZIPPED_GEO_TIFF"
    assert DownloadManager._map_drive_file_format("GeoTIFF") == "GeoTIFF"
    assert DownloadManager._map_drive_file_format("GeoTIFF-ZIP") == "GeoTIFF"


def test_sanitize_task_description_strict_charset():
    raw = "中国:task,desc.with;chars and spaces"
    sanitized = DownloadManager._sanitize_task_description(raw)
    assert all(ch.isalnum() or ch in "_-" for ch in sanitized)


def test_estimate_bytes_requires_region():
    req = RasterExportRequest(
        data_type=DataType.IMAGERY,
        dataset="sentinel2_sr",
        region=None,
        scale=10,
        bands=4,
        filename_prefix="demo",
    )
    try:
        DownloadManager._estimate_bytes(req)
    except ValueError as exc:
        assert "导出区域为空" in str(exc)
    else:
        raise AssertionError("Expected ValueError for missing region")
