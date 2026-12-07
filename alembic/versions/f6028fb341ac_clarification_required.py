"""Persist live clarification outcomes.

Revision ID: f6028fb341ac
Revises: 92bf9d6dc851
"""
from alembic import op

revision = "f6028fb341ac"
down_revision = "92bf9d6dc851"
branch_labels = None
depends_on = None

_STATUSES = ("'TRANSLATION_FAILED','SOLVE_INFEASIBLE','GATE_FAILED',"
             "'VERIFIER_ROLLBACK','COMMITTED','STREAMING_ERROR','RESTORATION_APPLIED'")


def _set_statuses(statuses):
    name = op.f("ck_recovery_runs_run_status")
    op.drop_constraint(name, "recovery_runs", type_="check")
    op.create_check_constraint(name, "recovery_runs", f"status IN ({statuses})")


def upgrade():
    _set_statuses(_STATUSES + ",'CLARIFICATION_REQUIRED'")


def downgrade():
    op.execute("UPDATE recovery_runs SET status = 'TRANSLATION_FAILED' "
               "WHERE status = 'CLARIFICATION_REQUIRED'")
    _set_statuses(_STATUSES)
