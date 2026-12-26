"use client";

import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import { Banknote, Fuel, RefreshCw, Truck, Wallet } from "lucide-react";
import toast from "react-hot-toast";

const unwrap = (value: any) => value?.data?.data ?? value?.data ?? value ?? {};
const money = (value: any) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 }).format(Number(value || 0));
const today = () => new Date().toISOString().slice(0, 10);

export default function LocalHubFinancePage() {
  const { data: session } = useSession();
  const qc = useQueryClient();
  const [partnerUserId, setPartnerUserId] = useState("");
  const [workDate, setWorkDate] = useState(today());
  const [completedDeliveries, setCompletedDeliveries] = useState("0");
  const [shiftPayment, setShiftPayment] = useState("1000");
  const [approvedFuel, setApprovedFuel] = useState("0");
  const [approvedOtherExpenses, setApprovedOtherExpenses] = useState("0");
  const [settlementNote, setSettlementNote] = useState("");
  const financeQuery = useQuery({ queryKey: ["local-hub-finance"], queryFn: async () => unwrap(await api.get("/hub/me/finance")), enabled: Boolean(session?.user), refetchInterval: 30000 });
  const codQuery = useQuery({ queryKey: ["hub-cod-handovers"], queryFn: async () => unwrap(await api.get("/hub/me/cod-handovers")), enabled: Boolean(session?.user), refetchInterval: 15000 });
  const data = financeQuery.data || {}; const totals = data.totals || {}; const partnerOptions = data.deliveryPartners || []; const settlements = data.dailyPartnerSettlements || []; const handovers = codQuery.data?.handovers || [];
  const [handoverMethod, setHandoverMethod] = useState("cash"); const [handoverReference, setHandoverReference] = useState(""); const [handoverNotes, setHandoverNotes] = useState("");
  const createSettlement = useMutation({ mutationFn: () => api.post("/hub/me/finance/delivery-settlements", { partnerUserId, workDate, completedDeliveries: Number(completedDeliveries), shiftPayment: Number(shiftPayment), approvedFuel: Number(approvedFuel), approvedOtherExpenses: Number(approvedOtherExpenses), note: settlementNote || null }), onSuccess: () => { toast.success("Daily partner payable recorded"); setSettlementNote(""); qc.invalidateQueries({ queryKey: ["local-hub-finance"] }); }, onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not record daily payment") });
  const paySettlement = useMutation({ mutationFn: (id: string) => api.post("/hub/me/finance/delivery-settlements/" + id + "/pay", {}), onSuccess: () => { toast.success("Payment credited to partner wallet"); qc.invalidateQueries({ queryKey: ["local-hub-finance"] }); }, onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not pay settlement") });
  const receiveHandover = useMutation({ mutationFn: (id: string) => api.post("/hub/me/cod-handovers/" + id + "/receive", {}), onSuccess: () => { toast.success("Cash receipt confirmed"); qc.invalidateQueries({ queryKey: ["hub-cod-handovers"] }); }, onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not confirm receipt") });
  const handoverAdmin = useMutation({ mutationFn: (id: string) => api.post("/hub/me/cod-handovers/" + id + "/handover-admin", { method: handoverMethod, reference: handoverReference || null, notes: handoverNotes || null }), onSuccess: () => { toast.success("COD handover sent to Admin for verification"); setHandoverReference(""); setHandoverNotes(""); qc.invalidateQueries({ queryKey: ["hub-cod-handovers"] }); }, onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not hand over COD") });

  return <div className="mx-auto w-full max-w-7xl space-y-6 pb-10">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div><p className="text-sm font-medium text-emerald-700">Local Hub Operations</p><h1 className="mt-1 text-2xl font-bold tracking-tight">Daily Payments & Transport</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">Manage daily customer-delivery partner pay and COD cash received from delivery partners. Farm collection transport costs belong to the parent Warehouse.</p></div>
      <Button variant="outline" onClick={() => financeQuery.refetch()} disabled={financeQuery.isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${financeQuery.isFetching ? "animate-spin" : ""}`} />Refresh</Button>
    </header>
    {financeQuery.isError && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">Finance data could not be loaded. Refresh or check your Local Hub access.</p>}
    <div className="grid gap-3 sm:grid-cols-3">
      {[
        ["Partner payable", totals.partnerPayable, "All recorded daily shifts", Wallet],
        ["Pending partner payment", totals.pendingPartnerPayable, "Not yet paid", Banknote],
        ["Farm collection transport", totals.collectionTransport, "Recorded transporter expenses", Truck],
      ].map(([label, value, note, Icon]: any) => <Card key={label}><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-emerald-50 p-3 text-emerald-700"><Icon className="h-5 w-5"/></div><div><p className="text-sm text-muted-foreground">{label}</p><p className="text-xl font-bold tabular-nums">{money(value)}</p><p className="text-xs text-muted-foreground">{note}</p></div></CardContent></Card>)}
    </div>
    <div className="grid gap-5 xl:grid-cols-2">
      <Card><CardHeader><CardTitle className="flex items-center gap-2"><Banknote className="h-5 w-5"/>Record daily delivery partner payment</CardTitle><CardDescription>Default shift amount is ₹1,000. Fuel and other expenses are separate only when approved.</CardDescription></CardHeader><CardContent><form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); createSettlement.mutate(); }}>
        <div className="space-y-1 sm:col-span-2"><label className="text-sm font-medium">Delivery partner</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={partnerUserId} onChange={(e) => setPartnerUserId(e.target.value)} required><option value="">Select delivery partner</option>{partnerOptions.map((p: any) => <option key={p.id} value={p.id}>{p.name}{p.phone ? ` · ${p.phone}` : ""}</option>)}</select></div>
        <div className="space-y-1"><label className="text-sm font-medium">Work date</label><Input type="date" value={workDate} onChange={(e) => setWorkDate(e.target.value)} required/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Completed deliveries</label><Input type="number" min="0" value={completedDeliveries} onChange={(e) => setCompletedDeliveries(e.target.value)}/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Daily shift payment (₹)</label><Input type="number" min="0" step="0.01" value={shiftPayment} onChange={(e) => setShiftPayment(e.target.value)} required/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Approved fuel (₹)</label><Input type="number" min="0" step="0.01" value={approvedFuel} onChange={(e) => setApprovedFuel(e.target.value)}/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Other approved expenses (₹)</label><Input type="number" min="0" step="0.01" value={approvedOtherExpenses} onChange={(e) => setApprovedOtherExpenses(e.target.value)}/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Note (optional)</label><Input value={settlementNote} onChange={(e) => setSettlementNote(e.target.value)} placeholder="Shift / route reference"/></div>
        <div className="rounded-lg bg-muted/40 p-3 sm:col-span-2"><p className="text-xs text-muted-foreground">Total daily payable</p><p className="text-2xl font-bold">{money(Number(shiftPayment || 0) + Number(approvedFuel || 0) + Number(approvedOtherExpenses || 0))}</p></div>
        <Button className="sm:col-span-2" type="submit" disabled={!partnerUserId || createSettlement.isPending}>{createSettlement.isPending ? "Recording…" : "Record daily payable"}</Button>
      </form></CardContent></Card>

    </div>

    <Card><CardHeader><CardTitle>Customer delivery COD handovers</CardTitle><CardDescription>Delivery Partner → Local Hub → AgriConnect Admin. Confirm physical cash before recording the Admin handover.</CardDescription></CardHeader><CardContent className="space-y-3">{handovers.length === 0 ? <p className="py-5 text-center text-sm text-muted-foreground">No COD cash handovers recorded.</p> : handovers.map((h: any) => <div key={h.id} className="space-y-3 rounded-lg border p-3"><div className="flex flex-wrap items-center justify-between gap-2"><div><p className="font-semibold">COD handover · {h.orderNumbers?.join(", ") || "Order group"}</p><p className="text-xs text-muted-foreground">Partner {String(h.deliveryPartnerUserId || "").slice(-6)} · {h.settlementIds?.length || 0} order(s)</p></div><div className="text-right"><p className="text-lg font-bold">{money(h.amount)}</p><Badge variant={h.status === "verified" ? "success" : h.status === "awaiting_hub_receipt" ? "warning" : "secondary"}>{h.status}</Badge></div></div>{h.status === "awaiting_hub_receipt" && <Button size="sm" disabled={receiveHandover.isPending} onClick={() => receiveHandover.mutate(h.id)}>Confirm cash received from partner</Button>}{h.status === "received_by_hub" && <div className="grid gap-2 sm:grid-cols-2"><select className="h-10 rounded-md border bg-background px-3 text-sm" value={handoverMethod} onChange={(e) => setHandoverMethod(e.target.value)}><option value="cash">Physical cash</option><option value="upi">UPI transfer</option><option value="bank_transfer">Bank transfer</option></select><Input value={handoverReference} onChange={(e) => setHandoverReference(e.target.value)} placeholder="Admin transfer reference"/><Input className="sm:col-span-2" value={handoverNotes} onChange={(e) => setHandoverNotes(e.target.value)} placeholder="Handover note (optional)"/><Button className="sm:col-span-2" size="sm" disabled={handoverAdmin.isPending || (handoverMethod !== "cash" && !handoverReference.trim())} onClick={() => handoverAdmin.mutate(h.id)}>Record handover to AgriConnect Admin</Button></div>}{h.status === "handed_to_admin" && <p className="text-xs text-muted-foreground">Waiting for Admin to confirm receipt. Not reconciled yet.</p>}</div>)}</CardContent></Card>
    <Card><CardHeader><CardTitle>Daily delivery partner settlements</CardTitle><CardDescription>Each partner and work date can be settled only once.</CardDescription></CardHeader><CardContent className="space-y-3">{settlements.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">No daily payments recorded yet.</p> : settlements.map((row: any) => <div key={row.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3"><div><p className="font-semibold">{row.partnerName}</p><p className="text-xs text-muted-foreground">{String(row.workDate || "").slice(0,10)} · {row.completedDeliveries || 0} deliveries · Shift {money(row.shiftPayment)} + fuel {money(row.approvedFuel)} + other {money(row.approvedOtherExpenses)}</p><p className="mt-1 text-sm font-bold">{money(row.totalPayable)}</p></div><div className="flex items-center gap-2"><Badge variant="outline">{row.status}</Badge>{row.status !== "paid" && <Button size="sm" disabled={paySettlement.isPending || row.status === "processing"} onClick={() => { if (window.confirm(`Credit ${money(row.totalPayable)} to ${row.partnerName}'s AgriConnect wallet?`)) paySettlement.mutate(row.id); }}>Pay partner</Button>}</div></div>)}</CardContent></Card>
    <Card><CardHeader><CardTitle>Farm collection transport expenses</CardTitle><CardDescription>Pending expenses are visible to Admin for reconciliation.</CardDescription></CardHeader><CardContent className="space-y-3">{collectionExpenses.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">No farm collection transport expenses recorded.</p> : collectionExpenses.map((row: any) => <div key={row.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3"><div><p className="font-semibold">{row.transporterName}</p><p className="text-xs text-muted-foreground">{row.collectionReference} · {row.farmerName || "Farmer"} · {row.orderNumber || "Order"} · {String(row.workDate || "").slice(0,10)}</p></div><div className="text-right"><p className="font-bold">{money(row.amount)}</p><Badge variant="outline">{row.status}</Badge><p className="text-xs text-muted-foreground">Farmer deduction: {row.farmerDeductionStatus || "pending approval"}</p></div></div>)}</CardContent></Card>
  </div>;
}
