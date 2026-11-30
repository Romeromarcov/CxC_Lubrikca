"""Unifica cabeza de develop (d0f3a5b7c9e1) con migración v2 de main (f1a3b5c7d9e2).

Revision ID: e1f4a6b8c0d2
Revises: d0f3a5b7c9e1, f1a3b5c7d9e2
Create Date: 2026-11-30 11:26:00.000000

"""

from collections.abc import Sequence

revision: str = "e1f4a6b8c0d2"
down_revision: str | Sequence[str] | None = ("d0f3a5b7c9e1", "f1a3b5c7d9e2")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
