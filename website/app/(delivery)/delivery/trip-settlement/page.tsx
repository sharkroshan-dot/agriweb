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
  const remainingBalance = Number(route?.remainingBalance ?? (amount == null ? 0 : Math.max(0, Number(amount) - paidAmount)));
  const status = normalize(route?.paymentStatus || (amount != null ? (remainingBalance <= 0.009 && Number(amount) > 0 ? "paid" : paidAmount > 0 ? "partially_paid" : "unpaid") : "unpaid"));
  return { payment, amount: amount == null ? null : Number(amount), paidAmount, remainingBalance, status, isPaid: status === "paid", isPartial: status === "partially_paid" };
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
  const downloadSettlement = () => {
    if (!records.length) return;
    const rows = [["Trip ID", "Date", "Warehouse", "Earned", "Paid", "Remaining Balance", "Status"], ...records.map((item: any) => [item.number, item.date ? new Date(item.date).toLocaleDateString("en-IN") : "", item.warehouse, item.amount ?? "", item.paidAmount, item.remainingBalance, statusLabel(item)])];
    const csv = rows.map((row) => row.map((value) => `"${String(value ?? "").replace(/"/g, "\"\"")}"`).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8;" }));
    const link = document.createElement("a"); link.href = url; link.download = "agriconnect-trip-settlement.csv"; link.click(); URL.revokeObjectURL(url);
  };

  const { data, isLoading, isFetching, isError, refetch } = useQuery({
    queryKey: ["deliveryFarmTripSettlements"],
    queryFn: () => api.get("/delivery/me/trip-settlements"),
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
        isPartial: trip.isPartial,
        paidAmount: trip.paidAmount,
        remainingBalance: trip.remainingBalance,
        payment: trip.payment,
        raw: route,
      };
    })
    .sort((a: any, b: any) => new Date(b.date || 0).getTime() - new Date(a.date || 0).getTime()), [routes]);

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
  const partialCount = records.filter((x: any) => x.isPartial).length;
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

  const statusLabel = (record: any) => record.isPaid ? "Paid" : record.isPartial ? "Partially Paid" : "Unpaid";

  return (
    <div className="space-y-5 pb-8">
      <DeliveryPageHeader
        eyebrow="Delivery Partner"
        title="Trip Settlement – Farm Collection"
        description="Your farm collection trips, earnings, payments from warehouse and remaining balance."
        icon={Truck}
        action={<div className="flex flex-wrap gap-2"><Button variant="outline" size="sm" onClick={downloadSettlement} disabled={!records.length}><Download className="mr-2 h-4 w-4" />Download Settlement</Button><Button variant="outline" size="sm" onClick={() => refetch()} disabled={isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${isFetching ? "animate-spin" : ""}`} />Refresh</Button></div>}
      />

      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card className="border-emerald-200 bg-gradient-to-br from-emerald-50 to-white dark:from-emerald-950/40 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-emerald-100 p-3 text-emerald-700 dark:bg-emerald-900"><Wallet className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{inr(earnedTotal)}</p><p className="text-sm font-semibold">Total Earned</p><p className="text-xs text-muted-foreground">{knownAmountCount} trips with earnings</p></div></div></CardContent></Card>
        <Card className="border-blue-200 bg-gradient-to-br from-blue-50 to-white dark:from-blue-950/30 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-blue-100 p-3 text-blue-700 dark:bg-blue-900"><Banknote className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{inr(paidTotal)}</p><p className="text-sm font-semibold">Total Paid</p><p className="text-xs text-muted-foreground">Received from warehouse</p></div></div></CardContent></Card>
        <Card className="border-amber-200 bg-gradient-to-br from-amber-50 to-white dark:from-amber-950/30 dark:to-card"><CardContent className="p-4"><div className="flex items-center gap-3"><div className="rounded-full bg-amber-100 p-3 text-amber-700 dark:bg-amber-900"><Clock3 className="h-5 w-5" /></div><div><p className="text-2xl font-bold">{inr(balanceTotal)}</p><p className="text-sm font-semibold">Remaining Balance</p><p className="text-xs text-muted-foreground">{unpaidCount + partialCount} unpaid or partial trips</p></div></div></CardContent></Card>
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
            : filtered.map((record: any) => <button key={record.id} type="button" onClick={() => { setSelectedId(record.id); setActiveDetail("overview"); }} className={`w-full rounded-xl border p-3 text-left transition hover:border-emerald-400 hover:bg-emerald-50/40 ${selected?.id === record.id ? "border-emerald-500 bg-emerald-50/70 ring-1 ring-emerald-200" : "border-border"}`}>
              <div className="flex items-start justify-between gap-2"><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{record.number}</span><Badge variant={record.isPaid ? "success" : "warning"}>{statusLabel(record)}</Badge></div><p className="mt-1 truncate text-xs text-muted-foreground">{record.warehouse}</p><p className="mt-1 text-xs text-muted-foreground">{dateText(record.date)}</p></div><div className="shrink-0 text-right"><p className="font-bold">{record.amount == null ? "—" : inr(record.amount)}</p><p className="text-[11px] text-muted-foreground">Paid {inr(record.paidAmount)} · Due {inr(record.remainingBalance)}</p><ChevronRight className="ml-auto mt-2 h-4 w-4 text-muted-foreground" /></div></div>
              <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"><span>{record.stops} farm stop(s)</span><span>{record.collectedWeight ? record.collectedWeight.toLocaleString("en-IN") + " kg" : "Weight not recorded"}</span><span>{record.actualDistance ? record.actualDistance + " km" : "Distance not recorded"}</span></div>
            </button>)}
            <p className="pt-2 text-xs text-muted-foreground">Showing {filtered.length} of {records.length} completed trips. Data refreshes automatically.</p>
          </CardContent>
        </Card>

        <Card className="min-w-0">
          {!selected ? <CardContent className="flex min-h-[420px] flex-col items-center justify-center text-center"><CircleDollarSign className="h-12 w-12 text-muted-foreground" /><h3 className="mt-3 font-semibold">Select a completed trip</h3><p className="mt-1 max-w-sm text-sm text-muted-foreground">Choose a trip from the list to review collection details and settlement information.</p></CardContent> : <>
            <CardHeader className="border-b pb-4">
              <div className="flex flex-wrap items-start justify-between gap-3"><div className="flex items-center gap-3"><div className="rounded-xl bg-emerald-100 p-3 text-emerald-700"><Truck className="h-6 w-6" /></div><div><div className="flex flex-wrap items-center gap-2"><CardTitle className="text-xl">{selected.number}</CardTitle><Badge variant={selected.isPaid ? "success" : "warning"}>{statusLabel(selected)}</Badge></div><CardDescription className="mt-1 flex items-center gap-1"><MapPin className="h-3.5 w-3.5" />Farm collection · {selected.warehouse}</CardDescription></div></div><div className="text-right"><p className="text-xs text-muted-foreground">Total earned</p><p className="text-2xl font-bold">{selected.amount == null ? "Awaiting calculation" : inr(selected.amount)}</p></div></div>
              <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4"><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Farm stops</p><p className="mt-1 font-semibold">{selected.stops}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Collected weight</p><p className="mt-1 font-semibold">{selected.collectedWeight ? selected.collectedWeight.toLocaleString("en-IN") + " kg" : "Not recorded"}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Actual distance</p><p className="mt-1 font-semibold">{selected.actualDistance ? selected.actualDistance + " km" : "Not recorded"}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Completed</p><p className="mt-1 font-semibold text-sm">{selected.date ? new Date(selected.date).toLocaleDateString("en-IN") : "—"}</p></div></div>
            </CardHeader>
            <CardContent className="space-y-4 pt-4">
              <div className="grid grid-cols-2 gap-2 rounded-xl border bg-muted/40 p-1.5 sm:grid-cols-4">
                {([{value:"overview",label:"Trip Details",icon:Truck},{value:"produce",label:"Collection & Farmers",icon:Sprout},{value:"payment",label:"Payment & Settlement",icon:Wallet},{value:"timeline",label:"Trip Route & Status",icon:Navigation}] as const).map((item) => { const Icon = item.icon; const active = activeDetail === item.value; return <button key={item.value} type="button" onClick={() => setActiveDetail(item.value)} className={`flex min-h-11 items-center justify-center gap-2 rounded-lg px-2 py-2 text-xs font-semibold transition sm:text-sm ${active ? "bg-emerald-700 text-white shadow-sm" : "text-muted-foreground hover:bg-background hover:text-foreground"}`}><Icon className="h-4 w-4 shrink-0" /><span className="text-center leading-tight">{item.label}</span></button>; })}
              </div>

              {activeDetail === "overview" && <div className="grid gap-4 xl:grid-cols-2">
                <section className="rounded-xl border bg-card p-4"><h3 className="mb-4 flex items-center gap-2 text-sm font-bold"><Truck className="h-4 w-4 text-emerald-700" />Trip Information</h3><dl className="space-y-3 text-sm">
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Trip date</dt><dd className="text-right font-semibold">{selected.date ? new Date(selected.date).toLocaleDateString("en-IN",{day:"2-digit",month:"short",year:"numeric"}) : "Not recorded"}</dd></div>
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Source warehouse</dt><dd className="text-right font-semibold">{selected.raw?.sourceWarehouseName || selected.warehouse}</dd></div>
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Vehicle</dt><dd className="text-right font-semibold">{selected.raw?.vehicleType || selected.raw?.deliveryPartnerVehicleType || "Not recorded"}</dd></div>
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Vehicle number</dt><dd className="text-right font-semibold">{selected.raw?.vehicleNumber || selected.raw?.deliveryPartnerVehicleNumber || "Not recorded"}</dd></div>
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Farm stops</dt><dd className="text-right font-semibold">{selected.stops}</dd></div>
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Collected weight</dt><dd className="text-right font-semibold">{selected.collectedWeight ? selected.collectedWeight.toLocaleString("en-IN")+" kg" : "Not recorded"}</dd></div>
                  <div className="flex items-center justify-between gap-3"><dt className="text-muted-foreground">Total distance</dt><dd className="text-right font-semibold">{selected.actualDistance ? selected.actualDistance+" km" : "Not recorded"}</dd></div>
                </dl></section>
                <section className="rounded-xl border bg-card p-4"><h3 className="mb-4 flex items-center gap-2 text-sm font-bold"><Route className="h-4 w-4 text-emerald-700" />Collection Route</h3><div className="space-y-3 text-sm"><div className="flex items-center gap-3"><span className="flex h-8 w-8 items-center justify-center rounded-full bg-emerald-100 text-xs font-bold text-emerald-800">1</span><div className="min-w-0"><p className="font-semibold">Farm collection points</p><p className="text-xs text-muted-foreground">{selected.stops} farmer stop(s)</p></div></div><div className="ml-4 h-5 border-l-2 border-dashed border-emerald-300" /><div className="flex items-center gap-3"><span className="flex h-8 w-8 items-center justify-center rounded-full bg-emerald-100 text-xs font-bold text-emerald-800">2</span><div className="min-w-0"><p className="font-semibold">Destination warehouse</p><p className="text-xs text-muted-foreground">{selected.warehouse}</p></div></div><div className="mt-4 grid grid-cols-2 gap-2"><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Trip status</p><p className="mt-1 text-sm font-semibold capitalize">{String(selected.raw?.status || "Completed").replace(/_/g," ")}</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Warehouse handover</p><p className="mt-1 text-sm font-semibold">{selected.raw?.warehouseArrivalAt || selected.raw?.arrivedWarehouseAt || selected.raw?.warehouseArrivedAt ? new Date(selected.raw?.warehouseArrivalAt || selected.raw?.arrivedWarehouseAt || selected.raw?.warehouseArrivedAt).toLocaleDateString("en-IN") : "Not recorded"}</p></div></div><p className="rounded-lg border border-dashed p-3 text-xs text-muted-foreground">A map will appear here when verified route coordinates are available from the pickup route API.</p></div></section>
                <section className="overflow-hidden rounded-xl border bg-card xl:col-span-1"><div className="flex items-center justify-between border-b p-4"><h3 className="flex items-center gap-2 text-sm font-bold"><Sprout className="h-4 w-4 text-emerald-700" />Collected from Farmers</h3><Badge variant="secondary">{selected.collectedWeight ? selected.collectedWeight+" kg" : "Weight not recorded"}</Badge></div>{selectedStops.length ? <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">#</th><th className="p-3">Farmer</th><th className="p-3">Produce</th><th className="p-3 text-right">Quantity</th></tr></thead><tbody>{selectedStops.map((stop:any,index:number)=>{const items=Array.isArray(stop?.orders)&&stop.orders.length?stop.orders:[stop];return items.map((item:any,itemIndex:number)=><tr key={String(item?.id||item?._id||index+"-"+itemIndex)} className="border-t"><td className="p-3">{index+1}</td><td className="p-3 font-medium">{stop?.farmerName||stop?.name||stop?.farmer?.name||"Farmer details unavailable"}</td><td className="p-3">{item?.productName||item?.produceName||item?.product?.name||stop?.productName||"Not specified"}</td><td className="p-3 text-right font-semibold">{item?.actualQuantity??item?.collectedQuantity??"—"} {item?.unit||"kg"}</td></tr>);})}</tbody></table></div>:<div className="p-6 text-sm text-muted-foreground">Farmer and produce details are not available for this trip yet.</div>}</section>
                <section className="rounded-xl border bg-card p-4"><h3 className="mb-4 flex items-center gap-2 text-sm font-bold"><Wallet className="h-4 w-4 text-emerald-700" />Payment & Settlement</h3><div className="space-y-2"><div className="flex items-center justify-between rounded-lg bg-emerald-50 px-3 py-3 text-sm dark:bg-emerald-950/30"><span className="font-medium">Trip earning</span><strong>{selected.amount == null ? "Awaiting calculation" : inr(selected.amount)}</strong></div><div className="flex items-center justify-between px-3 py-2 text-sm"><span className="text-muted-foreground">Amount paid by warehouse</span><strong>{inr(selected.paidAmount)}</strong></div><div className="flex items-center justify-between px-3 py-2 text-sm"><span className="text-muted-foreground">Remaining balance</span><strong className="text-amber-700">{inr(selected.remainingBalance)}</strong></div><div className="mt-2 flex items-center gap-3 rounded-lg border p-3"><div className={`rounded-full p-2 ${selected.isPaid?"bg-emerald-100 text-emerald-700":"bg-amber-100 text-amber-700"}`}>{selected.isPaid?<CheckCircle2 className="h-5 w-5"/>:<Clock3 className="h-5 w-5"/>}</div><div><p className="text-sm font-bold">{statusLabel(selected)}</p><p className="text-xs text-muted-foreground">{selected.isPaid?"Full amount received from warehouse":selected.isPartial?"Part of the trip earning has been paid":"Payment is pending from warehouse"}</p></div></div></div></section>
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
                <section className="rounded-xl border p-4"><h3 className="mb-3 flex items-center gap-2 font-semibold"><Landmark className="h-4 w-4 text-emerald-700" />Payout information</h3><dl className="space-y-3 text-sm"><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Total earned</dt><dd className="font-semibold">{inr(selected.amount)}</dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Total paid</dt><dd className="font-semibold text-emerald-700">{inr(selected.paidAmount)}</dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Remaining balance</dt><dd className="font-bold text-amber-700">{inr(selected.remainingBalance)}</dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Payment reference(s)</dt><dd className="max-w-[60%] break-all text-right font-medium">{selected.raw?.payouts?.map((p: any) => p.paymentReference).filter(Boolean).join(", ") || "Not available"}</dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Latest payment date</dt><dd className="text-right font-medium">{dateText(selected.raw?.payouts?.[0]?.paidAt)}</dd></div><div className="flex justify-between gap-3"><dt className="text-muted-foreground">Status</dt><dd><Badge variant={selected.isPaid ? "success" : "warning"}>{statusLabel(selected)}</Badge></dd></div></dl>{farmerAllocations.length ? <div className="mt-4 border-t pt-3"><h4 className="mb-2 text-sm font-semibold">Farmer-wise cost allocation</h4>{farmerAllocations.map((share: any, index: number) => <div key={String(share.farmerId || index)} className="flex justify-between gap-2 border-b py-2 text-sm last:border-0"><span>{share.farmerName || "Farmer"} · {share.weight ?? "—"} kg</span><strong>{share.amount == null ? "—" : inr(share.amount)}</strong></div>)}</div> : <p className="mt-4 rounded-lg bg-muted/50 p-3 text-xs text-muted-foreground">Farmer-wise cost shares will appear here when the settlement API provides verified allocation records.</p>}</section>
              </div>}

              {activeDetail === "timeline" && <section className="rounded-xl border p-4"><h3 className="mb-4 font-semibold">Trip progress</h3><div className="grid gap-3 sm:grid-cols-4"><div className="rounded-lg bg-emerald-50 p-3"><CheckCircle2 className="h-5 w-5 text-emerald-700" /><p className="mt-2 text-sm font-semibold">Trip assigned</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.assignedAt)}</p></div><div className="rounded-lg bg-emerald-50 p-3"><CheckCircle2 className="h-5 w-5 text-emerald-700" /><p className="mt-2 text-sm font-semibold">Collection completed</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.completedAt || selected.raw?.returnedAt)}</p></div><div className="rounded-lg bg-emerald-50 p-3"><CheckCircle2 className="h-5 w-5 text-emerald-700" /><p className="mt-2 text-sm font-semibold">Warehouse handover</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.warehouseArrivalAt || selected.raw?.arrivedWarehouseAt || selected.raw?.warehouseArrivedAt)}</p></div><div className={`rounded-lg p-3 ${selected.isPaid ? "bg-emerald-50" : "bg-amber-50"}`}>{selected.isPaid ? <CheckCircle2 className="h-5 w-5 text-emerald-700" /> : <Clock3 className="h-5 w-5 text-amber-700" />}<p className="mt-2 text-sm font-semibold">{selected.isPaid ? "Fully paid" : selected.isPartial ? "Partially paid" : "Payment pending"}</p><p className="text-xs text-muted-foreground">{dateText(selected.raw?.payouts?.[0]?.paidAt)}</p></div></div><div className="mt-4 flex items-start gap-2 rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs text-blue-900"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /><p>Payment status is calculated from the earned amount and payments recorded by the warehouse. Any remaining balance is still payable to you.</p></div></section>}
            </CardContent>
          </>}
        </Card>
      </div>
      <p className="text-xs text-muted-foreground"><CalendarDays className="mr-1 inline h-3.5 w-3.5" />Trip records refresh automatically from the farm pickup route service. Missing payment, farmer allocation or verification data is shown as unavailable rather than estimated.</p>
    </div>
  );
}
