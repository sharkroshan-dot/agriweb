from app.api.v1.warehouse import (
    _infer_local_hub_taluk_from_address,
    _is_assignable_transfer_profile,
    _local_hub_taluk_values,
    _normalize_local_hub_area,
    _pickup_member_capacity,
)
from app.services.logistics_routing_service import warehouse_district
from app.services.warehouse_collection_service import normalize_collection_district


def test_manachanallur_address_spelling_variants_normalize_to_same_taluk():
    assert _normalize_local_hub_area("Manchanallur") == "manachanallur"
    assert _normalize_local_hub_area("Manachanallur Taluk") == "manachanallur"
    assert _normalize_local_hub_area("Manachanalloor") == "manachanallur"


def test_warehouse_district_resolves_city_from_settings_address():
    district = warehouse_district({
        "address": {"city": "Tiruchirappalli", "state": "Tamil Nadu"},
    })
    assert normalize_collection_district(district) == normalize_collection_district("Trichirapalli")


def test_approved_pickup_member_profile_does_not_require_active_or_verified_status():
    assert _is_assignable_transfer_profile({
        "isVerified": False,
        "isAvailable": False,
        "status": "inactive",
    })
    assert not _is_assignable_transfer_profile({"deletedAt": "deleted"})
    assert not _is_assignable_transfer_profile(None)


def test_local_hub_partner_capacity_reads_membership_and_profile_vehicle_fields():
    assert _pickup_member_capacity({"capacity": "12"}, {}) == 12
    assert _pickup_member_capacity({}, {"vehicle": {"capacityKg": 18}}) == 18
    assert _pickup_member_capacity({"capacity": 0}, {"maxWeightKg": 24}) == 24
    assert _pickup_member_capacity({}, {}) == 0


def test_local_hub_address_is_a_taluk_alias_but_its_district_is_not():
    hub = {
        "name": "Manachanallur Local Hub",
        "facilityType": "local_hub",
        "district": "Tiruchirappalli",
        "address": {
            "address": "Manachanallur, Tiruchirappalli",
            "city": "Tiruchirappalli",
        },
        "serviceAreas": [],
    }

    aliases = _local_hub_taluk_values(hub)

    assert "manachanallur" in aliases
    assert "tiruchirappalli" not in aliases


def test_free_text_customer_address_resolves_unique_hub_taluk_alias():
    hub = {
        "name": "Manachanallur Local Hub",
        "facilityType": "local_hub",
        "district": "Tiruchirappalli",
        "address": {
            "address": "Manachanallur, Tiruchirappalli",
            "city": "Tiruchirappalli",
        },
        "serviceAreas": [],
    }

    result = _infer_local_hub_taluk_from_address(
        [{"addressLine1": "Manchanallur, Tiruchirappalli", "city": "Tiruchirappalli"}],
        "Tiruchirappalli",
        [hub],
    )

    assert result == "manachanallur"


def test_free_text_customer_address_does_not_treat_district_as_taluk():
    hub = {
        "name": "Tiruchirappalli Local Hub",
        "facilityType": "local_hub",
        "district": "Tiruchirappalli",
        "address": {"address": "Tiruchirappalli", "city": "Tiruchirappalli"},
        "serviceAreas": [],
    }

    result = _infer_local_hub_taluk_from_address(
        [{"addressLine1": "Tiruchirappalli", "city": "Tiruchirappalli"}],
        "Tiruchirappalli",
        [hub],
    )

    assert result == ""



def test_hub_matches_customer_village_from_configured_service_areas():
    from app.api.v1.warehouse import _local_hub_matches_delivery_area

    hub = {
        "name": "Manachanallur Local Hub",
        "facilityType": "local_hub",
        "district": "Tiruchirappalli",
        "address": "Manachanallur, Tiruchirappalli",
        "serviceAreas": ["Manachanallur", "Samayapuram", "Sirugambur"],
    }

    assert _local_hub_matches_delivery_area(
        hub,
        "",
        "Samayapuram",
        [{"addressLine1": "Samayapuram, Tiruchirappalli", "city": "Tiruchirappalli"}],
        "Tiruchirappalli",
    )


def test_hub_matches_taluk_from_legacy_string_address():
    from app.api.v1.warehouse import _local_hub_matches_delivery_area

    hub = {
        "name": "Manachanallur Local Hub",
        "facilityType": "local_hub",
        "district": "Tiruchirappalli",
        "address": "Manachanallur, Tiruchirappalli, Tamil Nadu",
        "serviceAreas": [],
    }

    assert _local_hub_matches_delivery_area(
        hub,
        "Manchanallur",
        "Tiruchirappalli",
        [{"addressLine1": "Manchanallur, Trichy, Tamil Nadu, 621104"}],
        "Tiruchirappalli",
    )
