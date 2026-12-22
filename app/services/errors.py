"""Errors whose message is safe and useful to show to a user or return to the model."""


class DomainError(Exception):
    pass


class NotFoundError(DomainError):
    pass
