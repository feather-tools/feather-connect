"""Testing a connection to a web API: each set side's address is asked, signed in as the operator chose (issue #210).

The address itself is asked, not a path, since only a flow knows those. Any answer says the side
was reached, "not found", "busy" and a redirect elsewhere included, which is not followed; a
refused sign-in fails it, as the kit's client raises it, and so does no answer at all. The package host runs it once for each set side.
"""

from fcon_connector_http.calls import Api
from fcon_connector_http.reading import UNAUTHORIZED
from fcon_sdk.boundary.web import PassingAnswer, RedirectedElsewhere
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.connectors import Context

FORBIDDEN = 403  # how many an API answers a wrong key


def check_side(ctx: Context) -> None:
    """Asks the side's address; raises `Fail` with why when nothing answered, and as the kit does for a refused sign-in."""
    api = Api(ctx)
    try:
        answer = api.get(api.url(""))
    except PassingAnswer, RedirectedElsewhere:
        return
    except Retry as err:
        raise Fail(err.reason) from None
    if answer.status == UNAUTHORIZED:
        raise Fail("the address wants a sign-in, and the side is set to none")
    if answer.status == FORBIDDEN:
        raise Fail(f"the address answered {FORBIDDEN}: it refuses the side's sign-in")
