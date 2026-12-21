"""Keep the reviewer local and bound requests before Django reads form data."""

import re

from django.http import HttpResponse

from .parsing import MAX_UPLOAD_BYTES


REVIEW_ACTION = re.compile(r"/invoices/[0-9]{1,18}/(?:save|approve|reject)\Z")


class LocalRequestsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.check_request(request)
        if response is None:
            response = self.get_response(request)
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    def check_request(self, request):
        port = request.META["SERVER_PORT"]
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if port == "80":
            hosts.update(("localhost", "127.0.0.1"))
        if request.META.get("HTTP_HOST", "").lower() not in hosts:
            return self.error("Use the local address printed by the server.", 403)

        if request.method != "POST":
            return None
        if request.path_info == "/upload":
            limit = MAX_UPLOAD_BYTES + 16_384
        elif REVIEW_ACTION.fullmatch(request.path_info):
            limit = MAX_UPLOAD_BYTES * 3
        else:
            return None
        length = request.META.get("CONTENT_LENGTH", "")
        if request.META.get("HTTP_TRANSFER_ENCODING") is not None or not re.fullmatch(r"[0-9]{1,9}", length):
            return self.error("A valid Content-Length is required.", 400)
        if int(length) > limit:
            return self.error("The submitted data exceeds the size limit.", 413)
        return None

    @staticmethod
    def error(message, status):
        return HttpResponse(message, status=status, content_type="text/plain; charset=utf-8")
