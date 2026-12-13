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


class ProtocolError(TalosError):
    """A message between the executor and the supervisor is invalid."""


class LedgerError(TalosError):
    """A run record could not be read, written or released."""


class StateError(TalosError):
    """The state database or its content files are unusable. Messages carry no values."""


class ConflictError(StateError):
    """A constraint refused the change, for example a repeated id or a different second value."""


class PlanError(TalosError):
    """A plan was refused. Messages name the problem, never keys or content."""


class WorkspaceError(TalosError):
    """The draft workspace or its Git checkpoints refused or failed. Messages carry no draft
    text."""


class PolicyError(TalosError):
    """No grant can make this disclosure allowed. Messages name the rule, never content."""


class SubmissionError(TalosError):
    """A submission was refused. Messages are fixed and never quote the submitted text."""
