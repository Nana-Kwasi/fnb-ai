"""Portable column types for SQLite and PostgreSQL."""
import json
import uuid
from sqlalchemy import String, Text, JSON
from sqlalchemy import JSON as SA_JSON
from sqlalchemy.types import TypeDecorator, LargeBinary
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, INET as PG_INET, JSONB as PG_JSONB


class UuidType(TypeDecorator):
    """UUID stored as native UUID on Postgres, VARCHAR(36) elsewhere."""

    impl = String(36)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.UUID(as_uuid=True))
        return dialect.type_descriptor(String(36))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value if dialect.name == "postgresql" else str(value)
        # Allow strings; normalise to UUID first so Postgres gets a real uuid
        u = uuid.UUID(str(value))
        return u if dialect.name == "postgresql" else str(u)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


class StringArrayType(TypeDecorator):
    """Stores list[str] as TEXT[] on Postgres, JSON string elsewhere."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_ARRAY(Text))
        return dialect.type_descriptor(Text)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            # Expect a Python list for TEXT[]; pass through unchanged.
            return list(value)
        # Non-Postgres: store as JSON text.
        return json.dumps(value) if value else "[]"

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            # asyncpg returns Python lists for text[] already.
            return list(value)
        if isinstance(value, str):
            return json.loads(value) if value else []
        return value


class EmbeddingType(TypeDecorator):
    """Stores a float list (e.g. a 384-dim embedding) as JSON on SQLite and jsonb on Postgres.

    The column this maps to was created as ``jsonb`` by the migration, while this type
    declared ``impl = Text`` and bound a ``json.dumps`` *string*. Postgres will not accept a
    varchar into a jsonb column, so every insert raised DatatypeMismatchError — and nobody
    found out, because no code path had ever written a row. It surfaced the moment knowledge
    ingestion existed.

    Binding the list itself and letting the dialect's JSON handling serialise it matches the
    column on both databases.
    """
    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_JSONB())
        return dialect.type_descriptor(SA_JSON())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        # A plain list; the JSON/JSONB type serialises it. Returning a pre-dumped string here
        # would double-encode on SQLite and be rejected outright on Postgres.
        return list(value) if value else []

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        # Tolerates rows written before this was corrected, which hold a JSON string.
        if isinstance(value, str):
            return json.loads(value) if value else []
        return list(value)


class IpAddressType(TypeDecorator):
    """INET on PostgreSQL; VARCHAR(45) on SQLite (IPv6-safe)."""

    impl = String(45)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_INET())
        return dialect.type_descriptor(String(45))
