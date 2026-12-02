"""
Tenant-configurable rule-based fraud signals.

Output 0.0–1.0 score for high-risk conditions plus human-readable reasons.
Used in final risk: model_weight * LGB + iso_weight * IF + rule_weight * rule_score.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Tuple

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FraudRule

# Default thresholds (can be overridden per tenant / rule)
DEFAULT_AMOUNT_THRESHOLD = 50_000.0
DEFAULT_VELOCITY_1H_THRESHOLD = 10
DEFAULT_VELOCITY_ZSCORE_THRESHOLD = 2.0
DEFAULT_CHALLENGED_1H_THRESHOLD = 3
DEFAULT_SUSPICIOUS_COUNTRIES = frozenset({"XX", "RU", "KP", "IR"})  # example; configure per bank


@dataclass
class CompiledRule:
    rule_id: str
    weight: float
    reason_code: str
    func: Callable[[Dict[str, Any]], bool]


# ── Safe rule expressions ───────────────────────────────────────────────────────────────────
#
# Rules used to be run with eval() and an empty __builtins__. That is not a sandbox: an
# expression such as ().__class__.__base__.__subclasses__() reaches every class in the
# process without needing a single builtin, so anyone able to save a rule (one phished admin)
# could run code on the scoring server. Rules are now parsed into an AST and only a small,
# explicit grammar is accepted: names from the feature vector, literals, arithmetic,
# comparisons, boolean logic and membership. No calls, attributes, subscripts, lambdas or
# comprehensions. Anything else is rejected when the rule is compiled, not when it runs.

import ast
import operator as _op

_MAX_EXPR_LEN = 500
_MAX_NODES = 100

_BIN_OPS = {
    ast.Add: _op.add,
    ast.Sub: _op.sub,
    ast.Mult: _op.mul,
    ast.Div: _op.truediv,
    ast.Mod: _op.mod,
}
_UNARY_OPS = {ast.Not: _op.not_, ast.USub: _op.neg, ast.UAdd: _op.pos}
_CMP_OPS = {
    ast.Eq: _op.eq,
    ast.NotEq: _op.ne,
    ast.Lt: _op.lt,
    ast.LtE: _op.le,
    ast.Gt: _op.gt,
    ast.GtE: _op.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}
_ALLOWED_NODES = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.BinOp, ast.UnaryOp, ast.Compare,
    ast.Name, ast.Load, ast.Constant, ast.Tuple, ast.List, ast.Set, ast.IfExp,
    *_BIN_OPS, *_UNARY_OPS, *_CMP_OPS,
)


class UnsafeRuleExpression(ValueError):
    """A rule expression outside the allowed grammar."""


def validate_rule_expression(expr: str) -> ast.Expression:
    """Parse and check a rule expression. Raises UnsafeRuleExpression if it is not allowed."""
    if not isinstance(expr, str) or not expr.strip():
        raise UnsafeRuleExpression("rule expression is empty")
    if len(expr) > _MAX_EXPR_LEN:
        raise UnsafeRuleExpression(f"rule expression longer than {_MAX_EXPR_LEN} characters")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise UnsafeRuleExpression(f"rule expression is not valid: {exc.msg}") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > _MAX_NODES:
        raise UnsafeRuleExpression("rule expression is too complex")
    for node in nodes:
        if not isinstance(node, _ALLOWED_NODES):
            raise UnsafeRuleExpression(f"'{type(node).__name__}' is not allowed in a rule")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise UnsafeRuleExpression(f"name '{node.id}' is not allowed in a rule")
        if isinstance(node, ast.Constant) and not isinstance(
            node.value, (int, float, str, bool, type(None))
        ):
            raise UnsafeRuleExpression("only number, string, boolean and None literals are allowed")
    return tree


def _eval_node(node: ast.AST, ctx: Dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, ctx)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[node.id]
        if node.id not in ctx:
            raise NameError(node.id)
        return ctx[node.id]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return frozenset(_eval_node(e, ctx) for e in node.elts)
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for v in node.values:
                result = _eval_node(v, ctx)
                if not result:
                    return result
            return result
        result = False
        for v in node.values:
            result = _eval_node(v, ctx)
            if result:
                return result
        return result
    if isinstance(node, ast.UnaryOp):
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand, ctx))
    if isinstance(node, ast.BinOp):
        return _BIN_OPS[type(node.op)](_eval_node(node.left, ctx), _eval_node(node.right, ctx))
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, ctx)
        for op_node, comp in zip(node.ops, node.comparators):
            right = _eval_node(comp, ctx)
            if not _CMP_OPS[type(op_node)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval_node(node.body, ctx) if _eval_node(node.test, ctx) else _eval_node(node.orelse, ctx)
    raise UnsafeRuleExpression(f"'{type(node).__name__}' is not allowed in a rule")


def _compile_expression(expr: str) -> Callable[[Dict[str, Any]], bool]:
    """
    Compile a rule expression into a predicate over the feature dict.

    Supported variables: anything in the feature vector, plus amount_threshold,
    velocity_1h_threshold, suspicious_countries and the other thresholds added to the context.
    The grammar is deliberately small; see validate_rule_expression.
    """
    tree = validate_rule_expression(expr)

    def predicate(ctx: Dict[str, Any]) -> bool:
        return bool(_eval_node(tree, ctx))

    return predicate


async def _load_rules(
    db: AsyncSession,
    tenant_id: str | None,
) -> List[CompiledRule]:
    """
    Load enabled rules for a tenant (and global rules where tenant_id is NULL),
    compile them into predicates.
    """
    conds = [FraudRule.enabled.is_(True)]
    if tenant_id is not None:
        conds.append(
            and_(
                (FraudRule.tenant_id == tenant_id) | (FraudRule.tenant_id.is_(None)),
            )
        )
    stmt = select(FraudRule).where(and_(*conds))
    res = await db.execute(stmt)
    rules: List[CompiledRule] = []
    for r in res.scalars():
        try:
            func = _compile_expression(r.condition_expression)
        except Exception as exc:  # noqa: BLE001 - one bad rule must not stop scoring
            import logging

            logging.getLogger(__name__).error(
                "fraud_rule_rejected rule_id=%s reason=%s", r.rule_id, exc
            )
            continue
        rules.append(
            CompiledRule(
                rule_id=r.rule_id,
                weight=float(r.weight or 0.5),
                reason_code=r.reason_code,
                func=func,
            )
        )
    return rules


async def rule_score(
    db: AsyncSession,
    tenant_id: str | None,
    feature_vector: Dict[str, Any],
    amount_threshold: float = DEFAULT_AMOUNT_THRESHOLD,
    velocity_1h_threshold: int = DEFAULT_VELOCITY_1H_THRESHOLD,
    suspicious_countries: Iterable[str] | None = None,
    policy: Dict[str, Any] | None = None,
) -> Tuple[float, List[str]]:
    """
    Evaluate all configured rules against the feature vector.

    Returns:
        (rule_score 0.0–1.0, list of triggered reason strings)
    """
    rules = await _load_rules(db, tenant_id)
    reasons: List[str] = []
    score = 0.0
    policy_cfg = policy or {}
    velocity_zscore_threshold = float(
        policy_cfg.get("velocity_zscore_threshold", DEFAULT_VELOCITY_ZSCORE_THRESHOLD)
    )
    challenged_1h_threshold = int(
        policy_cfg.get("challenged_txn_1h_threshold", DEFAULT_CHALLENGED_1H_THRESHOLD)
    )

    # Backwards-compatible defaults if no DB rules exist
    if not rules:
        loc = (feature_vector.get("location_country") or "").upper() or None
        amount = float(feature_vector.get("amount", 0) or 0.0)
        is_new_device = float(feature_vector.get("is_new_device", 0) or 0.0)
        is_new_location = float(feature_vector.get("is_new_location", 0) or 0.0)
        txn_count_1h = float(feature_vector.get("txn_count_1h", 0) or 0.0)
        txn_count_1h_challenged = float(feature_vector.get("txn_count_1h_challenged", 0) or 0.0)
        txn_velocity_zscore_1h = float(feature_vector.get("txn_velocity_zscore_1h", 0) or 0.0)
        sc = frozenset(suspicious_countries or DEFAULT_SUSPICIOUS_COUNTRIES)

        # Existing heuristic rules
        if amount >= amount_threshold:
            reasons.append("Transaction amount above threshold")
            score = max(score, 0.4)

        if is_new_device and amount >= (amount_threshold * 0.2):
            reasons.append("New device + large transfer")
            score = max(score, 0.7)

        if loc and loc in sc:
            reasons.append("Transaction from high-risk country")
            score = max(score, 0.8)

        # Pragmatic velocity signal:
        # require either a baseline spike or repeated challenged attempts
        # so we do not over-trigger on small normal bursts.
        if txn_count_1h >= velocity_1h_threshold and (
            txn_velocity_zscore_1h >= velocity_zscore_threshold
            or txn_count_1h_challenged >= challenged_1h_threshold
        ):
            reasons.append("Transaction frequency spike versus recent baseline")
            score = max(score, 0.5)
        elif txn_count_1h >= velocity_1h_threshold * 1.5:
            reasons.append("Rapid transaction velocity")
            score = max(score, 0.5)

        if txn_count_1h_challenged >= challenged_1h_threshold:
            reasons.append("Multiple challenged transactions in the last hour")
            score = max(score, 0.55)

        if is_new_location and is_new_device:
            reasons.append("New device and new location")
            score = max(score, 0.6)

        # New network / fingerprint hard rules
        fp_vel_1h = float(feature_vector.get("fingerprint_velocity_1h", 0) or 0.0)
        if fp_vel_1h >= 3:
            reasons.append("Repeated identical transaction pattern (fingerprint velocity)")
            score = max(score, 0.7)

        dev_accounts_7d = float(feature_vector.get("accounts_seen_for_device_7d", 0) or 0.0)
        if dev_accounts_7d >= 5:
            reasons.append("Device seen on many accounts in 7d")
            score = max(score, 0.7)

        merchant_risk = float(feature_vector.get("merchant_risk_score", 0) or 0.0)
        if merchant_risk >= 0.7:
            reasons.append("High-risk merchant based on historical fraud")
            score = max(score, 0.6)

        return min(score, 1.0), reasons

    ctx: Dict[str, Any] = dict(feature_vector)
    ctx.setdefault("amount_threshold", amount_threshold)
    ctx.setdefault("velocity_1h_threshold", velocity_1h_threshold)
    ctx.setdefault("velocity_zscore_threshold", velocity_zscore_threshold)
    ctx.setdefault("challenged_txn_1h_threshold", challenged_1h_threshold)
    ctx.setdefault("suspicious_countries", frozenset(suspicious_countries or DEFAULT_SUSPICIOUS_COUNTRIES))

    for r in rules:
        try:
            if r.func(ctx):
                reasons.append(r.reason_code)
                score = max(score, float(r.weight or 0.0))
        except Exception:
            continue

    return min(score, 1.0), reasons
