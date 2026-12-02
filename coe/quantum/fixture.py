"""Validated, content-addressed research fixtures."""

from hashlib import sha256
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


PositiveInt = Annotated[StrictInt, Field(gt=0)]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Operation(_Frozen):
    operation_id: str = Field(min_length=1)
    alternatives: dict[str, PositiveInt]

    @model_validator(mode="after")
    def has_alternatives(self):
        if not self.alternatives:
            raise ValueError("operation alternatives cannot be empty")
        return self


class Job(_Frozen):
    job_id: str = Field(min_length=1)
    deadline: Annotated[StrictInt, Field(ge=0)]
    weight: PositiveInt
    operations: tuple[Operation, ...]

    @model_validator(mode="after")
    def has_operations(self):
        if not self.operations:
            raise ValueError("job operations cannot be empty")
        return self


class Fixture(_Frozen):
    schema_version: StrictInt
    fixture_id: str = Field(min_length=1)
    machines: tuple[str, ...]
    jobs: tuple[Job, ...]
    sha256: str = ""

    @model_validator(mode="after")
    def validate_shape(self):
        if self.schema_version != 1:
            raise ValueError(f"unsupported schema_version: {self.schema_version}")
        if len(self.machines) != 2 or any(not m for m in self.machines):
            raise ValueError("fixture requires two nonempty machine IDs")
        if len(set(self.machines)) != len(self.machines):
            raise ValueError("duplicate machine ID")
        if len(self.jobs) not in (2, 3):
            raise ValueError("fixture requires two or three jobs")
        job_ids = [job.job_id for job in self.jobs]
        if len(set(job_ids)) != len(job_ids):
            raise ValueError("duplicate job ID")
        op_ids = [op.operation_id for job in self.jobs for op in job.operations]
        if len(set(op_ids)) != len(op_ids):
            raise ValueError("duplicate operation ID")
        known = set(self.machines)
        for job in self.jobs:
            for op in job.operations:
                unknown = set(op.alternatives) - known
                if unknown:
                    raise ValueError(f"unknown machine: {min(unknown)}")
        return self


def load_fixture(path: Path) -> Fixture:
    raw = Path(path).read_bytes()
    fixture = Fixture.model_validate_json(raw)
    if fixture.schema_version != 1:
        raise ValueError(f"unsupported schema_version: {fixture.schema_version}")
    return fixture.model_copy(update={"sha256": sha256(raw).hexdigest()})
