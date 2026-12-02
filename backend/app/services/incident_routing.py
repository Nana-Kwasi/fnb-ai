"""Who a customer emergency belongs to, and how to reach them.

An incident is not one thing. A stolen card, a disclosed PIN and a SIM swap all arrive in the
same chat box and all need somebody told, but they do not need the *same* somebody: a fraud
manager owns money leaving an account, a care manager owns a complaint about how it was
handled. Routing them identically means one desk drowns in cases it cannot action while the
other never hears about the ones it can.

So each incident kind names the queue it lands in and the roles that get told about it. The
roles are the same ones the console already grants screens by, which is what makes the
notification consistent with what the recipient can actually do when they open the link: a
fraud_manager is emailed about a fraud case because a fraud_manager can work a fraud case.

Recipients are looked up live rather than stored on the bank, because staff change and a
configured address goes stale silently. If nobody at the bank holds the role, that is a real
finding and is reported as one rather than swallowed — a case with no owner is the failure
this whole path exists to prevent.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.care_escalation import PRIORITY_HIGH, QUEUE_CARE, QUEUE_FRAUD
from app.models.platform_user import PlatformUser, PlatformUserTenant
from app.observability import get_logger

logger = get_logger(__name__)


# ── What kinds of emergency the assistant recognises ────────────────────────────────────────
#
# Kept small and concrete. Each one is here because it has a *different* first move, and a
# category that does not change what happens next is not worth distinguishing.

KIND_FRAUD_UNAUTHORISED = "fraud_unauthorised"   # money gone that the customer did not send
KIND_CARD_LOST_STOLEN = "card_lost_stolen"       # card physically gone
KIND_ACCOUNT_TAKEOVER = "account_takeover"       # someone else is in the account
KIND_CREDENTIALS_DISCLOSED = "credentials_disclosed"  # PIN/OTP given away, scam call
KIND_SIM_SWAP = "sim_swap"                       # phone line taken over


@dataclass(frozen=True)
class IncidentPolicy:
    kind: str
    #: What the customer is understood to be reporting, in the words used back to them.
    label: str
    #: Whether the card should be secured before anything else is discussed.
    contain_card: bool
    #: Whether a specific transaction can be looked for. A lost card has no disputed payment
    #: yet, so asking "when did it happen" and finding nothing is not evidence of anything.
    verify_transactions: bool
    queue: str
    #: Console roles told about it, most specific first.
    notify_roles: tuple[str, ...]
    #: Two or three things the customer should actually do, given after containment.
    advice: tuple[str, ...] = field(default_factory=tuple)


_POLICIES: dict[str, IncidentPolicy] = {
    KIND_FRAUD_UNAUTHORISED: IncidentPolicy(
        kind=KIND_FRAUD_UNAUTHORISED,
        label="money taken from your account that you did not authorise",
        contain_card=True,
        verify_transactions=True,
        queue=QUEUE_FRAUD,
        notify_roles=("fraud_manager", "fraud_analyst", "bank_admin"),
        advice=(
            "Do not approve any payment request or one time code until we have spoken to you.",
            "Keep any text messages or emails about this. They help us trace it.",
            "If anyone calls claiming to be from the bank asking for a code, end the call. "
            "We will never ask for one.",
        ),
    ),
    KIND_CARD_LOST_STOLEN: IncidentPolicy(
        kind=KIND_CARD_LOST_STOLEN,
        label="a lost or stolen card",
        contain_card=True,
        verify_transactions=True,
        queue=QUEUE_FRAUD,
        notify_roles=("fraud_manager", "fraud_analyst", "bank_admin"),
        advice=(
            "Check your recent payments and tell us about anything you do not recognise.",
            "A replacement card can be collected at your branch with photo identification.",
        ),
    ),
    KIND_ACCOUNT_TAKEOVER: IncidentPolicy(
        kind=KIND_ACCOUNT_TAKEOVER,
        label="someone else having access to your account",
        contain_card=True,
        verify_transactions=True,
        queue=QUEUE_FRAUD,
        notify_roles=("fraud_manager", "fraud_analyst", "bank_admin"),
        advice=(
            "Change your app password as soon as you can, from a device you trust.",
            "Do not approve any login or payment prompt you did not start yourself.",
        ),
    ),
    KIND_CREDENTIALS_DISCLOSED: IncidentPolicy(
        kind=KIND_CREDENTIALS_DISCLOSED,
        label="your PIN or one time code having been shared with someone",
        contain_card=True,
        verify_transactions=True,
        queue=QUEUE_FRAUD,
        notify_roles=("fraud_manager", "fraud_analyst", "bank_admin"),
        advice=(
            "Change your PIN at any of our ATMs or at a branch.",
            "We will never ask you for a PIN or a one time code, by call, text or chat.",
        ),
    ),
    KIND_SIM_SWAP: IncidentPolicy(
        kind=KIND_SIM_SWAP,
        label="your phone line being taken over",
        contain_card=True,
        verify_transactions=True,
        queue=QUEUE_FRAUD,
        notify_roles=("fraud_manager", "fraud_analyst", "bank_admin"),
        advice=(
            "Contact your mobile network as well. They can confirm whether your line was ported.",
            "Do not rely on text message codes until your line is confirmed back under your control.",
        ),
    ),
}


def policy_for(kind: str) -> IncidentPolicy:
    """The policy for a kind, falling back to the unauthorised-payment one.

    Falling back rather than raising is deliberate: an unrecognised kind arriving here means
    somebody added a detector without a policy, and the safe failure is to treat it as fraud
    and tell the fraud desk, not to drop a customer emergency on the floor.
    """
    return _POLICIES.get(kind) or _POLICIES[KIND_FRAUD_UNAUTHORISED]


def priority_for(kind: str) -> str:
    """Every recognised emergency is high priority. The kinds exist to route, not to rank."""
    return PRIORITY_HIGH


@dataclass(frozen=True)
class Recipient:
    email: str
    name: str
    role: str


async def recipients_for(
    db: AsyncSession, tenant_id, kind: str, *, limit: int = 5
) -> list[Recipient]:
    """Active staff at this bank who hold a role this incident should be told about.

    Ordered by how directly the role owns the case, so the first address is the one the email
    is addressed to and the rest are copied. Only one role's worth of people is returned: if
    the bank has a fraud manager, its analysts do not need to be told separately, and copying
    every role on every case is how an inbox becomes noise nobody reads.
    """
    pol = policy_for(kind)
    rows = (
        await db.execute(
            select(PlatformUser)
            .join(PlatformUserTenant, PlatformUserTenant.user_id == PlatformUser.id)
            .where(
                PlatformUserTenant.tenant_id == tenant_id,
                PlatformUser.is_active.is_(True),
                PlatformUser.role.in_(list(pol.notify_roles)),
            )
        )
    ).scalars().all()

    if not rows:
        logger.warning(
            "incident_no_recipient_for_role",
            tenant_id=str(tenant_id), kind=kind, roles=list(pol.notify_roles),
        )
        return []

    by_role: dict[str, list[PlatformUser]] = {}
    for u in rows:
        by_role.setdefault(u.role, []).append(u)

    for role in pol.notify_roles:
        people = by_role.get(role)
        if people:
            people.sort(key=lambda u: (u.display_name or u.email).lower())
            return [
                Recipient(
                    email=u.email,
                    name=u.display_name or u.email.split("@")[0],
                    role=role,
                )
                for u in people[:limit]
            ]
    return []
