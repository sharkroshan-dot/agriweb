import pytest

from app.services.warehouse_service import _pickup_route_incoming_status
from app.api.v1.delivery import _is_destination_receipt_confirmed_transfer


@pytest.mark.parametrize(
    "status",
    [
        "arrived_at_destination",
        "destination_warehouse_arrived_pending_receipt",
        "destination_warehouse_arrived",
        "arrived",
    ],
)
def test_arrived_transfer_remains_in_delivery_partner_active_route(status):
    assert _is_destination_receipt_confirmed_transfer({"status": status}) is False


@pytest.mark.parametrize(
    "status",
    [
        "received_at_destination",
        "destination_warehouse_received",
        "warehouse_received",
        "receipt_confirmed",
        "received",
    ],
)
def test_transfer_leaves_active_route_only_after_destination_receipt(status):
    assert _is_destination_receipt_confirmed_transfer({"status": status}) is True


def test_previous_leg_receipt_does_not_hide_new_arrived_leg():
    transfer = {
        "status": "arrived_at_destination",
        "transferStatus": "destination_warehouse_received",
    }
    assert _is_destination_receipt_confirmed_transfer(transfer) is False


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
