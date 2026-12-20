"""Offline tests for the Earth-observation provider capability probes."""

from __future__ import annotations

import datetime as dt
import json

import httpx

from app.geospatial.probes import (
    ProviderSpec,
    probe_asset_access,
    probe_provider,
    safe_url,
)

NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.UTC)


def spec(root_url: str = "https://stac.example/v1", **overrides) -> ProviderSpec:
    values = {
        "provider_id": "test-provider",
        "display_name": "Test Provider",
        "role": "test",
        "root_url": root_url,
        "target_collections": ("test-collection",),
        "sample_collection": "test-collection",
        "preferred_assets": ("data",),
        "free_registration": True,
    }
    values.update(overrides)
    return ProviderSpec(**values)


def provider_handler(
    asset_href: str,
    asset_status: int,
    *,
    signing: bool = False,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1":
            return httpx.Response(
                200,
                json={"stac_version": "1.1.0", "conformsTo": ["https://api.stacspec.org/v1.0.0/core"]},
            )
        if path == "/v1/collections":
            return httpx.Response(
                200,
                json={
                    "collections": [{"id": "test-collection"}],
                    "numberMatched": 1,
                    "numberReturned": 1,
                },
            )
        if path == "/v1/collections/test-collection":
            return httpx.Response(
                200,
                json={
                    "id": "test-collection",
                    "title": "Test collection",
                    "license": "CC0-1.0",
                    "links": [{"rel": "license", "href": "https://example.test/license"}],
                    "summaries": {"gsd": [10, 60]},
                    "extent": {
                        "temporal": {"interval": [["2020-01-01T00:00:00Z", None]]},
                        "spatial": {"bbox": [[-180, -90, 180, 90]]},
                    },
                },
            )
        if path == "/v1/search" and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "numberMatched": 1,
                    "features": [
                        {
                            "id": "scene-1",
                            "properties": {
                                "datetime": "2026-12-10T10:00:00Z",
                                "eo:cloud_cover": 12.5,
                            },
                            "assets": {
                                "data": {
                                    "href": asset_href,
                                    "roles": ["data"],
                                }
                            },
                        }
                    ],
                },
            )
        if path == "/data/scene.tif":
            if request.url.params.get("sig") == "secret":
                return httpx.Response(
                    206,
                    headers={"content-range": "bytes 0-0/100", "content-type": "image/tiff"},
                )
            return httpx.Response(asset_status)
        if path == "/sign" and signing:
            return httpx.Response(200, json={"href": asset_href + "?sig=secret"})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def run_provider(transport: httpx.MockTransport, provider_spec: ProviderSpec):
    with httpx.Client(transport=transport) as client:
        return probe_provider(provider_spec, client, NOW)


def test_anonymous_range_read_passes_and_preserves_collection_capability():
    result = run_provider(provider_handler("https://data.example/data/scene.tif", 206), spec())

    assert result.status == "pass"
    assert result.collection_count == 1
    assert result.collections[0].license == "CC0-1.0"
    assert result.collections[0].gsd_min_m == 10
    assert result.search.item_id == "scene-1"
    assert result.search.cloud_cover_percent == 12.5
    assert result.asset_access.access == "anonymous_https"
    assert result.asset_access.range_request_supported is True


def test_public_signing_endpoint_is_anonymous_and_signed_secret_is_not_persisted():
    provider_spec = spec(signing_endpoint="https://stac.example/sign")
    result = run_provider(
        provider_handler("https://data.example/data/scene.tif", 409, signing=True),
        provider_spec,
    )

    assert result.status == "pass"
    assert result.asset_access.access == "anonymous_signed_https"
    assert result.asset_access.unsigned_probe.status_code == 409
    assert result.asset_access.signed_probe.status_code == 206
    serialized = json.dumps(result.model_dump(mode="json"))
    assert "sig=secret" not in serialized
    assert "secret" not in serialized


def test_auth_denied_asset_is_explicitly_gated_as_free_registration():
    result = run_provider(provider_handler("https://data.example/data/scene.tif", 401), spec())

    assert result.status == "warn"
    assert result.asset_access.access == "free_registration_required"
    assert any("access gate" in warning for warning in result.warnings)


def test_s3_only_asset_does_not_claim_public_access():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
        access = probe_asset_access(
            client,
            {"href": "s3://bucket/scene.tif", "roles": ["data"], "auth:refs": ["s3"]},
            spec(),
            "data",
        )

    assert access.access == "s3_credentials_required"
    assert access.unsigned_probe is None


def test_oauth_login_html_is_not_mistaken_for_anonymous_raster_access():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "data.example":
            return httpx.Response(
                302,
                headers={"location": "https://urs.earthdata.nasa.gov/oauth/authorize?client_id=public-test"},
            )
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"login")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        access = probe_asset_access(
            client,
            {"href": "https://data.example/data/scene.h5", "roles": ["data"]},
            spec(),
            "data",
        )

    assert access.access == "free_registration_required"
    assert access.unsigned_probe.status_code == 200
    assert access.unsigned_probe.auth_redirect is True
    serialized = json.dumps(access.model_dump(mode="json"))
    assert "client_id=public-test" not in serialized


def test_public_s3_uri_is_probed_through_an_https_derivation_without_credentials():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "bucket.s3.amazonaws.com"
        assert request.url.path == "/scene.tif"
        return httpx.Response(206, headers={"content-range": "bytes 0-0/10"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        access = probe_asset_access(
            client,
            {"href": "s3://bucket/scene.tif", "roles": ["data"]},
            spec(),
            "data",
        )

    assert access.access == "anonymous_https"
    assert access.original_scheme == "s3"
    assert access.range_request_supported is True


def test_safe_url_strips_bearer_query_material():
    assert safe_url("https://example.test/a.tif?sig=secret&st=today#fragment") == "https://example.test/a.tif"
