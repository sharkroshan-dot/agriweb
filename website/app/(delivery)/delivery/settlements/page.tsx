"use client";

import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { Banknote, CreditCard, Loader2, RefreshCw, Send, Landmark, ShieldAlert, Search, MapPin, CheckCircle2, Clock3, History, Coins } from "lucide-react";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../../../components/ui/dialog";
import { Input } from "../../../components/ui/input";
import { Select, SelectContent, SelectItem } from "../../../components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "../../../components/ui/tabs";
import { api } from "../../../lib/api/client";
import toast from "react-hot-toast";

const inr = (v: number) => `Rs ${Number(v || 0).toLocaleString("en-IN")}`;

const STATUS_VARIANT: Record<string, "success" | "warning" | "destructive" | "secondary"> = {
  verified: "success",
  remitted: "success",
  submitted: "warning",
  pending_remit: "secondary",
  rejected: "destructive",
};

const STATUS_LABEL: Record<string, string> = {
  verified: "Verified",
  remitted: "Settled",
  submitted: "In verification",
  pending_remit: "Pending",
  rejected: "Rejected",
};

export default function DeliverySettlementPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken as string | undefined;
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<"cod">("cod");
  const [settleOpen, setSettleOpen] = useState(false);
  const [method, setMethod] = useState("upi");
  const [reference, setReference] = useState("");
  const [selected, setSelected] = useState<any>(null);
  const [codView, setCodView] = useState<"all" | "pending" | "delivered" | "history">("all");
  const [codSearch, setCodSearch] = useState("");
  const [routeFilter, setRouteFilter] = useState("all");
  const [dateFilter, setDateFilter] = useState(() => { const d = new Date(); return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, "0"), String(d.getDate()).padStart(2, "0")].join("-"); });
  const [selectedHandoverIds, setSelectedHandoverIds] = useState<string[]>([]);
  const [handoverAmount, setHandoverAmount] = useState("");

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["deliveryCashSettlement"],
    queryFn: () => api.get("/delivery/me/cash-settlements/summary"),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const { data: codOrdersData, isLoading: codOrdersLoading, refetch: refetchCodOrders } = useQuery({
    queryKey: ["deliveryCodOrders"],
    queryFn: () => api.get("/delivery/me/cod-orders", { params: { limit: 500 } }),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const { data: pendingData } = useQuery({
    queryKey: ["deliveryPendingSettlements"],
    queryFn: () => api.get("/delivery/me/cash-settlements", { params: { status: "pending_remit", limit: 100 } }),
    enabled: Boolean(accessToken),
  });

  const { data: historyData } = useQuery({
    queryKey: ["deliverySettlementHistory"],
    queryFn: () => api.get("/delivery/me/cash-settlements", { params: { limit: 50 } }),
    enabled: Boolean(accessToken),
  });

  const d = data?.data || {};
  const codOrders = codOrdersData?.data?.data || {};
  const pendingDelivery: any[] = codOrders.pendingDelivery || [];
  const deliveredCod: any[] = codOrders.delivered || [];
  const today = d.today || {};
  const todaySettlements: any[] = d.todaySettlements || [];
  const account = d.collectionAccount || {};
  const pending: any[] = pendingData?.data?.settlements || [];
  const history: any[] = historyData?.data?.settlements || [];

  const pendingTotal = pending.reduce((s: number, x: any) => s + (Number(x.amountToRemit) || 0), 0);
  const allCodOrders = [...pendingDelivery, ...deliveredCod];
  const filteredPending = pendingDelivery.filter((o) => `${o.orderNumber} ${o.customerName}`.toLowerCase().includes(codSearch.toLowerCase()));
  const filteredDelivered = deliveredCod.filter((o) => `${o.orderNumber} ${o.customerName}`.toLowerCase().includes(codSearch.toLowerCase()));
  const filteredAll = [...filteredPending, ...filteredDelivered].filter((o) => {
    const routeId = o.routeId || o.deliveryRouteId || o.route?.routeId;
    const routeMatch = routeFilter === "all" || String(routeId || "") === routeFilter;
    const dateValue = o.deliveredAt || o.orderDate || o.createdAt;
    const dateMatch = !dateFilter || (dateValue && [new Date(dateValue).getFullYear(), String(new Date(dateValue).getMonth() + 1).padStart(2, "0"), String(new Date(dateValue).getDate()).padStart(2, "0")].join("-") === dateFilter);
    const statusMatch = codView === "pending" ? o.deliveryStatus !== "delivered" : codView === "delivered" ? o.deliveryStatus === "delivered" : true;
    return routeMatch && dateMatch && statusMatch;
  });
  const handoverPending = deliveredCod.filter((o) => !["requested", "received", "verified"].includes(String(o.handoverStatus || "").toLowerCase()));
  const handoverPendingAmount = handoverPending.reduce((sum, o) => sum + Number(o.amount ?? 0), 0);
  const eligibleHandoverOrders = deliveredCod.filter((o) => o.settlementId && !["requested", "received", "verified"].includes(String(o.handoverStatus || "").toLowerCase()));
  const selectedHandoverOrders = eligibleHandoverOrders.filter((o) => selectedHandoverIds.includes(o.settlementId));
  const selectedHandoverTotal = selectedHandoverOrders.reduce((sum, o) => sum + Number(o.amount || 0), 0);
  const commonFacilityKeys = Array.from(new Set(selectedHandoverOrders
    .map((o) => [String(o.assignedFacilityId || o.assignedLocalHubId || ""), String(o.assignedFacilityType || (o.assignedLocalHubId ? "local_hub" : ""))].join("|"))
    .filter((key) => key !== "|")));
  const selectedFacilityKey = commonFacilityKeys.length === 1 ? commonFacilityKeys[0] : "";
  const [assignedFacilityId, assignedFacilityType] = selectedFacilityKey.split("|");
  const assignedFacilityName = selectedHandoverOrders[0]?.assignedFacilityName
    || selectedHandoverOrders[0]?.assignedLocalHubName
    || (assignedFacilityType === "local_hub" ? "Local Hub" : "Warehouse");
  const routeIds = Array.from(new Set(allCodOrders.map((o) => o.routeId || o.deliveryRouteId || o.route?.routeId).filter(Boolean)));
  const filteredHistory = history.filter((s) => {
    const searchText = String(s.orderNumber || s.orderId || "") + " " + String(s.reference || "") + " " + String(s.status || "");
    const routeMatch = routeFilter === "all" || String(s.routeId || s.deliveryRouteId || "") === routeFilter;
    const dateValue = s.cashCollectedAt || s.submittedAt || s.createdAt;
    const dateMatch = !dateFilter || (dateValue && [new Date(dateValue).getFullYear(), String(new Date(dateValue).getMonth() + 1).padStart(2, "0"), String(new Date(dateValue).getDate()).padStart(2, "0")].join("-") === dateFilter);
    return searchText.toLowerCase().includes(codSearch.toLowerCase()) && routeMatch && dateMatch;
  });

  const handoverMutation = useMutation({
    mutationFn: () => api.post("/delivery/me/cod-handover-requests", { settlementIds: selectedHandoverIds, amount: Number(handoverAmount) }),
    onSuccess: (res: any) => { toast.success(res?.data?.message || res?.message || "Handover request submitted"); setSelectedHandoverIds([]); setHandoverAmount(""); refetchCodOrders(); queryClient.invalidateQueries({ queryKey: ["deliverySettlementHistory"] }); },
    onError: (err: any) => toast.error(err?.message || "Unable to submit handover request"),
  });
  const submitHandover = () => {
    const amount = Number(handoverAmount);
    if (!assignedFacilityId || !["warehouse", "local_hub"].includes(assignedFacilityType)) return toast.error("The final-delivery facility could not be identified for these orders.");
    if (!selectedHandoverIds.length) return toast.error("Select at least one delivered COD order.");
    if (!Number.isFinite(amount) || amount <= 0 || Math.abs(amount - selectedHandoverTotal) > 0.009) return toast.error("Handover amount must exactly match the cash total of the selected orders.");
    if (commonFacilityKeys.length !== 1) return toast.error("Select delivered COD orders assigned by the same facility.");
    handoverMutation.mutate();
  };
  const submitMutation = useMutation({
    mutationFn: () =>
      api.post("/delivery/me/cash-settlements/submit", {
        settlementIds: pending.map((s) => s.id),
        method,
        reference,
      }),
    onSuccess: (res: any) => {
      toast.success(res?.message || "Settlement submitted for verification");
      setSettleOpen(false);
      setReference("");
      refetch();
      queryClient.invalidateQueries({ queryKey: ["deliveryPendingSettlements"] });
      queryClient.invalidateQueries({ queryKey: ["deliverySettlementHistory"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to submit settlement"),
  });

  const handleSubmit = () => {
    if (method !== "collection_center" && !reference.trim()) {
      toast.error("Enter the transaction reference / UTR number");
      return;
    }
    submitMutation.mutate();
  };

  return (
    <div className="space-y-6">
      <header className="delivery-theme-banner relative isolate flex min-h-[112px] items-center overflow-hidden rounded-2xl border border-emerald-200 bg-gradient-to-r from-[#effbe9] via-[#e9f8df] to-[#d5efc2] px-5 py-4 shadow-sm sm:px-7">
        <div className="pointer-events-none absolute inset-y-0 right-0 w-[48%] bg-gradient-to-l from-emerald-300/25 to-transparent"/>
        <div className="relative z-10 flex items-center gap-4"><div className="rounded-xl bg-emerald-600 p-3 text-white shadow"><Banknote className="h-8 w-8"/></div><div className="h-12 w-px bg-emerald-700/50"/><div><p className="text-[11px] font-bold uppercase tracking-widest text-emerald-800">Cash on delivery</p><h1 className="text-2xl font-bold tracking-tight text-slate-900">COD Collection</h1><p className="text-xs text-slate-600 sm:text-sm">Track delivered COD orders and hand over collected cash to the warehouse or Local Hub that assigned your final delivery.</p></div></div>
        <div className="relative z-10 ml-auto hidden sm:block"><Button variant="outline" size="sm" onClick={() => { refetch(); refetchCodOrders(); }} disabled={isLoading || codOrdersLoading}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></div>
      </header>

      {d.codBlocked && (
        <div className="flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" />
          <p>{d.blockReason || "Settle your outstanding COD cash to continue receiving COD deliveries."}</p>
        </div>
      )}


      {tab === "cod" && (
        <div className="space-y-5">
          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between"><div><h2 className="text-lg font-bold">COD Collection</h2><p className="text-sm text-muted-foreground">Track customer cash collections, delivery and Local Hub handover.</p></div><div className="flex flex-col gap-2 sm:flex-row"><div className="min-w-[210px]"><label className="mb-1 block text-xs font-medium text-muted-foreground">Route ID</label><Select value={routeFilter} onValueChange={setRouteFilter}><SelectContent><SelectItem value="all">All Routes</SelectItem>{routeIds.map((id) => <SelectItem key={String(id)} value={String(id)}>{String(id)}</SelectItem>)}</SelectContent></Select></div><div><label className="mb-1 block text-xs font-medium text-muted-foreground">Date</label><Input type="date" value={dateFilter} onChange={(e) => setDateFilter(e.target.value)} className="min-w-[170px]"/></div></div></div>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-blue-100 p-3 text-blue-700"><Banknote className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Total COD Orders</p><p className="text-2xl font-bold">{allCodOrders.length}</p></div></CardContent></Card>
            <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-amber-100 p-3 text-amber-700"><Clock3 className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Pending Delivery</p><p className="text-2xl font-bold">{pendingDelivery.length}</p><p className="text-xs text-muted-foreground">{inr(pendingDelivery.reduce((s, o) => s + Number(o.amount || 0), 0))}</p></div></CardContent></Card>
            <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-green-100 p-3 text-green-700"><CheckCircle2 className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Delivered</p><p className="text-2xl font-bold">{deliveredCod.length}</p></div></CardContent></Card>
            <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-violet-100 p-3 text-violet-700"><Coins className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Cash Collected</p><p className="text-2xl font-bold text-violet-800">{inr(codOrders.cashCollected)}</p></div></CardContent></Card>
            <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-emerald-100 p-3 text-emerald-700"><Landmark className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Handover Pending</p><p className="text-2xl font-bold text-emerald-800">{inr(handoverPendingAmount)}</p></div></CardContent></Card>
          </div>

          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
            <div className="flex flex-wrap gap-2">
              {([{id:"all",label:`All COD Orders (${allCodOrders.length})`},{id:"pending",label:`Pending Delivery (${pendingDelivery.length})`},{id:"delivered",label:`Delivered (${deliveredCod.length})`},{id:"history",label:`Settlement History (${history.length})`}] as const).map((item) => (
                <Button key={item.id} size="sm" variant={codView === item.id ? "default" : "outline"} className={codView === item.id ? "bg-emerald-700 hover:bg-emerald-800" : ""} onClick={() => setCodView(item.id)}>{item.id === "history" && <History className="mr-1 h-4 w-4"/>}{item.label}</Button>
              ))}
            </div>
            <div className="flex gap-2">
              <div className="relative min-w-0 flex-1 lg:w-80"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"/><Input className="pl-9" value={codSearch} onChange={(e) => setCodSearch(e.target.value)} placeholder={codView === "history" ? "Search order, reference or status" : "Search by Order ID or Customer"}/></div>
              <Button variant="outline" onClick={() => { refetchCodOrders(); refetch(); }} disabled={codOrdersLoading}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button>
            </div>
          </div>

          {codOrdersLoading ? <div className="flex justify-center py-12"><Loader2 className="h-6 w-6 animate-spin text-primary"/></div> : (
            <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.8fr)_minmax(320px,0.9fr)]">
              <Card>
                <CardHeader className="border-b pb-3"><CardTitle>{codView === "history" ? "Settlement History" : codView === "pending" ? "Pending Delivery" : codView === "delivered" ? "Delivered COD Orders" : "All COD Orders"} <Badge variant="secondary" className="ml-2">{codView === "history" ? filteredHistory.length : filteredAll.length}</Badge></CardTitle><CardDescription>{codView === "history" ? "Audit trail for COD collection, settlement submission, verification and rejected references." : "Cash is counted only after customer delivery is confirmed through the delivery workflow."}</CardDescription></CardHeader>
                <CardContent className="p-0">
                  {codView === "history" ? (
                    isLoading ? <div className="flex justify-center py-10"><Loader2 className="h-6 w-6 animate-spin text-primary"/></div> :
                    filteredHistory.length === 0 ? <p className="py-12 text-center text-sm text-muted-foreground">No settlement history matches these filters.</p> :
                    <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-sm">
                      <thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="px-4 py-3">Order ID</th><th className="px-4 py-3 text-right">Cash / Remit</th><th className="px-4 py-3">Reference</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Updated</th><th className="px-4 py-3">Details</th></tr></thead>
                      <tbody>{filteredHistory.map((s) => { const status = String(s.status || "pending_remit").toLowerCase(); const when = s.verifiedAt || s.submittedAt || s.cashCollectedAt || s.createdAt; return <tr key={s.id} className="border-t"><td className="px-4 py-3 font-semibold">{s.orderNumber || s.orderId}</td><td className="px-4 py-3 text-right"><strong>{inr(s.amountToRemit ?? s.amount)}</strong><p className="text-xs text-muted-foreground">{inr(s.amount)} cash · {inr(s.deliveryFee)} fee</p></td><td className="px-4 py-3 text-xs">{s.reference || "—"}<p className="text-muted-foreground">{s.method || ""}</p></td><td className="px-4 py-3"><Badge variant={STATUS_VARIANT[status] ?? "secondary"}>{STATUS_LABEL[status] ?? status}</Badge>{s.rejectionReason && <p className="mt-1 max-w-[180px] text-xs text-red-600">{s.rejectionReason}</p>}</td><td className="px-4 py-3 text-xs text-muted-foreground">{when ? new Date(when).toLocaleString() : "—"}</td><td className="px-4 py-3"><Button size="sm" variant="outline" onClick={() => setSelected(s)}>View</Button></td></tr>;})}</tbody>
                    </table></div>
                  ) : filteredAll.length === 0 ? <p className="py-12 text-center text-sm text-muted-foreground">No matching COD orders found.</p> : (
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[720px] text-sm">
                        <thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="px-4 py-3">Order ID</th><th className="px-4 py-3">Customer</th><th className="px-4 py-3 text-right">Amount</th><th className="px-4 py-3">Delivery Status</th><th className="px-4 py-3">Collection / Delivery Time</th></tr></thead>
                        <tbody>{filteredAll.map((order) => {
                          const isDelivered = order.deliveryStatus === "delivered";
                          return <tr key={order.id} className="border-t">
                            <td className="px-4 py-3 font-semibold">{order.orderNumber}</td>
                            <td className="px-4 py-3"><p className="font-medium">{order.customerName || "Customer"}</p><p className="text-xs text-muted-foreground">{order.customerAddress || "Delivery address unavailable"}</p></td>
                            <td className="px-4 py-3 text-right font-semibold">{inr(order.amount)}</td>
                            <td className="px-4 py-3"><Badge variant={isDelivered ? "success" : "warning"}>{isDelivered ? "Delivered · Cash collected" : "Pending delivery"}</Badge></td>
                            <td className="px-4 py-3 text-xs text-muted-foreground">{isDelivered && order.deliveredAt ? new Date(order.deliveredAt).toLocaleString() : "Awaiting delivery confirmation"}</td>
                          </tr>;
                        })}</tbody>
                      </table>
                    </div>
                  )}
                </CardContent>
              </Card>

              <Card>
                <CardHeader className="border-b bg-emerald-50/70 pb-3"><CardTitle className="flex items-center gap-2"><Landmark className="h-5 w-5 text-emerald-700"/>Facility Cash Handover</CardTitle><CardDescription>Submit collected COD cash to the exact warehouse or Local Hub that assigned your final delivery.</CardDescription></CardHeader>
                <CardContent className="space-y-4 p-4">
                  <div className="rounded-lg border p-3">
                    <p className="text-xs text-muted-foreground">Assigned final-delivery facility</p>
                    <p className="mt-1 font-semibold">{assignedFacilityName || codOrders.assignedFacility?.name || "Select delivered orders to identify the facility"}</p>
                    <p className="mt-1 text-xs text-muted-foreground">{assignedFacilityType === "local_hub" ? "Local Hub" : assignedFacilityType === "warehouse" ? "Main Warehouse" : "Facility type unavailable"}{assignedFacilityId ? " · Facility ID " + assignedFacilityId : ""}</p>
                    <p className="mt-1 text-xs text-muted-foreground">The destination is taken from the facility that assigned the final delivery, not the order's original source warehouse.</p>
                  </div>
                  <div className="space-y-2 rounded-lg bg-muted/40 p-3 text-sm">
                    <div className="flex justify-between"><span>Total COD collected</span><strong>{inr(codOrders.cashCollected)}</strong></div>
                    <div className="flex justify-between"><span>Eligible for handover</span><strong>{inr(handoverPendingAmount)}</strong></div>
                    <div className="flex justify-between border-t pt-2 font-semibold"><span>Selected order cash</span><strong className="text-emerald-700">{inr(selectedHandoverTotal)}</strong></div>
                  </div>
                  <div className="space-y-2">
                    <div className="flex items-center justify-between"><label className="text-sm font-semibold">Delivered COD Orders</label><span className="text-xs text-muted-foreground">{selectedHandoverIds.length} selected</span></div>
                    {eligibleHandoverOrders.length === 0 ? <p className="rounded-lg border p-3 text-sm text-muted-foreground">No eligible delivered COD orders are available.</p> : <div className="max-h-56 space-y-2 overflow-y-auto rounded-lg border p-3">{eligibleHandoverOrders.map((order) => <label key={order.settlementId} className="flex cursor-pointer items-start gap-2 text-sm"><input type="checkbox" className="mt-1 h-4 w-4 accent-emerald-700" checked={selectedHandoverIds.includes(order.settlementId)} onChange={(e) => setSelectedHandoverIds((current) => e.target.checked ? [...current, order.settlementId] : current.filter((id) => id !== order.settlementId))}/><span className="min-w-0 flex-1"><span className="block font-medium">{order.orderNumber}</span><span className="block text-xs text-muted-foreground">{order.customerName || "Customer"} · {order.assignedLocalHubName || "Assigned hub not recorded"}</span></span><strong>{inr(order.amount)}</strong></label>)}</div>}
                  </div>
                  <div><label className="mb-1 block text-sm font-semibold">Handover Amount</label><Input type="number" min="0.01" max={selectedHandoverTotal} step="0.01" value={handoverAmount} onChange={(e) => setHandoverAmount(e.target.value)} placeholder="Enter cash amount to hand over"/><p className="mt-1 text-xs text-muted-foreground">Maximum for selected orders: {inr(selectedHandoverTotal)}. Partial handover is allowed.</p></div>
                  <Button className="w-full" onClick={submitHandover} disabled={handoverMutation.isPending || !eligibleHandoverOrders.length || !assignedFacilityId || !["warehouse", "local_hub"].includes(assignedFacilityType) || commonFacilityKeys.length !== 1 || !selectedHandoverIds.length || Math.abs(Number(handoverAmount) - selectedHandoverTotal) > 0.009}>{handoverMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin"/> : <Landmark className="mr-2 h-4 w-4"/>}{handoverMutation.isPending ? "Submitting..." : "Submit Handover Request"}</Button>
                  <p className="text-xs text-muted-foreground">The request remains pending until the assigning facility physically verifies the cash and issues a receipt.</p>
                </CardContent>
              </Card>
            </div>
          )}
        </div>
      )}





      <Dialog open={settleOpen} onOpenChange={(open) => { if (!open) { setSettleOpen(false); setReference(""); } }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Submit settlement</DialogTitle>
            <DialogDescription>
              You will transfer {inr(pendingTotal)} to the agriConnect platform and it will be pending verification by finance.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div>
              <label className="text-sm font-medium">Settlement method</label>
              <Select className="mt-1" value={method} onValueChange={(v) => setMethod(v)}>
                <SelectContent>
                  <SelectItem value="upi">UPI transfer</SelectItem>
                  <SelectItem value="bank_transfer">Bank transfer</SelectItem>
                  <SelectItem value="collection_center">Collection center</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {method !== "collection_center" && (
              <div>
                <label className="text-sm font-medium">Transaction reference / UTR</label>
                <Input className="mt-1" value={reference} onChange={(e) => setReference(e.target.value)} placeholder="e.g. 404812345678" />
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setSettleOpen(false)}>Cancel</Button>
              <Button onClick={handleSubmit} disabled={submitMutation.isPending}>
                {submitMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Send className="mr-2 h-4 w-4" />}
                Submit
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(selected)} onOpenChange={(open) => !open && setSelected(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Settlement {selected?.orderNumber || selected?.id}</DialogTitle>
            <DialogDescription>Order {selected?.orderNumber || selected?.orderId}</DialogDescription>
          </DialogHeader>
          {selected && (
            <div className="space-y-2 text-sm">
              <p>Cash collected: {inr(selected.amount)}</p>
              <p>Delivery fee: {inr(selected.deliveryFee)}</p>
              <p>Farmer share: {inr(selected.farmerShare)}</p>
              <p>Platform share: {inr(selected.platformShare)}</p>
              <p>Amount to settle: <strong>{inr(selected.amountToRemit)}</strong></p>
              <p>Status: <Badge variant={STATUS_VARIANT[selected.status] ?? "secondary"}>{STATUS_LABEL[selected.status] ?? selected.status}</Badge></p>
              {selected.reference && <p>Reference: {selected.reference}</p>}
              {selected.method && <p>Method: {selected.method}</p>}
              {selected.cashCollectedAt && <p>Collected: {new Date(selected.cashCollectedAt).toLocaleString()}</p>}
              {selected.rejectionReason && <p className="text-red-600">Rejected: {selected.rejectionReason}</p>}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
