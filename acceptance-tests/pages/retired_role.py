"""An install from before the developer role was retired, and what its upgrade makes of the role
(users-and-access, "Developers became operators").

No command makes a developer any more, and this version's `fcon db upgrade` applies every upgrade, so
such an install is faked in a database of the scenario's own:

1. The database is upgraded as it is today, and a user and their token are made with `fcon users add` and
   `fcon tokens add`, as operators: the commands refuse a database that is behind, so they come first.
2. The user's and the token's role are set to `developer` directly in their tables, whose CHECK still
   allows it until a later release removes it.
3. The database is set back to before the upgrade ROLE_UPGRADE: its row is deleted from
   `fcon.migration`, the runner's record of what it applied, so `fcon db upgrade` applies it again. That
   upgrade only updates rows, so there is no table or column to undo.

The roles are then read from the tables, not from `fcon users list`: the product takes a role it finds
kept as `developer` for an operator's, so the list would not show an upgrade that changed nothing.
"""

import psycopg

from pages.audit_log import TOKEN_TABLE, USER_TABLE

ROLE_UPGRADE = "20261225T1200Z_developers_become_operators.sql"
DEVELOPER, OPERATOR = "developer", "operator"

_FORGET_UPGRADE = "DELETE FROM fcon.migration WHERE name = %(name)s RETURNING name"
_MAKE_DEVELOPER = {
    USER_TABLE: "UPDATE fcon.user SET role = 'developer' WHERE name = %(name)s RETURNING id",
    TOKEN_TABLE: "UPDATE fcon.api_token SET role = 'developer' WHERE name = %(name)s RETURNING id",
}
_ROLE = {
    USER_TABLE: "SELECT role FROM fcon.user WHERE name = %(name)s",
    TOKEN_TABLE: "SELECT role FROM fcon.api_token WHERE name = %(name)s",
}


class RetiredRole:
    """The scenario's install with a developer in it, and the roles its database keeps."""

    def __init__(self, world, server, audit_log):
        self.world = world
        self.server = server  # pages/server_commands.py: users and tokens, made on the scenario's database
        self.audit_log = audit_log
        self.developers = ()  # (table, name) of the user and the token made developers

    def _query(self, sql, name):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(sql, {"name": name}).fetchall()

    def install_from_before(self):
        """A database of the scenario's own; `has_developer` sets it back to before ROLE_UPGRADE."""
        self.world.own_database(upgraded=True)

    def has_developer(self, user, token):
        """The user and their token, both with the developer role, on the database set back to before ROLE_UPGRADE."""
        self.server.add_token(token, OPERATOR, user)
        self.developers = ((USER_TABLE, user), (TOKEN_TABLE, token))
        for table, name in self.developers:
            assert len(self._query(_MAKE_DEVELOPER[table], name)) == 1, "no %s in %s" % (name, table)
        self.world.screen.note("%s and the token %s given the developer role in the database" % (user, token))
        assert self._query(_FORGET_UPGRADE, ROLE_UPGRADE), "this version has no upgrade %s" % ROLE_UPGRADE
        self.world.screen.note("the database set back to before the upgrade %s" % ROLE_UPGRADE)

    def operators_problem(self, user, token):
        """Why the user and the token are not both kept as operators, if they are not."""
        kept = {name: [row[0] for row in self._query(_ROLE[table], name)]
                for table, name in ((USER_TABLE, user), (TOKEN_TABLE, token))}  # fmt: skip
        return None if kept == {user: [OPERATOR], token: [OPERATOR]} else "the database keeps the roles %r" % kept

    def recorded_problem(self):
        """Why the audit log does not hold both changes, developer to operator, by the upgrade, if it does not."""
        problems = [self.audit_log.role_upgrade_problems(table, name, DEVELOPER, OPERATOR)
                    for table, name in self.developers]  # fmt: skip
        return "; ".join(filter(None, problems)) or None
