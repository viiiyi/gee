from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
import re
from typing import Any, Literal


class DataType(str, Enum):
    BOUNDARY = "boundary"
    DEM = "dem"
    IMAGERY = "imagery"


class ExportStrategy(str, Enum):
    DIRECT = "direct"
    DRIVE = "drive"


class TaskPhase(str, Enum):
    IDLE = "idle"
    AUTHENTICATING = "authenticating"
    BUILDING = "building"
    RUNNING = "running"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(slots=True)
class AppConfig:
    app_name: str = "EE Desktop"
    downloads_dir: Path = Path.cwd() / "downloads"
    drive_folder: str = "ee-desktop-exports"
    default_dem: str = "NASA/NASADEM_HGT/001"
    default_sensor: str = "COPERNICUS/S2_SR_HARMONIZED"
    direct_download_limit: int = 10 * 10**6
    drive_token_file: str = "drive_token.json"
    drive_client_secret_file: str = "drive_client_secret.json"


@dataclass(slots=True)
class BoundaryQuery:
    dataset: str
    name: str
    country: str | None = None
    admin_level: int | None = None
    province: str | None = None


@dataclass(slots=True)
class DemQuery:
    dataset: str
    region_geometry: Any
    scale: int = 30


@dataclass(slots=True)
class ImageryQuery:
    sensor: str
    region_geometry: Any
    start_date: date
    end_date: date
    cloud_pct: float = 20.0
    bands: list[str] = field(default_factory=list)
    composite: str = "median"


@dataclass(slots=True)
class ExportPlan:
    strategy: Literal["direct", "drive"]
    estimated_bytes: int
    filename: str
    scale: int
    region: Any
    format: str = "GeoTIFF"
    epsg: str | None = None


@dataclass(slots=True)
class TaskStatus:
    id: str
    phase: str
    progress: float
    message: str
    local_path: str | None = None


@dataclass(slots=True)
class RasterExportRequest:
    data_type: DataType
    dataset: str
    region: Any
    scale: int
    bands: int
    filename_prefix: str
    epsg: str | None = None
    region_label: str | None = None
    date_range_label: str | None = None
    process_label: str | None = None

    def make_filename(self) -> str:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        parts = [
            self.filename_prefix,
            self.dataset,
            self.region_label or "region",
            self.date_range_label or "timerange",
            self.process_label or "raw",
            f"s{self.scale}m",
            f"b{self.bands}",
            stamp,
        ]
        cleaned = [self._sanitize_part(part) for part in parts if part]
        filename = "-".join([part for part in cleaned if part])
        return filename[:220]

    @staticmethod
    def _sanitize_part(value: str) -> str:
        normalized = value.replace("/", "_").replace(" ", "_")
        normalized = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "", normalized)
        normalized = re.sub(r"_+", "_", normalized).strip("_-")
        return normalized or "x"
