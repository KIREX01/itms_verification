"""
Email Service for Copilot.

Provides:
- 2FA Email verification via Resend REST API (https://api.resend.com/emails)
- Secure 6-digit OTP code generation using cryptographic randomness
- Offline / Local Development fallback (logs OTP to server console if no key configured)
- Clean, high-contrast white-background email templates optimized for Outlook, Gmail, and Apple Mail
- Minimalist prototype layout: direct, concise, branded as Copilot only (no external agency or ministry claims)
"""
from __future__ import annotations

from html import escape
import logging
import os
import re
import secrets
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

DEFAULT_EMAIL_LOGO_URL = "https://close.kirex.online/static/core/logos/android-chrome-192x192.png"


def generate_2fa_code() -> str:
    """Generates a cryptographically secure 6-digit numeric verification code."""
    return "".join(secrets.choice("0123456789") for _ in range(6))


def _sanitize_log_str(val: str, max_len: int = 100) -> str:
    """Sanitizes strings before logging to prevent CRLF log injection (CWE-117)."""
    return re.sub(r"[\x00-\x1f]", "", str(val or "")).strip()[:max_len]


def _esc(val: Any) -> str:
    """HTML-escape any dynamic text/attribute safely."""
    return escape(str(val if val is not None else ""), quote=True)


def _safe_url(url: str) -> str:
    """Allow only http(s) URLs or relative paths; neutralize anything else."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.startswith("/") or raw.lower().startswith(("http://", "https://")):
        return _esc(raw)
    return ""


_EMAIL_SIMPLE_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _clean_emails(recipients: Iterable[str]) -> List[str]:
    clean: List[str] = []
    seen = set()
    for em in recipients or ():
        addr = str(em or "").strip()
        low = addr.lower()
        if addr and _EMAIL_SIMPLE_RE.match(addr) and low not in seen:
            seen.add(low)
            clean.append(addr)
    return clean


def get_resend_api_key() -> str:
    """Retrieves Resend API key from Django settings or environment."""
    key = getattr(settings, "RESEND_API_KEY", "") or os.environ.get("RESEND_API_KEY", "")
    return key.strip()


def get_resend_from_email() -> str:
    """
    Retrieves sender email address formatted as 'CLOSE Copilot <email>'.
    Ensures clean CLOSE Copilot branding without external agency or government claims.
    """
    raw_from = getattr(settings, "RESEND_FROM_EMAIL", "") or os.environ.get("RESEND_FROM_EMAIL", "")
    raw_from = raw_from.strip()
    if not raw_from:
        return "CLOSE Copilot <notifications@info.kirex.online>"
    # Upgrade legacy addresses if present
    if "auth@info.kirex.online" in raw_from:
        raw_from = raw_from.replace("auth@info.kirex.online", "notifications@info.kirex.online")
    # If already formatted with brackets, extract the email part and enforce "CLOSE Copilot" name
    if "<" in raw_from and ">" in raw_from:
        email_part = raw_from[raw_from.find("<") : raw_from.find(">") + 1]
        return f"CLOSE Copilot {email_part}"
    return f"CLOSE Copilot <{raw_from}>"


# -----------------------------------------------------------------------------
# Modular Clean White Email Components
# -----------------------------------------------------------------------------

RESEND_URL = "https://api.resend.com/emails"
_RETRY_DELAYS_MINUTES = (1, 5, 15, 30, 60, 120, 240, 480)   # then give up (about 16 hours)


def _send_via_resend(payload: Dict[str, Any], timeout: float = 10, retry: bool = False,
                     kind: str = "") -> Tuple[bool, str]:
    """Sends one email through Resend behind the "email" circuit breaker.

    Returns (sent, detail). If Resend is down (network error, 429/5xx, or breaker open) and
    `retry` is set, the email is queued in EmailOutbox and sent later by the background sender."""
    from core.services import circuit_breaker

    breaker = circuit_breaker.get("email")
    if not breaker.allow():
        return _queue_or_fail(payload, retry, kind, breaker.message())
    try:
        resp = requests.post(
            RESEND_URL, json=payload, timeout=timeout,
            headers={"Authorization": f"Bearer {get_resend_api_key()}", "Content-Type": "application/json"},
        )
    except requests.RequestException as exc:
        breaker.record_failure(exc)
        logger.warning("Resend unreachable (%s): %s", kind or "email", exc)
        return _queue_or_fail(payload, retry, kind, f"Network error sending email: {exc}")
    if resp.status_code in circuit_breaker.OUTAGE_STATUS_CODES:
        breaker.record_failure(f"HTTP {resp.status_code}")
        return _queue_or_fail(payload, retry, kind, f"Email service busy (HTTP {resp.status_code}).")
    breaker.record_success()   # Resend answered, even if it refused this email
    if resp.status_code in (200, 201):
        try:
            msg_id = str((resp.json() or {}).get("id", ""))
        except ValueError:
            msg_id = ""
        try:
            from core.services import app_logging
            app_logging.event("EMAIL", "Sent via Resend", kind=kind or "email", id=msg_id)
        except Exception:
            pass
        return True, msg_id
    logger.error("Resend refused %s (%s): %s", kind or "email", resp.status_code, resp.text[:300])
    try:
        from core.services import app_logging
        app_logging.event("EMAIL", f"Resend refused HTTP {resp.status_code}", level=logging.ERROR, kind=kind or "email", detail=resp.text[:160])
    except Exception:
        pass
    return False, f"Could not send email: {resp.text[:300]}"


def _queue_or_fail(payload: Dict[str, Any], retry: bool, kind: str, error: str) -> Tuple[bool, str]:
    try:
        from core.services import app_logging
        app_logging.event(
            "EMAIL",
            "Queued to outbox" if retry else "Send failed",
            level=logging.WARNING if retry else logging.ERROR,
            kind=kind or "email",
            error=error[:160],
        )
    except Exception:
        pass
    if not retry:
        return False, error
    try:
        from core.models import EmailOutbox
        EmailOutbox.objects.create(kind=kind[:40], payload=payload, last_error=error[:300])
        return False, f"{error} The email is queued and will be sent automatically."
    except Exception as exc:  # never break the caller's flow over the queue
        logger.warning("Could not queue %s email: %s", kind or "an", exc)
        return False, error


def flush_email_outbox(limit: int = 20) -> Dict[str, int]:
    """Sends queued emails that are due. Called by the background sender; safe to call any time."""
    from datetime import timedelta

    from django.utils import timezone

    from core.models import EmailOutbox
    from core.services import circuit_breaker

    out = {"sent": 0, "waiting": 0, "gave_up": 0}
    if not get_resend_api_key() or circuit_breaker.get("email").is_open():
        return out
    now = timezone.now()
    for row in EmailOutbox.objects.filter(status=EmailOutbox.Status.PENDING, next_attempt_at__lte=now)[:limit]:
        ok, detail = _send_via_resend(row.payload, retry=False, kind=row.kind)
        row.attempts += 1
        if ok:
            row.status, row.sent_at, row.last_error = EmailOutbox.Status.SENT, timezone.now(), ""
            out["sent"] += 1
        elif row.attempts >= len(_RETRY_DELAYS_MINUTES):
            row.status, row.last_error = EmailOutbox.Status.FAILED, detail[:300]
            out["gave_up"] += 1
            logger.error("Gave up on queued %s email #%s after %d tries: %s", row.kind, row.pk, row.attempts, detail)
        else:
            row.last_error = detail[:300]
            row.next_attempt_at = now + timedelta(minutes=_RETRY_DELAYS_MINUTES[row.attempts - 1])
            out["waiting"] += 1
        row.save(update_fields=["attempts", "status", "sent_at", "last_error", "next_attempt_at"])
        if circuit_breaker.get("email").is_open():
            break   # Resend went down again: stop here, the rest wait
    if out["sent"] or out["waiting"] or out["gave_up"]:
        try:
            from core.services import app_logging
            app_logging.event("EMAIL", "Outbox flush complete", **out)
        except Exception:
            pass
    return out


def _render_accent_line(height: int = 3, color: str = "#0f172a") -> str:
    """Renders a clean, subtle top accent bar."""
    return f"""
    <tr>
      <td style="height:{height}px; line-height:{height}px; font-size:0; padding:0; background-color:{color};">&nbsp;</td>
    </tr>
    """


def _render_email_head(title: str) -> str:
    """
    Renders bulletproof XHTML transitional head optimized for Outlook/Gmail/Apple Mail
    with clean white background and high-contrast typography.
    """
    return f"""<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="X-UA-Compatible" content="IE=edge">
  <title>{title}</title>
  <style type="text/css">
    body, table, td, a {{ -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%; }}
    table, td {{ mso-table-lspace: 0pt; mso-table-rspace: 0pt; }}
    img {{ -ms-interpolation-mode: bicubic; border: 0; outline: none; text-decoration: none; }}
    body {{ margin: 0; padding: 0; background-color: #ffffff; color: #0f172a; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
    @media only screen and (max-width: 620px) {{
      .email-wrapper {{ width: 100% !important; padding: 8px 4px !important; }}
      .email-card {{ width: 100% !important; border-radius: 6px !important; border: 1px solid #e2e8f0 !important; }}
      .kpi-col {{ display: block !important; width: 100% !important; max-width: 100% !important; box-sizing: border-box !important; margin-bottom: 8px !important; }}
      .header-stack {{ display: block !important; width: 100% !important; text-align: left !important; margin-top: 8px !important; }}
      .table-responsive {{ overflow-x: auto !important; -webkit-overflow-scrolling: touch !important; width: 100% !important; display: block !important; }}
      .data-table {{ min-width: 380px !important; }}
      .action-btn {{ display: block !important; width: 100% !important; text-align: center !important; box-sizing: border-box !important; padding: 12px 16px !important; }}
      .otp-digit {{ font-size: 28px !important; letter-spacing: 6px !important; }}
      .mobile-hide {{ display: none !important; }}
      .mobile-meta-card {{ display: block !important; width: 100% !important; text-align: left !important; margin-top: 10px !important; }}
    }}
  </style>
</head>
"""


def _render_email_footer(extra_disclaimer: str = "") -> str:
    """Renders clean, minimal prototype footer without government or external agency references."""
    disclaimer_html = ""
    if extra_disclaimer:
        disclaimer_html = f'<div style="font-size:11px; color:#64748b; margin-top:4px; line-height:1.4;">{extra_disclaimer}</div>'
    return f"""
    <tr>
      <td align="center" style="padding:16px 20px; background-color:#f8fafc; border-top:1px solid #e2e8f0; font-size:11px; color:#64748b; line-height:1.5;">
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%">
          <tr>
            <td align="center">
              <div style="font-weight:700; color:#334155; font-size:11px; text-transform:uppercase; letter-spacing:0.5px;">
                CLOSE Copilot
              </div>
              <div style="font-size:11px; color:#64748b; margin-top:2px;">
                Operational Shift Summary &bull; Automated Transmission
              </div>
              {disclaimer_html}
            </td>
          </tr>
        </table>
      </td>
    </tr>
    """


# -----------------------------------------------------------------------------
# 1. 2FA Verification Code Email
# -----------------------------------------------------------------------------

def send_2fa_verification_code(
    to_email: str,
    code: str,
    username: str = "",
    verify_url: str = "",
    logo_url: str = "",
) -> Tuple[bool, str]:
    """
    Sends a 6-digit 2FA verification code to the recipient using the Resend API.
    Straight to the point: clean white card, clear OTP digits, optional 1-click verify.
    Returns (success: bool, message: str).
    """
    if not to_email:
        return False, "Email address is required."

    api_key = get_resend_api_key()
    from_email = get_resend_from_email()

    if not api_key:
        safe_user = _sanitize_log_str(username) or "operator"
        safe_to = _sanitize_log_str(to_email)
        safe_code = _sanitize_log_str(code)
        logger.warning(
            "[2FA DEV FALLBACK] No RESEND_API_KEY found. Simulated 2FA Code for '%s' (%s): [%s]",
            safe_user,
            safe_to,
            safe_code,
        )
        return True, "Simulated 2FA code generated (Check server console/logs)."

    logo_src = logo_url or getattr(settings, "EMAIL_LOGO_URL", "") or DEFAULT_EMAIL_LOGO_URL

    quick_verify_html = ""
    safe_verify_url = _safe_url(verify_url)
    if safe_verify_url:
        quick_verify_html = f'''
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin:16px 0 12px;">
          <tr>
            <td align="center">
              <a href="{safe_verify_url}" class="action-btn" target="_blank" rel="noopener noreferrer" style="display:inline-block; background-color:#0f172a; color:#ffffff; font-weight:700; font-size:13px; text-decoration:none; padding:12px 28px; border-radius:6px; letter-spacing:0.4px;">
                Verify &amp; Continue &rarr;
              </a>
            </td>
          </tr>
        </table>
        '''

    safe_code = _esc(code)
    safe_user = _esc(username or "Operator")
    head_html = _render_email_head(f"CLOSE Copilot Verification Code: {safe_code}")
    accent_bar = _render_accent_line(3, "#0f172a")
    footer_html = _render_email_footer("If you did not request this verification, you can safely ignore this email.")

    html_content = f"""{head_html}
<body bgcolor="#ffffff" style="margin:0; padding:0; background-color:#ffffff; font-family:-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color:#0f172a;">
  <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" bgcolor="#ffffff" style="background-color:#ffffff; width:100%;">
    <tr>
      <td align="center" style="padding:20px 10px;" class="email-wrapper">
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="max-width:500px; background-color:#ffffff; border-radius:8px; border:1px solid #e2e8f0; overflow:hidden;" class="email-card">
          
          {accent_bar}

          <!-- Header -->
          <tr>
            <td align="center" style="padding:24px 20px 16px; border-bottom:1px solid #f1f5f9; background-color:#ffffff;">
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" align="center" style="margin:0 auto 10px;">
                <tr>
                  <td align="center">
                    <img src="{_esc(logo_src)}" width="48" height="48" alt="CLOSE Copilot Logo" style="display:block; width:48px; height:48px; border-radius:8px; object-fit:contain; margin:0 auto;" />
                  </td>
                </tr>
              </table>
              <h1 style="margin:0; font-size:18px; font-weight:800; color:#0f172a; letter-spacing:0.3px;">
                CLOSE Copilot Verification Code
              </h1>
            </td>
          </tr>

          <!-- Body Content -->
          <tr>
            <td style="padding:22px 24px 18px;" class="email-body">
              <p style="margin:0 0 14px; font-size:14px; color:#334155; line-height:1.5;">
                Hello <strong>{safe_user}</strong>,
              </p>
              <p style="margin:0 0 18px; font-size:14px; color:#475569; line-height:1.5;">
                Your 6-digit verification code is:
              </p>

              <!-- OTP Code Display Card -->
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin:12px 0 16px;">
                <tr>
                  <td align="center" style="padding:20px 14px; background-color:#f8fafc; border:2px solid #0f172a; border-radius:8px;">
                    <div style="font-family:'SFMono-Regular', Consolas, 'Courier New', Courier, monospace; font-size:36px; font-weight:900; letter-spacing:10px; color:#0f172a; user-select:all; -webkit-user-select:all;" class="otp-code-text">
                      {safe_code}
                    </div>
                    <div style="margin-top:10px; font-size:11px; color:#64748b; font-weight:600;">
                      Valid for 10 minutes
                    </div>
                  </td>
                </tr>
              </table>

              {quick_verify_html}

              <p style="margin:16px 0 0; font-size:12px; color:#94a3b8; line-height:1.4;">
                If you did not request this verification code, you can safely ignore this email.
              </p>

            </td>
          </tr>

          {footer_html}

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    text_verify_url = f"Direct Verification Link: {verify_url}\n" if verify_url else ""
    text_content = (
        f"COPILOT - VERIFICATION CODE\n\n"
        f"Hello {username or 'Operator'},\n\n"
        f"Your verification code is: {code}\n"
        f"This code is valid for 10 minutes.\n\n"
        f"{text_verify_url}"
        f"If you did not request this verification, you can safely ignore this message.\n\n"
        f"Copilot Automated Transmission\n"
    )

    payload = {
        "from": from_email,
        "to": [to_email],
        "subject": f"Copilot Verification Code: {code}",
        "html": html_content,
        "text": text_content,
    }

    ok, detail = _send_via_resend(payload, timeout=10, kind="2fa_code")
    if ok:
        logger.info("2FA code sent via Resend to %s (id: %s)", _sanitize_log_str(to_email), _sanitize_log_str(detail))
        return True, "Verification code sent to your email."
    return False, detail


# -----------------------------------------------------------------------------
# 2. Executive Daily Stock Reconciliation Report Email
# -----------------------------------------------------------------------------

def send_stock_reconciliation_report_email(
    recon_data: dict,
    recipient_emails: list[str],
    operator_name: str = "Operator",
    notes: str = "",
    logo_url: str = "",
) -> Tuple[bool, str, list[str]]:
    """
    Sends the Daily Stock Reconciliation Report email to specified recipients.
    Features:
    - Pure white background for 100% clarity in Outlook, Gmail, and Apple Mail
    - Direct and concise: starts immediately with the key figures
    - 4 Executive KPI Stat Cards (Opening Stock, Inbound Received, Kits Installed, Closing Balance)
    - Standard 9-Row Balance Sheet table with dark headers, alternating light rows, and high-contrast figures
    - Shift Handover Remarks callout (if notes present)
    - Prototype sign-off: strictly branded as Copilot (no external agency or floor movement clutter)
    """
    if not recipient_emails:
        return False, "No recipient emails provided.", []

    # Clean & validate recipient emails
    clean_recipients = _clean_emails(recipient_emails)

    if not clean_recipients:
        return False, "No valid recipient email addresses found.", []

    api_key = get_resend_api_key()
    from_email = get_resend_from_email()

    logo_src = logo_url or getattr(settings, "EMAIL_LOGO_URL", "") or DEFAULT_EMAIL_LOGO_URL
    bond_name = recon_data.get("storage_bond_name") or recon_data.get("warehouse_name") or "Depot Bond"
    report_date = recon_data.get("formatted_date") or recon_data.get("work_date") or "Current Shift"
    suffix = recon_data.get("work_date_suffix") or ""
    closing_balance = recon_data.get("closing_stock", 0)
    closing_psv = recon_data.get("closing_balance_psv", 0)
    closing_pmo = recon_data.get("closing_balance_pmo", 0)
    opening_stock = recon_data.get("opening_stock", 0)
    opening_psv = recon_data.get("opening_balance_psv", 0)
    opening_pmo = recon_data.get("opening_balance_pmo", 0)
    delivered_count = recon_data.get("kits_received_psv", 0) + recon_data.get("kits_received_pmo", 0)
    scheduled_total = recon_data.get("scheduled_total", 0)
    installed_count = recon_data.get("installed_count", 0)
    remarks = notes or recon_data.get("remarks") or ""
    perf_pct = round((installed_count / scheduled_total * 100), 1) if scheduled_total > 0 else 0.0

    rows = recon_data.get("report_table", {}).get("rows", [])

    # Build High-Contrast Clean Table Rows
    table_rows_html = []
    for idx, r in enumerate(rows):
        metric = r.get("metric", "")
        pmo = r.get("pmo", 0)
        psv = r.get("psv", 0)
        tot = r.get("total", 0)

        is_closing = "closing" in metric.lower()
        is_perf = "performance" in metric.lower() or "%" in metric

        row_bg = "#f8fafc" if (idx % 2 == 1) else "#ffffff"
        border_style = "border-bottom:1px solid #e2e8f0;"
        text_color = "#0f172a"
        font_weight = "500"

        if is_closing:
            row_bg = "#fef9c3"  # warm light gold highlight
            border_style = "border-top:2px solid #0f172a; border-bottom:2px solid #0f172a;"
            text_color = "#0f172a"
            font_weight = "800"

        if is_perf:
            tot_str = str(tot).replace("%", "").strip()
            badge_bg = "#fee2e2"
            badge_color = "#b91c1c"
            try:
                tot_val = float(tot_str)
                if tot_val >= 100:
                    badge_bg = "#dcfce7"
                    badge_color = "#15803d"
                elif tot_val >= 80:
                    badge_bg = "#fef3c7"
                    badge_color = "#b45309"
            except (ValueError, TypeError):
                badge_bg = "#f1f5f9"
                badge_color = "#0f172a"
            tot_cell = f"<span style='background-color:{badge_bg}; color:{badge_color}; padding:2px 8px; border-radius:10px; font-weight:800; font-size:11px; display:inline-block;'>{_esc(tot)}</span>"
        elif is_closing:
            tot_cell = f"<span style='font-family:monospace; font-size:15px; font-weight:900; color:#0f172a;'>{_esc(tot)}</span>"
        else:
            tot_cell = f"<span style='font-family:monospace; font-size:13px; font-weight:{font_weight}; color:{text_color};'>{_esc(tot)}</span>"

        pmo_cell = f"<span style='font-family:monospace; font-size:13px; color:#475569;'>{_esc(pmo)}</span>"
        psv_cell = f"<span style='font-family:monospace; font-size:13px; color:#0f172a; font-weight:{font_weight};'>{_esc(psv)}</span>"

        table_rows_html.append(f'''
        <tr style="background-color:{row_bg}; {border_style}">
          <td style="padding:10px 12px; font-weight:{font_weight}; color:{text_color}; font-size:13px;">{_esc(metric)}</td>
          <td style="padding:10px 12px; text-align:right;">{pmo_cell}</td>
          <td style="padding:10px 12px; text-align:right;">{psv_cell}</td>
          <td style="padding:10px 12px; text-align:right;">{tot_cell}</td>
        </tr>
        ''')

    table_body = "\n".join(table_rows_html)

    # Build ASCII text fallback representation
    text_lines = [
        "=" * 64,
        "COPILOT - DAILY STOCK REPORT",
        f"Bond:         {bond_name}",
        f"Date:         {report_date} (Shift #{suffix})",
        f"Report By:    {operator_name}",
        "=" * 64,
        f"{'DESCRIPTION':<24} {'PMO':>10} {'PSV':>10} {'TOTAL':>14}",
        "-" * 64,
    ]
    for r in rows:
        metric = r.get("metric", "")
        pmo = str(r.get("pmo", 0))
        psv = str(r.get("psv", 0))
        tot = str(r.get("total", 0))
        text_lines.append(f"{metric:<24} {pmo:>10} {psv:>10} {tot:>14}")
    text_lines.append("=" * 64)
    text_lines.append(f"Opening: {opening_stock} (PSV {opening_psv}, PMO {opening_pmo}) | Inbound: +{delivered_count} | Installed: -{installed_count} | Closing: {closing_balance}")
    if remarks:
        text_lines.append("-" * 64)
        text_lines.append(f"Remarks: {remarks}")
    text_lines.append("-" * 64)
    text_lines.append("Copilot Automated Prototype Dispatch")
    text_content = "\n".join(text_lines)

    remarks_html = ""
    if remarks:
        remarks_html = f'''
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin:18px 0 10px; background-color:#f0f9ff; border-left:4px solid #0284c7; border-radius:4px; border:1px solid #e0f2fe;">
          <tr>
            <td style="padding:12px 16px;">
              <div style="font-size:11px; text-transform:uppercase; color:#0369a1; font-weight:800; letter-spacing:0.5px; margin-bottom:3px;">
                Shift Handover Remarks:
              </div>
              <div style="font-size:13px; color:#1e293b; line-height:1.5;">
                {_esc(remarks)}
              </div>
            </td>
          </tr>
        </table>
        '''

    head_html = _render_email_head(f"CLOSE Copilot Stock Report - {_esc(bond_name)} - {_esc(report_date)}")
    accent_bar = _render_accent_line(3, "#0f172a")
    footer_html = _render_email_footer("Internal Operational Notification")

    html_content = f"""{head_html}
<body bgcolor="#ffffff" style="margin:0; padding:0; background-color:#ffffff; font-family:-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color:#0f172a;">
  <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" bgcolor="#ffffff" style="background-color:#ffffff; width:100%;">
    <tr>
      <td align="center" style="padding:18px 10px;" class="email-wrapper">
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="max-width:640px; background-color:#ffffff; border-radius:8px; border:1px solid #e2e8f0; overflow:hidden;" class="email-card">
          
          {accent_bar}

          <!-- Header -->
          <tr>
            <td style="padding:20px 24px 16px; border-bottom:1px solid #e2e8f0; background-color:#ffffff;">
              <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
                <tr>
                  <td valign="middle">
                    <div style="font-size:10px; font-weight:800; color:#64748b; text-transform:uppercase; letter-spacing:0.8px; margin-bottom:2px;">
                      Copilot Daily Stock Summary
                    </div>
                    <h1 style="margin:0; font-size:18px; font-weight:800; color:#0f172a; line-height:1.3;">
                      {_esc(bond_name)}
                    </h1>
                    <div style="margin-top:2px; font-size:12px; color:#64748b;">
                      Shift #{_esc(suffix)} &bull; {_esc(report_date)}
                    </div>
                  </td>
                  <td align="right" valign="middle">
                    <img src="{_esc(logo_src)}" width="44" height="44" alt="CLOSE Copilot Logo" style="display:block; width:44px; height:44px; border-radius:8px; object-fit:contain;" />
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Main Content Area -->
          <tr>
            <td style="padding:20px 22px 16px;">
              
              <!-- 4 KPI Summary Cards -->
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin-bottom:18px;">
                <tr>
                  <!-- Card 1: Opening Balance -->
                  <td width="24%" valign="top" class="kpi-col" style="background-color:#f8fafc; border:1px solid #e2e8f0; border-top:3px solid #0284c7; border-radius:6px; padding:12px 8px; text-align:center;">
                    <div style="font-size:10px; font-weight:700; color:#64748b; text-transform:uppercase; letter-spacing:0.5px;">Opening Stock</div>
                    <div style="font-size:20px; font-weight:900; color:#0284c7; font-family:'SFMono-Regular',Consolas,monospace; margin:4px 0 2px;">{opening_stock:,}</div>
                    <div style="font-size:10px; color:#64748b;">PSV {opening_psv:,} &bull; PMO {opening_pmo:,}</div>
                  </td>
                  <td width="1%" class="mobile-hide">&nbsp;</td>
                  <!-- Card 2: Inbound Deliveries -->
                  <td width="24%" valign="top" class="kpi-col" style="background-color:#f8fafc; border:1px solid #e2e8f0; border-top:3px solid #16a34a; border-radius:6px; padding:12px 8px; text-align:center;">
                    <div style="font-size:10px; font-weight:700; color:#64748b; text-transform:uppercase; letter-spacing:0.5px;">Inbound Received</div>
                    <div style="font-size:20px; font-weight:900; color:#16a34a; font-family:'SFMono-Regular',Consolas,monospace; margin:4px 0 2px;">+{delivered_count:,}</div>
                    <div style="font-size:10px; color:#64748b;">Received Kits</div>
                  </td>
                  <td width="1%" class="mobile-hide">&nbsp;</td>
                  <!-- Card 3: Kits Installed -->
                  <td width="24%" valign="top" class="kpi-col" style="background-color:#f8fafc; border:1px solid #e2e8f0; border-top:3px solid #d97706; border-radius:6px; padding:12px 8px; text-align:center;">
                    <div style="font-size:10px; font-weight:700; color:#64748b; text-transform:uppercase; letter-spacing:0.5px;">Installed</div>
                    <div style="font-size:20px; font-weight:900; color:#d97706; font-family:'SFMono-Regular',Consolas,monospace; margin:4px 0 2px;">{installed_count:,}</div>
                    <div style="font-size:10px; color:#64748b;">Target {scheduled_total:,} ({perf_pct:.0f}%)</div>
                  </td>
                  <td width="1%" class="mobile-hide">&nbsp;</td>
                  <!-- Card 4: Closing Balance -->
                  <td width="24%" valign="top" class="kpi-col" style="background-color:#f8fafc; border:1px solid #e2e8f0; border-top:3px solid #0f172a; border-radius:6px; padding:12px 8px; text-align:center;">
                    <div style="font-size:10px; font-weight:700; color:#64748b; text-transform:uppercase; letter-spacing:0.5px;">Closing Stock</div>
                    <div style="font-size:20px; font-weight:900; color:#0f172a; font-family:'SFMono-Regular',Consolas,monospace; margin:4px 0 2px;">{closing_balance:,}</div>
                    <div style="font-size:10px; color:#64748b;">PSV {closing_psv:,} &bull; PMO {closing_pmo:,}</div>
                  </td>
                </tr>
              </table>

              <!-- 9-Row Balance Sheet Table -->
              <div style="width:100%; overflow-x:auto;" class="table-responsive">
                <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" class="data-table" style="width:100%; border-collapse:collapse; border:1px solid #e2e8f0; border-radius:6px; overflow:hidden; min-width:380px;">
                  <thead>
                    <tr style="background-color:#0f172a; color:#ffffff;">
                      <th style="padding:10px 12px; text-align:left; font-size:11px; font-weight:700; color:#ffffff; text-transform:uppercase; letter-spacing:0.5px;">Description</th>
                      <th style="padding:10px 12px; text-align:right; font-size:11px; font-weight:700; color:#ffffff; text-transform:uppercase; letter-spacing:0.5px;">PMO (Yellow)</th>
                      <th style="padding:10px 12px; text-align:right; font-size:11px; font-weight:700; color:#ffffff; text-transform:uppercase; letter-spacing:0.5px;">PSV (White)</th>
                      <th style="padding:10px 12px; text-align:right; font-size:11px; font-weight:700; color:#ffffff; text-transform:uppercase; letter-spacing:0.5px;">Total</th>
                    </tr>
                  </thead>
                  <tbody>
                    {table_body}
                  </tbody>
                </table>
              </div>

              {remarks_html}

              <!-- Simple Sign-off -->
              <div style="margin-top:16px; font-size:11px; color:#64748b; text-align:right;">
                Report generated by <strong>{_esc(operator_name)}</strong> &bull; Shift #{_esc(suffix)}
              </div>

            </td>
          </tr>

          {footer_html}

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    if not api_key:
        logger.warning(
            "[STOCK EMAIL DEV FALLBACK] No RESEND_API_KEY found. Simulated stock report dispatch to %s (Date: %s)",
            clean_recipients,
            report_date,
        )
        return True, f"Simulated report generated for {len(clean_recipients)} recipient(s).", clean_recipients

    bond_label = bond_name or "your bond"
    subject = f"Daily Report for {bond_label} - {report_date}"

    payload = {
        "from": from_email,
        "to": clean_recipients,
        "subject": subject,
        "html": html_content,
        "text": text_content,
    }

    ok, detail = _send_via_resend(payload, timeout=15, retry=True, kind="stock_report")
    if ok:
        logger.info("Stock reconciliation report emailed to %s", clean_recipients)
        return True, f"Report sent to {len(clean_recipients)} recipient(s).", clean_recipients
    return False, detail, clean_recipients


# -----------------------------------------------------------------------------
# 3. Security Access Request Admin Alert Email
# -----------------------------------------------------------------------------

def send_access_request_admin_alert(
    admin_emails: list[str],
    requester_email: str,
    requester_name: str = "",
    client_ip: str = "",
    mac_address: str = "",
    device_name: str = "",
    activation_code: str = "",
    approve_url: str = "",
    logo_url: str = "",
) -> Tuple[bool, str]:
    """
    Sends an alert email to administrator(s) when an operator requests access activation.
    Features clean white styling, metadata summary, activation code, and approve button.
    """
    clean_admins = _clean_emails(admin_emails or [])
    if not clean_admins:
        return False, "No administrator email configured."

    api_key = get_resend_api_key()
    from_email = get_resend_from_email()
    now_str = timezone.now().strftime("%d %b %Y, %H:%M:%S")

    text_content = (
        f"COPILOT - ACCESS REQUEST\n\n"
        f"Requester Email: {requester_email}\n"
        f"Operator Name:   {requester_name or '—'}\n"
        f"Device Name:     {device_name or 'Unknown'}\n"
        f"Client IP:       {client_ip or '—'}\n"
        f"Hardware / MAC:  {mac_address or '—'}\n"
        f"Activation Code: {activation_code}\n"
        f"Approve Link:    {approve_url}\n"
        f"Time:            {now_str}\n"
    )

    if not api_key:
        logger.warning(
            "[ACCESS REQUEST DEV FALLBACK] Simulated admin alert for %s (Code: %s)",
            _sanitize_log_str(requester_email),
            _sanitize_log_str(activation_code),
        )
        return True, "Simulated admin alert logged."

    logo_src = logo_url or getattr(settings, "EMAIL_LOGO_URL", "") or DEFAULT_EMAIL_LOGO_URL

    approve_btn = ""
    safe_approve_url = _safe_url(approve_url)
    if safe_approve_url:
        approve_btn = f'''
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin:16px 0 10px;">
          <tr>
            <td align="center">
              <a href="{safe_approve_url}" class="action-btn" target="_blank" rel="noopener noreferrer" style="display:inline-block; background-color:#16a34a; color:#ffffff; font-weight:700; font-size:13px; text-decoration:none; padding:12px 28px; border-radius:6px; letter-spacing:0.3px;">
                Approve Access &rarr;
              </a>
            </td>
          </tr>
        </table>
        '''

    head_html = _render_email_head(f"CLOSE Copilot: Access Request from {_esc(requester_email)}")
    accent_bar = _render_accent_line(3, "#dc2626")
    footer_html = _render_email_footer("Internal Administrator Alert")

    html_content = f"""{head_html}
<body bgcolor="#ffffff" style="margin:0; padding:0; background-color:#ffffff; font-family:-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color:#0f172a;">
  <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" bgcolor="#ffffff" style="background-color:#ffffff; width:100%;">
    <tr>
      <td align="center" style="padding:20px 10px;" class="email-wrapper">
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="max-width:500px; background-color:#ffffff; border-radius:8px; border:1px solid #e2e8f0; overflow:hidden;" class="email-card">
          
          {accent_bar}

          <!-- Header -->
          <tr>
            <td align="center" style="padding:22px 20px 16px; border-bottom:1px solid #f1f5f9; background-color:#ffffff;">
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" align="center" style="margin:0 auto 10px;">
                <tr>
                  <td align="center">
                    <img src="{_esc(logo_src)}" width="48" height="48" alt="CLOSE Copilot Logo" style="display:block; width:48px; height:48px; border-radius:8px; object-fit:contain; margin:0 auto;" />
                  </td>
                </tr>
              </table>
              <h1 style="margin:0; font-size:18px; font-weight:800; color:#0f172a;">
                Access Request Alert
              </h1>
            </td>
          </tr>

          <!-- Body -->
          <tr>
            <td style="padding:20px 22px 18px;">
              <p style="margin:0 0 14px; font-size:14px; color:#334155; line-height:1.5;">
                An access activation request was submitted for <strong>CLOSE Copilot</strong>:
              </p>

              <!-- Metadata Table Card -->
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="background-color:#f8fafc; border:1px solid #e2e8f0; border-radius:6px; margin-bottom:16px; overflow:hidden;">
                <tr>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b; width:35%;">Requester:</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; font-weight:700; color:#0f172a;">{_esc(requester_email)}</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b;">Name:</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; font-weight:600; color:#334155;">{_esc(requester_name or '—')}</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b;">Device:</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; font-family:'SFMono-Regular',Consolas,monospace; color:#0284c7;">{_esc(device_name or 'Unknown')}</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b;">IP Address:</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; font-family:'SFMono-Regular',Consolas,monospace; color:#0f172a;">{_esc(client_ip or '—')}</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; font-size:12px; color:#64748b;">Hardware / MAC:</td>
                  <td style="padding:8px 12px; font-size:12px; font-family:'SFMono-Regular',Consolas,monospace; color:#64748b;">{_esc(mac_address or '—')}</td>
                </tr>
              </table>

              <!-- Activation Code Box -->
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin-bottom:16px;">
                <tr>
                  <td align="center" style="padding:16px 14px; background-color:#f8fafc; border:2px dashed #0f172a; border-radius:6px;">
                    <div style="font-size:10px; text-transform:uppercase; color:#64748b; letter-spacing:0.6px; margin-bottom:4px; font-weight:700;">
                      Activation Code
                    </div>
                    <div style="font-family:'SFMono-Regular', Consolas, 'Courier New', Courier, monospace; font-size:30px; font-weight:900; letter-spacing:8px; color:#0f172a;">
                      {_esc(activation_code)}
                    </div>
                  </td>
                </tr>
              </table>

              {approve_btn}

            </td>
          </tr>

          {footer_html}

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    ok, detail = _send_via_resend({
        "from": from_email,
        "to": clean_admins,
        "subject": f"Copilot: Access Request from {requester_email}",
        "html": html_content,
        "text": text_content,
    }, retry=True, kind="access_request_alert")
    return ok, ("Admin alert sent." if ok else detail)


# -----------------------------------------------------------------------------
# 4. Operator Access Activated / Invitation Email
# -----------------------------------------------------------------------------

def send_access_activated_email(
    to_email: str,
    username: str = "Operator",
    activation_code: str = "",
    login_url: str = "",
    expires_at_display: str = "",
    is_invitation: bool = False,
    logo_url: str = "",
) -> Tuple[bool, str]:
    """
    Notifies an operator that their Copilot access or invitation has been granted.
    Clean white styling, clear 6-digit activation code, and portal entry link.
    """
    if not to_email or "@" not in to_email:
        return False, "Valid recipient email required."

    api_key = get_resend_api_key()
    from_email = get_resend_from_email()
    base_central = (getattr(settings, "CLOSE_CENTRAL_URL", "") or "https://close.kirex.online").rstrip("/")
    target_url = login_url or f"{base_central}/signup/"
    safe_target_url = _safe_url(target_url) or f"{base_central}/signup/"
    heading = "CLOSE Copilot Access Invitation" if is_invitation else "CLOSE Copilot Access Granted"
    logo_src = logo_url or getattr(settings, "EMAIL_LOGO_URL", "") or DEFAULT_EMAIL_LOGO_URL

    exp_line_txt = f"Valid Until:     {expires_at_display}\n" if expires_at_display else ""
    text_content = (
        f"CLOSE COPILOT - ACCESS GRANTED\n\n"
        f"Hello {username},\n\n"
        f"Your email ({to_email}) has been granted access to CLOSE Copilot.\n"
        f"Activation Code: {activation_code}\n"
        f"{exp_line_txt}"
        f"Portal URL:      {target_url}\n\n"
        f"CLOSE Copilot Automated Transmission\n"
    )

    if not api_key:
        logger.info(
            "[ACCESS ACTIVATED DEV FALLBACK] Granted %s (Code: %s, Expires: %s)",
            _sanitize_log_str(to_email),
            _sanitize_log_str(activation_code),
            _sanitize_log_str(expires_at_display or "N/A"),
        )
        return True, "Simulated invitation/activation email logged."

    exp_line_html = ""
    if expires_at_display:
        exp_line_html = f'''
        <div style="display:inline-block; margin-top:8px; font-size:11px; color:#b45309; font-weight:700;">
          Valid Until: {_esc(expires_at_display)}
        </div>
        '''

    head_html = _render_email_head(heading)
    accent_bar = _render_accent_line(3, "#16a34a")
    footer_html = _render_email_footer("Keep your activation credentials secure.")

    html_content = f"""{head_html}
<body bgcolor="#ffffff" style="margin:0; padding:0; background-color:#ffffff; font-family:-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color:#0f172a;">
  <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" bgcolor="#ffffff" style="background-color:#ffffff; width:100%;">
    <tr>
      <td align="center" style="padding:20px 10px;" class="email-wrapper">
        <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="max-width:500px; background-color:#ffffff; border-radius:8px; border:1px solid #e2e8f0; overflow:hidden;" class="email-card">
          
          {accent_bar}

          <!-- Header -->
          <tr>
            <td align="center" style="padding:22px 20px 16px; border-bottom:1px solid #f1f5f9; background-color:#ffffff;">
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" align="center" style="margin:0 auto 10px;">
                <tr>
                  <td align="center">
                    <img src="{_esc(logo_src)}" width="48" height="48" alt="CLOSE Copilot Logo" style="display:block; width:48px; height:48px; border-radius:8px; object-fit:contain; margin:0 auto;" />
                  </td>
                </tr>
              </table>
              <h1 style="margin:0; font-size:18px; font-weight:800; color:#0f172a;">
                {_esc(heading)}
              </h1>
            </td>
          </tr>

          <!-- Body -->
          <tr>
            <td style="padding:20px 22px 18px;">
              <p style="margin:0 0 12px; font-size:14px; color:#334155; line-height:1.5;">
                Hello <strong>{_esc(username)}</strong>,
              </p>
              <p style="margin:0 0 16px; font-size:14px; color:#475569; line-height:1.5;">
                Your email (<strong>{_esc(to_email)}</strong>) has been authorized for access to <strong>CLOSE Copilot</strong>.
              </p>

              <!-- Activation Code Display Card -->
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin:12px 0 16px;">
                <tr>
                  <td align="center" style="padding:18px 14px; background-color:#f8fafc; border:2px solid #16a34a; border-radius:6px;">
                    <div style="font-size:10px; text-transform:uppercase; color:#64748b; letter-spacing:0.6px; margin-bottom:4px; font-weight:700;">
                      6-Digit Activation Code
                    </div>
                    <div style="font-family:'SFMono-Regular', Consolas, 'Courier New', Courier, monospace; font-size:32px; font-weight:900; letter-spacing:8px; color:#0f172a;">
                      {_esc(activation_code)}
                    </div>
                    {exp_line_html}
                  </td>
                </tr>
              </table>

              <!-- One-Click Portal CTA -->
              <table role="presentation" border="0" cellspacing="0" cellpadding="0" width="100%" style="margin:16px 0 12px;">
                <tr>
                  <td align="center">
                    <a href="{safe_target_url}" class="action-btn" target="_blank" rel="noopener noreferrer" style="display:inline-block; background-color:#0f172a; color:#ffffff; font-weight:700; font-size:13px; text-decoration:none; padding:12px 28px; border-radius:6px; letter-spacing:0.4px;">
                      Open CLOSE Copilot &rarr;
                    </a>
                  </td>
                </tr>
              </table>

            </td>
          </tr>

          {footer_html}

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    ok, detail = _send_via_resend({
        "from": from_email,
        "to": [to_email],
        "subject": f"Copilot: {heading}",
        "html": html_content,
        "text": text_content,
    }, retry=True, kind="invitation")
    return ok, ("Email sent." if ok else detail)


def _simple_email(to_email: str, subject: str, heading: str, lines_html: str, text: str,
                  code: str = "", button_url: str = "", button_label: str = "Open CLOSE Copilot",
                  kind: str = "notice") -> Tuple[bool, str]:
    """A short branded email (logo, heading, a few lines, optional code box and button)."""
    from html import escape

    if not to_email or "@" not in to_email:
        return False, "Valid recipient email required."
    api_key = get_resend_api_key()
    if not api_key:
        logger.info("[EMAIL DEV FALLBACK] %s -> %s%s", _sanitize_log_str(subject), _sanitize_log_str(to_email),
                    f" (code {code})" if code else "")
        return True, "Simulated email logged."
    logo_src = getattr(settings, "EMAIL_LOGO_URL", "") or DEFAULT_EMAIL_LOGO_URL
    code_html = (f'<div style="margin:18px 0; padding:16px; background:#f8fafc; border:2px solid #0f172a; '
                 f'border-radius:8px; text-align:center; font-family:Consolas,monospace; font-size:32px; '
                 f'font-weight:900; letter-spacing:8px; color:#0f172a;">{escape(code)}</div>') if code else ""
    button_html = (f'<p style="text-align:center; margin:18px 0 6px;"><a href="{escape(button_url)}" '
                   f'style="display:inline-block; background:#0f172a; color:#ffffff; font-weight:700; font-size:14px; '
                   f'text-decoration:none; padding:12px 26px; border-radius:6px;">{escape(button_label)}</a></p>'
                   ) if button_url else ""
    html_content = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="margin:0; padding:24px 10px; background:#ffffff; font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif; color:#0f172a;">
<table role="presentation" width="100%"><tr><td align="center">
<table role="presentation" width="100%" style="max-width:460px; border:1px solid #e2e8f0; border-radius:10px;"><tr><td style="padding:24px 22px;">
<p style="text-align:center; margin:0 0 10px;"><img src="{logo_src}" width="52" height="52" alt="CLOSE Copilot" style="border-radius:10px;"></p>
<h1 style="text-align:center; font-size:19px; margin:0 0 14px;">{escape(heading)}</h1>
{lines_html}{code_html}{button_html}
<p style="font-size:11px; color:#94a3b8; text-align:center; margin:18px 0 0;">CLOSE Copilot · If you didn't ask for this, ignore this email.</p>
</td></tr></table></td></tr></table></body></html>"""
    ok, detail = _send_via_resend(
        {"from": get_resend_from_email(), "to": [to_email], "subject": subject, "html": html_content, "text": text},
        retry=not code,   # a code expires in minutes: never send it late
        kind=kind,
    )
    if not ok:
        logger.warning("Email to %s failed: %s", _sanitize_log_str(to_email), detail)
    return ok, ("Email sent." if ok else detail)


def send_device_code_email(to_email: str, code: str, name: str = "", device_label: str = "",
                           minutes: int = 15) -> Tuple[bool, str]:
    from html import escape

    device_line = f" on <strong>{escape(device_label)}</strong>" if device_label else ""
    lines = (f'<p style="font-size:14px; line-height:1.5; margin:0;">Hi {escape(name or "there")},</p>'
             f'<p style="font-size:14px; line-height:1.5;">Enter this code{device_line} to unlock CLOSE Copilot. '
             f'It works for {minutes} minutes.</p>')
    text = (f"Hi {name or 'there'},\n\nYour CLOSE Copilot device code: {code}\n"
            f"Enter it on the device to unlock it. It works for {minutes} minutes.\n")
    return _simple_email(to_email, f"CLOSE Copilot device code: {code}", "Your device code", lines, text, code=code,
                         kind="device_code")


def send_device_approved_email(to_email: str, name: str = "", device_label: str = "") -> Tuple[bool, str]:
    from html import escape

    url = (getattr(settings, "CLOSE_CENTRAL_URL", "") or "https://close.kirex.online").rstrip("/") + "/login/"
    device_line = f" ({escape(device_label)})" if device_label else ""
    lines = (f'<p style="font-size:14px; line-height:1.5; margin:0;">Hi {escape(name or "there")},</p>'
             f'<p style="font-size:14px; line-height:1.5;">Your device{device_line} is approved. '
             f'Open CLOSE Copilot on it and sign in.</p>')
    text = f"Hi {name or 'there'},\n\nYour device is approved for CLOSE Copilot. Sign in: {url}\n"
    return _simple_email(to_email, "CLOSE Copilot: your device is approved", "Device approved", lines, text,
                         button_url=url, button_label="Sign in")


def send_new_signup_alert(to_email: str, user) -> Tuple[bool, str]:
    from html import escape

    base = (getattr(settings, "CLOSE_CENTRAL_URL", "") or "https://close.kirex.online").rstrip("/")
    url = f"{base}/backoffice/people/{user.pk}/"
    name = user.get_full_name() or user.username
    lines = (f'<p style="font-size:14px; line-height:1.5; margin:0;"><strong>{escape(name)}</strong> '
             f'({escape(user.email)}) created an account.</p>'
             f'<p style="font-size:14px; line-height:1.5;">Assign a role so they can start working.</p>')
    text = f"{name} ({user.email}) created a CLOSE Copilot account. Assign a role: {url}\n"
    return _simple_email(to_email, f"New sign-up: {name}", "New sign-up", lines, text,
                         button_url=url, button_label="Assign role")


def send_test_email(to_email: str, actor_name: str = "Administrator") -> Tuple[bool, str]:
    """Send a diagnostic email from Backoffice -> Services to confirm Resend delivery."""
    clean = _clean_emails([to_email])
    if not clean:
        return False, "Enter a valid recipient email address."
    if not get_resend_api_key():
        return False, "RESEND_API_KEY is not configured; dev console fallback active (no live email sent)."
    target = clean[0]
    now_str = timezone.now().strftime("%Y-%m-%d %H:%M UTC")
    lines = (
        f'<p style="font-size:14px; line-height:1.5; margin:0 0 10px;">Hi {_esc(actor_name)},</p>'
        f'<p style="font-size:14px; line-height:1.5; margin:0;">This is a live test email from '
        f'<strong>CLOSE Copilot</strong> sent at {_esc(now_str)}.</p>'
    )
    text = f"CLOSE Copilot email delivery test triggered by {actor_name} at {now_str}.\n"
    return _simple_email(target, "CLOSE Copilot: Test email", "Email delivery test", lines, text, kind="test_email")


def retry_failed_outbox(limit: int = 50) -> Dict[str, int]:
    """Re-queue failed EmailOutbox messages and flush the queue immediately."""
    from core.models import EmailOutbox

    now = timezone.now()
    requeued = EmailOutbox.objects.filter(status=EmailOutbox.Status.FAILED).update(
        status=EmailOutbox.Status.PENDING, attempts=0, next_attempt_at=now, last_error=""
    )
    res = flush_email_outbox(limit=limit)
    return {"requeued": requeued, **res}


def email_health_summary(limit: int = 20) -> Dict[str, Any]:
    """Current email configuration, Resend circuit state, and recent EmailOutbox activity."""
    from datetime import timedelta
    from core.models import EmailOutbox
    from core.services import circuit_breaker

    now = timezone.now()
    since = now - timedelta(days=1)
    rows = []
    for row in EmailOutbox.objects.order_by("-created_at")[:limit]:
        p = row.payload if isinstance(row.payload, dict) else {}
        to_val = p.get("to") or []
        to_str = ", ".join(str(x) for x in to_val) if isinstance(to_val, list) else str(to_val)
        rows.append({
            "id": row.pk,
            "kind": row.kind or "notice",
            "status": row.status,
            "status_label": row.get_status_display(),
            "attempts": row.attempts,
            "to": to_str,
            "subject": str(p.get("subject") or ""),
            "last_error": row.last_error,
            "created_at": row.created_at,
            "next_attempt_at": row.next_attempt_at,
            "sent_at": row.sent_at,
        })
    return {
        "configured": bool(get_resend_api_key()),
        "from_email": get_resend_from_email(),
        "breaker": circuit_breaker.get("email").status(),
        "pending": EmailOutbox.objects.filter(status=EmailOutbox.Status.PENDING).count(),
        "failed": EmailOutbox.objects.filter(status=EmailOutbox.Status.FAILED).count(),
        "sent_24h": EmailOutbox.objects.filter(status=EmailOutbox.Status.SENT, sent_at__gte=since).count(),
        "recent": rows,
    }

