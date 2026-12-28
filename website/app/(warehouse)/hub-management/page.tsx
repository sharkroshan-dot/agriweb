"use client";

import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { api } from "../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Badge } from "../../components/ui/badge";
import { Warehouse, PackageCheck, Truck, Plus, RefreshCw, Copy, CheckCircle2, ArrowRight, Clock3, MapPin, ClipboardCheck, Wallet, Check, XCircle, Users, UserCheck, UserX, BarChart3, ShieldCheck } from "lucide-react";
import toast from "react-hot-toast";

const unwrap = (value: any) => value?.data?.data ?? value?.data ?? value ?? {};
const readableStatus = (value: string) => String(value || "pending").replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase());
const displayLocation = (value: any): string => {
  if (!value) return "";
  if (typeof value === "string" || typeof value === "number") return String(value).trim();
  if (Array.isArray(value)) return value.map(displayLocation).filter(Boolean).join(", ");
  if (typeof value === "object") {
    const parts = [
      value.addressLine1, value.addressLine2, value.address, value.street,
      value.locality, value.village, value.town, value.city, value.area,
      value.taluk, value.subDistrict, value.tehsil, value.district,
      value.state, value.pincode, value.postalCode, value.zipCode,
    ].map(displayLocation).filter(Boolean);
    return [...new Set(parts)].join(", ");
  }
  return "";
};

export default function LocalHubManagementPage() {
  const { data: session } = useSession();
  const searchParams = useSearchParams();
  const activeView = searchParams.get("view") || "dashboard";
  const isIncomingView = activeView === "incoming";
  const isCodHandoverView = activeView === "cod-handover";
  const isDeliveryOperationsView = activeView === "delivery";
  const isDeliveryStatusView = activeView === "delivery-status";
  const isDeliveryPartnersView = activeView === "delivery-partners";
  const isReportsView = activeView === "reports";
  const isHubManager = (session?.user as any)?.facilityType === "local_hub";
  const qc = useQueryClient();
  const [form, setForm] = useState({ name: "", district: "", state: "Tamil Nadu", address: "", capacity: "5000", managerName: "", username: "", email: "", serviceAreas: "", pickupRadiusKm: "15" });
  const [coverageDrafts, setCoverageDrafts] = useState<Record<string, { serviceAreas: string; pickupRadiusKm: string }>>({});
  const [createdCredentials, setCreatedCredentials] = useState<any>(null);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [handoverSearch, setHandoverSearch] = useState("");
  const [selectedHandover, setSelectedHandover] = useState<any>(null);
  const [receivedAmount, setReceivedAmount] = useState("");
  const [handoverNotes, setHandoverNotes] = useState("");
  const [rejectReason, setRejectReason] = useState("");
  const [hubPartnerSearch, setHubPartnerSearch] = useState("");
  const [partnerByOrderId, setPartnerByOrderId] = useState<Record<string, string>>({});
  const [selectedReceipt, setSelectedReceipt] = useState<any>(null);
  const [receiptItems, setReceiptItems] = useState<any[]>([]);
  const [receiptQualityApproved, setReceiptQualityApproved] = useState(false);
  const [receiptNotes, setReceiptNotes] = useState("");
  const openReceiptForm = (order: any) => {
    setSelectedReceipt(order);
    setReceiptItems((order.items || []).map((item: any) => ({
      itemId: item.itemId,
      productId: item.productId,
      receivedQuantity: String(item.expectedQuantity ?? 0),
      damagedQuantity: "0",
      rejectedQuantity: "0",
      notes: "",
    })));
    setReceiptQualityApproved(false);
    setReceiptNotes("");
  };
  const codHandoverQuery = useQuery({ queryKey: ["hubCodHandoverRequests"], queryFn: async () => unwrap(await api.get("/hub/me/cod-handover-requests")), enabled: Boolean(session?.user && isHubManager), refetchInterval: 10000, retry: 1 });
  const confirmCodHandover = useMutation({ mutationFn: () => api.post("/hub/me/cod-handover-requests/" + selectedHandover.id + "/confirm", { receivedAmount: Number(receivedAmount), notes: handoverNotes || null }), onSuccess: (response: any) => { toast.success(unwrap(response).message || "Cash handover confirmed"); setSelectedHandover(null); qc.invalidateQueries({ queryKey: ["hubCodHandoverRequests"] }); }, onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not confirm cash receipt") });
  const rejectCodHandover = useMutation({ mutationFn: () => api.post("/hub/me/cod-handover-requests/" + selectedHandover.id + "/reject", { reason: rejectReason }), onSuccess: (response: any) => { toast.success(unwrap(response).message || "Request rejected"); setSelectedHandover(null); qc.invalidateQueries({ queryKey: ["hubCodHandoverRequests"] }); }, onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not reject handover request") });
  const hubPartnersQuery = useQuery({
    queryKey: ["hubDeliveryPartners"],
    queryFn: async () => unwrap(await api.get("/hub/me/delivery-partners")),
    enabled: Boolean(session?.user && isHubManager && (isDeliveryOperationsView || isDeliveryPartnersView)),
    refetchInterval: 15000,
    retry: 1,
  });
  const hubReportsQuery = useQuery({
    queryKey: ["hubOperationalReports"],
    queryFn: async () => unwrap(await api.get("/hub/me/reports")),
    enabled: Boolean(session?.user && isHubManager && isReportsView),
    refetchInterval: 30000,
    retry: 1,
  });
  const reviewHubPartner = useMutation({
    mutationFn: ({ applicationId, decision }: { applicationId: string; decision: "approve" | "reject" }) =>
      api.put("/hub/me/delivery-partners/applications/" + applicationId, undefined, { params: { decision } }),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Partner application updated");
      qc.invalidateQueries({ queryKey: ["hubDeliveryPartners"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not review partner application"),
  });
  const removeHubPartner = useMutation({
    mutationFn: (partnerId: string) => api.delete("/hub/me/delivery-partners/" + partnerId),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Delivery partner removed");
      qc.invalidateQueries({ queryKey: ["hubDeliveryPartners"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not remove delivery partner"),
  });
  const assignHubPartner = useMutation({
    mutationFn: ({ orderId, partnerId }: { orderId: string; partnerId: string }) =>
      api.post("/hub/me/orders/" + orderId + "/assign-partner", { deliveryPartnerId: partnerId }),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Order assigned to delivery partner");
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not assign delivery partner"),
  });
  const hubsQuery = useQuery({
    queryKey: ["warehouse-local-hubs"],
    queryFn: async () => unwrap(await api.get(isHubManager ? "/hub/me/dashboard" : "/warehouse/me/local-hubs")),
    enabled: Boolean(session?.user),
    refetchInterval: 30000,
    retry: 1,
  });
  const createHub = useMutation({
    mutationFn: async () => unwrap(await api.post("/warehouse/me/local-hubs", { ...form, capacity: Number(form.capacity), serviceAreas: form.serviceAreas.split(/[,;]+|\r?\n/).map((value) => value.trim()).filter(Boolean), pickupRadiusKm: Number(form.pickupRadiusKm) })),
    onSuccess: (result) => {
      setCreatedCredentials(result);
      setForm({ name: "", district: "", state: "Tamil Nadu", address: "", capacity: "5000", managerName: "", username: "", email: "", serviceAreas: "", pickupRadiusKm: "15" });
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      toast.success(result?.data?.emailSent ? "Local hub created; login credentials emailed to the manager" : "Local hub created, but credential email failed. Copy the temporary password below.");
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not create local hub"),
  });
  const updateCoverage = useMutation({
    mutationFn: ({ id, value }: { id: string; value: { serviceAreas: string[]; pickupRadiusKm: number } }) => api.patch(`/warehouse/me/local-hubs/${id}/coverage`, value),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] }); qc.invalidateQueries({ queryKey: ["warehousePickupAreaDirectory"] }); toast.success("Local Hub pickup coverage saved"); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not update Local Hub coverage"),
  });
  const resendLogin = useMutation({
    mutationFn: (id: string) => api.post(`/warehouse/me/local-hubs/${id}/resend-login`, {}),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      toast.success(data?.message || "New temporary login details emailed to the manager");
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not email login details. Check backend SMTP settings."),
  });
  const receive = useMutation({
    mutationFn: () => api.post(`/hub/me/transfers/${selectedReceipt.transferId}/receive`, {
      items: receiptItems.map((item) => ({
        itemId: item.itemId,
        productId: item.productId || undefined,
        receivedQuantity: Number(item.receivedQuantity),
        damagedQuantity: Number(item.damagedQuantity),
        rejectedQuantity: Number(item.rejectedQuantity),
        notes: item.notes || undefined,
      })),
      qualityApproved: receiptQualityApproved,
      notes: receiptNotes || undefined,
    }),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      setSelectedReceipt(null);
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      if (data.receiptStatus === "approved") toast.success(data.message || "Receipt quantities and quality verified");
      else toast.error(data.message || "Receipt discrepancy recorded. Resolve it before publishing.");
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not save receipt verification"),
  });
  const changePassword = useMutation({ mutationFn: () => api.post("/hub/me/change-password", { currentPassword, newPassword }), onSuccess: () => { setCurrentPassword(""); setNewPassword(""); qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] }); toast.success("Password changed successfully"); }, onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not change password") });
  const bulkProcess = useMutation({
    mutationFn: async () => {
      // Bulk action is deliberately limited to already verified receipts.
      // Physical quantity and quality confirmation must be completed per shipment.
      const refreshed: any = unwrap(await api.get("/hub/me/dashboard"));
      const refreshedOrders = refreshed.orders || refreshed.data?.orders || [];
      const publishable = refreshedOrders.filter((order: any) =>
        ["received", "ready_for_delivery"].includes(String(order.status || "").toLowerCase()) &&
        order.receiptStatus === "approved" &&
        !order.published
      );
      const failed: string[] = [];
      let publishedCount = 0;
      for (const order of publishable) {
        try {
          await api.post(`/hub/me/orders/${order.orderId}/publish`, {});
          publishedCount += 1;
        } catch (error: any) {
          failed.push(`${order.orderNumber || order.orderId}: ${error?.response?.data?.detail || error?.message || "publish failed"}`);
        }
      }
      return { publishedCount, failed };
    },
    onSuccess: (result: any) => {
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      if (result.failed.length) toast.error(`Published with ${result.failed.length} issue(s). Check the affected orders and retry.`);
      else toast.success(`Published ${result.publishedCount} verified order(s) for final delivery.`);
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not publish verified orders"),
  });
  const publish = useMutation({
    mutationFn: (id: string) => api.post(`/hub/me/orders/${id}/publish`, {}),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] }); toast.success("Order published to delivery partners"); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not publish order"),
  });
  const result = hubsQuery.data || {};
  const hubs = result.hubs || result.data?.hubs || [];
  const orders = result.orders || result.data?.orders || [];
  const hub = result.hub || result.data?.hub || {};
  const credentialData = createdCredentials?.data || createdCredentials;
  const hubPartnerData = hubPartnersQuery.data?.data || {};
  const hubApplications: any[] = hubPartnerData.applications || [];
  const hubMembers: any[] = hubPartnerData.members || hubApplications.filter((partner: any) => partner.status === "approved");
  const approvedHubMembers = hubMembers.filter((partner: any) => partner.status === "approved" && partner.isVerified && partner.isAvailable);
  const filteredHubApplications = hubApplications.filter((partner: any) =>
    [partner.name, partner.phone, partner.email, partner.vehicleNumber, partner.status].join(" ").toLowerCase().includes(hubPartnerSearch.toLowerCase())
  );
  const reportSummary = hubReportsQuery.data?.data?.summary || {};
  const canCreate = Boolean(form.name.trim() && form.district.trim() && form.state.trim() && form.address.trim() && Number(form.capacity) > 0 && form.managerName.trim() && form.username.trim() && form.email.trim());

  return <div className="warehouse-hub-management-page mx-auto max-w-6xl space-y-6">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><p className="text-sm font-medium text-emerald-700">Local Hub Operations</p><h1 className="mt-1 text-2xl font-bold tracking-tight">{isHubManager ? (isCodHandoverView ? "COD Cash Handover" : isIncomingView ? "Incoming Orders & Receiving" : isDeliveryOperationsView ? "Delivery Operations" : isDeliveryStatusView ? "Delivery Status" : isDeliveryPartnersView ? "Delivery Partner Management" : isReportsView ? "Local Hub Reports" : (hub.name || "Local Hub Dashboard")) : "Local Hub Management"}</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">{isHubManager ? (isCodHandoverView ? "Review COD cash handovers, verify physical cash and issue receipts." : isIncomingView ? "Verify the received quantity and quality before confirming a shipment. Only verified receipts can move to final delivery." : isDeliveryOperationsView ? "Publish physically received orders and assign final deliveries to partners approved by this Local Hub." : isDeliveryStatusView ? "Track assigned partners, delivery progress and completed customer handovers." : isDeliveryPartnersView ? "Review applications and manage delivery partners owned by this Local Hub." : isReportsView ? "Review this Local Hub’s receiving, delivery and COD handover performance." : "Monitor your hub activity and incoming shipment totals.") : "Create a local hub and provision its manager account. Hub managers use the same warehouse role but are restricted to their assigned hub."}</p></div>
      <Button variant="outline" onClick={() => hubsQuery.refetch()} disabled={hubsQuery.isFetching}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>
    </div>

    {isHubManager ? <>
      {result.mustChangePassword && <Card className="rounded-xl border-amber-300"><CardHeader><CardTitle>Change temporary password</CardTitle><CardDescription>Set a new password before processing shipments.</CardDescription></CardHeader><CardContent><form className="grid gap-4 sm:grid-cols-2" onSubmit={(event) => { event.preventDefault(); changePassword.mutate(); }}><div className="space-y-1.5"><label className="text-sm font-medium">Temporary password</label><Input type="password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} required minLength={8} /></div><div className="space-y-1.5"><label className="text-sm font-medium">New password</label><Input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} required minLength={8} /></div><div className="sm:col-span-2"><Button type="submit" disabled={changePassword.isPending || currentPassword.length < 8 || newPassword.length < 8}>{changePassword.isPending ? "Updating…" : "Save new password"}</Button></div></form></CardContent></Card>}
      {!result.mustChangePassword && isCodHandoverView && <div className="space-y-5">
        <div className="grid gap-3 sm:grid-cols-4">
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Pending Requests</p><p className="text-2xl font-bold">{(codHandoverQuery.data?.counts || {}).pending ?? 0}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Received Requests</p><p className="text-2xl font-bold">{(codHandoverQuery.data?.counts || {}).received ?? 0}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Rejected Requests</p><p className="text-2xl font-bold">{(codHandoverQuery.data?.counts || {}).rejected ?? 0}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Total Cash Received</p><p className="text-2xl font-bold text-emerald-700">₹{(codHandoverQuery.data?.requests || []).filter((x: any) => x.status === "received").reduce((sum: number, x: any) => sum + Number(x.amount || 0), 0).toLocaleString("en-IN")}</p></CardContent></Card>
        </div>
        <Card><CardHeader className="border-b"><div className="flex flex-wrap items-center justify-between gap-3"><div><CardTitle>COD Handover Requests</CardTitle><CardDescription>Review requests assigned to this Local Hub. Confirm only after physically counting cash.</CardDescription></div><div className="flex gap-2"><Input value={handoverSearch} onChange={(e) => setHandoverSearch(e.target.value)} placeholder="Search request or partner"/><Button variant="outline" onClick={() => codHandoverQuery.refetch()}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></div></div></CardHeader><CardContent className="p-0">
          {codHandoverQuery.isLoading ? <p className="py-10 text-center">Loading requests…</p> : (codHandoverQuery.data?.requests || []).filter((x: any) => (String(x.requestId) + " " + String(x.deliveryPartner?.name)).toLowerCase().includes(handoverSearch.toLowerCase())).length === 0 ? <p className="py-12 text-center text-sm text-muted-foreground">No COD handover requests found.</p> :
          <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-sm"><thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Request ID</th><th className="p-3">Delivery Partner</th><th className="p-3">Orders</th><th className="p-3 text-right">Amount</th><th className="p-3">Submitted</th><th className="p-3">Status</th><th className="p-3">Action</th></tr></thead><tbody>{(codHandoverQuery.data?.requests || []).filter((x: any) => (String(x.requestId) + " " + String(x.deliveryPartner?.name)).toLowerCase().includes(handoverSearch.toLowerCase())).map((item: any) => <tr key={item.id} className="border-t"><td className="p-3 font-semibold">{item.requestId}</td><td className="p-3">{item.deliveryPartner?.name || "Delivery Partner"}</td><td className="p-3">{(item.orders || []).length}</td><td className="p-3 text-right font-semibold">₹{Number(item.amount).toLocaleString("en-IN")}</td><td className="p-3 text-xs">{item.requestedAt ? new Date(item.requestedAt).toLocaleString() : "—"}</td><td className="p-3"><Badge variant={item.status === "received" ? "success" : item.status === "rejected" ? "destructive" : "warning"}>{readableStatus(item.status)}</Badge></td><td className="p-3"><Button size="sm" variant="outline" onClick={() => { setSelectedHandover(item); setReceivedAmount(String(item.amount)); setRejectReason(""); }}>Review</Button></td></tr>)}</tbody></table></div>}
        </CardContent></Card>
        {selectedHandover && <Card className="border-primary/30"><CardHeader><CardTitle>Review {selectedHandover.requestId}</CardTitle><CardDescription>Compare the physical cash with the submitted order records.</CardDescription></CardHeader><CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3"><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Partner</p><strong>{selectedHandover.deliveryPartner?.name}</strong></div><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Requested amount</p><strong className="text-xl">₹{Number(selectedHandover.amount).toLocaleString("en-IN")}</strong></div><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Status</p><Badge>{readableStatus(selectedHandover.status)}</Badge></div></div>
          <div className="rounded-lg border"><div className="border-b p-3 font-semibold">Included COD Orders</div>{(selectedHandover.orders || []).map((order: any) => <div key={order.orderId} className="flex justify-between border-b p-3 text-sm last:border-0"><span>{order.orderNumber}<span className="block text-xs text-muted-foreground">{order.customerName || "Customer"}</span></span><strong>₹{Number(order.amount).toLocaleString("en-IN")}</strong></div>)}</div>
          {selectedHandover.status === "requested" && <div className="grid gap-4 md:grid-cols-2"><div className="space-y-2"><label className="text-sm font-medium">Actual cash received (₹)</label><Input type="number" min="0.01" value={receivedAmount} onChange={(e) => setReceivedAmount(e.target.value)}/><label className="text-sm font-medium">Receipt notes (optional)</label><Input value={handoverNotes} onChange={(e) => setHandoverNotes(e.target.value)} placeholder="Cash count / notes"/><Button className="w-full" disabled={confirmCodHandover.isPending || Math.abs(Number(receivedAmount) - Number(selectedHandover.amount)) > 0.009} onClick={() => confirmCodHandover.mutate()}><Check className="mr-2 h-4 w-4"/>Confirm Cash Received</Button></div><div className="space-y-2"><label className="text-sm font-medium">Rejection reason</label><Input value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} placeholder="Explain discrepancy or issue"/><Button variant="destructive" className="w-full" disabled={rejectCodHandover.isPending || rejectReason.trim().length < 5} onClick={() => rejectCodHandover.mutate()}><XCircle className="mr-2 h-4 w-4"/>Reject Request</Button></div></div>}
          {selectedHandover.status === "received" && <div className="rounded-lg bg-emerald-50 p-4 text-sm text-emerald-800"><strong>Cash received. Receipt: {selectedHandover.receiptNumber}</strong><p>Confirmed {selectedHandover.confirmedAt ? new Date(selectedHandover.confirmedAt).toLocaleString() : ""}</p></div>}
          {selectedHandover.status === "rejected" && <div className="rounded-lg bg-red-50 p-4 text-sm text-red-800"><strong>Request rejected.</strong><p>{selectedHandover.rejectionReason}</p></div>}
        </CardContent></Card>}
      </div>}
      {!result.mustChangePassword && activeView === "dashboard" && <>
        <Card className="overflow-hidden rounded-xl border-primary/15 bg-gradient-to-r from-primary/[0.06] to-transparent shadow-sm"><CardContent className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between"><div className="flex items-start gap-3"><div className="rounded-xl bg-primary/10 p-3 text-primary"><Warehouse className="h-6 w-6"/></div><div><p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Your assigned facility</p><h2 className="mt-1 text-xl font-bold">{hub.name || "Local hub"}</h2><p className="mt-1 flex items-start gap-1.5 text-sm text-muted-foreground"><MapPin className="mt-0.5 h-4 w-4 shrink-0"/>{[displayLocation(hub.address), displayLocation(hub.taluk), displayLocation(hub.district), displayLocation(hub.state)].filter(Boolean).join(", ") || "Hub location details are not available. Ask the warehouse manager to update the hub address."}</p></div></div><Badge variant="outline" className="w-fit">Local Hub Manager</Badge></CardContent></Card>
        <div className="grid gap-3 sm:grid-cols-3">
          {[["Incoming", (result.counts || {}).incoming ?? 0, "Awaiting physical receipt", PackageCheck], ["Received", (result.counts || {}).received ?? 0, "Receipt confirmed", ClipboardCheck], ["Published", (result.counts || {}).published ?? 0, "Available to delivery partners", Truck]].map(([label, value, hint, Icon]: any) => <Card key={String(label)} className="rounded-xl shadow-sm"><CardContent className="flex items-center gap-3 p-4"><div className="rounded-lg bg-muted p-2.5"><Icon className="h-5 w-5 text-primary"/></div><div className="min-w-0"><p className="text-sm text-muted-foreground">{label}</p><p className="text-2xl font-bold tabular-nums">{value}</p><p className="text-xs text-muted-foreground">{hint}</p></div></CardContent></Card>)}
        </div>
      </>}
      {!result.mustChangePassword && isDeliveryStatusView && <Card className="rounded-xl shadow-sm"><CardHeader className="border-b bg-muted/20"><CardTitle>Delivery Status</CardTitle><CardDescription>Track the orders sent to delivery partners, see the assigned partner when available, and check whether each order is delivered.</CardDescription></CardHeader><CardContent className="space-y-3 p-4">
        <div className="grid gap-3 sm:grid-cols-3"><div className="rounded-lg border p-3"><p className="text-sm text-muted-foreground">Orders in hub workflow</p><p className="mt-1 text-2xl font-bold">{orders.length}</p></div><div className="rounded-lg border p-3"><p className="text-sm text-muted-foreground">Published / in progress</p><p className="mt-1 text-2xl font-bold">{orders.filter((order: any) => Boolean(order.published) && !["delivered","completed","proof_of_delivery","pod_submitted"].includes(String(order.deliveryStatus || order.jobStatus || order.orderStatus || order.status || "").toLowerCase())).length}</p></div><div className="rounded-lg border p-3"><p className="text-sm text-muted-foreground">Delivered</p><p className="mt-1 text-2xl font-bold">{orders.filter((order: any) => ["delivered","completed","proof_of_delivery","pod_submitted"].includes(String(order.deliveryStatus || order.jobStatus || order.orderStatus || order.status || "").toLowerCase())).length}</p></div></div>
        {hubsQuery.isLoading ? <p className="py-8 text-center text-sm text-muted-foreground">Loading delivery status…</p> : orders.length === 0 ? <div className="rounded-lg border border-dashed p-8 text-center"><PackageCheck className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">No orders to track yet</p><p className="mt-1 text-sm text-muted-foreground">Orders routed through this hub will appear here.</p></div> : orders.map((order: any) => {
          const status = String(order.deliveryStatus || order.jobStatus || order.orderStatus || order.status || "pending").toLowerCase();
          const delivered = ["delivered","completed","proof_of_delivery","pod_submitted"].includes(status);
          const published = Boolean(order.published) || ["published","assigned","out_for_delivery","in_transit"].includes(status);
          const partner = order.deliveryPartnerName || order.partnerName || order.assignedPartnerName || order.deliveryPartner?.name || order.partner?.name || order.deliveryPersonName || order.driverName;
          const address = order.deliveryAddress || order.customerAddress || order.destinationAddress || order.address;
          return <div key={order.transferId || order.orderId || order.orderNumber} className="overflow-hidden rounded-xl border"><div className="flex flex-wrap items-start justify-between gap-3 border-b bg-muted/20 p-4"><div><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Customer order</p><p className="mt-1 break-all font-semibold">{order.orderNumber || order.orderId || "Order reference unavailable"}</p><p className="mt-1 text-sm text-muted-foreground">{order.productSummary || "Order items"} · Quantity: {order.quantity ?? "—"}</p></div><Badge className={delivered ? "bg-emerald-100 text-emerald-800" : published ? "bg-blue-100 text-blue-800" : ""}>{delivered ? "Delivered" : published ? "Published / in progress" : readableStatus(status)}</Badge></div><div className="grid gap-3 p-4 md:grid-cols-3"><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Delivery status</p><p className="mt-1 font-semibold">{delivered ? "Delivered" : readableStatus(order.deliveryStatus || order.jobStatus || order.status)}</p><p className="mt-1 text-xs text-muted-foreground">{delivered ? "Delivery marked complete." : "Not confirmed delivered yet."}</p></div><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Delivery partner</p><p className="mt-1 break-words font-semibold">{partner || (published ? "Assignment details unavailable" : "Not assigned yet")}</p><p className="mt-1 text-xs text-muted-foreground">{order.deliveryPartnerPhone || order.partnerPhone || order.deliveryPartner?.phone || ""}</p></div><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Customer destination</p><p className="mt-1 break-words text-sm font-medium">{displayLocation(address) || "Customer delivery address is not available"}</p></div></div></div>;
        })}
      </CardContent></Card>}
      {!result.mustChangePassword && isDeliveryOperationsView && <section className="space-y-4">
        <Card className="border-emerald-200 shadow-sm">
          <CardHeader className="border-b bg-emerald-50/60">
            <CardTitle className="flex items-center gap-2"><Truck className="h-5 w-5 text-emerald-700"/>Final-mile delivery workflow</CardTitle>
            <CardDescription>Only orders with confirmed physical receipt can be published. Published orders can be assigned only to verified, available partners approved by this Local Hub.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 p-4">
            {hubPartnersQuery.isLoading ? <p className="text-sm text-muted-foreground">Loading hub-owned delivery partners…</p> : approvedHubMembers.length === 0 ? <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">No verified and available Local Hub partners are approved. Open Delivery Partner Management and approve an eligible partner before publishing final-mile jobs.</div> : <p className="text-xs text-emerald-800">{approvedHubMembers.length} verified, available partner(s) are available for this Local Hub.</p>}
            {orders.filter((order: any) => ["received", "ready_for_delivery"].includes(String(order.status || "").toLowerCase())).length === 0 ? <div className="rounded-lg border border-dashed p-8 text-center"><PackageCheck className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">No received orders ready for final delivery</p><p className="mt-1 text-sm text-muted-foreground">Confirm the physical receipt in Incoming Orders first.</p></div> : orders.filter((order: any) => ["received", "ready_for_delivery"].includes(String(order.status || "").toLowerCase())).map((order: any) => {
              const published = Boolean(order.published);
              const currentPartner = order.deliveryPartnerName || order.assignedPartnerName || "";
              const selectedPartner = partnerByOrderId[order.orderId] || order.deliveryPartnerId || "";
              return <div key={order.orderId} className="rounded-xl border p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div><p className="text-xs font-semibold uppercase text-muted-foreground">Customer order</p><p className="mt-1 font-semibold">{order.orderNumber || order.orderId}</p><p className="mt-1 text-sm text-muted-foreground">{order.productSummary || "Order items"} · Qty {order.quantity ?? "—"}</p></div>
                  <Badge variant={published ? "success" : "warning"}>{published ? "Published for final delivery" : "Received · Not published"}</Badge>
                </div>
                <div className="mt-3 grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
                  <div className="space-y-2">
                    {published ? <>
                      <label className="block text-xs font-semibold">Approved Local Hub delivery partner</label>
                      <select className="h-10 w-full rounded-lg border bg-background px-3 text-sm" value={selectedPartner} onChange={(event) => setPartnerByOrderId((current) => ({ ...current, [order.orderId]: event.target.value }))}>
                        <option value="">Select approved partner</option>
                        {approvedHubMembers.map((partner: any) => <option key={partner.deliveryPartnerId} value={partner.deliveryPartnerId}>{partner.name} · {partner.vehicleType || "Vehicle not specified"} · {partner.vehicleNumber || "No vehicle ID"}</option>)}
                      </select>
                      <p className="text-xs text-muted-foreground">{currentPartner ? "Currently assigned: " + currentPartner : "No partner assigned yet. Only partners approved by this hub are selectable."}</p>
                    </> : <p className="text-xs text-muted-foreground">Publish this received order to create a customer-delivery job restricted to this Local Hub’s approved partner pool.</p>}
                  </div>
                  {published ? <Button disabled={!selectedPartner || assignHubPartner.isPending || !approvedHubMembers.some((partner: any) => partner.deliveryPartnerId === selectedPartner)} onClick={() => assignHubPartner.mutate({ orderId: String(order.orderId), partnerId: selectedPartner })}> <UserCheck className="mr-2 h-4 w-4"/>Assign partner</Button> : <Button disabled={publish.isPending || !approvedHubMembers.length} onClick={() => publish.mutate(String(order.orderId))}><Truck className="mr-2 h-4 w-4"/>Publish for delivery</Button>}
                </div>
              </div>;
            })}
          </CardContent>
        </Card>
      </section>}
      {!result.mustChangePassword && isDeliveryPartnersView && <section className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-4">
          {[
            ["All applications", hubPartnerData.counts?.all ?? hubApplications.length],
            ["Pending", hubPartnerData.counts?.pending ?? hubApplications.filter((x: any) => x.status === "pending").length],
            ["Approved", hubPartnerData.counts?.approved ?? hubApplications.filter((x: any) => x.status === "approved").length],
            ["Rejected", hubPartnerData.counts?.rejected ?? hubApplications.filter((x: any) => x.status === "rejected").length],
          ].map(([label, value]: any) => <Card key={label}><CardContent className="p-4"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-bold">{hubPartnersQuery.isError ? "—" : value}</p></CardContent></Card>)}
        </div>
        <Card>
          <CardHeader className="border-b"><div className="flex flex-wrap items-center justify-between gap-3"><div><CardTitle>Delivery partner applications</CardTitle><CardDescription>Partners approved here belong to this Local Hub only. A partner already owned by another facility must be transferred before approval.</CardDescription></div><div className="flex gap-2"><Input value={hubPartnerSearch} onChange={(event) => setHubPartnerSearch(event.target.value)} placeholder="Search name, phone or vehicle"/><Button size="sm" variant="outline" onClick={() => hubPartnersQuery.refetch()}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></div></div></CardHeader>
          <CardContent className="p-0">
            {hubPartnersQuery.isLoading ? <p className="py-10 text-center text-sm text-muted-foreground">Loading partner applications…</p> : hubPartnersQuery.isError ? <div className="p-6 text-sm text-rose-700">Could not load Local Hub partner applications. Check the backend API and refresh.</div> : filteredHubApplications.length === 0 ? <div className="p-8 text-center text-sm text-muted-foreground">No matching partner applications.</div> : <div className="overflow-x-auto"><table className="w-full min-w-[900px] text-sm"><thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Delivery Partner</th><th className="p-3">Vehicle</th><th className="p-3">Capacity</th><th className="p-3">Verification</th><th className="p-3">Availability</th><th className="p-3">Status</th><th className="p-3">Action</th></tr></thead><tbody>{filteredHubApplications.map((partner: any) => <tr key={partner.id} className="border-t"><td className="p-3"><p className="font-semibold">{partner.name}</p><p className="text-xs text-muted-foreground">{partner.phone || partner.email || "Contact not available"}</p></td><td className="p-3">{partner.vehicleType || "—"}<p className="text-xs text-muted-foreground">{partner.vehicleNumber || "—"}</p></td><td className="p-3">{partner.capacity ? partner.capacity + " kg" : "—"}</td><td className="p-3"><Badge variant={partner.isVerified ? "success" : "warning"}>{partner.isVerified ? "Verified" : "Not verified"}</Badge></td><td className="p-3"><Badge variant={partner.isAvailable ? "success" : "secondary"}>{partner.isAvailable ? "Available" : "Unavailable"}</Badge></td><td className="p-3"><Badge variant={partner.status === "approved" ? "success" : partner.status === "pending" ? "warning" : "secondary"}>{readableStatus(partner.status)}</Badge></td><td className="p-3"><div className="flex gap-2">{partner.status === "pending" && <><Button size="sm" disabled={reviewHubPartner.isPending || !partner.isVerified} onClick={() => reviewHubPartner.mutate({ applicationId: partner.id, decision: "approve" })}><UserCheck className="mr-1 h-4 w-4"/>Approve</Button><Button size="sm" variant="outline" disabled={reviewHubPartner.isPending} onClick={() => reviewHubPartner.mutate({ applicationId: partner.id, decision: "reject" })}>Reject</Button></>}{partner.status === "approved" && <Button size="sm" variant="outline" className="text-rose-700" disabled={removeHubPartner.isPending} onClick={() => { if (window.confirm("Remove this partner from this Local Hub? Active jobs must be completed or reassigned first.")) removeHubPartner.mutate(partner.deliveryPartnerId); }}><UserX className="mr-1 h-4 w-4"/>Remove</Button>}</div></td></tr>)}</tbody></table></div>}
          </CardContent>
        </Card>
      </section>}
      {!result.mustChangePassword && isReportsView && <section className="space-y-4">
        {hubReportsQuery.isLoading ? <p className="rounded-lg border p-6 text-sm text-muted-foreground">Loading Local Hub reports…</p> : hubReportsQuery.isError ? <p className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">Could not load reports. Refresh and check the API connection.</p> : <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {[
            ["Incoming transfers", reportSummary.incomingTransfers ?? 0],
            ["Physically received orders", reportSummary.receivedOrders ?? 0],
            ["Published delivery jobs", reportSummary.publishedDeliveries ?? 0],
            ["Completed deliveries", reportSummary.deliveredOrders ?? 0],
            ["COD handover pending", "₹" + Number(reportSummary.pendingCodHandovers || 0).toLocaleString("en-IN")],
            ["COD handover confirmed", "₹" + Number(reportSummary.confirmedCodHandovers || 0).toLocaleString("en-IN")],
            ["Rejected COD handovers", reportSummary.rejectedCodHandovers ?? 0],
          ].map(([label, value]: any) => <Card key={label}><CardContent className="p-4"><div className="flex items-center gap-2 text-muted-foreground"><BarChart3 className="h-4 w-4"/><p className="text-xs">{label}</p></div><p className="mt-2 text-2xl font-bold tabular-nums">{value}</p></CardContent></Card>)}
        </div>}
      </section>}
      {!result.mustChangePassword && isIncomingView && <Card className="rounded-xl shadow-sm"><CardHeader className="border-b bg-muted/20 pb-4"><CardTitle>Shipment processing</CardTitle><CardDescription>Follow these steps for every order arriving from the warehouse.</CardDescription><div className="grid gap-2 pt-2 sm:grid-cols-3"><div className="flex items-center gap-2 rounded-lg border bg-background p-3"><div className="rounded-full bg-amber-100 p-1.5 text-amber-800"><PackageCheck className="h-4 w-4"/></div><div><p className="text-xs font-semibold">1. Receive shipment</p><p className="text-xs text-muted-foreground">Confirm physical arrival</p></div></div><div className="flex items-center gap-2 rounded-lg border bg-background p-3"><div className="rounded-full bg-blue-100 p-1.5 text-blue-800"><ClipboardCheck className="h-4 w-4"/></div><div><p className="text-xs font-semibold">2. Check receipt status</p><p className="text-xs text-muted-foreground">Only after goods arrive</p></div></div><div className="flex items-center gap-2 rounded-lg border bg-background p-3"><div className="rounded-full bg-emerald-100 p-1.5 text-emerald-800"><Truck className="h-4 w-4"/></div><div><p className="text-xs font-semibold">3. Publish for delivery</p><p className="text-xs text-muted-foreground">After receipt is confirmed</p></div></div></div></CardHeader><CardContent className="p-4 sm:p-5">
          {orders.length > 0 && <div className="mb-4 flex flex-col gap-3 rounded-lg border bg-background p-3 sm:flex-row sm:items-center sm:justify-between"><div><p className="text-sm font-semibold">Publish verified receipts</p><p className="text-xs leading-5 text-muted-foreground">This action publishes only shipments whose item quantities and quality have already been verified. It never auto-confirms physical receipt.</p></div><Button onClick={() => bulkProcess.mutate()} disabled={bulkProcess.isPending || hubsQuery.isLoading} className="shrink-0">{bulkProcess.isPending ? <><RefreshCw className="mr-2 h-4 w-4 animate-spin"/>Publishing…</> : <><Truck className="mr-2 h-4 w-4"/>Publish verified orders</>}</Button></div>}
          {selectedReceipt && <Card className="mb-5 border-emerald-300">
            <CardHeader className="border-b bg-emerald-50/60">
              <CardTitle>Verify physical receipt — {selectedReceipt.orderNumber}</CardTitle>
              <CardDescription>Enter the actual quantities counted for every item. Damaged or rejected quantities must be recorded separately. The order cannot proceed to delivery until all quantities match and quality is approved.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4 p-4">
              <div className="overflow-x-auto rounded-lg border">
                <table className="w-full min-w-[760px] text-sm">
                  <thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Product</th><th className="p-3 text-right">Expected</th><th className="p-3">Received</th><th className="p-3">Damaged</th><th className="p-3">Rejected</th></tr></thead>
                  <tbody>{receiptItems.map((item, index) => {
                    const expected = Number(selectedReceipt.items?.[index]?.expectedQuantity || 0);
                    return <tr key={item.itemId || index} className="border-t">
                      <td className="p-3"><p className="font-semibold">{selectedReceipt.items?.[index]?.productName || "Produce"}</p><p className="text-xs text-muted-foreground">{selectedReceipt.items?.[index]?.unit || "kg"}</p></td>
                      <td className="p-3 text-right font-semibold">{expected}</td>
                      {(["receivedQuantity", "damagedQuantity", "rejectedQuantity"] as const).map((field) => <td key={field} className="p-3"><Input type="number" min="0" step="0.001" value={item[field]} onChange={(event) => setReceiptItems((current) => current.map((row, rowIndex) => rowIndex === index ? { ...row, [field]: event.target.value } : row))} className="w-28"/></td>)}
                    </tr>;
                  })}</tbody>
                </table>
              </div>
              <div className="space-y-1"><label className="text-sm font-medium">Receipt / discrepancy notes</label><Input value={receiptNotes} onChange={(event) => setReceiptNotes(event.target.value)} placeholder="Record shortages, damage, packaging or quality notes"/></div>
              <label className="flex cursor-pointer items-start gap-2 rounded-lg border p-3 text-sm">
                <input type="checkbox" className="mt-1 h-4 w-4 accent-emerald-700" checked={receiptQualityApproved} onChange={(event) => setReceiptQualityApproved(event.target.checked)}/>
                <span><strong>Quality inspection passed</strong><span className="mt-0.5 block text-xs text-muted-foreground">I physically inspected the shipment and approve its condition for final delivery.</span></span>
              </label>
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="outline" onClick={() => setSelectedReceipt(null)}>Cancel</Button>
                <Button disabled={receive.isPending || !receiptItems.length || !receiptQualityApproved || receiptItems.some((item) => [item.receivedQuantity, item.damagedQuantity, item.rejectedQuantity].some((value) => value === "" || !Number.isFinite(Number(value)) || Number(value) < 0))} onClick={() => receive.mutate()}>
                  {receive.isPending ? <><RefreshCw className="mr-2 h-4 w-4 animate-spin"/>Saving verification…</> : <><ClipboardCheck className="mr-2 h-4 w-4"/>Submit receipt verification</>}
                </Button>
              </div>
            </CardContent>
          </Card>}
          {hubsQuery.isLoading ? <div className="space-y-3">{[1,2].map((n) => <div key={n} className="h-36 animate-pulse rounded-xl bg-muted"/>)}</div> : orders.length === 0 ? <div className="rounded-xl border border-dashed p-10 text-center"><div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl bg-muted"><PackageCheck className="h-6 w-6 text-muted-foreground"/></div><p className="mt-3 font-semibold">No incoming shipments</p><p className="mx-auto mt-1 max-w-md text-sm leading-6 text-muted-foreground">When the warehouse dispatches an order to this hub, it will appear here. Refresh to check for new transfers.</p><Button className="mt-4" variant="outline" onClick={() => hubsQuery.refetch()} disabled={hubsQuery.isFetching}><RefreshCw className={"mr-2 h-4 w-4 " + (hubsQuery.isFetching ? "animate-spin" : "")}/>Refresh shipments</Button></div> : <div className="space-y-4">{orders.map((order: any) => {
            const transferStatus = String(order.status || "").toLowerCase();
            const receivedStatus = ["received", "ready_for_delivery"].includes(transferStatus) && order.receiptStatus === "approved";
            const reviewRequired = order.receiptStatus === "review_required" || transferStatus === "receipt_review_required";
            const isPublished = Boolean(order.published);
            return <div key={order.transferId} className="overflow-hidden rounded-xl border shadow-sm">
              <div className="flex flex-col gap-3 border-b bg-muted/20 p-4 sm:flex-row sm:items-start sm:justify-between"><div className="min-w-0"><p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Incoming shipment</p><h3 className="mt-1 break-words text-base font-bold">{order.orderNumber || "Order reference unavailable"}</h3><p className="mt-1 text-sm text-muted-foreground">{order.productSummary || "Order items"} <span className="px-1">·</span> Quantity: <span className="font-semibold text-foreground">{order.quantity ?? "—"}</span></p></div><Badge className={"w-fit " + (isPublished ? "bg-emerald-100 text-emerald-800" : receivedStatus ? "bg-blue-100 text-blue-800" : "bg-amber-100 text-amber-800")}>{isPublished ? "Published to delivery" : receivedStatus ? "Receipt verified" : reviewRequired ? "Receipt discrepancy — review required" : readableStatus(order.status || "dispatched")}</Badge></div>
              <div className="grid gap-3 p-4 sm:grid-cols-2"><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Order status</p><p className="mt-1 text-sm font-semibold">{readableStatus(order.orderStatus)}</p></div><div className="rounded-lg border p-3"><p className="text-xs text-muted-foreground">Transfer status</p><p className="mt-1 text-sm font-semibold">{readableStatus(order.status)}</p></div></div>
              <div className="flex flex-col gap-3 border-t p-4 sm:flex-row sm:items-center sm:justify-between"><div className="flex items-start gap-2 text-xs leading-5 text-muted-foreground"><Clock3 className="mt-0.5 h-4 w-4 shrink-0"/>{isPublished ? "This order has been published to this Local Hub’s approved delivery partners." : receivedStatus ? "Quantity and quality checks passed. You can publish this order for final-mile delivery." : reviewRequired ? (order.receiptNotes || "Correct the receipt quantities or quality findings before publishing.") : "Enter actual received, damaged and rejected quantities, then approve the quality inspection."}</div><div className="flex flex-col gap-2 sm:min-w-[220px]">{!receivedStatus && !isPublished && <Button onClick={() => openReceiptForm(order)} disabled={!order.items?.length} className="w-full"><ClipboardCheck className="mr-2 h-4 w-4"/>{reviewRequired ? "Review receipt verification" : "Verify physical receipt"}</Button>}<Button variant={receivedStatus && !isPublished ? "default" : "outline"} onClick={() => publish.mutate(order.orderId)} disabled={publish.isPending || isPublished || transferStatus !== "received"} className="w-full"><Truck className="mr-2 h-4 w-4"/>{isPublished ? "Published to delivery partners" : "Publish for delivery"}</Button></div></div>
            </div>;
          })}</div>}
        </CardContent></Card>}
    </> : <>
      <Card><CardHeader><CardTitle className="flex items-center gap-2"><Plus className="h-5 w-5" />Create Local Hub and Manager</CardTitle><CardDescription>Creates a hub under your warehouse and a manager login with the existing warehouse role. The manager's temporary login credentials are emailed to the registered address. Email delivery requires valid SMTP settings.</CardDescription></CardHeader><CardContent>
        <form className="grid gap-4 md:grid-cols-2" onSubmit={(event) => { event.preventDefault(); createHub.mutate(); }}>
          <div className="space-y-1"><label className="text-sm font-medium">Hub name</label><Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Coimbatore Local Hub" required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">District</label><Input value={form.district} onChange={(e) => setForm({ ...form, district: e.target.value })} required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">State</label><Input value={form.state} onChange={(e) => setForm({ ...form, state: e.target.value })} required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">Capacity (project units)</label><Input type="number" min="1" value={form.capacity} onChange={(e) => setForm({ ...form, capacity: e.target.value })} required /></div>
          <div className="space-y-1 md:col-span-2"><label className="text-sm font-medium">Pickup service areas (villages / localities)</label><Input value={form.serviceAreas} onChange={(e) => setForm({ ...form, serviceAreas: e.target.value })} placeholder="Manachanallur, Samayapuram, Siruganur" /><p className="text-xs text-muted-foreground">Enter comma-separated villages/localities this hub explicitly serves. Explicit coverage takes priority over radius matching.</p></div>
          <div className="space-y-1"><label className="text-sm font-medium">GPS fallback radius (km)</label><Input type="number" min="1" max="100" value={form.pickupRadiusKm} onChange={(e) => setForm({ ...form, pickupRadiusKm: e.target.value })} required /><p className="text-xs text-muted-foreground">Used only when a farm is not in an explicitly assigned service area and both farm and hub have verified GPS coordinates.</p></div>
          <div className="space-y-1 md:col-span-2"><label className="text-sm font-medium">Full address</label><Input value={form.address} onChange={(e) => setForm({ ...form, address: e.target.value })} placeholder="Street, area, landmark or pincode" required /><p className="text-xs text-muted-foreground">Map coordinates are generated automatically from this address. Enter an accurate address so distance and routing workflows use the correct location.</p></div>
          <div className="space-y-1"><label className="text-sm font-medium">Manager name</label><Input value={form.managerName} onChange={(e) => setForm({ ...form, managerName: e.target.value })} required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">Username</label><Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} autoComplete="off" required /></div>
          <div className="space-y-1 md:col-span-2"><label className="text-sm font-medium">Manager email (used to sign in)</label><Input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} required /></div>
          <div className="md:col-span-2"><Button type="submit" disabled={!canCreate || createHub.isPending}><Warehouse className="mr-2 h-4 w-4" />{createHub.isPending ? "Creating…" : "Create Hub and Manager Account"}</Button></div>
        </form>
      </CardContent></Card>
      {credentialData?.temporaryPassword && <Card className="border-emerald-300"><CardHeader><CardTitle className="flex items-center gap-2"><CheckCircle2 className="h-5 w-5 text-emerald-700" />Hub Created Successfully</CardTitle><CardDescription>{credentialData.emailSent ? `Login credentials were emailed to ${credentialData.manager?.email}.` : "The credential email was not sent. Check SMTP settings and securely share the temporary password below."} Ask the manager to change the password after signing in.</CardDescription></CardHeader><CardContent className="space-y-3"><div className="rounded-lg bg-muted p-3 text-sm"><p><strong>Hub:</strong> {credentialData.hub?.name}</p><p><strong>Username:</strong> {credentialData.manager?.username}</p><p><strong>Sign-in email:</strong> {credentialData.manager?.email}</p><p className="mt-2 break-all"><strong>Temporary password:</strong> {credentialData.temporaryPassword}</p></div><Button variant="outline" onClick={() => { const c = credentialData; navigator.clipboard.writeText(`Hub: ${c.hub?.name}\nUsername: ${c.manager?.username}\nEmail: ${c.manager?.email}\nTemporary password: ${c.temporaryPassword}`); toast.success("Temporary credentials copied"); }}><Copy className="mr-2 h-4 w-4" />Copy credentials</Button></CardContent></Card>}
      <Card><CardHeader><CardTitle>Managed Local Hubs</CardTitle><CardDescription>Hubs created under your warehouse.</CardDescription></CardHeader><CardContent>
        {hubsQuery.isLoading ? <p className="py-6 text-sm text-muted-foreground">Loading local hubs…</p> : hubs.length === 0 ? <p className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">No local hubs created yet.</p> : <div className="space-y-3">{hubs.map((item: any) => <div key={item.id} className="rounded-xl border p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3"><div><p className="font-semibold">{item.name}</p><p className="text-sm text-muted-foreground">{item.district}, {item.state}</p><p className="mt-1 text-xs text-muted-foreground">Manager: {item.manager?.name || "—"} · {item.manager?.email || "No email"}</p></div><div className="flex items-center gap-2"><Badge variant="outline">{readableStatus(item.status)}</Badge><Button size="sm" variant="outline" disabled={resendLogin.isPending || !item.manager?.email || !item.manager?.username} onClick={() => { if (window.confirm(`Generate a new temporary password and email it to ${item.manager?.email}? The manager current password will be replaced only if the email is sent successfully.`)) resendLogin.mutate(String(item.id || item._id)); }}><RefreshCw className="mr-2 h-4 w-4" />{resendLogin.isPending ? "Sending…" : "Resend Login Details"}</Button></div></div>
          {(() => { const id = String(item.id || item._id); const draft = coverageDrafts[id] || { serviceAreas: (item.serviceAreas || []).join(", "), pickupRadiusKm: String(item.pickupRadiusKm || 15) }; return <div className="grid gap-3 rounded-lg bg-muted/30 p-3 md:grid-cols-[minmax(0,1fr)_150px_auto] md:items-end">
            <div className="space-y-1"><label className="text-xs font-medium">Pickup service areas</label><Input value={draft.serviceAreas} onChange={(e) => setCoverageDrafts((current) => ({ ...current, [id]: { ...draft, serviceAreas: e.target.value } }))} placeholder="Village/locality names, comma-separated" /></div>
            <div className="space-y-1"><label className="text-xs font-medium">Fallback radius (km)</label><Input type="number" min="1" max="100" value={draft.pickupRadiusKm} onChange={(e) => setCoverageDrafts((current) => ({ ...current, [id]: { ...draft, pickupRadiusKm: e.target.value } }))} /></div>
            <Button size="sm" disabled={updateCoverage.isPending || !Number(draft.pickupRadiusKm) || Number(draft.pickupRadiusKm) < 1 || Number(draft.pickupRadiusKm) > 100} onClick={() => updateCoverage.mutate({ id, value: { serviceAreas: draft.serviceAreas.split(/[,;]+|\r?\n/).map((value) => value.trim()).filter(Boolean), pickupRadiusKm: Number(draft.pickupRadiusKm) } })}>Save pickup coverage</Button>
            <p className="text-xs text-muted-foreground md:col-span-3">Explicit locality assignments are preferred. Verified farm GPS coordinates use the radius only when no explicit hub area matches.</p>
          </div>; })()}
        </div>)}</div>}
      </CardContent></Card>
    </>}
  </div>;
}
