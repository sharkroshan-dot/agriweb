"use client";

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import {
  Banknote, CalendarDays, CheckCircle2, Clock3, RefreshCw, Route, Truck,
  Wallet, Search, MapPin, Package, CircleDollarSign, ChevronRight, AlertTriangle,
  Landmark, Scale, Download, Sprout, ClipboardList, Navigation, Building2
} from "lucide-react";
import { DeliveryPageHeader } from "../../../components/delivery/delivery-page-header";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "../../../components/ui/tabs";
import { Input } from "../../../components/ui/input";
import { api } from "../../../lib/api/client";
import { Map } from "../../../components/shared/map";

type SettlementTab = "all" | "unpaid" | "partial" | "paid";
const inr = (value: any) => "₹" + Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const normalize = (value: any) => String(value || "").trim().toLowerCase().replace(/[ -]+/g, "_");
const completedStatuses = new Set(["completed", "returned_to_warehouse", "arrived_warehouse", "warehouse_received", "received", "stored"]);
const dateText = (value: any) => value ? new Date(value).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "Date unavailable";

const getPayment = (route: any) => {
  const payment = route?.tripSettlement || route?.settlement || route?.payment || {};
  const amount = route?.earnedAmount ?? payment?.totalAmount ?? payment?.totalTripCost ??
    route?.totalTripCost ?? route?.tripCost ?? route?.transportCost ?? null;
  const paidAmount = Number(route?.paidAmount ?? 0);
  const remainingBalance = route?.remainingBalance == null && amount == null ? null : Number(route?.remainingBalance ?? Math.max(0, Number(amount) - paidAmount));
  const status = normalize(route?.paymentStatus || (amount != null ? (remainingBalance <= 0.009 && Number(amount) > 0 ? "paid" : paidAmount > 0 ? "partially_paid" : "unpaid") : "unpaid"));
  return { payment, amount: amount == null ? null : Number(amount), paidAmount, remainingBalance, status, isPaid: status === "paid", isPartial: status === "partially_paid" };
};

const getRouteDate = (route: any) => route?.warehouseArrivalAt || route?.arrivedWarehouseAt ||
  route?.warehouseArrivedAt || route?.returnedAt || route?.completedAt || route?.updatedAt || route?.routeDate || route?.createdAt;

const getStops = (route: any) => Array.isArray(route?.stops) ? route.stops : [];
const getCoordinates = (value: any): { lat: number; lng: number } | null => {
  if (!value || typeof value !== "object") return null;
  const raw = value.coordinates || value.location?.coordinates || value.geometry?.coordinates;
  if (Array.isArray(raw) && raw.length >= 2) {
    const lng = Number(raw[0]), lat = Number(raw[1]);
    if (Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180) return { lat, lng };
  }
  const lat = Number(value.lat ?? value.latitude ?? value.location?.lat ?? value.location?.latitude);
  const lng = Number(value.lng ?? value.lon ?? value.longitude ?? value.location?.lng ?? value.location?.longitude);
  return Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180 ? { lat, lng } : null;
};
const getPlaceAddress = (value: any): string => {
  if (typeof value === "string") return value.trim();
  if (!value || typeof value !== "object") return "";
  for (const key of ["formattedAddress", "address", "farmAddress", "addressLine", "fullAddress", "streetAddress", "displayName"]) {
    const candidate = value[key];
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
    if (candidate && typeof candidate === "object") {
      const nested = getPlaceAddress(candidate);
      if (nested) return nested;
    }
  }
  const parts = ["addressLine1", "addressLine2", "street", "village", "town", "city", "district", "state", "pincode"]
    .map((key) => typeof value[key] === "string" ? value[key].trim() : "")
    .filter(Boolean);
  return parts.join(", ");
};

export default function DeliveryTripSettlementPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken as string | undefined;
  const [tab, setTab] = useState<SettlementTab>("all");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [baseAmount, setBaseAmount] = useState("500");
  const downloadSettlement = () => {
    if (!records.length) return;
    const rows = [["Workflow", "Trip ID", "Date", "Warehouse", "Earned", "Paid", "Remaining Balance", "Status"], ...records.map((item: any) => ["Farm Collection", item.number, item.date ? new Date(item.date).toLocaleDateString("en-IN") : "", item.warehouse, item.amount ?? "", item.paidAmount, item.remainingBalance, statusLabel(item)])];
    const csv = rows.map((row) => row.map((value) => `"${String(value ?? "").replace(/"/g, "\"\"")}"`).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8;" }));
    const link = document.createElement("a"); link.href = url; link.download = "agriconnect-trip-settlement.csv"; link.click(); URL.revokeObjectURL(url);
  };

  const { data, isLoading, isFetching, isError, refetch } = useQuery({
    queryKey: ["deliveryFarmTripSettlements", baseAmount],
    queryFn: () => api.get(`/delivery/me/trip-settlements?base_amount=${encodeURIComponent(baseAmount)}`),
    enabled: Boolean(accessToken),
    refetchInterval: 30000,
    retry: 1,
  });

  const { data: hubTransfersData, isFetching: hubTransfersFetching, refetch: refetchHubTransfers } = useQuery({
    queryKey: ["deliverySettlementHubTransfers"],
    queryFn: () => api.get("/delivery/me/farmer-fulfillment-hub-transfers"),
    enabled: Boolean(accessToken),
    refetchInterval: 30000,
    retry: 1,
  });
  const { data: warehouseTransfersData, isFetching: warehouseTransfersFetching, refetch: refetchWarehouseTransfers } = useQuery({
    queryKey: ["deliverySettlementWarehouseTransfers"],
    queryFn: () => api.get("/delivery/me/warehouse-fulfillment-transfers"),
    enabled: Boolean(accessToken),
    refetchInterval: 30000,
    retry: 1,
  });
  const { data: b2bDeliveriesData, isFetching: b2bDeliveriesFetching, refetch: refetchB2bDeliveries } = useQuery({
    queryKey: ["deliverySettlementB2bDeliveries"],
    queryFn: () => api.get("/delivery/me/b2b-delivery-orders"),
    enabled: Boolean(accessToken),
    refetchInterval: 30000,
    retry: 1,
  });

  const routes: any[] = data?.data?.settlements || [];
  const records = useMemo(() => routes
    .filter((route: any) => completedStatuses.has(normalize(route?.status || route?.orderStatus || route?.collectionStatus)))
    .map((route: any) => {
      const id = String(route?.id || route?._id || route?.routeId || route?.routeNumber || "");
      const trip = getPayment(route);
      const stops = getStops(route);
      const collectedWeight = stops.reduce((sum: number, stop: any) => {
        const orders = Array.isArray(stop?.orders) && stop.orders.length ? stop.orders : [stop];
        return sum + orders.reduce((subtotal: number, order: any) =>
          subtotal + Number(order?.actualQuantity ?? order?.collectedQuantity ?? 0), 0);
      }, 0);
      const actualDistance = Number(route?.distanceKm ?? route?.actualDistanceKm ?? route?.actualDistance ?? route?.distanceTravelledKm ?? route?.distanceTravelled ?? route?.totalDistanceKm ?? route?.totalDistance ?? route?.distance ?? 0);
      return {
        id,
        number: String(route?.routeNumber || route?.tripNumber || route?.displayId || id || "Farm collection trip"),
        warehouse: route?.warehouseName || route?.destinationWarehouseName || "Assigned warehouse",
        date: getRouteDate(route),
        stops: stops.length,
        collectedWeight,
        actualDistance,
        status: trip.status,
        amount: trip.amount,
        isPaid: trip.isPaid,
        isPartial: trip.isPartial,
        paidAmount: trip.paidAmount,
        remainingBalance: trip.remainingBalance,
        payment: trip.payment,
        raw: route,
      };
    })
    .sort((a: any, b: any) => new Date(b.date || 0).getTime() - new Date(a.date || 0).getTime()), [routes]);

  // These workflows are separate from farm collection. Keep their identities
  // and lifecycle visible, but do not apply the farm-collection rate to them.
  const otherWorkflowGroups = useMemo(() => {
    const hubRows = hubTransfersData?.data?.transfers || [];
    const warehouseRows = warehouseTransfersData?.data?.transfers || [];
    const b2bRows = b2bDeliveriesData?.data?.orders || [];
    const mapRows = (rows: any[], type: string, label: string) => rows.map((row: any) => {
      const status = normalize(row?.status || row?.transferStatus || row?.deliveryStatus || "assigned");
      const payment = row?.tripSettlement || row?.settlement || row?.payment || {};
      const amount = row?.settlementAmount ?? row?.approvedTripAmount ?? payment?.totalAmount ?? payment?.approvedAmount ?? null;
      const paid = row?.paidAmount ?? payment?.paidAmount ?? 0;
      const id = String(row?.id || row?._id || row?.orderId || row?.orderNumber || "");
      return {
        id: type + ":" + id,
        type,
        label,
        number: String(row?.routeNumber || row?.transferNumber || row?.orderNumber || row?.requestNumber || id || label),
        from: row?.sourceWarehouseName || row?.sourceName || row?.warehouseName || row?.sourceAddress || "",
        to: row?.destinationWarehouseName || row?.localHubName || row?.businessName || row?.destinationName || "",
        status,
        date: row?.deliveredAt || row?.arrivedAtDestination || row?.arrivedAtHub || row?.updatedAt || row?.assignedAt || row?.createdAt,
        amount: amount == null ? null : Number(amount),
        paidAmount: Number(paid || 0),
        raw: row,
      };
    });
    return [
      { type: "warehouse_transfer", title: "Warehouse Transfer", description: "Inter-district warehouse-to-warehouse transport", rows: mapRows(warehouseRows, "warehouse_transfer", "Warehouse Transfer") },
      { type: "local_hub_transport", title: "Local Hub Transport", description: "Warehouse-to-local-hub transport", rows: mapRows(hubRows, "local_hub_transport", "Local Hub Transport") },
      { type: "b2b_delivery", title: "B2B Delivery", description: "Final delivery to business buyers", rows: mapRows(b2bRows, "b2b_delivery", "B2B Delivery") },
    ];
  }, [hubTransfersData, warehouseTransfersData, b2bDeliveriesData]);
  const otherWorkflowCount = otherWorkflowGroups.reduce((sum: number, group: any) => sum + group.rows.length, 0);


  const filtered = records.filter((record: any) => {
    const matchesTab = tab === "all" || (tab === "paid" ? record.isPaid : tab === "partial" ? record.isPartial : !record.isPaid && !record.isPartial);
    const q = search.trim().toLowerCase();
    const matchesSearch = !q || [record.number, record.warehouse, record.id].some((v) => String(v || "").toLowerCase().includes(q));
    return matchesTab && matchesSearch;
  });
  const selected = filtered.find((record: any) => record.id === selectedId) || records.find((record: any) => record.id === selectedId) || filtered[0] || null;
  const unpaidCount = records.filter((x: any) => !x.isPaid && !x.isPartial).length;
  const earnedTotal = records.reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0);
  const paidTotal = records.reduce((sum: number, x: any) => sum + Number(x.paidAmount || 0), 0);
  const balanceTotal = records.reduce((sum: number, x: any) => sum + Number(x.remainingBalance || 0), 0);
  const knownBalanceCount = records.filter((x: any) => x.remainingBalance != null).length;
  const partialCount = records.filter((x: any) => x.isPartial).length;
  const knownAmountCount = records.filter((x: any) => x.amount != null).length;
  const distanceTotal = records.reduce((sum: number, x: any) => sum + Number(x.actualDistance || 0), 0);
  const selectedStops = selected ? getStops(selected.raw) : [];
  const payment = selected?.payment || {};
  const fixedBase = payment.fixedBaseAmount ?? payment.baseAmount ?? null;
  const includedKm = payment.includedDistanceKm ?? payment.includedKm ?? null;
  const actualKm = selected?.actualDistance || payment.actualDistanceKm || null;
  const extraKm = payment.extraDistanceKm ?? (actualKm != null && includedKm != null ? Math.max(0, Number(actualKm) - Number(includedKm)) : null);
  const extraRate = payment.extraKmRate ?? payment.extraDistanceRate ?? null;
  const computedCost = selected?.amount ?? null;
  const farmerAllocations: any[] = payment.farmerAllocations || payment.farmerShares || selected?.raw?.farmerAllocations || [];
  const sourcePlace = selected?.raw?.warehouseLocation || selected?.raw?.sourceWarehouseLocation || selected?.raw?.warehouseAddress || selected?.raw?.location;
  const sourceAddress = getPlaceAddress(sourcePlace) || getPlaceAddress(selected?.raw?.warehouseAddress) || getPlaceAddress(selected?.raw?.warehouseFullAddress);
  const sourceCoords = getCoordinates(sourcePlace) || getCoordinates(selected?.raw?.warehouseAddress);
  const routeMarkers = selected ? [
    { id: "warehouse", title: selected.warehouse, address: sourceAddress, ...(sourceCoords || {}), markerType: "source", label: "W", info: `Destination warehouse: ${selected.warehouse}` },
    ...selectedStops.map((stop: any, index: number) => {
      const firstOrder = Array.isArray(stop?.orders) ? stop.orders[0] : null;
      const place = stop?.pickupLocation || stop?.farmLocation || stop?.location || firstOrder?.pickupLocation || firstOrder?.farmLocation;
      const address = getPlaceAddress(place) || getPlaceAddress(stop?.pickupAddress) || getPlaceAddress(firstOrder?.pickupAddress) || getPlaceAddress(firstOrder?.address);
      const coords = getCoordinates(place) || getCoordinates(stop?.coordinates) || getCoordinates(firstOrder?.coordinates);
      return { id: String(stop?.farmKey || stop?.id || index), title: stop?.farmerName || firstOrder?.farmerName || `Farmer stop ${index + 1}`, address, ...(coords || {}), markerType: "destination", label: String(index + 1), info: [stop?.farmerName || firstOrder?.farmerName, address, stop?.productName || firstOrder?.productName].filter(Boolean).join(" · ") };
    }),
  ] : [];
  const usableRouteMarkers = routeMarkers.filter((marker: any) =>
    Boolean(marker.address) || (Number.isFinite(marker.lat) && Number.isFinite(marker.lng))
  );
  const hasRouteLocations = usableRouteMarkers.length > 1;
  // The shared Map component geocodes address-only markers and can then build
  // the road route from them. Do not disable route drawing just because some
  // legacy collection records do not yet contain GPS coordinates.
  const routePoints = routeMarkers.length > 1 && routeMarkers.every((marker: any) =>
    Number.isFinite(marker.lat) && Number.isFinite(marker.lng)
  ) ? routeMarkers.map((marker: any) => ({ lat: marker.lat, lng: marker.lng })) : [];
  const mapRouteMarkers = hasRouteLocations && routeMarkers.length > 1
    ? [...routeMarkers, {
        ...routeMarkers[0],
        id: "warehouse-return",
        title: `${routeMarkers[0].title} (Return)`,
        markerType: "return",
        label: "W",
        info: `Return to destination warehouse: ${routeMarkers[0].title}`,
      }]
    : routeMarkers;

  const statusLabel = (record: any) => record.isPaid ? "Paid" : record.isPartial ? "Partially Paid" : "Unpaid";

  return (
    <div className="space-y-5 pb-8">
      <DeliveryPageHeader
        eyebrow="Delivery Partner"
        title="Trip Settlement – Farm Collection"
        description="Your farm collection trips, earnings, payments from warehouse and remaining balance."
        icon={Truck}
        action={<div className="flex flex-wrap gap-2"><Button variant="outline" size="sm" onClick={() => { void refetch(); void refetchHubTransfers(); void refetchWarehouseTransfers(); void refetchB2bDeliveries(); }} disabled={isFetching || hubTransfersFetching || warehouseTransfersFetching || b2bDeliveriesFetching}><RefreshCw className={`mr-2 h-4 w-4 ${isFetching || hubTransfersFetching || warehouseTransfersFetching || b2bDeliveriesFetching ? "animate-spin" : ""}`} />Refresh All</Button><Button variant="outline" size="sm" onClick={downloadSettlement} disabled={!records.length}><Download className="mr-2 h-4 w-4" />Download Settlement</Button><Button variant="outline" size="sm" onClick={() => refetch()} disabled={isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${isFetching ? "animate-spin" : ""}`} />Refresh</Button></div>}
      />

      <Card className="border-emerald-200/70"><CardContent className="flex flex-wrap items-center justify-between gap-3 p-3"><div><p className="text-sm font-semibold">Farm collection trip rate</p><p className="text-xs text-muted-foreground">₹500 base (first 3 km) · ₹18/km after that · ₹0.50/kg handling · fuel included · no waiting fee</p></div><div className="flex items-center gap-2"><label htmlFor="trip-base-amount" className="text-sm text-muted-foreground">Base amount</label><div className="flex items-center gap-1"><span className="text-sm font-semibold">₹</span><Input id="trip-base-amount" type="number" min="0" max="100000" value={baseAmount} onChange={(e) => setBaseAmount(e.target.value)} onBlur={() => refetch()} className="h-9 w-28" /></div></div></CardContent></Card>
      <section className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div><h2 className="text-base font-semibold">Other Delivery Workflows</h2><p className="text-sm text-muted-foreground">These are tracked separately from farm collection. Their earnings are shown only when an approved settlement amount is recorded.</p></div>
          <Badge variant="secondary">{otherWorkflowCount} assigned / recent record(s)</Badge>
        </div>
        <div className="grid gap-3 xl:grid-cols-3">
          {otherWorkflowGroups.map((group: any) => <Card key={group.type} className="min-w-0">
            <CardHeader className="pb-2"><CardTitle className="text-sm">{group.title}</CardTitle><CardDescription>{group.description}</CardDescription></CardHeader>
            <CardContent className="space-y-2">
              {group.rows.length === 0 ? <p className="rounded-lg border border-dashed p-4 text-center text-xs text-muted-foreground">No records returned for this workflow.</p> : group.rows.map((item: any) => <div key={item.id} className="rounded-lg border p-3">
                <div className="flex items-start justify-between gap-2"><div className="min-w-0"><p className="truncate text-sm font-semibold">{item.number}</p><p className="mt-1 text-xs text-muted-foreground">{[item.from, item.to].filter(Boolean).join(" → ") || item.label}</p></div><Badge variant={["delivered","completed","arrived_at_hub","arrived_at_destination","received_at_destination"].includes(item.status) ? "success" : "secondary"}>{item.status.replace(/_/g," ")}</Badge></div>
                <div className="mt-2 flex items-center justify-between gap-2 border-t pt-2 text-xs"><span className="text-muted-foreground">{item.date ? dateText(item.date) : "Date unavailable"}</span><strong>{item.amount == null ? "Settlement amount not recorded" : inr(item.amount)}</strong></div>
                {item.amount != null && <p className="mt-1 text-right text-[11px] text-muted-foreground">Paid {inr(item.paidAmount)} · Balance {inr(Math.max(0,item.amount-item.paidAmount))}</p>}
                {item.amount == null && <p className="mt-1 text-xs text-muted-foreground">No approved rate or payout amount was found. Farm collection rates are not applied to this workflow.</p>}
              </div>)}
            </CardContent>
          </Card>)}
        </div>
      </section>
      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card className="border-emerald-200 bg-gradient-to-br from-emerald-50 to-white dark:from-emerald-950/40 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-emerald-100 p-3 text-emerald-700 dark:bg-emerald-900"><Wallet className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{inr(earnedTotal)}</p><p className="text-sm font-semibold">Total Earned</p><p className="text-xs text-muted-foreground">{knownAmountCount} of {records.length} trips with calculated earnings</p></div></div></CardContent></Card>
        <Card className="border-blue-200 bg-gradient-to-br from-blue-50 to-white dark:from-blue-950/30 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-blue-100 p-3 text-blue-700 dark:bg-blue-900"><Banknote className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{inr(paidTotal)}</p><p className="text-sm font-semibold">Total Paid</p><p className="text-xs text-muted-foreground">Received from warehouse</p></div></div></CardContent></Card>
        <Card className="border-amber-200 bg-gradient-to-br from-amber-50 to-white dark:from-amber-950/30 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-amber-100 p-3 text-amber-700 dark:bg-amber-900"><Clock3 className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{inr(balanceTotal)}</p><p className="text-sm font-semibold">Remaining Balance</p><p className="text-xs text-muted-foreground">{knownBalanceCount} of {records.length} trips with calculated balance</p></div></div></CardContent></Card>
        <Card className="border-lime-200 bg-gradient-to-br from-lime-50 to-white dark:from-lime-950/30 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-lime-100 p-3 text-lime-700 dark:bg-lime-900"><Route className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{records.length}</p><p className="text-sm font-semibold">Completed Trips</p><p className="text-xs text-muted-foreground">Warehouse handover completed</p></div></div></CardContent></Card>
      </section>

      <div className="grid gap-4 xl:grid-cols-[minmax(340px,0.9fr)_minmax(0,2fr)]">
        <Card className="min-w-0">
          <CardHeader className="space-y-3 pb-3">
            <div><CardTitle className="text-base">Your Collection Trips</CardTitle><CardDescription>Choose a completed trip to view its collection and payment details.</CardDescription></div>
            <div className="relative"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by Trip ID or Date" className="pl-9" /></div>
            <div className="grid grid-cols-2 gap-1.5 rounded-xl border bg-muted/40 p-1 sm:grid-cols-4">
              {([{value:"all",label:"All",count:records.length},{value:"unpaid",label:"Unpaid",count:unpaidCount},{value:"partial",label:"Partially Paid",count:partialCount},{value:"paid",label:"Paid",count:records.filter((x:any)=>x.isPaid).length}] as const).map((item)=> <button key={item.value} type="button" onClick={()=>setTab(item.value)} className={`flex min-h-10 items-center justify-center gap-1.5 rounded-lg px-2 text-xs font-semibold transition sm:text-sm ${tab===item.value?"bg-emerald-700 text-white shadow-sm":"text-muted-foreground hover:bg-background hover:text-foreground"}`}><span>{item.label}</span><span className={`rounded-full px-1.5 py-0.5 text-[10px] ${tab===item.value?"bg-white/20 text-white":"bg-muted text-muted-foreground"}`}>{item.count}</span></button>)}
            </div>
          </CardHeader>
          <CardContent className="space-y-2">
            {isLoading ? <div className="space-y-3">{[1,2,3].map((item) => <div key={item} className="h-20 animate-pulse rounded-xl bg-muted" />)}</div>
            : isError ? <div className="py-10 text-center"><p className="font-semibold">Unable to load trips</p><Button className="mt-3" variant="outline" onClick={() => refetch()}>Try again</Button></div>
            : filtered.length === 0 ? <div className="rounded-xl border border-dashed p-8 text-center"><Truck className="mx-auto h-8 w-8 text-muted-foreground" /><p className="mt-2 font-medium">No trips found</p><p className="mt-1 text-sm text-muted-foreground">Completed trips will appear here after warehouse handover.</p></div>
            : filtered.map((record: any) => <button key={record.id} type="button" onClick={() => { setSelectedId(record.id); }} className={`w-full rounded-xl border p-3 text-left transition hover:border-emerald-400 hover:bg-emerald-50/40 ${selected?.id === record.id ? "border-emerald-500 bg-emerald-50/70 ring-1 ring-emerald-200" : "border-border"}`}>
              <div className="flex items-start justify-between gap-2"><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{record.number}</span><Badge variant={record.isPaid ? "success" : "warning"}>{statusLabel(record)}</Badge></div><p className="mt-1 truncate text-xs text-muted-foreground">{record.warehouse}</p><p className="mt-1 text-xs text-muted-foreground">{dateText(record.date)}</p></div><div className="shrink-0 text-right"><p className="font-bold">{record.amount == null ? "Distance required" : inr(record.amount)}</p><p className="text-[11px] text-muted-foreground">Paid {inr(record.paidAmount)} · Due {record.remainingBalance == null ? "Distance required" : inr(record.remainingBalance)}</p><ChevronRight className="ml-auto mt-2 h-4 w-4 text-muted-foreground" /></div></div>
              <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"><span>{record.stops} farm stop(s)</span><span>{record.collectedWeight ? record.collectedWeight.toLocaleString("en-IN") + " kg" : "Weight not recorded"}</span><span>{record.actualDistance ? record.actualDistance + " km" : "Distance not recorded"}</span></div>
            </button>)}
            <p className="pt-2 text-xs text-muted-foreground">Showing {filtered.length} of {records.length} completed trips. Data refreshes automatically.</p>
          </CardContent>
        </Card>

        <Card className="min-w-0 overflow-hidden">
          {!selected ? <CardContent className="flex min-h-[520px] flex-col items-center justify-center text-center"><CircleDollarSign className="h-12 w-12 text-muted-foreground" /><h3 className="mt-3 font-semibold">Select a completed trip</h3><p className="mt-1 max-w-sm text-sm text-muted-foreground">Choose a trip from the list to review its collection and settlement details.</p></CardContent> : <>
            <CardHeader className="border-b bg-card pb-4">
              <div className="flex flex-wrap items-center justify-between gap-3"><div className="flex min-w-0 items-center gap-3"><div className="rounded-xl bg-emerald-100 p-3 text-emerald-700"><Truck className="h-6 w-6" /></div><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><CardTitle className="text-xl">{selected.number}</CardTitle><Badge variant={selected.isPaid ? "success" : "warning"}>{statusLabel(selected)}</Badge></div><CardDescription className="mt-1 flex items-center gap-1"><MapPin className="h-3.5 w-3.5" />Farm Collection Trip · {selected.warehouse}</CardDescription></div></div><div className="text-right"><p className="text-xs text-muted-foreground">Total earned</p><p className="text-2xl font-bold">{selected.amount == null ? "Distance required" : inr(selected.amount)}</p></div></div>
            </CardHeader>
            <CardContent className="space-y-3 p-3 sm:p-4">
              <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(260px,1fr)_minmax(130px,.52fr)]">
                <section className="rounded-xl border bg-card p-3 sm:p-4"><h3 className="mb-3 flex items-center gap-2 text-sm font-bold"><ClipboardList className="h-4 w-4 text-emerald-700" />Trip Details</h3><dl className="space-y-2.5 text-sm">
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Trip date</dt><dd className="text-right font-semibold">{selected.date ? new Date(selected.date).toLocaleDateString("en-IN",{day:"2-digit",month:"short",year:"numeric"}) : "Not recorded"}</dd></div>
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Source warehouse</dt><dd className="text-right font-semibold">{selected.raw?.sourceWarehouseName || selected.warehouse}</dd></div>
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Vehicle</dt><dd className="text-right font-semibold">{selected.raw?.vehicleType || selected.raw?.deliveryPartnerVehicleType || "Not recorded"}</dd></div>
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Vehicle number</dt><dd className="text-right font-semibold">{selected.raw?.vehicleNumber || selected.raw?.deliveryPartnerVehicleNumber || "Not recorded"}</dd></div>
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Farm stops</dt><dd className="text-right font-semibold">{selected.stops}</dd></div>
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Total collected weight</dt><dd className="text-right font-semibold">{selected.collectedWeight ? selected.collectedWeight.toLocaleString("en-IN")+" kg" : "Not recorded"}</dd></div>
                  <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Total distance</dt><dd className="text-right font-semibold">{selected.actualDistance ? selected.actualDistance+" km" : "Not recorded"}</dd></div>
                </dl></section>
                <section className="rounded-xl border bg-card p-3 sm:p-4"><h3 className="mb-3 flex items-center gap-2 text-sm font-bold"><Route className="h-4 w-4 text-emerald-700" />Trip Route</h3>{hasRouteLocations ? <Map center={sourceCoords || {lat:11.0168,lng:76.9558}} zoom={11} markers={mapRouteMarkers} route={routePoints} drawRoute={mapRouteMarkers.length > 1} height="250px" className="w-full overflow-hidden rounded-lg" /> : <div className="flex h-[250px] items-center justify-center rounded-lg border border-dashed bg-muted/30 p-5 text-center"><div><MapPin className="mx-auto h-8 w-8 text-muted-foreground"/><p className="mt-2 text-sm font-semibold">Farm pickup locations unavailable</p><p className="mt-1 text-xs text-muted-foreground">This trip has no saved farm GPS coordinates or pickup addresses. Check the original collection records.</p></div></div>}
                <div className="mt-3 space-y-2">
                  {routeMarkers.map((marker: any, index: number) => <div key={marker.id} className="flex items-start gap-2 rounded-lg bg-muted/40 p-2 text-xs"><span className={`mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[10px] font-bold text-white ${marker.markerType === "source" ? "bg-emerald-700" : "bg-rose-600"}`}>{marker.label}</span><div className="min-w-0"><p className="font-semibold">{marker.markerType === "source" ? "Destination warehouse" : `Farm collection stop ${index}`}: {marker.title}</p><p className="text-muted-foreground">{marker.address || "Address not saved in collection record"}</p></div></div>)}
                </div><div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs"><span className="flex items-center gap-1.5"><span className="h-3 w-3 rounded-full bg-emerald-700"/>Warehouse</span><span className="flex items-center gap-1.5"><span className="h-3 w-3 rounded-full bg-red-600"/>Farmer stops ({selected.stops})</span><span className="flex items-center gap-1.5"><span className="h-1 w-5 rounded bg-blue-600"/>Driving route</span></div><p className="mt-2 text-xs text-muted-foreground">The map uses saved warehouse and farm locations. The driving route appears when GPS coordinates are available.</p></section>
                <section className="rounded-xl border bg-card p-3 sm:p-4"><h3 className="mb-3 text-sm font-bold">Route Legend</h3><div className="space-y-3 text-xs"><div className="flex items-center gap-2"><span className="flex h-7 w-7 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><Building2 className="h-4 w-4"/></span><span><strong className="block">Warehouse</strong>{selected.warehouse}</span></div><div className="flex items-center gap-2"><span className="flex h-7 w-7 items-center justify-center rounded-full bg-purple-100 text-purple-700"><MapPin className="h-4 w-4"/></span><span><strong className="block">Farmer stops</strong>{selected.stops} collection point(s)</span></div><div className="flex items-center gap-2"><span className="h-1 w-7 rounded bg-blue-600"/><span><strong className="block">Collection route</strong>{selected.actualDistance ? selected.actualDistance+" km" : "Distance not recorded"}</span></div></div></section>
              </div>
              <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)]">
                <section className="overflow-hidden rounded-xl border bg-card"><div className="flex items-center justify-between border-b p-3 sm:p-4"><h3 className="flex items-center gap-2 text-sm font-bold"><Sprout className="h-4 w-4 text-emerald-700"/>Collected from Farmers</h3><Badge variant="secondary">{selected.collectedWeight ? selected.collectedWeight+" kg" : "Weight not recorded"}</Badge></div>{selectedStops.length ? <div className="overflow-x-auto"><table className="w-full min-w-[400px] text-sm"><thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-2.5">#</th><th className="p-2.5">Farmer</th><th className="p-2.5">Produce</th><th className="p-2.5 text-right">Quantity</th></tr></thead><tbody>{selectedStops.map((stop:any,index:number)=>{const items=Array.isArray(stop?.orders)&&stop.orders.length?stop.orders:[stop];return items.map((item:any,itemIndex:number)=><tr key={String(item?.id||item?._id||index+"-"+itemIndex)} className="border-t"><td className="p-2.5">{index+1}</td><td className="p-2.5 font-medium">{stop?.farmerName||stop?.name||stop?.farmer?.name||"Farmer details unavailable"}</td><td className="p-2.5">{item?.productName||item?.produceName||item?.product?.name||stop?.productName||"Not specified"}</td><td className="p-2.5 text-right font-semibold">{item?.actualQuantity??item?.collectedQuantity??"—"} {item?.unit||"kg"}</td></tr>);})}</tbody></table></div>:<div className="p-5 text-sm text-muted-foreground">Farmer-wise produce details are not available for this trip.</div>}</section>
                <section className="rounded-xl border bg-card p-3 sm:p-4"><h3 className="mb-3 flex items-center gap-2 text-sm font-bold"><Wallet className="h-4 w-4 text-emerald-700"/>Payment & Settlement</h3><div className="grid gap-3 md:grid-cols-[minmax(0,1.35fr)_minmax(145px,.65fr)]"><div className="space-y-2"><div className="flex items-center justify-between rounded-lg bg-emerald-50 px-3 py-2.5 text-sm dark:bg-emerald-950/30"><span className="font-medium">Trip earning</span><strong>{selected.amount == null ? "Awaiting calculation" : inr(selected.amount)}</strong></div>{selected.payment?.settlementCalculation ? <div className="rounded-lg border bg-muted/30 p-3 text-xs space-y-1"><p className="font-semibold">Trip fare breakdown</p><div className="flex justify-between"><span>Base fare (first 3 km)</span><span>{inr(selected.payment.settlementCalculation.baseAmount ?? 500)}</span></div><div className="flex justify-between"><span>Distance fare ({selected.payment.settlementCalculation.extraDistanceKm ?? 0} km × ₹18/km)</span><span>{inr(selected.payment.settlementCalculation.distanceFare ?? 0)}</span></div><div className="flex justify-between"><span>Weight handling ({selected.payment.settlementCalculation.collectedWeightKg ?? selected.collectedWeight} kg × ₹0.50/kg)</span><span>{inr(selected.payment.settlementCalculation.weightHandling ?? 0)}</span></div><p className="pt-1 text-muted-foreground">Fuel included in distance fare · No waiting charge{Number(selected.payment.settlementCalculation.tollParking || 0) > 0 ? " · Toll/parking reimbursed separately" : ""}</p></div> : null}<div className="flex items-center justify-between px-3 py-2 text-sm"><span className="text-muted-foreground">Amount paid by warehouse</span><strong>{inr(selected.paidAmount)}</strong></div><div className="flex items-center justify-between px-3 py-2 text-sm"><span className="text-muted-foreground">Remaining balance</span><strong className="text-amber-700">{inr(selected.remainingBalance)}</strong></div><div className="border-t pt-3"><p className="mb-2 text-xs font-semibold">Payment Details</p><div className="grid gap-2 text-xs sm:grid-cols-3"><div><span className="block text-muted-foreground">Payment reference</span><strong className="break-all">{selected.raw?.payouts?.map((p:any)=>p.paymentReference).filter(Boolean).join(", ")||"Not available"}</strong></div><div><span className="block text-muted-foreground">Payment date</span><strong>{selected.raw?.payouts?.[0]?.paidAt?new Date(selected.raw.payouts[0].paidAt).toLocaleDateString("en-IN"):"Not available"}</strong></div><div><span className="block text-muted-foreground">Paid by</span><strong>{selected.raw?.payouts?.[0]?.warehouseName||selected.warehouse}</strong></div></div></div></div><div className={`flex flex-col items-center justify-center rounded-xl p-4 text-center ${selected.isPaid?"bg-emerald-50 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300":"bg-amber-50 text-amber-800 dark:bg-amber-950/30 dark:text-amber-300"}`}>{selected.isPaid?<CheckCircle2 className="h-9 w-9"/>:<Clock3 className="h-9 w-9"/>}<p className="mt-2 text-lg font-bold">{statusLabel(selected)}</p><p className="mt-1 text-xs">{selected.isPaid?"Full amount received from warehouse":selected.isPartial?"Part of the trip earning has been paid":"Payment is pending from warehouse"}</p></div></div></section>
              </div>
            </CardContent>
          </>}
        </Card>
      </div>
      <p className="text-xs text-muted-foreground"><CalendarDays className="mr-1 inline h-3.5 w-3.5" />Trip records refresh automatically from the farm pickup route service. Missing payment, farmer allocation or verification data is shown as unavailable rather than estimated.</p>
    </div>
  );
}
