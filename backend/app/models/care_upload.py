"""Files a customer attached to a support conversation, stored in the database.

Cloudinary is the store when it is configured. Without credentials `upload_bytes` returns
None and `POST /care/uploads` answered 503, so the feature was unusable on any machine
without production keys — every developer machine and every demo. This table is the fallback
for exactly that case; whenever Cloudinary is configured it wins and nothing is written here.

Holding binary in Postgres is a deliberate trade, not an oversight. It is right here because
uploads are capped at a few megabytes, the row is tenant-scoped like every other piece of
customer data, and keeping the bytes in the same database means a local restore brings the
attachments with it. It would be the wrong choice at volume — large objects bloat backups and
inflate replication — which is why object storage remains the production path.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType


class CareUpload(Base):
    __tablename__ = "care_uploads"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
    )
    # The bank's own customer reference, matching the end-user token. Kept as the external id
    # rather than a FK so an upload is still attributable if the customer row is later purged
    # by the GDPR deletion path.
    customer_external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # Which conversation it belongs to, when the client supplied one.
    session_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Lets a duplicate upload be recognised, and gives an auditor something to match against
    # without reading the file.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    __table_args__ = (
        Index("idx_care_uploads_tenant_customer", "tenant_id", "customer_external_id"),
        Index("idx_care_uploads_session", "tenant_id", "session_id"),
    )
