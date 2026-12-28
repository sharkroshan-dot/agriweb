"use client";

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import Link from "next/link";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { CheckCircle, Clock3, MapPin, PackageCheck, RefreshCw, Truck } from "lucide-react";

const inr = (value: any) => `₹${Number(value || 0).toLocaleString("en-IN")}`;
const statusLabel = (value: string) => String(value || "accepted").replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
const acceptedStatuses = new Set(["accepted", "picked_up", "in_transit", "dispatched", "delivered", "completed"]);

export default function MyDeliveriesPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const [view, setView] = useState("active");

  const query = useQuery({
    queryKey: ["deliveryMyDeliveries"],
    queryFn: async () => {
      const response: any = await api.get("/delivery/me/assigned-orders", { params: { limit: 200 } });
      return response?.data?.data || response?.data || response || {};
    },
    enabled: Boolean(accessToken),
    refetchInterval: 20000,
    retry: 1,
  });

  const accepted = (query.data?.deliveries || []).filter((row: any) => acceptedStatuses.has(String(row.status || "").toLowerCase()));
  const active = accepted.filter((row: any) => !["delivered", "completed"].includes(String(row.status || "").toLowerCase()));
  const completed = accepted.filter((row: any) => ["delivered", "completed"].includes(String(row.status || "").toLowerCase()));
  const visible = useMemo(() => view === "active" ? active : view === "completed" ? completed : accepted, [view, active, completed, accepted]);

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm font-semibold text-emerald-700">Customer Delivery</p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight">My Deliveries</h1>
          <p className="mt-2 max-w-3xl text-sm text-muted-foreground">Track orders you have accepted or started delivering. New assignments awaiting acceptance are managed separately in Assigned Orders.</p>
        </div>
        <div className="flex gap-2">
          <Button asChild variant="outline"><Link href="/delivery/assigned-orders"><PackageCheck className="mr-2 h-4 w-4"/>Assigned Orders</Link></Button>
          <Button variant="outline" onClick={() => query.refetch()} disabled={query.isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${query.isFetching ? "animate-spin" : ""}`}/>Refresh</Button>
        </div>
      </header>

      <div className="grid gap-3 sm:grid-cols-3">
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Accepted / started</p><p className="mt-1 text-2xl font-bold">{query.isError ? "—" : active.length}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Completed</p><p className="mt-1 text-2xl font-bold text-emerald-700">{query.isError ? "—" : completed.length}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Total accepted deliveries</p><p className="mt-1 text-2xl font-bold">{query.isError ? "—" : accepted.length}</p></CardContent></Card>
      </div>

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2"><Truck className="h-5 w-5"/>Delivery progress</CardTitle><CardDescription>Only accepted and completed work appears here. Available marketplace offers never appear in this list.</CardDescription></div>
            <div className="flex gap-2">
              <Button size="sm" variant={view === "active" ? "default" : "outline"} onClick={() => setView("active")}>In progress ({active.length})</Button>
              <Button size="sm" variant={view === "completed" ? "default" : "outline"} onClick={() => setView("completed")}>Completed ({completed.length})</Button>
              <Button size="sm" variant={view === "all" ? "default" : "outline"} onClick={() => setView("all")}>All</Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3 p-4">
          {query.isLoading ? <div className="space-y-3">{[1,2,3].map((key) => <div key={key} className="h-24 animate-pulse rounded-xl bg-muted"/>)}</div>
            : query.isError ? <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">Could not load your deliveries. Refresh or check your connection.</div>
            : visible.length === 0 ? <div className="rounded-xl border border-dashed p-10 text-center"><Truck className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">{view === "completed" ? "No completed deliveries yet" : "No accepted deliveries in this view"}</p><p className="mt-1 text-sm text-muted-foreground">Accept a facility assignment from Assigned Orders to see it here.</p><Button asChild variant="outline" className="mt-4"><Link href="/delivery/assigned-orders">Open Assigned Orders</Link></Button></div>
            : visible.map((row: any) => {
              const status = String(row.status || "accepted").toLowerCase();
              const isDone = ["delivered", "completed"].includes(status);
              const orderId = String(row.orderId || row.id || "");
              const address = row.deliveryAddress || row.address || "";
              return <article key={row.jobId || row.assignmentId || orderId} className="rounded-xl border p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{row.jobType?.replace(/_/g, " ") || "Customer delivery"}</p>
                    <h3 className="mt-1 font-semibold">{row.orderNumber || orderId}</h3>
                    <p className="mt-1 text-sm text-muted-foreground">{row.customerName || "Customer"}</p>
                    <p className="mt-1 flex items-start gap-1.5 text-sm text-muted-foreground"><MapPin className="mt-0.5 h-4 w-4 shrink-0"/>{typeof address === "string" ? address : [address?.addressLine1,address?.locality,address?.city,address?.district,address?.state,address?.pincode].filter(Boolean).join(", ") || "Delivery address unavailable"}</p>
                  </div>
                  <Badge variant={isDone ? "success" : "secondary"}>{statusLabel(status)}</Badge>
                </div>
                <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t pt-3 text-xs text-muted-foreground">
                  <div className="flex flex-wrap gap-3">
                    {row.weightKg != null && <span>Weight: {row.weightKg} kg</span>}
                    {row.distance != null && <span>Distance: {Number(row.distance).toFixed(1)} km</span>}
                    {row.totalAmount != null && <span>Earnings: {inr(row.totalAmount)}</span>}
                    {row.assignedAt && <span className="flex items-center gap-1"><Clock3 className="h-3.5 w-3.5"/>{new Date(row.assignedAt).toLocaleString("en-IN")}</span>}
                  </div>
                  {isDone && <Badge variant="success"><CheckCircle className="mr-1 h-3.5 w-3.5"/>Completed</Badge>}
                </div>
              </article>;
            })}
        </CardContent>
      </Card>
    </div>
  );
}
