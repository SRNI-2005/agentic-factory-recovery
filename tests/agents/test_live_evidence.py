import pytest

from coe.agents.evidence import EvidenceHold, bind_report


VALID_IDS = {"machines": ["M1", "M2"], "workers": ["W1"], "materials": ["MAT-001"]}


@pytest.mark.parametrize(("text", "kind", "name"), [
    ("M2 is down", "MACHINE", "M2"),
    ("W1 is absent", "WORKER", "W1"),
    ("MAT-001 is empty", "MATERIAL", "MAT-001"),
])
def test_explicit_report_can_bind_without_telemetry(text, kind, name):
    assert bind_report(text, VALID_IDS) == (kind, name)


def test_alias_binds_a_resource_before_translation():
    assert bind_report("The birch workstation failed.", VALID_IDS,
                       aliases={"birch workstation": ("MACHINE", "M1")}) == ("MACHINE", "M1")


def test_linked_telemetry_can_identify_an_unnamed_resource():
    assert bind_report("A workstation stopped.", VALID_IDS,
                       linked=("MACHINE", "M1")) == ("MACHINE", "M1")


def test_conflicting_evidence_and_unsupported_names_require_clarification():
    with pytest.raises(EvidenceHold, match="M1.*M2"):
        bind_report("M2 is down", VALID_IDS, linked=("MACHINE", "M1"))
    with pytest.raises(EvidenceHold, match="resource ID"):
        bind_report("A workstation stopped.", VALID_IDS)
