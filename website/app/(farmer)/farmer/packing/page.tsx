"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../../lib/api/client";
import toast from "react-hot-toast";
import { QRCodeSVG } from "qrcode.react";
import {
  ArrowLeft,
  CheckCircle2,
  ClipboardCheck,
  ChevronRight,
  MapPin,
  Package,
  Printer,
  Truck,
  AlertTriangle,
} from "lucide-react";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { FarmerPageHeader } from "../../../components/farmer/farmer-page-header";

type Tab = "to_pack" | "packed" | "shortage";
type DateView = "all" | "today" | "yesterday";

function isOrderInDateView(order: any, view: DateView): boolean {
  if (view === "all") return true;
  const timestamp = orderTime(order);
  if (!timestamp) return false;
  const orderDate = new Date(timestamp);
  const targetDate = new Date();
  if (view === "yesterday") targetDate.setDate(targetDate.getDate() - 1);
  return orderDate.getFullYear() === targetDate.getFullYear()
    && orderDate.getMonth() === targetDate.getMonth()
    && orderDate.getDate() === targetDate.getDate();
}

function extractOrders(response: any): any[] {
  const candidates = [response?.orders, response?.data?.orders, response?.data, response];
  return candidates.find((value: any) => Array.isArray(value)) || [];
}

function orderTime(order: any) {
  for (const value of [order?.orderDate, order?.createdAt]) {
    if (!value) continue;
    const parsed = new Date(value).getTime();
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  return 0;
}

function formatAddress(order: any) {
  const a = order?.deliveryAddress || order?.shippingAddress || {};
  return [
    a?.addressLine1 || a?.line1 || a?.street,
    a?.addressLine2 || a?.line2,
    a?.area || a?.locality,
    a?.city,
    a?.district,
    a?.state,
    a?.postalCode || a?.pincode || a?.zipCode,
  ].filter(Boolean).join(", ") || "Delivery address not available";
}

const CODE39_PATTERNS: Record<string, string> = {
  "0":"nnnwwnwnn","1":"wnnwnnnnw","2":"nnwwnnnnw","3":"wnwwnnnnn","4":"nnnwwnnnw",
  "5":"wnnwwnnnn","6":"nnwwwnnnn","7":"nnnwnnwnw","8":"wnnwnnwnn","9":"nnwwnnwnn",
  "A":"wnnnnwnnw","B":"nnwnnwnnw","C":"wnwnnwnnn","D":"nnnnwwnnw","E":"wnnnwwnnn",
  "F":"nnwnwwnnn","G":"nnnnnwwnw","H":"wnnnnwwnnn","I":"nnwnnwwnnn","J":"nnnnwwwnn",
  "K":"wnnnnnnww","L":"nnwnnnnww","M":"wnwnnnnwn","N":"nnnnwnnww","O":"wnnnwnnwn",
  "P":"nnwnwnnwn","Q":"nnnnnnwww","R":"wnnnnnwwn","S":"nnwnnnwwn","T":"nnnnwnwwn",
  "U":"wwnnnnnnw","V":"nwwnnnnnw","W":"wwwnnnnnn","X":"nwnnwnnnw","Y":"wwnnwnnnn",
  "Z":"nwwnwnnnn","-":"nwnnnnwnw",".":"wwnnnnwnn"," ":"nwwnnnwnn","$":"nwnwnwnnn",
  "/":"nwnwnnnwn","+":"nwnnnwnwn","%":"nnnwnwnwn","*":"nwnnwnwnn",
};

function Code39Barcode({ value }: { value: string }) {
  const encoded = `*${String(value || "").toUpperCase().replace(/[^0-9A-Z. $/+%-]/g, "-")}*`;
  let x = 0;
  const bars: Array<{ x: number; width: number }> = [];
  for (const char of encoded) {
    const pattern = CODE39_PATTERNS[char] || CODE39_PATTERNS["-"];
    for (let index = 0; index < pattern.length; index += 1) {
      const width = pattern[index] === "w" ? 3 : 1;
      if (index % 2 === 0) bars.push({ x, width });
      x += width;
    }
    x += 1;
  }
  return (
    <div className="flex w-full flex-col items-center gap-1" aria-label={`Code 39 barcode for ${value}`}>
      <svg role="img" aria-label={`Barcode ${value}`} viewBox={`0 0 ${x} 54`} className="h-[54px] w-full max-w-[340px]" preserveAspectRatio="none">
        <rect x="0" y="0" width={x} height="54" fill="#fff" />
        {bars.map((bar, index) => <rect key={index} x={bar.x} y="0" width={bar.width} height="43" fill="#000" />)}
      </svg>
      <span className="text-[10px] font-bold tracking-[0.18em]">{value}</span>
    </div>
  );
}

export default function FarmerPackingPage() {
  const [tab, setTab] = useState<Tab>("to_pack");
  const [dateView, setDateView] = useState<DateView>("all");
  const [selectedOrder, setSelectedOrder] = useState<any | null>(null);
  const [packedQuantities, setPackedQuantities] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [completedOrder, setCompletedOrder] = useState<any | null>(null);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);
  const [pickupSubmittingOrderId, setPickupSubmittingOrderId] = useState<string | null>(null);
  const [labelPreviewOpen, setLabelPreviewOpen] = useState(false);
  const [printRequested, setPrintRequested] = useState(false);
  const [labelSize, setLabelSize] = useState<"a6" | "4x6" | "thermal">("a6");
  const [labelCopies, setLabelCopies] = useState(1);
  const [includeLabelQr, setIncludeLabelQr] = useState(true);
  const [includeLabelDetails, setIncludeLabelDetails] = useState(true);

  const ordersQuery = useQuery({
    queryKey: ["farmer-packing-orders"],
    queryFn: () => api.get("/farmers/me/orders", { params: { limit: 500 } }),
  });

  useEffect(() => {
    if (!printRequested || !selectedOrder) return;
    const handleAfterPrint = () => {
      setPrintRequested(false);
      setSelectedOrder(null);
    };
    window.addEventListener("afterprint", handleAfterPrint);
    const timer = window.setTimeout(() => window.print(), 150);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("afterprint", handleAfterPrint);
    };
  }, [printRequested, selectedOrder]);

  const orders = useMemo(() => {
    return extractOrders(ordersQuery.data)
      .filter((order: any) => {
        const method = String(order?.fulfillmentMethod || order?.fulfillment_route || "").toLowerCase();
        return method === "farmer" || method === "farm_direct";
      })
      .sort((a: any, b: any) => orderTime(b) - orderTime(a));
  }, [ordersQuery.data]);

  const isPackingCancelled = (order: any) =>
    String(order?.orderStatus || order?.status || "").toLowerCase() === "cancelled" ||
    Boolean(order?.packingCancelled);

  const hasPackingShortage = (order: any) => {
    const items = Array.isArray(order?.items) ? order.items : [];
    return Boolean(order?.packingShortage) ||
      Boolean(order?.packingCancelled) ||
      Boolean(order?.shortageCaseId) ||
      Boolean(order?.shortageDetected) ||
      Boolean(order?.shortageCancelledItems?.length) ||
      Boolean(order?.shortageAdjustment) ||
      items.some((item: any) => Number(item?.packedQuantity ?? item?.actualPackedQuantity ?? item?.quantity) < Number(item?.quantity ?? 0));
  };

  const isToPack = (order: any) => {
    const stage = String(order?.fulfillmentStage || "pending").toLowerCase();
    return !isPackingCancelled(order) && !["packed", "dispatched"].includes(stage) && !order?.packingComplete;
  };

  const toPack = orders.filter((order: any) =>
    isToPack(order) && (isOrderInDateView(order, "today") || isOrderInDateView(order, "yesterday"))
  );

  const packed = orders.filter((order: any) => {
    const stage = String(order?.fulfillmentStage || "").toLowerCase();
    return !isPackingCancelled(order) && (stage === "packed" || stage === "dispatched" || order?.packingComplete);
  });

  const shortage = orders.filter((order: any) => hasPackingShortage(order));

  const overviewOrders = dateView === "all" ? orders : orders.filter((order: any) => isOrderInDateView(order, dateView));
  const overviewToPack = overviewOrders.filter(isToPack);
  const overviewPacked = overviewOrders.filter((order: any) => packed.includes(order));
  const overviewShortage = overviewOrders.filter((order: any) => shortage.includes(order));
  const packedForDate = packed.filter((order: any) => isOrderInDateView(order, dateView));
  const shortageForDate = shortage.filter((order: any) => isOrderInDateView(order, dateView));

  // The To Pack queue intentionally combines only today's and yesterday's unpacked orders.
  // Packed and Shortage history follows the selected date filter.
  const visibleOrders = tab === "to_pack" ? toPack : tab === "packed" ? packedForDate : shortageForDate;
  const total = overviewOrders.length;
  const progress = total ? Math.round((overviewPacked.length / total) * 100) : 0;
  const allPacked = total > 0 && overviewPacked.length >= total;

  const packingPreview = useMemo(() => {
    if (!selectedOrder) return { shortageLines: 0, shortageValue: 0, finalAmount: 0 };
    const items = Array.isArray(selectedOrder.items) ? selectedOrder.items : [];
    let shortageLines = 0;
    let shortageValue = 0;
    let subtotal = 0;
    for (const [index, item] of items.entries()) {
      const key = `${item.productId || item.productName || "item"}:${item.variantId || ""}:${index}`;
      const ordered = Number(item.quantity ?? 0);
      const packed = Number(packedQuantities[key] ?? ordered);
      const safePacked = Number.isFinite(packed) ? Math.max(0, Math.min(ordered, packed)) : 0;
      const unitPrice = Number(item.unitPrice ?? 0);
      subtotal += safePacked * unitPrice;
      if (safePacked < ordered) {
        shortageLines += 1;
        shortageValue += (ordered - safePacked) * unitPrice;
      }
    }
    const discount = Math.min(Number(selectedOrder.discount ?? 0), subtotal);
    const finalAmount = Math.max(
      0,
      subtotal + Number(selectedOrder.deliveryCharge ?? 0) + Number(selectedOrder.platformFee ?? 0) - discount
    );
    return { shortageLines, shortageValue, finalAmount };
  }, [selectedOrder, packedQuantities]);

  const startPacking = (order: any) => {
    setSelectedOrder(order);
    const initial: Record<string, string> = {};
    (Array.isArray(order.items) ? order.items : []).forEach((item: any, index: number) => {
      const key = `${item.productId || item.productName || "item"}:${item.variantId || ""}:${index}`;
      initial[key] = String(item.packedQuantity ?? item.actualPackedQuantity ?? item.quantity ?? 0);
    });
    setPackedQuantities(initial);
  };

  const finalizePacking = async () => {
    if (!selectedOrder) return;
    try {
      const orderId = selectedOrder.id || selectedOrder._id;
      const items = Array.isArray(selectedOrder.items) ? selectedOrder.items : [];
      const packedItems = items.map((item: any, index: number) => {
        const key = `${item.productId || item.productName || "item"}:${item.variantId || ""}:${index}`;
        const value = Number(packedQuantities[key]);
        const ordered = Number(item.quantity ?? 0);
        if (!Number.isFinite(value) || value < 0 || value > ordered) {
          throw new Error(`Invalid packed quantity for ${item.productName || "product"}`);
        }
        return {
          productId: item.productId,
          variantId: item.variantId || null,
          packedQuantity: value,
        };
      });

      setSaving(true);
      const response = await api.post(`/orders/${orderId}/farmer-packing-finalize`, { items: packedItems });
      const result = response?.data || response;
      const shortageCount = Array.isArray(result?.shortageCancelledItems) ? result.shortageCancelledItems.length : 0;
      toast.success(shortageCount ? `Packed with ${shortageCount} shortage line(s) resolved.` : "Order packed successfully.");
      const completed = {
        ...selectedOrder,
        packingComplete: true,
        fulfillmentStage: "packed",
        items: items.map((item: any, index: number) => ({
          ...item,
          packedQuantity: packedItems[index]?.packedQuantity ?? 0,
          actualPackedQuantity: packedItems[index]?.packedQuantity ?? 0,
        })),
      };
      setSelectedOrder(null);
      setCompletedOrder(completed);
      await ordersQuery.refetch();
    } catch (error: any) {
      toast.error(error?.message || "Failed to complete packing");
    } finally {
      setSaving(false);
    }
  };

  const markReadyForPickup = async (order: any) => {
    const orderId = order?.id || order?._id;
    if (!orderId) { toast.error("Order ID is missing"); return; }
    if (!order?.packingComplete || !["packed", "dispatched"].includes(String(order?.fulfillmentStage || "").toLowerCase())) {
      toast.error("Confirm Packed before requesting pickup.");
      return;
    }
    try {
      setPickupSubmittingOrderId(orderId);
      const response = await api.post("/orders/" + orderId + "/farmer-fulfillment-ready-for-pickup");
      const result = response?.data || response;
      toast.success(result?.message || "Order marked Ready for Pickup. Warehouse collection is now available.");
      await ordersQuery.refetch();
    } catch (error: any) {
      toast.error(error?.message || "Unable to mark this order Ready for Pickup");
    } finally {
      setPickupSubmittingOrderId(null);
    }
  };
  const cancelForShortage = async (order: any) => {
    const orderId = order?.id || order?._id;
    if (!orderId) return;
    const confirmed = window.confirm(`Cancel ${order.orderNumber || "this order"} because the required quantity cannot be fulfilled? Reserved stock will be released and the order will be cancelled.`);
    if (!confirmed) return;
    try {
      setCancellingOrderId(orderId);
      await api.post(`/orders/${orderId}/farmer-packing-cancel`, { reason: "Farmer packing shortage - required quantity cannot be fulfilled" });
      toast.success("Order cancelled due to packing shortage and reserved stock released.");
      await ordersQuery.refetch();
    } catch (error: any) {
      toast.error(error?.message || "Failed to cancel the order");
    } finally {
      setCancellingOrderId(null);
    }
  };
  const printLabel = async (order: any) => {
    const orderId = order?.id || order?._id;
    if (!orderId) { toast.error("Order ID is missing"); return; }
    try {
      const response = await api.post("/orders/" + orderId + "/farmer-delivery-label");
      const labelOrder = response?.data || response;
      setSelectedOrder(labelOrder);
      setLabelCopies(1);
      setIncludeLabelQr(true);
      setIncludeLabelDetails(true);
      setLabelPreviewOpen(false);
      setPrintRequested(true);
    } catch (error: any) {
      toast.error(error?.message || "Delivery label is not ready. Confirm packing first.");
    }
  };

  if (ordersQuery.isLoading) {
    return (
      <div className="w-full min-w-0 space-y-5 pb-8" aria-label="Loading packing workspace">
        <div className="h-28 animate-pulse rounded-2xl border border-slate-200 bg-white" />
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {[0, 1, 2, 3].map((item) => <div key={item} className="h-24 animate-pulse rounded-xl border border-slate-200 bg-white" />)}
        </div>
        <div className="h-28 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div className="grid gap-4 xl:grid-cols-2">
          {[0, 1].map((item) => <div key={item} className="h-64 animate-pulse rounded-2xl border border-slate-200 bg-white" />)}
        </div>
      </div>
    );
  }

  if (ordersQuery.isError) {
    return (
      <div className="w-full min-w-0 space-y-5 pb-8">
        <FarmerPageHeader title="Packing & quality check" description="Review Farmer Fulfillment orders and complete packing." />
        <Card className="border-red-200 shadow-sm">
          <CardContent className="flex flex-col items-center p-10 text-center">
            <AlertTriangle className="h-10 w-10 text-red-600" />
            <h2 className="mt-3 text-base font-semibold text-slate-900">Unable to load packing orders</h2>
            <p className="mt-1 max-w-lg text-sm text-slate-600">{(ordersQuery.error as any)?.response?.data?.detail || (ordersQuery.error as any)?.message || "Please check your connection and try again."}</p>
            <Button className="mt-4 bg-emerald-700 hover:bg-emerald-800" onClick={() => void ordersQuery.refetch()}>
              <Truck className="mr-2 h-4 w-4" />Try again
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="w-full min-w-0 space-y-5 pb-8">
        <FarmerPageHeader eyebrow="Farmer fulfillment" title="Packing & quality check" description="Record actual packed quantities, resolve shortages and prepare eligible orders for delivery." actionHref={allPacked ? "/farmer/order-map?delivery=required" : undefined} actionLabel={allPacked ? "Open order map" : undefined}>
          <Button asChild variant="outline"><Link href="/farmer/orders"><ArrowLeft className="mr-1.5 h-4 w-4" /> Orders</Link></Button>
        </FarmerPageHeader>

        <section className="flex flex-col gap-4 rounded-2xl border border-emerald-200 bg-gradient-to-r from-emerald-50 to-white p-4 shadow-sm sm:flex-row sm:items-center sm:justify-between sm:p-5">
          <div className="flex min-w-0 items-start gap-3">
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-emerald-100 text-emerald-800">
              <ClipboardCheck className="h-5 w-5" />
            </span>
            <div className="min-w-0">
              <p className="text-sm font-semibold text-emerald-950">Packing and delivery are separate steps</p>
              <p className="mt-1 max-w-4xl text-sm leading-5 text-emerald-800">
                Confirm the actual packed quantity here. Once packed, use Farmer Order Map to group stops and choose self-delivery or a delivery-partner route.
              </p>
            </div>
          </div>
          <Button asChild className="h-10 shrink-0 bg-emerald-700 hover:bg-emerald-800">
            <Link href="/farmer/order-map?delivery=required">
              <Truck className="mr-2 h-4 w-4" />Open Farmer Order Map
            </Link>
          </Button>
        </section>

        <section className="flex flex-col gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Order date</h2>
            <p className="mt-0.5 text-xs text-slate-500">Filter summary cards and Packed / Shortage orders.</p>
          </div>
          <div className="grid w-full grid-cols-3 gap-2 sm:w-auto">
            {([
              ["all", "All"],
              ["today", "Today"],
              ["yesterday", "Yesterday"],
            ] as const).map(([value, label]) => (
              <Button
                key={value}
                type="button"
                size="default"
                variant={dateView === value ? "default" : "outline"}
                aria-pressed={dateView === value}
                onClick={() => setDateView(value)}
                className={dateView === value
                  ? "h-10 min-w-24 bg-emerald-700 px-5 text-sm font-semibold text-white hover:bg-emerald-800"
                  : "h-10 min-w-24 border-slate-200 bg-white px-5 text-sm font-semibold text-slate-700 hover:border-emerald-300 hover:bg-emerald-50"}
              >
                {label}
              </Button>
            ))}
          </div>
        </section>

        <section className="grid grid-cols-2 gap-3 xl:grid-cols-4">
          {[
            { label: "Farmer orders", value: total, icon: Package, tone: "bg-slate-100 text-slate-700" },
            { label: "To pack", value: overviewToPack.length, icon: ClipboardCheck, tone: "bg-amber-50 text-amber-700" },
            { label: "Packed", value: overviewPacked.length, icon: CheckCircle2, tone: "bg-emerald-50 text-emerald-700" },
            { label: "Shortage", value: overviewShortage.length, icon: AlertTriangle, tone: "bg-red-50 text-red-700" },
          ].map((stat) => (
            <Card key={stat.label} className="border-slate-200 shadow-sm">
              <CardContent className="flex items-center justify-between gap-3 p-4 sm:p-5">
                <div className="min-w-0">
                  <p className="text-sm font-medium text-slate-500">{stat.label}</p>
                  <p className="mt-1 text-2xl font-bold tracking-tight text-slate-950">{stat.value}</p>
                </div>
                <span className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl ${stat.tone}`}>
                  <stat.icon className="h-5 w-5" />
                </span>
              </CardContent>
            </Card>
          ))}
        </section>

        <Card className="border-slate-200 shadow-sm">
          <CardContent className="p-4 sm:p-5">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-sm font-semibold text-slate-900">Packing progress</p>
                <p className="text-xs text-slate-500">{overviewPacked.length} of {total} orders packed</p>
              </div>
              <span className="text-sm font-semibold text-emerald-700">{progress}%</span>
            </div>
            <div className="mt-3 h-2 overflow-hidden rounded-full bg-slate-100">
              <div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${progress}%` }} />
            </div>
            {allPacked && <div className="mt-3 flex items-center gap-2 rounded-lg bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-800"><CheckCircle2 className="h-4 w-4" /> All Farmer Fulfillment orders are packed and ready for delivery routing.</div>}
          </CardContent>
        </Card>

        <section className="grid w-full gap-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:grid-cols-[minmax(180px,0.7fr)_minmax(0,2fr)] sm:items-center sm:p-5">
          <div className="min-w-0">
            <h2 className="text-base font-bold tracking-tight text-slate-900">Packing queue</h2>
            <p className="mt-1 text-sm text-slate-500">
              {tab === "to_pack"
                ? `${visibleOrders.length} outstanding order(s) from today and yesterday`
                : `${visibleOrders.length} ${tab === "packed" ? "packed" : "shortage"} order(s) · ${dateView === "all" ? "all dates" : dateView}`}
            </p>
          </div>
          <div className="grid w-full min-w-0 grid-cols-1 gap-2 sm:grid-cols-3 sm:gap-3">
            {([
              ["to_pack", "To Pack", toPack.length],
              ["packed", "Packed", packedForDate.length],
              ["shortage", "Shortage", shortageForDate.length],
            ] as const).map(([value, label, count]) => (
              <Button
                key={value}
                size="default"
                variant={tab === value ? "default" : "outline"}
                onClick={() => setTab(value)}
                aria-pressed={tab === value}
                className={tab === value
                  ? "h-12 w-full justify-between border-emerald-700 bg-emerald-700 px-4 text-base font-bold leading-none text-white shadow-sm hover:bg-emerald-800"
                  : "h-12 w-full justify-between border-slate-200 bg-white px-4 text-base font-bold leading-none text-slate-800 hover:border-emerald-300 hover:bg-emerald-50"}
              >
                <span>{label}</span>
                <span className={tab === value
                  ? "inline-flex h-8 min-w-8 items-center justify-center rounded-full bg-white/20 px-2 text-base font-extrabold leading-none tabular-nums text-white"
                  : "inline-flex h-8 min-w-8 items-center justify-center rounded-full bg-slate-100 px-2 text-base font-extrabold leading-none tabular-nums text-slate-800"}
                >
                  {count}
                </span>
              </Button>
            ))}
          </div>
        </section>

        <div className="grid gap-4 xl:grid-cols-2">
          {visibleOrders.map((order: any) => {
            const orderId = order.id || order._id;
            const items = Array.isArray(order.items) ? order.items : [];
            const isPacked = packed.includes(order);
            return (
              <Card key={orderId} className="overflow-hidden rounded-2xl border-slate-200 bg-white shadow-sm transition-all hover:border-emerald-200 hover:shadow-md">
                <CardHeader className="border-b border-slate-100 bg-slate-50/60 pb-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <CardTitle className="text-base font-bold tracking-tight text-slate-950">{order.orderNumber || `Order #${orderId}`}</CardTitle>
                      <p className="mt-1 text-xs text-slate-500">{order.orderDate ? new Date(order.orderDate).toLocaleString() : "Recent order"}</p>
                    </div>
                    <Badge className={shortage.includes(order) ? "bg-red-100 text-red-800 hover:bg-red-100" : isPacked ? "bg-emerald-100 text-emerald-800 hover:bg-emerald-100" : "bg-amber-100 text-amber-800 hover:bg-amber-100"}>
                      {isPackingCancelled(order) ? "Cancelled · Shortage" : shortage.includes(order) ? "Packed · Shortage" : isPacked ? "Packed" : "To Pack"}
                    </Badge>
                  </div>
                </CardHeader>
                <CardContent className="space-y-4 p-4">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
                      <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Customer</p>
                      <p className="mt-1.5 text-sm font-semibold text-slate-900">{order.customerName || order.customer?.name || "Customer"}</p>
                      <p className="text-xs text-slate-500">{order.customerPhone || order.customer?.phone || "Phone not available"}</p>
                    </div>
                    <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
                      <p className="flex items-center gap-1 text-xs font-semibold uppercase tracking-wide text-slate-500"><MapPin className="h-3 w-3" /> Delivery</p>
                      <p className="mt-1 line-clamp-3 text-xs leading-5 text-slate-700">{formatAddress(order)}</p>
                    </div>
                  </div>

                  <div className="overflow-hidden rounded-xl border border-slate-200">
                    <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50/70 px-4 py-3">
                      <p className="text-sm font-semibold text-slate-800">Items to check</p>
                      <span className="text-xs font-medium text-slate-500">{items.length} item(s)</span>
                    </div>
                    <div className="divide-y">
                      {items.map((item: any, index: number) => {
                        const key = `${item.productId || item.productName || "item"}:${item.variantId || ""}:${index}`;
                        const ordered = Number(item.quantity ?? 0);
                        return (
                          <div key={key} className="grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-3 px-4 py-3">
                            <div><p className="text-sm font-semibold text-slate-900">{item.productName || "Product"}</p><p className="text-[11px] text-slate-500">Ordered: {ordered}</p></div>
                            {isPacked ? <span className="text-xs font-semibold text-emerald-700">{item.packedQuantity ?? item.actualPackedQuantity ?? ordered} packed</span> : <label className="text-[11px] text-slate-500">Actual <input aria-label={`Actual packed quantity for ${item.productName || "product"}`} type="number" min="0" max={ordered} step="0.01" value={packedQuantities[key] ?? String(item.quantity ?? 0)} onChange={(e) => setPackedQuantities((prev) => ({ ...prev, [key]: e.target.value }))} className="ml-1 h-9 w-24 rounded-lg border border-slate-300 bg-white px-2 text-right text-sm font-semibold text-slate-900 outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100" /></label>}
                            <span className="text-[11px] text-slate-500">{item.unit || "kg"}</span>
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <Link href={`/farmer/orders/${orderId}`} className="inline-flex items-center text-xs font-medium text-slate-600 hover:text-emerald-700">
                      <ClipboardCheck className="mr-1.5 h-3.5 w-3.5" /> Full order details <ChevronRight className="ml-0.5 h-3 w-3" />
                    </Link>
                    <div className="flex flex-wrap gap-2">
                      {isPackingCancelled(order) ? (
                        <span className="text-xs font-medium text-red-700">Order cancelled during packing</span>
                      ) : isPacked ? (
                        <div className="flex flex-wrap gap-2">
                          <Button size="sm" variant="outline" onClick={() => void printLabel(order)}><Printer className="mr-1.5 h-4 w-4" /> Print Delivery Label</Button>
                          {String(order?.warehouseCollectionStatus || "").toLowerCase() === "ready_for_pickup" || String(order?.orderStatus || "").toLowerCase() === "ready_for_pickup" ? (
                            <Button size="sm" variant="outline" disabled><CheckCircle2 className="mr-1.5 h-4 w-4" /> Ready for Pickup</Button>
                          ) : (
                            <Button size="sm" className="bg-emerald-600 hover:bg-emerald-700" disabled={pickupSubmittingOrderId === orderId} onClick={() => void markReadyForPickup(order)}>
                              <Truck className="mr-1.5 h-4 w-4" /> {pickupSubmittingOrderId === orderId ? "Preparing Pickup..." : "Mark Ready for Pickup"}
                            </Button>
                          )}
                        </div>
                      ) : (
                        <div className="flex flex-wrap gap-2">
                          <Button size="sm" variant="outline" disabled={cancellingOrderId === orderId} onClick={() => void cancelForShortage(order)} className="border-red-200 text-red-700 hover:bg-red-50 hover:text-red-800">
                            {cancellingOrderId === orderId ? "Cancelling..." : "Cancel Order"}
                          </Button>
                          <Button size="sm" className="bg-emerald-600 hover:bg-emerald-700" onClick={() => { try { startPacking(order); } catch (e: any) { toast.error(e.message); } }}>
                            <Package className="mr-1.5 h-4 w-4" /> Start / Check Packing
                          </Button>
                        </div>
                      )}
                    </div>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>

        {visibleOrders.length === 0 && (
          <Card className="border-dashed border-slate-300 shadow-none"><CardContent className="flex flex-col items-center justify-center p-12 text-center">
            {tab === "to_pack" ? <CheckCircle2 className="h-10 w-10 text-emerald-500" /> : <Package className="h-10 w-10 text-slate-300" />}
            <p className="mt-3 text-sm font-semibold text-slate-900">{tab === "to_pack" ? "No orders waiting for packing" : "No orders in this section"}</p>
            <p className="mt-1 max-w-md text-xs text-slate-500">{tab === "to_pack" ? "All available Farmer Fulfillment orders are packed. Continue to the Farmer Order Map when ready." : "Orders will appear here automatically as their packing stage changes."}</p>
          </CardContent></Card>
        )}

        {completedOrder && (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
            <Card className="w-full max-w-md shadow-2xl">
              <CardHeader className="border-b text-center">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-100">
                  <CheckCircle2 className="h-6 w-6 text-emerald-600" />
                </div>
                <CardTitle className="mt-2 text-base">Packing Completed</CardTitle>
                <p className="text-xs text-slate-500">{completedOrder.orderNumber || "Order"} is packed and ready for labeling.</p>
              </CardHeader>
              <CardContent className="space-y-3 p-4">
                <div className="rounded-lg bg-emerald-50 p-3 text-xs text-emerald-800">
                  Confirm Packed is complete. Print the delivery label now and paste it on the top of this package before continuing to the next order.
                </div>
                <div className="flex flex-wrap justify-end gap-2">
                  <Button variant="outline" onClick={() => setCompletedOrder(null)}>Continue Packing</Button>
                  <Button className="bg-emerald-600 hover:bg-emerald-700" onClick={async () => { const order = completedOrder; setCompletedOrder(null); await printLabel(order); }}>
                    <Printer className="mr-1.5 h-4 w-4" /> Print Delivery Label
                  </Button>
                </div>
              </CardContent>
            </Card>
          </div>
        )}

        {labelPreviewOpen && selectedOrder && (
          <div className="fixed inset-0 z-[70] overflow-y-auto bg-slate-950/50 p-3 sm:p-6 print:hidden">
            <div className="mx-auto flex min-h-full max-w-6xl flex-col overflow-hidden rounded-2xl bg-white shadow-2xl">
              <header className="flex items-center justify-between border-b px-5 py-4">
                <div><h2 className="text-lg font-bold text-slate-950">Print Packing Label</h2><p className="text-sm text-slate-500">Review the shipping label before printing.</p></div>
                <Button variant="ghost" onClick={() => { setLabelPreviewOpen(false); setSelectedOrder(null); }}>Close</Button>
              </header>
              <div className="grid flex-1 gap-5 bg-slate-50 p-4 lg:grid-cols-[minmax(300px,0.85fr)_minmax(420px,1.15fr)] lg:p-6">
                <div className="space-y-4">
                  <Card><CardHeader className="pb-2"><CardTitle className="text-base">Order Information</CardTitle></CardHeader><CardContent className="space-y-2 text-sm">
                    <div className="flex flex-wrap items-center justify-between gap-2"><b>{selectedOrder.orderNumber || selectedOrder.id || selectedOrder._id}</b><Badge className="bg-emerald-100 text-emerald-800">Ready for Packing</Badge></div>
                    <p><span className="text-slate-500">Customer:</span> {selectedOrder.customerName || selectedOrder.customer?.name || "Customer"}</p>
                    <p><span className="text-slate-500">Delivery:</span> {formatAddress(selectedOrder)}</p>
                    <p><span className="text-slate-500">Fulfillment:</span> Farmer Fulfillment</p>
                  </CardContent></Card>
                  <Card><CardHeader className="pb-2"><CardTitle className="text-base">Packing Details</CardTitle></CardHeader><CardContent className="space-y-2">
                    <div className="grid grid-cols-[1fr_55px_65px] border-b pb-2 text-xs font-semibold text-slate-500"><span>Product</span><span>Qty</span><span>Unit</span></div>
                    {(Array.isArray(selectedOrder.items) ? selectedOrder.items : []).map((item: any, index: number) => <div key={index} className="grid grid-cols-[1fr_55px_65px] gap-2 border-b border-slate-100 py-2 text-sm"><span>{item.productName || item.name || "Product"}</span><b>{item.packedQuantity ?? item.actualPackedQuantity ?? item.quantity}</b><span>{item.unit || "kg"}</span></div>)}
                  </CardContent></Card>
                  <Card><CardHeader className="pb-2"><CardTitle className="text-base">Label Options</CardTitle></CardHeader><CardContent className="space-y-3">
                    <label className="block text-xs font-medium text-slate-600">Label size<select value={labelSize} onChange={(e) => setLabelSize(e.target.value as "a6" | "4x6" | "thermal")} className="mt-1 h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm"><option value="a6">A6 · 105 × 148 mm</option><option value="4x6">4 × 6 inch shipping label</option><option value="thermal">100 × 150 mm thermal</option></select></label>
                    <label className="block text-xs font-medium text-slate-600">Copies<input type="number" min={1} max={20} value={labelCopies} onChange={(e) => setLabelCopies(Math.max(1, Math.min(20, Number(e.target.value) || 1)))} className="mt-1 h-10 w-full rounded-lg border border-slate-300 px-3 text-sm"/></label>
                    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={includeLabelQr} onChange={(e) => setIncludeLabelQr(e.target.checked)} className="accent-emerald-700"/> Include QR code for order tracking</label>
                    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={includeLabelDetails} onChange={(e) => setIncludeLabelDetails(e.target.checked)} className="accent-emerald-700"/> Include product and packing details</label>
                  </CardContent></Card>
                </div>
                <div className="flex items-start justify-center overflow-auto rounded-xl border bg-white p-4 shadow-sm">
                  <div className="w-full max-w-[520px] rounded-xl border-2 border-slate-900 bg-white p-5 text-slate-950" style={{fontFamily:"Arial,sans-serif"}}>
                    <div className="flex items-center justify-between border-b-2 border-slate-900 pb-3"><div><p className="text-xl font-black text-emerald-800">🌿 AgriConnect</p><p className="text-xs">Farm to Home</p></div><span className="rounded-lg bg-emerald-800 px-4 py-2 text-sm font-bold text-white">Packing Label</span></div>
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b py-3"><b className="text-lg">{selectedOrder.orderNumber || selectedOrder.id || selectedOrder._id}</b><Badge className="bg-emerald-100 text-emerald-900">Farmer Fulfillment</Badge></div>
                    <div className="grid gap-4 border-b py-4 sm:grid-cols-[1fr_auto]"><div className="space-y-2 text-sm"><p className="font-bold">TO (CUSTOMER)</p><p className="text-base font-bold">{selectedOrder.customerName || selectedOrder.customer?.name || "Customer"}</p>{(selectedOrder.customerPhone || selectedOrder.customer?.phone) && <p>{selectedOrder.customerPhone || selectedOrder.customer?.phone}</p>}<p className="leading-5">{formatAddress(selectedOrder)}</p></div>{includeLabelQr && <div className="flex flex-col items-center justify-center border-l pl-4"><QRCodeSVG value={typeof window !== "undefined" ? window.location.origin + "/delivery/deliveries?orderId=" + encodeURIComponent(String(selectedOrder.id || selectedOrder._id || selectedOrder.orderNumber || "")) : ""} size={112} level="M"/><span className="mt-1 text-[10px] font-semibold">SCAN FOR ORDER DETAILS</span></div>}</div>
                    {includeLabelDetails && <div className="mt-3 overflow-hidden rounded-lg border border-slate-400"><div className="grid grid-cols-[1fr_55px_65px] bg-slate-100 px-3 py-2 text-xs font-bold"><span>Product</span><span>Qty</span><span>Unit</span></div>{(Array.isArray(selectedOrder.items) ? selectedOrder.items : []).map((item: any,index:number)=><div key={index} className="grid grid-cols-[1fr_55px_65px] gap-2 border-t px-3 py-3 text-sm"><b>{item.productName || item.name || "Product"}</b><span>{item.packedQuantity ?? item.actualPackedQuantity ?? item.quantity}</span><span>{item.unit || "kg"}</span></div>)}</div>}
                    <div className="mt-3 grid grid-cols-3 divide-x rounded-lg border py-3 text-center text-xs"><div><p className="text-slate-500">Total items</p><b className="text-base">{(Array.isArray(selectedOrder.items)?selectedOrder.items:[]).length}</b></div><div><p className="text-slate-500">Total quantity</p><b className="text-base">{(Array.isArray(selectedOrder.items)?selectedOrder.items:[]).reduce((sum:number,item:any)=>sum+Number(item.packedQuantity??item.actualPackedQuantity??item.quantity??0),0)}</b></div><div><p className="text-slate-500">Package</p><b className="text-base">1 of 1</b></div></div>
                    <div className="mt-4 border-t-2 border-slate-900 pt-3 text-center"><div className="mx-auto h-12 w-4/5" style={{background:"repeating-linear-gradient(90deg,#111 0,#111 2px,transparent 2px,transparent 4px,#111 4px,#111 5px,transparent 5px,transparent 8px)"}}/><p className="mt-1 text-sm font-bold tracking-widest">{selectedOrder.orderNumber || selectedOrder.id || selectedOrder._id}</p></div>
                  </div>
                </div>
              </div>
              <footer className="flex flex-wrap items-center justify-between gap-2 border-t px-5 py-4"><Button variant="outline" onClick={()=>{setLabelPreviewOpen(false);setSelectedOrder(null);}}>Cancel</Button><Button className="bg-emerald-700 hover:bg-emerald-800" onClick={()=>window.print()}><Printer className="mr-2 h-4 w-4"/>Print {labelCopies} {labelCopies===1?"copy":"copies"}</Button></footer>
            </div>
          </div>
        )}

        {selectedOrder && !labelPreviewOpen && !printRequested && (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
            <Card className="max-h-[90vh] w-full max-w-2xl overflow-auto shadow-2xl">
              <CardHeader className="border-b">
                <div className="flex items-center justify-between gap-3">
                  <div><CardTitle className="text-base">Check & Pack {selectedOrder.orderNumber}</CardTitle><p className="mt-1 text-xs text-slate-500">Enter the actual quantity placed in the parcel. Shortages are handled automatically.</p></div>
                  <Button variant="ghost" size="sm" onClick={() => setSelectedOrder(null)}>Close</Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-4 p-4">
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="rounded-lg bg-slate-50 p-3"><p className="text-[10px] uppercase tracking-wide text-slate-400">Customer</p><p className="mt-1 text-sm font-semibold">{selectedOrder.customerName || selectedOrder.customer?.name || "Customer"}</p><p className="text-xs text-slate-500">{selectedOrder.customerPhone || selectedOrder.customer?.phone || ""}</p></div>
                  <div className="rounded-lg bg-slate-50 p-3"><p className="text-[10px] uppercase tracking-wide text-slate-400">Deliver to</p><p className="mt-1 text-xs leading-5">{formatAddress(selectedOrder)}</p></div>
                </div>
                <div className="space-y-2">
                  {(Array.isArray(selectedOrder.items) ? selectedOrder.items : []).map((item: any, index: number) => {
                    const key = `${item.productId || item.productName || "item"}:${item.variantId || ""}:${index}`;
                    return <div key={key} className="flex items-center justify-between gap-3 rounded-lg border p-3"><div><p className="text-xs font-semibold">{item.productName || "Product"}</p><p className="text-[11px] text-slate-500">Ordered: {item.quantity} {item.unit || "kg"}</p></div><input type="number" min="0" max={Number(item.quantity ?? 0)} step="0.01" value={packedQuantities[key] ?? String(item.quantity ?? 0)} onChange={(e) => setPackedQuantities((prev) => ({ ...prev, [key]: e.target.value }))} className="w-28 rounded-md border px-3 py-2 text-right text-sm" /></div>;
                  })}
                </div>
                <div className="rounded-lg border border-slate-200 bg-white p-3">
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Shortage Check</p>
                  {packingPreview.shortageLines > 0 ? (
                    <div className="mt-2 space-y-1 text-xs text-amber-900">
                      <p><span className="font-semibold">{packingPreview.shortageLines}</span> line(s) are short by the quantity you entered.</p>
                      <p>Amount removed from unavailable stock: <span className="font-semibold">₹{packingPreview.shortageValue.toFixed(2)}</span></p>
                      <p>The backend will release the missing quantity from inventory and recalculate the final amount before the order is marked Packed.</p>
                    </div>
                  ) : (
                    <p className="mt-2 text-xs text-emerald-700">No shortage. The full ordered quantity will be confirmed as packed.</p>
                  )}
                  <div className="mt-3 flex items-center justify-between border-t pt-3 text-sm">
                    <span className="font-medium text-slate-700">Final amount</span>
                    <span className="font-bold text-slate-900">₹{packingPreview.finalAmount.toFixed(2)}</span>
                  </div>
                </div>
                <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setSelectedOrder(null)} disabled={saving}>Cancel</Button><Button disabled={saving} className="bg-emerald-600 hover:bg-emerald-700" onClick={finalizePacking}>{saving ? "Saving..." : "Confirm Packed"}</Button></div>
              </CardContent>
            </Card>
          </div>
        )}

        <div id="agri-print-label" className="hidden print:block">
          {Array.from({ length: labelCopies }).map((_, copyIndex) => {
            const orderRef = String(selectedOrder?.orderNumber || selectedOrder?.order_number || selectedOrder?.id || selectedOrder?._id || "ORDER");
            const farm = selectedOrder?.farm || selectedOrder?.farmerProfile || selectedOrder?.sourceFarm || {};
            const farmName = selectedOrder?.farmName || selectedOrder?.farmerName || farm?.name || farm?.farmName || "Farmer";
            const farmAddressValue = selectedOrder?.farmAddress || selectedOrder?.farmLocation?.formattedAddress || selectedOrder?.farmLocation?.address || farm?.address || farm?.farmAddress?.formattedAddress || farm?.farmAddress?.address || [farm?.village, farm?.taluk, farm?.district, farm?.state].filter(Boolean).join(", ");
            const customerName = selectedOrder?.customerName || selectedOrder?.customer?.name || selectedOrder?.shippingAddress?.name || "Customer";
            const customerPhone = selectedOrder?.customerPhone || selectedOrder?.customer?.phone || selectedOrder?.shippingAddress?.phone || "";
            const rawMethod = String(selectedOrder?.paymentMethod || selectedOrder?.payment_method || selectedOrder?.paymentMode || selectedOrder?.paymentType || selectedOrder?.payment?.method || (selectedOrder?.isCOD || selectedOrder?.is_cod || selectedOrder?.cashOnDelivery ? "cash" : "")).trim().toLowerCase().replace(/[ -]+/g, "_");
            const cod = ["cash", "cod", "cash_on_delivery", "cashondelivery", "pay_on_delivery", "pay_later"].includes(rawMethod);
            const online = ["online", "online_payment", "razorpay", "upi", "card", "netbanking", "wallet", "net_banking"].includes(rawMethod);
            const rawStatus = String(selectedOrder?.paymentStatus || selectedOrder?.payment_status || selectedOrder?.payment?.status || selectedOrder?.payment?.paymentStatus || "").trim().toLowerCase().replace(/[ -]+/g, "_");
            const paid = ["paid", "success", "successful", "captured", "completed"].includes(rawStatus);
            const amount = selectedOrder?.finalPayableAmount ?? selectedOrder?.totalAmount ?? selectedOrder?.grandTotal ?? selectedOrder?.payableAmount ?? selectedOrder?.total;
            const labelItems = Array.isArray(selectedOrder?.items) ? selectedOrder.items : [];
            const totalWeight = labelItems.reduce((sum: number, item: any) => sum + Number(item.packedQuantity ?? item.actualPackedQuantity ?? item.quantity ?? 0), 0);
            const qrValue = typeof window !== "undefined" ? window.location.origin + "/delivery/deliveries?orderId=" + encodeURIComponent(String(selectedOrder?.id || selectedOrder?._id || orderRef)) : "";
            return <div key={copyIndex} className="agri-print-label-sheet mx-auto box-border flex w-full flex-col border-2 border-slate-900 px-4 py-3 text-black" style={{ fontFamily: "Arial, sans-serif" }}>
              <header className="border-b border-gray-400 pb-2 text-center">
                <p className="text-2xl font-black tracking-tight text-emerald-800">🌿 AgriConnect</p>
                <p className="text-[8px] font-bold tracking-widest text-gray-600">FARM TO HOME&nbsp; | &nbsp;DELIVERY LABEL</p>
              </header>
              <section className="flex items-center justify-between gap-3 border-b border-gray-400 py-2">
                <div className="min-w-0">
                  <p className="text-[8px] font-extrabold tracking-wider text-gray-600">ORDER NUMBER</p>
                  <p className="break-all text-lg font-black">{orderRef}</p>
                  <p className="text-[7px] text-gray-600">Package / Label ID: PKG-{String(selectedOrder?.id || selectedOrder?._id || orderRef).slice(-8)} &nbsp;|&nbsp; Printed: {new Date().toLocaleString()}</p>
                </div>
                <div className="shrink-0 rounded-xl border border-emerald-300 bg-emerald-50 px-3 py-2 text-center text-emerald-900">
                  <Package className="mx-auto mb-1 h-6 w-6"/>
                  <p className="text-[9px] font-extrabold">Farmer Packing</p><p className="text-[8px]">1 of 1 Package</p>
                </div>
              </section>
              <section className="grid grid-cols-2 gap-3 border-b border-gray-400 py-3">
                <div className="min-w-0 border-r border-gray-300 pr-2">
                  <p className="mb-1 text-[9px] font-extrabold tracking-wide text-gray-600">SOURCE FARM</p>
                  <p className="break-words text-[12px] font-black">{farmName}</p>
                  <p className="break-words text-[10px] leading-snug">{typeof farmAddressValue === "string" ? farmAddressValue : [farmAddressValue?.line1, farmAddressValue?.line2, farmAddressValue?.village, farmAddressValue?.district, farmAddressValue?.state, farmAddressValue?.pincode].filter(Boolean).join(", ")}</p>
                </div>
                <div className="min-w-0 pl-1">
                  <p className="mb-1 text-[9px] font-extrabold tracking-wide text-gray-600">DELIVER TO</p>
                  <p className="break-words text-[12px] font-black">{customerName}</p>
                  {customerPhone && <p className="break-words text-[10px]">☎ {customerPhone}</p>}
                  <p className="break-words text-[10px] leading-snug">⌖ {formatAddress(selectedOrder)}</p>
                </div>
              </section>
              <section className="border-b border-gray-400 py-2">
                <p className="mb-1 text-[9px] font-extrabold tracking-wide text-gray-600">PACKED ITEMS – ACTUAL QUANTITY</p>
                <table className="w-full border-collapse text-[9px]">
                  <thead><tr className="bg-emerald-50"><th className="border border-emerald-200 px-2 py-1 text-left">#</th><th className="border border-emerald-200 px-2 py-1 text-left">Product</th><th className="border border-emerald-200 px-2 py-1 text-center">Qty</th><th className="border border-emerald-200 px-2 py-1 text-center">Weight</th></tr></thead>
                  <tbody>{labelItems.map((item: any, index: number) => <tr key={index}><td className="border border-gray-200 px-2 py-2">{index + 1}</td><td className="border border-gray-200 px-2 py-2"><b>{item.productName || item.name || "Product"}</b><span className="block text-[7px] text-gray-500">Fresh produce</span></td><td className="border border-gray-200 px-2 py-2 text-center">{item.quantity ?? 1}</td><td className="border border-gray-200 px-2 py-2 text-center font-bold">{item.packedQuantity ?? item.actualPackedQuantity ?? item.quantity ?? "—"} {item.unit || "kg"}</td></tr>)}</tbody>
                </table>
                <div className="flex justify-between bg-emerald-50 px-2 py-2 text-[10px] font-extrabold"><span>Total Items: {labelItems.length}</span><span>Total Weight: {totalWeight} kg</span></div>
              </section>
              <section className="flex items-center justify-between gap-3 border-b border-gray-400 py-2">
                <div className="min-w-0"><p className="mb-1 text-[9px] font-extrabold tracking-wide text-gray-600">PAYMENT</p>{cod ? <p className="text-[11px] font-extrabold">COD – Payable on delivery</p> : online && paid ? <p className="text-[11px] font-extrabold">ONLINE PAYMENT – PAID</p> : online ? <p className="text-[10px] font-extrabold">ONLINE PAYMENT – VERIFY PAYMENT STATUS</p> : <p className="text-[10px] font-extrabold">PAYMENT METHOD NOT AVAILABLE – VERIFY</p>}</div>
                {amount != null && Number.isFinite(Number(amount)) && <p className="shrink-0 rounded-lg bg-emerald-50 px-4 py-2 text-lg font-black text-emerald-900">₹{Number(amount).toFixed(2)}</p>}
              </section>
              <section className="grid grid-cols-[1.5fr_0.8fr] items-center gap-3 border-b border-gray-400 py-3">
                <div className="min-w-0 text-center"><p className="mb-2 text-[8px] font-extrabold tracking-widest">UNIQUE ORDER BARCODE · CODE 39</p><Code39Barcode value={orderRef}/></div>
                {includeLabelQr && <div className="flex flex-col items-center border-l border-gray-300 pl-2"><QRCodeSVG value={qrValue} size={82} level="M"/><p className="mt-1 text-center text-[7px] font-extrabold">DELIVERY PARTNER QR</p></div>}
              </section>
              <section className="pt-2"><p className="text-[8px] leading-snug">ⓘ Scan to open the delivery workspace. Login and assignment management authorization are required to access delivery actions and POD.</p><p className="mt-2 rounded-lg bg-emerald-50 px-2 py-2 text-[9px] font-extrabold text-emerald-900">✓ Verify the order reference before handover.</p></section>
            </div>;
          })}
        </div>
        <style jsx global>{`@media print {
          @page { size: ${labelSize === "a6" ? "105mm 148mm" : labelSize === "4x6" ? "4in 6in" : "100mm 150mm"}; margin: 3mm; }
          html, body { width: auto !important; height: auto !important; margin: 0 !important; padding: 0 !important; background: #fff !important; }
          body * { visibility: hidden !important; }
          #agri-print-label, #agri-print-label * { visibility: visible !important; }
          #agri-print-label { display: block !important; position: absolute !important; inset: 0 auto auto 0 !important; width: 100% !important; margin: 0 !important; padding: 0 !important; }
          #agri-print-label .agri-print-label-sheet { width: 100% !important; height: 100% !important; min-height: 0 !important; max-height: 100% !important; overflow: hidden !important; margin: 0 !important; padding: 3mm !important; border: 1.25pt solid #111 !important; border-radius: 0 !important; box-sizing: border-box !important; page-break-after: always; break-after: page; }
          #agri-print-label .agri-print-label-sheet:last-child { page-break-after: auto; break-after: auto; }
          #agri-print-label .agri-print-label-sheet > * { flex-shrink: 0; }
          #agri-print-label .agri-print-label-sheet .mt-3 { margin-top: 2mm !important; }
          #agri-print-label .agri-print-label-sheet .mt-2 { margin-top: 1mm !important; }
          #agri-print-label .agri-print-label-sheet .py-\\[7px\\] { padding-top: 1.2mm !important; padding-bottom: 1.2mm !important; }
          #agri-print-label p { overflow-wrap: anywhere; }
          #agri-print-label svg { max-width: 100% !important; height: auto !important; }
        }`}</style>
    </div>
  );
}
