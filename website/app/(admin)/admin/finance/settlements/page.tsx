"use client";

import { useState } from "react";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../../../../components/ui/card";
import { Button } from "../../../../components/ui/button";
import { Badge } from "../../../../components/ui/badge";
import { Input } from "../../../../components/ui/input";
import toast from "react-hot-toast";
import { RefreshCw, Wallet, Truck, Sprout, Warehouse, Fuel, Banknote } from "lucide-react";

const unwrap = (v: any) => v?.data?.data ?? v?.data ?? v ?? {};
const money = (v: any) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 }).format(Number(v || 0));

export default function AdminSettlementReconciliationPage() {
  const qc = useQueryClient();
  const [paymentReferences, setPaymentReferences] = useState<Record<string, string>>({});
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});
  const reviewExpense = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "approved" | "paid" | "rejected" }) => api.put(`/admin/finance/collection-expenses/${id}`, { status, paymentReference: paymentReferences[id] || "", note: reviewNotes[id] || "" }),
    onSuccess: () => { toast.success("Collection transport expense updated"); qc.invalidateQueries({ queryKey: ["admin-settlement-overview"] }); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not update expense"),
  });
  const query = useQuery({
    queryKey: ["admin-settlement-overview"],
    queryFn: async () => unwrap(await api.get("/admin/finance/settlement-overview")),
    refetchInterval: 60000,
  });
  const data = query.data || {};
  const metrics = [
    ["Farmer product value", data.farmerProductValue, "Agreed product subtotal", Sprout],
    ["Farmer commission (5%)", data.farmerCommission5Percent, "Deducted from farmer product value", Banknote],
    ["Farmer payable", data.farmerPayable, "95% before other agreed adjustments", Wallet],
    ["Customer delivery collections", data.customerDeliveryCollections, "Combined delivery charge collected", Truck],
    ["AgriConnect ₹1/kg allocation", data.agriconnectWeightContribution, "Already included in delivery charge", Warehouse],
    ["Delivery partner payable", data.deliveryPartnerPayable, `${money(data.deliveryPartnerPaid)} paid · ${money(data.deliveryPartnerPending)} pending`, Wallet],
    ["Farm collection transport", data.farmCollectionTransportRecorded, `${money(data.farmCollectionTransportPaid)} paid · ${money(data.farmCollectionTransportPending)} pending`, Fuel],
  ];
  return <div className="space-y-6 pb-10">
    <header className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-sm font-medium text-emerald-700">Finance & Payments</p><h1 className="mt-1 text-2xl font-bold tracking-tight">Payment Reconciliation</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">Review farmer commission, combined delivery allocations, Local Hub daily partner payments and farm collection transport expenses.</p></div><Button variant="outline" onClick={() => query.refetch()} disabled={query.isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${query.isFetching ? "animate-spin" : ""}`}/>Refresh</Button></header>
    {query.isError && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">Could not load the settlement reconciliation report.</p>}
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{metrics.map(([label,value,note,Icon]: any)=><Card key={label}><CardContent className="flex items-start gap-3 p-4"><span className="rounded-xl bg-emerald-50 p-3 text-emerald-700"><Icon className="h-5 w-5"/></span><div className="min-w-0"><p className="text-sm text-muted-foreground">{label}</p><p className="mt-1 text-xl font-bold tabular-nums">{money(value)}</p><p className="mt-1 text-xs text-muted-foreground">{note}</p></div></CardContent></Card>)}</div>
    <Card><CardHeader><CardTitle>Farm collection transport review</CardTitle><CardDescription>Local Hub records the farm-to-warehouse cost. Admin approves the farmer deduction first. The transporter is then paid outside AgriConnect by the selected UPI / bank / cash method, and Admin records the actual transaction reference.</CardDescription></CardHeader><CardContent className="space-y-3">{(data.collectionTransportExpenses || []).length === 0 ? <p className="py-5 text-center text-sm text-muted-foreground">No farm collection transport expenses recorded.</p> : (data.collectionTransportExpenses || []).map((row: any) => <div key={row.id} className="space-y-3 rounded-lg border p-3"><div className="flex flex-wrap items-center justify-between gap-2"><div><p className="font-semibold">{row.transporterName}</p><p className="text-xs text-muted-foreground">{row.collectionReference} · {row.orderNumber || "Order"} · Farmer {String(row.farmerId || "").slice(-6)} · {String(row.workDate || "").slice(0,10)}</p><p className="text-xs text-muted-foreground">Pay via {(row.paymentMethod || "manual").replace("_", " ")} · {row.upiId || (row.bankAccountNumber ? `A/c ${String(row.bankAccountNumber).slice(-4)} · IFSC ${row.bankIfsc || ""}` : "Cash")}</p><p className="text-xs text-muted-foreground">Farmer deduction: {row.farmerDeductionStatus || "pending approval"} · Remaining {money(row.farmerDeductionRemaining)}</p></div><div className="text-right"><p className="font-bold">{money(row.amount)}</p><Badge variant="outline">{row.status}</Badge></div></div>{row.status === "pending" && <div className="flex flex-wrap gap-2"><Input className="flex-1" value={reviewNotes[row.id] || ""} onChange={(e) => setReviewNotes((v) => ({ ...v, [row.id]: e.target.value }))} placeholder="Approval / rejection note (optional)" /><Button size="sm" disabled={reviewExpense.isPending} onClick={() => reviewExpense.mutate({ id: row.id, status: "approved" })}>Approve farmer deduction</Button><Button size="sm" variant="outline" disabled={reviewExpense.isPending} onClick={() => reviewExpense.mutate({ id: row.id, status: "rejected" })}>Reject</Button></div>}{row.status === "approved" && <div className="grid gap-2 sm:grid-cols-[1fr_auto]"><Input value={paymentReferences[row.id] || ""} onChange={(e) => setPaymentReferences((v) => ({ ...v, [row.id]: e.target.value }))} placeholder="Enter actual UPI / bank / cash transaction reference after paying" /><Button size="sm" disabled={reviewExpense.isPending || !(paymentReferences[row.id] || "").trim()} onClick={() => reviewExpense.mutate({ id: row.id, status: "paid" })}>Confirm transporter paid</Button></div>}{row.paymentReference && <p className="text-xs text-muted-foreground">Payment reference: {row.paymentReference}</p>}</div>)}</CardContent></Card>
    <Card><CardHeader><CardTitle>Financial control rules</CardTitle><CardDescription>Use these figures for reconciliation before allocating any remaining platform balance.</CardDescription></CardHeader><CardContent className="space-y-3 text-sm"><div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"><span>Separate Platform Fee at customer checkout</span><Badge variant="outline">Not charged / not displayed</Badge></div><div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"><span>₹1/kg AgriConnect contribution</span><Badge variant="outline">Included in delivery charge</Badge></div><div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"><span>Farmer commission</span><Badge variant="outline">5% of agreed product value</Badge></div><div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"><span>Delivery partner pay</span><Badge variant="outline">Daily Local Hub settlement</Badge></div><div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"><span>Warehouse maintenance</span><Badge variant="outline">Admin-approved budget only</Badge></div><p className="rounded-lg bg-muted/40 p-3 text-muted-foreground">This report shows gross recorded allocations, not net profit. Reconcile refunds, payment gateway fees, taxes, pending liabilities, salaries and operating costs before approving warehouse maintenance spending. Farm collection transport records remain pending until a separate verified payment process is completed.</p></CardContent></Card>
  </div>;
}
