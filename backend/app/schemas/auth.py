from marshmallow import Schema, fields, validate

# 8 is the OWASP minimum. The upper bound matters too: argon2 hashes the whole
# input, so an unbounded password field is a cheap way to burn server CPU.
PASSWORD_LENGTH = validate.Length(min=8, max=128)


class RegisterSchema(Schema):
    email = fields.Email(required=True, validate=validate.Length(max=254))
    password = fields.String(required=True, load_only=True, validate=PASSWORD_LENGTH)
    full_name = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=120))


class LoginSchema(Schema):
    email = fields.Email(required=True)
    password = fields.String(required=True, load_only=True)


class TokenSchema(Schema):
    access_token = fields.String(dump_only=True)


class UserSchema(Schema):
    """Deliberately has no password field of any kind, so a hash cannot leak."""

    id = fields.Integer(dump_only=True)
    email = fields.String(dump_only=True)
    full_name = fields.String(dump_only=True, allow_none=True)
    created_at = fields.DateTime(dump_only=True)
