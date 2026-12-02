import hashlib
import uuid
import ipaddress

from fastapi import Security, HTTPException, Depends, Header, Request
from fastapi.security import APIKeyHeader
from jose import JWTError, jwt
from sqlalchemy import select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import TenantBank
from app.models.platform_user import PlatformUser, PlatformUserTenant


api_key_header = APIKeyHeader(name=settings.api_key_header, auto_error=False)


def _trusted_proxies() -> list:
    nets = []
    for raw in (settings.trusted_proxy_cidrs or "").split(","):
        raw = raw.strip()
        if raw:
            try:
                nets.append(ipaddress.ip_network(raw, strict=False))
            except ValueError:
                pass
    return nets


def client_ip(request: Request | None) -> str | None:
    """The caller's address. X-Forwarded-For is believed only from a configured proxy."""
    if request is None or request.client is None:
        return None
    peer = request.client.host
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if any(peer_ip in n for n in _trusted_proxies()):
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            # Right-most address not belonging to a trusted proxy is the real client.
            for hop in reversed([h.strip() for h in fwd.split(",") if h.strip()]):
                try:
                    hop_ip = ipaddress.ip_address(hop)
                except ValueError:
                    break
                if not any(hop_ip in n for n in _trusted_proxies()):
                    return hop
    return peer


def _ip_allowed(bank: TenantBank, ip: str | None) -> bool:
    allow = (((bank.tone_config or {}).get("security") or {}).get("api_ip_allowlist") or [])
    if not allow:
        return True
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for raw in allow:
        try:
            if addr in ipaddress.ip_network(raw, strict=False):
                return True
        except ValueError:
            continue
    return False


async def resolve_tenant(
    request: Request,
    api_key: str | None = Security(api_key_header),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
    db: AsyncSession = Depends(get_db),
) -> TenantBank:
    bank = None
    if api_key:
        key_hash = hashlib.sha256(api_key.encode()).hexdigest()
        result = await db.execute(
            select(TenantBank).where(
                TenantBank.api_key_hash == key_hash,
                TenantBank.is_active == True,
            )
        )
        bank = result.scalar_one_or_none()
        # A stolen API key is useless from outside the bank's own network once the bank has an
        # allowlist. Checked only on the API-key path: console users sign in separately.
        if bank is not None and not _ip_allowed(bank, client_ip(request)):
            raise HTTPException(403, "API key used from a network not on this bank's allowlist")
    elif authorization and authorization.lower().startswith("bearer "):
        # Console staff. Single-bank build: the bank is implied; X-Tenant-ID is optional and,
        # when sent, must be this bank.
        from app.bank import bank_id as _bank_id

        try:
            claims = jwt.decode(authorization.split(" ", 1)[1].strip(), settings.secret_key, algorithms=["HS256"])
            if claims.get("typ") != "platform":
                raise HTTPException(401, "Invalid token type")
            uid = uuid.UUID(str(claims.get("sub")))
        except (JWTError, ValueError, TypeError) as exc:
            raise HTTPException(401, "Invalid auth context") from exc
        user = (
            await db.execute(select(PlatformUser).where(PlatformUser.id == uid, PlatformUser.is_active.is_(True)))
        ).scalar_one_or_none()
        if not user:
            raise HTTPException(401, "User inactive or missing")
        cutoff = getattr(user, "sessions_valid_after", None)
        iat = claims.get("iat")
        if cutoff is not None:
            from datetime import timezone as _tz

            cutoff_ts = (cutoff if cutoff.tzinfo else cutoff.replace(tzinfo=_tz.utc)).timestamp()
            if not isinstance(iat, (int, float)) or iat < int(cutoff_ts):
                raise HTTPException(401, "Session has been revoked; sign in again.")
        the_id = await _bank_id(db)
        if x_tenant_id:
            try:
                if uuid.UUID(str(x_tenant_id)) != the_id:
                    raise HTTPException(403, "Unknown bank")
            except ValueError as exc:
                raise HTTPException(403, "Unknown bank") from exc
        bank = (
            await db.execute(select(TenantBank).where(TenantBank.id == the_id, TenantBank.is_active == True))
        ).scalar_one_or_none()
        if not bank:
            raise HTTPException(403, "The bank is inactive")
    else:
        raise HTTPException(401, "Missing X-API-Key header")

    if not bank:
        raise HTTPException(403, "Invalid or inactive API key")

    # Bind the connection to this tenant for the remainder of the transaction. The
    # row-level security policies match on this GUC, so every subsequent query on
    # customers/transactions/fraud_scores/chat_sessions/knowledge_chunks is filtered
    # by the database itself rather than relying solely on application-side filters.
    # set_config() takes a bind parameter; SET LOCAL only accepts a literal, which
    # previously meant interpolating the id straight into SQL.
    await db.execute(
        sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
        {"tid": str(bank.id)},
    )
    return bank
