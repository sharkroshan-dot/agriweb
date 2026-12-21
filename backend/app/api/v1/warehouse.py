        item["sourceWarehouseDistrict"] = (
            order.get("sourceWarehouseDistrict")
            or order.get("sourceDistrict")
            or item.get("sourceWarehouseDistrict")
            or ""
        )