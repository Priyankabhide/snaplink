"""Routing rules, and the "preview as" simulator."""

from datetime import UTC

from flask.views import MethodView
from flask_jwt_extended import current_user, jwt_required
from flask_smorest import Blueprint, abort
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Link, RoutingRule
from app.schemas.rule import (
    RuleCreateSchema,
    RuleOrderSchema,
    RuleSchema,
    RuleUpdateSchema,
    SimulateResultSchema,
    SimulateSchema,
)
from app.services import cache
from app.services.ownership import get_owned_link, get_owned_rule
from app.services.reorder import reorder_rules
from app.services.router import VisitorContext, resolve_destination
from app.services.safety import screen_destination

blp = Blueprint("rules", "rules", url_prefix="/api", description="Routing rules")


@blp.route("/links/<int:link_id>/rules")
class LinkRules(MethodView):
    @jwt_required()
    @blp.response(200, RuleSchema(many=True))
    @blp.alt_response(403, description="Not the owner")
    def get(self, link_id: int):
        """Rules in evaluation order — ascending priority, 1 first."""
        get_owned_link(link_id, current_user.id)

        return db.session.scalars(
            select(RoutingRule).where(RoutingRule.link_id == link_id).order_by(RoutingRule.priority)
        ).all()

    @jwt_required()
    @blp.arguments(RuleCreateSchema)
    @blp.response(201, RuleSchema)
    @blp.alt_response(403, description="Not the owner")
    def post(self, data: dict, link_id: int):
        """Append a rule at the lowest priority (evaluated last)."""
        get_owned_link(link_id, current_user.id)

        # A rule destination is a redirect target like any other, so it goes
        # through the same SSRF screen as the link's default_url.
        verdict = screen_destination(data["destination_url"])
        if not verdict.allowed:
            abort(422, message=f"Destination rejected: {verdict.reason}")

        # Lock the parent link row before reading MAX(priority). Without this,
        # two concurrent appends both read the same max and both try to insert
        # the same priority, and UNIQUE (link_id, priority) rejects one of them.
        # Same primitive the transactional reorder in step 5 uses.
        db.session.execute(select(Link.id).where(Link.id == link_id).with_for_update())

        next_priority = db.session.scalar(
            select(func.coalesce(func.max(RoutingRule.priority), 0) + 1).where(
                RoutingRule.link_id == link_id
            )
        )

        rule = RoutingRule(
            link_id=link_id,
            priority=next_priority,
            conditions=data["conditions"],
            destination_url=data["destination_url"],
            is_active=data["is_active"],
        )
        db.session.add(rule)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            abort(409, message="Rule priority collided, please retry")

        cache.invalidate_link_id(link_id)
        return rule, 201


@blp.route("/rules/<int:rule_id>")
class RuleById(MethodView):
    @jwt_required()
    @blp.arguments(RuleUpdateSchema)
    @blp.response(200, RuleSchema)
    @blp.alt_response(403, description="Not the owner")
    @blp.alt_response(404, description="No such rule")
    def patch(self, data: dict, rule_id: int):
        """Update a rule's destination, conditions or active flag, but not its priority."""
        rule = get_owned_rule(rule_id, current_user.id)

        if "destination_url" in data:
            verdict = screen_destination(data["destination_url"])
            if not verdict.allowed:
                abort(422, message=f"Destination rejected: {verdict.reason}")

        for field in ("destination_url", "conditions", "is_active"):
            if field in data:
                setattr(rule, field, data[field])

        db.session.commit()
        cache.invalidate_link_id(rule.link_id)
        return rule

    @jwt_required()
    @blp.response(204)
    @blp.alt_response(403, description="Not the owner")
    @blp.alt_response(404, description="No such rule")
    def delete(self, rule_id: int):
        """Delete a rule.

        The gap it leaves in the priority sequence is harmless: the engine sorts
        by priority and never assumes the values are contiguous.
        """
        rule = get_owned_rule(rule_id, current_user.id)
        link_id = rule.link_id
        db.session.delete(rule)
        db.session.commit()
        cache.invalidate_link_id(link_id)
        return ""


@blp.route("/links/<int:link_id>/rules/order")
class RuleOrder(MethodView):
    @jwt_required()
    @blp.arguments(RuleOrderSchema)
    @blp.response(200, RuleSchema(many=True))
    @blp.alt_response(403, description="Not the owner")
    @blp.alt_response(422, description="rule_ids is not exactly this link's rules")
    def put(self, data: dict, link_id: int):
        """Reorder a link's rules. Idempotent — send the whole list, in order.

        PUT rather than PATCH because the body is the complete desired state.
        """
        get_owned_link(link_id, current_user.id)
        return reorder_rules(link_id, data["rule_ids"])


@blp.route("/links/<int:link_id>/simulate")
class Simulate(MethodView):
    @jwt_required()
    @blp.arguments(SimulateSchema)
    @blp.response(200, SimulateResultSchema)
    @blp.alt_response(403, description="Not the owner")
    def post(self, data: dict, link_id: int):
        """Answer "which rule would win for this visitor?" without a real visit.

        Runs the same `resolve_destination` the redirect uses — a simulator that
        reimplemented the matching logic would be worse than none at all, because
        it could disagree with production and be believed.
        """
        link = get_owned_link(link_id, current_user.id)

        at = data.get("at")
        visitor = VisitorContext(
            device=data.get("device"),
            os=data.get("os"),
            country=data.get("country"),
            referrer_host=data.get("referrer_host"),
            **({"now": at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)} if at else {}),
        )

        rules = db.session.scalars(
            select(RoutingRule).where(RoutingRule.link_id == link_id).order_by(RoutingRule.priority)
        ).all()

        destination, rule_id = resolve_destination(link.default_url, rules, visitor)
        matched = next((r for r in rules if r.id == rule_id), None)

        return {
            "destination_url": destination,
            "matched_rule_id": rule_id,
            "matched": rule_id is not None,
            "matched_rule": matched,
        }
