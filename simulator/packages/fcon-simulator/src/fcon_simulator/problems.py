"""A problem the simulator cannot start with, said the way the product's error helper says one.

What is wrong and what to do, printed without a traceback (design decision 8); the settings
(`SettingsError`) and the state file (`StoreError`) each raise their own kind.
"""


class Problem(Exception):
    """Something the simulator cannot start with: what is wrong, and what to do."""

    def __init__(self, what: str, todo: str) -> None:
        super().__init__(what)
        self.what = what
        self.todo = todo

    def text(self) -> str:
        """The message as printed: "error: <what>", then what to do on an indented line."""
        return f"error: {self.what}\n  {self.todo}"
