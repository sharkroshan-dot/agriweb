"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles, Loader2, Plus, CalendarDays, Truck, MapPin, Package, Eye, XCircle } from "lucide-react";
import { api } from "../../lib/api/client";
import { Card, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Badge } from "../../components/ui/badge";
import toast from "react-hot-toast";

const requestStatusVariant: Record<string, any> = {
  open: "success",
  offers_received: "warning",
  awarded: "secondary",
  cancelled: "destructive",
};

const orderStatusVariant: Record<string, any> = {
  confirmed: "secondary",
  preparing: "warning",
  picked_up: "warning",
  out_for_delivery: "success",
  delivered: "success",
  cancelled: "destructive",
};

function ItemsSummary({ items }: { items: any[] }) {
  return (
    <p className="text-sm text-gray-600">
      {(items || []).map((i) => `${i.name} ${i.quantityKg} kg`).join(" • ")}
    </p>
  );
}

export default function CustomerBulkOrdersPage() {
  const [tab, setTab] = useState<"requests" | "orders">("requests");
  const queryClient = useQueryClient();

  const cancelRequestMutation = useMutation({
    mutationFn: (requestId: string) => api.post(`/bulk-orders/requests/${requestId}/cancel`),
    onSuccess: () => {
      toast.success("Bulk/event request cancelled.");
      queryClient.invalidateQueries({ queryKey: ["bulk", "requests"] });
      queryClient.invalidateQueries({ queryKey: ["bulk", "orders"] });
    },
    onError: (err: any) => toast.error(err?.message || "Could not cancel this request"),
  });

  const cancelOrderMutation = useMutation({
    mutationFn: (orderId: string) => api.put(`/bulk-orders/orders/${orderId}/status`, { status: "cancelled" }),
    onSuccess: () => {
      toast.success("Bulk order cancelled.");
      queryClient.invalidateQueries({ queryKey: ["bulk", "orders"] });
      queryClient.invalidateQueries({ queryKey: ["bulk", "requests"] });
    },
    onError: (err: any) => toast.error(err?.message || "Could not cancel this order"),
  });

  const { data: requestsData, isLoading: requestsLoading } = useQuery({
    queryKey: ["bulk", "requests"],
    queryFn: () => api.get("/bulk-orders/requests", { params: { status: "all" } }),
  });

  const { data: ordersData, isLoading: ordersLoading } = useQuery({
    queryKey: ["bulk", "orders"],
    queryFn: () => api.get("/bulk-orders/orders"),
  });

  const allRequests = requestsData?.data?.requests || [];
  const requests = allRequests.filter((request: any) => request.purchaseMode !== "family_weekly");
  const orders = ordersData?.data?.orders || [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Sparkles className="h-6 w-6 text-emerald-600" />
          <h1 className="text-2xl font-bold">Bulk &amp; Event Orders</h1>
        </div>
        <Button asChild>
          <Link href="/bulk-orders/create">
            <Plus className="mr-2 h-4 w-4" /> Create Bulk Order
          </Link>
        </Button>
      </div>
      <p className="text-sm text-gray-500">
        Create and manage one-time wedding, birthday, function, institutional, business and other special-purpose orders. Recurring weekly baskets are managed separately in Farm Basket Subscriptions.
      </p>

      <div className="flex gap-2">
        {(["requests", "orders"] as const).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`rounded-full px-4 py-2 text-sm font-medium transition-colors ${
              tab === t ? "bg-emerald-600 text-white" : "bg-gray-100 text-gray-600 hover:bg-gray-200"
            }`}
          >
            {t === "requests" ? "My Requests" : "My Bulk Orders"}
          </button>
        ))}
      </div>

      {tab === "requests" ? (
        requestsLoading ? (
          <div className="flex justify-center py-12">
            <Loader2 className="h-8 w-8 animate-spin text-emerald-600" />
          </div>
        ) : requests.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center gap-3 py-12 text-center">
              <CalendarDays className="h-10 w-10 text-gray-300" />
              <p className="font-medium">No bulk requests yet</p>
              <p className="text-sm text-gray-500">Create an event or special-purpose request and let eligible farmers respond.</p>
              <Button asChild>
                <Link href="/bulk-orders/create">Create Bulk Order</Link>
              </Button>
            </CardContent>
          </Card>
        ) : (
          <div className="space-y-3">
            {requests.map((r: any) => (
              <div key={r.id}>
                <Card className="transition-colors hover:border-emerald-300">
                  <CardContent className="space-y-2 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge variant="outline" className="border-purple-200 bg-purple-50 text-purple-700">
                          {r.buyerCategory === "institution" ? "Institutional Bulk" : r.buyerCategory === "business" || r.requestType === "b2b" ? "Business / B2B RFQ" : r.buyerCategory === "individual" ? "Individual Event / Bulk" : "🎉 Event Request"}
                        </Badge>
                        <Link href={`/bulk-orders/${r.id}`} className="font-medium hover:underline">{r.requestNumber}</Link>
                      </div>
                      <Badge variant={requestStatusVariant[r.status] || "secondary"}>{r.status.replace(/_/g, " ")}</Badge>
                    </div>
                    <p className="text-sm font-medium capitalize text-gray-800">{r.organizationName ? r.organizationName + " · " : ""}{r.purpose}{r.guestCount ? ` · ${r.guestCount} guests` : ""}{r.familySize ? ` · Family of ${r.familySize}` : ""}</p>
                    <ItemsSummary items={r.items} />
                    <div className="flex flex-wrap gap-4 text-xs text-gray-500">
                      <span className="flex items-center gap-1">
                        <CalendarDays className="h-3.5 w-3.5" /> Deliver {r.requestedDeliveryDate}
                      </span>
                      {r.requestedDeliveryTime ? <span>{r.requestedDeliveryTime}</span> : null}
                      <span className="flex items-center gap-1">
                        <MapPin className="h-3.5 w-3.5" /> {r.deliveryCity || r.deliveryAddress?.city || "Location"}
                      </span>
                      <span>{r.offerCount ?? 0} offer(s)</span>
                      {["bulk_event", "b2b"].includes(r.requestType) ? (
                        <>
                          <Link
                            href={`/bulk-orders/${r.id}/sourcing`}
                            onClick={(e) => e.stopPropagation()}
                            className="font-medium text-emerald-700 hover:underline"
                          >
                            Smart Fulfillment
                          </Link>
                          <Link
                            href={"/bulk-orders/" + r.id + "/tracking"}
                            onClick={(e) => e.stopPropagation()}
                            className="inline-flex items-center gap-1 font-semibold text-blue-700 hover:underline"
                          >
                            <Eye className="h-3.5 w-3.5" /> View Tracking
                          </Link>
                        </>
                      ) : null}
                    </div>
                    {r.status !== "awarded" && r.status !== "cancelled" ? (
                      <div className="flex justify-end pt-2">
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={cancelRequestMutation.isPending}
                          onClick={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            if (window.confirm("Cancel this bulk/event request? Pending farmer offers will be declined.")) {
                              cancelRequestMutation.mutate(r.id);
                            }
                          }}
                        >
                          {cancelRequestMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <XCircle className="mr-2 h-4 w-4" />}
                          Cancel Request
                        </Button>
                      </div>
                    ) : null}
                  </CardContent>
                </Card>
              </div>
            ))}
          </div>
        )
      ) : ordersLoading ? (
        <div className="flex justify-center py-12">
          <Loader2 className="h-8 w-8 animate-spin text-emerald-600" />
        </div>
      ) : orders.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-3 py-12 text-center">
            <Package className="h-10 w-10 text-gray-300" />
            <p className="font-medium">No bulk orders yet</p>
            <p className="text-sm text-gray-500">Once you accept a farmer&apos;s offer, your bulk order appears here.</p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {orders.map((o: any) => (
            <Card key={o.id}>
              <CardContent className="space-y-2 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Truck className="h-4 w-4 text-emerald-600" />
                    <p className="font-medium">{o.orderNumber}</p>
                  </div>
                  <Badge variant={orderStatusVariant[o.status] || "secondary"}>{o.status.replace(/_/g, " ")}</Badge>
                </div>
                <ItemsSummary items={o.items} />
                <div className="flex flex-wrap gap-4 text-xs text-gray-500">
                  <span className="flex items-center gap-1">
                    <MapPin className="h-3.5 w-3.5" /> {o.farmerInfo?.farmName || "Farm"}
                  </span>
                  <span>Deliver {o.requestedDeliveryDate}</span>
                  <span>₹{Number(o.totalAmount || 0).toFixed(2)}</span>
                  <span className="capitalize">{o.deliveryMethod?.replace(/_/g, " ")}</span>
                </div>
                <div className="mt-2 flex flex-wrap items-center justify-between gap-3">
                  <Link
                    href={"/bulk-orders/" + o.requestId + "/tracking"}
                    className="inline-flex items-center gap-1 text-sm font-semibold text-blue-700 hover:underline"
                  >
                    <Eye className="h-4 w-4" /> View Tracking
                  </Link>
                  {o.status === "confirmed" ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={cancelOrderMutation.isPending}
                      onClick={() => {
                        if (window.confirm("Cancel this bulk order? This is only allowed before preparation or dispatch starts.")) {
                          cancelOrderMutation.mutate(o.id);
                        }
                      }}
                    >
                      {cancelOrderMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <XCircle className="mr-2 h-4 w-4" />}
                      Cancel Order
                    </Button>
                  ) : null}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}