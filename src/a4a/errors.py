"""One user-facing failure type, printed as `a4a: message`."""


class Failure(Exception):
    """Stop with a message the user can act on."""
