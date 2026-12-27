"""Web Intelligence controllata e Browser isolato per JARVIS v0.4.0 (F4)."""

from app.web.browser_adapter import IsolatedBrowserAdapter
from app.web.fetch_client import SafeWebFetchClient
from app.web.policy import UrlValidationResult, WebPolicy
from app.web.search_provider import SearXNGSearchProvider

__all__ = [
    "IsolatedBrowserAdapter",
    "SafeWebFetchClient",
    "SearXNGSearchProvider",
    "UrlValidationResult",
    "WebPolicy",
]
