"""Google Drive upload integration with idempotent folder/file handling (Phase 8).

The client never shares files publicly.  Upload failures are raised as
:class:`DriveError` and are isolated per artifact by the delivery orchestrator.
"""

from __future__ import annotations

import hashlib
import mimetypes
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

from app.storage.google_auth import DRIVE_FILE_SCOPE, GoogleCredentialError, load_google_credentials
from app.utils.logging import redact_pii_text

FOLDER_MIME = "application/vnd.google-apps.folder"
_EXPLICIT_MIME_TYPES = {
    ".md": "text/markdown",
    ".json": "application/json",
    ".html": "text/html",
    ".csv": "text/csv",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class DriveError(RuntimeError):
    """Raised when a Drive folder or upload operation fails safely."""


@dataclass
class DriveFolder:
    id: str
    name: str
    web_view_link: str = ""


@dataclass
class DriveFile:
    id: str
    name: str
    web_view_link: str = ""


class DriveClient(Protocol):
    """Minimal Drive interface used by the delivery layer."""

    def ensure_folder(self, path: Sequence[str]) -> DriveFolder: ...

    def upload_file(
        self,
        local_path: str | Path,
        folder_id: str,
        *,
        name: str = "",
        mime_type: str = "",
    ) -> DriveFile: ...

    def folder_link(self, folder_id: str) -> str: ...


def guess_mime_type(path: str | Path) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in _EXPLICIT_MIME_TYPES:
        return _EXPLICIT_MIME_TYPES[suffix]
    guessed, _encoding = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _escape_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _default_media_factory(path: Path, mime_type: str) -> Any:
    try:
        from googleapiclient.http import MediaFileUpload  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DriveError(
            "google-api-python-client is not installed; cannot upload to Drive."
        ) from exc
    return MediaFileUpload(str(path), mimetype=mime_type, resumable=False)


def _execute(request: Any) -> dict[str, Any]:
    if hasattr(request, "execute"):
        return request.execute()
    if isinstance(request, dict):
        return request
    raise DriveError("Drive API request did not return an executable or result object.")


def _is_transient_drive_error(exc: Exception) -> bool:
    """Return True for retryable Drive/transport failures (429, 5xx, timeouts)."""
    status = (
        getattr(exc, "status_code", None)
        or getattr(getattr(exc, "resp", None), "status", None)
        or getattr(exc, "code", None)
    )
    if status is not None:
        try:
            return int(status) in {429, 500, 502, 503, 504}
        except (TypeError, ValueError):
            return False
    text = str(exc).lower()
    return any(
        token in text
        for token in (
            "429",
            "500",
            "502",
            "503",
            "504",
            "rate limit",
            "temporarily unavailable",
            "timeout",
            "timed out",
        )
    )


class GoogleDriveClient:
    """Thin Google Drive v3 wrapper with per-path folder caching.

    Provide ``service`` in tests to avoid importing Google client libraries.
    """

    def __init__(
        self,
        *,
        credentials: Any | None = None,
        service: Any | None = None,
        media_factory: Callable[[Path, str], Any] | None = None,
        root_folder: str = "Internship-Agent",
        max_retries: int = 3,
        sleep_fn: Callable[[float], None] = time.sleep,
        redaction_terms: Sequence[str] = (),
    ) -> None:
        self._credentials = credentials
        self._service = service
        self._media_factory = media_factory or _default_media_factory
        self.root_folder = root_folder
        self.max_retries = max(1, int(max_retries))
        self._sleep = sleep_fn
        self._redaction_terms = tuple(
            term.strip() for term in redaction_terms if term and term.strip()
        )
        self._folder_cache: dict[tuple[str, str], DriveFolder] = {}

    def describe(self) -> str:
        return f"google_drive:{self.root_folder}"

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service
        if self._credentials is None:
            raise DriveError("Google Drive credentials are not configured.")
        try:
            from googleapiclient.discovery import build  # type: ignore[import-not-found]
        except ImportError as exc:
            raise DriveError(
                "google-api-python-client is not installed; cannot upload to Drive."
            ) from exc
        self._service = build(
            "drive", "v3", credentials=self._credentials, cache_discovery=False
        )
        return self._service

    def _retry(self, operation: Callable[[], Any], *, label: str) -> Any:
        """Run an idempotent Drive operation with capped exponential backoff."""
        for attempt in range(self.max_retries):
            try:
                return operation()
            except DriveError as exc:
                if not _is_transient_drive_error(exc) or attempt + 1 >= self.max_retries:
                    raise
                self._sleep(min(4.0, 0.5 * (2**attempt)))
            except Exception as exc:
                safe_error = redact_pii_text(
                    str(exc), self._redaction_terms
                )[:300]
                if not _is_transient_drive_error(exc):
                    raise DriveError(f"{label}: {safe_error}") from None
                if attempt + 1 >= self.max_retries:
                    raise DriveError(
                        f"{label} after {self.max_retries} attempt(s): {safe_error}"
                    ) from None
                self._sleep(min(4.0, 0.5 * (2**attempt)))
        raise DriveError(f"{label} failed safely.")

    def _find_folder_once(self, name: str, parent_id: str) -> DriveFolder | None:
        parent = parent_id or "root"
        query = (
            f"name = '{_escape_query(name)}' and "
            f"mimeType = '{FOLDER_MIME}' and "
            f"'{_escape_query(parent)}' in parents and trashed = false"
        )
        result = _execute(
            self._get_service()
            .files()
            .list(q=query, spaces="drive", pageSize=1, fields="files(id,name,webViewLink)")
        )
        files = result.get("files", []) if isinstance(result, dict) else []
        if not files:
            return None
        found = files[0]
        return DriveFolder(
            id=str(found.get("id", "")),
            name=str(found.get("name", name)),
            web_view_link=str(found.get("webViewLink", "")),
        )

    def _create_folder_once(self, name: str, parent_id: str) -> DriveFolder:
        parent = parent_id or "root"
        result = _execute(
            self._get_service()
            .files()
            .create(
                body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]},
                fields="id,name,webViewLink",
            )
        )
        folder_id = str(result.get("id", ""))
        if not folder_id:
            raise DriveError("Drive did not return an id for a created folder.")
        return DriveFolder(
            id=folder_id,
            name=str(result.get("name", name)),
            web_view_link=str(result.get("webViewLink", ""))
            or self.folder_link(folder_id),
        )

    def ensure_folder(self, path: Sequence[str]) -> DriveFolder:
        """Find or create a nested folder path below the configured root."""
        parent_id = ""
        current: DriveFolder | None = None
        for segment in path:
            text = str(segment).strip()
            if not text:
                continue
            cache_key = (parent_id or "root", text)
            cached = self._folder_cache.get(cache_key)
            if cached is None:
                parent = parent_id or "root"

                def _find_or_create(parent: str = parent, text: str = text) -> DriveFolder:
                    found = self._find_folder_once(text, parent)
                    if found is not None:
                        return found
                    return self._create_folder_once(text, parent)

                cached = self._retry(
                    _find_or_create,
                    label=(
                        "Drive folder operation failed for "
                        f"{redact_pii_text(text, self._redaction_terms)!r}"
                    ),
                )
                self._folder_cache[cache_key] = cached
            parent_id = cached.id
            current = cached
        if current is None:
            raise DriveError("Drive folder path must contain at least one segment.")
        return current

    def _find_file_once(self, name: str, folder_id: str) -> dict[str, Any] | None:
        query = (
            f"name = '{_escape_query(name)}' and "
            f"'{_escape_query(folder_id)}' in parents and trashed = false"
        )
        result = _execute(
            self._get_service()
            .files()
            .list(q=query, spaces="drive", pageSize=1, fields="files(id,name,webViewLink)")
        )
        files = result.get("files", []) if isinstance(result, dict) else []
        return files[0] if files else None

    def _upload_once(
        self,
        path: Path,
        remote_name: str,
        folder_id: str,
        resolved_mime: str,
    ) -> DriveFile:
        media = self._media_factory(path, resolved_mime)
        existing = self._find_file_once(remote_name, folder_id)
        if existing:
            result = _execute(
                self._get_service()
                .files()
                .update(
                    fileId=str(existing.get("id", "")),
                    body={"name": remote_name},
                    media_body=media,
                    fields="id,name,webViewLink",
                )
            )
        else:
            result = _execute(
                self._get_service()
                .files()
                .create(
                    body={"name": remote_name, "parents": [folder_id]},
                    media_body=media,
                    fields="id,name,webViewLink",
                )
            )
        file_id = str(result.get("id", ""))
        if not file_id:
            raise DriveError("Drive did not return an id for an uploaded file.")
        return DriveFile(
            id=file_id,
            name=str(result.get("name", remote_name)),
            web_view_link=str(result.get("webViewLink", ""))
            or f"https://drive.google.com/file/d/{file_id}/view",
        )

    def upload_file(
        self,
        local_path: str | Path,
        folder_id: str,
        *,
        name: str = "",
        mime_type: str = "",
    ) -> DriveFile:
        """Upload or replace a file by name so retries do not create duplicates."""
        path = Path(local_path)
        if not path.is_file():
            raise DriveError(f"Local artifact does not exist: {path.name}")
        remote_name = name or path.name
        resolved_mime = mime_type or guess_mime_type(path)
        return self._retry(
            lambda: self._upload_once(path, remote_name, folder_id, resolved_mime),
            label=(
                "Drive upload failed for "
                f"{redact_pii_text(remote_name, self._redaction_terms)!r}"
            ),
        )

    def folder_link(self, folder_id: str) -> str:
        return f"https://drive.google.com/drive/folders/{folder_id}"


@dataclass
class MockDriveClient:
    """In-memory Drive client for mock mode and unit tests."""

    root_folder: str = "Internship-Agent"
    fail_all: bool = False
    fail_names: set[str] = field(default_factory=set)
    folders: dict[str, DriveFolder] = field(default_factory=dict)
    uploaded: list[tuple[str, str, str]] = field(default_factory=list)

    def describe(self) -> str:
        return f"mock_drive:{self.root_folder}"

    def _id(self, prefix: str, value: str) -> str:
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        return f"{prefix}_{digest}"

    def ensure_folder(self, path: Sequence[str]) -> DriveFolder:
        key = "/".join(str(segment) for segment in path)
        if key not in self.folders:
            folder_id = self._id("folder", key)
            self.folders[key] = DriveFolder(
                id=folder_id,
                name=str(path[-1]),
                web_view_link=self.folder_link(folder_id),
            )
        return self.folders[key]

    def upload_file(
        self,
        local_path: str | Path,
        folder_id: str,
        *,
        name: str = "",
        mime_type: str = "",
    ) -> DriveFile:
        path = Path(local_path)
        remote_name = name or path.name
        if self.fail_all or remote_name in self.fail_names:
            raise DriveError(f"Simulated Drive upload failure for {remote_name!r}.")
        if not path.is_file():
            raise DriveError(f"Local artifact does not exist: {path.name}")
        file_id = self._id("file", f"{folder_id}/{remote_name}")
        link = f"https://drive.google.com/file/d/{file_id}/view"
        self.uploaded.append((str(path), remote_name, link))
        return DriveFile(id=file_id, name=remote_name, web_view_link=link)

    def folder_link(self, folder_id: str) -> str:
        return f"https://drive.google.com/drive/folders/{folder_id}"


def build_drive_client(
    settings: Any,
    *,
    credentials: Any | None = None,
) -> DriveClient | None:
    """Return a Drive client for the current mode, or None when delivery is off.

    In live mode with delivery enabled, unusable Google credentials raise
    :class:`GoogleCredentialError` so the caller can report the exact safe cause
    instead of misclassifying the channel as unconfigured.
    """
    if not getattr(settings, "delivery_enabled", True):
        return None
    if getattr(settings, "mock_mode", True):
        return MockDriveClient(
            root_folder=str(getattr(settings, "google_drive_root_folder", "Internship-Agent"))
        )
    if credentials is None:
        credentials = load_google_credentials(settings, [DRIVE_FILE_SCOPE])
    get_terms = getattr(settings, "get_redaction_terms", None)
    redaction_terms = tuple(get_terms()) if callable(get_terms) else ()
    return GoogleDriveClient(
        credentials=credentials,
        root_folder=str(getattr(settings, "google_drive_root_folder", "Internship-Agent")),
        max_retries=int(getattr(settings, "google_drive_max_retries", 3)),
        redaction_terms=redaction_terms,
    )
