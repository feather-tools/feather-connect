"""How each side of a connection signs in, on the connection's page: a card for each side, and the one
form that chooses its kind (spec: sign-in-choice; openspec/changes/http-connector, design decision 3;
the approved mockup and the UI checklist on #210).

Only a connection whose connector package offers a choice has the section "Sign-in". What it holds:

- a card for each side (`section.side`, its `data-side` the side): a badge ("Ready", "Not chosen
  yet", "Not ready" or "Failed"), a link "Choose" or "Change" that opens the form (`?sign_in=<side>`),
  and rows of what is chosen, such as "Signs in with" and "Address";
- the form (`form.sign-in-form`): a radio button for each kind, the address, the fields of every kind,
  of which the page shows only the chosen kind's, a reason, and a button "Save". A field of a kind is
  named `<kind>.<field>`; the address and the reason are every kind's.

A save that works is answered with the connection's page and a notice; a refused one with the form
again, status 400, what to fix in an element with role="alert". The form works with no script.

The page is the scenario's own dashboard's, as the other connection pages' (pages/connection_pages.py).
"""

from pages.connection_pages import REFUSED_STATUSES, SAVE, ConnectionPage
from pages.http_project import API_KEY, BASE_URL, HEADER, KEY_SECRET, NO_SIGN_IN, PASSWORD, PASSWORD_SECRET, USER

CARD = "section.side[data-side=%s]"
BADGE = ".badge"
CHOOSE_LINK = "a[href$='?sign_in=%s']"
FORM = "form.sign-in-form"
KIND_FIELD = "input[name=kind][value=%s]"
NAMED = "[name='%s']"
OF_KIND = "%s.%s"  # a field of a kind, by the kind and the field
REASON = "reason"
SAVED = "Saved how the %s side signs in."

# What a card shows.
READY, NOT_CHOSEN = "Ready", "Not chosen yet"
SIGNS_IN_WITH, ADDRESS = "Signs in with", "Address"
KIND_SHOWN = {NO_SIGN_IN: "No sign-in", API_KEY: "API key", PASSWORD: "User and password"}

# The form's fields, by their labels.
ADDRESS_LABEL, USER_LABEL, PASSWORD_LABEL, REASON_LABEL = "Address of the API", "User", "Password", "Reason"
KEY_LABEL, CLIENT_ID_LABEL = "API key", "Client id"
# The labels of the form's fields a person can see now, the kinds' own radio buttons left out.
_LABELS_SEEN = """form => [...form.elements]
    .filter(field => field.labels && field.labels.length && field.type !== "radio" && field.checkVisibility())
    .map(field => field.labels[0].innerText.trim())"""

# What a refused save says to do.
NOTHING_SAVED = "Nothing was saved."
GIVE_THE_KEY = "Give the API key."
NEEDS_HTTPS = "The address must start with https, because this side signs in there."
KEY_AGAIN = "A new address needs the API key again."


class SignInCard(ConnectionPage):
    """The section "Sign-in" of a connection's page: each side's card, and the form that chooses its kind."""

    def open_path(self, path):
        """Opens another page of the dashboard, such as a run's, and keeps what it was answered."""
        self._open(path)

    # -- the form -------------------------------------------------------------------------

    def _form(self):
        form = self.page.locator(FORM)
        if form.count() != 1:
            raise AssertionError("%d sign-in forms (expected 1) at %s" % (form.count(), self.where()))
        return form

    def open_form(self, name, side):
        """Opens the connection's page and presses the side's Choose or Change."""
        self.open(name)
        link = self._card(side).locator(CHOOSE_LINK % side)
        self._follow(link, "links that choose the %s side's sign-in" % side)

    def pick(self, kind):
        """Picks a kind in the open form."""
        self._form().locator(KIND_FIELD % kind).check()

    def _fill(self, field, value):
        self._form().locator(NAMED % field).fill(value)

    def choose(self, name, side, kind, values, reason):  # noqa: PLR0913 - what the form asks for
        """The operator opens the side's form, picks the kind, fills in `values` (a field's name, without its kind, to
        its value; the fields left out stay as the form shows them) and the reason, and presses Save."""
        self.open_form(name, side)
        self.pick(kind)
        for field, value in values.items():
            self._fill(field if field == BASE_URL else OF_KIND % (kind, field), value)
        self._fill(REASON, reason)
        self._follow(self._form().get_by_role("button", name=SAVE, exact=True), "Save buttons of the sign-in form")

    def choose_key(self, name, side, address, key, reason, header=None):  # noqa: PLR0913 - what the form asks for
        """The operator chooses an API key; an `address`, `key` or `header` of None is not typed."""
        given = {BASE_URL: address, HEADER: header, KEY_SECRET: key}
        self.choose(name, side, API_KEY, {field: value for field, value in given.items() if value is not None}, reason)

    def choose_password(self, name, side, user, password, reason):  # noqa: PLR0913 - what the form asks for
        """The operator chooses a user and password at the address the side has."""
        self.choose(name, side, PASSWORD, {USER: user, PASSWORD_SECRET: password}, reason)

    def fields_seen(self):
        """The labels of the open form's fields a person can see, in order."""
        return self._form().evaluate(_LABELS_SEEN)

    # -- what the page says of a save --------------------------------------------------------

    def saved_problem(self, side):
        """Why the latest save was not taken, if it was not."""
        if self.response is not None and self.response.status == 200 and SAVED % side in self.page.inner_text("body"):
            return None
        return "expected %r; the alert reads %r at %s" % (SAVED % side, self.alert(), self.where())

    def refused_problem(self, says):
        """Why the latest save was not refused, saying `says` and that nothing was saved, if it was not."""
        return self._refused_saying(REFUSED_STATUSES["refused"], (says.lower(), NOTHING_SAVED.lower()))

    # -- a side's card -------------------------------------------------------------------------

    def _card(self, side):
        card = self.page.locator(CARD % side)
        if card.count() != 1:
            raise AssertionError("%d cards of the %s side (expected 1) at %s" % (card.count(), side, self.where()))
        return card

    def card(self, side):
        """What the side's card shows: its badge, and its rows, by what each names."""
        card = self._card(side)
        names, values = card.locator("dt").all_inner_texts(), card.locator("dd").all_inner_texts()
        rows = {name.strip(): " ".join(value.split()) for name, value in zip(names, values, strict=True)}
        return card.locator(BADGE).first.inner_text().strip(), rows

    def ready_problem(self, side, kind, address):
        """Why the side's card does not show it as ready, signing in by `kind` at `address`, if it does not."""
        badge, rows = self.card(side)
        wanted = {SIGNS_IN_WITH: KIND_SHOWN[kind], ADDRESS: address}
        if badge == READY and all(rows.get(name) == value for name, value in wanted.items()):
            return None
        return "expected the %s side %r with %r; its card shows %r with %r" % (side, READY, wanted, badge, rows)

    def nothing_chosen_problem(self, side):
        """Why the side's card does not show that nothing is chosen, if it does not."""
        badge, rows = self.card(side)
        if badge == NOT_CHOSEN and SIGNS_IN_WITH not in rows:
            return None
        return "expected the %s side %r; its card shows %r with %r" % (side, NOT_CHOSEN, badge, rows)
