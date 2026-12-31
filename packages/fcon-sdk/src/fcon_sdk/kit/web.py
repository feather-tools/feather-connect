"""What a connector's web client answers, for connector authors (ADR 0067): promised stable between versions.

`ctx.http.request(...)` gives a `WebAnswer`: its status, headers and body. A `PassingAnswer` is the
passing error of an answer that may change on its own (the other system is busy or failing), a
`Retry` with its status kept; `RedirectedElsewhere` the lasting error of a redirect a call may not
follow, outside a signed-in side's base address. The code lives in the
package host's own module, which may change: import these names from here.
"""

from fcon_sdk.boundary.web import PassingAnswer, RedirectedElsewhere, WebAnswer

__all__ = ["PassingAnswer", "RedirectedElsewhere", "WebAnswer"]
