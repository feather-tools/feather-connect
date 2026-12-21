"""The connector kit: what a connector package is built with, and how a flow binds it (ADR 0041; R13.13 to R13.17).

A package declares one `ConnectorPackage` with its connection's settings, its `Capabilities`,
its `Stream`s and `Operation`s, a general one taking its key
and change (`General`) from the flow's options, and how its connection signs in (`OAuth2`). A flow binds one by name and gets today's `Source` or
`Destination`, carrying its `Binding`. Never imports the server or the command line.
"""

from fcon_sdk.kit.package import Binding, ConnectorPackage
from fcon_sdk.kit.parts import Capabilities, General, Operation, Stream
from fcon_sdk.kit.sign_in import OAuth2

__all__ = ["Binding", "Capabilities", "ConnectorPackage", "General", "OAuth2", "Operation", "Stream"]
