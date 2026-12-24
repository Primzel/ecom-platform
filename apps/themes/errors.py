"""Errors raised by the themes app. Messages never include tenant names, file contents or keys."""


class ThemeError(Exception):
    """Base class for every themes error. `path` optionally names the package entry at fault, kept out of the
    message so the message stays fixed text."""

    def __init__(self, *args, path=None):
        super().__init__(*args)
        self.path = path


class ManifestInvalid(ThemeError):
    """theme.json is missing, malformed or breaks a rule."""


class PackageInvalid(ThemeError):
    """The package archive breaks a rule: a path, a file type, a size or a template tag library."""


class SignatureInvalid(ThemeError):
    """The signature is missing, malformed, made with an untrusted key or a key of the wrong tier, or does not match."""


class VersionExists(ThemeError):
    """A published version is immutable: it can never be written again."""


class VersionNotFound(ThemeError):
    """The store has no such theme version."""


class ThemeUnavailable(ThemeError):
    """A theme version could not be fetched, verified or unpacked into the local cache."""


class IncompatiblePlatform(ThemeError):
    """The theme's `platform` range does not include this platform's version."""


class PinConflict(ThemeError):
    """A change would break a pin: a stale lock version, or revoking or disallowing what a tenant is pinned to."""


class NotAllowed(ThemeError):
    """The version is not approved, or the theme is not allowed for this tenant."""


class ScannerUnavailable(ThemeError):
    """The malware scanner could not give a verdict (unreachable, timed out, misconfigured or an unreadable reply)."""


class ScanTooLarge(ThemeError):
    """A package or one of its files is over the scanner's size limit, so it cannot be scanned (never treated as clean)."""


class UploadRejected(ThemeError):
    """A store upload failed a cheap request-time check (size, zip magic bytes). Nothing is stored."""


class LimitExceeded(ThemeError):
    """A subscription limit (upload rate, number of themes, versions kept) would be exceeded."""


class ReviewSandboxUnavailable(ThemeUnavailable):
    """The store version under review in the sandbox could not be loaded. Never falls back to another version: the
    middleware answers 503 instead, so a reviewer never approves what they did not see."""
