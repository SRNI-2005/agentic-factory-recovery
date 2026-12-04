"""Fingerprint the incumbent and physical state actually available on a factory fork."""

import hashlib
import json

from coe.db.models.downtime import MachineDowntimeWindow, WorkerAbsenceWindow
from coe.db.models.fjsp import (
    Job, JobFamily, Machine, MachineCapability, Operation, OperationMachineAlternative, SetupTime,
)
from coe.db.models.materials import Material, MaterialReceipt, OperationBom
from coe.db.models.schedule import ScheduleEntry, ScheduleVersion
from coe.db.models.workers import (
    OperationMachineWorkerTime, Worker, WorkerAvailabilityWindow, WorkerRole,
)


def active_baseline(session, instance):
    version = session.query(ScheduleVersion).filter(
        ScheduleVersion.instance_id == instance.id,
        ScheduleVersion.rolled_back.is_(False),
        ScheduleVersion.solver_status.in_(("OPTIMAL", "FEASIBLE")),
    ).order_by(ScheduleVersion.version_number.desc()).first()
    if version is None or version.schedule_type != "BASELINE":
        raise ValueError(f"{instance.name} requires an active BASELINE schedule")
    return version


def factory_state_sha256(session, instance, baseline):
    """Use natural identifiers so source and fork hash the same state."""
    def rows(model):
        return session.query(model).filter_by(instance_id=instance.id)

    machines = {r.id: r for r in rows(Machine)}
    roles = {r.id: r.role_name for r in rows(WorkerRole)}
    workers = {r.id: r for r in rows(Worker)}
    families = {r.id: r.name for r in rows(JobFamily)}
    jobs = {r.id: r for r in rows(Job)}
    operations = {r.id: r for r in rows(Operation)}
    materials = {r.id: r for r in rows(Material)}

    def machine(mid):
        return machines[mid].name

    def worker(wid):
        return workers[wid].name if wid is not None else None

    def operation(oid):
        op = operations[oid]
        return jobs[op.job_id].name, op.sequence_number

    # Record unclipped physical windows and both scheduled and suspended work.
    state = {
        "assignments": [
            (operation(r.operation_id), machine(r.machine_id), worker(r.worker_id),
             r.start_time, r.end_time, r.processing_time, r.setup_time, r.is_frozen, r.status)
            for r in rows(ScheduleEntry).filter_by(version_id=baseline.id)
        ],
        "machines": [(r.name, r.status) for r in machines.values()],
        "capabilities": [(machine(r.machine_id), r.capability_code) for r in rows(MachineCapability)],
        "worker_roles": list(roles.values()),
        "workers": [(r.name, roles.get(r.role_id), r.status) for r in workers.values()],
        "families": list(families.values()),
        "jobs": [(r.name, families.get(r.job_family_id), r.release_time, r.deadline, r.priority, r.status)
                 for r in jobs.values()],
        "operations": [(operation(r.id), roles.get(r.required_role_id), r.status)
                       for r in operations.values()],
        "machine_alternatives": [(operation(r.operation_id), machine(r.machine_id), r.processing_time)
                                 for r in rows(OperationMachineAlternative)],
        "worker_times": [
            (operation(r.operation_id), machine(r.machine_id), worker(r.worker_id), r.processing_time)
            for r in rows(OperationMachineWorkerTime)
        ],
        "setup_times": [(machine(r.machine_id), families.get(r.from_family_id),
                         families.get(r.to_family_id), r.setup_duration) for r in rows(SetupTime)],
        "machine_windows": [(machine(r.machine_id), r.downtime_from, r.downtime_until, r.reason, r.severity)
                            for r in rows(MachineDowntimeWindow)],
        "worker_availability": [(worker(r.worker_id), r.available_from, r.available_until)
                                for r in rows(WorkerAvailabilityWindow)],
        "worker_absences": [(worker(r.worker_id), r.absence_from, r.absence_until, r.reason, r.severity)
                            for r in rows(WorkerAbsenceWindow)],
        "stock": [(r.sku, r.initial_stock, r.reorder_point) for r in materials.values()],
        "bom": [(operation(r.operation_id), materials[r.material_id].sku, r.quantity_required)
                for r in rows(OperationBom)],
        "receipts": [(materials[r.material_id].sku, r.available_at, r.quantity)
                     for r in rows(MaterialReceipt)],
    }
    encoded = json.dumps({
        "schema_version": 1,
        "baseline": [baseline.payload_hash, baseline.solver_status, baseline.makespan,
                     baseline.total_tardiness, baseline.objective_value],
        "domain": {key: sorted(value, key=json.dumps) for key, value in state.items()},
    }, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()
