from __future__ import annotations

import argparse
import json
import random
import time
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.models import DataType, RasterExportRequest
from app.services.download_manager import DownloadManager
from app.services.ee_client import EEClient


DATASET_KEYS = [
    "landsat_c2_l2",
    "sentinel2_sr",
    "modis_reflectance",
    "sentinel1_grd",
    "esa_worldcover",
    "dynamic_world",
    "chirps_precip",
    "era5_temperature",
    "viirs_nightlight",
    "dmsp_ols_nightlight",
]

# Small and stable regions in China for smoke tests.
REGIONS = [
    {
        "name": "beijing",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[115.7, 39.4], [117.4, 39.4], [117.4, 41.1], [115.7, 41.1], [115.7, 39.4]]],
        },
    },
    {
        "name": "yangtze_delta",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[118.0, 29.0], [123.0, 29.0], [123.0, 33.5], [118.0, 33.5], [118.0, 29.0]]],
        },
    },
    {
        "name": "greater_bay",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[111.8, 21.5], [115.5, 21.5], [115.5, 24.8], [111.8, 24.8], [111.8, 21.5]]],
        },
    },
]


@dataclass(slots=True)
class TaskCase:
    index: int
    dataset_key: str
    region_name: str
    start_date: str
    end_date: str
    cloud_pct: float
    scale: int


class DummyDriveClient:
    pass


def _run_with_retries(fn, retries: int = 3, delay_sec: float = 1.0):
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return fn()
        except Exception as exc:  # pragma: no cover - runtime connectivity path
            last_error = exc
            if attempt == retries:
                break
            time.sleep(delay_sec * attempt)
    raise RuntimeError(str(last_error))


def random_case(index: int, rng: random.Random) -> TaskCase:
    dataset_key = rng.choice(DATASET_KEYS)
    region = rng.choice(REGIONS)
    end = date.today() - timedelta(days=rng.randint(0, 10))
    duration = rng.randint(7, 90)
    start = end - timedelta(days=duration)
    cloud = round(rng.uniform(5.0, 60.0), 1)
    scale = rng.choice([10, 20, 30, 100, 250, 500, 1000, 5500])
    return TaskCase(
        index=index,
        dataset_key=dataset_key,
        region_name=region["name"],
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        cloud_pct=cloud,
        scale=scale,
    )


def run_smoke(count: int, seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    ee_client = EEClient()

    manager = DownloadManager(
        drive_client=DummyDriveClient(),  # type: ignore[arg-type]
        downloads_dir=Path("downloads"),
    )

    results: list[dict[str, Any]] = []
    passed = 0
    init_failed = 0

    for i in range(1, count + 1):
        case = random_case(i, rng)
        region = next(r["geometry"] for r in REGIONS if r["name"] == case.region_name)
        row: dict[str, Any] = {"task": asdict(case)}

        try:
            _run_with_retries(ee_client.ensure_initialized, retries=3, delay_sec=1.0)
            image = _run_with_retries(
                lambda: ee_client.build_catalog_image(
                    dataset_key=case.dataset_key,
                    region_geometry=region,
                    start_date=case.start_date,
                    end_date=case.end_date,
                    cloud_pct=case.cloud_pct,
                    selected_bands=None,
                    index_name=None,
                ),
                retries=3,
                delay_sec=1.0,
            )
            bands = _run_with_retries(lambda: image.bandNames().getInfo(), retries=3, delay_sec=1.0)

            req = RasterExportRequest(
                data_type=DataType.IMAGERY,
                dataset=case.dataset_key,
                region=region,
                scale=case.scale,
                bands=max(len(bands), 1),
                filename_prefix="smoke",
                region_label=case.region_name,
                date_range_label=f"{case.start_date}_{case.end_date}",
                process_label="raw",
            )
            plan = manager.plan_export(req)

            # Validate request assembly for both paths.
            direct_params = DownloadManager._build_direct_download_params(plan, DownloadManager._normalize_export_region(plan.region))
            drive_params = DownloadManager._build_drive_export_kwargs(
                image=image,
                export_plan=plan,
                export_region=DownloadManager._normalize_export_region(plan.region),
                drive_folder="ee-desktop-exports",
                task_description=DownloadManager._sanitize_task_description(plan.filename),
            )

            row.update(
                {
                    "status": "OK",
                    "bands": bands,
                    "plan": {"strategy": plan.strategy, "estimated_bytes": plan.estimated_bytes, "filename": plan.filename},
                    "checks": {
                        "direct_has_crs": "crs" in direct_params,
                        "drive_has_crs": "crs" in drive_params,
                        "description_len": len(drive_params["description"]),
                    },
                }
            )
            passed += 1
        except Exception as exc:
            if "EE init failed" in str(exc) or "earthengine.googleapis.com" in str(exc):
                init_failed += 1
            row.update({"status": "FAIL", "error": str(exc)})

        results.append(row)

    return {
        "summary": {
            "total": count,
            "passed": passed,
            "failed": count - passed,
            "init_failed": init_failed,
            "seed": seed,
        },
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate random remote-sensing tasks and smoke test request flow.")
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--seed", type=int, default=20260410)
    args = parser.parse_args()

    report = run_smoke(args.count, args.seed)
    out_dir = Path("logs")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"random_task_smoke_{args.seed}.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(report["summary"], ensure_ascii=False))
    print(f"report_file={out_file}")

    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
