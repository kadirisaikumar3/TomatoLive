import os
import secrets

# Configure before importing the application. No test needs a database.
os.environ.update(
    POSTGRES_HOST="127.0.0.1",
    POSTGRES_PORT="5433",
    POSTGRES_USER="test",
    POSTGRES_DB="test",
    POSTGRES_PASSWORD=secrets.token_hex(16),
)
