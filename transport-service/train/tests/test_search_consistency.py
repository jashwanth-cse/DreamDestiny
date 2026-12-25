"""Search consistency checks using the public API and fake provider responses."""

from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes.trains import get_train_service, router
from app.services.train_service import TrainService
from app.services.search_consistency import recover_missing_classes


SOURCE = {"station_code": "CNV", "station_name": "Kinattukkadavu"}
DEST = {"station_code": "RJPM", "station_name": "Rajapalayam"}


def upstream_train(classes=None):
    return {
        "trainNumber": "06029",
        "trainName": "MTP TEN SPECIAL",
        "fromStnCode": "CNV",
        "toStnCode": "RJPM",
        "departureTime": "21:18",
        "arrivalTime": "03:20",
        "duration": 362,
        "distance": 304,
        "runningDays": "Mon",
        "availabilityCache": classes or {"SL": {"fare": 400, "availability": "AVL 229"}},
    }


def availability(travel_class, *, train_number="06029", enabled=True, status="AVL 90"):
    return {
        "success": True,
        "data": {
            "train_number": train_number,
            "travel_class": travel_class,
            "quota": "GN",
            "booking_enabled": enabled,
            "availability": status,
            "fare": 979 if travel_class == "3A" else 1350,
            "prediction": 100,
        },
    }


def service_with_responses(responses):
    service = TrainService()
    iterator = iter(responses)
    service._call_ixigo = lambda params: next(iterator)
    return service


def search(service, travel_class=None):
    return service.search_direct(
        source_station=SOURCE,
        dest_station=DEST,
        journey_date="11-01-2027",
        travel_class=travel_class,
    )


def test_empty_upstream_response_retries_once_and_recovers_train():
    service = service_with_responses([
        {"data": {"trainList": []}},
        {"data": {"trainList": [upstream_train()]}}
    ])
    with patch("app.services.train_service._availability_service") as lookup:
        lookup.fetch_availability.return_value = {"success": False, "data": None}
        result = search(service)
    assert result["total_trains"] == 1
    assert result["trains"][0]["train_number"] == "06029"


def test_two_empty_upstream_responses_stay_empty_without_inventing_a_train():
    service = service_with_responses([{"data": {}}, {"data": {}}])
    with patch("app.services.train_service._availability_service") as lookup:
        assert search(service)["total_trains"] == 0
        lookup.fetch_availability.assert_not_called()


def test_sl_only_search_adds_only_verified_exact_segment_ac_classes():
    service = service_with_responses([{"data": {"trainList": [upstream_train()]}}])
    calls = []

    def lookup(**kwargs):
        calls.append(kwargs)
        return availability(kwargs["travel_class"])

    with patch("app.services.train_service._availability_service") as provider:
        provider.fetch_availability.side_effect = lookup
        result = search(service)
    classes = {item["travel_class"]: item for item in result["trains"][0]["classes"]}
    assert set(classes) == {"SL", "3A", "2A"}
    assert classes["3A"]["availability_source"] == "live"
    assert classes["2A"]["fare"] == 1350
    assert {(c["source"], c["destination"], c["date"], c["quota"]) for c in calls} == {
        ("CNV", "RJPM", "11-01-2027", "GN")
    }


def test_wrong_train_or_unbookable_response_does_not_add_classes():
    service = service_with_responses([{"data": {"trainList": [upstream_train()]}}])

    def lookup(**kwargs):
        if kwargs["travel_class"] == "3A":
            return availability("3A", train_number="99999")
        return availability("2A", enabled=False)

    with patch("app.services.train_service._availability_service") as provider:
        provider.fetch_availability.side_effect = lookup
        result = search(service)
    assert [item["travel_class"] for item in result["trains"][0]["classes"]] == ["SL"]


def test_explicit_class_filter_recovers_verified_missing_class_via_http():
    service = service_with_responses([
        {"data": {"trainList": []}},
        {"data": {"trainList": [upstream_train()]}},
    ])
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/trains")
    app.dependency_overrides[get_train_service] = lambda: service
    with patch("app.services.train_service._availability_service") as provider:
        provider.fetch_availability.side_effect = lambda **kwargs: availability(kwargs["travel_class"])
        response = TestClient(app).get(
            "/api/v1/trains/search",
            params={"from": "CNV", "to": "RJPM", "date": "11-01-2027", "travelClass": "3A"},
        )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total_trains"] == 1
    assert [item["travel_class"] for item in data["trains"][0]["classes"]] == ["3A"]


def test_failed_exact_segment_lookup_is_not_displayed_as_available():
    service = service_with_responses([{"data": {"trainList": [upstream_train()]}}])
    with patch("app.services.train_service._availability_service") as provider:
        provider.fetch_availability.side_effect = RuntimeError("provider failed")
        result = search(service)
    assert [item["travel_class"] for item in result["trains"][0]["classes"]] == ["SL"]


def test_recovery_is_bounded_to_three_trains_and_two_ac_probes_each():
    trains = [
        {
            "train_number": str(10000 + i),
            "from": {"code": "CNV"},
            "to": {"code": "RJPM"},
            "classes": [{"travel_class": "SL", "availability": "AVL 1"}],
        }
        for i in range(10)
    ]
    calls = []

    def lookup(**kwargs):
        calls.append(kwargs)
        return {"success": False, "data": None}

    recover_missing_classes(trains, date="11-01-2027", quota="GN", requested_class=None, lookup=lookup)
    assert len(calls) == 6
    assert {call["train_no"] for call in calls} == {"10000", "10001", "10002"}


def test_complete_multiclass_result_makes_no_extra_availability_calls():
    service = service_with_responses([{"data": {"trainList": [upstream_train({
        "SL": {"fare": 400, "availability": "AVL 229"},
        "3A": {"fare": 979, "availability": "AVL 90"},
        "2A": {"fare": 1350, "availability": "AVL 31"},
    })]}}])
    with patch("app.services.train_service._availability_service") as provider:
        result = search(service)
        provider.fetch_availability.assert_not_called()
    assert len(result["trains"][0]["classes"]) == 3
