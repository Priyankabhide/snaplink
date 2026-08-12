# Non-secret Flask CLI defaults. Committed on purpose (unlike .env).
# Lets you run `flask run` / `flask db upgrade` without passing --app.
FLASK_APP=wsgi:app
