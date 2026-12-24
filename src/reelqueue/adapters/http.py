import json
import urllib.error
import urllib.parse
import urllib.request

from ..errors import ReelqueueError


class ApiError(ReelqueueError):
    def __init__(self, status, body, where):
        super().__init__(f"API error {status} on {where}: {body[:500]}")
        self.status, self.body = status, body


def request(method, url, token=None, params=None, form=None, body=None, data=None, headers=None, timeout=60):
    """Returns (parsed JSON or {}, response headers). Tokens go in a header, never in the URL."""
    where = url.split("?")[0]
    if params:
        url += "?" + urllib.parse.urlencode(params)
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    elif body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json; charset=UTF-8")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=h), timeout=timeout) as r:
            raw = r.read()
            return (json.loads(raw) if raw else {}), r.headers
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace"), where) from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise ReelqueueError(f"could not reach {where}: {e}") from None
