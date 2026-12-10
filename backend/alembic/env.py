import app.keys.models  # noqa: F401  (registers the tables on Base.metadata)
import app.usage.models  # noqa: F401
from alembic import context
from app.config import db_path, load_env
from app.db import Base, make_engine

config = context.config
# The seed passes its resolved path; the CLI falls back to the same `.env` resolver.
engine = make_engine(config.attributes.get("db_path") or db_path(load_env()))
try:
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=Base.metadata, render_as_batch=True
        )
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
