from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.routes.trains import get_train_service, router

from app.models.response_models import TrainSearchResponse
from app.services.train_service import TrainService

SOURCE = {"station_code": "CBE", "station_name": "Coimbatore Jn"}
DEST = {"station_code": "MAS", "station_name": "Chennai Central"}


def raw_train(number, **overrides):
    train = {
        "trainNumber": number,
        "trainName": "Example Express",
        "trainType": "EXP",
        "fromStnCode": "CBE",
        "toStnCode": "MAS",
        "departureTime": "08:00",
        "arrivalTime": "14:00",
        "duration": 360,
        "distance": 500,
        "runningDays": "1111111",
        "trainRating": 4.2,
        "availabilityCache": {"SL": {"fare": 400, "availability": "AVL 5"}},
    }
    train.update(overrides)
    return train


def search(trains, **kwargs):
    service = TrainService()
    service._call_ixigo = lambda _params: {"data": {"trainList": trains}}
    with patch("app.services.train_service._availability_service") as provider:
        provider.fetch_availability.return_value = {"success": False, "data": None}
        result = service.search_direct(SOURCE, DEST, "29-12-2026", **kwargs)
    return TrainSearchResponse(success=True, message="ok", data=result).data


def test_missing_rating_keeps_train_and_does_not_invent_rating():
    data = search([raw_train("06265", trainRating=None), raw_train("12696")])
    assert data.total_trains == 2
    assert data.trains[0].rating is None
    assert data.trains[1].rating == 4.2


def test_rating_filter_excludes_unrated_train_without_failing_search():
    data = search([raw_train("06265", trainRating=None), raw_train("12696")], min_rating=4)
    assert [train.train_number for train in data.trains] == ["12696"]


def test_malformed_train_does_not_hide_other_trains():
    data = search([raw_train("bad", trainName=None), raw_train("12696")])
    assert [train.train_number for train in data.trains] == ["12696"]


def test_malformed_class_does_not_hide_valid_class_or_train():
    data = search([raw_train("12696", availabilityCache={
        "3A": {"fare": "not-a-number", "availability": "AVL 1"},
        "SL": {"fare": 400, "availability": "AVL 5"},
    })])
    assert data.total_trains == 1
    assert [cls.travel_class for cls in data.trains[0].classes] == ["SL"]


def test_null_availability_cache_does_not_fail_search():
    data = search([raw_train("bad", availabilityCache=None), raw_train("12696")])
    assert [train.train_number for train in data.trains] == ["12696"]


def test_unneeded_prediction_is_kept_optional_without_hiding_class():
    data = search([raw_train("12696", availabilityCache={
        "3A": {"fare": 900, "availability": "AVL 1", "predictionPercentage": "unknown"},
        "SL": {"fare": 400, "availability": "AVL 5"},
    })])
    assert data.total_trains == 1
    assert [cls.travel_class for cls in data.trains[0].classes] == ["3A", "SL"]
    assert data.trains[0].classes[0].prediction is None


def test_unused_metadata_missing_or_invalid_does_not_hide_train():
    data = search([raw_train("12696", trainRating=None, trainType=None, distance="unknown")])
    assert data.total_trains == 1
    assert data.trains[0].rating is None
    assert data.trains[0].distance is None


def test_http_search_returns_other_trains_when_one_has_null_rating():
    service = TrainService()
    service._call_ixigo = lambda _params: {"data": {"trainList": [
        raw_train("06265", trainRating=None), raw_train("12696")
    ]}}
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/trains")
    app.dependency_overrides[get_train_service] = lambda: service
    with patch("app.services.train_service._availability_service") as provider:
        provider.fetch_availability.return_value = {"success": False, "data": None}
        response = TestClient(app).get("/api/v1/trains/search", params={
            "from": "CBE", "to": "MAS", "date": "29-12-2026"
        })
    assert response.status_code == 200
    assert response.json()["data"]["total_trains"] == 2
    assert response.json()["data"]["trains"][0]["rating"] is None


def test_unused_invalid_rating_is_not_a_search_failure():
    data = search([raw_train("12696", trainRating="N/A")])
    assert data.total_trains == 1
    assert data.trains[0].rating is None

def test_missing_station_name_uses_code_and_pantry_string_false_is_false():
    train = raw_train("12696", hasPantry="false")
    train["fromStnCode"] = "PTJ"
    train["fromStnName"] = None
    data = search([train])
    assert data.trains[0].from_.name == "PTJ"
    assert data.trains[0].has_pantry is False

def test_all_malformed_records_signal_upstream_failure_instead_of_no_trains():
    from app.exceptions import UpstreamServiceError
    import pytest
    with pytest.raises(UpstreamServiceError):
        search([raw_train("bad", trainName=None)])
