import pytest

from app.services.warehouse_service import _pickup_route_incoming_status


def test_returned_pickup_route_promotes_in_transit_to_arrived():
    assert _pickup_route_incoming_status(True, "in_transit") == "arrived_at_destination"


@pytest.mark.parametrize(
    "status",
    ["received", "quality_check", "quality_passed", "ready_to_store", "stored", "approved", "rejected"],
)
def test_returned_pickup_route_preserves_later_receiving_status(status):
    assert _pickup_route_incoming_status(True, status) == status


def test_recorded_receipt_promotes_stale_in_transit_status_to_received():
    assert _pickup_route_incoming_status(True, "in_transit", receipt_recorded=True) == "received"


def test_pickup_route_without_return_keeps_in_transit():
    assert _pickup_route_incoming_status(False, "in_transit") == "in_transit"
