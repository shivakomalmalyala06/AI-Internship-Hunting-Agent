"""One-time local OAuth helper for Google Drive and Gmail delivery.

Run this on your own machine, never in CI. It writes a refreshable token JSON that
must be stored as the `GOOGLE_OAUTH_TOKEN_JSON` GitHub Actions secret. The helper
never prints the token contents.

Example:
    python scripts/google_oauth_setup.py \
        --client-secrets ~/Downloads/client_secret_123.json \
        --out ~/google_token.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SCOPES = (
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/gmail.send",
)


def default_output_path() -> Path:
    """Return a default token path outside the repository (the user's home dir)."""
    return Path.home() / "google_token.json"


def repository_root() -> Path:
    """Return the project root containing this helper script."""
    return Path(__file__).resolve().parents[1]


def is_inside_repository(path: Path, root: Path | None = None) -> bool:
    """Return True when ``path`` resolves inside the project repository."""
    root = (root or repository_root()).resolve()
    try:
        path.expanduser().resolve().relative_to(root)
        return True
    except ValueError:
        return False


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--client-secrets",
        required=True,
        type=Path,
        help="Downloaded OAuth Desktop-app client JSON.",
    )
    parser.add_argument(
        "--out",
        default=None,
        type=Path,
        help=(
            "Where to write the authorised-user token JSON (default: "
            "~/google_token.json, outside the repository)."
        ),
    )
    parser.add_argument(
        "--port",
        default=0,
        type=int,
        help="Local redirect port; 0 chooses a free port.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.client_secrets.is_file():
        print(
            f"Client secrets file not found: {args.client_secrets}",
            file=sys.stderr,
        )
        return 2
    output_path = (args.out or default_output_path()).expanduser()
    if is_inside_repository(output_path):
        print(
            "Refusing to write the OAuth token inside the repository. "
            "Choose a path outside the project, for example ~/google_token.json.",
            file=sys.stderr,
        )
        return 2

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print(
            "google-auth-oauthlib is not installed. "
            "Run `python -m pip install -r requirements.txt`.",
            file=sys.stderr,
        )
        return 2

    try:
        client_config = json.loads(args.client_secrets.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read client secrets JSON: {exc}", file=sys.stderr)
        return 2

    flow = InstalledAppFlow.from_client_config(client_config, list(SCOPES))
    credentials = flow.run_local_server(
        port=args.port,
        prompt="consent",
        access_type="offline",
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(credentials.to_json(), encoding="utf-8")
    try:
        os.chmod(output_path, 0o600)
    except OSError:
        pass

    print(
        json.dumps(
            {
                "status": "ok",
                "token_path": str(output_path),
                "scopes": list(SCOPES),
                "next_step": (
                    "Store this JSON as the GOOGLE_OAUTH_TOKEN_JSON Actions secret "
                    "and delete the local copy if it is not needed."
                ),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
