from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
from typing import Any

import ee

from app.models import BoundaryQuery, DemQuery, ExportPlan, ImageryQuery


GAUL_LEVEL_CONFIG = {
    0: {
        "asset": "FAO/GAUL/2015/level0",
        "name_field": "ADM0_NAME",
        "country_field": "ADM0_NAME",
    },
    1: {
        "asset": "FAO/GAUL/2015/level1",
        "name_field": "ADM1_NAME",
        "country_field": "ADM0_NAME",
    },
    2: {
        "asset": "FAO/GAUL/2015/level2",
        "name_field": "ADM2_NAME",
        "country_field": "ADM0_NAME",
    },
}


@dataclass(slots=True)
class CoreRequestLogic:
    """Review-only snapshot of core request handling logic.

    This file centralizes the core data-request logic for professional review.
    It mirrors runtime behavior used by app.services.ee_client and
    app.services.download_manager.
    """

    _china_province_names: list[str] | None = None

    def ensure_initialized(self) -> None:
        try:
            ee.Initialize()
        except Exception:
            ee.Authenticate()
            ee.Initialize()

    def search_boundaries(self, query: BoundaryQuery) -> ee.FeatureCollection:
        if query.dataset != "FAO/GAUL":
            raise ValueError(f"Unsupported boundary dataset: {query.dataset}")

        level = query.admin_level if query.admin_level is not None else 2
        level_meta = GAUL_LEVEL_CONFIG.get(level)
        if not level_meta:
            raise ValueError("FAO/GAUL supports only admin level 0/1/2")

        fc = ee.FeatureCollection(level_meta["asset"])
        country_name = query.country or "China"
        fc = fc.filter(ee.Filter.eq(level_meta["country_field"], country_name))

        if query.province and level >= 2:
            province_name = self._resolve_province_name(query.province) or query.province
            fc = fc.filter(ee.Filter.eq("ADM1_NAME", province_name))

        if query.name:
            fc = fc.filter(ee.Filter.stringContains(level_meta["name_field"], query.name))

        return fc

    def list_cities_for_province(self, province_name: str, country_name: str = "China") -> list[str]:
        resolved = self._resolve_province_name(province_name) or province_name
        fc = (
            ee.FeatureCollection("FAO/GAUL/2015/level2")
            .filter(ee.Filter.eq("ADM0_NAME", country_name))
            .filter(ee.Filter.eq("ADM1_NAME", resolved))
        )
        names = fc.aggregate_array("ADM2_NAME").getInfo() or []
        if not names:
            fc = (
                ee.FeatureCollection("FAO/GAUL/2015/level2")
                .filter(ee.Filter.eq("ADM0_NAME", country_name))
                .filter(ee.Filter.stringContains("ADM1_NAME", province_name.split()[0]))
            )
            names = fc.aggregate_array("ADM2_NAME").getInfo() or []

        filtered = []
        for name in names:
            if not name:
                continue
            text = str(name).strip()
            if text.lower() in {"name unknown", "unknown"}:
                continue
            filtered.append(text)
        return sorted(set(filtered))

    def build_dem(self, query: DemQuery) -> ee.Image:
        if query.dataset not in {
            "NASA/NASADEM_HGT/001",
            "USGS/SRTMGL1_003",
            "JAXA/ALOS/AW3D30/V3_2",
            "JAXA/ALOS/AW3D30/V4_1",
        }:
            raise ValueError(f"Unsupported DEM dataset: {query.dataset}")

        if query.dataset == "NASA/NASADEM_HGT/001":
            image = ee.Image(query.dataset).select("elevation")
        elif query.dataset == "USGS/SRTMGL1_003":
            image = ee.Image(query.dataset).select("elevation")
        else:
            image = ee.ImageCollection(query.dataset).select("DSM").median()

        return image.clip(query.region_geometry)

    def build_catalog_image(
        self,
        dataset_key: str,
        region_geometry: Any,
        start_date: str,
        end_date: str,
        cloud_pct: float = 20.0,
        selected_bands: list[str] | None = None,
        index_name: str | None = None,
    ) -> ee.Image:
        index_pair = self._index_band_pair(dataset_key, index_name)
        bands_for_build = selected_bands or None
        if index_pair:
            bands_for_build = list(dict.fromkeys([*index_pair, *(selected_bands or [])]))

        if dataset_key == "landsat_c2_l2":
            image = self._build_landsat_c2(region_geometry, start_date, end_date, cloud_pct, bands_for_build)
            return self._apply_index_if_needed(image, index_name, index_pair)
        if dataset_key == "sentinel2_sr":
            q = ImageryQuery(
                sensor="COPERNICUS/S2_SR_HARMONIZED",
                region_geometry=region_geometry,
                start_date=date.fromisoformat(start_date),
                end_date=date.fromisoformat(end_date),
                cloud_pct=cloud_pct,
                bands=bands_for_build or ["B2", "B3", "B4", "B8"],
                composite="median",
            )
            image = self._build_sentinel2(q)
            return self._apply_index_if_needed(image, index_name, index_pair)
        if dataset_key == "modis_reflectance":
            modis_bands = bands_for_build or ["sur_refl_b01", "sur_refl_b02", "sur_refl_b03"]
            col = (
                ee.ImageCollection("MODIS/061/MOD09GA")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .select(modis_bands)
            )
            image = col.median().clip(region_geometry)
            return self._apply_index_if_needed(image, index_name, index_pair)
        if dataset_key == "sentinel1_grd":
            s1_bands = selected_bands or ["VV", "VH"]
            col = (
                ee.ImageCollection("COPERNICUS/S1_GRD")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .filter(ee.Filter.eq("instrumentMode", "IW"))
                .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
                .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH"))
                .select(s1_bands)
            )
            return col.median().clip(region_geometry)
        if dataset_key == "esa_worldcover":
            return ee.ImageCollection("ESA/WorldCover/v200").first().select("Map").clip(region_geometry)
        if dataset_key == "dynamic_world":
            col = (
                ee.ImageCollection("GOOGLE/DYNAMICWORLD/V1")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .select("label")
            )
            return col.reduce(ee.Reducer.mode()).rename("label_mode").clip(region_geometry)
        if dataset_key == "chirps_precip":
            col = (
                ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .select("precipitation")
            )
            return col.sum().rename("precip_sum").clip(region_geometry)
        if dataset_key == "era5_temperature":
            col = (
                ee.ImageCollection("ECMWF/ERA5_LAND/DAILY_AGGR")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .select("temperature_2m")
            )
            return col.mean().rename("t2m_mean").clip(region_geometry)
        if dataset_key == "viirs_nightlight":
            col = (
                ee.ImageCollection("NOAA/VIIRS/DNB/MONTHLY_V1/VCMCFG")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .select("avg_rad")
            )
            return col.mean().rename("avg_rad_mean").clip(region_geometry)
        if dataset_key == "dmsp_ols_nightlight":
            col = ee.ImageCollection("NOAA/DMSP-OLS/NIGHTTIME_LIGHTS").filterBounds(region_geometry).select("stable_lights")
            return col.mean().rename("stable_lights_mean").clip(region_geometry)

        raise ValueError(f"Unsupported dataset key: {dataset_key}")

    @staticmethod
    def normalize_export_region(region: Any) -> Any:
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
    def sanitize_task_description(filename: str) -> str:
        sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", filename)
        sanitized = re.sub(r"_+", "_", sanitized).strip("_")
        if not sanitized:
            sanitized = "gee_export"
        return sanitized[:100]

    @staticmethod
    def build_direct_download_params(export_plan: ExportPlan, export_region: Any) -> dict[str, Any]:
        params: dict[str, Any] = {
            "name": export_plan.filename,
            "scale": export_plan.scale,
            "region": export_region,
            "format": export_plan.format,
        }
        if export_plan.epsg:
            params["crs"] = export_plan.epsg
        return params

    @staticmethod
    def build_drive_export_kwargs(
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
            "fileFormat": export_plan.format,
        }
        if export_plan.epsg:
            kwargs["crs"] = export_plan.epsg
        return kwargs

    def _resolve_province_name(self, province_name: str) -> str | None:
        names = self._get_china_province_names()
        if province_name in names:
            return province_name

        target = self._norm_admin_name(province_name)
        for candidate in names:
            cand_norm = self._norm_admin_name(candidate)
            if target == cand_norm:
                return candidate
            if target and cand_norm.startswith(target):
                return candidate
        return None

    def _get_china_province_names(self) -> list[str]:
        if self._china_province_names is not None:
            return self._china_province_names
        names = (
            ee.FeatureCollection("FAO/GAUL/2015/level1")
            .filter(ee.Filter.eq("ADM0_NAME", "China"))
            .aggregate_array("ADM1_NAME")
            .getInfo()
        ) or []
        self._china_province_names = sorted({str(name) for name in names if name})
        return self._china_province_names

    @staticmethod
    def _norm_admin_name(name: str) -> str:
        lowered = name.lower()
        for token in ["sheng", "shi", "zizhiqu", "zhuangzu", "huizu", "uygur", " ", "-", "_"]:
            lowered = lowered.replace(token, "")
        return lowered

    @staticmethod
    def _index_band_pair(dataset_key: str, index_name: str | None) -> tuple[str, str] | None:
        if not index_name:
            return None

        table: dict[str, dict[str, tuple[str, str]]] = {
            "landsat_c2_l2": {
                "NDVI": ("SR_B5", "SR_B4"),
                "NDWI": ("SR_B3", "SR_B5"),
                "MNDWI": ("SR_B3", "SR_B6"),
                "NBR": ("SR_B5", "SR_B7"),
            },
            "sentinel2_sr": {
                "NDVI": ("B8", "B4"),
                "NDWI": ("B3", "B8"),
                "MNDWI": ("B3", "B11"),
                "NBR": ("B8", "B12"),
            },
            "modis_reflectance": {
                "NDVI": ("sur_refl_b02", "sur_refl_b01"),
                "NDWI": ("sur_refl_b04", "sur_refl_b02"),
            },
        }
        return table.get(dataset_key, {}).get(index_name)

    @staticmethod
    def _apply_index_if_needed(image: ee.Image, index_name: str | None, pair: tuple[str, str] | None) -> ee.Image:
        if not index_name or not pair:
            return image
        return image.normalizedDifference([pair[0], pair[1]]).rename(index_name.lower())

    def _build_landsat_c2(
        self,
        region_geometry: Any,
        start_date: str,
        end_date: str,
        cloud_pct: float,
        selected_bands: list[str] | None = None,
    ) -> ee.Image:
        bands = selected_bands or ["SR_B2", "SR_B3", "SR_B4", "SR_B5"]
        landsat_8 = ee.ImageCollection("LANDSAT/LC08/C02/T1_L2")
        landsat_9 = ee.ImageCollection("LANDSAT/LC09/C02/T1_L2")
        col = (
            landsat_8.merge(landsat_9)
            .filterDate(start_date, end_date)
            .filterBounds(region_geometry)
            .filter(ee.Filter.lte("CLOUD_COVER", cloud_pct))
            .map(self._mask_landsat)
            .select(bands)
        )
        return col.median().clip(region_geometry)

    def _build_sentinel2(self, query: ImageryQuery) -> ee.Image:
        col = (
            ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
            .filterDate(query.start_date.isoformat(), query.end_date.isoformat())
            .filterBounds(query.region_geometry)
            .filter(ee.Filter.lte("CLOUDY_PIXEL_PERCENTAGE", query.cloud_pct))
            .map(self._mask_sentinel2)
        )

        if query.bands:
            col = col.select(query.bands)

        image = col.median() if query.composite == "median" else col.first()
        return image.clip(query.region_geometry)

    @staticmethod
    def _mask_sentinel2(image: ee.Image) -> ee.Image:
        qa = image.select("QA60")
        cloud_bit_mask = 1 << 10
        cirrus_bit_mask = 1 << 11
        mask = qa.bitwiseAnd(cloud_bit_mask).eq(0).And(qa.bitwiseAnd(cirrus_bit_mask).eq(0))
        return image.updateMask(mask).divide(10000)

    @staticmethod
    def _mask_landsat(image: ee.Image) -> ee.Image:
        qa = image.select("QA_PIXEL")
        cloud_shadow = 1 << 4
        clouds = 1 << 3
        mask = qa.bitwiseAnd(cloud_shadow).eq(0).And(qa.bitwiseAnd(clouds).eq(0))
        return image.updateMask(mask)

    @staticmethod
    def estimate_region_area_m2(region: Any) -> float:
        return float(ee.Geometry(region).area(1).getInfo())
