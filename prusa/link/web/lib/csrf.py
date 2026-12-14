"""Protection against cross-site request forgery (CSRF).

Browsers keep the HTTP Digest credentials and send them also with a form
submitted by a page of another site. Such a request has an ``Origin`` (or
``Referer``) of the other site, so state changing requests with a foreign
origin are refused. Clients which are not browsers (slicers, scripts) send
none of these headers and are not affected.
"""
import logging
from urllib.parse import urlsplit

from poorwsgi import state
from poorwsgi.response import HTTPException, Response

from .core import app

log = logging.getLogger(__name__)

SAFE_METHODS = (state.METHOD_GET, state.METHOD_HEAD, state.METHOD_OPTIONS)
# Sec-Fetch-Site values of a request started by the page of the same origin
# or by the user himself (typing the URL, a bookmark)
TRUSTED_FETCH_SITES = ('same-origin', 'none')


def _host_of(url):
    """Return host:port of the url, empty string if it has none."""
    try:
        return urlsplit(url).netloc.lower()
    except ValueError:
        return ''


def is_cross_site(req):
    """Return True, if the browser says the request comes from another site.

    Request without any of the headers is not from a browser, or at least
    not from a cross-site context, so it is not cross-site.
    """
    fetch_site = req.headers.get('Sec-Fetch-Site')
    if fetch_site is not None:
        # same-site is not enough, the other port or subdomain is another
        # origin
        return fetch_site.lower() not in TRUSTED_FETCH_SITES

    source = req.headers.get('Origin')
    if source is None:
        source = req.headers.get('Referer')
    if source is None:
        return False
    # "null" Origin has no host, so it never matches. A reverse proxy may
    # change the Host header, then the original one is in X-Forwarded-Host.
    # A page of another site cannot set request headers, so it is safe.
    hosts = {(req.headers.get(name) or '').lower()
             for name in ('Host', 'X-Forwarded-Host')}
    hosts.discard('')
    return _host_of(source) not in hosts


@app.before_response()
def check_cross_site(req):
    """Refuse state changing request from another site."""
    if req.method_number in SAFE_METHODS or not is_cross_site(req):
        return
    log.warning('Cross-site %s %s refused (Origin: %s, Referer: %s, '
                'Sec-Fetch-Site: %s)', req.method, req.uri,
                req.headers.get('Origin'), req.headers.get('Referer'),
                req.headers.get('Sec-Fetch-Site'))
    raise HTTPException(Response(data="Cross-site request refused.",
                                 status_code=state.HTTP_FORBIDDEN))
