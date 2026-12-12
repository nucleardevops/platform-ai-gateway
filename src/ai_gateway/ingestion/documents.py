"""Helpers to build Document objects consistently across sources."""

import hashlib

from ai_gateway.models import Document


def build_document(
    source_id: str,
    source_type: str,
    title: str,
    url: str,
    content: str,
    allowed_roles: list[str],
) -> Document:
    """Create a Document whose hash changes when its text, title, URL or access roles change.

    Roles are part of the hash so a change in access rules re-indexes the document
    with the new roles instead of keeping stale permissions.
    """
    sorted_roles = sorted(allowed_roles)
    fingerprint = "\n".join([title, url, ",".join(sorted_roles), content])
    content_hash = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
    return Document(
        source_id=source_id,
        source_type=source_type,
        title=title,
        url=url,
        content=content,
        allowed_roles=sorted_roles,
        content_hash=content_hash,
    )
