"""Role checks. No database needed. The checks are not wired to any endpoint yet."""

import uuid

import pytest

from loidis_service.access import ALL_PERMISSIONS, PermissionDenied, User, can, require


def user(role, **kw):
    return User(id=uuid.uuid4(), role=role, **kw)


COORDINATOR_ONLY = {"read_personal", "write_settings", "import_bookings", "run_engine", "export_data"}


def test_coordinator_plans_but_never_touches_safeguarding_or_users():
    u = user("coordinator")
    for p in COORDINATOR_ONLY:
        require(u, p)
    for p in ("read_safeguarding", "write_safeguarding", "manage_users"):
        with pytest.raises(PermissionDenied) as e:
            require(u, p)
        assert e.value.status == 403


def test_manager_can_do_everything_a_coordinator_can_and_more():
    u = user("manager")
    for p in ALL_PERMISSIONS:
        require(u, p)


def test_admin_has_no_personal_data_access_by_default():
    u = user("admin")
    require(u, "manage_users")
    for p in ALL_PERMISSIONS - {"manage_users"}:
        assert not can(u, p), p


def test_admin_support_grant_adds_personal_read_only_never_safeguarding():
    u = user("admin", support_grant=True)
    require(u, "read_personal")
    for p in ("read_safeguarding", "write_safeguarding", "write_settings", "run_engine"):
        assert not can(u, p), p


def test_support_grant_means_nothing_for_other_roles():
    assert not can(user("coordinator", support_grant=True), "read_safeguarding")


def test_inactive_user_and_unknown_role_get_nothing():
    for u in (user("manager", active=False), user("owner")):
        assert not any(can(u, p) for p in ALL_PERMISSIONS)


def test_unknown_permission_is_an_error_not_a_silent_deny():
    with pytest.raises(ValueError):
        can(user("manager"), "read_safeguardin")
