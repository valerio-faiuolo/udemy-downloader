"""Exception types."""


class UdlError(Exception):
    """Base error."""


class AuthError(UdlError):
    """Authentication or anti-bot failure."""


class ApiError(UdlError):
    """Unexpected API answer."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class DownloadError(UdlError):
    """Download or post-processing failure."""


class DrmError(DownloadError):
    """DRM pipeline failure (no CDM, license refused, bad media)."""
