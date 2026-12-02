"""Point the notifications.email connector at Gmail SMTP, or back at Resend.

    python switch_email.py smtp     # Gmail SMTP
    python switch_email.py resend   # back to the Resend HTTP connector
    python switch_email.py show     # print current config, no changes
"""
import asyncio, json, os, sys
from sqlalchemy import select, text
from app.database import AsyncAdminSessionLocal
from app.models.action_connector import TenantActionConnector
from app.models import TenantBank

SMTP = dict(
    method="POST",
    url_template="smtp://smtp.gmail.com:587",
    auth_type="basic",
    auth_header=None,
    secret_env="SMTP_CREDENTIALS",
)
RESEND = dict(
    method="POST",
    url_template="https://api.resend.com/emails",
    auth_type="bearer",
    auth_header="Authorization",
    secret_env="RESEND_API_KEY",
)

async def main(mode):
    async with AsyncAdminSessionLocal() as s:
        await s.execute(text("SELECT set_config('app.rls_bypass','on',true)"))
        banks = {b.id: b.name for b in (await s.execute(select(TenantBank))).scalars()}
        rows = (await s.execute(
            select(TenantActionConnector)
            .where(TenantActionConnector.capability == "notifications.email")
        )).scalars().all()
        if not rows:
            print("no notifications.email connector configured"); return
        for c in rows:
            if mode in ("smtp", "resend"):
                for k, v in (SMTP if mode == "smtp" else RESEND).items():
                    setattr(c, k, v)
                # The body shape is identical either way; only 'from' differs in practice.
                tmpl = dict(c.request_template or {})
                if mode == "smtp":
                    # A literal address, not a {placeholder}. The sender is tenant
                    # configuration, not a per-message value — the booking flow supplies
                    # to_email/subject/body and has no from_email to substitute, so a
                    # placeholder here raises "unknown placeholder" and the email never sends.
                    tmpl["from"] = os.getenv("SMTP_FROM") or "noreply@example.com"
                else:
                    tmpl["from"] = "onboarding@resend.dev"
                c.request_template = tmpl
            print(f"\n  tenant     {banks.get(c.tenant_id, c.tenant_id)}")
            print(f"  mode       {c.mode}")
            print(f"  {c.method} {c.url_template}")
            print(f"  auth       {c.auth_type} secret_env={c.secret_env}")
            print(f"  from       {json.dumps((c.request_template or {}).get('from'))}")
        if mode in ("smtp", "resend"):
            await s.commit()
            print(f"\n  switched to {mode}")

asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "show"))
