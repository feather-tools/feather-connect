"""A connector's settings and secrets: typed fields in code, values from three layers (#49 point 4; R1.9, R1.10).

A `Settings` subclass declares fields with annotations and defaults (`batch_size: int = 500`):
`str`, `int`, `float`, `bool`, a `Literal` of texts or numbers, `Secret`, or any of them
`| None`. The fields are read when the class is made, so a field of a type the hub cannot set is
refused at import. `resolve` gives each field its value from the environment, else the project
(`fcon.toml`), else the code's default, with the layer that set it; an environment's value is
text and is converted to the field's type. A secret is a name: its value comes only from the
environment's secrets, never from the code or the project, and it always prints masked. One
declared `Secret | None` may be left unset, and is then None; any other without a value is refused.
`schema` describes the fields as JSON Schema, for the catalog. Design decision 4.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import NoneType, UnionType
from typing import Any, ClassVar, Literal, Self, Union, cast, get_args, get_origin, get_type_hints

from fcon_sdk.errors import FlowCodeError

type Kind = Literal["text", "integer", "number", "boolean", "choice", "secret"]

_WHOLE_NUMBER = re.compile(r"-?\d{1,18}")
_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0"})
_NONE = frozenset({"", "none"})
_SCHEMA_TYPES: dict[str, str] = {"text": "string", "integer": "integer", "number": "number", "boolean": "boolean"}
_EXPECTED: dict[str, str] = {
    "text": "a text",
    "integer": "a whole number",
    "number": "a number",
    "boolean": "true or false",
}
_EXAMPLES: dict[str, object] = {"text": "a text", "integer": 1, "number": 1.5, "boolean": True}
_MASK = "****"


class Layer(StrEnum):
    """Who set a setting's value in force: the code's default, the project, or the environment."""

    CODE = "code"
    PROJECT = "project"
    ENVIRONMENT = "environment"


_SET_IN = {Layer.CODE: "in the code", Layer.PROJECT: "in the project", Layer.ENVIRONMENT: "for the environment"}


@dataclass(frozen=True)
class Secret:
    """A secret, by its name; the hub gives it its value for a task. Its value never prints."""

    name: str
    _value: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Refuses a name a side's secret is stored under, "read.<name>" or "write.<name>": it would be given that side's."""
        if self.name.startswith(("read.", "write.")):
            raise FlowCodeError(
                "secret-name-of-a-side",
                self.name,
                f"the secret {self.name} is named as a side's secret is stored",
                "Name it without the read. or write. start: a connector package's sides add those themselves.",
            )

    def with_value(self, value: str) -> Self:
        """The same secret, holding its value: only the hub, or a local run, calls this."""
        return type(self)(self.name, value)

    def reveal(self) -> str:
        """The secret's value, for the call that needs it; never log or store it.

        Raises `FlowCodeError` when the secret has no value here.
        """
        if self._value is None:
            raise FlowCodeError(
                "secret-without-value",
                self.name,
                f"the secret {self.name} has no value here",
                f"Set the value of {self.name} for the environment, or in fcon.local.toml.",
            )
        return self._value

    def __repr__(self) -> str:
        return f"Secret({self.name!r})" if self._value is None else f"Secret({self.name!r}, {_MASK!r})"

    __str__ = __repr__


class _Missing:
    """The default of a field that has none."""


_NO_DEFAULT = _Missing()


@dataclass(frozen=True)
class SettingField:
    """One field of a `Settings` class: its kind, a choice's options, whether it may be None, its default."""

    name: str
    kind: Kind
    options: tuple[str | int, ...] = ()
    optional: bool = False
    default: object = _NO_DEFAULT

    @property
    def has_default(self) -> bool:
        """Whether the code gives the field a default."""
        return self.default is not _NO_DEFAULT

    @property
    def expected(self) -> str:
        """What a value of the field is, as a phrase: "a whole number", "one of eu or in"."""
        if self.kind == "choice":
            spelled = [str(option) for option in self.options]
            return "one of " + (
                " or ".join(spelled) if len(spelled) < 3 else ", ".join(spelled[:-1]) + " or " + spelled[-1]
            )
        return _EXPECTED.get(self.kind, "a secret")

    @property
    def example(self) -> object:
        """A value of the field to show in a fix: its default when it has one."""
        if self.has_default and self.default is not None:
            return self.default
        return self.options[0] if self.kind == "choice" else _EXAMPLES[self.kind]


def _plain(annotation: object) -> tuple[object, bool]:
    """The annotation without its `| None`, and whether it had one."""
    if get_origin(annotation) in (Union, UnionType) and NoneType in get_args(annotation):
        rest = [each for each in get_args(annotation) if each is not NoneType]
        return (rest[0] if len(rest) == 1 else annotation), True
    return annotation, False


def _kind(annotation: object) -> tuple[Kind, tuple[str | int, ...]] | None:
    """The field kind an annotation declares, with a choice's options; None for one the hub cannot set."""
    simple: dict[object, Kind] = {str: "text", int: "integer", float: "number", bool: "boolean", Secret: "secret"}
    if annotation in simple:
        return simple[annotation], ()
    options = get_args(annotation)
    if get_origin(annotation) is Literal and all(isinstance(o, str | int) and not isinstance(o, bool) for o in options):
        return "choice", options
    return None


def _read_field(owner: str, name: str, annotation: object, default: object) -> SettingField:
    """One field of a settings class, from its annotation and default.

    Raises `FlowCodeError` for a type the hub cannot set, or a secret without a name.
    """
    plain, optional = _plain(annotation)
    found = _kind(plain)
    if found is None:
        raise FlowCodeError(
            "setting-type-not-supported",
            f"{owner}.{name}",
            f"{name} is a {annotation}, which an operator cannot set",
            "Use str, int, float, bool, a Literal of texts or numbers, or Secret, or one of them | None.",
        )
    kind, options = found
    if kind == "secret" and not isinstance(default, Secret):
        raise FlowCodeError(
            "secret-without-name",
            f"{owner}.{name}",
            f"{name} is a secret with no name",
            f'Name it with a default, such as {name}: Secret = Secret("{name}").',
        )
    return SettingField(name, kind, options, optional, default)


def _from_text(each: SettingField, text: str) -> object:
    """An environment's text as the field's type; `_NO_DEFAULT` when it is not one.

    For a field that may be None, "none" or nothing is None, except for a text field, whose text
    is always kept as it is.
    """
    if each.optional and each.kind != "text" and text.strip().lower() in _NONE:
        return None
    match each.kind:
        case "integer":
            return int(text) if _WHOLE_NUMBER.fullmatch(text.strip()) else _NO_DEFAULT
        case "number":
            try:
                return float(text)
            except ValueError:
                return _NO_DEFAULT
        case "boolean":
            word = text.strip().lower()
            return True if word in _TRUE else False if word in _FALSE else _NO_DEFAULT
        case "choice":
            return next((option for option in each.options if str(option) == text.strip()), _NO_DEFAULT)
        case _:  # a text
            return text


def _is_of_kind(each: SettingField, value: object) -> bool:
    """Whether a typed value (from the code or the project) is one of the field's kind."""
    if value is None:
        return each.optional
    match each.kind:
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return isinstance(value, int | float) and not isinstance(value, bool)
        case "boolean":
            return isinstance(value, bool)
        case "choice":
            return not isinstance(value, bool) and value in each.options
        case "secret":
            return isinstance(value, Secret)
        case _:  # a text
            return isinstance(value, str)


def _checked(owner: str, each: SettingField, value: object, layer: Layer) -> object:
    """A value one layer gives the field, in the field's type.

    Raises `FlowCodeError` for a secret set as a setting, or a value not of the field's kind.
    """
    where = f"{owner}.{each.name}"
    if each.kind == "secret" and layer is not Layer.CODE:
        name = each.default.name if isinstance(each.default, Secret) else each.name
        raise FlowCodeError(
            "secret-set-as-setting",
            where,
            f"{each.name} is the secret {name}, and a value for it is set {_SET_IN[layer]}",
            f"Never write a secret's value in a setting: set the value of the secret {name} for the environment, "
            "or in fcon.local.toml.",
        )
    typed = _from_text(each, value) if layer is Layer.ENVIRONMENT and isinstance(value, str) else value
    if typed is _NO_DEFAULT or not _is_of_kind(each, typed):
        raise FlowCodeError(
            "setting-wrong-type",
            where,
            f"{each.name} set {_SET_IN[layer]} is {value!r}, not {each.expected}",
            f"Give {each.expected}, such as {each.example!r}.",
        )
    return float(typed) if each.kind == "number" and isinstance(typed, int) else typed


def _schema_of(each: SettingField) -> dict[str, Any]:
    """One field's JSON Schema: its type or options, None allowed when optional, its default."""
    if each.kind == "secret":
        name = each.default.name if isinstance(each.default, Secret) else each.name
        return {"type": ["string", "null"] if each.optional else "string", "writeOnly": True, "x-fcon-secret": name}
    if each.kind == "choice":
        schema: dict[str, Any] = {"enum": [*each.options, None] if each.optional else list(each.options)}
    else:
        kind = _SCHEMA_TYPES[each.kind]
        schema = {"type": [kind, "null"] if each.optional else kind}
    if each.has_default:
        schema["default"] = each.default
    return schema


@dataclass(frozen=True)
class Resolved[S: "Settings"]:
    """A connector's settings in force: the values, and the layer that set each, by field name."""

    values: S
    layers: dict[str, Layer]


class Settings:
    """The base of a connector's settings: subclass it with typed fields and their defaults.

    Making an instance checks each value as the code's; `resolve` takes them from the layers.
    """

    setting_fields: ClassVar[tuple[SettingField, ...]] = ()

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        hints = get_type_hints(cls)
        cls.setting_fields = tuple(
            _read_field(cls.__name__, name, hint, getattr(cls, name, _NO_DEFAULT))
            for name, hint in hints.items()
            if get_origin(hint) is not ClassVar and name != "setting_fields"
        )
        for each in cls.setting_fields:
            if each.has_default:
                _checked(cls.__name__, each, each.default, Layer.CODE)

    def __init__(self, **values: object) -> None:
        names = {each.name for each in self.setting_fields}
        if unknown := sorted(set(values) - names):
            raise _unknown(type(self), Layer.CODE, unknown[0])
        for each in self.setting_fields:
            value = values.get(each.name, each.default)
            if value is _NO_DEFAULT:
                raise _without_value(type(self), each)
            setattr(self, each.name, _checked(type(self).__name__, each, value, Layer.CODE))

    def __repr__(self) -> str:
        shown = ", ".join(  # a field the worker alone is given may have no value here (`resolve`)
            f"{each.name}={getattr(self, each.name)!r}" for each in self.setting_fields if hasattr(self, each.name)
        )
        return f"{type(self).__name__}({shown})"

    @classmethod
    def schema(cls) -> dict[str, Any]:
        """The fields as a JSON Schema object (draft 2020-12), a secret by its name only."""
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": cls.__name__,
            "type": "object",
            "properties": {each.name: _schema_of(each) for each in cls.setting_fields},
            "required": [each.name for each in cls.setting_fields if not each.has_default],
            "additionalProperties": False,
        }

    @classmethod
    def resolve(
        cls,
        *,
        project: Mapping[str, object] | None = None,
        environment: Mapping[str, str] | None = None,
        secrets: Mapping[str, str] | None = None,
        worker_only: Collection[str] = frozenset(),
    ) -> Resolved[Self]:
        """Each field's value in force, from the environment, else the project, else the code; a secret from `secrets`.

        A field named in `worker_only` is one a sign-in's worker alone is given (oauth2-tokens,
        design decision 6): with no value, a setting is left without one, and a secret holds none.
        Raises `FlowCodeError`, naming the setting, its layer and the fix, for a name the class
        does not have, a value of the wrong type, a secret's value set as a setting, or another
        setting or secret with no value.
        """
        given = {Layer.ENVIRONMENT: environment or {}, Layer.PROJECT: project or {}}
        names = {each.name for each in cls.setting_fields}
        for layer, values in given.items():
            if unknown := sorted(set(values) - names):
                raise _unknown(cls, layer, unknown[0])
        chosen: dict[str, object] = {}
        layers: dict[str, Layer] = {}
        for each in cls.setting_fields:
            if each.kind == "secret":
                if each.name in worker_only and cast(Secret, each.default).name not in (secrets or {}):
                    continue  # its default, a secret with no value
                chosen[each.name] = _secret_value(cls, each, given, secrets or {})
                layers[each.name] = Layer.ENVIRONMENT
                continue
            layer = next((layer for layer, values in given.items() if each.name in values), Layer.CODE)
            if layer is Layer.CODE and not each.has_default:
                if each.name in worker_only:
                    continue
                raise _without_value(cls, each)
            raw = given[layer][each.name] if layer is not Layer.CODE else each.default
            chosen[each.name] = _checked(cls.__name__, each, raw, layer)
            layers[each.name] = layer
        resolved = cls.__new__(cls)  # each value is checked already, and a worker's field may have none
        for name, value in chosen.items():
            setattr(resolved, name, value)
        return Resolved(resolved, layers)


def _secret_value(
    cls: type[Settings], each: SettingField, given: Mapping[Layer, Mapping[str, object]], secrets: Mapping[str, str]
) -> Secret | None:
    """A secret field's secret, holding its value from `secrets`; None for a `Secret | None` field without one.

    Refused when a layer sets it as a setting, or when a field that needs a value has none.
    """
    for layer, values in given.items():
        if each.name in values:
            _checked(cls.__name__, each, values[each.name], layer)
    secret = each.default
    assert isinstance(secret, Secret)  # noqa: S101  # read with the class: a secret field always names one
    if secret.name not in secrets and each.optional:
        return None
    if secret.name not in secrets:
        raise FlowCodeError(
            "secret-without-value",
            f"{cls.__name__}.{each.name}",
            f"the secret {secret.name} has no value",
            f"Set the value of {secret.name} for the environment, or in fcon.local.toml.",
        )
    return secret.with_value(secrets[secret.name])


def _field_of_schema(name: str, property_schema: Mapping[str, Any]) -> SettingField:
    """The field one property of `Settings.schema()` describes: the inverse of `_schema_of`."""
    default = property_schema.get("default", _NO_DEFAULT)
    if "x-fcon-secret" in property_schema:
        optional = "null" in cast(list[str] | str, property_schema.get("type", ""))
        return SettingField(name, "secret", (), optional, Secret(str(property_schema["x-fcon-secret"])))
    if "enum" in property_schema:
        options = cast(list[str | int | None], property_schema["enum"])
        chosen = tuple(option for option in options if option is not None)
        return SettingField(name, "choice", chosen, None in options, default)
    spelled = property_schema["type"]
    types = cast(list[str], spelled) if isinstance(spelled, list) else [cast(str, spelled)]
    kind = next(kind for kind, schema_type in _SCHEMA_TYPES.items() if schema_type in types)
    return SettingField(name, cast(Kind, kind), (), "null" in types, default)


def environment_value(name: str, property_schema: Mapping[str, Any], text: str) -> object:
    """The value `text` gives the setting `name` its schema property describes, as the environment's layer would.

    The server checks an operator's value with it, so what the server takes the host takes too
    (connection-secrets decision 2). Raises `FlowCodeError` for a text not of the setting's kind,
    and for a secret's property, whose value is never a setting.
    """
    return _checked(name, _field_of_schema(name, property_schema), text, Layer.ENVIRONMENT)


def _unknown(cls: type[Settings], layer: Layer, name: str) -> FlowCodeError:
    """The error for a setting `name` that `cls` does not have, set in `layer`."""
    known = ", ".join(each.name for each in cls.setting_fields) or "none"
    return FlowCodeError(
        "unknown-setting",
        f"{cls.__name__}.{name}",
        f"{name} is set {_SET_IN[layer]}, and {cls.__name__} has no such setting",
        f"Remove it, or use one of {cls.__name__}'s settings: {known}.",
    )


def _without_value(cls: type[Settings], each: SettingField) -> FlowCodeError:
    """The error for a setting no layer gives a value and the code gives no default."""
    return FlowCodeError(
        "setting-without-value",
        f"{cls.__name__}.{each.name}",
        f"{each.name} has no value",
        f"Give it a default in the code, a value in fcon.toml, or a value for the environment: {each.expected}.",
    )
