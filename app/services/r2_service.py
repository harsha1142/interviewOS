"""
Cloudflare R2 service — generates presigned download URLs for OGG recordings.
Uses boto3 with R2's S3-compatible API (no network call — just HMAC signing).
"""

import logging

import boto3
from botocore.config import Config

from app.config import (
    R2_ACCESS_KEY_ID,
    R2_BUCKET_NAME,
    R2_ENDPOINT,
    R2_SECRET_ACCESS_KEY,
    EGRESS_ENABLED,
)

logger = logging.getLogger("interviewos.r2")

# Lazily initialised — only created when R2 credentials are present
_client = None


def _get_client():
    global _client
    if _client is None:
        _client = boto3.client(
            "s3",
            endpoint_url=R2_ENDPOINT,
            aws_access_key_id=R2_ACCESS_KEY_ID,
            aws_secret_access_key=R2_SECRET_ACCESS_KEY,
            config=Config(signature_version="s3v4"),
            region_name="auto",  # R2 requires "auto"
        )
    return _client


def delete_recording(session_id: str) -> bool:
    """
    Delete the session's OGG recording from R2 (called after the HR/middle-layer
    module acknowledges receipt of the pushed recording — Change 1's
    /acknowledge endpoint). interviewOS keeps no permanent copy.

    Returns True if the delete call was made (or R2 isn't configured, in which
    case there's nothing to delete), False if the delete call failed.
    """
    if not EGRESS_ENABLED:
        return True

    try:
        client = _get_client()
        key = f"interviews/{session_id}.ogg"
        client.delete_object(Bucket=R2_BUCKET_NAME, Key=key)
        return True
    except Exception as exc:
        logger.error(f"[R2] Failed to delete recording for {session_id}: {exc}")
        return False


def generate_recording_url(session_id: str, expires_in: int = 3600) -> str | None:
    """
    Generate a presigned URL for the session's OGG recording in R2.

    Args:
        session_id: The interview session ID
        expires_in: URL expiry in seconds (default: 1 hour)

    Returns:
        A presigned HTTPS URL HR can use to download the OGG file,
        or None if R2 is not configured.
    """
    if not EGRESS_ENABLED:
        return None

    try:
        client = _get_client()
        key = f"interviews/{session_id}.ogg"

        url = client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": R2_BUCKET_NAME,
                "Key": key,
            },
            ExpiresIn=expires_in,
        )
        return url
    except Exception as exc:
        logger.error(f"[R2] Failed to generate presigned URL for {session_id}: {exc}")
        return None
