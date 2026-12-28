"use client";

import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import Link from "next/link";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { CheckCircle, Clock3, MapPin, Navigation, PackageCheck, RefreshCw, Truck } from "lucide-react";
import toast from "react-hot-toast";

const inr = (value: any) => `₹${Number(value || 0).toLocaleString("en-IN")}`;
const statusLabel = (value: string) => String(value || "assigned").replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
const getOrderId = (delivery: any) => String(delivery?.orderId || delivery?.order?.id || delivery?.id || delivery?._id || "");
const getAssignmentId = (delivery: any) => delivery?.assignmentId || (
  delivery?.id && delivery?.orderId && String(delivery.id) !== String(delivery.orderId) ? delivery.id : null
);

export default function AssignedOrdersPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const queryClient = useQueryClient();
  const [workingId, setWorkingId] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState("active");

  const ordersQuery = useQuery({
    queryKey: ["deliveryAssignedOnlyOrders"],
    queryFn: async () => {
      const response: any = await api.get("/delivery/me/assigned-orders", { params: { limit: 200 } });
      return response?.data?.data || response?.data || response || {};
    },
    enabled: Boolean(accessToken),
    refetchInterval: 20000,
    retry: 1,
  });

  const rows: any[] = ordersQuery.data?.deliveries || [];
  const visible = useMemo(() => rows.filter((delivery) => {
    const status = String(delivery.status || "").toLowerCase();
    if (statusFilter === "active") return !["delivered", "completed", "cancelled", "failed"].includes(status);
    if (statusFilter === "completed") return ["delivered", "completed"].includes(status);
    return true;
  }), [rows, statusFilter]);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["deliveryAssignedOnlyOrders"] });

  const accept = async (delivery: any) => {
    const orderId = getOrderId(delivery);
    const assignmentId = getAssignmentId(delivery);
    if (!orderId) return toast.error("Order reference is missing");
    setWorkingId(orderId);
    try {
      if (delivery.jobId) {
        await api.post(`/delivery/jobs/${delivery.jobId}/accept`);
      } else if (assignmentId) {
        await api.put(`/delivery/assignments/${assignmentId}/accept`);
      } else {
        await api.put(`/delivery/orders/${orderId}/accept`);
      }
      toast.success("Assigned order accepted");
      await ordersQuery.refetch();
      queryClient.invalidateQueries({ queryKey: ["deliveryAssignments"] });
    } catch (error: any) {
      toast.error(error?.response?.data?.detail || error?.message || "Could not accept assigned order");
    } finally {
      setWorkingId(null);
    }
  };

  const updateAssignment = async (delivery: any, action: "pickup" | "dispatch" | "complete") => {
    const assignmentId = getAssignmentId(delivery);
    if (!assignmentId) return toast.error("The delivery assignment has not been created yet. Refresh after accepting the order.");
    const orderId = getOrderId(delivery);
    setWorkingId(orderId);
    try {
      if (action === "pickup") {
        await api.put(`/delivery/assignments/${assignmentId}/pickup`);
        toast.success("Order marked as picked up");
      } else if (action === "dispatch") {
        await api.put(`/delivery/assignments/${assignmentId}/deliver`);
        toast.success("Order is now in transit");
      } else {
        const otp = window.prompt("Enter the 6-digit delivery OTP shown by the customer.");
        if (otp === null) return;
        if (!/^\d{6}$/.test(otp.trim())) return toast.error("Enter the customer's 6-digit delivery OTP.");
        await api.put(`/delivery/assignments/${assignmentId}/deliver`, { otp: otp.trim() });
        toast.success("Delivery verified and completed");
      }
      await ordersQuery.refetch();
      queryClient.invalidateQueries({ queryKey: ["deliveryAssignments"] });
      queryClient.invalidateQueries({ queryKey: ["deliveryCodOrders"] });
    } catch (error: any) {
      toast.error(error?.response?.data?.detail || error?.message || "Could not update delivery status");
    } finally {
      setWorkingId(null);
    }
  };

  const activeCount = rows.filter((row) => !["delivered", "completed", "cancelled", "failed"].includes(String(row.status || "").toLowerCase())).length;
  const completedCount = rows.filter((row) => ["delivered", "completed"].includes(String(row.status || "").toLowerCase())).length;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm font-semibold text-emerald-700">Customer Delivery</p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight">Assigned Orders</h1>
          <p className="mt-2 max-w-3xl text-sm text-muted-foreground">Orders assigned directly by your warehouse or Local Hub, plus orders you have accepted. Unclaimed nearby offers are shown separately in Order Map & Available Orders.</p>
        </div>
        <div className="flex gap-2">
          <Button asChild variant="outline"><Link href="/delivery/orders"><MapPin className="mr-2 h-4 w-4"/>Available orders</Link></Button>
          <Button variant="outline" onClick={() => ordersQuery.refetch()} disabled={ordersQuery.isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${ordersQuery.isFetching ? "animate-spin" : ""}`}/>Refresh</Button>
        </div>
      </header>

      <div className="grid gap-3 sm:grid-cols-3">
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Total assigned orders</p><p className="mt-1 text-2xl font-bold">{rows.length}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Active deliveries</p><p className="mt-1 text-2xl font-bold text-blue-700">{activeCount}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Completed deliveries</p><p className="mt-1 text-2xl font-bold text-emerald-700">{completedCount}</p></CardContent></Card>
      </div>

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2"><PackageCheck className="h-5 w-5"/>Your assigned work</CardTitle><CardDescription>Use the action shown on each order to move it through acceptance, pickup, transit and delivery confirmation.</CardDescription></div>
            <div className="flex gap-2">
              <Button size="sm" variant={statusFilter === "active" ? "default" : "outline"} onClick={() => setStatusFilter("active")}>Active ({activeCount})</Button>
              <Button size="sm" variant={statusFilter === "completed" ? "default" : "outline"} onClick={() => setStatusFilter("completed")}>Completed ({completedCount})</Button>
              <Button size="sm" variant={statusFilter === "all" ? "default" : "outline"} onClick={() => setStatusFilter("all")}>All</Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3 p-4">
          {ordersQuery.isLoading ? <div className="space-y-3">{[1,2,3].map((index) => <div key={index} className="h-28 animate-pulse rounded-xl bg-muted"/>)}</div>
            : ordersQuery.isError ? <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">Could not load assigned orders. Refresh or check your connection.</div>
            : visible.length === 0 ? <div className="rounded-xl border border-dashed p-10 text-center"><Truck className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">{statusFilter === "completed" ? "No completed deliveries yet" : "No assigned orders right now"}</p><p className="mt-1 text-sm text-muted-foreground">Facility-assigned orders will appear here. Browse unclaimed work from Order Map & Available Orders.</p><Button asChild variant="outline" className="mt-4"><Link href="/delivery/orders">Open available orders</Link></Button></div>
            : visible.map((delivery: any) => {
              const status = String(delivery.status || "assigned").toLowerCase();
              const orderId = getOrderId(delivery);
              const busy = workingId === orderId;
              const assignmentId = getAssignmentId(delivery);
              const title = delivery.orderNumber || orderId;
              const address = delivery.deliveryAddress || delivery.address || delivery.customerAddress;
              const accepted = ["accepted", "picked_up", "in_transit", "dispatched"].includes(status);
              const completed = ["delivered", "completed"].includes(status);
              return <article key={delivery.jobId || assignmentId || orderId} className="rounded-xl border p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{delivery.jobType?.replace(/_/g, " ") || "Customer delivery"}</p>
                    <h3 className="mt-1 font-semibold">{title}</h3>
                    <p className="mt-1 text-sm text-muted-foreground">{delivery.customerName || "Customer"} · {delivery.customerPhone || "Contact after acceptance"}</p>
                    <p className="mt-1 flex items-start gap-1.5 text-sm text-muted-foreground"><MapPin className="mt-0.5 h-4 w-4 shrink-0"/>{typeof address === "string" ? address : [address?.addressLine1, address?.locality, address?.city, address?.district, address?.state, address?.pincode].filter(Boolean).join(", ") || "Delivery address will be available after acceptance"}</p>
                  </div>
                  <Badge variant={completed ? "success" : status === "assigned" ? "warning" : status === "failed" ? "destructive" : "secondary"}>{statusLabel(status)}</Badge>
                </div>
                <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t pt-3">
                  <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
                    {delivery.weightKg != null && <span>Weight: {delivery.weightKg} kg</span>}
                    {delivery.distance != null && <span>Distance: {Number(delivery.distance).toFixed(1)} km</span>}
                    {delivery.totalAmount != null && <span>Earnings: {inr(delivery.totalAmount)}</span>}
                    {delivery.assignedAt && <span className="flex items-center gap-1"><Clock3 className="h-3.5 w-3.5"/>{new Date(delivery.assignedAt).toLocaleString("en-IN")}</span>}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {!accepted && !completed && <Button size="sm" disabled={busy} onClick={() => accept(delivery)}><CheckCircle className="mr-1.5 h-4 w-4"/>{busy ? "Accepting…" : "Accept order"}</Button>}
                    {status === "accepted" && <Button size="sm" disabled={busy} onClick={() => updateAssignment(delivery, "pickup")}>Confirm pickup</Button>}
                    {status === "picked_up" && <Button size="sm" disabled={busy} onClick={() => updateAssignment(delivery, "dispatch")}><Navigation className="mr-1.5 h-4 w-4"/>Start delivery</Button>}
                    {status === "in_transit" && <Button size="sm" disabled={busy} onClick={() => updateAssignment(delivery, "complete")}><CheckCircle className="mr-1.5 h-4 w-4"/>Complete with OTP</Button>}
                    {completed && <Badge variant="success">Delivery completed</Badge>}
                    <Button size="sm" variant="outline" asChild><Link href={`/delivery/route?orderId=${encodeURIComponent(orderId)}`}>Open route</Link></Button>
                  </div>
                </div>
              </article>;
            })}
        </CardContent>
      </Card>
    </div>
  );
}
