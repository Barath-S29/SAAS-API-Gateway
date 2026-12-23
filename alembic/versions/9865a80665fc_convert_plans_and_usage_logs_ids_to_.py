"""convert plans and usage_logs ids to identity

Revision ID: 9865a80665fc
Revises: 046a59383fd2
Create Date: 2026-12-05 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '9865a80665fc'
down_revision: Union[str, None] = '046a59383fd2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (table, type of the old SERIAL sequence). The initial schema created these
# columns as SMALLSERIAL / BIGSERIAL; the design called for identity columns.
TABLES = [("plans", "smallint"), ("usage_logs", "bigint")]


def upgrade() -> None:
    for table, _ in TABLES:
        seq = f"{table}_id_seq"
        # Remove the SERIAL machinery first: the default expression, then its
        # owned sequence, so the name is free for the identity sequence.
        op.execute(f"ALTER TABLE {table} ALTER COLUMN id DROP DEFAULT")
        op.execute(f"DROP SEQUENCE {seq}")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY")
        # The new sequence starts at 1, which would collide with existing rows
        # (the seeded plans). Continue after the current maximum instead.
        # Set the sequence TO the max with is_called=true, rather than to max+1:
        # max+1 can fall outside a smallint sequence's range (max id 32767) and
        # make setval fail, while this form lets the sequence itself report
        # exhaustion on the next insert. An empty table starts at 1.
        op.execute(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
            f"COALESCE((SELECT max(id) FROM {table}), 1), "
            f"(SELECT max(id) FROM {table}) IS NOT NULL)"
        )


def downgrade() -> None:
    # DROP IDENTITY raises an error if the column is not an identity column,
    # so a rollback from an unexpected state fails loudly. No data is touched.
    for table, seq_type in TABLES:
        seq = f"{table}_id_seq"
        op.execute(f"ALTER TABLE {table} ALTER COLUMN id DROP IDENTITY")
        op.execute(f"CREATE SEQUENCE {seq} AS {seq_type} OWNED BY {table}.id")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN id SET DEFAULT nextval('{seq}')")
        op.execute(
            f"SELECT setval('{seq}', COALESCE((SELECT max(id) FROM {table}), 1), "
            f"(SELECT max(id) FROM {table}) IS NOT NULL)"
        )
