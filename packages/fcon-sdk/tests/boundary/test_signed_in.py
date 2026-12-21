"""The shared web client's signed-in calls (spec: oauth2-sign-in; oauth2-tokens design decision 7).

A signed-in call carries the side's access token, goes only to the side's base address's origin
over https, follows no redirect to another origin, and turns a 401 into `TokenRejected`.
"""

import pytest

from fcon_sdk.boundary.web import origin_of


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://pos.example.test/api/v1", "https://pos.example.test"),
        ("HTTPS://POS.Example.Test:8443/api", "https://pos.example.test:8443"),
        ("http://127.0.0.1:9000", "http://127.0.0.1:9000"),
    ],
)
def test_an_addresss_origin_is_its_scheme_host_and_port(url: str, origin: str):
    assert origin_of(url) == origin
