"""The coded error helpers (``coded_errors``, core 2.132): one detail shape
``{code, message, **params}`` for every refusal a client can act on."""

from fastapi import HTTPException

from coded_errors import CodedError, api_error, coded_error, error_detail


def test_api_error_carries_code_message_and_params():
    exc = api_error(
        422, "points_off_step", "Points must be a multiple of 0.5: s1", criteria=["s1"], step=0.5
    )
    assert isinstance(exc, HTTPException)
    assert exc.status_code == 422
    assert exc.detail == {
        "code": "points_off_step",
        "message": "Points must be a multiple of 0.5: s1",
        "criteria": ["s1"],
        "step": 0.5,
    }


def test_error_detail_is_the_same_body():
    assert error_detail("x", "y", a=1) == {"code": "x", "message": "y", "a": 1}


def test_coded_error_passes_the_exception_code_and_params_on():
    exc = coded_error(422, CodedError("too long", code="text_too_long", params={"max": 5}), "invalid")
    assert exc.detail == {"code": "text_too_long", "message": "too long", "max": 5}


def test_coded_error_falls_back_for_an_uncoded_exception():
    assert coded_error(400, ValueError("broken"), "input_invalid").detail == {
        "code": "input_invalid",
        "message": "broken",
    }
    assert coded_error(422, CodedError("no code"), "invalid").detail["code"] == "invalid"


def test_a_coded_error_is_a_value_error_with_its_own_params():
    assert issubclass(CodedError, ValueError)
    params = {"max": 5}
    err = CodedError("x", code="c", params=params)
    params["max"] = 6
    assert err.params == {"max": 5}
    assert CodedError("x").params == {} and CodedError("x").code is None
