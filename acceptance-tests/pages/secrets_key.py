"""The administrator's terminal for changing the key stored secrets are encrypted with
(openspec/changes/reseal-secrets): the server's keys, `fcon secrets reseal`, and what it said.

The server's keys are the two settings every command of the scenario runs with
(pages/connection_commands.py, `keys`): FCON_ENCRYPTION_KEY and, while the key is changed,
FCON_ENCRYPTION_KEY_PREVIOUS. Every key is a random one of the run. The command prints
"sealed 2 secrets again under FCON_ENCRYPTION_KEY." or "no secret was left to seal again.",
a line "not sealed again: ..." for each secret no key opens, and last whether the previous key
can be removed.
"""

import base64
import re
import secrets

from pages import connection_project as cp
from support import stack

RESEAL = ("secrets", "reseal")
BY_FLAG = "--by"
REASON_FLAG = "--reason"
ADMINISTRATOR = "ann"  # who moves the secrets; her password is of no consequence
ADMINISTRATOR_PASSWORD = "blue-harbour-lamp"
COMMAND = "fcon secrets reseal"  # what the audit record's reason starts with
USER_TABLE = "fcon.user"
ADD_INDEX = ("registry", "indexes", "add")
INDEX = "https://packages.example.com/simple/"
INDEX_PASSWORD = "1ndex-passw0rd-0f-the-trial"
PREVIOUS_KEY_SETTING = "FCON_ENCRYPTION_KEY_PREVIOUS"
MOVED = re.compile(r"^sealed (?P<count>\d+) secrets? again under FCON_ENCRYPTION_KEY\.$", re.MULTILINE)
NONE_LEFT = "no secret was left to seal again."
CAN_BE_REMOVED = "FCON_ENCRYPTION_KEY_PREVIOUS can be removed."
NOT_MOVED = "not sealed again: the secret %s of %s "
SET_IT_AGAIN = "fcon connections set-secret %s %s"
AUDITED_AS = "fcon.encryption_key"
COUNT_FIELD = "secrets_sealed_again"
NEEDS_A_PERSON_EXIT = 1


def _new_key():
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


class SecretsKey:
    """The server's keys for secrets, and the move of the stored secrets from one to the other."""

    def __init__(self, world, connections, audit_log):
        self.world = world
        self.connections = connections
        self.audit_log = audit_log
        self.has_administrator = False
        self.moved = None  # what the last move said
        self.shown_before = None  # the secret's row in `fcon connections show` before the move

    def key_changed(self):
        """The server has a new key, the one it had as the previous."""
        old = self.connections.keys[stack.ENCRYPTION_KEY_SETTING]
        self.connections.keys = {stack.ENCRYPTION_KEY_SETTING: _new_key(), PREVIOUS_KEY_SETTING: old}
        self.world.screen.note("the server has a new %s, the old one as %s"
                               % (stack.ENCRYPTION_KEY_SETTING, PREVIOUS_KEY_SETTING))  # fmt: skip

    def previous_key_removed(self):
        """The server has the new key alone."""
        del self.connections.keys[PREVIOUS_KEY_SETTING]
        self.world.screen.note("%s is removed" % PREVIOUS_KEY_SETTING)

    def set_under_a_lost_key(self, connection, secret):
        """The operator's secret, set while the server had a key nobody has any more."""
        kept, self.connections.keys = self.connections.keys, {stack.ENCRYPTION_KEY_SETTING: _new_key()}
        self.connections.has_set_secret(connection, secret, cp.ACCEPTED_KEY)
        self.connections.keys = kept

    def index_added(self):
        """A package index with a password, as an administrator lists it."""
        arguments = [*ADD_INDEX, INDEX, "--username", "ci-reader", "--password"]
        result = self.connections.run(arguments, stdin_text=INDEX_PASSWORD + "\n")
        assert result.ended_well(), "the package index was not added: %r" % result

    def look_at_secret(self, connection, secret):
        """Keeps how the secret shows now, to compare after the move."""
        self.shown_before = self._row(connection, secret)

    def _row(self, connection, secret):
        row, shown = self.connections.row(connection, secret)
        assert row is not None, "the secret %s of %s is not shown\n%s" % (secret, connection, shown)
        return (row.value, row.source, row.version)

    def move(self, reason=None):
        """`fcon secrets reseal --by ann`, an administrator, with the reason when given."""
        if not self.has_administrator:
            arguments = ["users", "add", ADMINISTRATOR, "--admin"]
            added = self.connections.run(arguments, stdin_text=ADMINISTRATOR_PASSWORD + "\n")
            assert added.ended_well(), "the administrator was not added: %r" % added
            self.has_administrator = True
        self.moved = self.connections.run([*RESEAL, BY_FLAG, ADMINISTRATOR, *([REASON_FLAG, reason] if reason else [])])
        return self.moved

    def said_moved(self, count):
        """Why the command did not say that many secrets were moved (0: none was left), if it did not."""
        found = MOVED.search(self.moved.output)
        said = int(found["count"]) if found else 0 if NONE_LEFT in self.moved.output else None
        return None if said == count else "expected %d secrets moved, the command said: %r" % (count, self.moved)

    def said_previous_can_go(self):
        """Why the command did not end well, saying last that the previous key can be removed, if it did not."""
        if self.moved.ended_well() and self.moved.output.rstrip().endswith(CAN_BE_REMOVED):
            return None
        return "expected the previous key said to be removable, got %r" % self.moved

    def named_as_not_moved(self, connection, secret):
        """Why the command did not name the secret as one no key opens, to be set again, if it did not."""
        for line in self.moved.lines():
            if line.startswith(NOT_MOVED % (secret, connection)) and SET_IT_AGAIN % (connection, secret) in line:
                return None if self.moved.exit_code == NEEDS_A_PERSON_EXIT else "exit code %s, not 1" % self.moved.exit_code
        return "the secret %s of %s is not named: %r" % (secret, connection, self.moved)

    def shows_as_before(self, connection, secret):
        """Why the secret's row in `show` is not what it was before the move, if it is not."""
        now = self._row(connection, secret)
        return None if now == self.shown_before else "it showed %r, now %r" % (self.shown_before, now)

    def audit_problems(self, count, reason):
        """Why the audit log has not exactly one record of a move, by the administrator, with that count, the
        command and the reason, if it has not."""
        records = self.audit_log.records()
        [person] = ["user:" + record["row_key"] for record in records
                    if record["table_name"] == USER_TABLE and record["action"] == "insert"]  # fmt: skip
        found = [(record["created_by"], record["after"][COUNT_FIELD], record["reason"]) for record in records
                 if record["table_name"] == AUDITED_AS]  # fmt: skip
        wanted = [(person, count, "%s: %s" % (COMMAND, reason))]
        return None if found == wanted else "expected the moves %r, found %r" % (wanted, found)

    def places_holding_a_secret_or_key(self):
        """Every output, log and audit record that holds the API key or a key for secrets; never the value itself."""
        values = [cp.ACCEPTED_KEY, *self.connections.keys.values()]
        return [place for value in values for place in self.connections.places_holding(value)]
