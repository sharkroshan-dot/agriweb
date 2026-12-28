"use client";

import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";

type StockUpdate = {
  product_id?: string;
  total_stock?: number;
  reserved_stock?: number;
  sold_stock?: number;
  available_stock?: number;
  unit?: string;
  is_out_of_stock?: boolean;
};

function getStockFeedUrl() {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const host = window.location.hostname === "localhost" ? "localhost:8000" : window.location.host;
  return `${protocol}//${host}/api/v1/inventory/ws/stock-feed`;
}

function patchProductStock(value: any, productId: string, stock: StockUpdate): any {
  if (Array.isArray(value)) return value.map((item) => patchProductStock(item, productId, stock));
  if (!value || typeof value !== "object") return value;

  if (String(value.id || value._id || "") === productId) {
    const available = Math.max(0, Number(stock.available_stock) || 0);
    return {
      ...value,
      totalStock: Number(stock.total_stock) || 0,
      reservedStock: Number(stock.reserved_stock) || 0,
      soldStock: Number(stock.sold_stock) || 0,
      availableQuantity: available,
      availableStock: available,
      quantity: available,
      stockUnit: stock.unit || value.stockUnit || value.unit || "unit",
      stockAvailabilityKnown: true,
      isOutOfStock: stock.is_out_of_stock === true || available <= 0,
    };
  }

  let changed = false;
  const next: Record<string, any> = {};
  for (const [key, child] of Object.entries(value)) {
    const updated = patchProductStock(child, productId, stock);
    next[key] = updated;
    if (updated !== child) changed = true;
  }
  return changed ? next : value;
}

export function useStockFeed() {
  const queryClient = useQueryClient();

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (disposed) return;
      try {
        socket = new WebSocket(getStockFeedUrl());
      } catch {
        reconnectTimer = window.setTimeout(connect, 3000);
        return;
      }

      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data);
          if (message?.type !== "stock_update" || !message.data) return;
          const stock = message.data as StockUpdate;
          const productId = String(stock.product_id || "");
          if (!productId) return;

          queryClient.setQueriesData(
            { queryKey: ["unified-marketplace-stock-v2"] },
            (oldData: any) => patchProductStock(oldData, productId, stock),
          );
          queryClient.setQueriesData(
            { queryKey: ["nearby", "products", "stock-v2"] },
            (oldData: any) => patchProductStock(oldData, productId, stock),
          );
        } catch {
          // Ignore malformed events; React Query continues to serve the API cache.
        }
      };

      socket.onclose = () => {
        socket = null;
        if (!disposed) reconnectTimer = window.setTimeout(connect, 3000);
      };
      socket.onerror = () => socket?.close();
    };

    connect();
    return () => {
      disposed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      socket?.close();
      socket = null;
    };
  }, [queryClient]);
}
