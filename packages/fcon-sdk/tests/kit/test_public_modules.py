"""The kit's public modules name the code connectors use, and only that (ADR 0067; #209 candidate 4)."""

from types import ModuleType

import pytest

from fcon_sdk.boundary import frames, signing_in, web
from fcon_sdk.core import exact_json as core_exact_json
from fcon_sdk.kit import exact_json as kit_exact_json
from fcon_sdk.kit import frames as kit_frames
from fcon_sdk.kit import signing_in as kit_signing_in
from fcon_sdk.kit import web as kit_web


@pytest.mark.parametrize(
    ("public", "internal"),
    [(kit_web, web), (kit_exact_json, core_exact_json), (kit_signing_in, signing_in), (kit_frames, frames)],
    ids=["web", "exact_json", "signing_in", "frames"],
)
def test_each_public_name_is_the_internal_code_itself(public: ModuleType, internal: ModuleType):
    names: list[str] = public.__all__
    assert names
    assert all(getattr(public, name) is getattr(internal, name) for name in names)
