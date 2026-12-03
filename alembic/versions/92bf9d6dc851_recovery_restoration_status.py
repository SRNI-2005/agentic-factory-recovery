"""Record restoration-only replay runs.

Revision ID: 92bf9d6dc851
Revises: e9bf4c3baf34
"""
from alembic import op

revision = "92bf9d6dc851"
down_revision = "e9bf4c3baf34"
branch_labels = None
depends_on = None

_STATUSES = ("'TRANSLATION_FAILED','SOLVE_INFEASIBLE','GATE_FAILED',"
             "'VERIFIER_ROLLBACK','COMMITTED','STREAMING_ERROR'")


def _set_statuses(statuses):
    op.drop_constraint(op.f("ck_recovery_runs_run_status"), "recovery_runs", type_="check")
    op.create_check_constraint(op.f("ck_recovery_runs_run_status"), "recovery_runs",
                               f"status IN ({statuses})")


def upgrade():
    _set_statuses(_STATUSES + ",'RESTORATION_APPLIED'")


def downgrade():
    op.execute("UPDATE recovery_runs SET status = 'STREAMING_ERROR' "
               "WHERE status = 'RESTORATION_APPLIED'")
    _set_statuses(_STATUSES)
