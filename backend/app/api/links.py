"""Links CRUD. Every route resolves the link through the ownership guard."""

import math

from flask import current_app
from flask.views import MethodView
from flask_jwt_extended import current_user, jwt_required
from flask_smorest import Blueprint, abort
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Click, Link
from app.schemas.link import (
    LinkCreateSchema,
    LinkListQuerySchema,
    LinkListSchema,
    LinkSchema,
    LinkUpdateSchema,
)
from app.services import cache
from app.services.codegen import MAX_CODE_ATTEMPTS, generate_code
from app.services.ownership import get_owned_link

blp = Blueprint("links", "links", url_prefix="/api/links", description="Short links")


def _short_url(code: str) -> str:
    return f"{current_app.config['SHORT_DOMAIN'].rstrip('/')}/{code}"


def _serialize(link: Link, click_count: int = 0) -> dict:
    return {
        "id": link.id,
        "code": link.code,
        "short_url": _short_url(link.code),
        "default_url": link.default_url,
        "title": link.title,
        "is_active": link.is_active,
        "safety_status": link.safety_status,
        "expires_at": link.expires_at,
        "created_at": link.created_at,
        "click_count": click_count,
    }


def _click_count(link_id: int) -> int:
    return db.session.scalar(select(func.count(Click.id)).where(Click.link_id == link_id)) or 0


@blp.route("")
class Links(MethodView):
    @jwt_required()
    @blp.arguments(LinkListQuerySchema, location="query")
    @blp.response(200, LinkListSchema)
    def get(self, args: dict):
        """List the caller's links, newest first, with click counts."""
        # Counted with a correlated subquery rather than a column_property on the
        # model: a column_property would attach this count to *every* Link query,
        # including the redirect hot path, which has a latency budget.
        click_count = (
            select(func.count(Click.id))
            .where(Click.link_id == Link.id)
            .correlate(Link)
            .scalar_subquery()
        )

        stmt = select(Link, click_count.label("click_count")).where(
            Link.owner_id == current_user.id
        )

        if args.get("q"):
            pattern = f"%{args['q']}%"
            stmt = stmt.where(or_(Link.code.ilike(pattern), Link.title.ilike(pattern)))

        total = db.session.scalar(select(func.count()).select_from(stmt.subquery()))

        page, per_page = args["page"], args["per_page"]
        rows = db.session.execute(
            stmt.order_by(Link.created_at.desc(), Link.id.desc())
            .limit(per_page)
            .offset((page - 1) * per_page)
        ).all()

        return {
            "items": [_serialize(link, count) for link, count in rows],
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": math.ceil(total / per_page) if total else 0,
        }

    @jwt_required()
    @blp.arguments(LinkCreateSchema)
    @blp.response(201, LinkSchema)
    @blp.alt_response(409, description="Requested alias is already taken")
    def post(self, data: dict):
        """Create a short link, with a generated base62 code or a custom alias."""
        requested = data.get("code")

        # Insert-and-retry rather than check-then-insert: the unique index on
        # links.code is the only race-free authority on availability.
        for _ in range(MAX_CODE_ATTEMPTS):
            link = Link(
                code=requested or generate_code(),
                owner_id=current_user.id,
                default_url=data["default_url"],
                title=data.get("title"),
                expires_at=data.get("expires_at"),
            )
            db.session.add(link)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                if requested:
                    abort(409, message="That alias is already taken")
                continue  # generated code collided, try another

            # A brand new code cannot be cached yet, but invalidating is cheap and
            # keeps 'every write invalidates' true with no exceptions to remember.
            cache.invalidate(link.code)
            return _serialize(link), 201

        abort(503, message="Could not allocate a unique code, please retry")


@blp.route("/<int:link_id>")
class LinkById(MethodView):
    @jwt_required()
    @blp.response(200, LinkSchema)
    @blp.alt_response(403, description="Not the owner")
    @blp.alt_response(404, description="No such link")
    def get(self, link_id: int):
        link = get_owned_link(link_id, current_user.id)
        return _serialize(link, _click_count(link.id))

    @jwt_required()
    @blp.arguments(LinkUpdateSchema)
    @blp.response(200, LinkSchema)
    @blp.alt_response(403, description="Not the owner")
    @blp.alt_response(404, description="No such link")
    def patch(self, data: dict, link_id: int):
        """Update title, destination, active flag or expiry. The code is immutable."""
        link = get_owned_link(link_id, current_user.id)

        for field in ("default_url", "title", "is_active", "expires_at"):
            if field in data:
                setattr(link, field, data[field])

        if "default_url" in data:
            # A changed destination has not been screened yet. Step 7 rescans it.
            link.safety_status = "pending"

        db.session.commit()
        cache.invalidate(link.code)
        return _serialize(link, _click_count(link.id))

    @jwt_required()
    @blp.response(204)
    @blp.alt_response(403, description="Not the owner")
    @blp.alt_response(404, description="No such link")
    def delete(self, link_id: int):
        link = get_owned_link(link_id, current_user.id)
        code = link.code
        db.session.delete(link)
        db.session.commit()
        cache.invalidate(code)
        return ""
