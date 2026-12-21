"""
CLOSE Copilot Backoffice: the administrator's control centre.

Every view requires the platform administrator. Every change goes through a governance
service (which writes the audit log); views only parse input and render. Dangerous changes
(burn, suspend, role changes, kill switches) require re-entering the administrator password.
"""
from __future__ import annotations

import functools
import os
from datetime import timedelta

from django.conf import settings
from backoffice import stepup
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from governance.capabilities import Role
from governance.models import (
    AccessRequest, AccountState, AdminAuditLog, BondMembership, BurnedIdentity, CompanyEmailLink,
    FeatureFlag, InstallRegistration, ItmsWarehouseAccess, LoginAttempt,
)
from governance.services import (
    accounts, audit, authz, flags, identity, login_guard, memberships, onboarding, switches,
)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------
def admin_required(view):
    @functools.wraps(view)
    def wrapper(request: HttpRequest, *args, **kwargs):
        # The central server is the only control centre: installed apps have no backoffice.
        if getattr(settings, "DEPLOYMENT_ROLE", "edge") != "central":
            return render(request, "backoffice/edge_no_backoffice.html", {
                "central_url": getattr(settings, "CLOSE_CENTRAL_URL", "https://close.kirex.online").rstrip("/"),
            }, status=404)
        user = getattr(request, "user", None)
        if not (user and user.is_authenticated):
            return redirect(f"/login/?next={request.path}")
        if not authz.is_platform_admin(user):
            try:
                from django.core.cache import cache
                from governance.services.fleet import security_event
                uid = getattr(user, "pk", None) or "anon"
                if cache.add(f"close:secdeny:{uid}:ADMIN_REQUIRED:{request.path[:64]}", 1, 60):
                    security_event("PERMISSION_DENIED", request=request, user=user,
                                   reason=f"ADMIN_REQUIRED: {request.path[:120]}")
            except Exception:
                pass
            return render(request, "governance/no_access.html",
                          {"message": "The backoffice is for the administrator only.", "code": "ADMIN_REQUIRED"},
                          status=403)
        # 2-step sign-in: set up an authenticator once, then enter its code once per session.
        from governance.services import totp
        if not totp.is_enrolled(user):
            return redirect("backoffice:twofa_setup")
        if not request.session.get(totp.SESSION_KEY):
            return redirect(f"/backoffice/2fa/?next={request.path}")
        if request.method == "POST" and _is_managed_edge():
            messages.error(request, "This install is managed by the central server. Make changes in the central "
                                    "backoffice; they arrive here on the next check-in.")
            return redirect(request.path)
        return view(request, *args, **kwargs)
    return wrapper


def _is_managed_edge() -> bool:
    if getattr(settings, "DEPLOYMENT_ROLE", "edge") == "central":
        return False
    from governance.services.policy_sync import is_enrolled
    return is_enrolled()


def _step_up_ok(request: HttpRequest, always_password: bool = False) -> bool:
    """Sensitive actions need a recent confirmation: a password, or 2-step sign-in, within the last 15 minutes."""
    return stepup.check(request, always_password=always_password)


def _ctx(request, active, **extra):
    pending = AccessRequest.objects.filter(status=AccessRequest.Status.PENDING).count()
    try:
        from core.models import AuthorizedDevice
        pending_devices = AuthorizedDevice.objects.filter(status=AuthorizedDevice.Status.PENDING).count()
    except Exception:
        pending_devices = 0
    try:
        from core.models import EvidenceImage, QualityFlag
        open_flags = QualityFlag.objects.filter(status=QualityFlag.Status.OPEN).count()
        unread_photos = EvidenceImage.objects.filter(
            is_file_pruned=False,
            status__in=[EvidenceImage.Status.NEW, EvidenceImage.Status.PROCESSING, EvidenceImage.Status.FAILED],
        ).exclude(vault_file="").count()
    except Exception:
        open_flags = 0
        unread_photos = 0
    from governance.services.policy_sync import load_enrollment
    try:
        feature_photos = flags.feature_on("feature.backoffice_photos")
    except Exception:
        feature_photos = True
    base = {
        "feature_photos": feature_photos,
        "managed_edge": _is_managed_edge(),
        "enrollment": load_enrollment() if _is_managed_edge() else {},
        "active": active,
        "nav_pending_requests": pending,
        "nav_pending_devices": pending_devices,
        "nav_open_flags": open_flags,
        "nav_unread_photos": unread_photos,
        "deployment_role": getattr(settings, "DEPLOYMENT_ROLE", "edge"),
    }
    base.update(extra)
    base["step_up_fresh"] = stepup.is_fresh(request)
    base["step_up_minutes"] = stepup.minutes_left(request)
    return base


def _bond_names():
    names = {}
    try:
        from core.models import Warehouse
        names = {c: n for c, n in Warehouse.objects.values_list("code", "name") if c}
    except Exception:
        pass
    return names


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
def _needs_role(qs=None):
    """Active, non-administrator accounts without any assigned role (new sign-ups)."""
    qs = qs if qs is not None else User.objects.all()
    qs = qs.filter(is_superuser=False, is_active=True).exclude(account_state__status__in=["SUSPENDED", "BURNED"])
    return qs.filter(Q(account_state__isnull=True) | Q(account_state__assigned_roles=[]))         .exclude(bond_memberships__status="ACTIVE")


def _failing_services() -> list:
    from governance.services.service_control import failing, status_all

    out = [{"machine": "Central server", "services": failing(status_all())}]
    for inst in InstallRegistration.objects.filter(status="ACTIVE"):
        out.append({"machine": inst.name, "services": failing(inst.services or {})})
    return [o for o in out if o["services"]]


@admin_required
def overview(request: HttpRequest) -> HttpResponse:
    from core.models import AuthorizedDevice, EmailOutbox, QualityFlag, VehicleInstallationPair
    from core.services import device_info_service
    from governance.models import SecurityEvent

    now = timezone.now()
    since = now - timedelta(days=1)
    soon = now + timedelta(hours=4)

    # Keep expired temporary devices up to date for Inbox and Devices
    AuthorizedDevice.objects.filter(
        status=AuthorizedDevice.Status.APPROVED, expires_at__isnull=False, expires_at__lte=now
    ).update(status=AuthorizedDevice.Status.EXPIRED)

    people = User.objects.filter(is_superuser=False)
    states = dict(AccountState.objects.values_list("status").annotate(n=Count("id")))

    pending_devs = list(AuthorizedDevice.objects.filter(status=AuthorizedDevice.Status.PENDING).select_related("user"))
    ineligible_pending = 0
    for d in pending_devs:
        if (not d.os_name or not d.browser) and d.user_agent:
            p = device_info_service.parse_user_agent(d.user_agent)
            if p.get("os_name") and not d.os_name:
                d.os_name = p["os_name"][:40]
            if p.get("browser") and not d.browser:
                d.browser = p["browser"][:40]
        ok, _ = device_info_service.assess_device_eligibility(d)
        if not ok:
            ineligible_pending += 1

    outbox_waiting = VehicleInstallationPair.objects.filter(
        is_deleted=False, verification_status=VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX
    ).count()
    conflicts = VehicleInstallationPair.objects.filter(
        is_deleted=False, verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT
    ).count()

    lock_since = now - login_guard.WINDOW
    locked_accounts = (
        LoginAttempt.objects.filter(success=False, created_at__gte=lock_since)
        .exclude(reason="CLEARED_BY_ADMIN")
        .values("username").annotate(n=Count("id"))
        .filter(n__gte=login_guard.USER_FAIL_LIMIT)
        .count()
    )
    security_alerts_24h = SecurityEvent.objects.filter(
        created_at__gte=since,
        event_type__in=[
            "DEVICE_INELIGIBLE", "DEVICE_LIMIT_REACHED", "DEVICE_EXPIRED",
            "ADMIN_2FA_FAILED", "PERMISSION_DENIED", "LOGIN_LOCKED",
            "ANOMALY_MAC_MISMATCH", "ANOMALY_IP_JUMP", "INSTALL_TOKEN_REFUSED",
        ],
    ).count()
    expired_temp_devices = AuthorizedDevice.objects.filter(status=AuthorizedDevice.Status.EXPIRED).count()
    expiring_soon_devices = AuthorizedDevice.objects.filter(
        status=AuthorizedDevice.Status.APPROVED, expires_at__gt=now, expires_at__lte=soon
    ).count()
    expired_temp_accounts = AccountState.objects.filter(
        status=AccountState.Status.ACTIVE, access_expires_at__isnull=False, access_expires_at__lte=now
    ).count()

    pending_installs = InstallRegistration.objects.filter(status=InstallRegistration.Status.PENDING).count()
    offline_installs = InstallRegistration.objects.filter(
        status=InstallRegistration.Status.ACTIVE, last_seen_at__lt=now - timedelta(minutes=30)
    ).count()
    email_failed = EmailOutbox.objects.filter(status=EmailOutbox.Status.FAILED).count()

    grace_users = list(User.objects.filter(
        account_state__company_email_grace_until__isnull=False,
        account_state__status="ACTIVE",
        bond_memberships__status="ACTIVE",
        bond_memberships__role__in=["TEAM_LEADER", "QUALITY_INSPECTOR", "SUPERVISOR"],
    ).exclude(company_email__status="VERIFIED").distinct()[:20])
    failing_services = _failing_services()
    clones = list(InstallRegistration.objects.filter(clone_detected_at__isnull=False).order_by("-clone_detected_at")[:10])
    expired_itms = _expired_itms()

    ctx = _ctx(
        request, "overview",
        stats={
            "people": people.count(),
            "active": states.get("ACTIVE", 0),
            "suspended": states.get("SUSPENDED", 0),
            "burned": states.get("BURNED", 0),
            "pending_requests": AccessRequest.objects.filter(status="PENDING").count(),
            "needs_role": _needs_role().distinct().count(),
            "open_flags": QualityFlag.objects.filter(status="OPEN").count(),
            "submitted_24h": VehicleInstallationPair.objects.filter(
                verification_status="SUBMITTED", updated_at__gte=since).count(),
            "failed_24h": VehicleInstallationPair.objects.filter(
                verification_status="FAILED", updated_at__gte=since).count(),
            "outbox_waiting": outbox_waiting,
            "conflicts": conflicts,
            "ineligible_pending": ineligible_pending,
            "locked_accounts": locked_accounts,
            "security_alerts_24h": security_alerts_24h,
            "expired_temp_devices": expired_temp_devices,
            "expiring_soon_devices": expiring_soon_devices,
            "expired_temp_accounts": expired_temp_accounts,
            "pending_installs": pending_installs,
            "offline_installs": offline_installs,
            "email_failed": email_failed,
        },
        grace_users=grace_users,
        switches=switches.all_switches(),
        recent=AdminAuditLog.objects.select_related("actor")[:12],
        clones=clones,
        failing_services=failing_services,
        expired_itms=expired_itms,
    )
    ctx["attention_total"] = (
        ctx["stats"]["needs_role"] + ctx["stats"]["pending_requests"] + ctx["nav_pending_devices"]
        + ctx["stats"]["open_flags"] + ctx["stats"]["failed_24h"] + ctx["nav_unread_photos"]
        + outbox_waiting + conflicts + locked_accounts + security_alerts_24h
        + expired_temp_devices + expiring_soon_devices + expired_temp_accounts
        + pending_installs + offline_installs + email_failed
        + len(grace_users) + len(expired_itms) + len(failing_services) + len(clones)
    )
    return render(request, "backoffice/overview.html", ctx)


def _expired_itms() -> list:
    try:
        from core.services import account_scope
        return account_scope.expired_itms_signins(limit=20)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Access requests (onboarding)
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def access_list(request: HttpRequest) -> HttpResponse:
    from urllib.parse import urlencode
    onboarding.sync_expired_invites()

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        req_pk = request.POST.get("request_pk")
        req_obj = get_object_or_404(AccessRequest, pk=req_pk) if str(req_pk or "").isdigit() else None
        qs_keep = urlencode({k: v for k, v in (
            ("status", request.GET.get("status", "")),
            ("q", request.GET.get("q", "")),
            ("bond", request.GET.get("bond", "")),
            ("role", request.GET.get("role", "")),
            ("page", request.GET.get("page", "")),
        ) if v})
        redir_to = f"{request.path}?{qs_keep}" if qs_keep else request.path
        if req_obj is None:
            messages.error(request, "Access request not found.")
            return redirect(redir_to)
        if action in {"revoke", "suspend_account", "reinstate_account"} and not _step_up_ok(request):
            return redirect(redir_to)
        reason = (request.POST.get("reason") or request.POST.get("note") or "").strip()
        try:
            target_user = req_obj.created_user or User.objects.filter(email__iexact=req_obj.email).first()
            if action == "grant":
                onboarding.grant(req_obj, request.user, note=reason, request=request)
                messages.success(request, f"Access granted. An invite was emailed to {req_obj.email}.")
            elif action == "reject":
                onboarding.reject(req_obj, request.user, reason, request=request)
                messages.success(request, f"Request from {req_obj.email} rejected.")
            elif action == "reissue":
                onboarding.reissue_invite(req_obj, request.user, request=request)
                messages.success(request, f"A new invite was emailed to {req_obj.email}.")
            elif action == "revoke":
                onboarding.revoke(req_obj, request.user, reason=reason,
                                  suspend_user=(request.POST.get("suspend_user") == "on"), request=request)
                messages.success(request, f"Access revoked for {req_obj.email}.")
            elif action == "suspend_account":
                if target_user is None:
                    raise onboarding.OnboardingError("No user account exists for this request yet.")
                accounts.suspend(target_user, reason or f"Suspended from access request #{req_obj.pk}",
                                 actor=request.user, request=request)
                messages.success(request, f"{target_user.username} suspended and signed out everywhere.")
            elif action == "reinstate_account":
                if target_user is None:
                    raise onboarding.OnboardingError("No user account exists for this request.")
                accounts.reinstate(target_user, reason, actor=request.user, request=request)
                messages.success(request, f"{target_user.username} reinstated.")
            else:
                messages.error(request, "Unknown action.")
        except (onboarding.OnboardingError, accounts.AccountLifecycleError, authz.CapabilityDenied) as exc:
            messages.error(request, str(exc))
        return redirect(redir_to)

    status = (request.GET.get("status") or "ALL").strip().upper()
    q = (request.GET.get("q") or "").strip()
    bond = (request.GET.get("bond") or "").strip().upper()
    role = (request.GET.get("role") or "").strip().upper()

    base_qs = AccessRequest.objects.select_related("invited_by", "reviewed_by", "created_user", "created_user__account_state")
    raw_counts = dict(AccessRequest.objects.values_list("status").annotate(n=Count("id")))
    counts = {
        "ALL": sum(raw_counts.values()),
        "PENDING": raw_counts.get("PENDING", 0),
        "APPROVED": raw_counts.get("GRANTED", 0) + raw_counts.get("USED", 0),
        "GRANTED": raw_counts.get("GRANTED", 0),
        "USED": raw_counts.get("USED", 0),
        "REJECTED": raw_counts.get("REJECTED", 0),
        "EXPIRED": raw_counts.get("EXPIRED", 0),
        "REVOKED": raw_counts.get("REVOKED", 0),
    }

    qs = base_qs
    if status == "APPROVED":
        qs = qs.filter(status__in=["GRANTED", "USED"])
    elif status != "ALL":
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(full_name__icontains=q) | Q(email__icontains=q) | Q(company_email__icontains=q)
                       | Q(phone__icontains=q) | Q(bond_code__icontains=q) | Q(granted_bond__icontains=q))
    if bond:
        qs = qs.filter(Q(bond_code=bond) | Q(granted_bond=bond))
    if role:
        qs = qs.filter(Q(requested_role=role) | Q(granted_role=role))

    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    emails = [r.email.lower() for r in page if not r.created_user_id and r.email]
    email_users = {
        u.email.lower(): u
        for u in User.objects.select_related("account_state").filter(email__in=emails)
    } if emails else {}
    for r in page:
        u = r.created_user or email_users.get((r.email or "").lower())
        r.linked_user = u
        r.account_status = getattr(getattr(u, "account_state", None), "status", "ACTIVE") if u else ""

    status_tabs = [
        ("ALL", "All", counts["ALL"]),
        ("PENDING", "Pending", counts["PENDING"]),
        ("APPROVED", "Approved", counts["APPROVED"]),
        ("GRANTED", "Invite sent", counts["GRANTED"]),
        ("USED", "Active account", counts["USED"]),
        ("REJECTED", "Rejected", counts["REJECTED"]),
        ("EXPIRED", "Expired", counts["EXPIRED"]),
        ("REVOKED", "Revoked", counts["REVOKED"]),
    ]
    query = urlencode({k: v for k, v in (("status", status), ("q", q), ("bond", bond), ("role", role)) if v})
    return render(request, "backoffice/access_list.html", _ctx(
        request, "access", page=page, status=status, q=q, bond=bond, role=role,
        statuses=["ALL", "PENDING", "APPROVED", "GRANTED", "USED", "REJECTED", "EXPIRED", "REVOKED"],
        status_tabs=status_tabs, counts=counts, query=query,
        roles=[(r.value, r.label) for r in Role], bonds=sorted(_bond_names().items()),
    ))


@admin_required
@require_http_methods(["GET", "POST"])
def access_detail(request: HttpRequest, pk: int) -> HttpResponse:
    onboarding.sync_expired_invites()
    req = get_object_or_404(AccessRequest, pk=pk)
    existing = req.created_user or User.objects.select_related("account_state").filter(email__iexact=req.email).first()
    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"revoke", "suspend_account", "reinstate_account"} and not _step_up_ok(request):
            return redirect("backoffice:access_detail", pk=req.pk)
        note = (request.POST.get("reason") or request.POST.get("note") or "").strip()
        try:
            if action == "grant":
                _, _token, _code = onboarding.grant(
                    req, request.user,
                    role=request.POST.get("role") or None,
                    bond_code=request.POST.get("bond_code") or None,
                    company_email=request.POST.get("company_email", req.company_email),
                    note=note, request=request,
                )
                messages.success(request, f"Access granted. An invite was emailed to {req.email}.")
            elif action == "reject":
                onboarding.reject(req, request.user, note, request=request)
                messages.success(request, "Request rejected.")
            elif action == "reissue":
                onboarding.reissue_invite(req, request.user, request=request)
                messages.success(request, f"A new invite was emailed to {req.email}.")
            elif action == "revoke":
                onboarding.revoke(req, request.user, reason=note,
                                  suspend_user=(request.POST.get("suspend_user") == "on"), request=request)
                messages.success(request, f"Access revoked for {req.email}.")
            elif action == "suspend_account":
                if existing is None:
                    raise onboarding.OnboardingError("No account exists for this request yet.")
                accounts.suspend(existing, note or f"Suspended from access request #{req.pk}",
                                 actor=request.user, request=request)
                messages.success(request, f"{existing.username} suspended and signed out everywhere.")
            elif action == "reinstate_account":
                if existing is None:
                    raise onboarding.OnboardingError("No account exists for this request.")
                accounts.reinstate(existing, note, actor=request.user, request=request)
                messages.success(request, f"{existing.username} reinstated.")
            else:
                messages.error(request, "Unknown action.")
        except (onboarding.OnboardingError, accounts.AccountLifecycleError, authz.CapabilityDenied) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:access_detail", pk=req.pk)

    target_state = getattr(getattr(existing, "account_state", None), "status", "ACTIVE") if existing else ""
    target_roles = (BondMembership.objects.filter(user=existing, status=BondMembership.Status.ACTIVE)
                    if existing else [])
    return render(request, "backoffice/access_detail.html", _ctx(
        request, "access", req=req, roles=[(r.value, r.label) for r in Role],
        bonds=sorted(_bond_names().items()), existing_user=existing,
        target_state=target_state, target_roles=target_roles,
        burned=identity.is_burned_email(req.email),
    ))


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------
@admin_required
def people_list(request: HttpRequest) -> HttpResponse:
    from django.contrib.auth.models import Group
    from governance.services import groups as group_service

    group_service.ensure_groups()
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").upper()
    bond = (request.GET.get("bond") or "").upper()
    role = (request.GET.get("role") or "").upper()
    group_name = (request.GET.get("group") or "").strip()
    needs_role = bool(request.GET.get("needs_role"))

    users = User.objects.select_related("account_state", "profile").prefetch_related("bond_memberships", "groups")
    if q:
        users = users.filter(Q(username__icontains=q) | Q(email__icontains=q) | Q(first_name__icontains=q)
                             | Q(last_name__icontains=q) | Q(company_email__email__icontains=q))
    if status:
        users = users.filter(account_state__status=status)
    if bond:
        users = users.filter(bond_memberships__bond_code=bond, bond_memberships__status="ACTIVE")
    if role:
        users = users.filter(bond_memberships__role=role, bond_memberships__status="ACTIVE")
    if group_name:
        users = users.filter(groups__name=group_name)
    if needs_role:
        users = _needs_role(users)
    users = users.distinct().order_by("username")
    page = Paginator(users, 50).get_page(request.GET.get("page"))
    company = dict(CompanyEmailLink.objects.values_list("user_id", "email"))
    rows = []
    for u in page:
        roles = [m for m in u.bond_memberships.all() if m.status == "ACTIVE"]
        prof = getattr(u, "profile", None)
        rows.append({
            "user": u, "roles": roles, "company_email": company.get(u.pk, ""),
            "status": getattr(getattr(u, "account_state", None), "status", "ACTIVE"),
            "groups": sorted(g.name for g in u.groups.all()),
            "active_facility": getattr(prof, "active_facility", "") if prof else "",
        })
    state_counts = dict(AccountState.objects.values_list("status").annotate(n=Count("id")))
    people_counts = {
        "ALL": User.objects.count(),
        "ACTIVE": state_counts.get("ACTIVE", 0),
        "SUSPENDED": state_counts.get("SUSPENDED", 0),
        "BURNED": state_counts.get("BURNED", 0),
        "NEEDS_ROLE": _needs_role().distinct().count(),
    }
    return render(request, "backoffice/people_list.html", _ctx(
        request, "people", page=page, rows=rows, q=q, status=status, bond=bond, role=role,
        group_name=group_name, needs_role=needs_role, people_counts=people_counts,
        roles=[(r.value, r.label) for r in Role], bonds=sorted(_bond_names().items()),
        groups=list(Group.objects.order_by("name").values_list("name", flat=True)),
    ))


def _role_panel(person) -> dict:
    """Person-level role switches + where they apply (ITMS bonds and manually added bonds)."""
    names = _bond_names()
    assigned = set(memberships.assigned_roles(person))
    active = BondMembership.objects.filter(user=person, status=BondMembership.Status.ACTIVE)
    by_bond = {}
    for m in active:
        row = by_bond.setdefault(m.bond_code, {"bond": m.bond_code, "name": names.get(m.bond_code, m.bond_code),
                                                "roles": [], "manual": False, "itms": False})
        row["roles"].append(m.get_role_display())
        row["manual"] |= m.source == "MANUAL"
        row["itms"] |= m.source == "ITMS"
        if m.role == Role.HELPER:
            # A Helper's captures belong to one Team Leader's ITMS account at this bond.
            row["helper_id"], row["team_leader_id"] = m.pk, m.team_leader_id
            row["team_leaders"] = [
                {"id": tl.user_id, "name": tl.user.get_full_name() or tl.user.username}
                for tl in BondMembership.objects.filter(bond_code=m.bond_code, role=Role.TEAM_LEADER,
                                                        status=BondMembership.Status.ACTIVE)
                .exclude(user=person).select_related("user")]
    return {
        "roles": [{"value": r.value, "label": r.label, "on": r.value in assigned} for r in Role],
        "has_roles": bool(assigned),
        "bonds": sorted(by_bond.values(), key=lambda r: r["bond"]),
        "itms_bonds": memberships.itms_bonds(person),
    }


def _role_rows(person) -> list:
    """One row per bond the person has (or had) a role at, with the four roles as switches."""
    names = _bond_names()
    active = {}
    for m in BondMembership.objects.filter(user=person):
        active.setdefault(m.bond_code, set())
        if m.status == BondMembership.Status.ACTIVE:
            active[m.bond_code].add(m.role)
    return [{"bond": b, "name": names.get(b, b),
             "roles": [{"value": r.value, "label": r.label, "on": r.value in active[b]} for r in Role]}
            for b in sorted(active)]


@admin_required
@require_http_methods(["GET", "POST"])
def person_detail(request: HttpRequest, pk: int) -> HttpResponse:
    person = get_object_or_404(User, pk=pk)
    state = accounts.get_state(person)
    if request.method == "POST":
        action = request.POST.get("action", "")
        reason = request.POST.get("reason", "").strip()
        dangerous = {"suspend", "burn", "assign_role", "remove_role", "set_roles", "set_person_roles", "add_manual_bond",
                     "remove_manual_bond", "reinstate", "attach_company_email",
                     "revoke_company_email", "force_logout", "end_session", "reset_2fa",
                     "update_profile", "set_custom_groups", "set_temp_access",
                     "support_sync_orders", "support_sync_kits", "support_retry_submissions",
                     "support_rerun_matching", "support_run_vision"}
        if action in dangerous and not _step_up_ok(request, always_password=(action == "burn")):
            return redirect("backoffice:person_detail", pk=pk)
        try:
            if action == "update_profile":
                from core.models import OperatorProfile
                new_first = " ".join((request.POST.get("first_name") or "").split())[:150]
                new_last = " ".join((request.POST.get("last_name") or "").split())[:150]
                new_email = identity.normalize_email(request.POST.get("email", ""))
                new_bond = (request.POST.get("active_facility") or "").strip().upper()
                if new_email and ("@" not in new_email or "." not in new_email.rsplit("@", 1)[-1]):
                    raise ValueError("Enter a valid login email address.")
                if new_email and identity.is_burned_email(new_email):
                    raise ValueError("That email address is burned and cannot be used.")
                if new_email and User.objects.filter(email__iexact=new_email).exclude(pk=person.pk).exists():
                    raise ValueError("Another account already uses that login email address.")
                prof = OperatorProfile.objects.filter(user=person).first()
                before = {
                    "first_name": person.first_name, "last_name": person.last_name,
                    "email": person.email, "active_facility": prof.active_facility if prof else "",
                }
                person.first_name = new_first
                person.last_name = new_last
                if new_email or not person.email:
                    person.email = new_email
                person.save(update_fields=["first_name", "last_name", "email"])
                if new_bond:
                    if prof is None:
                        prof = OperatorProfile.objects.create(
                            user=person, active_facility=new_bond, allowed_facilities=[new_bond]
                        )
                    else:
                        allowed = list(prof.allowed_facilities or [])
                        if new_bond not in allowed:
                            allowed.append(new_bond)
                        prof.active_facility = new_bond
                        prof.allowed_facilities = allowed
                        prof.save(update_fields=["active_facility", "allowed_facilities", "updated_at"])
                after = {
                    "first_name": person.first_name, "last_name": person.last_name,
                    "email": person.email, "active_facility": prof.active_facility if prof else "",
                }
                audit.record(request.user, "person.profile_updated", target_type="user",
                             target_id=person.pk, target_label=person.username,
                             before=before, after=after, reason=reason, request=request)
                messages.success(request, "Profile updated.")
            elif action == "sync_groups":
                from governance.services import groups as group_service
                group_service.sync_user_groups(person)
                audit.record(request.user, "person.groups_synced", target_type="user",
                             target_id=person.pk, target_label=person.username,
                             after={"groups": sorted(person.groups.values_list("name", flat=True))},
                             reason=reason, request=request)
                messages.success(request, "Django groups synced with roles and account standing.")
            elif action == "set_custom_groups":
                from governance.services import groups as group_service
                custom_names = group_service.set_user_custom_groups(
                    person, request.POST.getlist("custom_groups"), request.user, request=request
                )
                messages.success(request, f"Extra Django groups updated ({', '.join(custom_names) or 'none'}).")
            elif action == "set_temp_access":
                raw_hrs = (request.POST.get("duration_hours") or "").strip()
                try:
                    hrs = max(0, min(720, int(raw_hrs)))
                except ValueError:
                    raise ValueError("Enter hours as a whole number (0 = permanent).")
                before = {"access_expires_at": state.access_expires_at.isoformat() if state.access_expires_at else None}
                if hrs == 0:
                    state.access_expires_at = None
                    state.save(update_fields=["access_expires_at"])
                    msg = "Temporary access window cleared (account no longer expires automatically)."
                else:
                    state.access_expires_at = timezone.now() + timedelta(hours=hrs)
                    state.save(update_fields=["access_expires_at"])
                    from core.models import AuthorizedDevice
                    AuthorizedDevice.objects.filter(
                        user=person, status=AuthorizedDevice.Status.EXPIRED
                    ).exclude(device_id__startswith="ACTIVE-USER-").update(
                        status=AuthorizedDevice.Status.APPROVED, expires_at=state.access_expires_at
                    )
                    AuthorizedDevice.objects.filter(
                        user=person, status=AuthorizedDevice.Status.APPROVED
                    ).exclude(device_id__startswith="ACTIVE-USER-").update(expires_at=state.access_expires_at)
                    msg = f"Temporary access valid for {hrs} hour(s) (until {state.access_expires_at:%Y-%m-%d %H:%M})."
                audit.record(request.user, "account.temp_access", target_type="user",
                             target_id=person.pk, target_label=person.username,
                             before=before,
                             after={"access_expires_at": state.access_expires_at.isoformat() if state.access_expires_at else None,
                                    "hours": hrs},
                             reason=reason, request=request)
                messages.success(request, msg)
            elif action == "suspend":
                accounts.suspend(person, reason or "Suspended by administrator", actor=request.user, request=request)
                messages.success(request, f"{person.username} is suspended and signed out everywhere.")
            elif action == "reinstate":
                accounts.reinstate(person, reason, actor=request.user, request=request)
                messages.success(request, f"{person.username} is reinstated.")
            elif action == "burn":
                if request.POST.get("confirm_username", "") != person.username:
                    messages.error(request, "Type the username exactly to confirm the burn.")
                    return redirect("backoffice:person_detail", pk=pk)
                accounts.burn(person, reason, actor=request.user, request=request)
                messages.success(request, f"{person.username} is burned. This cannot be undone.")
            elif action == "end_session":
                from django.contrib.sessions.models import Session
                from governance.models import UserSessionIndex
                key = request.POST.get("session_key", "")
                Session.objects.filter(session_key=key).delete()
                UserSessionIndex.objects.filter(session_key=key, user=person).delete()
                audit.record(request.user, "account.end_session", target_type="user", target_id=person.pk,
                             target_label=person.username, request=request)
                messages.success(request, "Session ended.")
            elif action == "unlock_signin":
                n = login_guard.clear_failures(person.username)
                audit.record(request.user, "account.unlock_signin", target_type="user", target_id=person.pk,
                             target_label=person.username, after={"cleared": n}, request=request)
                messages.success(request, "Sign-in unlocked.")
            elif action == "reset_2fa":
                from governance.services import totp
                totp.reset(person)
                audit.record(request.user, "admin.2fa_reset", target_type="user", target_id=person.pk,
                             target_label=person.username, request=request)
                messages.success(request, "2-step sign-in reset; it will be set up again at next backoffice visit.")
            elif action == "force_logout":
                n = accounts.kill_sessions(person)
                audit.record(request.user, "account.force_logout", target_type="user", target_id=person.pk,
                             target_label=person.username, after={"sessions_killed": n}, request=request)
                messages.success(request, f"Signed out {n} session(s).")
            elif action == "assign_role":
                memberships.assign_role(person, request.POST.get("bond_code", ""), request.POST.get("role", ""),
                                        actor=request.user, reason=reason, request=request)
                messages.success(request, "Role assigned.")
            elif action == "set_person_roles":
                roles = memberships.set_person_roles(person, request.POST.getlist("roles"), actor=request.user,
                                                     reason=reason, request=request)
                labels = dict(Role.choices)
                bonds = memberships.itms_bonds(person)
                messages.success(request, (f"Roles: {', '.join(labels[r] for r in roles)}." if roles else "All roles removed.")
                                 + (f" Bonds from ITMS: {', '.join(bonds)}." if roles and bonds else
                                    " Bonds arrive when they connect ITMS." if roles else ""))
            elif action == "add_manual_bond":
                memberships.add_manual_bond(person, request.POST.get("bond_code", ""), actor=request.user, request=request)
                messages.success(request, f"Added {request.POST.get('bond_code', '').upper()}.")
            elif action == "remove_manual_bond":
                memberships.remove_manual_bond(person, request.POST.get("bond_code", ""), actor=request.user, request=request)
                messages.success(request, f"Removed {request.POST.get('bond_code', '').upper()}.")
            elif action == "set_roles":
                added, removed = memberships.set_roles(
                    person, request.POST.get("bond_code", ""), request.POST.getlist("roles"),
                    actor=request.user, reason=reason, request=request)
                labels = dict(Role.choices)
                parts = ([f"added {', '.join(labels[r] for r in added)}"] if added else []) + \
                        ([f"removed {', '.join(labels[r] for r in removed)}"] if removed else [])
                messages.success(request, f"{request.POST.get('bond_code', '').upper()}: "
                                          f"{'; '.join(parts) if parts else 'no change'}.")
            elif action == "set_helper_team_leader":
                m = get_object_or_404(BondMembership, pk=request.POST.get("membership_id"), user=person,
                                      role=Role.HELPER)
                tl_id = request.POST.get("team_leader_id") or None
                if tl_id and not BondMembership.objects.filter(
                        user_id=tl_id, bond_code=m.bond_code, role=Role.TEAM_LEADER,
                        status=BondMembership.Status.ACTIVE).exists():
                    raise ValueError("Choose a Team Leader at this bond.")
                before = {"team_leader": m.team_leader_id}
                m.team_leader_id = int(tl_id) if tl_id else None
                m.save(update_fields=["team_leader", "updated_at"])
                audit.record(request.user, "membership.helper_team_leader", target_type="user",
                             target_id=person.pk, target_label=person.username, bond_code=m.bond_code,
                             before=before, after={"team_leader": m.team_leader_id}, reason=reason, request=request)
                messages.success(request, f"{m.bond_code}: Helper's captures now go to "
                                          f"{User.objects.get(pk=m.team_leader_id).get_full_name() or 'that Team Leader' if m.team_leader_id else 'nobody (no Team Leader)'}.")
            elif action == "remove_role":
                m = get_object_or_404(BondMembership, pk=request.POST.get("membership_id"), user=person)
                memberships.remove_role(m, actor=request.user, reason=reason, request=request)
                messages.success(request, "Role removed.")
            elif action == "attach_company_email":
                identity.attach_company_email(person, request.POST.get("company_email", ""),
                                              CompanyEmailLink.VerifiedVia.ADMIN_GRANT,
                                              actor=request.user, request=request)
                messages.success(request, "Company email attached and verified.")
            elif action == "revoke_company_email":
                link = CompanyEmailLink.objects.filter(user=person).first()
                if link:
                    before = {"email": link.email, "status": link.status}
                    link.status = CompanyEmailLink.Status.REVOKED
                    link.save()
                    audit.record(request.user, "identity.company_email_revoked", target_type="user",
                                 target_id=person.pk, target_label=person.username, before=before,
                                 after={"status": link.status}, reason=reason, request=request)
                    messages.success(request, "Company email revoked; company roles are inactive until a new one is attached.")
            elif action in ("support_sync_orders", "support_sync_kits", "support_retry_submissions", "support_rerun_matching", "support_run_vision"):
                from backoffice import support_ops
                bond_arg = (request.POST.get("bond_code") or "").strip().upper()
                sup_reason = reason or f"Backoffice remote repair ({action})"
                if action == "support_sync_orders":
                    res = support_ops.force_sync_orders(person, request.user, sup_reason, bond_code=bond_arg)
                elif action == "support_sync_kits":
                    res = support_ops.force_sync_kits(person, request.user, sup_reason, bond_code=bond_arg)
                elif action == "support_retry_submissions":
                    raw_pid = (request.POST.get("pair_id") or "").strip()
                    pid = int(raw_pid) if raw_pid.isdigit() else None
                    res = support_ops.retry_failed_submissions(person, request.user, sup_reason, pair_id=pid, bond_code=bond_arg)
                elif action == "support_run_vision":
                    res = support_ops.run_vision_pipeline_for_scope(
                        request.user,
                        sup_reason,
                        person=person,
                        batch_id=request.POST.get("batch_id", ""),
                        include_needs_review=request.POST.get("include_needs_review") == "on",
                    )
                else:
                    res = support_ops.rerun_batch_matching(person, request.user, sup_reason, batch_id=request.POST.get("batch_id", ""))
                audit_action = action[len("support_"):] if action.startswith("support_") else action
                audit.record(
                    request.user, f"support.{audit_action}", target_type="user",
                    target_id=person.pk, target_label=person.username,
                    reason=sup_reason, after=res, request=request,
                )
                (messages.success if res.get("ok") else messages.error)(request, res.get("message", "Done."))
            else:
                messages.error(request, "Unknown action.")
        except (accounts.AccountLifecycleError, memberships.MembershipError, ValueError,
                authz.CapabilityDenied) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:person_detail", pk=pk)

    from django.contrib.auth.models import Group
    from backoffice import support_ops
    from core.models import AuthorizedDevice, OperatorProfile
    from core.services import device_access_service
    from governance.capabilities import MANAGED_GROUP_NAMES
    from governance.services import groups as group_service

    group_service.ensure_groups()
    company = CompanyEmailLink.objects.filter(user=person).first()
    person_profile = OperatorProfile.objects.filter(user=person).first()
    origin_request = (AccessRequest.objects.filter(
        Q(created_user=person) | Q(email__iexact=person.email or "-")
    ).first())
    django_groups = authz.django_group_details(person)
    custom_groups = list(Group.objects.exclude(name__in=MANAGED_GROUP_NAMES).order_by("name"))
    person_custom_ids = {g["id"] for g in django_groups["custom_groups"]}
    device_slot_summary = device_access_service.check_account_device_slots(person, "MOBILE", email=person.email or "")
    sec_cfg = device_access_service.get_security_access_config()
    is_helper = device_access_service.user_is_time_limited_helper(person)
    return render(request, "backoffice/person_detail.html", _ctx(
        request, "people",
        person=person, state=state, company=company, role_rows=_role_rows(person), role_panel=_role_panel(person),
        person_profile=person_profile, origin_request=origin_request,
        django_groups=django_groups, custom_groups=custom_groups, person_custom_ids=person_custom_ids,
        device_slot_summary=device_slot_summary, sec_cfg=sec_cfg, is_helper=is_helper,
        memberships=BondMembership.objects.filter(user=person).order_by("status", "bond_code"),
        warnings=memberships.membership_warnings(person),
        itms_access=ItmsWarehouseAccess.objects.filter(company_email=company.email) if company else [],
        devices=AuthorizedDevice.objects.filter(Q(user=person) | Q(authorized_email__iexact=person.email or "-"))[:30],
        history=AdminAuditLog.objects.filter(target_type="user", target_id=str(person.pk))[:30],
        roles=[(r.value, r.label) for r in Role], bonds=sorted(_bond_names().items()),
        effective=authz.capability_summary(person),
        sessions=_sessions_for(person),
        signins=LoginAttempt.objects.filter(username=person.username.lower())[:20],
        signin_locked=login_guard.lock_status(person.username)[0],
        support_triage=support_ops.get_person_triage(person),
    ))


@admin_required
@require_http_methods(["GET", "POST"])
def support_hub(request: HttpRequest) -> HttpResponse:
    """Dedicated Support Hub: jump straight into View/Assist as User or run vision OCR on stuck photos."""
    from backoffice import support_ops
    from core.models import EvidenceImage, OperatorITMSSession, VehicleInstallationPair

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "run_vision":
            if not _step_up_ok(request):
                return redirect("backoffice:support_hub")
            reason = (request.POST.get("reason") or "").strip() or "Backoffice Support Hub vision pipeline"
            person_id = (request.POST.get("person_id") or "").strip()
            target_person = get_object_or_404(User, pk=int(person_id)) if person_id.isdigit() else None
            res = support_ops.run_vision_pipeline_for_scope(
                request.user,
                reason,
                person=target_person,
                facility=(request.POST.get("facility") or "").strip(),
                include_needs_review=request.POST.get("include_needs_review") == "on",
            )
            audit.record(
                request.user, "support.run_vision",
                target_type="user" if target_person else "system",
                target_id=str(target_person.pk) if target_person else "fleet",
                target_label=target_person.username if target_person else "all_unread",
                reason=reason, after=res, request=request,
            )
            (messages.success if res.get("ok") else messages.info)(request, res.get("message", "Done."))
        return redirect("backoffice:support_hub")

    q = (request.GET.get("q") or "").strip()
    bond = (request.GET.get("bond") or "").strip().upper()
    issues_only = request.GET.get("issues") == "1"

    users = (
        User.objects.filter(is_superuser=False, is_active=True)
        .exclude(account_state__status__in=[AccountState.Status.SUSPENDED, AccountState.Status.BURNED])
        .select_related("account_state")
        .prefetch_related("bond_memberships")
    )
    if q:
        users = users.filter(
            Q(username__icontains=q) | Q(email__icontains=q)
            | Q(first_name__icontains=q) | Q(last_name__icontains=q)
        )
    if bond:
        users = users.filter(bond_memberships__bond_code=bond, bond_memberships__status="ACTIVE")
    users = users.distinct().order_by("first_name", "last_name", "username")

    itms_map = {s.user_id: s for s in OperatorITMSSession.objects.all()}
    unread_qs = EvidenceImage.objects.filter(
        is_file_pruned=False,
        status__in=[EvidenceImage.Status.NEW, EvidenceImage.Status.PROCESSING, EvidenceImage.Status.FAILED],
    ).exclude(vault_file="")
    fleet_unread_count = unread_qs.count()
    fleet_needs_review_count = EvidenceImage.objects.filter(
        is_file_pruned=False, status=EvidenceImage.Status.NEEDS_REVIEW
    ).exclude(vault_file="").count()

    rows = []
    for u in users:
        memberships_active = [m for m in u.bond_memberships.all() if m.status == "ACTIVE"]
        u_bonds = sorted({m.bond_code for m in memberships_active if m.bond_code})
        sess = itms_map.get(u.pk)
        cookie_valid = bool(sess and sess.is_cookie_valid())
        if u_bonds:
            pair_q = Q(facility_code__in=u_bonds) | Q(order__facility_code__in=u_bonds)
            img_q = Q(batch__facility_code__in=u_bonds) | Q(batch__operator=u)
        else:
            pair_q = Q(operator=u)
            img_q = Q(batch__operator=u)
        unread_cnt = unread_qs.filter(img_q).count()
        stuck_cnt = VehicleInstallationPair.objects.filter(is_deleted=False).filter(pair_q).filter(
            verification_status__in=[
                VehicleInstallationPair.VerificationStatus.FAILED,
                VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
                VehicleInstallationPair.VerificationStatus.CONFLICT,
            ]
        ).count()
        needs_attention = bool(unread_cnt or stuck_cnt or (sess and not cookie_valid))
        if issues_only and not needs_attention:
            continue
        rows.append({
            "user": u,
            "roles": memberships_active,
            "bonds": u_bonds,
            "itms_email": sess.itms_email if sess else "",
            "itms_ok": cookie_valid,
            "itms_has_session": sess is not None,
            "unread_photos": unread_cnt,
            "stuck_pairs": stuck_cnt,
            "needs_attention": needs_attention,
        })

    rows.sort(key=lambda r: (-(r["unread_photos"] + r["stuck_pairs"]), 0 if r["needs_attention"] else 1, r["user"].username.lower()))
    page = Paginator(rows, 40).get_page(request.GET.get("page"))
    return render(request, "backoffice/support.html", _ctx(
        request, "support",
        page=page, q=q, bond=bond, issues_only=issues_only,
        bonds=sorted(_bond_names().items()),
        fleet_unread_count=fleet_unread_count,
        fleet_needs_review_count=fleet_needs_review_count,
    ))


@admin_required
@require_POST
def support_start(request: HttpRequest, pk: int) -> HttpResponse:
    """Start an audited, 15-minute support session (read_only or assist) for `person` and open `/`."""
    from governance import support_session

    person = get_object_or_404(User, pk=pk)
    if not _step_up_ok(request):
        return redirect("backoffice:person_detail", pk=pk)
    mode = (request.POST.get("mode") or "read_only").strip().lower()
    reason = (request.POST.get("reason") or "").strip()
    bond_code = (request.POST.get("bond_code") or "").strip().upper()
    try:
        support_session.start_support_session(
            request,
            actor=request.user,
            target=person,
            mode=mode,
            reason=reason,
            bond_code=bond_code,
        )
        return redirect("/")
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:person_detail", pk=pk)


@admin_required
@require_POST
def support_stop(request: HttpRequest) -> HttpResponse:
    """Exit an active support session and return to the person's backoffice page."""
    from governance import support_session

    ended = support_session.stop_support_session(request, ended_reason="backoffice_stop")
    if ended and ended.get("target_id"):
        messages.info(request, f"Ended support session for {ended.get('target_username')}.")
        return redirect("backoffice:person_detail", pk=ended["target_id"])
    return redirect("backoffice:overview")


@admin_required
def api_person_triage(request: HttpRequest, pk: int) -> HttpResponse:
    """JSON diagnostic snapshot for live triage refresh in Backoffice."""
    from django.http import JsonResponse
    from backoffice import support_ops

    person = get_object_or_404(User, pk=pk)
    data = support_ops.get_person_triage(person)
    # Serialize datetimes cleanly for JSON
    itms = dict(data["itms"])
    if itms.get("last_verified_at"):
        itms["last_verified_at"] = itms["last_verified_at"].isoformat()
    pairs = [
        {**p, "updated_at": p["updated_at"].isoformat() if p.get("updated_at") else ""}
        for p in data["problem_pairs"]
    ]
    batches = [
        {**b, "created_at": b["created_at"].isoformat() if b.get("created_at") else ""}
        for b in data["recent_batches"]
    ]
    sync_meta = [
        {
            **m,
            "last_orders_synced_at": m["last_orders_synced_at"].isoformat() if m.get("last_orders_synced_at") else "",
            "last_kits_synced_at": m["last_kits_synced_at"].isoformat() if m.get("last_kits_synced_at") else "",
        }
        for m in data["sync_meta"]
    ]
    return JsonResponse({
        "success": True,
        "bonds": data["bonds"],
        "itms": itms,
        "counts": data["counts"],
        "problem_pairs": pairs,
        "recent_batches": batches,
        "sync_meta": sync_meta,
    })


def _sessions_for(person):
    from django.contrib.sessions.models import Session
    from governance.models import UserSessionIndex

    live = set(Session.objects.filter(expire_date__gt=timezone.now()).values_list("session_key", flat=True))
    return [s for s in UserSessionIndex.objects.filter(user=person).order_by("-created_at") if s.session_key in live]


# ---------------------------------------------------------------------------
# Bonds
# ---------------------------------------------------------------------------
@admin_required
def bonds(request: HttpRequest) -> HttpResponse:
    from core.models import QualityFlag, VehicleInstallationPair

    names = _bond_names()
    codes = set(names) | set(BondMembership.objects.values_list("bond_code", flat=True))
    rows = []
    for code in sorted(c for c in codes if c):
        members = BondMembership.objects.filter(bond_code=code, status="ACTIVE").select_related("user")
        by_role = {}
        for m in members:
            by_role.setdefault(m.get_role_display(), []).append(m.user)
        rows.append({
            "code": code, "name": names.get(code, code), "by_role": by_role,
            "open_flags": QualityFlag.objects.filter(bond_code=code, status="OPEN").count(),
            "pending_review": VehicleInstallationPair.objects.filter(
                facility_code=code, verification_status__in=["PENDING_REVIEW", "CONFLICT"]).count(),
            "itms_emails": list(ItmsWarehouseAccess.objects.filter(bond_code=code, active=True)
                                .values_list("company_email", flat=True)),
        })
    # "- STORAGE" is the kit store of the same physical bond: show it inside its parent, not as another bond.
    by_code = {r["code"]: r for r in rows}
    grouped = []
    for r in rows:
        parent = by_code.get(r["code"][: -len("_STORAGE")]) if r["code"].endswith("_STORAGE") else None
        if parent is not None:
            parent.setdefault("stores", []).append(r)
        else:
            grouped.append(r)
    return render(request, "backoffice/bonds.html", _ctx(request, "bonds", rows=grouped))


# ---------------------------------------------------------------------------
# Kill switches & policy flags
# ---------------------------------------------------------------------------
EDITABLE_POLICY_FLAGS = list(flags.POLICY_METADATA.keys())


def _flag_label(key: str) -> str:
    if key.startswith("switch."):
        short = key[len("switch."):]
        if short in switches.SWITCHES:
            return switches.SWITCHES[short]["label"]
    if key in switches.SWITCHES:
        return switches.SWITCHES[key]["label"]
    if key in flags.FEATURES:
        return flags.FEATURES[key]["label"]
    if key in flags.POLICY_METADATA:
        return flags.POLICY_METADATA[key]["label"]
    if key.startswith("setting."):
        from governance.services.service_control import CENTRAL_SETTINGS
        short = key[len("setting."):]
        if short in CENTRAL_SETTINGS:
            return CENTRAL_SETTINGS[short]["label"]
    return key


@admin_required
@require_http_methods(["GET", "POST"])
def controls(request: HttpRequest) -> HttpResponse:
    import re as _re

    if request.method == "POST":
        if not _step_up_ok(request):
            return redirect("backoffice:controls")
        action = request.POST.get("action")
        reason = request.POST.get("reason", "").strip()
        try:
            if action == "switch":
                key = request.POST.get("key", "")
                value = request.POST.get("value") == "on"
                extra = {"message": request.POST.get("maintenance_message", ""),
                         "title": request.POST.get("maintenance_title", "")}
                switches.set_switch(key, value, actor=request.user, reason=reason, request=request, extra=extra)
                messages.success(request, f"{switches.SWITCHES[key]['label']} is now {'ON' if value else 'OFF'}.")
            elif action == "feature":
                key = request.POST.get("key", "")
                meta = flags.FEATURES.get(key)
                if meta is None:
                    raise ValueError("Unknown feature.")
                bond = request.POST.get("bond", "").strip().upper()
                if bond and not meta.get("per_bond"):
                    raise ValueError("This feature can't be set per bond.")
                if request.POST.get("value") == "clear":
                    if not bond:
                        raise ValueError("Choose the bond whose override to remove.")
                    flags.clear_flag(key, bond, actor=request.user, reason=reason, request=request)
                    messages.success(request, f"{meta['label']}: {bond} follows the global setting again.")
                else:
                    value = request.POST.get("value") == "on"
                    flags.set_flag(key, value, actor=request.user, bond_code=bond, reason=reason, request=request)
                    messages.success(request, f"{meta['label']} is now {'ON' if value else 'OFF'}"
                                              f"{' for ' + bond if bond else ''}.")
            elif action == "policy":
                key = request.POST.get("key", "")
                if key not in EDITABLE_POLICY_FLAGS:
                    raise ValueError("That setting can't be edited here.")
                pmeta = flags.POLICY_METADATA[key]
                raw = request.POST.get("value", "").strip()
                if pmeta["type"] == "domains":
                    domains = [v.strip().lower().lstrip("@") for v in raw.split(",") if v.strip()]
                    if not domains:
                        raise ValueError("Enter at least one company email domain (e.g. itms-ug.com).")
                    for d in domains:
                        if not _re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+", d):
                            raise ValueError(f"'{d}' is not a valid domain name (e.g. itms-ug.com).")
                    value = domains
                else:
                    try:
                        value = int(raw)
                    except ValueError:
                        raise ValueError(f"{pmeta['label']} must be a whole number.")
                    lo, hi = int(pmeta.get("min", 1)), int(pmeta.get("max", 10000))
                    if not (lo <= value <= hi):
                        raise ValueError(f"{pmeta['label']} must be between {lo} and {hi} {pmeta['unit']}.")
                flags.set_flag(key, value, actor=request.user, reason=reason, request=request)
                messages.success(request, f"{pmeta['label']} updated.")
        except (ValueError, KeyError) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:controls")

    policy = []
    for k in EDITABLE_POLICY_FLAGS:
        pmeta = flags.POLICY_METADATA[k]
        val = flags.get_flag(k)
        if pmeta["type"] == "domains":
            formatted_val = ", ".join(f"@{d}" for d in (val or [])) or "None"
            raw_val = ", ".join(val or [])
        else:
            formatted_val = f"{val} {pmeta['unit']}"
            raw_val = val
        policy.append({
            "key": k,
            "label": pmeta["label"],
            "help": pmeta["help"],
            "unit": pmeta["unit"],
            "type": pmeta["type"],
            "is_list": pmeta["type"] == "domains",
            "min": pmeta.get("min"),
            "max": pmeta.get("max"),
            "placeholder": pmeta.get("placeholder", ""),
            "value": val,
            "raw_value": raw_val,
            "formatted_value": formatted_val,
        })

    from core.services import config_service
    flag_rows = []
    for row in FeatureFlag.objects.select_related("updated_by")[:100]:
        flag_rows.append({
            "key": row.key,
            "label": _flag_label(row.key),
            "bond_code": row.bond_code,
            "value": row.value,
            "updated_by": row.updated_by,
            "updated_at": row.updated_at,
        })

    return render(request, "backoffice/controls.html", _ctx(
        request, "controls", switches=switches.all_switches(), policy=policy,
        features=flags.feature_rows(), bond_codes=sorted(c for c in _bond_names() if c and not c.endswith("_STORAGE")),
        maintenance=config_service.get_maintenance_config(),
        flag_rows=flag_rows,
    ))


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def devices(request: HttpRequest) -> HttpResponse:
    from core.models import AuthorizedDevice
    from core.services import device_access_service, device_info_service
    from governance.services.device_admission import device_code

    def _hydrated_eligible(dev_obj: AuthorizedDevice) -> tuple[bool, str]:
        if (not dev_obj.os_name or not dev_obj.browser) and dev_obj.user_agent:
            parsed = device_info_service.parse_user_agent(dev_obj.user_agent)
            if parsed.get("os_name") and not dev_obj.os_name:
                dev_obj.os_name = parsed["os_name"][:40]
                dev_obj.os_version = (dev_obj.os_version or parsed.get("os_version", ""))[:40]
            if parsed.get("browser") and not dev_obj.browser:
                dev_obj.browser = parsed["browser"][:40]
                dev_obj.browser_version = (dev_obj.browser_version or parsed.get("browser_version", ""))[:40]
            if parsed.get("device_model") and not dev_obj.device_model:
                dev_obj.device_model = parsed["device_model"][:80]
        return device_info_service.assess_device_eligibility(dev_obj)

    now = timezone.now()
    AuthorizedDevice.objects.filter(
        status=AuthorizedDevice.Status.APPROVED, expires_at__isnull=False, expires_at__lte=now
    ).update(status=AuthorizedDevice.Status.EXPIRED)

    if request.method == "POST" and request.POST.get("device_pk"):
        from governance.services import device_admission
        dev = get_object_or_404(AuthorizedDevice, pk=request.POST.get("device_pk"))
        action = request.POST.get("action")
        if action == "approve_device":
            eligible, inelig_reason = _hydrated_eligible(dev)
            if not eligible:
                from governance.services.fleet import security_event
                security_event("DEVICE_INELIGIBLE", request=request, user=dev.user, device_id=dev.device_id,
                               reason=inelig_reason[:200])
                audit.record(request.user, "device.approve_rejected", target_type="device", target_id=dev.device_id,
                             target_label=f"{dev.device_name} ({device_code(dev.device_id)})",
                             reason=inelig_reason, request=request)
                messages.error(request, inelig_reason)
                return redirect(f"/backoffice/devices/?status={request.GET.get('status', '')}")
            person = User.objects.filter(pk=request.POST.get("user_pk") or 0).first()
            raw_dur = (request.POST.get("duration_hours") or "").strip()
            dur_val = int(raw_dur) if raw_dur.isdigit() else None
            replace_existing = request.POST.get("replace_existing") == "on"
            try:
                device_admission.approve(dev, request.user, user=person, request=request,
                                         duration_hours=dur_val, replace_existing=replace_existing)
                messages.success(request, f"Approved {dev.device_name} ({device_code(dev.device_id)})"
                                          + (f" for {person.username}." if person else "."))
            except ValueError as exc:
                messages.error(request, str(exc))
        elif action == "extend_device":
            raw_dur = (request.POST.get("duration_hours") or "").strip()
            try:
                hrs = int(raw_dur) if raw_dur else 12
                device_admission.extend_device_access(dev, request.user, hours=hrs, request=request)
                messages.success(request, f"Updated access window for {dev.device_name} ({'permanent' if hrs <= 0 else f'+{hrs}h'}).")
            except ValueError as exc:
                messages.error(request, str(exc))
        elif action == "block_device":
            device_admission.block(dev, request.user, reason=request.POST.get("reason", ""), request=request)
            messages.success(request, f"Blocked {dev.device_name}; its sessions were ended.")
        return redirect(f"/backoffice/devices/?status={request.GET.get('status', '')}")

    if request.method == "POST":
        action = request.POST.get("action")
        target = request.POST.get("target", "").strip()
        reason = request.POST.get("reason", "").strip() or "Blocked from backoffice"
        if action == "block":
            ok, msg, _ = device_access_service.block_device_or_network_target(target, reason=reason, admin_user=request.user)
        elif action == "unblock":
            ok, msg, *_ = device_access_service.unblock_device_or_target(target)
        else:
            ok, msg = False, "Unknown action."
        audit.record(request.user, f"device.{action}", target_type="device", target_id=target,
                     target_label=target, reason=reason, after={"ok": ok, "message": msg}, request=request)
        (messages.success if ok else messages.error)(request, msg)
        return redirect("backoffice:devices")

    has_pending = AuthorizedDevice.objects.filter(status=AuthorizedDevice.Status.PENDING).exists()
    status = (request.GET.get("status") if "status" in request.GET else ("PENDING" if has_pending else "")).upper()
    qs = AuthorizedDevice.objects.select_related("user").order_by("-requested_at", "-last_seen_at")
    if status:
        qs = qs.filter(status=status)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    sec_cfg = device_access_service.get_security_access_config()
    for d in page:
        d.code = device_code(d.device_id)
        d.eligible, d.ineligible_reason = _hydrated_eligible(d)
        d.req_label = (
            (d.request_name or "").strip()
            or ((d.user.get_full_name() or d.user.username) if d.user else "")
            or (d.authorized_email or "").strip()
            or "—"
        )
        d.req_email = (
            (d.request_email or "").strip()
            or (d.authorized_email or "").strip()
            or ((d.user.email or "").strip() if d.user else "")
        )
        d.link_label = d.get_linked_via_display() if hasattr(d, "get_linked_via_display") else d.linked_via
        d.slot_info = (
            device_access_service.check_account_device_slots(
                d.user, d.device_type, exclude_device_id=d.device_id, email=d.req_email
            )
            if d.user else None
        )
        d.is_helper = device_access_service.user_is_time_limited_helper(d.user)
    return render(request, "backoffice/devices.html", _ctx(
        request, "devices", page=page, status=status, sec_cfg=sec_cfg,
        statuses=["PENDING", "APPROVED", "BLOCKED", "REVOKED", "EXPIRED", ""],
        people=User.objects.filter(is_active=True).order_by("username"),
    ))


# ---------------------------------------------------------------------------
# Reports (cross-bond)
# ---------------------------------------------------------------------------
def _report_filter_options():
    """Collect all distinct bond codes and ITMS accounts across warehouses, orders, pairs, batches, and ledgers."""
    from core.models import DailyStockLedger, IngestionBatch, InstallationOrder, VehicleInstallationPair, Warehouse

    bonds = (
        set(Warehouse.objects.exclude(code="").values_list("code", flat=True))
        | set(InstallationOrder.objects.exclude(facility_code="").values_list("facility_code", flat=True).distinct())
        | set(VehicleInstallationPair.objects.filter(is_deleted=False).exclude(facility_code="").values_list("facility_code", flat=True).distinct())
        | set(IngestionBatch.objects.exclude(facility_code="").values_list("facility_code", flat=True).distinct())
        | set(DailyStockLedger.objects.exclude(facility_code="").values_list("facility_code", flat=True).distinct())
        | set(ItmsWarehouseAccess.objects.exclude(bond_code="").values_list("bond_code", flat=True).distinct())
    )
    accts = (
        set(InstallationOrder.objects.exclude(account_email="").values_list("account_email", flat=True).distinct())
        | set(VehicleInstallationPair.objects.filter(is_deleted=False).exclude(account_email="").values_list("account_email", flat=True).distinct())
        | set(IngestionBatch.objects.exclude(account_email="").values_list("account_email", flat=True).distinct())
        | set(ItmsWarehouseAccess.objects.exclude(company_email="").values_list("company_email", flat=True).distinct())
    )
    clean_bonds = sorted({b.strip().upper() for b in bonds if b and b.strip()})
    clean_accts = sorted({a.strip().lower() for a in accts if a and a.strip()})
    return clean_bonds, clean_accts


@admin_required
def reports(request: HttpRequest) -> HttpResponse:
    from core.models import QualityFlag, VehicleInstallationPair
    from core.services import monthly_report_service

    try:
        days = max(1, min(90, int(request.GET.get("days", 1))))
    except ValueError:
        days = 1

    try:
        m_year, m_month, _, _ = monthly_report_service.parse_month_param(request.GET.get("month"))
    except ValueError:
        today = timezone.localdate()
        m_year, m_month = today.year, today.month
    selected_bond = (request.GET.get("bond") or "").strip().upper()
    if selected_bond in ("ALL", "*"):
        selected_bond = ""
    selected_account = (request.GET.get("account") or "").strip().lower()
    if selected_account in ("all", "*"):
        selected_account = ""

    since = timezone.now() - timedelta(days=days)
    pairs = VehicleInstallationPair.objects.filter(
        is_deleted=False, updated_at__gte=since
    ).select_related("order", "front_image__batch", "rear_image__batch")
    if selected_bond:
        pairs = pairs.filter(Q(facility_code__iexact=selected_bond) | Q(facility_code="", order__facility_code__iexact=selected_bond))
    if selected_account:
        pairs = pairs.filter(
            Q(account_email__iexact=selected_account)
            | Q(account_email="", front_image__batch__account_email__iexact=selected_account)
            | Q(account_email="", rear_image__batch__account_email__iexact=selected_account)
        )

    table: dict[str, dict[str, int]] = {}
    for p in pairs:
        batch_obj = (p.front_image.batch if p.front_image and p.front_image.batch else None) or (
            p.rear_image.batch if p.rear_image and p.rear_image.batch else None
        )
        b = ((p.facility_code or (batch_obj.facility_code if batch_obj else "") or (p.order.facility_code if p.order else "")) or "").strip().upper() or "-"
        table.setdefault(b, {})[p.verification_status] = table.get(b, {}).get(p.verification_status, 0) + 1

    flags_qs = QualityFlag.objects.filter(raised_at__gte=since)
    if selected_bond:
        flags_qs = flags_qs.filter(bond_code__iexact=selected_bond)
    flags_by_bond = {
        (code or "").strip().upper() or "-": n
        for code, n in flags_qs.values_list("bond_code").annotate(n=Count("id"))
    }
    statuses = ["PENDING_REVIEW", "CONFLICT", "APPROVED", "SUBMITTED", "FAILED"]
    all_recent_bonds = sorted(set(table) | set(flags_by_bond))
    rows = [{"bond": b, "counts": [table.get(b, {}).get(s, 0) for s in statuses], "flags": flags_by_bond.get(b, 0)}
            for b in all_recent_bonds]

    monthly = monthly_report_service.get_monthly_summary(
        m_year, m_month, bond_code=selected_bond, account_email=selected_account
    )
    bond_options, account_options = _report_filter_options()
    return render(request, "backoffice/reports.html", _ctx(
        request, "reports", rows=rows, statuses=statuses, days=days,
        monthly=monthly,
        selected_bond=selected_bond or "ALL", bond_options=bond_options,
        selected_account=selected_account or "ALL", account_options=account_options,
    ))


@admin_required
def reports_monthly_csv(request: HttpRequest) -> HttpResponse:
    from core.services import monthly_report_service

    try:
        m_year, m_month, _, _ = monthly_report_service.parse_month_param(request.GET.get("month"))
        selected_bond = (request.GET.get("bond") or "").strip().upper()
        if selected_bond in ("ALL", "*"):
            selected_bond = ""
        selected_account = (request.GET.get("account") or "").strip().lower()
        if selected_account in ("all", "*"):
            selected_account = ""
        filename, csv_text = monthly_report_service.generate_monthly_csv(
            m_year, m_month, bond_code=selected_bond, section=request.GET.get("section", "all"),
            account_email=selected_account,
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("backoffice:reports")
    resp = HttpResponse(csv_text, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
@admin_required
def audit_log(request: HttpRequest) -> HttpResponse:
    qs = AdminAuditLog.objects.select_related("actor")
    action = (request.GET.get("action") or "").strip()
    who = (request.GET.get("who") or "").strip()
    target_type = (request.GET.get("target_type") or "").strip()
    bond = (request.GET.get("bond") or "").strip().upper()
    if action:
        qs = qs.filter(action__startswith=action)
    if target_type:
        qs = qs.filter(target_type__iexact=target_type)
    if bond:
        qs = qs.filter(bond_code__iexact=bond)
    if who:
        qs = qs.filter(
            Q(actor_label__icontains=who)
            | Q(target_label__icontains=who)
            | Q(target_id__icontains=who)
            | Q(reason__icontains=who)
        )
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    actions = sorted(set(AdminAuditLog.objects.values_list("action", flat=True)))
    target_types = sorted(set(AdminAuditLog.objects.exclude(target_type="").values_list("target_type", flat=True)))
    return render(request, "backoffice/audit.html", _ctx(
        request, "audit", page=page, action=action, who=who, actions=actions,
        target_type=target_type, target_types=target_types, bond=bond,
    ))


# ---------------------------------------------------------------------------
# Technical
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def technical(request: HttpRequest) -> HttpResponse:
    from backoffice import server_ops
    from core.services import config_service, maintenance_service
    from core.version import get_version_info

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "optimize_db":
            result = maintenance_service.optimize_database()
        elif action == "clean_storage":
            result = maintenance_service.clean_storage_lifecycle()
        elif action == "check_updates":
            from core.services import update_service
            result = update_service.check_for_updates(force=True)
        elif action == "host_action":
            # Same 15-minute confirmation window as every other backoffice action (no extra password prompts).
            if not _step_up_ok(request):
                return redirect("backoffice:technical")
            host_action = (request.POST.get("host_action") or "").strip()
            try:
                result = server_ops.run_host_action(host_action)
                audit.record(
                    request.user, f"technical.host.{host_action}",
                    target_type="system", target_label=host_action,
                    reason=request.POST.get("reason", "").strip(),
                    after=result, request=request,
                )
                (messages.success if result.get("ok") else messages.error)(request, result.get("message", "Done."))
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect("backoffice:technical")
        else:
            result = {"error": "Unknown action."}
        audit.record(request.user, f"technical.{action}", target_type="system", target_label=action,
                     after={"result": str(result)[:500]}, request=request)
        messages.info(request, f"{action}: {str(result)[:300]}")
        return redirect("backoffice:technical")

    db = config_service.get_active_database_info()
    selected_log = (request.GET.get("log") or "web").strip()
    try:
        log_tail = server_ops.read_log_tail(selected_log, lines=120)
    except ValueError:
        selected_log = "web"
        log_tail = server_ops.read_log_tail("web", lines=120)
    host_actions = (
        [
            {"key": k, "label": v["label"], "requires_maintenance": v["requires_maintenance"]}
            for k, v in server_ops.HOST_ACTIONS.items()
        ]
        if os.name == "posix"
        else []
    )
    return render(request, "backoffice/technical.html", _ctx(
        request, "technical", version=get_version_info(), db=db,
        burned=BurnedIdentity.objects.count(),
        governance_enforced=authz.enforcement_enabled(),
        server_health=server_ops.get_server_health(),
        log_sources=server_ops.list_log_sources(),
        selected_log=selected_log,
        log_tail=log_tail,
        host_actions=host_actions,
    ))


@admin_required
def api_server_health(request: HttpRequest) -> HttpResponse:
    from django.http import JsonResponse
    from backoffice import server_ops

    return JsonResponse({"success": True, **server_ops.get_server_health()})


@admin_required
def api_server_logs(request: HttpRequest) -> HttpResponse:
    from django.http import JsonResponse
    from backoffice import server_ops

    log_key = (request.GET.get("log") or "web").strip()
    try:
        lines = int(request.GET.get("lines", 120))
    except (ValueError, TypeError):
        lines = 120
    try:
        return JsonResponse({"success": True, **server_ops.read_log_tail(log_key, lines=lines)})
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)


# ---------------------------------------------------------------------------
# Installs (central policy sync)
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def installs(request: HttpRequest) -> HttpResponse:
    from governance.models import InstallRegistration
    from governance.services import policy_sync

    from governance.models import EnrollmentToken, InstallLifecycleEvent
    from governance.services import fleet

    new_code = None
    new_token = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("issue_token", "revoke_token", "release_policy"):
            if not _step_up_ok(request):
                return redirect("backoffice:installs")
            try:
                if action == "issue_token":
                    token, code = fleet.issue_token(
                        request.user, bond_code=request.POST.get("bond_code", ""), label=request.POST.get("label", ""),
                        max_seats=int(request.POST.get("max_seats") or 5), hours=int(request.POST.get("hours") or 24),
                        allowed_ip_cidr=request.POST.get("allowed_ip_cidr", ""), request=request)
                    new_token = {"token": token, "code": code,
                                 "commands": fleet.install_commands(code, request.build_absolute_uri("/").rstrip("/"))}
                    messages.success(request, "Install link created. Copy it now: it is shown only once.")
                elif action == "revoke_token":
                    fleet.revoke_token(get_object_or_404(EnrollmentToken, pk=request.POST.get("token_pk")),
                                       request.user, request=request)
                    messages.success(request, "Install link revoked.")
                else:
                    fleet.set_release_policy(request.user, request.POST.get("min_version", ""),
                                             request.POST.get("zip_sha256", ""),
                                             request.POST.get("auto_update") == "on", request=request)
                    messages.success(request, "Release policy saved. Installs receive it on their next check-in.")
            except (ValueError, fleet.FleetError) as exc:
                messages.error(request, str(exc))
            if new_token is None:
                return redirect("backoffice:installs")
        elif action == "create":
            inst, code = policy_sync.create_install(request.POST.get("name", ""), request.user, request=request)
            new_code = {"name": inst.name, "code": code}
            messages.success(request, f"Install '{inst.name}' created. Enroll it within 24 hours.")
        else:
            if not _step_up_ok(request):
                return redirect("backoffice:installs")
            inst = get_object_or_404(InstallRegistration, pk=request.POST.get("install_pk"))
            reason = request.POST.get("reason", "").strip()
            before = {"status": inst.status, "locked": inst.locked}
            if action == "lock":
                inst.locked, inst.lock_reason = True, reason or "Locked by administrator"
            elif action == "unlock":
                inst.locked, inst.lock_reason = False, ""
            elif action == "revoke":
                inst.status, inst.secret = InstallRegistration.Status.REVOKED, ""
            inst.save()
            audit.record(request.user, f"install.{action}", target_type="install", target_id=inst.install_id,
                         target_label=inst.name, before=before, after={"status": inst.status, "locked": inst.locked},
                         reason=reason, request=request)
            messages.success(request, f"{inst.name}: {action} done. It takes effect on the next check-in.")
        if new_code is None and new_token is None:
            return redirect("backoffice:installs")

    now = timezone.now()
    policy = fleet.release_policy()
    rows = []
    for inst in InstallRegistration.objects.all():
        age = (now - inst.last_seen_at).total_seconds() if inst.last_seen_at else None
        rows.append({"inst": inst, "online": age is not None and age < 180,
                     "behind": inst.status == "ACTIVE" and inst.policy_version_acked < policy_sync.policy_version(),
                     "outdated": inst.status == "ACTIVE" and fleet.is_outdated(inst.app_version, policy),
                     "disk_free": (inst.device_info or {}).get("disk_free_gb")})
    return render(request, "backoffice/installs.html", _ctx(
        request, "installs", rows=rows, new_code=new_code, new_token=new_token,
        policy_version=policy_sync.policy_version(), central_url=request.build_absolute_uri("/").rstrip("/"),
        tokens=EnrollmentToken.objects.select_related("issued_by")[:30], policy=policy, now=now,
        events=InstallLifecycleEvent.objects.select_related("install", "token")[:50],
    ))


# ---------------------------------------------------------------------------
# Sign-ins (history + lockouts)
# ---------------------------------------------------------------------------
@admin_required
def signins(request: HttpRequest) -> HttpResponse:
    from governance.models import LoginAttempt
    from governance.services import login_guard

    qs = LoginAttempt.objects.select_related("user")
    show = (request.GET.get("show") or "").lower()
    who = (request.GET.get("who") or "").strip().lower()
    event_type = (request.GET.get("event_type") or "").strip().upper()
    if show == "failed":
        qs = qs.filter(success=False)
    if who:
        qs = qs.filter(Q(username__icontains=who) | Q(ip_address__icontains=who) | Q(device_id__icontains=who))
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    since = timezone.now() - login_guard.WINDOW
    hot = (LoginAttempt.objects.filter(success=False, created_at__gte=since).exclude(reason="CLEARED_BY_ADMIN")
           .values("username").annotate(n=Count("id")).filter(n__gte=login_guard.USER_FAIL_LIMIT).order_by("-n"))
    from governance.models import SecurityEvent
    events = SecurityEvent.objects.select_related("user")
    if who:
        events = events.filter(Q(username__icontains=who) | Q(client_ip__icontains=who)
                               | Q(device_id__icontains=who) | Q(reason__icontains=who))
    if event_type:
        events = events.filter(event_type=event_type)
    anomalies = SecurityEvent.objects.filter(event_type__startswith="ANOMALY_",
                                             created_at__gte=timezone.now() - timedelta(days=7)).count()
    return render(request, "backoffice/signins.html", _ctx(
        request, "signins", page=page, show=show, who=who, locked=hot, security_events=events[:80],
        anomalies_7d=anomalies, event_type=event_type, event_types=SecurityEvent.Type.choices,
    ))


# ---------------------------------------------------------------------------
# Photos: every uploaded photo, all accounts and bonds (MUST_FIX 3: diagnose cross-account uploads)
# ---------------------------------------------------------------------------
def _media_url(rel_path) -> str:
    cleaned = str(rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not cleaned:
        return ""
    return f"/{cleaned}" if cleaned.startswith("media/") else f"/media/{cleaned}"


@admin_required
@require_http_methods(["GET", "POST"])
def photos(request: HttpRequest) -> HttpResponse:
    from datetime import date as dt_date
    from urllib.parse import urlencode
    from backoffice import support_ops

    if not flags.feature_on("feature.backoffice_photos"):
        messages.error(request, "The photo browser is turned off (Controls > Features).")
        return redirect("backoffice:controls")

    from core.models import EvidenceImage, IngestionBatch

    src = request.POST if request.method == "POST" else request.GET
    f = {k: (src.get(k) or "").strip()
         for k in ("q", "scope", "account_email", "facility", "status", "orientation", "date")}

    # Resolve unified Account / Bond selector ("bond:AGM", "acct:email@...", or bare bond/email).
    raw_scope = f["scope"]
    eff_account = f["account_email"]
    eff_facility = f["facility"]
    if raw_scope:
        if raw_scope.startswith("bond:"):
            eff_facility = raw_scope[5:].strip()
            eff_account = ""
        elif raw_scope.startswith("acct:"):
            eff_account = raw_scope[5:].strip()
            eff_facility = ""
        elif "@" in raw_scope:
            eff_account = raw_scope
        else:
            eff_facility = raw_scope
    elif eff_account and not f["scope"]:
        f["scope"] = f"acct:{eff_account}"
    elif eff_facility and not f["scope"]:
        f["scope"] = f"bond:{eff_facility}"

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "run_vision":
            if not _step_up_ok(request):
                redir_q = urlencode({k: v for k, v in f.items() if v})
                return redirect(f"{request.path}?{redir_q}" if redir_q else "backoffice:photos")
            raw_id = (request.POST.get("image_id") or "").strip()
            img_id = raw_id or None
            reason = (request.POST.get("reason") or "").strip() or "Backoffice photo vision run"
            res = support_ops.run_vision_pipeline_for_scope(
                request.user,
                reason,
                image_id=img_id,
                batch_id=request.POST.get("batch_id", ""),
                account_email=eff_account,
                facility=eff_facility,
                q=f["q"],
                date_str=f["date"],
                status_filter=f["status"],
                orientation=f["orientation"],
                include_needs_review=request.POST.get("include_needs_review") == "on",
            )
            audit.record(
                request.user, "photos.run_vision",
                target_type="image" if img_id else "batch",
                target_id=str(img_id or eff_facility or "filter"),
                target_label=eff_account or eff_facility or "filtered_photos",
                reason=reason, after=res, request=request,
            )
            (messages.success if res.get("ok") else messages.info)(request, res.get("message", "Done."))
        redir_q = urlencode({k: v for k, v in f.items() if v})
        return redirect(f"{request.path}?{redir_q}" if redir_q else "backoffice:photos")

    qs = EvidenceImage.objects.select_related("batch", "batch__operator").order_by("-ingested_at")
    if f["q"]:
        q = f["q"]
        qs = qs.filter(Q(detected_plate__icontains=q) | Q(order_guided_plate__icontains=q)
                       | Q(original_source_path__icontains=q) | Q(batch__batch_id__icontains=q)
                       | Q(batch__account_email__icontains=q) | Q(batch__source_label__icontains=q))
    if eff_account:
        # Match batches of that ITMS account OR batches in the same bond(s) associated with it if needed.
        qs = qs.filter(batch__account_email__iexact=eff_account)
    if eff_facility:
        qs = qs.filter(batch__facility_code__iexact=eff_facility)
    if f["status"]:
        qs = qs.filter(status=f["status"].upper())
    if f["orientation"]:
        qs = qs.filter(orientation=f["orientation"].upper())
    if f["date"]:
        try:
            qs = qs.filter(ingested_at__date=dt_date.fromisoformat(f["date"]))
        except ValueError:
            messages.error(request, "Date must look like 2026-12-09.")
            f["date"] = ""

    unprocessed_count = qs.filter(
        is_file_pruned=False,
        status__in=[EvidenceImage.Status.NEW, EvidenceImage.Status.PROCESSING, EvidenceImage.Status.FAILED],
    ).exclude(vault_file="").count()
    needs_review_count = qs.filter(
        is_file_pruned=False,
        status=EvidenceImage.Status.NEEDS_REVIEW,
    ).exclude(vault_file="").count()

    page = Paginator(qs, 36).get_page(request.GET.get("page"))
    for img in page.object_list:
        vault_path = img.vault_file if not img.is_file_pruned else ""
        # Prefer high-fidelity 960x720 WebP preview (never upscaled blurry 160x120/320x240 thumb) or full vault image;
        # all URLs resolve via /media/ -> serve_media -> Nginx X-Accel-Redirect when CLOSE_MEDIA_X_ACCEL=1.
        img.thumb_url = _media_url(img.preview_file or vault_path or img.thumbnail_file)
        img.full_url = _media_url(vault_path or img.preview_file or img.thumbnail_file)

    pairs_meta = list(
        IngestionBatch.objects.exclude(facility_code="", account_email="")
        .values_list("facility_code", "account_email")
        .distinct()
    )
    bond_accounts: dict[str, set[str]] = {}
    all_accounts: set[str] = set()
    for fac, acc in pairs_meta:
        cf = (fac or "").strip().upper()
        ca = (acc or "").strip().lower()
        if cf:
            bond_accounts.setdefault(cf, set())
            if ca:
                bond_accounts[cf].add(ca)
        if ca:
            all_accounts.add(ca)
    # Build unified Bond / ITMS account dropdown options cleanly.
    bond_names = _bond_names()
    scope_options = []
    for fac in sorted(bond_accounts):
        accts = sorted(bond_accounts[fac])
        label = bond_names.get(fac, fac)
        if len(accts) == 1:
            scope_options.append({"value": f"bond:{fac}", "label": f"{label} ({fac}) · {accts[0]}"})
        else:
            scope_options.append({"value": f"bond:{fac}", "label": f"{label} ({fac}) — All"})
            for a in accts:
                scope_options.append({"value": f"acct:{a}", "label": f"  ↳ {a} ({fac})"})
    # Include accounts with blank facility_code if any
    seen_accts = {a for accts in bond_accounts.values() for a in accts}
    for a in sorted(all_accounts - seen_accts):
        scope_options.append({"value": f"acct:{a}", "label": a})

    query = urlencode({k: v for k, v in f.items() if v and k not in ("account_email", "facility")}
                      | ({"account_email": eff_account} if eff_account and not raw_scope else {})
                      | ({"facility": eff_facility} if eff_facility and not raw_scope else {}))
    return render(request, "backoffice/photos.html", _ctx(
        request, "photos", page=page, f=f,
        accounts=sorted(all_accounts), facilities=sorted(bond_accounts),
        scope_options=scope_options,
        statuses=EvidenceImage.Status.choices if hasattr(EvidenceImage, "Status") else [],
        orientations=EvidenceImage.Orientation.choices, query=query,
        unprocessed_count=unprocessed_count, needs_review_count=needs_review_count,
    ))


# ---------------------------------------------------------------------------
# Roles & permissions (Django groups)
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def roles(request: HttpRequest) -> HttpResponse:
    from django.contrib.auth.models import Group
    from governance.capabilities import (
        ALL_CAPABILITIES, CAPABILITY_LABELS, MANAGED_GROUP_NAMES, PLATFORM_ADMIN_GROUP,
        ROLE_CAPABILITIES, ROLE_GROUP_NAMES, SUSPENDED_GROUP, capability_codename,
    )
    from governance.services import groups as group_service

    if request.method == "POST":
        if not _step_up_ok(request):
            return redirect("backoffice:roles")
        action = (request.POST.get("action") or "save").strip()
        try:
            if action == "save_matrix":
                matrix = {
                    r: [c for c in ALL_CAPABILITIES if request.POST.get(f"matrix:{r}:{c}") == "on"]
                    for r in ROLE_GROUP_NAMES
                }
                group_service.set_role_matrix(matrix, request.user, request=request)
                messages.success(request, "Permission matrix saved across all role Django groups. "
                                          "Installs receive the change on their next check-in.")
            elif action == "save_capability":
                cap = (request.POST.get("cap") or "").strip()
                selected_roles = request.POST.getlist("roles")
                group_service.set_capability_roles(cap, selected_roles, request.user, request=request)
                lbl = CAPABILITY_LABELS.get(cap, cap)
                messages.success(request, f"Roles for '{lbl}' saved across Django groups.")
            elif action == "sync_all_groups":
                synced = group_service.sync_all_user_groups()
                audit.record(request.user, "roles.sync_groups", target_type="group", target_label="all_users",
                             after={"users_synced": synced}, request=request)
                messages.success(request, f"Synced Django groups for {synced} user account(s).")
            elif action == "reset_defaults":
                role = request.POST.get("role", "")
                caps = ROLE_CAPABILITIES.get(role, frozenset())
                group_service.set_role_capabilities(role, caps, request.user, request=request)
                messages.success(request, f"{ROLE_GROUP_NAMES.get(role, role)} permissions reset to default.")
            else:
                role = request.POST.get("role", "")
                caps = [c for c in ALL_CAPABILITIES if request.POST.get(f"cap:{c}") == "on"]
                group_service.set_role_capabilities(role, caps, request.user, request=request)
                messages.success(request, f"{ROLE_GROUP_NAMES.get(role, role)} permissions saved. "
                                          "Installs receive the change on their next check-in.")
        except (ValueError, authz.CapabilityDenied) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:roles")

    group_service.ensure_groups()
    current = group_service.role_capabilities()
    ordered_caps = sorted(ALL_CAPABILITIES, key=lambda c: list(CAPABILITY_LABELS).index(c))
    columns = []
    for r, n in ROLE_GROUP_NAMES.items():
        grp = Group.objects.get(name=n)
        columns.append({
            "role": r, "name": n, "group_id": grp.pk, "caps": current.get(r, frozenset()),
            "members": grp.user_set.count(),
            "differs": current.get(r, frozenset()) != ROLE_CAPABILITIES.get(r, frozenset()),
        })
    rows = [{
        "cap": c, "codename": f"governance.{capability_codename(c)}", "label": CAPABILITY_LABELS[c],
        "cells": [c in col["caps"] for col in columns],
        "role_cells": [{"role": col["role"], "name": col["name"], "has": c in col["caps"]} for col in columns],
    } for c in ordered_caps]
    others = []
    for n, desc in (
        (PLATFORM_ADMIN_GROUP, "Backoffice owners (holds all governance Django permissions)."),
        (SUSPENDED_GROUP, "Suspended or burned accounts (zero operational permissions)."),
    ):
        grp = Group.objects.get(name=n)
        others.append({
            "id": grp.pk, "name": n, "members": grp.user_set.count(),
            "perms_count": grp.permissions.filter(content_type__app_label="governance").count(),
            "description": desc,
        })
    custom_groups = [
        {"id": g.pk, "name": g.name, "members": g.user_set.count(),
         "perms_count": g.permissions.filter(content_type__app_label="governance").count()}
        for g in Group.objects.exclude(name__in=MANAGED_GROUP_NAMES).order_by("name")
    ]
    return render(request, "backoffice/roles.html", _ctx(
        request, "roles", columns=columns, rows=rows, others=others, custom_groups=custom_groups,
    ))


# ---------------------------------------------------------------------------
# Services (sync daemons, vision, outbox, housekeeping) on the server and every install
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def services(request: HttpRequest) -> HttpResponse:
    from governance.models import InstallCommand, InstallRegistration, ServiceRun
    from governance.services import policy_sync, service_control as sc

    if request.method == "POST":
        if not _step_up_ok(request):
            return redirect("backoffice:services")
        kind = request.POST.get("kind")
        reason = (request.POST.get("reason") or "").strip()
        try:
            if kind == "breaker":
                from core.services import circuit_breaker
                name = request.POST.get("name", "")
                if name not in circuit_breaker.REGISTRY:
                    raise ValueError("Unknown connection.")
                br, reason = circuit_breaker.get(name), request.POST.get("reason", "")
                if request.POST.get("action") == "force_open":
                    try:
                        minutes = max(1, min(240, int(request.POST.get("minutes") or 30)))
                    except ValueError:
                        raise ValueError("Minutes must be a number.")
                    br.force_open(minutes, reason)
                    messages.success(request, f"{br.label}: calls are held for {minutes} minutes.")
                else:
                    br.reset()
                    minutes = None
                    messages.success(request, f"{br.label}: reset. The next call goes through.")
                audit.record(request.user, "service.breaker", target_type="breaker", target_label=name,
                             after={"action": request.POST.get("action") or "reset", "minutes": minutes},
                             reason=reason, request=request)
            elif kind == "setting":
                key = request.POST.get("key", "")
                spec = sc.CENTRAL_SETTINGS.get(key, {})
                raw = request.POST.get("value") if spec.get("type") != "bool" else request.POST.get("value") == "on"
                value = sc.set_central_setting(key, raw, request.user, request=request)
                messages.success(request, f"{spec.get('label', key)} set to {value} on the server; "
                                          "laptops apply it on their next check-in.")
            elif kind == "email":
                from core.models import EmailOutbox
                from core.services import email_service
                action = (request.POST.get("action") or "").strip()
                if action == "test_email":
                    to_addr = (request.POST.get("to_email") or request.user.email or "").strip()
                    ok, detail = email_service.send_test_email(to_addr, actor_name=request.user.username)
                    audit.record(request.user, "email.test", target_type="email", target_label=to_addr,
                                 reason=reason, after={"ok": ok, "message": detail}, request=request)
                    (messages.success if ok else messages.warning)(request, detail)
                elif action == "flush_outbox":
                    res = email_service.flush_email_outbox(limit=50)
                    audit.record(request.user, "email.flush_outbox", target_type="email", target_label="outbox",
                                 reason=reason, after=res, request=request)
                    messages.success(
                        request,
                        f"Email queue flushed: {res['sent']} sent, {res['waiting']} waiting, {res['gave_up']} gave up.",
                    )
                elif action == "retry_failed":
                    res = email_service.retry_failed_outbox(limit=50)
                    audit.record(request.user, "email.retry_failed", target_type="email", target_label="outbox",
                                 reason=reason, after=res, request=request)
                    messages.success(
                        request,
                        f"Retried {res['requeued']} failed email(s): {res['sent']} sent, {res['waiting']} waiting.",
                    )
                elif action == "clear_failed":
                    deleted, _ = EmailOutbox.objects.filter(status=EmailOutbox.Status.FAILED).delete()
                    audit.record(request.user, "email.clear_failed", target_type="email", target_label="outbox",
                                 reason=reason, after={"cleared": deleted}, request=request)
                    messages.success(request, f"Dismissed {deleted} permanently failed email(s) from the outbox.")
                else:
                    raise ValueError("Unknown email action.")
            else:
                action = request.POST.get("action", "")
                if action not in sc.ACTIONS:
                    raise ValueError("Unknown action.")
                target = request.POST.get("target", "server")
                label = sc.ACTIONS[action]["label"]
                if target == "server":
                    sc.run_action(action, triggered_by=request.user.username)
                    audit.record(request.user, "service.action", target_type="service", target_label=action,
                                 after={"target": "server"}, request=request)
                    messages.success(request, f"{label}: started on the server.")
                else:
                    targets = (InstallRegistration.objects.filter(status="ACTIVE") if target == "all"
                               else InstallRegistration.objects.filter(pk=target, status="ACTIVE"))
                    n = 0
                    for inst in targets:
                        policy_sync.queue_command(inst, action, request.user, request=request)
                        n += 1
                    if not n:
                        raise ValueError("No active install to send that to.")
                    messages.success(request, f"{label}: sent to {n} install{'s' if n != 1 else ''}; "
                                              "it runs on the next check-in (about a minute).")
        except (ValueError, policy_sync.PolicySyncError) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:services")

    now = timezone.now()
    machines = [{"name": "Central server", "target": "server", "online": True, "status": sc.status_all()}]
    for inst in InstallRegistration.objects.filter(status="ACTIVE").order_by("name"):
        age = (now - inst.last_seen_at).total_seconds() if inst.last_seen_at else None
        machines.append({"name": inst.name, "target": str(inst.pk), "online": age is not None and age < 180,
                         "last_seen": inst.last_seen_at, "status": inst.services or {}})
    for m in machines:
        m["failing"] = sc.failing(m["status"])
        m["rows"] = []
        for k, lbl in sc.SERVICE_LABELS.items():
            st = m["status"].get(k) or {}
            st = {"error": "", "running": False, "enabled": None, "queued": 0, "failed": 0, "role": "", "stale": False,
                  "account": "", "account_note": "", "account_connected": None,
                  "detector": "", "char_reader": "", "char_reader_on": False, "interval_seconds": None,
                  "last_result": "", **(st if isinstance(st, dict) else {})}
            m["rows"].append({"key": k, "label": lbl, "st": st,
                              "when": st.get("last_run") or st.get("last_sync") or "—"})
    actions = [{"key": k, "label": v["label"], "service": v["service"]} for k, v in sc.ACTIONS.items()]
    from core.models import EmailOutbox
    from core.services import circuit_breaker, email_service
    breakers = circuit_breaker.all_status()
    for b in breakers:
        if b["name"] == "email":
            b["queued"] = EmailOutbox.objects.filter(status=EmailOutbox.Status.PENDING).count()
            b["gave_up"] = EmailOutbox.objects.filter(status=EmailOutbox.Status.FAILED).count()
    email_health = email_service.email_health_summary(limit=20)
    runs_list = list(ServiceRun.objects.select_related("install")[:30])
    for r in runs_list:
        r.action_label = (sc.ACTIONS.get(r.action) or {}).get("label", r.action)
    cmd_list = list(InstallCommand.objects.select_related("install", "created_by")[:30])
    for c in cmd_list:
        c.command_label = (sc.ACTIONS.get(c.command) or {}).get("label", c.command)

    all_settings = sc.central_setting_values()
    sync_settings = [s for s in all_settings if s["key"].startswith(("sync.", "crawl."))]
    other_settings = [s for s in all_settings if not s["key"].startswith(("sync.", "crawl."))]

    return render(request, "backoffice/services.html", _ctx(
        request, "services", machines=machines, actions=actions, breakers=breakers,
        email_health=email_health,
        settings_rows=all_settings, sync_settings=sync_settings, other_settings=other_settings,
        model_choices=sc.model_choices(),
        runs=runs_list,
        commands=cmd_list,
    ))

