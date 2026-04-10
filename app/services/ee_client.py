from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import tempfile
from typing import Any
import zipfile

import ee

from app.models import BoundaryQuery, DemQuery, ImageryQuery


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
class EEAccountInfo:
    initialized: bool
    project: str | None


class EEClient:
    def __init__(self) -> None:
        self._initialized = False
        self._china_province_names: list[str] | None = None

    def ensure_initialized(self, allow_interactive_auth: bool = False) -> EEAccountInfo:
        if self._initialized:
            return EEAccountInfo(True, self._safe_project())
        try:
            ee.Initialize()
        except Exception as exc:
            if allow_interactive_auth:
                ee.Authenticate()
                ee.Initialize()
            else:
                raise RuntimeError(
                    "Earth Engine 初始化失败。请先在本机完成凭证配置（如执行 ee.Authenticate() 并 ee.Initialize()），"
                    "或在调用时显式启用交互式认证。"
                ) from exc
        self._initialized = True
        return EEAccountInfo(True, self._safe_project())

    def _safe_project(self) -> str | None:
        try:
            return ee.data.getCloudApiUserProject()
        except Exception:
            return None

    def search_boundaries(self, query: BoundaryQuery) -> ee.FeatureCollection:
        if query.dataset != "FAO/GAUL":
            raise ValueError(f"Unsupported boundary dataset: {query.dataset}")

        level = query.admin_level if query.admin_level is not None else 2
        level_meta = GAUL_LEVEL_CONFIG.get(level)
        if not level_meta:
            raise ValueError("FAO/GAUL 仅支持行政层级 0/1/2")

        fc = ee.FeatureCollection(level_meta["asset"])
        country_name = query.country or "China"
        fc = fc.filter(ee.Filter.eq(level_meta["country_field"], country_name))

        if query.province and level in {1, 2}:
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
            # Fallback for imperfect province names.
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

    def download_boundary_geojson(self, fc: ee.FeatureCollection, target_path: Path, max_features: int = 5000) -> Path:
        limited_fc = fc.limit(max_features)
        payload = limited_fc.getInfo()

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target_path

    def download_boundary_shp(self, fc: ee.FeatureCollection, target_zip_path: Path, max_features: int = 5000) -> Path:
        try:
            import geopandas as gpd
            from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
        except ImportError as exc:
            raise RuntimeError("导出 SHP 需要 geopandas，请先安装依赖。") from exc

        with tempfile.TemporaryDirectory(prefix="ee-boundary-") as tmp:
            tmp_path = Path(tmp)
            geojson_path = tmp_path / "boundary.geojson"
            shp_stem = "boundary"
            shp_dir = tmp_path / "shp"
            shp_dir.mkdir(parents=True, exist_ok=True)

            self.download_boundary_geojson(fc, geojson_path, max_features=max_features)
            gdf = gpd.read_file(geojson_path)
            gdf["geometry"] = gdf.geometry.apply(
                lambda geom: self._to_polygonal_geometry(geom, Polygon, MultiPolygon, GeometryCollection)
            )
            gdf = gdf[gdf.geometry.notna()]
            if gdf.empty:
                raise RuntimeError("边界数据不包含可导出的面几何，无法生成 SHP。")
            gdf.to_file(shp_dir / f"{shp_stem}.shp", driver="ESRI Shapefile")

            target_zip_path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(target_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for part in shp_dir.glob(f"{shp_stem}.*"):
                    zf.write(part, arcname=part.name)

        return target_zip_path

    @staticmethod
    def _to_polygonal_geometry(geom: Any, polygon_cls: Any, multipolygon_cls: Any, geom_collection_cls: Any) -> Any:
        if geom is None or getattr(geom, "is_empty", False):
            return None

        if isinstance(geom, (polygon_cls, multipolygon_cls)):
            return geom

        if isinstance(geom, geom_collection_cls):
            polygon_parts: list[Any] = []
            for part in geom.geoms:
                normalized = EEClient._to_polygonal_geometry(part, polygon_cls, multipolygon_cls, geom_collection_cls)
                if normalized is None:
                    continue
                if isinstance(normalized, polygon_cls):
                    polygon_parts.append(normalized)
                elif isinstance(normalized, multipolygon_cls):
                    polygon_parts.extend(list(normalized.geoms))

            if not polygon_parts:
                return None
            if len(polygon_parts) == 1:
                return polygon_parts[0]
            return multipolygon_cls(polygon_parts)

        # Non-polygonal geometry types (Point/LineString, etc.) are not writable
        # to boundary shapefiles in this workflow.
        return None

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
            # AW3D30 is provided as an ImageCollection; build a single raster for export.
            col = ee.ImageCollection(query.dataset)
            self._validate_non_empty_collection(col, query.dataset, None, None, ["DSM"])
            self._validate_requested_bands(col, ["DSM"], query.dataset, None, None)
            image = col.select("DSM").median()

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
        bands_for_build = self._resolve_requested_bands(dataset_key, selected_bands, index_name)

        if dataset_key == "landsat_c2_l2":
            return self._build_landsat_c2(region_geometry, start_date, end_date, cloud_pct, bands_for_build)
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
            return self._build_sentinel2(q)
        if dataset_key == "modis_reflectance":
            modis_bands = bands_for_build or ["sur_refl_b01", "sur_refl_b02", "sur_refl_b03"]
            col = (
                ee.ImageCollection("MODIS/061/MOD09GA")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
            )
            self._validate_non_empty_collection(col, dataset_key, start_date, end_date, modis_bands)
            self._validate_requested_bands(col, modis_bands, dataset_key, start_date, end_date)
            image = col.select(modis_bands).median().clip(region_geometry)
            return image
        if dataset_key == "sentinel1_grd":
            s1_bands = bands_for_build or ["VV", "VH"]
            invalid = [band for band in s1_bands if band not in {"VV", "VH"}]
            if invalid:
                raise ValueError(f"dataset={dataset_key}: Sentinel-1 仅支持 VV/VH，收到非法波段={invalid}")
            col = (
                ee.ImageCollection("COPERNICUS/S1_GRD")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
                .filter(ee.Filter.eq("instrumentMode", "IW"))
            )
            for pol in s1_bands:
                col = col.filter(ee.Filter.listContains("transmitterReceiverPolarisation", pol))
            self._validate_non_empty_collection(col, dataset_key, start_date, end_date, s1_bands)
            self._validate_requested_bands(col, s1_bands, dataset_key, start_date, end_date)
            return col.select(s1_bands).median().clip(region_geometry)
        if dataset_key == "esa_worldcover":
            bands = bands_for_build or ["Map"]
            col = ee.ImageCollection("ESA/WorldCover/v200").filterBounds(region_geometry)
            self._validate_non_empty_collection(col, dataset_key, None, None, bands)
            self._validate_requested_bands(col, bands, dataset_key, None, None)
            return col.first().select(bands).clip(region_geometry)
        if dataset_key == "dynamic_world":
            bands = bands_for_build or ["label"]
            col = (
                ee.ImageCollection("GOOGLE/DYNAMICWORLD/V1")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
            )
            self._validate_non_empty_collection(col, dataset_key, start_date, end_date, bands)
            self._validate_requested_bands(col, bands, dataset_key, start_date, end_date)
            selected = col.select(bands)
            if bands == ["label"]:
                return selected.reduce(ee.Reducer.mode()).rename("label_mode").clip(region_geometry)
            return selected.median().clip(region_geometry)
        if dataset_key == "chirps_precip":
            bands = bands_for_build or ["precipitation"]
            col = (
                ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
            )
            self._validate_non_empty_collection(col, dataset_key, start_date, end_date, bands)
            self._validate_requested_bands(col, bands, dataset_key, start_date, end_date)
            selected = col.select(bands)
            if bands == ["precipitation"]:
                return selected.sum().rename("precip_sum").clip(region_geometry)
            return selected.mean().clip(region_geometry)
        if dataset_key == "era5_temperature":
            bands = bands_for_build or ["temperature_2m"]
            col = (
                ee.ImageCollection("ECMWF/ERA5_LAND/DAILY_AGGR")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
            )
            self._validate_non_empty_collection(col, dataset_key, start_date, end_date, bands)
            self._validate_requested_bands(col, bands, dataset_key, start_date, end_date)
            selected = col.select(bands)
            if bands == ["temperature_2m"]:
                # ERA5 `temperature_2m` is in Kelvin; convert to Celsius for clearer semantics.
                return selected.mean().subtract(273.15).rename("t2m_c_mean").clip(region_geometry)
            return selected.mean().clip(region_geometry)
        if dataset_key == "viirs_nightlight":
            bands = bands_for_build or ["avg_rad"]
            col = (
                ee.ImageCollection("NOAA/VIIRS/DNB/MONTHLY_V1/VCMCFG")
                .filterDate(start_date, end_date)
                .filterBounds(region_geometry)
            )
            self._validate_non_empty_collection(col, dataset_key, start_date, end_date, bands)
            self._validate_requested_bands(col, bands, dataset_key, start_date, end_date)
            selected = col.select(bands)
            if bands == ["avg_rad"]:
                return selected.mean().rename("avg_rad_mean").clip(region_geometry)
            return selected.mean().clip(region_geometry)
        if dataset_key == "dmsp_ols_nightlight":
            bands = bands_for_build or ["stable_lights"]
            col = ee.ImageCollection("NOAA/DMSP-OLS/NIGHTTIME_LIGHTS").filterBounds(region_geometry)
            self._validate_non_empty_collection(col, dataset_key, None, None, bands)
            self._validate_requested_bands(col, bands, dataset_key, None, None)
            selected = col.select(bands)
            if bands == ["stable_lights"]:
                return selected.mean().rename("stable_lights_mean").clip(region_geometry)
            return selected.mean().clip(region_geometry)

        raise ValueError(f"Unsupported dataset key: {dataset_key}")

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

    def _resolve_requested_bands(
        self,
        dataset_key: str,
        selected_bands: list[str] | None,
        index_name: str | None,
    ) -> list[str] | None:
        if not index_name and not selected_bands:
            return None

        merged: list[str] = list(selected_bands or [])
        if index_name:
            pair = self._index_band_pair(dataset_key, index_name)
            if not pair:
                raise ValueError(f"dataset={dataset_key}: 不支持指数 {index_name}")
            for band in pair:
                if band not in merged:
                    merged.append(band)

        deduped = list(dict.fromkeys(merged))
        return deduped or None

    @staticmethod
    def _validate_non_empty_collection(
        col: ee.ImageCollection,
        dataset_key: str,
        start_date: str | None,
        end_date: str | None,
        requested_bands: list[str] | None,
    ) -> None:
        size = col.size().getInfo()
        if int(size or 0) <= 0:
            raise ValueError(
                "no images found | "
                f"dataset={dataset_key} | time={start_date or 'na'}..{end_date or 'na'} | bands={requested_bands or 'default'}"
            )

    @staticmethod
    def _validate_requested_bands(
        col: ee.ImageCollection,
        requested_bands: list[str],
        dataset_key: str,
        start_date: str | None,
        end_date: str | None,
    ) -> None:
        if not requested_bands:
            return
        available = col.first().bandNames().getInfo() or []
        missing = [band for band in requested_bands if band not in available]
        if missing:
            raise ValueError(
                "missing requested bands | "
                f"dataset={dataset_key} | time={start_date or 'na'}..{end_date or 'na'} | requested={requested_bands} | "
                f"missing={missing} | available={available}"
            )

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
        )
        self._validate_non_empty_collection(col, "landsat_c2_l2", start_date, end_date, bands)
        self._validate_requested_bands(col, bands, "landsat_c2_l2", start_date, end_date)
        prepared = col.map(self._mask_landsat_c2_sr).select(bands)
        return prepared.median().clip(region_geometry)

    def build_imagery(self, query: ImageryQuery) -> ee.Image:
        if query.sensor == "COPERNICUS/S2_SR_HARMONIZED":
            return self._build_sentinel2(query)
        if query.sensor.startswith("LANDSAT"):
            return self._build_landsat(query)
        raise ValueError(f"Unsupported imagery sensor: {query.sensor}")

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

    def _build_landsat(self, query: ImageryQuery) -> ee.Image:
        # Keep legacy build_imagery path compatible with C2 L2 reflectance scaling.
        masker = self._mask_landsat_c2_sr if ("/C02/" in query.sensor and query.sensor.endswith("_L2")) else self._mask_landsat
        col = (
            ee.ImageCollection(query.sensor)
            .filterDate(query.start_date.isoformat(), query.end_date.isoformat())
            .filterBounds(query.region_geometry)
            .filter(ee.Filter.lte("CLOUD_COVER", query.cloud_pct))
            .map(masker)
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
    def _mask_landsat_c2_sr(image: ee.Image) -> ee.Image:
        qa = image.select("QA_PIXEL")
        cloud_shadow = 1 << 4
        clouds = 1 << 3
        mask = qa.bitwiseAnd(cloud_shadow).eq(0).And(qa.bitwiseAnd(clouds).eq(0))
        scaled_sr = image.select("SR_B.*").multiply(0.0000275).add(-0.2)
        return image.updateMask(mask).addBands(scaled_sr, overwrite=True)

    @staticmethod
    def estimate_region_area_m2(region: Any) -> float:
        area = ee.Geometry(region).area(1).getInfo()
        return float(area)
