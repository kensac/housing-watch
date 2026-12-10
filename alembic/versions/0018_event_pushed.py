"""events.pushed: when notify.push looked at the event, so a phone push goes out once.

Null on every existing row; push only reads events the digest has not marked read, so history is never pushed.
The previous image never reads or writes it.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-10 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("events", sa.Column("pushed", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("events", "pushed")
