from datetime import UTC, datetime

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC timestamp, matching Prisma's TIMESTAMP(3) columns.

    Truncated to milliseconds: the database rounds microseconds, so an untruncated value
    returned right after saving could differ by 1 ms from what is read back later (HU-AD-08).
    """
    ahora = datetime.now(UTC)
    return ahora.replace(tzinfo=None, microsecond=ahora.microsecond // 1000 * 1000)
