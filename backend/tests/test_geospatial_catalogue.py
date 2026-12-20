import datetime as dt
import json

from app.geospatial.catalogue import bbox_aoi, compare_scenes, compare_scenes_for_aoi, search_scenes, search_scenes_for_aoi


def feature(item_id: str, observed: str, cloud: float = 10.0, *, license_link: bool = True):
    links = [{"rel": "license", "href": "https://example.test/license"}] if license_link else []
    return {
        "id": item_id,
        "collection": "sentinel-2-l2a",
        "properties": {
            "datetime": observed,
            "created": "2026-12-01T12:00:00Z",
            "updated": "2026-12-01T13:00:00Z",
            "eo:cloud_cover": cloud,
            "s2:processing_baseline": "05.13",
        },
        "assets": {
            "visual": {
                "href": "https://sentinel-cogs.s3.us-west-2.amazonaws.com/example/TCI.tif",
                "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                "roles": ["visual"],
                "gsd": 10,
            }
        },
        "links": links,
    }


class Response:
    def __init__(self, features, links=None):
        self._features = features
        self._links = links or []

    def raise_for_status(self):
        return None

    def json(self):
        return {"features": self._features, "links": self._links}


def patch_search(monkeypatch, features, captured):
    def fake_post(url, json=None, timeout=None):
        captured.append(json)
        return Response(features)

    monkeypatch.setattr("app.geospatial.catalogue.httpx.post", fake_post)


def test_scene_catalogue_normalizes_public_stac_record(monkeypatch):
    captured = []
    patch_search(monkeypatch, [feature("S2A_TEST", "2026-12-01T10:00:00Z", 5.0)], captured)

    result = search_scenes("rotterdam-port", dt.date(2026, 12, 1), dt.date(2026, 12, 2))

    assert len(result.scenes) == 1
    scene = result.scenes[0]
    assert scene.item_id == "S2A_TEST"
    assert scene.provider == "earth-search-aws-v1"
    assert scene.access_tier == "public"
    assert scene.cloud_fraction == 0.05
    assert scene.publication_time is not None
    assert scene.unavailable_reasons == []
    assert captured[0]["bbox"] == [4.3, 51.8, 4.6, 52.0]


def test_scene_unavailable_states_are_explicit(monkeypatch):
    patch_search(monkeypatch, [feature("S2A_CLOUD", "2026-12-01T10:00:00Z", 92.0, license_link=False)], [])

    scene = search_scenes("rotterdam-port", dt.date(2026, 12, 1), dt.date(2026, 12, 2)).scenes[0]

    assert "Cloud cover obscures most of the scene." in scene.unavailable_reasons
    assert "License evidence is missing." in scene.unavailable_reasons


def test_compare_without_exact_dates_stays_empty_unless_opted_in(monkeypatch):
    captured = []
    features = [
        feature("S2A_OLD", "2026-10-31T10:00:00Z"),
        feature("S2A_NEW", "2026-12-15T10:00:00Z"),
    ]
    patch_search(monkeypatch, features, captured)

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 12, 14))

    assert result.before is None and result.after is None
    assert captured[0]["datetime"].startswith("2026-10-02")
    assert captured[0]["datetime"].endswith("2027-01-13T23:59:59Z")
    assert "left empty rather than substituted" in json.dumps(result.warnings)
    assert "No Sentinel-2 observation exists on 2026-11-01" in json.dumps(result.warnings)

    opted = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 12, 14), allow_nearest=True)

    assert opted.before is not None and opted.before.item_id == "S2A_OLD"
    assert opted.after is not None and opted.after.item_id == "S2A_NEW"
    assert "nearest-date substitution is enabled" in json.dumps(opted.warnings)


def test_compare_uses_exact_date_scene_when_usable(monkeypatch):
    features = [
        feature("S2_EXACT_BEFORE", "2026-11-01T10:00:00Z", 30.0),
        feature("S2_NEAR_BEFORE", "2026-11-02T10:00:00Z", 1.0),
        feature("S2_EXACT_AFTER", "2026-12-15T10:00:00Z", 20.0),
    ]
    patch_search(monkeypatch, features, [])

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 12, 15))

    assert result.before is not None and result.before.item_id == "S2_EXACT_BEFORE"
    assert result.after is not None and result.after.item_id == "S2_EXACT_AFTER"


def test_compare_rejects_cloudy_exact_scene_instead_of_substituting(monkeypatch):
    features = [
        feature("S2_EXACT_CLOUDY_BEFORE", "2026-11-01T10:00:00Z", 96.0),
        feature("S2_CLEAR_BEFORE", "2026-11-05T10:00:00Z", 3.0),
        feature("S2_EXACT_CLOUDY_AFTER", "2026-12-15T10:00:00Z", 87.0),
        feature("S2_CLEAR_AFTER", "2026-11-27T10:00:00Z", 4.0),
    ]
    patch_search(monkeypatch, features, [])

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 12, 15))

    assert result.before is None and result.after is None
    assert "rejected for cloud cover" in json.dumps(result.warnings)

    opted = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 12, 15), allow_nearest=True)

    assert opted.before is not None and opted.before.item_id == "S2_CLEAR_BEFORE"
    assert opted.after is not None and opted.after.item_id == "S2_CLEAR_AFTER"
    assert "cloud-rejected" in json.dumps(opted.warnings)


def test_live_scene_read_does_not_backdate_terminal_knowledge(monkeypatch):
    patch_search(monkeypatch, [feature("S2A_PROVENANCE", "2026-12-01T10:00:00Z", 5.0)], [])
    started = dt.datetime.now(dt.timezone.utc)

    scene = search_scenes("rotterdam-port", dt.date(2026, 12, 1), dt.date(2026, 12, 2)).scenes[0]

    finished = dt.datetime.now(dt.timezone.utc)
    assert started <= scene.ingestion_time <= finished
    assert scene.first_known_time == scene.ingestion_time
    assert scene.publication_time == dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)


def test_compare_follows_bounded_stac_pagination_for_older_scenes(monkeypatch):
    calls = []
    older = feature("S2_EXACT_BEFORE", "2026-11-01T10:00:00Z", 2.0)
    newer = feature("S2_EXACT_AFTER", "2026-12-15T10:00:00Z", 2.0)

    def fake_post(url, json=None, timeout=None):
        calls.append(json)
        if len(calls) == 1:
            return Response(
                [newer],
                [{"rel": "next", "href": "https://earth-search.aws.element84.com/v1/search", "method": "POST", "body": {**json, "page": 2}}],
            )
        return Response([older])

    monkeypatch.setattr("app.geospatial.catalogue.httpx.post", fake_post)

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 12, 15))

    assert len(calls) == 2
    assert result.before is not None and result.before.item_id == "S2_EXACT_BEFORE"
    assert result.after is not None and result.after.item_id == "S2_EXACT_AFTER"


def test_stac_pagination_stays_on_the_catalogue_host(monkeypatch):
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append(url)
        return Response(
            [feature("S2_FIRST", "2026-12-15T10:00:00Z")],
            [{"rel": "next", "href": "https://169.254.169.254/latest/meta-data", "method": "GET"}],
        )

    monkeypatch.setattr("app.geospatial.catalogue.httpx.post", fake_post)

    result = search_scenes("rotterdam-port", dt.date(2026, 12, 1), dt.date(2026, 12, 15), limit=50, max_pages=4)

    assert len(result.scenes) == 1
    assert len(calls) == 1


def test_registry_has_versioned_geometry_for_each_initial_aoi_kind():
    from app.geospatial.catalogue import AOIS, get_aoi

    kinds = {aoi.place_type for aoi in AOIS.values()}
    assert {"port", "city"} <= kinds
    for key, aoi in AOIS.items():
        assert aoi.geometry_version >= 1
        assert aoi.geometry["type"] == "Polygon"
        assert len(aoi.geometry["coordinates"][0]) == 5
        assert get_aoi(key).place_id == aoi.place_id
        assert get_aoi(aoi.place_id).place_id == aoi.place_id


def test_scenes_for_transient_aoi_use_given_bbox(monkeypatch):
    captured = []
    patch_search(monkeypatch, [feature("S2A_CUSTOM", "2026-12-01T10:00:00Z", 5.0)], captured)
    aoi = bbox_aoi("place:searched", "Prague", "public-place", (14.2, 49.9, 14.7, 50.2), "", "")

    result = search_scenes_for_aoi(aoi, dt.date(2026, 12, 1), dt.date(2026, 12, 2))

    assert result.place.name == "Prague"
    assert result.scenes[0].place_id == "place:searched"
    assert captured[0]["bbox"] == [14.2, 49.9, 14.7, 50.2]


def test_compare_for_transient_aoi(monkeypatch):
    captured = []
    features = [
        feature("S2A_EARLY", "2026-11-02T10:00:00Z", 5.0),
        feature("S2A_LATE", "2026-12-14T10:00:00Z", 8.0),
    ]
    patch_search(monkeypatch, features, captured)
    aoi = bbox_aoi("place:searched", "Prague", "public-place", (14.2, 49.9, 14.7, 50.2), "", "")

    result = compare_scenes_for_aoi(aoi, dt.date(2026, 11, 1), dt.date(2026, 12, 15), allow_nearest=True)

    assert result.before is not None and result.after is not None
    assert result.before.observation_time < result.after.observation_time


def test_nearest_pick_prefers_closer_scene_over_clearer_scene(monkeypatch):
    features = [
        feature("S2_CLOSE_CLOUDY", "2026-11-02T10:00:00Z", 40.0),
        feature("S2_FAR_CLEAR", "2026-11-20T10:00:00Z", 1.0),
    ]
    patch_search(monkeypatch, features, [])

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 11, 1), allow_nearest=True)

    assert result.before is not None and result.before.item_id == "S2_CLOSE_CLOUDY"


def test_compare_confirms_missing_date_when_window_hits_scene_cap(monkeypatch):
    import app.geospatial.catalogue as catalogue_module

    capped = [feature(f"S2_FILL_{index}", "2026-12-10T10:00:00Z", 5.0) for index in range(200)]
    exact = feature("S2_EXACT_NOV", "2026-11-05T10:00:00Z", 5.0)
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append(json)
        if len(calls) == 1:
            return Response(capped)
        return Response([exact])

    monkeypatch.setattr(catalogue_module.httpx, "post", fake_post)

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 5), dt.date(2026, 12, 10))

    assert len(calls) == 2
    assert result.before is not None and result.before.item_id == "S2_EXACT_NOV"
    assert result.after is not None and result.after.observation_time.date() == dt.date(2026, 12, 10)


def test_nearest_substitute_is_never_the_rejected_exact_date(monkeypatch):
    features = [
        feature("S2_EXACT_CLOUDY", "2026-11-01T10:00:00Z", 96.0),
        feature("S2_OTHER_CLOUDY", "2026-11-04T10:00:00Z", 90.0),
    ]
    patch_search(monkeypatch, features, [])

    result = compare_scenes("rotterdam-port", dt.date(2026, 11, 1), dt.date(2026, 11, 1), allow_nearest=True)

    assert result.before is not None and result.before.item_id == "S2_OTHER_CLOUDY"
    assert result.before.observation_time.date() != dt.date(2026, 11, 1)
