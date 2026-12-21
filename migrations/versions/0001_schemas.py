"""Create domain namespaces. Refuse to remove a nonempty namespace."""

from alembic import op
from sqlalchemy.schema import CreateSchema, DropSchema

revision = "0001_schemas"
down_revision = None
schemas = ("config", "operational", "evaluation")


def upgrade() -> None:
    for schema in schemas:
        op.execute(CreateSchema(schema))


def downgrade() -> None:
    for schema in reversed(schemas):
        op.execute(DropSchema(schema))
