"""SSRF protection, safe key/path validation, and media payload/stream sanitization."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Sequence
from urllib.parse import urlparse

import httpx

from src.platform.security.signature import SecurityError


class SSRFProtectionError(SecurityError):
    """Raised when a media URL fails SSRF protection checks."""


class MediaValidationError(SecurityError):
    """Raised when media payload size, MIME type, or duration violates policy."""


class UnsafeKeyError(SecurityError):
    """Raised when an untrusted identifier violates safe storage/table key rules."""


# Strict identifier allowlist blocking path traversal and Azure Table forbidden chars (/ \ # ?)
# Allows '=' for Base64-padded Meta WhatsApp `wamid` identifiers.
SAFE_KEY_REGEX: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._=-]{1,128}$")

# Strict allowlist of approved provider CDN domains
DEFAULT_APPROVED_CDN_DOMAINS: list[str] = [
    "lookaside.fbsbx.com",
    "fbcdn.net",
    "whatsapp.net",
]

# Strict allowlist of approved audio MIME types (unified across gateway & worker)
ALLOWED_AUDIO_MIME_TYPES: frozenset[str] = frozenset(
    {
        "audio/ogg",
        "audio/opus",
        "audio/amr",
        "audio/mp4",
        "audio/m4a",
        "audio/mp3",
        "audio/mpeg",
        "audio/wav",
        "audio/aac",
        "audio/x-wav",
    }
)

# 16 MB maximum media payload limit and 120s maximum audio duration
MAX_MEDIA_SIZE_BYTES: int = 16 * 1024 * 1024
MAX_AUDIO_DURATION_SECONDS: float = 120.0


def validate_safe_key(value: str, *, field_name: str = "identifier") -> str:
    """Validate an untrusted key/identifier against `^[A-Za-z0-9._=-]{1,128}$`.

    Also rejects leading `.`, relative path segments (`.` / `..`), and consecutive dots (`..`).
    """
    if not isinstance(value, str) or not value:
        raise UnsafeKeyError(f"Invalid empty {field_name}.")
    if value.startswith(".") or ".." in value or not SAFE_KEY_REGEX.fullmatch(value):
        raise UnsafeKeyError(
            f"Unsafe {field_name}: must match {SAFE_KEY_REGEX.pattern} without leading '.' or '..'."
        )
    return value


def is_ip_address(host: str) -> bool:
    """Return True if `host` is an IPv4 or IPv6 address literal."""
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_private_or_restricted_ip(ip_str: str) -> bool:
    """Return True if `ip_str` is private, loopback, link-local, reserved, or invalid."""
    try:
        ip = ipaddress.ip_address(ip_str)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except ValueError:
        return True


def is_allowed_domain(hostname: str, approved_domains: list[str]) -> bool:
    """Return True if hostname equals or is a strict subdomain of an approved domain."""
    clean_host = hostname.lower().strip()
    for approved in approved_domains:
        approved_clean = approved.lower().strip()
        if clean_host == approved_clean or clean_host.endswith(f".{approved_clean}"):
            return True
    return False


def _validate_url_syntax_and_host(
    url: str,
    approved_domains: list[str] | None = None,
) -> tuple[str, str]:
    """Validate URL scheme, hostname presence, IP literals, local names, and CDN allowlist."""
    if not url or not isinstance(url, str):
        raise SSRFProtectionError("Media URL must be a non-empty string.")

    cleaned_url = url.strip()
    parsed = urlparse(cleaned_url)

    if parsed.scheme.lower() != "https":
        raise SSRFProtectionError(
            f"Insecure media scheme '{parsed.scheme}'. Only HTTPS is permitted."
        )

    if parsed.username or parsed.password:
        raise SSRFProtectionError("Embedded credentials are prohibited in media URLs.")

    hostname = parsed.hostname
    if not hostname:
        raise SSRFProtectionError("Media URL is missing a valid hostname.")

    hostname_clean = hostname.strip().lower()

    if is_ip_address(hostname_clean):
        raise SSRFProtectionError(
            f"Direct IP address literals are prohibited in media URLs: '{hostname_clean}'."
        )

    if hostname_clean in {"localhost", "local", "internal"} or hostname_clean.endswith(
        (".local", ".internal")
    ):
        raise SSRFProtectionError(
            f"Local and internal hostnames are prohibited: '{hostname_clean}'."
        )

    domain_list = approved_domains or DEFAULT_APPROVED_CDN_DOMAINS
    if not is_allowed_domain(hostname_clean, domain_list):
        raise SSRFProtectionError(
            f"Hostname '{hostname_clean}' is not in the approved provider CDN allowlist: "
            f"{domain_list}"
        )

    return cleaned_url, hostname_clean


def _verify_resolved_addresses(
    hostname: str,
    addr_info: Sequence[
        tuple[
            socket.AddressFamily,
            socket.SocketKind,
            int,
            str,
            tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes],
        ]
    ],
) -> None:
    """Reject any DNS resolution entry pointing at a private/restricted IP."""
    if not addr_info:
        raise SSRFProtectionError(f"DNS lookup returned no addresses for '{hostname}'.")
    for entry in addr_info:
        sockaddr = entry[4]
        resolved_ip = sockaddr[0]
        if not isinstance(resolved_ip, str) or is_private_or_restricted_ip(resolved_ip):
            raise SSRFProtectionError(
                f"Hostname '{hostname}' resolved to restricted/private IP: '{resolved_ip}'."
            )


def validate_media_url(
    url: str,
    approved_domains: list[str] | None = None,
    verify_dns: bool = True,
) -> str:
    """Validate a media download URL against strict SSRF protection rules (sync)."""
    cleaned_url, hostname_clean = _validate_url_syntax_and_host(url, approved_domains)

    if verify_dns:
        try:
            addr_info = socket.getaddrinfo(hostname_clean, 443, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise SSRFProtectionError(
                f"Failed to resolve hostname '{hostname_clean}': {exc}"
            ) from exc
        _verify_resolved_addresses(hostname_clean, addr_info)

    return cleaned_url


async def validate_media_url_async(
    url: str,
    approved_domains: list[str] | None = None,
    verify_dns: bool = True,
) -> str:
    """Async variant of `validate_media_url` avoiding blocking DNS on the event loop."""
    cleaned_url, hostname_clean = _validate_url_syntax_and_host(url, approved_domains)

    if verify_dns:
        loop = asyncio.get_running_loop()
        try:
            addr_info = await loop.getaddrinfo(hostname_clean, 443, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise SSRFProtectionError(
                f"Failed to resolve hostname '{hostname_clean}': {exc}"
            ) from exc
        _verify_resolved_addresses(hostname_clean, addr_info)

    return cleaned_url


def validate_media_payload(
    content_type: str,
    content_length: int | None = None,
    duration_seconds: float | None = None,
    allowed_types: frozenset[str] | set[str] | None = None,
    max_size_bytes: int = MAX_MEDIA_SIZE_BYTES,
    max_duration_seconds: float = MAX_AUDIO_DURATION_SECONDS,
) -> str:
    """Validate media MIME type, byte size, and optional duration; return normalized MIME."""
    if not content_type or not content_type.strip():
        raise MediaValidationError("Missing Content-Type header for media payload.")

    base_type = content_type.split(";")[0].strip().lower()
    types_allowed = allowed_types if allowed_types is not None else ALLOWED_AUDIO_MIME_TYPES

    if base_type not in types_allowed:
        raise MediaValidationError(
            f"Unauthorized media MIME type '{base_type}'. Allowed types: {sorted(types_allowed)}"
        )

    if content_length is not None:
        if content_length < 0:
            raise MediaValidationError(f"Invalid negative Content-Length: {content_length}")
        if content_length > max_size_bytes:
            raise MediaValidationError(
                f"Media payload exceeds maximum size limit of {max_size_bytes} bytes "
                f"(got {content_length} bytes)."
            )

    if duration_seconds is not None:
        if duration_seconds < 0:
            raise MediaValidationError(f"Invalid negative audio duration: {duration_seconds}")
        if duration_seconds > max_duration_seconds:
            raise MediaValidationError(
                f"Audio duration exceeds maximum limit of {max_duration_seconds}s "
                f"(got {duration_seconds}s)."
            )

    return base_type


async def stream_media_with_cap(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    approved_domains: list[str] | None = None,
    max_size_bytes: int = MAX_MEDIA_SIZE_BYTES,
    timeout_seconds: float = 15.0,
    verify_dns: bool = True,
) -> tuple[bytes, str]:
    """Safely stream media bytes with SSRF check, redirects disabled, and running byte cap."""
    safe_url = await validate_media_url_async(
        url,
        approved_domains=approved_domains,
        verify_dns=verify_dns,
    )

    async with client.stream(
        "GET",
        safe_url,
        headers=headers,
        follow_redirects=False,
        timeout=timeout_seconds,
    ) as response:
        if 300 <= response.status_code < 400:
            raise SSRFProtectionError(
                f"Redirects are prohibited for media downloads (HTTP {response.status_code})."
            )
        if response.status_code != 200:
            raise MediaValidationError(f"Failed to download media: HTTP {response.status_code}.")

        raw_content_type = response.headers.get("Content-Type", "")
        raw_content_length = response.headers.get("Content-Length")
        declared_length: int | None = None
        if raw_content_length is not None:
            try:
                declared_length = int(raw_content_length)
            except ValueError as exc:
                raise MediaValidationError(
                    f"Invalid Content-Length header: '{raw_content_length}'."
                ) from exc

        normalized_mime = validate_media_payload(
            content_type=raw_content_type,
            content_length=declared_length,
            max_size_bytes=max_size_bytes,
        )

        buffer = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buffer) + len(chunk) > max_size_bytes:
                raise MediaValidationError(
                    f"Streamed media exceeded maximum size limit of {max_size_bytes} bytes."
                )
            buffer.extend(chunk)

        return bytes(buffer), normalized_mime
