"use client";

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import {
  Banknote, CalendarDays, CheckCircle2, Clock3, RefreshCw, Route, Truck,
  Wallet, Search, MapPin, Package, CircleDollarSign, ChevronRight, AlertTriangle,
  ClipboardCheck, Landmark, Scale
} from "lucide-react";
import { DeliveryPageHeader } from "../../../components/delivery/delivery-page-header";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "../../../components/ui/tabs";
import { Input } from "../../../components/ui/input";
import { api } from "../../../lib/api/client";

type SettlementTab = "all" | "pending" | "approved" | "paid";
const inr = (value: any) => "₹" + Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const normalize = (value: any) => String(value || "").trim().toLowerCase().replace(/[ -]+/g, "_");
const completedStatuses = new Set(["completed", "returned_to_warehouse", "arrived_warehouse", "warehouse_received", "received", "stored"]);
const dateText = (value: any) => value ? new Date(value).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "Date unavailable";

const getPayment = (route: any) => {
  const payment = route?.tripSettlement || route?.settlement || route?.payment || {};
  const amount = payment?.approvedAmount ?? payment?.totalAmount ?? payment?.totalTripCost ??
    route?.approvedTripCost ?? route?.totalTripCost ?? route?.tripCost ?? route?.transportCost ?? null;
  const status = normalize(payment?.status || route?.tripSettlementStatus || route?.paymentStatus || "");
  const isPaid = ["paid", "completed", "settled"].includes(status);
  const isApproved = ["approved", "processing", "initiated"].includes(status);
  return { payment, amount: amount == null ? null : Number(amount), status, isPaid, isApproved };
};

const getRouteDate = (route: any) => route?.warehouseArrivalAt || route?.arrivedWarehouseAt ||
  route?.warehouseArrivedAt || route?.returnedAt || route?.completedAt || route?.updatedAt || route?.routeDate || route?.createdAt;

const getStops = (route: any) => Array.isArray(route?.stops) ? route.stops : [];

export default function DeliveryTripSettlementPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken as string | undefined;
  const [tab, setTab] = useState<SettlementTab>("all");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [activeDetail, setActiveDetail] = useState<"overview" | "produce" | "payment" | "timeline">("overview");

  const { data, isLoading, isFetching, isError, refetch } = useQuery({
    queryKey: ["deliveryFarmTripSettlements"],
    queryFn: () => api.get("/delivery/me/pickup-routes"),
    enabled: Boolean(accessToken),
    refetchInterval: 30000,
    retry: 1,
  });

  const routes: any[] = data?.data?.routes || [];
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
      const actualDistance = Number(route?.actualDistanceKm ?? route?.actualDistance ?? route?.distanceTravelledKm ?? route?.distanceTravelled ?? 0);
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
        isApproved: trip.isApproved,
        payment: trip.payment,
        raw: route,
      };
    })
    .sort((a: any, b: any) => new Date(b.date || 0).getTime() - new Date(a.date || 0).getTime()), [routes]);

  const filtered = records.filter((record: any) => {
    const matchesTab = tab === "all" || (tab === "paid" ? record.isPaid : tab === "approved" ? record.isApproved && !record.isPaid : !record.isApproved && !record.isPaid);
    const q = search.trim().toLowerCase();
    const matchesSearch = !q || [record.number, record.warehouse, record.id].some((v) => String(v || "").toLowerCase().includes(q));
    return matchesTab && matchesSearch;
  });
  const selected = filtered.find((record: any) => record.id === selectedId) || records.find((record: any) => record.id === selectedId) || filtered[0] || null;
  const pendingCount = records.filter((x: any) => !x.isApproved && !x.isPaid).length;
  const approvedTotal = records.filter((x: any) => x.isApproved && !x.isPaid).reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0);
  const paidTotal = records.filter((x: any) => x.isPaid).reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0);
  const pendingAmount = records.filter((x: any) => !x.isApproved && !x.isPaid).reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0);
  const knownAmountCount = records.filter((x: any) => x.amount != null).length;
  const selectedStops = selected ? getStops(selected.raw) : [];
  const payment = selected?.payment || {};
  const fixedBase = payment.fixedBaseAmount ?? payment.baseAmount ?? null;
  const includedKm = payment.includedDistanceKm ?? payment.includedKm ?? null;
  const actualKm = selected?.actualDistance || payment.actualDistanceKm || null;
  const extraKm = payment.extraDistanceKm ?? (actualKm != null && includedKm != null ? Math.max(0, Number(actualKm) - Number(includedKm)) : null);
  const extraRate = payment.extraKmRate ?? payment.extraDistanceRate ?? null;
  const computedCost = fixedBase != null && extraKm != null && extraRate != null ? Number(fixedBase) + Number(extraKm) * Number(extraRate) : null;
  const farmerAllocations: any[] = payment.farmerAllocations || payment.farmerShares || selected?.raw?.farmerAllocations || [];

  const statusLabel = (record: any) => record.isPaid ? "Paid" : record.isApproved ? "Approved · payment pending" : record.status ? record.status.replace(/_/g, " ") : "Awaiting admin review";

  return (
    <div className="space-y-5 pb-8">
      <DeliveryPageHeader
        eyebrow="Warehouse pickup"
        title="Trip Settlement"
        description="Track farm collection trip costs, approval progress and transporter payments."
        icon={Banknote}
        action={<Button variant="outline" size="sm" onClick={() => refetch()} disabled={isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${isFetching ? "animate-spin" : ""}`} />Refresh</Button>}
      />

      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Card><CardContent className="p-4"><div className="flex items-center gap-2 text-xs font-medium text-muted-foreground"><Route className="h-4 w-4" />Completed trips</div><p className="mt-2 text-2xl font-bold">{records.length}</p><p className="mt-1 text-xs text-muted-foreground">Warehouse handover completed</p></CardContent></Card>
        <Card className="border-amber-200 bg-amber-50/60"><CardContent className="p-4"><div className="flex items-center gap-2 text-xs font-medium text-amber-800"><Clock3 className="h-4 w-4" />Pending approval</div><p className="mt-2 text-2xl font-bold text-amber-900">{inr(pendingAmount)}</p><p className="mt-1 text-xs text-amber-800">{pendingCount} trip(s)</p></CardContent></Card>
        <Card className="border-blue-200 bg-blue-50/60"><CardContent className="p-4"><div className="flex items-center gap-2 text-xs font-medium text-blue-800"><ClipboardCheck className="h-4 w-4" />Approved</div><p className="mt-2 text-2xl font-bold text-blue-900">{inr(approvedTotal)}</p><p className="mt-1 text-xs text-blue-800">Awaiting payout</p></CardContent></Card>
        <Card className="border-emerald-200 bg-emerald-50/60"><CardContent className="p-4"><div className="flex items-center gap-2 text-xs font-medium text-emerald-800"><CheckCircle2 className="h-4 w-4" />Paid trips</div><p className="mt-2 text-2xl font-bold text-emerald-900">{inr(paidTotal)}</p><p className="mt-1 text-xs text-emerald-800">Recorded payments</p></CardContent></Card>
        <Card><CardContent className="p-4"><div className="flex items-center gap-2 text-xs font-medium text-muted-foreground"><Wallet className="h-4 w-4" />Recorded trip value</div><p className="mt-2 text-2xl font-bold">{inr(records.reduce((s: number, x: any) => s + Number(x.amount || 0), 0))}</p><p className="mt-1 text-xs text-muted-foreground">{knownAmountCount} trip(s) with amounts</p></CardContent></Card>
      </section>

      <div className="grid gap-4 xl:grid-cols-[minmax(300px,0.82fr)_minmax(0,1.8fr)]">
        <Card className="min-w-0">
          <CardHeader className="space-y-3 pb-3">
            <div><CardTitle className="text-base">Trip settlement list</CardTitle><CardDescription>Completed farm collection trips assigned to your account.</CardDescription></div>
            <div className="relative"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search trip or warehouse" className="pl-9" /></div>
            <Tabs value={tab} onValueChange={(value) => setTab(value as SettlementTab)}><TabsList className="grid h-auto w-full grid-cols-4"><TabsTrigger value="all">All ({records.length})</TabsTrigger><TabsTrigger value="pending">Pending ({pendingCount})</TabsTrigger><TabsTrigger value="approved">Approved ({records.filter((x: any) => x.isApproved && !x.isPaid).length})</TabsTrigger><TabsTrigger value="paid">Paid ({records.filter((x: any) => x.isPaid).length})</TabsTrigger></TabsList></Tabs>
          </CardHeader>
          <CardContent className="space-y-2">
            {isLoading ? <div className="space-y-3">{[1,2,3].map((item) => <div key={item} className="h-20 animate-pulse rounded-xl bg-muted" />)}</div>
            : isError ? <div className="py-10 text-center"><p className="font-semibold">Unable to load trips</p><Button className="mt-3" variant="outline" onClick={() => refetch()}>Try again</Button></div>
            : filtered.length === 0 ? <div className="rounded-xl border border-dashed p-8 text-center"><Truck className="mx-auto h-8 w-8 text-muted-foreground" /><p className="mt-2 font-medium">No trips found</p><p className="mt-1 text-sm text-muted-foreground">Completed trips will appear here after warehouse handover.</p></div>
            : filtered.map((record: any) => <button key={record.id} type="button" onClick={() => { setSelectedId(record.id); setActiveDetail("overview"); }} className={`w-full rounded-xl border p-3 text-left transition hover:border-emerald-400 hover:bg-emerald-50/40 ${selected?.id === record.id ? "border-emerald-500 bg-emerald-50/70 ring-1 ring-emerald-200" : "border-border"}`}>
              <div className="flex items-start justify-between gap-2"><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{record.number}</span><Badge variant={record.isPaid ? "success" : record.isApproved ? "secondary" : "warning"}>{statusLabel(record)}</Badge></div><p className="mt-1 truncate text-xs text-muted-foreground">{record.warehouse}</p><p className="mt-1 text-xs text-muted-foreground">{dateText(record.date)}</p></div><div className="shrink-0 text-right"><p className="font-bold">{record.amount == null ? "—" : inr(record.amount)}</p><ChevronRight className="ml-auto mt-2 h-4 w-4 text-muted-foreground" /></div></div>
              <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"><span>{record.stops} farm stop(s)</span><span>{record.collectedWeight ? record.collectedWeight.toLocaleString("en-IN") + " kg" : "Weight not recorded"}</span><span>{record.actualDistance ? record.actualDistance + " km" : "Distance not recorded"}</span></div>
            </button>)}
            <p className="pt-2 text-xs text-muted-foreground">Showing {filtered.length} of {records.length} completed trips. Data refreshes automatically.</p>
          </CardContent>
        </Card>

        <Card className="min-w-0">
          {!selected ? <CardContent className="flex min-h-[420px] flex-col items-center justify-center text-center"><CircleDollarSign className="h-12 w-12 text-muted-foreground" /><h3 className="mt-3 font-semibold">Select a completed trip</h3><p className="mt-1 max-w-sm text-sm text-muted-foreground">Choose a trip from the list to review collection details and settlement information.</p></CardContent> : <>
            <CardHeader className="border-b pb-4">
              <div className="flex flex-wrap items-start justify-between gap-3"><div className="flex items-center gap-3"><div className="rounded-xl bg-emerald-100 p-3 text-emerald-700"><Truck className="h-6 w-6" /></div><div><div className="flex flex-wrap items-center gap-2"><CardTitle className="text-xl">{selected.number}</CardTitle><Badge variant={selected.isPaid ? "success" : selected.isApproved ? "secondary" : "warning"}>{statusLabel(selected)}</Badge></div><CardDescription className="mt-1 flex items-center gap-1"><MapPin className="h-3.5 w-3.5" />Farm collection · {selected.warehouse}</CardDescription></div></div><div className="text-right"><p className="text-xs text-muted-foreground">Trip payment amount</p><p className="text-2xl font-bold">{selected.amount == null ? "Awaiting calculation" : inr(selected.amount)}</p></div></div>
              <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4"><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Farm stops</p><p className="mt-1 font-semibold">{selected.stops}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Collected weight</p><p className="mt-1 font-semibold">{selected.collectedWeight ? selected.collectedWeight.toLocaleString("en-IN") + " kg" : "Not recorded"}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Actual distance</p><p className="mt-1 font-semibold">{selected.actualDistance ? selected.actualDistance + " km" : "Not recorded"}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Completed</p><p className="mt-1 font-semibold text-sm">{selected.date ? new Date(selected.date).toLocaleDateString("en-IN") : "—"}</p></div></div>
            </CardHeader>
            <CardContent className="space-y-4 pt-4">
              <Tabs value={activeDetail} onValueChange={(value) => setActiveDetail(value as any)}><TabsList className="grid h-auto w-full grid-cols-2 gap-1 sm:grid-cols-4"><TabsTrigger value="overview">Trip details</TabsTrigger><TabsTrigger value="produce">Collected produce</TabsTrigger><TabsTrigger value="payment">Payment calculation</TabsTrigger><TabsTrigger value="timeline">Status timeline</TabsTrigger></TabsList></Tabs>

              {activeDetail === "overview" && <div className="grid gap-4 md:grid-cols-2">
                <section className="rounded-xl border p-4"><h3 className="mb-3 flex items-center gap-2 font-semibold"><Truck className="h-4 w-4 text-emerald-700" />Trip information</h3><dl className="space-y-3 text-sm">
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Source warehouse</dt><dd className="text-right font-medium">{selected.raw?.sourceWarehouseName || selected.warehouse}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Vehicle</dt><dd className="text-right font-medium">{selected.raw?.vehicleType || selected.raw?.deliveryPartnerVehicleType || "Not recorded"}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Vehicle number</dt><dd className="text-right font-medium">{selected.raw?.vehicleNumber || selected.raw?.deliveryPartnerVehicleNumber || "Not recorded"}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Trip status</dt><dd className="text-right font-medium">{String(selected.raw?.status || "Completed").replace(/_/g, " ")}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Warehouse handover</dt><dd className="text-right font-medium">{dateText(selected.raw?.warehouseArrivalAt || selected.raw?.arrivedWarehouseAt || selected.raw?.warehouseArrivedAt)}</dd></div>
                </dl></section>
                <section className="rounded-xl border p-4"><h3 className="mb-3 flex items-center gap-2 font-semibold"><Route className="h-4 w-4 text-emerald-700" />Route summary</h3><div className="space-y-3 text-sm"><div className="flex items-center gap-3"><span className="flex h-7 w-7 items-center justify-center rounded-full bg-emerald-100 text-xs font-bold text-emerald-800">1</span><div><p className="font-medium">Farm collection points</p><p className="text-xs text-muted-foreground">{selected.stops} stop(s) on this trip</p></div></div><div className="ml-3 h-5 border-l-2 border-dashed border-emerald-300" /><div className="flex items-center gap-3"><span className="flex h-7 w-7 items-center justify-center rounded-full bg-emerald-100 text-xs font-bold text-emerald-800">2</span><div><p className="font-medium">Destination warehouse</p><p className="text-xs text-muted-foreground">{selected.warehouse}</p></div></div><p className="rounded-lg bg-muted/50 p-3 text-xs text-muted-foreground">Route geometry is displayed only when the pickup API supplies verified route coordinates; this summary does not invent map positions.</p></div></section>
              </div>}

              {activeDetail === "produce" && <section className="overflow-hidden rounded-xl border"><div className="flex items-center justify-between border-b p-4"><h3 className="flex items-center gap-2 font-semibold"><Package className="h-4 w-4 text-emerald-700" />Collected from farmers</h3><Badge variant="secondary">{selected.collectedWeight ? selected.collectedWeight + " kg" : "Weight pending"}</Badge></div>{selectedStops.length ? <div className="overflow-x-auto"><table className="w-full min-w-[520px] text-sm"><thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">Pickup</th><th className="p-3">Farmer / produce</th><th className="p-3 text-right">Collected quantity</th><th className="p-3 text-right">Verification</th></tr></thead><tbody>{selectedStops.map((stop: any, index: number) => { const farmer = stop?.farmerName || stop?.name || stop?.farmer?.name || "Farmer details unavailable"; const items = Array.isArray(stop?.orders) && stop.orders.length ? stop.orders : [stop]; return items.map((item: any, itemIndex: number) => <tr key={String(item?.id || item?._id || index + "-" + itemIndex)} className="border-t"><td className="p-3">{index + 1}</td><td className="p-3"><p className="font-medium">{farmer}</p><p className="text-xs text-muted-foreground">{item?.productName || item?.produceName || item?.product?.name || stop?.productName || "Produce not specified"}</p></td><td className="p-3 text-right font-medium">{item?.actualQuantity ?? item?.collectedQuantity ?? "—"} {item?.unit || "kg"}</td><td className="p-3 text-right"><Badge variant={item?.weightVerified || item?.verified ? "success" : "secondary"}>{item?.weightVerified || item?.verified ? "Verified" : "As recorded"}</Badge></td></tr>); })}</tbody></table></div> : <div className="p-8 text-center text-sm text-muted-foreground"><Scale className="mx-auto mb-2 h-7 w-7" />Farmer-wise produce details are not returned by the current pickup route API.</div>}</section>}

              {activeDetail === "payment" && <div className="grid gap-4 lg:grid-cols-[1.1fr_0.9fr]">
                <section className="rounded-xl border p-4"><h3 className="mb-3 flex items-center gap-2 font-semibold"><CircleDollarSign className="h-4 w-4 text-emerald-700" />Trip cost breakdown</h3><dl className="space-y-3 text-sm">
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Fixed base amount</dt><dd className="font-semibold">{fixedBase == null ? "Not supplied" : inr(fixedBase)}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Included distance</dt><dd className="font-semibold">{includedKm == null ? "Not supplied" : includedKm + " km"}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Actual distance</dt><dd className="font-semibold">{actualKm == null ? "Not supplied" : actualKm + " km"}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Extra distance</dt><dd className="font-semibold">{extraKm == null ? "Not supplied" : extraKm + " km"}</dd></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Extra-km rate</dt><dd className="font-semibold">{extraRate == null ? "Not supplied" : inr(extraRate) + " / km"}</dd></div>
                  <div className="border-t pt-3"><div className="flex justify-between gap-3 rounded-lg bg-emerald-50 p-3 text-emerald-900"><dt className="font-semibold">Calculated trip cost</dt><dd className="text-lg font-bold">{computedCost == null ? "Awaiting data" : inr(computedCost)}</dd></div></div>
                  <div className="flex justify-between gap-3"><dt className="text-muted-foreground">Backend recorded payable</dt><dd className="font-bold">{selected.amount == null ? "Not calculated" : inr(selected.amount)}</dd></div>
                </dl><p className="mt-3 text-xs text-muted-foreground">Formula: fixed base + (extra distance × extra-km rate). The calculation is shown only when all required values are available from the backend.</p></section>
                <section className="rounded-xl border p-4"><h3 className="mb-3 flex items-center gap-2 font-semibold"><Landmark className="h-4 w-4 text-emerald-700" />Payout information</h3><dl className="space-y-3 text-sm"><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Settlement status</dt><dd><Badge variant={selected.isPaid ? "success" : selected.isApproved ? "secondary" : "warning"}>{statusLabel(selected)}</Badge></dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Payment reference</dt><dd className="max-w-[60%] break-all text-right font-medium">{payment.transactionReference || payment.reference || payment.paymentReference || "Not available"}</dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Paid at</dt><dd className="text-right font-medium">{dateText(payment.paidAt)}</dd></div></dl>{farmerAllocations.length ? <div className="mt-4 border-t pt-3"><h4 className="mb-2 text-sm font-semibold">Farmer-wise cost allocation</h4>{farmerAllocations.map((share: any, index: number) => <div key={String(share.farmerId || index)} className="flex justify-between gap-2 border-b py-2 text-sm last:border-0"><span>{share.farmerName || "Farmer"} · {share.weight ?? "—"} kg</span><strong>{share.amount == null ? "—" : inr(share.amount)}</strong></div>)}</div> : <p className="mt-4 rounded-lg bg-muted/50 p-3 text-xs text-muted-foreground">Farmer-wise cost shares will appear here when the settlement API provides verified allocation records.</p>}</section>
              </div>}

              {activeDetail === "timeline" && <section className="rounded-xl border p-4"><h3 className="mb-4 font-semibold">Trip progress</h3><div className="grid gap-3 sm:grid-cols-4"><div className="rounded-lg bg-emerald-50 p-3"><CheckCircle2 className="h-5 w-5 text-emerald-700" /><p className="mt-2 text-sm font-semibold">Trip assigned</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.assignedAt)}</p></div><div className="rounded-lg bg-emerald-50 p-3"><CheckCircle2 className="h-5 w-5 text-emerald-700" /><p className="mt-2 text-sm font-semibold">Collection completed</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.completedAt || selected.raw?.returnedAt)}</p></div><div className="rounded-lg bg-emerald-50 p-3"><CheckCircle2 className="h-5 w-5 text-emerald-700" /><p className="mt-2 text-sm font-semibold">Warehouse handover</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.warehouseArrivalAt || selected.raw?.arrivedWarehouseAt || selected.raw?.warehouseArrivedAt)}</p></div><div className={`rounded-lg p-3 ${selected.isPaid ? "bg-emerald-50" : selected.isApproved ? "bg-blue-50" : "bg-amber-50"}`}>{selected.isPaid ? <CheckCircle2 className="h-5 w-5 text-emerald-700" /> : <Clock3 className="h-5 w-5 text-amber-700" />}<p className="mt-2 text-sm font-semibold">{selected.isPaid ? "Payout completed" : selected.isApproved ? "Approved · payout pending" : "Admin approval pending"}</p><p className="text-xs text-muted-foreground">{dateText(payment.approvedAt || payment.paidAt)}</p></div></div><div className="mt-4 flex items-start gap-2 rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs text-blue-900"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /><p>Warehouse arrival confirms the physical handover only. It does not mean the trip has been financially approved or paid. Admin approval and payout status are displayed separately.</p></div></section>}
            </CardContent>
          </>}
        </Card>
      </div>
      <p className="text-xs text-muted-foreground"><CalendarDays className="mr-1 inline h-3.5 w-3.5" />Trip records are refreshed from the farm pickup route service. Missing payment, farmer allocation or verification data is labelled as unavailable rather than estimated.</p>
    </div>
  );
}
