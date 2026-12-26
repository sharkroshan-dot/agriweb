"use client";

import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../../../../components/ui/card";
import { Button } from "../../../../components/ui/button";
import { Input } from "../../../../components/ui/input";
import { Badge } from "../../../../components/ui/badge";
import { RefreshCw, Truck, Wallet } from "lucide-react";
import toast from "react-hot-toast";

const unwrap = (v: any) => v?.data?.data ?? v?.data ?? v ?? {};
const money = (v: any) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(Number(v || 0));
const today = () => new Date().toISOString().slice(0, 10);

export default function WarehouseCollectionExpensesPage() {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState("");
  const [transporterName, setTransporterName] = useState("");
  const [workDate, setWorkDate] = useState(today());
  const [amount, setAmount] = useState("");
  const [method, setMethod] = useState("upi");
  const [reference, setReference] = useState("");
  const [farmerPaidDirectly, setFarmerPaidDirectly] = useState(false);
  const [farmerPaymentReference, setFarmerPaymentReference] = useState("");
  const [note, setNote] = useState("");
  const query = useQuery({ queryKey: ["warehouse-collection-expenses"], queryFn: async () => unwrap(await api.get("/warehouse/me/finance/collection-expenses")), refetchInterval: 60000 });
  const data = query.data || {};
  const create = useMutation({
    mutationFn: () => api.post("/warehouse/me/finance/collection-expenses", { collectionJobId: jobId, transporterName, workDate, amount: Number(amount), paymentMethod: method, paymentReference: reference || null, farmerPaidDirectly, farmerPaymentReference: farmerPaidDirectly ? farmerPaymentReference : null, note: note || null }),
    onSuccess: () => { toast.success("Warehouse farm-collection expense recorded for Admin review"); setJobId(""); setTransporterName(""); setAmount(""); setReference(""); setFarmerPaidDirectly(false); setFarmerPaymentReference(""); setNote(""); qc.invalidateQueries({ queryKey: ["warehouse-collection-expenses"] }); },
    onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not record expense"),
  });
  return <div className="mx-auto max-w-7xl space-y-6 pb-10">
    <header className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-sm font-medium text-emerald-700">Warehouse Finance</p><h1 className="mt-1 text-2xl font-bold">Farm Collection Transport Expenses</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">Warehouse records the verified farm-to-warehouse collection trip and its agreed cost. Admin approves the farmer-funded deduction. Local Hub then pays the transporter after verifying the collection.</p></div><Button variant="outline" onClick={() => query.refetch()} disabled={query.isFetching}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></header>
    <div className="grid gap-3 sm:grid-cols-3"><Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Total recorded</p><p className="mt-1 text-2xl font-bold">{money(data.totals?.recorded)}</p></CardContent></Card><Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Awaiting Admin approval / Local Hub payment</p><p className="mt-1 text-2xl font-bold">{money(data.totals?.pending)}</p></CardContent></Card><Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Marked paid</p><p className="mt-1 text-2xl font-bold">{money(data.totals?.paid)}</p></CardContent></Card></div>
    <Card><CardHeader><CardTitle className="flex items-center gap-2"><Truck className="h-5 w-5"/>Record completed farm collection trip</CardTitle><CardDescription>Select a collection already received at this warehouse. Each collection job can have one transport expense record.</CardDescription></CardHeader><CardContent><form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
      <div className="space-y-1 sm:col-span-2"><label className="text-sm font-medium">Completed farm collection</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={jobId} onChange={(e) => setJobId(e.target.value)} required><option value="">Select collection job</option>{(data.availableCollectionJobs || []).map((j: any) => <option key={j.id} value={j.id}>{j.reference} · {j.productName} · {j.quantity} kg · {j.status}</option>)}</select></div>
      <div className="space-y-1"><label className="text-sm font-medium">Transporter / pickup partner</label><Input value={transporterName} onChange={(e) => setTransporterName(e.target.value)} required/></div>
      <div className="space-y-1"><label className="text-sm font-medium">Collection date</label><Input type="date" value={workDate} onChange={(e) => setWorkDate(e.target.value)} required/></div>
      <div className="space-y-1"><label className="text-sm font-medium">Transport cost (₹)</label><Input type="number" min="0.01" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} required/></div>
      <div className="space-y-1"><label className="text-sm font-medium">Payment method</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={method} onChange={(e) => setMethod(e.target.value)}><option value="upi">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option></select></div>
      <div className="space-y-1 sm:col-span-2"><label className="text-sm font-medium">Warehouse trip reference (optional)</label><Input value={reference} onChange={(e) => setReference(e.target.value)} placeholder="Trip / vehicle reference"/></div>
      <label className="flex items-start gap-2 text-sm sm:col-span-2"><input type="checkbox" checked={farmerPaidDirectly} onChange={(e) => setFarmerPaidDirectly(e.target.checked)} className="mt-1"/> <span><strong>Farmer already paid the transporter directly</strong><span className="block text-xs text-muted-foreground">Mark the collection charge as settled. It will not be deducted from farmer earnings again and Local Hub will not pay this expense.</span></span></label>
      {farmerPaidDirectly && <div className="space-y-1 sm:col-span-2"><label className="text-sm font-medium">Farmer payment reference / receipt</label><Input value={farmerPaymentReference} onChange={(e) => setFarmerPaymentReference(e.target.value)} placeholder="UPI UTR, bank reference or cash receipt number" required/></div>}
      <div className="space-y-1 sm:col-span-2"><label className="text-sm font-medium">Note (optional)</label><Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Vehicle, route or collection note"/></div>
      <div className="rounded-lg bg-muted/40 p-3 text-sm text-muted-foreground sm:col-span-2">The farmer funds this collection cost separately from the 5% commission. If the farmer has already paid directly, record the receipt and the system will prevent a second deduction. Otherwise Admin approves the deduction and Local Hub pays the transporter.</div>
      <Button className="sm:col-span-2" type="submit" disabled={!jobId || create.isPending || (farmerPaidDirectly && farmerPaymentReference.trim().length < 3)}>{create.isPending ? "Recording…" : "Record warehouse transport expense"}</Button>
    </form></CardContent></Card>
    <Card><CardHeader><CardTitle>Recorded warehouse expenses</CardTitle><CardDescription>Admin approves/rejects the farmer deduction. Local Hub records the actual transporter payment.</CardDescription></CardHeader><CardContent className="space-y-3">{(data.expenses || []).length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">No farm collection transport expenses recorded yet.</p> : data.expenses.map((x: any) => <div key={x.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3"><div><p className="font-semibold">{x.transporterName} · {x.collectionReference}</p><p className="text-xs text-muted-foreground">{String(x.workDate || "").slice(0,10)} · {(x.paymentMethod || "").replace("_"," ")}{x.paymentReference ? " · Ref " + x.paymentReference : ""}</p><p className="text-xs text-muted-foreground">{x.productName || "Farm produce"} · {x.quantity || 0} kg</p></div><div className="text-right"><p className="font-bold">{money(x.amount)}</p><Badge variant={(x.status === "paid" || x.status === "paid_directly") ? "success" : x.status === "rejected" ? "destructive" : "warning"}>{x.status === "paid_directly" ? "Paid directly by farmer" : (x.status || "pending")}</Badge></div></div>)}</CardContent></Card>
  </div>;
}
