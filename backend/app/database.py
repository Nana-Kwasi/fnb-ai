from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool
from app.config import settings

_url = settings.database_url
_is_sqlite = "sqlite" in _url
# Connection pool sizing is a throughput setting, not a detail. At the previous
# pool_size=5 / max_overflow=10 the API saturated at ~100 req/s and p99 latency went from
# 46ms at one concurrent request to 805ms at fifty: requests were not slow, they were
# queueing for one of fifteen connections. Postgres here allows 100, and the scheduler and
# shadow paths take their own, so the defaults leave headroom rather than consuming it all.
# Both are env-tunable because the right number depends on the database, not on this code.
def _pool_setting(name: str, default: int) -> int:
    import os

    try:
        return max(1, int(os.getenv(name, default)))
    except (TypeError, ValueError):
        return default


_POOL_SIZE = _pool_setting("DB_POOL_SIZE", 20)
_MAX_OVERFLOW = _pool_setting("DB_MAX_OVERFLOW", 20)

_connect_args = {}
_engine_kw = dict(echo=settings.debug)
if _is_sqlite:
    _engine_kw["connect_args"] = {"check_same_thread": False}
    _engine_kw["poolclass"] = StaticPool
else:
    _engine_kw["pool_pre_ping"] = True
    _engine_kw["pool_size"] = _POOL_SIZE
    _engine_kw["max_overflow"] = _MAX_OVERFLOW
    # Do not block forever behind a saturated pool: fail fast so the caller sees an error
    # rather than a request that silently exceeds the authorisation window.
    _engine_kw["pool_timeout"] = _pool_setting("DB_POOL_TIMEOUT", 10)

engine = create_async_engine(_url, **_engine_kw)

# Reads go to a replica when one is configured. When one is not, they go to the primary —
# and then a second pool of the same size would reserve another _POOL_SIZE + _MAX_OVERFLOW
# connections on the database the write pool already covers, doubling the connection budget
# for no read-scaling benefit. Postgres allows 100 here, three of them superuser-reserved;
# two full pools plus the admin engine claimed 86 of the 97 left, starving migrations, the
# scheduler and the data-plane verifier. So share the engine unless the URLs actually differ.
_read_url = (settings.read_replica_database_url or "").strip()
if not _read_url or _read_url == _url:
    read_engine = engine
else:
    _read_is_sqlite = "sqlite" in _read_url
    _read_engine_kw = dict(echo=settings.debug)
    if _read_is_sqlite:
        _read_engine_kw["connect_args"] = {"check_same_thread": False}
        _read_engine_kw["poolclass"] = StaticPool
    else:
        _read_engine_kw["pool_pre_ping"] = True
        _read_engine_kw["pool_size"] = _POOL_SIZE
        _read_engine_kw["max_overflow"] = _MAX_OVERFLOW
        _read_engine_kw["pool_timeout"] = _pool_setting("DB_POOL_TIMEOUT", 10)
    read_engine = create_async_engine(_read_url, **_read_engine_kw)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)
AsyncReadSessionLocal = async_sessionmaker(
    read_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


def _admin_url() -> str:
    """Owner connection used by migrations and offline jobs; falls back to the app URL."""
    return (settings.admin_database_url or "").strip() or _url


# Separate engine for work that spans tenants and therefore cannot satisfy the
# row-level security predicate: schema migrations, the seeding script and fraud model
# training, which reads labelled history across the whole book. Kept distinct from
# `engine` so that request handling can never accidentally acquire an unfiltered
# connection — the API role is deliberately unable to bypass RLS.
_admin_engine_kw = dict(echo=settings.debug)
if "sqlite" in _admin_url():
    _admin_engine_kw["connect_args"] = {"check_same_thread": False}
    _admin_engine_kw["poolclass"] = StaticPool
else:
    _admin_engine_kw["pool_pre_ping"] = True
    _admin_engine_kw["pool_size"] = 2
    _admin_engine_kw["max_overflow"] = 4
admin_engine = create_async_engine(_admin_url(), **_admin_engine_kw)

AsyncAdminSessionLocal = async_sessionmaker(
    admin_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_read_db():
    async with AsyncReadSessionLocal() as session:
        yield session
