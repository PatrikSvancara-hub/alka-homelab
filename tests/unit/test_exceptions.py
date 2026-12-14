from src.exceptions.base import AppException


def test_app_exception_default_message():
    assert AppException().message == "An error occurred."


def test_app_exception_default_status_code():
    assert AppException().status_code == 500


def test_app_exception_custom_message():
    assert AppException("Custom error.").message == "Custom error."


def test_app_exception_custom_status_code():
    assert AppException(status_code=404).status_code == 404


def test_app_exception_custom_headers():
    assert AppException(headers={"X-Error": "1"}).headers == {"X-Error": "1"}
