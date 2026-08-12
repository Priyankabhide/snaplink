from marshmallow import Schema, ValidationError, fields, validate, validates

from app.services.codegen import is_reserved, is_valid_alias

# Destinations are limited to http/https. Anything else (javascript:, data:,
# file:) turns the redirect into an attack vector. The full SSRF screen lands in
# step 7; this is the schema-level floor.
DESTINATION_URL = fields.Url(
    required=True,
    schemes={"http", "https"},
    validate=validate.Length(max=2048),
)


class LinkCreateSchema(Schema):
    default_url = DESTINATION_URL
    title = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=200))
    # Optional custom alias. Omit it and a base62 code is generated.
    code = fields.String(load_default=None, allow_none=True)
    expires_at = fields.DateTime(load_default=None, allow_none=True)

    @validates("code")
    def _check_code(self, value: str | None, **_kwargs) -> None:
        if value is None:
            return
        if not is_valid_alias(value):
            raise ValidationError(
                "Alias must be 3-32 characters of letters, digits, hyphen or underscore."
            )
        if is_reserved(value):
            raise ValidationError("That alias is reserved.")


class LinkUpdateSchema(Schema):
    """Partial update. `code` is deliberately absent — see the module note below.

    A link's code is immutable: it may already be printed on a QR code, and the
    entire premise of the product is that the destination changes while the code
    stays put.
    """

    default_url = fields.Url(schemes={"http", "https"}, validate=validate.Length(max=2048))
    title = fields.String(allow_none=True, validate=validate.Length(max=200))
    is_active = fields.Boolean()
    expires_at = fields.DateTime(allow_none=True)


class LinkSchema(Schema):
    id = fields.Integer(dump_only=True)
    code = fields.String(dump_only=True)
    short_url = fields.String(dump_only=True)
    default_url = fields.String(dump_only=True)
    title = fields.String(dump_only=True, allow_none=True)
    is_active = fields.Boolean(dump_only=True)
    safety_status = fields.String(dump_only=True)
    expires_at = fields.DateTime(dump_only=True, allow_none=True)
    created_at = fields.DateTime(dump_only=True)
    click_count = fields.Integer(dump_only=True)


class LinkListQuerySchema(Schema):
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    per_page = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))
    q = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=100))


class LinkListSchema(Schema):
    items = fields.List(fields.Nested(LinkSchema), dump_only=True)
    total = fields.Integer(dump_only=True)
    page = fields.Integer(dump_only=True)
    per_page = fields.Integer(dump_only=True)
    pages = fields.Integer(dump_only=True)
