import json
import ssl
import urllib.error
import urllib.request

# Exit codes shared by the driver scripts. A caller, such as a workflow
# engine, retries on EXIT_TEMPORARY and fails on the others. 1 is left to
# checks, for "the condition does not hold yet", and 2 to argparse.
EXIT_TEMPORARY = 75  # EX_TEMPFAIL
EXIT_PERMANENT = 76  # EX_PROTOCOL

TIMEOUT_SECONDS = 10


class CallError(Exception):
    def __init__(self, message, exit_code):
        super().__init__(message)
        self.exit_code = exit_code


def call(method, url, payload=None, headers=None, context=None):
    request_headers = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=data, headers=request_headers, method=method
    )
    try:
        with urllib.request.urlopen(
            request, context=context, timeout=TIMEOUT_SECONDS
        ) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        raise http_error(method, url, err)
    except urllib.error.URLError as err:
        raise url_error(method, url, err)
    except (TimeoutError, ConnectionError) as err:
        raise CallError("%s %s: %s" % (method, url, err), EXIT_TEMPORARY)


def http_error(method, url, err):
    body = err.read().decode("utf-8", errors="replace").strip()
    message = "%s %s: HTTP %d %s" % (method, url, err.code, body)
    # 5xx, not every error: a 4xx says the request itself is wrong, and
    # sending it again cannot succeed.
    if err.code >= 500:
        return CallError(message, EXIT_TEMPORARY)
    return CallError(message, EXIT_PERMANENT)


def url_error(method, url, err):
    message = "%s %s: %s" % (method, url, err.reason)
    # Not temporary: a certificate that fails verification fails again.
    if isinstance(err.reason, ssl.SSLCertVerificationError):
        return CallError(message, EXIT_PERMANENT)
    return CallError(message, EXIT_TEMPORARY)
