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
const today = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

export default function DeliveryPartnerSettlementsPage() {
  const [workDate, setWorkDate] = useState(today());
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [method, setMethod] = useState("upi");
  const [reference, setReference] = useState("");
  const [notes, setNotes] = useState("");
  const qc = useQueryClient();

  const settlements = useQuery({
    queryKey: ["warehouseDailyDeliverySettlements", workDate],
    queryFn: async () => readPayload(await api.get("/warehouse/me/daily-delivery-settlements", { params: { date: workDate } })),
    refetchInterval: 20000,
    retry: 1,
  });
  const data = settlements.data || {};
  const partners = Array.isArray(data.partners) ? data.partners : [];
  const history = Array.isArray(data.history) ? data.history : [];
  const summary = data.summary || {};
  const filtered = useMemo(() => partners.filter((p: any) =>
    String(p.name || p.partnerName || "").toLowerCase().includes(search.toLowerCase()) ||
    String(p.partnerCode || p.partnerId || p.deliveryPartnerId || "").toLowerCase().includes(search.toLowerCase())
  ), [partners, search]);
  const selected = partners.find((p: any) => p.deliveryPartnerId === selectedId) || null;

  const pay = useMutation({
    mutationFn: async () => {
      if (!selected) throw new Error("Select a delivery partner");
      return api.post(`/warehouse/me/daily-delivery-settlements/${selected.deliveryPartnerId}/pay`, {
        paymentMethod: method, reference: reference.trim() || null, notes: notes.trim() || null,
      }, { params: { date: workDate } });
    },
    onSuccess: () => {
      toast.success("Daily delivery partner payment recorded");
      setReference(""); setNotes("");
      qc.invalidateQueries({ queryKey: ["warehouseDailyDeliverySettlements"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not record partner payment"),
  });

  return <div className="space-y-5 p-4 md:p-6">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><h1 className="text-2xl font-bold">Delivery Partner Settlements</h1><p className="mt-1 text-sm text-muted-foreground">Fixed daily customer-delivery wages for Main Warehouse delivery partners. Farm collection trip payments are managed separately.</p></div>
      <div className="flex items-center gap-2"><label className="text-sm font-medium">Work date</label><Input className="w-auto" type="date" value={workDate} onChange={e => { setWorkDate(e.target.value); setSelectedId(""); }}/><Button variant="outline" onClick={() => settlements.refetch()}>Refresh</Button></div>
    </div>

    {settlements.isError && <div className="rounded-lg border border-rose-300 bg-rose-50 p-3 text-sm text-rose-800">Could not load daily settlements. Check the backend connection and your Main Warehouse access.</div>}
    <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
      {[
        ["Delivery partners", summary.totalPartners ?? partners.length],
        ["Eligible today", summary.eligiblePartners ?? partners.filter((p: any) => p.eligible).length],
        ["Total to pay", money(summary.totalPayable)],
        ["Paid to partners", money(summary.paidAmount)],
        ["Pending payment", money(summary.pendingAmount)],
      ].map(([label, value]) => <Card key={String(label)}><CardContent className="p-4"><p className="text-sm text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-semibold tabular-nums">{settlements.isLoading ? "Loading…" : value}</p></CardContent></Card>)}
    </section>

    <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(320px,0.8fr)]">
      <Card>
        <CardHeader><CardTitle>Daily partner settlements</CardTitle><p className="text-sm text-muted-foreground">One confirmed customer-delivery assignment qualifies the partner for the full ₹1,000 daily rate. Delivered count is for reporting only.</p></CardHeader>
        <CardContent className="space-y-3">
          <Input placeholder="Search partner name or ID…" value={search} onChange={e => setSearch(e.target.value)}/>
          <div className="overflow-x-auto"><table className="w-full min-w-[700px] text-sm">
            <thead><tr className="border-b text-left text-muted-foreground"><th className="p-2">Delivery partner</th><th className="p-2">Assigned</th><th className="p-2">Delivered</th><th className="p-2">Payable</th><th className="p-2">Status</th><th className="p-2">Action</th></tr></thead>
            <tbody>{filtered.map((p: any) => <tr key={p.deliveryPartnerId} className="border-b">
              <td className="p-2"><p className="font-medium">{p.name || p.partnerName || "Delivery Partner"}</p><p className="text-xs text-muted-foreground">{p.partnerCode || p.partnerId || p.deliveryPartnerId}</p></td>
              <td className="p-2">{p.assignedOrderCount || 0}</td><td className="p-2">{p.deliveredCount || 0}</td><td className="p-2 font-semibold">{money(p.payableAmount)}</td>
              <td className="p-2"><Badge variant={p.paymentStatus === "paid" ? "success" : p.eligible ? "warning" : "secondary"}>{p.paymentStatus === "paid" ? "Paid" : p.eligible ? "Pending" : "Not assigned"}</Badge></td>
              <td className="p-2"><Button size="sm" variant={selectedId === p.deliveryPartnerId ? "default" : "outline"} disabled={!p.eligible || p.paymentStatus === "paid"} onClick={() => {setSelectedId(p.deliveryPartnerId);setReference("");}}>{p.paymentStatus === "paid" ? "Paid" : "Select"}</Button></td>
            </tr>)}</tbody>
          </table></div>
          {!filtered.length && <p className="py-8 text-center text-sm text-muted-foreground">{settlements.isLoading ? "Loading partners…" : "No approved delivery partners or assignments found for this date."}</p>}
        </CardContent>
      </Card>

      <Card className="border-emerald-200">
        <CardHeader className="bg-emerald-50/70"><CardTitle className="text-base">Settlement Operation</CardTitle><p className="text-sm text-muted-foreground">Record the actual daily payment to the selected partner.</p></CardHeader>
        <CardContent className="space-y-3 p-4">
          {!selected ? <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">Select an eligible unpaid partner from the table.</p> : <>
            <div><p className="font-semibold">{selected.name || selected.partnerName || "Delivery Partner"}</p><p className="text-xs text-muted-foreground">{selected.partnerCode || selected.deliveryPartnerId} · {workDate}</p></div>
            <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Fixed daily payable</p><p className="text-2xl font-bold text-emerald-700">{money(selected.payableAmount)}</p><p className="text-xs text-muted-foreground">Assignment count does not change the daily rate.</p></div>
            <div className="grid grid-cols-3 gap-2">{[["upi","UPI"],["bank_transfer","Bank"],["cash","Cash"]].map(([value,label])=><Button key={value} size="sm" variant={method===value?"default":"outline"} onClick={()=>{setMethod(value);setReference("");}}>{label}</Button>)}</div>
            {method !== "cash" && <label className="block text-sm font-medium">Successful transaction reference / UTR<Input value={reference} onChange={e=>setReference(e.target.value)} placeholder="Enter UPI UTR or bank reference"/></label>}
            {method === "cash" && <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">Confirm that cash has actually been handed to the partner before recording this payment.</p>}
            <label className="block text-sm font-medium">Notes (optional)<Input value={notes} onChange={e=>setNotes(e.target.value)} placeholder="Payment note"/></label>
            <Button className="w-full" disabled={pay.isPending || (method !== "cash" && !reference.trim())} onClick={()=>pay.mutate()}>{pay.isPending ? "Recording payment…" : `Confirm ₹1,000 payment`}</Button>
            <p className="text-xs text-muted-foreground">A payment record is an accounting entry, not an automatic bank or UPI transfer. Complete the transfer or cash handover first.</p>
          </>}
        </CardContent>
      </Card>
    </div>

    <Card><CardHeader><CardTitle>Daily payment history</CardTitle></CardHeader><CardContent><div className="overflow-x-auto"><table className="w-full min-w-[600px] text-sm"><thead><tr className="border-b text-left text-muted-foreground"><th className="p-2">Work date</th><th className="p-2">Partner ID</th><th className="p-2">Amount</th><th className="p-2">Method</th><th className="p-2">Reference</th><th className="p-2">Paid at</th></tr></thead><tbody>{history.filter((row: any)=>row.workDate===workDate).map((row: any)=><tr className="border-b" key={row.id}><td className="p-2">{row.workDate}</td><td className="p-2">{row.deliveryPartnerId}</td><td className="p-2">{money(row.amount)}</td><td className="p-2">{row.paymentMethod}</td><td className="p-2">{row.reference || "—"}</td><td className="p-2">{row.paidAt ? new Date(row.paidAt).toLocaleString("en-IN") : "—"}</td></tr>)}</tbody></table>{!history.filter((row: any)=>row.workDate===workDate).length && <p className="py-6 text-center text-sm text-muted-foreground">No payments recorded for this date.</p>}</div></CardContent></Card>
  </div>;
}
