from __future__ import annotations

import pytest

from app.services.ee_client import EEClient


def test_resolve_requested_bands_with_index_only():
    client = EEClient()
    bands = client._resolve_requested_bands("sentinel2_sr", None, "NDVI")
    assert bands == ["B8", "B4"]


def test_resolve_requested_bands_union_keeps_selected_order():
    client = EEClient()
    bands = client._resolve_requested_bands("sentinel2_sr", ["B3", "B8"], "NDVI")
    assert bands == ["B3", "B8", "B4"]


def test_resolve_requested_bands_unsupported_index_raises():
    client = EEClient()
    with pytest.raises(ValueError, match="不支持指数"):
        client._resolve_requested_bands("sentinel1_grd", ["VV"], "NDVI")


def test_ensure_initialized_default_no_interactive(monkeypatch):
    called = {"auth": 0}

    def fake_initialize():
        raise RuntimeError("init failed")

    def fake_authenticate():
        called["auth"] += 1

    monkeypatch.setattr("app.services.ee_client.ee.Initialize", fake_initialize)
    monkeypatch.setattr("app.services.ee_client.ee.Authenticate", fake_authenticate)

    client = EEClient()
    with pytest.raises(RuntimeError, match="Earth Engine 初始化失败"):
        client.ensure_initialized()
    assert called["auth"] == 0
