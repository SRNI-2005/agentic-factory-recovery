from docs.paper.study import audit_schedule, resolve_machine


def test_machine_resolution_combines_consistent_evidence():
    registry = {"transfer station": "M2"}
    assert resolve_machine("M2, the Transfer Station, stopped.", ["M1", "M2"],
                           registry, "M2") == ("M2", "supported")
    assert resolve_machine("Machine MC-02 stopped.", ["M1", "M2"],
                           {}, None) == ("M2", "supported")


def test_machine_resolution_defers_conflicts_and_unknown_identifiers():
    machines = ["M1", "M2"]
    registry = {"transfer station": "M2"}
    assert resolve_machine("The transfer station stopped.", machines,
                           registry, "M1") == (None, "conflicting")
    assert resolve_machine("M99 stopped.", machines, {}, "M2") == (None, "unrecognized")
    assert resolve_machine("One station stopped.", machines, {}, None) == (None, "unsupported")


def test_audit_uses_half_open_windows_and_keeps_inherited_exposure_separate():
    entries = [
        {"operation": "past", "machine": "M1", "start": 0, "end": 2, "frozen": True},
        {"operation": "frozen", "machine": "M1", "start": 2, "end": 7, "frozen": True},
        {"operation": "overlap", "machine": "M1", "start": 4, "end": 9, "frozen": False},
        {"operation": "boundary", "machine": "M1", "start": 8, "end": 9, "frozen": False},
        {"operation": "retroactive", "machine": "M2", "start": 2, "end": 5, "frozen": False},
    ]
    result = audit_schedule(entries, "M1", 3, 8, 4)
    assert result == {
        "outage_conflicts": ["overlap"],
        "preclock_starts": ["retroactive"],
        "frozen_outage_conflicts": ["frozen"],
    }
