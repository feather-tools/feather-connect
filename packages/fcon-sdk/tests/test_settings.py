"""Settings and secrets: typed fields, the three layers, the JSON schema, and every refusal (spec: flow-library; design decision 4)."""

from typing import Any, Literal

import pytest

import fcon_sdk as fc
from fcon_sdk.settings import environment_value


class Every(fc.Settings):
    """One field of every kind a setting can be."""

    name: str = "orders"
    batch_size: int = 500
    share: float = 0.5
    strict: bool = False
    region: Literal["eu", "in"] = "in"
    level: Literal[1, 2, 3] = 2
    note: str | None = None
    limit: int | None = 10
    token: fc.Secret = fc.Secret("crm_token")


class NeedsRegion(fc.Settings):
    """A setting with no default."""

    region: Literal["eu", "in", "us"]


def refused(code: str, make: Any, *args: Any, **kwargs: Any) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as caught:
        make(*args, **kwargs)
    assert caught.value.code == code, caught.value
    return caught.value


SECRETS = {"crm_token": "value-of-the-token"}


def refused_class(define: Any) -> fc.FlowCodeError:
    """The error making a settings class raises."""
    with pytest.raises(fc.FlowCodeError) as caught:
        define()
    return caught.value


def test_the_codes_defaults_are_in_force_when_no_layer_sets_a_value():
    resolved = Every.resolve(secrets=SECRETS)

    assert (resolved.values.batch_size, resolved.values.limit) == (500, 10)
    assert resolved.layers["batch_size"] is fc.Layer.CODE


def test_the_environment_wins_over_the_project_and_the_project_over_the_code():
    resolved = Every.resolve(
        project={"batch_size": 200, "region": "eu"}, environment={"batch_size": "100"}, secrets=SECRETS
    )

    assert (resolved.values.batch_size, resolved.layers["batch_size"]) == (100, fc.Layer.ENVIRONMENT)
    assert (resolved.values.region, resolved.layers["region"]) == ("eu", fc.Layer.PROJECT)
    assert (resolved.values.share, resolved.layers["share"]) == (0.5, fc.Layer.CODE)


@pytest.mark.parametrize(
    ("name", "text", "value"),
    [
        ("name", "sales", "sales"),
        ("batch_size", "-3", -3),
        ("share", "0.25", 0.25),
        ("strict", "yes", True),
        ("strict", "Off", False),
        ("region", "eu", "eu"),
        ("level", "3", 3),
        ("note", "none", "none"),
        ("note", "", ""),
        ("limit", "", None),
        ("limit", "7", 7),
    ],
)
def test_an_environments_text_is_converted_to_the_fields_type(name: str, text: str, value: object):
    assert getattr(Every.resolve(environment={name: text}, secrets=SECRETS).values, name) == value


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("batch_size", "many"),
        ("share", "half"),
        ("strict", "maybe"),
        ("region", "us"),
        ("level", "4"),
        ("batch_size", ""),
    ],
)
def test_an_environments_text_not_of_the_fields_type_is_refused(name: str, text: str):
    error = refused("setting-wrong-type", Every.resolve, environment={name: text}, secrets=SECRETS)

    assert "set for the environment" in error.message
    assert error.where == f"Every.{name}"


def test_a_wrong_number_says_what_is_expected_and_gives_the_default_as_an_example():
    error = refused("setting-wrong-type", Every.resolve, environment={"batch_size": "many"}, secrets=SECRETS)

    assert error.message == "batch_size set for the environment is 'many', not a whole number"
    assert error.fix == "Give a whole number, such as 500."


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("batch_size", True),
        ("batch_size", "200"),
        ("share", False),
        ("strict", 1),
        ("region", "us"),
        ("name", 3),
        ("level", True),
    ],
)
def test_a_projects_value_must_be_of_the_fields_type(name: str, value: object):
    error = refused("setting-wrong-type", Every.resolve, project={name: value}, secrets=SECRETS)

    assert "set in the project" in error.message


def test_a_whole_number_is_a_number_too():
    assert Every.resolve(project={"share": 1}, secrets=SECRETS).values.share == 1.0


def test_a_setting_the_class_does_not_have_is_refused_with_the_ones_it_has():
    error = refused("unknown-setting", Every.resolve, project={"batch": 3})

    assert error.message == "batch is set in the project, and Every has no such setting"
    assert "batch_size" in error.fix


def test_a_setting_no_layer_gives_a_value_is_refused():
    error = refused("setting-without-value", NeedsRegion.resolve)

    assert "one of eu, in or us" in error.fix


def test_a_setting_without_a_default_takes_the_environments_value():
    assert NeedsRegion.resolve(environment={"region": "us"}).values.region == "us"


def test_a_secrets_value_comes_from_the_secrets_and_prints_masked():
    token = Every.resolve(secrets=SECRETS).values.token

    assert token.reveal() == "value-of-the-token"
    assert repr(token) == str(token) == "Secret('crm_token', '****')"
    assert "value-of-the-token" not in repr(Every.resolve(secrets=SECRETS).values)


def test_a_secret_with_no_value_is_refused_saying_where_to_set_it():
    error = refused("secret-without-value", Every.resolve)

    assert error.fix == "Set the value of crm_token for the environment, or in fcon.local.toml."


@pytest.mark.parametrize("layer", ["project", "environment"])
def test_a_secrets_value_given_as_a_setting_is_refused(layer: str):
    error = refused("secret-set-as-setting", Every.resolve, **{layer: {"token": "value-of-the-token"}}, secrets=SECRETS)

    assert "Never write a secret's value in a setting" in error.fix


def test_a_secret_without_its_value_prints_its_name_and_has_none_to_reveal():
    token = fc.Secret("crm_token")

    assert repr(token) == "Secret('crm_token')"
    assert refused("secret-without-value", token.reveal).where == "crm_token"


class DoesWithout(fc.Settings):
    """A connection that needs its token only sometimes."""

    token: fc.Secret | None = fc.Secret("crm_token")


def test_a_secret_that_may_be_left_unset_is_none_without_a_value():
    assert DoesWithout.resolve().values.token is None


def test_a_secret_that_may_be_left_unset_holds_the_value_it_is_given():
    token = DoesWithout.resolve(secrets=SECRETS).values.token

    assert token is not None and token.reveal() == "value-of-the-token"


def test_a_secret_that_may_be_left_unset_is_still_never_given_as_a_setting():
    refused("secret-set-as-setting", DoesWithout.resolve, environment={"token": "value-of-the-token"})
    described = DoesWithout.schema()["properties"]["token"]

    refused("secret-set-as-setting", environment_value, "token", described, "value-of-the-token")


def test_the_schema_says_a_secret_may_be_left_unset():
    assert DoesWithout.schema()["properties"]["token"] == {
        "type": ["string", "null"],
        "writeOnly": True,
        "x-fcon-secret": "crm_token",
    }


def test_two_secrets_of_one_name_are_equal_whatever_their_values():
    assert fc.Secret("crm_token").with_value("a") == fc.Secret("crm_token")


def test_settings_print_their_values():
    assert repr(NeedsRegion(region="eu")) == "NeedsRegion(region='eu')"


def test_making_settings_with_a_name_the_class_does_not_have_is_refused():
    refused("unknown-setting", NeedsRegion, region="eu", zone="x")


def test_making_settings_without_a_value_for_a_field_with_no_default_is_refused():
    refused("setting-without-value", NeedsRegion)


def test_a_field_of_a_type_an_operator_cannot_set_is_refused_when_the_class_is_made():
    def define() -> type[fc.Settings]:
        class Bad(fc.Settings):
            raw: bytes = b""

        return Bad

    assert refused_class(define).code == "setting-type-not-supported"


def test_a_field_of_two_types_besides_none_is_refused():
    def define() -> type[fc.Settings]:
        class Bad(fc.Settings):
            size: int | str | None = None

        return Bad

    assert refused_class(define).code == "setting-type-not-supported"


def test_a_secret_field_without_a_secret_to_name_is_refused():
    def define() -> type[fc.Settings]:
        class Bad(fc.Settings):
            token: fc.Secret

        return Bad

    assert refused_class(define).code == "secret-without-name"


def test_a_default_of_the_wrong_type_is_refused_when_the_class_is_made():
    def define() -> type[fc.Settings]:
        class Bad(fc.Settings):
            batch_size: int = "500"  # pyright: ignore[reportAssignmentType] - what the test gives

        return Bad

    assert refused_class(define).message == "batch_size set in the code is '500', not a whole number"


def test_the_schema_describes_each_field_and_names_a_secret_without_its_value():
    schema = Every.schema()

    assert schema["title"] == "Every"
    assert schema["required"] == []
    assert schema["additionalProperties"] is False
    assert schema["properties"] == {
        "name": {"type": "string", "default": "orders"},
        "batch_size": {"type": "integer", "default": 500},
        "share": {"type": "number", "default": 0.5},
        "strict": {"type": "boolean", "default": False},
        "region": {"enum": ["eu", "in"], "default": "in"},
        "level": {"enum": [1, 2, 3], "default": 2},
        "note": {"type": ["string", "null"], "default": None},
        "limit": {"type": ["integer", "null"], "default": 10},
        "token": {"type": "string", "writeOnly": True, "x-fcon-secret": "crm_token"},
    }


def test_the_schema_lists_a_field_without_a_default_as_required():
    class Optional(fc.Settings):
        region: Literal["eu", "in"] | None

    assert NeedsRegion.schema()["required"] == ["region"]
    assert Optional.schema()["properties"]["region"] == {"enum": ["eu", "in", None]}


def test_a_field_without_a_default_shows_a_typical_example():
    class Counted(fc.Settings):
        tries: int
        ratio: float | None = None

    assert (
        refused("setting-wrong-type", Counted.resolve, environment={"tries": "x"}).fix
        == "Give a whole number, such as 1."
    )
    assert Counted.resolve(environment={"tries": "1"}).values.ratio is None
    error = refused("setting-wrong-type", Counted.resolve, environment={"tries": "1", "ratio": "x"})
    assert error.fix == "Give a number, such as 1.5."


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("name", " shop "),
        ("batch_size", "200"),
        ("share", "2"),
        ("strict", "yes"),
        ("region", "eu"),
        ("level", "3"),
        ("note", ""),
        ("limit", "none"),
        ("limit", "7"),
    ],
)
def test_a_text_checked_against_its_schema_property_is_the_value_the_environment_would_give(name: str, text: str):
    property_schema = Every.schema()["properties"][name]

    assert environment_value(name, property_schema, text) == getattr(
        Every.resolve(environment={name: text}, secrets=SECRETS).values, name
    )


def test_a_text_not_of_its_schema_propertys_kind_is_refused_saying_what_is_expected():
    property_schema = Every.schema()["properties"]["batch_size"]

    error = refused("setting-wrong-type", environment_value, "batch_size", property_schema, "many")

    assert error.message == "batch_size set for the environment is 'many', not a whole number"


def test_a_text_for_a_secrets_schema_property_is_refused():
    property_schema = Every.schema()["properties"]["token"]

    error = refused("secret-set-as-setting", environment_value, "token", property_schema, "abcd")

    assert "crm_token" in error.message


@pytest.mark.parametrize("name", ["read.api_key", "write.api_key"])
def test_a_secret_named_like_a_sides_stored_secret_is_refused(name: str):
    # A side's secrets are stored as "read.<name>" and "write.<name>"; a secret named so would be given the other's.
    refused("secret-name-of-a-side", fc.Secret, name)


class SignsIn(fc.Settings):
    """A connection whose client id and secret are the worker's alone."""

    base_url: str = "https://pos.example.test"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")


def test_a_field_the_worker_alone_is_given_need_not_have_a_value():
    values = SignsIn.resolve(worker_only=frozenset({"client_id", "client_secret"})).values

    assert not hasattr(values, "client_id")


def test_a_secret_the_worker_alone_is_given_has_no_value_to_reveal():
    values = SignsIn.resolve(worker_only=frozenset({"client_id", "client_secret"})).values

    assert refused("secret-without-value", values.client_secret.reveal).where == "client-secret"


def test_settings_print_without_a_field_the_worker_alone_is_given():
    values = SignsIn.resolve(worker_only=frozenset({"client_id", "client_secret"})).values

    assert repr(values) == "SignsIn(base_url='https://pos.example.test', client_secret=Secret('client-secret'))"


def test_a_field_the_worker_alone_is_given_still_takes_a_value_given():
    values = SignsIn.resolve(
        environment={"client_id": "shop"}, worker_only=frozenset({"client_id", "client_secret"})
    ).values

    assert values.client_id == "shop"
