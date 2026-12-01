"""Unifica cabeza de develop (b3c5d7e9f1a2) con migración v4 de motor (c4d6e8f0a2b4).

Revision ID: d5e7f9a1b3c5
Revises: b3c5d7e9f1a2, c4d6e8f0a2b4
Create Date: 2026-12-01 13:25:10.000000

"""

from collections.abc import Sequence

revision: str = "d5e7f9a1b3c5"
down_revision: str | Sequence[str] | None = ("b3c5d7e9f1a2", "c4d6e8f0a2b4")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
