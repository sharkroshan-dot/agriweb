import { api } from "../api/client";

export interface StockCheckLine {
  productId: string;
  variantId?: string;
  quantity?: number;
}

export interface StockAvailability {
  productId: string;
  variantId?: string | null;
  requestedQuantity?: number | null;
  found: boolean;
  totalQuantity: number;
  reservedQuantity: number;
  soldQuantity: number;
  availableQuantity: number;
  availableStock: number;
  unit: string;
  isOutOfStock: boolean;
}

export function stockLineKey(productId: string, variantId?: string | null): string {
  return `${productId}::${variantId || "default"}`;
}

export async function fetchStockAvailability(
  items: StockCheckLine[],
): Promise<StockAvailability[]> {
  if (!items.length) return [];

  const response: any = await api.post("/inventory/stock/bulk", { items });
  const body = response?.data || response;
  const rows = body?.items || response?.items;
  if (!Array.isArray(rows)) {
    throw new Error("The stock service returned an invalid response.");
  }

  return rows.map((row: any) => ({
    productId: String(row.productId || ""),
    variantId: row.variantId ? String(row.variantId) : null,
    requestedQuantity: row.requestedQuantity == null ? null : Number(row.requestedQuantity),
    found: row.found === true,
    totalQuantity: Math.max(0, Number(row.totalQuantity) || 0),
    reservedQuantity: Math.max(0, Number(row.reservedQuantity) || 0),
    soldQuantity: Math.max(0, Number(row.soldQuantity) || 0),
    availableQuantity: Math.max(0, Number(row.availableQuantity ?? row.availableStock) || 0),
    availableStock: Math.max(0, Number(row.availableStock ?? row.availableQuantity) || 0),
    unit: String(row.unit || "unit"),
    isOutOfStock: row.isOutOfStock === true || Number(row.availableQuantity ?? row.availableStock) <= 0,
  }));
}
