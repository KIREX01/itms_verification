"""Sets the bond each operator request works in, so stock rows never mix bonds (MUST_FIX 6)."""
from __future__ import annotations

from django.http import HttpRequest, HttpResponse

from core.services import bond_scope


class BondScopeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        token = bond_scope.set_request_bond(bond_scope.bond_for_request(request))
        try:
            return self.get_response(request)
        finally:
            bond_scope.reset_request_bond(token)
