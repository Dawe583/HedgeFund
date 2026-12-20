"""Public capability probes for civil Earth-observation providers.

The probes use only unauthenticated public endpoints. They deliberately read
metadata plus at most one byte of one asset: enough to prove whether windowed
raster reads are publicly usable without turning the probe into a downloader.
Signed URLs are never persisted because they carry bearer query credentials.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat

PROBE_SCHEMA_VERSION = "geospatial-provider-probe-v1"
PROBE_BBOX = (4.3, 51.8, 4.6, 52.0)  # Rotterdam port/industrial AOI, WGS84.
PROBE_LOOKBACK_DAYS = 395
USER_AGENT = "HedgeFund-EO-Capability-Probe/0.1"


class ProbeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HttpProbe(ProbeModel):
    url: str
    status_code: int | None = None
    final_url: str | None = None
    content_type: str | None = None
    content_range: str | None = None
    auth_redirect: bool = False
    elapsed_ms: int | None = None
    error: str | None = None


class AssetAccessProbe(ProbeModel):
    asset_key: str | None = None
    original_href: str | None = None
    original_scheme: Literal["https", "s3", "other", "missing"] = "missing"
    access: Literal[
        "anonymous_https",
        "anonymous_signed_https",
        "free_registration_required",
        "authenticated_required",
        "s3_credentials_required",
        "unavailable",
        "not_probed",
    ]
    range_request_supported: bool | None = None
    unsigned_probe: HttpProbe | None = None
    signed_probe: HttpProbe | None = None
    detail: str


class CollectionProbe(ProbeModel):
    collection_id: str
    found: bool
    title: str | None = None
    license: str | None = None
    license_links: list[str] = Field(default_factory=list)
    gsd_min_m: FiniteFloat | None = None
    gsd_max_m: FiniteFloat | None = None
    temporal_start: AwareDatetime | None = None
    temporal_end: AwareDatetime | None = None
    error: str | None = None


class SearchProbe(ProbeModel):
    attempted: bool
    collection_id: str
    bbox: tuple[float, float, float, float]
    datetime_start: AwareDatetime
    datetime_end: AwareDatetime
    http_status: int | None = None
    matched: int | None = None
    returned: int = 0
    item_id: str | None = None
    observation_time: AwareDatetime | None = None
    cloud_cover_percent: FiniteFloat | None = None
    asset_count: int = 0
    error: str | None = None


class ProviderProbe(ProbeModel):
    provider_id: str
    display_name: str
    role: str
    catalog_url: str
    probed_at: AwareDatetime
    status: Literal["pass", "warn", "fail"]
    catalog_http_status: int | None = None
    stac_version: str | None = None
    conformance: list[str] = Field(default_factory=list)
    collection_count: int | None = None
    collection_count_is_lower_bound: bool = False
    collections: list[CollectionProbe] = Field(default_factory=list)
    search: SearchProbe | None = None
    asset_access: AssetAccessProbe | None = None
    license_reference: str | None = None
    quota_reference: str | None = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class ProviderProbeReport(ProbeModel):
    schema_version: Literal["geospatial-provider-probe-v1"] = PROBE_SCHEMA_VERSION
    generated_at: AwareDatetime
    bbox: tuple[float, float, float, float]
    lookback_days: int
    providers: list[ProviderProbe]

    @property
    def summary(self) -> dict[str, int]:
        counts = {"pass": 0, "warn": 0, "fail": 0}
        for provider in self.providers:
            counts[provider.status] += 1
        return counts


@dataclass(frozen=True)
class ProviderSpec:
    provider_id: str
    display_name: str
    role: str
    root_url: str
    target_collections: tuple[str, ...]
    sample_collection: str
    preferred_assets: tuple[str, ...]
    license_reference: str | None = None
    quota_reference: str | None = None
    signing_endpoint: str | None = None
    free_registration: bool = False

    @property
    def collections_url(self) -> str:
        return f"{self.root_url}/collections"

    @property
    def search_url(self) -> str:
        return f"{self.root_url}/search"


PROVIDER_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        provider_id="copernicus-dataspace",
        display_name="Copernicus Data Space Ecosystem",
        role="Canonical first-party Sentinel catalog",
        root_url="https://stac.dataspace.copernicus.eu/v1",
        target_collections=(
            "sentinel-2-l2a",
            "sentinel-1-grd",
            "sentinel-5p-l2-no2-offl",
        ),
        sample_collection="sentinel-2-l2a",
        preferred_assets=("B02_10m", "B02", "blue"),
        license_reference="https://cds.climate.copernicus.eu/licences/ec-sentinel",
        quota_reference="https://documentation.dataspace.copernicus.eu/Quotas.html",
        free_registration=True,
    ),
    ProviderSpec(
        provider_id="microsoft-planetary-computer",
        display_name="Microsoft Planetary Computer",
        role="Broad cloud-native environmental STAC catalog",
        root_url="https://planetarycomputer.microsoft.com/api/stac/v1",
        target_collections=(
            "sentinel-2-l2a",
            "sentinel-1-grd",
            "sentinel-5p-l2-netcdf",
            "landsat-c2-l2",
            "hls2-s30",
        ),
        sample_collection="sentinel-2-l2a",
        preferred_assets=("B02", "blue"),
        license_reference="https://planetarycomputer.microsoft.com/catalog",
        quota_reference="https://planetarycomputer.microsoft.com/docs/overview/throttling/",
        signing_endpoint="https://planetarycomputer.microsoft.com/api/sas/v1/sign",
    ),
    ProviderSpec(
        provider_id="earth-search-aws-v1",
        display_name="Element84 Earth Search on AWS Open Data (STAC v1 endpoint)",
        role="Cloud-native Sentinel/Landsat alternate access path",
        root_url="https://earth-search.aws.element84.com/v1",
        target_collections=(
            "sentinel-2-l2a",
            "sentinel-2-c1-l2a",
            "sentinel-1-grd",
            "landsat-c2-l2",
            "cop-dem-glo-30",
        ),
        sample_collection="sentinel-2-l2a",
        preferred_assets=("blue", "B02"),
        license_reference="https://registry.opendata.aws/sentinel-2-l2a-cogs/",
        quota_reference="https://element84.com/earth-search/",
    ),
    ProviderSpec(
        provider_id="earth-search-aws-v2",
        display_name="Element84 Earth Search on AWS Open Data (STAC v2 endpoint)",
        role="Version-skew check for the cloud-native AWS alternate",
        root_url="https://earth-search.aws.element84.com/v2",
        target_collections=(
            "sentinel-2-l2a",
            "sentinel-2-c1-l2a",
            "sentinel-1-grd",
            "landsat-c2-l2",
            "cop-dem-glo-30",
        ),
        sample_collection="sentinel-2-l2a",
        preferred_assets=("blue", "B02"),
        license_reference="https://registry.opendata.aws/sentinel-2-l2a-cogs/",
        quota_reference="https://element84.com/earth-search/",
    ),
    ProviderSpec(
        provider_id="nasa-earthdata-laads",
        display_name="NASA Earthdata LAADS / CMR STAC",
        role="Separate Black Marble/VIIRS night-lights adapter",
        root_url="https://cmr.earthdata.nasa.gov/stac/LAADS",
        target_collections=(
            "VNP46A2_2",
            "VJ146A2_2",
            "VJ246A2_2",
            "VNP46A1_2",
        ),
        sample_collection="VNP46A2_2",
        preferred_assets=(),
        license_reference="https://earthdata.nasa.gov/earth-observation-data/data-use-policy",
        quota_reference="https://cmr.earthdata.nasa.gov/search/site/docs/search/api.html",
        free_registration=True,
    ),
    ProviderSpec(
        provider_id="nasa-earthdata-lancemodis-nrt",
        display_name="NASA Earthdata LANCE-MODIS NRT / CMR STAC",
        role="Near-real-time VIIRS/Black Marble night-lights access path",
        root_url="https://cmr.earthdata.nasa.gov/stac/LANCEMODIS",
        target_collections=(
            "VJ146A1G_NRT_2",
            "VJ146A1_NRT_2",
            "VNP46A1_NRT_2",
            "VNP46A1G_NRT_2",
        ),
        sample_collection="VJ146A1G_NRT_2",
        preferred_assets=(),
        license_reference="https://earthdata.nasa.gov/earth-observation-data/data-use-policy",
        quota_reference="https://cmr.earthdata.nasa.gov/search/site/docs/search/api.html",
        free_registration=True,
    ),
)


def safe_url(url: str | None) -> str | None:
    """Remove query strings and fragments before evidence is persisted."""
    if url is None:
        return None
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def parse_datetime(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def probe_http_range(client: httpx.Client, url: str) -> HttpProbe:
    started = time.monotonic()
    try:
        with client.stream(
            "GET",
            url,
            headers={"Range": "bytes=0-0", "User-Agent": USER_AGENT},
            follow_redirects=True,
        ) as response:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            redirect_locations = [
                str(item.headers.get("location", "")) for item in response.history
            ]
            auth_redirect = any(
                "oauth" in location.lower() or "urs.earthdata.nasa.gov" in location.lower()
                for location in redirect_locations
            )
            return HttpProbe(
                url=safe_url(url) or url,
                status_code=response.status_code,
                final_url=safe_url(str(response.url)),
                content_type=response.headers.get("content-type"),
                content_range=response.headers.get("content-range"),
                auth_redirect=auth_redirect,
                elapsed_ms=elapsed_ms,
            )
    except httpx.HTTPError as exc:
        return HttpProbe(
            url=safe_url(url) or url,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            error=type(exc).__name__,
        )


def successful_asset_response(probe: HttpProbe) -> bool:
    if probe.status_code not in {200, 206}:
        return False
    content_type = (probe.content_type or "").split(";", 1)[0].lower()
    return content_type not in {"text/html", "application/json", "application/xml", "text/xml"}


def choose_asset(
    assets: dict[str, Any], preferred_assets: tuple[str, ...]
) -> tuple[str | None, dict[str, Any] | None]:
    for key in preferred_assets:
        if key in assets:
            return key, assets[key]
    for key, asset in assets.items():
        href = asset.get("href", "") if isinstance(asset, dict) else ""
        roles = asset.get("roles", []) if isinstance(asset, dict) else []
        if href and (not roles or "data" in roles):
            return key, asset
    return (None, None)


def signed_mpc_url(client: httpx.Client, signing_endpoint: str, href: str) -> str | None:
    try:
        response = client.get(
            signing_endpoint,
            params={"href": href},
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        if response.status_code != 200:
            return None
        signed = response.json().get("href")
        return signed if isinstance(signed, str) else None
    except (httpx.HTTPError, ValueError):
        return None


def probe_asset_access(
    client: httpx.Client,
    asset: dict[str, Any] | None,
    spec: ProviderSpec,
    asset_key: str | None,
) -> AssetAccessProbe:
    if not asset:
        return AssetAccessProbe(
            asset_key=asset_key,
            access="not_probed",
            detail="No usable data asset was present on the sampled item.",
        )

    href = asset.get("href")
    if not isinstance(href, str) or not href:
        return AssetAccessProbe(
            asset_key=asset_key,
            access="unavailable",
            detail="The sampled asset has no href.",
        )

    original_scheme = urlsplit(href).scheme or "other"
    if original_scheme not in {"https", "s3", "http"}:
        original_scheme = "other"
    scheme_label = "https" if original_scheme == "http" else original_scheme

    probe_href = href
    if href.startswith("s3://"):
        https_alternate = (asset.get("alternate") or {}).get("https") or {}
        alternate_href = https_alternate.get("href")
        if isinstance(alternate_href, str) and alternate_href.startswith("http"):
            probe_href = alternate_href
        else:
            auth_refs = asset.get("auth:refs") or []
            if "s3" in auth_refs:
                return AssetAccessProbe(
                    asset_key=asset_key,
                    original_href=safe_url(href),
                    original_scheme="s3",
                    access="s3_credentials_required",
                    detail=(
                        "The STAC asset is exposed only as an authenticated object-storage URI; "
                        "no anonymous HTTPS alternate was advertised."
                    ),
                )
            parts = urlsplit(href)
            probe_href = f"https://{parts.netloc}.s3.amazonaws.com{parts.path}"

    unsigned_probe: HttpProbe | None = None
    signed_probe: HttpProbe | None = None
    if probe_href.startswith("http"):
        unsigned_probe = probe_http_range(client, probe_href)
        status = unsigned_probe.status_code
        authentication_interstitial = unsigned_probe.auth_redirect or (
            unsigned_probe.final_url is not None
            and urlsplit(unsigned_probe.final_url).netloc == "urs.earthdata.nasa.gov"
        )
        if successful_asset_response(unsigned_probe) and not authentication_interstitial:
            return AssetAccessProbe(
                asset_key=asset_key,
                original_href=safe_url(href),
                original_scheme=scheme_label,  # type: ignore[arg-type]
                access="anonymous_https",
                range_request_supported=status == 206,
                unsigned_probe=unsigned_probe,
                detail="Anonymous HTTPS asset access succeeded without authentication or signing; range support is explicit.",
            )

        if spec.signing_endpoint is not None and status in {401, 403, 409}:
            signed = signed_mpc_url(client, spec.signing_endpoint, probe_href)
            if signed:
                signed_probe = probe_http_range(client, signed)
                if successful_asset_response(signed_probe):
                    return AssetAccessProbe(
                        asset_key=asset_key,
                        original_href=safe_url(href),
                        original_scheme=scheme_label,  # type: ignore[arg-type]
                        access="anonymous_signed_https",
                        range_request_supported=signed_probe.status_code == 206,
                        unsigned_probe=unsigned_probe,
                        signed_probe=signed_probe,
                        detail=(
                            "Unsigned asset access is denied, but the provider's public "
                            "anonymous signing endpoint produced a usable short-lived URL. "
                            "The signed URL itself is deliberately not persisted."
                        ),
                    )

        auth_refs = asset.get("auth:refs") or []
        requires_auth = (
            unsigned_probe.auth_redirect
            or status in {401, 403}
            or bool(auth_refs)
        )
        if requires_auth:
            access = (
                "free_registration_required"
                if spec.free_registration
                else "authenticated_required"
            )
            return AssetAccessProbe(
                asset_key=asset_key,
                original_href=safe_url(href),
                original_scheme=scheme_label,  # type: ignore[arg-type]
                access=access,
                range_request_supported=False,
                unsigned_probe=unsigned_probe,
                detail=(
                    "Raster bytes are catalog-visible but unauthenticated access is denied; "
                    "the provider requires its free account/token flow before reads."
                    if access == "free_registration_required"
                    else "Raster bytes require authenticated access."
                ),
            )

        return AssetAccessProbe(
            asset_key=asset_key,
            original_href=safe_url(href),
            original_scheme=scheme_label,  # type: ignore[arg-type]
            access="unavailable",
            unsigned_probe=unsigned_probe,
            signed_probe=signed_probe,
            detail="The anonymous asset read did not succeed and no public signing path succeeded.",
        )

    return AssetAccessProbe(
        asset_key=asset_key,
        original_href=safe_url(href),
        original_scheme="other",
        access="unavailable",
        detail="The asset href is neither HTTPS nor S3 with an HTTPS alternate.",
    )


def gsd_bounds(collection: dict[str, Any]) -> tuple[float | None, float | None]:
    values = (collection.get("summaries") or {}).get("gsd")
    if isinstance(values, (int, float)):
        values = [values]
    if not isinstance(values, list):
        return None, None
    numeric = [float(value) for value in values if isinstance(value, (int, float))]
    if not numeric:
        return None, None
    return min(numeric), max(numeric)


def collection_probe(client: httpx.Client, spec: ProviderSpec, collection_id: str) -> CollectionProbe:
    url = f"{spec.collections_url}/{collection_id}"
    try:
        response = client.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
        if response.status_code == 404:
            return CollectionProbe(collection_id=collection_id, found=False)
        response.raise_for_status()
        collection = response.json()
        license_links = [
            link.get("href")
            for link in collection.get("links", [])
            if link.get("rel") == "license" and link.get("href")
        ]
        interval = ((collection.get("extent") or {}).get("temporal") or {}).get("interval") or []
        first_interval = interval[0] if interval else [None, None]
        gsd_min, gsd_max = gsd_bounds(collection)
        return CollectionProbe(
            collection_id=collection_id,
            found=True,
            title=collection.get("title"),
            license=collection.get("license"),
            license_links=license_links,
            gsd_min_m=gsd_min,
            gsd_max_m=gsd_max,
            temporal_start=parse_datetime(first_interval[0] if len(first_interval) > 0 else None),
            temporal_end=parse_datetime(first_interval[1] if len(first_interval) > 1 else None),
        )
    except (httpx.HTTPError, ValueError) as exc:
        return CollectionProbe(collection_id=collection_id, found=False, error=type(exc).__name__)


def search_probe(
    client: httpx.Client,
    spec: ProviderSpec,
    end: dt.datetime,
    lookback_days: int,
) -> tuple[SearchProbe, dict[str, Any] | None]:
    start = end - dt.timedelta(days=lookback_days)
    start_text = start.isoformat().replace("+00:00", "Z")
    end_text = end.isoformat().replace("+00:00", "Z")
    body = {
        "collections": [spec.sample_collection],
        "bbox": list(PROBE_BBOX),
        "datetime": f"{start_text}/{end_text}",
        "limit": 1,
    }
    try:
        response = client.post(
            spec.search_url,
            json=body,
            headers={"User-Agent": USER_AGENT},
            timeout=60,
        )
        base = SearchProbe(
            attempted=True,
            collection_id=spec.sample_collection,
            bbox=PROBE_BBOX,
            datetime_start=start,
            datetime_end=end,
            http_status=response.status_code,
        )
        if response.status_code != 200:
            base.error = f"HTTP {response.status_code}"
            return base, None
        payload = response.json()
        features = payload.get("features") or []
        context = payload.get("context") or {}
        matched = payload.get("numberMatched", context.get("matched"))
        base.matched = matched if isinstance(matched, int) else None
        base.returned = len(features)
        if not features:
            return base, None
        feature = features[0]
        properties = feature.get("properties") or {}
        cloud = properties.get("eo:cloud_cover")
        base.item_id = feature.get("id")
        base.observation_time = parse_datetime(properties.get("datetime"))
        base.cloud_cover_percent = float(cloud) if isinstance(cloud, (int, float)) else None
        base.asset_count = len(feature.get("assets") or {})
        return base, feature
    except (httpx.HTTPError, ValueError) as exc:
        return (
            SearchProbe(
                attempted=True,
                collection_id=spec.sample_collection,
                bbox=PROBE_BBOX,
                datetime_start=start,
                datetime_end=end,
                error=type(exc).__name__,
            ),
            None,
        )


def probe_provider(
    spec: ProviderSpec,
    client: httpx.Client,
    now: dt.datetime | None = None,
    lookback_days: int = PROBE_LOOKBACK_DAYS,
) -> ProviderProbe:
    probed_at = now or dt.datetime.now(dt.UTC)
    warnings: list[str] = []
    errors: list[str] = []
    catalog_status: int | None = None
    stac_version: str | None = None
    conformance: list[str] = []
    collection_count: int | None = None
    collection_count_is_lower_bound = False

    try:
        root_response = client.get(spec.root_url, headers={"User-Agent": USER_AGENT}, timeout=30)
        catalog_status = root_response.status_code
        if root_response.status_code == 200:
            root = root_response.json()
            stac_version = root.get("stac_version")
            conformance = root.get("conformsTo") or []
        else:
            errors.append(f"Catalog root returned HTTP {root_response.status_code}")
    except (httpx.HTTPError, ValueError) as exc:
        errors.append(f"Catalog root probe failed: {type(exc).__name__}")

    try:
        response = client.get(
            spec.collections_url,
            params={"limit": 500},
            headers={"User-Agent": USER_AGENT},
            timeout=60,
        )
        if response.status_code == 200:
            payload = response.json()
            returned = payload.get("numberReturned")
            matched = payload.get("numberMatched")
            collections = payload.get("collections") or []
            collection_count = (
                matched if isinstance(matched, int) else returned if isinstance(returned, int) else len(collections)
            )
            has_next_page = any(link.get("rel") == "next" for link in payload.get("links", []))
            if has_next_page and not isinstance(matched, int):
                collection_count_is_lower_bound = True
                warnings.append(
                    "Collections endpoint is paginated without numberMatched; collection_count is a first-page lower bound."
                )
        else:
            errors.append(f"Collections endpoint returned HTTP {response.status_code}")
    except (httpx.HTTPError, ValueError) as exc:
        errors.append(f"Collections probe failed: {type(exc).__name__}")

    collections = [collection_probe(client, spec, item) for item in spec.target_collections]
    missing = [item.collection_id for item in collections if not item.found]
    if missing:
        warnings.append("Collections absent from this endpoint: " + ", ".join(missing))

    search, feature = search_probe(client, spec, probed_at, lookback_days)
    if search.error:
        errors.append(f"Item search failed: {search.error}")
    elif search.returned == 0:
        warnings.append(
            f"No sample item intersected the probe AOI in the last {lookback_days} days."
        )

    asset_access: AssetAccessProbe | None = None
    if feature is not None:
        assets = feature.get("assets") or {}
        asset_key, asset = choose_asset(assets, spec.preferred_assets)
        asset_access = probe_asset_access(client, asset, spec, asset_key)
        if asset_access.original_scheme == "s3":
            warnings.append(
                "Primary asset href is object-storage scoped; HTTPS alternates and requester-pays state must stay explicit."
            )
        if asset_access.access in {"free_registration_required", "authenticated_required", "s3_credentials_required"}:
            warnings.append(
                "Raster bytes are not anonymously public; keep this provider behind an explicit access gate."
            )

    if errors or search.error or catalog_status != 200:
        status = "fail"
    elif asset_access and asset_access.access in {"anonymous_https", "anonymous_signed_https"} and search.returned:
        status = "pass"
    elif search.returned:
        status = "warn"
    else:
        status = "warn"

    return ProviderProbe(
        provider_id=spec.provider_id,
        display_name=spec.display_name,
        role=spec.role,
        catalog_url=spec.root_url,
        probed_at=probed_at,
        status=status,
        catalog_http_status=catalog_status,
        stac_version=stac_version,
        conformance=conformance,
        collection_count=collection_count,
        collection_count_is_lower_bound=collection_count_is_lower_bound,
        collections=collections,
        search=search,
        asset_access=asset_access,
        license_reference=spec.license_reference,
        quota_reference=spec.quota_reference,
        warnings=warnings,
        errors=errors,
    )


def probe_all_providers(
    timeout: float = 30.0,
    specs: tuple[ProviderSpec, ...] = PROVIDER_SPECS,
) -> ProviderProbeReport:
    generated_at = dt.datetime.now(dt.UTC)
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        providers = [probe_provider(spec, client, generated_at) for spec in specs]
    return ProviderProbeReport(
        generated_at=generated_at,
        bbox=PROBE_BBOX,
        lookback_days=PROBE_LOOKBACK_DAYS,
        providers=providers,
    )


def write_report(report: ProviderProbeReport, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()
    report = probe_all_providers(timeout=args.timeout)
    write_report(report, args.output)
    counts = report.summary
    print(
        f"wrote {args.output} "
        f"(pass={counts['pass']} warn={counts['warn']} fail={counts['fail']})"
    )


if __name__ == "__main__":
    main()
