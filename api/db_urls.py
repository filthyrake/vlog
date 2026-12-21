"""Select the PostgreSQL driver explicitly for synchronous SQLAlchemy paths."""


def sync_database_url(url: str) -> str:
    """Use psycopg2 for bare PostgreSQL URLs without rewriting async consumers."""
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url.removeprefix("postgresql://")
    return url
