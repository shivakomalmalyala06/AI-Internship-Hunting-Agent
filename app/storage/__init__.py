"""Google Drive artifact storage and delivery orchestration (Phase 8).

Delivery exports are loaded lazily to avoid a circular import between the Gmail
client and the storage package initialiser.
"""

from app.storage.drive_client import (
    DriveClient,
    DriveError,
    DriveFile,
    DriveFolder,
    GoogleDriveClient,
    MockDriveClient,
    build_drive_client,
)
from app.storage.google_auth import (
    DEFAULT_GOOGLE_SCOPES,
    DRIVE_FILE_SCOPE,
    GMAIL_SEND_SCOPE,
    GoogleCredentialError,
    load_google_credentials,
)

_LAZY_DELIVERY_EXPORTS = {
    "deliver_run_artifacts",
    "delivery_failure_messages",
    "summarize_delivery_status",
}


def __getattr__(name: str):
    if name in _LAZY_DELIVERY_EXPORTS:
        from app.storage import delivery

        return getattr(delivery, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DEFAULT_GOOGLE_SCOPES",
    "DRIVE_FILE_SCOPE",
    "GMAIL_SEND_SCOPE",
    "DriveClient",
    "DriveError",
    "DriveFile",
    "DriveFolder",
    "GoogleCredentialError",
    "GoogleDriveClient",
    "MockDriveClient",
    "build_drive_client",
    "deliver_run_artifacts",
    "delivery_failure_messages",
    "load_google_credentials",
    "summarize_delivery_status",
]
