"""Per-request context: which ITMS accounts' records this request may see (core.services.account_scope),
and the short ITMS time budget for calls made while a page loads (core.services.itms_web_client)."""
from __future__ import annotations

from django.http import HttpRequest, HttpResponse

from core.services import account_scope


class AccountScopeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from core.services import itms_web_client
        token = account_scope.set_scope(account_scope.scope_for_request(request))
        # ITMS reads made while this page loads use the short page budget (see itms_web_client).
        page_token = itms_web_client.set_page_request(True)
        try:
            return self.get_response(request)
        finally:
            itms_web_client.reset_page_request(page_token)
            account_scope.reset_scope(token)
