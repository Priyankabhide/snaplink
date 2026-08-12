"""Owner-only access checks.

Every link and rule route goes through here. Authorisation is enforced
server-side on the object being touched, never inferred from the fact that the
caller has a valid token — a token proves who you are, not what you may touch.

These return **403 for someone else's object, not 404.** That is a deliberate
choice: 404-for-unauthorised hides existence, but it also makes a genuine
"wrong id" bug indistinguishable from a permissions bug in the logs. The ids
here are unguessable primary keys behind auth, so the enumeration risk that
usually motivates 404 does not apply.
"""

from flask_smorest import abort

from app.extensions import db
from app.models import Link, RoutingRule


def get_owned_link(link_id: int, user_id: int) -> Link:
    link = db.session.get(Link, link_id)
    if link is None:
        abort(404, message="Link not found")
    if link.owner_id != user_id:
        abort(403, message="You do not have access to this link")
    return link


def get_owned_rule(rule_id: int, user_id: int) -> RoutingRule:
    """A rule is owned transitively, through its parent link."""
    rule = db.session.get(RoutingRule, rule_id)
    if rule is None:
        abort(404, message="Rule not found")
    if rule.link.owner_id != user_id:
        abort(403, message="You do not have access to this rule")
    return rule
