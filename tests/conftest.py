import os
import secrets

# The default application engine never needs real credentials. Integration
# fixtures inject a dedicated connection inside a rollback-only schema.
os.environ.update(
    POSTGRES_HOST="127.0.0.1",
    POSTGRES_PORT="5433",
    POSTGRES_USER="test",
    POSTGRES_DB="test",
    POSTGRES_PASSWORD=secrets.token_hex(16),
    JWT_SECRET_KEY=secrets.token_hex(32),
    ENABLE_EVAL_ENDPOINTS="false",
    JWT_ISSUER="tomatolive",
    JWT_AUDIENCE="tomatolive-api",
    JWT_ACCESS_TTL_SECONDS="86400",
)
