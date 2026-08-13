from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from marshmallow import Schema, ValidationError, fields, validate, validates

from app.services.router import (
    ALLOWED_KEYS,
    DEVICE_VALUES,
    MEMBERSHIP_KEYS,
    OS_VALUES,
)

DESTINATION = fields.Url(
    required=True,
    schemes={"http", "https"},
    validate=validate.Length(max=2048),
)

_VALUE_SETS = {"device": DEVICE_VALUES, "os": OS_VALUES}


def validate_conditions(conditions: dict) -> None:
    """Reject anything the engine would silently fail to match.

    The engine fails closed on unknown keys, which is safe but invisible: the rule
    would just never fire. Validating here turns that into a 422 at write time,
    when the user can still fix it.
    """
    if not isinstance(conditions, dict):
        raise ValidationError("Conditions must be an object.")

    unknown = set(conditions) - ALLOWED_KEYS
    if unknown:
        raise ValidationError(
            f"Unknown condition keys: {', '.join(sorted(unknown))}. "
            f"Allowed: {', '.join(sorted(ALLOWED_KEYS))}."
        )

    for key in MEMBERSHIP_KEYS & set(conditions):
        values = conditions[key]
        if not isinstance(values, list) or not values:
            raise ValidationError(f"'{key}' must be a non-empty list.")
        if not all(isinstance(item, str) and item.strip() for item in values):
            raise ValidationError(f"'{key}' must contain non-empty strings.")

        allowed = _VALUE_SETS.get(key)
        if allowed is not None:
            invalid = {v for v in values if v.strip().casefold() not in allowed}
            if invalid:
                raise ValidationError(
                    f"Invalid {key} values: {', '.join(sorted(invalid))}. "
                    f"Allowed: {', '.join(sorted(allowed))}."
                )

        if key == "country":
            bad = {v for v in values if len(v.strip()) != 2 or not v.strip().isalpha()}
            if bad:
                raise ValidationError(
                    f"Country must be ISO-3166 alpha-2. Invalid: {', '.join(sorted(bad))}."
                )

    if "tz" in conditions:
        if "hours" not in conditions:
            # Without `hours` a timezone does nothing, so accepting it would create
            # a rule that looks time-aware and is not.
            raise ValidationError("'tz' is only meaningful together with 'hours'.")
        try:
            ZoneInfo(str(conditions["tz"]))
        except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
            raise ValidationError("'tz' must be a valid IANA timezone name.") from exc

    if "hours" in conditions:
        hours = conditions["hours"]
        if not isinstance(hours, list) or len(hours) != 2:
            raise ValidationError("'hours' must be a list of exactly two integers, [start, end].")
        if not all(isinstance(h, int) and not isinstance(h, bool) for h in hours):
            raise ValidationError("'hours' values must be integers.")
        if not all(0 <= h <= 23 for h in hours):
            raise ValidationError("'hours' values must be between 0 and 23.")


class ConditionsField(fields.Dict):
    def _deserialize(self, value, attr, data, **kwargs):
        result = super()._deserialize(value, attr, data, **kwargs)
        validate_conditions(result)
        return result


class RuleCreateSchema(Schema):
    destination_url = DESTINATION
    # Defaults to {} — a catch-all, which is a legitimate rule at lowest priority.
    conditions = ConditionsField(load_default=dict)
    is_active = fields.Boolean(load_default=True)


class RuleUpdateSchema(Schema):
    """Partial update. `priority` is absent on purpose.

    Reordering is a transactional, whole-list operation because of
    UNIQUE (link_id, priority) — it gets its own endpoint in step 5 rather than
    being smuggled in through a per-rule PATCH.
    """

    destination_url = fields.Url(schemes={"http", "https"}, validate=validate.Length(max=2048))
    conditions = ConditionsField()
    is_active = fields.Boolean()


class RuleSchema(Schema):
    id = fields.Integer(dump_only=True)
    link_id = fields.Integer(dump_only=True)
    priority = fields.Integer(dump_only=True)
    conditions = fields.Dict(dump_only=True)
    destination_url = fields.String(dump_only=True)
    is_active = fields.Boolean(dump_only=True)


class RuleOrderSchema(Schema):
    """The complete, ordered list of a link's rule ids.

    Whole-list rather than "move rule X to position 3": the client already knows
    the order it wants after a drag, and sending it entire makes the request
    idempotent and removes any ambiguity about what happens to the other rules.
    """

    rule_ids = fields.List(
        fields.Integer(), required=True, validate=validate.Length(min=1, max=200)
    )


class SimulateSchema(Schema):
    """A hypothetical visitor for the "preview as" panel."""

    device = fields.String(load_default=None, allow_none=True)
    os = fields.String(load_default=None, allow_none=True)
    country = fields.String(load_default=None, allow_none=True)
    referrer_host = fields.String(load_default=None, allow_none=True)
    at = fields.DateTime(load_default=None, allow_none=True)

    @validates("device")
    def _check_device(self, value: str | None, **_kwargs) -> None:
        if value is not None and value.strip().casefold() not in DEVICE_VALUES:
            raise ValidationError(f"Allowed: {', '.join(sorted(DEVICE_VALUES))}.")

    @validates("os")
    def _check_os(self, value: str | None, **_kwargs) -> None:
        if value is not None and value.strip().casefold() not in OS_VALUES:
            raise ValidationError(f"Allowed: {', '.join(sorted(OS_VALUES))}.")


class SimulateResultSchema(Schema):
    destination_url = fields.String(dump_only=True)
    # None means no rule matched and the default URL wins — the same thing a
    # click row records as "default".
    matched_rule_id = fields.Integer(dump_only=True, allow_none=True)
    matched = fields.Boolean(dump_only=True)
    matched_rule = fields.Nested(RuleSchema, dump_only=True, allow_none=True)
