"""Shared HTTP helpers: one honest User-Agent and one retry policy for every source."""

from collections.abc import Callable

import httpx

USER_AGENT = "petfood-tw-research/0.1"
RETRY_WAITS = (5, 15, 45)  # seconds to wait before each retry


class FetchError(RuntimeError):
    pass


def send_with_retry(
    send: Callable[[], httpx.Response], what: str, sleep
) -> tuple[httpx.Response, int]:
    """Call `send()` until it returns HTTP 200. Returns (response, attempts).

    Retries network errors, 429, 5xx and redirects (an error page), waiting
    RETRY_WAITS between tries.
    Any other 4xx fails at once: the request itself is wrong and retrying would
    only add load on the server.
    """
    problem = ""
    for attempt in range(1, len(RETRY_WAITS) + 2):
        try:
            response = send()
            if response.status_code == 200:
                return response, attempt
            problem = f"HTTP {response.status_code}"
            if response.is_redirect:
                # these APIs never redirect on success; a redirect means the server sent
                # us to its error page (data.moa.gov.tw -> /error.aspx), so retry it
                problem += f" -> {response.headers.get('location', '?')}"
            elif response.status_code != 429 and response.status_code < 500:
                break
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
        if attempt <= len(RETRY_WAITS):
            sleep(RETRY_WAITS[attempt - 1])
    raise FetchError(f"{what} failed after {attempt} attempts: {problem}")
