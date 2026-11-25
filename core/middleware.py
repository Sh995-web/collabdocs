import logging
import time

logger = logging.getLogger("collabdocs.requests")


class RequestLoggingMiddleware:
    """
    Custom request logging middleware (assignment section 3.1).

    For every request it prints the HTTP method, endpoint path, response
    status code and time taken in milliseconds, e.g.

        [REQUEST] POST /api/workspaces/ -> 201 (14.27 ms)

    The same line is also written to logs/collabdocs.log through the
    "collabdocs.requests" logger. Registered first in settings.MIDDLEWARE
    so the timing covers the whole request.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.perf_counter()                 # time BEFORE the view runs
        response = self.get_response(request)       # the rest of the stack + view
        duration_ms = (time.perf_counter() - start) * 1000  # time AFTER, difference in ms

        method = request.method
        path = request.get_full_path()
        status = response.status_code

        # Required output: printed to the runserver console for every request.
        print(f"[REQUEST] {method} {path} -> {status} ({duration_ms:.2f} ms)", flush=True)

        # Also persisted to logs/collabdocs.log, with a level that matches the outcome.
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        logger.log(level, "%s %s -> %s (%.2f ms)", method, path, status, duration_ms)

        response["X-Response-Time-ms"] = f"{duration_ms:.2f}"
        return response
