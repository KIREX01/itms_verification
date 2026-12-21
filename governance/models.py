"""
Governance data model: accounts, bond roles, company identity, feature flags and the
administrative audit trail. Installed on every deployment; edited only through
governance services (the backoffice on the central server).
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from governance.capabilities import Role


def _new_stamp() -> str:
    return uuid.uuid4().hex


class AccountState(models.Model):
    """Lifecycle of a person's access. BURNED is terminal and irreversible."""

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"
        BURNED = "BURNED", "Burned (permanent ban)"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="account_state")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    # Rotated on suspend/burn/password reset: invalidates remember-me, QR tokens and trust cookies.
    security_stamp = models.CharField(max_length=64, default=_new_stamp)
    reason = models.TextField(blank=True, default="")
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    changed_at = models.DateTimeField(default=timezone.now)
    # Migration grace period for existing users who still need to attach a company email.
    company_email_grace_until = models.DateTimeField(null=True, blank=True)
    # Optional temporary access expiry (e.g. time-limited Helper / shift accounts).
    access_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    assigned_roles = models.JSONField(default=list, blank=True,
                                      help_text="Roles the administrator assigned; bonds come from ITMS access.")

    class Meta:
        verbose_name = "Account state"

    def __str__(self) -> str:
        return f"{self.user} [{self.status}]"

    def rotate_stamp(self) -> None:
        self.security_stamp = _new_stamp()


class BondMembership(models.Model):
    """A person's role at one bond (warehouse). Capabilities come from ACTIVE memberships."""

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"
        REMOVED = "REMOVED", "Removed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bond_memberships")
    bond_code = models.CharField(max_length=32, db_index=True)
    role = models.CharField(max_length=24, choices=Role.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    status_reason = models.CharField(max_length=255, blank=True, default="")
    source = models.CharField(max_length=8, default="MANUAL", db_index=True,
                              help_text="MANUAL (added by the administrator / invite) or ITMS (from ITMS warehouse access).")
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    team_leader = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_helpers",
        help_text="Helpers only: the Team Leader whose ITMS account this Helper's captures belong to.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "bond_code", "role")
        ordering = ["bond_code", "role"]
        # Capabilities as Django permissions (granted to role groups; see governance.capabilities).
        permissions = [
            ("capture_upload", "Capture photos & upload batches"),
            ("stock_scan", "Scan kits (dispatch, return, audit)"),
            ("dashboard_view", "See the dashboard"),
            ("queue_view", "See the review queue"),
            ("orders_view", "See ITMS orders & kits"),
            ("stock_view", "See stock & ledger"),
            ("reports_view", "See reports"),
            ("reports_export", "Export reports (CSV, MVR docket, email)"),
            ("history_view", "See history & audit trail"),
            ("queue_edit", "Edit pairs (plate, swap, photos, link orders)"),
            ("queue_approve", "Approve pairs"),
            ("itms_submit", "Submit to ITMS"),
            ("pair_delete", "Delete pairs"),
            ("pipeline_run", "Run the vision pipeline"),
            ("flag_raise", "Raise quality flags"),
            ("flag_resolve", "Resolve quality flags"),
            ("itms_connect", "Connect / sync the ITMS account"),
            ("stock_edit", "Edit stock & ledger"),
            ("team_invite", "Invite team members"),
            ("settings_operator", "Change own operator settings"),
        ]

    def save(self, *args, **kwargs):
        self.bond_code = (self.bond_code or "").strip().upper()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.user} · {self.get_role_display()} @ {self.bond_code} [{self.status}]"


class CompanyEmailLink(models.Model):
    """The company (e.g. @itms-ug.com) email attached to a person. One email ↔ one person."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        VERIFIED = "VERIFIED", "Verified"
        REVOKED = "REVOKED", "Revoked"

    class VerifiedVia(models.TextChoices):
        ADMIN_GRANT = "ADMIN_GRANT", "Administrator grant"
        SIGNUP_CODE = "SIGNUP_CODE", "Signup code"
        ITMS_LOGIN = "ITMS_LOGIN", "ITMS login"
        MIGRATION = "MIGRATION", "Migrated from ITMS session"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="company_email")
    email = models.CharField(max_length=254, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    verified_via = models.CharField(max_length=16, choices=VerifiedVia.choices, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)
    last_itms_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)

    @property
    def domain(self) -> str:
        return self.email.rsplit("@", 1)[-1] if "@" in self.email else ""

    def __str__(self) -> str:
        return f"{self.email} [{self.status}]"


class ItmsWarehouseAccess(models.Model):
    """Which bonds a company email can reach in the ITMS portal (recorded on every warehouse sync)."""

    company_email = models.CharField(max_length=254, db_index=True)
    bond_code = models.CharField(max_length=32, db_index=True)
    warehouse_uuid = models.CharField(max_length=64, blank=True, default="")
    active = models.BooleanField(default=True, db_index=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ("company_email", "bond_code")
        verbose_name = "ITMS warehouse access"
        verbose_name_plural = "ITMS warehouse access"

    def save(self, *args, **kwargs):
        self.company_email = (self.company_email or "").strip().lower()
        self.bond_code = (self.bond_code or "").strip().upper()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.company_email} → {self.bond_code} ({'active' if self.active else 'inactive'})"


class FeatureFlag(models.Model):
    """
    Central policy switches (kill switches, safety modes, identity policy). An empty bond_code
    is the global value; a bond_code row overrides it for that bond.
    """

    key = models.CharField(max_length=100, db_index=True)
    bond_code = models.CharField(max_length=32, blank=True, default="", db_index=True)
    value = models.JSONField(default=dict, blank=True)
    description = models.CharField(max_length=255, blank=True, default="")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("key", "bond_code")
        ordering = ["key", "bond_code"]

    def __str__(self) -> str:
        scope = self.bond_code or "global"
        return f"{self.key} [{scope}] = {self.value!r}"


class FeatureUsageDay(models.Model):
    """How often a feature flag was checked on one day (counted in memory, written about once a minute).
    Lets Backoffice show flags nobody has checked for 90 days, so they can be removed."""

    key = models.CharField(max_length=100)
    day = models.DateField()
    checks = models.PositiveIntegerField(default=0)
    last_checked_at = models.DateTimeField()

    class Meta:
        unique_together = ("key", "day")
        ordering = ["-day", "key"]

    def __str__(self) -> str:
        return f"{self.key} {self.day}: {self.checks}"


class AdminAuditLog(models.Model):
    """Append-only record of every administrative / governance change."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_label = models.CharField(max_length=150, blank=True, default="")
    action = models.CharField(max_length=64, db_index=True)
    target_type = models.CharField(max_length=64, blank=True, default="")
    target_id = models.CharField(max_length=128, blank=True, default="")
    target_label = models.CharField(max_length=255, blank=True, default="")
    bond_code = models.CharField(max_length=32, blank=True, default="", db_index=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True, default="")
    ip_address = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.pk is not None and AdminAuditLog.objects.filter(pk=self.pk).exists():
            raise ValueError("AdminAuditLog entries are append-only and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("AdminAuditLog entries are append-only and cannot be deleted.")

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor_label} {self.action} {self.target_label}"


class UserSessionIndex(models.Model):
    """Maps users to their Django session keys so all sessions can be killed on suspend/burn."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    session_key = models.CharField(max_length=64, unique=True)
    ip_address = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    device_id = models.CharField(max_length=96, blank=True, default="")
    user_agent = models.CharField(max_length=300, blank=True, default="")


class BurnedIdentity(models.Model):
    """Emails (login or company) that may never register, be invited or be attached again."""

    email = models.CharField(max_length=254, unique=True)
    burned_user_id = models.IntegerField(null=True, blank=True)
    reason = models.TextField(blank=True, default="")
    burned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    burned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name_plural = "Burned identities"

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)


class AccessRequest(models.Model):
    """
    Onboarding: a person asks for access (no account exists yet) -> the administrator grants or
    rejects -> a single-use invite (6-digit code + link) lets them create their account, which is
    born ACTIVE with the granted role, bond and company email.
    """

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending review"
        GRANTED = "GRANTED", "Granted (invite sent)"
        REJECTED = "REJECTED", "Rejected"
        USED = "USED", "Account created"
        EXPIRED = "EXPIRED", "Expired / locked"
        REVOKED = "REVOKED", "Revoked"

    class Source(models.TextChoices):
        SELF = "SELF", "Requested by the person"
        TEAM_LEADER = "TEAM_LEADER", "Invited by a Team Leader"
        ADMIN = "ADMIN", "Invited by the administrator"

    full_name = models.CharField(max_length=150)
    email = models.CharField(max_length=254, db_index=True)
    phone = models.CharField(max_length=32, blank=True, default="")
    requested_role = models.CharField(max_length=24, choices=Role.choices)
    bond_code = models.CharField(max_length=32, db_index=True)
    company_email = models.CharField(max_length=254, blank=True, default="")
    message = models.TextField(blank=True, default="")
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.SELF)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)

    granted_role = models.CharField(max_length=24, choices=Role.choices, blank=True, default="")
    granted_bond = models.CharField(max_length=32, blank=True, default="")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")

    invite_token_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    invite_code_hash = models.CharField(max_length=64, blank=True, default="")
    invite_expires_at = models.DateTimeField(null=True, blank=True)
    invite_attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")

    client_ip = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        self.company_email = (self.company_email or "").strip().lower()
        self.bond_code = (self.bond_code or "").strip().upper()
        self.granted_bond = (self.granted_bond or "").strip().upper()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.email} → {self.get_requested_role_display()} @ {self.bond_code} [{self.status}]"


class PolicyState(models.Model):
    """Singleton: monotonically increasing policy version, bumped on every governance change.
    Installs compare it on each check-in to know when they need a fresh snapshot."""

    version = models.BigIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def current(cls) -> "PolicyState":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class InstallRegistration(models.Model):
    """(Central) A laptop / workstation install that pulls policy from this server."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for enrollment"
        ACTIVE = "ACTIVE", "Active"
        REVOKED = "REVOKED", "Revoked"

    name = models.CharField(max_length=120)
    install_id = models.CharField(max_length=64, unique=True)
    secret = models.CharField(max_length=128, blank=True, default="")
    enrollment_code_hash = models.CharField(max_length=64, blank=True, default="")
    enrollment_expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    locked = models.BooleanField(default=False, help_text="Remote lock: install shows maintenance until unlocked.")
    lock_reason = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    enrolled_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_ip = models.CharField(max_length=64, blank=True, default="")
    app_version = models.CharField(max_length=32, blank=True, default="")
    policy_version_acked = models.BigIntegerField(default=0)
    health = models.JSONField(default=dict, blank=True)
    machine_fingerprint = models.CharField(max_length=64, blank=True, default="",
                                           help_text="Hash of the enrolled computer's OS machine ID.")
    clone_detected_at = models.DateTimeField(null=True, blank=True)
    clone_fingerprint = models.CharField(max_length=64, blank=True, default="")
    device_info = models.JSONField(default=dict, blank=True,
                                   help_text="Host report: hostname, OS, CPU, RAM, disk, IPs, MAC, install path.")
    services = models.JSONField(default=dict, blank=True,
                                help_text="Last reported status of the install's background services.")
    bond_code = models.CharField(max_length=32, blank=True, default="",
                                 help_text="Bond this install was enrolled for (from its enrollment token).")
    enrolled_token = models.ForeignKey("EnrollmentToken", null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name="installs")

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} [{self.status}]"


class LoginAttempt(models.Model):
    """Every sign-in attempt (web, TUI, Django admin): lockout + sign-in history."""

    username = models.CharField(max_length=150, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    success = models.BooleanField(default=False, db_index=True)
    reason = models.CharField(max_length=64, blank=True, default="")
    ip_address = models.CharField(max_length=64, blank=True, default="", db_index=True)
    device_id = models.CharField(max_length=96, blank=True, default="")
    user_agent = models.CharField(max_length=300, blank=True, default="")
    channel = models.CharField(max_length=16, blank=True, default="web")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.username} {'ok' if self.success else 'FAIL'} {self.ip_address}"


class AdminTOTP(models.Model):
    """Authenticator-app second factor for administrators (backoffice / Django admin)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="admin_totp")
    secret_sealed = models.TextField(help_text="Base32 TOTP secret, encrypted with the server key.")
    confirmed = models.BooleanField(default=False)
    last_used_step = models.BigIntegerField(default=0, help_text="Replay protection: last accepted time step.")
    recovery_hashes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)


class ServiceRun(models.Model):
    """One on-demand run of a background service or housekeeping action (server or install)."""

    service = models.CharField(max_length=40, db_index=True)
    action = models.CharField(max_length=24, default="run_now")
    install = models.ForeignKey("InstallRegistration", null=True, blank=True, on_delete=models.CASCADE,
                                related_name="service_runs")
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(null=True)
    summary = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-started_at"]


class InstallCommand(models.Model):
    """(Central) A signed command queued for a laptop install; delivered on its next check-in."""

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        SENT = "SENT", "Sent to install"
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed"
        EXPIRED = "EXPIRED", "Expired"

    install = models.ForeignKey("InstallRegistration", on_delete=models.CASCADE, related_name="commands")
    command = models.CharField(max_length=40)
    args = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED, db_index=True)
    result = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class EnrollmentToken(models.Model):
    """(Central) A facility enrollment token: gates the installer download and enrolls up to `max_seats` laptops."""

    label = models.CharField(max_length=120, blank=True, default="")
    bond_code = models.CharField(max_length=32, blank=True, default="")
    code_hash = models.CharField(max_length=64, unique=True)
    code_hint = models.CharField(max_length=24, blank=True, default="", help_text="Prefix shown in lists.")
    max_seats = models.PositiveIntegerField(default=5)
    used_seats = models.PositiveIntegerField(default=0)
    allowed_ip_cidr = models.CharField(max_length=200, blank=True, default="",
                                       help_text="Optional comma-separated CIDRs allowed to download/enroll.")
    expires_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class _AppendOnly(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.pop("_allow_update", False):
            raise ValueError(f"{type(self).__name__} is append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(f"{type(self).__name__} is append-only.")


class InstallLifecycleEvent(_AppendOnly):
    """(Central) Append-only ledger: installer downloads, installs, enrollments, updates, rollbacks, uninstalls."""

    class Type(models.TextChoices):
        SCRIPT_DOWNLOADED = "SCRIPT_DOWNLOADED", "Installer downloaded"
        INSTALL_STARTED = "INSTALL_STARTED", "Install started"
        INSTALL_COMPLETED = "INSTALL_COMPLETED", "Install completed"
        INSTALL_FAILED = "INSTALL_FAILED", "Install failed"
        ENROLLED = "ENROLLED", "Enrolled"
        UPDATE_APPLIED = "UPDATE_APPLIED", "Update applied"
        UPDATE_FAILED = "UPDATE_FAILED", "Update failed"
        ROLLBACK_APPLIED = "ROLLBACK_APPLIED", "Rollback applied"
        SERVICE_STARTED = "SERVICE_STARTED", "App started"
        UNINSTALL_COMPLETED = "UNINSTALL_COMPLETED", "Uninstalled"

    install = models.ForeignKey("InstallRegistration", null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="lifecycle_events")
    token = models.ForeignKey("EnrollmentToken", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    event_type = models.CharField(max_length=24, choices=Type.choices, db_index=True)
    ok = models.BooleanField(default=True)
    from_version = models.CharField(max_length=32, blank=True, default="")
    to_version = models.CharField(max_length=32, blank=True, default="")
    client_ip = models.CharField(max_length=64, blank=True, default="")
    user_agent = models.CharField(max_length=300, blank=True, default="")
    detail = models.TextField(blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(default=timezone.now, help_text="When it happened on the machine.")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class SecurityEvent(_AppendOnly):
    """Append-only access-security ledger (sign-ins live in LoginAttempt; this holds everything else)."""

    class Type(models.TextChoices):
        DEVICE_REQUESTED = "DEVICE_REQUESTED", "Device requested access"
        DEVICE_APPROVED = "DEVICE_APPROVED", "Device approved"
        DEVICE_BLOCKED = "DEVICE_BLOCKED", "Device blocked"
        DEVICE_INELIGIBLE = "DEVICE_INELIGIBLE", "Ineligible device blocked"
        DEVICE_LIMIT_REACHED = "DEVICE_LIMIT_REACHED", "Account device limit reached"
        DEVICE_EXPIRED = "DEVICE_EXPIRED", "Temporary device access expired"
        QR_PAIRED = "QR_PAIRED", "Phone paired by QR"
        ADMIN_2FA_OK = "ADMIN_2FA_OK", "Admin 2-step code accepted"
        ADMIN_2FA_FAILED = "ADMIN_2FA_FAILED", "Admin 2-step code rejected"
        ACTIVATION_SENT = "ACTIVATION_SENT", "Access code sent"
        ACTIVATION_OK = "ACTIVATION_OK", "Access code accepted"
        ACTIVATION_FAILED = "ACTIVATION_FAILED", "Activation code rejected"
        ACCESS_REQUESTED = "ACCESS_REQUESTED", "Access request submitted"
        ACCESS_GRANTED = "ACCESS_GRANTED", "Access request granted"
        ACCESS_REJECTED = "ACCESS_REJECTED", "Access request rejected"
        ACCESS_REVOKED = "ACCESS_REVOKED", "Access request revoked"
        LOGIN_LOCKED = "LOGIN_LOCKED", "Sign-in locked out"
        SUPPORT_STARTED = "SUPPORT_STARTED", "Support session started"
        SUPPORT_ENDED = "SUPPORT_ENDED", "Support session ended"
        ACCOUNT_SUSPENDED = "ACCOUNT_SUSPENDED", "Account suspended"
        ACCOUNT_BURNED = "ACCOUNT_BURNED", "Account burned"
        PERMISSION_DENIED = "PERMISSION_DENIED", "Unauthorized access denied"
        ANOMALY_MAC_MISMATCH = "ANOMALY_MAC_MISMATCH", "MAC address mismatch"
        ANOMALY_IP_JUMP = "ANOMALY_IP_JUMP", "IP address jump"
        INSTALL_TOKEN_REFUSED = "INSTALL_TOKEN_REFUSED", "Enrollment token refused"

    event_type = models.CharField(max_length=24, choices=Type.choices, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    username = models.CharField(max_length=254, blank=True, default="")
    device_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    client_ip = models.CharField(max_length=64, blank=True, default="")
    mac_address = models.CharField(max_length=32, blank=True, default="")
    user_agent = models.CharField(max_length=300, blank=True, default="")
    bond_code = models.CharField(max_length=32, blank=True, default="")
    trace_id = models.CharField(max_length=64, blank=True, default="")
    reason = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

