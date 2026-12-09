"""The only HTTP code in the poller.

Contract: GET, and only the home page "/" or the log page "/log".
No query string, no request body, no other path. Redirects are checked
against the same allowlist. Nothing here can post a setting.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

ALLOWED_PATHS = frozenset({"/", "/log"})
ALLOWED_METHODS = frozenset({"GET"})


class ReadOnlyError(Exception):
    """The poller was asked to do something other than a read."""


def normalise_path(path: str) -> str:
    if not path or path == "/":
        return "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/") or "/"
    return path


def build_request(url: str) -> urllib.request.Request:
    """Return a GET request, or raise if the URL is outside the allowlist."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"}:
        raise ReadOnlyError(f"scheme {parts.scheme!r} is not allowed")
    if not parts.netloc:
        raise ReadOnlyError("the H66 URL needs a host")
    if parts.username or parts.password:
        raise ReadOnlyError("credentials in the URL are not allowed")
    if parts.query or parts.fragment:
        raise ReadOnlyError("query strings are not allowed")
    path = normalise_path(parts.path)
    if ".." in path or path.startswith("//") or "\\" in path:
        raise ReadOnlyError(f"path {path!r} is not allowed")
    if path not in ALLOWED_PATHS:
        raise ReadOnlyError(f"path {path!r} is not on the read allowlist")
    clean = urlunsplit((parts.scheme, parts.netloc, "/" if path == "/" else path, "", ""))
    request = urllib.request.Request(
        clean,
        data=None,
        method="GET",
        headers={
            "Accept": "text/html",
            "User-Agent": "h66-readonly-poller/1.0",
        },
    )
    if request.get_method() != "GET":
        raise ReadOnlyError("only GET is permitted")
    if request.data is not None:
        raise ReadOnlyError("a request body is not permitted")
    return request


class _GuardRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that would leave the allowlist."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        build_request(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and redirected.get_method() != "GET":
            raise ReadOnlyError("a redirect tried to change the HTTP method")
        return redirected


def fetch_url(url: str, timeout: float) -> str:
    request = build_request(url)
    if request.get_method() not in ALLOWED_METHODS:
        raise ReadOnlyError("only GET is permitted")
    opener = urllib.request.build_opener(_GuardRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise ReadOnlyError(f"H66 returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        # URLError is an outage, not a policy breach. Callers retry.
        raise
    return raw.decode("utf-8", errors="replace")


def home_url(configured: str) -> str:
    """The home page of the configured host. Any path or query is dropped."""
    parts = urlsplit(configured.strip())
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ReadOnlyError("h66_url must be an http(s) URL with a host")
    return urlunsplit((parts.scheme, parts.netloc, "/", "", ""))


def fetch_home(configured: str, timeout: float) -> str:
    """GET the H66 home page and nothing else."""
    return fetch_url(home_url(configured), timeout)
