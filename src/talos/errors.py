"""Explicit TALOS exceptions. Messages must never include content or secret values."""


class TalosError(Exception):
    """Base class for expected TALOS failures."""


class ConfigError(TalosError):
    """Configuration is missing, unreadable or invalid."""


class StorageRootError(TalosError):
    """The four storage roots are not safely separated."""


class ContextAccessError(TalosError):
    """Context could not be read safely."""


class GrantError(TalosError):
    """A disclosure grant operation was rejected."""


class DispatchError(TalosError):
    """A dispatch request or provider wiring is invalid."""
