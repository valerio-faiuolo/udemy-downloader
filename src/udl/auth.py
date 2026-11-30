"""Authentication: browser cookies -> requests session."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .errors import ApiError, AuthError

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class AuthOptions:
    browser: str | None = "brave"
    profile: str | None = None
    cookies_file: Path | None = None
    keyring: str | None = None
    timeout: int = 30


def load_cookie_jar(options: AuthOptions):
    """Load cookies from a browser profile or a Netscape cookies.txt file."""
    try:
        from yt_dlp.cookies import YoutubeDLCookieJar, extract_cookies_from_browser
    except Exception as exc:  # pragma: no cover - dependency problem
        raise AuthError(f"yt-dlp non disponibile: {exc}") from exc

    if options.cookies_file:
        path = Path(options.cookies_file).expanduser()
        if not path.exists():
            raise AuthError(f"File cookie non trovato: {path}")
        jar = YoutubeDLCookieJar(str(path))
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except Exception as exc:
            raise AuthError(f"Impossibile leggere {path}: {exc}") from exc
        return jar

    if not options.browser or options.browser.lower() in {"none", "no"}:
        raise AuthError(
            "Nessuna autenticazione: usa --browser brave oppure --cookies cookies.txt"
        )

    try:
        return extract_cookies_from_browser(
            options.browser,
            options.profile,
            keyring=options.keyring,
        )
    except Exception as exc:
        raise AuthError(
            f"Impossibile leggere i cookie da {options.browser}: {exc}\n"
            "Suggerimenti: apri Udemy nel browser e fai login, sblocca il keyring, "
            "oppure esporta cookies.txt e usa --cookies."
        ) from exc


class UdemySession:
    """Small wrapper around requests with Udemy auth headers and retries."""

    def __init__(self, base_url: str, cookie_jar: Any, *, timeout: int = 30):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.http = requests.Session()
        retry = Retry(
            total=4,
            connect=4,
            read=4,
            status=4,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=10)
        self.http.mount("https://", adapter)
        self.http.mount("http://", adapter)
        self.http.headers.update(
            {
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9,it;q=0.8",
                "Origin": self.base_url,
                "Referer": f"{self.base_url}/",
                "X-Requested-With": "XMLHttpRequest",
                "X-Udemy-Snail-Case": "true",
            }
        )

        token = None
        client_id = None
        for cookie in cookie_jar:
            try:
                self.http.cookies.set(cookie.name, cookie.value, domain=cookie.domain, path=cookie.path or "/")
            except Exception:
                continue
            if cookie.name == "access_token":
                token = cookie.value
            elif cookie.name == "client_id":
                client_id = cookie.value

        self.has_token = bool(token)
        if token:
            self.http.headers["X-Udemy-Bearer-Token"] = token
            self.http.headers["X-Udemy-Authorization"] = f"Bearer {token}"
            self.http.headers["Authorization"] = f"Bearer {token}"
        if client_id:
            self.http.headers["X-Udemy-Client-Id"] = client_id

    def get(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        response = self.http.get(
            self._absolute(path_or_url),
            params=params,
            timeout=timeout or self.timeout,
            **kwargs,
        )
        self._raise_for_status(response)
        return response

    def post(
        self,
        path_or_url: str,
        *,
        data: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        response = self.http.post(
            self._absolute(path_or_url),
            data=data,
            params=params,
            headers=headers,
            timeout=timeout or self.timeout,
            **kwargs,
        )
        self._raise_for_status(response)
        return response

    def _absolute(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        return self.base_url + ("" if path_or_url.startswith("/") else "/") + path_or_url

    def get_json(self, path_or_url: str, *, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        response = self.get(path_or_url, params=params, **kwargs)
        content_type = response.headers.get("content-type", "")
        if "text/html" in content_type.lower():
            raise AuthError(
                "Udemy ha restituito una pagina HTML invece dell'API (probabile "
                "Cloudflare o sessione scaduta). Apri Udemy nel browser e riprova."
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(f"Risposta API non JSON da {response.url}") from exc

    def me(self) -> dict[str, Any]:
        return self.get_json("/api-2.0/users/me/", params={"fields[user]": "id,display_name,email"})

    @staticmethod
    def _raise_for_status(response: requests.Response) -> None:
        status = response.status_code
        if status < 400:
            return

        content_type = response.headers.get("content-type", "")
        detail = ""
        if "json" in content_type:
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    detail = payload.get("detail") or payload.get("error") or ""
            except ValueError:
                detail = ""

        if status in (401, 403):
            if "cf-mitigated" in response.headers or (
                "text/html" in content_type and "<html" in response.text[:500].lower()
            ):
                raise AuthError(
                    "Cloudflare ha bloccato la richiesta. Apri Udemy nel browser e "
                    "risolvi la verifica, poi riprova."
                )
            lowered = str(detail).lower()
            if (("permission" not in lowered and "credentials" in lowered) or status == 401):
                raise AuthError(
                    "Sessione Udemy non valida o scaduta. Fai di nuovo login nel browser "
                    "e riprova."
                )
            raise ApiError(f"HTTP {status}: {detail or response.reason}", status=status)

        if status == 429:
            raise ApiError("Rate limit Udemy (429). Riprova tra qualche minuto.", status=status)
        raise ApiError(f"HTTP {status}: {detail or response.reason}", status=status)

    def close(self) -> None:
        self.http.close()


def make_session(base_url: str, options: AuthOptions, *, allow_anonymous: bool = False) -> UdemySession:
    try:
        jar = load_cookie_jar(options)
    except AuthError:
        if not allow_anonymous or options.cookies_file:
            raise
        jar = []
    session = UdemySession(base_url, jar, timeout=options.timeout)
    if not session.has_token and not allow_anonymous:
        raise AuthError(
            "Cookie Udemy senza access_token. Assicurati di aver fatto login su Udemy "
            f"in {options.browser or 'browser'} e riprova."
        )
    return session


def auth_label(options: AuthOptions) -> str:
    if options.cookies_file:
        return f"cookies.txt ({options.cookies_file})"
    if options.browser:
        return f"browser {options.browser}" + (f", profilo {options.profile}" if options.profile else "")
    return "nessuna autenticazione"
