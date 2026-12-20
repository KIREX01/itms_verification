"""
CLOSE Copilot Backoffice: the administrator's control centre.

Every view requires the platform administrator. Every change goes through a governance
service (which writes the audit log); views only parse input and render. Dangerous changes
(burn, suspend, role changes, kill switches) require re-entering the administrator password.
"""
from __future__ import annotations

import functools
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
        from core.models import QualityFlag
        open_flags = QualityFlag.objects.filter(status=QualityFlag.Status.OPEN).count()
    except Exception:
        open_flags = 0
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
    from core.models import QualityFlag, VehicleInstallationPair

    since = timezone.now() - timedelta(days=1)
    people = User.objects.filter(is_superuser=False)
    states = dict(AccountState.objects.values_list("status").annotate(n=Count("id")))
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
        },
        grace_users=User.objects.filter(
            account_state__company_email_grace_until__isnull=False,
            account_state__status="ACTIVE",
            bond_memberships__status="ACTIVE",
            bond_memberships__role__in=["TEAM_LEADER", "QUALITY_INSPECTOR", "SUPERVISOR"],
        ).exclude(company_email__status="VERIFIED").distinct()[:20],
        switches=switches.all_switches(),
        recent=AdminAuditLog.objects.select_related("actor")[:12],
        clones=InstallRegistration.objects.filter(clone_detected_at__isnull=False).order_by("-clone_detected_at")[:10],
        failing_services=_failing_services(),
        expired_itms=_expired_itms(),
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
def access_list(request: HttpRequest) -> HttpResponse:
    status = request.GET.get("status", "PENDING").upper()
    qs = AccessRequest.objects.select_related("invited_by", "reviewed_by")
    if status != "ALL":
        qs = qs.filter(status=status)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "backoffice/access_list.html", _ctx(
        request, "access", page=page, status=status, statuses=["PENDING", "GRANTED", "USED", "REJECTED", "EXPIRED", "ALL"],
    ))


@admin_required
@require_http_methods(["GET", "POST"])
def access_detail(request: HttpRequest, pk: int) -> HttpResponse:
    req = get_object_or_404(AccessRequest, pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "grant":
                _, _token, _code = onboarding.grant(
                    req, request.user,
                    role=request.POST.get("role") or None,
                    bond_code=request.POST.get("bond_code") or None,
                    company_email=request.POST.get("company_email", req.company_email),
                    note=request.POST.get("note", ""), request=request,
                )
                messages.success(request, f"Access granted. An invite was emailed to {req.email}.")
            elif action == "reject":
                onboarding.reject(req, request.user, request.POST.get("note", ""), request=request)
                messages.success(request, "Request rejected.")
            elif action == "reissue":
                onboarding.reissue_invite(req, request.user, request=request)
                messages.success(request, f"A new invite was emailed to {req.email}.")
            else:
                messages.error(request, "Unknown action.")
        except (onboarding.OnboardingError, authz.CapabilityDenied) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:access_detail", pk=req.pk)

    existing = User.objects.filter(email__iexact=req.email).first()
    return render(request, "backoffice/access_detail.html", _ctx(
        request, "access", req=req, roles=[(r.value, r.label) for r in Role],
        bonds=sorted(_bond_names().items()), existing_user=existing,
        burned=identity.is_burned_email(req.email),
    ))


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------
@admin_required
def people_list(request: HttpRequest) -> HttpResponse:
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").upper()
    bond = (request.GET.get("bond") or "").upper()
    role = (request.GET.get("role") or "").upper()
    users = User.objects.select_related("account_state").prefetch_related("bond_memberships")
    if q:
        users = users.filter(Q(username__icontains=q) | Q(email__icontains=q) | Q(first_name__icontains=q)
                             | Q(last_name__icontains=q) | Q(company_email__email__icontains=q))
    if status:
        users = users.filter(account_state__status=status)
    if bond:
        users = users.filter(bond_memberships__bond_code=bond, bond_memberships__status="ACTIVE")
    if role:
        users = users.filter(bond_memberships__role=role, bond_memberships__status="ACTIVE")
    if request.GET.get("needs_role"):
        users = _needs_role(users)
    users = users.distinct().order_by("username")
    page = Paginator(users, 50).get_page(request.GET.get("page"))
    company = dict(CompanyEmailLink.objects.values_list("user_id", "email"))
    rows = []
    for u in page:
        roles = [m for m in u.bond_memberships.all() if m.status == "ACTIVE"]
        rows.append({"user": u, "roles": roles, "company_email": company.get(u.pk, ""),
                     "status": getattr(getattr(u, "account_state", None), "status", "ACTIVE")})
    return render(request, "backoffice/people_list.html", _ctx(
        request, "people", page=page, rows=rows, q=q, status=status, bond=bond, role=role,
        roles=[(r.value, r.label) for r in Role], bonds=sorted(_bond_names().items()),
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
                     "support_sync_orders", "support_sync_kits", "support_retry_submissions", "support_rerun_matching"}
        if action in dangerous and not _step_up_ok(request, always_password=(action == "burn")):
            return redirect("backoffice:person_detail", pk=pk)
        try:
            if action == "suspend":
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
            elif action in ("support_sync_orders", "support_sync_kits", "support_retry_submissions", "support_rerun_matching"):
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
                else:
                    res = support_ops.rerun_batch_matching(person, request.user, sup_reason, batch_id=request.POST.get("batch_id", ""))
                audit.record(
                    request.user, f"support.{action}", target_type="user",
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

    from backoffice import support_ops
    from core.models import AuthorizedDevice
    company = CompanyEmailLink.objects.filter(user=person).first()
    return render(request, "backoffice/person_detail.html", _ctx(
        request, "people",
        person=person, state=state, company=company, role_rows=_role_rows(person), role_panel=_role_panel(person),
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
EDITABLE_POLICY_FLAGS = ["identity.company_domains", "identity.company_email_grace_days",
                         "onboarding.invite_valid_hours", "onboarding.max_code_attempts",
                         "sync.policy_offline_grace_hours"]


@admin_required
@require_http_methods(["GET", "POST"])
def controls(request: HttpRequest) -> HttpResponse:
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
                raw = request.POST.get("value", "").strip()
                default = flags.FLAG_REGISTRY[key][0]
                if isinstance(default, list):
                    value = [v.strip().lower().lstrip("@") for v in raw.split(",") if v.strip()]
                    if not value:
                        raise ValueError("Enter at least one value.")
                else:
                    value = int(raw)
                    if value <= 0:
                        raise ValueError("Enter a positive number.")
                flags.set_flag(key, value, actor=request.user, reason=reason, request=request)
                messages.success(request, "Policy updated.")
        except (ValueError, KeyError) as exc:
            messages.error(request, str(exc))
        return redirect("backoffice:controls")

    policy = [{"key": k, "value": flags.get_flag(k), "help": flags.FLAG_REGISTRY[k][1],
               "is_list": isinstance(flags.FLAG_REGISTRY[k][0], list)} for k in EDITABLE_POLICY_FLAGS]
    from core.services import config_service
    return render(request, "backoffice/controls.html", _ctx(
        request, "controls", switches=switches.all_switches(), policy=policy,
        features=flags.feature_rows(), bond_codes=sorted(c for c in _bond_names() if c and not c.endswith("_STORAGE")),
        maintenance=config_service.get_maintenance_config(),
        flag_rows=FeatureFlag.objects.select_related("updated_by")[:100],
    ))


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def devices(request: HttpRequest) -> HttpResponse:
    from core.models import AuthorizedDevice
    from core.services import device_access_service

    if request.method == "POST" and request.POST.get("device_pk"):
        from governance.services import device_admission
        dev = get_object_or_404(AuthorizedDevice, pk=request.POST.get("device_pk"))
        action = request.POST.get("action")
        if action == "approve_device":
            person = User.objects.filter(pk=request.POST.get("user_pk") or 0).first()
            device_admission.approve(dev, request.user, user=person, request=request)
            messages.success(request, f"Approved {dev.device_name} ({device_admission.device_code(dev.device_id)})"
                                      + (f" for {person.username}." if person else "."))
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

    from governance.services.device_admission import device_code
    has_pending = AuthorizedDevice.objects.filter(status=AuthorizedDevice.Status.PENDING).exists()
    status = (request.GET.get("status") if "status" in request.GET else ("PENDING" if has_pending else "")).upper()
    qs = AuthorizedDevice.objects.select_related("user").order_by("-requested_at", "-last_seen_at")
    if status:
        qs = qs.filter(status=status)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    for d in page:
        d.code = device_code(d.device_id)
    return render(request, "backoffice/devices.html", _ctx(
        request, "devices", page=page, status=status,
        statuses=["PENDING", "APPROVED", "BLOCKED", "REVOKED", "EXPIRED", ""],
        people=User.objects.filter(is_active=True).order_by("username"),
    ))


# ---------------------------------------------------------------------------
# Reports (cross-bond)
# ---------------------------------------------------------------------------
@admin_required
def reports(request: HttpRequest) -> HttpResponse:
    from core.models import QualityFlag, VehicleInstallationPair, Warehouse
    from core.services import monthly_report_service

    try:
        days = max(1, min(90, int(request.GET.get("days", 1))))
    except ValueError:
        days = 1
    since = timezone.now() - timedelta(days=days)
    pairs = VehicleInstallationPair.objects.filter(updated_at__gte=since)
    by_bond = (pairs.values("facility_code", "verification_status").annotate(n=Count("id"))
               .order_by("facility_code"))
    table = {}
    for row in by_bond:
        b = row["facility_code"] or "-"
        table.setdefault(b, {})[row["verification_status"]] = row["n"]
    flags_by_bond = dict(QualityFlag.objects.filter(raised_at__gte=since).values_list("bond_code")
                         .annotate(n=Count("id")))
    statuses = ["PENDING_REVIEW", "CONFLICT", "APPROVED", "SUBMITTED", "FAILED"]
    rows = [{"bond": b, "counts": [table[b].get(s, 0) for s in statuses], "flags": flags_by_bond.get(b, 0)}
            for b in sorted(table)]

    try:
        m_year, m_month, _, _ = monthly_report_service.parse_month_param(request.GET.get("month"))
    except ValueError:
        today = timezone.localdate()
        m_year, m_month = today.year, today.month
    selected_bond = (request.GET.get("bond") or "").strip().upper()
    if selected_bond in ("ALL", "*"):
        selected_bond = ""
    monthly = monthly_report_service.get_monthly_summary(m_year, m_month, bond_code=selected_bond)
    bond_options = sorted(set(Warehouse.objects.values_list("code", flat=True)) - {""})
    return render(request, "backoffice/reports.html", _ctx(
        request, "reports", rows=rows, statuses=statuses, days=days,
        monthly=monthly, selected_bond=selected_bond or "ALL", bond_options=bond_options,
    ))


@admin_required
def reports_monthly_csv(request: HttpRequest) -> HttpResponse:
    from core.services import monthly_report_service

    try:
        m_year, m_month, _, _ = monthly_report_service.parse_month_param(request.GET.get("month"))
        selected_bond = (request.GET.get("bond") or "").strip().upper()
        if selected_bond in ("ALL", "*"):
            selected_bond = ""
        filename, csv_text = monthly_report_service.generate_monthly_csv(
            m_year, m_month, bond_code=selected_bond, section=request.GET.get("section", "all"),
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
    if action:
        qs = qs.filter(action__startswith=action)
    if who:
        qs = qs.filter(Q(actor_label__icontains=who) | Q(target_label__icontains=who))
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    actions = sorted(set(AdminAuditLog.objects.values_list("action", flat=True)))
    return render(request, "backoffice/audit.html", _ctx(
        request, "audit", page=page, action=action, who=who, actions=actions,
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
    host_actions = [
        {"key": k, "label": v["label"], "requires_maintenance": v["requires_maintenance"]}
        for k, v in server_ops.HOST_ACTIONS.items()
    ]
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
    if show == "failed":
        qs = qs.filter(success=False)
    if who:
        qs = qs.filter(Q(username__icontains=who) | Q(ip_address__icontains=who))
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    since = timezone.now() - login_guard.WINDOW
    hot = (LoginAttempt.objects.filter(success=False, created_at__gte=since).exclude(reason="CLEARED_BY_ADMIN")
           .values("username").annotate(n=Count("id")).filter(n__gte=login_guard.USER_FAIL_LIMIT).order_by("-n"))
    from governance.models import SecurityEvent
    events = SecurityEvent.objects.select_related("user")
    if who:
        events = events.filter(Q(username__icontains=who) | Q(client_ip__icontains=who) | Q(device_id__icontains=who))
    anomalies = SecurityEvent.objects.filter(event_type__startswith="ANOMALY_",
                                             created_at__gte=timezone.now() - timedelta(days=7)).count()
    return render(request, "backoffice/signins.html", _ctx(
        request, "signins", page=page, show=show, who=who, locked=hot, security_events=events[:60],
        anomalies_7d=anomalies,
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
@require_http_methods(["GET"])
def photos(request: HttpRequest) -> HttpResponse:
    from datetime import date as dt_date

    if not flags.feature_on("feature.backoffice_photos"):
        messages.error(request, "The photo browser is turned off (Controls > Features).")
        return redirect("backoffice:controls")

    from core.models import EvidenceImage, IngestionBatch

    f = {k: (request.GET.get(k) or "").strip() for k in ("q", "account_email", "facility", "status", "orientation", "date")}
    qs = EvidenceImage.objects.select_related("batch", "batch__operator").order_by("-ingested_at")
    if f["q"]:
        q = f["q"]
        qs = qs.filter(Q(detected_plate__icontains=q) | Q(order_guided_plate__icontains=q)
                       | Q(original_source_path__icontains=q) | Q(batch__batch_id__icontains=q)
                       | Q(batch__account_email__icontains=q) | Q(batch__source_label__icontains=q))
    if f["account_email"]:
        qs = qs.filter(batch__account_email__iexact=f["account_email"])
    if f["facility"]:
        qs = qs.filter(batch__facility_code__iexact=f["facility"])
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

    page = Paginator(qs, 60).get_page(request.GET.get("page"))
    for img in page.object_list:
        img.thumb_url = _media_url(img.thumbnail_file or img.preview_file or (img.vault_file if not img.is_file_pruned else ""))
        img.full_url = _media_url(img.vault_file or img.preview_file or img.thumbnail_file)
    accounts = (IngestionBatch.objects.exclude(account_email="").values_list("account_email", flat=True)
                .distinct().order_by("account_email"))
    facilities = (IngestionBatch.objects.exclude(facility_code="").values_list("facility_code", flat=True)
                  .distinct().order_by("facility_code"))
    from urllib.parse import urlencode
    query = urlencode({k: v for k, v in f.items() if v})
    return render(request, "backoffice/photos.html", _ctx(
        request, "photos", page=page, f=f, accounts=list(accounts), facilities=list(facilities),
        statuses=EvidenceImage.Status.choices if hasattr(EvidenceImage, "Status") else [],
        orientations=EvidenceImage.Orientation.choices, query=query,
    ))


# ---------------------------------------------------------------------------
# Roles & permissions (Django groups)
# ---------------------------------------------------------------------------
@admin_required
@require_http_methods(["GET", "POST"])
def roles(request: HttpRequest) -> HttpResponse:
    from django.contrib.auth.models import Group
    from governance.capabilities import (
        ALL_CAPABILITIES, CAPABILITY_LABELS, PLATFORM_ADMIN_GROUP, ROLE_CAPABILITIES, ROLE_GROUP_NAMES,
        SUSPENDED_GROUP,
    )
    from governance.services import groups as group_service

    if request.method == "POST":
        if not _step_up_ok(request):
            return redirect("backoffice:roles")
        role = request.POST.get("role", "")
        try:
            if request.POST.get("action") == "reset_defaults":
                caps = ROLE_CAPABILITIES.get(role, frozenset())
            else:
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
    columns = [{"role": r, "name": n, "caps": current.get(r, frozenset()),
                "members": Group.objects.get(name=n).user_set.count(),
                "differs": current.get(r, frozenset()) != ROLE_CAPABILITIES.get(r, frozenset())}
               for r, n in ROLE_GROUP_NAMES.items()]
    rows = [{"cap": c, "label": CAPABILITY_LABELS[c], "cells": [c in col["caps"] for col in columns]}
            for c in ordered_caps]
    others = [{"name": n, "members": Group.objects.get(name=n).user_set.count()}
              for n in (PLATFORM_ADMIN_GROUP, SUSPENDED_GROUP)]
    return render(request, "backoffice/roles.html", _ctx(
        request, "roles", columns=columns, rows=rows, others=others,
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
    from core.services import circuit_breaker
    breakers = circuit_breaker.all_status()
    for b in breakers:
        if b["name"] == "email":
            b["queued"] = EmailOutbox.objects.filter(status=EmailOutbox.Status.PENDING).count()
            b["gave_up"] = EmailOutbox.objects.filter(status=EmailOutbox.Status.FAILED).count()
    return render(request, "backoffice/services.html", _ctx(
        request, "services", machines=machines, actions=actions, breakers=breakers,
        settings_rows=sc.central_setting_values(), model_choices=sc.model_choices(),
        runs=ServiceRun.objects.select_related("install")[:30],
        commands=InstallCommand.objects.select_related("install", "created_by")[:30],
    ))

