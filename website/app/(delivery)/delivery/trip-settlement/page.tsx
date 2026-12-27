"use client";

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { Banknote, CalendarDays, CheckCircle2, Clock3, RefreshCw, Route, Truck, Wallet } from "lucide-react";
import { DeliveryPageHeader } from "../../../components/delivery/delivery-page-header";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "../../../components/ui/tabs";
import { api } from "../../../lib/api/client";

type SettlementTab = "all" | "pending" | "approved" | "paid";
const inr = (value: any) => "₹" + Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const normalize = (value: any) => String(value || "").trim().toLowerCase().replace(/[ -]+/g, "_");
const completedStatuses = new Set(["completed", "returned_to_warehouse", "arrived_warehouse", "warehouse_received", "received", "stored"]);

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

export default function DeliveryTripSettlementPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken as string | undefined;
  const [tab, setTab] = useState<SettlementTab>("all");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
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
      const stops = Array.isArray(route?.stops) ? route.stops : [];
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
    if (tab === "paid") return record.isPaid;
    if (tab === "approved") return record.isApproved && !record.isPaid;
    if (tab === "pending") return !record.isApproved && !record.isPaid;
    return true;
  });
  const paidTotal = records.filter((x: any) => x.isPaid).reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0);
  const approvedTotal = records.filter((x: any) => x.isApproved && !x.isPaid).reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0);
  const knownAmountCount = records.filter((x: any) => x.amount != null).length;

  return (
    <div className="space-y-6 pb-8">
      <DeliveryPageHeader
        eyebrow="Warehouse pickup"
        title="Trip Settlement"
        description="Review completed farm collection trips and track their settlement status."
        icon={Banknote}
        action={<Button variant="outline" size="sm" onClick={() => refetch()} disabled={isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${isFetching ? "animate-spin" : ""}`} />Refresh</Button>}
      />

      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card><CardContent className="p-4"><div className="flex items-center gap-2 text-sm text-muted-foreground"><Route className="h-4 w-4" />Completed trips</div><p className="mt-2 text-2xl font-bold">{records.length}</p></CardContent></Card>
        <Card><CardContent className="p-4"><div className="flex items-center gap-2 text-sm text-muted-foreground"><Clock3 className="h-4 w-4" />Awaiting settlement</div><p className="mt-2 text-2xl font-bold">{records.filter((x: any) => !x.isApproved && !x.isPaid).length}</p></CardContent></Card>
        <Card><CardContent className="p-4"><div className="flex items-center gap-2 text-sm text-muted-foreground"><CheckCircle2 className="h-4 w-4" />Approved, unpaid</div><p className="mt-2 text-2xl font-bold">{inr(approvedTotal)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><div className="flex items-center gap-2 text-sm text-muted-foreground"><Wallet className="h-4 w-4" />Paid trip total</div><p className="mt-2 text-2xl font-bold text-emerald-700">{inr(paidTotal)}</p></CardContent></Card>
      </section>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-base">Farm collection trip payments</CardTitle>
          <CardDescription>Only warehouse pickup routes confirmed as completed are listed. Payment amounts and statuses are shown only when returned by the backend.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <Tabs value={tab} onValueChange={(value) => setTab(value as SettlementTab)}>
            <TabsList className="flex h-auto flex-wrap">
              <TabsTrigger value="all">All trips</TabsTrigger>
              <TabsTrigger value="pending">Pending</TabsTrigger>
              <TabsTrigger value="approved">Approved</TabsTrigger>
              <TabsTrigger value="paid">Paid</TabsTrigger>
            </TabsList>
          </Tabs>

          {isLoading ? <div className="space-y-3">{[1,2,3].map((item) => <div key={item} className="h-24 animate-pulse rounded-xl bg-muted" />)}</div>
          : isError ? <div className="py-10 text-center"><p className="font-semibold">Unable to load farm collection trips</p><Button className="mt-3" variant="outline" onClick={() => refetch()}>Try again</Button></div>
          : filtered.length === 0 ? <div className="rounded-xl border border-dashed p-8 text-center"><Truck className="mx-auto h-8 w-8 text-muted-foreground" /><p className="mt-2 font-medium">No completed trips in this section</p><p className="mt-1 text-sm text-muted-foreground">Complete a farm collection route and confirm warehouse handover to see it here.</p></div>
          : <div className="space-y-3">{filtered.map((record: any) => {
            const isOpen = Boolean(expanded[record.id]);
            const statusLabel = record.isPaid ? "Paid" : record.isApproved ? "Approved · Awaiting payment" : record.status ? record.status.replace(/_/g, " ") : "Awaiting Admin settlement";
            return <div key={record.id} className="rounded-xl border border-border p-4">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2"><h3 className="font-semibold">{record.number}</h3><Badge variant={record.isPaid ? "success" : record.isApproved ? "secondary" : "warning"}>{statusLabel}</Badge></div>
                  <p className="mt-1 text-sm text-muted-foreground">{record.warehouse}</p>
                  <p className="mt-1 text-xs text-muted-foreground">{record.date ? new Date(record.date).toLocaleString("en-IN") : "Completion date unavailable"}</p>
                </div>
                <div className="text-left sm:text-right"><p className="text-xs text-muted-foreground">Trip payment</p><p className="text-xl font-bold">{record.amount == null ? "Awaiting calculation" : inr(record.amount)}</p></div>
              </div>
              <div className="mt-3 grid grid-cols-2 gap-3 rounded-lg bg-muted/40 p-3 text-sm sm:grid-cols-3">
                <div><p className="text-xs text-muted-foreground">Farm stops</p><p className="font-semibold">{record.stops}</p></div>
                <div><p className="text-xs text-muted-foreground">Collected weight</p><p className="font-semibold">{record.collectedWeight ? record.collectedWeight.toLocaleString("en-IN") + " kg" : "Not recorded"}</p></div>
                <div><p className="text-xs text-muted-foreground">Actual distance</p><p className="font-semibold">{record.actualDistance ? record.actualDistance.toLocaleString("en-IN") + " km" : "Not recorded"}</p></div>
              </div>
              <div className="mt-3 flex justify-end"><Button size="sm" variant="outline" onClick={() => setExpanded((current) => ({ ...current, [record.id]: !isOpen }))}>{isOpen ? "Hide details" : "View trip details"}</Button></div>
              {isOpen && <div className="mt-3 rounded-lg border p-3 text-sm">
                <h4 className="mb-2 font-semibold">Settlement details</h4>
                <div className="grid gap-2 sm:grid-cols-2">
                  <p>Fixed base: <strong>{record.payment?.fixedBaseAmount == null ? "Not configured" : inr(record.payment.fixedBaseAmount)}</strong></p>
                  <p>Included distance: <strong>{record.payment?.includedDistanceKm ?? "Not configured"} km</strong></p>
                  <p>Extra distance: <strong>{record.payment?.extraDistanceKm ?? "Not recorded"} km</strong></p>
                  <p>Extra-km rate: <strong>{record.payment?.extraKmRate == null ? "Not configured" : inr(record.payment.extraKmRate)}</strong></p>
                  <p>Actual trip cost: <strong>{record.amount == null ? "Not calculated" : inr(record.amount)}</strong></p>
                  <p>Payment reference: <strong>{record.payment?.transactionReference || record.payment?.reference || "Not available"}</strong></p>
                </div>
                <p className="mt-3 rounded-md bg-amber-50 p-3 text-xs text-amber-900">The Delivery Partner can view trip details and settlement status. Admin approval and actual payout must be completed through the Admin finance workflow.</p>
              </div>}
            </div>;
          })}</div>}
          <p className="text-xs text-muted-foreground">Showing {filtered.length} of {records.length} completed farm collection trips. {knownAmountCount === 0 && records.length > 0 ? "The current pickup API does not return trip payment amounts yet, so no estimated or invented payable is displayed." : ""}</p>
        </CardContent>
      </Card>
    </div>
  );
}
