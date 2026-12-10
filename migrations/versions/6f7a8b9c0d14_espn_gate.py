"""espn_gate

One gate in front of every request CourtLens sends ESPN (services/espn_gate.py). ESPN's edge
refused the VPS from 2026-12-02, three days after a crawler made the Live API fetch about 2,100
dates in a day. `espn_gate` holds each ESPN host's pause after a refusal, shared by the API, the
jobs and the seal service; `espn_request_counts` counts requests by hour, host and kind, for the
budget on new reads a visitor sets off and for job health. Operational state, not evidence:
rows are updated in place and hour counts older than eight days are deleted.

Revision ID: 6f7a8b9c0d14
Revises: 5e6f7a8b9c03
Create Date: 2026-12-10 06:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6f7a8b9c0d14"
down_revision: str | None = "5e6f7a8b9c03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "espn_gate",
        sa.Column("host", sa.String(80), primary_key=True),
        sa.Column("paused_until", sa.DateTime(timezone=True)),
        sa.Column("refused_since", sa.DateTime(timezone=True)),
        sa.Column("refusals", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_status", sa.Integer()),
        sa.Column("last_refused_at", sa.DateTime(timezone=True)),
        sa.Column("last_answered_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "espn_request_counts",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("host", sa.String(80), primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_table("espn_request_counts")
    op.drop_table("espn_gate")
