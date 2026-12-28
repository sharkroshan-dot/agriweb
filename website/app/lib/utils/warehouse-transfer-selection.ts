export type TransferSelectionRow = {
  id?: string;
  orderId?: string;
  source?: string;
  destinationWarehouseId?: string;
  destinationWarehouseName?: string;
  assignedDestinationWarehouseId?: string;
  assignedDestinationWarehouseName?: string;
  destinationWarehouseDistrict?: string;
  destinationDistrict?: string;
  deliveryDistrict?: string;
  customerDistrict?: string;
  district?: string;
  destinationGroup?: string;
};

export function transferRowKey(row: TransferSelectionRow): string {
  return `${row.source || ""}:${row.id || row.orderId || ""}`;
}

export function buildTransferSelectionRows(
  selectedIds: string[],
  latestRows: TransferSelectionRow[],
  snapshots: Record<string, TransferSelectionRow>,
): TransferSelectionRow[] {
  const uniqueKeys = [...new Set(selectedIds.filter((key) => key.includes(":")))];
  const rows: TransferSelectionRow[] = [];
  const seenKeys = new Set<string>();

  for (const key of uniqueKeys) {
    const latest = latestRows.find((row) => transferRowKey(row) === key);
    const row = latest || snapshots[key];
    if (!row || seenKeys.has(key)) continue;
    seenKeys.add(key);
    rows.push(row);
  }

  return rows;
}

export function transferWarehouseGroupKey(row: TransferSelectionRow): string {
  const warehouseId =
    row.destinationWarehouseId ||
    row.assignedDestinationWarehouseId ||
    "";
  if (warehouseId.trim()) return `warehouse:${warehouseId.trim()}`;

  const warehouseName =
    row.destinationWarehouseName ||
    row.assignedDestinationWarehouseName ||
    "";
  if (warehouseName.trim()) return `warehouse-name:${warehouseName.trim()}`;

  const district =
    row.destinationWarehouseDistrict ||
    row.destinationDistrict ||
    row.deliveryDistrict ||
    row.customerDistrict ||
    row.district ||
    "";
  return district.trim()
    ? `district:${district.trim()}`
    : "warehouse:destination-not-verified";
}

