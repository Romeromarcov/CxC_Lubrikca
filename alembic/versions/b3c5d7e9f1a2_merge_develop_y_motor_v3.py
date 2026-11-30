"""Unifica cabeza de develop (e1f4a6b8c0d2) con migración v3 de main (a2b4c6d8e0f1).

Revision ID: b3c5d7e9f1a2
Revises: e1f4a6b8c0d2, a2b4c6d8e0f1
Create Date: 2026-11-30 14:33:10.000000

"""

from collections.abc import Sequence

revision: str = "b3c5d7e9f1a2"
down_revision: str | Sequence[str] | None = ("e1f4a6b8c0d2", "a2b4c6d8e0f1")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
