"""Policy Web centralizzata e protezione anti-SSRF rigorosa (JARVIS v0.4.0 F4).

Garanzie:
- Accesso a Internet disabilitato per default (controllato dal ``PermissionManager``).
- Solo schemi ``https://`` (``http://`` consentito solo se esplicitamente permesso o per SearXNG locale).
- Blocco di IP loopback, RFC1918 privati, link-local, multicast, riservati e metadata cloud.
- Verifica DNS reale prima della connessione per mitigare DNS rebinding/SSRF.
- Limiti espliciti su dimensione download e content-type consentiti.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

_ALLOWED_SCHEMES = frozenset({"https"})
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal", "metadata"})
_ALLOWED_DOWNLOAD_TYPES = frozenset(
    {
        "text/plain",
        "text/html",
        "text/markdown",
        "application/json",
        "application/pdf",
        "application/xml",
        "text/csv",
    }
)
_MAX_FETCH_BYTES = 2 * 1024 * 1024  # 2 MiB
_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB


@dataclass(frozen=True, slots=True)
class UrlValidationResult:
    allowed: bool
    normalized_url: str | None
    reason: str
    violation_code: str | None = None
    hostname: str | None = None


def is_ip_public(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    # Blocca esplicitamente indirizzi AWS/Azure/GCP metadata (169.254.169.254)
    if str(ip) == "169.254.169.254":
        return False
    return True


class WebPolicy:
    """Valida URL, domini, porte e download prima di qualsiasi richiesta esterna."""

    def __init__(
        self,
        *,
        allow_http: bool = False,
        allowed_domains: tuple[str, ...] = (),
        blocked_domains: tuple[str, ...] = (),
        max_fetch_bytes: int = _MAX_FETCH_BYTES,
        max_download_bytes: int = _MAX_DOWNLOAD_BYTES,
        resolve_dns: bool = True,
    ) -> None:
        self._allow_http = allow_http
        self._allowed_domains = tuple(d.strip().lower().lstrip(".") for d in allowed_domains if d.strip())
        self._blocked_domains = tuple(d.strip().lower().lstrip(".") for d in blocked_domains if d.strip())
        self._max_fetch_bytes = max(4096, min(10 * 1024 * 1024, max_fetch_bytes))
        self._max_download_bytes = max(4096, min(50 * 1024 * 1024, max_download_bytes))
        self._resolve_dns = resolve_dns

    @property
    def max_fetch_bytes(self) -> int:
        return self._max_fetch_bytes

    @property
    def max_download_bytes(self) -> int:
        return self._max_download_bytes

    def validate_url(self, raw_url: str, *, allow_local_loopback: bool = False) -> UrlValidationResult:
        if not isinstance(raw_url, str) or not raw_url.strip():
            return UrlValidationResult(False, None, "URL vuoto.", "empty_url")
        cleaned = raw_url.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            return UrlValidationResult(False, None, "URL contiene caratteri di controllo.", "control_chars")
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        allowed_schemes = {"https", "http"} if (self._allow_http or allow_local_loopback) else _ALLOWED_SCHEMES
        if scheme not in allowed_schemes:
            return UrlValidationResult(
                False,
                None,
                f"Schema '{scheme or 'vuoto'}' non consentito (ammesso solo HTTPS).",
                "scheme_blocked",
            )
        if parsed.username or parsed.password:
            return UrlValidationResult(False, None, "Credenziali incorporate nell'URL bloccate.", "credentials_in_url")

        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            return UrlValidationResult(False, None, "Hostname mancante.", "missing_host")

        port = parsed.port
        if port is not None and not allow_local_loopback and port not in {80, 443}:
            return UrlValidationResult(False, None, f"Porta non standard ({port}) bloccata.", "port_blocked")

        if not allow_local_loopback and hostname in _BLOCKED_HOSTNAMES:
            return UrlValidationResult(False, None, f"Host interno '{hostname}' bloccato (anti-SSRF).", "ssrf_host_blocked", hostname=hostname)

        # Se è un IP letterale, verifica subito che sia pubblico.
        try:
            literal_ip = ipaddress.ip_address(hostname)
            if not (allow_local_loopback and literal_ip.is_loopback) and not is_ip_public(str(literal_ip)):
                return UrlValidationResult(
                    False,
                    None,
                    f"Indirizzo IP privato/locale/riservato bloccato ({literal_ip}).",
                    "ssrf_ip_blocked",
                    hostname=hostname,
                )
        except ValueError:
            # Domain name
            if not allow_local_loopback:
                for blocked in self._blocked_domains:
                    if hostname == blocked or hostname.endswith(f".{blocked}"):
                        return UrlValidationResult(False, None, f"Dominio bloccato dalla policy ({hostname}).", "domain_blocked", hostname=hostname)
                if self._allowed_domains and not any(hostname == d or hostname.endswith(f".{d}") for d in self._allowed_domains):
                    return UrlValidationResult(False, None, f"Dominio non presente nella allowlist ({hostname}).", "domain_not_allowed", hostname=hostname)
                if self._resolve_dns:
                    try:
                        infos = socket.getaddrinfo(hostname, port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
                        for info in infos:
                            resolved_ip = str(info[4][0])
                            if not is_ip_public(resolved_ip):
                                return UrlValidationResult(
                                    False,
                                    None,
                                    f"Il dominio '{hostname}' risolve su IP non pubblico ({resolved_ip}).",
                                    "ssrf_dns_blocked",
                                    hostname=hostname,
                                )
                    except socket.gaierror:
                        return UrlValidationResult(False, None, f"Impossibile risolvere il dominio '{hostname}'.", "dns_failed", hostname=hostname)

        return UrlValidationResult(True, parsed.geturl(), "URL verificato.", hostname=hostname)

    @staticmethod
    def is_content_type_allowed(content_type: str | None) -> bool:
        if not content_type:
            return False
        base = content_type.split(";", 1)[0].strip().lower()
        return base in _ALLOWED_DOWNLOAD_TYPES or base.startswith("text/")
