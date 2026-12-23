"""Expected failures.

Every message is safe to show to a user or a language model: it is written in Turkish,
names files relative to the data root and never contains an absolute path.
"""


class ErpAuditError(Exception):
    """Base class for all anticipated failures."""


class SandboxError(ErpAuditError):
    """The requested path is not allowed or does not exist inside the data root."""


class UnsupportedFormatError(SandboxError):
    """The file extension is not one of the supported formats."""


class FileTooLargeError(SandboxError):
    """The file exceeds the configured size limit."""


class DataFormatError(ErpAuditError):
    """The file as a whole cannot be read (malformed XML, missing columns, DOCTYPE, ...)."""


class InvalidArgumentError(ErpAuditError):
    """A caller supplied an argument that makes no sense for the given file."""
