"""Remediation actions (Exercise 1: restart_service and scale_service).

These run the WRITE path directly (ops_tools.execute_remediation), the same
function the graph's execute node calls after a human approves.
"""

import pytest

from app import ops_tools, simulator
from app.agent.guardrails import validate_plan
from app.agent.schemas import RemediationPlan
from app.db import session_scope


def inject(scenario: str) -> None:
    with session_scope() as s:
        simulator.inject(s, scenario)


def test_restart_fixes_db_pool_exhaustion():
    inject("db_pool_exhaustion")
    result = ops_tools.execute_remediation("restart_service", "orders")
    assert result == {"action": "restart_service", "service": "orders", "replicas_restarted": 3}
    assert ops_tools.check_health("orders")["status"] == "healthy"
    assert ops_tools.get_active_alerts()["alerts"] == []


def test_scale_fixes_traffic_spike():
    inject("traffic_spike")
    with pytest.raises(ValueError):
        ops_tools.execute_remediation("scale_service", "inventory")  # replicas missing
    result = ops_tools.execute_remediation("scale_service", "inventory", replicas=6)
    assert result["from_replicas"] == 2 and result["to_replicas"] == 6
    assert ops_tools.check_health("inventory")["status"] == "healthy"


def test_scale_down_works_and_too_few_replicas_does_not_fix_a_spike():
    inject("traffic_spike")
    ops_tools.execute_remediation("scale_service", "inventory", replicas=3)  # not enough
    assert ops_tools.check_health("inventory")["status"] != "healthy"
    assert ops_tools.execute_remediation("scale_service", "inventory", replicas=1)["to_replicas"] == 1


def test_wrong_action_does_not_fix_the_incident():
    inject("db_pool_exhaustion")
    ops_tools.execute_remediation("scale_service", "orders", replicas=5)  # scaling won't free the pool
    assert ops_tools.check_health("orders")["status"] != "healthy"
    assert len(ops_tools.get_active_alerts()["alerts"]) == 1


@pytest.mark.parametrize("kwargs,message", [
    ({"action": "delete_database", "service": "orders"}, "Unknown action"),
    ({"action": "restart_service", "service": "billing"}, "Unknown service"),
    ({"action": "scale_service", "service": "inventory", "replicas": 0}, "between 1 and 10"),
    ({"action": "scale_service", "service": "inventory", "replicas": 11}, "between 1 and 10"),
    ({"action": "scale_service", "service": "inventory", "replicas": True}, "integer"),
    ({"action": "rollback_deploy", "service": "payments"}, "target_version"),
])
def test_invalid_remediations_are_rejected_without_changes(kwargs, message):
    before = ops_tools.list_services()
    with pytest.raises(ValueError, match=message):
        ops_tools.execute_remediation(**kwargs)
    assert ops_tools.list_services() == before  # transaction rolled back: nothing changed


def test_plan_validation_for_restart_and_scale():
    ok_restart = RemediationPlan(action="restart_service", service="orders", rationale="r", risk="r")
    assert validate_plan(ok_restart) is None
    noop = RemediationPlan(action="scale_service", service="inventory", replicas=2, rationale="r", risk="r")
    assert "no-op" in validate_plan(noop)
    unknown = RemediationPlan(action="restart_service", service="billing", rationale="r", risk="r")
    assert "does not exist" in validate_plan(unknown)


def test_list_services_shows_reverse_dependencies():
    services = {s["name"]: s for s in ops_tools.list_services()["services"]}
    assert services["payments"]["called_by"] == ["orders"]
    assert services["orders"]["called_by"] == []
