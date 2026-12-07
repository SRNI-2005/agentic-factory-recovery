import argparse
import json
import subprocess
from dataclasses import asdict
from pathlib import Path


def _positive_finite(value: str) -> float:
    from math import isfinite

    number = float(value)
    if not isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a finite positive number")
    return number


def _weight_args(p):
    p.add_argument("--alpha", type=float, default=None)
    p.add_argument("--beta", type=float, default=None)
    p.add_argument("--time-limit", type=int, default=None,
                   dest="time_limit")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--no-normalize", action="store_true",
                   dest="no_normalize")


def _weight_overrides(args) -> dict:
    from coe.config import get_settings

    s = get_settings()
    return {
        "alpha": args.alpha if args.alpha is not None
        else s.solver_alpha_weight,
        "beta": args.beta if args.beta is not None else s.solver_beta_weight,
        "time_limit_seconds": args.time_limit if args.time_limit is not None
        else s.solver_time_limit_seconds,
        "random_seed": args.seed if args.seed is not None
        else s.solver_random_seed,
        "num_search_workers": args.workers if args.workers is not None
        else s.solver_num_search_workers,
        "normalize_objectives": False if args.no_normalize
        else s.solver_normalize_objectives,
    }


def _instance_or_die(session, name):
    from coe.db.models.provenance import Instance

    inst = (session.query(Instance)
            .filter(Instance.name == name).one_or_none())
    if inst is None:
        raise SystemExit(f"unknown instance '{name}'")
    return inst


def _cli_message_id(instance_name: str, machine_name: str) -> str:
    import hashlib

    digest = hashlib.sha256(
        f"{instance_name}|{machine_name}".encode()).hexdigest()
    return f"cli-{digest[:8]}"


def _solve_common(session, inst, payload, *, now=None,
                  failed=()):
    from coe.solver.committer import commit_solution
    from coe.solver.engine import solve
    from coe.solver.invariants import check_solution

    solution = solve(payload)
    if solution["status"] not in ("OPTIMAL", "FEASIBLE"):
        raise SystemExit(
            f"solver returned {solution['status']} — nothing committed "
            "(UNKNOWN: increase --time-limit; INFEASIBLE: constraint/"
            "material conflict)")
    problems = check_solution(payload, solution)
    if problems:
        raise SystemExit("INVARIANT VIOLATIONS:\n"
                         + "\n".join(problems))
    version = commit_solution(session, instance_row=inst,
                              payload=payload, solution=solution,
                              failed_machine_names=failed, now=now)
    print(f"solved {inst.name}: version={version.version_number} "
          f"status={version.solver_status} makespan={version.makespan} "
          f"tardiness={version.total_tardiness} "
          f"duration={version.solve_duration_seconds}s")


def _recovery_floor(seconds: float) -> float:
    """Option A: recovery quality floor — spec §10"""
    return max(seconds, 180)


def _run_solve(args) -> None:
    from coe.db.session import session_scope

    from coe.solver.payload_builder import (
        build_payload,
        resolve_reference_clock,
    )

    w = _weight_overrides(args)
    if args.solve_cmd == "baseline":
        with session_scope() as session:
            inst = _instance_or_die(session, args.instance)
            payload = build_payload(
                session, instance_row=inst, **w,
                deterministic_time_limit=getattr(args, "deterministic_time_limit", None))
            _solve_common(session, inst, payload)
        return

    # recovery
    w["time_limit_seconds"] = _recovery_floor(w["time_limit_seconds"])
    with session_scope() as session:
        inst = _instance_or_die(session, args.instance)
        now = resolve_reference_clock(session, inst.id, args.at)
    from coe.mqtt.ingest import ingest_telemetry_event

    for m in args.failed_machine:
        created = ingest_telemetry_event({
            "message_id": _cli_message_id(args.instance, m),
            "instance_id": args.instance,
            "resource_kind": "MACHINE",
            "machine_id": m,
            "event_type": "FAILURE",
            "occurred_at": now,
            "severity": "HIGH",
            "reason": "cli-recovery-injection"})
        print(f"injected FAILURE {m} at t={now} "
              f"({'new' if created[1] else 'duplicate-suppressed'})")
    with session_scope() as session:
        inst = _instance_or_die(session, args.instance)
        payload = build_payload(session, instance_row=inst, **w,
                                schedule_type="RECOVERY", now=now,
                                failed_machine_names=tuple(
                                    args.failed_machine))
        _solve_common(session, inst, payload, now=now,
                      failed=tuple(args.failed_machine))


def _run_restore(args) -> None:
    from coe.db.models.downtime import MachineDowntimeWindow
    from coe.db.models.fjsp import Machine
    from coe.db.session import session_scope

    from coe.solver.payload_builder import resolve_reference_clock

    with session_scope() as session:
        inst = _instance_or_die(session, args.instance)
        mrow = (session.query(Machine)
                .filter(Machine.instance_id == inst.id,
                        Machine.name == args.machine).one_or_none())
        if mrow is None:
            raise SystemExit(f"unknown machine '{args.machine}'")
        now = resolve_reference_clock(session, inst.id, args.at)
        opens = (session.query(MachineDowntimeWindow)
                 .filter(MachineDowntimeWindow.instance_id == inst.id,
                         MachineDowntimeWindow.machine_id == mrow.id,
                         MachineDowntimeWindow.downtime_until.is_(None))
                 .all())
        if not opens:
            raise SystemExit(f"no open outage window for {args.machine}")
        for w in opens:
            w.downtime_until = max(w.downtime_from + 1, now)
        mrow.status = "ACTIVE"
        print(f"restored {args.machine} at t={now}")


def _run_show(args) -> None:
    from coe.db.models.fjsp import Job, Machine, Operation
    from coe.db.models.workers import Worker
    from coe.db.session import session_scope

    from coe.solver.identifier import op_id
    from coe.solver.payload_builder import _load_active_snapshot

    with session_scope() as session:
        inst = _instance_or_die(session, args.instance)
        ver, entries = _load_active_snapshot(session, inst.id)
        if ver is None:
            raise SystemExit("no active schedule")
        print(f"version={ver.version_number} type={ver.schedule_type} "
              f"status={ver.solver_status} makespan={ver.makespan} "
              f"tardiness={ver.total_tardiness}")
        mnames = dict(session.query(Machine.id, Machine.name)
                      .filter(Machine.instance_id == inst.id).all())
        wnames = dict(session.query(Worker.id, Worker.name)
                      .filter(Worker.instance_id == inst.id).all())
        ops = (session.query(Operation, Job.name)
               .join(Job, Job.id == Operation.job_id)
               .filter(Operation.instance_id == inst.id).all())
        opnames = {o.id: op_id(jname, o.sequence_number) for o, jname in ops}
        for e in sorted(entries.values(),
                        key=lambda x: (mnames[x.machine_id],
                                       x.start_time)):
            print(f"  {mnames[e.machine_id]:<6} "
                  f"W={wnames.get(e.worker_id, '-'):<6} "
                  f"{opnames[e.operation_id]:<10} "
                  f"[{e.start_time},{e.end_time}) "
                  f"proc={e.processing_time} setup={e.setup_time} "
                  f"{'FROZEN' if e.is_frozen else e.status}")


def _run_rollback(args) -> None:
    from coe.db.session import session_scope

    from coe.solver.committer import RollbackFloor, rollback_active

    with session_scope() as session:
        inst = _instance_or_die(session, args.instance)
        try:
            rolled, active = rollback_active(session, inst)
        except RollbackFloor as exc:
            raise SystemExit(str(exc))
        print(f"rolled back {rolled} -> active {active}")


def _run_recover(args, client=None) -> None:
    from coe.config import get_settings

    s = get_settings()
    if client is None:
        # §9: fail fast BEFORE the graph starts (production path only;
        # injected clients are test doubles and skip the check).
        try:
            from coe.agents.llm_client import require_llm_config

            require_llm_config(s)
        except RuntimeError as exc:
            raise SystemExit(str(exc))

    if not args.narrative and not args.narrative_file:
        raise SystemExit("recover requires --narrative or --narrative-file")
    narrative = args.narrative or Path(args.narrative_file).read_text()

    from coe.agents.graph import execute_recovery

    w = _weight_overrides(args)   # parser parity with solve; inert until needed
    outcome = execute_recovery(
        args.instance, trigger="CLI", narrative=narrative,
        reference_clock=args.at,
        evidence_message_id=getattr(args, "evidence_message_id", None),
        client=client,
        lock_wait=s.recovery_lock_wait_seconds)
    st = outcome["state"]
    sol = st.solution or {}
    print(f"recovery {args.instance}: status={outcome['status']} "
          f"solver={sol.get('status')} makespan={sol.get('makespan')} "
          f"version={st.committed_version_id} run_id={outcome['run_id']}")
    if getattr(st, "clarification_question", None):
        print(st.clarification_question)
    if outcome["status"] != "COMMITTED":
        raise SystemExit(f"recovery ended {outcome['status']}")


def _run_explain(args, client=None) -> None:
    from coe.agents.nodes.explain import explain_version

    if client is None:
        from coe.agents.llm_client import make_llm_client

        client = make_llm_client()
    prose = explain_version(args.instance, client=client)
    if prose is None:
        print("explanation unavailable (LLM failure or nothing to explain)")
        return
    print(prose)


def _corpus_provenance(corpus: Path, filename: str) -> dict:
    import hashlib

    repo = Path(__file__).resolve().parents[1]
    resolved = corpus.resolve()
    recipe_path = resolved.relative_to(repo) if resolved.is_relative_to(repo) else corpus
    return {"corpus_path": str(recipe_path),
            "cases_sha256": hashlib.sha256((corpus / filename).read_bytes()).hexdigest()}


def _run_benchmark(args, client=None) -> None:
    from coe.agents.benchmark import ScriptedFidelityClient, run_fidelity, write_report
    from coe.config import get_settings
    from coe.research.provenance import measurement_environment

    s = get_settings()
    seed = args.seed if args.seed is not None else s.default_seed
    corpus = Path(args.corpus)
    provenance = _corpus_provenance(corpus, "corpus.jsonl")
    if client is None:
        if args.client_mode == "scripted":
            client = ScriptedFidelityClient(corpus)
        else:
            from coe.agents.llm_client import make_llm_client

            client = make_llm_client()
    report = run_fidelity(corpus, client=client, prepare_cases=True,
                          solve_budget_seconds=s.solver_time_limit_seconds)
    if isinstance(client, ScriptedFidelityClient):
        provenance["scripted_fixture"] = client.fixture_id
        report["fixture_provenance"] = (
            "Scripted corpus-truth-v1 fixture using authored answers. "
            "Scores describe harness validation using supplied responses."
        )
    if not report["strategy"]["measured"]:
        report["strategy"]["non_degradation_rate"] = None
    report["provenance"] = provenance
    report["environment"] = measurement_environment("ortools", "langgraph", "sqlalchemy",
                                                     "langchain-openai", "langchain-google-genai")
    live = args.client_mode == "live"
    report["settings"] = {"client_mode": args.client_mode, "seed": seed,
                          "solve_budget_seconds": s.solver_time_limit_seconds,
                          "llm_provider": s.llm_provider if live else None,
                          "llm_model": s.llm_model if live else None,
                          "llm_temperature": s.llm_temperature if live else None,
                          "translation_accuracy": s.benchmark_translation_accuracy}
    write_report(report, Path("benchmark_report.json"))
    agg = report["translation"]["aggregate"]
    print(f"fidelity client_mode={args.client_mode} seed={seed} "
          f"pass={agg['corpus_pass_rate']:.3f} "
          f"exact={agg['exact_match_rate']:.3f} "
          f"threshold={'MET' if report['threshold_met'] else 'MISS'} "
          "-> benchmark_report.json")


def _run_e2e_benchmark(args) -> None:
    """Run the Phase 5 paired replay without importing quantum code."""
    from coe.agents.llm_client import require_llm_config
    from coe.config import get_settings
    from coe.research.cases import load_cases
    from coe.research.replay import DatabaseReplayAdapter, run_replay
    from coe.research.replay_factory import FactoryReplayAdapter, load_fidelity_corpus

    settings = get_settings()
    seed = settings.default_seed if args.seed is None else args.seed
    corpus = Path(args.corpus)
    if args.client_mode == "live":
        require_llm_config(settings)
    authored = (corpus / "manifest.json").is_file()
    solve_budget = args.solve_budget or (60 if authored else 180)
    if authored:
        if args.expected_factory_state or args.deterministic_time_limit is not None:
            raise SystemExit("factory state and deterministic time options require a factory corpus")
        cases = load_cases(corpus, split=args.split)
        adapter = DatabaseReplayAdapter(solve_budget=solve_budget)
        evidence_modes = ((False, True) if args.evidence_check == "both"
                          else (args.evidence_check == "on",))
    else:
        if args.evidence_check == "on":
            raise SystemExit("the evidence experiment requires an authored Phase 5 corpus")
        evidence_modes = (False,)
        cases = load_fidelity_corpus(corpus)
        adapter = FactoryReplayAdapter(
            solve_budget=solve_budget, expected_state=args.expected_factory_state,
            deterministic_time_limit=args.deterministic_time_limit)
    if args.case_limit is not None:
        cases = cases[:args.case_limit]
    provenance = _corpus_provenance(corpus, "cases.jsonl" if authored else "corpus.jsonl")
    provenance.update(split=args.split if authored else None, case_limit=args.case_limit,
                      solve_budget_seconds=solve_budget)
    if args.client_mode == "live":
        provenance.update(llm_provider=settings.llm_provider, llm_model=settings.llm_model,
                          llm_temperature=settings.llm_temperature)
    output = run_replay(
        cases, repeats=args.repeats, seed=seed, client_mode=args.client_mode,
        output=Path(args.output), adapter=adapter,
        evidence_modes=evidence_modes, provenance=provenance,
    )
    print(output)


def _run_clarification_benchmark(args) -> None:
    """Run the offline, machine-only Phase 5 clarification simulator."""
    from coe.research.clarification_study import (
        load_study_cases, run_clarification_study,
    )

    corpus = Path(args.corpus)
    cases = load_study_cases(corpus)
    split_cases = tuple(case for case in cases if case.split == args.split)
    if not split_cases:
        raise SystemExit(f"no clarification cases in split '{args.split}'")
    provenance = _corpus_provenance(corpus, "cases.jsonl")
    provenance["split"] = args.split
    output = run_clarification_study(
        split_cases, seed=args.seed, output=Path(args.out), provenance=provenance,
    )
    print(output)


def _run_publish(args) -> None:
    from coe.config import get_settings
    from coe.research.publish import publish

    output = args.out or get_settings().publish_output_dir
    result = publish(replay=[Path(p) for p in args.replay],
                     fidelity=Path(args.fidelity), quantum=Path(args.quantum),
                     output=Path(output),
                     clarification=Path(args.clarification) if args.clarification else None,
                     repair=Path(args.repair) if args.repair else None,
                     provenance=Path(args.provenance) if args.provenance else None)
    print(result)


def _run_quantum(args) -> None:
    """Run the opt-in local QAOA research benchmark."""
    from coe.config import get_settings

    settings = get_settings()
    if args.quantum_cmd == "solve" and args.p > settings.quantum_max_p:
        args.command_parser.error(
            f"depth {args.p} exceeds configured quantum_max_p="
            f"{settings.quantum_max_p}")

    from coe.quantum import benchmark as harness

    try:
        if args.quantum_cmd == "repair-benchmark":
            from coe.research.repair_study import run_corpus
            output = run_corpus(Path(args.corpus), seed=args.seed, output=Path(args.out))
            print(output)
            return
        if args.quantum_cmd == "benchmark":
            output = Path(args.out)
            harness.benchmark(
                Path(args.fixture), settings=settings,
                depths=tuple(range(1, settings.quantum_max_p + 1)),
                output=output)
            print(output)
            return

        prepared = harness.prepare(
            Path(args.fixture), seed=settings.quantum_seed,
            ceiling=settings.quantum_var_ceiling)
        proof = {
            "fixture_id": prepared.fixture.fixture_id,
            "fixture_sha256": prepared.fixture.sha256,
            "variable_count": len(prepared.qubo.placements),
            "reference": {
                "status": prepared.reference.status,
                "weighted_tardiness": prepared.reference.weighted_tardiness,
                "makespan": prepared.reference.makespan,
            },
        }
        if args.quantum_cmd == "calibrate":
            print(json.dumps({"proof": proof,
                              "calibration": asdict(prepared.calibration)},
                             sort_keys=True))
            return

        from coe.quantum.qaoa import run_depth

        samples = run_depth(
            prepared.qubo, prepared.calibration, depth=args.p,
            shots=settings.quantum_shots, seed=settings.quantum_seed,
            max_iter=settings.quantum_optimizer_max_iter,
            seconds=settings.quantum_time_limit_seconds)
        row = harness.score_depth(prepared, args.p, samples,
                                 shots=settings.quantum_shots)
        print(json.dumps({"proof": proof, "result": row,
                          "optimizer_status": samples.optimizer_status,
                          "timings": {"build_seconds": samples.build_seconds,
                                      "optimize_seconds": samples.optimize_seconds,
                                      "sample_seconds": samples.sample_seconds}},
                         sort_keys=True))
    except ModuleNotFoundError as exc:
        if exc.name == "qiskit" or (exc.name and exc.name.startswith(
                ("qiskit_aer", "qiskit_algorithms"))):
            raise SystemExit(
                "quantum runtime is unavailable; run `uv run --python 3.14 "
                "--group quantum ...`") from exc
        raise SystemExit(f"quantum command failed: {exc}") from exc
    except Exception as exc:
        raise SystemExit(f"quantum command failed: {exc}") from exc


def _positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _positive_depth(value: str) -> int:
    try:
        depth = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("depth must be a positive integer") from exc
    if depth < 1:
        raise argparse.ArgumentTypeError("depth must be a positive integer")
    return depth


def _run_simulate(args) -> None:
    """simulate timeline: clone (default) -> engine walk -> print feed."""
    import uuid

    from pydantic import ValidationError

    from coe.simulator.engine import walk_timeline
    from coe.simulator.timeline import TimelineError, load_timeline

    try:
        tl = load_timeline(args.file)
    except TimelineError as exc:
        raise SystemExit(f"timeline rejected: {exc}")
    except ValidationError as exc:
        # Deviation vs brief: pydantic schema violations surface as
        # ValidationError, not TimelineError — both must exit cleanly.
        err = exc.errors()[0]
        loc = ".".join(str(p) for p in err["loc"])
        raise SystemExit(f"timeline rejected: {loc}: {err['msg']}")
    if args.auto_recover is not None:
        # CLI override: None (= use the timeline's field) passes through.
        tl.auto_recover = args.auto_recover
    from coe.config import get_settings

    s = get_settings()
    speed = args.speed or f"{s.simulate_default_speed}"
    if speed != "instant":
        try:
            if int(speed) <= 0:
                raise ValueError(speed)
        except ValueError:
            raise SystemExit(
                f"invalid speed: {speed} (instant or a positive integer)")
    inst_name = args.instance or "factory_demo_01"
    # Pre-flight (order matters): unknown instance first, then the
    # narrative baseline requirement (§4.4).
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from coe.db.session import make_engine

    with Session(make_engine()) as session:
        known = session.execute(text(
            "SELECT COUNT(*) FROM instances WHERE name = :n"),
            {"n": inst_name}).scalar_one()
        if known == 0:
            raise SystemExit(f"unknown instance: {inst_name}")
        if any(ev.kind == "NARRATIVE" for ev in tl.events):
            n = session.execute(text(
                "SELECT COUNT(*) FROM schedule_versions sv "
                "JOIN instances i ON i.id = sv.instance_id "
                "WHERE i.name = :n AND sv.solver_status IN "
                "('OPTIMAL','FEASIBLE') AND sv.rolled_back = false"),
                {"n": inst_name}).scalar_one()
            if n == 0:
                raise SystemExit(
                    f"`{inst_name}` has no active schedule — run "
                    f"`uv run python -m coe.cli solve baseline --instance "
                    f"{inst_name}` first (narrative events freeze from it,"
                    " §4.4)")
    want_clone = s.simulate_clone if args.on_clone is None else args.on_clone
    if want_clone:
        from sqlalchemy.orm import Session

        from sqlalchemy.exc import NoResultFound

        from coe.db.models.provenance import Instance
        from coe.db.session import make_engine
        from coe.services.fork import ForkError, fork_instance

        with Session(make_engine()) as session:
            try:
                source = (session.query(Instance)
                          .filter(Instance.name == inst_name).one())
            except NoResultFound:
                raise SystemExit(
                    f"unknown instance: {inst_name} — source must exist "
                    "to fork")
            try:
                forked = fork_instance(
                    session, source,
                    new_name=f"sim-{tl.name}@{uuid.uuid4().hex[:8]}")
            except ForkError as exc:
                # Deviation vs brief: fork collision also exits as
                # SystemExit(str), never a traceback.
                raise SystemExit(f"fork failed: {exc}")
            session.commit()
            inst_name = forked.name
    print(f"simulating '{tl.name}' on {inst_name} at {speed}")
    if not args.llm:
        # Agentic steps run without any LLM (auto-fix: solver-only
        # re-plan) — the degraded client answers translate/strategy/
        # explain deterministically, behind the same protocol.
        from coe.agents.degraded_client import DegradedLLMClient

        factory = lambda: DegradedLLMClient()  # noqa: E731
    else:
        factory = None      # None = live provider (execute_recovery §9)
    for chunk in walk_timeline(tl, instance_name=inst_name, speed=speed,
                               llm_client_factory=factory,
                               start_index=args.from_index):
        print(f"[{chunk.get('t', '—'):>4}] {chunk}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="coe", description="COE factory recovery system")
    sub = parser.add_subparsers(dest="group", required=True)

    imp = sub.add_parser("import", help="import a raw source dataset")
    sources = imp.add_subparsers(dest="source", required=True)
    mk01 = sources.add_parser("mk01")
    mk01.add_argument("--path", default="data/raw/mk01/mk01.txt")

    hutter = sources.add_parser("hutter")
    hutter.add_argument(
        "--path", default=None, help="single instance file, e.g. .../SFJW/SFJW-01.txt"
    )
    hutter.add_argument(
        "--dir",
        default=None,
        help="import every *.txt under this dir as its own instance",
    )

    gass = sources.add_parser("gass")
    gass.add_argument("--dir", default="data/raw/gass")

    wb = sources.add_parser("workbook")
    wb.add_argument("--path", required=True)
    wb.add_argument("--name", default=None)

    sc = sub.add_parser("scenario")
    sc_sub = sc.add_subparsers(dest="scenario_cmd", required=True)
    sb = sc_sub.add_parser("build")
    sb.add_argument("--name", default="factory_demo_01")
    sb.add_argument("--seed", type=int, default=None)

    tpl = sub.add_parser("template")
    tpl_sub = tpl.add_subparsers(dest="template_cmd", required=True)
    te = tpl_sub.add_parser("export")
    te.add_argument("--instance", required=True)
    te.add_argument("--out", default="data/templates/factory_workbook.xlsx")

    db = sub.add_parser("db")
    db_sub = db.add_subparsers(dest="db_cmd", required=True)
    db_sub.add_parser("reset")   # destructive dev-only
    db_sub.add_parser("migrate")

    sv = sub.add_parser("solve")
    sv_sub = sv.add_subparsers(dest="solve_cmd", required=True)
    sb = sv_sub.add_parser("baseline")
    sb.add_argument("--instance", required=True)
    _weight_args(sb)
    sb.add_argument("--deterministic-time-limit", type=_positive_finite, default=None,
                    help="research CP-SAT work units with --workers 1 and a wall-clock guard")
    sr = sv_sub.add_parser("recovery")
    sr.add_argument("--instance", required=True)
    sr.add_argument("--failed-machine", nargs="+", required=True,
                    dest="failed_machine")
    sr.add_argument("--at", type=int, default=None)
    _weight_args(sr)

    mc = sub.add_parser("machine")
    mc_sub = mc.add_subparsers(dest="machine_cmd", required=True)
    mr = mc_sub.add_parser("restore")
    mr.add_argument("--instance", required=True)
    mr.add_argument("--machine", required=True)
    mr.add_argument("--at", type=int, default=None)

    sch = sub.add_parser("schedule")
    sch_sub = sch.add_subparsers(dest="schedule_cmd", required=True)
    shw = sch_sub.add_parser("show")
    shw.add_argument("--instance", required=True)
    rback = sch_sub.add_parser("rollback")
    rback.add_argument("--instance", required=True)

    rec = sub.add_parser("recover", help="full agentic recovery graph")
    rec.add_argument("--instance", required=True)
    rec.add_argument("--narrative", default=None)
    rec.add_argument("--narrative-file", default=None, dest="narrative_file")
    rec.add_argument("--at", type=int, default=None)
    rec.add_argument("--evidence-message-id", default=None,
                     help="link a telemetry event for this incident")
    _weight_args(rec)

    ex = sub.add_parser("explain", help="explain the active schedule version")
    ex.add_argument("--instance", required=True)

    bm = sub.add_parser("benchmark",
                        help="fidelity benchmarks over synthetic corpora")
    bm_sub = bm.add_subparsers(dest="benchmark_cmd", required=True)
    bf = bm_sub.add_parser("fidelity")
    bf.add_argument("--corpus", required=True)
    bf.add_argument("--seed", type=int, default=None)
    bf.add_argument("--client-mode", choices=("live", "scripted"), default="live",
                    help="scripted uses authored corpus answers to verify the harness")
    bc = bm_sub.add_parser("clarification",
                           help="offline simulated clarification policy comparison")
    bc.add_argument("--corpus", required=True)
    bc.add_argument("--seed", type=int, required=True)
    bc.add_argument("--out", required=True)
    bc.add_argument("--split", choices=("development", "evaluation"),
                    default="evaluation")
    from coe.config import get_settings
    be = bm_sub.add_parser("e2e")
    be.add_argument("--corpus", required=True)
    be.add_argument("--split", choices=("development", "evaluation"),
                     default="evaluation")
    be.add_argument("--repeats", type=int, default=get_settings().e2e_repeats)
    be.add_argument("--seed", type=int, default=None)
    be.add_argument("--client-mode", choices=("scripted", "live"),
                     default="scripted")
    be.add_argument("--evidence-check", choices=("off", "on", "both"),
                     default="both", help="evidence experiment for authored corpora only")
    be.add_argument("--solve-budget", type=_positive_integer, default=None,
                    help="fixed CP-SAT seconds per call (authored 60, factory 180)")
    be.add_argument("--expected-factory-state", help="verify the saved factory start SHA-256")
    be.add_argument("--deterministic-time-limit", type=_positive_finite, default=None,
                    help="factory CP-SAT work units inside the solve wall budget")
    be.add_argument("--case-limit", type=_positive_integer, default=None,
                    help="replay only this many cases in corpus order")
    be.add_argument("--output", default="recovery_replay.json")
    bp = bm_sub.add_parser("publish", help="publish saved research artifacts")
    bp.add_argument("--replay", action="append", required=True,
                    help="saved recovery_replay.json; repeat once per scope")
    bp.add_argument("--fidelity", required=True, help="saved Phase 3 benchmark_report.json")
    bp.add_argument("--quantum", required=True, help="saved Phase 4 quantum_benchmark.json")
    bp.add_argument("--clarification", default=None)
    bp.add_argument("--repair", default=None)
    bp.add_argument("--provenance", default=None,
                    help="JSON map of saved artifact SHA-256 to verified legacy producer metadata")
    bp.add_argument("--out", default=None)

    quantum = sub.add_parser("quantum", help="local quantum research benchmark")
    quantum_sub = quantum.add_subparsers(dest="quantum_cmd", required=True)
    for name in ("calibrate", "solve", "benchmark", "repair-benchmark"):
        command = quantum_sub.add_parser(name)
        if name != "repair-benchmark":
            command.add_argument("--fixture", required=True)
        command.set_defaults(command_parser=command)
    qsolve = quantum_sub.choices["solve"]
    qsolve.add_argument("--p", type=_positive_depth, required=True)
    qbenchmark = quantum_sub.choices["benchmark"]
    qbenchmark.add_argument("--out", default="quantum_benchmark.json")
    qrepair = quantum_sub.choices["repair-benchmark"]
    qrepair.add_argument("--corpus", required=True)
    qrepair.add_argument("--seed", type=int, required=True)
    qrepair.add_argument("--out", required=True)

    sim = sub.add_parser("simulate",
                         help="replay a scripted disruption day")
    sim_sub = sim.add_subparsers(dest="simulate_cmd", required=True)
    st_ = sim_sub.add_parser("timeline")
    st_.add_argument("--file", required=True)
    st_.add_argument("--speed", default=None)
    st_.add_argument("--from", dest="from_index", type=int, default=0)
    st_.add_argument("--instance", default=None)
    st_.add_argument("--on-clone", dest="on_clone", action="store_true",
                     default=None)
    st_.add_argument("--llm", action=argparse.BooleanOptionalAction,
                     default=False,
                     help="use the live LLM for agentic steps (default: "
                          "off = deterministic auto-fix, solver-only "
                          "re-plan)")
    st_.add_argument("--auto-recover",
                     dest="auto_recover",
                     action=argparse.BooleanOptionalAction,
                     default=None,
                     help="run a full recovery solve after every "
                          "structured disruption event (default: the "
                          "timeline's auto_recover field)")

    mq = sub.add_parser("mqtt")
    mq_sub = mq.add_subparsers(dest="mqtt_cmd", required=True)
    mq_sub.add_parser("listen")

    tf = mq_sub.add_parser("test-failure")
    tf.add_argument("--instance", default="factory_demo_01")
    tf.add_argument("--machine", default="M3")
    tf.add_argument("--at", type=int, default=512)

    ta = mq_sub.add_parser("test-absence")
    ta.add_argument("--instance", default="factory_demo_01")
    ta.add_argument("--worker", default="W3")
    ta.add_argument("--at", type=int, default=480)
    ta.add_argument("--duration", type=int, default=None)

    ts = mq_sub.add_parser("test-shortage")
    ts.add_argument("--instance", default="factory_demo_01")
    ts.add_argument("--sku", default="MAT-001")
    ts.add_argument("--at", type=int, default=300)

    tr = mq_sub.add_parser("test-return",
                            help="phone-back: worker is available again")
    tr.add_argument("--instance", default="factory_demo_01")
    tr.add_argument("--worker", default="W3")
    tr.add_argument("--at", type=int, default=530)

    tre = mq_sub.add_parser("test-restock",
                             help="supplier delivery arrives (telemetry only)")
    tre.add_argument("--instance", default="factory_demo_01")
    tre.add_argument("--sku", default="MAT-001")
    tre.add_argument("--at", type=int, default=300)

    dash = sub.add_parser("dashboard", help="launch the Streamlit cockpit")
    dash.add_argument("--port", type=int, default=8501)

    return parser


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    if args.group == "import":
        if args.source == "hutter":
            from coe.parsers.nouri import import_nouri

            if args.dir:
                from coe.parsers.common import SourceParseError

                for f in sorted(Path(args.dir).glob("*.txt")):
                    try:
                        print(f"{f} -> instance id={import_nouri(f)}")
                    except SourceParseError as exc:
                        print(f"{f} -> SKIPPED: {exc}")
            elif args.path:
                print(f"instance id={import_nouri(Path(args.path))}")
            else:
                raise SystemExit("hutter requires --path or --dir")

        if args.source == "mk01":
            from coe.parsers.mk01 import import_mk01

            instance_id = import_mk01(Path(args.path))
            print(f"instance id={instance_id}")

        if args.source == "gass":
            from coe.parsers.gass import import_gass

            print(f"instance id={import_gass(Path(args.dir))}")

        if args.source == "workbook":
            from coe.db.models.provenance import Instance
            from coe.db.session import session_scope
            from coe.parsers.workbook import (
                WorkbookRejected,
                apply_workbook,
            )

            data = Path(args.path).read_bytes()
            with session_scope() as session:
                parent = (session.query(Instance)
                          .filter(Instance.name == "factory_demo_01")
                          .one_or_none())
                if parent is None:
                    raise SystemExit(
                        "parent instance 'factory_demo_01' not found")
                try:
                    fork = apply_workbook(session, parent, data,
                                          new_name=args.name)
                except WorkbookRejected as exc:
                    raise SystemExit(str(exc))
                print(f"instance name={fork.name}")

    elif args.group == "template":
        if args.template_cmd == "export":
            from coe.db.session import session_scope
            from coe.parsers.workbook import export_workbook

            with session_scope() as session:
                inst = _instance_or_die(session, args.instance)
                data = export_workbook(session, inst.id)
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            print(f"exported {inst.name} -> {out}")

    elif args.group == "scenario":
        if args.scenario_cmd == "build":
            from coe.config import get_settings
            from coe.scenario.build import build_scenario

            seed = args.seed if args.seed is not None else get_settings().default_seed
            print(f"scenario id={build_scenario(args.name, seed)}")

    elif args.group == "db":
        if args.db_cmd == "reset":
            from coe.db.admin import reset_database

            reset_database()
            print("database reset")

        if args.db_cmd == "migrate":
            subprocess.run(["uv", "run", "alembic", "upgrade", "head"], check=True)
            print("migrations applied")

    elif args.group == "solve":
        _run_solve(args)

    elif args.group == "machine":
        if args.machine_cmd == "restore":
            _run_restore(args)

    elif args.group == "schedule":
        if args.schedule_cmd == "show":
            _run_show(args)
        if args.schedule_cmd == "rollback":
            _run_rollback(args)

    elif args.group == "recover":
        _run_recover(args)

    elif args.group == "explain":
        _run_explain(args)

    elif args.group == "benchmark":
        if args.benchmark_cmd == "fidelity":
            _run_benchmark(args)
        elif args.benchmark_cmd == "e2e":
            _run_e2e_benchmark(args)
        elif args.benchmark_cmd == "clarification":
            _run_clarification_benchmark(args)
        elif args.benchmark_cmd == "publish":
            _run_publish(args)

    elif args.group == "quantum":
        _run_quantum(args)

    elif args.group == "simulate":
        _run_simulate(args)

    elif args.group == "mqtt":
        if args.mqtt_cmd == "listen":
            from coe.agents.listener import run_listener

            run_listener()

        if args.mqtt_cmd == "test-failure":
            import time

            from coe.db.session import make_engine
            from coe.mqtt.edge_stub import publish_failure
            from coe.mqtt.subscriber import run_subscriber
            from sqlalchemy import text

            handle = run_subscriber()
            mid = publish_failure(args.instance, args.machine, occurred_at=args.at)
            deadline = time.time() + 5
            engine = make_engine()
            found = False
            while time.time() < deadline and not found:
                with engine.begin() as c:
                    n = c.execute(
                        text(
                            "SELECT count(*) FROM telemetry_events te "
                            "JOIN instances i ON i.id = te.instance_id "
                            "WHERE i.name = :inst AND te.message_id = :mid"
                        ),
                        {"inst": args.instance, "mid": mid},
                    ).scalar_one()
                found = n == 1
                if not found:
                    time.sleep(0.25)
            handle.stop()
            if found:
                print(f"OK: telemetry id stored once for message {mid}")
                raise SystemExit(0)
            raise SystemExit("FAIL: event did not reach telemetry_events within 5s")

        if args.mqtt_cmd == "test-absence":
            import time

            from coe.db.session import make_engine
            from coe.mqtt.edge_stub import publish_resource_event
            from coe.mqtt.subscriber import run_subscriber
            from sqlalchemy import text

            handle = run_subscriber()
            try:
                mid = publish_resource_event(
                    instance_name=args.instance, resource_kind="WORKER",
                    resource_id=args.worker, event_type="WORKER_ABSENT",
                    occurred_at=args.at, severity="MEDIUM",
                    reason="cli_proof", duration=args.duration,
                )
                deadline = time.time() + 5
                engine = make_engine()
                found = False
                while time.time() < deadline and not found:
                    with engine.begin() as c:
                        n = c.execute(text(
                            "SELECT count(*) FROM telemetry_events te "
                            "JOIN instances i ON i.id = te.instance_id "
                            "WHERE i.name = :inst AND te.message_id = :mid"),
                            {"inst": args.instance, "mid": mid}).scalar_one()
                        win = c.execute(text(
                            "SELECT count(*) FROM worker_absence_windows w "
                            "JOIN instances i ON i.id = w.instance_id "
                            "JOIN workers wk ON wk.instance_id = i.id "
                            "AND wk.name = :w WHERE i.name = :inst "
                            "AND w.absence_from <= :at AND "
                            "(w.absence_until IS NULL OR w.absence_until > :at)"),
                            {"inst": args.instance, "w": args.worker,
                             "at": args.at}).scalar_one()
                    found = n == 1 and win >= 1
                    if not found:
                        time.sleep(0.25)
                if found:
                    print(f"OK: WORKER_ABSENT stored once with absence window ({mid})")
                    raise SystemExit(0)
                raise SystemExit("FAIL: absence not fully ingested within 5s")
            finally:
                handle.stop()

        if args.mqtt_cmd == "test-shortage":
            import time

            from coe.db.session import make_engine
            from coe.mqtt.edge_stub import publish_resource_event
            from coe.mqtt.subscriber import run_subscriber
            from sqlalchemy import text

            handle = run_subscriber()
            try:
                mid = publish_resource_event(
                    instance_name=args.instance, resource_kind="MATERIAL",
                    resource_id=args.sku, event_type="MATERIAL_SHORTAGE",
                    occurred_at=args.at, severity="LOW", reason="cli_proof",
                )
                deadline = time.time() + 5
                engine = make_engine()
                found = False
                while time.time() < deadline and not found:
                    with engine.begin() as c:
                        n = c.execute(text(
                            "SELECT count(*) FROM telemetry_events te "
                            "JOIN instances i ON i.id = te.instance_id "
                            "WHERE i.name = :inst AND te.message_id = :mid "
                            "AND te.resource_kind = 'MATERIAL'"),
                            {"inst": args.instance, "mid": mid}).scalar_one()
                    found = n == 1
                    if not found:
                        time.sleep(0.25)
                if found:
                    print(f"OK: MATERIAL_SHORTAGE stored once ({mid})")
                    raise SystemExit(0)
                raise SystemExit("FAIL: shortage not ingested within 5s")
            finally:
                handle.stop()

        if args.mqtt_cmd == "test-return":
            import time

            from coe.db.session import make_engine
            from coe.mqtt.edge_stub import publish_resource_event
            from coe.mqtt.subscriber import run_subscriber
            from sqlalchemy import text

            handle = run_subscriber()
            try:
                mid = publish_resource_event(
                    instance_name=args.instance, resource_kind="WORKER",
                    resource_id=args.worker, event_type="WORKER_RETURN",
                    occurred_at=args.at, severity="LOW",
                    reason="cli_proof_return",
                )
                deadline = time.time() + 5
                engine = make_engine()
                found = False
                while time.time() < deadline and not found:
                    with engine.begin() as c:
                        n = c.execute(text(
                            "SELECT count(*) FROM telemetry_events te "
                            "JOIN instances i ON i.id = te.instance_id "
                            "WHERE i.name = :inst AND te.message_id = :mid "
                            "AND te.event_type = 'WORKER_RETURN'"),
                            {"inst": args.instance, "mid": mid}).scalar_one()
                        avail = c.execute(text(
                            "SELECT count(*) FROM workers wk "
                            "JOIN instances i ON wk.instance_id = i.id "
                            "WHERE i.name = :inst AND wk.name = :w "
                            "AND wk.status = 'AVAILABLE' AND NOT EXISTS ("
                            "SELECT 1 FROM worker_absence_windows w "
                            "WHERE w.instance_id = i.id AND w.worker_id = "
                            "wk.id AND w.absence_until IS NULL)"),
                        {"inst": args.instance, "w": args.worker}).scalar_one()
                    found = n == 1 and avail == 1
                    if not found:
                        time.sleep(0.25)
                if found:
                    print(f"OK: WORKER_RETURN stored once and no open "
                          f"absence remains ({mid})")
                    raise SystemExit(0)
                raise SystemExit("FAIL: return not fully ingested within 5s")
            finally:
                handle.stop()

        if args.mqtt_cmd == "test-restock":
            import time

            from coe.db.session import make_engine
            from coe.mqtt.edge_stub import publish_resource_event
            from coe.mqtt.subscriber import run_subscriber
            from sqlalchemy import text

            handle = run_subscriber()
            try:
                mid = publish_resource_event(
                    instance_name=args.instance, resource_kind="MATERIAL",
                    resource_id=args.sku, event_type="MATERIAL_RESTOCK",
                    occurred_at=args.at, severity="LOW",
                    reason="cli_proof_restock",
                )
                deadline = time.time() + 5
                engine = make_engine()
                found = False
                while time.time() < deadline and not found:
                    with engine.begin() as c:
                        n = c.execute(text(
                            "SELECT count(*) FROM telemetry_events te "
                            "JOIN instances i ON i.id = te.instance_id "
                            "WHERE i.name = :inst AND te.message_id = :mid "
                            "AND te.event_type = 'MATERIAL_RESTOCK'"),
                            {"inst": args.instance, "mid": mid}).scalar_one()
                    found = n == 1
                    if not found:
                        time.sleep(0.25)
                if found:
                    print(f"OK: MATERIAL_RESTOCK stored once ({mid})")
                    raise SystemExit(0)
                raise SystemExit("FAIL: restock not ingested within 5s")
            finally:
                handle.stop()

    elif args.group == "dashboard":
        import sys

        from streamlit.web import cli as stcli

        sys.argv = ["streamlit", "run", "coe/dashboard/app.py",
                    "--server.port", str(args.port),
                    "--server.address", "127.0.0.1",
                    "--server.headless", "true"]
        sys.exit(stcli.main())


if __name__ == "__main__":
    main()
