"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import { Banknote, CheckCircle2, Clock3, History, Landmark, RefreshCw, Search, ShieldCheck, XCircle } from "lucide-react";
import toast from "react-hot-toast";

const unwrap = (response: any) => response?.data?.data ?? response?.data ?? response ?? {};
const inr = (value: any) => "₹" + Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const readable = (value: any) => String(value || "requested").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

export function FacilityCodCollectionPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<any>(null);
  const [receivedAmount, setReceivedAmount] = useState("");
  const [receiptNotes, setReceiptNotes] = useState("");
  const [rejectionReason, setRejectionReason] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");

  const requestsQuery = useQuery({
    queryKey: ["facilityCodHandoverRequests"],
    queryFn: async () => unwrap(await api.get("/facility/me/cod-handover-requests")),
    enabled: Boolean(accessToken),
    refetchInterval: 15000,
    retry: 1,
  });

  const facility = requestsQuery.data?.facility || {};
  const requests: any[] = requestsQuery.data?.requests || [];
  const filtered = useMemo(() => requests.filter((request: any) => {
    const haystack = [
      request.requestId,
      request.deliveryPartner?.name,
      request.deliveryPartner?.phone,
      ...(request.orders || []).map((order: any) => order.orderNumber),
      request.receiptNumber,
      request.status,
    ].join(" ").toLowerCase();
    return haystack.includes(search.toLowerCase())
      && (statusFilter === "all" || String(request.status) === statusFilter);
  }), [requests, search, statusFilter]);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["facilityCodHandoverRequests"] });
  const confirmMutation = useMutation({
    mutationFn: () => api.post("/facility/me/cod-handover-requests/" + selected.id + "/confirm", {
      receivedAmount: Number(receivedAmount),
      notes: receiptNotes.trim() || undefined,
    }),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      toast.success(data.message || "COD cash receipt confirmed");
      setSelected(null);
      setReceivedAmount("");
      setReceiptNotes("");
      refresh();
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not confirm COD cash"),
  });
  const rejectMutation = useMutation({
    mutationFn: () => api.post("/facility/me/cod-handover-requests/" + selected.id + "/reject", {
      reason: rejectionReason.trim(),
    }),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      toast.success(data.message || "COD handover rejected");
      setSelected(null);
      setReceivedAmount("");
      setReceiptNotes("");
      setRejectionReason("");
      refresh();
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not reject COD handover"),
  });

  const pending = requests.filter((row) => ["requested", "under_review"].includes(String(row.status).toLowerCase()));
  const received = requests.filter((row) => String(row.status).toLowerCase() === "received");
  const rejected = requests.filter((row) => String(row.status).toLowerCase() === "rejected");
  const pendingValue = pending.reduce((sum, row) => sum + Number(row.amount || 0), 0);
  const receivedValue = received.reduce((sum, row) => sum + Number(row.receivedAmount || row.amount || 0), 0);
  const exactAmount = selected && Math.abs(Number(receivedAmount) - Number(selected.amount)) <= 0.009;

  const openReview = (request: any) => {
    setSelected(request);
    setReceivedAmount("");
    setReceiptNotes("");
    setRejectionReason("");
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm font-semibold text-emerald-700">Facility Finance</p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight">COD Cash Collection</h1>
          <p className="mt-2 max-w-3xl text-sm text-muted-foreground">Receive COD cash only from delivery partners assigned by this facility. Nearby direct-delivery cash is routed to the Main Warehouse; long-distance final-mile cash is routed to the destination Local Hub. Verify the physical amount, confirm the handover and issue a receipt.</p>
          <p className="mt-1 text-xs text-muted-foreground">{facility.name || "Assigned facility"} · {facility.type === "warehouse" ? "Main Warehouse" : facility.type === "local_hub" ? "Local Hub" : "Facility cash ledger"}</p>
        </div>
        <Button variant="outline" onClick={() => requestsQuery.refetch()} disabled={requestsQuery.isFetching}>
          <RefreshCw className={`mr-2 h-4 w-4 ${requestsQuery.isFetching ? "animate-spin" : ""}`}/>Refresh
        </Button>
      </header>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-amber-100 p-3 text-amber-800"><Clock3 className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Pending Requests</p><p className="text-2xl font-bold tabular-nums">{requestsQuery.isError ? "—" : pending.length}</p><p className="text-xs text-muted-foreground">{inr(pendingValue)}</p></div></CardContent></Card>
        <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-emerald-100 p-3 text-emerald-800"><CheckCircle2 className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Cash Received</p><p className="text-2xl font-bold tabular-nums">{requestsQuery.isError ? "—" : inr(receivedValue)}</p><p className="text-xs text-muted-foreground">{received.length} confirmed handovers</p></div></CardContent></Card>
        <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-rose-100 p-3 text-rose-800"><XCircle className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Rejected Requests</p><p className="text-2xl font-bold tabular-nums">{requestsQuery.isError ? "—" : rejected.length}</p><p className="text-xs text-muted-foreground">Reason retained in history</p></div></CardContent></Card>
        <Card><CardContent className="flex items-center gap-3 p-4"><div className="rounded-xl bg-sky-100 p-3 text-sky-800"><Landmark className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">Total Handover Requests</p><p className="text-2xl font-bold tabular-nums">{requestsQuery.isError ? "—" : requests.length}</p><p className="text-xs text-muted-foreground">This facility only</p></div></CardContent></Card>
      </div>

      {selected && <Card className="border-emerald-300">
        <CardHeader className="border-b bg-emerald-50/60">
          <CardTitle className="flex items-center gap-2"><ShieldCheck className="h-5 w-5 text-emerald-800"/>Verify COD cash handover</CardTitle>
          <CardDescription>Request {selected.requestId} · {selected.deliveryPartner?.name || "Delivery Partner"} · Requested {inr(selected.amount)}. Confirm only after physically counting the cash.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 p-4">
          <div className="rounded-lg border p-3">
            <p className="text-xs font-semibold uppercase text-muted-foreground">Included delivered orders</p>
            <div className="mt-2 divide-y">{(selected.orders || []).map((order: any) => <div key={order.orderId} className="flex items-center justify-between gap-3 py-2 text-sm"><div><p className="font-semibold">{order.orderNumber}</p><p className="text-xs text-muted-foreground">{order.customerName || "Customer"}</p></div><strong>{inr(order.amount)}</strong></div>)}</div>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div><label className="mb-1 block text-sm font-medium">Actual cash physically received (₹)</label><Input type="number" min="0.01" step="0.01" value={receivedAmount} onChange={(event) => setReceivedAmount(event.target.value)} placeholder="Enter counted cash"/><p className="mt-1 text-xs text-muted-foreground">Must match the requested amount exactly: {inr(selected.amount)}.</p></div>
            <div><label className="mb-1 block text-sm font-medium">Receipt notes (optional)</label><Input value={receiptNotes} onChange={(event) => setReceiptNotes(event.target.value)} placeholder="Cash count / bank deposit / notes"/></div>
          </div>
          <div className="space-y-2"><label className="block text-sm font-medium">Reject with reason (only if cash does not match or request is invalid)</label><Input value={rejectionReason} onChange={(event) => setRejectionReason(event.target.value)} placeholder="Enter a reason of at least 5 characters"/></div>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => setSelected(null)}>Close</Button>
            <Button variant="destructive" disabled={rejectMutation.isPending || rejectionReason.trim().length < 5} onClick={() => rejectMutation.mutate()}><XCircle className="mr-2 h-4 w-4"/>Reject handover</Button>
            <Button disabled={confirmMutation.isPending || !exactAmount} onClick={() => confirmMutation.mutate()}><CheckCircle2 className="mr-2 h-4 w-4"/>{confirmMutation.isPending ? "Confirming…" : "Confirm cash received"}</Button>
          </div>
        </CardContent>
      </Card>}

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2"><Banknote className="h-5 w-5"/>Facility cash handover ledger</CardTitle><CardDescription>Pending requests, receipts and rejected handovers for this facility.</CardDescription></div>
            <div className="flex flex-wrap gap-2">
              <div className="relative w-full sm:w-64"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"/><Input className="pl-9" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search request, partner or order"/></div>
              <select className="h-10 rounded-md border bg-background px-3 text-sm" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="all">All statuses</option><option value="requested">Pending</option><option value="received">Received</option><option value="rejected">Rejected</option></select>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {requestsQuery.isLoading ? <p className="py-12 text-center text-sm text-muted-foreground">Loading COD handover requests…</p>
            : requestsQuery.isError ? <div className="p-6 text-sm text-rose-700">Could not load COD handovers. Confirm this account is assigned to a Main Warehouse or Local Hub and refresh.</div>
            : filtered.length === 0 ? <div className="p-10 text-center"><History className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">No COD handover requests</p><p className="mt-1 text-sm text-muted-foreground">Requests submitted by delivery partners assigned to this facility will appear here.</p></div>
            : <div className="overflow-x-auto"><table className="w-full min-w-[920px] text-sm">
              <thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Request / date</th><th className="p-3">Delivery partner</th><th className="p-3">Orders</th><th className="p-3 text-right">Requested</th><th className="p-3">Status / receipt</th><th className="p-3">Action / reason</th></tr></thead>
              <tbody>{filtered.map((request: any) => <tr key={request.id} className="border-t align-top">
                <td className="p-3"><p className="font-semibold">{request.requestId}</p><p className="text-xs text-muted-foreground">{request.requestedAt ? new Date(request.requestedAt).toLocaleString("en-IN") : "—"}</p></td>
                <td className="p-3"><p className="font-medium">{request.deliveryPartner?.name || "Delivery Partner"}</p><p className="text-xs text-muted-foreground">{request.deliveryPartner?.phone || ""}</p></td>
                <td className="p-3"><p>{(request.orders || []).length} order(s)</p><p className="text-xs text-muted-foreground">{(request.orders || []).slice(0,3).map((order: any) => order.orderNumber).join(", ")}</p></td>
                <td className="p-3 text-right font-semibold">{inr(request.amount)}</td>
                <td className="p-3"><Badge variant={request.status === "received" ? "success" : request.status === "rejected" ? "destructive" : "warning"}>{readable(request.status)}</Badge>{request.receiptNumber && <p className="mt-1 text-xs text-muted-foreground">Receipt: {request.receiptNumber}</p>}</td>
                <td className="p-3">{request.status === "requested" ? <Button size="sm" variant="outline" onClick={() => openReview(request)}>Review request</Button> : <span className="text-xs text-muted-foreground">{request.rejectionReason || request.notes || "—"}</span>}</td>
              </tr>)}</tbody>
            </table></div>}
        </CardContent>
      </Card>
    </div>
  );
}

export default function WarehouseCodCollectionPage() {
  return <FacilityCodCollectionPage />;
}
