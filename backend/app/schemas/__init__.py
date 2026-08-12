"""Marshmallow request/response schemas.

These do double duty: they validate input and they generate the OpenAPI spec
that `npm run gen:api` turns into the frontend's TypeScript types. A field
renamed here changes the frontend's types on the next generation, which is the
point — the contract cannot drift silently.
"""
