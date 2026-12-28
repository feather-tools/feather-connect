"""The dashboard's Administration pages, as an administrator sees them in the browser: the users, the API
tokens, the audit log and the package registry.

What the pages hold (openspec/changes/dashboard-pages, design decisions 5, 8, 10, 13 and 14):

- The sidebar's group "Administration" has an item for each of the four pages, and so do their tabs. Anyone but an
  administrator is answered 403.
- /users is a table captioned "Users": User (a link to their page), Role, State, ... "Add a user" opens a form
  (`?add=yes`): Name, Role, First password, First password again. It is answered with the user's page.
- /users/<name> has the facts "Role" and "Sees personal data" in a `dl.facts`, a form with a list "Role" and a
  button "Change role", and a button "Give the right to see personal data". A change made since the page was read is
  answered with the page as it is now, 409, its alert naming the user. Its "Password" form has "New password",
  "New password again" and the button "Reset the password"; the answer's `.notice` begins "<name>'s new password
  works for one sign-in".
- /tokens is a table captioned "API tokens": Token, State, Last used, ... "Make a token" opens a form: Name,
  Acts as, Role. Its answer shows the token once, in a `.new-token`. A token's "Revoke" leads to a page that
  confirms it.
- /audit narrows by "By", "Or by name", "Action", "Kind" and "Item"; a table captioned "Audit log": Who, Did,
  Item, ... Each record's "What changed" leads to its page, a table captioned "What changed": Field, Before,
  After.
- /registry is a table captioned "Package indexes" (Address, Credentials) and one captioned "Limits" (Limit, In
  force); "Add an index" opens a form: Address, User name, Password. An index's "Remove" leads to a page that
  confirms it and says when libraries then come from PyPI.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from urllib.parse import quote

from pages.connection_pages import DashboardScreen

USERS, TOKENS, AUDIT, REGISTRY = "/users", "/tokens", "/audit", "/registry"
ADDING = "?add=yes"
FACT = "dl.facts > div:has(dt:text-is('%s')) dd"
PERSONAL_DATA = "Sees personal data"
GIVE_PERSONAL_DATA = "Give the right to see personal data"
RESET = "Reset the password"
NEW_TOKEN = ".new-token code"
A_CALL = "/api/v1/packages"  # what the token is used for: the packages
NEVER = "never"
INDEX, INDEX_USER = "https://packages.example.com/simple/", "ci-reader"
PUBLIC_INDEX = "PyPI"
SECRET = "an-index-password-1"  # noqa: S105 - made up, for the scenarios
CREDENTIALS_REFUSED = "username or password"
PUBLISHES = "Publishes an hour, for each token or user"
OK, UNAUTHORIZED, FORBIDDEN, CONFLICT, REFUSED = 200, 401, 403, 409, 400


def user_path(name):
    return "%s/%s" % (USERS, quote(name, safe=""))


class AdministrationScreen(DashboardScreen):
    """What the four pages share: a labelled field filled or chosen, and a button pressed."""

    def _field(self, label):
        field = self.page.get_by_label(label, exact=True)
        if field.count() != 1:
            raise AssertionError("%d fields %r (expected 1) at %s" % (field.count(), label, self.where()))
        return field

    def _press(self, button):
        self._follow(self.page.get_by_role("button", name=button, exact=True), "buttons %r" % button)

    def _fact(self, name):
        return [" ".join(text.split()) for text in self.page.locator(FACT % name).all_inner_texts()]

    def _cell(self, caption, columns, name, column):
        """The cell of `column` in the row called `name`, or None when there is no such row."""
        rows = self._rows(caption, columns) or []
        return next((row[column] for row in rows if row["name"] == name), None)


class UsersPages(AdministrationScreen):
    """/users and /users/<name>."""

    COLUMNS = {"name": "User", "role": "Role", "state": "State"}  # fmt: skip

    def open(self):
        self._go(USERS)

    def open_user(self, name):
        self._open(user_path(name))

    def refused_problem(self):
        """Why the page was not refused: a 403, with no user listed."""
        listed = self._rows("Users", self.COLUMNS)
        if self.response.status == FORBIDDEN and listed is None:
            return None
        return "expected a 403 and no users, found %r at %s" % (listed, self.where())

    def add(self, name, role, password):
        self._open(USERS + ADDING)
        self._field("Name").fill(name)
        self._field("Role").select_option(role)
        self._field("First password").fill(password)
        self._field("First password again").fill(password)
        self._press("Add user")

    def lists_problem(self, name, role):
        """Why the users page does not list the user with the role, if it does not."""
        self._open(USERS)
        shown = self._cell("Users", self.COLUMNS, name, "role")
        return None if shown == role else "expected %s, %s; found the role %r at %s" % (name, role, shown, self.where())

    def make(self, role):
        """Gives the user of the page open the role."""
        self._field("Role").select_option(role)
        self._press("Change role")

    def shows_role_problem(self, role):
        shown = self._fact("Role")
        return None if shown == [role] else "expected the role %s, shown %r at %s" % (role, shown, self.where())

    def changed_meanwhile_problem(self, name, role):
        """Why the answer does not say that someone else changed the user, whose role is now `role`, if it does not."""
        return self._refused_saying(CONFLICT, ("someone else changed", name)) or self.shows_role_problem(role)

    def reset_password(self, name, password):
        """Gives the user a new password on their page, typed twice."""
        self.open_user(name)
        self._field("New password").fill(password)
        self._field("New password again").fill(password)
        self._press(RESET)

    def reset_said_problem(self, name):
        """Why the page does not say the reset was done, if it does not."""
        said = " ".join(self.page.locator(".notice").all_inner_texts())
        if self.response.status == OK and said.startswith("%s's new password works for one sign-in" % name):
            return None
        return "expected the reset said, found %r at %s" % (said, self.where())

    def give_personal_data(self, name):
        self.open_user(name)
        self._press(GIVE_PERSONAL_DATA)

    def sees_personal_data_problem(self, name):
        self.open_user(name)
        shown = self._fact(PERSONAL_DATA)
        return None if shown == ["yes"] else "expected %r yes, shown %r at %s" % (PERSONAL_DATA, shown, self.where())


class TokensPage(AdministrationScreen):
    """/tokens, and the page that confirms a revoke. The token made is kept for the scenario."""

    COLUMNS = {"name": "Token", "state": "State", "used": "Last used"}

    def __init__(self, world_):
        super().__init__(world_)
        self.name = self.token = None

    def make(self, name):
        self._open(TOKENS + ADDING)
        self._field("Name").fill(name)
        self._field("Role").select_option("operator")
        self._press("Make token")
        shown = self.page.locator(NEW_TOKEN)
        if shown.count() != 1:
            raise AssertionError("no new token shown at %s" % self.where())
        self.name, self.token = name, shown.inner_text().strip()

    def _last_used(self):
        return self._cell("API tokens", self.COLUMNS, self.name, "used")

    def shown_never_used_problem(self):
        used = self._last_used()
        return None if used == NEVER else "expected %s never used, found %r at %s" % (self.name, used, self.where())

    def use(self):
        """The status the API answers a call with the token."""
        answer = self.world.http().get(A_CALL, headers={"Authorization": "Bearer %s" % self.token})
        return answer.status

    def used_problem(self):
        self._open(TOKENS)
        used = self._last_used()
        if used and used.endswith(" UTC"):
            return None
        return "expected when %s was last used, found %r at %s" % (self.name, used, self.where())

    def not_shown_problem(self):
        """Why the tokens page, opened again, still holds the token, if it does."""
        self._open(TOKENS)
        return "the token is on the page again at %s" % self.where() if self.token in self.sources[-1][1] else None

    def revoke(self, name):
        self._open(TOKENS)
        self._follow(self.page.get_by_role("link", name="Revoke %s" % name, exact=True), "Revoke links of %s" % name)
        self._press("Revoke")

    def revoked_problem(self, name):
        state = self._cell("API tokens", self.COLUMNS, name, "state")
        return None if state == "revoked" else "expected %s revoked, found %r at %s" % (name, state, self.where())


class AuditPages(AdministrationScreen):
    """/audit and one record."""

    COLUMNS = {"name": "Who", "did": "Did", "item": "Item"}
    CHANGES = {"name": "Field", "before": "Before", "after": "After"}

    def narrow(self, who, item):
        self._open(AUDIT)
        self._field("Or by name").fill(who)
        self._field("Item").fill(item)
        self._press("Show")

    def listed(self):
        return self._rows("Audit log", self.COLUMNS)

    def open_again(self):
        """What the same address lists, opened anew."""
        self._open(self.page.url)
        return self.listed()

    def change_problem(self, who, name, field, before, after):  # noqa: PLR0913 - who, whose, which field, and both values
        """Why the log does not list `who` changing the user's field from `before` to `after`, if it does not."""
        rows = self.listed()
        if rows != [{"name": who, "did": "changed", "item": "user %s" % name}]:
            return "expected one change of %s by %s, found %r at %s" % (name, who, rows, self.where())
        address = self.page.url
        # The item is in a visually hidden span, which the browser's name sets apart: "What changed : user ...".
        record = re.compile(r"^What changed\s*: user %s$" % re.escape(name))
        self._follow(self.page.get_by_role("link", name=record), "records")
        changes = self._rows("What changed", self.CHANGES)
        where = self.where()
        self._open(address)
        if changes == [{"name": field, "before": before, "after": after}]:
            return None
        return "expected %s from %s to %s, found %r at %s" % (field, before, after, changes, where)


class RegistryPages(AdministrationScreen):
    """/registry, and the page that confirms an index's removal."""

    INDEXES = {"name": "Address", "credentials": "Credentials"}
    LIMITS = {"name": "Limit", "now": "In force"}

    def add(self, address, user="", password=""):
        self._open(REGISTRY + ADDING)
        self._field("Address").fill(address)
        self._field("User name").fill(user)
        self._field("Password").fill(password)
        self._press("Add index")

    def lists_problem(self, listed):
        """Why the page does not list the team's index with its password set (or, `listed` false, not at all)."""
        shown = self._cell("Package indexes", self.INDEXES, INDEX, "credentials")
        expected = "%s, password set" % INDEX_USER if listed else None
        if shown == expected and SECRET not in self.sources[-1][1]:
            return None
        return "expected the credentials %r of %s, found %r at %s" % (expected, INDEX, shown, self.where())

    def remove(self):
        """Follows the index's Remove, and presses the button once the page has said where libraries then come from."""
        self._follow(self.page.get_by_role("link", name="Remove %s" % INDEX, exact=True), "Remove links of %s" % INDEX)
        said = self.page.get_by_role("main").inner_text()
        if "libraries then come from %s" % PUBLIC_INDEX not in said:
            raise AssertionError("not told that libraries then come from %s: %r" % (PUBLIC_INDEX, said))
        self._press("Remove %s" % INDEX)

    def add_with_password_in_address(self):
        self.add(INDEX.replace("https://", "https://%s:%s@" % (INDEX_USER, SECRET)))

    def credentials_refused_problem(self):
        return self._refused_saying(REFUSED, (CREDENTIALS_REFUSED, "own"))

    def secret_shown_problem(self):
        return "the password is on the page at %s" % self.where() if SECRET in self.sources[-1][1] else None

    def allow_publishes(self, count):
        self._open(REGISTRY)
        self._follow(self.page.get_by_role("link", name="Edit %s" % PUBLISHES, exact=True), "Edit links")
        self._field("New limit, a number").fill(str(count))
        self._press("Save")

    def publishes_problem(self, count):
        shown = self._cell("Limits", self.LIMITS, PUBLISHES, "now")
        return None if shown == str(count) else "expected %d publishes, found %r at %s" % (count, shown, self.where())
