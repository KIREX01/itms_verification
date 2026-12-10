"""Sets which ITMS accounts' records this request may see (core.services.account_scope)."""
from __future__ import annotations

from django.http import HttpRequest, HttpResponse

from core.services import account_scope


class AccountScopeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        token = account_scope.set_scope(account_scope.scope_for_request(request))
        try:
            return self.get_response(request)
        finally:
            account_scope.reset_scope(token)
