"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Loader2,
  ShoppingCart,
  Truck,
  ArrowRight,
  Scale,
  Camera,
  XCircle,
  CheckCircle2,
  FileCheck,
  FileText,
  Star as StarIcon,
  MapPin,
  Printer,
} from "lucide-react";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Input } from "../../../components/ui/input";
import { CameraCapture } from "../../../components/farmer/camera-capture";
import { formatPrice } from "../../../lib/utils";
import toast from "react-hot-toast";
import { QRCodeSVG } from "qrcode.react";

const bulkStatusVariant: Record<string, any> = {
  confirmed: "secondary",
  preparing: "warning",
  quality_check: "warning",
  picked_up: "warning",
  dispatched: "warning",
  out_for_delivery: "success",
  delivered: "success",
  cancelled: "destructive",
};

const bulkFlow = ["confirmed", "preparing", "quality_check", "picked_up", "dispatched", "out_for_delivery", "delivered"];

const b2bStatusVariant: Record<string, any> = {
  confirmed: "default",
  preparing: "secondary",
  quality_check: "outline",
  ready_for_pickup: "default",
  picked_up: "warning",
  warehouse_received: "warning",
  dispatched: "default",
  in_transit: "warning",
  delivered: "success",
  completed: "success",
  cancelled: "destructive",
};

const b2bFlow = ["confirmed", "preparing", "quality_check", "ready_for_pickup", "picked_up", "warehouse_received", "in_transit", "delivered", "completed"];

function StatusFilter({
  filter,
  setFilter,
  counts,
}: {
  filter: string;
  setFilter: (f: string) => void;
  counts: { all: number; active: number; completed: number; cancelled: number };
}) {
  const options = [
    { key: "", label: "All" },
    { key: "active", label: "Active" },
    { key: "completed", label: "Completed" },
    { key: "cancelled", label: "Cancelled" },
  ];
  return (
    <div className="mb-4 flex gap-1 rounded-xl bg-slate-100 p-1">
      {options.map((o) => {
        const selected = filter === o.key;
        const count = o.key === "" ? counts.all : counts[o.key as keyof typeof counts];
        return (
          <button
            key={o.key}
            onClick={() => setFilter(o.key)}
            className={`flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition ${
              selected ? "bg-emerald-600 text-white shadow-sm" : "text-slate-600 hover:bg-white/70 hover:text-emerald-700"
            }`}
          >
            {o.label}
            <span
              className={`rounded-full px-2 py-0.5 text-xs font-semibold ${
                selected ? "bg-amber-100 text-amber-700" : "bg-emerald-100 text-emerald-700"
              }`}
            >
              {count}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function B2bTimeline({ status }: { status: string }) {
  if (status === "cancelled") return <p className="text-xs text-red-600">Order cancelled</p>;
  const idx = b2bFlow.indexOf(status);
  return (
    <div className="flex items-center gap-1">
      {b2bFlow.map((s, i) => (
        <div key={s} className="flex items-center">
          <div className={`h-2.5 w-2.5 rounded-full ${i <= idx ? (i === idx ? "bg-emerald-600 ring-2 ring-emerald-200" : "bg-emerald-500") : "bg-gray-200"}`} title={s} />
          {i < b2bFlow.length - 1 && <div className={`h-0.5 w-3 sm:w-5 ${i < idx ? "bg-emerald-500" : "bg-gray-200"}`} />}
        </div>
      ))}
    </div>
  );
}

function InvoiceModal({ order, onClose }: { order: any; onClose: () => void }) {
  const { data, isLoading } = useQuery({
    queryKey: ["b2b", "invoice", order.id],
    queryFn: () => api.get(`/b2b/orders/${order.id}/invoice`),
  });
  const inv = data?.data?.invoice;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <Card className="w-full max-w-lg max-h-[90vh] overflow-y-auto">
        <CardContent className="p-0" onClick={(e) => e.stopPropagation()}>
          {isLoading ? (
            <div className="flex justify-center p-10"><Loader2 className="h-8 w-8 animate-spin text-emerald-600" /></div>
          ) : inv ? (
            <div className="p-5">
              <div className="flex items-center justify-between border-b pb-3">
                <div>
                  <p className="text-lg font-bold">B2B INVOICE</p>
                  <p className="text-xs text-gray-500">{inv.invoiceNumber} · Order {inv.orderNumber}</p>
                </div>
                <FileText className="h-8 w-8 text-emerald-600" />
              </div>
              <div className="mt-3 grid grid-cols-2 gap-3 text-sm">
                <div>
                  <p className="text-xs font-medium text-gray-400">Buyer</p>
                  <p className="font-medium">{inv.buyer?.name || "—"}</p>
                  <p className="text-xs text-gray-500">{inv.buyer?.city}{inv.buyer?.gstin ? ` · GST ${inv.buyer.gstin}` : ""}</p>
                </div>
                <div>
                  <p className="text-xs font-medium text-gray-400">Seller (You)</p>
                  <p className="font-medium">{inv.seller?.name || "—"}</p>
                  <p className="text-xs text-gray-500">{inv.seller?.city}</p>
                </div>
              </div>
              <table className="mt-4 w-full text-sm">
                <thead>
                  <tr className="border-b text-left text-xs text-gray-400">
                    <th className="pb-2">Product</th>
                    <th className="pb-2">Qty</th>
                    <th className="pb-2">Rate</th>
                    <th className="pb-2 text-right">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {inv.items.map((it: any, i: number) => (
                    <tr key={i} className="border-b border-dashed">
                      <td className="py-2">{it.product}{it.quality ? ` (${it.quality})` : ""}</td>
                      <td className="py-2">{it.quantityKg} kg</td>
                      <td className="py-2">₹{it.ratePerKg}</td>
                      <td className="py-2 text-right">₹{it.amount}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="mt-3 space-y-1 text-sm">
                <div className="flex justify-between"><span className="text-gray-500">Subtotal</span><span>₹{inv.subtotal}</span></div>
                <div className="flex justify-between"><span className="text-gray-500">Delivery</span><span>₹{inv.deliveryCharge}</span></div>
                <div className="flex justify-between border-t pt-2 text-base font-bold"><span>Total</span><span>₹{inv.total}</span></div>
              </div>
              <div className="mt-3 rounded-lg bg-gray-50 p-3 text-xs text-gray-500">
                Payment: {inv.paymentMode} · {inv.paymentStatus}{inv.advanceAmount ? ` · advance ₹${inv.advanceAmount}` : ""}
              </div>
            </div>
          ) : (
            <p className="p-10 text-center text-sm text-gray-400">Could not load invoice.</p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function RateBusinessModal({ order, onClose }: { order: any; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [ratings, setRatings] = useState<Record<string, number>>({ paymentReliability: 5, orderAccuracy: 5, communication: 5 });
  const [comment, setComment] = useState("");

  const submit = useMutation({
    mutationFn: (payload: any) => api.post(`/b2b/orders/${order.id}/rate`, payload),
    onSuccess: () => {
      toast.success("Business rated!");
      onClose();
      queryClient.invalidateQueries({ queryKey: ["b2b", "farmer", "orders"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to submit rating"),
  });

  const fields = [
    { key: "paymentReliability", label: "Payment Reliability" },
    { key: "orderAccuracy", label: "Order Accuracy" },
    { key: "communication", label: "Communication" },
  ];

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <Card className="w-full max-w-md">
        <CardContent className="p-0" onClick={(e) => e.stopPropagation()}>
          <div className="space-y-4 p-5">
            <div>
              <p className="text-lg font-semibold">Rate {order.businessInfo?.businessName || "business buyer"}</p>
              <p className="text-sm text-gray-500">Order {order.orderNumber} · {order.productName}</p>
            </div>
            {fields.map((f) => (
              <div key={f.key}>
                <p className="mb-1 text-sm font-medium">{f.label}</p>
                <div className="flex gap-1">
                  {[1, 2, 3, 4, 5].map((n) => (
                    <button key={n} type="button" onClick={() => setRatings({ ...ratings, [f.key]: n })}>
                      <StarIcon className={`h-6 w-6 ${n <= ratings[f.key] ? "fill-yellow-400 text-yellow-400" : "text-gray-300"}`} />
                    </button>
                  ))}
                </div>
              </div>
            ))}
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Comment</label>
              <Input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Optional feedback" />
            </div>
            <div className="flex gap-2">
              <Button variant="outline" className="flex-1" onClick={onClose}>Cancel</Button>
              <Button className="flex-1" disabled={submit.isPending} onClick={() => submit.mutate({ direction: "farmer_to_business", ...ratings, comment })}>
                {submit.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <StarIcon className="mr-2 h-4 w-4" />}
                Submit
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

export default function FarmerBulkOrdersPage() {
  const queryClient = useQueryClient();
  const [targetB2bOrderId, setTargetB2bOrderId] = useState("");
  const [tab, setTab] = useState<"bulk" | "b2b">("bulk");

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const orderId = params.get("orderId") || "";
    if (params.get("tab") === "b2b" || orderId) {
      setTargetB2bOrderId(orderId);
      setTab("b2b");
    }
  }, []);
  const [bulkFilter, setBulkFilter] = useState("");
  const [b2bFilter, setB2bFilter] = useState("");
  const [weighingFor, setWeighingFor] = useState<string | null>(null);
  const [preparedKg, setPreparedKg] = useState<Record<string, string>>({});
  const [evidence, setEvidence] = useState<Record<string, string[]>>({});
  const [cameraOpen, setCameraOpen] = useState<string | boolean>(false);
  const [invoiceFor, setInvoiceFor] = useState<any>(null);
  const [rateFor, setRateFor] = useState<any>(null);
  const [b2bPackedKg, setB2bPackedKg] = useState<Record<string, string>>({});
  const [b2bQualityNotes, setB2bQualityNotes] = useState<Record<string, string>>({});
  const [b2bPrintLabelData, setB2bPrintLabelData] = useState<any | null>(null);
  const b2bPrintQrRef = useRef<HTMLDivElement | null>(null);
  const [eventPackedKg, setEventPackedKg] = useState<Record<string, string>>({});
  const [eventQualityNotes, setEventQualityNotes] = useState<Record<string, string>>({});
  const [eventQualityChecks, setEventQualityChecks] = useState<Record<string, { freshness: boolean; sorting: boolean; packaging: boolean }>>({});

  const { data: bulkData, isLoading: bulkLoading } = useQuery({
    queryKey: ["farmer", "bulk-orders"],
    queryFn: () => api.get("/bulk-orders/orders"),
  });

  const { data: eventFulfillmentData, isLoading: eventFulfillmentLoading } = useQuery({
    queryKey: ["farmer", "event-fulfillments"],
    queryFn: () => api.get("/bulk-orders/event-orders/fulfillments"),
    refetchInterval: 15000,
  });
  const eventFulfillments = eventFulfillmentData?.data?.fulfillments || eventFulfillmentData?.fulfillments || eventFulfillmentData?.data?.data?.fulfillments || [];
  const eventOrders = Object.values((Array.isArray(eventFulfillments) ? eventFulfillments : []).reduce((groups: Record<string, any>, portion: any) => {
    const key = String(portion.requestId || portion.requestNumber || portion.eventOrderId || portion.id);
    if (!groups[key]) groups[key] = { id: `event-${key}`, key, number: portion.requestNumber || portion.requestId || "Event order", portions: [], status: "active", kind: "event" };
    groups[key].portions.push(portion);
    return groups;
  }, {})).map((order: any) => {
    const statuses = order.portions.map((p: any) => String(p.status || "pending_farmer_confirmation"));
    const allCancelled = statuses.every((s: string) => s === "cancelled");
    const completed = statuses.every((s: string) => ["collected", "warehouse_received", "stored"].includes(s));
    return { ...order, status: allCancelled ? "cancelled" : completed ? "delivered" : "active", title: "Customer event order", subtitle: order.portions.map((p: any) => `${p.productName || "Product"} ${p.allocatedQuantityKg} kg`).join(" • ") };
  });
  const updateEventFulfillment = useMutation({
    mutationFn: async (payload: {
      id?: string;
      ids?: string[];
      status: string;
      packedQuantityKg?: number;
      qualityCheck?: string;
      qualityNotes?: string;
      qualityChecklist?: { freshness: boolean; sorting: boolean; packaging: boolean };
    }) => {
      const ids = payload.ids || (payload.id ? [payload.id] : []);
      if (!ids.length) throw new Error("No eligible product portions to update");
      return Promise.all(ids.map((id) => api.put("/bulk-orders/event-orders/fulfillments/" + id + "/status", {
        status: payload.status,
        ...(payload.packedQuantityKg !== undefined ? { packedQuantityKg: payload.packedQuantityKg } : {}),
        ...(payload.qualityCheck ? { qualityCheck: payload.qualityCheck } : {}),
        ...(payload.qualityNotes ? { qualityNotes: payload.qualityNotes } : {}),
        ...(payload.qualityChecklist ? { qualityChecklist: payload.qualityChecklist } : {}),
      })));
    },
    onSuccess: () => {
      toast.success("Event portion status updated");
      queryClient.invalidateQueries({ queryKey: ["farmer", "event-fulfillments"] });
      queryClient.invalidateQueries({ queryKey: ["bulk", "request"] });
    },
    onError: (err: any) => toast.error(err?.message || "Could not update event portion"),
  });

  const { data: b2bData, isLoading: b2bLoading } = useQuery({
    queryKey: ["b2b", "farmer", "orders"],
    queryFn: () => api.get("/b2b/orders"),
    staleTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
    refetchInterval: 15000,
  });
  const b2bOrders = useMemo(() => b2bData?.data?.orders || [], [b2bData]);


  const advanceMutation = useMutation({
    mutationFn: (payload: { id: string; status: string }) => api.put(`/bulk-orders/orders/${payload.id}/status`, { status: payload.status }),
    onSuccess: () => {
      toast.success("Bulk order status updated");
      queryClient.invalidateQueries({ queryKey: ["farmer", "bulk-orders"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to update status"),
  });

  const weighMutation = useMutation({
    mutationFn: (payload: { id: string; preparedKg: number; evidence?: string[] }) =>
      api.put(`/bulk-orders/orders/${payload.id}/weigh`, payload),
    onSuccess: () => {
      toast.success("Weight recorded. Buyer has been notified of the adjustment.");
      setWeighingFor(null);
      setPreparedKg({});
      queryClient.invalidateQueries({ queryKey: ["farmer", "bulk-orders"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to record weight"),
  });

  const updateB2bMutation = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: any }) => api.put(`/b2b/orders/${id}/status`, payload),
    onSuccess: (res: any) => {
      toast.success(res?.message || "Order updated");
      queryClient.invalidateQueries({ queryKey: ["b2b", "farmer", "orders"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to update order"),
  });

  useEffect(() => {
    if (!b2bPrintLabelData) return;
    const timer = window.setTimeout(() => {
      const order = b2bPrintLabelData;
      const esc = (value: unknown) =>
        String(value ?? "—").replace(/[&<>"']/g, (character) =>
          ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character] as string)
        );
      const orderId = String(order.id || order._id || order.orderId || "");
      const orderNumber = String(order.orderNumber || orderId || "B2B order");
      const businessName = String(order.businessInfo?.businessName || order.businessName || "Business buyer");
      const farmerName = String(order.farmerInfo?.farmName || order.farmName || order.farmerName || "Farm supplier");
      const productName = String(order.productName || "Produce");
      const orderedQuantity = Number(order.quantityKg || 0);
      const packedQuantity = Number(order.packedQuantityKg ?? order.quantityKg ?? 0);
      const deliveryAddress = order.deliveryAddress;
      const addressText = typeof deliveryAddress === "string"
        ? deliveryAddress
        : [
            deliveryAddress?.addressLine1,
            deliveryAddress?.addressLine2,
            deliveryAddress?.locality,
            deliveryAddress?.city,
            deliveryAddress?.district,
            deliveryAddress?.state,
            deliveryAddress?.postalCode,
          ].filter(Boolean).join(", ");
      const destination = [addressText, order.deliveryCity, order.deliveryDistrict].filter(Boolean).join(", ");
      const qr = b2bPrintQrRef.current?.querySelector("svg")?.outerHTML || "";
      const printWindow = window.open("", "_blank", "width=720,height=900");
      if (!printWindow) {
        toast.error("Please allow pop-ups to print the B2B package label.");
        setB2bPrintLabelData(null);
        return;
      }

      printWindow.document.write(`<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>AgriConnect B2B Label ${esc(orderNumber)}</title>
  <style>
    * { box-sizing: border-box; }
    body { margin: 0; padding: 12px; color: #111827; font-family: Arial, sans-serif; }
    .label { width: 100%; max-width: 390px; margin: 0 auto; padding: 14px; border: 1.5px solid #111827; border-radius: 8px; }
    .brand { color: #047857; font-size: 18px; font-weight: 800; text-align: center; letter-spacing: .4px; }
    .subtitle { margin-top: 3px; color: #475569; font-size: 9px; text-align: center; letter-spacing: .7px; }
    .rule { margin: 12px 0; border-top: 1px solid #cbd5e1; }
    .eyebrow { margin: 9px 0 3px; color: #64748b; font-size: 8px; font-weight: 700; letter-spacing: .7px; }
    .order { font-size: 17px; font-weight: 800; }
    .value { font-size: 12px; line-height: 1.45; overflow-wrap: anywhere; }
    .product { margin-top: 10px; padding: 10px; border: 1px solid #d1fae5; border-radius: 7px; background: #ecfdf5; }
    .product-name { font-size: 16px; font-weight: 800; }
    .qty { margin-top: 5px; font-size: 13px; font-weight: 700; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .qr { margin-top: 14px; padding-top: 10px; border-top: 1px solid #cbd5e1; text-align: center; }
    .qr svg { width: 104px; height: 104px; }
    .muted { margin-top: 4px; color: #64748b; font-size: 8px; line-height: 1.4; }
    @media print { body { padding: 0; } .label { max-width: 390px; } }
  </style>
</head>
<body>
  <main class="label">
    <div class="brand">AGRICONNECT</div>
    <div class="subtitle">BUSINESS ORDER · FARM PICKUP LABEL</div>
    <div class="rule"></div>
    <div class="eyebrow">B2B ORDER NUMBER</div>
    <div class="order">${esc(orderNumber)}</div>
    <div class="grid">
      <div><div class="eyebrow">BUSINESS</div><div class="value">${esc(businessName)}</div></div>
      <div><div class="eyebrow">FARM / SUPPLIER</div><div class="value">${esc(farmerName)}</div></div>
    </div>
    <div class="product">
      <div class="product-name">${esc(productName)}</div>
      <div class="qty">Packed: ${esc(packedQuantity)} kg</div>
      <div class="muted">Ordered quantity: ${esc(orderedQuantity)} kg · Quality: ${esc(order.qualityGrade || "As agreed")}</div>
    </div>
    ${destination ? '<div class="eyebrow">DELIVERY DESTINATION</div><div class="value">' + esc(destination) + '</div>' : ""}
    ${order.requiredDate || order.scheduledDeliveryDate ? '<div class="eyebrow">REQUIRED DELIVERY DATE</div><div class="value">' + esc(order.requiredDate || String(order.scheduledDeliveryDate).slice(0, 10)) + '</div>' : ""}
    <div class="qr">
      ${qr}
      <div class="value"><b>ORDER PICKUP QR</b></div>
      <div class="muted">Scan to open the delivery workspace. Authorized login and order assignment are required for pickup actions.</div>
      <div class="muted">Verify the B2B order number and packed quantity before collection.</div>
    </div>
  </main>
  <script>window.onload = () => window.print();</script>
</body>
</html>`);
      printWindow.document.close();
      setB2bPrintLabelData(null);
    }, 120);
    return () => window.clearTimeout(timer);
  }, [b2bPrintLabelData]);

  useEffect(() => {
    if (!targetB2bOrderId) return;
    setTab("b2b");
    // A deep-linked order must never be hidden by a previously selected filter.
    setB2bFilter("");
    if (b2bLoading) return;

    const matchingOrder = b2bOrders.find((order: any) =>
      String(order.id || order._id || order.orderId || "") === targetB2bOrderId
    );
    if (!matchingOrder) return;

    // Wait for the B2B tab and its order cards to render before scrolling.
    let secondFrame = 0;
    const firstFrame = window.requestAnimationFrame(() => {
      secondFrame = window.requestAnimationFrame(() => {
        const target = document.getElementById("b2b-order-" + targetB2bOrderId);
        target?.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });
    return () => {
      window.cancelAnimationFrame(firstFrame);
      if (secondFrame) window.cancelAnimationFrame(secondFrame);
    };
  }, [targetB2bOrderId, b2bLoading, b2bOrders]);

  if (bulkLoading || b2bLoading || eventFulfillmentLoading) {
    return (
      <div className="flex h-40 items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-emerald-600" />
      </div>
    );
  }

  const orders = (bulkData?.data?.orders || []).map((o: any) => ({
    id: o.id,
    number: o.orderNumber,
    title: o.buyerName || "Buyer",
    subtitle: (o.items || []).map((i: any) => `${i.name} ${i.quantityKg} kg`).join(" • "),
    total: o.totalAmount,
    status: o.status,
    orderedKg: (o.items || []).reduce((s: number, i: any) => s + Number(i.quantityKg || 0), 0),
    preparedKg: o.preparedKg,
    weightDiffKg: o.preparedKg != null ? o.preparedKg - (o.items || []).reduce((s: number, i: any) => s + Number(i.quantityKg || 0), 0) : null,
    evidence: o.evidence || [],
    meta: `${o.purpose ? `${o.purpose} • ` : ""}${o.requestedDeliveryDate || ""}${o.deliveryMethod ? ` • ${o.deliveryMethod.replace(/_/g, " ")}` : ""}`,
  }));
  const allBulkOrders = [...orders, ...eventOrders];

  const filterBulk = (list: any[]) => {
    if (bulkFilter === "active") return list.filter((o) => !["delivered", "completed", "cancelled"].includes(o.status));
    if (bulkFilter === "completed") return list.filter((o) => ["delivered", "completed"].includes(o.status));
    if (bulkFilter === "cancelled") return list.filter((o) => o.status === "cancelled");
    return list;
  };

  const filterB2b = (list: any[]) => {
    if (b2bFilter === "active") return list.filter((o) => ["confirmed", "preparing", "quality_check", "ready_for_pickup", "picked_up", "warehouse_received", "dispatched", "in_transit", "delivered"].includes(o.status));
    if (b2bFilter === "completed") return list.filter((o) => o.status === "completed");
    if (b2bFilter === "cancelled") return list.filter((o) => o.status === "cancelled");
    return list;
  };

  const visibleOrders = filterBulk(allBulkOrders);
  const visibleB2bOrders = filterB2b(b2bOrders);



  const nextOfB2b = (status: string) => {
    const i = b2bFlow.indexOf(status);
    return i >= 0 && i < b2bFlow.length - 1 ? b2bFlow[i + 1] : null;
  };

  const sectionClass = "rounded-3xl border bg-white p-6";
  const headingClass = "flex items-center gap-3 text-xl font-bold text-slate-900";
  const countClass = "text-sm text-slate-500";

  return (
    <>
      {b2bPrintLabelData && (
        <div aria-hidden="true" style={{ position: "fixed", left: "-10000px", top: 0 }}>
          <div ref={b2bPrintQrRef}>
            <QRCodeSVG
              value={typeof window !== "undefined"
                ? window.location.origin + "/delivery/deliveries?orderId=" + encodeURIComponent(String(b2bPrintLabelData.id || b2bPrintLabelData._id || b2bPrintLabelData.orderId || ""))
                : ""}
              size={160}
              level="M"
            />
          </div>
        </div>
      )}
    <div className="space-y-6">
      <div className="flex items-center gap-2">
        <ShoppingCart className="h-6 w-6 text-emerald-600" />
        <h1 className="text-2xl font-bold">Bulk &amp; B2B Orders</h1>
      </div>
      <p className="text-sm text-gray-500">Confirmed orders you won through offers. Manage weight, quality proof and delivery from here.</p>

      {/* Tabs like harvested / pre-harvest */}
      <div className="flex gap-1 rounded-xl bg-slate-100 p-1">
        <button
          onClick={() => setTab("bulk")}
          className={`flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-sm font-medium transition ${
            tab === "bulk" ? "bg-emerald-600 text-white shadow-sm" : "text-slate-600 hover:bg-white/70 hover:text-emerald-700"
          }`}
        >
          <Truck className="h-4 w-4" />
          Bulk Orders
          {allBulkOrders.length > 0 && (
            <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${tab === "bulk" ? "bg-white/20 text-white" : "bg-purple-100 text-purple-700"}`}>{allBulkOrders.length}</span>
          )}
        </button>
        <button
          onClick={() => setTab("b2b")}
          className={`flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-sm font-medium transition ${
            tab === "b2b" ? "bg-emerald-600 text-white shadow-sm" : "text-slate-600 hover:bg-white/70 hover:text-emerald-700"
          }`}
        >
          <ShoppingCart className="h-4 w-4" />
          B2B Orders
          {b2bOrders.length > 0 && (
            <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-semibold text-emerald-700">{b2bOrders.length}</span>
          )}
        </button>
      </div>

      {/* Bulk Orders section */}
      {tab === "bulk" && (
        <section className={sectionClass}>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-purple-100">
                <Truck className="h-5 w-5 text-purple-600" />
              </span>
              <div>
                <h2 className="text-base font-semibold text-slate-900">Bulk Orders</h2>
                <p className="text-xs text-slate-500">Customer event orders and accepted bulk offers</p>
              </div>
            </div>
            <Badge variant="outline">{allBulkOrders.length} total order(s)</Badge>
          </div>

          <StatusFilter
            filter={bulkFilter}
            setFilter={setBulkFilter}
            counts={{
              all: orders.length + eventOrders.length,
              active: orders.filter((o: any) => !["delivered", "completed", "cancelled"].includes(String(o.status || "").toLowerCase())).length + eventOrders.filter((o: any) => !["delivered", "completed", "cancelled"].includes(String(o.status || "").toLowerCase())).length,
              completed: orders.filter((o: any) => ["delivered", "completed"].includes(String(o.status || "").toLowerCase())).length + eventOrders.filter((o: any) => ["delivered", "completed"].includes(String(o.status || "").toLowerCase())).length,
              cancelled: orders.filter((o: any) => String(o.status || "").toLowerCase() === "cancelled").length + eventOrders.filter((o: any) => String(o.status || "").toLowerCase() === "cancelled").length,
            }}
          />

          {visibleOrders.length === 0 ? (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed py-12 text-center">
              <Truck className="h-9 w-9 text-gray-300" />
              <p className="mt-3 font-medium text-gray-600">No bulk orders yet</p>
              <p className="text-sm text-gray-400">Once a buyer accepts your bulk offer, it shows up here.</p>
            </div>
          ) : (
            <div className="space-y-3">
              {visibleOrders.filter((o: any) => o.kind === "event").map((order: any) => (
                <Card key={order.id} className="border-amber-200">
                  <CardContent className="space-y-3 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2"><Badge variant="outline">Customer event order</Badge><p className="font-semibold">{order.number}</p></div>
                        <p className="mt-1 text-sm text-muted-foreground">{order.portions.length} product portion(s) · {order.portions.map((p: any) => `${p.productName || "Product"} ${p.allocatedQuantityKg} kg`).join(" • ")}</p>
                      </div>
                      <div className="flex flex-wrap items-center justify-end gap-2">
                        <Badge variant={order.status === "cancelled" ? "destructive" : order.status === "delivered" ? "success" : "secondary"}>{order.status === "delivered" ? "completed" : order.status}</Badge>
                        {(() => {
                          const pending = order.portions.filter((p: any) => String(p.status || "pending_farmer_confirmation") === "pending_farmer_confirmation");
                          const ids = pending.map((p: any) => p.id);
                          const label = pending.length
                            ? (pending.length === order.portions.length ? "Confirm All Products" : `Confirm ${pending.length} Remaining Product(s)`)
                            : null;
                          return label ? (
                            <Button size="sm" disabled={updateEventFulfillment.isPending} onClick={() => updateEventFulfillment.mutate({ ids, status: "accepted" })}>{label}</Button>
                          ) : null;
                        })()}
                      </div>
                    </div>
                    <div className="space-y-2">
                      {order.portions.map((portion: any) => {
                        const status = String(portion.status || "pending_farmer_confirmation");
                        const allocatedKg = Number(portion.allocatedQuantityKg || 0);
                        const packedInput = eventPackedKg[portion.id] ?? String(portion.packedQuantityKg ?? allocatedKg);
                        const packedKg = Number(packedInput);
                        const quantityMatches = packedKg > 0 && Math.abs(packedKg - allocatedKg) <= 0.01;
                        const checks = eventQualityChecks[portion.id] || { freshness: false, sorting: false, packaging: false };
                        const qualityPassed = checks.freshness && checks.sorting && checks.packaging;
                        const updateCheck = (key: "freshness" | "sorting" | "packaging", checked: boolean) => {
                          setEventQualityChecks((previous) => ({
                            ...previous,
                            [portion.id]: {
                              ...(previous[portion.id] || { freshness: false, sorting: false, packaging: false }),
                              [key]: checked,
                            },
                          }));
                        };
                        return (
                          <div key={portion.id} className="flex flex-col gap-3 rounded-xl border bg-slate-50/70 p-3">
                            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                              <div>
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="font-medium">{portion.productName || "Product"}</span>
                                  <span className="text-sm text-slate-600">{allocatedKg} kg allocated</span>
                                  <Badge variant={status === "cancelled" || status === "warehouse_rejected" ? "destructive" : ["ready_for_collection", "collected", "warehouse_received", "stored"].includes(status) ? "success" : "secondary"}>{status.replace(/_/g, " ")}</Badge>
                                </div>
                                <p className="mt-1 text-xs text-muted-foreground">{portion.farmName || "Your farm"}</p>
                                {portion.packedQuantityKg != null && (
                                  <p className="mt-1 text-xs text-slate-500">Packed: {portion.packedQuantityKg} kg · Farmer quality check: {portion.qualityCheck || "not recorded"}</p>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-2">
                                {status === "accepted" && (
                                  <Button size="sm" disabled={updateEventFulfillment.isPending} onClick={() => updateEventFulfillment.mutate({ id: portion.id, status: "packing" })}>Start Packing</Button>
                                )}
                                {status === "packed" && (
                                  <Button size="sm" disabled={updateEventFulfillment.isPending} onClick={() => updateEventFulfillment.mutate({ id: portion.id, status: "ready_for_collection" })}>Ready for Pickup</Button>
                                )}
                                {status === "ready_for_collection" && <Badge variant="success">Awaiting pickup team</Badge>}
                                {status === "collected" && <Badge variant="secondary">Collected by pickup team</Badge>}
                                {status === "warehouse_received" && <Badge variant="secondary">Received at warehouse</Badge>}
                                {status === "stored" && <Badge variant="success">Quality approved and stored</Badge>}
                              </div>
                            </div>

                            {status === "packing" && (
                              <div className="space-y-3 rounded-lg border border-amber-200 bg-white p-3">
                                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                                  <div>
                                    <label className="mb-1 block text-xs font-medium text-slate-600">Actual packed quantity (kg)</label>
                                    <Input
                                      type="number"
                                      min="0.01"
                                      step="0.01"
                                      value={packedInput}
                                      onChange={(e) => setEventPackedKg((previous) => ({ ...previous, [portion.id]: e.target.value }))}
                                      placeholder="Enter packed kg"
                                    />
                                    <p className="mt-1 text-xs text-slate-500">Required allocation: {allocatedKg} kg</p>
                                  </div>
                                  <div>
                                    <label className="mb-1 block text-xs font-medium text-slate-600">Packing / quality notes (optional)</label>
                                    <Input
                                      value={eventQualityNotes[portion.id] ?? portion.qualityNotes ?? ""}
                                      onChange={(e) => setEventQualityNotes((previous) => ({ ...previous, [portion.id]: e.target.value }))}
                                      placeholder="Record any observations"
                                    />
                                  </div>
                                </div>
                                <div className="space-y-2">
                                  <p className="text-xs font-semibold text-slate-700">Farmer quality checklist</p>
                                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                                    <label className="flex items-center gap-2 text-xs text-slate-700">
                                      <input type="checkbox" className="h-4 w-4 rounded border-slate-300 text-emerald-600" checked={checks.freshness} onChange={(e) => updateCheck("freshness", e.target.checked)} />
                                      Freshness and damage checked
                                    </label>
                                    <label className="flex items-center gap-2 text-xs text-slate-700">
                                      <input type="checkbox" className="h-4 w-4 rounded border-slate-300 text-emerald-600" checked={checks.sorting} onChange={(e) => updateCheck("sorting", e.target.checked)} />
                                      Products sorted and cleaned
                                    </label>
                                    <label className="flex items-center gap-2 text-xs text-slate-700">
                                      <input type="checkbox" className="h-4 w-4 rounded border-slate-300 text-emerald-600" checked={checks.packaging} onChange={(e) => updateCheck("packaging", e.target.checked)} />
                                      Correct weight and packaging sealed
                                    </label>
                                  </div>
                                </div>
                                {!quantityMatches && (
                                  <p className="text-xs font-medium text-amber-700">Packed quantity must match the allocated quantity ({allocatedKg} kg). Correct the weight before completing packing.</p>
                                )}
                                {!qualityPassed && (
                                  <p className="text-xs text-slate-500">Complete all three quality checks before finishing packing.</p>
                                )}
                                <div className="flex justify-end">
                                  <Button
                                    size="sm"
                                    disabled={!quantityMatches || !qualityPassed || updateEventFulfillment.isPending}
                                    onClick={() => updateEventFulfillment.mutate({
                                      id: portion.id,
                                      status: "packed",
                                      packedQuantityKg: packedKg,
                                      qualityCheck: "passed",
                                      qualityNotes: eventQualityNotes[portion.id] || undefined,
                                      qualityChecklist: checks,
                                    })}
                                  >
                                    <CheckCircle2 className="mr-1.5 h-4 w-4" /> Complete Packing &amp; Quality Check
                                  </Button>
                                </div>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </CardContent>
                </Card>
              ))}
              {visibleOrders.filter((o: any) => o.kind !== "event").map((o: any) => {
                const hasWeighed = o.preparedKg != null;
                const canWeigh = ["confirmed", "preparing", "quality_check"].includes(o.status);
                return (
                  <Card
                    key={o.id}
                    id={targetB2bOrderId && String(o.id || o._id || o.orderId || "") === targetB2bOrderId ? "b2b-order-" + targetB2bOrderId : undefined}
                    className={targetB2bOrderId && String(o.id || o._id || o.orderId || "") === targetB2bOrderId ? "border-2 border-emerald-500 bg-emerald-50/30 shadow-md ring-2 ring-emerald-100" : undefined}
                  >
                    <CardContent className="space-y-3 p-4">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Truck className="h-4 w-4 text-emerald-600" />
                          <p className="font-medium">{o.number}</p>
                          <Badge variant="outline">Event</Badge>
                          {hasWeighed && <Badge variant="success"><Scale className="mr-1 h-3 w-3" /> Weighed</Badge>}
                        </div>
                        <Badge variant={bulkStatusVariant[o.status] || "secondary"}>{o.status.replace(/_/g, " ")}</Badge>
                      </div>
                      <p className="text-sm font-medium text-gray-800">{o.title}</p>
                      <p className="text-sm text-gray-600">{o.subtitle}</p>
                      {o.meta ? <p className="text-xs text-gray-500">{o.meta}</p> : null}

                      <div className="grid gap-2 rounded-lg bg-slate-50 p-3 sm:grid-cols-3">
                        <div className="text-center">
                          <p className="text-[11px] uppercase tracking-wide text-slate-400">Ordered</p>
                          <p className="text-lg font-bold text-slate-700">{o.orderedKg} kg</p>
                        </div>
                        <div className="text-center">
                          <p className="text-[11px] uppercase tracking-wide text-slate-400">Prepared</p>
                          <p className="text-lg font-bold text-blue-700">{o.preparedKg != null ? `${o.preparedKg} kg` : "—"}</p>
                        </div>
                        <div className="text-center">
                          <p className="text-[11px] uppercase tracking-wide text-slate-400">Difference</p>
                          <p className={`text-lg font-bold ${o.weightDiffKg == null ? "text-slate-400" : o.weightDiffKg < 0 ? "text-red-600" : o.weightDiffKg > 0 ? "text-amber-600" : "text-emerald-600"}`}>
                            {o.weightDiffKg == null ? "—" : `${o.weightDiffKg > 0 ? "+" : ""}${o.weightDiffKg} kg`}
                          </p>
                        </div>
                      </div>

                      {hasWeighed && o.evidence && o.evidence.length > 0 && (
                        <div className="flex flex-wrap gap-2">
                          {o.evidence.map((p: string, i: number) => (
                            <img key={i} src={p} alt="evidence" className="h-16 w-16 rounded-lg border object-cover" />
                          ))}
                        </div>
                      )}

                      {canWeigh && (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <Button size="sm" variant="outline" onClick={() => setWeighingFor(weighingFor === o.id ? null : o.id)}>
                            <Scale className="mr-1.5 h-4 w-4" />
                            {weighingFor === o.id ? "Close" : hasWeighed ? "Update Weight & Proof" : "Record Weight & Proof"}
                          </Button>
                          {!["delivered", "cancelled"].includes(o.status) && (
                            <Button
                              size="sm"
                              disabled={advanceMutation.isPending}
                              onClick={() => {
                                const idx = bulkFlow.indexOf(o.status);
                                advanceMutation.mutate({ id: o.id, status: bulkFlow[Math.min(idx + 1, bulkFlow.length - 1)] });
                              }}
                            >
                              Mark {bulkFlow[Math.min(bulkFlow.indexOf(o.status) + 1, bulkFlow.length - 1)].replace(/_/g, " ")}
                              <ArrowRight className="ml-1.5 h-4 w-4" />
                            </Button>
                          )}
                        </div>
                      )}

                      {weighingFor === o.id && (
                        <div className="rounded-md border bg-white p-3">
                          <div className="grid gap-3 sm:grid-cols-2">
                            <div className="space-y-1">
                              <label className="text-xs font-medium text-gray-500">Prepared weight (kg) *</label>
                              <input
                                type="number"
                                min="0.1"
                                step="0.1"
                                className="h-9 w-full rounded-md border border-gray-200 px-2 text-sm"
                                placeholder={String(o.orderedKg)}
                                value={preparedKg[o.id] ?? ""}
                                onChange={(e) => setPreparedKg({ ...preparedKg, [o.id]: e.target.value })}
                              />
                            </div>
                            <div className="space-y-1">
                              <label className="text-xs font-medium text-gray-500">Photo proof (weight / packaging)</label>
                              <div className="flex flex-wrap items-center gap-2">
                                {(evidence[o.id] || []).map((p, i) => (
                                  <div key={i} className="relative h-14 w-14 overflow-hidden rounded-lg border">
                                    <img src={p} alt="proof" className="h-full w-full object-cover" />
                                    <button
                                      type="button"
                                      onClick={() => setEvidence({ ...evidence, [o.id]: (evidence[o.id] || []).filter((_, x) => x !== i) })}
                                      className="absolute right-0.5 top-0.5 rounded-full bg-red-500 p-0.5 text-white"
                                      aria-label="remove"
                                    >
                                      <XCircle className="h-3 w-3" />
                                    </button>
                                  </div>
                                ))}
                                <button
                                  type="button"
                                  onClick={() => setCameraOpen(o.id)}
                                  className="flex h-14 w-14 flex-col items-center justify-center gap-0.5 rounded-lg border border-dashed text-gray-400 hover:border-emerald-400 hover:text-emerald-600"
                                >
                                  <Camera className="h-4 w-4" />
                                  <span className="text-[10px]">Add</span>
                                </button>
                              </div>
                            </div>
                          </div>
                          <div className="mt-3 flex items-center justify-between gap-2">
                            <p className="text-xs text-gray-400">The buyer can accept or reject the weight adjustment.</p>
                            <Button
                              size="sm"
                              disabled={!preparedKg[o.id] || Number(preparedKg[o.id]) <= 0 || weighMutation.isPending}
                              onClick={() =>
                                weighMutation.mutate({
                                  id: o.id,
                                  preparedKg: Number(preparedKg[o.id]),
                                  evidence: evidence[o.id],
                                })
                              }
                            >
                              {weighMutation.isPending ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <FileCheck className="mr-1.5 h-4 w-4" />}
                              Save Weight
                            </Button>
                          </div>
                        </div>
                      )}
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* B2B Orders section */}
      {tab === "b2b" && (
        <section className={sectionClass}>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-100">
                <ShoppingCart className="h-5 w-5 text-emerald-600" />
              </span>
              <div>
                <h2 className="text-base font-semibold text-slate-900">B2B Orders</h2>
                <p className="text-xs text-slate-500">Confirmed orders from business buyers</p>
              </div>
            </div>
            <Badge variant="outline">{b2bOrders.length} total order(s)</Badge>
          </div>

          <StatusFilter
            filter={b2bFilter}
            setFilter={setB2bFilter}
            counts={{
              all: b2bOrders.length,
              active: b2bOrders.filter((o: any) => ["confirmed", "preparing", "quality_check", "ready_for_pickup", "picked_up", "warehouse_received", "dispatched", "in_transit", "delivered"].includes(o.status)).length,
              completed: b2bOrders.filter((o: any) => o.status === "completed").length,
              cancelled: b2bOrders.filter((o: any) => o.status === "cancelled").length,
            }}
          />

          {visibleB2bOrders.length === 0 ? (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed py-12 text-center">
              <ShoppingCart className="h-9 w-9 text-gray-300" />
              <p className="mt-3 font-medium text-gray-600">No B2B orders yet</p>
              <p className="text-sm text-gray-400">Browse Business RFQs and submit quotes to get orders.</p>
            </div>
          ) : (
            <div className="space-y-3">
              {visibleB2bOrders.map((o: any) => {
                const next = nextOfB2b(o.status);
                return (
                  <Card
                    key={String(o.id || o._id || o.orderId || o.orderNumber)}
                    id={targetB2bOrderId && String(o.id || o._id || o.orderId || "") === targetB2bOrderId ? "b2b-order-" + targetB2bOrderId : undefined}
                    className={targetB2bOrderId && String(o.id || o._id || o.orderId || "") === targetB2bOrderId ? "scroll-mt-24 border-2 border-emerald-500 bg-emerald-50/40 shadow-lg ring-2 ring-emerald-100" : "scroll-mt-24"}
                  >
                    <CardContent className="space-y-3 p-4">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <p className="font-medium">{o.orderNumber || o.id}</p>
                            <Badge variant={b2bStatusVariant[o.status] || "secondary"}>{o.status.replace(/_/g, " ")}</Badge>
                            {o.isReplacementSupply ? <Badge variant="outline">Replacement supply</Badge> : null}
                            {o.qualityGrade ? <Badge variant="outline">{o.qualityGrade}</Badge> : null}
                          </div>
                          <p className="text-sm text-gray-500">
                            {o.productName} · {o.quantityKg} kg · ₹{o.pricePerKg}/kg · {(o.businessInfo || {})?.businessName || "Business buyer"}
                          </p>
                          {o.isReplacementSupply && (
                            <p className="mt-1 text-xs font-medium text-indigo-700">
                              Replacement for contract {o.contractNumber || "—"} · covers {o.replacementForShortageKg ?? o.quantityKg} kg shortage
                              {o.scheduledDeliveryDate ? ` · delivery ${String(o.scheduledDeliveryDate).slice(0, 10)}` : ""}
                            </p>
                          )}
                        </div>
                        <div className="text-right">
                          <p className="text-lg font-bold text-emerald-600">{formatPrice(o.totalAmount)}</p>
                          <p className="text-xs text-gray-400">
                            {o.deliveryCharge ? `incl. ₹${o.deliveryCharge} delivery` : ""} · {o.paymentMode} · {o.paymentStatus}
                          </p>
                        </div>
                      </div>

                      <B2bTimeline status={o.status} />

                      <div className="flex flex-wrap gap-3 text-xs text-gray-500">
                        {o.deliveryCity ? <span className="flex items-center gap-1"><MapPin className="h-3.5 w-3.5" /> {o.deliveryCity}</span> : null}
                        {o.requiredDate ? <span>required {o.requiredDate}{o.deliveryTimeSlot ? ` (${o.deliveryTimeSlot})` : ""}</span> : null}
                        <span className="flex items-center gap-1"><Truck className="h-3.5 w-3.5" /> {(o.deliveryMethod || "").replace(/_/g, " ")}</span>
                        <span>started {new Date(o.startedAt).toLocaleDateString()}</span>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {o.status === "preparing" && (
                          <div className="flex flex-wrap items-end gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
                            <div className="min-w-[140px]">
                              <label className="mb-1 block text-xs font-medium text-slate-600">Actual packed quantity (kg)</label>
                              <Input type="number" min="0.01" step="0.01" value={b2bPackedKg[o.id] ?? String(o.quantityKg ?? "")} onChange={(e) => setB2bPackedKg((prev) => ({ ...prev, [o.id]: e.target.value }))} placeholder="Packed kg" />
                            </div>
                            <div className="min-w-[180px] flex-1">
                              <label className="mb-1 block text-xs font-medium text-slate-600">Packing / quality notes (optional)</label>
                              <Input value={b2bQualityNotes[o.id] || ""} onChange={(e) => setB2bQualityNotes((prev) => ({ ...prev, [o.id]: e.target.value }))} placeholder="Notes about packed produce" />
                            </div>
                            <Button size="sm" disabled={Number(b2bPackedKg[o.id] ?? o.quantityKg ?? 0) <= 0 || updateB2bMutation.isPending} onClick={() => updateB2bMutation.mutate({ id: o.id, payload: { status: "quality_check", packedQuantityKg: Number(b2bPackedKg[o.id]), qualityNotes: b2bQualityNotes[o.id] || undefined } })}>
                              <CheckCircle2 className="mr-1.5 h-4 w-4" /> Record Packing & Start Quality Check
                            </Button>
                          </div>
                        )}
                        {o.status === "quality_check" && (
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-xs text-slate-600">Packed: {o.packedQuantityKg ?? "Not recorded"} kg</span>
                            <Button size="sm" disabled={updateB2bMutation.isPending || !o.packedQuantityKg || o.qualityCheck === "passed"} onClick={() => updateB2bMutation.mutate({ id: o.id, payload: { status: "quality_check", qualityCheck: "passed", qualityNotes: b2bQualityNotes[o.id] || o.qualityNotes } })}>
                              <CheckCircle2 className="mr-1.5 h-4 w-4" /> Pass Quality Check
                            </Button>
                            <Button size="sm" variant="outline" className="text-red-600" disabled={updateB2bMutation.isPending} onClick={() => updateB2bMutation.mutate({ id: o.id, payload: { status: "quality_check", qualityCheck: "failed", qualityNotes: b2bQualityNotes[o.id] || o.qualityNotes } })}>
                              Mark Quality Failed
                            </Button>
                            {o.qualityCheck === "passed" && (
                              <>
                                <Button size="sm" variant="outline" onClick={() => setB2bPrintLabelData(o)}>
                                  <Printer className="mr-1.5 h-4 w-4" /> Print / Reprint B2B Label
                                </Button>
                                <Button size="sm" disabled={updateB2bMutation.isPending} onClick={() => updateB2bMutation.mutate({ id: o.id, payload: { status: "ready_for_pickup" } })}>
                                  Ready for Pickup
                                </Button>
                              </>
                            )}
                          </div>
                        )}
                        {next && o.status === "confirmed" && (
                          <Button size="sm" onClick={() => updateB2bMutation.mutate({ id: o.id, payload: { status: next } })}>
                            Mark {next.replace(/_/g, " ")}
                          </Button>
                        )}
                        {o.status === "ready_for_pickup" && (
                          <div className="flex flex-wrap items-center gap-2">
                            {o.qualityCheck === "passed" && (
                              <Button size="sm" variant="outline" onClick={() => setB2bPrintLabelData(o)}>
                                <Printer className="mr-1.5 h-4 w-4" /> Reprint B2B Label
                              </Button>
                            )}
                            <p className="rounded-md bg-amber-50 px-3 py-2 text-xs font-medium text-amber-800">
                              Ready for pickup · Waiting for warehouse pickup-team assignment. The farmer cannot mark this order picked up.
                            </p>
                          </div>
                        )}
                        {["picked_up", "warehouse_received", "in_transit"].includes(o.status) && (
                          <p className="rounded-md bg-slate-50 px-3 py-2 text-xs text-slate-600">
                            Logistics update pending · This stage must be updated by the assigned pickup team or warehouse.
                          </p>
                        )}
                        {o.status === "confirmed" && (
                          <Button size="sm" variant="outline" className="text-red-600" onClick={() => updateB2bMutation.mutate({ id: o.id, payload: { status: "cancelled" } })}>
                            <XCircle className="mr-1.5 h-4 w-4" /> Cancel Order
                          </Button>
                        )}
                        {(o.status === "delivered" || o.status === "completed") && (
                          <>
                            <Button size="sm" variant="outline" onClick={() => setInvoiceFor(o)}>
                              <FileText className="mr-1.5 h-4 w-4" /> Invoice
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => setRateFor(o)}>
                              <StarIcon className="mr-1.5 h-4 w-4" /> Rate Business
                            </Button>
                          </>
                        )}
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}
        </section>
      )}

      <CameraCapture
        open={cameraOpen === "quality" || cameraOpen === "proof" || typeof cameraOpen === "string"}
        onClose={() => setCameraOpen(false)}
        onCapture={(file: File) => {
          if (typeof cameraOpen === "string" && cameraOpen !== "quality" && cameraOpen !== "proof") {
            const url = URL.createObjectURL(file);
            setEvidence((prev) => ({ ...prev, [cameraOpen]: [...(prev[cameraOpen] || []), url] }));
            toast.success("Photo proof added.");
          }
        }}
        onUpload={(files: File[]) => {
          if (typeof cameraOpen === "string" && cameraOpen !== "quality" && cameraOpen !== "proof") {
            const urls = files.map((f) => URL.createObjectURL(f));
            setEvidence((prev) => ({ ...prev, [cameraOpen]: [...(prev[cameraOpen] || []), ...urls] }));
            toast.success(`${files.length} photo(s) added.`);
          }
        }}
      />

      {invoiceFor && <InvoiceModal order={invoiceFor} onClose={() => setInvoiceFor(null)} />}
      {rateFor && <RateBusinessModal order={rateFor} onClose={() => setRateFor(null)} />}
    </div>
    </>
  );
}