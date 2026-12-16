import pytest
from pydantic import ValidationError

from raf import authz
from raf.policy import policy_violations
from raf.sap.base import RoleContent, Su24Proposal
from raf.spec import AuthCheck, ChangeSpec

from .conftest import assign_spec, t01_spec


def test_spec_normalizes_and_hash_is_stable():
    a = t01_spec("1")
    b = ChangeSpec.model_validate({
        **a.model_dump(mode="json"),
        "role": "z_raf_ap_clerk",
        "authorization": {"object": "f_bkpf_buk", "fields": {"actvt": ["03", "01", "02", "01"], "bukrs": ["1710"]}},
    })
    assert b.role == "Z_RAF_AP_CLERK"
    assert b.authorization.fields == {"ACTVT": ["01", "02", "03"], "BUKRS": ["1710"]}
    assert a.hash() == b.hash()
    c = a.model_copy(update={"reason": "something else"})
    assert c.hash() != a.hash()


@pytest.mark.parametrize("patch", [
    {"type": "delete_role"},
    {"type": "assign_role_to_user", "user": None},
    {"type": "add_tcode_to_role"},  # has authorization, no tcode
    {"extra_field": 1},
    {"ticket_id": "1; DROP"},
    {"role": "Z RAF"},
])
def test_spec_rejects_bad_shapes(patch):
    data = {**t01_spec("1").model_dump(mode="json"), **patch}
    with pytest.raises(ValidationError):
        ChangeSpec.model_validate(data)


def test_policy_deny_list(settings):
    assert policy_violations(t01_spec("1"), settings) == []
    assert any("SAP_ALL" in v for v in policy_violations(assign_spec("1", role="SAP_ALL"), settings))
    assert any("namespace" in v for v in policy_violations(assign_spec("1", role="SAP_BR_AP_ACCOUNTANT"), settings))

    wild = t01_spec("1").model_dump(mode="json")
    wild["authorization"] = {"object": "S_TABU_DIS", "fields": {"DICBERCLS": ["*"], "ACTVT": ["03"]}}
    assert any("critical object" in v for v in policy_violations(ChangeSpec.model_validate(wild), settings))

    wild["authorization"] = {"object": "S_USER_GRP", "fields": {"CLASS": ["SUP*"], "ACTVT": ["02"]}}
    assert any("critical object" in v for v in policy_violations(ChangeSpec.model_validate(wild), settings))

    tc = {**t01_spec("1").model_dump(mode="json"), "type": "add_tcode_to_role", "tcode": "SE16N"}
    tc.pop("authorization")
    assert any("deny list" in v for v in policy_violations(ChangeSpec.model_validate(tc), settings))

    no_neg = t01_spec("1").model_dump(mode="json")
    no_neg["tests"]["must_fail"] = []
    assert any("must_fail" in v for v in policy_violations(ChangeSpec.model_validate(no_neg), settings))


def test_authz_matching_and_su24_merge():
    role = RoleContent(role="Z_R", tcodes=["FB03"], org_levels={"BUKRS": ["1010"]},
                       authorizations=[{"object": "F_BKPF_BUK", "fields": {"BUKRS": ["10*"], "ACTVT": ["03"]}}])
    assert authz.roles_grant([role], AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1010", "ACTVT": "03"}))
    assert not authz.roles_grant([role], AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1710", "ACTVT": "03"}))
    assert authz.roles_grant([role], AuthCheck(object="S_TCODE", fields={"TCD": "FB03"}))
    after = authz.apply_tcode(role, "MIR4", [Su24Proposal(object="M_RECH_BUK", fields={"BUKRS": ["$BUKRS"], "ACTVT": ["03"]})], "t")
    assert "MIR4" in after.tcodes
    assert authz.roles_grant([after], AuthCheck(object="M_RECH_BUK", fields={"BUKRS": "1010", "ACTVT": "03"}))
    assert not authz.roles_grant([after], AuthCheck(object="M_RECH_BUK", fields={"BUKRS": "1710", "ACTVT": "03"}))
    assert authz.role_diff(role, after)["tcodes_added"] == ["MIR4"]


def test_any_customer_role_by_default_never_sap_roles():
    from raf.config import Settings
    s = Settings()
    assert s.role_prefixes == ("Z", "Y")
    assert not any("namespace" in v for v in policy_violations(assign_spec("1", role="ZFI_AP_CLERK"), s))
    assert not any("namespace" in v for v in policy_violations(assign_spec("1", role="Y_HR_VIEW"), s))
    assert any("namespace" in v for v in policy_violations(assign_spec("1", role="SAP_BR_AP_ACCOUNTANT"), s))
    narrow = Settings(role_namespace="Z_FI_")
    assert any("namespace" in v for v in policy_violations(assign_spec("1", role="Z_HR_VIEW"), narrow))
    for bad in ("SAP_", "S", "Z,SAP_"):
        with pytest.raises(ValueError, match="namespace"):
            Settings(role_namespace=bad)
