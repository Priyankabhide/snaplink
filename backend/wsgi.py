"""Gunicorn entrypoint: `gunicorn wsgi:app`.

Dev uses `flask run`; production never does.
"""

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=5000)
