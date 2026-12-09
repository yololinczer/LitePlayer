"""HTTP responses with verified TLS, safe redirects and deterministic close."""
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit


def check_redirect(source, target):
    destination = urljoin(source, target)
    parsed = urlsplit(destination)
    if parsed.scheme not in ('http', 'https'):
        raise ValueError('Неподдерживаемая схема HTTP-редиректа')
    if urlsplit(source).scheme == 'https' and parsed.scheme != 'https':
        raise ValueError('Небезопасный редирект HTTPS → HTTP заблокирован')
    return destination


@contextmanager
def http_get(url, **kwargs):
    import requests
    class SafeSession(requests.Session):
        def get_redirect_target(self, response):
            target = super().get_redirect_target(response)
            if target:
                check_redirect(response.url, target)
            return target
    with SafeSession() as session:
        with session.get(url, verify=True, **kwargs) as response:
            yield response


def urllib_open(request, timeout):
    import urllib.request
    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            check_redirect(req.full_url, newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    return urllib.request.build_opener(SafeRedirect()).open(request, timeout=timeout)
