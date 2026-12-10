"""Errors safe to return to the local trading UI."""


class Rejected(Exception):
    """The request was definitively rejected or never submitted."""


class Uncertain(Exception):
    """The venue may have received the request."""
