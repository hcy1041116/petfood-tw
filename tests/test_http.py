import httpx
import pytest

from petfood.http import RETRY_WAITS, FetchError, send_with_retry


def responses(*items):
    it = iter(items)
    return lambda: next(it)


def test_a_redirect_to_an_error_page_is_retried_like_a_server_error():
    # data.moa.gov.tw answered 302 -> /error.aspx during the night of 2026-12-15
    error = httpx.Response(302, headers={"location": "/error.aspx?aspxerrorpath=/x"})
    ok = httpx.Response(200, content=b"[]")
    waits = []

    response, attempts = send_with_retry(responses(error, ok), "page", waits.append)

    assert (response.status_code, attempts, waits) == (200, 2, [RETRY_WAITS[0]])


def test_the_error_message_names_where_a_redirect_pointed():
    error = httpx.Response(302, headers={"location": "/error.aspx"})

    with pytest.raises(FetchError, match="302 -> /error.aspx"):
        send_with_retry(responses(*[error] * 4), "page", lambda _s: None)
