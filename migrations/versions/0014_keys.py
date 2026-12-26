"""Preserve existing scopes and attach new restrictions to individual keys."""

import sqlalchemy as sa
from alembic import op

revision = "0014_keys"
down_revision = "0013_credentials"


def upgrade() -> None:
    op.execute("""ALTER TABLE config.api_keys
        ADD prefix text,
        ADD scopes text[] NOT NULL DEFAULT ARRAY['inference','usage','requests']
          CHECK(cardinality(scopes)>0 AND scopes <@ ARRAY['inference','usage','requests']),
        ADD model_limit text[] CHECK(cardinality(model_limit)>0),
        ADD last_used_at timestamptz,
        ADD max_requests bigint CHECK(max_requests>0),
        ADD requests_used bigint NOT NULL DEFAULT 0 CHECK(requests_used>=0),
        ADD quota_root uuid REFERENCES config.api_keys(public_id),
        ADD rotated_at timestamptz""")
    op.execute(
        "CREATE INDEX key_app_created ON config.api_keys(application_id,created_at DESC) WHERE NOT temporary"
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT FROM config.api_keys WHERE prefix IS NOT NULL OR rotated_at IS NOT NULL)"
        )
    ):
        raise RuntimeError("Downgrade would remove key restrictions")
    op.execute("DROP INDEX config.key_app_created")
    op.execute("""ALTER TABLE config.api_keys DROP prefix,DROP scopes,DROP model_limit,DROP last_used_at,
        DROP max_requests,DROP requests_used,DROP quota_root,DROP rotated_at""")
