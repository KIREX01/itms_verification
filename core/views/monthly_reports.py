"""
Monthly Summary Query & Comprehensive Monthly CSV Export REST APIs.
"""
from __future__ import annotations

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_GET

from core.services import monthly_report_service


@require_GET
def api_reports_monthly(request: HttpRequest) -> JsonResponse:
    """
    GET /api/reports/monthly/?month=YYYY-MM[&bond=CODE]
    Returns aggregated monthly orders (total, installed, pending), verification pairs,
    photo batches, stock movements (opening, received, transfers, dispatched, returned,
    closing), daily shift breakdown, and available months.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse(
            {"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"},
            status=401,
        )

    try:
        year, month, _, _ = monthly_report_service.parse_month_param(
            month_str=request.GET.get("month"),
            year_param=request.GET.get("year"),
            month_param=request.GET.get("month_number"),
        )
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    bond_code = monthly_report_service.resolve_effective_bond(
        request.user,
        requested_bond=request.GET.get("bond") or request.GET.get("facility_code"),
    )
    summary = monthly_report_service.get_monthly_summary(year, month, bond_code=bond_code, include_records=False)
    return JsonResponse({"success": True, **summary})


@require_GET
def api_reports_monthly_export(request: HttpRequest) -> HttpResponse:
    """
    GET /api/reports/monthly/export/?month=YYYY-MM[&bond=CODE][&section=all|daily|orders|pairs|stock]
    Streams a UTF-8 CSV file containing all monthly operational & inventory data handled by the system.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse(
            {"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"},
            status=401,
        )

    try:
        year, month, _, _ = monthly_report_service.parse_month_param(
            month_str=request.GET.get("month"),
            year_param=request.GET.get("year"),
            month_param=request.GET.get("month_number"),
        )
        bond_code = monthly_report_service.resolve_effective_bond(
            request.user,
            requested_bond=request.GET.get("bond") or request.GET.get("facility_code"),
        )
        filename, csv_text = monthly_report_service.generate_monthly_csv(
            year,
            month,
            bond_code=bond_code,
            section=request.GET.get("section", "all"),
        )
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    resp = HttpResponse(csv_text, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp
