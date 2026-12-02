"""listings.outside_nyc: the address is outside the five boroughs, so the verdict can say so.

False by default, which the previous image (which never writes it) leaves on every row it inserts.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-01 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("listings", sa.Column("outside_nyc", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("listings", "outside_nyc")
