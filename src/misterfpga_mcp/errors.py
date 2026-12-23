"""Errors the model or the user can act on.

``MisterError`` is a ``ToolError``, so its message reaches the model as the
tool's result (is_error) instead of an "internal error". Every message should
say what happened *and* what to do about it, in a sentence a person could read.
"""

from __future__ import annotations

from mcp.server.mcpserver.exceptions import ToolError


class MisterError(ToolError):
    """Something about the request or the MiSTer that the caller can act on."""


class Unavailable(MisterError):
    """A backend this call needs (Zaparoo, SSH) isn't reachable or isn't set up for that host."""


class CannotTell(MisterError):
    """Whether something is running on that MiSTer couldn't be read, so nothing may assume it is in the menu."""


class MethodMissing(MisterError):
    """Zaparoo has no such method (JSON-RPC -32601): it is older than what this server needs.

    Deliberately not a ZaparooError. Those handlers explain why one *request* failed ("that game isn't in the
    library any more"), which would be wrong here; this one passes through them with its own sentence.
    """


class Forbidden(MisterError):
    """Zaparoo says this client may not make that call (``data.category`` "forbidden").

    Not a ZaparooError, for MethodMissing's reason: a handler's "that game isn't there" would be wrong.
    """


class ZaparooError(MisterError):
    """Zaparoo Core answered with an error. ``category`` is its error.data.category, when it sent one."""

    def __init__(
        self, message: str, category: str | None = None, reason: str | None = None, code: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.category = category
        self.reason = reason
