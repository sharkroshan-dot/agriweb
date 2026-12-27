"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import toast from "react-hot-toast";

const money = (value: number) => "₹" + Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const readPayload = (value: any) => value?.data?.data ?? value?.data ?? value ?? {};

export default function DeliveryPartnerPaymentsPage() {
  const [selectedTripId, setSelectedTripId] = useState("");
  const [search, setSearch] = useState("");
  const [amount, setAmount] = useState("");
  const [method, setMethod] = useState("bank_transfer");
  const [paymentReference, setPaymentReference] = useState("");
  const [notes, setNotes] = useState("");
  const [requestNotes, setRequestNotes] = useState("");
  const qc = useQueryClient();

  const settlements = useQuery({
    queryKey: ["warehouseFarmCollectionSettlements"],
    queryFn: () => api.get("/warehouse/me/finance/farm-collection-settlements"),
  });
  const finance = useQuery({
    queryKey: ["warehousePartnerFinance"],
    queryFn: () => api.get("/warehouse/me/finance/summary"),
  });
  const reports = useQuery({
    queryKey: ["warehouseFinanceReports"],
    queryFn: () => api.get("/warehouse/me/finance/reports"),
  });

  const settlementData = readPayload(settlements.data);
  const financeData = readPayload(finance.data);
  const reportData = readPayload(reports.data);
  const trips = Array.isArray(settlementData.trips) ? settlementData.trips : [];
  const reportsList = Array.isArray(reportData.reports) ? reportData.reports : [];
  const summary = settlementData.summary || {};
  const availableFunding = Number(financeData.availableFunding || 0);
  const totalOutstanding = Number(summary.totalOutstanding || 0);
  const fundingRequired = Math.max(0, totalOutstanding - availableFunding);

  const partners = useMemo(() => {
    const grouped = new Map<string, any>();
    for (const trip of trips) {
      const key = String(trip.deliveryPartnerId || trip.deliveryPartnerName || trip.id);
      const current = grouped.get(key) || {
        id: key, name: trip.deliveryPartnerName || "Delivery partner",
        trips: [], earnings: 0, paid: 0, balance: 0, unknownEarnings: 0,
      };
      current.trips.push(trip);
      if (trip.earningAvailable) {
        current.earnings += Number(trip.earnedAmount || 0);
        current.balance += Number(trip.remainingBalance || 0);
      } else current.unknownEarnings += 1;
      current.paid += Number(trip.paidAmount || 0);
      grouped.set(key, current);
    }
    return Array.from(grouped.values()).sort((a, b) => b.balance - a.balance);
  }, [trips]);

  const filteredPartners = partners.filter((partner) =>
    String(partner.name).toLowerCase().includes(search.toLowerCase()) ||
    String(partner.id).toLowerCase().includes(search.toLowerCase())
  );
  const selectedTrip = trips.find((trip: any) => trip.id === selectedTripId) || null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["warehouseFarmCollectionSettlements"] });
    qc.invalidateQueries({ queryKey: ["warehousePartnerFinance"] });
    qc.invalidateQueries({ queryKey: ["warehousePartnerPayouts"] });
    qc.invalidateQueries({ queryKey: ["warehouseFinanceReports"] });
  };

  const submitFunding = useMutation({
    mutationFn: () => api.post("/warehouse/me/finance/report", {
      requestedAmount: fundingRequired,
      category: "farm_collection_trip",
      notes: requestNotes.trim() || "Farm collection delivery-partner settlement funding request",
    }),
    onSuccess: () => {
      toast.success("Farm collection funding request sent to Admin");
      setRequestNotes("");
      refresh();
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || "Could not submit funding request"),
  });

  const recordPayment = useMutation({
    mutationFn: () => {
      if (!selectedTrip) throw new Error("Select a farm collection trip");
      return api.post("/warehouse/me/finance/payouts", {
        deliveryPartnerId: String(selectedTrip.deliveryPartnerId || ""),
        amount: Number(amount),
        category: "farm_collection_trip",
        referenceType: "pickup_route",
        referenceId: selectedTrip.id,
        paymentMethod: method,
        paymentReference: paymentReference.trim(),
        notes: notes.trim() || undefined,
      });
    },
    onSuccess: () => {
      toast.success("Farm collection payment recorded");
      setAmount("");
      setPaymentReference("");
      setNotes("");
      refresh();
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not record payment"),
  });

  const loading = settlements.isLoading || finance.isLoading;
  const error = settlements.isError || finance.isError;
  const latestReport = reportsList[0];
  const requestStatus = latestReport?.status || "No request submitted";

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Farm Collection Settlements</h1>
          <p className="text-sm text-muted-foreground">Request Admin funding for completed farm collection trips, then pay delivery partners after funds are received.</p>
        </div>
        <Badge variant="secondary">Farm collection only</Badge>
      </header>

      {error && <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
        <span>Farm collection settlement or warehouse funding data could not be loaded. Totals are not treated as zero.</span>
        <Button size="sm" variant="outline" onClick={() => { settlements.refetch(); finance.refetch(); reports.refetch(); }}>Retry</Button>
      </div>}
      {loading && <div className="rounded-lg border bg-muted/30 p-3 text-sm text-muted-foreground">Loading completed farm collection trips and funding balance…</div>}

      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Completed trips</p><p className="mt-1 text-2xl font-semibold">{loading ? "Loading…" : error ? "Unavailable" : Number(summary.completedTripCount || 0).toLocaleString("en-IN")}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Total farm collection earnings</p><p className="mt-1 text-2xl font-semibold">{loading ? "Loading…" : error ? "Unavailable" : money(summary.totalEarnings)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Paid to partners</p><p className="mt-1 text-2xl font-semibold text-emerald-700">{loading ? "Loading…" : error ? "Unavailable" : money(summary.totalPaid)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Total to pay</p><p className="mt-1 text-2xl font-semibold text-amber-700">{loading ? "Loading…" : error ? "Unavailable" : money(summary.totalOutstanding)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Available warehouse funding</p><p className="mt-1 text-2xl font-semibold text-sky-700">{finance.isLoading ? "Loading…" : finance.isError ? "Unavailable" : money(availableFunding)}</p></CardContent></Card>
      </section>

      <Card className="border-violet-200 dark:border-violet-900">
        <CardHeader className="pb-3"><CardTitle className="flex flex-wrap items-center justify-between gap-2">Request Farm Collection Funding from Admin <Badge variant="secondary">Before partner payment</Badge></CardTitle></CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">All partner balances to pay</p><p className="mt-1 text-xl font-semibold">{loading ? "Loading…" : error ? "Unavailable" : money(totalOutstanding)}</p></div>
            <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Available warehouse balance</p><p className="mt-1 text-xl font-semibold">{finance.isLoading || finance.isError ? "Unavailable" : money(availableFunding)}</p></div>
            <div className="rounded-lg border border-violet-300 bg-violet-50 p-3 dark:bg-violet-950/20"><p className="text-xs text-muted-foreground">Funding required</p><p className="mt-1 text-2xl font-bold text-violet-800 dark:text-violet-300">{loading || finance.isLoading ? "Loading…" : error || finance.isError ? "Unavailable" : money(fundingRequired)}</p><p className="text-xs text-muted-foreground">Total to pay − available balance</p></div>
          </div>
          <div className="grid gap-3 md:grid-cols-[1fr_auto] md:items-end">
            <label className="block text-sm">Request notes (optional)<Input value={requestNotes} onChange={(event) => setRequestNotes(event.target.value)} placeholder="Settlement period or supporting note" /></label>
            <Button disabled={submitFunding.isPending || loading || error || finance.isLoading || finance.isError || fundingRequired <= 0 || Number(summary.earningUnavailableCount || 0) > 0} onClick={() => submitFunding.mutate()}>
              {submitFunding.isPending ? "Sending request…" : "Request " + money(fundingRequired) + " from Admin"}
            </Button>
          </div>
          {Number(summary.earningUnavailableCount || 0) > 0 && <p className="text-sm text-amber-700">Funding request is paused because {summary.earningUnavailableCount} completed trip(s) do not yet have a saved earning amount. Review those trip settlements before requesting funds, so the request is not understated.</p>}
          {fundingRequired <= 0 && !loading && !error && <p className="text-sm text-emerald-700">Available warehouse funding covers the current farm collection balance. No additional funding request is required.</p>}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-sm">
            <div><p className="font-medium">Latest Admin request</p><p className="text-muted-foreground">{latestReport ? money(latestReport.requestedAmount) + " · " + new Date(latestReport.submittedAt || latestReport.createdAt).toLocaleString("en-IN") : "No funding request recorded yet"}</p></div>
            <Badge variant={requestStatus === "received" ? "success" : "secondary"}>{requestStatus}</Badge>
          </div>
          {latestReport?.receivedAmount != null && <p className="text-sm text-emerald-700">Funding received: {money(latestReport.receivedAmount)}</p>}
          <p className="text-xs text-muted-foreground">Partner payments are disabled until Admin funding is received and available in the warehouse ledger. This request includes farm collection balances only.</p>
        </CardContent>
      </Card>

      <div className="grid gap-4 xl:grid-cols-[minmax(260px,0.85fr)_minmax(0,1.5fr)_minmax(300px,1fr)]">
        <Card className="min-w-0">
          <CardHeader className="space-y-3 pb-3">
            <CardTitle>Delivery Partners ({partners.length})</CardTitle>
            <Input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search partner name or ID…" />
          </CardHeader>
          <CardContent className="space-y-2">
            {settlements.isLoading ? <p className="py-8 text-center text-sm text-muted-foreground">Loading partners…</p>
              : settlements.isError ? <p className="py-8 text-center text-sm text-rose-700">Partner balances unavailable.</p>
              : filteredPartners.length ? filteredPartners.map((partner) => (
                <div key={partner.id} className="rounded-lg border p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0"><p className="truncate font-semibold">{partner.name}</p><p className="text-xs text-muted-foreground">{partner.trips.length} completed farm trip(s)</p></div>
                    <Badge variant={partner.balance > 0 ? "warning" : "success"}>{money(partner.balance)} due</Badge>
                  </div>
                  <div className="mt-2 grid grid-cols-2 gap-2 text-xs"><div><p className="text-muted-foreground">Earned</p><p className="font-semibold">{money(partner.earnings)}</p></div><div><p className="text-muted-foreground">Paid</p><p className="font-semibold text-emerald-700">{money(partner.paid)}</p></div></div>
                  {partner.unknownEarnings > 0 && <p className="mt-2 text-xs text-amber-700">{partner.unknownEarnings} trip earning(s) unavailable</p>}
                  <div className="mt-3 border-t pt-3">
                    <div className="mb-2 flex items-center justify-between gap-2">
                      <p className="text-xs font-semibold">All completed farm collection trips</p>
                      <Badge variant="secondary">{partner.trips.length} trips</Badge>
                    </div>
                    <div className="space-y-2">
                      {partner.trips.map((trip: any) => <button key={trip.id} type="button" onClick={() => { setSelectedTripId(trip.id); setAmount(trip.remainingBalance > 0 ? String(trip.remainingBalance) : ""); }} className={"w-full rounded-md border p-2.5 text-left text-xs transition-colors " + (selectedTripId === trip.id ? "border-emerald-500 bg-emerald-50 dark:bg-emerald-950/30" : "hover:bg-muted/50")}>
                        <span className="flex items-center justify-between gap-2">
                          <strong className="min-w-0 truncate">{trip.routeNumber || trip.id}</strong>
                          <Badge variant={trip.paymentStatus === "paid" ? "success" : trip.paymentStatus === "partially_paid" ? "warning" : "secondary"}>{String(trip.paymentStatus || "unpaid").replaceAll("_", " ")}</Badge>
                        </span>
                        <span className="mt-1 block text-muted-foreground">{trip.routeDate ? new Date(trip.routeDate).toLocaleDateString("en-IN") : "Date not recorded"} · {trip.distanceKm != null ? Number(trip.distanceKm).toLocaleString("en-IN") + " km" : "Distance unavailable"} · {trip.collectedWeightKg != null ? Number(trip.collectedWeightKg).toLocaleString("en-IN") + " kg" : "Weight unavailable"}</span>
                        <span className="mt-2 grid grid-cols-3 gap-1 border-t pt-2">
                          <span><span className="block text-muted-foreground">Earned</span><strong>{trip.earnedAmount == null ? "—" : money(trip.earnedAmount)}</strong></span>
                          <span><span className="block text-muted-foreground">Paid</span><strong className="text-emerald-700">{money(trip.paidAmount)}</strong></span>
                          <span><span className="block text-muted-foreground">Balance</span><strong className="text-amber-700">{trip.remainingBalance == null ? "—" : money(trip.remainingBalance)}</strong></span>
                        </span>
                      </button>)}
                    </div>
                  </div>
                </div>
              )) : <p className="py-8 text-center text-sm text-muted-foreground">No completed farm collection trips found.</p>}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader><CardTitle>{selectedTrip ? "Trip settlement · " + selectedTrip.routeNumber : "Farm collection trip details"}</CardTitle></CardHeader>
          <CardContent>
            {!selectedTrip ? <div className="flex min-h-64 items-center justify-center text-center text-sm text-muted-foreground">Select a trip from a delivery partner to review its earnings and payment history.</div> : <div className="space-y-4">
              <div><p className="text-lg font-semibold">{selectedTrip.deliveryPartnerName || "Delivery partner"}</p><p className="text-xs text-muted-foreground">Farm collection · {selectedTrip.routeNumber} · {selectedTrip.routeDate ? new Date(selectedTrip.routeDate).toLocaleDateString("en-IN") : "Date not recorded"}</p></div>
              <div className="grid gap-2 sm:grid-cols-3">
                <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Trip earnings</p><p className="font-semibold">{selectedTrip.earnedAmount == null ? "Unavailable" : money(selectedTrip.earnedAmount)}</p></div>
                <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Paid</p><p className="font-semibold text-emerald-700">{money(selectedTrip.paidAmount)}</p></div>
                <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Remaining</p><p className="font-semibold text-amber-700">{selectedTrip.remainingBalance == null ? "Unavailable" : money(selectedTrip.remainingBalance)}</p></div>
              </div>
              <div className="rounded-lg border p-3">
                <p className="mb-2 text-sm font-semibold">Payment history</p>
                {selectedTrip.payouts?.length ? selectedTrip.payouts.map((payout: any) => <div key={payout.id || payout._id} className="flex flex-wrap justify-between gap-2 border-t py-2 text-sm"><div><p className="font-medium">{money(payout.amount)}</p><p className="text-xs text-muted-foreground">{payout.paymentMethod} · {payout.paymentReference || "No reference"}</p></div><Badge variant="success">Paid</Badge></div>) : <p className="text-sm text-muted-foreground">No payments recorded for this trip.</p>}
              </div>
            </div>}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader><CardTitle>Operations · Pay Farm Collection Partner</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            {!selectedTrip ? <p className="py-8 text-center text-sm text-muted-foreground">Select a trip to enable payment.</p> : <>
              <div className="rounded-lg bg-muted/50 p-3"><p className="text-sm font-semibold">{selectedTrip.deliveryPartnerName}</p><p className="text-xs text-muted-foreground">{selectedTrip.routeNumber}</p><p className="mt-1 text-sm">Outstanding: <strong>{selectedTrip.remainingBalance == null ? "Unavailable" : money(selectedTrip.remainingBalance)}</strong></p></div>
              <label className="block text-sm">Payment amount<Input type="number" min="0.01" max={selectedTrip.remainingBalance || 0} step="0.01" value={amount} onChange={(event) => setAmount(event.target.value)} placeholder="Enter payment amount" /></label>
              <Button type="button" variant="outline" size="sm" onClick={() => setAmount(selectedTrip.remainingBalance > 0 ? String(selectedTrip.remainingBalance) : "")} disabled={selectedTrip.remainingBalance == null || selectedTrip.remainingBalance <= 0}>Use full balance</Button>
              <label className="block text-sm">Payment method<select className="mt-1 h-10 w-full rounded-md border bg-background px-3" value={method} onChange={(event) => setMethod(event.target.value)}><option value="bank_transfer">Bank transfer</option><option value="upi">UPI</option><option value="cash">Cash</option></select></label>
              <label className="block text-sm">UTR / payment reference<Input value={paymentReference} onChange={(event) => setPaymentReference(event.target.value)} placeholder="Actual transaction reference" /></label>
              <label className="block text-sm">Notes (optional)<Input value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Payment note" /></label>
              <Button className="w-full" disabled={recordPayment.isPending || selectedTrip.remainingBalance == null || !(Number(amount) > 0) || Number(amount) > Number(selectedTrip.remainingBalance) + 0.001 || paymentReference.trim().length < 3 || availableFunding + 0.001 < Number(amount) || fundingRequired > 0} onClick={() => recordPayment.mutate()}>
                {recordPayment.isPending ? "Recording…" : "Confirm farm collection payment"}
              </Button>
              {fundingRequired > 0 && <p className="text-xs text-amber-700">Payment is locked until Admin funding is received. Current funding shortfall: {money(fundingRequired)}.</p>}
              {selectedTrip.remainingBalance == null && <p className="text-xs text-amber-700">This trip has no saved earning amount. Resolve its settlement calculation before payment.</p>}
              {availableFunding + 0.001 < Number(amount) && <p className="text-xs text-amber-700">The payment amount exceeds available warehouse funding.</p>}
              <p className="text-xs text-muted-foreground">This screen records Farm Collection payouts only. Nearby customer delivery payouts and the delivery partner's own Trip Settlement page remain separate.</p>
            </>}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
